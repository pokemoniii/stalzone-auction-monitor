use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime};

use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::models::{atomic_write_json, resolve_local_asset_path, AppError, ItemInfo};
use crate::non_auction_seed::is_known_non_auction;

pub const LISTING_URLS: &[&str] = &[
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/listing.json",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru/listing.json",
];

pub const UNTRADABLE_STATES: &[&str] = &[
    "PERSONAL_ON_GET",
    "PERSONAL_DROP_ON_GET",
    "PERSONAL_ON_PICKUP",
];

/// Translation key prefixes (`name.key`) for item classes that can never be listed on the auction
/// (loose ammo/grenades/plates, personal blueprint parts, keyholders, stashes, compensation/clan tokens).
pub const NON_AUCTION_KEY_PREFIXES: &[&str] = &[
    "item.amm.",
    "item.12738.",
    "item.exp.",
    "item.plate.",
    "item.part.",
    "item.tmp.",
    "item.clan.",
    "item.coupon.",
    "item.keyholder.",
    "item.stash_placer.",
    "item.28625.",
];

pub const CATEGORY_ORDER: &[&str] = &[
    "artefact",
    "armor",
    "weapon",
    "attachment",
    "containers",
    "backpacks",
    "device",
    "bullet",
    "grenade",
    "supply",
    "misc",
    "other",
];

pub const GEAR_CATEGORIES: &[&str] = &[
    "armor",
    "weapon",
    "attachment",
    "containers",
    "backpacks",
    "device",
];

pub const DEEP_QLT_SCAN_IDS: &[&str] = &["dm6l2"];

pub fn category_ru(key: &str) -> &'static str {
    match key {
        "artefact" => "Артефакты",
        "armor" => "Костюмы",
        "weapon" => "Оружие",
        "attachment" => "Оружейные модули",
        "containers" => "Контейнеры",
        "backpacks" => "Рюкзаки и сумки",
        "device" => "Устройства",
        "bullet" => "Патроны",
        "grenade" => "Гранаты",
        "supply" => "Медикаменты и еда",
        "misc" => "Ресурсы и крафт",
        "other" => "Прочее",
        _ => "Прочее",
    }
}

pub fn category_alias(raw: &str) -> &str {
    match raw {
        "medicine" => "supply",
        "weapon_modules" => "attachment",
        other => other,
    }
}

pub fn is_known_category(key: &str) -> bool {
    CATEGORY_ORDER.contains(&key)
}

pub fn is_gear_category(key: &str) -> bool {
    GEAR_CATEGORIES.contains(&key)
}

pub fn is_deep_qlt_scan_id(item_id: &str) -> bool {
    DEEP_QLT_SCAN_IDS.contains(&item_id)
}

pub fn subcategory_order(cat: &str) -> &'static [&'static str] {
    match cat {
        "artefact" => &["thermal", "electrophysical", "biochemical", "gravity", "other_arts"],
        "armor" => &["combat", "combined", "scientist", "clothes", "device"],
        "weapon" => &[
            "assault_rifle",
            "submachine_gun",
            "sniper_rifle",
            "shotgun_rifle",
            "machine_gun",
            "pistol",
            "melee",
            "heavy",
        ],
        "attachment" => &[
            "collimator_sights",
            "barrel",
            "mag",
            "handgrips",
            "forend",
            "pistol_handle",
            "accessory",
            "weapon_modules",
            "other",
        ],
        "supply" => &["medicine", "food", "drink"],
        "other" => &["season_pass", "skins", "armor_motif", ""],
        _ => &[],
    }
}

