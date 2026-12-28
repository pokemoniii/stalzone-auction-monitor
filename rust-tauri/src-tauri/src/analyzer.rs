use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use chrono::{DateTime, Duration as ChronoDuration, Utc};
use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::catalog::{is_gear_category, resolve_quality_level};
use crate::models::{
    atomic_write_json, parse_iso_dt, DealResult, ItemAnalytics, ItemInfo, MarketCardSummary,
    OrderBookEntry, OrderBookSummary, SaleRecord, TierSummaryRow,
};
use crate::non_auction_seed::KNOWN_NON_AUCTION_IDS;

pub const MIN_UPGRADE_LEVEL: i32 = 0;
pub const MAX_UPGRADE_LEVEL: i32 = 15;

pub fn quality_short_name(qlt: i32) -> &'static str {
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

fn unix_now_sec() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn safe_i64(val: Option<&Value>, default: i64) -> i64 {
    match val {
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f as i64))
            .unwrap_or(default),
        Some(Value::String(s)) => s
            .trim()
            .parse::<i64>()
            .or_else(|_| s.trim().parse::<f64>().map(|f| f as i64))
            .unwrap_or(default),
        _ => default,
    }
}

pub fn safe_f64(val: Option<&Value>, default: f64) -> f64 {
    match val {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(default),
        Some(Value::String(s)) => s.trim().parse::<f64>().unwrap_or(default),
        _ => default,
    }
}

pub fn tier_key(additional: Option<&Value>) -> (i32, i32) {
    let Some(obj) = additional.and_then(Value::as_object) else {
        return (0, 0);
    };
    let qlt = safe_i64(obj.get("qlt"), 0) as i32;
    let ptn = safe_i64(
        obj.get("ptn").or_else(|| obj.get("upgrade_level")),
        0,
    ) as i32;
    (qlt.clamp(0, 5), ptn.clamp(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL))
}

/// Approximation of the error function `erf(x)` (Abramowitz & Stegun 7.1.26, max err < 1.5e-7).
fn erf_approx(x: f64) -> f64 {
    let sign = if x < 0.0 { -1.0 } else { 1.0 };
    let x = x.abs();
    let t = 1.0 / (1.0 + 0.3275911 * x);
    let y = 1.0
        - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t
            + 0.254829592)
            * t
            * (-x * x).exp();
    sign * y
}

/// Convert `stats_random` Gaussian z-score into percentile 1..99%.
pub fn format_roll_pct(stats_random: f64) -> i32 {
    if !stats_random.is_finite() {
        return 50;
    }
    let cdf = 0.5 * (1.0 + erf_approx(stats_random / std::f64::consts::SQRT_2));
    ((cdf * 100.0).round() as i32).clamp(1, 99)
}

pub fn format_item_variant(name_ru: &str, additional: Option<&Value>) -> String {
    let Some(obj) = additional.and_then(Value::as_object) else {
        return name_ru.to_string();
    };
    let mut parts: Vec<String> = Vec::new();
    let (qlt, ptn) = tier_key(additional);
    if qlt > 0 || obj.contains_key("qlt") {
        if qlt > 0 {
            parts.push(quality_short_name(qlt).to_string());
        }
    }
    if ptn > 0 {
        parts.push(format!("+{ptn}"));
    }
    if let Some(sr) = obj.get("stats_random").and_then(Value::as_f64) {
        parts.push(format!("{}%", format_roll_pct(sr)));
    }
    if parts.is_empty() {
        name_ru.to_string()
    } else if name_ru.is_empty() {
        parts.join(" ")
    } else {
        format!("{name_ru} [{}]", parts.join(" "))
    }
}

pub fn format_tier_label(qlt: i32, ptn: i32) -> String {
    let q = quality_short_name(qlt);
    if ptn > 0 {
        format!("{q} +{ptn}")
    } else {
        q.to_string()
    }
}

pub fn format_remaining_time(end_time_iso: &str, now_utc: Option<DateTime<Utc>>) -> String {
    let Some(dt) = parse_iso_dt(end_time_iso) else {
        return "—".to_string();
    };
    let now = now_utc.unwrap_or_else(Utc::now);
    let secs = (dt - now).num_seconds();
    if secs <= 0 {
        return "истёк".to_string();
    }
    let days = secs / 86400;
    let hours = (secs % 86400) / 3600;
    let mins = (secs % 3600) / 60;
    if days > 0 {
        format!("{days}д {hours}ч")
    } else if hours > 0 {
        format!("{hours}ч {mins}м")
    } else if mins > 0 {
        format!("{mins}м")
    } else {
        format!("{secs}с")
    }
}

pub fn format_time_ago(time_iso: &str, now_utc: Option<DateTime<Utc>>) -> String {
    let Some(dt) = parse_iso_dt(time_iso) else {
        return "—".to_string();
    };
    let now = now_utc.unwrap_or_else(Utc::now);
    let secs = (now - dt).num_seconds().max(0);
    if secs < 60 {
        "только что".to_string()
    } else if secs < 3600 {
        format!("{}м назад", secs / 60)
    } else if secs < 86400 {
        format!("{}ч назад", secs / 3600)
    } else {
        format!("{}д назад", secs / 86400)
    }
}

pub fn format_depth_bar(depth_ratio: f64, width: usize) -> String {
    let w = width.max(1);
    let filled = (depth_ratio.clamp(0.0, 1.0) * w as f64).round() as usize;
    let mut s = String::with_capacity(w * 3);
    for i in 0..w {
        s.push(if i < filled { '█' } else { '░' });
    }
    s
}

pub fn format_compact_price(price: f64) -> String {
    if !price.is_finite() || price <= 0.0 {
        return "0".to_string();
    }
    if price >= 1_000_000.0 {
        let m = price / 1_000_000.0;
        if (m - m.round()).abs() < 0.01 {
            format!("{}кк", m.round() as i64)
        } else {
            format!("{m:.2}кк")
        }
    } else if price >= 1_000.0 {
        let k = price / 1_000.0;
        if (k - k.round()).abs() < 0.05 {
            format!("{}к", k.round() as i64)
        } else {
            format!("{k:.1}к")
        }
    } else {
        format!("{}", price.round() as i64)
    }
}

pub fn make_lot_key(item_id: &str, lot: &Value) -> String {
    let amount = safe_i64(lot.get("amount"), 1).max(1);
    let buyout = safe_i64(lot.get("buyoutPrice"), 0);
    let start_t = lot
        .get("startTime")
        .and_then(Value::as_str)
        .unwrap_or("");
    let end_t = lot
        .get("endTime")
        .and_then(Value::as_str)
        .unwrap_or("");
    let (qlt, ptn) = tier_key(lot.get("additional"));
    let sr = lot
        .get("additional")
        .and_then(|a| a.get("stats_random"))
        .and_then(Value::as_f64)
        .map(|v| format!("{v:.4}"))
        .unwrap_or_default();
    format!("{item_id}|{amount}|{buyout}|{qlt}|{ptn}|{sr}|{start_t}|{end_t}")
}

/// Strip heavy unused fields from raw API lot objects.
pub fn compact_lots(lots: &[Value]) -> Vec<Value> {
    let mut out = Vec::with_capacity(lots.len());
    for lot in lots {
        let Some(obj) = lot.as_object() else {
            continue;
        };
        let mut slim = serde_json::Map::new();
        slim.insert("amount".to_string(), json!(safe_i64(obj.get("amount"), 1).max(1)));
        slim.insert("buyoutPrice".to_string(), json!(safe_i64(obj.get("buyoutPrice"), 0)));
        if let Some(sp) = obj.get("startPrice") {
            slim.insert("startPrice".to_string(), json!(safe_i64(Some(sp), 0)));
        }
        if let Some(cp) = obj.get("currentPrice") {
            slim.insert("currentPrice".to_string(), json!(safe_i64(Some(cp), 0)));
        }
        if let Some(st) = obj.get("startTime").and_then(Value::as_str) {
            if !st.is_empty() {
                slim.insert("startTime".to_string(), json!(st));
            }
        }
        if let Some(et) = obj.get("endTime").and_then(Value::as_str) {
            if !et.is_empty() {
                slim.insert("endTime".to_string(), json!(et));
            }
        }
        if let Some(add) = obj.get("additional").and_then(Value::as_object) {
            let mut slim_add = serde_json::Map::new();
            for key in ["qlt", "ptn", "upgrade_level", "stats_random"] {
                if let Some(v) = add.get(key) {
                    slim_add.insert(key.to_string(), v.clone());
                }
            }
            if !slim_add.is_empty() {
                slim.insert("additional".to_string(), Value::Object(slim_add));
            }
        }
        out.push(Value::Object(slim));
    }
    out
}

pub fn compact_history(prices: &[Value]) -> Vec<Value> {
    let mut out = Vec::with_capacity(prices.len());
    for entry in prices {
        let Some(obj) = entry.as_object() else {
            continue;
        };
        let mut slim = serde_json::Map::new();
        slim.insert("amount".to_string(), json!(safe_i64(obj.get("amount"), 1).max(1)));
        slim.insert("price".to_string(), json!(safe_i64(obj.get("price"), 0)));
        if let Some(t) = obj.get("time").and_then(Value::as_str) {
            if !t.is_empty() {
                slim.insert("time".to_string(), json!(t));
            }
        }
        if let Some(add) = obj.get("additional").and_then(Value::as_object) {
            let mut slim_add = serde_json::Map::new();
            for key in ["qlt", "ptn", "upgrade_level", "stats_random", "buyer"] {
                if let Some(v) = add.get(key) {
                    slim_add.insert(key.to_string(), v.clone());
                }
            }
            if !slim_add.is_empty() {
                slim.insert("additional".to_string(), Value::Object(slim_add));
            }
        }
        out.push(Value::Object(slim));
    }
    out
}

