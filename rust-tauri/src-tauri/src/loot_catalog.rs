//! Full STALCRAFT item catalog (EXBO + stalzone.wiki open-world loot) and NPC vendor price cache.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use parking_lot::Mutex;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::sync::OnceLock;

use crate::catalog::{
    builtin_extra_items, category_alias, category_ru, ItemCatalog, UNTRADABLE_STATES,
};
use crate::models::{atomic_write_json, resolve_local_asset_path, AppError};
use crate::non_auction_seed::is_known_non_auction;

pub const DB_BASE_URLS: &[&str] = &[
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/global",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
];

pub const STALZONE_WIKI_OTHER_URL: &str = "https://stalzone.wiki/items/other";
pub const STALZONE_WIKI_CDN: &str = "https://cdn3.stalzone.wiki/exbo_item_parser";

pub const CORE_LOOT_CATEGORIES: &[&str] = &[
    "artefact",
    "trash",
    "barter",
    "misc",
    "supply",
    "bullet",
    "grenade",
    "attachment",
    "containers",
    "backpacks",
    "device",
    "other",
];

pub const VENDOR_TTL_SEC: f64 = 30.0 * 86400.0;

pub fn loot_category_ru(key: &str) -> &'static str {
    match key {
        "trash" => "Хлам (Скупщик)",
        "barter" => "Бартер (споты)",
        "artefact" | "armor" | "weapon" | "attachment" | "containers" | "backpacks" | "device"
        | "bullet" | "grenade" | "supply" | "misc" | "other" => category_ru(key),
        _ => "Прочее",
    }
}

pub fn is_known_loot_category(key: &str) -> bool {
    matches!(
        key,
        "artefact"
            | "armor"
            | "weapon"
            | "attachment"
            | "containers"
            | "backpacks"
            | "device"
            | "bullet"
            | "grenade"
            | "supply"
            | "misc"
            | "other"
            | "trash"
            | "barter"
    )
}

/// Verified NPC Fence ("Скупщик") base sell prices and unit weights (kg) from in-game tooltips.
pub const KNOWN_FENCE_PRICES: &[(&str, (f64, f64))] = &[
    ("kF5w8dfj", (20000.0, 0.2)),     // Драгоценности
    ("FTTRhnGd", (15000.0, 0.2)),     // Данные «Шепота»
    ("iQt2o7wz", (500.0, 0.15)),      // Пси-органический препарат
    ("rGXyBfEO", (900.0, 0.15)),      // Псалмы «Шепота»
    ("custom_bezoar", (80.0, 0.019)), // Безоар
    ("EjU0RVUv", (2500.0, 0.55)),     // Сердце мутанта
    ("PGuLMxZD", (3000.0, 0.55)),     // Селезенка мутанта
    ("mQa1w5wX", (12000.0, 0.4)),     // Коллекционные предметы
    ("h8DbEcAu", (1000.0, 0.25)),     // Странный гребень
    ("tnuv02f7", (2400.0, 0.4)),      // Подшерсток дикой гончей
    ("9W18dq9t", (1800.0, 0.25)),     // Детали имплантов «Шепота»
    ("FDVzVqEA", (2400.0, 0.5)),      // Рука сильного шныря
    ("klwv", (880.0, 0.1)),           // Нефть
    ("rFggScZT", (1600.0, 0.4)),      // Щупальца сильного упыря
];

pub fn get_known_fence_price(item_id: &str) -> Option<(f64, f64)> {
    KNOWN_FENCE_PRICES
        .iter()
        .find(|(id, _)| *id == item_id)
        .map(|(_, val)| *val)
}

/// Per-rarity buyout prices for items whose value depends on quality tier (qlt 0..5).
pub const BUYOUT_TABLE_QLT_PRICES: &[(&str, [f64; 6])] = &[
    (
        "dm6l2",
        [1100.0, 1100.0, 2000.0, 5000.0, 10000.0, 20000.0], // Протоартефакт
    ),
];

