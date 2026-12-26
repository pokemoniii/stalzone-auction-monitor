//! Build calculation engine, comparison, persistence, and live artifact pricing.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::Path;
use std::sync::Arc;

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use crate::api_client::StalzoneApiClient;
use crate::build_catalog::{ArtifactDef, BuildCatalog};
use crate::models::{atomic_write_json, parse_iso_dt, AppError};

pub const ARMOR_UPGRADE_FACTOR: f64 = 0.022;

pub const QUALITY_PERCENT_RANGES: [(i32, (f64, f64)); 6] = [
    (0, (85.0, 100.0)),
    (1, (100.0, 115.0)),
    (2, (115.0, 130.0)),
    (3, (130.0, 145.0)),
    (4, (145.0, 160.0)),
    (5, (160.0, 175.0)),
];

pub const NATURAL_WITHDRAWAL: &[(&str, f64)] = &[
    ("radiation_accumulation", 0.5),
    ("biological_accumulation", 0.5),
    ("thermal_accumulation", 0.5),
    ("psycho_accumulation", 1.5),
    ("bleeding_accumulation", 0.0),
    ("frost_accumulation", 0.0),
];

pub const ARMOR_UPGRADE_SCALE_KEYS: &[&str] = &[
    "bullet_dmg_factor",
    "tear_dmg_factor",
    "explosion_dmg_factor",
];

