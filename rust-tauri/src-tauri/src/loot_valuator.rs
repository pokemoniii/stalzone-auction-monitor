//! Loot valuation, auction vs NPC fence sell-channel advisor, and report formatting.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

use chrono::{Duration as ChronoDuration, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::api_client::StalzoneApiClient;
use crate::loot_catalog::{
    get_buyout_table_price, LootCatalog, LootItemInfo, VendorPriceCache,
};
use crate::models::{fmt_rub, parse_iso_dt};

pub const SELL_AUCTION: &str = "auction";
pub const SELL_FENCE: &str = "fence";
pub const SELL_PERSONAL: &str = "personal";
pub const SELL_UNKNOWN: &str = "unknown";

pub fn sell_label(channel: &str) -> &'static str {
    match channel {
        SELL_AUCTION => "🏛 Аукцион",
        SELL_FENCE => "🏪 Скупщик",
        SELL_PERSONAL => "🔒 Личный / Бартер",
        _ => "❓ Уточнить",
    }
}

pub fn quality_short_name(qlt: i32) -> &'static str {
    match qlt {
        0 => "Обычн.",
        1 => "Необычн.",
        2 => "Особый",
        3 => "Редкий",
        4 => "Искл.",
        5 => "Лег.",
        _ => "Обычн.",
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct LootEntry {
    #[serde(default)]
    pub entry_id: String,
    #[serde(default)]
    pub item_id: String,
    #[serde(default)]
    pub name_ru: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub category_ru: String,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default = "default_one")]
    pub amount: i32,
    #[serde(default)]
    pub qlt: i32,
    #[serde(default)]
    pub ptn: i32,
    #[serde(default = "default_confidence")]
    pub confidence: f64,
    #[serde(default)]
    pub cell_rect: Option<(i32, i32, i32, i32)>,
    #[serde(default)]
    pub candidates: Vec<(String, f64)>,
    #[serde(default)]
    pub amount_uncertain: bool,
    #[serde(default)]
    pub is_manual: bool,
    #[serde(default)]
    pub is_unrecognized: bool,
    #[serde(default = "default_true")]
    pub is_auctionable: bool,
    #[serde(default)]
    pub is_personal: bool,
    #[serde(default)]
    pub vendor_unit: Option<f64>,
    #[serde(default)]
    pub weight_unit: Option<f64>,
    #[serde(default)]
    pub auction_gross_unit: Option<f64>,
    #[serde(default)]
    pub auction_net_unit: Option<f64>,
    #[serde(default)]
    pub auction_source: String,
    #[serde(default)]
    pub sales_24h: i64,
    #[serde(default)]
    pub sales_72h: i64,
    #[serde(default = "default_sell_channel")]
    pub sell_channel: String,
    #[serde(default)]
    pub sell_reason: String,
    #[serde(default)]
    pub best_unit: f64,
    #[serde(default)]
    pub best_total: f64,
    #[serde(default)]
    pub price_loading: bool,
}

fn default_color() -> String {
    "DEFAULT".to_string()
}

fn default_one() -> i32 {
    1
}

fn default_confidence() -> f64 {
    1.0
}

fn default_true() -> bool {
    true
}