/// Fixed unit buyout prices (RUB) for 81 items from the Discord buyout table.
pub const BUYOUT_TABLE_PRICES: &[(&str, f64)] = &[
    // Column 1
    ("w3923", 1250.0),   // Сменный аккумулятор
    ("9mmq", 2300.0),    // Мякоть солевика
    ("g00n", 8600.0),    // Мякоть сластены
    ("5ddo", 600.0),     // Мякоть куборбуза
    ("y770", 1000.0),    // Мякоть лимонника
    ("prrd", 1000.0),    // Янтарная полынь
    ("npp9", 200.0),     // Чертоцвет
    ("ovv5", 70.0),      // Гнозис
    ("rrrz", 20.0),      // Бледнолист
    ("m22k", 30.0),      // Водонос
    ("033k", 10.0),      // Кислотная крапива
    ("lll2", 1500.0),    // Золотые минералы
    ("jlll", 400.0),     // Алые минералы
    ("qvv4", 150.0),     // Пурпурные минералы
    ("wooz", 25.0),      // Тусклые минералы
    ("kllj", 65.0),      // Лазурные минералы
    ("400j", 35.0),      // Изумрудные минералы
    ("ovj0", 5000.0),    // Гипофиз мертвеца
    ("woro", 5000.0),    // Опухоль мертвеца
    ("z3ozm", 3990.0),   // Сахар («Светящийся сахар»)
    // Column 2
    ("03p1", 5750.0),    // Газовый баллон
    ("jl66", 5700.0),    // Защитное снаряжение
    ("dj92", 3500.0),    // Набор кухонных ножей
    ("55olq", 24000.0),  // Остатки приборов «Шепота»
    ("dq2n", 2950.0),    // Мультитул
    ("2d56", 6200.0),    // Набор болтов
    ("401j", 3800.0),    // Батарея холодного синтеза
    ("z7pn", 250.0),     // Ткань
    ("5lo3o", 3500.0),   // Копыто сильного кабана
    ("7l127", 280.0),    // Аномальная пыль
    ("npq3", 1000.0),    // Аномальная плазма
    ("5logg", 1200.0),   // Странный артефакт
    ("w39k3", 1400.0),   // Огромный артефактный фрагмент
    ("y4gr3", 750.0),    // Крупный артефактный фрагмент
    ("55ymq", 500.0),    // Обычный артефактный фрагмент
    ("z3k1m", 250.0),    // Малый артефактный фрагмент
    ("4koro", 97.0),     // Образцы
    ("npz3", 700.0),     // Кастрюля
    ("ov50", 600.0),     // Сковорода
    ("gnpr5", 140000.0), // Темный Лимб
    ("rjvwy", 700000.0), // Сердце Лимб
    // Column 3
    ("dryl2", 8000.0),   // Селезенка мутанта из Любеча
    ("l0ryo", 100000.0), // Черная селезенка
    ("21065", 8000.0),   // Сердце мутанта из Любеча
    ("40vn", 10000.0),   // Аммиак
    ("j5456", 1300.0),   // Отличная тушенка
    ("qjmjk", 1000.0),   // Боевой горох
    ("jl77", 500.0),     // Железо
    ("y7po", 350.0),     // Реагенты
    ("w732", 500.0),     // Селитра
    ("qvwk", 500.0),     // Клей
    ("dm1ln", 500.0),    // Красная икра
    ("ll6q", 2500.0),    // Едкий Натрий
    ("qvm9", 7250.0),    // Азотная Кислота
    ("4njo", 500.0),     // Хлорид алюминия
    ("jon0", 500.0),     // Нашатырь
    ("g0gp", 250.0),     // Гнилые доски
    ("wokd", 2000.0),    // Смазочные материалы
    ("l2oo", 875.0),     // Зажигательное покрытие
    ("1r246", 2250.0),   // Хорог
    ("1rl71", 1300.0),   // Пыль изменения
    // Column 4
    ("dqg5", 500.0),     // Животный жир
    ("y391o", 500.0),    // Колбасная нарезка
    ("6rpy", 1000.0),    // Помидор
    ("7rp7", 100.0),     // Чеснок
    ("5dp0", 1000.0),    // Банка с пшеном
    ("03v1", 600.0),     // Колба с раствором
    ("rr05", 1000.0),    // Дрожжи
    ("1dk6", 4000.0),    // Набор специй
    ("3rpg", 3250.0),    // Полутухлая рыба
    ("dq0n", 1500.0),    // Мясо хрюши
    ("2d76", 1500.0),    // Мясо кабана
    ("vrpd", 1500.0),    // Мясо шавки
    ("prl2", 100.0),     // Кофе
    ("zz1o2", 1750.0),   // Фасолевый суп
    ("3g12z", 1000.0),   // Жаркое из мутантов
    ("g4lz0", 6500.0),   // «Биозаплатка»
    ("6w59j", 2000.0),   // «УДАР»
    ("vjy3n", 3500.0),   // Эпинефрин
    ("g4l10", 3500.0),   // Анаболик «ATLAS»
    ("17k6", 5000.0),    // Фермент мутации
];

/// Return community buyout table price (RUB) for an item and quality tier, if listed.
pub fn get_buyout_table_price(item_id: &str, qlt: i32) -> Option<f64> {
    for (id, arr) in BUYOUT_TABLE_QLT_PRICES {
        if *id == item_id {
            let idx = if (0..=5).contains(&qlt) {
                qlt as usize
            } else {
                0
            };
            return Some(arr[idx]);
        }
    }
    BUYOUT_TABLE_PRICES
        .iter()
        .find(|(id, _)| *id == item_id)
        .map(|(_, price)| *price)
}

const COSMETIC_WORDS: &[&str] = &[
    "краска",
    "камуфляж",
    "брелок",
    "стикер",
    "облик",
    "мотив",
    "скин",
    "узор",
    "набор краски",
    "фон «",
];

const HIDEOUT_FURNITURE_WORDS: &[&str] = &[
    "ковер",
    "диван",
    "кресло",
    "стул",
    "табурет",
    "кровать",
    "матрас",
    "шкаф",
    "тумба",
    "стеллаж",
    "полки",
    "телевизор",
    "чайник",
    "проигрыватель",
    "раковина",
    "ванна",
    "туалет",
    "мусорное ведро",
    "кухонный стол",
    "кухонная плита",
    "круглый стол",
    "металлический стол",
    "стол",
];

fn name_clean_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"[«»"'`\[\](){}+.,:;!?—–\-]+"#).unwrap())
}

fn next_f_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?s)self\.__next_f\.push\(\[1,"(.*?)"\]\)"#).unwrap())
}

