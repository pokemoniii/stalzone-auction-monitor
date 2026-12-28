use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::Arc;

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, State};
use tokio_util::sync::CancellationToken;

use crate::analyzer::{cluster_chart_points, ChartCluster};
use crate::build_engine::{
    calculate_build_stats, compute_build_diffs_map, fetch_build_artifact_prices,
    save_builds as persist_builds, BuildConfig, BuildStatsResult,
};
use crate::buyout_engine::{
    fetch_buyout_prices as run_fetch_buyout_prices, parse_bulk_item_lines,
    recalc_buyout_list as run_recalc_buyout_list, save_buyout_lists as persist_buyout_lists,
    BuyoutCalcResponse, BuyoutItem, BuyoutList, BuyoutSummary,
};
use crate::catalog::{is_gear_category, CategoryNodeDto};
use crate::config::MonitorConfig;
use crate::hideout_engine::{
    download_hideout_recipes, evaluate_all_recipes, fetch_hideout_market_data,
    save_hideout_prefs as persist_hideout_prefs, EvalParams, HideoutPrefs,
};
use crate::loot_catalog::LootItemInfo;
use crate::loot_recognizer::{
    recognize_screenshot_local, recognize_screenshot_vision, BgrImage, LootIconIndex,
};
use crate::loot_valuator::{
    fetch_entries_prices, format_loot_report, summarize_loot, LootEntry, LootSummary,
};
use crate::models::{AppError, DealResult, ItemAnalytics, OrderBookEntry, OrderBookSummary, ScanMetrics};
use crate::monitor::{MonitorSnapshotDto, OrderBookResponse};
use crate::player_engine::{
    load_recent_players, parse_clan_info, parse_clan_members, parse_player_profile,
    record_player_clan_snapshot, record_recent_player,
    remove_recent_player as remove_recent_entry, save_recent_players, toggle_pin_player,
    RecentPlayerEntry,
};
use crate::updater::{
    apply_windows_exe_update, check_for_updates, download_release_asset,
    format_releases_changelog, load_local_changelog, APP_VERSION, GITHUB_REPO,
};
use crate::AppState;

// =============================================================================
// DTO Conversion Helpers (aligning Rust structs with Frontend TS expectations)
// =============================================================================

fn item_to_fe_value(it: &crate::models::ItemInfo) -> Value {
    json!({
        "id": it.item_id,
        "item_id": it.item_id,
        "name_ru": it.name_ru,
        "name_en": it.name_en,
        "category": it.category,
        "category_ru": it.category_ru,
        "subcategory": it.subcategory,
        "subcategory_ru": it.subcategory_ru,
        "color": it.color,
        "rarity": it.color,
        "rank": it.color,
        "status": it.status,
        "is_artefact": it.category == "artefact",
        "is_gear": is_gear_category(&it.category),
        "is_tradable": true,
        "icon_path": it.icon_path,
        "aliases": it.search_aliases,
    })
}

fn category_tree_to_fe(tree: &[CategoryNodeDto]) -> Vec<Value> {
    tree.iter()
        .map(|cat| {
            let subs: Vec<Value> = cat
                .subcategories
                .iter()
                .map(|sub| {
                    json!({
                        "key": sub.key,
                        "name_ru": if sub.label.is_empty() { "Прочее".to_string() } else { sub.label.clone() },
                        "count": sub.items.len(),
                        "items": sub.items.iter().map(item_to_fe_value).collect::<Vec<_>>(),
                    })
                })
                .collect();
            let total: usize = cat.subcategories.iter().map(|s| s.items.len()).sum();
            json!({
                "key": cat.key,
                "name_ru": cat.label,
                "label": cat.label,
                "count": total,
                "subcategories": subs,
            })
        })
        .collect()
}

pub fn deal_to_fe_value(d: &DealResult, commission_pct: f64) -> Value {
    let expected_sell_total = d.market_unit * d.amount as f64;
    let net_sell_total = expected_sell_total * (1.0 - commission_pct / 100.0);
    json!({
        "lot_key": d.lot_key,
        "item_id": d.item_id,
        "item_name": d.item_name,
        "display_name": d.display_name,
        "category": d.category,
        "category_ru": d.category_ru,
        "rarity": d.item_color,
        "tier": [d.tier.0, d.tier.1],
        "is_tiered": d.is_tiered,
        "quality": d.tier.0,
        "upgrade_level": d.tier.1,
        "amount": d.amount,
        "buyout_price": d.buyout_price,
        "unit_price": d.unit_buyout,
        "unit_buyout": d.unit_buyout,
        "ref_unit_price": d.market_unit,
        "market_unit": d.market_unit,
        "market_source": d.market_source,
        "expected_sell_unit": d.market_unit,
        "expected_sell_total": expected_sell_total,
        "net_sell_total": net_sell_total,
        "profit_unit": d.profit_unit,
        "profit_total": d.profit_total,
        "profit_pct": d.profit_pct,
        "commission_pct": commission_pct,
        "reliability_score": d.reliability_score,
        "reliability_label": d.reliability_label,
        "reason": d.deal_reason,
        "deal_reason": d.deal_reason,
        "sales_24h": d.sales_24h,
        "sales_24h_tier": d.sales_24h_tier,
        "sales_24h_capped": d.sales_24h_capped,
        "sales_72h": d.sales_72h,
        "end_time_iso": d.end_time_iso,
        "end_time_str": d.end_time_str,
        "start_time_iso": d.start_time_iso,
        "first_seen_ts": d.first_seen_ts,
        "is_watchlist": d.is_watchlist,
        "volatile": d.volatile,
        "discount_pct": d.discount_pct,
        "second_ask_unit": d.second_ask_unit,
        "spread_pct": d.spread_to_second_pct,
        "spread_to_second_pct": d.spread_to_second_pct,
        "order_book_count": d.order_book_count,
    })
}

fn order_book_entry_to_fe(e: &OrderBookEntry) -> Value {
    json!({
        "lot_key": e.lot_key,
        "price": if e.bid_only { e.current_price } else { e.buyout_price },
        "buyout_price": e.buyout_price,
        "current_price": e.current_price,
        "bid_price": if e.bid_only { Some(e.current_price) } else { None },
        "unit_price": e.unit_price,
        "amount": e.amount,
        "cumulative_amount": e.cumulative_amount,
        "end_time_iso": e.end_time_iso,
        "end_time_str": e.end_time_str,
        "is_bid_only": e.bid_only,
        "bid_only": e.bid_only,
        "tier": [e.qlt, e.ptn],
        "quality": e.qlt,
        "upgrade_level": e.ptn,
        "variant_str": e.variant_label,
        "variant_label": e.variant_label,
        "stats_random": e.stats_random,
        "depth_ratio": e.depth_ratio,
    })
}

fn order_book_summary_to_fe(s: &OrderBookSummary) -> Value {
    let spread_abs = match (s.min_unit, s.second_ask_unit) {
        (Some(m), Some(sec)) => Some(sec - m),
        _ => None,
    };
    json!({
        "total_lots": s.total_lots,
        "buyout_lots": s.buyout_lots,
        "bid_only_lots": s.bid_only_lots,
        "total_amount": s.total_units,
        "total_units": s.total_units,
        "min_unit": s.min_unit,
        "second_unit": s.second_ask_unit,
        "second_ask_unit": s.second_ask_unit,
        "spread_abs": spread_abs,
        "spread_pct": s.spread_pct,
        "median_unit": s.median_unit,
        "ceiling_unit": s.active_ceiling,
        "active_ceiling": s.active_ceiling,
    })
}

fn format_sale_time_local(time_iso: &str) -> String {
    match crate::models::parse_iso_dt(time_iso) {
        Some(dt) => dt
            .with_timezone(&chrono::Local)
            .format("%d.%m %H:%M")
            .to_string(),
        None => String::new(),
    }
}