fn default_sell_channel() -> String {
    SELL_UNKNOWN.to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct LootSummary {
    pub total_value: f64,
    pub auction_net_total: f64,
    pub auction_gross_total: f64,
    pub auction_commission_total: f64,
    pub auction_count: usize,
    pub fence_total: f64,
    pub fence_count: usize,
    pub other_count: usize,
    pub total_positions: usize,
    pub total_units: i64,
    pub total_weight: f64,
    pub auction_gain_vs_fence: f64,
}

/// Compute auction net price, optimal sell channel, and total value for one loot entry.
pub fn evaluate_loot_entry(entry: &mut LootEntry, commission_pct: f64) {
    let comm = commission_pct.clamp(0.0, 50.0);
    let amt = entry.amount.max(1);
    entry.amount = amt;
    let amt_f = amt as f64;

    entry.auction_net_unit = match entry.auction_gross_unit {
        Some(g) if g > 0.0 && g.is_finite() => Some(g * (1.0 - comm / 100.0)),
        _ => None,
    };

    let vendor = entry.vendor_unit.filter(|&v| v > 0.0 && v.is_finite());
    let auc_net = entry.auction_net_unit;

    if entry.is_unrecognized {
        if let Some(v) = vendor {
            entry.sell_channel = SELL_FENCE.to_string();
            entry.sell_reason = "Предмет не из открытой базы — указана цена Скупщика".to_string();
            entry.best_unit = v;
        } else {
            entry.sell_channel = SELL_UNKNOWN.to_string();
            entry.sell_reason =
                "Нет в открытой базе EXBO (хлам для Скупщика) — введите цену вручную или замените (✎)"
                    .to_string();
            entry.best_unit = 0.0;
        }
    } else if entry.category == "trash" {
        entry.sell_channel = SELL_FENCE.to_string();
        if let Some(v) = vendor {
            entry.sell_reason = "Хлам со спотов — сдать Скупщику".to_string();
            entry.best_unit = v;
        } else {
            entry.sell_reason =
                "Хлам со спотов — сдать Скупщику (впишите цену из игры 1 раз, она запомнится)"
                    .to_string();
            entry.best_unit = 0.0;
        }
    } else if entry.category == "barter" && !entry.is_auctionable {
        if let Some(v) = vendor {
            entry.sell_channel = SELL_FENCE.to_string();
            entry.sell_reason = "Ресурс со спотов — указана цена Скупщика".to_string();
            entry.best_unit = v;
        } else {
            entry.sell_channel = SELL_PERSONAL.to_string();
            entry.sell_reason = "Бартерный ресурс со спотов — оставить на бартер".to_string();
            entry.best_unit = 0.0;
        }
    } else if entry.is_personal {
        if let Some(v) = vendor {
            entry.sell_channel = SELL_FENCE.to_string();
            entry.sell_reason =
                "Личный предмет (не на аукцион) — можно сдать Скупщику".to_string();
            entry.best_unit = v;
        } else {
            entry.sell_channel = SELL_PERSONAL.to_string();
            entry.sell_reason = "Личный / бартерный предмет — не продаётся".to_string();
            entry.best_unit = 0.0;
        }
    } else if !entry.is_auctionable {
        if let Some(v) = vendor {
            entry.sell_channel = SELL_FENCE.to_string();
            entry.sell_reason = "Не торгуется на аукционе — сдать Скупщику".to_string();
            entry.best_unit = v;
        } else {
            entry.sell_channel = SELL_PERSONAL.to_string();
            entry.sell_reason =
                "Нет на аукционе и нет базовой цены — оставить для бартера/крафта".to_string();
            entry.best_unit = 0.0;
        }
    } else if let Some(an) = auc_net {
        if let Some(v) = vendor {
            let diff_total = (an - v) * amt_f;
            if v >= an {
                entry.sell_channel = SELL_FENCE.to_string();
                entry.sell_reason =
                    format!("Скупщик платит больше аукциона (после комиссии {comm:.0}%)");
                entry.best_unit = v;
            } else if entry.sales_24h == 0
                && entry.sales_72h == 0
                && (an <= v * 1.12 || diff_total < 3000.0)
            {
                entry.sell_channel = SELL_FENCE.to_string();
                entry.sell_reason =
                    "Почти нет спроса на аукционе — проще сдать Скупщику".to_string();
                entry.best_unit = v;
            } else {
                entry.sell_channel = SELL_AUCTION.to_string();
                entry.sell_reason = format!(
                    "Выгоднее Скупщика на +{} ₽ (после комиссии {comm:.0}%)",
                    fmt_rub(diff_total)
                );
                entry.best_unit = an;
            }
        } else {
            entry.sell_channel = SELL_AUCTION.to_string();
            entry.sell_reason = format!("Продавать на аукционе (комиссия {comm:.0}%)");
            entry.best_unit = an;
        }
    } else if let Some(v) = vendor {
        entry.sell_channel = SELL_FENCE.to_string();
        entry.sell_reason = "Нет актуальных цен/спроса на аукционе — сдать Скупщику".to_string();
        entry.best_unit = v;
    } else {
        entry.sell_channel = SELL_UNKNOWN.to_string();
        entry.sell_reason = "Нет данных о цене — проверьте рынок вручную".to_string();
        entry.best_unit = 0.0;
    }

    entry.best_total = entry.best_unit * amt_f;
}

// =============================================================================
// Auction Price Helpers (self-contained)
// =============================================================================

#[inline]
fn tier_key(additional: Option<&Value>) -> (i32, i32) {
    let Some(obj) = additional.and_then(Value::as_object) else {
        return (0, 0);
    };
    let qlt = obj
        .get("qlt")
        .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
        .unwrap_or(0) as i32;
    let ptn = obj
        .get("ptn")
        .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
        .unwrap_or(0) as i32;
    (qlt, ptn)
}

fn value_to_pos_f64(v: Option<&Value>) -> Option<f64> {
    let f = match v {
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => s.trim().parse::<f64>().ok(),
        _ => None,
    }?;
    if f > 0.0 && f.is_finite() {
        Some(f)
    } else {
        None
    }
}

fn value_to_pos_i64(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => n.as_i64().unwrap_or(1),
        Some(Value::String(s)) => s.trim().parse::<i64>().unwrap_or(1),
        _ => 1,
    }
    .max(1)
}