pub fn subcategory_ru(cat: &str, sub: &str) -> &'static str {
    match (cat, sub) {
        ("artefact", "thermal") => "Термические",
        ("artefact", "electrophysical") => "Электрофизические",
        ("artefact", "biochemical") => "Биохимические",
        ("artefact", "gravity") => "Гравитационные",
        ("artefact", "other_arts") => "Прочие артефакты",
        ("armor", "combat") => "Боевые",
        ("armor", "combined") => "Комбинированные",
        ("armor", "scientist") => "Научные",
        ("armor", "clothes") => "Одежда",
        ("armor", "device") => "Устройства",
        ("weapon", "assault_rifle") => "Автоматы",
        ("weapon", "submachine_gun") => "Пистолеты-пулемёты",
        ("weapon", "sniper_rifle") => "Снайперские винтовки",
        ("weapon", "shotgun_rifle") => "Дробовики и ружья",
        ("weapon", "machine_gun") => "Пулемёты",
        ("weapon", "pistol") => "Пистолеты",
        ("weapon", "melee") => "Ближний бой",
        ("weapon", "heavy") => "Тяжёлое",
        ("attachment", "collimator_sights") => "Прицелы",
        ("attachment", "barrel") => "Надульники и глушители",
        ("attachment", "mag") => "Магазины",
        ("attachment", "handgrips") => "Рукоятки",
        ("attachment", "forend") => "Цевья",
        ("attachment", "pistol_handle") => "Пистолетные рукояти",
        ("attachment", "accessory") => "Аксессуары",
        ("attachment", "weapon_modules") => "Модули оружия",
        ("attachment", "other") => "Подствольники и прочее",
        ("supply", "medicine") => "Медикаменты",
        ("supply", "food") => "Еда",
        ("supply", "drink") => "Напитки",
        ("other", "season_pass") => "Сезонный пропуск",
        ("other", "skins") => "Облики",
        ("other", "armor_motif") => "Мотивы",
        ("other", "") => "Прочее",
        _ => "",
    }
}

pub fn subcategory_alias<'a>(cat: &str, raw_sub: &'a str) -> &'a str {
    match (cat, raw_sub) {
        ("attachment", "weapon_module")
        | ("attachment", "weapon_module_core")
        | ("attachment", "weapon_module_remover") => "weapon_modules",
        _ => raw_sub,
    }
}

pub fn qlt_to_rank(qlt: i32) -> &'static str {
    match qlt {
        0 => "DEFAULT",
        1 => "RANK_NEWBIE",
        2 => "RANK_STALKER",
        3 => "RANK_VETERAN",
        4 => "RANK_MASTER",
        5 => "RANK_LEGEND",
        _ => "DEFAULT",
    }
}

pub fn rank_to_qlt(rank: &str) -> Option<i32> {
    match rank {
        "DEFAULT" => Some(0),
        "RANK_NEWBIE" => Some(1),
        "RANK_STALKER" => Some(2),
        "RANK_VETERAN" => Some(3),
        "RANK_MASTER" => Some(4),
        "RANK_LEGEND" => Some(5),
        _ => None,
    }
}

pub fn rarity_hex_color(rank: &str) -> Option<&'static str> {
    match rank {
        "DEFAULT" => Some("#E5E7EB"),
        "RANK_NEWBIE" => Some("#4ADE80"),
        "RANK_STALKER" => Some("#5B9BFF"),
        "RANK_VETERAN" => Some("#D273FF"),
        "RANK_MASTER" => Some("#FF5252"),
        "RANK_LEGEND" => Some("#FFD43B"),
        _ => None,
    }
}

pub fn quality_full_name(qlt: i32) -> &'static str {
    match qlt {
        0 => "Обычный",
        1 => "Необычный",
        2 => "Особый",
        3 => "Редкий",
        4 => "Исключительный",
        5 => "Легендарный",
        _ => "Обычный",
    }
}

pub fn quality_ui_hex(qlt: i32) -> &'static str {
    match qlt {
        0 => "#cbd5e1",
        1 => "#4ade80",
        2 => "#60a5fa",
        3 => "#c084fc",
        4 => "#f87171",
        5 => "#fbbf24",
        _ => "#cbd5e1",
    }
}

pub fn resolve_rarity_tier(category: &str, item_color: &str, qlt: Option<i32>) -> Option<&'static str> {
    if category == "artefact" {
        return qlt.map(qlt_to_rank);
    }
    if is_gear_category(category) {
        let up = item_color.to_ascii_uppercase();
        return match up.as_str() {
            "RANK_NEWBIE" => Some("RANK_NEWBIE"),
            "RANK_STALKER" => Some("RANK_STALKER"),
            "RANK_VETERAN" => Some("RANK_VETERAN"),
            "RANK_MASTER" => Some("RANK_MASTER"),
            "RANK_LEGEND" => Some("RANK_LEGEND"),
            _ => Some("DEFAULT"),
        };
    }
    None
}

pub fn resolve_quality_level(category: &str, item_color: &str, qlt: Option<i32>) -> Option<i32> {
    let tier = resolve_rarity_tier(category, item_color, qlt)?;
    Some(rank_to_qlt(tier).unwrap_or(0))
}