pub fn is_history_stale_or_empty(
    history_prices: &[Value],
    max_age_days: i64,
    now_utc: Option<DateTime<Utc>>,
) -> (bool, String) {
    let mut newest: Option<DateTime<Utc>> = None;
    for entry in history_prices {
        if safe_f64(entry.get("price"), 0.0) <= 0.0 {
            continue;
        }
        if let Some(t) = entry.get("time").and_then(Value::as_str) {
            if let Some(dt) = parse_iso_dt(t) {
                newest = Some(match newest {
                    Some(prev) if prev >= dt => prev,
                    _ => dt,
                });
            }
        }
    }
    let Some(newest_dt) = newest else {
        return (true, "never_sold".to_string());
    };
    let now = now_utc.unwrap_or_else(Utc::now);
    if now - newest_dt > ChronoDuration::days(max_age_days) {
        (true, format!("stale_{}", newest_dt.date_naive()))
    } else {
        (false, "recent".to_string())
    }
}

pub fn compute_liquidity_and_max_lot(
    history_prices: &[Value],
    lots: &[Value],
    now_utc: Option<DateTime<Utc>>,
) -> (i64, f64) {
    let now = now_utc.unwrap_or_else(Utc::now);
    let cutoff = now - ChronoDuration::hours(24);
    let mut sales_24h = 0i64;
    let mut max_val = 0.0f64;

    for entry in history_prices {
        let pr = safe_f64(entry.get("price"), 0.0);
        if pr <= 0.0 {
            continue;
        }
        if pr > max_val {
            max_val = pr;
        }
        if let Some(t) = entry.get("time").and_then(Value::as_str) {
            if let Some(dt) = parse_iso_dt(t) {
                if dt >= cutoff {
                    sales_24h += 1;
                }
            }
        }
    }
    for lot in lots {
        let bo = safe_f64(lot.get("buyoutPrice"), 0.0);
        if bo > max_val {
            max_val = bo;
        }
    }
    (sales_24h, max_val)
}

pub fn compute_sales_24h(
    history_prices: &[Value],
    now_utc: Option<DateTime<Utc>>,
    page_limit: usize,
    history_sampled: bool,
) -> (i64, HashMap<(i32, i32), i64>, bool, bool) {
    let now = now_utc.unwrap_or_else(Utc::now);
    let cutoff_24h = now - ChronoDuration::hours(24);
    let mut total_24h = 0i64;
    let mut by_tier: HashMap<(i32, i32), i64> = HashMap::new();
    let mut has_nonzero_tier = false;
    let mut timed_valid = 0usize;
    let mut oldest: Option<DateTime<Utc>> = None;

    for entry in history_prices {
        if safe_f64(entry.get("price"), 0.0) <= 0.0 {
            continue;
        }
        let tk = tier_key(entry.get("additional"));
        if tk != (0, 0) {
            has_nonzero_tier = true;
        }
        let Some(dt) = entry
            .get("time")
            .and_then(Value::as_str)
            .and_then(parse_iso_dt)
        else {
            continue;
        };
        timed_valid += 1;
        oldest = Some(match oldest {
            Some(prev) if prev <= dt => prev,
            _ => dt,
        });
        if dt >= cutoff_24h {
            total_24h += 1;
            *by_tier.entry(tk).or_insert(0) += 1;
        }
    }

    let is_capped = (timed_valid >= page_limit
        && oldest.map(|o| o >= cutoff_24h).unwrap_or(false))
        || (history_sampled && total_24h as usize >= page_limit);
    (total_24h, by_tier, is_capped, has_nonzero_tier)
}

pub fn format_sales_24h(
    sales_24h: Option<i64>,
    sales_24h_tier: Option<i64>,
    is_tiered: bool,
    capped: bool,
) -> String {
    let Some(total) = sales_24h else {
        return "—".to_string();
    };
    let suffix = if capped { "+" } else { "" };
    if is_tiered {
        if let Some(t) = sales_24h_tier {
            return format!("{t} / {total}{suffix}");
        }
    }
    format!("{total}{suffix}")
}

pub fn percentile(sorted: &[f64], q: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    if sorted.len() == 1 {
        return sorted[0];
    }
    let pos = q.clamp(0.0, 1.0) * (sorted.len() - 1) as f64;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    if lo == hi {
        sorted[lo]
    } else {
        let frac = pos - lo as f64;
        sorted[lo] * (1.0 - frac) + sorted[hi] * frac
    }
}

pub fn sorted_median(sorted: &[f64]) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return 0.0;
    }
    let mid = n / 2;
    if n % 2 == 1 {
        sorted[mid]
    } else {
        (sorted[mid - 1] + sorted[mid]) * 0.5
    }
}

/// Drop wash-trade / RMT pumps when one buyer dominates entries at inflated prices.
pub fn filter_wash_trade_entries(entries: &[Value]) -> Vec<Value> {
    let n = entries.len();
    if !(3..=40).contains(&n) {
        return entries.to_vec();
    }

    let mut by_buyer: HashMap<String, Vec<f64>> = HashMap::new();
    let mut all_units: Vec<(Option<String>, f64)> = Vec::new();

    for e in entries {
        let pr = safe_f64(e.get("price"), 0.0);
        if pr <= 0.0 {
            continue;
        }
        let u = pr / safe_i64(e.get("amount"), 1).max(1) as f64;
        let b_key = e
            .get("additional")
            .and_then(|a| a.get("buyer"))
            .and_then(|b| match b {
                Value::String(s) if !s.is_empty() => Some(s.clone()),
                Value::Number(num) => Some(num.to_string()),
                _ => None,
            });
        if let Some(ref bk) = b_key {
            by_buyer.entry(bk.clone()).or_default().push(u);
        }
        all_units.push((b_key, u));
    }

    let valid_n = all_units.len();
    if by_buyer.is_empty() || valid_n < 3 {
        return entries.to_vec();
    }

    let mut flagged: HashSet<String> = HashSet::new();
    for (buyer, b_units) in &by_buyer {
        let cnt = b_units.len();
        let share = cnt as f64 / valid_n as f64;
        if share <= 0.5 && !(cnt >= 3 && share >= 0.40) {
            continue;
        }
        let mut other_units: Vec<f64> = all_units
            .iter()
            .filter(|(bk, _)| bk.as_deref() != Some(buyer.as_str()))
            .map(|(_, u)| *u)
            .collect();
        if other_units.is_empty() || (share <= 0.5 && other_units.len() < 2) {
            continue;
        }
        other_units.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mut b_sorted = b_units.clone();
        b_sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mult = if share > 0.5 { 1.8 } else { 2.2 };
        if sorted_median(&b_sorted) >= mult * sorted_median(&other_units) {
            flagged.insert(buyer.clone());
        }
    }

    if flagged.is_empty() {
        return entries.to_vec();
    }

    entries
        .iter()
        .filter(|e| {
            let b_str = e
                .get("additional")
                .and_then(|a| a.get("buyer"))
                .and_then(|b| match b {
                    Value::String(s) => Some(s.clone()),
                    Value::Number(num) => Some(num.to_string()),
                    _ => None,
                })
                .unwrap_or_default();
            !flagged.contains(&b_str)
        })
        .cloned()
        .collect()
}

/// Reject RMT spikes (>2.5x or <1/2.5x median), MAD outliers, and IQR tail spikes.
pub fn clean_anomalies(unit_prices: &[f64]) -> Vec<f64> {
    let mut s0: Vec<f64> = unit_prices.iter().copied().filter(|x| x.is_finite() && *x > 0.0).collect();
    s0.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    if s0.len() < 3 {
        return s0;
    }
    let m0 = sorted_median(&s0);
    if m0 <= 0.0 {
        return Vec::new();
    }
    let mut survivors: Vec<f64> = s0
        .into_iter()
        .filter(|&x| x >= m0 / 2.5 && x <= m0 * 2.5)
        .collect();
    if survivors.len() < 3 {
        return survivors;
    }
    if survivors.len() >= 5 {
        let m1 = sorted_median(&survivors);
        let mut devs: Vec<f64> = survivors.iter().map(|x| (x - m1).abs()).collect();
        devs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mad = sorted_median(&devs);
        if mad > 0.0 {
            let lim = 3.5 * mad;
            let filtered: Vec<f64> = survivors
                .iter()
                .copied()
                .filter(|x| (x - m1).abs() <= lim)
                .collect();
            if filtered.len() >= 3 {
                survivors = filtered;
            }
        }
    }
    if survivors.len() >= 8 {
        let q1 = percentile(&survivors, 0.25);
        let q3 = percentile(&survivors, 0.75);
        let iqr = q3 - q1;
        if iqr > 0.0 {
            let lo = q1 - 2.2 * iqr;
            let hi = q3 + 2.2 * iqr;
            let filtered: Vec<f64> = survivors
                .iter()
                .copied()
                .filter(|&x| x >= lo && x <= hi)
                .collect();
            if filtered.len() >= 4 {
                survivors = filtered;
            }
        }
    }
    survivors
}

#[derive(Debug, Clone)]
pub struct TierStats {
    pub p25: f64,
    pub p30: f64,
    pub p35: f64,
    pub p40: f64,
    pub p50: f64,
    pub p75: f64,
    pub volatility: f64,
    pub count: usize,
    pub window_days: f64,
    pub newest_age_hours: f64,
    pub recent_crash_cap: f64,
}