fn median_sorted(vals: &mut [f64]) -> Option<f64> {
    if vals.is_empty() {
        return None;
    }
    vals.sort_unstable_by(|a, b| a.total_cmp(b));
    let mid = vals.len() / 2;
    if vals.len() % 2 == 1 {
        Some(vals[mid])
    } else {
        Some(0.5 * (vals[mid - 1] + vals[mid]))
    }
}

fn compute_tier_medians(history_prices: &[Value]) -> HashMap<(i32, i32), f64> {
    let mut buckets: HashMap<(i32, i32), Vec<f64>> = HashMap::new();
    for entry in history_prices {
        let Some(price) = value_to_pos_f64(entry.get("price")) else {
            continue;
        };
        let amount = value_to_pos_i64(entry.get("amount")) as f64;
        let unit = price / amount;
        if unit > 0.0 && unit.is_finite() {
            let tk = tier_key(entry.get("additional"));
            buckets.entry(tk).or_default().push(unit);
        }
    }
    let mut out = HashMap::with_capacity(buckets.len());
    for (tk, mut vals) in buckets {
        if let Some(p50) = median_sorted(&mut vals) {
            out.insert(tk, p50);
        }
    }
    out
}

fn min_buyout_unit_from_lots(
    lots: &[Value],
    only_tier: Option<(i32, i32)>,
) -> Option<f64> {
    let now = Utc::now();
    let mut min_unit: Option<f64> = None;
    for lot in lots {
        let Some(buyout) = value_to_pos_f64(lot.get("buyoutPrice")) else {
            continue;
        };
        if let Some(end_str) = lot.get("endTime").and_then(Value::as_str) {
            if let Some(end_dt) = parse_iso_dt(end_str) {
                if end_dt <= now {
                    continue;
                }
            }
        }
        if let Some(target) = only_tier {
            if tier_key(lot.get("additional")) != target {
                continue;
            }
        }
        let amount = value_to_pos_i64(lot.get("amount")) as f64;
        let unit = buyout / amount;
        if unit > 0.0 && unit.is_finite() {
            min_unit = Some(match min_unit {
                Some(cur) => cur.min(unit),
                None => unit,
            });
        }
    }
    min_unit
}

