//! Item stats catalog loader and cache for the STALZONE Build Calculator.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;

use crate::models::{atomic_write_json, AppError};

pub const DB_RAW_BASES: &[&str] = &[
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
];

pub const FACTOR_PREFIX: &str = "stalker.artefact_properties.factor.";
const CACHE_VERSION: i64 = 1;

pub fn rank_sort_key(color: &str) -> i32 {
    match color {
        "RANK_LEGEND" => 5,
        "RANK_MASTER" => 4,
        "RANK_VETERAN" => 3,
        "RANK_STALKER" => 2,
        "RANK_NEWBIE" => 1,
        _ => 0,
    }
}

fn strip_factor(key: &str) -> &str {
    key.strip_prefix(FACTOR_PREFIX).unwrap_or(key)
}

fn extract_ru(obj: Option<&Value>) -> String {
    let Some(val) = obj else {
        return String::new();
    };
    if let Some(s) = val.as_str() {
        return s.trim().to_string();
    }
    let Some(map) = val.as_object() else {
        return String::new();
    };
    if let Some(ru) = map
        .get("lines")
        .and_then(Value::as_object)
        .and_then(|l| l.get("ru"))
        .and_then(Value::as_str)
    {
        if !ru.is_empty() {
            return ru.trim().to_string();
        }
    }
    if let Some(txt) = map.get("text") {
        if txt.is_object() {
            return extract_ru(Some(txt));
        }
        if let Some(s) = txt.as_str() {
            return s.trim().to_string();
        }
    }
    String::new()
}

fn elem_key(elem: &serde_json::Map<String, Value>) -> String {
    for field_name in ["name", "key"] {
        if let Some(k) = elem
            .get(field_name)
            .and_then(Value::as_object)
            .and_then(|o| o.get("key"))
            .and_then(Value::as_str)
        {
            if !k.is_empty() {
                return k.to_string();
            }
        }
    }
    String::new()
}

fn elem_is_percent(elem: &serde_json::Map<String, Value>) -> bool {
    let val = elem
        .get("formatted")
        .and_then(Value::as_object)
        .and_then(|f| f.get("value"));
    extract_ru(val).contains('%')
}

fn value_as_f64(val: Option<&Value>) -> Option<f64> {
    match val? {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct StatRange {
    pub key: String,
    #[serde(default)]
    pub name_ru: String,
    #[serde(default)]
    pub min_val: f64,
    #[serde(default)]
    pub max_val: f64,
    #[serde(default)]
    pub base_100: f64,
    #[serde(default)]
    pub is_percent: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ArtifactDef {
    pub item_id: String,
    pub name_ru: String,
    #[serde(default)]
    pub subcategory: String,
    #[serde(default)]
    pub subcategory_ru: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub weight: f64,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default)]
    pub stats: Vec<StatRange>,
    #[serde(default = "default_true")]
    pub tradable: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ContainerDef {
    pub item_id: String,
    pub name_ru: String,
    #[serde(default)]
    pub rank_ru: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default = "default_capacity")]
    pub capacity: usize,
    #[serde(default)]
    pub inner_protection: f64,
    #[serde(default = "default_effectiveness")]
    pub effectiveness: f64,
    #[serde(default)]
    pub weight: f64,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default)]
    pub bonus_stats: BTreeMap<String, f64>,
    #[serde(default)]
    pub is_backpack: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ArmorDef {
    pub item_id: String,
    pub name_ru: String,
    #[serde(default)]
    pub subcategory: String,
    #[serde(default)]
    pub subcategory_ru: String,
    #[serde(default)]
    pub rank_ru: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub weight: f64,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default)]
    pub stats: BTreeMap<String, f64>,
    #[serde(default)]
    pub compatible_containers: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BuffDef {
    pub item_id: String,
    pub name_ru: String,
    #[serde(default)]
    pub subcategory: String,
    #[serde(default)]
    pub subcategory_ru: String,
    #[serde(default)]
    pub rank_ru: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub priority: i32,
    #[serde(default)]
    pub weight: f64,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default)]
    pub stats: BTreeMap<String, f64>,
}

fn default_color() -> String {
    "DEFAULT".to_string()
}

fn default_true() -> bool {
    true
}

fn default_capacity() -> usize {
    4
}