fn summarize_price_stats(unit_prices: &[f64]) -> Option<TierStats> {
    let clean = clean_anomalies(unit_prices);
    if clean.len() < 3 {
        return None;
    }
    let p25 = percentile(&clean, 0.25);
    let p30 = percentile(&clean, 0.30);
    let p35 = percentile(&clean, 0.35);
    let p40 = percentile(&clean, 0.40);
    let p50 = percentile(&clean, 0.50);
    let p75 = percentile(&clean, 0.75);
    let volatility = if p50 > 0.0 { (p75 - p25) / p50 } else { 1.0 };
    Some(TierStats {
        p25,
        p30,
        p35,
        p40,
        p50,
        p75,
        volatility,
        count: clean.len(),
        window_days: 90.0,
        newest_age_hours: -1.0,
        recent_crash_cap: 0.0,
    })
}

fn compute_tier_stats_from_grouped(
    by_tier: &HashMap<(i32, i32), Vec<Value>>,
    now_ts: f64,
) -> HashMap<(i32, i32), TierStats> {
    let cutoff_72h = now_ts - 72.0 * 3600.0;
    let cutoff_14d = now_ts - 14.0 * 86400.0;
    let mut out = HashMap::new();

    for (&tk, entries) in by_tier {
        let cleaned = filter_wash_trade_entries(entries);
        let mut t_all = Vec::new();
        let mut t_14d = Vec::new();
        let mut t_72h = Vec::new();
        let mut newest_ts: Option<f64> = None;

        for e in &cleaned {
            let pr = safe_f64(e.get("price"), 0.0);
            if pr <= 0.0 {
                continue;
            }
            let u = pr / safe_i64(e.get("amount"), 1).max(1) as f64;
            t_all.push(u);
            if let Some(ts) = e
                .get("time")
                .and_then(Value::as_str)
                .and_then(parse_iso_dt)
                .map(|d| d.timestamp() as f64)
            {
                newest_ts = Some(match newest_ts {
                    Some(prev) if prev >= ts => prev,
                    _ => ts,
                });
                if ts >= cutoff_14d {
                    t_14d.push(u);
                }
                if ts >= cutoff_72h {
                    t_72h.push(u);
                }
            }
        }

        let mut window_days = 3.0;
        let mut st = if t_72h.len() >= 3 {
            summarize_price_stats(&t_72h)
        } else {
            None
        };
        if let Some(ref s) = st {
            if s.count < 4 && s.volatility > 0.35 {
                st = None;
            }
        }
        if st.is_none() && t_14d.len() >= 3 {
            window_days = 14.0;
            st = summarize_price_stats(&t_14d);
            if let Some(ref s) = st {
                if s.count < 4 && s.volatility > 0.35 {
                    st = None;
                }
            }
        }
        if st.is_none() {
            window_days = 90.0;
            st = summarize_price_stats(&t_all);
        }

        if let Some(mut s) = st {
            s.window_days = window_days;
            s.newest_age_hours = newest_ts
                .map(|t| ((now_ts - t) / 3600.0).max(0.0))
                .unwrap_or(-1.0);
            let mut crash_cap = 0.0;
            if window_days > 3.0 && t_72h.len() >= 2 && s.p50 > 0.0 {
                let mut rec = t_72h.clone();
                rec.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
                let rec_lo = rec[0];
                let rec_hi = rec[rec.len() - 1];
                let rec_med = sorted_median(&rec);
                if rec_lo > 0.0 && (rec_hi / rec_lo) <= 1.35 && rec_med < s.p50 * 0.78 {
                    crash_cap = rec_hi;
                }
            }
            s.recent_crash_cap = crash_cap;
            out.insert(tk, s);
        }
    }
    out
}

pub fn compute_market_stats(
    history_prices: &[Value],
    now_utc: Option<DateTime<Utc>>,
) -> HashMap<(i32, i32), TierStats> {
    let now_ts = now_utc.unwrap_or_else(Utc::now).timestamp() as f64;
    let mut by_tier: HashMap<(i32, i32), Vec<Value>> = HashMap::new();
    for entry in history_prices {
        if safe_f64(entry.get("price"), 0.0) <= 0.0 {
            continue;
        }
        let tk = tier_key(entry.get("additional"));
        by_tier.entry(tk).or_default().push(entry.clone());
    }
    compute_tier_stats_from_grouped(&by_tier, now_ts)
}

pub fn compute_active_ceiling(lots: &[Value]) -> HashMap<(i32, i32), f64> {
    let mut by_tier: HashMap<(i32, i32), Vec<f64>> = HashMap::new();
    for lot in lots {
        let bo = safe_i64(lot.get("buyoutPrice"), 0);
        if bo <= 0 {
            continue;
        }
        let amt = safe_i64(lot.get("amount"), 1).max(1);
        let tk = tier_key(lot.get("additional"));
        by_tier.entry(tk).or_default().push(bo as f64 / amt as f64);
    }

    let mut ceilings = HashMap::new();
    for (tk, mut units) in by_tier {
        if units.len() < 3 {
            continue;
        }
        units.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let val = if units.len() == 3 {
            units[1]
        } else {
            sorted_median(&units[1..4])
        };
        ceilings.insert(tk, val);
    }
    ceilings
}

#[allow(clippy::too_many_arguments)]
pub fn compute_reliability_score(
    sales_72h: Option<i64>,
    order_book_count: usize,
    volatility: Option<f64>,
    market_source: &str,
    is_watchlist: bool,
    newest_age_hours: Option<f64>,
    spread_to_second_pct: Option<f64>,
    stack_days_supply: Option<f64>,
    discount_pct: f64,
) -> (i32, String) {
    let mut score = 50i32;

    if let Some(s72) = sales_72h {
        score += match s72 {
            0 => -22,
            1..=2 => -8,
            3..=6 => 4,
            7..=15 => 12,
            _ => 20,
        };
    }

    if order_book_count >= 10 {
        score += 10;
    } else if order_book_count >= 4 {
        score += 6;
    } else if order_book_count == 0 {
        score -= 10;
    }

    if let Some(vol) = volatility {
        if vol <= 0.15 {
            score += 12;
        } else if vol <= 0.30 {
            score += 5;
        } else if vol <= 0.50 {
            score -= 8;
        } else {
            score -= 18;
        }
    }

    if market_source.contains('⚠') {
        score -= 12;
    } else if market_source == "рынок" || is_watchlist {
        score += 8;
    } else if market_source == "лоты" {
        score -= 6;
    }

    if let Some(age) = newest_age_hours {
        if age > 30.0 * 24.0 {
            score -= 18;
        } else if age > 14.0 * 24.0 {
            score -= 10;
        } else if age <= 24.0 {
            score += 5;
        }
    }

    if let Some(sp) = spread_to_second_pct {
        if sp >= 15.0 {
            score += 6;
        } else if sp <= 2.0 {
            score -= 4;
        }
    }

    if let Some(days) = stack_days_supply {
        if days > 7.0 {
            score -= 12;
        } else if days > 3.0 {
            score -= 5;
        }
    }

    if discount_pct >= 50.0 && sales_72h.unwrap_or(0) < 3 {
        score -= 10;
    }

    let clamped = score.clamp(5, 99);
    let label = if clamped >= 70 {
        "Смело"
    } else if clamped >= 40 {
        "Осторожно"
    } else {
        "Риск"
    };
    (clamped, label.to_string())
}

#[allow(clippy::too_many_arguments)]
pub fn build_deal_reason(
    market_source: &str,
    sales_72h: Option<i64>,
    order_book_count: usize,
    spread_to_second_pct: Option<f64>,
    is_volatile: bool,
    newest_age_hours: Option<f64>,
    stack_days_supply: Option<f64>,
    crash_capped: bool,
) -> String {
    let mut parts = Vec::new();
    if market_source == "цель" {
        parts.push("Ниже цели".to_string());
    } else if crash_capped {
        parts.push("Недавний обвал цены".to_string());
    } else if is_volatile {
        parts.push("Волатильный рынок".to_string());
    }

    if let Some(s72) = sales_72h {
        if s72 >= 10 {
            parts.push(format!("Высокий спрос ({s72}/72ч)"));
        } else if s72 == 0 {
            parts.push("Нет продаж 72ч".to_string());
        }
    }
    if let Some(sp) = spread_to_second_pct {
        if sp >= 12.0 {
            parts.push(format!("Спред +{sp:.0}% до #2"));
        }
    }
    if order_book_count >= 5 {
        parts.push(format!("Стакан: {order_book_count} лот."));
    }
    if let Some(age) = newest_age_hours {
        if age > 14.0 * 24.0 {
            parts.push(format!("Старая история ({:.0}д)", age / 24.0));
        }
    }
    if let Some(days) = stack_days_supply {
        if days > 5.0 {
            parts.push(format!("Большой стак (~{days:.0}д)"));
        }
    }
    parts.join(" · ")
}