/// Return `(gross_unit_price, source, sales_24h, sales_72h)` for a specific item tier.
pub fn compute_auction_unit_price(
    category: &str,
    qlt: i32,
    ptn: i32,
    history_prices: &[Value],
    lots: &[Value],
) -> (Option<f64>, String, i64, i64) {
    let target_tier = if category == "artefact" {
        (qlt, ptn)
    } else if ptn > 0 {
        (0, ptn)
    } else {
        (0, 0)
    };
    let filter_tier = category == "artefact" || ptn > 0;

    let tier_medians = compute_tier_medians(history_prices);
    let mut hist_median = tier_medians.get(&target_tier).copied();
    if hist_median.is_none() && category != "artefact" && ptn > 0 {
        let mut ptn_vals: Vec<f64> = history_prices
            .iter()
            .filter_map(|e| {
                let p = value_to_pos_f64(e.get("price"))?;
                let (_q, ep) = tier_key(e.get("additional"));
                if ep != ptn {
                    return None;
                }
                let amt = e
                    .get("amount")
                    .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
                    .unwrap_or(1)
                    .max(1) as f64;
                Some(p / amt)
            })
            .collect();
        if !ptn_vals.is_empty() {
            ptn_vals.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let mid = ptn_vals.len() / 2;
            hist_median = Some(if ptn_vals.len() % 2 == 1 {
                ptn_vals[mid]
            } else {
                (ptn_vals[mid - 1] + ptn_vals[mid]) * 0.5
            });
        }
    }
    if hist_median.is_none() && category != "artefact" && target_tier != (0, 0) {
        hist_median = tier_medians.get(&(0, 0)).copied();
    }

    let min_lot_unit = min_buyout_unit_from_lots(
        lots,
        if filter_tier { Some(target_tier) } else { None },
    );

    let now = Utc::now();
    let cutoff_24h = now - ChronoDuration::hours(24);
    let cutoff_72h = now - ChronoDuration::hours(72);

    let mut total_24h = 0i64;
    let mut by_tier_24h: HashMap<(i32, i32), i64> = HashMap::new();
    let mut sales_72h = 0i64;

    for h_entry in history_prices {
        if value_to_pos_f64(h_entry.get("price")).is_none() {
            continue;
        }
        let tk = tier_key(h_entry.get("additional"));
        let Some(dt) = h_entry.get("time").and_then(Value::as_str).and_then(parse_iso_dt) else {
            continue;
        };
        if dt >= cutoff_24h {
            total_24h += 1;
            *by_tier_24h.entry(tk).or_insert(0) += 1;
        }
        if dt >= cutoff_72h && (!filter_tier || tk == target_tier) {
            sales_72h += 1;
        }
    }

    let sales_24h = if category == "artefact" {
        by_tier_24h.get(&target_tier).copied().unwrap_or(0)
    } else if ptn > 0 {
        by_tier_24h
            .iter()
            .filter(|(&(_q, p), _)| p == target_tier.1)
            .map(|(_, &cnt)| cnt)
            .sum()
    } else {
        total_24h
    };

    let (gross_unit, source) = match (hist_median, min_lot_unit) {
        (Some(hm), Some(ml)) => {
            if ml >= hm * 0.55 {
                let g = hm.min(ml);
                let src = if ml < hm { "рынок/лоты" } else { "рынок" };
                (Some(g), src.to_string())
            } else {
                (Some(hm), "рынок".to_string())
            }
        }
        (Some(hm), None) => (Some(hm), "рынок".to_string()),
        (None, Some(ml)) => (Some(ml), "лоты".to_string()),
        (None, None) => (None, String::new()),
    };

    (gross_unit, source, sales_24h, sales_72h)
}