pub fn get_rarity_hex(category: &str, item_color: &str, qlt: Option<i32>) -> Option<&'static str> {
    let tier = resolve_rarity_tier(category, item_color, qlt)?;
    rarity_hex_color(tier)
}

pub fn builtin_extra_items() -> Vec<ItemInfo> {
    vec![
        ItemInfo {
            item_id: "dm6l2".to_string(),
            name_ru: "Протоартефакт".to_string(),
            name_en: "Protoartifact".to_string(),
            category: "artefact".to_string(),
            category_ru: category_ru("artefact").to_string(),
            color: "DEFAULT".to_string(),
            status: "NONE".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/rdt1m5ve.png".to_string(),
            subcategory: "other_arts".to_string(),
            subcategory_ru: subcategory_ru("artefact", "other_arts").to_string(),
            search_aliases: Vec::new(),
        },
        ItemInfo {
            item_id: "y4gr3".to_string(),
            name_ru: "Крупный артефактный фрагмент".to_string(),
            name_en: "Large Artifact Fragment".to_string(),
            category: "misc".to_string(),
            category_ru: category_ru("misc").to_string(),
            color: "DEFAULT".to_string(),
            status: "NONE".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/trash/HgdnRiQ6.png".to_string(),
            subcategory: String::new(),
            subcategory_ru: String::new(),
            search_aliases: Vec::new(),
        },
        ItemInfo {
            item_id: "g49mp".to_string(),
            name_ru: "Сезонный Пропуск".to_string(),
            name_en: "Season Pass".to_string(),
            category: "other".to_string(),
            category_ru: category_ru("other").to_string(),
            color: "RANK_LEGEND".to_string(),
            status: "NON_DROP".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/8AjTFOVB.png".to_string(),
            subcategory: "season_pass".to_string(),
            subcategory_ru: subcategory_ru("other", "season_pass").to_string(),
            search_aliases: vec![
                "боевой пропуск".to_string(),
                "бп".to_string(),
                "battle pass".to_string(),
                "bp".to_string(),
            ],
        },
        ItemInfo {
            item_id: "zz02n".to_string(),
            name_ru: "Сезонный Пропуск + 20 уровней".to_string(),
            name_en: "Season Pass + 20 levels".to_string(),
            category: "other".to_string(),
            category_ru: category_ru("other").to_string(),
            color: "RANK_LEGEND".to_string(),
            status: "NON_DROP".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/kJD59qaP.png".to_string(),
            subcategory: "season_pass".to_string(),
            subcategory_ru: subcategory_ru("other", "season_pass").to_string(),
            search_aliases: vec![
                "боевой пропуск + 20 уровней".to_string(),
                "боевой пропуск 20".to_string(),
                "бп + 20".to_string(),
                "бп 20".to_string(),
                "battle pass + 20 levels".to_string(),
                "bp 20".to_string(),
            ],
        },
        ItemInfo {
            item_id: "5l6n0".to_string(),
            name_ru: "Сезонный Пропуск + 50 уровней".to_string(),
            name_en: "Season Pass + 50 levels".to_string(),
            category: "other".to_string(),
            category_ru: category_ru("other").to_string(),
            color: "RANK_LEGEND".to_string(),
            status: "NON_DROP".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/cpe1d8xz.png".to_string(),
            subcategory: "season_pass".to_string(),
            subcategory_ru: subcategory_ru("other", "season_pass").to_string(),
            search_aliases: vec![
                "боевой пропуск + 50 уровней".to_string(),
                "боевой пропуск 50".to_string(),
                "бп + 50".to_string(),
                "бп 50".to_string(),
                "battle pass + 50 levels".to_string(),
                "bp 50".to_string(),
            ],
        },
        ItemInfo {
            item_id: "4q5nn".to_string(),
            name_ru: "Передаваемый уровень Сезона".to_string(),
            name_en: "Transferable Season Level".to_string(),
            category: "other".to_string(),
            category_ru: category_ru("other").to_string(),
            color: "RANK_LEGEND".to_string(),
            status: "NON_DROP".to_string(),
            icon_path: "https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/0HTPXbZ6.png".to_string(),
            subcategory: "season_pass".to_string(),
            subcategory_ru: subcategory_ru("other", "season_pass").to_string(),
            search_aliases: vec![
                "уровень сезонного пропуска".to_string(),
                "уровни сезонного пропуска".to_string(),
                "уровень боевого пропуска".to_string(),
                "уровни боевого пропуска".to_string(),
                "уровень бп".to_string(),
                "бп уровень".to_string(),
                "season pass level".to_string(),
                "battle pass level".to_string(),
                "bp level".to_string(),
            ],
        },
    ]
}