#[allow(clippy::too_many_arguments)]
pub fn evaluate_lots(
    item: &ItemInfo,
    lots: &[Value],
    history_prices: &[Value],
    commission_pct: f64,
    min_profit_pct: f64,
    min_profit_total: f64,
    target_unit_price: Option<f64>,
    is_watchlist: bool,
    now_utc: Option<DateTime<Utc>>,
    history_known: Option<bool>,
    history_sampled: bool,
) -> Vec<DealResult> {
    if lots.is_empty() {
        return Vec::new();
    }
    let now_dt = now_utc.unwrap_or_else(Utc::now);
    let now_ts = now_dt.timestamp() as f64;

    struct ActiveLot<'a> {
        raw: &'a Value,
        buyout: i64,
        amount: i64,
        unit_buyout: f64,
        additional: Option<&'a Value>,
        tk: (i32, i32),
        end_time: String,
    }

    let mut active = Vec::new();
    let mut by_tier_units: HashMap<(i32, i32), Vec<f64>> = HashMap::new();
    let mut active_counts: HashMap<(i32, i32), usize> = HashMap::new();
    let mut has_nonzero_lot_tier = false;

    for lot in lots {
        let buyout = safe_i64(lot.get("buyoutPrice"), 0);
        if buyout <= 0 {
            continue;
        }
        let end_time = lot
            .get("endTime")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if !end_time.is_empty() {
            if let Some(end_dt) = parse_iso_dt(&end_time) {
                if end_dt <= now_dt {
                    continue;
                }
            }
        }
        let amount = safe_i64(lot.get("amount"), 1).max(1);
        let unit_buyout = buyout as f64 / amount as f64;
        let additional = lot.get("additional");
        let tk = tier_key(additional);
        if tk != (0, 0) {
            has_nonzero_lot_tier = true;
        }
        *active_counts.entry(tk).or_insert(0) += 1;
        by_tier_units.entry(tk).or_default().push(unit_buyout);
        active.push(ActiveLot {
            raw: lot,
            buyout,
            amount,
            unit_buyout,
            additional,
            tk,
            end_time,
        });
    }

    if active.is_empty() {
        return Vec::new();
    }

    let mut active_ceilings = HashMap::new();
    for (&tk, units) in &mut by_tier_units {
        units.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        if units.len() == 3 {
            active_ceilings.insert(tk, units[1]);
        } else if units.len() >= 4 {
            active_ceilings.insert(tk, sorted_median(&units[1..4]));
        }
    }

    let eff_hist_known = history_known.unwrap_or_else(|| {
        !history_prices.is_empty() || target_unit_price.map(|p| p <= 0.0).unwrap_or(true)
    });

    let cutoff_24h = now_ts - 86400.0;
    let cutoff_72h = now_ts - 72.0 * 3600.0;
    let mut by_tier_hist: HashMap<(i32, i32), Vec<Value>> = HashMap::new();
    let mut s24_total = 0i64;
    let mut s24_by_tier: HashMap<(i32, i32), i64> = HashMap::new();
    let mut s72_total = 0i64;
    let mut s72_by_tier: HashMap<(i32, i32), i64> = HashMap::new();
    let mut u72_by_tier: HashMap<(i32, i32), i64> = HashMap::new();
    let mut has_nonzero_hist_tier = false;
    let mut timed_valid = 0usize;
    let mut oldest_ts: Option<f64> = None;

    for e in history_prices {
        if safe_f64(e.get("price"), 0.0) <= 0.0 {
            continue;
        }
        let tk = tier_key(e.get("additional"));
        if tk != (0, 0) {
            has_nonzero_hist_tier = true;
        }
        by_tier_hist.entry(tk).or_default().push(e.clone());
        if let Some(ts) = e
            .get("time")
            .and_then(Value::as_str)
            .and_then(parse_iso_dt)
            .map(|d| d.timestamp() as f64)
        {
            timed_valid += 1;
            oldest_ts = Some(match oldest_ts {
                Some(prev) if prev <= ts => prev,
                _ => ts,
            });
            if ts >= cutoff_72h {
                s72_total += 1;
                *s72_by_tier.entry(tk).or_insert(0) += 1;
                *u72_by_tier.entry(tk).or_insert(0) += safe_i64(e.get("amount"), 1).max(1);
                if ts >= cutoff_24h {
                    s24_total += 1;
                    *s24_by_tier.entry(tk).or_insert(0) += 1;
                }
            }
        }
    }

    let tier_stats = compute_tier_stats_from_grouped(&by_tier_hist, now_ts);
    let sales_24h_capped = (timed_valid >= 200
        && oldest_ts.map(|o| o >= cutoff_24h).unwrap_or(false))
        || (history_sampled && s24_total >= 200);

    let net_factor = 1.0 - commission_pct.clamp(0.0, 50.0) / 100.0;
    let is_art = item.category == "artefact";
    let mut deals = Vec::new();
    let mut seen_keys = HashSet::new();

    for al in active {
        let is_common_art = is_art && al.tk.0 == 0;
        let mut is_volatile = false;
        let mut crash_capped = false;
        let st = tier_stats.get(&al.tk);

        let (market_unit, market_source) = match target_unit_price.filter(|&p| p > 0.0) {
            Some(tp) => (tp, "цель".to_string()),
            None => {
                let active_ref = active_ceilings.get(&al.tk).copied().filter(|&v| v > 0.0);
                if let Some(s) = st.filter(|s| s.count >= 3) {
                    if s.count < 4 && active_ref.is_none() && s.volatility > 0.35 {
                        continue;
                    }
                    let mut base_fair = if s.volatility > 0.80 {
                        if active_ref.is_none() {
                            continue;
                        }
                        is_volatile = true;
                        s.p25
                    } else if s.volatility > 0.60 {
                        if active_ref.is_none() && s.count < 5 {
                            continue;
                        }
                        is_volatile = true;
                        s.p30
                    } else if s.volatility > 0.35 {
                        is_volatile = true;
                        s.p40
                    } else if s.count < 4 && active_ref.is_none() && s.volatility > 0.20 {
                        s.p40
                    } else {
                        s.p50
                    };

                    if s.recent_crash_cap > 0.0 && s.recent_crash_cap < base_fair {
                        base_fair = s.recent_crash_cap;
                        is_volatile = true;
                        crash_capped = true;
                    }

                    if s.newest_age_hours > 30.0 * 24.0 && active_ref.is_none() {
                        base_fair = base_fair.min(s.p40);
                        is_volatile = true;
                    }

                    if is_art {
                        if let Some(sr) = al
                            .additional
                            .and_then(|a| a.get("stats_random"))
                            .and_then(Value::as_f64)
                        {
                            let roll = format_roll_pct(sr);
                            if roll < 10 {
                                base_fair = base_fair.min(s.p25);
                            } else if roll < 25 {
                                base_fair = base_fair.min(s.p35);
                            }
                        }
                    }

                    if let Some(ar) = active_ref {
                        (
                            base_fair.min(ar),
                            if is_volatile { "⚠ рынок" } else { "рынок" }.to_string(),
                        )
                    } else {
                        (
                            base_fair,
                            if is_volatile { "⚠ история" } else { "история" }.to_string(),
                        )
                    }
                } else if let Some(ar) = active_ref.filter(|_| active_counts.get(&al.tk).copied().unwrap_or(0) >= 4) {
                    (ar, "лоты".to_string())
                } else {
                    continue;
                }
            }
        };

        let net_sell = market_unit * net_factor;
        let profit_unit = net_sell - al.unit_buyout;
        let profit_total = profit_unit * al.amount as f64;
        let profit_pct = (profit_unit / al.unit_buyout) * 100.0;

        if profit_pct < min_profit_pct || profit_total < min_profit_total {
            continue;
        }

        let lot_key = make_lot_key(&item.item_id, al.raw);
        if !seen_keys.insert(lot_key.clone()) {
            continue;
        }

        let lot_is_tiered = is_art || al.tk != (0, 0) || has_nonzero_hist_tier || has_nonzero_lot_tier;
        let ob_cnt = active_counts.get(&al.tk).copied().unwrap_or(0);
        let s72 = if eff_hist_known {
            Some(if lot_is_tiered {
                s72_by_tier.get(&al.tk).copied().unwrap_or(0)
            } else {
                s72_total
            })
        } else {
            None
        };
        let vol_val = st.map(|s| s.volatility);
        let newest_age_opt = st.and_then(|s| (s.newest_age_hours >= 0.0).then_some(s.newest_age_hours));

        let mut second_ask = None;
        let mut spread_2nd = None;
        if let Some(units) = by_tier_units.get(&al.tk) {
            if units.len() >= 2 {
                let comp = if (al.unit_buyout - units[0]).abs() <= 1e-6 {
                    units[1]
                } else {
                    units[0]
                };
                if comp > 0.0 {
                    second_ask = Some(comp);
                    spread_2nd = Some(((comp - al.unit_buyout) / al.unit_buyout) * 100.0);
                }
            }
        }

        let stack_days = if al.amount >= 5 && eff_hist_known && s72.is_some() {
            let u72 = if lot_is_tiered {
                u72_by_tier.get(&al.tk).copied().unwrap_or(0)
            } else {
                u72_by_tier.values().sum()
            };
            if u72 > 0 {
                let daily = u72 as f64 / 3.0;
                Some(al.amount as f64 / daily.max(0.5))
            } else if newest_age_opt.is_some() {
                Some(10.0)
            } else {
                None
            }
        } else {
            None
        };

        let disc_pct = if market_unit > 0.0 {
            ((market_unit - al.unit_buyout) / market_unit) * 100.0
        } else {
            0.0
        };
        let (rel_score, rel_label) = compute_reliability_score(
            s72,
            ob_cnt,
            vol_val,
            &market_source,
            is_watchlist,
            newest_age_opt,
            spread_2nd,
            stack_days,
            disc_pct,
        );
        let reason = build_deal_reason(
            &market_source,
            s72,
            ob_cnt,
            spread_2nd,
            is_volatile,
            newest_age_opt,
            stack_days,
            crash_capped,
        );

        let start_time_iso = al
            .raw
            .get("startTime")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();

        deals.push(DealResult {
            lot_key,
            item_id: item.item_id.clone(),
            item_name: item.name_ru.clone(),
            display_name: format_item_variant(&item.name_ru, al.additional),
            category_ru: item.category_ru.clone(),
            amount: al.amount,
            buyout_price: al.buyout,
            unit_buyout: al.unit_buyout,
            market_unit,
            market_source,
            profit_unit,
            profit_total,
            profit_pct,
            end_time_str: format_remaining_time(&al.end_time, Some(now_dt)),
            is_watchlist,
            end_time_iso: al.end_time,
            volatile: is_volatile,
            is_common_artefact: is_common_art,
            tier: al.tk,
            category: item.category.clone(),
            item_color: item.color.clone(),
            sales_24h: eff_hist_known.then_some(s24_total),
            sales_24h_tier: eff_hist_known
                .then(|| s24_by_tier.get(&al.tk).copied().unwrap_or(0)),
            sales_24h_capped,
            is_tiered: lot_is_tiered,
            sales_72h: s72,
            order_book_count: Some(ob_cnt as i64),
            reliability_score: rel_score,
            reliability_label: rel_label,
            discount_pct: disc_pct,
            start_time_iso,
            first_seen_ts: 0.0,
            second_ask_unit: second_ask,
            spread_to_second_pct: spread_2nd,
            deal_reason: reason,
        });
    }

    deals
}