/// Aggregate totals, channel breakdown, weight, and auction advantage vs fence.
pub fn summarize_loot(entries: &[LootEntry], commission_pct: f64) -> LootSummary {
    let comm = commission_pct.clamp(0.0, 50.0);
    let mut auc_net = 0.0;
    let mut auc_gross = 0.0;
    let mut auc_cnt = 0usize;
    let mut fence_tot = 0.0;
    let mut fence_cnt = 0usize;
    let mut other_cnt = 0usize;
    let mut total_units = 0i64;
    let mut total_weight = 0.0;
    let mut gain_vs_fence = 0.0;

    for e in entries {
        let amt = e.amount.max(1) as i64;
        let amt_f = amt as f64;
        total_units += amt;
        if let Some(w) = e.weight_unit {
            if w > 0.0 && w.is_finite() {
                total_weight += w * amt_f;
            }
        }
        match e.sell_channel.as_str() {
            SELL_AUCTION => {
                auc_cnt += 1;
                auc_net += e.best_total;
                if let Some(g) = e.auction_gross_unit {
                    if g > 0.0 && g.is_finite() {
                        auc_gross += g * amt_f;
                    } else {
                        let denom = (1.0 - comm / 100.0).max(0.01);
                        auc_gross += e.best_total / denom;
                    }
                } else {
                    let denom = (1.0 - comm / 100.0).max(0.01);
                    auc_gross += e.best_total / denom;
                }
                if let Some(v) = e.vendor_unit {
                    if v > 0.0 && v.is_finite() {
                        gain_vs_fence += (e.best_total - v * amt_f).max(0.0);
                    }
                }
            }
            SELL_FENCE => {
                fence_cnt += 1;
                fence_tot += e.best_total;
            }
            _ => {
                other_cnt += 1;
            }
        }
    }

    LootSummary {
        total_value: auc_net + fence_tot,
        auction_net_total: auc_net,
        auction_gross_total: auc_gross,
        auction_commission_total: (auc_gross - auc_net).max(0.0),
        auction_count: auc_cnt,
        fence_total: fence_tot,
        fence_count: fence_cnt,
        other_count: other_cnt,
        total_positions: entries.len(),
        total_units,
        total_weight,
        auction_gain_vs_fence: gain_vs_fence,
    }
}

pub fn format_entry_variant_label(entry: &LootEntry) -> String {
    if entry.category == "artefact" {
        let q_name = quality_short_name(entry.qlt);
        if entry.ptn > 0 {
            format!("{q_name} +{}", entry.ptn)
        } else {
            q_name.to_string()
        }
    } else if entry.ptn > 0 {
        format!("+{}", entry.ptn)
    } else {
        String::new()
    }
}

/// Build human-readable Russian summary grouped by sell channel for clipboard sharing.
pub fn format_loot_report(
    entries: &[LootEntry],
    summary: &LootSummary,
    commission_pct: f64,
) -> String {
    struct GroupRow {
        name: String,
        variant: String,
        amount: i64,
        total: f64,
        channel: String,
    }

    let mut grouped: BTreeMap<(String, String, i32, i32), GroupRow> = BTreeMap::new();
    for e in entries {
        let key = (e.sell_channel.clone(), e.item_id.clone(), e.qlt, e.ptn);
        let row = grouped.entry(key).or_insert_with(|| GroupRow {
            name: e.name_ru.clone(),
            variant: format_entry_variant_label(e),
            amount: 0,
            total: 0.0,
            channel: e.sell_channel.clone(),
        });
        row.amount += e.amount.max(1) as i64;
        row.total += e.best_total;
    }

    let mut lines = vec![
        format!(
            "Оценка лута: {} ₽ (позиций: {}, шт: {}, вес: {:.1} кг)",
            fmt_rub(summary.total_value),
            summary.total_positions,
            summary.total_units,
            summary.total_weight
        ),
        String::new(),
    ];

    let sections = [
        (
            SELL_AUCTION,
            format!(
                "🏛 На аукцион (чистыми, комиссия {commission_pct:.0}%): {} ₽",
                fmt_rub(summary.auction_net_total)
            ),
        ),
        (
            SELL_FENCE,
            format!("🏪 Скупщику (NPC): {} ₽", fmt_rub(summary.fence_total)),
        ),
        (SELL_PERSONAL, "🔒 Личное / Бартер:".to_string()),
        (SELL_UNKNOWN, "❓ Уточнить цену:".to_string()),
    ];

    for (ch, title) in sections {
        let mut rows: Vec<&GroupRow> = grouped.values().filter(|r| r.channel == ch).collect();
        if rows.is_empty() {
            continue;
        }
        rows.sort_by(|a, b| b.total.total_cmp(&a.total));
        lines.push(title);
        for r in rows {
            let var = if r.variant.is_empty() {
                String::new()
            } else {
                format!(" [{}]", r.variant)
            };
            let tot = if r.total > 0.0 {
                format!(" — {} ₽", fmt_rub(r.total))
            } else {
                String::new()
            };
            lines.push(format!("  • {}{} ×{}{}", r.name, var, r.amount, tot));
        }
        lines.push(String::new());
    }

    if summary.auction_gain_vs_fence > 0.0 {
        lines.push(format!(
            "Выгода аукциона над Скупщиком: +{} ₽",
            fmt_rub(summary.auction_gain_vs_fence)
        ));
    }

    lines.join("\n").trim().to_string()
}