fn default_effectiveness() -> f64 {
    100.0
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum BuildItemDef {
    Artefact(ArtifactDef),
    Container(ContainerDef),
    Armor(ArmorDef),
    Buff(BuffDef),
}

fn extract_item_id_from_path(data_path: &str) -> String {
    Path::new(data_path)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_string()
}

pub fn is_relevant_listing_path(data_path: &str) -> Option<(&'static str, String)> {
    let parts: Vec<&str> = data_path
        .trim_matches('/')
        .split('/')
        .filter(|p| !p.is_empty())
        .collect();
    if parts.len() < 3 || parts[0] != "items" {
        return None;
    }
    let cat = parts[1];
    let sub = if parts.len() >= 4 { parts[2] } else { "" };
    match cat {
        "artefact" => Some(("artefact", sub.to_string())),
        "containers" => Some(("container", sub.to_string())),
        "backpacks" => Some(("container", "backpacks".to_string())),
        "armor" => Some(("armor", sub.to_string())),
        "supply" if matches!(sub, "medicine" | "food" | "drink") => Some(("buff", sub.to_string())),
        "medicine" => Some(("buff", "medicine".to_string())),
        _ => None,
    }
}

/// Parse a stalcraft-database / stalzone-database item JSON into a typed build catalog definition.
pub fn parse_build_item_json(
    item_id: &str,
    data_path: &str,
    icon_path: &str,
    raw: &Value,
) -> Option<BuildItemDef> {
    let obj = raw.as_object()?;
    let (kind, sub) = is_relevant_listing_path(data_path)?;

    let extracted_name = extract_ru(obj.get("name"));
    let name_ru = if extracted_name.is_empty() {
        item_id.to_string()
    } else {
        extracted_name
    };
    let color = obj
        .get("color")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or("DEFAULT")
        .to_string();
    let status_state = obj
        .get("status")
        .and_then(Value::as_object)
        .and_then(|s| s.get("state"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let tradable = !matches!(
        status_state,
        "PERSONAL_ON_GET" | "PERSONAL_DROP_ON_GET" | "PERSONAL_ON_PICKUP"
    );

    let mut weight = 0.0_f64;
    let mut rank_ru = String::new();
    let mut sub_ru = String::new();
    let mut capacity = 4_usize;
    let mut inner_protection = 0.0_f64;
    let mut effectiveness = 100.0_f64;
    let mut duration_sec = 0.0_f64;
    let mut priority = 0_i32;
    let mut compatible_containers = String::new();

    let mut art_stats: Vec<StatRange> = Vec::new();
    let mut numeric_factors: BTreeMap<String, f64> = BTreeMap::new();

    if let Some(blocks) = obj.get("infoBlocks").and_then(Value::as_array) {
        for block_val in blocks {
            let Some(block) = block_val.as_object() else {
                continue;
            };
            let b_type = block.get("type").and_then(Value::as_str).unwrap_or("");
            let b_title = extract_ru(block.get("title")).to_lowercase();

            if b_type == "text" && b_title.contains("совместимые контейнеры") {
                compatible_containers = extract_ru(block.get("text"));
                continue;
            }
            if b_type != "list" {
                continue;
            }

            let Some(elements) = block.get("elements").and_then(Value::as_array) else {
                continue;
            };
            for elem_val in elements {
                let Some(elem) = elem_val.as_object() else {
                    continue;
                };
                let et = elem.get("type").and_then(Value::as_str).unwrap_or("");
                let ek = elem_key(elem);

                match et {
                    "key-value" => {
                        let val_ru = extract_ru(elem.get("value"));
                        if ek == "core.tooltip.info.rank" {
                            rank_ru = val_ru;
                        } else if ek == "core.tooltip.info.category" {
                            sub_ru = val_ru;
                        }
                    }
                    "numeric" => {
                        let Some(val) = value_as_f64(elem.get("value")) else {
                            continue;
                        };
                        match ek.as_str() {
                            "core.tooltip.info.weight" => weight = val,
                            "stalker.tooltip.backpack.info.size" => {
                                capacity = (val.round() as i64).max(1) as usize;
                            }
                            "stalker.tooltip.backpack.stat_name.inner_protection" => {
                                inner_protection = val;
                            }
                            "stalker.tooltip.backpack.stat_name.effectiveness" => {
                                effectiveness = val;
                            }
                            "stalker.tooltip.medicine.info.duration" => duration_sec = val,
                            "stalker.tooltip.medicine.info.priority" => {
                                priority = val.round() as i32;
                            }
                            k if k.starts_with(FACTOR_PREFIX) => {
                                let short_k = strip_factor(k).to_string();
                                *numeric_factors.entry(short_k).or_insert(0.0) += val;
                            }
                            _ => {}
                        }
                    }
                    "range" if ek.starts_with(FACTOR_PREFIX) => {
                        let short_k = strip_factor(&ek).to_string();
                        let Some(min_v) = value_as_f64(elem.get("min")) else {
                            continue;
                        };
                        let Some(max_v) = value_as_f64(elem.get("max")) else {
                            continue;
                        };
                        let base_100 = if min_v.abs() >= max_v.abs() {
                            min_v
                        } else {
                            max_v
                        };
                        let stat_name_raw = extract_ru(elem.get("name"));
                        let stat_name = if stat_name_raw.is_empty() {
                            short_k.clone()
                        } else {
                            stat_name_raw
                        };
                        art_stats.push(StatRange {
                            key: short_k,
                            name_ru: stat_name,
                            min_val: min_v,
                            max_val: max_v,
                            base_100,
                            is_percent: elem_is_percent(elem),
                        });
                    }
                    _ => {}
                }
            }
        }
    }

    match kind {
        "artefact" => Some(BuildItemDef::Artefact(ArtifactDef {
            item_id: item_id.to_string(),
            name_ru,
            subcategory_ru: if sub_ru.is_empty() {
                sub.clone()
            } else {
                sub_ru
            },
            subcategory: sub,
            icon_path: icon_path.to_string(),
            weight,
            color,
            stats: art_stats,
            tradable,
        })),
        "container" => Some(BuildItemDef::Container(ContainerDef {
            item_id: item_id.to_string(),
            name_ru,
            rank_ru,
            icon_path: icon_path.to_string(),
            capacity,
            inner_protection,
            effectiveness,
            weight,
            color,
            bonus_stats: numeric_factors,
            is_backpack: sub == "backpacks",
        })),
        "armor" => Some(BuildItemDef::Armor(ArmorDef {
            item_id: item_id.to_string(),
            name_ru,
            subcategory_ru: if sub_ru.is_empty() {
                sub.clone()
            } else {
                sub_ru
            },
            subcategory: sub,
            rank_ru,
            icon_path: icon_path.to_string(),
            weight,
            color,
            stats: numeric_factors,
            compatible_containers,
        })),
        "buff" => {
            if numeric_factors.is_empty() {
                return None;
            }
            Some(BuildItemDef::Buff(BuffDef {
                item_id: item_id.to_string(),
                name_ru,
                subcategory_ru: if sub_ru.is_empty() {
                    sub.clone()
                } else {
                    sub_ru
                },
                subcategory: sub,
                rank_ru,
                icon_path: icon_path.to_string(),
                duration_sec,
                priority,
                weight,
                color,
                stats: numeric_factors,
            }))
        }
        _ => None,
    }
}

#[derive(Default)]
struct BuildCatalogInner {
    artifacts: HashMap<String, ArtifactDef>,
    containers: HashMap<String, ContainerDef>,
    armors: HashMap<String, ArmorDef>,
    buffs: HashMap<String, BuffDef>,
    skipped_ids: HashSet<String>,
    listing_cache_key: Option<(u64, u64)>,
    listing_cache_targets: Vec<(String, String, String)>,
}

/// Thread-safe catalog of artifacts, containers, armors, and consumable buffs.
pub struct BuildCatalog {
    pub listing_path: PathBuf,
    pub cache_path: PathBuf,
    inner: Mutex<BuildCatalogInner>,
    syncing: AtomicBool,
}

impl BuildCatalog {
    pub fn new(listing_path: PathBuf, cache_path: PathBuf) -> Self {
        Self {
            listing_path,
            cache_path,
            inner: Mutex::new(BuildCatalogInner::default()),
            syncing: AtomicBool::new(false),
        }
    }

    pub fn load_from_disk(&self) -> usize {
        if !self.cache_path.exists() {
            return 0;
        }
        let Ok(raw_text) = fs::read_to_string(&self.cache_path) else {
            return 0;
        };
        let Ok(payload) = serde_json::from_str::<Value>(&raw_text) else {
            return 0;
        };
        let Some(obj) = payload.as_object() else {
            return 0;
        };
        if obj.get("version").and_then(Value::as_i64) != Some(CACHE_VERSION) {
            return 0;
        }

        let skipped: HashSet<String> = obj
            .get("skipped_ids")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(ToOwned::to_owned)
                    .collect()
            })
            .unwrap_or_default();

        let mut arts = HashMap::new();
        let mut conts = HashMap::new();
        let mut arms = HashMap::new();
        let mut buffs = HashMap::new();

        if let Some(items) = obj.get("items").and_then(Value::as_object) {
            for (item_id, entry) in items {
                if !entry.is_object() {
                    continue;
                }
                let Ok(parsed) = serde_json::from_value::<BuildItemDef>(entry.clone()) else {
                    continue;
                };
                match parsed {
                    BuildItemDef::Artefact(a) => {
                        arts.insert(item_id.clone(), a);
                    }
                    BuildItemDef::Container(c) => {
                        conts.insert(item_id.clone(), c);
                    }
                    BuildItemDef::Armor(a) => {
                        arms.insert(item_id.clone(), a);
                    }
                    BuildItemDef::Buff(b) => {
                        buffs.insert(item_id.clone(), b);
                    }
                }
            }
        }

        let total = arts.len() + conts.len() + arms.len() + buffs.len();
        let mut inner = self.inner.lock();
        inner.artifacts = arts;
        inner.containers = conts;
        inner.armors = arms;
        inner.buffs = buffs;
        inner.skipped_ids = skipped;
        total
    }

    pub fn save_to_disk(&self) -> Result<(), AppError> {
        let payload = {
            let inner = self.inner.lock();
            let mut items: BTreeMap<String, Value> = BTreeMap::new();
            for d in inner.artifacts.values() {
                items.insert(
                    d.item_id.clone(),
                    serde_json::to_value(BuildItemDef::Artefact(d.clone()))?,
                );
            }
            for d in inner.containers.values() {
                items.insert(
                    d.item_id.clone(),
                    serde_json::to_value(BuildItemDef::Container(d.clone()))?,
                );
            }
            for d in inner.armors.values() {
                items.insert(
                    d.item_id.clone(),
                    serde_json::to_value(BuildItemDef::Armor(d.clone()))?,
                );
            }
            for d in inner.buffs.values() {
                items.insert(
                    d.item_id.clone(),
                    serde_json::to_value(BuildItemDef::Buff(d.clone()))?,
                );
            }
            let mut skipped: Vec<String> = inner.skipped_ids.iter().cloned().collect();
            skipped.sort();
            serde_json::json!({
                "version": CACHE_VERSION,
                "items": items,
                "skipped_ids": skipped,
            })
        };
        atomic_write_json(&self.cache_path, &payload, false)
    }

    pub fn add_item(&self, item: BuildItemDef) {
        let mut inner = self.inner.lock();
        match item {
            BuildItemDef::Artefact(a) => {
                inner.artifacts.insert(a.item_id.clone(), a);
            }
            BuildItemDef::Container(c) => {
                inner.containers.insert(c.item_id.clone(), c);
            }
            BuildItemDef::Armor(a) => {
                inner.armors.insert(a.item_id.clone(), a);
            }
            BuildItemDef::Buff(b) => {
                inner.buffs.insert(b.item_id.clone(), b);
            }
        }
    }

    pub fn counts(&self) -> HashMap<String, usize> {
        let inner = self.inner.lock();
        let mut map = HashMap::new();
        map.insert("artefact".to_string(), inner.artifacts.len());
        map.insert("container".to_string(), inner.containers.len());
        map.insert("armor".to_string(), inner.armors.len());
        map.insert("buff".to_string(), inner.buffs.len());
        map
    }

    pub fn total_count(&self) -> usize {
        let inner = self.inner.lock();
        inner.artifacts.len() + inner.containers.len() + inner.armors.len() + inner.buffs.len()
    }

    fn listing_targets(&self) -> Vec<(String, String, String)> {
        let Ok(meta) = fs::metadata(&self.listing_path) else {
            return Vec::new();
        };
        let mtime = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0);
        let cache_key = (mtime, meta.len());
        {
            let inner = self.inner.lock();
            if inner.listing_cache_key == Some(cache_key) {
                return inner.listing_cache_targets.clone();
            }
        }
        let Ok(raw_text) = fs::read_to_string(&self.listing_path) else {
            return Vec::new();
        };
        let Ok(raw_list) = serde_json::from_str::<Vec<Value>>(&raw_text) else {
            return Vec::new();
        };
        let mut targets = Vec::new();
        for entry in raw_list {
            let Some(obj) = entry.as_object() else {
                continue;
            };
            let dp = obj
                .get("data")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if is_relevant_listing_path(&dp).is_none() {
                continue;
            }
            let item_id = extract_item_id_from_path(&dp);
            let icon_path = obj
                .get("icon")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            targets.push((item_id, dp, icon_path));
        }
        let mut inner = self.inner.lock();
        inner.listing_cache_key = Some(cache_key);
        inner.listing_cache_targets = targets.clone();
        targets
    }

    pub fn missing_count(&self) -> usize {
        let targets = self.listing_targets();
        let inner = self.inner.lock();
        targets
            .iter()
            .filter(|(iid, _, _)| {
                !inner.artifacts.contains_key(iid)
                    && !inner.containers.contains_key(iid)
                    && !inner.armors.contains_key(iid)
                    && !inner.buffs.contains_key(iid)
                    && !inner.skipped_ids.contains(iid)
            })
            .count()
    }

    pub fn is_syncing(&self) -> bool {
        self.syncing.load(Ordering::Relaxed)
    }

    pub fn clear_for_force_refresh(&self) {
        let mut inner = self.inner.lock();
        inner.skipped_ids.clear();
        inner.artifacts.clear();
        inner.containers.clear();
        inner.armors.clear();
        inner.buffs.clear();
    }

    /// Concurrently fetch missing item JSONs from EXBO GitHub DB and persist to cache.
    /// Returns `(loaded_new, errors)`.
    pub async fn sync_missing<F>(
        &self,
        cancel: Option<&CancellationToken>,
        mut on_progress: F,
    ) -> Result<(usize, usize), AppError>
    where
        F: FnMut(usize, usize),
    {
        if self.syncing.swap(true, Ordering::SeqCst) {
            return Ok((0, 0));
        }

        struct SyncGuard<'a>(&'a AtomicBool);
        impl Drop for SyncGuard<'_> {
            fn drop(&mut self) {
                self.0.store(false, Ordering::SeqCst);
            }
        }
        let _guard = SyncGuard(&self.syncing);

        let targets = self.listing_targets();
        let pending: Vec<(String, String, String)> = {
            let inner = self.inner.lock();
            targets
                .into_iter()
                .filter(|(iid, _, _)| {
                    !inner.artifacts.contains_key(iid)
                        && !inner.containers.contains_key(iid)
                        && !inner.armors.contains_key(iid)
                        && !inner.buffs.contains_key(iid)
                        && !inner.skipped_ids.contains(iid)
                })
                .collect()
        };

        let total = pending.len();
        if total == 0 {
            return Ok((0, 0));
        }

        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(10))
            .pool_max_idle_per_host(8)
            .build()
            .map_err(|e| AppError::Api(format!("HTTP client error: {e}")))?;

        let sem = Arc::new(Semaphore::new(6));
        let mut join_set = tokio::task::JoinSet::new();

        for (item_id, data_path, icon_path) in pending {
            if cancel.map(|c| c.is_cancelled()).unwrap_or(false) {
                break;
            }
            let cli = client.clone();
            let permit_sem = sem.clone();
            let tok = cancel.cloned();
            join_set.spawn(async move {
                let _permit = match permit_sem.acquire_owned().await {
                    Ok(p) => p,
                    Err(_) => return (item_id, None, false),
                };
                if tok.as_ref().map(|c| c.is_cancelled()).unwrap_or(false) {
                    return (item_id, None, false);
                }
                for base in DB_RAW_BASES {
                    let url = format!("{base}{data_path}");
                    let resp = match cli.get(&url).send().await {
                        Ok(r) => r,
                        Err(_) => continue,
                    };
                    if resp.status().is_success() {
                        if let Ok(json) = resp.json::<Value>().await {
                            let parsed =
                                parse_build_item_json(&item_id, &data_path, &icon_path, &json);
                            return (item_id, parsed, true);
                        }
                    }
                }
                (item_id, None, false)
            });
        }

        let mut done_cnt = 0_usize;
        let mut loaded_new = 0_usize;
        let mut skipped_added = 0_usize;
        let mut errors = 0_usize;

        while let Some(res) = join_set.join_next().await {
            if cancel.map(|c| c.is_cancelled()).unwrap_or(false) {
                join_set.abort_all();
                break;
            }
            done_cnt += 1;
            match res {
                Ok((_iid, Some(parsed), _)) => {
                    self.add_item(parsed);
                    loaded_new += 1;
                }
                Ok((iid, None, true)) => {
                    let mut inner = self.inner.lock();
                    if inner.skipped_ids.insert(iid) {
                        skipped_added += 1;
                    }
                }
                Ok((_, None, false)) | Err(_) => {
                    errors += 1;
                }
            }
            if done_cnt % 10 == 0 || done_cnt == total {
                on_progress(done_cnt, total);
            }
        }

        if loaded_new > 0 || skipped_added > 0 {
            self.save_to_disk()?;
        }

        Ok((loaded_new, errors))
    }

    pub fn list_artifacts(&self) -> Vec<ArtifactDef> {
        let mut out: Vec<ArtifactDef> = self.inner.lock().artifacts.values().cloned().collect();
        out.sort_by(|a, b| a.name_ru.to_lowercase().cmp(&b.name_ru.to_lowercase()));
        out
    }

    pub fn list_containers(&self) -> Vec<ContainerDef> {
        let mut out: Vec<ContainerDef> = self.inner.lock().containers.values().cloned().collect();
        out.sort_by(|a, b| {
            (-rank_sort_key(&a.color))
                .cmp(&(-rank_sort_key(&b.color)))
                .then_with(|| (-(a.capacity as i64)).cmp(&(-(b.capacity as i64))))
                .then_with(|| a.name_ru.to_lowercase().cmp(&b.name_ru.to_lowercase()))
        });
        out
    }

    pub fn list_armors(&self) -> Vec<ArmorDef> {
        let mut out: Vec<ArmorDef> = self.inner.lock().armors.values().cloned().collect();
        out.sort_by(|a, b| {
            let ba = a.stats.get("bullet_dmg_factor").copied().unwrap_or(0.0);
            let bb = b.stats.get("bullet_dmg_factor").copied().unwrap_or(0.0);
            (-rank_sort_key(&a.color))
                .cmp(&(-rank_sort_key(&b.color)))
                .then_with(|| bb.total_cmp(&ba))
                .then_with(|| a.name_ru.to_lowercase().cmp(&b.name_ru.to_lowercase()))
        });
        out
    }

    pub fn list_buffs(&self) -> Vec<BuffDef> {
        let mut out: Vec<BuffDef> = self.inner.lock().buffs.values().cloned().collect();
        out.sort_by(|a, b| a.name_ru.to_lowercase().cmp(&b.name_ru.to_lowercase()));
        out
    }

    pub fn get_artifact(&self, item_id: Option<&str>) -> Option<ArtifactDef> {
        let id = item_id?.trim();
        if id.is_empty() {
            return None;
        }
        self.inner.lock().artifacts.get(id).cloned()
    }

    pub fn get_container(&self, item_id: Option<&str>) -> Option<ContainerDef> {
        let id = item_id?.trim();
        if id.is_empty() {
            return None;
        }
        self.inner.lock().containers.get(id).cloned()
    }

    pub fn get_armor(&self, item_id: Option<&str>) -> Option<ArmorDef> {
        let id = item_id?.trim();
        if id.is_empty() {
            return None;
        }
        self.inner.lock().armors.get(id).cloned()
    }

    pub fn get_buff(&self, item_id: Option<&str>) -> Option<BuffDef> {
        let id = item_id?.trim();
        if id.is_empty() {
            return None;
        }
        self.inner.lock().buffs.get(id).cloned()
    }

    pub fn search(&self, kind: &str, query: &str, limit: usize) -> Value {
        let q = query.trim().to_lowercase();
        let match_name = |name: &str, id: &str| -> bool {
            if q.is_empty() {
                return true;
            }
            name.to_lowercase().contains(&q) || id.to_lowercase().contains(&q)
        };
        match kind {
            "artefact" | "artifact" => {
                let items: Vec<ArtifactDef> = self
                    .list_artifacts()
                    .into_iter()
                    .filter(|a| match_name(&a.name_ru, &a.item_id))
                    .take(limit)
                    .collect();
                serde_json::to_value(items).unwrap_or(Value::Array(vec![]))
            }
            "container" | "backpack" => {
                let items: Vec<ContainerDef> = self
                    .list_containers()
                    .into_iter()
                    .filter(|c| match_name(&c.name_ru, &c.item_id))
                    .take(limit)
                    .collect();
                serde_json::to_value(items).unwrap_or(Value::Array(vec![]))
            }
            "armor" => {
                let items: Vec<ArmorDef> = self
                    .list_armors()
                    .into_iter()
                    .filter(|a| match_name(&a.name_ru, &a.item_id))
                    .take(limit)
                    .collect();
                serde_json::to_value(items).unwrap_or(Value::Array(vec![]))
            }
            "buff" => {
                let items: Vec<BuffDef> = self
                    .list_buffs()
                    .into_iter()
                    .filter(|b| match_name(&b.name_ru, &b.item_id))
                    .take(limit)
                    .collect();
                serde_json::to_value(items).unwrap_or(Value::Array(vec![]))
            }
            _ => Value::Array(vec![]),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_artifact_json() -> Value {
        serde_json::json!({
            "name": { "lines": { "ru": "Осколок" } },
            "color": "RANK_MASTER",
            "status": { "state": "NONE" },
            "infoBlocks": [
                {
                    "type": "list",
                    "elements": [
                        { "type": "key-value", "key": { "key": "core.tooltip.info.category" }, "value": { "lines": { "ru": "Термические" } } },
                        { "type": "numeric", "name": { "key": "core.tooltip.info.weight" }, "value": 0.4 },
                        {
                            "type": "range",
                            "name": { "key": "stalker.artefact_properties.factor.health_bonus", "lines": { "ru": "Живучесть" } },
                            "min": 4.2,
                            "max": 5.5,
                            "formatted": { "value": { "lines": { "ru": "+4.2% .. +5.5%" } } }
                        },
                        {
                            "type": "range",
                            "name": { "key": "stalker.artefact_properties.factor.radiation_accumulation", "lines": { "ru": "Радиация" } },
                            "min": 0.9,
                            "max": 1.1,
                            "formatted": { "value": { "lines": { "ru": "+0.9 .. +1.1" } } }
                        }
                    ]
                }
            ]
        })
    }

    #[test]
    fn test_parse_artifact_and_container_and_armor_and_buff() {
        let art = parse_build_item_json(
            "5rwq",
            "/items/artefact/thermal/5rwq.json",
            "/icons/artefact/thermal/5rwq.png",
            &sample_artifact_json(),
        )
        .expect("artifact parsed");
        match art {
            BuildItemDef::Artefact(a) => {
                assert_eq!(a.item_id, "5rwq");
                assert_eq!(a.name_ru, "Осколок");
                assert_eq!(a.subcategory, "thermal");
                assert_eq!(a.stats.len(), 2);
                assert!((a.stats[0].base_100 - 5.5).abs() < 1e-6);
                assert!(a.stats[0].is_percent);
                assert!(!a.stats[1].is_percent);
                assert!(a.tradable);
            }
            _ => panic!("expected Artefact"),
        }

        let cont_json = serde_json::json!({
            "name": { "lines": { "ru": "Берлога-6" } },
            "color": "RANK_MASTER",
            "infoBlocks": [
                {
                    "type": "list",
                    "elements": [
                        { "type": "numeric", "name": { "key": "core.tooltip.info.weight" }, "value": 3.5 },
                        { "type": "numeric", "name": { "key": "stalker.tooltip.backpack.info.size" }, "value": 6 },
                        { "type": "numeric", "name": { "key": "stalker.tooltip.backpack.stat_name.inner_protection" }, "value": 60 },
                        { "type": "numeric", "name": { "key": "stalker.tooltip.backpack.stat_name.effectiveness" }, "value": 100 }
                    ]
                }
            ]
        });
        let cont = parse_build_item_json(
            "berl6",
            "/items/containers/berl6.json",
            "/icons/berl6.png",
            &cont_json,
        )
        .expect("container parsed");
        match cont {
            BuildItemDef::Container(c) => {
                assert_eq!(c.capacity, 6);
                assert!((c.inner_protection - 60.0).abs() < 1e-6);
                assert!(!c.is_backpack);
            }
            _ => panic!("expected Container"),
        }

        let armor_json = serde_json::json!({
            "name": { "lines": { "ru": "Мулы" } },
            "color": "RANK_MASTER",
            "infoBlocks": [
                {
                    "type": "text",
                    "title": { "lines": { "ru": "Совместимые контейнеры" } },
                    "text": { "lines": { "ru": "Любые" } }
                },
                {
                    "type": "list",
                    "elements": [
                        { "type": "numeric", "name": { "key": "stalker.artefact_properties.factor.bullet_dmg_factor" }, "value": 250.0 }
                    ]
                }
            ]
        });
        let armor = parse_build_item_json(
            "mul1",
            "/items/armor/combat/mul1.json",
            "/icons/mul1.png",
            &armor_json,
        )
        .expect("armor parsed");
        match armor {
            BuildItemDef::Armor(a) => {
                assert_eq!(a.compatible_containers, "Любые");
                assert!((a.stats["bullet_dmg_factor"] - 250.0).abs() < 1e-6);
            }
            _ => panic!("expected Armor"),
        }

        // Buff without numeric factors should be skipped
        let empty_buff = serde_json::json!({
            "name": { "lines": { "ru": "Бинт" } },
            "infoBlocks": []
        });
        assert!(parse_build_item_json(
            "bnt",
            "/items/supply/medicine/bnt.json",
            "",
            &empty_buff
        )
        .is_none());

        let buff_json = serde_json::json!({
            "name": { "lines": { "ru": "Тоник" } },
            "infoBlocks": [
                {
                    "type": "list",
                    "elements": [
                        { "type": "numeric", "name": { "key": "stalker.tooltip.medicine.info.duration" }, "value": 1200 },
                        { "type": "numeric", "name": { "key": "stalker.artefact_properties.factor.speed_modifier" }, "value": 5.0 }
                    ]
                }
            ]
        });
        let buff = parse_build_item_json("ton1", "/items/supply/drink/ton1.json", "", &buff_json)
            .expect("buff parsed");
        match buff {
            BuildItemDef::Buff(b) => {
                assert!((b.duration_sec - 1200.0).abs() < 1e-6);
                assert!((b.stats["speed_modifier"] - 5.0).abs() < 1e-6);
            }
            _ => panic!("expected Buff"),
        }
    }

    #[test]
    fn test_catalog_cache_roundtrip() {
        let dir = std::env::temp_dir().join(format!(
            "stalzone_build_catalog_test_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let listing = dir.join("listing.json");
        let cache = dir.join("build_items_cache.json");

        let cat = BuildCatalog::new(listing, cache.clone());
        let art = parse_build_item_json(
            "5rwq",
            "/items/artefact/thermal/5rwq.json",
            "/icons/5rwq.png",
            &sample_artifact_json(),
        )
        .unwrap();
        cat.add_item(art);
        cat.save_to_disk().unwrap();

        let cat2 = BuildCatalog::new(dir.join("listing.json"), cache);
        let loaded = cat2.load_from_disk();
        assert_eq!(loaded, 1);
        let got = cat2.get_artifact(Some("5rwq")).expect("loaded artifact");
        assert_eq!(got.name_ru, "Осколок");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_non_tradable_flag() {
        let mut raw = sample_artifact_json();
        raw["status"] = serde_json::json!({ "state": "PERSONAL_ON_GET" });
        let parsed = parse_build_item_json("p1", "/items/artefact/thermal/p1.json", "", &raw)
            .expect("parsed");
        match parsed {
            BuildItemDef::Artefact(a) => assert!(!a.tradable),
            _ => panic!("expected Artefact"),
        }
    }
}