fn analytics_to_fe(a: &ItemAnalytics, is_artefact: bool) -> Value {
    let now_utc = chrono::Utc::now();
    let sales: Vec<Value> = a
        .sales
        .iter()
        .map(|s| {
            let time_str = format_sale_time_local(&s.time_iso);
            let time_ago = crate::analyzer::format_time_ago(&s.time_iso, Some(now_utc));
            json!({
                "ts": s.time_ts,
                "time_ts": s.time_ts,
                "time_iso": s.time_iso,
                "time_str": time_str,
                "time_ago": time_ago,
                "price": s.price,
                "unit_price": s.unit_price,
                "amount": s.amount,
                "tier": [s.qlt, s.ptn],
                "quality": s.qlt,
                "upgrade_level": s.ptn,
                "variant_str": s.variant_label,
                "variant_label": s.variant_label,
                "stats_random": s.stats_random,
                "is_outlier": s.is_outlier,
            })
        })
        .collect();
    let outliers_hidden = a.sales.iter().filter(|s| s.is_outlier).count();
    let tiers: Vec<Value> = a
        .tiers
        .iter()
        .map(|t| {
            json!({
                "tier": [t.qlt, t.ptn],
                "label": t.label,
                "count": t.sales_count,
                "sales_count": t.sales_count,
                "median": t.median_unit.unwrap_or(0.0),
                "median_unit": t.median_unit,
                "p25": t.p25_unit.or(t.min_unit).unwrap_or(0.0),
                "p75": t.p75_unit.or(t.max_unit).unwrap_or(0.0),
                "min": t.min_unit.unwrap_or(0.0),
                "max": t.max_unit.unwrap_or(0.0),
                "min_ask_unit": t.min_ask_unit,
                "active_lots": t.active_lots,
                "sales_24h": t.sales_24h,
                "sales_72h": t.sales_72h,
            })
        })
        .collect();
    json!({
        "item_id": a.item_id,
        "sales": sales,
        "tiers": tiers,
        "timeframe": a.timeframe,
        "outliers_hidden": outliers_hidden,
        "is_artefact": is_artefact,
        "summary": {
            "median": a.summary.median_unit,
            "median_unit": a.summary.median_unit,
            "p25": a.summary.p25_unit,
            "p25_unit": a.summary.p25_unit,
            "p75": a.summary.p75_unit,
            "p75_unit": a.summary.p75_unit,
            "min": a.summary.min_unit,
            "min_unit": a.summary.min_unit,
            "max": a.summary.max_unit,
            "max_unit": a.summary.max_unit,
            "sales_count": a.summary.total_sales,
            "total_sales": a.summary.total_sales,
            "sales_24h": a.summary.sales_24h,
            "sales_72h": a.summary.sales_72h,
            "volatility_pct": a.summary.volatility_pct,
            "volume_rub_24h": a.summary.volume_rub_24h,
            "outliers_hidden": outliers_hidden,
        }
    })
}

pub fn scan_metrics_to_fe(m: &ScanMetrics, scanned: usize, total: usize) -> Value {
    json!({
        "scanned": scanned,
        "total": total,
        "items_per_sec": m.items_per_sec,
        "eta_sec": m.eta_sec,
        "skipped_dead": m.skipped_dead,
        "skipped_cold": m.skipped_cold,
        "skipped_cheap": m.skipped_cheap,
        "skipped_filter": m.skipped_filter,
        "cache_hit_pct": m.cache_hit_pct,
        "cycle_num": m.cycle_num,
        "cycle_elapsed_sec": m.cycle_elapsed_sec,
        "active_workers": m.active_workers,
        "coalesced_requests": m.coalesced_requests,
    })
}

fn catalog_summary_dto(state: &AppState) -> Value {
    let counts = state.catalog.category_counts();
    let mut cats_map = serde_json::Map::new();
    for c in counts {
        cats_map.insert(c.key, json!(c.count));
    }
    let total = state.catalog.len();
    json!({
        "total_items": total,
        "tradable_items": total,
        "categories": cats_map,
    })
}

