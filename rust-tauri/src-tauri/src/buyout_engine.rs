use std::path::Path;
use std::sync::Arc;

use chrono::{DateTime, Duration as ChronoDuration, Utc};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use crate::analyzer::{
    compact_lots, compute_market_stats, compute_sales_24h, format_remaining_time, safe_f64,
    safe_i64, tier_key, DiskCache,
};
use crate::api_client::StalzoneApiClient;
use crate::catalog::{is_deep_qlt_scan_id, ItemCatalog};
use crate::models::{atomic_write_json, fmt_rub, parse_iso_dt, AppError};

pub const DISCOUNT_MODE_FROM_AUCTION: &str = "from_auction";
pub const DISCOUNT_MODE_NET_PROFIT: &str = "net_profit";

pub fn is_stackable_category(cat: &str) -> bool {
    matches!(cat, "misc" | "bullet" | "grenade" | "supply")
}

pub fn is_upgradable_category(cat: &str) -> bool {
    matches!(cat, "artefact" | "armor" | "weapon")
}

pub fn item_supports_quality(item_id: &str, category: &str) -> bool {
    category == "artefact" || is_deep_qlt_scan_id(item_id)
}

pub fn item_supports_upgrade(category: &str) -> bool {
    is_upgradable_category(category)
}

/// Always round a buyout offer DOWN so the buyer never overpays due to rounding.
pub fn floor_round_price(price: f64, rounding_mode: &str) -> f64 {
    if !price.is_finite() || price <= 0.0 {
        return 0.0;
    }
    if rounding_mode == "none" {
        return price.floor();
    }
    let step: f64 = if rounding_mode == "auto" {
        if price < 1_000.0 {
            10.0
        } else if price < 10_000.0 {
            100.0
        } else if price < 100_000.0 {
            500.0
        } else if price < 1_000_000.0 {
            5_000.0
        } else {
            10_000.0
        }
    } else {
        rounding_mode.parse::<i64>().unwrap_or(1).max(1) as f64
    };

    if price < step {
        price.floor()
    } else {
        (price / step).floor() * step
    }
}

pub fn format_chat_price(value: f64, compact: bool) -> String {
    let v = value.max(0.0);
    if !compact {
        return fmt_rub(v);
    }
    if v >= 1_000_000.0 {
        let m = v / 1_000_000.0;
        if (m - m.round()).abs() < 0.005 {
            format!("{}кк", m.round() as i64)
        } else if (m * 10.0 - (m * 10.0).round()).abs() < 0.05 {
            format!("{m:.1}кк")
        } else {
            format!("{m:.2}кк")
        }
    } else if v >= 1_000.0 {
        let k = v / 1_000.0;
        if (k - k.round()).abs() < 0.02 {
            format!("{}к", k.round() as i64)
        } else {
            format!("{k:.1}к")
        }
    } else {
        format!("{}", v.round() as i64)
    }
}

fn qlt_short_chat(qlt: i32) -> &'static str {
    match qlt {
        0 => "Обычн.",
        1 => "Необычн.",
        2 => "Особый",
        3 => "Редк.",
        4 => "Искл.",
        5 => "Лег.",
        _ => "Обычн.",
    }
}

