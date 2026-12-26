use std::collections::BTreeMap;
use std::fs;
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use chrono::{DateTime, NaiveDateTime, TimeZone, Utc};
use serde::{Deserialize, Serialize};
use thiserror::Error;

pub const ALL_QUALITIES: [i32; 6] = [0, 1, 2, 3, 4, 5];
pub const MIN_UPGRADE_LEVEL: i32 = 0;
pub const MAX_UPGRADE_LEVEL: i32 = 15;

#[derive(Debug, Error, Clone)]
pub enum AppError {
    #[error("{0}")]
    ApiAuth(String),
    #[error("{0}")]
    ApiNotFound(String),
    #[error("{0}")]
    ApiPrivateProfile(String),
    #[error("{0}")]
    ApiRateLimit(String),
    #[error("{0}")]
    Api(String),
    #[error("{0}")]
    Io(String),
    #[error("{0}")]
    Parse(String),
    #[error("{0}")]
    Other(String),
}

impl Serialize for AppError {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        serializer.serialize_str(&self.to_string())
    }
}

impl From<std::io::Error> for AppError {
    fn from(err: std::io::Error) -> Self {
        Self::Io(err.to_string())
    }
}

impl From<serde_json::Error> for AppError {
    fn from(err: serde_json::Error) -> Self {
        Self::Parse(err.to_string())
    }
}

impl From<reqwest::Error> for AppError {
    fn from(err: reqwest::Error) -> Self {
        Self::Api(err.to_string())
    }
}

/// Atomically write JSON payload to `path` using a same-directory `.tmp` file with Windows retry.
pub fn atomic_write_json<T: Serialize + ?Sized>(
    path: &Path,
    payload: &T,
    pretty: bool,
) -> Result<(), AppError> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)?;
        }
    }
    let file_name = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("data.json");
    let pid = std::process::id();
    let tid = format!("{:?}", thread::current().id())
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect::<String>();
    let tmp = path.with_file_name(format!("{file_name}.{pid}.{tid}.tmp"));

    let write_res = (|| -> Result<(), AppError> {
        let file = fs::File::create(&tmp)?;
        let mut writer = BufWriter::with_capacity(256 * 1024, file);
        if pretty {
            serde_json::to_writer_pretty(&mut writer, payload)?;
        } else {
            serde_json::to_writer(&mut writer, payload)?;
        }
        writer.flush()?;
        Ok(())
    })();

    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp);
        return Err(err);
    }

    let mut last_err: Option<std::io::Error> = None;
    for delay_ms in [0u64, 20, 50, 100] {
        if delay_ms > 0 {
            thread::sleep(Duration::from_millis(delay_ms));
        }
        match fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            Err(err) => {
                // On Windows, rename fails if destination exists and is temporarily locked or
                // under some filesystems; try removing destination then retrying rename.
                last_err = Some(err);
                #[cfg(windows)]
                {
                    if path.exists() {
                        if fs::remove_file(path).is_ok() {
                            if fs::rename(&tmp, path).is_ok() {
                                return Ok(());
                            }
                        }
                    }
                }
            }
        }
    }

    let _ = fs::remove_file(&tmp);
    Err(AppError::Io(
        last_err
            .map(|e| e.to_string())
            .unwrap_or_else(|| "atomic rename failed".to_string()),
    ))
}

/// Resolve the shared repository / portable application base directory containing `data/` and `assets/`.
pub fn resolve_base_dir() -> PathBuf {
    if let Ok(env_dir) = std::env::var("STALZONE_BASE_DIR") {
        let trimmed = env_dir.trim();
        if !trimmed.is_empty() {
            let p = PathBuf::from(trimmed);
            if p.is_dir() {
                return p;
            }
        }
    }

    let has_shared_dirs = |p: &Path| p.join("data").is_dir() || p.join("assets").is_dir();

    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent();
        for _ in 0..8 {
            if let Some(dir) = cur {
                if has_shared_dirs(dir) {
                    return dir.to_path_buf();
                }
                cur = dir.parent();
            } else {
                break;
            }
        }
    }

    if let Ok(cwd) = std::env::current_dir() {
        let mut cur = Some(cwd.as_path());
        for _ in 0..5 {
            if let Some(dir) = cur {
                if has_shared_dirs(dir) {
                    return dir.to_path_buf();
                }
                cur = dir.parent();
            } else {
                break;
            }
        }
        return cwd;
    }

    PathBuf::from(".")
}