/// Fetch NPC vendor and auction prices for all entries and update sell recommendations.
pub async fn fetch_entries_prices(
    mut entries: Vec<LootEntry>,
    loot_catalog: &LootCatalog,
    vendor_cache: &VendorPriceCache,
    api: Arc<StalzoneApiClient>,
    mode: &str,
    region: &str,
    commission_pct: f64,
    _force_refresh: bool,
) -> Vec<LootEntry> {
    let mut unique_ids = Vec::new();
    let mut seen = HashSet::new();
    for e in &entries {
        if !e.item_id.is_empty() && seen.insert(e.item_id.clone()) {
            unique_ids.push(e.item_id.clone());
        }
    }

    let catalog_items: Vec<LootItemInfo> = unique_ids
        .iter()
        .filter_map(|iid| loot_catalog.by_id.get(iid).cloned())
        .collect();
    let vendor_map = vendor_cache.fetch_missing(&catalog_items).await;

    let auc_ids: Vec<String> = unique_ids
        .iter()
        .filter(|iid| {
            loot_catalog
                .by_id
                .get(*iid)
                .map(|it| it.is_auctionable)
                .unwrap_or(false)
        })
        .cloned()
        .collect();

    let mut market_data: HashMap<String, (Vec<Value>, Vec<Value>)> = HashMap::new();
    if !auc_ids.is_empty() {
        let sem = Arc::new(tokio::sync::Semaphore::new(6));
        let mut handles = Vec::with_capacity(auc_ids.len());
        for iid in auc_ids {
            let api_c = api.clone();
            let reg = region.to_string();
            let permit_sem = sem.clone();
            handles.push(tokio::spawn(async move {
                let _permit = permit_sem.acquire().await.ok();
                let hist = match api_c.get_history(&reg, &iid, 200, 0, None).await {
                    Ok(v) => v
                        .get("prices")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default(),
                    Err(_) => Vec::new(),
                };
                let lots = match api_c.get_lots(&reg, &iid, 200, 0, None).await {
                    Ok(v) => v
                        .get("lots")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default(),
                    Err(_) => Vec::new(),
                };
                (iid, hist, lots)
            }));
        }
        for h in handles {
            if let Ok((iid, hist, lots)) = h.await {
                market_data.insert(iid, (hist, lots));
            }
        }
    }

    for e in &mut entries {
        if e.is_unrecognized || e.item_id.is_empty() {
            e.price_loading = false;
            evaluate_loot_entry(e, commission_pct);
            continue;
        }
        if let Some((bp, wt)) = vendor_map.get(&e.item_id) {
            if let Some(p) = bp {
                e.vendor_unit = Some(*p);
            }
            if let Some(w) = wt {
                e.weight_unit = Some(*w);
            }
        }

        let user_override = vendor_cache.get_user_price(&e.item_id);
        let buyout_p = get_buyout_table_price(&e.item_id, e.qlt);
        if user_override.is_none() {
            if let Some(bp) = buyout_p {
                if e.vendor_unit.map(|v| bp > v).unwrap_or(true) {
                    e.vendor_unit = Some(bp);
                }
            }
        }

        if mode == "demo" && buyout_p.is_some() {
            e.auction_gross_unit = None;
            e.auction_source.clear();
            e.sales_24h = 0;
            e.sales_72h = 0;
        } else if e.is_auctionable {
            if let Some((hist, lots)) = market_data.get(&e.item_id) {
                let (gross, src, s24, s72) =
                    compute_auction_unit_price(&e.category, e.qlt, e.ptn, hist, lots);
                e.auction_gross_unit = gross;
                e.auction_source = src;
                e.sales_24h = s24;
                e.sales_72h = s72;
            }
        } else {
            e.auction_gross_unit = None;
            e.auction_source.clear();
            e.sales_24h = 0;
            e.sales_72h = 0;
        }

        e.price_loading = false;
        evaluate_loot_entry(e, commission_pct);
    }

    entries
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_entry(item_id: &str, category: &str) -> LootEntry {
        LootEntry {
            entry_id: "e1".into(),
            item_id: item_id.into(),
            name_ru: "Тестовый предмет".into(),
            category: category.into(),
            category_ru: String::new(),
            color: "DEFAULT".into(),
            amount: 1,
            qlt: 0,
            ptn: 0,
            confidence: 1.0,
            cell_rect: None,
            candidates: Vec::new(),
            amount_uncertain: false,
            is_manual: false,
            is_unrecognized: false,
            is_auctionable: true,
            is_personal: false,
            vendor_unit: None,
            weight_unit: None,
            auction_gross_unit: None,
            auction_net_unit: None,
            auction_source: String::new(),
            sales_24h: 0,
            sales_72h: 0,
            sell_channel: SELL_UNKNOWN.into(),
            sell_reason: String::new(),
            best_unit: 0.0,
            best_total: 0.0,
            price_loading: false,
        }
    }

    #[test]
    fn test_evaluate_channels_and_low_demand_fallback() {
        // Unrecognized without vendor -> unknown
        let mut e_unk = sample_entry("", "other");
        e_unk.is_unrecognized = true;
        evaluate_loot_entry(&mut e_unk, 5.0);
        assert_eq!(e_unk.sell_channel, SELL_UNKNOWN);

        // Trash always goes to fence
        let mut e_trash = sample_entry("t1", "trash");
        e_trash.vendor_unit = Some(500.0);
        e_trash.auction_gross_unit = Some(9000.0);
        e_trash.amount = 3;
        evaluate_loot_entry(&mut e_trash, 5.0);
        assert_eq!(e_trash.sell_channel, SELL_FENCE);
        assert!((e_trash.best_total - 1500.0).abs() < 1e-6);

        // Personal without vendor -> personal
        let mut e_pers = sample_entry("p1", "misc");
        e_pers.is_personal = true;
        evaluate_loot_entry(&mut e_pers, 5.0);
        assert_eq!(e_pers.sell_channel, SELL_PERSONAL);

        // Low-demand fence fallback: sales_24h == 0 && sales_72h == 0 && diff_total < 3000
        let mut e_low = sample_entry("a1", "misc");
        e_low.vendor_unit = Some(1000.0);
        e_low.auction_gross_unit = Some(1500.0); // net 1425, diff 425 < 3000
        e_low.sales_24h = 0;
        e_low.sales_72h = 0;
        evaluate_loot_entry(&mut e_low, 5.0);
        assert_eq!(e_low.sell_channel, SELL_FENCE);

        // With demand, auction wins
        e_low.sales_24h = 5;
        evaluate_loot_entry(&mut e_low, 5.0);
        assert_eq!(e_low.sell_channel, SELL_AUCTION);
        assert!((e_low.best_unit - 1425.0).abs() < 1e-6);
    }

    #[test]
    fn test_compute_auction_unit_price_median_guard_and_upgrade_fallback() {
        let now_iso = Utc::now().to_rfc3339();
        let hist = vec![
            json!({"price": 10000, "amount": 1, "time": now_iso, "additional": {"qlt": 0, "ptn": 0}}),
            json!({"price": 10000, "amount": 1, "time": now_iso, "additional": {"qlt": 0, "ptn": 0}}),
            json!({"price": 12000, "amount": 1, "time": now_iso, "additional": {"qlt": 1, "ptn": 5}}),
        ];
        // Bait lot below 0.55x median (4000 < 5500) must be ignored
        let future = (Utc::now() + ChronoDuration::hours(10)).to_rfc3339();
        let lots_bait = vec![
            json!({"buyoutPrice": 4000, "amount": 1, "endTime": future, "additional": {"qlt": 0, "ptn": 0}}),
        ];
        let (gross, src, s24, _s72) =
            compute_auction_unit_price("misc", 0, 0, &hist, &lots_bait);
        assert_eq!(gross, Some(10000.0));
        assert_eq!(src, "рынок");
        assert_eq!(s24, 3);

        // Reasonable undercut lot (8000 >= 5500) is used
        let lots_ok = vec![
            json!({"buyoutPrice": 8000, "amount": 1, "endTime": future, "additional": {"qlt": 0, "ptn": 0}}),
        ];
        let (gross2, src2, _, _) =
            compute_auction_unit_price("misc", 0, 0, &hist, &lots_ok);
        assert_eq!(gross2, Some(8000.0));
        assert_eq!(src2, "рынок/лоты");

        // Upgraded non-artefact sales_24h sums across any qlt with matching ptn
        let (gross3, _, s24_up, _) =
            compute_auction_unit_price("weapon", 0, 5, &hist, &[]);
        assert_eq!(gross3, Some(12000.0));
        assert_eq!(s24_up, 1);
    }

    #[test]
    fn test_summarize_loot_and_report() {
        let mut e1 = sample_entry("40vn", "misc");
        e1.name_ru = "Аммиак".into();
        e1.amount = 2;
        e1.weight_unit = Some(0.5);
        e1.vendor_unit = Some(5000.0);
        e1.auction_gross_unit = Some(10000.0);
        e1.sales_24h = 10;
        evaluate_loot_entry(&mut e1, 5.0);

        let mut e2 = sample_entry("custom_bezoar", "trash");
        e2.name_ru = "Безоар".into();
        e2.amount = 5;
        e2.weight_unit = Some(0.02);
        e2.vendor_unit = Some(80.0);
        evaluate_loot_entry(&mut e2, 5.0);

        let summary = summarize_loot(&[e1.clone(), e2.clone()], 5.0);
        assert_eq!(summary.auction_count, 1);
        assert_eq!(summary.fence_count, 1);
        assert!((summary.auction_net_total - 19000.0).abs() < 1e-6);
        assert!((summary.auction_commission_total - 1000.0).abs() < 1e-6);
        assert!((summary.fence_total - 400.0).abs() < 1e-6);
        assert!((summary.total_value - 19400.0).abs() < 1e-6);
        assert!((summary.auction_gain_vs_fence - 9000.0).abs() < 1e-6);
        assert!((summary.total_weight - 1.1).abs() < 1e-6);

        let report = format_loot_report(&[e1, e2], &summary, 5.0);
        assert!(report.contains("Аммиак ×2"));
        assert!(report.contains("Безоар ×5"));
        assert!(report.contains("19 400"));
    }
}