fn capitalize_first(s: &str) -> String {
    let mut chars = s.chars();
    match chars.next() {
        None => String::new(),
        Some(f) => f.to_uppercase().collect::<String>() + chars.as_str(),
    }
}

pub fn parse_listing_entries(raw_entries: &[Value]) -> Vec<ItemInfo> {
    let mut items = Vec::with_capacity(raw_entries.len());
    let mut seen_ids = HashSet::new();

    for entry in raw_entries {
        let Some(obj) = entry.as_object() else {
            continue;
        };
        let data_path = obj.get("data").and_then(Value::as_str).unwrap_or("");
        let parts: Vec<&str> = data_path.split('/').filter(|p| !p.is_empty()).collect();
        if parts.len() < 3 || parts[0] != "items" {
            continue;
        }

        let raw_cat = parts[1];
        let aliased = category_alias(raw_cat);
        let category = if is_known_category(aliased) {
            aliased
        } else {
            "other"
        };

        let filename = parts[parts.len() - 1];
        let item_id = filename.strip_suffix(".json").unwrap_or(filename);
        if item_id.is_empty() || seen_ids.contains(item_id) || is_known_non_auction(item_id) {
            continue;
        }

        let status_state = obj
            .get("status")
            .and_then(Value::as_object)
            .and_then(|s| s.get("state"))
            .and_then(Value::as_str)
            .unwrap_or("NONE");
        if UNTRADABLE_STATES.contains(&status_state) {
            continue;
        }

        let name_key = obj
            .get("name")
            .and_then(Value::as_object)
            .and_then(|n| n.get("key"))
            .and_then(Value::as_str)
            .unwrap_or("");
        if !name_key.is_empty()
            && NON_AUCTION_KEY_PREFIXES
                .iter()
                .any(|pref| name_key.starts_with(pref))
        {
            continue;
        }

        let lines = obj
            .get("name")
            .and_then(Value::as_object)
            .and_then(|n| n.get("lines"))
            .and_then(Value::as_object);
        let name_ru = lines
            .and_then(|l| l.get("ru").or_else(|| l.get("en")))
            .and_then(Value::as_str)
            .unwrap_or(item_id)
            .trim()
            .to_string();
        if name_ru.is_empty() {
            continue;
        }
        let name_en = lines
            .and_then(|l| l.get("en"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(&name_ru)
            .to_string();

        seen_ids.insert(item_id.to_string());

        let raw_sub = if parts.len() >= 4 {
            parts[2]
        } else if raw_cat == "medicine" && category == "supply" {
            "medicine"
        } else {
            ""
        };
        let sub_key = subcategory_alias(category, raw_sub);
        let sub_label = subcategory_ru(category, sub_key);
        let sub_ru = if !sub_label.is_empty() {
            sub_label.to_string()
        } else if !sub_key.is_empty() {
            capitalize_first(&sub_key.replace('_', " "))
        } else {
            String::new()
        };

        let color = obj
            .get("color")
            .and_then(Value::as_str)
            .unwrap_or("DEFAULT")
            .to_string();
        let icon_path = obj
            .get("icon")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();

        items.push(ItemInfo {
            item_id: item_id.to_string(),
            name_ru,
            name_en,
            category: category.to_string(),
            category_ru: category_ru(category).to_string(),
            color,
            status: status_state.to_string(),
            icon_path,
            subcategory: sub_key.to_string(),
            subcategory_ru: sub_ru,
            search_aliases: Vec::new(),
        });
    }

    items
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SubcategoryNodeDto {
    pub key: String,
    pub label: String,
    pub items: Vec<ItemInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CategoryNodeDto {
    pub key: String,
    pub label: String,
    pub subcategories: Vec<SubcategoryNodeDto>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CategoryCountDto {
    pub key: String,
    pub label: String,
    pub count: usize,
}

struct SearchEntry {
    item: ItemInfo,
    ru_l: String,
    en_l: String,
    id_l: String,
    aliases_l: Vec<String>,
}

struct CatalogInner {
    all_items: Vec<ItemInfo>,
    excluded_ids: HashSet<String>,
    items: Vec<ItemInfo>,
    by_id: HashMap<String, ItemInfo>,
    by_category: HashMap<String, Vec<ItemInfo>>,
    search_index: Vec<SearchEntry>,
    cat_counts: Vec<CategoryCountDto>,
}

impl CatalogInner {
    fn rebuild(&mut self) {
        self.items = if self.excluded_ids.is_empty() {
            self.all_items.clone()
        } else {
            self.all_items
                .iter()
                .filter(|it| !self.excluded_ids.contains(&it.item_id))
                .cloned()
                .collect()
        };

        let mut by_id = HashMap::with_capacity(self.items.len());
        let mut by_cat: HashMap<String, Vec<ItemInfo>> = HashMap::new();
        let mut search_idx = Vec::with_capacity(self.items.len());

        for it in &self.items {
            by_id.insert(it.item_id.clone(), it.clone());
            by_cat
                .entry(it.category.clone())
                .or_default()
                .push(it.clone());
            search_idx.push(SearchEntry {
                item: it.clone(),
                ru_l: it.name_ru.to_lowercase(),
                en_l: it.name_en.to_lowercase(),
                id_l: it.item_id.to_lowercase(),
                aliases_l: it.search_aliases.iter().map(|a| a.to_lowercase()).collect(),
            });
        }

        self.cat_counts = CATEGORY_ORDER
            .iter()
            .map(|&k| CategoryCountDto {
                key: k.to_string(),
                label: category_ru(k).to_string(),
                count: by_cat.get(k).map(Vec::len).unwrap_or(0),
            })
            .collect();
        self.by_id = by_id;
        self.by_category = by_cat;
        self.search_index = search_idx;
    }
}

pub struct ItemCatalog {
    inner: RwLock<CatalogInner>,
}

impl ItemCatalog {
    pub fn new(items: Vec<ItemInfo>, excluded_ids: Option<HashSet<String>>) -> Self {
        let mut inner = CatalogInner {
            all_items: items,
            excluded_ids: excluded_ids.unwrap_or_default(),
            items: Vec::new(),
            by_id: HashMap::new(),
            by_category: HashMap::new(),
            search_index: Vec::new(),
            cat_counts: Vec::new(),
        };
        inner.rebuild();
        Self {
            inner: RwLock::new(inner),
        }
    }

    pub fn load_local_only(
        cache_path: &Path,
        excluded_ids: Option<HashSet<String>>,
    ) -> Result<Self, AppError> {
        let mut raw_entries: Option<Vec<Value>> = None;
        if cache_path.exists() {
            raw_entries = fs::read_to_string(cache_path)
                .ok()
                .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
                .filter(|v| !v.is_empty());
        }
        if raw_entries.is_none() {
            if let Some(bundled) = resolve_local_asset_path("assets/loot_bundle/listing_ru.json") {
                if let Ok(text) = fs::read_to_string(bundled) {
                    raw_entries = serde_json::from_str::<Vec<Value>>(&text)
                        .ok()
                        .filter(|v| !v.is_empty());
                }
            }
        }
        let mut parsed = parse_listing_entries(&raw_entries.unwrap_or_default());
        let mut existing: HashSet<String> = parsed.iter().map(|i| i.item_id.clone()).collect();
        for extra in builtin_extra_items() {
            if !existing.contains(&extra.item_id) && !is_known_non_auction(&extra.item_id) {
                existing.insert(extra.item_id.clone());
                parsed.push(extra);
            }
        }
        Ok(Self::new(parsed, excluded_ids))
    }

    pub fn is_cache_fresh(cache_path: &Path, max_age_sec: u64) -> bool {
        if !cache_path.exists() {
            return false;
        }
        fs::metadata(cache_path)
            .ok()
            .and_then(|m| m.modified().ok())
            .and_then(|m| SystemTime::now().duration_since(m).ok())
            .map(|age| age < Duration::from_secs(max_age_sec))
            .unwrap_or(false)
    }

    pub async fn load_async(
        cache_path: &Path,
        force_refresh: bool,
        max_age_sec: u64,
        excluded_ids: Option<HashSet<String>>,
        client: &reqwest::Client,
    ) -> Result<Self, AppError> {
        let mut raw_entries: Option<Vec<Value>> = None;

        if !force_refresh && Self::is_cache_fresh(cache_path, max_age_sec) {
            let p = cache_path.to_path_buf();
            raw_entries = tokio::task::spawn_blocking(move || {
                fs::read_to_string(&p)
                    .ok()
                    .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
                    .filter(|v| !v.is_empty())
            })
            .await
            .ok()
            .flatten();
        }

        if raw_entries.is_none() {
            let mut last_err = String::new();
            for url in LISTING_URLS {
                match client.get(*url).timeout(Duration::from_secs(15)).send().await {
                    Ok(resp) if resp.status().is_success() => {
                        if let Ok(entries) = resp.json::<Vec<Value>>().await {
                            let test_parsed = parse_listing_entries(&entries);
                            if !test_parsed.is_empty() {
                                let cp = cache_path.to_path_buf();
                                let entries_for_save = entries.clone();
                                let _ = tokio::task::spawn_blocking(move || {
                                    let _ = atomic_write_json(&cp, &entries_for_save, false);
                                })
                                .await;
                                raw_entries = Some(entries);
                                break;
                            }
                        }
                    }
                    Ok(resp) => {
                        last_err = format!("HTTP {}", resp.status());
                    }
                    Err(err) => {
                        last_err = err.to_string();
                    }
                }
            }

            if raw_entries.is_none() {
                let fallback = Self::load_local_only(cache_path, excluded_ids.clone())?;
                if !fallback.is_empty() {
                    return Ok(fallback);
                }
                return Err(AppError::Api(format!(
                    "Не удалось скачать каталог предметов: {last_err}"
                )));
            }
        }

        let mut parsed = parse_listing_entries(&raw_entries.unwrap_or_default());
        let mut existing: HashSet<String> = parsed.iter().map(|i| i.item_id.clone()).collect();
        for extra in builtin_extra_items() {
            if !existing.contains(&extra.item_id) && !is_known_non_auction(&extra.item_id) {
                existing.insert(extra.item_id.clone());
                parsed.push(extra);
            }
        }

        Ok(Self::new(parsed, excluded_ids))
    }

    pub fn load(
        cache_path: &Path,
        _force_refresh: bool,
        _max_age_sec: u64,
        excluded_ids: Option<HashSet<String>>,
    ) -> Result<Self, AppError> {
        Self::load_local_only(cache_path, excluded_ids)
    }

    pub fn len(&self) -> usize {
        self.inner.read().items.len()
    }

    pub fn is_empty(&self) -> bool {
        self.inner.read().items.is_empty()
    }

    pub fn get(&self, item_id: &str) -> Option<ItemInfo> {
        self.inner.read().by_id.get(item_id).cloned()
    }

    pub fn all_items(&self) -> Vec<ItemInfo> {
        self.inner.read().items.clone()
    }

    pub fn apply_exclusions(&self, excluded_ids: HashSet<String>) {
        let mut inner = self.inner.write();
        inner.excluded_ids = excluded_ids;
        inner.rebuild();
    }

    pub fn exclude_id(&self, item_id: &str) -> bool {
        let mut inner = self.inner.write();
        if inner.excluded_ids.contains(item_id) {
            return false;
        }
        inner.excluded_ids.insert(item_id.to_string());
        inner.rebuild();
        true
    }

    pub fn replace_from(&self, other: ItemCatalog) {
        *self.inner.write() = other.inner.into_inner();
    }

    pub fn search(&self, query: &str, limit: usize) -> Vec<ItemInfo> {
        let q = query.trim().to_lowercase();
        let inner = self.inner.read();
        if q.is_empty() {
            return inner.items.iter().take(limit).cloned().collect();
        }

        let mut prefix_hits = Vec::new();
        let mut sub_hits = Vec::new();
        for entry in &inner.search_index {
            let is_prefix = entry.ru_l.starts_with(&q)
                || entry.en_l.starts_with(&q)
                || entry.id_l == q
                || entry.aliases_l.iter().any(|a| a.starts_with(&q));
            if is_prefix {
                prefix_hits.push(entry.item.clone());
                if prefix_hits.len() >= limit {
                    return prefix_hits;
                }
            } else {
                let is_sub = entry.ru_l.contains(&q)
                    || entry.en_l.contains(&q)
                    || entry.id_l.contains(&q)
                    || entry.aliases_l.iter().any(|a| a.contains(&q));
                if is_sub {
                    sub_hits.push(entry.item.clone());
                }
            }
        }
        prefix_hits.extend(sub_hits);
        prefix_hits.truncate(limit);
        prefix_hits
    }

    pub fn items_by_categories(
        &self,
        categories: &[String],
        category_selected_items: Option<&BTreeMap<String, Vec<String>>>,
    ) -> Vec<ItemInfo> {
        let cat_set: HashSet<&str> = categories.iter().map(String::as_str).collect();
        if cat_set.is_empty() {
            return Vec::new();
        }

        let inner = self.inner.read();
        let mut result = Vec::new();
        let mut seen = HashSet::new();

        let push_cat = |cat_k: &str, out: &mut Vec<ItemInfo>| {
            let Some(list) = inner.by_category.get(cat_k) else {
                return;
            };
            if let Some(allowed_ids) = category_selected_items.and_then(|m| m.get(cat_k)) {
                let allowed: HashSet<&str> = allowed_ids.iter().map(String::as_str).collect();
                for it in list {
                    if allowed.contains(it.item_id.as_str()) {
                        out.push(it.clone());
                    }
                }
            } else {
                out.extend(list.iter().cloned());
            }
        };

        for &cat_k in CATEGORY_ORDER {
            if cat_set.contains(cat_k) {
                seen.insert(cat_k);
                push_cat(cat_k, &mut result);
            }
        }
        for &cat_k in &cat_set {
            if !seen.contains(cat_k) {
                push_cat(cat_k, &mut result);
            }
        }
        result
    }

    pub fn category_tree(&self) -> Vec<CategoryNodeDto> {
        let snapshot = self.inner.read().items.clone();
        let mut by_cat: HashMap<&str, Vec<ItemInfo>> = HashMap::new();
        for it in snapshot {
            let cat_key = CATEGORY_ORDER
                .iter()
                .copied()
                .find(|&k| k == it.category)
                .unwrap_or("other");
            by_cat.entry(cat_key).or_default().push(it);
        }

        let mut tree = Vec::with_capacity(CATEGORY_ORDER.len());
        for &cat_key in CATEGORY_ORDER {
            let label = category_ru(cat_key).to_string();
            let Some(cat_items) = by_cat.remove(cat_key) else {
                continue;
            };
            if cat_items.is_empty() {
                continue;
            }

            let has_named_subs = cat_items.iter().any(|it| !it.subcategory.is_empty());
            if !has_named_subs {
                let mut sorted = cat_items;
                sorted.sort_by(|a, b| {
                    a.name_ru
                        .to_lowercase()
                        .cmp(&b.name_ru.to_lowercase())
                        .then_with(|| a.item_id.cmp(&b.item_id))
                });
                tree.push(CategoryNodeDto {
                    key: cat_key.to_string(),
                    label,
                    subcategories: vec![SubcategoryNodeDto {
                        key: String::new(),
                        label: String::new(),
                        items: sorted,
                    }],
                });
                continue;
            }

            let mut by_sub: HashMap<String, Vec<ItemInfo>> = HashMap::new();
            for it in cat_items {
                by_sub.entry(it.subcategory.clone()).or_default().push(it);
            }

            let sub_order = subcategory_order(cat_key);
            let mut ordered_subs: Vec<String> = sub_order
                .iter()
                .filter(|&&sk| !sk.is_empty() && by_sub.contains_key(sk))
                .map(|&s| s.to_string())
                .collect();
            let mut extra_subs: Vec<String> = by_sub
                .keys()
                .filter(|sk| !sk.is_empty() && !sub_order.contains(&sk.as_str()))
                .cloned()
                .collect();
            extra_subs.sort();
            ordered_subs.extend(extra_subs);
            if by_sub.contains_key("") {
                ordered_subs.push(String::new());
            }

            let mut subcategories = Vec::with_capacity(ordered_subs.len());
            for sub_key in ordered_subs {
                let mut sub_items = by_sub.remove(&sub_key).unwrap_or_default();
                sub_items.sort_by(|a, b| {
                    a.name_ru
                        .to_lowercase()
                        .cmp(&b.name_ru.to_lowercase())
                        .then_with(|| a.item_id.cmp(&b.item_id))
                });
                let known_label = subcategory_ru(cat_key, &sub_key);
                let sub_label = if !known_label.is_empty() {
                    known_label.to_string()
                } else if let Some(first) = sub_items.first() {
                    if !first.subcategory_ru.is_empty() {
                        first.subcategory_ru.clone()
                    } else if sub_key.is_empty() {
                        "Прочее".to_string()
                    } else {
                        capitalize_first(&sub_key.replace('_', " "))
                    }
                } else {
                    "Прочее".to_string()
                };
                subcategories.push(SubcategoryNodeDto {
                    key: sub_key,
                    label: sub_label,
                    items: sub_items,
                });
            }

            tree.push(CategoryNodeDto {
                key: cat_key.to_string(),
                label,
                subcategories,
            });
        }
        tree
    }

    pub fn category_counts(&self) -> Vec<CategoryCountDto> {
        self.inner.read().cat_counts.clone()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_listing_excludes_untradable_and_seed_and_aliases() {
        let raw = vec![
            serde_json::json!({
                "data": "items/medicine/medkit.json",
                "name": { "lines": { "ru": "Аптечка", "en": "Medkit" } },
                "status": { "state": "NONE" },
                "color": "DEFAULT"
            }),
            serde_json::json!({
                "data": "items/weapon_modules/weapon_module_core/core1.json",
                "name": { "lines": { "ru": "Ядро", "en": "Core" } },
                "status": { "state": "NONE" }
            }),
            serde_json::json!({
                "data": "items/artefact/thermal/pers1.json",
                "name": { "lines": { "ru": "Персональный арт", "en": "Personal" } },
                "status": { "state": "PERSONAL_ON_GET" }
            }),
            serde_json::json!({
                "data": "items/misc/0ndk.json",
                "name": { "lines": { "ru": "Не аукционный", "en": "Non-auc" } },
                "status": { "state": "NONE" }
            }),
        ];
        let parsed = parse_listing_entries(&raw);
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[0].category, "supply");
        assert_eq!(parsed[0].subcategory, "medicine");
        assert_eq!(parsed[1].category, "attachment");
        assert_eq!(parsed[1].subcategory, "weapon_modules");
    }

    #[test]
    fn test_builtin_extra_items_and_prefix_search() {
        let mut items = vec![ItemInfo {
            item_id: "x1".to_string(),
            name_ru: "Супер Протоартефакт".to_string(),
            name_en: "Super Proto".to_string(),
            category: "artefact".to_string(),
            category_ru: "Артефакты".to_string(),
            color: "DEFAULT".to_string(),
            status: "NONE".to_string(),
            icon_path: String::new(),
            subcategory: String::new(),
            subcategory_ru: String::new(),
            search_aliases: Vec::new(),
        }];
        items.extend(builtin_extra_items());
        let cat = ItemCatalog::new(items, None);

        let hits = cat.search("прото", 10);
        assert_eq!(hits[0].item_id, "dm6l2");
        assert_eq!(hits[1].item_id, "x1");

        let bp_hits = cat.search("бп", 10);
        assert!(bp_hits.iter().any(|i| i.item_id == "g49mp"));
        assert!(bp_hits.iter().any(|i| i.item_id == "zz02n"));
        assert!(bp_hits.iter().any(|i| i.item_id == "5l6n0"));
        assert!(bp_hits.iter().any(|i| i.item_id == "4q5nn"));
    }

    #[test]
    fn test_rarity_resolution_artefact_vs_gear_vs_misc() {
        assert_eq!(resolve_quality_level("artefact", "DEFAULT", Some(4)), Some(4));
        assert_eq!(resolve_quality_level("artefact", "DEFAULT", None), None);
        assert_eq!(get_rarity_hex("artefact", "DEFAULT", Some(5)), Some("#FFD43B"));
        assert_eq!(resolve_quality_level("armor", "RANK_MASTER", None), Some(4));
        assert_eq!(get_rarity_hex("weapon", "RANK_VETERAN", None), Some("#D273FF"));
        assert_eq!(resolve_quality_level("misc", "RANK_MASTER", Some(3)), None);
        assert_eq!(get_rarity_hex("misc", "RANK_MASTER", None), None);
    }

    #[test]
    fn test_items_by_categories_overrides() {
        let cat = ItemCatalog::new(builtin_extra_items(), None);
        let mut overrides = BTreeMap::new();
        overrides.insert("other".to_string(), vec!["g49mp".to_string()]);
        let filtered = cat.items_by_categories(&["other".to_string()], Some(&overrides));
        assert_eq!(filtered.len(), 1);
        assert_eq!(filtered[0].item_id, "g49mp");
    }
}
