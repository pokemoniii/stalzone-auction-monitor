#![recursion_limit = "256"]

pub mod analyzer;
pub mod api_client;
pub mod build_catalog;
pub mod build_engine;
pub mod buyout_engine;
pub mod catalog;
pub mod commands;
pub mod config;
pub mod hideout_engine;
pub mod icon_loader;
pub mod loot_catalog;
pub mod loot_recognizer;
pub mod loot_valuator;
pub mod models;
pub mod monitor;
pub mod non_auction_seed;
pub mod player_engine;
pub mod updater;

use std::path::PathBuf;
use std::sync::Arc;

use parking_lot::RwLock;
use tauri::{Emitter, Manager};

use crate::analyzer::DiskCache;
use crate::api_client::StalzoneApiClient;
use crate::build_catalog::BuildCatalog;
use crate::build_engine::{load_builds, BuildConfig};
use crate::buyout_engine::{load_buyout_lists, BuyoutList};
use crate::catalog::ItemCatalog;
use crate::config::MonitorConfig;
use crate::hideout_engine::{
    load_hideout_catalog_local, load_hideout_prefs, HideoutCatalog, HideoutPrefs,
    ItemMarketSnapshot,
};
use crate::icon_loader::IconLoader;
use crate::loot_catalog::{LootCatalog, VendorPriceCache};
use crate::loot_recognizer::LootIconIndex;
use crate::models::{resolve_base_dir, resolve_local_asset_path};
use crate::monitor::{AuctionMonitor, MonitorEvent};
use crate::updater::cleanup_stale_update_files;

pub struct AppState {
    pub base_dir: PathBuf,
    pub data_dir: PathBuf,
    pub config_path: PathBuf,
    pub config: Arc<RwLock<MonitorConfig>>,
    pub api: Arc<StalzoneApiClient>,
    pub catalog: Arc<ItemCatalog>,
    pub cache: Arc<DiskCache>,
    pub monitor: Arc<AuctionMonitor>,
    pub icon_loader: Arc<IconLoader>,
    pub buyout_store: Arc<RwLock<Vec<BuyoutList>>>,
    pub build_catalog: Arc<BuildCatalog>,
    pub builds_store: Arc<RwLock<Vec<BuildConfig>>>,
    pub loot_catalog: Arc<RwLock<Arc<LootCatalog>>>,
    pub vendor_cache: Arc<VendorPriceCache>,
    pub loot_index: Arc<RwLock<Option<Arc<LootIconIndex>>>>,
    pub hideout_catalog: Arc<RwLock<HideoutCatalog>>,
    pub hideout_prefs: Arc<RwLock<HideoutPrefs>>,
    pub hideout_snapshots: Arc<RwLock<std::collections::HashMap<String, ItemMarketSnapshot>>>,
    pub hideout_last_scan: Arc<RwLock<f64>>,
    pub hideout_cancel: Arc<RwLock<Option<(u64, tokio_util::sync::CancellationToken)>>>,
    pub hideout_scan_gen: std::sync::atomic::AtomicU64,
}

fn init_app_state() -> AppState {
    let base_dir = resolve_base_dir();
    let data_dir = base_dir.join("data");
    let _ = std::fs::create_dir_all(&data_dir);
    let config_path = data_dir.join("config.json");

    let cfg = MonitorConfig::load(&config_path, None);
    let cache = Arc::new(DiskCache::new(
        data_dir.join("history_cache.json"),
        data_dir.join("dead_cache.json"),
        data_dir.join("non_auction.json"),
        14400.0,
        7200.0,
    ));

    let excluded = cache.get_non_auction_ids(&cfg.region);
    // Load local catalog immediately so startup never blocks on GitHub network timeouts.
    let catalog = Arc::new(
        ItemCatalog::load_local_only(&data_dir.join("listing_ru.json"), Some(excluded.clone()))
            .unwrap_or_else(|_| ItemCatalog::new(crate::catalog::builtin_extra_items(), None)),
    );

    let api = Arc::new(StalzoneApiClient::new(
        &cfg.mode,
        &cfg.client_id,
        &cfg.client_secret,
        &cfg.bearer_token,
        &cfg.speed,
    ));

    let icon_loader = Arc::new(IconLoader::new(catalog.clone(), data_dir.join("icons")));

    let monitor = Arc::new(AuctionMonitor::new(
        catalog.clone(),
        api.clone(),
        cache.clone(),
        cfg.clone(),
    ));

    let buyout_lists = load_buyout_lists(&data_dir.join("buyout_lists.json"));

    let build_catalog = Arc::new(BuildCatalog::new(
        data_dir.join("listing_ru.json"),
        data_dir.join("build_items_cache.json"),
    ));
    build_catalog.load_from_disk();

    let builds = load_builds(&data_dir.join("builds.json"));

    let loot_cat = Arc::new(LootCatalog::load(
        &data_dir.join("listing_ru.json"),
        Some(&excluded),
        Some(&catalog),
        Some(&data_dir.join("stalzone_wiki_loot.json")),
    ));
    icon_loader.register_icon_paths(loot_cat.icon_paths_map());

    let vendor_cache = Arc::new(VendorPriceCache::new(
        &data_dir.join("vendor_prices_cache.json"),
        None,
    ));

    let hideout_cat = load_hideout_catalog_local(&data_dir, &catalog);
    let hideout_prefs = load_hideout_prefs(&data_dir.join("hideout_prefs.json"));

    AppState {
        base_dir,
        data_dir,
        config_path,
        config: Arc::new(RwLock::new(cfg)),
        api,
        catalog,
        cache,
        monitor,
        icon_loader,
        buyout_store: Arc::new(RwLock::new(buyout_lists)),
        build_catalog,
        builds_store: Arc::new(RwLock::new(builds)),
        loot_catalog: Arc::new(RwLock::new(loot_cat)),
        vendor_cache,
        loot_index: Arc::new(RwLock::new(None)),
        hideout_catalog: Arc::new(RwLock::new(hideout_cat)),
        hideout_prefs: Arc::new(RwLock::new(hideout_prefs)),
        hideout_snapshots: Arc::new(RwLock::new(std::collections::HashMap::new())),
        hideout_last_scan: Arc::new(RwLock::new(0.0)),
        hideout_cancel: Arc::new(RwLock::new(None)),
        hideout_scan_gen: std::sync::atomic::AtomicU64::new(0),
    }
}

