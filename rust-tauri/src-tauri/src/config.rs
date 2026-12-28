use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::models::{atomic_write_json, AppError, ALL_QUALITIES, MAX_UPGRADE_LEVEL, MIN_UPGRADE_LEVEL};

const SECRET_FIELDS: [&str; 4] = [
    "client_id",
    "client_secret",
    "bearer_token",
    "loot_vision_api_key",
];

pub fn default_credentials_path() -> PathBuf {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("StalzoneAuctionMonitor").join("credentials.json")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct MonitorConfig {
    pub mode: String,
    pub region: String,
    pub speed: String,
    pub commission_pct: f64,
    pub min_profit_pct: f64,
    pub min_profit_total: f64,
    pub cycle_delay_sec: i64,
    pub sound_enabled: bool,
    pub sound_preset: String,
    pub sound_custom_path: String,
    pub show_common_artefacts: bool,
    pub allowed_qualities: Vec<i32>,
    pub min_upgrade_level: i32,
    pub max_upgrade_level: i32,
    pub allowed_upgrades: Option<Vec<i32>>,
    pub selected_categories: Vec<String>,
    pub category_selected_items: BTreeMap<String, Vec<String>>,
    pub watchlist: BTreeMap<String, Option<f64>>,
    pub client_id: String,
    pub client_secret: String,
    pub bearer_token: String,
    pub min_reliability: i32,
    pub snow_enabled: bool,
    pub loot_engine: String,
    pub loot_min_confidence: f64,
    pub loot_index_version: i32,
    pub loot_vision_provider: String,
    pub loot_vision_model: String,
    pub loot_vision_base_url: String,
    pub loot_vision_api_key: String,
    /// Preserves unknown JSON fields written by Python or future versions.
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

impl Default for MonitorConfig {
    fn default() -> Self {
        Self {
            mode: "demo".to_string(),
            region: "ru".to_string(),
            speed: "auto_max".to_string(),
            commission_pct: 5.0,
            min_profit_pct: 8.0,
            min_profit_total: 0.0,
            cycle_delay_sec: 1,
            sound_enabled: true,
            sound_preset: "kawaii".to_string(),
            sound_custom_path: String::new(),
            show_common_artefacts: true,
            allowed_qualities: ALL_QUALITIES.to_vec(),
            min_upgrade_level: MIN_UPGRADE_LEVEL,
            max_upgrade_level: MAX_UPGRADE_LEVEL,
            allowed_upgrades: None,
            selected_categories: vec!["artefact".to_string(), "misc".to_string()],
            category_selected_items: BTreeMap::new(),
            watchlist: BTreeMap::new(),
            client_id: String::new(),
            client_secret: String::new(),
            bearer_token: String::new(),
            min_reliability: 0,
            snow_enabled: true,
            loot_engine: "local".to_string(),
            loot_min_confidence: 0.68,
            loot_index_version: 2,
            loot_vision_provider: "gemini".to_string(),
            loot_vision_model: "gemini-2.5-flash".to_string(),
            loot_vision_base_url: String::new(),
            loot_vision_api_key: String::new(),
            extra: BTreeMap::new(),
        }
    }
}

impl MonitorConfig {
    pub fn load(path: &Path, credentials_path: Option<&Path>) -> Self {
        let cred_path = credentials_path
            .map(PathBuf::from)
            .unwrap_or_else(default_credentials_path);
        let mut cfg = Self::default();
        let mut legacy_secrets: BTreeMap<String, String> = BTreeMap::new();

        let mut has_allowed_qualities = false;
        let mut has_allowed_upgrades = false;
        let mut has_show_common = false;
        let mut raw_show_common = true;
        let mut raw_loot_idx_ver: i32 = 0;

        if path.exists() {
            if let Ok(text) = fs::read_to_string(path) {
                if let Ok(Value::Object(mut map)) = serde_json::from_str::<Value>(&text) {
                    has_allowed_qualities = map.contains_key("allowed_qualities");
                    has_allowed_upgrades = map.contains_key("allowed_upgrades");
                    has_show_common = map.contains_key("show_common_artefacts");
                    raw_loot_idx_ver = map
                        .get("loot_index_version")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0) as i32;
                    if has_show_common {
                        raw_show_common = map
                            .get("show_common_artefacts")
                            .and_then(|v| v.as_bool())
                            .unwrap_or(true);
                    }

                    for key in SECRET_FIELDS {
                        if let Some(val) = map.remove(key) {
                            if let Some(s) = val.as_str() {
                                let trimmed = s.trim();
                                if !trimmed.is_empty() {
                                    legacy_secrets.insert(key.to_string(), trimmed.to_string());
                                }
                            }
                        }
                    }

                    if let Ok(parsed) = serde_json::from_value::<MonitorConfig>(Value::Object(map)) {
                        cfg = parsed;
                    }
                }
            }
        }

        // Normalize allowed_qualities
        if !has_allowed_qualities {
            if has_show_common && !raw_show_common {
                cfg.allowed_qualities = ALL_QUALITIES.iter().copied().filter(|&q| q != 0).collect();
            } else {
                cfg.allowed_qualities = ALL_QUALITIES.to_vec();
            }
        } else {
            let mut set = BTreeSet::new();
            for q in cfg.allowed_qualities {
                if (0..=5).contains(&q) {
                    set.insert(q);
                }
            }
            cfg.allowed_qualities = set.into_iter().collect();
        }

        // Clamp upgrade levels
        cfg.min_upgrade_level = cfg.min_upgrade_level.clamp(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL);
        cfg.max_upgrade_level = cfg.max_upgrade_level.clamp(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL);
        if cfg.min_upgrade_level > cfg.max_upgrade_level {
            cfg.max_upgrade_level = cfg.min_upgrade_level;
        }

        if has_allowed_upgrades {
            if let Some(upgs) = cfg.allowed_upgrades.take() {
                let mut set = BTreeSet::new();
                for u in upgs {
                    if (MIN_UPGRADE_LEVEL..=MAX_UPGRADE_LEVEL).contains(&u) {
                        set.insert(u);
                    }
                }
                if set.is_empty() || set.len() == (MAX_UPGRADE_LEVEL - MIN_UPGRADE_LEVEL + 1) as usize {
                    cfg.allowed_upgrades = None;
                } else {
                    cfg.allowed_upgrades = Some(set.into_iter().collect());
                }
            }
        } else if cfg.min_upgrade_level > MIN_UPGRADE_LEVEL || cfg.max_upgrade_level < MAX_UPGRADE_LEVEL {
            cfg.allowed_upgrades = Some((cfg.min_upgrade_level..=cfg.max_upgrade_level).collect());
        } else {
            cfg.allowed_upgrades = None;
        }

        cfg.show_common_artefacts = cfg.allowed_qualities.contains(&0);

        // Clamp numeric fields
        cfg.commission_pct = if cfg.commission_pct.is_finite() {
            cfg.commission_pct.clamp(0.0, 50.0)
        } else {
            5.0
        };
        cfg.min_profit_pct = if cfg.min_profit_pct.is_finite() {
            cfg.min_profit_pct.clamp(0.0, 10000.0)
        } else {
            8.0
        };
        cfg.min_profit_total = if cfg.min_profit_total.is_finite() {
            cfg.min_profit_total.max(0.0)
        } else {
            0.0
        };
        cfg.cycle_delay_sec = cfg.cycle_delay_sec.clamp(1, 3600);
        cfg.min_reliability = cfg.min_reliability.clamp(0, 100);

        // Clean watchlist
        let mut clean_wl = BTreeMap::new();
        for (wk, wv) in cfg.watchlist {
            let k = wk.trim().to_string();
            if k.is_empty() {
                continue;
            }
            let cleaned_val = wv.filter(|v| v.is_finite() && *v > 0.0);
            clean_wl.insert(k, cleaned_val);
        }
        cfg.watchlist = clean_wl;

        // Loot settings & migration
        if cfg.loot_engine != "local" && cfg.loot_engine != "vision" {
            cfg.loot_engine = "local".to_string();
        }
        cfg.loot_min_confidence = if cfg.loot_min_confidence.is_finite() {
            cfg.loot_min_confidence.clamp(0.35, 0.90)
        } else {
            0.68
        };
        if raw_loot_idx_ver < 2 {
            if cfg.loot_min_confidence < 0.65 {
                cfg.loot_min_confidence = 0.68;
            }
            cfg.loot_index_version = 2;
        }
        if cfg.loot_vision_provider != "gemini" && cfg.loot_vision_provider != "openai" {
            cfg.loot_vision_provider = "gemini".to_string();
        }
        let model = cfg.loot_vision_model.trim();
        cfg.loot_vision_model = if model.is_empty() {
            "gemini-2.5-flash".to_string()
        } else {
            model.to_string()
        };
        cfg.loot_vision_base_url = cfg.loot_vision_base_url.trim().to_string();

        // Deduplicate selected_categories
        let mut clean_cats = Vec::new();
        let mut seen_cats = BTreeSet::new();
        for c in cfg.selected_categories {
            let cs = c.trim().to_string();
            if !cs.is_empty() && seen_cats.insert(cs.clone()) {
                clean_cats.push(cs);
            }
        }
        cfg.selected_categories = clean_cats;

        // Clean category_selected_items
        let mut clean_cat_items = BTreeMap::new();
        for (raw_cat, raw_ids) in cfg.category_selected_items {
            let cat_k = raw_cat.trim().to_string();
            if cat_k.is_empty() {
                continue;
            }
            let mut dedup_ids = Vec::new();
            let mut seen_ids = BTreeSet::new();
            for raw_id in raw_ids {
                let iid = raw_id.trim().to_string();
                if !iid.is_empty() && seen_ids.insert(iid.clone()) {
                    dedup_ids.push(iid);
                }
            }
            if !dedup_ids.is_empty() {
                if seen_cats.insert(cat_k.clone()) {
                    cfg.selected_categories.push(cat_k.clone());
                }
                clean_cat_items.insert(cat_k, dedup_ids);
            }
        }
        cfg.category_selected_items = clean_cat_items;

        // Load secrets from credentials.json
        let mut cred_has_secrets = false;
        if cred_path.exists() {
            if let Ok(text) = fs::read_to_string(&cred_path) {
                if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&text) {
                    for key in SECRET_FIELDS {
                        if let Some(s) = map.get(key).and_then(|v| v.as_str()) {
                            let trimmed = s.trim();
                            if !trimmed.is_empty() {
                                cfg.set_secret(key, trimmed.to_string());
                                cred_has_secrets = true;
                            }
                        }
                    }
                }
            }
        }

        // Migrate legacy secrets out of config.json into credentials.json
        if !legacy_secrets.is_empty() {
            if !cred_has_secrets {
                for (k, v) in &legacy_secrets {
                    cfg.set_secret(k, v.clone());
                }
            }
            let _ = cfg.save(path, Some(&cred_path), true);
        }

        // Apply environment variable overrides
        cfg.apply_env_overrides();
        cfg
    }

    fn set_secret(&mut self, key: &str, value: String) {
        match key {
            "client_id" => self.client_id = value,
            "client_secret" => self.client_secret = value,
            "bearer_token" => self.bearer_token = value,
            "loot_vision_api_key" => self.loot_vision_api_key = value,
            _ => {}
        }
    }

    pub fn apply_env_overrides(&mut self) {
        for (env_key, field_key) in [
            ("STALZONE_CLIENT_ID", "client_id"),
            ("STALZONE_CLIENT_SECRET", "client_secret"),
            ("STALZONE_BEARER_TOKEN", "bearer_token"),
            ("STALZONE_VISION_API_KEY", "loot_vision_api_key"),
        ] {
            if let Ok(v) = std::env::var(env_key) {
                let trimmed = v.trim();
                if !trimmed.is_empty() {
                    self.set_secret(field_key, trimmed.to_string());
                }
            }
        }
    }

    pub fn save(
        &mut self,
        path: &Path,
        credentials_path: Option<&Path>,
        save_credentials: bool,
    ) -> Result<(), AppError> {
        let cred_path = credentials_path
            .map(PathBuf::from)
            .unwrap_or_else(default_credentials_path);
        self.show_common_artefacts = self.allowed_qualities.contains(&0);

        let mut value = serde_json::to_value(&*self)?;
        let mut secrets = serde_json::Map::new();
        if let Value::Object(ref mut obj) = value {
            for key in SECRET_FIELDS {
                let s = obj
                    .remove(key)
                    .and_then(|v| v.as_str().map(str::to_string))
                    .unwrap_or_default();
                secrets.insert(key.to_string(), Value::String(s));
            }
        }

        atomic_write_json(path, &value, true)?;
        if save_credentials {
            atomic_write_json(&cred_path, &Value::Object(secrets), true)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("stalzone_cfg_{tag}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_secrets_stripped_and_migrated() {
        let dir = temp_dir("migrate");
        let cfg_path = dir.join("config.json");
        let cred_path = dir.join("credentials.json");

        let legacy = serde_json::json!({
            "mode": "prod",
            "region": "eu",
            "client_id": "cid_123",
            "client_secret": "sec_456",
            "bearer_token": "tok_789",
            "loot_vision_api_key": "vis_abc",
            "future_python_flag": true,
            "commission_pct": 99.0,
            "min_profit_pct": -5.0,
            "cycle_delay_sec": 0,
            "loot_min_confidence": 0.50,
            "loot_index_version": 1
        });
        fs::write(&cfg_path, serde_json::to_string_pretty(&legacy).unwrap()).unwrap();

        let loaded = MonitorConfig::load(&cfg_path, Some(&cred_path));
        assert_eq!(loaded.mode, "prod");
        assert_eq!(loaded.region, "eu");
        assert_eq!(loaded.client_id, "cid_123");
        assert_eq!(loaded.client_secret, "sec_456");
        assert_eq!(loaded.bearer_token, "tok_789");
        assert_eq!(loaded.loot_vision_api_key, "vis_abc");
        assert_eq!(loaded.commission_pct, 50.0);
        assert_eq!(loaded.min_profit_pct, 0.0);
        assert_eq!(loaded.cycle_delay_sec, 1);
        assert_eq!(loaded.loot_index_version, 2);
        assert_eq!(loaded.loot_min_confidence, 0.68);
        assert_eq!(
            loaded.extra.get("future_python_flag"),
            Some(&Value::Bool(true))
        );

        // Verify secrets stripped from config.json and unknown key preserved
        let raw_cfg: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        for key in SECRET_FIELDS {
            assert!(raw_cfg.get(key).is_none(), "secret {key} leaked to config.json");
        }
        assert_eq!(raw_cfg.get("future_python_flag"), Some(&Value::Bool(true)));

        // Verify secrets persisted in credentials.json
        let raw_cred: Value = serde_json::from_str(&fs::read_to_string(&cred_path).unwrap()).unwrap();
        assert_eq!(raw_cred["client_id"], "cid_123");
        assert_eq!(raw_cred["client_secret"], "sec_456");
        assert_eq!(raw_cred["bearer_token"], "tok_789");
        assert_eq!(raw_cred["loot_vision_api_key"], "vis_abc");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_clamping_and_qualities_migration() {
        let dir = temp_dir("clamp");
        let cfg_path = dir.join("config.json");
        let cred_path = dir.join("credentials.json");

        let raw = serde_json::json!({
            "show_common_artefacts": false,
            "min_upgrade_level": 12,
            "max_upgrade_level": 5,
            "loot_min_confidence": 0.99,
            "loot_index_version": 2,
            "min_reliability": 150
        });
        fs::write(&cfg_path, serde_json::to_string(&raw).unwrap()).unwrap();

        let loaded = MonitorConfig::load(&cfg_path, Some(&cred_path));
        assert_eq!(loaded.allowed_qualities, vec![1, 2, 3, 4, 5]);
        assert!(!loaded.show_common_artefacts);
        assert_eq!(loaded.min_upgrade_level, 12);
        assert_eq!(loaded.max_upgrade_level, 12);
        assert_eq!(loaded.allowed_upgrades, Some(vec![12]));
        assert_eq!(loaded.loot_min_confidence, 0.90);
        assert_eq!(loaded.min_reliability, 100);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_save_preserves_unknown_keys() {
        let dir = temp_dir("extra");
        let cfg_path = dir.join("config.json");
        let cred_path = dir.join("credentials.json");

        let mut cfg = MonitorConfig::default();
        cfg.client_id = "secret_cid".to_string();
        cfg.extra.insert("custom_py_setting".to_string(), Value::String("hello".to_string()));
        cfg.save(&cfg_path, Some(&cred_path), true).unwrap();

        let raw_cfg: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(raw_cfg["custom_py_setting"], "hello");
        assert!(raw_cfg.get("client_id").is_none());

        let _ = fs::remove_dir_all(&dir);
    }
}