pub const EXTRA_STAT_POOL: &[&str] = &[
    "health_bonus",
    "bullet_dmg_factor",
    "regeneration_bonus",
    "heal_efficiency",
    "stopping_protection",
    "speed_modifier",
    "stamina_bonus",
    "stamina_regeneration_bonus",
    "max_weight_bonus",
    "bleeding_protection",
    "radiation_protection",
    "biological_protection",
    "thermal_protection",
    "psycho_protection",
    "radiation_accumulation",
    "biological_accumulation",
    "thermal_accumulation",
    "psycho_accumulation",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StatMeta {
    pub key: &'static str,
    pub name_ru: &'static str,
    pub unit: &'static str,
    pub group: &'static str,
    pub is_debuff: bool,
    pub higher_is_better: bool,
}

pub const STAT_META: &[StatMeta] = &[
    // Survivability
    StatMeta { key: "health_bonus", name_ru: "Живучесть", unit: "%", group: "survivability", is_debuff: false, higher_is_better: true },
    StatMeta { key: "bullet_dmg_factor", name_ru: "Пулестойкость", unit: "", group: "survivability", is_debuff: false, higher_is_better: true },
    StatMeta { key: "regeneration_bonus", name_ru: "Регенерация здоровья", unit: "%", group: "survivability", is_debuff: false, higher_is_better: true },
    StatMeta { key: "heal_efficiency", name_ru: "Эффективность лечения", unit: "%", group: "survivability", is_debuff: false, higher_is_better: true },
    StatMeta { key: "periodic_healing", name_ru: "Периодическое лечение", unit: "%", group: "survivability", is_debuff: false, higher_is_better: true },
    StatMeta { key: "artefakt_heal", name_ru: "Периодическое лечение", unit: "%", group: "survivability", is_debuff: false, higher_is_better: true },
    // Protections
    StatMeta { key: "stopping_protection", name_ru: "Стойкость", unit: "%", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "bleeding_protection", name_ru: "Защита от кровотечения", unit: "%", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "fall_protection", name_ru: "Защита от падения", unit: "%", group: "protections", is_debuff: false, higher_is_better: false },
    StatMeta { key: "tear_dmg_factor", name_ru: "Защита от разрыва", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "explosion_dmg_factor", name_ru: "Защита от взрыва", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    // Mobility
    StatMeta { key: "speed_modifier", name_ru: "Скорость передвижения", unit: "%", group: "mobility", is_debuff: false, higher_is_better: true },
    StatMeta { key: "sprint_speed_modifier", name_ru: "Скорость бега", unit: "%", group: "mobility", is_debuff: false, higher_is_better: true },
    StatMeta { key: "stamina_bonus", name_ru: "Выносливость", unit: "%", group: "mobility", is_debuff: false, higher_is_better: true },
    StatMeta { key: "stamina_regeneration_bonus", name_ru: "Восст. выносливости", unit: "%", group: "mobility", is_debuff: false, higher_is_better: true },
    StatMeta { key: "max_weight_bonus", name_ru: "Переносимый вес", unit: " кг", group: "mobility", is_debuff: false, higher_is_better: true },
    // Infections / Debuffs (accumulation)
    StatMeta { key: "radiation_accumulation", name_ru: "Радиация", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "biological_accumulation", name_ru: "Биозаражение", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "thermal_accumulation", name_ru: "Температура", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "psycho_accumulation", name_ru: "Пси-излучение", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "bleeding_accumulation", name_ru: "Кровотечение", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "frost_accumulation", name_ru: "Холод", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "combustion_accumulation", name_ru: "Горение", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    StatMeta { key: "toxic_accumulation", name_ru: "Отравление", unit: "", group: "infections", is_debuff: true, higher_is_better: false },
    // Environmental Protections
    StatMeta { key: "radiation_protection", name_ru: "Защита от радиации", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "biological_protection", name_ru: "Защита от биозаражения", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "thermal_protection", name_ru: "Защита от температуры", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "psycho_protection", name_ru: "Защита от пси-излучения", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "frost_protection", name_ru: "Защита от холода", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "electra_dmg_factor", name_ru: "Электрозащита", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "burn_dmg_factor", name_ru: "Защита от огня", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    StatMeta { key: "chemical_burn_dmg_factor", name_ru: "Химзащита", unit: "", group: "protections", is_debuff: false, higher_is_better: true },
    // Reactions / Other
    StatMeta { key: "reaction_to_chemical_burn", name_ru: "Реакция на хим. ожог", unit: "%", group: "other", is_debuff: false, higher_is_better: true },
    StatMeta { key: "reaction_to_burn", name_ru: "Реакция на ожог", unit: "%", group: "other", is_debuff: false, higher_is_better: true },
    StatMeta { key: "reaction_to_electra", name_ru: "Реакция на электру", unit: "%", group: "other", is_debuff: false, higher_is_better: true },
    StatMeta { key: "reaction_to_electroshock", name_ru: "Реакция на электру", unit: "%", group: "other", is_debuff: false, higher_is_better: true },
    StatMeta { key: "reaction_to_tear", name_ru: "Реакция на разрыв", unit: "%", group: "other", is_debuff: false, higher_is_better: true },
    StatMeta { key: "recoil_modifier", name_ru: "Стабилизация / отдача", unit: "%", group: "other", is_debuff: false, higher_is_better: false },
    StatMeta { key: "recoil_bonus", name_ru: "Отдача", unit: "%", group: "other", is_debuff: false, higher_is_better: false },
    StatMeta { key: "wiggle_bonus", name_ru: "Покачивание", unit: "%", group: "other", is_debuff: false, higher_is_better: false },
    StatMeta { key: "toxicity", name_ru: "Отравление", unit: "", group: "other", is_debuff: true, higher_is_better: false },
];

pub const ARTIFACT_EXTRA_STATS: &[(&str, [&str; 3])] = &[
    ("rn1z", ["stamina_bonus", "bullet_dmg_factor", "stopping_protection"]), // Опал
    ("wg53", ["bleeding_accumulation", "stamina_regeneration_bonus", "health_bonus"]), // Атом
    ("zjzn", ["regeneration_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"]), // Полено
    ("g34p", ["tear_dmg_factor", "explosion_dmg_factor", "bleeding_accumulation"]), // Юла
    ("y5yw", ["health_bonus", "max_weight_bonus", "heal_efficiency"]), // Гантель
    ("kqgy", ["health_bonus", "speed_modifier", "stamina_regeneration_bonus"]), // Браслет
    ("kqr0", ["speed_modifier", "regeneration_bonus", "stopping_protection"]), // Гелий
    ("y5k0", ["speed_modifier", "sprint_speed_modifier", "electra_dmg_factor"]), // Вихрь
    ("5rwq", ["health_bonus", "regeneration_bonus", "heal_efficiency"]), // Осколок
    ("y5w3", ["bullet_dmg_factor", "explosion_dmg_factor", "stopping_protection"]), // Призма
    ("4lml", ["health_bonus", "speed_modifier", "sprint_speed_modifier"]), // Змеиный глаз
    ("w4jo", ["health_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"]), // Черная дыра
];

fn extra_stat_default_base(key: &str) -> f64 {
    match key {
        "health_bonus" => 0.9,
        "bullet_dmg_factor" => 5.0,
        "regeneration_bonus" => 1.5,
        "heal_efficiency" => 5.0,
        "stopping_protection" => 2.5,
        "speed_modifier" => 1.2,
        "sprint_speed_modifier" => 1.2,
        "stamina_bonus" => 6.0,
        "stamina_regeneration_bonus" => 2.5,
        "max_weight_bonus" => 8.0,
        "bleeding_protection" => 15.0,
        "bleeding_accumulation" => -20.0,
        "tear_dmg_factor" => 5.0,
        "explosion_dmg_factor" => 5.0,
        "electra_dmg_factor" => 8.0,
        _ => 1.0,
    }
}

fn subcategory_extra_defaults(sub: &str) -> &'static [(&'static str, f64)] {
    match sub {
        "electrophysical" => &[
            ("bleeding_accumulation", -20.0),
            ("stamina_bonus", 3.0),
            ("speed_modifier", 1.2),
        ],
        "biochemical" => &[
            ("regeneration_bonus", 1.5),
            ("heal_efficiency", 5.0),
            ("bleeding_accumulation", -20.0),
        ],
        "thermal" => &[
            ("regeneration_bonus", 1.5),
            ("health_bonus", 1.0),
            ("bleeding_protection", 15.0),
        ],
        "gravity" => &[
            ("bullet_dmg_factor", 5.0),
            ("max_weight_bonus", 8.0),
            ("stopping_protection", 3.0),
        ],
        _ => &[
            ("regeneration_bonus", 1.8),
            ("health_bonus", 1.0),
            ("bleeding_accumulation", -20.0),
        ],
    }
}

pub fn get_stat_meta<'a>(key: &'a str, fallback_name: &'a str) -> (String, &'static str, &'static str, bool, bool) {
    if let Some(meta) = STAT_META.iter().find(|m| m.key == key) {
        return (
            meta.name_ru.to_string(),
            meta.unit,
            meta.group,
            meta.is_debuff,
            meta.higher_is_better,
        );
    }
    let name = if fallback_name.is_empty() {
        key.to_string()
    } else {
        fallback_name.to_string()
    };
    (name, "", "other", false, true)
}

pub fn quality_for_percent(pct: f64) -> i32 {
    if pct <= 100.0 {
        0
    } else if pct <= 115.0 {
        1
    } else if pct <= 130.0 {
        2
    } else if pct <= 145.0 {
        3
    } else if pct <= 160.0 {
        4
    } else {
        5
    }
}

pub fn clamp_percent_to_quality(pct: f64, qlt: i32) -> f64 {
    let (lo, hi) = QUALITY_PERCENT_RANGES
        .iter()
        .find(|(q, _)| *q == qlt)
        .map(|(_, range)| *range)
        .unwrap_or((85.0, 100.0));
    pct.clamp(lo, hi)
}

fn default_stat_key() -> String {
    "health_bonus".to_string()
}

fn default_percent() -> f64 {
    100.0
}

fn default_slots() -> Vec<Option<ArtifactSlot>> {
    vec![None; 6]
}

fn default_build_id() -> String {
    Uuid::new_v4().simple().to_string()[..10].to_string()
}

fn default_build_name() -> String {
    "Сборка 1".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ExtraStatBonus {
    #[serde(default = "default_stat_key")]
    pub stat_key: String,
    #[serde(default)]
    pub value: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ArtifactSlot {
    pub item_id: String,
    #[serde(default)]
    pub quality: i32,
    #[serde(default = "default_percent")]
    pub percent: f64,
    #[serde(default)]
    pub upgrade: i32,
    #[serde(default)]
    pub extra_stats: Vec<ExtraStatBonus>,
}

impl ArtifactSlot {
    fn from_value(v: &Value) -> Option<Self> {
        let obj = v.as_object()?;
        let item_id = match obj.get("item_id")? {
            Value::String(s) if !s.trim().is_empty() => s.clone(),
            Value::Number(n) => n.to_string(),
            _ => return None,
        };
        let quality = obj
            .get("quality")
            .and_then(|x| {
                x.as_i64()
                    .or_else(|| x.as_f64().map(|f| f as i64))
                    .or_else(|| x.as_str().and_then(|s| s.parse().ok()))
            })
            .unwrap_or(0)
            .clamp(0, 5) as i32;
        let percent_raw = obj
            .get("percent")
            .and_then(|x| {
                x.as_f64()
                    .or_else(|| x.as_str().and_then(|s| s.parse().ok()))
            })
            .unwrap_or(100.0);
        let percent = if percent_raw <= 0.0 || percent_raw > 300.0 || !percent_raw.is_finite() {
            100.0
        } else {
            percent_raw
        };
        let upgrade = obj
            .get("upgrade")
            .and_then(|x| {
                x.as_i64()
                    .or_else(|| x.as_f64().map(|f| f as i64))
                    .or_else(|| x.as_str().and_then(|s| s.parse().ok()))
            })
            .unwrap_or(0)
            .clamp(0, 15) as i32;
        let mut extra_stats = Vec::new();
        if let Some(arr) = obj.get("extra_stats").and_then(Value::as_array) {
            for e in arr {
                let Some(eo) = e.as_object() else {
                    continue;
                };
                let sk = eo
                    .get("stat_key")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or("health_bonus")
                    .to_string();
                let val = eo
                    .get("value")
                    .and_then(|x| {
                        x.as_f64()
                            .or_else(|| x.as_str().and_then(|s| s.parse().ok()))
                    })
                    .unwrap_or(0.0);
                extra_stats.push(ExtraStatBonus {
                    stat_key: sk,
                    value: if val.is_finite() { val } else { 0.0 },
                });
            }
        }
        Some(Self {
            item_id,
            quality,
            percent,
            upgrade,
            extra_stats,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BuildConfig {
    #[serde(default = "default_build_id")]
    pub id: String,
    #[serde(default = "default_build_name")]
    pub name: String,
    #[serde(default)]
    pub container_id: Option<String>,
    #[serde(default = "default_slots", alias = "artifacts")]
    pub slots: Vec<Option<ArtifactSlot>>,
    #[serde(default)]
    pub armor_id: Option<String>,
    #[serde(default)]
    pub armor_upgrade: i32,
    #[serde(default)]
    pub buff_ids: Vec<String>,
}

impl Default for BuildConfig {
    fn default() -> Self {
        Self {
            id: default_build_id(),
            name: default_build_name(),
            container_id: None,
            slots: default_slots(),
            armor_id: None,
            armor_upgrade: 0,
            buff_ids: Vec::new(),
        }
    }
}

impl BuildConfig {
    pub fn from_value(v: &Value) -> Option<Self> {
        let obj = v.as_object()?;
        let id = obj
            .get("id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(default_build_id);
        let name = obj
            .get("name")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or("Сборка")
            .to_string();
        let container_id = obj
            .get("container_id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let armor_id = obj
            .get("armor_id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let armor_upgrade = obj
            .get("armor_upgrade")
            .and_then(|x| {
                x.as_i64()
                    .or_else(|| x.as_f64().map(|f| f as i64))
                    .or_else(|| x.as_str().and_then(|s| s.parse().ok()))
            })
            .unwrap_or(0)
            .clamp(0, 15) as i32;
        let raw_slots = obj
            .get("slots")
            .or_else(|| obj.get("artifacts"))
            .and_then(Value::as_array);
        let mut slots = Vec::new();
        if let Some(arr) = raw_slots {
            for s in arr {
                if s.is_object() {
                    slots.push(ArtifactSlot::from_value(s));
                } else {
                    slots.push(None);
                }
            }
        }
        if slots.is_empty() {
            slots = default_slots();
        }
        let buff_ids = obj
            .get("buff_ids")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(ToOwned::to_owned)
                    .collect()
            })
            .unwrap_or_default();
        Some(Self {
            id,
            name,
            container_id,
            slots,
            armor_id,
            armor_upgrade,
            buff_ids,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BuildStatsResult {
    pub stats: BTreeMap<String, f64>,
    pub ehp: f64,
    pub vitality_pct: f64,
    pub bullet_res: f64,
    pub heal_per_sec: f64,
    pub stopping_protection: f64,
    pub move_speed: f64,
    pub active_debuffs: Vec<String>,
    pub total_weight: f64,
    #[serde(default)]
    pub stat_names_ru: BTreeMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ExtraStatOption {
    pub stat_key: String,
    pub name_ru: String,
    pub unit: String,
    pub value: f64,
    pub is_beneficial: bool,
}

/// Return the exact 3 predefined +5/+10/+15 extra stat options for this artifact.
pub fn get_artifact_extra_stat_options(
    art_def: &ArtifactDef,
    percent: f64,
    upgrade: i32,
) -> Vec<ExtraStatOption> {
    let pct_scale = percent / 100.0;
    let upg_scale = 1.0 + 0.02 * upgrade.clamp(0, 15) as f64;
    let art_stat_map: HashMap<&str, &crate::build_catalog::StatRange> =
        art_def.stats.iter().map(|st| (st.key.as_str(), st)).collect();

    if let Some((_, predefined)) = ARTIFACT_EXTRA_STATS
        .iter()
        .find(|(id, _)| *id == art_def.item_id)
    {
        return predefined
            .iter()
            .map(|&sk| {
                let (name_ru, unit, _, is_debuff, higher_is_better) = get_stat_meta(sk, "");
                let val = if let Some(st) = art_stat_map.get(sk) {
                    let matches_dir = (higher_is_better && st.base_100 > 0.0)
                        || (is_debuff && st.base_100 < 0.0);
                    if matches_dir {
                        st.base_100 * pct_scale * upg_scale * 0.40
                    } else {
                        extra_stat_default_base(sk) * pct_scale * upg_scale
                    }
                } else {
                    extra_stat_default_base(sk) * pct_scale * upg_scale
                };
                ExtraStatOption {
                    stat_key: sk.to_string(),
                    name_ru,
                    unit: unit.to_string(),
                    value: val,
                    is_beneficial: true,
                }
            })
            .collect();
    }

    let mut options = Vec::new();
    let mut seen = HashSet::new();
    for st in &art_def.stats {
        let (name_ru, unit, _, is_debuff, higher_is_better) =
            get_stat_meta(&st.key, &st.name_ru);
        let is_beneficial =
            (higher_is_better && st.base_100 > 0.0) || (is_debuff && st.base_100 < 0.0);
        if !is_beneficial || seen.contains(st.key.as_str()) {
            continue;
        }
        seen.insert(st.key.clone());
        let val = st.base_100 * pct_scale * upg_scale * 0.40;
        options.push(ExtraStatOption {
            stat_key: st.key.clone(),
            name_ru,
            unit: unit.to_string(),
            value: val,
            is_beneficial: true,
        });
        if options.len() >= 3 {
            return options;
        }
    }

    for &(sk, base_v) in subcategory_extra_defaults(&art_def.subcategory) {
        if seen.contains(sk) {
            continue;
        }
        seen.insert(sk.to_string());
        let (name_ru, unit, _, _, _) = get_stat_meta(sk, "");
        options.push(ExtraStatOption {
            stat_key: sk.to_string(),
            name_ru,
            unit: unit.to_string(),
            value: base_v * pct_scale * upg_scale,
            is_beneficial: true,
        });
        if options.len() >= 3 {
            break;
        }
    }

    options
}

pub fn artifact_positive_stat_keys(catalog: &BuildCatalog) -> Vec<(String, String)> {
    let mut found: BTreeMap<String, String> = BTreeMap::new();
    for art in catalog.list_artifacts() {
        for st in art.stats {
            let (name_ru, _, _, is_debuff, higher_is_better) =
                get_stat_meta(&st.key, &st.name_ru);
            if (higher_is_better && st.base_100 > 0.0) || (is_debuff && st.base_100 < 0.0) {
                found.entry(st.key).or_insert(name_ru);
            }
        }
    }
    let mut out: Vec<(String, String)> = found.into_iter().collect();
    out.sort_by(|a, b| a.1.to_lowercase().cmp(&b.1.to_lowercase()));
    out
}

pub fn artifact_negative_stat_keys(catalog: &BuildCatalog) -> Vec<(String, String)> {
    let mut found: BTreeMap<String, String> = BTreeMap::new();
    for art in catalog.list_artifacts() {
        for st in art.stats {
            let (name_ru, _, _, is_debuff, higher_is_better) =
                get_stat_meta(&st.key, &st.name_ru);
            if (is_debuff && st.base_100 > 0.0) || (higher_is_better && st.base_100 < 0.0) {
                found.entry(st.key).or_insert(name_ru);
            }
        }
    }
    let mut out: Vec<(String, String)> = found.into_iter().collect();
    out.sort_by(|a, b| a.1.to_lowercase().cmp(&b.1.to_lowercase()));
    out
}

/// Calculate single artifact's effective stat contribution inside a container.
pub fn calculate_artifact_stats(
    slot: &ArtifactSlot,
    art_def: &ArtifactDef,
    effectiveness_pct: f64,
    inner_protection_pct: f64,
) -> BTreeMap<String, f64> {
    let mut out: BTreeMap<String, f64> = BTreeMap::new();
    let pct_scale = slot.percent / 100.0;
    let upg_scale = 1.0 + 0.02 * slot.upgrade.clamp(0, 15) as f64;
    let eff_scale = effectiveness_pct / 100.0;
    let prot_scale = (1.0 - inner_protection_pct / 100.0).max(0.0);

    for st in &art_def.stats {
        let (_, _, _, is_debuff, higher_is_better) = get_stat_meta(&st.key, &st.name_ru);
        let base = st.base_100;
        let val = if is_debuff {
            if base > 0.0 {
                // Harmful infection emission: mitigated by inner protection, not amplified by upgrades.
                base * pct_scale * prot_scale
            } else {
                // Counter-infection withdrawal (negative accumulation): scales with upgrade & effectiveness.
                base * pct_scale * upg_scale * eff_scale
            }
        } else if (!higher_is_better && base > 0.0) || (higher_is_better && base < 0.0) {
            // Harmful penalty on a positive stat (e.g. -speed_modifier).
            base * pct_scale
        } else {
            base * pct_scale * upg_scale * eff_scale
        };
        *out.entry(st.key.clone()).or_insert(0.0) += val;
    }

    let max_extras = (slot.upgrade / 5).clamp(0, 3) as usize;
    let auto_map: HashMap<String, f64> =
        get_artifact_extra_stat_options(art_def, slot.percent, slot.upgrade)
            .into_iter()
            .map(|o| (o.stat_key, o.value))
            .collect();
    let mut used_extras: HashSet<String> = HashSet::new();
    for extra in slot.extra_stats.iter().take(max_extras) {
        if extra.stat_key.is_empty() || used_extras.contains(&extra.stat_key) {
            continue;
        }
        used_extras.insert(extra.stat_key.clone());
        let val = if extra.value.abs() > 1e-6 {
            extra.value
        } else {
            auto_map
                .get(&extra.stat_key)
                .copied()
                .unwrap_or_else(|| {
                    let pct_scale = slot.percent / 100.0;
                    let upg_scale = 1.0 + 0.02 * slot.upgrade.clamp(0, 15) as f64;
                    extra_stat_default_base(&extra.stat_key) * pct_scale * upg_scale
                })
        };
        if val.abs() < 1e-6 {
            continue;
        }
        *out.entry(extra.stat_key.clone()).or_insert(0.0) += val * eff_scale;
    }

    out
}

/// Aggregate container, artifact slots, armor, and buffs into final build stats.
pub fn calculate_build_stats(build: &BuildConfig, catalog: &BuildCatalog) -> BuildStatsResult {
    let mut totals: BTreeMap<String, f64> = BTreeMap::new();
    let mut names_ru: BTreeMap<String, String> = BTreeMap::new();
    let mut total_weight = 0.0_f64;

    let cont = catalog.get_container(build.container_id.as_deref());
    let effectiveness = cont.as_ref().map(|c| c.effectiveness).unwrap_or(100.0);
    let inner_prot = cont.as_ref().map(|c| c.inner_protection).unwrap_or(0.0);
    if let Some(c) = &cont {
        total_weight += c.weight;
        for (k, v) in &c.bonus_stats {
            *totals.entry(k.clone()).or_insert(0.0) += v;
        }
    }

    let capacity = cont
        .as_ref()
        .map(|c| c.capacity)
        .unwrap_or(build.slots.len());
    for slot_opt in build.slots.iter().take(capacity) {
        let Some(slot) = slot_opt else {
            continue;
        };
        let Some(art_def) = catalog.get_artifact(Some(&slot.item_id)) else {
            continue;
        };
        total_weight += art_def.weight;
        for st in &art_def.stats {
            names_ru
                .entry(st.key.clone())
                .or_insert_with(|| st.name_ru.clone());
        }
        let contrib = calculate_artifact_stats(slot, &art_def, effectiveness, inner_prot);
        for (k, v) in contrib {
            *totals.entry(k).or_insert(0.0) += v;
        }
    }

    if let Some(armor) = catalog.get_armor(build.armor_id.as_deref()) {
        total_weight += armor.weight;
        let armor_scale = 1.0 + ARMOR_UPGRADE_FACTOR * build.armor_upgrade.clamp(0, 15) as f64;
        for (k, &v) in &armor.stats {
            let eff_v = if ARMOR_UPGRADE_SCALE_KEYS.contains(&k.as_str()) {
                v * armor_scale
            } else {
                v
            };
            *totals.entry(k.clone()).or_insert(0.0) += eff_v;
        }
    }

    let mut seen_buffs: HashSet<&str> = HashSet::new();
    for buff_id in &build.buff_ids {
        let bid = buff_id.trim();
        if bid.is_empty() || !seen_buffs.insert(bid) {
            continue;
        }
        if let Some(buff) = catalog.get_buff(Some(bid)) {
            for (k, &v) in &buff.stats {
                *totals.entry(k.clone()).or_insert(0.0) += v;
            }
        }
    }

    let vitality_pct = totals.get("health_bonus").copied().unwrap_or(0.0);
    let bullet_res = totals.get("bullet_dmg_factor").copied().unwrap_or(0.0);
    let ehp = (100.0 + vitality_pct) * (1.0 + bullet_res / 100.0);
    let heal_per_sec = 0.5 + totals.get("regeneration_bonus").copied().unwrap_or(0.0);
    let stopping_protection = totals.get("stopping_protection").copied().unwrap_or(0.0);
    let move_speed = 100.0 + totals.get("speed_modifier").copied().unwrap_or(0.0);

    let mut active_debuffs = Vec::new();
    for &(k, withdrawal) in NATURAL_WITHDRAWAL {
        let val = totals.get(k).copied().unwrap_or(0.0);
        if val > withdrawal + 1e-6 {
            active_debuffs.push(k.to_string());
        }
    }

    BuildStatsResult {
        stats: totals,
        ehp,
        vitality_pct,
        bullet_res,
        heal_per_sec,
        stopping_protection,
        move_speed,
        active_debuffs,
        total_weight,
        stat_names_ru: names_ru,
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct StatDiffRow {
    pub key: String,
    pub name_ru: String,
    pub unit: String,
    pub val_a: f64,
    pub val_b: f64,
    pub delta: f64,
    pub is_improvement: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BuildCompareResult {
    pub rows: Vec<StatDiffRow>,
    pub price_a: Option<i64>,
    pub price_b: Option<i64>,
    pub price_diff: Option<i64>,
}

pub fn compare_builds(
    stats_a: &BuildStatsResult,
    price_a: Option<i64>,
    stats_b: &BuildStatsResult,
    price_b: Option<i64>,
) -> BuildCompareResult {
    let mut rows = Vec::new();

    let mut add_headline = |key: &str, name_ru: &str, unit: &str, va: f64, vb: f64, higher_better: bool| {
        let delta = vb - va;
        let is_improvement = if delta.abs() < 1e-6 {
            None
        } else {
            Some(if higher_better { delta > 0.0 } else { delta < 0.0 })
        };
        rows.push(StatDiffRow {
            key: key.to_string(),
            name_ru: name_ru.to_string(),
            unit: unit.to_string(),
            val_a: va,
            val_b: vb,
            delta,
            is_improvement,
        });
    };

    add_headline("_ehp", "Приведённое здоровье (EHP)", "", stats_a.ehp, stats_b.ehp, true);
    add_headline("_heal_sec", "Лечение в секунду", "%", stats_a.heal_per_sec, stats_b.heal_per_sec, true);
    add_headline("_move_speed", "Скорость передвижения", "%", stats_a.move_speed, stats_b.move_speed, true);

    let mut all_keys: Vec<String> = stats_a
        .stats
        .keys()
        .chain(stats_b.stats.keys())
        .cloned()
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    all_keys.sort_by(|a, b| {
        let ma = get_stat_meta(a, "");
        let mb = get_stat_meta(b, "");
        ma.2.cmp(mb.2).then_with(|| ma.0.cmp(&mb.0))
    });

    for k in all_keys {
        let va = stats_a.stats.get(&k).copied().unwrap_or(0.0);
        let vb = stats_b.stats.get(&k).copied().unwrap_or(0.0);
        if va.abs() < 1e-6 && vb.abs() < 1e-6 {
            continue;
        }
        let fallback = stats_a
            .stat_names_ru
            .get(&k)
            .or_else(|| stats_b.stat_names_ru.get(&k))
            .map(String::as_str)
            .unwrap_or(&k);
        let (name_ru, unit, _, _, higher_is_better) = get_stat_meta(&k, fallback);
        let delta = vb - va;
        let is_improvement = if delta.abs() < 1e-6 {
            None
        } else {
            Some(if higher_is_better {
                delta > 0.0
            } else {
                delta < 0.0
            })
        };
        rows.push(StatDiffRow {
            key: k,
            name_ru,
            unit: unit.to_string(),
            val_a: va,
            val_b: vb,
            delta,
            is_improvement,
        });
    }

    let price_diff = match (price_a, price_b) {
        (Some(a), Some(b)) => Some(b - a),
        _ => None,
    };

    BuildCompareResult {
        rows,
        price_a,
        price_b,
        price_diff,
    }
}

/// Produce a flat key -> delta map (B - A) for compact IPC responses.
pub fn compute_build_diffs_map(
    stats_a: &BuildStatsResult,
    stats_b: &BuildStatsResult,
) -> BTreeMap<String, f64> {
    let mut diffs = BTreeMap::new();
    diffs.insert("ehp".to_string(), stats_b.ehp - stats_a.ehp);
    diffs.insert(
        "vitality_pct".to_string(),
        stats_b.vitality_pct - stats_a.vitality_pct,
    );
    diffs.insert(
        "bullet_res".to_string(),
        stats_b.bullet_res - stats_a.bullet_res,
    );
    diffs.insert(
        "heal_per_sec".to_string(),
        stats_b.heal_per_sec - stats_a.heal_per_sec,
    );
    diffs.insert(
        "stopping_protection".to_string(),
        stats_b.stopping_protection - stats_a.stopping_protection,
    );
    diffs.insert(
        "move_speed".to_string(),
        stats_b.move_speed - stats_a.move_speed,
    );
    diffs.insert(
        "total_weight".to_string(),
        stats_b.total_weight - stats_a.total_weight,
    );
    let keys: HashSet<&String> = stats_a.stats.keys().chain(stats_b.stats.keys()).collect();
    for k in keys {
        let va = stats_a.stats.get(k).copied().unwrap_or(0.0);
        let vb = stats_b.stats.get(k).copied().unwrap_or(0.0);
        let d = vb - va;
        if d.abs() > 1e-6 {
            diffs.insert(k.clone(), d);
        }
    }
    diffs
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ArtifactPriceQuote {
    pub slot_index: usize,
    pub item_id: String,
    pub tier: (i32, i32),
    pub min_buyout: Option<i64>,
    pub lots_count: usize,
    pub fallback_any_upgrade_min: Option<i64>,
    pub fetched_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BuildPriceSummary {
    pub total_buyout: i64,
    pub priced_count: usize,
    pub total_artifacts: usize,
    pub missing_slots: Vec<usize>,
    pub quotes: BTreeMap<usize, ArtifactPriceQuote>,
    pub fetched_at: String,
}

fn tier_key_from_additional(additional: Option<&Value>) -> (i32, i32) {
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

/// Fetch minimum current auction buyout price for each artifact in the build's container.
pub async fn fetch_build_artifact_prices(
    build: &BuildConfig,
    catalog: &BuildCatalog,
    api: Arc<StalzoneApiClient>,
    region: &str,
    cancel: Option<&CancellationToken>,
) -> BuildPriceSummary {
    let cont = catalog.get_container(build.container_id.as_deref());
    let capacity = cont
        .as_ref()
        .map(|c| c.capacity)
        .unwrap_or(build.slots.len());

    let mut active_slots: Vec<(usize, ArtifactSlot)> = Vec::new();
    let mut unique_ids: Vec<String> = Vec::new();
    let mut seen_ids: HashSet<String> = HashSet::new();

    for (idx, slot_opt) in build.slots.iter().take(capacity).enumerate() {
        if let Some(slot) = slot_opt {
            if !slot.item_id.is_empty() {
                if seen_ids.insert(slot.item_id.clone()) {
                    unique_ids.push(slot.item_id.clone());
                }
                active_slots.push((idx, slot.clone()));
            }
        }
    }

    let mut lots_by_item: HashMap<String, Vec<Value>> = HashMap::new();
    if !unique_ids.is_empty() {
        let sem = Arc::new(Semaphore::new(unique_ids.len().min(6)));
        let mut join_set = tokio::task::JoinSet::new();
        for item_id in unique_ids {
            let cli = api.clone();
            let reg = region.to_string();
            let tok = cancel.cloned();
            let permit_sem = sem.clone();
            join_set.spawn(async move {
                let Ok(_permit) = permit_sem.acquire_owned().await else {
                    return (item_id, Vec::new());
                };
                let mut all_lots: Vec<Value> = Vec::new();
                for page in 0..5usize {
                    if tok.as_ref().map(|c| c.is_cancelled()).unwrap_or(false) {
                        break;
                    }
                    let resp = match cli
                        .get_lots(&reg, &item_id, 200, page * 200, tok.as_ref())
                        .await
                    {
                        Ok(v) => v,
                        Err(_) => break,
                    };
                    let Some(obj) = resp.as_object() else {
                        break;
                    };
                    let page_lots: Vec<Value> = obj
                        .get("lots")
                        .and_then(Value::as_array)
                        .map(|arr| {
                            arr.iter()
                                .filter(|lt| lt.is_object())
                                .cloned()
                                .collect()
                        })
                        .unwrap_or_default();
                    let page_len = page_lots.len();
                    all_lots.extend(page_lots);
                    let total = obj
                        .get("total")
                        .and_then(|v| v.as_u64().or_else(|| v.as_f64().map(|f| f as u64)))
                        .unwrap_or(all_lots.len() as u64) as usize;
                    if page_len < 200 || all_lots.len() >= total {
                        break;
                    }
                }
                (item_id, all_lots)
            });
        }
        while let Some(res) = join_set.join_next().await {
            if let Ok((iid, lots)) = res {
                lots_by_item.insert(iid, lots);
            }
        }
    }

    let now_utc = Utc::now();
    let now_iso = now_utc.to_rfc3339();
    let mut quotes: BTreeMap<usize, ArtifactPriceQuote> = BTreeMap::new();
    let mut total_buyout = 0_i64;
    let mut priced_count = 0_usize;
    let mut missing_slots = Vec::new();
    // Track how many identical (item_id, quality, upgrade) slots have already consumed cheapest lots.
    let mut consumed_by_tier: HashMap<(String, i32, i32), usize> = HashMap::new();

    for (idx, slot) in &active_slots {
        let target_tier = (slot.quality, slot.upgrade);
        let raw_lots = lots_by_item.get(&slot.item_id);
        let mut exact_prices: Vec<i64> = Vec::new();
        let mut same_qlt_prices: Vec<i64> = Vec::new();

        if let Some(lots) = raw_lots {
            for lot in lots {
                let Some(obj) = lot.as_object() else {
                    continue;
                };
                if let Some(end_str) = obj.get("endTime").and_then(Value::as_str) {
                    if let Some(dt) = parse_iso_dt(end_str) {
                        if dt <= now_utc {
                            continue;
                        }
                    }
                }
                let buyout = obj
                    .get("buyoutPrice")
                    .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
                    .unwrap_or(0);
                if buyout <= 0 {
                    continue;
                }
                let amount = obj
                    .get("amount")
                    .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
                    .unwrap_or(1)
                    .max(1);
                let unit_price = buyout / amount;
                let tier = tier_key_from_additional(obj.get("additional"));
                if tier == target_tier {
                    exact_prices.push(unit_price);
                }
                if tier.0 == target_tier.0 {
                    same_qlt_prices.push(unit_price);
                }
            }
        }

        exact_prices.sort_unstable();
        same_qlt_prices.sort_unstable();
        let occ = {
            let e = consumed_by_tier
                .entry((slot.item_id.clone(), target_tier.0, target_tier.1))
                .or_insert(0);
            let cur = *e;
            *e += 1;
            cur
        };

        let min_buyout = exact_prices.get(occ).copied();
        let fallback_any_upgrade_min = if min_buyout.is_none() {
            same_qlt_prices.get(occ).copied().or_else(|| same_qlt_prices.first().copied())
        } else {
            None
        };

        if let Some(p) = min_buyout {
            total_buyout += p;
            priced_count += 1;
        } else {
            missing_slots.push(*idx);
        }

        quotes.insert(
            *idx,
            ArtifactPriceQuote {
                slot_index: *idx,
                item_id: slot.item_id.clone(),
                tier: target_tier,
                min_buyout,
                lots_count: exact_prices.len(),
                fallback_any_upgrade_min,
                fetched_at: now_iso.clone(),
            },
        );
    }

    BuildPriceSummary {
        total_buyout,
        priced_count,
        total_artifacts: active_slots.len(),
        missing_slots,
        quotes,
        fetched_at: now_iso,
    }
}

pub fn load_builds(path: &Path) -> Vec<BuildConfig> {
    if !path.exists() {
        return vec![BuildConfig::default()];
    }
    let Ok(raw_text) = fs::read_to_string(path) else {
        return vec![BuildConfig::default()];
    };
    let Ok(payload) = serde_json::from_str::<Value>(&raw_text) else {
        return vec![BuildConfig::default()];
    };
    let raw_builds = if let Some(obj) = payload.as_object() {
        obj.get("builds").and_then(Value::as_array)
    } else {
        payload.as_array()
    };
    let Some(arr) = raw_builds else {
        return vec![BuildConfig::default()];
    };
    let parsed: Vec<BuildConfig> = arr
        .iter()
        .filter_map(BuildConfig::from_value)
        .collect();
    if parsed.is_empty() {
        vec![BuildConfig::default()]
    } else {
        parsed
    }
}

pub fn save_builds(path: &Path, builds: &[BuildConfig]) -> Result<(), AppError> {
    let payload = serde_json::json!({
        "version": 1,
        "builds": builds,
    });
    atomic_write_json(path, &payload, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::build_catalog::{ArmorDef, BuffDef, BuildItemDef, ContainerDef, StatRange};
    use std::path::PathBuf;

    fn make_catalog() -> BuildCatalog {
        let cat = BuildCatalog::new(PathBuf::new(), PathBuf::new());
        cat.add_item(BuildItemDef::Container(ContainerDef {
            item_id: "cont1".to_string(),
            name_ru: "Берлога-6".to_string(),
            rank_ru: "Мастер".to_string(),
            icon_path: String::new(),
            capacity: 2,
            inner_protection: 50.0,
            effectiveness: 120.0,
            weight: 3.0,
            color: "RANK_MASTER".to_string(),
            bonus_stats: BTreeMap::from([("max_weight_bonus".to_string(), 5.0)]),
            is_backpack: false,
        }));
        cat.add_item(BuildItemDef::Artefact(ArtifactDef {
            item_id: "5rwq".to_string(),
            name_ru: "Осколок".to_string(),
            subcategory: "thermal".to_string(),
            subcategory_ru: "Термические".to_string(),
            icon_path: String::new(),
            weight: 0.5,
            color: "RANK_MASTER".to_string(),
            stats: vec![
                StatRange {
                    key: "health_bonus".to_string(),
                    name_ru: "Живучесть".to_string(),
                    min_val: 4.0,
                    max_val: 5.0,
                    base_100: 5.0,
                    is_percent: true,
                },
                StatRange {
                    key: "regeneration_bonus".to_string(),
                    name_ru: "Регенерация здоровья".to_string(),
                    min_val: 1.0,
                    max_val: 2.0,
                    base_100: 2.0,
                    is_percent: true,
                },
                StatRange {
                    key: "radiation_accumulation".to_string(),
                    name_ru: "Радиация".to_string(),
                    min_val: 1.5,
                    max_val: 2.0,
                    base_100: 2.0,
                    is_percent: false,
                },
            ],
            tradable: true,
        }));
        cat.add_item(BuildItemDef::Armor(ArmorDef {
            item_id: "arm1".to_string(),
            name_ru: "Центурион".to_string(),
            subcategory: "combat".to_string(),
            subcategory_ru: "Боевые".to_string(),
            rank_ru: "Мастер".to_string(),
            icon_path: String::new(),
            weight: 12.0,
            color: "RANK_MASTER".to_string(),
            stats: BTreeMap::from([
                ("bullet_dmg_factor".to_string(), 200.0),
                ("speed_modifier".to_string(), -5.0),
            ]),
            compatible_containers: String::new(),
        }));
        cat.add_item(BuildItemDef::Buff(BuffDef {
            item_id: "buff1".to_string(),
            name_ru: "Тоник".to_string(),
            subcategory: "drink".to_string(),
            subcategory_ru: "Напитки".to_string(),
            rank_ru: String::new(),
            icon_path: String::new(),
            duration_sec: 1200.0,
            priority: 1,
            weight: 0.2,
            color: "DEFAULT".to_string(),
            stats: BTreeMap::from([("speed_modifier".to_string(), 4.0)]),
        }));
        cat
    }

    #[test]
    fn test_ehp_armor_scaling_container_protection_and_debuffs() {
        let cat = make_catalog();
        let build = BuildConfig {
            id: "b1".to_string(),
            name: "Test".to_string(),
            container_id: Some("cont1".to_string()),
            slots: vec![
                Some(ArtifactSlot {
                    item_id: "5rwq".to_string(),
                    quality: 3,
                    percent: 100.0,
                    upgrade: 10, // upg_scale = 1.20, 2 extra stats allowed
                    extra_stats: vec![
                        ExtraStatBonus {
                            stat_key: "health_bonus".to_string(),
                            value: 1.0,
                        },
                        ExtraStatBonus {
                            stat_key: "bullet_dmg_factor".to_string(),
                            value: 5.0,
                        },
                    ],
                }),
                None,
                // Beyond container capacity (2) -> ignored
                Some(ArtifactSlot {
                    item_id: "5rwq".to_string(),
                    quality: 0,
                    percent: 100.0,
                    upgrade: 0,
                    extra_stats: vec![],
                }),
            ],
            armor_id: Some("arm1".to_string()),
            armor_upgrade: 10, // 1 + 0.022*10 = 1.22
            buff_ids: vec!["buff1".to_string(), "buff1".to_string()], // duplicate deduped
        };

        let res = calculate_build_stats(&build, &cat);
        // Artifact health_bonus: 5.0 * 1.0 * 1.2 * 1.2 = 7.2; extra health_bonus: 1.0 * 1.2 = 1.2 -> 8.4
        assert!((res.vitality_pct - 8.4).abs() < 1e-6, "vitality={}", res.vitality_pct);
        // Armor bullet_dmg_factor: 200 * 1.22 = 244.0; extra: 5.0 * 1.2 = 6.0 -> 250.0
        assert!((res.bullet_res - 250.0).abs() < 1e-6, "bullet_res={}", res.bullet_res);
        // EHP = (100 + 8.4) * (1 + 250/100) = 108.4 * 3.5 = 379.4
        assert!((res.ehp - 379.4).abs() < 1e-6, "ehp={}", res.ehp);
        // Armor speed_modifier NOT scaled by armor_upgrade: -5.0 + 4.0 (buff) = -1.0 -> move_speed = 99.0
        assert!((res.move_speed - 99.0).abs() < 1e-6, "move_speed={}", res.move_speed);
        // Rad emission: 2.0 * 1.0 * (1 - 0.5) = 1.0 > NATURAL_WITHDRAWAL(0.5) -> active debuff
        assert!(res.active_debuffs.contains(&"radiation_accumulation".to_string()));
        // Heal/sec: 0.5 + 2.0 * 1.2 * 1.2 = 3.38
        assert!((res.heal_per_sec - 3.38).abs() < 1e-6, "heal={}", res.heal_per_sec);
        // Weight: container(3) + 1 art(0.5) + armor(12) = 15.5
        assert!((res.total_weight - 15.5).abs() < 1e-6);
    }

    #[test]
    fn test_compare_builds_diffs() {
        let cat = make_catalog();
        let a = BuildConfig {
            armor_id: Some("arm1".to_string()),
            armor_upgrade: 0,
            ..Default::default()
        };
        let b = BuildConfig {
            armor_id: Some("arm1".to_string()),
            armor_upgrade: 15,
            ..Default::default()
        };
        let sa = calculate_build_stats(&a, &cat);
        let sb = calculate_build_stats(&b, &cat);
        let cmp = compare_builds(&sa, Some(100_000), &sb, Some(250_000));
        assert_eq!(cmp.price_diff, Some(150_000));
        let ehp_row = cmp.rows.iter().find(|r| r.key == "_ehp").unwrap();
        assert!(ehp_row.delta > 0.0);
        assert_eq!(ehp_row.is_improvement, Some(true));
    }

    #[test]
    fn test_load_builds_isolates_corrupted_entries() {
        let dir = std::env::temp_dir().join(format!(
            "stalzone_builds_corrupt_test_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("builds.json");

        let raw = serde_json::json!({
            "version": 1,
            "builds": [
                "not_an_object",
                12345,
                {
                    "id": "good1",
                    "name": "Валидная",
                    "armor_upgrade": 99,
                    "slots": [
                        { "item_id": "5rwq", "quality": 7, "percent": 150.0, "upgrade": -3, "extra_stats": [ { "stat_key": "health_bonus", "value": "bad" } ] },
                        "corrupt_slot",
                        null
                    ]
                }
            ]
        });
        atomic_write_json(&path, &raw, true).unwrap();

        let loaded = load_builds(&path);
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].id, "good1");
        assert_eq!(loaded[0].armor_upgrade, 15);
        let s0 = loaded[0].slots[0].as_ref().unwrap();
        assert_eq!(s0.quality, 5);
        assert_eq!(s0.upgrade, 0);
        assert_eq!(s0.extra_stats[0].value, 0.0);
        assert!(loaded[0].slots[1].is_none());

        let _ = fs::remove_dir_all(&dir);
    }
}