// =============================================================================
// Core / Config Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub fn get_initial_state(state: State<'_, AppState>) -> Result<Value, AppError> {
    let cfg = state.config.read().clone();
    let tree = category_tree_to_fe(&state.catalog.category_tree());
    Ok(json!({
        "config": cfg,
        "version": APP_VERSION,
        "catalog_summary": catalog_summary_dto(&state),
        "category_tree": tree,
        "is_running": state.monitor.is_running(),
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn save_config(
    state: State<'_, AppState>,
    mut config: MonitorConfig,
) -> Result<MonitorConfig, AppError> {
    if !matches!(config.mode.as_str(), "demo" | "prod") {
        config.mode = "demo".to_string();
    }
    if !matches!(config.region.as_str(), "ru" | "eu" | "na" | "sea") {
        config.region = "ru".to_string();
    }
    config.commission_pct = if config.commission_pct.is_finite() {
        config.commission_pct.clamp(0.0, 50.0)
    } else {
        5.0
    };
    config.min_profit_pct = if config.min_profit_pct.is_finite() {
        config.min_profit_pct.clamp(0.0, 500.0)
    } else {
        8.0
    };
    config.min_profit_total = if config.min_profit_total.is_finite() {
        config.min_profit_total.max(0.0)
    } else {
        0.0
    };
    config.min_reliability = config.min_reliability.clamp(0, 100);
    config.min_upgrade_level = config.min_upgrade_level.clamp(0, 15);
    config.max_upgrade_level = config.max_upgrade_level.clamp(config.min_upgrade_level, 15);
    config.cycle_delay_sec = config.cycle_delay_sec.clamp(1, 3600);

    let (region_changed, secrets_changed) = {
        let prev = state.config.read();
        let rc = prev.region != config.region;
        let sc = prev.client_id != config.client_id
            || prev.client_secret != config.client_secret
            || prev.bearer_token != config.bearer_token
            || prev.loot_vision_api_key != config.loot_vision_api_key;
        (rc, sc)
    };
    config.save(&state.config_path, None, secrets_changed)?;
    if region_changed {
        let excl = state.cache.get_non_auction_ids(&config.region);
        state.catalog.apply_exclusions(excl);
    }
    state.monitor.update_config(config.clone());
    *state.config.write() = config.clone();
    Ok(config)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn test_api_connection(
    mode: String,
    region: String,
    client_id: String,
    client_secret: String,
    bearer_token: String,
) -> Result<Value, AppError> {
    let cli = crate::api_client::StalzoneApiClient::new(
        &mode,
        &client_id,
        &client_secret,
        &bearer_token,
        "fast",
    );
    let res = cli.test_connection(&region).await;
    Ok(json!({ "ok": res.ok, "message": res.message }))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn refresh_catalog(state: State<'_, AppState>, force: bool) -> Result<Value, AppError> {
    let listing_path = state.data_dir.join("listing_ru.json");
    let region = state.config.read().region.clone();
    let excluded = state.cache.get_non_auction_ids(&region);
    let loaded = crate::catalog::ItemCatalog::load_async(
        &listing_path,
        force,
        86400,
        Some(excluded),
        state.api.http_client(),
    )
    .await?;
    state.catalog.replace_from(loaded);
    let total = state.catalog.len();
    let cats: BTreeMap<String, usize> = state
        .catalog
        .category_counts()
        .into_iter()
        .map(|c| (c.key, c.count))
        .collect();
    Ok(json!({
        "total_items": total,
        "tradable_items": total,
        "categories": cats,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn search_catalog(
    state: State<'_, AppState>,
    query: String,
    limit: Option<usize>,
) -> Result<Vec<Value>, AppError> {
    let lim = limit.unwrap_or(80).clamp(1, 500);
    let hits = state.catalog.search(&query, lim);
    Ok(hits.iter().map(item_to_fe_value).collect())
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_category_tree(state: State<'_, AppState>) -> Result<Vec<Value>, AppError> {
    Ok(category_tree_to_fe(&state.catalog.category_tree()))
}

// =============================================================================
// Monitor Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub async fn start_monitor(state: State<'_, AppState>) -> Result<(), AppError> {
    state.monitor.start();
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub fn stop_monitor(state: State<'_, AppState>) -> Result<(), AppError> {
    state.monitor.stop();
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub async fn clear_dead_cache(state: State<'_, AppState>) -> Result<usize, AppError> {
    let cleared = state.cache.clear_all_dead();
    if cleared > 0 {
        state.cache.save_if_dirty_async().await;
    }
    Ok(cleared)
}

#[tauri::command(rename_all = "snake_case")]
pub fn clear_monitor_deals(state: State<'_, AppState>) -> Result<(), AppError> {
    state.monitor.clear_deals();
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_monitor_snapshot(state: State<'_, AppState>) -> Result<Value, AppError> {
    let snap: MonitorSnapshotDto = state.monitor.get_snapshot();
    let comm = state.config.read().commission_pct;
    let deals: Vec<Value> = snap
        .deals
        .iter()
        .map(|d| deal_to_fe_value(d, comm))
        .collect();
    Ok(json!({
        "deals": deals,
        "metrics": scan_metrics_to_fe(&snap.metrics, snap.scanned, snap.total),
        "is_running": snap.is_running,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn get_deal_order_book(
    state: State<'_, AppState>,
    item_id: String,
    tier: (i32, i32),
) -> Result<Value, AppError> {
    let resp: OrderBookResponse = state.monitor.get_deal_order_book(&item_id, tier).await?;
    let now_utc = chrono::Utc::now();
    Ok(json!({
        "entries": resp.entries.iter().map(order_book_entry_to_fe).collect::<Vec<_>>(),
        "summary": order_book_summary_to_fe(&resp.summary),
        "history": resp.history.iter().map(|s| json!({
            "ts": s.time_ts,
            "time_iso": s.time_iso,
            "time_str": format_sale_time_local(&s.time_iso),
            "time_ago": crate::analyzer::format_time_ago(&s.time_iso, Some(now_utc)),
            "price": s.price,
            "unit_price": s.unit_price,
            "amount": s.amount,
            "tier": [s.qlt, s.ptn],
            "variant_str": s.variant_label,
            "is_outlier": s.is_outlier,
        })).collect::<Vec<_>>(),
    }))
}

// =============================================================================
// Market Commands
// =============================================================================

#[allow(clippy::too_many_arguments)]
#[tauri::command(rename_all = "snake_case")]
pub async fn fetch_market_item(
    state: State<'_, AppState>,
    item_id: String,
    force_history: bool,
    deep: bool,
    timeframe: String,
    hide_outliers: bool,
    cluster: bool,
    plot_width: f64,
) -> Result<Value, AppError> {
    let (entries, summary, analytics) = state
        .monitor
        .fetch_item_snapshot(&item_id, force_history, deep, &timeframe, hide_outliers)
        .await?;

    let is_art = state
        .catalog
        .get(&item_id)
        .map(|i| i.category == "artefact")
        .unwrap_or(false);

    let (t_min, t_max) = analytics.sales.iter().fold((f64::MAX, f64::MIN), |(lo, hi), s| {
        if s.time_ts > 0.0 {
            (lo.min(s.time_ts), hi.max(s.time_ts))
        } else {
            (lo, hi)
        }
    });

    let clusters: Vec<ChartCluster> = if t_min <= t_max && t_min.is_finite() {
        cluster_chart_points(&analytics.sales, t_min, t_max, plot_width, cluster, is_art, 0.035)
    } else {
        Vec::new()
    };

    Ok(json!({
        "order_book": entries.iter().map(order_book_entry_to_fe).collect::<Vec<_>>(),
        "summary": order_book_summary_to_fe(&summary),
        "analytics": analytics_to_fe(&analytics, is_art),
        "clusters": clusters,
    }))
}

// =============================================================================
// Buyout / Builds / Player / Loot FE Adapters (keeping disk schemas Python-safe)
// =============================================================================

fn buyout_item_to_fe(it: &BuyoutItem) -> Value {
    json!({
        "id": it.entry_id,
        "entry_id": it.entry_id,
        "item_id": it.item_id,
        "name": it.name_ru,
        "name_ru": it.name_ru,
        "display_name": it.name_ru,
        "category": it.category,
        "category_ru": it.category_ru,
        "color": it.color,
        "quantity": it.amount,
        "amount": it.amount,
        "quality": it.qlt,
        "qlt": it.qlt,
        "upgrade_level": it.ptn,
        "ptn": it.ptn,
        "market_unit": it.optimal_sell_unit,
        "ref_unit": it.manual_ref_unit.or(it.optimal_sell_unit),
        "manual_ref_unit": it.manual_ref_unit,
        "discount_pct": it.effective_discount_pct,
        "discount_override_pct": it.discount_override_pct,
        "buyout_unit": it.buy_unit,
        "buyout_total": it.buy_total,
        "sell_gross_total": it.sell_gross_total,
        "sell_net_unit": it.sell_net_unit,
        "sell_net_total": it.sell_net_total,
        "profit_unit": it.profit_unit,
        "profit_total": it.profit_total,
        "profit_pct": it.roi_pct,
        "sales_24h": it.sales_24h,
        "sales_72h": it.sales_72h,
        "is_stackable": it.is_stackable,
        "min_lot_unit": it.min_lot_unit,
        "min_lot_amount": it.min_lot_amount,
        "median_sell_unit": it.median_sell_unit,
        "ref_source": it.ref_source,
        "stack_note": it.stack_note,
        "active_lots_count": it.active_lots_count,
        "active_units_total": it.active_units_total,
        "note": it.warning,
        "warning": it.warning,
    })
}

fn fe_to_buyout_item(v: &Value) -> BuyoutItem {
    let mut direct: BuyoutItem = serde_json::from_value::<BuyoutItem>(v.clone()).unwrap_or_default();
    if direct.amount <= 0 {
        direct.amount = 1;
    }
    if let Some(obj) = v.as_object() {
        if let Some(id) = obj.get("id").and_then(Value::as_str) {
            if !id.is_empty() && direct.entry_id.is_empty() {
                direct.entry_id = id.to_string();
            }
        }
        if let Some(n) = obj.get("name").and_then(Value::as_str) {
            if !n.is_empty() && direct.name_ru.is_empty() {
                direct.name_ru = n.to_string();
            }
        }
        if direct.name_ru.is_empty() {
            direct.name_ru = direct.item_id.clone();
        }
        if let Some(q) = obj.get("quantity").and_then(Value::as_i64) {
            direct.amount = q.max(1);
        }
        if let Some(ql) = obj.get("quality").and_then(Value::as_i64) {
            direct.qlt = ql.clamp(0, 5) as i32;
        }
        if let Some(pt) = obj.get("upgrade_level").and_then(Value::as_i64) {
            direct.ptn = pt.clamp(0, 15) as i32;
        }
        if let Some(mu) = obj
            .get("market_unit")
            .or_else(|| obj.get("ref_unit"))
            .and_then(Value::as_f64)
        {
            if direct.optimal_sell_unit.is_none() || obj.get("market_unit").is_some() {
                direct.optimal_sell_unit = Some(mu);
            }
        }
        if let Some(disc) = obj.get("discount_override_pct") {
            direct.discount_override_pct = disc.as_f64();
        }
        if let Some(mref) = obj.get("manual_ref_unit") {
            direct.manual_ref_unit = mref.as_f64();
        }
    }
    direct
}

fn buyout_list_to_fe(bl: &BuyoutList) -> Value {
    json!({
        "id": bl.list_id,
        "list_id": bl.list_id,
        "name": bl.name,
        "margin_mode": bl.discount_mode,
        "discount_mode": bl.discount_mode,
        "default_discount_pct": bl.discount_pct,
        "discount_pct": bl.discount_pct,
        "rounding_mode": bl.rounding_mode,
        "chat_prefix": bl.chat_prefix,
        "chat_suffix": bl.chat_suffix,
        "compact_chat": bl.chat_compact,
        "chat_compact": bl.chat_compact,
        "items": bl.items.iter().map(buyout_item_to_fe).collect::<Vec<_>>(),
    })
}

fn fe_to_buyout_list(v: &Value) -> BuyoutList {
    let mut bl = BuyoutList::default();
    if let Some(obj) = v.as_object() {
        if let Some(id) = obj.get("id").or_else(|| obj.get("list_id")).and_then(Value::as_str) {
            if !id.is_empty() {
                bl.list_id = id.to_string();
            }
        }
        if let Some(n) = obj.get("name").and_then(Value::as_str) {
            if !n.is_empty() {
                bl.name = n.to_string();
            }
        }
        if let Some(dm) = obj
            .get("margin_mode")
            .or_else(|| obj.get("discount_mode"))
            .and_then(Value::as_str)
        {
            bl.discount_mode = dm.to_string();
        }
        if let Some(dp) = obj
            .get("default_discount_pct")
            .or_else(|| obj.get("discount_pct"))
            .and_then(Value::as_f64)
        {
            bl.discount_pct = dp;
        }
        if let Some(rm) = obj.get("rounding_mode").and_then(Value::as_str) {
            bl.rounding_mode = rm.to_string();
        }
        if let Some(p) = obj.get("chat_prefix").and_then(Value::as_str) {
            bl.chat_prefix = p.to_string();
        }
        if let Some(s) = obj.get("chat_suffix").and_then(Value::as_str) {
            bl.chat_suffix = s.to_string();
        }
        if let Some(cc) = obj
            .get("compact_chat")
            .or_else(|| obj.get("chat_compact"))
            .and_then(Value::as_bool)
        {
            bl.chat_compact = cc;
        }
        if let Some(arr) = obj.get("items").and_then(Value::as_array) {
            bl.items = arr.iter().map(fe_to_buyout_item).collect();
        }
    }
    bl
}

fn buyout_summary_to_fe(s: &BuyoutSummary) -> Value {
    json!({
        "total_items": s.total_positions,
        "total_positions": s.total_positions,
        "priced_positions": s.priced_positions,
        "unpriced_positions": s.unpriced_positions,
        "total_qty": s.total_units,
        "total_units": s.total_units,
        "total_buyout": s.total_buy_cost,
        "total_buy_cost": s.total_buy_cost,
        "total_market_value": s.total_sell_gross,
        "total_sell_gross": s.total_sell_gross,
        "total_sell_net": s.total_sell_net,
        "total_commission": s.total_commission,
        "total_net_profit": s.total_profit,
        "total_profit": s.total_profit,
        "avg_margin_pct": s.total_roi_pct,
        "total_roi_pct": s.total_roi_pct,
    })
}

fn buyout_calc_to_fe(resp: &BuyoutCalcResponse) -> Value {
    json!({
        "list": buyout_list_to_fe(&resp.list),
        "summary": buyout_summary_to_fe(&resp.summary),
        "chat_spam": resp.chat_spam,
        "pm_offer": resp.pm_offer,
    })
}

fn build_config_to_fe(
    b: &BuildConfig,
    catalog: &crate::build_catalog::BuildCatalog,
) -> Value {
    let container_name = b
        .container_id
        .as_deref()
        .and_then(|id| catalog.get_container(Some(id)))
        .map(|c| c.name_ru);
    let armor_name = b
        .armor_id
        .as_deref()
        .and_then(|id| catalog.get_armor(Some(id)))
        .map(|a| a.name_ru);
    let artifacts: Vec<Value> = b
        .slots
        .iter()
        .map(|slot_opt| match slot_opt {
            Some(s) => {
                let name = catalog
                    .get_artifact(Some(&s.item_id))
                    .map(|a| a.name_ru);
                json!({
                    "item_id": s.item_id,
                    "name": name,
                    "quality": s.quality,
                    "percent": s.percent,
                    "upgrade": s.upgrade,
                    "extra_stats": s.extra_stats,
                })
            }
            None => json!({
                "item_id": Value::Null,
                "name": Value::Null,
                "quality": 0,
                "percent": 100.0,
                "upgrade": 0,
                "extra_stats": [],
            }),
        })
        .collect();
    json!({
        "id": b.id,
        "name": b.name,
        "container_id": b.container_id,
        "container_name": container_name,
        "armor_id": b.armor_id,
        "armor_name": armor_name,
        "armor_upgrade": b.armor_upgrade,
        "buff_ids": b.buff_ids,
        "artifacts": artifacts,
        "slots": b.slots,
    })
}

fn fe_to_build_config(v: &Value) -> BuildConfig {
    if let Some(bc) = BuildConfig::from_value(v) {
        return bc;
    }
    serde_json::from_value::<BuildConfig>(v.clone()).unwrap_or_default()
}

fn build_stats_to_fe(st: &BuildStatsResult) -> Value {
    let mut val = serde_json::to_value(st).unwrap_or_else(|_| json!({}));
    if let Value::Object(ref mut obj) = val {
        let mut debuff_map = serde_json::Map::new();
        for d in &st.active_debuffs {
            if let Some((k, v)) = d.split_once(':') {
                let num = v
                    .trim()
                    .trim_start_matches('+')
                    .parse::<f64>()
                    .unwrap_or(1.0);
                debuff_map.insert(k.trim().to_string(), json!(num));
            } else {
                debuff_map.insert(d.clone(), json!(1.0));
            }
        }
        obj.insert("active_debuffs".to_string(), Value::Object(debuff_map));
    }
    val
}

fn recent_player_to_fe(e: &RecentPlayerEntry) -> Value {
    json!({
        "name": e.name,
        "region": e.region,
        "alliance_ru": e.alliance_ru,
        "clan_tag": e.clan_tag,
        "pinned": e.pinned,
        "bookmarked": e.pinned,
        "searched_at": e.searched_at,
        "last_checked": e.searched_at,
    })
}

fn loot_item_to_fe(it: &LootItemInfo) -> Value {
    let mut val = serde_json::to_value(it).unwrap_or_else(|_| json!({}));
    if let Value::Object(ref mut obj) = val {
        obj.insert("id".to_string(), json!(it.item_id));
    }
    val
}

fn loot_entry_to_fe(e: &LootEntry) -> Value {
    let bbox = e.cell_rect.map(|(x, y, w, h)| json!([x, y, w, h]));
    json!({
        "uid": e.entry_id,
        "entry_id": e.entry_id,
        "item_id": e.item_id,
        "name": e.name_ru,
        "name_ru": e.name_ru,
        "category": e.category,
        "category_ru": e.category_ru,
        "color": e.color,
        "quantity": e.amount,
        "amount": e.amount,
        "quality": e.qlt,
        "qlt": e.qlt,
        "upgrade_level": e.ptn,
        "ptn": e.ptn,
        "confidence": e.confidence,
        "bbox": bbox,
        "cell_rect": e.cell_rect,
        "candidates": e.candidates,
        "amount_uncertain": e.amount_uncertain,
        "is_manual": e.is_manual,
        "is_unrecognized": e.is_unrecognized,
        "is_auctionable": e.is_auctionable,
        "is_personal": e.is_personal,
        "vendor_unit": e.vendor_unit,
        "weight_unit": e.weight_unit,
        "auction_unit": e.auction_gross_unit,
        "auction_gross_unit": e.auction_gross_unit,
        "auction_net_unit": e.auction_net_unit,
        "auction_source": e.auction_source,
        "sales_24h": e.sales_24h,
        "sales_72h": e.sales_72h,
        "sell_channel": e.sell_channel,
        "reason": e.sell_reason,
        "sell_reason": e.sell_reason,
        "chosen_unit": e.best_unit,
        "best_unit": e.best_unit,
        "chosen_total": e.best_total,
        "best_total": e.best_total,
    })
}

fn fe_to_loot_entry(v: &Value) -> LootEntry {
    let mut e: LootEntry = serde_json::from_value(v.clone()).unwrap_or_default();
    if let Some(obj) = v.as_object() {
        if e.entry_id.is_empty() {
            if let Some(u) = obj.get("uid").and_then(Value::as_str) {
                e.entry_id = u.to_string();
            }
        }
        if e.name_ru.is_empty() {
            if let Some(n) = obj.get("name").and_then(Value::as_str) {
                e.name_ru = n.to_string();
            }
        }
        if let Some(q) = obj.get("quantity").and_then(Value::as_i64) {
            e.amount = q.max(1) as i32;
        }
        if let Some(ql) = obj.get("quality").and_then(Value::as_i64) {
            e.qlt = ql.clamp(0, 5) as i32;
        }
        if let Some(pt) = obj.get("upgrade_level").and_then(Value::as_i64) {
            e.ptn = pt.clamp(0, 15) as i32;
        }
        if e.auction_gross_unit.is_none() {
            e.auction_gross_unit = obj.get("auction_unit").and_then(Value::as_f64);
        }
        if e.sell_reason.is_empty() {
            if let Some(r) = obj.get("reason").and_then(Value::as_str) {
                e.sell_reason = r.to_string();
            }
        }
        if e.best_unit == 0.0 {
            if let Some(cu) = obj.get("chosen_unit").and_then(Value::as_f64) {
                e.best_unit = cu;
            }
        }
        if e.best_total == 0.0 {
            if let Some(ct) = obj.get("chosen_total").and_then(Value::as_f64) {
                e.best_total = ct;
            }
        }
        if e.cell_rect.is_none() {
            if let Some(arr) = obj.get("bbox").and_then(Value::as_array) {
                if arr.len() == 4 {
                    e.cell_rect = Some((
                        arr[0].as_i64().unwrap_or(0) as i32,
                        arr[1].as_i64().unwrap_or(0) as i32,
                        arr[2].as_i64().unwrap_or(0) as i32,
                        arr[3].as_i64().unwrap_or(0) as i32,
                    ));
                }
            }
        }
    }
    e
}

fn loot_summary_to_fe(s: &LootSummary, entries: &[LootEntry]) -> Value {
    let recognized_count = entries.iter().filter(|e| !e.is_unrecognized).count();
    json!({
        "total_entries": s.total_positions,
        "total_positions": s.total_positions,
        "total_items": s.total_units,
        "total_units": s.total_units,
        "recognized_count": recognized_count,
        "auction_total": s.auction_net_total,
        "auction_net_total": s.auction_net_total,
        "auction_gross_total": s.auction_gross_total,
        "auction_commission_total": s.auction_commission_total,
        "auction_count": s.auction_count,
        "fence_total": s.fence_total,
        "fence_count": s.fence_count,
        "other_count": s.other_count,
        "grand_total": s.total_value,
        "total_value": s.total_value,
        "total_weight": s.total_weight,
        "auction_gain_vs_fence": s.auction_gain_vs_fence,
    })
}

fn detected_slot_to_fe(
    s: &crate::loot_recognizer::DetectedLootSlot,
    idx: usize,
    cat: &crate::loot_catalog::LootCatalog,
) -> Value {
    let rect = s.cell_rect;
    let info = cat.get(&s.item_id);
    let name_ru = info
        .map(|i| i.name_ru.as_str())
        .unwrap_or(if s.is_unrecognized { "Не распознано" } else { s.item_id.as_str() });
    let category = info.map(|i| i.category.as_str()).unwrap_or("unknown");
    let category_ru = info.map(|i| i.category_ru.as_str()).unwrap_or("Неизвестно");
    let color = info.map(|i| i.color.as_str()).unwrap_or("DEFAULT");
    let is_auc = info.map(|i| i.is_auctionable).unwrap_or(false);
    let is_pers = info.map(|i| i.is_personal).unwrap_or(false);
    json!({
        "uid": format!("slot_{idx}"),
        "entry_id": format!("slot_{idx}"),
        "item_id": s.item_id,
        "name": name_ru,
        "name_ru": name_ru,
        "category": category,
        "category_ru": category_ru,
        "color": color,
        "quantity": s.amount,
        "amount": s.amount,
        "quality": s.qlt,
        "qlt": s.qlt,
        "upgrade_level": s.ptn,
        "ptn": s.ptn,
        "confidence": s.confidence,
        "bbox": [rect.0, rect.1, rect.2, rect.3],
        "cell_rect": rect,
        "candidates": s.candidates,
        "amount_uncertain": s.amount_uncertain,
        "is_unrecognized": s.is_unrecognized,
        "is_auctionable": is_auc,
        "is_personal": is_pers,
        "sell_channel": "unknown",
        "chosen_unit": 0.0,
        "chosen_total": 0.0,
        "sales_24h": 0,
        "sales_72h": 0,
    })
}

// =============================================================================
// Buyout Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub fn get_buyout_lists(state: State<'_, AppState>) -> Result<Vec<Value>, AppError> {
    Ok(state
        .buyout_store
        .read()
        .iter()
        .map(buyout_list_to_fe)
        .collect())
}

#[tauri::command(rename_all = "snake_case")]
pub fn save_buyout_lists(
    state: State<'_, AppState>,
    lists: Vec<Value>,
) -> Result<(), AppError> {
    let rust_lists: Vec<BuyoutList> = lists.iter().map(fe_to_buyout_list).collect();
    persist_buyout_lists(&state.data_dir.join("buyout_lists.json"), &rust_lists)?;
    *state.buyout_store.write() = rust_lists;
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub fn parse_buyout_bulk_text(
    state: State<'_, AppState>,
    text: String,
) -> Result<Vec<Value>, AppError> {
    let (items, _unmatched) = parse_bulk_item_lines(&text, &state.catalog);
    Ok(items.iter().map(buyout_item_to_fe).collect())
}

#[tauri::command(rename_all = "snake_case")]
pub fn recalc_buyout_list(
    list: Value,
    commission_pct: f64,
) -> Result<Value, AppError> {
    let mut bl = fe_to_buyout_list(&list);
    let resp = run_recalc_buyout_list(&mut bl, commission_pct);
    Ok(buyout_calc_to_fe(&resp))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn fetch_buyout_prices(
    state: State<'_, AppState>,
    list: Value,
    commission_pct: f64,
    force_refresh: bool,
) -> Result<Value, AppError> {
    let mut bl = fe_to_buyout_list(&list);
    let (mode, region) = {
        let cfg = state.config.read();
        (cfg.mode.clone(), cfg.region.clone())
    };
    let resp = run_fetch_buyout_prices(
        &mut bl,
        state.api.clone(),
        state.cache.clone(),
        &mode,
        &region,
        commission_pct,
        force_refresh,
        None,
    )
    .await;
    state.cache.save_if_dirty_async().await;
    Ok(buyout_calc_to_fe(&resp))
}

// =============================================================================
// Builds Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub fn get_builds_state(state: State<'_, AppState>) -> Result<Value, AppError> {
    let counts = state.build_catalog.counts();
    let builds: Vec<Value> = state
        .builds_store
        .read()
        .iter()
        .map(|b| build_config_to_fe(b, &state.build_catalog))
        .collect();
    Ok(json!({
        "catalog_ready": state.build_catalog.total_count() > 0,
        "counts": counts,
        "missing": state.build_catalog.missing_count(),
        "builds": builds,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn sync_build_catalog(
    app: AppHandle,
    state: State<'_, AppState>,
    force: bool,
) -> Result<Value, AppError> {
    let bc = state.build_catalog.clone();
    if force {
        bc.clear_for_force_refresh();
    }
    let cancel = CancellationToken::new();
    let app_clone = app.clone();
    let _ = bc
        .sync_missing(Some(&cancel), move |done, total| {
            let _ = app_clone.emit(
                "builds:catalog_progress",
                json!({ "done": done, "total": total }),
            );
        })
        .await;
    let counts = bc.counts();
    let builds: Vec<Value> = state
        .builds_store
        .read()
        .iter()
        .map(|b| build_config_to_fe(b, &bc))
        .collect();
    Ok(json!({
        "catalog_ready": bc.total_count() > 0,
        "counts": counts,
        "missing": bc.missing_count(),
        "builds": builds,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn search_build_items(
    state: State<'_, AppState>,
    kind: String,
    query: String,
) -> Result<Value, AppError> {
    Ok(state.build_catalog.search(&kind, &query, 60))
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_artifact_extra_stats(
    state: State<'_, AppState>,
    item_id: String,
    percent: f64,
    upgrade: i32,
) -> Result<Value, AppError> {
    let Some(art_def) = state.build_catalog.get_artifact(Some(&item_id)) else {
        return Ok(json!([]));
    };
    let opts = crate::build_engine::get_artifact_extra_stat_options(&art_def, percent, upgrade);
    Ok(serde_json::to_value(opts)?)
}

#[tauri::command(rename_all = "snake_case")]
pub fn calculate_build(
    state: State<'_, AppState>,
    build: Value,
    compare_to: Option<Value>,
) -> Result<Value, AppError> {
    let cfg = fe_to_build_config(&build);
    let stats = calculate_build_stats(&cfg, &state.build_catalog);
    let (compare_stats, diffs) = match compare_to {
        Some(ref other_val) => {
            let other_cfg = fe_to_build_config(other_val);
            let other_stats = calculate_build_stats(&other_cfg, &state.build_catalog);
            let diff_map = compute_build_diffs_map(&stats, &other_stats);
            (Some(build_stats_to_fe(&other_stats)), Some(diff_map))
        }
        None => (None, None),
    };
    Ok(json!({
        "stats": build_stats_to_fe(&stats),
        "compare_stats": compare_stats,
        "diffs": diffs,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn save_builds(
    state: State<'_, AppState>,
    builds: Vec<Value>,
) -> Result<(), AppError> {
    let rust_builds: Vec<BuildConfig> = builds.iter().map(fe_to_build_config).collect();
    persist_builds(&state.data_dir.join("builds.json"), &rust_builds)?;
    *state.builds_store.write() = rust_builds;
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub async fn fetch_build_prices(
    state: State<'_, AppState>,
    build: Value,
) -> Result<Value, AppError> {
    let cfg = fe_to_build_config(&build);
    let region = state.config.read().region.clone();
    let res = fetch_build_artifact_prices(
        &cfg,
        &state.build_catalog,
        state.api.clone(),
        &region,
        None,
    )
    .await;
    let slots: Vec<Value> = res
        .quotes
        .values()
        .map(|q| {
            let name = state
                .build_catalog
                .get_artifact(Some(&q.item_id))
                .map(|a| a.name_ru)
                .unwrap_or_else(|| q.item_id.clone());
            json!({
                "slot_index": q.slot_index,
                "item_id": q.item_id,
                "name": name,
                "tier": q.tier,
                "min_buyout": q.min_buyout.or(q.fallback_any_upgrade_min),
                "lots_count": q.lots_count,
                "fallback_any_upgrade_min": q.fallback_any_upgrade_min,
            })
        })
        .collect();
    Ok(json!({
        "slots": slots,
        "total_cost": res.total_buyout,
        "missing_count": res.missing_slots.len(),
        "priced_count": res.priced_count,
        "total_artifacts": res.total_artifacts,
        "fetched_at": res.fetched_at,
    }))
}

// =============================================================================
// Player Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub async fn fetch_player_profile(
    state: State<'_, AppState>,
    region: String,
    nickname: String,
) -> Result<Value, AppError> {
    let reg = if region.trim().is_empty() {
        state.config.read().region.clone()
    } else {
        region.trim().to_lowercase()
    };
    let raw_profile = state
        .api
        .get_character_profile(&reg, &nickname, None)
        .await?;
    let mut profile = parse_player_profile(&raw_profile, &reg, &nickname);
    let mut clan_members = Vec::new();

    if let Some(clan_id) = profile.clan.as_ref().map(|c| c.clan_id.clone()) {
        if !clan_id.is_empty() {
            if let Ok(info_raw) = state.api.get_clan_info(&reg, &clan_id, None).await {
                if let Some(ref mut membership) = profile.clan {
                    membership.info = Some(parse_clan_info(&info_raw, &clan_id));
                }
            }
            if let Ok(mem_raw) = state.api.get_clan_members(&reg, &clan_id, None).await {
                clan_members = parse_clan_members(&mem_raw);
            }
        }
    }

    let clan_tag = profile
        .clan
        .as_ref()
        .map(|c| c.tag.as_str())
        .unwrap_or("");
    let hist_path = state.data_dir.join("player_history.json");
    let clan_hist_path = state.data_dir.join("player_clan_history.json");
    let existing_recent = load_recent_players(&hist_path);
    let updated_recent = record_recent_player(
        &existing_recent,
        &profile.username,
        &reg,
        &profile.alliance_ru,
        clan_tag,
        10,
    );
    let _ = save_recent_players(&hist_path, &updated_recent);
    let clan_history = record_player_clan_snapshot(&clan_hist_path, &profile).unwrap_or_default();

    let mut val = serde_json::to_value(&profile)?;
    if let Value::Object(ref mut obj) = val {
        obj.insert("name".to_string(), json!(profile.username));
        obj.insert("clan_members".to_string(), serde_json::to_value(&clan_members)?);
        obj.insert("clan_history".to_string(), serde_json::to_value(&clan_history)?);
        obj.insert("overview".to_string(), serde_json::to_value(profile.overview_map())?);
        if let Some(ref membership) = profile.clan {
            let mut clan_obj = serde_json::to_value(membership).unwrap_or_else(|_| json!({}));
            if let (Value::Object(ref mut co), Some(ref info)) = (&mut clan_obj, &membership.info) {
                co.insert("name".to_string(), json!(info.name));
                co.insert("tag".to_string(), json!(info.tag));
                co.insert("level".to_string(), json!(info.level));
                co.insert("level_points".to_string(), json!(info.level_points));
                co.insert("member_count".to_string(), json!(info.member_count));
                let (_ak, a_ru, a_col) =
                    crate::player_engine::resolve_alliance(Some(&json!(info.alliance)));
                co.insert("alliance_ru".to_string(), json!(a_ru));
                co.insert("alliance_color".to_string(), json!(a_col));
                co.insert("leader".to_string(), json!(info.leader));
                co.insert("registration_time".to_string(), json!(info.registration_time));
                co.insert("description".to_string(), json!(info.description));
            }
            obj.insert("clan".to_string(), clan_obj);
        }
    }
    Ok(val)
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_recent_players(state: State<'_, AppState>) -> Result<Vec<Value>, AppError> {
    Ok(load_recent_players(&state.data_dir.join("player_history.json"))
        .iter()
        .map(recent_player_to_fe)
        .collect())
}

#[tauri::command(rename_all = "snake_case")]
pub fn toggle_player_bookmark(
    state: State<'_, AppState>,
    region: String,
    nickname: String,
) -> Result<Vec<Value>, AppError> {
    let path = state.data_dir.join("player_history.json");
    let existing = load_recent_players(&path);
    let updated = toggle_pin_player(&existing, &nickname, &region);
    let _ = save_recent_players(&path, &updated);
    Ok(updated.iter().map(recent_player_to_fe).collect())
}

#[tauri::command(rename_all = "snake_case")]
pub fn remove_recent_player(
    state: State<'_, AppState>,
    region: String,
    nickname: String,
) -> Result<Vec<Value>, AppError> {
    let path = state.data_dir.join("player_history.json");
    let existing = load_recent_players(&path);
    let updated = remove_recent_entry(&existing, &nickname, &region);
    let _ = save_recent_players(&path, &updated);
    Ok(updated.iter().map(recent_player_to_fe).collect())
}

// =============================================================================
// Loot Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub fn get_loot_state(state: State<'_, AppState>) -> Result<Value, AppError> {
    let cfg = state.config.read().clone();
    let indexed_icons = state
        .loot_index
        .read()
        .as_ref()
        .map(|idx| idx.size())
        .unwrap_or(0);
    let total_ow = state.loot_catalog.read().len();
    Ok(json!({
        "indexed_icons": indexed_icons,
        "total_open_world_icons": total_ow,
        "engine": cfg.loot_engine,
        "min_confidence": cfg.loot_min_confidence,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn recognize_loot_image(
    state: State<'_, AppState>,
    image_base64: String,
    roi: Option<(u32, u32, u32, u32)>,
    use_vision: bool,
) -> Result<Value, AppError> {
    let cfg = state.config.read().clone();
    let cat = state.loot_catalog.read().clone();

    if use_vision || cfg.loot_engine == "vision" {
        let bytes = tokio::task::spawn_blocking(move || {
            let b64 = image_base64
                .split_once(',')
                .map(|(_, rest)| rest)
                .unwrap_or(&image_base64);
            BASE64
                .decode(b64.trim())
                .map_err(|e| AppError::Parse(format!("Некорректный base64 изображения: {e}")))
        })
        .await
        .map_err(|e| AppError::Other(e.to_string()))??;
        let slots = recognize_screenshot_vision(
            &bytes,
            &cat,
            &cfg.loot_vision_provider,
            &cfg.loot_vision_api_key,
            &cfg.loot_vision_model,
            &cfg.loot_vision_base_url,
        )
        .await?;
        let entries: Vec<Value> = slots
            .iter()
            .enumerate()
            .map(|(i, s)| detected_slot_to_fe(s, i, &cat))
            .collect();
        return Ok(json!({ "entries": entries, "meta": { "engine": "vision" } }));
    }

    let mut idx_opt = state.loot_index.read().clone();
    if idx_opt.is_none() {
        // Fallback load on demand if background startup loader hasn't finished yet.
        let data_dir = state.data_dir.clone();
        let loaded = tokio::task::spawn_blocking(move || {
            let npz_path = data_dir
                .join("loot_icon_index.npz")
                .exists()
                .then(|| data_dir.join("loot_icon_index.npz"))
                .or_else(|| crate::models::resolve_local_asset_path("assets/loot_bundle/loot_icon_index.npz"));
            npz_path.and_then(|p| LootIconIndex::load_npz(&p, None, None).ok().map(Arc::new))
        })
        .await
        .ok()
        .flatten();
        if let Some(ref l) = loaded {
            *state.loot_index.write() = Some(l.clone());
        }
        idx_opt = loaded;
    }
    let idx = idx_opt.unwrap_or_else(|| Arc::new(LootIconIndex::empty()));
    let min_conf = cfg.loot_min_confidence;
    let cat_for_block = cat.clone();

    let (slots, meta) = tokio::task::spawn_blocking(move || -> Result<_, AppError> {
        let b64 = image_base64
            .split_once(',')
            .map(|(_, rest)| rest)
            .unwrap_or(&image_base64);
        let bytes = BASE64
            .decode(b64.trim())
            .map_err(|e| AppError::Parse(format!("Некорректный base64 изображения: {e}")))?;
        let img = BgrImage::from_encoded_bytes(&bytes)?;
        Ok(recognize_screenshot_local(&img, &idx, &cat_for_block, roi, min_conf, None))
    })
    .await
    .map_err(|e| AppError::Other(e.to_string()))??;

    let entries: Vec<Value> = slots
        .iter()
        .enumerate()
        .map(|(i, s)| detected_slot_to_fe(s, i, &cat))
        .collect();
    Ok(json!({ "entries": entries, "meta": meta }))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn valuate_loot_entries(
    state: State<'_, AppState>,
    entries: Vec<Value>,
    force_refresh: bool,
) -> Result<Value, AppError> {
    let rust_entries: Vec<LootEntry> = entries.iter().map(fe_to_loot_entry).collect();
    let (mode, region, comm) = {
        let cfg = state.config.read();
        (cfg.mode.clone(), cfg.region.clone(), cfg.commission_pct)
    };
    let cat = state.loot_catalog.read().clone();
    let evaluated = fetch_entries_prices(
        rust_entries,
        &cat,
        &state.vendor_cache,
        state.api.clone(),
        &mode,
        &region,
        comm,
        force_refresh,
    )
    .await;
    state.cache.save_if_dirty_async().await;
    let summary: LootSummary = summarize_loot(&evaluated, comm);
    let report = format_loot_report(&evaluated, &summary, comm);
    Ok(json!({
        "entries": evaluated.iter().map(loot_entry_to_fe).collect::<Vec<_>>(),
        "summary": loot_summary_to_fe(&summary, &evaluated),
        "report": report,
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn set_user_vendor_price(
    state: State<'_, AppState>,
    item_id: String,
    price: Option<f64>,
) -> Result<(), AppError> {
    state.vendor_cache.set_user_price(&item_id, price)
}

#[tauri::command(rename_all = "snake_case")]
pub fn search_loot_catalog(
    state: State<'_, AppState>,
    query: String,
    limit: Option<usize>,
) -> Result<Vec<Value>, AppError> {
    let lim = limit.unwrap_or(50).clamp(1, 200);
    Ok(state
        .loot_catalog
        .read()
        .search(&query, lim)
        .iter()
        .map(loot_item_to_fe)
        .collect())
}

#[tauri::command(rename_all = "snake_case")]
pub async fn download_loot_icons(
    app: AppHandle,
    state: State<'_, AppState>,
    rebuild_index: bool,
) -> Result<(), AppError> {
    let cat = state.loot_catalog.read().clone();
    let icons_dir = state.data_dir.join("icons");
    let npz_path = state.data_dir.join("loot_icon_index.npz");
    let app_clone = app.clone();

    let (downloaded, _total) = crate::loot_recognizer::LootIconIndex::download_missing_icons(
        &cat,
        &icons_dir,
        None,
        Some(move |done, total, dl| {
            let _ = app_clone.emit(
                "loot:icon_progress",
                json!({ "done": done, "total": total, "downloaded": dl, "stage": "download" }),
            );
        }),
    )
    .await;

    if rebuild_index {
        let _ = app.emit(
            "loot:icon_progress",
            json!({ "done": 0, "total": 1, "downloaded": downloaded, "stage": "indexing" }),
        );
        let idx = tokio::task::spawn_blocking(move || {
            LootIconIndex::build_or_load(&icons_dir, &npz_path, &cat, true, None)
        })
        .await
        .map_err(|e| AppError::Other(e.to_string()))?;
        *state.loot_index.write() = Some(Arc::new(idx));
        let _ = app.emit(
            "loot:icon_progress",
            json!({ "done": 1, "total": 1, "downloaded": downloaded, "stage": "done" }),
        );
    }
    Ok(())
}

// =============================================================================
// Updater Commands
// =============================================================================

#[tauri::command(rename_all = "snake_case")]
pub async fn check_updates() -> Result<Value, AppError> {
    let res = check_for_updates(APP_VERSION, GITHUB_REPO).await?;
    let latest = res.latest.as_ref();
    let changelog = format_releases_changelog(&res.releases);
    Ok(json!({
        "current_version": res.current_version,
        "has_update": res.has_update,
        "latest": res.latest,
        "releases": res.releases,
        "latest_version": latest.map(|r| r.version.as_str()).unwrap_or(""),
        "release_name": latest.map(|r| r.name.as_str()).unwrap_or(""),
        "changelog": changelog,
        "release_url": latest.map(|r| r.html_url.as_str()).unwrap_or(""),
        "asset_name": latest.and_then(|r| r.asset_name.as_deref()).unwrap_or(""),
        "asset_url": latest.and_then(|r| r.asset_url.as_deref()).unwrap_or(""),
        "asset_size": latest.and_then(|r| r.asset_size),
    }))
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_local_changelog() -> String {
    load_local_changelog()
}

#[tauri::command(rename_all = "snake_case")]
pub async fn download_and_apply_update(
    app: AppHandle,
    asset_url: String,
    asset_size: Option<u64>,
) -> Result<(), AppError> {
    let dest: PathBuf = std::env::temp_dir()
        .join(format!("stalzone_update_{}", std::process::id()))
        .join("STALZONE-Auction-Monitor.exe");
    let app_clone = app.clone();
    let downloaded = download_release_asset(&asset_url, &dest, asset_size, move |done, total| {
        let _ = app_clone.emit(
            "updater:progress",
            json!({ "downloaded": done, "total": total }),
        );
    })
    .await?;
    apply_windows_exe_update(&downloaded)?;
    app.exit(0);
    Ok(())
}

// =============================================================================
// Hideout Craft Profit Monitor Commands
// =============================================================================

fn build_hideout_state_json(state: &AppState, batch: u32) -> Value {
    let hc = state.hideout_catalog.read();
    let prefs = state.hideout_prefs.read();
    let snaps = state.hideout_snapshots.read();
    let comm = state.config.read().commission_pct;
    let last_scan = *state.hideout_last_scan.read();

    let evals = evaluate_all_recipes(
        &hc,
        &snaps,
        &EvalParams {
            commission_pct: comm,
            energy_price_per_1k: prefs.energy_price_per_1k,
            sell_basis: &prefs.sell_basis,
            buy_basis: &prefs.buy_basis,
            use_recursive_craft: prefs.use_recursive_craft,
            manual_prices: &prefs.manual_prices,
            batch: batch.max(1),
        },
    );

    json!({
        "recipes": hc.recipes,
        "categories_ru": hc.categories_ru,
        "prefs": *prefs,
        "evaluations": evals,
        "cached_items_count": snaps.len(),
        "last_scan_ts": last_scan,
    })
}

#[tauri::command(rename_all = "snake_case")]
pub fn get_hideout_state(
    state: State<'_, AppState>,
    batch: Option<u32>,
) -> Result<Value, AppError> {
    Ok(build_hideout_state_json(&state, batch.unwrap_or(1)))
}

#[tauri::command(rename_all = "snake_case")]
pub fn save_hideout_prefs(
    state: State<'_, AppState>,
    prefs: HideoutPrefs,
    batch: Option<u32>,
) -> Result<Value, AppError> {
    let path = state.data_dir.join("hideout_prefs.json");
    persist_hideout_prefs(&path, &prefs);
    *state.hideout_prefs.write() = prefs;
    Ok(build_hideout_state_json(&state, batch.unwrap_or(1)))
}

#[tauri::command(rename_all = "snake_case")]
pub fn recalc_hideout(
    state: State<'_, AppState>,
    batch: Option<u32>,
) -> Result<Value, AppError> {
    Ok(build_hideout_state_json(&state, batch.unwrap_or(1)))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn fetch_hideout_prices(
    app: AppHandle,
    state: State<'_, AppState>,
    recipe_ids: Vec<String>,
    force_refresh: Option<bool>,
    use_recursive_craft: Option<bool>,
    batch: Option<u32>,
) -> Result<Value, AppError> {
    let inc_sub = use_recursive_craft.unwrap_or_else(|| state.hideout_prefs.read().use_recursive_craft);
    let item_ids = {
        let hc = state.hideout_catalog.read();
        hc.collect_tradable_item_ids(&recipe_ids, inc_sub)
    };
    if item_ids.is_empty() {
        return Ok(build_hideout_state_json(&state, batch.unwrap_or(1)));
    }

    let (mode, region) = {
        let cfg = state.config.read();
        (cfg.mode.clone(), cfg.region.clone())
    };

    let my_gen = state.hideout_scan_gen.fetch_add(1, Ordering::AcqRel) + 1;
    let token = CancellationToken::new();
    {
        let mut guard = state.hideout_cancel.write();
        if let Some((_, prev)) = guard.take() {
            prev.cancel();
        }
        *guard = Some((my_gen, token.clone()));
    }

    let app_clone = app.clone();
    let last_emit = Arc::new(parking_lot::Mutex::new(
        std::time::Instant::now() - std::time::Duration::from_secs(1),
    ));
    let fetched = fetch_hideout_market_data(
        item_ids,
        state.api.clone(),
        state.cache.clone(),
        &mode,
        &region,
        force_refresh.unwrap_or(true),
        Some(token),
        move |done, total| {
            let mut le = last_emit.lock();
            if done >= total || le.elapsed() >= std::time::Duration::from_millis(100) {
                *le = std::time::Instant::now();
                let _ = app_clone.emit(
                    "hideout:progress",
                    json!({ "done": done, "total": total }),
                );
            }
        },
    )
    .await;

    {
        let mut guard = state.hideout_cancel.write();
        if guard.as_ref().map(|(g, _)| *g == my_gen).unwrap_or(false) {
            *guard = None;
        }
    }

    {
        let mut snaps = state.hideout_snapshots.write();
        for (k, v) in fetched {
            snaps.insert(k, v);
        }
    }
    *state.hideout_last_scan.write() = chrono::Utc::now().timestamp() as f64;
    state.cache.save_if_dirty_async().await;

    Ok(build_hideout_state_json(&state, batch.unwrap_or(1)))
}

#[tauri::command(rename_all = "snake_case")]
pub fn stop_hideout_scan(state: State<'_, AppState>) -> Result<(), AppError> {
    if let Some((_, tok)) = state.hideout_cancel.write().take() {
        tok.cancel();
    }
    Ok(())
}

#[tauri::command(rename_all = "snake_case")]
pub async fn reload_hideout_recipes(
    state: State<'_, AppState>,
    batch: Option<u32>,
) -> Result<Value, AppError> {
    let data_dir = state.data_dir.clone();
    let catalog = state.catalog.clone();
    let new_cat = download_hideout_recipes(&data_dir, &catalog)
        .await
        .map_err(AppError::Other)?;
    *state.hideout_catalog.write() = new_cat;
    Ok(build_hideout_state_json(&state, batch.unwrap_or(1)))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn pick_custom_sound_file(app: tauri::AppHandle) -> Result<Option<String>, AppError> {
    use tauri_plugin_dialog::DialogExt;
    let (tx, rx) = tokio::sync::oneshot::channel();
    app.dialog()
        .file()
        .add_filter("Аудио", &["wav", "mp3", "ogg", "m4a"])
        .pick_file(move |fp| {
            let _ = tx.send(fp.and_then(|p| p.into_path().ok()).map(|p| p.to_string_lossy().to_string()));
        });
    Ok(rx.await.unwrap_or(None))
}

#[tauri::command(rename_all = "snake_case")]
pub fn read_audio_data_url(path: String) -> Result<String, AppError> {
    use base64::Engine;
    let trimmed = path.trim();
    if trimmed.is_empty() {
        return Err(AppError::Other("Путь к аудиофайлу не указан".to_string()));
    }
    let p = std::path::Path::new(trimmed);
    let ext = p
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let mime = match ext.as_str() {
        "wav" => "audio/wav",
        "mp3" => "audio/mpeg",
        "ogg" => "audio/ogg",
        "m4a" => "audio/mp4",
        _ => return Err(AppError::Other("Поддерживаются только .wav, .mp3, .ogg, .m4a".to_string())),
    };
    let meta = std::fs::metadata(p).map_err(|e| AppError::Other(e.to_string()))?;
    if meta.len() > 8 * 1024 * 1024 {
        return Err(AppError::Other("Аудиофайл слишком большой (макс. 8 МБ)".to_string()));
    }
    let bytes = std::fs::read(p).map_err(|e| AppError::Other(e.to_string()))?;
    let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
    Ok(format!("data:{mime};base64,{b64}"))
}