const QLT_PARSE_TOKENS: &[(&str, i32)] = &[
    ("легендарный", 5),
    ("легендарн", 5),
    ("легенда", 5),
    ("лег", 5),
    ("исключительный", 4),
    ("исключительн", 4),
    ("искл", 4),
    ("редкий", 3),
    ("редк", 3),
    ("особый", 2),
    ("особ", 2),
    ("необычный", 1),
    ("необычн", 1),
    ("необ", 1),
    ("обычный", 0),
    ("обычн", 0),
];

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BuyoutItem {
    pub entry_id: String,
    pub item_id: String,
    pub name_ru: String,
    pub category: String,
    pub category_ru: String,
    pub color: String,
    pub amount: i64,
    pub qlt: i32,
    pub ptn: i32,
    pub discount_override_pct: Option<f64>,
    pub manual_ref_unit: Option<f64>,
    // Runtime computed fields
    pub is_stackable: bool,
    pub min_lot_unit: Option<f64>,
    pub min_lot_amount: i64,
    pub optimal_sell_unit: Option<f64>,
    pub median_sell_unit: Option<f64>,
    pub ref_source: String,
    pub stack_note: String,
    pub active_lots_count: usize,
    pub active_units_total: i64,
    pub sales_24h: i64,
    pub sales_72h: i64,
    pub effective_discount_pct: f64,
    pub buy_unit: Option<f64>,
    pub buy_total: Option<f64>,
    pub sell_gross_total: Option<f64>,
    pub sell_net_unit: Option<f64>,
    pub sell_net_total: Option<f64>,
    pub profit_unit: Option<f64>,
    pub profit_total: Option<f64>,
    pub roi_pct: Option<f64>,
    pub warning: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct BuyoutList {
    pub list_id: String,
    pub name: String,
    pub discount_pct: f64,
    pub discount_mode: String,
    pub rounding_mode: String,
    pub chat_prefix: String,
    pub chat_suffix: String,
    pub chat_compact: bool,
    pub items: Vec<BuyoutItem>,
}

impl Default for BuyoutList {
    fn default() -> Self {
        Self {
            list_id: Uuid::new_v4().simple().to_string()[..10].to_string(),
            name: "Список скупки".to_string(),
            discount_pct: 15.0,
            discount_mode: DISCOUNT_MODE_FROM_AUCTION.to_string(),
            rounding_mode: "auto".to_string(),
            chat_prefix: "Скупаю:".to_string(),
            chat_suffix: "в ЛС".to_string(),
            chat_compact: true,
            items: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct BuyoutSummary {
    pub total_positions: usize,
    pub priced_positions: usize,
    pub unpriced_positions: usize,
    pub total_units: i64,
    pub total_buy_cost: f64,
    pub total_sell_gross: f64,
    pub total_sell_net: f64,
    pub total_commission: f64,
    pub total_profit: f64,
    pub total_roi_pct: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BuyoutCalcResponse {
    pub list: BuyoutList,
    pub summary: BuyoutSummary,
    pub chat_spam: String,
    pub pm_offer: String,
}

#[derive(Debug, Clone)]
pub struct StackPriceAnalysis {
    pub is_stackable: bool,
    pub min_lot_unit: Option<f64>,
    pub min_lot_amount: i64,
    pub optimal_sell_unit: Option<f64>,
    pub median_sell_unit: Option<f64>,
    pub ref_source: String,
    pub stack_note: String,
    pub active_lots_count: usize,
    pub active_units_total: i64,
    pub sales_24h: i64,
    pub sales_72h: i64,
}

pub fn make_default_buyout_lists() -> Vec<BuyoutList> {
    vec![
        BuyoutList {
            list_id: "deal_default".to_string(),
            name: "🤝 Быстрая сделка".to_string(),
            ..Default::default()
        },
        BuyoutList {
            list_id: "chat_default".to_string(),
            name: "📢 Прайс в чат".to_string(),
            ..Default::default()
        },
    ]
}

pub fn load_buyout_lists(path: &Path) -> Vec<BuyoutList> {
    if let Ok(text) = std::fs::read_to_string(path) {
        if let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&text) {
            if let Some(arr) = root.get("lists").and_then(Value::as_array) {
                let parsed: Vec<BuyoutList> = arr
                    .iter()
                    .filter_map(|v| serde_json::from_value::<BuyoutList>(v.clone()).ok())
                    .collect();
                if !parsed.is_empty() {
                    return parsed;
                }
            }
        }
    }
    make_default_buyout_lists()
}

pub fn save_buyout_lists(path: &Path, lists: &[BuyoutList]) -> Result<(), AppError> {
    let persist_lists: Vec<Value> = lists
        .iter()
        .map(|bl| {
            let items: Vec<Value> = bl
                .items
                .iter()
                .map(|it| {
                    json!({
                        "entry_id": it.entry_id,
                        "item_id": it.item_id,
                        "name_ru": it.name_ru,
                        "category": it.category,
                        "category_ru": it.category_ru,
                        "color": it.color,
                        "amount": it.amount.max(1),
                        "qlt": it.qlt.clamp(0, 5),
                        "ptn": it.ptn.clamp(0, 15),
                        "discount_override_pct": it.discount_override_pct,
                        "manual_ref_unit": it.manual_ref_unit,
                    })
                })
                .collect();
            json!({
                "list_id": bl.list_id,
                "name": bl.name,
                "discount_pct": bl.discount_pct,
                "discount_mode": bl.discount_mode,
                "rounding_mode": bl.rounding_mode,
                "chat_prefix": bl.chat_prefix,
                "chat_suffix": bl.chat_suffix,
                "chat_compact": bl.chat_compact,
                "items": items,
            })
        })
        .collect();
    let payload = json!({ "version": 1, "lists": persist_lists });
    atomic_write_json(path, &payload, true)
}

fn lot_matches_target(lot: &Value, item_id: &str, category: &str, qlt: i32, ptn: i32) -> bool {
    let (l_qlt, l_ptn) = tier_key(lot.get("additional"));
    if item_supports_quality(item_id, category) {
        return l_qlt == qlt && l_ptn == ptn;
    }
    if item_supports_upgrade(category) || ptn > 0 {
        return l_ptn == ptn;
    }
    true
}

#[allow(clippy::too_many_arguments)]
pub fn analyze_auction_for_buyout(
    item_id: &str,
    category: &str,
    qlt: i32,
    ptn: i32,
    desired_amount: i64,
    history_prices: &[Value],
    active_lots: &[Value],
    now_utc: Option<DateTime<Utc>>,
) -> StackPriceAnalysis {
    let now = now_utc.unwrap_or_else(Utc::now);
    let qty = desired_amount.max(1);
    let target_tier = (
        if item_supports_quality(item_id, category) {
            qlt
        } else {
            0
        },
        if item_supports_upgrade(category) {
            ptn
        } else {
            0
        },
    );

    let stats = compute_market_stats(history_prices, Some(now));
    let median_sell_unit = if let Some(s) = stats.get(&target_tier) {
        Some(s.p50)
    } else if !item_supports_quality(item_id, category) && ptn == 0 {
        if let Some(s) = stats.get(&(0, 0)) {
            Some(s.p50)
        } else {
            stats.values().max_by_key(|s| s.count).map(|s| s.p50)
        }
    } else {
        None
    };

    let (total_24h, by_tier_24h, _, _) = compute_sales_24h(history_prices, Some(now), 200, false);
    let cutoff_72h = now - ChronoDuration::hours(72);
    let mut sales_72h = 0i64;
    for rec in history_prices {
        if safe_f64(rec.get("price"), 0.0) <= 0.0 {
            continue;
        }
        let Some(dt) = rec
            .get("time")
            .and_then(Value::as_str)
            .and_then(parse_iso_dt)
        else {
            continue;
        };
        if dt < cutoff_72h {
            continue;
        }
        let (r_qlt, r_ptn) = tier_key(rec.get("additional"));
        let matches = if item_supports_quality(item_id, category) {
            r_qlt == qlt && r_ptn == ptn
        } else if item_supports_upgrade(category) || ptn > 0 {
            r_ptn == ptn
        } else {
            true
        };
        if matches {
            sales_72h += 1;
        }
    }

    let sales_24h = if item_supports_quality(item_id, category) {
        by_tier_24h.get(&(qlt, ptn)).copied().unwrap_or(0)
    } else if item_supports_upgrade(category) || ptn > 0 {
        by_tier_24h
            .iter()
            .filter(|(&(_, p), _)| p == ptn)
            .map(|(_, &c)| c)
            .sum()
    } else {
        total_24h
    };

    let mut matched: Vec<(f64, i64, i64)> = Vec::new();
    for lot in active_lots {
        let end_time = lot.get("endTime").and_then(Value::as_str).unwrap_or("");
        if format_remaining_time(end_time, Some(now)) == "истёк" {
            continue;
        }
        let bo = safe_i64(lot.get("buyoutPrice"), 0);
        if bo <= 0 || !lot_matches_target(lot, item_id, category, qlt, ptn) {
            continue;
        }
        let amt = safe_i64(lot.get("amount"), 1).max(1);
        matched.push((bo as f64 / amt as f64, amt, bo));
    }

    matched.sort_by(|a, b| {
        a.0.partial_cmp(&b.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.1.cmp(&a.1))
    });

    let active_lots_count = matched.len();
    let active_units_total: i64 = matched.iter().map(|x| x.1).sum();
    let max_lot_amt = matched.iter().map(|x| x.1).max().unwrap_or(0);
    let is_stackable = is_stackable_category(category) || max_lot_amt > 1;

    if matched.is_empty() {
        return match median_sell_unit.filter(|&m| m > 0.0) {
            Some(med) => StackPriceAnalysis {
                is_stackable,
                min_lot_unit: None,
                min_lot_amount: 0,
                optimal_sell_unit: Some(med),
                median_sell_unit: Some(med),
                ref_source: "история".to_string(),
                stack_note: "Нет активных лотов — взята медиана продаж".to_string(),
                active_lots_count: 0,
                active_units_total: 0,
                sales_24h,
                sales_72h,
            },
            None => StackPriceAnalysis {
                is_stackable,
                min_lot_unit: None,
                min_lot_amount: 0,
                optimal_sell_unit: None,
                median_sell_unit: None,
                ref_source: "нет данных".to_string(),
                stack_note: "Нет лотов и истории продаж".to_string(),
                active_lots_count: 0,
                active_units_total: 0,
                sales_24h,
                sales_72h,
            },
        };
    }

    let (min_lot_unit, min_lot_amount, _) = matched[0];

    if !is_stackable {
        let mut opt = min_lot_unit;
        let mut src = "мин. лот".to_string();
        let mut note = format!("Мин. выкуп на ауке ({active_lots_count} лот.)");
        if let Some(med) = median_sell_unit.filter(|&m| m > 0.0) {
            if opt > med * 1.35 {
                opt = med;
                src = "медиана".to_string();
                note = format!(
                    "Мин. лот ({}) сильно выше рынка → взята медиана",
                    format_chat_price(min_lot_unit, true)
                );
            }
        }
        return StackPriceAnalysis {
            is_stackable: false,
            min_lot_unit: Some(min_lot_unit),
            min_lot_amount,
            optimal_sell_unit: Some(opt),
            median_sell_unit,
            ref_source: src,
            stack_note: note,
            active_lots_count,
            active_units_total,
            sales_24h,
            sales_72h,
        };
    }

    let mut amounts_sorted: Vec<i64> = matched.iter().map(|x| x.1).collect();
    amounts_sorted.sort_unstable();
    let median_lot_amt = amounts_sorted[amounts_sorted.len() / 2];

    let min_stack_threshold = if qty >= 10 {
        (qty / 4).min(median_lot_amt.max(10)).min(50).max(5)
    } else if median_lot_amt >= 5 {
        median_lot_amt.min(10)
    } else {
        1
    };

    let dust_cap = if qty >= 10 {
        ((qty as f64 * 0.15).ceil() as i64).min(50).max(3)
    } else if min_stack_threshold >= 5 {
        min_stack_threshold.min(15).max(3)
    } else {
        0
    };

    let mut chosen_idx = 0usize;
    let mut skipped_lots = 0usize;
    let mut skipped_units = 0i64;

    if dust_cap > 0 && active_units_total >= (dust_cap * 3).max(min_stack_threshold) {
        for (idx, &(_, l_amt, _)) in matched.iter().enumerate() {
            if l_amt >= min_stack_threshold {
                chosen_idx = idx;
                break;
            }
            if skipped_units + l_amt <= dust_cap && (idx + 1) < matched.len() {
                skipped_lots += 1;
                skipped_units += l_amt;
                chosen_idx = idx + 1;
            } else {
                chosen_idx = idx;
                break;
            }
        }
    }

    let (mut opt_unit, opt_lot_amt, _) = matched[chosen_idx];
    let (mut src, mut note) = if skipped_lots > 0 && opt_unit > min_lot_unit * 1.005 {
        (
            if min_stack_threshold > 1 {
                format!("стаки (≥{min_stack_threshold} шт)")
            } else {
                "стакан".to_string()
            },
            format!(
                "Отсеяно {skipped_lots} мелк. ({skipped_units} шт от {}); стак {opt_lot_amt} шт = {} · всего {active_units_total} шт",
                format_chat_price(min_lot_unit, true),
                format_chat_price(opt_unit, true)
            ),
        )
    } else {
        (
            if opt_lot_amt > 1 {
                "мин. стак".to_string()
            } else {
                "мин. лот".to_string()
            },
            format!(
                "Мин. лот: {opt_lot_amt} шт × {} · всего на ауке {active_units_total} шт",
                format_chat_price(opt_unit, true)
            ),
        )
    };

    if let Some(med) = median_sell_unit.filter(|&m| m > 0.0) {
        if opt_unit > med * 1.35 {
            note = format!(
                "Стакан ({}) выше рынка → взята медиана ({})",
                format_chat_price(opt_unit, true),
                format_chat_price(med, true)
            );
            opt_unit = med;
            src = "медиана".to_string();
        }
    }

    StackPriceAnalysis {
        is_stackable: true,
        min_lot_unit: Some(min_lot_unit),
        min_lot_amount,
        optimal_sell_unit: Some(opt_unit),
        median_sell_unit,
        ref_source: src,
        stack_note: note,
        active_lots_count,
        active_units_total,
        sales_24h,
        sales_72h,
    }
}

pub fn evaluate_buyout_item(
    item: &mut BuyoutItem,
    default_discount_pct: f64,
    discount_mode: &str,
    rounding_mode: &str,
    commission_pct: f64,
) {
    let comm = commission_pct.clamp(0.0, 50.0);
    let net_factor = 1.0 - comm / 100.0;
    let qty = item.amount.max(1);
    item.amount = qty;

    let disc = item
        .discount_override_pct
        .unwrap_or(default_discount_pct)
        .clamp(0.0, 80.0);
    item.effective_discount_pct = disc;

    let ref_unit = match item.manual_ref_unit.filter(|&v| v > 0.0) {
        Some(m) => {
            item.ref_source = "вручную".to_string();
            Some(m)
        }
        None => item.optimal_sell_unit.filter(|&v| v > 0.0),
    };

    let Some(ref_u) = ref_unit else {
        item.buy_unit = None;
        item.buy_total = None;
        item.sell_gross_total = None;
        item.sell_net_unit = None;
        item.sell_net_total = None;
        item.profit_unit = None;
        item.profit_total = None;
        item.roi_pct = None;
        item.warning = "Нет цены на аукционе".to_string();
        return;
    };

    let sell_net_unit = ref_u * net_factor;
    let raw_buy = if discount_mode == DISCOUNT_MODE_NET_PROFIT {
        sell_net_unit / (1.0 + disc / 100.0)
    } else {
        ref_u * (1.0 - disc / 100.0)
    };
    let mut buy_unit = floor_round_price(raw_buy, rounding_mode);
    if buy_unit <= 0.0 && raw_buy >= 1.0 {
        buy_unit = raw_buy.floor();
    }

    let buy_total = buy_unit * qty as f64;
    let sell_gross_total = ref_u * qty as f64;
    let sell_net_total = sell_net_unit * qty as f64;
    let profit_unit = sell_net_unit - buy_unit;
    let profit_total = profit_unit * qty as f64;
    let roi_pct = if buy_total > 0.0 {
        (profit_total / buy_total) * 100.0
    } else {
        0.0
    };

    item.buy_unit = Some(buy_unit);
    item.buy_total = Some(buy_total);
    item.sell_gross_total = Some(sell_gross_total);
    item.sell_net_unit = Some(sell_net_unit);
    item.sell_net_total = Some(sell_net_total);
    item.profit_unit = Some(profit_unit);
    item.profit_total = Some(profit_total);
    item.roi_pct = Some(roi_pct);

    let mut warnings = Vec::new();
    if profit_total <= 0.0 {
        warnings.push(format!("Убыток/ноль (скидка ≤ комиссии {comm:.0}%)"));
    } else if roi_pct < 3.0 {
        warnings.push("Маленькая маржа (<3%)".to_string());
    }
    if item.active_lots_count == 0 && item.manual_ref_unit.is_none() {
        warnings.push("Нет активных лотов".to_string());
    } else if item.sales_24h == 0 && item.sales_72h == 0 && item.manual_ref_unit.is_none() {
        warnings.push("Нет продаж за 72ч".to_string());
    }
    item.warning = warnings.join(" · ");
}

pub fn summarize_buyout_list(list: &BuyoutList) -> BuyoutSummary {
    let mut priced = 0usize;
    let mut unpriced = 0usize;
    let mut total_units = 0i64;
    let mut buy_cost = 0.0;
    let mut sell_gross = 0.0;
    let mut sell_net = 0.0;
    let mut profit = 0.0;

    for it in &list.items {
        total_units += it.amount.max(1);
        if let (Some(bt), Some(snt)) = (it.buy_total, it.sell_net_total) {
            priced += 1;
            buy_cost += bt;
            sell_gross += it.sell_gross_total.unwrap_or(0.0);
            sell_net += snt;
            profit += it.profit_total.unwrap_or(0.0);
        } else {
            unpriced += 1;
        }
    }
    let total_commission = (sell_gross - sell_net).max(0.0);
    let total_roi_pct = if buy_cost > 0.0 {
        (profit / buy_cost) * 100.0
    } else {
        0.0
    };
    BuyoutSummary {
        total_positions: list.items.len(),
        priced_positions: priced,
        unpriced_positions: unpriced,
        total_units,
        total_buy_cost: buy_cost,
        total_sell_gross: sell_gross,
        total_sell_net: sell_net,
        total_commission,
        total_profit: profit,
        total_roi_pct,
    }
}

pub fn format_buyout_variant(item: &BuyoutItem) -> String {
    let mut parts = Vec::new();
    if item_supports_quality(&item.item_id, &item.category) {
        parts.push(qlt_short_chat(item.qlt).to_string());
    }
    if item_supports_upgrade(&item.category) && item.ptn > 0 {
        parts.push(format!("+{}", item.ptn));
    }
    parts.join(" ")
}

pub fn format_chat_spam_message(list: &BuyoutList) -> String {
    let mut entries = Vec::new();
    for it in &list.items {
        let Some(bu) = it.buy_unit.filter(|&v| v > 0.0) else {
            continue;
        };
        let var = format_buyout_variant(it);
        let name_part = if var.is_empty() {
            it.name_ru.clone()
        } else {
            format!("{} [{var}]", it.name_ru)
        };
        let price_str = format_chat_price(bu, list.chat_compact);
        if it.is_stackable && it.amount == 1 {
            entries.push(format!("{name_part} — {price_str}/шт"));
        } else if it.amount > 1 {
            let tot = format_chat_price(it.buy_total.unwrap_or(bu * it.amount as f64), list.chat_compact);
            entries.push(format!("{name_part} ×{} — {price_str}/шт ({tot})", it.amount));
        } else {
            entries.push(format!("{name_part} — {price_str}"));
        }
    }
    if entries.is_empty() {
        return String::new();
    }
    let prefix = list.chat_prefix.trim();
    let suffix = list.chat_suffix.trim();
    let body = entries.join(" | ");
    if !prefix.is_empty() {
        let mut msg = format!("{prefix} {body}");
        if !suffix.is_empty() {
            msg.push_str(&format!(" | {suffix}"));
        }
        msg
    } else if !suffix.is_empty() {
        format!("{body} | {suffix}")
    } else {
        body
    }
}

pub fn format_deal_offer_message(list: &BuyoutList, summary: &BuyoutSummary) -> String {
    let mut lines = Vec::new();
    for it in &list.items {
        let Some(bu) = it.buy_unit.filter(|&v| v > 0.0) else {
            continue;
        };
        let var = format_buyout_variant(it);
        let name_part = if var.is_empty() {
            it.name_ru.clone()
        } else {
            format!("{} [{var}]", it.name_ru)
        };
        if it.amount > 1 {
            lines.push(format!(
                "• {name_part} ×{} — {} ₽/шт = {} ₽",
                it.amount,
                fmt_rub(bu),
                fmt_rub(it.buy_total.unwrap_or(0.0))
            ));
        } else {
            lines.push(format!("• {name_part} — {} ₽", fmt_rub(bu)));
        }
    }
    if lines.is_empty() {
        return String::new();
    }
    lines.push(String::new());
    lines.push(format!("Итого за всё: {} ₽", fmt_rub(summary.total_buy_cost)));
    lines.join("\n")
}

pub fn recalc_buyout_list(list: &mut BuyoutList, commission_pct: f64) -> BuyoutCalcResponse {
    for it in &mut list.items {
        evaluate_buyout_item(
            it,
            list.discount_pct,
            &list.discount_mode,
            &list.rounding_mode,
            commission_pct,
        );
    }
    let summary = summarize_buyout_list(list);
    let chat_spam = format_chat_spam_message(list);
    let pm_offer = format_deal_offer_message(list, &summary);
    BuyoutCalcResponse {
        list: list.clone(),
        summary,
        chat_spam,
        pm_offer,
    }
}

struct BulkParseRegexes {
    re_bullet: Regex,
    re_ptn: Regex,
    re_x_qty: Regex,
    re_suffix_x_qty: Regex,
    re_sht: Regex,
    re_tail: Regex,
    re_head: Regex,
    re_spaces: Regex,
    qlt_patterns: Vec<(Regex, i32)>,
}

fn bulk_parse_regexes() -> &'static BulkParseRegexes {
    static RE: std::sync::OnceLock<BulkParseRegexes> = std::sync::OnceLock::new();
    RE.get_or_init(|| BulkParseRegexes {
        re_bullet: Regex::new(r"^(?:[\-\*•]+\s*|\d+[\.\)]\s+)+").unwrap(),
        re_ptn: Regex::new(r"(?:^|\s)\+(\d{1,2})(?:\s|$|,)").unwrap(),
        re_x_qty: Regex::new(r"(?i)(?:^|\s)[xх×*]\s*(\d{1,6})(?:\s|$)").unwrap(),
        re_suffix_x_qty: Regex::new(r"(?i)(?:^|\s)(\d{1,6})\s*[xх×](?:\s|$)").unwrap(),
        re_sht: Regex::new(r"(?i)(?:^|\s)(\d{1,6})\s*(?:шт\.?|штук|ед\.?)(?:\s|$)").unwrap(),
        re_tail: Regex::new(r"\s+(\d{1,6})$").unwrap(),
        re_head: Regex::new(r"^(\d{1,6})\s+(.+)$").unwrap(),
        re_spaces: Regex::new(r"\s+").unwrap(),
        qlt_patterns: QLT_PARSE_TOKENS
            .iter()
            .filter_map(|&(tok, q_val)| {
                let pat = format!(r"(?:^|[\s\[\(]){}\.?(?:[\s\]\)]|$)", regex::escape(tok));
                Regex::new(&pat).ok().map(|r| (r, q_val))
            })
            .collect(),
    })
}

pub fn parse_bulk_item_lines(raw_text: &str, catalog: &ItemCatalog) -> (Vec<BuyoutItem>, Vec<String>) {
    let rx = bulk_parse_regexes();

    let mut parsed = Vec::new();
    let mut unmatched = Vec::new();

    for raw_line in raw_text.split(['\r', '\n', ';']) {
        let line = raw_line.trim();
        if line.is_empty() {
            continue;
        }
        let mut working = rx.re_bullet.replace(line, "").trim().to_string();
        if working.is_empty() {
            continue;
        }

        let mut amount = 1i64;
        let mut ptn = 0i32;
        let mut qlt = 0i32;

        if let Some(m) = rx.re_ptn.captures(&working) {
            if let Some(val) = m.get(1).and_then(|g| g.as_str().parse::<i32>().ok()) {
                if (0..=15).contains(&val) {
                    ptn = val;
                    let full = m.get(0).unwrap();
                    working = format!("{} {}", &working[..full.start()], &working[full.end()..])
                        .trim()
                        .to_string();
                }
            }
        }

        if let Some(m) = rx.re_x_qty.captures(&working) {
            if let Some(val) = m.get(1).and_then(|g| g.as_str().parse::<i64>().ok()) {
                amount = val.max(1);
                let full = m.get(0).unwrap();
                working = format!("{} {}", &working[..full.start()], &working[full.end()..])
                    .trim()
                    .to_string();
            }
        } else if let Some(m) = rx.re_suffix_x_qty.captures(&working) {
            if let Some(val) = m.get(1).and_then(|g| g.as_str().parse::<i64>().ok()) {
                amount = val.max(1);
                let full = m.get(0).unwrap();
                working = format!("{} {}", &working[..full.start()], &working[full.end()..])
                    .trim()
                    .to_string();
            }
        } else if let Some(m) = rx.re_sht.captures(&working) {
            if let Some(val) = m.get(1).and_then(|g| g.as_str().parse::<i64>().ok()) {
                amount = val.max(1);
                let full = m.get(0).unwrap();
                working = format!("{} {}", &working[..full.start()], &working[full.end()..])
                    .trim()
                    .to_string();
            }
        } else if let Some(m) = rx.re_tail.captures(&working) {
            let full = m.get(0).unwrap();
            let cand = working[..full.start()].trim().to_string();
            let full_hits = catalog.search(&working, 3);
            let exact_full = full_hits
                .iter()
                .any(|h| h.name_ru.to_lowercase() == working.to_lowercase());
            if !exact_full && !cand.is_empty() && !catalog.search(&cand, 3).is_empty() {
                amount = m.get(1).unwrap().as_str().parse::<i64>().unwrap_or(1).max(1);
                working = cand;
            }
        } else if let Some(m) = rx.re_head.captures(&working) {
            let cand = m.get(2).unwrap().as_str().trim().to_string();
            let full_hits = catalog.search(&working, 3);
            let exact_full = full_hits
                .iter()
                .any(|h| h.name_ru.to_lowercase() == working.to_lowercase());
            if !exact_full && !cand.is_empty() && !catalog.search(&cand, 3).is_empty() {
                amount = m.get(1).unwrap().as_str().parse::<i64>().unwrap_or(1).max(1);
                working = cand;
            }
        }

        // Only extract quality keyword if full text isn't already an exact item name
        // (prevents mangling e.g. "Обычный артефактный фрагмент").
        let w_low = working.to_lowercase();
        let exact_before_qlt = catalog
            .search(&working, 3)
            .iter()
            .any(|h| h.name_ru.to_lowercase() == w_low);
        if !exact_before_qlt {
            for (re_q, q_val) in &rx.qlt_patterns {
                if let Some(m) = re_q.find(&w_low) {
                    let chars_start = w_low[..m.start()].chars().count();
                    let chars_end = w_low[..m.end()].chars().count();
                    let w_chars: Vec<char> = working.chars().collect();
                    let left: String = w_chars[..chars_start.min(w_chars.len())].iter().collect();
                    let right: String = w_chars[chars_end.min(w_chars.len())..].iter().collect();
                    let stripped = format!("{left} {right}").trim().to_string();
                    if !stripped.is_empty() && !catalog.search(&stripped, 3).is_empty() {
                        qlt = *q_val;
                        working = stripped;
                        break;
                    }
                }
            }
        }

        working = working.replace(['[', ']', '(', ')'], " ");
        working = rx.re_spaces.replace_all(&working, " ").trim_matches([' ', '-', '—', ':', ',']).to_string();
        if working.is_empty() {
            unmatched.push(line.to_string());
            continue;
        }

        let hits = catalog.search(&working, 10);
        if hits.is_empty() {
            unmatched.push(line.to_string());
            continue;
        }

        let w_norm = working.to_lowercase();
        let chosen = hits
            .iter()
            .find(|h| h.name_ru.to_lowercase() == w_norm || h.item_id.to_lowercase() == w_norm)
            .unwrap_or(&hits[0]);

        parsed.push(BuyoutItem {
            entry_id: Uuid::new_v4().simple().to_string()[..10].to_string(),
            item_id: chosen.item_id.clone(),
            name_ru: chosen.name_ru.clone(),
            category: chosen.category.clone(),
            category_ru: chosen.category_ru.clone(),
            color: chosen.color.clone(),
            amount,
            qlt: if item_supports_quality(&chosen.item_id, &chosen.category) {
                qlt
            } else {
                0
            },
            ptn: if item_supports_upgrade(&chosen.category) {
                ptn
            } else {
                0
            },
            is_stackable: is_stackable_category(&chosen.category) || amount > 1,
            ..Default::default()
        });
    }

    (parsed, unmatched)
}

pub async fn fetch_buyout_prices(
    list: &mut BuyoutList,
    api: Arc<StalzoneApiClient>,
    cache: Arc<DiskCache>,
    mode: &str,
    region: &str,
    commission_pct: f64,
    force_refresh: bool,
    cancel: Option<&CancellationToken>,
) -> BuyoutCalcResponse {
    let mut unique_ids = Vec::new();
    for it in &list.items {
        if !it.item_id.is_empty() && !unique_ids.contains(&it.item_id) {
            unique_ids.push(it.item_id.clone());
        }
    }

    let sem = Arc::new(Semaphore::new(12));
    let mut handles = Vec::with_capacity(unique_ids.len());
    for iid in unique_ids {
        let api = api.clone();
        let cache = cache.clone();
        let sem = sem.clone();
        let mode_s = mode.to_string();
        let reg_s = region.to_string();
        let tok = cancel.cloned();
        let is_multi = list
            .items
            .iter()
            .any(|x| x.item_id == iid && (is_stackable_category(&x.category) || x.category == "artefact" || x.amount > 1 || x.ptn > 0));

        handles.push(tokio::spawn(async move {
            let _permit = sem.acquire().await.ok();
            let max_pages = if is_deep_qlt_scan_id(&iid) {
                10
            } else if is_multi {
                5
            } else {
                2
            };

            let hist_fut = async {
                let cached = if !force_refresh {
                    cache.get_history(&iid, &mode_s, &reg_s)
                } else {
                    None
                };
                match cached {
                    Some(h) => h,
                    None => match api.get_history(&reg_s, &iid, 200, 0, tok.as_ref()).await {
                        Ok(resp) => {
                            let prices = resp
                                .get("prices")
                                .and_then(Value::as_array)
                                .cloned()
                                .unwrap_or_default();
                            cache.set_history(&iid, prices.clone(), &mode_s, &reg_s);
                            prices
                        }
                        Err(_) => cache.get_history_any_age(&iid, &mode_s, &reg_s).unwrap_or_default(),
                    },
                }
            };

            let lots_fut = async {
                if tok.as_ref().map(|t| t.is_cancelled()).unwrap_or(false) {
                    return Vec::new();
                }
                let first_resp = match api.get_lots(&reg_s, &iid, 200, 0, tok.as_ref()).await {
                    Ok(r) => r,
                    Err(_) => return Vec::new(),
                };
                let mut all_lots = first_resp
                    .get("lots")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let total = safe_i64(first_resp.get("total"), all_lots.len() as i64) as usize;
                if all_lots.len() < 200 || all_lots.len() >= total || max_pages <= 1 {
                    return all_lots;
                }
                let target_pages = ((total + 199) / 200).min(max_pages);
                let mut join_set = tokio::task::JoinSet::new();
                for page in 1..target_pages {
                    let api_c = api.clone();
                    let reg_c = reg_s.clone();
                    let iid_c = iid.clone();
                    let tok_c = tok.clone();
                    join_set.spawn(async move {
                        if tok_c.as_ref().map(|t| t.is_cancelled()).unwrap_or(false) {
                            return (page, Vec::new());
                        }
                        match api_c.get_lots(&reg_c, &iid_c, 200, page * 200, tok_c.as_ref()).await {
                            Ok(resp) => {
                                let raw_lots = resp
                                    .get("lots")
                                    .and_then(Value::as_array)
                                    .cloned()
                                    .unwrap_or_default();
                                (page, raw_lots)
                            }
                            Err(_) => (page, Vec::new()),
                        }
                    });
                }
                let mut extra = Vec::with_capacity(target_pages.saturating_sub(1));
                while let Some(res) = join_set.join_next().await {
                    if let Ok(pair) = res {
                        extra.push(pair);
                    }
                }
                extra.sort_unstable_by_key(|(p, _)| *p);
                for (_, lots) in extra {
                    all_lots.extend(lots);
                }
                all_lots
            };

            let (hist, all_lots) = tokio::join!(hist_fut, lots_fut);
            (iid, hist, compact_lots(&all_lots))
        }));
    }

    let mut market_data = std::collections::HashMap::new();
    for h in handles {
        if let Ok((iid, hist, lots)) = h.await {
            market_data.insert(iid, (hist, lots));
        }
    }

    for it in &mut list.items {
        if let Some((hist, lots)) = market_data.get(&it.item_id) {
            let analysis = analyze_auction_for_buyout(
                &it.item_id,
                &it.category,
                it.qlt,
                it.ptn,
                it.amount,
                hist,
                lots,
                None,
            );
            it.is_stackable = analysis.is_stackable;
            it.min_lot_unit = analysis.min_lot_unit;
            it.min_lot_amount = analysis.min_lot_amount;
            it.optimal_sell_unit = analysis.optimal_sell_unit;
            it.median_sell_unit = analysis.median_sell_unit;
            it.ref_source = analysis.ref_source;
            it.stack_note = analysis.stack_note;
            it.active_lots_count = analysis.active_lots_count;
            it.active_units_total = analysis.active_units_total;
            it.sales_24h = analysis.sales_24h;
            it.sales_72h = analysis.sales_72h;
        }
    }

    recalc_buyout_list(list, commission_pct)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::ItemInfo;

    #[test]
    fn test_floor_round_always_rounds_down() {
        assert_eq!(floor_round_price(999.9, "auto"), 990.0);
        assert_eq!(floor_round_price(1599.0, "auto"), 1500.0);
        assert_eq!(floor_round_price(25499.0, "auto"), 25000.0);
        assert_eq!(floor_round_price(123456.0, "auto"), 120000.0);
        assert_eq!(floor_round_price(1234567.0, "auto"), 1230000.0);
        assert_eq!(floor_round_price(12399.0, "1000"), 12000.0);
        assert_eq!(floor_round_price(123.9, "none"), 123.0);
        assert_eq!(floor_round_price(0.0, "auto"), 0.0);
    }

    #[test]
    fn test_format_chat_price() {
        assert_eq!(format_chat_price(850_000.0, true), "850к");
        assert_eq!(format_chat_price(1_250_000.0, true), "1.25кк");
        assert_eq!(format_chat_price(2_000_000.0, true), "2кк");
        assert_eq!(format_chat_price(14_500.0, true), "14.5к");
        assert_eq!(format_chat_price(12500.0, false), "12 500");
    }

    #[test]
    fn test_stack_aware_skips_dust_bait_undercut() {
        let now = parse_iso_dt("2026-06-15T12:00:00Z").unwrap();
        let future = "2026-06-16T12:00:00Z";
        let lots = vec![
            json!({ "buyoutPrice": 200, "amount": 2, "endTime": future }),   // dust bait 100/ea
            json!({ "buyoutPrice": 50000, "amount": 100, "endTime": future }), // real stack 500/ea
            json!({ "buyoutPrice": 52000, "amount": 100, "endTime": future }), // real stack 520/ea
        ];
        let res = analyze_auction_for_buyout("amm", "misc", 0, 0, 100, &[], &lots, Some(now));
        assert_eq!(res.min_lot_unit, Some(100.0));
        assert_eq!(res.optimal_sell_unit, Some(500.0));
    }

    #[test]
    fn test_margin_modes_from_auction_vs_net_profit() {
        let mut it = BuyoutItem {
            item_id: "x".to_string(),
            name_ru: "Test".to_string(),
            amount: 10,
            optimal_sell_unit: Some(1000.0),
            active_lots_count: 5,
            sales_24h: 10,
            ..Default::default()
        };
        evaluate_buyout_item(&mut it, 15.0, DISCOUNT_MODE_FROM_AUCTION, "none", 5.0);
        assert_eq!(it.buy_unit, Some(850.0));

        evaluate_buyout_item(&mut it, 15.0, DISCOUNT_MODE_NET_PROFIT, "none", 5.0);
        // 950 / 1.15 = 826.08 -> floored 826
        assert_eq!(it.buy_unit, Some(826.0));
    }

    #[test]
    fn test_parse_bulk_item_lines() {
        let items = vec![
            ItemInfo {
                item_id: "amm".to_string(),
                name_ru: "Аммиак".to_string(),
                name_en: "Ammonia".to_string(),
                category: "misc".to_string(),
                category_ru: "Ресурсы и крафт".to_string(),
                color: "DEFAULT".to_string(),
                status: "NONE".to_string(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: Vec::new(),
            },
            ItemInfo {
                item_id: "kisel".to_string(),
                name_ru: "Кисель".to_string(),
                name_en: "Jelly".to_string(),
                category: "artefact".to_string(),
                category_ru: "Артефакты".to_string(),
                color: "DEFAULT".to_string(),
                status: "NONE".to_string(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: Vec::new(),
            },
        ];
        let cat = ItemCatalog::new(items, None);
        let (parsed, unmatched) = parse_bulk_item_lines("Аммиак 200\n50 Аммиак\nКисель искл +15\nНеизвестный", &cat);
        assert_eq!(parsed.len(), 3);
        assert_eq!(unmatched.len(), 1);
        assert_eq!(parsed[0].amount, 200);
        assert_eq!(parsed[1].amount, 50);
        assert_eq!(parsed[2].qlt, 4);
        assert_eq!(parsed[2].ptn, 15);
    }

    #[test]
    fn test_chat_and_pm_formatters_and_persistence() {
        let mut list = make_default_buyout_lists().remove(0);
        list.items.push(BuyoutItem {
            entry_id: "e1".to_string(),
            item_id: "amm".to_string(),
            name_ru: "Аммиак".to_string(),
            category: "misc".to_string(),
            amount: 100,
            optimal_sell_unit: Some(1000.0),
            is_stackable: true,
            active_lots_count: 5,
            sales_24h: 10,
            ..Default::default()
        });
        let resp = recalc_buyout_list(&mut list, 5.0);
        assert!(resp.chat_spam.contains("Аммиак ×100"));
        assert!(resp.pm_offer.contains("Итого за всё:"));

        let dir = std::env::temp_dir().join(format!("stalzone_buyout_test_{}", std::process::id()));
        let path = dir.join("buyout_lists.json");
        save_buyout_lists(&path, &[list]).unwrap();
        let loaded = load_buyout_lists(&path);
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].items.len(), 1);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
