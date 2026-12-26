//! Hideout crafting profitability engine for STALZONE Auction Monitor (Rust/Tauri).
//!
//! Loads official EXBO-Studio hideout recipes (`hideout_recipes.json`), resolves item
//! names/icons via `ItemCatalog` + fallback raw `listing_ru.json`, fetches live auction
//! buyout lots & sales history with stack-aware order-book fill, and evaluates direct
//! and recursive (sub-craft) profitability, ROI%, profit per 1k energy, and 24h demand.

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use chrono::{DateTime, Duration as ChronoDuration, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;

use crate::analyzer::{compact_lots, compute_sales_24h, safe_f64, safe_i64, DiskCache};
use crate::api_client::StalzoneApiClient;
use crate::catalog::ItemCatalog;
use crate::models::{atomic_write_json, parse_iso_dt, resolve_local_asset_path};

pub const HIDEOUT_RECIPES_URLS: &[&str] = &[
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru/hideout_recipes.json",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/hideout_recipes.json",
];

pub fn bench_ru(bench: &str) -> &'static str {
    match bench {
        "workbench" => "Верстак",
        "laboratory_table" => "Лаборатория",
        "kitchen_table" => "Кухня",
        _ => "Станок",
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HideoutItemMeta {
    pub item_id: String,
    pub name_ru: String,
    pub name_en: String,
    pub category: String,
    pub color: String,
    pub icon_path: String,
    pub tradable: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecipeComponent {
    pub item_id: String,
    pub amount: u32,
    pub name_ru: String,
    pub icon_path: String,
    pub tradable: bool,
    pub color: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HideoutRecipe {
    pub recipe_id: String,
    pub bench: String,
    pub bench_ru: String,
    pub category_ru: String,
    pub subcategory_ru: String,
    pub result_id: String,
    pub result_amount: u32,
    pub result_name_ru: String,
    pub result_icon_path: String,
    pub result_tradable: bool,
    pub result_color: String,
    pub ingredients: Vec<RecipeComponent>,
    pub energy: f64,
    pub perks: HashMap<String, i32>,
    pub perks_text: String,
    pub features: Vec<String>,
    #[serde(skip_serializing)]
    pub search_blob: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ItemMarketSnapshot {
    pub item_id: String,
    pub min_buyout_unit: Option<f64>,
    pub median_unit: Option<f64>,
    pub active_lots: usize,
    pub active_units: u64,
    pub sales_24h: i64,
    pub sales_72h: i64,
    /// Sorted ascending by unit_price: (unit_price, lot_amount)
    pub buyout_lots: Vec<(f64, u32)>,
    pub updated_at: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct IngredientEval {
    pub item_id: String,
    pub name_ru: String,
    pub icon_path: String,
    pub tradable: bool,
    pub amount: u32,
    pub unit_price: Option<f64>,
    pub total_cost: Option<f64>,
    pub source: String,
    pub source_label: String,
    pub auction_unit: Option<f64>,
    pub craft_unit: Option<f64>,
    pub active_lots: usize,
    pub active_units: u64,
    pub sales_24h: i64,
    pub insufficient_stock: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecipeEvaluation {
    pub recipe_id: String,
    pub batch: u32,
    pub ingredients: Vec<IngredientEval>,
    pub ingredients_cost: Option<f64>,
    pub energy_cost: f64,
    pub total_cost: Option<f64>,
    pub sell_unit_gross: Option<f64>,
    pub sell_total_gross: Option<f64>,
    pub sell_total_net: Option<f64>,
    pub profit: Option<f64>,
    pub roi_pct: Option<f64>,
    pub profit_per_1k_energy: Option<f64>,
    pub result_min_lot: Option<f64>,
    pub result_median: Option<f64>,
    pub result_active_lots: usize,
    pub result_active_units: u64,
    pub result_sales_24h: i64,
    pub result_sales_72h: i64,
    pub missing_ingredients: usize,
    pub has_non_auction_ingredient: bool,
    pub used_subcraft: bool,
    pub verdict_key: String,
    pub verdict_label: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct HideoutPrefs {
    pub favorites: Vec<String>,
    pub manual_prices: HashMap<String, f64>,
    pub energy_price_per_1k: f64,
    pub sell_basis: String,
    pub buy_basis: String,
    pub use_recursive_craft: bool,
    pub only_tradable: bool,
    pub only_profitable: bool,
    pub min_sales_24h: i64,
    pub watch_interval_sec: u32,
    pub watch_favorites_only: bool,
}

impl Default for HideoutPrefs {
    fn default() -> Self {
        Self {
            favorites: Vec::new(),
            manual_prices: HashMap::new(),
            energy_price_per_1k: 0.0,
            sell_basis: "conservative".to_string(),
            buy_basis: "order_book".to_string(),
            use_recursive_craft: true,
            only_tradable: true,
            only_profitable: false,
            min_sales_24h: 0,
            watch_interval_sec: 300,
            watch_favorites_only: false,
        }
    }
}

pub fn load_hideout_prefs(path: &Path) -> HideoutPrefs {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<HideoutPrefs>(&s).ok())
        .unwrap_or_default()
}

pub fn save_hideout_prefs(path: &Path, prefs: &HideoutPrefs) {
    let _ = atomic_write_json(path, prefs, true);
}

#[derive(Debug, Clone, Default)]
pub struct HideoutCatalog {
    pub recipes: Vec<HideoutRecipe>,
    pub by_id: HashMap<String, usize>,
    pub recipes_by_result: HashMap<String, Vec<usize>>,
    pub categories_ru: Vec<String>,
    pub items_meta: HashMap<String, HideoutItemMeta>,
}

impl HideoutCatalog {
    pub fn from_recipes(
        recipes: Vec<HideoutRecipe>,
        items_meta: HashMap<String, HideoutItemMeta>,
    ) -> Self {
        let mut by_id = HashMap::with_capacity(recipes.len());
        let mut recipes_by_result: HashMap<String, Vec<usize>> = HashMap::new();
        let mut cats_set: HashSet<String> = HashSet::new();

        for (idx, r) in recipes.iter().enumerate() {
            by_id.insert(r.recipe_id.clone(), idx);
            recipes_by_result
                .entry(r.result_id.clone())
                .or_default()
                .push(idx);
            if !r.category_ru.is_empty() {
                cats_set.insert(r.category_ru.clone());
            }
        }
        let mut categories_ru: Vec<String> = cats_set.into_iter().collect();
        categories_ru.sort();

        Self {
            recipes,
            by_id,
            recipes_by_result,
            categories_ru,
            items_meta,
        }
    }

    pub fn collect_tradable_item_ids(
        &self,
        recipe_ids: &[String],
        include_subcrafts: bool,
    ) -> Vec<String> {
        let mut seen = HashSet::new();
        let mut ordered = Vec::new();
        let mut visited_results = HashSet::new();

        fn visit(
            cat: &HideoutCatalog,
            rec: &HideoutRecipe,
            include_subcrafts: bool,
            seen: &mut HashSet<String>,
            ordered: &mut Vec<String>,
            visited_results: &mut HashSet<String>,
        ) {
            if rec.result_tradable && !rec.result_id.is_empty() && seen.insert(rec.result_id.clone()) {
                ordered.push(rec.result_id.clone());
            }
            for ing in &rec.ingredients {
                if ing.tradable && !ing.item_id.is_empty() && seen.insert(ing.item_id.clone()) {
                    ordered.push(ing.item_id.clone());
                }
                if include_subcrafts && !visited_results.contains(&ing.item_id) {
                    if let Some(sub_idxs) = cat.recipes_by_result.get(&ing.item_id) {
                        visited_results.insert(ing.item_id.clone());
                        for &sidx in sub_idxs {
                            if let Some(sr) = cat.recipes.get(sidx) {
                                visit(cat, sr, true, seen, ordered, visited_results);
                            }
                        }
                    }
                }
            }
        }

        if recipe_ids.is_empty() {
            for r in &self.recipes {
                visit(self, r, include_subcrafts, &mut seen, &mut ordered, &mut visited_results);
            }
        } else {
            for rid in recipe_ids {
                if let Some(&idx) = self.by_id.get(rid) {
                    if let Some(r) = self.recipes.get(idx) {
                        visit(self, r, include_subcrafts, &mut seen, &mut ordered, &mut visited_results);
                    }
                }
            }
        }
        ordered
    }
}

fn load_raw_listing_fallback(listing_path: &Path) -> HashMap<String, Value> {
    let mut out = HashMap::new();
    let Ok(text) = std::fs::read_to_string(listing_path) else {
        return out;
    };
    let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&text) else {
        return out;
    };
    for entry in arr {
        let Some(data_path) = entry.get("data").and_then(Value::as_str) else {
            continue;
        };
        let iid = data_path
            .rsplit('/')
            .next()
            .unwrap_or("")
            .trim_end_matches(".json")
            .trim();
        if !iid.is_empty() {
            out.insert(iid.to_string(), entry);
        }
    }
    out
}

fn resolve_item_meta(
    item_id: &str,
    catalog: &ItemCatalog,
    raw_listing: &HashMap<String, Value>,
) -> HideoutItemMeta {
    if let Some(info) = catalog.get(item_id) {
        return HideoutItemMeta {
            item_id: item_id.to_string(),
            name_ru: info.name_ru.clone(),
            name_en: info.name_en.clone(),
            category: info.category.clone(),
            color: info.color.clone(),
            icon_path: info.icon_path.clone(),
            tradable: true,
        };
    }
    if let Some(raw) = raw_listing.get(item_id) {
        let lines = raw.get("name").and_then(|v| v.get("lines"));
        let name_ru = lines
            .and_then(|l| l.get("ru"))
            .and_then(Value::as_str)
            .or_else(|| lines.and_then(|l| l.get("en")).and_then(Value::as_str))
            .unwrap_or(item_id)
            .to_string();
        let name_en = lines
            .and_then(|l| l.get("en"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let color = raw
            .get("color")
            .and_then(Value::as_str)
            .unwrap_or("DEFAULT")
            .to_string();
        let icon_path = raw
            .get("icon")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        return HideoutItemMeta {
            item_id: item_id.to_string(),
            name_ru,
            name_en,
            category: "misc".to_string(),
            color,
            icon_path,
            tradable: false,
        };
    }
    HideoutItemMeta {
        item_id: item_id.to_string(),
        name_ru: item_id.to_string(),
        name_en: String::new(),
        category: "misc".to_string(),
        color: "DEFAULT".to_string(),
        icon_path: String::new(),
        tradable: false,
    }
}

pub fn parse_hideout_recipes_value(
    raw_data: &Value,
    catalog: &ItemCatalog,
    listing_path: Option<&Path>,
) -> HideoutCatalog {
    let mut perks_ru: HashMap<String, String> = HashMap::new();
    if let Some(perks) = raw_data.get("perks").and_then(Value::as_array) {
        for p in perks {
            if let Some(pid) = p.get("id").and_then(Value::as_str) {
                let lines = p.get("name").and_then(|v| v.get("lines"));
                let name = lines
                    .and_then(|l| l.get("ru"))
                    .and_then(Value::as_str)
                    .or_else(|| lines.and_then(|l| l.get("en")).and_then(Value::as_str))
                    .unwrap_or(pid);
                perks_ru.insert(pid.to_string(), name.to_string());
            }
        }
    }

    let raw_listing = listing_path
        .map(load_raw_listing_fallback)
        .unwrap_or_default();
    let mut items_meta: HashMap<String, HideoutItemMeta> = HashMap::new();
    let mut recipes: Vec<HideoutRecipe> = Vec::new();
    let mut seen_keys: HashMap<String, usize> = HashMap::new();

    let Some(raw_recipes) = raw_data.get("recipes").and_then(Value::as_array) else {
        return HideoutCatalog::default();
    };

    for raw_rec in raw_recipes {
        let Some(res_arr) = raw_rec.get("result").and_then(Value::as_array) else {
            continue;
        };
        let Some(ing_arr) = raw_rec.get("ingredients").and_then(Value::as_array) else {
            continue;
        };
        let Some(res0) = res_arr.first() else {
            continue;
        };
        let res_id = res0
            .get("item")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if res_id.is_empty() {
            continue;
        }
        let res_amt = safe_i64(res0.get("amount"), 1).max(1) as u32;

        let bench = raw_rec
            .get("bench")
            .and_then(Value::as_str)
            .unwrap_or("workbench")
            .trim()
            .to_string();
        let b_ru = bench_ru(&bench).to_string();

        let cat_ru = raw_rec
            .get("category")
            .and_then(|v| v.get("lines"))
            .and_then(|l| l.get("ru").or_else(|| l.get("en")))
            .and_then(Value::as_str)
            .unwrap_or("Прочее")
            .to_string();
        let sub_ru = raw_rec
            .get("subcategory")
            .and_then(|v| v.get("lines"))
            .and_then(|l| l.get("ru").or_else(|| l.get("en")))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();

        let res_meta = items_meta
            .entry(res_id.clone())
            .or_insert_with(|| resolve_item_meta(&res_id, catalog, &raw_listing))
            .clone();

        let mut comps = Vec::with_capacity(ing_arr.len());
        for raw_ing in ing_arr {
            let iid = raw_ing
                .get("item")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if iid.is_empty() {
                continue;
            }
            let amt = safe_i64(raw_ing.get("amount"), 1).max(1) as u32;
            let im = items_meta
                .entry(iid.clone())
                .or_insert_with(|| resolve_item_meta(&iid, catalog, &raw_listing))
                .clone();
            comps.push(RecipeComponent {
                item_id: iid,
                amount: amt,
                name_ru: im.name_ru,
                icon_path: im.icon_path,
                tradable: im.tradable,
                color: im.color,
            });
        }
        if comps.is_empty() {
            continue;
        }

        let energy = safe_f64(raw_rec.get("energy"), 0.0).max(0.0);
        let reqs = raw_rec.get("requirements");
        let mut perks = HashMap::new();
        let mut perk_parts = Vec::new();
        if let Some(p_obj) = reqs.and_then(|r| r.get("perks")).and_then(Value::as_object) {
            for (pk, pv) in p_obj {
                let lvl = safe_i64(Some(pv), 0) as i32;
                perks.insert(pk.clone(), lvl);
                let p_lbl = perks_ru.get(pk).map(String::as_str).unwrap_or(pk.as_str());
                perk_parts.push(format!("{p_lbl} ур.{lvl}"));
            }
        }
        let perks_text = if perk_parts.is_empty() {
            "Без требований".to_string()
        } else {
            perk_parts.join(", ")
        };

        let features: Vec<String> = reqs
            .and_then(|r| r.get("features"))
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(String::from)
                    .collect()
            })
            .unwrap_or_default();

        let base_key = format!("{bench}:{res_id}");
        let dup_idx = seen_keys.entry(base_key.clone()).or_insert(0);
        let recipe_id = if *dup_idx == 0 {
            base_key
        } else {
            format!("{base_key}#{}", *dup_idx + 1)
        };
        *dup_idx += 1;

        let mut search_parts = vec![
            res_meta.name_ru.to_lowercase(),
            res_meta.name_en.to_lowercase(),
            res_id.to_lowercase(),
            cat_ru.to_lowercase(),
            sub_ru.to_lowercase(),
            b_ru.to_lowercase(),
        ];
        for c in &comps {
            search_parts.push(c.name_ru.to_lowercase());
            search_parts.push(c.item_id.to_lowercase());
        }

        recipes.push(HideoutRecipe {
            recipe_id,
            bench,
            bench_ru: b_ru,
            category_ru: cat_ru,
            subcategory_ru: sub_ru,
            result_id: res_id,
            result_amount: res_amt,
            result_name_ru: res_meta.name_ru,
            result_icon_path: res_meta.icon_path,
            result_tradable: res_meta.tradable,
            result_color: res_meta.color,
            ingredients: comps,
            energy,
            perks,
            perks_text,
            features,
            search_blob: search_parts.join(" | "),
        });
    }

    HideoutCatalog::from_recipes(recipes, items_meta)
}

pub fn load_hideout_catalog_local(data_dir: &Path, catalog: &ItemCatalog) -> HideoutCatalog {
    let cache_path = data_dir.join("hideout_recipes.json");
    let listing_path = data_dir.join("listing_ru.json");
    let raw_val = std::fs::read_to_string(&cache_path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .or_else(|| {
            resolve_local_asset_path("assets/hideout_recipes.json")
                .and_then(|p| std::fs::read_to_string(p).ok())
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        });

    match raw_val {
        Some(v) => parse_hideout_recipes_value(&v, catalog, Some(&listing_path)),
        None => HideoutCatalog::default(),
    }
}

pub async fn download_hideout_recipes(
    data_dir: &Path,
    catalog: &ItemCatalog,
) -> Result<HideoutCatalog, String> {
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(20))
        .build()
        .map_err(|e| e.to_string())?;

    let mut last_err = "Failed to download hideout_recipes.json".to_string();
    for url in HIDEOUT_RECIPES_URLS {
        match client.get(*url).send().await {
            Ok(resp) if resp.status().is_success() => match resp.json::<Value>().await {
                Ok(val) if val.get("recipes").and_then(Value::as_array).is_some() => {
                    let cache_path = data_dir.join("hideout_recipes.json");
                    let _ = atomic_write_json(&cache_path, &val, false);
                    let listing_path = data_dir.join("listing_ru.json");
                    return Ok(parse_hideout_recipes_value(&val, catalog, Some(&listing_path)));
                }
                Ok(_) => last_err = "Invalid hideout_recipes.json format".to_string(),
                Err(e) => last_err = e.to_string(),
            },
            Ok(resp) => last_err = format!("HTTP {}", resp.status()),
            Err(e) => last_err = e.to_string(),
        }
    }
    Err(last_err)
}

pub fn build_item_snapshot(
    item_id: &str,
    hist: &[Value],
    lots_list: &[Value],
    now_utc: Option<DateTime<Utc>>,
) -> ItemMarketSnapshot {
    let now = now_utc.unwrap_or_else(Utc::now);
    let cutoff_72h = now - ChronoDuration::hours(72);

    let mut buyout_pairs: Vec<(f64, u32)> = Vec::new();
    let mut active_units: u64 = 0;

    for lt in lots_list {
        if let Some(end_s) = lt.get("endTime").and_then(Value::as_str) {
            if let Some(dt) = parse_iso_dt(end_s) {
                if dt <= now {
                    continue;
                }
            }
        }
        let bp = safe_f64(lt.get("buyoutPrice").or_else(|| lt.get("buyout")), 0.0);
        if bp <= 0.0 {
            continue;
        }
        let amt = safe_i64(lt.get("amount"), 1).max(1) as u32;
        buyout_pairs.push((bp / amt as f64, amt));
        active_units += amt as u64;
    }

    buyout_pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
    let min_buyout = buyout_pairs.first().map(|p| p.0);

    let (sales_24h, _, _, _) = if hist.is_empty() {
        (0, HashMap::new(), false, false)
    } else {
        compute_sales_24h(hist, Some(now), 200, false)
    };

    let mut recent_units: Vec<f64> = Vec::new();
    let mut all_units: Vec<f64> = Vec::new();
    let mut sales_72h: i64 = 0;

    for rec in hist {
        let price = safe_f64(rec.get("price"), 0.0);
        if price <= 0.0 {
            continue;
        }
        let amt = safe_i64(rec.get("amount"), 1).max(1) as f64;
        let up = price / amt;
        all_units.push(up);
        if let Some(ts) = rec.get("time").and_then(Value::as_str) {
            if let Some(dt) = parse_iso_dt(ts) {
                if dt >= cutoff_72h {
                    sales_72h += 1;
                    recent_units.push(up);
                }
            }
        }
    }

    let med_src: Vec<f64> = if recent_units.len() >= 3 {
        recent_units
    } else {
        all_units.into_iter().take(40).collect()
    };
    let median_unit = if med_src.is_empty() {
        None
    } else {
        let mut clean = if med_src.len() >= 5 {
            crate::analyzer::clean_anomalies(&med_src)
        } else {
            med_src
        };
        clean.sort_by(|a, b| a.total_cmp(b));
        let mid = clean.len() / 2;
        if clean.len() % 2 == 1 {
            Some(clean[mid])
        } else {
            Some((clean[mid - 1] + clean[mid]) * 0.5)
        }
    };

    ItemMarketSnapshot {
        item_id: item_id.to_string(),
        min_buyout_unit: min_buyout,
        median_unit,
        active_lots: buyout_pairs.len(),
        active_units,
        sales_24h,
        sales_72h,
        buyout_lots: buyout_pairs,
        updated_at: Utc::now().timestamp() as f64,
    }
}

pub fn compute_order_book_fill(buyout_lots: &[(f64, u32)], qty: u32) -> (Option<f64>, u32, bool) {
    let need = qty.max(1);
    if buyout_lots.is_empty() {
        return (None, 0, true);
    }

    let mut remaining = need;
    let mut total_spent = 0.0;
    let mut filled = 0u32;
    let mut last_unit = buyout_lots[0].0;

    for &(unit_p, amt) in buyout_lots {
        let take = remaining.min(amt);
        total_spent += unit_p * take as f64;
        filled += take;
        remaining -= take;
        last_unit = unit_p;
        if remaining == 0 {
            break;
        }
    }

    if remaining > 0 {
        total_spent += last_unit * remaining as f64;
        return (Some(total_spent / need as f64), filled, true);
    }
    (Some(total_spent / need as f64), filled, false)
}

fn pick_auction_buy_unit(
    snap: Option<&ItemMarketSnapshot>,
    qty: u32,
    buy_basis: &str,
) -> (Option<f64>, &'static str, &'static str, bool) {
    let Some(s) = snap else {
        return (None, "missing", "Нет данных", true);
    };
    if buy_basis == "median" {
        if let Some(m) = s.median_unit.filter(|&v| v > 0.0) {
            return (Some(m), "median", "Медиана", false);
        }
        if let Some(mn) = s.min_buyout_unit.filter(|&v| v > 0.0) {
            return (Some(mn), "auction", "Мин. лот", s.active_units < qty as u64);
        }
        return (None, "missing", "Нет цены", true);
    }
    if buy_basis == "min_lot" {
        if let Some(mn) = s.min_buyout_unit.filter(|&v| v > 0.0) {
            return (Some(mn), "auction", "Аукцион", s.active_units < qty as u64);
        }
        if let Some(m) = s.median_unit.filter(|&v| v > 0.0) {
            return (Some(m), "median", "Медиана", true);
        }
        return (None, "missing", "Нет цены", true);
    }
    // Default: order_book
    let (fill_u, _filled, insuff) = compute_order_book_fill(&s.buyout_lots, qty);
    if let Some(u) = fill_u.filter(|&v| v > 0.0) {
        let lbl = if insuff { "Аукцион (мало)" } else { "Аукцион" };
        return (Some(u), "auction", lbl, insuff);
    }
    if let Some(m) = s.median_unit.filter(|&v| v > 0.0) {
        return (Some(m), "median", "Медиана", true);
    }
    (None, "missing", "Нет цены", true)
}

fn pick_sell_unit(snap: Option<&ItemMarketSnapshot>, sell_basis: &str) -> Option<f64> {
    let s = snap?;
    let min_p = s.min_buyout_unit.filter(|&v| v > 0.0);
    let med_p = s.median_unit.filter(|&v| v > 0.0);
    match sell_basis {
        "min_lot" => min_p.or(med_p),
        "median" => med_p.or(min_p),
        _ => match (min_p, med_p) {
            (Some(a), Some(b)) => Some(a.min(b)),
            (Some(a), None) => Some(a),
            (None, Some(b)) => Some(b),
            (None, None) => None,
        },
    }
}

pub struct EvalParams<'a> {
    pub commission_pct: f64,
    pub energy_price_per_1k: f64,
    pub sell_basis: &'a str,
    pub buy_basis: &'a str,
    pub use_recursive_craft: bool,
    pub manual_prices: &'a HashMap<String, f64>,
    pub batch: u32,
}

pub fn evaluate_all_recipes(
    hideout_catalog: &HideoutCatalog,
    snapshots: &HashMap<String, ItemMarketSnapshot>,
    params: &EvalParams<'_>,
) -> HashMap<String, RecipeEvaluation> {
    let batch_n = params.batch.max(1);
    let comm_mult = (1.0 - params.commission_pct / 100.0).max(0.0);
    let e_rate = params.energy_price_per_1k.max(0.0) / 1000.0;

    // Iterative fixed-point relaxation over all recipes (exact and order-independent even with cycles).
    // Maps item_id -> (best_craft_unit_cost, craft_unit_energy).
    let mut best_craft: HashMap<String, (f64, f64)> = HashMap::new();
    if params.use_recursive_craft {
        for _pass in 0..12 {
            let mut changed = false;
            for sr in &hideout_catalog.recipes {
                if sr.result_amount == 0 {
                    continue;
                }
                let mut sub_cost = sr.energy * e_rate;
                let mut sub_energy = sr.energy;
                let mut ok = true;
                for ing in &sr.ingredients {
                    let chosen: Option<(f64, f64)> = if let Some(&mp) = params.manual_prices.get(&ing.item_id) {
                        Some((mp, 0.0))
                    } else {
                        let auc_u = if ing.tradable {
                            pick_auction_buy_unit(
                                snapshots.get(&ing.item_id),
                                ing.amount.saturating_mul(batch_n),
                                params.buy_basis,
                            )
                            .0
                        } else {
                            None
                        };
                        let craft_pair = best_craft.get(&ing.item_id).copied();
                        match (auc_u, craft_pair) {
                            (Some(a), Some((c, ce))) => {
                                if c < a * 0.995 {
                                    Some((c, ce))
                                } else {
                                    Some((a, 0.0))
                                }
                            }
                            (Some(a), None) => Some((a, 0.0)),
                            (None, Some(cp)) => Some(cp),
                            (None, None) => None,
                        }
                    };
                    match chosen {
                        Some((u, ue)) => {
                            let amt_f = ing.amount as f64;
                            sub_cost += u * amt_f;
                            sub_energy += ue * amt_f;
                        }
                        None => {
                            ok = false;
                            break;
                        }
                    }
                }
                if ok {
                    let out_f = sr.result_amount as f64;
                    let uc = sub_cost / out_f;
                    let ue = sub_energy / out_f;
                    let improved = match best_craft.get(&sr.result_id) {
                        Some(&(prev_c, _)) => uc + 1e-6 < prev_c,
                        None => true,
                    };
                    if improved {
                        best_craft.insert(sr.result_id.clone(), (uc, ue));
                        changed = true;
                    }
                }
            }
            if !changed {
                break;
            }
        }
    }

    let mut out = HashMap::with_capacity(hideout_catalog.recipes.len());

    for rec in &hideout_catalog.recipes {
        let mut ing_evals = Vec::with_capacity(rec.ingredients.len());
        let mut ing_cost_sum = 0.0;
        let mut subcraft_energy_sum = 0.0;
        let mut missing_ing = 0usize;
        let mut has_non_auc = false;
        let mut used_subcraft = false;

        for comp in &rec.ingredients {
            let req_qty = comp.amount.saturating_mul(batch_n);
            let snap = snapshots.get(&comp.item_id);
            let active_lots = snap.map(|s| s.active_lots).unwrap_or(0);
            let active_units = snap.map(|s| s.active_units).unwrap_or(0);
            let sales_24h = snap.map(|s| s.sales_24h).unwrap_or(0);

            if let Some(&mp) = params.manual_prices.get(&comp.item_id) {
                let tot = mp * req_qty as f64;
                ing_cost_sum += tot;
                ing_evals.push(IngredientEval {
                    item_id: comp.item_id.clone(),
                    name_ru: comp.name_ru.clone(),
                    icon_path: comp.icon_path.clone(),
                    tradable: comp.tradable,
                    amount: req_qty,
                    unit_price: Some(mp),
                    total_cost: Some(tot),
                    source: "manual".to_string(),
                    source_label: "Своя цена".to_string(),
                    auction_unit: None,
                    craft_unit: None,
                    active_lots,
                    active_units,
                    sales_24h,
                    insufficient_stock: false,
                });
                continue;
            }

            if !comp.tradable {
                has_non_auc = true;
                let craft_pair = if params.use_recursive_craft {
                    best_craft.get(&comp.item_id).copied()
                } else {
                    None
                };
                if let Some((cu, cue)) = craft_pair {
                    used_subcraft = true;
                    let tot = cu * req_qty as f64;
                    ing_cost_sum += tot;
                    subcraft_energy_sum += cue * req_qty as f64;
                    ing_evals.push(IngredientEval {
                        item_id: comp.item_id.clone(),
                        name_ru: comp.name_ru.clone(),
                        icon_path: comp.icon_path.clone(),
                        tradable: false,
                        amount: req_qty,
                        unit_price: Some(cu),
                        total_cost: Some(tot),
                        source: "craft".to_string(),
                        source_label: "Крафт заготовки".to_string(),
                        auction_unit: None,
                        craft_unit: Some(cu),
                        active_lots: 0,
                        active_units: 0,
                        sales_24h: 0,
                        insufficient_stock: false,
                    });
                } else {
                    missing_ing += 1;
                    ing_evals.push(IngredientEval {
                        item_id: comp.item_id.clone(),
                        name_ru: comp.name_ru.clone(),
                        icon_path: comp.icon_path.clone(),
                        tradable: false,
                        amount: req_qty,
                        unit_price: None,
                        total_cost: None,
                        source: "non_auction".to_string(),
                        source_label: "Не на ауке".to_string(),
                        auction_unit: None,
                        craft_unit: None,
                        active_lots: 0,
                        active_units: 0,
                        sales_24h: 0,
                        insufficient_stock: false,
                    });
                }
                continue;
            }

            let (auc_u, auc_src, auc_lbl, insuff) =
                pick_auction_buy_unit(snap, req_qty, params.buy_basis);
            let craft_pair = if params.use_recursive_craft {
                best_craft.get(&comp.item_id).copied()
            } else {
                None
            };
            let craft_u = craft_pair.map(|(c, _)| c);

            let prefer_craft = match (craft_u, auc_u) {
                (Some(cu), Some(au)) => cu < au * 0.995,
                (Some(_), None) => true,
                _ => false,
            };

            if prefer_craft {
                let (cu, cue) = craft_pair.unwrap();
                used_subcraft = true;
                let tot = cu * req_qty as f64;
                ing_cost_sum += tot;
                subcraft_energy_sum += cue * req_qty as f64;
                ing_evals.push(IngredientEval {
                    item_id: comp.item_id.clone(),
                    name_ru: comp.name_ru.clone(),
                    icon_path: comp.icon_path.clone(),
                    tradable: true,
                    amount: req_qty,
                    unit_price: Some(cu),
                    total_cost: Some(tot),
                    source: "craft".to_string(),
                    source_label: "Скрафтить дешевле".to_string(),
                    auction_unit: auc_u,
                    craft_unit: Some(cu),
                    active_lots,
                    active_units,
                    sales_24h,
                    insufficient_stock: false,
                });
            } else if let Some(au) = auc_u {
                let tot = au * req_qty as f64;
                ing_cost_sum += tot;
                ing_evals.push(IngredientEval {
                    item_id: comp.item_id.clone(),
                    name_ru: comp.name_ru.clone(),
                    icon_path: comp.icon_path.clone(),
                    tradable: true,
                    amount: req_qty,
                    unit_price: Some(au),
                    total_cost: Some(tot),
                    source: auc_src.to_string(),
                    source_label: auc_lbl.to_string(),
                    auction_unit: Some(au),
                    craft_unit: craft_u,
                    active_lots,
                    active_units,
                    sales_24h,
                    insufficient_stock: insuff,
                });
            } else {
                missing_ing += 1;
                ing_evals.push(IngredientEval {
                    item_id: comp.item_id.clone(),
                    name_ru: comp.name_ru.clone(),
                    icon_path: comp.icon_path.clone(),
                    tradable: true,
                    amount: req_qty,
                    unit_price: None,
                    total_cost: None,
                    source: "missing".to_string(),
                    source_label: "Нет данных".to_string(),
                    auction_unit: None,
                    craft_unit: None,
                    active_lots,
                    active_units,
                    sales_24h,
                    insufficient_stock: true,
                });
            }
        }

        let energy_cost = rec.energy * batch_n as f64 * e_rate;
        let ingredients_cost = if missing_ing == 0 {
            Some(ing_cost_sum)
        } else {
            None
        };
        let total_cost = ingredients_cost.map(|c| c + energy_cost);

        let res_snap = snapshots.get(&rec.result_id);
        let result_min_lot = res_snap.and_then(|s| s.min_buyout_unit);
        let result_median = res_snap.and_then(|s| s.median_unit);
        let result_active_lots = res_snap.map(|s| s.active_lots).unwrap_or(0);
        let result_active_units = res_snap.map(|s| s.active_units).unwrap_or(0);
        let result_sales_24h = res_snap.map(|s| s.sales_24h).unwrap_or(0);
        let result_sales_72h = res_snap.map(|s| s.sales_72h).unwrap_or(0);

        let sell_unit_gross = if rec.result_tradable {
            pick_sell_unit(res_snap, params.sell_basis)
        } else {
            None
        };
        let out_qty = rec.result_amount.saturating_mul(batch_n) as f64;
        let sell_total_gross = sell_unit_gross.map(|u| u * out_qty);
        let sell_total_net = sell_total_gross.map(|g| g * comm_mult);

        let mut profit = None;
        let mut roi_pct = None;
        let mut profit_per_1k_energy = None;

        if let (Some(net), Some(cost)) = (sell_total_net, total_cost) {
            let p = net - cost;
            profit = Some(p);
            if cost > 0.0 {
                roi_pct = Some((p / cost) * 100.0);
            }
            let tot_e = rec.energy * batch_n as f64 + subcraft_energy_sum;
            if tot_e > 0.0 {
                profit_per_1k_energy = Some(p / (tot_e / 1000.0));
            }
        }

        let (verdict_key, verdict_label) = if !rec.result_tradable {
            ("personal", "🔒 Персональный")
        } else if profit.is_none() {
            ("no_data", "⏳ Нет цен")
        } else if profit.unwrap() <= 0.0 {
            ("loss", "❌ В минус")
        } else if result_sales_24h == 0 && result_sales_72h < 2 {
            ("low_demand", "⚠ Слабый спрос")
        } else if roi_pct.unwrap_or(0.0) >= 15.0 && result_sales_24h >= 3 {
            ("top", "🔥 Топ крафт")
        } else {
            ("profitable", "✅ Выгодно")
        };

        out.insert(
            rec.recipe_id.clone(),
            RecipeEvaluation {
                recipe_id: rec.recipe_id.clone(),
                batch: batch_n,
                ingredients: ing_evals,
                ingredients_cost,
                energy_cost,
                total_cost,
                sell_unit_gross,
                sell_total_gross,
                sell_total_net,
                profit,
                roi_pct,
                profit_per_1k_energy,
                result_min_lot,
                result_median,
                result_active_lots,
                result_active_units,
                result_sales_24h,
                result_sales_72h,
                missing_ingredients: missing_ing,
                has_non_auction_ingredient: has_non_auc,
                used_subcraft,
                verdict_key: verdict_key.to_string(),
                verdict_label: verdict_label.to_string(),
            },
        );
    }

    out
}

pub async fn fetch_hideout_market_data<F>(
    item_ids: Vec<String>,
    api: Arc<StalzoneApiClient>,
    cache: Arc<DiskCache>,
    mode: &str,
    region: &str,
    force_refresh: bool,
    cancel: Option<CancellationToken>,
    progress_cb: F,
) -> HashMap<String, ItemMarketSnapshot>
where
    F: Fn(usize, usize) + Send + Sync + 'static,
{
    let total = item_ids.len().max(1);
    let done = Arc::new(AtomicUsize::new(0));
    let cb = Arc::new(progress_cb);
    let sem = Arc::new(Semaphore::new(6));
    let mut handles = Vec::with_capacity(item_ids.len());

    for iid in item_ids {
        let api = api.clone();
        let cache = cache.clone();
        let sem = sem.clone();
        let mode_s = mode.to_string();
        let reg_s = region.to_string();
        let tok = cancel.clone();
        let done_c = done.clone();
        let cb_c = cb.clone();

        handles.push(tokio::spawn(async move {
            let _permit = sem.acquire().await.ok();
            if tok.as_ref().map(|t| t.is_cancelled()).unwrap_or(false) {
                return None;
            }

            let hist = if !force_refresh {
                cache.get_history(&iid, &mode_s, &reg_s)
            } else {
                None
            };
            let hist = match hist {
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
                    Err(_) => cache
                        .get_history_any_age(&iid, &mode_s, &reg_s)
                        .unwrap_or_default(),
                },
            };

            let mut all_lots = Vec::new();
            for page in 0..3usize {
                if tok.as_ref().map(|t| t.is_cancelled()).unwrap_or(false) {
                    break;
                }
                match api.get_lots(&reg_s, &iid, 200, page * 200, tok.as_ref()).await {
                    Ok(resp) => {
                        let raw_lots = resp
                            .get("lots")
                            .and_then(Value::as_array)
                            .cloned()
                            .unwrap_or_default();
                        let tot = safe_i64(resp.get("total"), raw_lots.len() as i64) as usize;
                        let cnt = raw_lots.len();
                        all_lots.extend(raw_lots);
                        if cnt < 200 || all_lots.len() >= tot {
                            break;
                        }
                    }
                    Err(_) => break,
                }
            }
            let compacted = compact_lots(&all_lots);
            let snap = build_item_snapshot(&iid, &hist, &compacted, None);
            let d = done_c.fetch_add(1, Ordering::Relaxed) + 1;
            cb_c(d, total);
            Some((iid, snap))
        }));
    }

    let mut out = HashMap::new();
    for h in handles {
        if let Ok(Some((iid, snap))) = h.await {
            out.insert(iid, snap);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::ItemInfo;
    use serde_json::json;

    fn sample_catalog() -> ItemCatalog {
        let items = vec![
            ItemInfo {
                item_id: "ing_a".into(),
                name_ru: "Порох".into(),
                name_en: "Gunpowder".into(),
                category: "misc".into(),
                category_ru: "Ресурсы".into(),
                color: "DEFAULT".into(),
                status: "NONE".into(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: vec![],
            },
            ItemInfo {
                item_id: "ing_b".into(),
                name_ru: "Гильза".into(),
                name_en: "Casing".into(),
                category: "misc".into(),
                category_ru: "Ресурсы".into(),
                color: "DEFAULT".into(),
                status: "NONE".into(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: vec![],
            },
            ItemInfo {
                item_id: "mid_x".into(),
                name_ru: "Заготовка".into(),
                name_en: "Blank".into(),
                category: "misc".into(),
                category_ru: "Ресурсы".into(),
                color: "DEFAULT".into(),
                status: "NONE".into(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: vec![],
            },
            ItemInfo {
                item_id: "res_1".into(),
                name_ru: "Сумка патронов".into(),
                name_en: "Ammo Bag".into(),
                category: "bullet".into(),
                category_ru: "Патроны".into(),
                color: "DEFAULT".into(),
                status: "NONE".into(),
                icon_path: String::new(),
                subcategory: String::new(),
                subcategory_ru: String::new(),
                search_aliases: vec![],
            },
        ];
        ItemCatalog::new(items, None)
    }

    #[test]
    fn test_order_book_fill() {
        let lots = vec![(100.0, 10), (150.0, 10), (200.0, 20)];
        let (avg, filled, insuff) = compute_order_book_fill(&lots, 15);
        assert!(!insuff);
        assert_eq!(filled, 15);
        assert!((avg.unwrap() - (1750.0 / 15.0)).abs() < 1e-6);

        let (avg2, filled2, insuff2) = compute_order_book_fill(&lots, 50);
        assert!(insuff2);
        assert_eq!(filled2, 40);
        assert!((avg2.unwrap() - 170.0).abs() < 1e-6);
    }

    #[test]
    fn test_recursive_craft_profit() {
        let cat = sample_catalog();
        let raw = json!({
            "perks": [{"id": "ammunition", "name": {"lines": {"ru": "Боеприпасы"}}}],
            "recipes": [
                {
                    "bench": "workbench",
                    "category": {"lines": {"ru": "Материалы"}},
                    "result": [{"item": "mid_x", "amount": 2}],
                    "ingredients": [{"item": "ing_a", "amount": 10}],
                    "energy": 500.0,
                    "requirements": {"perks": {"ammunition": 1}}
                },
                {
                    "bench": "workbench",
                    "category": {"lines": {"ru": "Боеприпасы"}},
                    "result": [{"item": "res_1", "amount": 1}],
                    "ingredients": [{"item": "mid_x", "amount": 2}, {"item": "ing_b", "amount": 5}],
                    "energy": 1000.0,
                    "requirements": {"perks": {"ammunition": 3}}
                }
            ]
        });
        let hc = parse_hideout_recipes_value(&raw, &cat, None);
        let mut snaps = HashMap::new();
        snaps.insert(
            "ing_a".to_string(),
            ItemMarketSnapshot {
                item_id: "ing_a".into(),
                min_buyout_unit: Some(100.0),
                median_unit: Some(100.0),
                active_lots: 5,
                active_units: 100,
                sales_24h: 10,
                sales_72h: 20,
                buyout_lots: vec![(100.0, 100)],
                updated_at: 0.0,
            },
        );
        snaps.insert(
            "ing_b".to_string(),
            ItemMarketSnapshot {
                item_id: "ing_b".into(),
                min_buyout_unit: Some(200.0),
                median_unit: Some(200.0),
                active_lots: 5,
                active_units: 100,
                sales_24h: 10,
                sales_72h: 20,
                buyout_lots: vec![(200.0, 100)],
                updated_at: 0.0,
            },
        );
        snaps.insert(
            "mid_x".to_string(),
            ItemMarketSnapshot {
                item_id: "mid_x".into(),
                min_buyout_unit: Some(900.0),
                median_unit: Some(900.0),
                active_lots: 5,
                active_units: 50,
                sales_24h: 5,
                sales_72h: 10,
                buyout_lots: vec![(900.0, 50)],
                updated_at: 0.0,
            },
        );
        snaps.insert(
            "res_1".to_string(),
            ItemMarketSnapshot {
                item_id: "res_1".into(),
                min_buyout_unit: Some(4000.0),
                median_unit: Some(4200.0),
                active_lots: 4,
                active_units: 4,
                sales_24h: 8,
                sales_72h: 20,
                buyout_lots: vec![(4000.0, 4)],
                updated_at: 0.0,
            },
        );
        let manual = HashMap::new();
        let evals = evaluate_all_recipes(
            &hc,
            &snaps,
            &EvalParams {
                commission_pct: 5.0,
                energy_price_per_1k: 0.0,
                sell_basis: "conservative",
                buy_basis: "order_book",
                use_recursive_craft: true,
                manual_prices: &manual,
                batch: 1,
            },
        );
        let ev = evals.get("workbench:res_1").unwrap();
        assert!(ev.used_subcraft);
        assert!((ev.total_cost.unwrap() - 2000.0).abs() < 1e-6);
        assert!((ev.profit.unwrap() - 1800.0).abs() < 1e-6);
        assert_eq!(ev.verdict_key, "top");
    }
}