pub fn normalize_name(text: &str) -> String {
    let lowered = text.trim().to_lowercase();
    let cleaned = name_clean_re().replace_all(&lowered, " ");
    cleaned.split_whitespace().collect::<Vec<_>>().join(" ")
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LootItemInfo {
    #[serde(alias = "id")]
    pub item_id: String,
    pub name_ru: String,
    #[serde(default)]
    pub name_en: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub category_ru: String,
    #[serde(default = "default_color")]
    pub color: String,
    #[serde(default = "default_status")]
    pub status: String,
    #[serde(default)]
    pub data_path: String,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub is_personal: bool,
    #[serde(default = "default_true")]
    pub is_auctionable: bool,
}

fn default_color() -> String {
    "DEFAULT".to_string()
}

fn default_status() -> String {
    "NONE".to_string()
}

fn default_true() -> bool {
    true
}

pub fn builtin_custom_loot() -> Vec<LootItemInfo> {
    vec![LootItemInfo {
        item_id: "custom_bezoar".to_string(),
        name_ru: "Безоар".to_string(),
        name_en: "Bezoar".to_string(),
        category: "trash".to_string(),
        category_ru: "Хлам (Скупщик)".to_string(),
        color: "DEFAULT".to_string(),
        status: "NONE".to_string(),
        data_path: String::new(),
        icon_path: "assets/custom_icons/custom_bezoar.png".to_string(),
        is_personal: false,
        is_auctionable: false,
    }]
}

/// Return true if item is realistic open-world/inventory loot (skips weapons, armor, skins, paints, furniture).
pub fn is_open_world_loot(it: &LootItemInfo) -> bool {
    if it.category == "weapon" || it.category == "armor" {
        return false;
    }
    if matches!(
        it.category.as_str(),
        "artefact"
            | "trash"
            | "barter"
            | "misc"
            | "supply"
            | "bullet"
            | "grenade"
            | "attachment"
            | "containers"
            | "backpacks"
            | "device"
    ) {
        return true;
    }
    if it.category == "other" {
        let nl = it.name_ru.to_lowercase();
        let nl = nl.trim();
        if COSMETIC_WORDS.iter().any(|w| nl.contains(w)) {
            return false;
        }
        if HIDEOUT_FURNITURE_WORDS.contains(&nl) {
            return false;
        }
        if it.status == "PERSONAL_ON_USE" && nl.starts_with('«') && nl.ends_with('»') {
            return false;
        }
        return true;
    }
    false
}

/// Parse all `listing.json` entries including non-auctionable and personal loot.
pub fn parse_full_listing_entries(
    raw_entries: &[Value],
    excluded_ids: Option<&HashSet<String>>,
) -> Vec<LootItemInfo> {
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
        let category = if is_known_loot_category(aliased) {
            aliased
        } else {
            "other"
        };

        let filename = parts[parts.len() - 1];
        let item_id = filename.strip_suffix(".json").unwrap_or(filename);
        if item_id.is_empty() || seen_ids.contains(item_id) {
            continue;
        }

        let status_state = obj
            .get("status")
            .and_then(Value::as_object)
            .and_then(|s| s.get("state"))
            .and_then(Value::as_str)
            .unwrap_or("NONE");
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

        let is_personal = UNTRADABLE_STATES.contains(&status_state);
        let is_excluded = excluded_ids.map(|s| s.contains(item_id)).unwrap_or(false);
        let is_auctionable = !is_personal && !is_known_non_auction(item_id) && !is_excluded;

        seen_ids.insert(item_id.to_string());
        items.push(LootItemInfo {
            item_id: item_id.to_string(),
            name_ru,
            name_en,
            category: category.to_string(),
            category_ru: loot_category_ru(category).to_string(),
            color: obj
                .get("color")
                .and_then(Value::as_str)
                .unwrap_or("DEFAULT")
                .to_string(),
            status: status_state.to_string(),
            data_path: data_path.to_string(),
            icon_path: obj
                .get("icon")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            is_personal,
            is_auctionable,
        });
    }

    items
}

fn decode_next_f_blob(html: &str) -> String {
    let mut blob = String::new();
    for cap in next_f_re().captures_iter(html) {
        let ch = &cap[1];
        if ch.starts_with("error") {
            continue;
        }
        let quoted = format!("\"{ch}\"");
        if let Ok(decoded) = serde_json::from_str::<String>(&quoted) {
            blob.push_str(&decoded);
        }
    }
    blob
}

/// Extract raw item JSON objects from `stalzone.wiki/items/other` Next.js RSC payload.
pub fn parse_stalzone_wiki_other_html(html: &str) -> Vec<Value> {
    let blob = decode_next_f_blob(html);
    let Some(idx) = blob.find("[{\"exbo_id\":") else {
        return Vec::new();
    };
    let slice = &blob[idx..];
    let mut de = serde_json::Deserializer::from_str(slice).into_iter::<Value>();
    match de.next() {
        Some(Ok(Value::Array(arr))) => arr.into_iter().filter(Value::is_object).collect(),
        _ => Vec::new(),
    }
}