/// Resolve a bundled relative asset path inside `BASE_DIR`, exe dir, or current dir.
pub fn resolve_local_asset_path(rel_path: &str) -> Option<PathBuf> {
    if rel_path.is_empty()
        || rel_path.starts_with("http://")
        || rel_path.starts_with("https://")
        || rel_path.starts_with('/')
    {
        return None;
    }

    let mut candidates = Vec::new();
    candidates.push(resolve_base_dir().join(rel_path));
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            candidates.push(parent.join(rel_path));
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join(rel_path));
    }

    for cand in candidates {
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

/// Format a number with space thousands separator (e.g. `1 250 000`).
pub fn fmt_rub(val: f64) -> String {
    if !val.is_finite() {
        return "0".to_string();
    }
    let rounded = val.round() as i64;
    let negative = rounded < 0;
    let digits = rounded.unsigned_abs().to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3 + 1);
    if negative {
        out.push('-');
    }
    let len = digits.len();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (len - i) % 3 == 0 {
            out.push(' ');
        }
        out.push(ch);
    }
    out
}

/// Parse an ISO-8601 timestamp string into `DateTime<Utc>`.
pub fn parse_iso_dt(ts: &str) -> Option<DateTime<Utc>> {
    let s = ts.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        return Some(dt.with_timezone(&Utc));
    }
    // Handle naive ISO timestamps like "2026-01-01T12:00:00"
    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S",
    ] {
        if let Ok(ndt) = NaiveDateTime::parse_from_str(s, fmt) {
            return Some(Utc.from_utc_datetime(&ndt));
        }
    }
    None
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ItemInfo {
    pub item_id: String,
    pub name_ru: String,
    pub name_en: String,
    pub category: String,
    pub category_ru: String,
    pub color: String,
    pub status: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub subcategory: String,
    #[serde(default)]
    pub subcategory_ru: String,
    #[serde(default)]
    pub search_aliases: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScanMetrics {
    #[serde(default)]
    pub items_per_sec: f64,
    #[serde(default)]
    pub eta_sec: f64,
    #[serde(default)]
    pub skipped_dead: usize,
    #[serde(default)]
    pub skipped_cold: usize,
    #[serde(default)]
    pub skipped_cheap: usize,
    #[serde(default)]
    pub skipped_filter: usize,
    #[serde(default)]
    pub cache_hit_pct: f64,
    #[serde(default)]
    pub cycle_num: usize,
    #[serde(default)]
    pub cycle_elapsed_sec: f64,
    #[serde(default)]
    pub active_workers: usize,
    #[serde(default)]
    pub coalesced_requests: usize,
}

impl Default for ScanMetrics {
    fn default() -> Self {
        Self {
            items_per_sec: 0.0,
            eta_sec: 0.0,
            skipped_dead: 0,
            skipped_cold: 0,
            skipped_cheap: 0,
            skipped_filter: 0,
            cache_hit_pct: 0.0,
            cycle_num: 0,
            cycle_elapsed_sec: 0.0,
            active_workers: 0,
            coalesced_requests: 0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DealResult {
    pub lot_key: String,
    pub item_id: String,
    pub item_name: String,
    pub display_name: String,
    pub category_ru: String,
    pub amount: i64,
    pub buyout_price: i64,
    pub unit_buyout: f64,
    pub market_unit: f64,
    pub market_source: String,
    pub profit_unit: f64,
    pub profit_total: f64,
    pub profit_pct: f64,
    pub end_time_str: String,
    pub is_watchlist: bool,
    #[serde(default)]
    pub end_time_iso: String,
    #[serde(default)]
    pub volatile: bool,
    #[serde(default)]
    pub is_common_artefact: bool,
    #[serde(default)]
    pub tier: (i32, i32),
    #[serde(default)]
    pub category: String,
    #[serde(default = "default_color")]
    pub item_color: String,
    #[serde(default)]
    pub sales_24h: Option<i64>,
    #[serde(default)]
    pub sales_24h_tier: Option<i64>,
    #[serde(default)]
    pub sales_24h_capped: bool,
    #[serde(default)]
    pub is_tiered: bool,
    #[serde(default)]
    pub sales_72h: Option<i64>,
    #[serde(default)]
    pub order_book_count: Option<i64>,
    #[serde(default = "default_reliability")]
    pub reliability_score: i32,
    #[serde(default = "default_reliability_label")]
    pub reliability_label: String,
    #[serde(default)]
    pub discount_pct: f64,
    #[serde(default)]
    pub start_time_iso: String,
    #[serde(default)]
    pub first_seen_ts: f64,
    #[serde(default)]
    pub second_ask_unit: Option<f64>,
    #[serde(default)]
    pub spread_to_second_pct: Option<f64>,
    #[serde(default)]
    pub deal_reason: String,
}

fn default_color() -> String {
    "DEFAULT".to_string()
}

fn default_reliability() -> i32 {
    50
}

fn default_reliability_label() -> String {
    "Осторожно".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrderBookEntry {
    pub lot_key: String,
    pub amount: i64,
    pub buyout_price: i64,
    pub current_price: i64,
    pub unit_price: f64,
    pub qlt: i32,
    pub ptn: i32,
    pub stats_random: Option<f64>,
    #[serde(default)]
    pub variant_label: String,
    #[serde(default)]
    pub end_time_iso: String,
    #[serde(default)]
    pub end_time_str: String,
    #[serde(default)]
    pub start_time_iso: String,
    #[serde(default)]
    pub bid_only: bool,
    #[serde(default)]
    pub cumulative_amount: i64,
    #[serde(default)]
    pub depth_ratio: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct OrderBookSummary {
    pub total_lots: usize,
    pub buyout_lots: usize,
    pub bid_only_lots: usize,
    pub total_units: i64,
    pub min_unit: Option<f64>,
    pub second_ask_unit: Option<f64>,
    pub spread_pct: Option<f64>,
    pub median_unit: Option<f64>,
    pub active_ceiling: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SaleRecord {
    pub time_iso: String,
    pub time_ts: f64,
    pub amount: i64,
    pub price: i64,
    pub unit_price: f64,
    pub qlt: i32,
    pub ptn: i32,
    pub stats_random: Option<f64>,
    #[serde(default)]
    pub variant_label: String,
    #[serde(default)]
    pub is_outlier: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct TierSummaryRow {
    pub qlt: i32,
    pub ptn: i32,
    pub label: String,
    pub sales_count: usize,
    pub median_unit: Option<f64>,
    #[serde(default)]
    pub p25_unit: Option<f64>,
    #[serde(default)]
    pub p75_unit: Option<f64>,
    pub min_unit: Option<f64>,
    pub max_unit: Option<f64>,
    pub min_ask_unit: Option<f64>,
    pub active_lots: usize,
    #[serde(default)]
    pub sales_24h: usize,
    #[serde(default)]
    pub sales_72h: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct MarketCardSummary {
    pub median_unit: Option<f64>,
    pub p25_unit: Option<f64>,
    pub p75_unit: Option<f64>,
    pub min_unit: Option<f64>,
    pub max_unit: Option<f64>,
    pub sales_24h: usize,
    pub sales_72h: usize,
    pub total_sales: usize,
    pub volatility_pct: f64,
    pub volume_rub_24h: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ItemAnalytics {
    pub item_id: String,
    pub sales: Vec<SaleRecord>,
    pub tiers: Vec<TierSummaryRow>,
    pub summary: MarketCardSummary,
    #[serde(default)]
    pub timeframe: String,
    #[serde(default)]
    pub extra: BTreeMap<String, serde_json::Value>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_fmt_rub() {
        assert_eq!(fmt_rub(0.0), "0");
        assert_eq!(fmt_rub(999.0), "999");
        assert_eq!(fmt_rub(1000.0), "1 000");
        assert_eq!(fmt_rub(1250000.4), "1 250 000");
        assert_eq!(fmt_rub(-45000.0), "-45 000");
        assert_eq!(fmt_rub(f64::NAN), "0");
    }

    #[test]
    fn test_parse_iso_dt() {
        assert!(parse_iso_dt("2026-06-15T12:30:45Z").is_some());
        assert!(parse_iso_dt("2026-06-15T12:30:45.123+03:00").is_some());
        assert!(parse_iso_dt("2026-06-15T12:30:45").is_some());
        assert!(parse_iso_dt("").is_none());
        assert!(parse_iso_dt("not-a-date").is_none());
    }

    #[test]
    fn test_atomic_write_json_roundtrip() {
        let dir = std::env::temp_dir().join(format!("stalzone_test_atomic_{}", std::process::id()));
        let path = dir.join("sample.json");
        let payload = serde_json::json!({ "ok": true, "value": 42 });
        atomic_write_json(&path, &payload, true).unwrap();
        let read_back: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(read_back, payload);
        let _ = fs::remove_dir_all(&dir);
    }
}