fn install_panic_hook(log_path: PathBuf) {
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Some(parent) = log_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let ts = chrono::Utc::now().to_rfc3339();
        let thread_name = std::thread::current()
            .name()
            .unwrap_or("unnamed")
            .to_string();
        let bt = std::backtrace::Backtrace::force_capture();
        let entry = format!(
            "\n=== PANIC [{ts}] thread={thread_name} ===\n{info}\n{bt}\n"
        );
        if let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
        {
            use std::io::Write;
            let _ = f.write_all(entry.as_bytes());
        }
        default_hook(info);
    }));
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let _ = cleanup_stale_update_files(None);
    let state = init_app_state();
    install_panic_hook(state.data_dir.join("rust_crash.log"));
    let icon_loader_for_proto = state.icon_loader.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(state)
        .register_asynchronous_uri_scheme_protocol("stalzone-icon", move |_ctx, request, responder| {
            let path = request.uri().path().trim_start_matches('/').to_string();
            let raw_id = path.strip_suffix(".png").unwrap_or(&path);
            let item_id = urlencoding::decode(raw_id)
                .map(|c| c.into_owned())
                .unwrap_or_else(|_| raw_id.to_string());
            let loader = icon_loader_for_proto.clone();

            tauri::async_runtime::spawn(async move {
                match loader.resolve_icon_bytes(&item_id).await {
                    Some(bytes) => {
                        let resp = tauri::http::Response::builder()
                            .status(200)
                            .header("Content-Type", "image/png")
                            .header("Cache-Control", "public, max-age=86400")
                            .body(bytes)
                            .unwrap_or_else(|_| {
                                tauri::http::Response::builder()
                                    .status(500)
                                    .body(Vec::new())
                                    .unwrap()
                            });
                        responder.respond(resp);
                    }
                    None => {
                        let resp = tauri::http::Response::builder()
                            .status(404)
                            .header("Content-Type", "text/plain")
                            .body(Vec::new())
                            .unwrap();
                        responder.respond(resp);
                    }
                }
            });
        })
        .setup(|app| {
            let app_handle = app.handle().clone();
            let state = app.state::<AppState>();
            let monitor = state.monitor.clone();
            let config_arc = state.config.clone();

            // Background lazy load of LootIconIndex (6.1 MB NPZ + Sobel) so window shows immediately.
            {
                let data_dir = state.data_dir.clone();
                let loot_idx_lock = state.loot_index.clone();
                tauri::async_runtime::spawn(async move {
                    let loaded = tokio::task::spawn_blocking(move || {
                        let npz_path = data_dir
                            .join("loot_icon_index.npz")
                            .exists()
                            .then(|| data_dir.join("loot_icon_index.npz"))
                            .or_else(|| {
                                resolve_local_asset_path("assets/loot_bundle/loot_icon_index.npz")
                            });
                        npz_path.and_then(|p| {
                            LootIconIndex::load_npz(&p, None, None).ok().map(Arc::new)
                        })
                    })
                    .await
                    .ok()
                    .flatten();
                    if let Some(idx) = loaded {
                        let mut guard = loot_idx_lock.write();
                        if guard.is_none() {
                            *guard = Some(idx);
                        }
                    }
                });
            }

            // Background refresh of listing_ru.json if >24h old (never blocks startup).
            {
                let listing_path = state.data_dir.join("listing_ru.json");
                let wiki_path = state.data_dir.join("stalzone_wiki_loot.json");
                let catalog_arc = state.catalog.clone();
                let loot_cat_arc = state.loot_catalog.clone();
                let icon_loader_arc = state.icon_loader.clone();
                let cache_arc = state.cache.clone();
                let api_arc = state.api.clone();
                let cfg_arc = state.config.clone();
                let handle_bg = app.handle().clone();
                tauri::async_runtime::spawn(async move {
                    if !ItemCatalog::is_cache_fresh(&listing_path, 86400) {
                        let region = cfg_arc.read().region.clone();
                        let excluded = cache_arc.get_non_auction_ids(&region);
                        if let Ok(fresh_cat) = ItemCatalog::load_async(
                            &listing_path,
                            true,
                            86400,
                            Some(excluded.clone()),
                            api_arc.http_client(),
                        )
                        .await
                        {
                            catalog_arc.replace_from(fresh_cat);
                            let lp = listing_path.clone();
                            let wp = wiki_path.clone();
                            let cat_ref = catalog_arc.clone();
                            if let Ok(fresh_loot) = tokio::task::spawn_blocking(move || {
                                Arc::new(LootCatalog::load(&lp, Some(&excluded), Some(&cat_ref), Some(&wp)))
                            })
                            .await
                            {
                                icon_loader_arc.register_icon_paths(fresh_loot.icon_paths_map());
                                *loot_cat_arc.write() = fresh_loot;
                            }
                            let _ = handle_bg.emit("monitor:catalog_updated", serde_json::json!({}));
                        }
                    }
                });
            }

            monitor.set_event_callback(Arc::new(move |ev: MonitorEvent| {
                let comm = config_arc.read().commission_pct;
                match ev {
                    MonitorEvent::Deals { deals, new_count } => {
                        let fe_deals: Vec<_> = deals
                            .iter()
                            .map(|d| commands::deal_to_fe_value(d, comm))
                            .collect();
                        let _ = app_handle.emit(
                            "monitor:deals",
                            serde_json::json!({ "deals": fe_deals, "new_count": new_count }),
                        );
                    }
                    MonitorEvent::Progress {
                        scanned,
                        total,
                        metrics,
                        rps,
                        cooldown,
                    } => {
                        let _ = app_handle.emit(
                            "monitor:progress",
                            serde_json::json!({
                                "scanned": scanned,
                                "total": total,
                                "metrics": commands::scan_metrics_to_fe(&metrics, scanned, total),
                                "rps": rps,
                                "cooldown": cooldown,
                            }),
                        );
                    }
                    MonitorEvent::Status { message } => {
                        let _ = app_handle.emit(
                            "monitor:status",
                            serde_json::json!({ "message": message }),
                        );
                    }
                    MonitorEvent::Error { message } => {
                        let _ = app_handle.emit(
                            "monitor:error",
                            serde_json::json!({ "message": message }),
                        );
                    }
                    MonitorEvent::CatalogUpdated {} => {
                        let _ = app_handle.emit("monitor:catalog_updated", serde_json::json!({}));
                    }
                    MonitorEvent::Stopped {} => {
                        let _ = app_handle.emit("monitor:stopped", serde_json::json!({}));
                    }
                }
            }));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_initial_state,
            commands::save_config,
            commands::test_api_connection,
            commands::refresh_catalog,
            commands::search_catalog,
            commands::get_category_tree,
            commands::start_monitor,
            commands::stop_monitor,
            commands::clear_dead_cache,
            commands::clear_monitor_deals,
            commands::get_monitor_snapshot,
            commands::get_deal_order_book,
            commands::fetch_market_item,
            commands::get_buyout_lists,
            commands::save_buyout_lists,
            commands::parse_buyout_bulk_text,
            commands::recalc_buyout_list,
            commands::fetch_buyout_prices,
            commands::get_builds_state,
            commands::sync_build_catalog,
            commands::search_build_items,
            commands::get_artifact_extra_stats,
            commands::calculate_build,
            commands::save_builds,
            commands::fetch_build_prices,
            commands::fetch_player_profile,
            commands::get_recent_players,
            commands::toggle_player_bookmark,
            commands::remove_recent_player,
            commands::get_loot_state,
            commands::recognize_loot_image,
            commands::valuate_loot_entries,
            commands::set_user_vendor_price,
            commands::search_loot_catalog,
            commands::download_loot_icons,
            commands::check_updates,
            commands::get_local_changelog,
            commands::download_and_apply_update,
            commands::get_hideout_state,
            commands::save_hideout_prefs,
            commands::recalc_hideout,
            commands::fetch_hideout_prices,
            commands::stop_hideout_scan,
            commands::reload_hideout_recipes,
            commands::pick_custom_sound_file,
            commands::read_audio_data_url,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