pub fn deal_matches_filters(
    deal: &DealResult,
    allowed_qualities: Option<&[i32]>,
    min_upgrade: i32,
    max_upgrade: i32,
    allowed_upgrades: Option<&[i32]>,
    min_reliability: i32,
) -> bool {
    if deal.reliability_score < min_reliability {
        return false;
    }
    let cat = deal.category.as_str();
    let is_tiered_cat = cat == "artefact" || is_gear_category(cat);
    if is_tiered_cat {
        if let Some(aq) = allowed_qualities {
            let eff_q = if cat == "artefact" {
                Some(deal.tier.0)
            } else {
                resolve_quality_level(cat, &deal.item_color, Some(deal.tier.0))
            };
            if let Some(q) = eff_q {
                if !aq.contains(&q) {
                    return false;
                }
            }
        }
        let ptn = deal.tier.1;
        if let Some(au) = allowed_upgrades {
            if !au.contains(&ptn) {
                return false;
            }
        } else if ptn < min_upgrade || ptn > max_upgrade {
            return false;
        }
    }
    true
}

pub fn build_order_book(
    item_id: &str,
    lots: &[Value],
    only_tier: Option<(i32, i32)>,
    now_utc: Option<DateTime<Utc>>,
    include_bid_only: bool,
) -> (Vec<OrderBookEntry>, OrderBookSummary) {
    let now = now_utc.unwrap_or_else(Utc::now);
    let mut buyout_raw = Vec::new();
    let mut bid_raw = Vec::new();

    for lot in lots {
        let end_time = lot.get("endTime").and_then(Value::as_str).unwrap_or("");
        if format_remaining_time(end_time, Some(now)) == "истёк" {
            continue;
        }
        let bo = safe_i64(lot.get("buyoutPrice"), 0);
        let tk = tier_key(lot.get("additional"));
        if let Some(target) = only_tier {
            if tk != target {
                continue;
            }
        }
        if bo > 0 {
            buyout_raw.push(lot);
        } else {
            bid_raw.push(lot);
        }
    }

    buyout_raw.sort_by(|a, b| {
        let ua = safe_i64(a.get("buyoutPrice"), 0) as f64 / safe_i64(a.get("amount"), 1).max(1) as f64;
        let ub = safe_i64(b.get("buyoutPrice"), 0) as f64 / safe_i64(b.get("amount"), 1).max(1) as f64;
        ua.partial_cmp(&ub).unwrap_or(std::cmp::Ordering::Equal)
    });

    let ceilings = compute_active_ceiling(lots);
    let total_units: i64 = buyout_raw
        .iter()
        .map(|l| safe_i64(l.get("amount"), 1).max(1))
        .sum();

    let mut entries = Vec::with_capacity(buyout_raw.len() + bid_raw.len());
    let mut cum_amt = 0i64;
    let mut unit_prices = Vec::with_capacity(buyout_raw.len());

    for lot in &buyout_raw {
        let amount = safe_i64(lot.get("amount"), 1).max(1);
        let bo = safe_i64(lot.get("buyoutPrice"), 0);
        let cp = safe_i64(lot.get("currentPrice"), 0);
        let unit = bo as f64 / amount as f64;
        cum_amt += amount;
        unit_prices.push(unit);
        let (qlt, ptn) = tier_key(lot.get("additional"));
        let sr = lot
            .get("additional")
            .and_then(|a| a.get("stats_random"))
            .and_then(Value::as_f64);
        let end_iso = lot
            .get("endTime")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let start_iso = lot
            .get("startTime")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        entries.push(OrderBookEntry {
            lot_key: make_lot_key(item_id, lot),
            amount,
            buyout_price: bo,
            current_price: cp,
            unit_price: unit,
            qlt,
            ptn,
            stats_random: sr,
            variant_label: format_item_variant("", lot.get("additional")),
            end_time_str: format_remaining_time(&end_iso, Some(now)),
            end_time_iso: end_iso,
            start_time_iso: start_iso,
            bid_only: false,
            cumulative_amount: cum_amt,
            depth_ratio: if total_units > 0 {
                cum_amt as f64 / total_units as f64
            } else {
                0.0
            },
        });
    }

    let min_unit = unit_prices.first().copied();
    let second_ask_unit = unit_prices.get(1).copied();
    let spread_pct = match (min_unit, second_ask_unit) {
        (Some(m), Some(s)) if m > 0.0 => Some(((s - m) / m) * 100.0),
        _ => None,
    };
    let median_unit = if !unit_prices.is_empty() {
        Some(sorted_median(&unit_prices))
    } else {
        None
    };

    let active_ceiling = only_tier.and_then(|t| ceilings.get(&t).copied());

    if include_bid_only {
        bid_raw.sort_by(|a, b| {
            let pa = safe_i64(a.get("currentPrice"), 0).max(safe_i64(a.get("startPrice"), 0)) as f64
                / safe_i64(a.get("amount"), 1).max(1) as f64;
            let pb = safe_i64(b.get("currentPrice"), 0).max(safe_i64(b.get("startPrice"), 0)) as f64
                / safe_i64(b.get("amount"), 1).max(1) as f64;
            pa.partial_cmp(&pb).unwrap_or(std::cmp::Ordering::Equal)
        });
        for lot in &bid_raw {
            let amount = safe_i64(lot.get("amount"), 1).max(1);
            let cp = safe_i64(lot.get("currentPrice"), 0).max(safe_i64(lot.get("startPrice"), 0));
            let (qlt, ptn) = tier_key(lot.get("additional"));
            let sr = lot
                .get("additional")
                .and_then(|a| a.get("stats_random"))
                .and_then(Value::as_f64);
            let end_iso = lot
                .get("endTime")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let start_iso = lot
                .get("startTime")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            entries.push(OrderBookEntry {
                lot_key: make_lot_key(item_id, lot),
                amount,
                buyout_price: 0,
                current_price: cp,
                unit_price: if cp > 0 { cp as f64 / amount as f64 } else { 0.0 },
                qlt,
                ptn,
                stats_random: sr,
                variant_label: format_item_variant("", lot.get("additional")),
                end_time_str: format_remaining_time(&end_iso, Some(now)),
                end_time_iso: end_iso,
                start_time_iso: start_iso,
                bid_only: true,
                cumulative_amount: 0,
                depth_ratio: 0.0,
            });
        }
    }

    let summary = OrderBookSummary {
        total_lots: buyout_raw.len() + bid_raw.len(),
        buyout_lots: buyout_raw.len(),
        bid_only_lots: bid_raw.len(),
        total_units,
        min_unit,
        second_ask_unit,
        spread_pct,
        median_unit,
        active_ceiling,
    };

    (entries, summary)
}