pub fn wiki_raw_to_loot_items(raw_items: &[Value]) -> Vec<LootItemInfo> {
    let mut out = Vec::new();
    let mut seen = HashSet::new();

    for it in raw_items {
        let Some(obj) = it.as_object() else {
            continue;
        };
        let iid = obj
            .get("exbo_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        if iid.is_empty() || seen.contains(iid) {
            continue;
        }
        let raw_cat = obj
            .get("category")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        let name_obj = obj.get("name").and_then(Value::as_object);
        let key = name_obj
            .and_then(|n| n.get("key"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let lines = name_obj
            .and_then(|n| n.get("lines"))
            .and_then(Value::as_object);
        let name_ru = lines
            .and_then(|l| l.get("ru").or_else(|| l.get("en")))
            .and_then(Value::as_str)
            .unwrap_or(iid)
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

        let (cat, is_auc) = if raw_cat == "other/trash" {
            ("trash", false)
        } else if raw_cat == "other/barter" {
            ("barter", false)
        } else if raw_cat == "other/hideout" {
            ("misc", true)
        } else if raw_cat == "other/misc"
            && (key.starts_with("item.misc.")
                || key.starts_with("item.filler.")
                || key.starts_with("item.brt.")
                || key.starts_with("item.loot."))
        {
            ("trash", false)
        } else if raw_cat == "other/useful" {
            ("other", false)
        } else {
            continue;
        };

        seen.insert(iid.to_string());
        out.push(LootItemInfo {
            item_id: iid.to_string(),
            name_ru,
            name_en,
            category: cat.to_string(),
            category_ru: loot_category_ru(cat).to_string(),
            color: obj
                .get("color")
                .and_then(Value::as_str)
                .unwrap_or("DEFAULT")
                .to_string(),
            status: "NONE".to_string(),
            data_path: format!("wiki:{iid}"),
            icon_path: format!("{STALZONE_WIKI_CDN}/{raw_cat}/{iid}.png"),
            is_personal: false,
            is_auctionable: is_auc,
        });
    }

    out
}

fn load_wiki_items_from_file(path: &Path) -> Vec<LootItemInfo> {
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
        .map(|arr| {
            arr.into_iter()
                .filter_map(|v| serde_json::from_value::<LootItemInfo>(v).ok())
                .filter(|it| !it.item_id.is_empty())
                .collect()
        })
        .unwrap_or_default()
}

/// Load or fetch open-world trash/barter/mutant loot items from stalzone.wiki.
pub async fn fetch_or_load_wiki_loot(
    cache_path: &Path,
    max_age_sec: u64,
    force_refresh: bool,
) -> Vec<LootItemInfo> {
    if !force_refresh && cache_path.is_file() {
        let fresh = if max_age_sec == 0 {
            true
        } else {
            fs::metadata(cache_path)
                .and_then(|m| m.modified())
                .ok()
                .and_then(|m| SystemTime::now().duration_since(m).ok())
                .map(|age| age < Duration::from_secs(max_age_sec))
                .unwrap_or(false)
        };
        if fresh {
            let loaded = load_wiki_items_from_file(cache_path);
            if !loaded.is_empty() {
                return loaded;
            }
        }
    }

    if let Ok(client) = reqwest::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()
    {
        if let Ok(resp) = client.get(STALZONE_WIKI_OTHER_URL).send().await {
            if resp.status().is_success() {
                if let Ok(html) = resp.text().await {
                    let raw = parse_stalzone_wiki_other_html(&html);
                    let loot_items = wiki_raw_to_loot_items(&raw);
                    if !loot_items.is_empty() {
                        let _ = atomic_write_json(cache_path, &loot_items, false);
                        return loot_items;
                    }
                }
            }
        }
    }

    if cache_path.is_file() {
        return load_wiki_items_from_file(cache_path);
    }
    Vec::new()
}

#[inline]
fn normalized_levenshtein_ratio(a: &[char], b: &[char]) -> f64 {
    let n = a.len();
    let m = b.len();
    if n == 0 && m == 0 {
        return 1.0;
    }
    if n == 0 || m == 0 {
        return 0.0;
    }
    let mut prev: Vec<usize> = (0..=m).collect();
    let mut curr = vec![0usize; m + 1];
    for (i, &ac) in a.iter().enumerate() {
        curr[0] = i + 1;
        for (j, &bc) in b.iter().enumerate() {
            let cost = usize::from(ac != bc);
            curr[j + 1] = (prev[j + 1] + 1).min(curr[j] + 1).min(prev[j] + cost);
        }
        std::mem::swap(&mut prev, &mut curr);
    }
    let dist = prev[m];
    1.0 - (dist as f64) / (n.max(m) as f64)
}

#[derive(Clone)]
struct MatchEntry {
    item: LootItemInfo,
    cands: Vec<(String, Vec<char>, HashSet<String>)>,
}

/// In-memory catalog of all STALCRAFT items for loot recognition and valuation.
pub struct LootCatalog {
    pub items: Vec<LootItemInfo>,
    pub by_id: HashMap<String, LootItemInfo>,
    norm_ru: HashMap<String, LootItemInfo>,
    norm_en: HashMap<String, LootItemInfo>,
    match_cache: Vec<MatchEntry>,
}

impl LootCatalog {
    pub fn new(items: Vec<LootItemInfo>) -> Self {
        let mut by_id = HashMap::with_capacity(items.len());
        for it in &items {
            by_id.insert(it.item_id.clone(), it.clone());
        }
        let mut cat = Self {
            items,
            by_id,
            norm_ru: HashMap::new(),
            norm_en: HashMap::new(),
            match_cache: Vec::new(),
        };
        cat.rebuild_name_maps();
        cat
    }

    fn rebuild_name_maps(&mut self) {
        self.norm_ru.clear();
        self.norm_en.clear();
        self.match_cache.clear();

        for it in &self.items {
            let n_ru = normalize_name(&it.name_ru);
            let n_en = normalize_name(&it.name_en);
            if !n_ru.is_empty() && !self.norm_ru.contains_key(&n_ru) {
                self.norm_ru.insert(n_ru.clone(), it.clone());
            }
            if !n_en.is_empty() && !self.norm_en.contains_key(&n_en) {
                self.norm_en.insert(n_en.clone(), it.clone());
            }

            let mut cands = Vec::with_capacity(2);
            if !n_ru.is_empty() {
                let chars = n_ru.chars().collect();
                let tokens = n_ru.split_whitespace().map(String::from).collect();
                cands.push((n_ru.clone(), chars, tokens));
            }
            if !n_en.is_empty() && n_en != n_ru {
                let chars = n_en.chars().collect();
                let tokens = n_en.split_whitespace().map(String::from).collect();
                cands.push((n_en, chars, tokens));
            }
            if !cands.is_empty() {
                self.match_cache.push(MatchEntry {
                    item: it.clone(),
                    cands,
                });
            }
        }
    }

    pub fn len(&self) -> usize {
        self.items.len()
    }

    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }

    pub fn get(&self, item_id: &str) -> Option<&LootItemInfo> {
        self.by_id.get(item_id)
    }

    pub fn has_category(&self, cat: &str) -> bool {
        self.items.iter().any(|it| it.category == cat)
    }

    pub fn merge_items(&mut self, extra_items: Vec<LootItemInfo>) -> usize {
        let mut added = 0;
        for it in extra_items {
            if !it.item_id.is_empty() && !self.by_id.contains_key(&it.item_id) {
                self.by_id.insert(it.item_id.clone(), it.clone());
                self.items.push(it);
                added += 1;
            }
        }
        if added > 0 {
            self.rebuild_name_maps();
        }
        added
    }

    /// Recompute auctionability flags when the active region's excluded IDs change.
    pub fn apply_exclusions(&mut self, excluded_ids: &HashSet<String>) {
        for it in &mut self.items {
            if it.is_personal
                || it.category == "trash"
                || it.category == "barter"
                || it.item_id == "custom_bezoar"
            {
                it.is_auctionable = false;
            } else if it.data_path.starts_with("wiki:") && it.category != "misc" {
                it.is_auctionable = false;
            } else {
                it.is_auctionable =
                    !is_known_non_auction(&it.item_id) && !excluded_ids.contains(&it.item_id);
            }
        }
        for it in &self.items {
            self.by_id.insert(it.item_id.clone(), it.clone());
        }
    }

    pub fn from_item_catalog(catalog: &ItemCatalog) -> Self {
        let converted = catalog
            .all_items()
            .into_iter()
            .map(|it| {
                let is_personal = UNTRADABLE_STATES.contains(&it.status.as_str());
                LootItemInfo {
                    item_id: it.item_id,
                    name_ru: it.name_ru,
                    name_en: it.name_en,
                    category: it.category,
                    category_ru: it.category_ru,
                    color: it.color,
                    status: it.status,
                    data_path: String::new(),
                    icon_path: it.icon_path,
                    is_personal,
                    is_auctionable: !is_personal,
                }
            })
            .collect();
        Self::new(converted)
    }

    pub fn load(
        listing_path: &Path,
        excluded_ids: Option<&HashSet<String>>,
        fallback_catalog: Option<&ItemCatalog>,
        wiki_cache_path: Option<&Path>,
    ) -> Self {
        let mut cat: Option<Self> = None;
        let src_listing = if listing_path.is_file() {
            Some(listing_path.to_path_buf())
        } else {
            resolve_local_asset_path("assets/loot_bundle/listing_ru.json")
        };
        if let Some(p) = src_listing {
            if let Ok(raw_text) = fs::read_to_string(&p) {
                if let Ok(raw) = serde_json::from_str::<Vec<Value>>(&raw_text) {
                    cat = Some(Self::new(parse_full_listing_entries(&raw, excluded_ids)));
                }
            }
        }
        let mut cat = cat.unwrap_or_else(|| {
            if let Some(fb) = fallback_catalog {
                Self::from_item_catalog(fb)
            } else {
                Self::new(Vec::new())
            }
        });

        let extra_loot: Vec<LootItemInfo> = builtin_extra_items()
            .into_iter()
            .map(|it| {
                let is_excl = excluded_ids
                    .map(|s| s.contains(&it.item_id))
                    .unwrap_or(false);
                let is_auc = !is_excl && !is_known_non_auction(&it.item_id);
                LootItemInfo {
                    item_id: it.item_id,
                    name_ru: it.name_ru,
                    name_en: it.name_en,
                    category: it.category,
                    category_ru: it.category_ru,
                    color: it.color,
                    status: it.status,
                    data_path: String::new(),
                    icon_path: it.icon_path,
                    is_personal: false,
                    is_auctionable: is_auc,
                }
            })
            .collect();
        cat.merge_items(extra_loot);

        if let Some(w_path) = wiki_cache_path {
            let src_wiki = if w_path.is_file() {
                Some(w_path.to_path_buf())
            } else {
                resolve_local_asset_path("assets/loot_bundle/stalzone_wiki_loot.json")
            };
            if let Some(wp) = src_wiki {
                let loaded = load_wiki_items_from_file(&wp);
                if !loaded.is_empty() {
                    cat.merge_items(loaded);
                }
            }
        }

        cat.merge_items(builtin_custom_loot());
        cat
    }

    pub fn icon_paths_map(&self) -> HashMap<String, String> {
        self.items
            .iter()
            .filter(|it| !it.icon_path.is_empty())
            .map(|it| (it.item_id.clone(), it.icon_path.clone()))
            .collect()
    }

    pub fn search(&self, query: &str, limit: usize) -> Vec<LootItemInfo> {
        let q = query.trim().to_lowercase();
        if q.is_empty() {
            return self.items.iter().take(limit).cloned().collect();
        }
        let mut prefix_hits = Vec::new();
        let mut sub_hits = Vec::new();
        for it in &self.items {
            let ru_l = it.name_ru.to_lowercase();
            let en_l = it.name_en.to_lowercase();
            let id_l = it.item_id.to_lowercase();
            if ru_l.starts_with(&q) || en_l.starts_with(&q) || id_l == q {
                prefix_hits.push(it.clone());
                if prefix_hits.len() >= limit {
                    return prefix_hits;
                }
            } else if ru_l.contains(&q) || en_l.contains(&q) || id_l.contains(&q) {
                sub_hits.push(it.clone());
            }
        }
        prefix_hits.extend(sub_hits);
        prefix_hits.truncate(limit);
        prefix_hits
    }

    /// Fuzzy-match an item name (e.g. from Vision API) to the closest `LootItemInfo`.
    pub fn match_by_name(&self, query: &str) -> (Option<LootItemInfo>, f64) {
        let q_raw = query.trim();
        if q_raw.is_empty() {
            return (None, 0.0);
        }
        let q_norm = normalize_name(q_raw);
        if q_norm.is_empty() {
            return (None, 0.0);
        }

        if let Some(exact) = self.norm_ru.get(&q_norm).or_else(|| self.norm_en.get(&q_norm)) {
            return (Some(exact.clone()), 1.0);
        }

        let q_chars: Vec<char> = q_norm.chars().collect();
        let q_tokens: HashSet<String> = q_norm.split_whitespace().map(String::from).collect();
        let mut best_item: Option<&LootItemInfo> = None;
        let mut best_score = 0.0_f64;

        for entry in &self.match_cache {
            let mut score = 0.0_f64;
            for (cand, c_chars, c_tokens) in &entry.cands {
                if cand.contains(&q_norm) || q_norm.contains(cand.as_str()) {
                    let ratio = (q_chars.len().min(c_chars.len()) as f64)
                        / (q_chars.len().max(c_chars.len()).max(1) as f64);
                    score = score.max(0.72 + 0.25 * ratio);
                } else {
                    let seq = normalized_levenshtein_ratio(&q_chars, c_chars);
                    let inter = q_tokens.intersection(c_tokens).count();
                    let union = q_tokens.union(c_tokens).count().max(1);
                    let tok = inter as f64 / union as f64;
                    score = score.max(0.65 * seq + 0.35 * tok);
                }
            }
            if score > best_score {
                best_score = score;
                best_item = Some(&entry.item);
            }
        }

        match best_item {
            Some(it) if best_score >= 0.45 => (Some(it.clone()), best_score.min(0.99)),
            _ => (None, best_score),
        }
    }
}

/// Extract `(base_sell_price, weight)` from stalcraft-database or stalzone.wiki item JSON.
pub fn parse_item_json_metadata(payload: &Value) -> (Option<f64>, Option<f64>) {
    let mut base_price: Option<f64> = None;
    let mut weight: Option<f64> = None;

    let blocks = payload
        .get("infoBlocks")
        .or_else(|| payload.get("info_blocks"))
        .and_then(Value::as_array);
    let Some(blocks) = blocks else {
        return (None, None);
    };

    for block in blocks {
        let Some(elements) = block.get("elements").and_then(Value::as_array) else {
            continue;
        };
        for el in elements {
            if el.get("type").and_then(Value::as_str) != Some("numeric") {
                continue;
            }
            let name_obj = el.get("name").and_then(Value::as_object);
            let key = name_obj
                .and_then(|n| n.get("key"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let ru_name = name_obj
                .and_then(|n| n.get("lines"))
                .and_then(Value::as_object)
                .and_then(|l| l.get("ru"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_lowercase();
            let val = match el.get("value") {
                Some(Value::Number(n)) => n.as_f64(),
                Some(Value::String(s)) => s.trim().parse::<f64>().ok(),
                _ => None,
            };
            let Some(num) = val else {
                continue;
            };
            if key == "core.tooltip.info.base_price" || ru_name == "базовая цена продажи" {
                base_price = Some(num);
            } else if key == "core.tooltip.info.weight" || ru_name == "вес" {
                weight = Some(num);
            }
        }
    }

    (base_price, weight)
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct VendorCacheRecord {
    #[serde(default)]
    base_price: Option<f64>,
    #[serde(default)]
    weight: Option<f64>,
    #[serde(default)]
    ts: f64,
}

fn unix_now_sec() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Persistent disk cache for NPC vendor (Скупщик) base_price, weight, and user overrides.
pub struct VendorPriceCache {
    pub path: PathBuf,
    pub user_path: PathBuf,
    data: Mutex<HashMap<String, VendorCacheRecord>>,
    user_prices: Mutex<HashMap<String, f64>>,
}

impl VendorPriceCache {
    pub fn new(cache_path: &Path, user_prices_path: Option<&Path>) -> Self {
        let user_path = user_prices_path
            .map(Path::to_path_buf)
            .unwrap_or_else(|| cache_path.with_file_name("user_vendor_prices.json"));

        let data: HashMap<String, VendorCacheRecord> = if cache_path.is_file() {
            fs::read_to_string(cache_path)
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default()
        } else {
            HashMap::new()
        };

        let mut user_prices = HashMap::new();
        if user_path.is_file() {
            if let Ok(raw) = fs::read_to_string(&user_path) {
                if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&raw) {
                    for (k, v) in map {
                        let fv = match v {
                            Value::Number(n) => n.as_f64(),
                            Value::String(s) => s.trim().parse::<f64>().ok(),
                            _ => None,
                        };
                        if let Some(p) = fv {
                            if p > 0.0 && p.is_finite() {
                                user_prices.insert(k, p);
                            }
                        }
                    }
                }
            }
        }

        Self {
            path: cache_path.to_path_buf(),
            user_path,
            data: Mutex::new(data),
            user_prices: Mutex::new(user_prices),
        }
    }

    pub fn save(&self) -> Result<(), AppError> {
        let payload = self.data.lock().clone();
        atomic_write_json(&self.path, &payload, false)
    }

    pub fn save_user_prices(&self) -> Result<(), AppError> {
        let payload = self.user_prices.lock().clone();
        atomic_write_json(&self.user_path, &payload, false)
    }

    pub fn get_user_price(&self, item_id: &str) -> Option<f64> {
        self.user_prices.lock().get(item_id).copied()
    }

    pub fn set_user_price(&self, item_id: &str, price: Option<f64>) -> Result<(), AppError> {
        if item_id.is_empty() {
            return Ok(());
        }
        {
            let mut up = self.user_prices.lock();
            match price {
                Some(p) if p > 0.0 && p.is_finite() => {
                    up.insert(item_id.to_string(), p);
                }
                _ => {
                    up.remove(item_id);
                }
            }
        }
        self.save_user_prices()
    }

    /// Precedence: user override > disk cache (if within TTL) > `KNOWN_FENCE_PRICES`.
    pub fn get(&self, item_id: &str, max_age_sec: f64) -> Option<(Option<f64>, Option<f64>)> {
        let known = get_known_fence_price(item_id);
        let u_price = self.user_prices.lock().get(item_id).copied();
        let rec = self.data.lock().get(item_id).cloned();

        let Some(rec) = rec else {
            if let Some(up) = u_price {
                return Some((Some(up), known.map(|k| k.1)));
            }
            return known.map(|(bp, wt)| (Some(bp), Some(wt)));
        };

        if max_age_sec > 0.0 && (unix_now_sec() - rec.ts) > max_age_sec {
            if let Some(up) = u_price {
                return Some((Some(up), known.map(|k| k.1)));
            }
            return known.map(|(bp, wt)| (Some(bp), Some(wt)));
        }

        let eff_bp = u_price
            .or(rec.base_price)
            .or_else(|| known.map(|k| k.0));
        let eff_wt = rec.weight.or_else(|| known.map(|k| k.1));
        Some((eff_bp, eff_wt))
    }

    pub fn get_default(&self, item_id: &str) -> Option<(Option<f64>, Option<f64>)> {
        self.get(item_id, VENDOR_TTL_SEC)
    }

    pub fn set(&self, item_id: &str, base_price: Option<f64>, weight: Option<f64>) {
        self.data.lock().insert(
            item_id.to_string(),
            VendorCacheRecord {
                base_price,
                weight,
                ts: unix_now_sec(),
            },
        );
    }

    /// Return `{item_id: (base_price, weight)}` for requested items, fetching uncached ones concurrently.
    pub async fn fetch_missing(
        &self,
        items: &[LootItemInfo],
    ) -> HashMap<String, (Option<f64>, Option<f64>)> {
        let mut results: HashMap<String, (Option<f64>, Option<f64>)> = HashMap::new();
        let mut missing: Vec<LootItemInfo> = Vec::new();
        let mut missing_ids: HashSet<String> = HashSet::new();

        for it in items {
            if results.contains_key(&it.item_id) || missing_ids.contains(&it.item_id) {
                continue;
            }
            let cached = self.get_default(&it.item_id);
            if let Some((bp, wt)) = cached {
                let incomplete_known = bp.is_some() && wt.is_none() && !it.data_path.is_empty();
                let has_rec = self.data.lock().contains_key(&it.item_id);
                if !incomplete_known
                    && (has_rec
                        || get_known_fence_price(&it.item_id).is_some()
                        || it.data_path.is_empty())
                {
                    results.insert(it.item_id.clone(), (bp, wt));
                    continue;
                }
            }
            if !it.data_path.is_empty() {
                missing_ids.insert(it.item_id.clone());
                missing.push(it.clone());
            } else {
                results.insert(it.item_id.clone(), cached.unwrap_or((None, None)));
            }
        }

        if missing.is_empty() {
            return results;
        }

        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(8))
            .pool_max_idle_per_host(12)
            .build();
        let Ok(client) = client else {
            return results;
        };

        let sem = std::sync::Arc::new(tokio::sync::Semaphore::new(8));
        let mut handles = Vec::with_capacity(missing.len());

        for it in missing {
            let cli = client.clone();
            let permit_sem = sem.clone();
            handles.push(tokio::spawn(async move {
                let _permit = permit_sem.acquire().await.ok();
                if let Some(wiki_id) = it.data_path.strip_prefix("wiki:") {
                    let url = format!("{STALZONE_WIKI_OTHER_URL}/{wiki_id}");
                    if let Ok(resp) = cli.get(&url).send().await {
                        let status = resp.status().as_u16();
                        if status == 200 {
                            if let Ok(text) = resp.text().await {
                                let blob = decode_next_f_blob(&text);
                                let key = format!("\"id\":\"{wiki_id}\",\"data\":");
                                if let Some(pos) = blob.find(&key) {
                                    let slice = &blob[pos + key.len()..];
                                    let mut de =
                                        serde_json::Deserializer::from_str(slice).into_iter::<Value>();
                                    if let Some(Ok(obj)) = de.next() {
                                        if obj.is_object() {
                                            let (bp, wt) = parse_item_json_metadata(&obj);
                                            return (it.item_id, bp, wt, true);
                                        }
                                    }
                                }
                            }
                            return (it.item_id, None, None, true);
                        }
                        if status == 404 {
                            return (it.item_id, None, None, true);
                        }
                    }
                    return (it.item_id, None, None, false);
                }

                let rel = if it.data_path.starts_with('/') {
                    it.data_path.clone()
                } else {
                    format!("/{}", it.data_path)
                };
                let mut saw_404 = false;
                for base_url in DB_BASE_URLS {
                    let url = format!("{base_url}{rel}");
                    if let Ok(resp) = cli.get(&url).send().await {
                        let status = resp.status().as_u16();
                        if status == 200 {
                            if let Ok(payload) = resp.json::<Value>().await {
                                let (bp, wt) = parse_item_json_metadata(&payload);
                                return (it.item_id, bp, wt, true);
                            }
                        } else if status == 404 {
                            saw_404 = true;
                        }
                    }
                }
                (it.item_id, None, None, saw_404)
            }));
        }

        let mut dirty = false;
        for h in handles {
            if let Ok((item_id, bp, wt, ok)) = h.await {
                if ok {
                    self.set(&item_id, bp, wt);
                    dirty = true;
                }
                let known = get_known_fence_price(&item_id);
                let u_price = self.get_user_price(&item_id);
                let eff_bp = u_price.or(bp).or_else(|| known.map(|k| k.0));
                let eff_wt = wt.or_else(|| known.map(|k| k.1));
                results.insert(item_id, (eff_bp, eff_wt));
            }
        }
        if dirty {
            let _ = self.save();
        }
        results
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_buyout_table_counts_and_qlt_prices() {
        assert_eq!(BUYOUT_TABLE_PRICES.len(), 81);
        assert_eq!(get_buyout_table_price("40vn", 0), Some(10000.0));
        assert_eq!(get_buyout_table_price("rjvwy", 0), Some(700000.0));
        assert_eq!(get_buyout_table_price("dm6l2", 0), Some(1100.0));
        assert_eq!(get_buyout_table_price("dm6l2", 3), Some(5000.0));
        assert_eq!(get_buyout_table_price("dm6l2", 5), Some(20000.0));
        assert_eq!(get_buyout_table_price("nonexistent_id", 0), None);
    }

    #[test]
    fn test_known_fence_prices() {
        assert_eq!(get_known_fence_price("custom_bezoar"), Some((80.0, 0.019)));
        assert_eq!(get_known_fence_price("kF5w8dfj"), Some((20000.0, 0.2)));
        assert_eq!(get_known_fence_price("missing"), None);
    }

    #[test]
    fn test_parse_full_listing_keeps_personal_and_non_auction() {
        let raw = vec![
            json!({
                "data": "/items/artefact/thermal/abc1.json",
                "name": {"lines": {"ru": "Колючка", "en": "Thorn"}},
                "status": {"state": "PERSONAL_ON_GET"},
                "color": "DEFAULT",
                "icon": "/icons/artefact/abc1.png"
            }),
            json!({
                "data": "/items/misc/xyz2.json",
                "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
                "status": {"state": "NONE"},
                "color": "DEFAULT"
            }),
            json!({
                "data": "/items/medicine/med1.json",
                "name": {"lines": {"ru": "Аптечка", "en": "Medkit"}},
                "status": {"state": "NONE"}
            }),
        ];
        let excluded: HashSet<String> = ["xyz2".to_string()].into_iter().collect();
        let items = parse_full_listing_entries(&raw, Some(&excluded));
        assert_eq!(items.len(), 3);
        assert!(items[0].is_personal);
        assert!(!items[0].is_auctionable);
        assert!(!items[1].is_personal);
        assert!(!items[1].is_auctionable); // excluded
        assert_eq!(items[2].category, "supply"); // medicine alias
        assert!(items[2].is_auctionable);
    }

    #[test]
    fn test_is_open_world_loot_filters() {
        let make = |cat: &str, name: &str, status: &str| LootItemInfo {
            item_id: "t1".into(),
            name_ru: name.into(),
            name_en: name.into(),
            category: cat.into(),
            category_ru: String::new(),
            color: "DEFAULT".into(),
            status: status.into(),
            data_path: String::new(),
            icon_path: String::new(),
            is_personal: false,
            is_auctionable: false,
        };
        assert!(!is_open_world_loot(&make("weapon", "АК-74", "NONE")));
        assert!(!is_open_world_loot(&make("armor", "Заря", "NONE")));
        assert!(is_open_world_loot(&make("trash", "Хлам", "NONE")));
        assert!(is_open_world_loot(&make("artefact", "Кисель", "NONE")));
        assert!(!is_open_world_loot(&make("other", "Краска Чёрная", "NONE")));
        assert!(!is_open_world_loot(&make("other", "Диван", "NONE")));
        assert!(!is_open_world_loot(&make("other", "«Награда»", "PERSONAL_ON_USE")));
        assert!(is_open_world_loot(&make("other", "Детектор", "NONE")));
    }

    #[test]
    fn test_vendor_price_cache_precedence() {
        let dir = std::env::temp_dir().join(format!("stalzone_vendor_test_{}", std::process::id()));
        let cache_p = dir.join("vendor_cache.json");
        let user_p = dir.join("user_vendor.json");
        let cache = VendorPriceCache::new(&cache_p, Some(&user_p));

        // Fallback to KNOWN_FENCE_PRICES
        assert_eq!(cache.get_default("custom_bezoar"), Some((Some(80.0), Some(0.019))));

        // Disk cache overrides KNOWN_FENCE_PRICES
        cache.set("custom_bezoar", Some(120.0), Some(0.025));
        assert_eq!(cache.get_default("custom_bezoar"), Some((Some(120.0), Some(0.025))));

        // User override has highest precedence
        cache.set_user_price("custom_bezoar", Some(250.0)).unwrap();
        assert_eq!(cache.get_default("custom_bezoar"), Some((Some(250.0), Some(0.025))));

        // Clearing user override reverts to cache
        cache.set_user_price("custom_bezoar", None).unwrap();
        assert_eq!(cache.get_default("custom_bezoar"), Some((Some(120.0), Some(0.025))));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_loot_catalog_fuzzy_match() {
        let cat = LootCatalog::new(builtin_custom_loot());
        let (it, sc) = cat.match_by_name("безоар");
        assert!(it.is_some());
        assert!((sc - 1.0).abs() < 1e-6);

        let (it2, sc2) = cat.match_by_name("Безоарр");
        assert!(it2.is_some());
        assert!(sc2 > 0.7);
    }
}