pub fn analyze_item_market(
    item_id: &str,
    history_prices: &[Value],
    active_lots: &[Value],
    timeframe: &str,
    hide_outliers: bool,
    now_utc: Option<DateTime<Utc>>,
) -> ItemAnalytics {
    let now = now_utc.unwrap_or_else(Utc::now);
    let cutoff = match timeframe {
        "24h" => Some(now - ChronoDuration::hours(24)),
        "3d" => Some(now - ChronoDuration::days(3)),
        "7d" => Some(now - ChronoDuration::days(7)),
        "30d" => Some(now - ChronoDuration::days(30)),
        _ => None,
    };
    let cutoff_24h = now - ChronoDuration::hours(24);
    let cutoff_72h = now - ChronoDuration::hours(72);

    let mut sales = Vec::new();
    let mut by_tier_sales: HashMap<(i32, i32), Vec<f64>> = HashMap::new();
    let mut by_tier_24h: HashMap<(i32, i32), usize> = HashMap::new();
    let mut by_tier_72h: HashMap<(i32, i32), usize> = HashMap::new();
    let mut sales_24h = 0usize;
    let mut sales_72h = 0usize;
    let mut volume_rub_24h = 0.0f64;

    for e in history_prices {
        let price = safe_i64(e.get("price"), 0);
        if price <= 0 {
            continue;
        }
        let amount = safe_i64(e.get("amount"), 1).max(1);
        let time_iso = e
            .get("time")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let dt = parse_iso_dt(&time_iso);
        if let Some(c) = cutoff {
            if let Some(d) = dt {
                if d < c {
                    continue;
                }
            }
        }
        let unit = price as f64 / amount as f64;
        let (qlt, ptn) = tier_key(e.get("additional"));
        let sr = e
            .get("additional")
            .and_then(|a| a.get("stats_random"))
            .and_then(Value::as_f64);
        if let Some(d) = dt {
            if d >= cutoff_72h {
                sales_72h += 1;
                *by_tier_72h.entry((qlt, ptn)).or_insert(0) += 1;
            }
            if d >= cutoff_24h {
                sales_24h += 1;
                *by_tier_24h.entry((qlt, ptn)).or_insert(0) += 1;
                volume_rub_24h += price as f64;
            }
        }
        by_tier_sales.entry((qlt, ptn)).or_default().push(unit);
        sales.push(SaleRecord {
            time_ts: dt.map(|d| d.timestamp() as f64).unwrap_or(0.0),
            time_iso,
            amount,
            price,
            unit_price: unit,
            qlt,
            ptn,
            stats_random: sr,
            variant_label: format_item_variant("", e.get("additional")),
            is_outlier: false,
        });
    }

    sales.sort_by(|a, b| {
        b.time_ts
            .partial_cmp(&a.time_ts)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let all_units: Vec<f64> = sales.iter().map(|s| s.unit_price).collect();
    let clean = if hide_outliers && all_units.len() >= 5 {
        clean_anomalies(&all_units)
    } else {
        let mut s = all_units.clone();
        s.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        s
    };

    if hide_outliers && clean.len() >= 3 {
        let lo = clean[0];
        let hi = clean[clean.len() - 1];
        for rec in &mut sales {
            if rec.unit_price < lo || rec.unit_price > hi {
                rec.is_outlier = true;
            }
        }
    }

    let summary = if !clean.is_empty() {
        let p25 = percentile(&clean, 0.25);
        let p50 = percentile(&clean, 0.50);
        let p75 = percentile(&clean, 0.75);
        let vol = if p50 > 0.0 {
            ((p75 - p25) / p50) * 100.0
        } else {
            0.0
        };
        MarketCardSummary {
            median_unit: Some(p50),
            p25_unit: Some(p25),
            p75_unit: Some(p75),
            min_unit: clean.first().copied(),
            max_unit: clean.last().copied(),
            sales_24h,
            sales_72h,
            total_sales: sales.len(),
            volatility_pct: vol,
            volume_rub_24h,
        }
    } else {
        MarketCardSummary {
            sales_24h,
            sales_72h,
            total_sales: sales.len(),
            volume_rub_24h,
            ..Default::default()
        }
    };

    // Active lots count & min ask per tier
    let mut tier_lots: HashMap<(i32, i32), (usize, f64)> = HashMap::new();
    for lot in active_lots {
        let bo = safe_i64(lot.get("buyoutPrice"), 0);
        if bo <= 0 {
            continue;
        }
        let amt = safe_i64(lot.get("amount"), 1).max(1);
        let u = bo as f64 / amt as f64;
        let tk = tier_key(lot.get("additional"));
        let entry = tier_lots.entry(tk).or_insert((0, f64::MAX));
        entry.0 += 1;
        if u < entry.1 {
            entry.1 = u;
        }
    }

    let mut all_tiers: HashSet<(i32, i32)> = by_tier_sales.keys().copied().collect();
    all_tiers.extend(tier_lots.keys().copied());
    let mut tiers: Vec<TierSummaryRow> = all_tiers
        .into_iter()
        .map(|(qlt, ptn)| {
            let s_units = by_tier_sales.get(&(qlt, ptn)).cloned().unwrap_or_default();
            let mut sorted = s_units.clone();
            sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let (active_count, min_ask) = tier_lots
                .get(&(qlt, ptn))
                .map(|&(c, m)| (c, Some(m)))
                .unwrap_or((0, None));
            let clean_tier = if hide_outliers && sorted.len() >= 5 {
                clean_anomalies(&sorted)
            } else {
                sorted.clone()
            };
            TierSummaryRow {
                qlt,
                ptn,
                label: format_tier_label(qlt, ptn),
                sales_count: sorted.len(),
                median_unit: (!clean_tier.is_empty()).then(|| percentile(&clean_tier, 0.50)),
                p25_unit: (!clean_tier.is_empty()).then(|| percentile(&clean_tier, 0.25)),
                p75_unit: (!clean_tier.is_empty()).then(|| percentile(&clean_tier, 0.75)),
                min_unit: clean_tier.first().copied(),
                max_unit: clean_tier.last().copied(),
                min_ask_unit: min_ask,
                active_lots: active_count,
                sales_24h: by_tier_24h.get(&(qlt, ptn)).copied().unwrap_or(0),
                sales_72h: by_tier_72h.get(&(qlt, ptn)).copied().unwrap_or(0),
            }
        })
        .collect();
    tiers.sort_by_key(|r| (r.qlt, r.ptn));

    ItemAnalytics {
        item_id: item_id.to_string(),
        sales,
        tiers,
        summary,
        timeframe: timeframe.to_string(),
        extra: BTreeMap::new(),
    }
}

pub const NICE_BUCKET_SECS: &[i64] = &[
    1, 5, 15, 60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400, 172800, 345600, 604800,
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChartCluster {
    pub ts: f64,
    pub t_min: f64,
    pub t_max: f64,
    pub unit_price: f64,
    pub min_unit: f64,
    pub max_unit: f64,
    pub sales_count: usize,
    pub total_amount: i64,
    pub total_price: i64,
    pub dominant_qlt: i32,
    pub variants_summary: String,
    pub sample_record: SaleRecord,
}

pub fn pick_cluster_bucket_sec(view_span_sec: f64, plot_width: f64, target_px: f64) -> i64 {
    if view_span_sec <= 0.0 {
        return 0;
    }
    let raw = view_span_sec * (target_px / plot_width.max(100.0));
    if raw < 1.0 {
        return 0;
    }
    let mut chosen = NICE_BUCKET_SECS[0];
    for &b in NICE_BUCKET_SECS {
        if (b as f64) <= raw {
            chosen = b;
        } else {
            break;
        }
    }
    chosen
}

pub fn cluster_chart_points(
    points: &[SaleRecord],
    t_min: f64,
    t_max: f64,
    plot_width: f64,
    enabled: bool,
    is_artefact: bool,
    price_tol_pct: f64,
) -> Vec<ChartCluster> {
    let visible: Vec<&SaleRecord> = points
        .iter()
        .filter(|r| r.time_ts >= t_min && r.time_ts <= t_max && !r.is_outlier)
        .collect();
    if visible.is_empty() {
        return Vec::new();
    }

    let bucket_sec = if enabled && t_max > t_min {
        pick_cluster_bucket_sec(t_max - t_min, plot_width, 20.0)
    } else {
        0
    };

    if bucket_sec == 0 {
        let mut out: Vec<ChartCluster> = visible
            .into_iter()
            .map(|r| ChartCluster {
                ts: r.time_ts,
                t_min: r.time_ts,
                t_max: r.time_ts,
                unit_price: r.unit_price,
                min_unit: r.unit_price,
                max_unit: r.unit_price,
                sales_count: 1,
                total_amount: r.amount,
                total_price: r.price,
                dominant_qlt: r.qlt,
                variants_summary: r.variant_label.clone(),
                sample_record: r.clone(),
            })
            .collect();
        out.sort_by(|a, b| {
            a.ts.partial_cmp(&b.ts)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| {
                    a.unit_price
                        .partial_cmp(&b.unit_price)
                        .unwrap_or(std::cmp::Ordering::Equal)
                })
        });
        return out;
    }

    let mut buckets: HashMap<(i64, i32), Vec<&SaleRecord>> = HashMap::new();
    for r in visible {
        let b_idx = (r.time_ts / bucket_sec as f64).floor() as i64;
        let q_key = if is_artefact { r.qlt } else { 0 };
        buckets.entry((b_idx, q_key)).or_default().push(r);
    }

    let max_ratio = 1.0 + price_tol_pct.max(0.0) * 2.0;
    let mut clusters = Vec::new();

    for ((_, q_key), mut items) in buckets {
        items.sort_by(|a, b| {
            a.unit_price
                .partial_cmp(&b.unit_price)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut groups: Vec<Vec<&SaleRecord>> = Vec::new();
        let mut cur = vec![items[0]];
        let mut anchor = items[0].unit_price;
        for &r in &items[1..] {
            if r.unit_price <= anchor * max_ratio {
                cur.push(r);
            } else {
                groups.push(cur);
                cur = vec![r];
                anchor = r.unit_price;
            }
        }
        groups.push(cur);

        for grp in groups {
            let mut units: Vec<f64> = grp.iter().map(|r| r.unit_price).collect();
            units.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let med_u = sorted_median(&units);
            let mean_ts = grp.iter().map(|r| r.time_ts).sum::<f64>() / grp.len() as f64;
            let t_lo = grp.iter().map(|r| r.time_ts).fold(f64::MAX, f64::min);
            let t_hi = grp.iter().map(|r| r.time_ts).fold(f64::MIN, f64::max);
            let mut vars = Vec::new();
            for r in &grp {
                if !r.variant_label.is_empty() && !vars.contains(&r.variant_label) {
                    vars.push(r.variant_label.clone());
                }
            }
            let variants_summary = if vars.len() <= 2 {
                vars.join(", ")
            } else {
                format!("{} (+{})", vars[0], vars.len() - 1)
            };
            clusters.push(ChartCluster {
                ts: mean_ts,
                t_min: t_lo,
                t_max: t_hi,
                unit_price: med_u,
                min_unit: units[0],
                max_unit: units[units.len() - 1],
                sales_count: grp.len(),
                total_amount: grp.iter().map(|r| r.amount).sum(),
                total_price: grp.iter().map(|r| r.price).sum(),
                dominant_qlt: q_key,
                variants_summary,
                sample_record: grp[0].clone(),
            });
        }
    }

    clusters.sort_by(|a, b| a.ts.partial_cmp(&b.ts).unwrap_or(std::cmp::Ordering::Equal));
    clusters
}

pub fn merge_history_prices(existing: &[Value], incoming: &[Value], max_entries: usize) -> Vec<Value> {
    let mut seen: HashSet<String> = HashSet::new();
    let mut merged: Vec<Value> = Vec::with_capacity(existing.len() + incoming.len());

    let sig = |e: &Value| -> String {
        let t = e.get("time").and_then(Value::as_str).unwrap_or("");
        let p = safe_i64(e.get("price"), 0);
        let a = safe_i64(e.get("amount"), 1);
        let (q, ptn) = tier_key(e.get("additional"));
        format!("{t}|{p}|{a}|{q}|{ptn}")
    };

    for e in existing.iter().chain(incoming.iter()) {
        if !e.is_object() {
            continue;
        }
        let s = sig(e);
        if seen.insert(s) {
            merged.push(e.clone());
        }
    }

    merged.sort_by(|a, b| {
        let ta = a.get("time").and_then(Value::as_str).unwrap_or("");
        let tb = b.get("time").and_then(Value::as_str).unwrap_or("");
        tb.cmp(ta)
    });
    if max_entries > 0 && merged.len() > max_entries {
        merged.truncate(max_entries);
    }
    merged
}

#[derive(Debug, Clone, Default)]
struct HistoryCacheEntry {
    ts: f64,
    prices: std::sync::Arc<Vec<Value>>,
}

#[derive(Serialize)]
struct HistoryCacheEntrySer<'a> {
    ts: f64,
    prices: &'a [Value],
}

#[derive(Serialize)]
struct HistoryCacheFileSer<'a> {
    _schema: u32,
    _compacted: bool,
    entries: HashMap<String, HistoryCacheEntrySer<'a>>,
}

#[derive(Serialize)]
struct DeadCacheFileSer {
    _schema: u32,
    entries: HashMap<String, f64>,
}

#[derive(Serialize)]
struct NonAuctionFileSer {
    _schema: u32,
    excluded: HashMap<String, String>,
    tradable: HashMap<String, f64>,
}

#[derive(Debug, Clone, Default)]
struct DeadCacheEntry {
    ts: f64,
    #[allow(dead_code)]
    reason: String,
}

#[derive(Debug, Default)]
struct NonAuctionState {
    excluded: HashMap<String, String>,
    tradable: HashMap<String, f64>,
}

/// Persistent namespaced DiskCache v2 sharing Python's `history_cache.json`, `dead_cache.json`, and `non_auction.json`.
pub struct DiskCache {
    history_path: PathBuf,
    dead_path: PathBuf,
    non_auction_path: PathBuf,
    history_ttl_sec: f64,
    dead_ttl_sec: f64,
    history: RwLock<HashMap<String, HistoryCacheEntry>>,
    dead: RwLock<HashMap<String, DeadCacheEntry>>,
    non_auction: RwLock<NonAuctionState>,
    history_dirty: AtomicBool,
    dead_dirty: AtomicBool,
    non_auction_dirty: AtomicBool,
}

impl DiskCache {
    pub fn new(
        history_path: PathBuf,
        dead_path: PathBuf,
        non_auction_path: PathBuf,
        history_ttl_sec: f64,
        dead_ttl_sec: f64,
    ) -> Self {
        let cache = Self {
            history_path,
            dead_path,
            non_auction_path,
            history_ttl_sec,
            dead_ttl_sec,
            history: RwLock::new(HashMap::new()),
            dead: RwLock::new(HashMap::new()),
            non_auction: RwLock::new(NonAuctionState::default()),
            history_dirty: AtomicBool::new(false),
            dead_dirty: AtomicBool::new(false),
            non_auction_dirty: AtomicBool::new(false),
        };
        cache.load();
        cache
    }

    pub fn ns_key(mode: &str, region: &str, item_id: &str) -> String {
        format!("{}:{}:{}", mode.trim().to_lowercase(), region.trim().to_lowercase(), item_id.trim())
    }

    pub fn non_auction_key(region: &str, item_id: &str) -> String {
        format!("{}:{}", region.trim().to_lowercase(), item_id.trim())
    }

    fn load(&self) {
        if let Ok(text) = fs::read_to_string(&self.history_path) {
            if let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&text) {
                let entries = root
                    .get("entries")
                    .and_then(Value::as_object)
                    .unwrap_or(&root);
                let mut map = self.history.write();
                for (k, v) in entries {
                    if k.starts_with('_') {
                        continue;
                    }
                    if let Some(obj) = v.as_object() {
                        let ts = safe_f64(obj.get("ts"), 0.0);
                        let prices = obj
                            .get("prices")
                            .and_then(Value::as_array)
                            .cloned()
                            .unwrap_or_default();
                        map.insert(
                            k.clone(),
                            HistoryCacheEntry {
                                ts,
                                prices: std::sync::Arc::new(prices),
                            },
                        );
                    }
                }
            }
        }

        if let Ok(text) = fs::read_to_string(&self.dead_path) {
            if let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&text) {
                let entries = root
                    .get("entries")
                    .and_then(Value::as_object)
                    .unwrap_or(&root);
                let mut map = self.dead.write();
                for (k, v) in entries {
                    if k.starts_with('_') {
                        continue;
                    }
                    if let Some(ts) = v.as_f64() {
                        map.insert(
                            k.clone(),
                            DeadCacheEntry {
                                ts,
                                reason: String::new(),
                            },
                        );
                    } else if let Some(obj) = v.as_object() {
                        let ts = safe_f64(obj.get("ts"), 0.0);
                        let reason = obj
                            .get("reason")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_string();
                        map.insert(k.clone(), DeadCacheEntry { ts, reason });
                    }
                }
            }
        }

        if let Ok(text) = fs::read_to_string(&self.non_auction_path) {
            if let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&text) {
                let mut na = self.non_auction.write();
                if let Some(exc) = root.get("excluded").and_then(Value::as_object) {
                    for (k, v) in exc {
                        if let Some(s) = v.as_str() {
                            na.excluded.insert(k.clone(), s.to_string());
                        }
                    }
                }
                if let Some(tr) = root.get("tradable").and_then(Value::as_object) {
                    for (k, v) in tr {
                        na.tradable.insert(k.clone(), safe_f64(Some(v), 0.0));
                    }
                }
            }
        }
    }

    pub fn get_history(&self, item_id: &str, mode: &str, region: &str) -> Option<Vec<Value>> {
        let key = Self::ns_key(mode, region, item_id);
        let map = self.history.read();
        let entry = map.get(&key)?;
        if (unix_now_sec() - entry.ts) <= self.history_ttl_sec {
            Some((*entry.prices).clone())
        } else {
            None
        }
    }

    pub fn get_history_any_age(&self, item_id: &str, mode: &str, region: &str) -> Option<Vec<Value>> {
        let key = Self::ns_key(mode, region, item_id);
        self.history.read().get(&key).map(|e| (*e.prices).clone())
    }

    pub fn get_history_max_age(
        &self,
        item_id: &str,
        mode: &str,
        region: &str,
        max_age_sec: f64,
    ) -> Option<Vec<Value>> {
        let key = Self::ns_key(mode, region, item_id);
        let map = self.history.read();
        let entry = map.get(&key)?;
        if (unix_now_sec() - entry.ts) <= max_age_sec {
            Some((*entry.prices).clone())
        } else {
            None
        }
    }

    pub fn set_history(&self, item_id: &str, prices: Vec<Value>, mode: &str, region: &str) {
        let key = Self::ns_key(mode, region, item_id);
        let slim = compact_history(&prices);
        let mut map = self.history.write();
        let merged = if let Some(prev) = map.get(&key) {
            if !prev.prices.is_empty() && !slim.is_empty() {
                merge_history_prices(&prev.prices, &slim, 4000)
            } else {
                slim
            }
        } else {
            slim
        };
        map.insert(
            key,
            HistoryCacheEntry {
                ts: unix_now_sec(),
                prices: std::sync::Arc::new(merged),
            },
        );
        self.history_dirty.store(true, Ordering::Release);
    }

    pub fn is_dead(&self, item_id: &str, mode: &str, region: &str) -> bool {
        let key = Self::ns_key(mode, region, item_id);
        let map = self.dead.read();
        map.get(&key)
            .map(|e| (unix_now_sec() - e.ts) <= self.dead_ttl_sec)
            .unwrap_or(false)
    }

    pub fn mark_dead(&self, item_id: &str, reason: &str, mode: &str, region: &str) {
        let key = Self::ns_key(mode, region, item_id);
        self.dead.write().insert(
            key,
            DeadCacheEntry {
                ts: unix_now_sec(),
                reason: reason.to_string(),
            },
        );
        self.dead_dirty.store(true, Ordering::Release);
    }

    pub fn clear_dead(&self, item_id: &str, mode: &str, region: &str) {
        let key = Self::ns_key(mode, region, item_id);
        if self.dead.write().remove(&key).is_some() {
            self.dead_dirty.store(true, Ordering::Release);
        }
    }

    pub fn clear_all_dead(&self) -> usize {
        let mut dead = self.dead.write();
        let count = dead.len();
        if count > 0 {
            dead.clear();
            self.dead_dirty.store(true, Ordering::Release);
        }
        count
    }

    pub fn get_non_auction_ids(&self, region: &str) -> HashSet<String> {
        let prefix = format!("{}:", region.trim().to_lowercase());
        let na = self.non_auction.read();
        let mut set: HashSet<String> = KNOWN_NON_AUCTION_IDS.iter().map(|s| s.to_string()).collect();
        for k in na.excluded.keys() {
            if let Some(id) = k.strip_prefix(&prefix) {
                set.insert(id.to_string());
            }
        }
        set
    }

    pub fn is_known_tradable(&self, region: &str, item_id: &str) -> bool {
        let key = Self::non_auction_key(region, item_id);
        self.non_auction.read().tradable.contains_key(&key)
    }

    pub fn mark_tradable(&self, region: &str, item_id: &str) {
        let key = Self::non_auction_key(region, item_id);
        let mut na = self.non_auction.write();
        if na.excluded.remove(&key).is_some() || !na.tradable.contains_key(&key) {
            na.tradable.insert(key, unix_now_sec());
            self.non_auction_dirty.store(true, Ordering::Release);
        }
    }

    pub fn mark_non_auction(&self, region: &str, item_id: &str) {
        let key = Self::non_auction_key(region, item_id);
        let mut na = self.non_auction.write();
        if na.tradable.contains_key(&key) {
            return;
        }
        if !na.excluded.contains_key(&key) {
            na.excluded.insert(key, Utc::now().to_rfc3339());
            self.non_auction_dirty.store(true, Ordering::Release);
        }
    }

    pub fn save_if_dirty(&self) {
        if self.history_dirty.swap(false, Ordering::AcqRel) {
            // Snapshot Arc handles quickly under read lock, then serialize off-lock without cloning Value trees.
            let snapshot: Vec<(String, f64, std::sync::Arc<Vec<Value>>)> = self
                .history
                .read()
                .iter()
                .map(|(k, v)| (k.clone(), v.ts, std::sync::Arc::clone(&v.prices)))
                .collect();
            let mut entries: HashMap<String, HistoryCacheEntrySer<'_>> =
                HashMap::with_capacity(snapshot.len());
            for (k, ts, prices) in &snapshot {
                entries.insert(
                    k.clone(),
                    HistoryCacheEntrySer {
                        ts: *ts,
                        prices: prices.as_slice(),
                    },
                );
            }
            let payload = HistoryCacheFileSer {
                _schema: 2,
                _compacted: true,
                entries,
            };
            if atomic_write_json(&self.history_path, &payload, false).is_err() {
                self.history_dirty.store(true, Ordering::Release);
            }
        }

        if self.dead_dirty.swap(false, Ordering::AcqRel) {
            let cutoff = unix_now_sec() - self.dead_ttl_sec;
            let entries: HashMap<String, f64> = {
                let mut map = self.dead.write();
                map.retain(|_, v| v.ts >= cutoff);
                map.iter().map(|(k, v)| (k.clone(), v.ts)).collect()
            };
            let payload = DeadCacheFileSer {
                _schema: 2,
                entries,
            };
            if atomic_write_json(&self.dead_path, &payload, false).is_err() {
                self.dead_dirty.store(true, Ordering::Release);
            }
        }

        if self.non_auction_dirty.swap(false, Ordering::AcqRel) {
            let payload = {
                let na = self.non_auction.read();
                NonAuctionFileSer {
                    _schema: 2,
                    excluded: na.excluded.clone(),
                    tradable: na.tradable.clone(),
                }
            };
            if atomic_write_json(&self.non_auction_path, &payload, false).is_err() {
                self.non_auction_dirty.store(true, Ordering::Release);
            }
        }
    }

    pub async fn save_if_dirty_async(self: &std::sync::Arc<Self>) {
        if !self.history_dirty.load(Ordering::Acquire)
            && !self.dead_dirty.load(Ordering::Acquire)
            && !self.non_auction_dirty.load(Ordering::Acquire)
        {
            return;
        }
        let me = std::sync::Arc::clone(self);
        let _ = tokio::task::spawn_blocking(move || {
            me.save_if_dirty();
        })
        .await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_sale(price: i64, amount: i64, qlt: i32, ptn: i32, time_iso: &str) -> Value {
        json!({
            "price": price,
            "amount": amount,
            "time": time_iso,
            "additional": { "qlt": qlt, "ptn": ptn }
        })
    }

    fn mk_lot(buyout: i64, amount: i64, qlt: i32, ptn: i32, end_iso: &str) -> Value {
        json!({
            "buyoutPrice": buyout,
            "amount": amount,
            "endTime": end_iso,
            "startTime": "2026-06-15T10:00:00Z",
            "additional": { "qlt": qlt, "ptn": ptn }
        })
    }

    #[test]
    fn test_format_roll_pct_bounds_and_symmetry() {
        assert_eq!(format_roll_pct(0.0), 50);
        assert!(format_roll_pct(3.0) >= 95);
        assert!(format_roll_pct(-3.0) <= 5);
        assert_eq!(format_roll_pct(f64::NAN), 50);
    }

    #[test]
    fn test_tier_isolation_never_leaks_across_qualities() {
        let now = parse_iso_dt("2026-06-15T12:00:00Z").unwrap();
        let future = "2026-06-16T12:00:00Z";
        let recent = "2026-06-15T11:00:00Z";

        let item = ItemInfo {
            item_id: "art1".to_string(),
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
        };

        // History only for qlt=4 (1_000_000)
        let history = vec![
            mk_sale(1_000_000, 1, 4, 0, recent),
            mk_sale(1_050_000, 1, 4, 0, recent),
            mk_sale(980_000, 1, 4, 0, recent),
        ];
        // Lot is qlt=0 at 100_000 — must NOT be matched against qlt=4 history!
        let lots = vec![mk_lot(100_000, 1, 0, 0, future)];
        let deals = evaluate_lots(&item, &lots, &history, 5.0, 8.0, 0.0, None, false, Some(now), Some(true), false);
        assert!(deals.is_empty());
    }

    #[test]
    fn test_expired_lot_filtered_and_bid_only_separated() {
        let now = parse_iso_dt("2026-06-15T12:00:00Z").unwrap();
        let lots = vec![
            mk_lot(1000, 1, 0, 0, "2026-06-15T11:00:00Z"), // expired
            mk_lot(2000, 1, 0, 0, "2026-06-16T12:00:00Z"), // active buyout
            json!({ "buyoutPrice": 0, "currentPrice": 500, "amount": 1, "endTime": "2026-06-16T12:00:00Z" }),
        ];
        let (entries, summary) = build_order_book("x", &lots, None, Some(now), true);
        assert_eq!(summary.buyout_lots, 1);
        assert_eq!(summary.bid_only_lots, 1);
        assert_eq!(entries.len(), 2);
        assert!(!entries[0].bid_only);
        assert!(entries[1].bid_only);
    }

    #[test]
    fn test_reliability_thresholds_and_clean_anomalies() {
        let (_, l_good) = compute_reliability_score(Some(20), 12, Some(0.10), "рынок", true, Some(1.0), Some(18.0), None, 20.0);
        assert_eq!(l_good, "Смело");
        let (_, l_risk) = compute_reliability_score(Some(0), 0, Some(0.75), "лоты", false, Some(900.0), Some(1.0), Some(10.0), 60.0);
        assert_eq!(l_risk, "Риск");

        let noisy = vec![100.0, 102.0, 99.0, 101.0, 98.0, 100.0, 9999.0];
        let cleaned = clean_anomalies(&noisy);
        assert!(!cleaned.contains(&9999.0));
    }

    #[test]
    fn test_disk_cache_v2_roundtrip_and_merge_history() {
        let dir = std::env::temp_dir().join(format!("stalzone_cache_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let cache = DiskCache::new(
            dir.join("history_cache.json"),
            dir.join("dead_cache.json"),
            dir.join("non_auction.json"),
            3600.0,
            3600.0,
        );
        let s1 = mk_sale(1000, 1, 0, 0, "2026-06-15T10:00:00Z");
        cache.set_history("40vn", vec![s1.clone()], "demo", "ru");
        cache.mark_dead("dead1", "never_sold", "demo", "ru");
        cache.mark_tradable("ru", "40vn");
        cache.save_if_dirty();

        let reloaded = DiskCache::new(
            dir.join("history_cache.json"),
            dir.join("dead_cache.json"),
            dir.join("non_auction.json"),
            3600.0,
            3600.0,
        );
        assert_eq!(reloaded.get_history("40vn", "demo", "ru").unwrap().len(), 1);
        assert!(reloaded.is_dead("dead1", "demo", "ru"));
        assert!(reloaded.is_known_tradable("ru", "40vn"));

        let s2 = mk_sale(1200, 1, 0, 0, "2026-06-15T11:00:00Z");
        let merged = merge_history_prices(&[s1.clone()], &[s1, s2], 10);
        assert_eq!(merged.len(), 2);
        assert_eq!(merged[0]["price"], 1200);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_cluster_chart_points() {
        let mk_rec = |ts: f64, unit: f64| SaleRecord {
            time_iso: String::new(),
            time_ts: ts,
            amount: 1,
            price: unit as i64,
            unit_price: unit,
            qlt: 0,
            ptn: 0,
            stats_random: None,
            variant_label: String::new(),
            is_outlier: false,
        };
        let pts = vec![mk_rec(100.0, 1000.0), mk_rec(110.0, 1010.0), mk_rec(120.0, 5000.0)];
        let clusters = cluster_chart_points(&pts, 0.0, 86400.0, 500.0, true, false, 0.035);
        assert_eq!(clusters.len(), 2);
        assert_eq!(clusters[0].sales_count, 2);
        assert_eq!(clusters[1].sales_count, 1);
    }
}
