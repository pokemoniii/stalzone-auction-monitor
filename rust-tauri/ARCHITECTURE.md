# STALZONE Auction Monitor — Rust + Tauri v2 Architecture Specification

This document is the authoritative blueprint for rewriting **STALZONE Auction Monitor** (currently Python 3 + PySide6 + OpenCV/NumPy, v2.4.1) into a native **Rust + Tauri v2 + React/TypeScript** desktop application under `rust-tauri/`, while preserving 100% feature parity and safe coexistence with the existing Python application.

---

## 1. Feature Inventory, Data Assets & Coexistence Contract

### 1.1 Application Navigation & Tabs (6 Primary Views + 3 Global Chrome Controls)
The left vertical navigation rail (`bg_rail: #0d1017`) houses 6 primary tabs plus 2 utility buttons at the bottom:

| # | Tab ID | Russian Title | Python Source | Core Capabilities |
|---|--------|---------------|---------------|-------------------|
| 1 | `monitor` | **Монитор** | `qt_gui.py` | Live multi-threaded auction scanner feed (virtualized deal cards), real-time KPI header pills (deals count, best profit, scan speed/ETA), inline filters (search, category, quality 0–5, upgrade +0..+15, min reliability), sorting, right-side Order Book & Sales History drawer (`Стакан` / `История продаж`), Categories/Subcategories tree & Watchlist drawer (`📂 Категории` / `★ Избранное`), Scan Parameters popover, sound alerts on new deals. |
| 2 | `market` | **Рынок** | `qt_market.py` | Full catalog browser (search + category/subcategory tree), live item snapshot (active lots Order Book including bid-only lots + deep paginated sales history), interactive zoomable/clustered price chart (`24ч`/`7д`/`30д`/`Всё`, outlier hiding, tier filtering), market KPI cards (median, P25/P75, 24h/72h volume, volatility), auto-refresh timer (`15с`/`30с`/`60с`). |
| 3 | `loot` | **Калькулятор лута** | `qt_loot.py` | Drag-and-drop / File open / Clipboard paste (`Ctrl+V`) inventory screenshot canvas, optional ROI drag-selection, overlay bounding boxes, local pure-Rust icon-index recognition (no OpenCV) + optional Vision LLM API (`gemini`/`openai`), manual item add/edit/replace picker, auction vs NPC Fence (`Скупщик`) valuation with commission & demand check, KPI summary cards, text report export, icon pack downloader/rebuilder. |
| 4 | `builds` | **Сборки** | `qt_builds.py` | Artifact build calculator: container/backpack selector, 1–6 artifact slots (quality 0–5, percent 85–175%, upgrade +0..+15, up to 3 extra stats), armor selector (+0..+15), consumable buffs, live EHP / Vitality / Bullet Res / Heal/s / Speed / Infections / Weight math, side-by-side build comparison (Build A vs Build B), saved builds CRUD, live auction pricing for build artifacts. |
| 5 | `buyout` | **Скупка** | `qt_buyout.py` | Buyout price-list calculator & trade chat generator: multiple saved buyout lists, bulk text parser (`"Аммиак 200"`, `"200 Аммиак"`, `"Кисель искл +15"`), stack-aware optimal auction price estimation (filters tiny bait undercuts, respects wholesale stacks & historical median), two margin modes (`from_auction`, `net_profit`), floor rounding (`auto`, `none`, `100`..`10000`), per-item discount/manual ref overrides, chat spam & PM offer formatters with copy-to-clipboard. |
| 6 | `player` | **Игрок** | `qt_player.py` | Player profile & clan inspector across `ru`/`eu`/`na`/`sea` regions: profile lookup by nickname, overview KPIs (K/D, playtime, accuracy, headshots, faction/alliance badge), categorized Russian EXBO stats (`hidden`, `pvp`, `pve`, `survival`, `economy`, `modes`) with search/hide-zero filters, clan info & member list, clan tenure history tracking, recent searches & bookmarks. |

**Global Chrome Controls:**
- **Header Actions:** Scan Parameters / Categories-Watchlist Drawer toggle, `⚙ API` modal (Demo/Prod mode, Region, Speed preset, Client ID / Client Secret / Bearer Token, Test Connection), Mode badge (`DEMO` / `PROD`).
- **Rail Bottom Utility Buttons:** Snowfall toggle (`snow_enabled`, animated canvas overlay), Updater & Changelog modal (`APP_VERSION = "2.4.1"`, checks `pokemoniii/stalzone-auction-monitor` GitHub Releases, downloads `.exe` with progress & Windows in-place swap).

### 1.2 External API Endpoints

| Service | Base URL / Endpoint | Method | Auth / Notes |
|---------|---------------------|--------|--------------|
| **STALZONE Demo API** | `https://dapi.stalzone.com` | GET | Built-in public `DEMO_APP_TOKEN` JWT |
| **STALZONE Prod API** | `https://eapi.stalzone.net` | GET | OAuth2 `client_credentials` or manual Bearer token |
| **EXBO OAuth2** | `https://exbo.net/oauth/token` | POST | Form: `grant_type=client_credentials`, `client_id`, `client_secret`, `scope=""` |
| Auction Lots | `/{region}/auction/{item_id}/lots` | GET | `limit`, `offset`, `sort=buyout_price`, `order=asc`, `additional=true`. In-flight dedup + 404 tracking. |
| Auction History | `/{region}/auction/{item_id}/history` | GET | `limit`, `offset`, `additional=true`. In-flight dedup. Extended read timeout (25s) when `offset >= 20000`. |
| Character Profile | `/{region}/character/by-name/{encoded}/profile` | GET | 404 -> `ApiNotFoundError`; 403 with privacy keywords -> `ApiPrivateProfileError`. |
| Clan Info | `/{region}/clan/{encoded}/info` | GET | 404 -> `ApiNotFoundError`. |
| Clan Members | `/{region}/clan/{encoded}/members` | GET | Returns JSON array or object (`expect_dict=false`). |
| **EXBO Item DB** | `https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/listing.json` (fallback: `stalcraft-database/main/ru/listing.json`) | GET | Catalog & per-item JSONs (`/ru`, `/global`) & PNG icons. |
| **Stalzone Wiki** | `https://stalzone.wiki/items/other` & `https://cdn3.stalzone.wiki/exbo_item_parser/...` | GET | Open-world trash/barter loot metadata & icons. |
| **GitHub Releases** | `https://api.github.com/repos/pokemoniii/stalzone-auction-monitor/releases?per_page=15` | GET | Updater & changelog. |
| **Vision LLM (Optional)** | Gemini `generateContent` / OpenAI-compatible `chat/completions` | POST | Optional screenshot loot recognition engine (`loot_engine == "vision"`). |

### 1.3 Data Files, Assets & Python/Rust Coexistence Rules

Both the Python app and the Rust+Tauri app resolve `BASE_DIR` to the repository root (in dev/portable mode: walk up from `rust-tauri/src-tauri/target/...` or check `STALZONE_BASE_DIR` env var; in bundled mode: executable directory) so they **share the exact same `data/` and `assets/` directories**.

**Strict Coexistence Invariants:**
1. **Atomic Writes Only:** Every JSON/NPZ write MUST write to `<filename>.<pid>.<tid>.tmp` in the same directory and atomically rename (`std::fs::rename` with brief retry on Windows `PermissionError`/sharing violation), matching Python's `atomic_write_json`.
2. **Preserve Unknown JSON Fields:** All `#[derive(Serialize, Deserialize)]` structs for shared config/cache files MUST tolerate missing fields (`#[serde(default)]`) and, for `config.json`, preserve any extra keys via `#[serde(flatten)] pub extra: BTreeMap<String, serde_json::Value>` so Python and Rust never clobber each other's settings.
3. **Secret Separation (Identical Path):** Never write `client_id`, `client_secret`, `bearer_token`, or `loot_vision_api_key` into `data/config.json`. Read/write secrets exclusively to `%LOCALAPPDATA%\StalzoneAuctionMonitor\credentials.json`, with legacy migration from `data/config.json` and env var overrides (`STALZONE_CLIENT_ID`, `STALZONE_CLIENT_SECRET`, `STALZONE_BEARER_TOKEN`, `STALZONE_VISION_API_KEY`).
4. **Shared `data/` File Inventory:**
   - `data/config.json` — `MonitorConfig` (24 non-secret fields)
   - `data/listing_ru.json` — Raw EXBO `listing.json` array (24h TTL)
   - `data/history_cache.json` — `DiskCache` v2: `{"_schema": 2, "_compacted": true, "entries": {"{mode}:{region}:{item_id}": {"ts": f64, "prices": [...]}}}`
   - `data/dead_cache.json` — `DiskCache` v2: `{"_schema": 2, "entries": {"{mode}:{region}:{item_id}": {"ts": f64, ...}}}`
   - `data/non_auction.json` — `{"_schema": 2, "excluded": {"{region}:{item_id}": iso_str}, "tradable": {"{region}:{item_id}": ts}}`
   - `data/buyout_lists.json` — `{"version": 1, "lists": [BuyoutList, ...]}`
   - `data/builds.json` — `{"version": 1, "builds": [BuildConfig, ...]}`
   - `data/build_items_cache.json` — `{"version": 1, "items": {...}, "skipped_ids": [...]}`
   - `data/player_history.json` — `[{"region": "ru", "name": "...", "bookmarked": bool, ...}]`
   - `data/player_clan_history.json` — `{"{region}:{name_lower}": [...]}`
   - `data/stalzone_wiki_loot.json` — Cached stalzone.wiki open-world loot list
   - `data/vendor_prices.json` — User-entered NPC Fence prices (`{item_id: price_f64}`)
   - `data/vendor_prices_cache.json` — Fetched EXBO DB vendor prices & weights (30-day TTL)
   - `data/loot_icon_index.npz` — Precomputed 48×48 icon index (v3 NumPy `.npz` format, read/written natively by Rust!)
   - `data/icons/{item_id}.png` — Disk icon cache
5. **Shared `assets/` Directory (Read-Only):**
   - `assets/app_icon.ico`, `assets/app_icon.png`
   - `assets/custom_icons/custom_bezoar.png`
   - `assets/loot_bundle/listing_ru.json`, `assets/loot_bundle/loot_icon_index.npz`

---

## 2. Rust Backend Architecture (`rust-tauri/src-tauri/`)

### 2.1 Cargo Workspace & Dependencies (`rust-tauri/src-tauri/Cargo.toml`)
- **Framework:** `tauri = { version = "2", features = ["protocol-asset"] }`, `tauri-plugin-dialog = "2"`, `tauri-plugin-clipboard-manager = "2"`, `tauri-plugin-shell = "2"` (or `opener`), `tauri-build = "2"`
- **Async & HTTP:** `tokio = { version = "1", features = ["full"] }`, `reqwest = { version = "0.12", features = ["json", "gzip", "deflate", "stream", "rustls-tls"], default-features = false }`
- **Serialization & Time:** `serde = { version = "1", features = ["derive"] }`, `serde_json = "1"`, `chrono = { version = "0.4", features = ["serde"] }`, `uuid = { version = "1", features = ["v4"] }`
- **Pure-Rust Image & NPZ (Zero OpenCV/C++):** `image = { version = "0.25", default-features = false, features = ["png", "jpeg", "webp", "bmp"] }`, `zip = { version = "2", default-features = false, features = ["deflate"] }`, `base64 = "0.22"`
- **Utilities:** `thiserror = "2"`, `lru = "0.12"`, `parking_lot = "0.12"`, `regex = "1"`, `urlencoding = "2"`, `rayon = "1.10"` (for fast parallel 48×48 icon matching / index building).

### 2.2 Non-Overlapping Worker Slices (`rust-tauri/src-tauri/src/`)

Each parallel worker owns **exclusively** the files in its slice. No two workers edit the same file.

```
rust-tauri/src-tauri/src/
├── main.rs                 [Integration]
├── lib.rs                  [Integration] - AppState, Tauri builder, module exports
├── commands.rs             [Integration] - All #[tauri::command] handlers & event emitters
│
├── models.rs               [Slice A: rust-core]
├── config.rs               [Slice A: rust-core]
├── api_client.rs           [Slice A: rust-core]
├── catalog.rs              [Slice A: rust-core]
├── non_auction_seed.rs     [Slice A: rust-core]
├── icon_loader.rs          [Slice A: rust-core]
├── updater.rs              [Slice A: rust-core]
│
├── analyzer.rs             [Slice B: rust-market]
├── monitor.rs              [Slice B: rust-market]
├── buyout_engine.rs        [Slice B: rust-market]
│
├── build_catalog.rs        [Slice C: rust-domain]
├── build_engine.rs         [Slice C: rust-domain]
├── player_engine.rs        [Slice C: rust-domain]
│
├── loot_catalog.rs         [Slice D: rust-loot]
├── loot_recognizer.rs      [Slice D: rust-loot]
└── loot_valuator.rs        [Slice D: rust-loot]
```

> **Cross-Slice Contract:** Slice A (`models.rs`, `config.rs`, `api_client.rs`, `catalog.rs`) is implemented first (or its public types/signatures below are treated as the frozen interface contract) so Slices B, C, and D compile cleanly against Slice A's types.

---

### 2.3 Slice A (`rust-core`) — Detailed Specification

1. **`models.rs`**
   - Shared error enum `AppError` (`thiserror::Error` + `Serialize` to string for Tauri commands): `ApiAuth(String)`, `ApiNotFound(String)`, `ApiPrivateProfile(String)`, `ApiRateLimit(String)`, `Api(String)`, `Io(String)`, `Parse(String)`, `Other(String)`.
   - Shared utility functions:
     - `atomic_write_json<T: Serialize>(path: &Path, payload: &T, pretty: bool) -> Result<(), AppError>` (same-dir `.tmp` + retryable rename on Windows).
     - `resolve_base_dir() -> PathBuf` and `resolve_local_asset_path(rel_path: &str) -> Option<PathBuf>`.
     - `fmt_rub(val: f64) -> String` (space thousands separator, e.g. `1 250 000`).
     - `parse_iso_dt(ts: &str) -> Option<DateTime<Utc>>`.
   - Core shared DTOs used across slices (`ItemInfo`, `MonitorConfig`, `ScanMetrics`, `DealResult`, `OrderBookEntry`, `OrderBookSummary`, `SaleRecord`, `ItemAnalytics`).

2. **`config.rs`**
   - `MonitorConfig` struct with exact Python field names, defaults, clamping (`commission_pct` 0..50, `min_profit_pct` 0..10000, `cycle_delay_sec` 1..3600, `min_reliability` 0..100, `loot_min_confidence` 0.35..0.90, `loot_index_version` migration `< 2 -> 2`, `allowed_qualities` 0..5, `allowed_upgrades` `Option<Vec<u8>>`).
   - `MonitorConfig::load(path, credentials_path)` & `MonitorConfig::save(path, credentials_path, save_credentials)`:
     - Strips `client_id`, `client_secret`, `bearer_token`, `loot_vision_api_key` from `data/config.json` and stores them in `%LOCALAPPDATA%\StalzoneAuctionMonitor\credentials.json`.
     - Migrates legacy secrets if present in `data/config.json`.
     - Applies env var overrides (`STALZONE_CLIENT_ID`, `STALZONE_CLIENT_SECRET`, `STALZONE_BEARER_TOKEN`, `STALZONE_VISION_API_KEY`).

3. **`api_client.rs`**
   - Constants: `DEMO_BASE_URL`, `PROD_BASE_URL`, `OAUTH_TOKEN_URL`, `DEMO_APP_TOKEN`, `SPEED_PRESETS` (`careful`: 12w/10b/2.8..4.0 rps; `fast`: 22w/16b/5.5..6.45 rps; `auto_max`: 28w/20b/6.55..6.66 rps).
   - `AdaptiveRateLimiter`:
     - Async token-bucket pacer with `tokio::sync::Notify` + `parking_lot::Mutex` (no busy-spin).
     - Header-aware cooldown & pacing (`X-RateLimit-Remaining`, `X-RateLimit-Limit`, `X-RateLimit-Reset`, `Date` clock-offset calibration, dynamic `_units_per_req` cost detection).
     - Cooldown expiry grants 1 immediate probe token without accumulating burst.
     - 429 exponential/header backoff (`target_rps *= 0.5`, `tokens = 0.0`); 4-success streak ramps `target_rps *= 1.22` up to `max_rps`.
     - Live `current_rps()` (5-second sliding window) and `cooldown_remaining()`.
   - `StalzoneApiClient`:
     - Uses `reqwest::Client` with HTTP/1.1 & HTTP/2 keep-alive pool (`pool_max_idle_per_host(48)`).
     - Single-flight in-flight deduplication (`HashMap<DedupKey, Arc<tokio::sync::Notify>>` + shared result slot) for concurrent identical `get_lots` / `get_history` calls, tracking `coalesced_requests`.
     - Automatic OAuth2 token refresh on 401/403 (1 retry in `prod` mode when not using manual bearer).
     - Transient network & 5xx retries (up to 3 attempts with linear backoff, cancellable via `CancellationToken`).
     - Recent-404 ring map (`was_recent_404(region, item_id, max_age_sec)`).
     - Public methods: `configure(...)`, `get_lots(...)`, `get_history(...)`, `get_character_profile(...)`, `get_clan_info(...)`, `get_clan_members(...)`, `test_connection(region)`.

4. **`non_auction_seed.rs` & `catalog.rs`**
   - Port `KNOWN_NON_AUCTION_IDS` verbatim from `non_auction_seed.py`.
   - `CATEGORY_RU`, `CATEGORY_ALIASES`, `CATEGORY_ORDER`, `SUBCATEGORY_RU`, `SUBCATEGORY_ALIASES`, `GEAR_CATEGORIES`, `UNTRADABLE_STATES`, `QLT_TO_RANK`, `RANK_TO_QLT`, `RARITY_HEX_COLORS`, `QUALITY_FULL_NAMES`, `QUALITY_UI_HEX`, `DEEP_QLT_SCAN_IDS` (`{"dm6l2"}`), `BUILTIN_EXTRA_ITEMS` (Protoartifact `dm6l2`, Large Artifact Fragment `y4gr3`, Season Pass items `g49mp`, `zz02n`, `5l6n0`, `4q5nn` with Russian/English search aliases).
   - `ItemCatalog` (`RwLock`-backed): `load(cache_path, force_refresh, max_age_sec, excluded_ids)` (24h cache -> GitHub download -> stale cache -> bundled `assets/loot_bundle/listing_ru.json`), `search(query, limit)` (prefix hits prioritized over substring hits), `items_by_categories(...)`, `category_tree()`, `category_counts()`, `exclude_id(item_id)`, `apply_exclusions(...)`.

5. **`icon_loader.rs`**
   - Unlike Qt's `QPixmap` cache, Tauri serves icons to the WebView directly via a fast local icon resolver:
     - `IconLoader` maintains `icons_dir` (`data/icons`), `extra_icon_paths`, negative cache (600s TTL), and bounded concurrent download semaphore (max 6 concurrent downloads).
     - `resolve_icon_path(item_id) -> Option<PathBuf>`: checks `data/icons/{item_id}.png` -> local bundled asset (copies to `data/icons/`) -> downloads from `ICON_BASE_URLS` / `cdn3.stalzone.wiki` and saves atomically.
     - Exposes `get_item_icon_url` (or Tauri custom protocol `stalzone-icon://{item_id}` registered in `lib.rs` via `register_asynchronous_uri_scheme_protocol`!) — **Recommended:** custom URI scheme `icon://localhost/{item_id}.png` returns PNG bytes directly (or triggers async download & returns 404/fallback SVG), making `<img src="icon://localhost/40vn.png" />` instantaneous with zero base64 IPC overhead!

6. **`updater.rs`**
   - `APP_VERSION = "2.4.1"`, `GITHUB_REPO = "pokemoniii/stalzone-auction-monitor"`.
   - `parse_version`, `is_newer_version`, `select_windows_asset`, `parse_releases_payload`, `check_for_updates`, `format_releases_changelog`, `load_local_changelog`.
   - `download_release_asset` (streaming download to `.part`, `MZ` header check for `.exe`, size verification, progress callback emitting Tauri `updater:progress` event, cancellable).
   - `cleanup_stale_update_files` and `apply_windows_exe_update` (in-place NTFS swap + PowerShell/batch fallback script to wait for PID, clean up backup, and relaunch).

---

### 2.4 Slice B (`rust-market`) — Detailed Specification

1. **`analyzer.rs`**
   - Exact mathematical parity with Python `analyzer.py`:
     - `make_lot_key`, `tier_key`, `format_roll_pct` (Gaussian `erf` -> 1..99%), `format_item_variant`, `format_remaining_time`, `format_depth_bar`, `format_time_ago`, `format_tier_label`, `format_compact_price`.
     - `compact_lots`, `is_history_stale_or_empty`, `compute_liquidity_and_max_lot`, `compute_sales_24h`, `format_sales_24h`.
     - Anti-RMT / wash-trade filtering (`filter_wash_trade_entries`), IQR/MAD anomaly cleaning (`clean_anomalies`), percentile & median helpers (`compute_market_stats`), active order-book ceiling (`compute_active_ceiling`).
     - `compute_reliability_score` (5..99 + `"Смело"` >=70, `"Осторожно"` >=40, `"Риск"` <40) & `build_deal_reason`.
     - `evaluate_lots`: evaluates active lots against history stats + order book + watchlist target price + commission, handles expired lots, crash capping, mixed-tier isolation, and `deal_matches_filters`.
     - `build_order_book`: builds `Vec<OrderBookEntry>` + `OrderBookSummary` (separating buyout lots and bid-only lots, cumulative depth ratio, spread to 2nd ask).
     - `analyze_item_market`: computes `ItemAnalytics` (`SaleRecord` list, `TierSummaryRow`s, `MarketCardSummary`, timeframe filtering `24h`/`7d`/`30d`/`all`, outlier clipping, and `cluster_chart_points` from `ui_helpers.py`).
     - `merge_history_prices` & `DiskCache` (v2 namespaced `{mode}:{region}:{item_id}` for `history_cache.json`, `dead_cache.json`, `non_auction.json`; dirty flags; tradable backfill; compaction; atomic save).

2. **`monitor.rs`**
   - `AuctionMonitor` (Tokio async background supervisor + worker pool):
     - Start/Stop via `CancellationToken`, live config hot-update (`update_config`).
     - Prioritized scan queue (`build_scan_queue`): watchlist items + active deal items + auctionable items before unclassified/cold items, respecting `selected_categories` and `category_selected_items`.
     - Smart skip logic: dead item skip, cold/unchanged streak stagnation skip, cheap item skip, quality/upgrade filter skip, with live `ScanMetrics` (`items_per_sec`, `eta_sec`, `skipped_*`, `cache_hit_pct`, `cycle_num`, `cycle_elapsed_sec`).
     - Lazy `/history` fetching (only fetches history when active lots exist and history is stale/empty or deal candidate appears).
     - Paginated lots fetching (`fetch_lots_paginated`), including deep quality scan for `DEEP_QLT_SCAN_IDS` (`dm6l2`: up to 1200 lots / 3 history pages).
     - `fetch_item_snapshot` & `fetch_deep_history` (sequential + sampled fallback) used by the Market Explorer tab.
     - In-memory short-TTL `lots_cache` and evaluation LRU cache (`eval_cache`).
     - Emits Tauri events (`monitor:deals`, `monitor:progress`, `monitor:status`, `monitor:error`, `monitor:catalog_updated`, `monitor:stopped`).

3. **`buyout_engine.rs`**
   - `BuyoutItem`, `BuyoutList`, `BuyoutSummary`, `BuyoutStore` (`data/buyout_lists.json`).
   - `floor_round_price(price, rounding_mode)` (`auto`, `none`, `100`, `500`, `1000`, `5000`, `10000`).
   - `format_chat_price(value, compact)` (`850к`, `1.25кк`, `14.5к`).
   - Stack-aware optimal auction price estimation: filters tiny bait/dust undercuts while preserving cheap wholesale stacks and anchoring to historical sales median; artefact & protoartifact `(qlt, ptn)` tier filtering.
   - Margin calculation for both `from_auction` and `net_profit` modes, respecting `commission_pct`, per-item `discount_override_pct`, and `manual_ref_unit`.
   - Bulk text parser (`parse_bulk_text`): handles trailing quantity (`"Аммиак 200"`), leading quantity (`"200 Аммиак"`), Russian quality tokens (`"искл"`, `"редкий"`, etc.), and upgrade levels (`"+15"`).
   - Chat spam message & PM deal offer formatters.
   - Async `fetch_buyout_prices` using `StalzoneApiClient` + `DiskCache` with concurrency limit.

---

### 2.5 Slice C (`rust-domain`) — Detailed Specification

1. **`build_catalog.rs`**
   - `StatRange`, `ArtifactDef`, `ContainerDef`, `ArmorDef`, `BuffDef`.
   - `BuildCatalog`: loads/saves `data/build_items_cache.json` (version 1), fetches missing item JSON definitions from `EXBO-Studio/stalcraft-database` / `stalzone-database` concurrently, parses `stalker.artefact_properties.factor.*` stat blocks, weight, compatibility, and buff durations.

2. **`build_engine.rs`**
   - Constants: `ARMOR_UPGRADE_FACTOR = 0.022`, `QUALITY_PERCENT_RANGES` (0: 85–100 .. 5: 160–175), `NATURAL_WITHDRAWAL`, `STAT_META`, `EXTRA_STAT_POOL`, `ARMOR_UPGRADE_SCALE_KEYS`, `ARTIFACT_EXTRA_STATS`.
   - `ExtraStatBonus`, `ArtifactSlot`, `BuildConfig`, `BuildStatsResult`, `BuildComparison`.
   - Exact stat calculation:
     - Artifact base stat scaling by `percent` and `upgrade` (+0..+15).
     - Container `inner_protection` (reduces debuff accumulation) and `effectiveness` scaling.
     - Armor base stats + `ARMOR_UPGRADE_SCALE_KEYS` scaling by `1 + armor_upgrade * 0.022`.
     - Buff stats aggregation + natural withdrawal subtraction -> `active_debuffs`.
     - Derived metrics: `ehp`, `vitality_pct`, `bullet_res`, `heal_per_sec`, `stopping_protection`, `move_speed`, `total_weight`.
   - Persistence (`data/builds.json` v1, resilient to corrupted individual build entries).
   - Live artifact pricing (`fetch_build_prices`): queries `get_lots` for each artifact slot's `(quality, upgrade)` tier and returns min buyout + total build cost.

3. **`player_engine.rs`**
   - Complete `KNOWN_STATS` table (all official EXBO `ru/stats.json` keys + legacy aliases, categories `hidden`/`pvp`/`pve`/`survival`/`economy`/`modes`, unit hints `duration_ms`/`percent`/`distance_m`/`date`/`currency`/`decimal`).
   - `ALLIANCE_META` (Russian name + hex color), `CLAN_RANK_RU`, `IGNORED_STAT_IDS`, `IGNORED_STAT_TYPES`.
   - `StatEntry`, `ClanInfo`, `ClanMembership`, `ClanMember`, `PlayerProfile`, `RecentPlayerEntry`.
   - `parse_player_profile(raw_profile, raw_clan_info, raw_clan_members)`: safe against zero-division (0 deaths -> K/D handled cleanly, 0 shots -> accuracy 0%), private/empty profiles, hidden/derived stats computation.
   - Formatters for duration, distance, currency, dates, and percentages.
   - Persistence for `data/player_history.json` (recent players max 10 + bookmarks) and `data/player_clan_history.json` (tracks clan joins/leaves & tenure per `{region}:{name_lower}`).

---

### 2.6 Slice D (`rust-loot`) — Pure-Rust Image Matching & Valuation

> **Zero OpenCV / Zero Native DLLs Architecture:**
> Python's `loot_recognizer.py` relies on `opencv-python` and `numpy`. In Rust, we replace **100%** of OpenCV and NumPy with pure Rust crates (`image`, `zip`, `rayon`) so the Tauri binary is completely self-contained with zero external DLLs and faster than Python.

1. **`loot_catalog.rs`**
   - Port `KNOWN_FENCE_PRICES`, `BUYOUT_TABLE_QLT_PRICES`, `BUYOUT_TABLE_PRICES` (all 81 items), `BUILTIN_CUSTOM_LOOT` (`custom_bezoar`), `_COSMETIC_WORDS`, `_HIDEOUT_FURNITURE_WORDS`, `is_open_world_loot`.
   - `LootItemInfo`, `LootCatalog`: parses full `listing_ru.json` (including personal & non-auctionable items), merges `stalzone_wiki_loot.json` (and can refresh from `https://stalzone.wiki/items/other` Next.js `__next_f` payload), fuzzy name search.
   - `VendorPriceCache`: manages `data/vendor_prices.json` (user overrides) + `data/vendor_prices_cache.json` (EXBO DB base_price/weight, 30-day TTL) + `KNOWN_FENCE_PRICES` + `get_buyout_table_price`.

2. **`loot_recognizer.rs` (Pure-Rust CV & `.npz` Engine)**
   - **Native `.npz` / `.npy` v1.0 Reader & Writer (~120 LOC):**
     - `data/loot_icon_index.npz` is a standard ZIP archive containing 5 NumPy v1.0 arrays:
       - `version.npy`: `<i4`, shape `(1,)` (version 2 or 3)
       - `item_ids.npy`: `<U13` (UTF-32LE fixed-width strings, 4 bytes × `W` chars per entry, strip trailing `\0`)
       - `source_stems.npy`: `<U13`
       - `raw_comps.npy`: `|u1`, shape `(N, 48, 48, 3)` (48×48 BGR uint8 composited over `_SLOT_BG_BGR = (29, 27, 25)`)
       - `masks_packed.npy`: `|u1`, shape `(ceil(N*48*48/8),)` (MSB-first packed bits matching `np.packbits`)
     - Parse `.npy` magic `\x93NUMPY`, version `(1,0)`/`(2,0)`, header length (u16/u32 LE), extract `descr` and `shape` via regex, read raw bytes directly into `Vec<u8>` / `Vec<String>`.
     - Write `.npz` with `zip::ZipWriter` (`CompressionMethod::Deflated`) so Rust-built indices are 100% readable by Python too!
   - **Pure-Rust Image Primitives (replacing `cv2`):**
     - Decoding & resizing: `image::load_from_memory` / `image::open` + `image::imageops::resize(..., FilterType::Triangle)` (box/area downscaling for 48×48 patches).
     - `bgr_to_gray`: `0.114 * b + 0.587 * g + 0.299 * r`.
     - `sobel_3x3_mag`: 3×3 horizontal `[-1,0,1; -2,0,2; -1,0,1]` and vertical `[-1,-2,-1; 0,0,0; 1,2,1]` convolution on 48×48 `f32` grid with replicate border -> `sqrt(gx*gx + gy*gy)`.
     - `bgr_to_hsv`: standard RGB->HSV mapped to OpenCV scale (`H: 0..179`, `S: 0..255`, `V: 0..255`) so hue thresholds for rarity detection (`_hue_to_qlt`) match Python identically.
     - `bgr_to_lab`: sRGB -> linear RGB -> XYZ (D65) -> CIE L\*a\*b\* scaled to OpenCV uint8 range (`L*255/100`, `a+128`, `b+128`) so `lab_sim` weights (`0.35*dL + 1.45*da + 1.45*db`) match Python identically.
     - `dilate_3x3`: 3×3 max filter on 48×48 binary mask.
   - **Recognition Pipeline (`recognize_screenshot_local`):**
     1. **Grid Detection (`detect_inventory_grid`):** Computes horizontal/vertical edge/dark-border projections, finds axis pitch & offset without harmonic merging (handles 1080p/1440p/4K and 8×7 grids), groups multi-cell spans (`(1,1)`, `(1,2)`, `(2,2)`) via Union-Find.
     2. **Coarse-to-Fine Patch Matching (`LootIconIndex::match_patch`):**
        - Precomputes normalized `comp_vecs` (`N × 6912` f32) and `grad_vecs` (`N × 2304` f32) on load using `rayon`.
        - Masks outer border, rarity bar, and bright white UI text (`V > 165 && S < 45` in top/bottom zones).
        - Coarse score: `0.25 * dot(comp_vec, qv) + 0.75 * dot(grad_vec, qgm)` -> top 40 candidates.
        - Fine score: foreground ZNCC (0.36) + gradient ZNCC (0.30) + dilated gradient ZNCC (0.12) + LAB similarity (0.22), plus small `(dx, dy)` sub-shift refinement on top candidates.
     3. **Rarity Border Detection (`detect_cell_rarity`):** Samples bottom rarity bar HSV hue -> `qlt` (0..5).
     4. **Quantity OCR (`detect_cell_quantity`):** Extracts bright white digit glyphs in bottom-right/top-right ROI, normalizes to 20×24 bitmap, matches against embedded 0–9 + `x` bitmap templates (ported from `_get_digit_templates` as a compact static const array or rendered via `ab_glyph` / embedded 8×12 pixel font bitmaps).
   - **Optional Vision API (`recognize_screenshot_vision`):** Encodes PNG to base64, sends prompt to Gemini or OpenAI-compatible endpoint via `reqwest`, extracts JSON array, fuzzy-matches item names against `LootCatalog`.

3. **`loot_valuator.rs`**
   - `LootEntry`, `LootSummary`, sell channels (`auction`, `fence`, `personal`, `unknown`).
   - `evaluate_loot_entry(entry, commission_pct)`: exact decision tree (unrecognized -> trash -> barter -> personal -> non-auctionable -> auctionable vs fence with demand check `sales_24h == 0 && sales_72h == 0 && (auc_net <= vendor * 1.12 || diff_total < 3000)`).
   - `compute_auction_unit_price`: combines history median & order-book `min_unit` (if `min_lot >= hist_median * 0.55`, takes `min(hist_median, min_lot)` else `hist_median`), handles upgraded non-artefact `sales_24h` fallback.
   - `summarize_loot`, `format_loot_report`, async `fetch_entries_prices` (parallel API + cache + vendor price lookup).

---

### 2.7 Integration Layer (`lib.rs`, `commands.rs`, `main.rs`)

#### Managed State (`AppState` in `lib.rs`)
```rust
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
    pub buyout_store: Arc<RwLock<BuyoutStore>>,
    pub build_catalog: Arc<RwLock<BuildCatalog>>,
    pub builds_store: Arc<RwLock<Vec<BuildConfig>>>,
    pub loot_catalog: Arc<RwLock<LootCatalog>>,
    pub vendor_cache: Arc<RwLock<VendorPriceCache>>,
    pub loot_index: Arc<RwLock<Option<Arc<LootIconIndex>>>>,
}
```
Also registers custom URI protocol `stalzone-icon` (`icon://localhost/{item_id}.png` or `stalzone-icon://localhost/{item_id}.png`) for zero-copy icon loading in WebView.

#### Complete Tauri Command Contract (`commands.rs`)

| Domain | Command Name (`#[tauri::command]`) | Parameters | Return Type |
|--------|------------------------------------|------------|-------------|
| **Core / Config** | `get_initial_state` | — | `InitialStateDto` (config, version, catalog summary, category tree, is_running) |
| | `save_config` | `config: MonitorConfig` | `MonitorConfig` |
| | `test_api_connection` | `mode, region, client_id, client_secret, bearer_token` | `TestConnectionResult { ok: bool, message: String }` |
| | `refresh_catalog` | `force: bool` | `CatalogSummaryDto` |
| | `search_catalog` | `query: String, limit: Option<usize>` | `Vec<ItemInfo>` |
| | `get_category_tree` | — | `Vec<CategoryNodeDto>` |
| **Monitor** | `start_monitor` | — | `()` |
| | `stop_monitor` | — | `()` |
| | `get_monitor_snapshot` | — | `MonitorSnapshotDto { deals, metrics, is_running }` |
| | `get_deal_order_book` | `item_id: String, tier: (i32, i32)` | `OrderBookResponse { entries, summary, history }` |
| **Market** | `fetch_market_item` | `item_id: String, force_history: bool, deep: bool, timeframe: String, hide_outliers: bool, cluster: bool, plot_width: f64` | `MarketItemResponse { order_book, summary, analytics, clusters }` |
| **Buyout** | `get_buyout_lists` | — | `Vec<BuyoutList>` |
| | `save_buyout_lists` | `lists: Vec<BuyoutList>` | `()` |
| | `parse_buyout_bulk_text` | `text: String` | `Vec<BuyoutItem>` |
| | `recalc_buyout_list` | `list: BuyoutList, commission_pct: f64` | `BuyoutCalcResponse { list, summary, chat_spam, pm_offer }` |
| | `fetch_buyout_prices` | `list: BuyoutList, commission_pct: f64, force_refresh: bool` | `BuyoutCalcResponse` |
| **Builds** | `get_builds_state` | — | `BuildsStateDto { catalog_ready, counts, builds }` |
| | `sync_build_catalog` | `force: bool` | `BuildsStateDto` |
| | `search_build_items` | `kind: String, query: String` | `serde_json::Value` |
| | `calculate_build` | `build: BuildConfig, compare_to: Option<BuildConfig>` | `BuildCalcResponse { stats, compare_stats, diffs }` |
| | `save_builds` | `builds: Vec<BuildConfig>` | `()` |
| | `fetch_build_prices` | `build: BuildConfig` | `BuildPricesResponse` |
| **Player** | `fetch_player_profile` | `region: String, nickname: String` | `PlayerProfile` |
| | `get_recent_players` | — | `Vec<RecentPlayerEntry>` |
| | `toggle_player_bookmark` | `region: String, nickname: String` | `Vec<RecentPlayerEntry>` |
| | `remove_recent_player` | `region: String, nickname: String` | `Vec<RecentPlayerEntry>` |
| **Loot** | `get_loot_state` | — | `LootStateDto { indexed_icons, total_open_world_icons, engine, min_confidence }` |
| | `recognize_loot_image` | `image_base64: String, roi: Option<(u32, u32, u32, u32)>, use_vision: bool` | `RecognizeLootResponse { entries, meta }` |
| | `valuate_loot_entries` | `entries: Vec<LootEntry>, force_refresh: bool` | `ValuateLootResponse { entries, summary, report }` |
| | `set_user_vendor_price` | `item_id: String, price: Option<f64>` | `()` |
| | `search_loot_catalog` | `query: String, limit: Option<usize>` | `Vec<LootItemInfo>` |
| | `download_loot_icons` | `rebuild_index: bool` | `()` (emits `loot:icon_progress` events) |
| **Updater** | `check_updates` | — | `UpdateCheckResult` |
| | `get_local_changelog` | — | `String` |
| | `download_and_apply_update` | `asset_url: String, asset_size: Option<u64>` | `()` (emits `updater:progress` events) |

#### Tauri Event Contract (`app_handle.emit(...)`)
- `monitor:deals` -> `{ deals: DealResult[], new_count: usize }`
- `monitor:progress` -> `{ scanned: usize, total: usize, metrics: ScanMetrics, rps: f64, cooldown: f64 }`
- `monitor:status` -> `{ message: String }`
- `monitor:error` -> `{ message: String }`
- `monitor:catalog_updated` -> `{}`
- `monitor:stopped` -> `{}`
- `loot:icon_progress` -> `{ done: usize, total: usize, downloaded: usize, stage: String }`
- `builds:catalog_progress` -> `{ done: usize, total: usize }`
- `updater:progress` -> `{ downloaded: u64, total: u64 }`

---

## 3. Frontend Architecture (`rust-tauri/src/`)

### 3.1 Tech Stack & Visual Theme
- **Stack:** Vite 6 + React 19 + TypeScript 5 + CSS Variables (no heavy UI library bloat; clean custom components matching the exact PySide6 Twilight Slate & Velvet Charcoal design system).
- **Color Palette (`src/styles/theme.css` — exact match to `ui_helpers.py::UI_COLORS`):**
  - Surfaces: `--bg-app: #151923`, `--bg-rail: #0d1017`, `--bg-surface: #1b202d`, `--bg-surface-alt: #222838`, `--bg-card: #1d2331`, `--bg-card-hover: #242b3c`, `--bg-input: #11151f`, `--bg-selected: #263047`
  - Borders: `--border: #2c3448`, `--border-subtle: #222838`, `--border-strong: #3e4964`
  - Text: `--text-primary: #f1f3f8`, `--text-secondary: #a5b0c7`, `--text-muted: #74809b`, `--text-disabled: #4c566e`
  - Accents: `--copper: #e5a96b` (signature brand), `--green: #56c596`, `--amber: #e8b86d`, `--blue: #7aa2f7`, `--red: #e06c75`, `--purple: #b392f0`
  - Rarity colors: `DEFAULT #E5E7EB`, `NEWBIE #4ADE80`, `STALKER #5B9BFF`, `VETERAN #D273FF`, `MASTER #FF5252`, `LEGEND #FFD43B`
- **Typography:** `'Inter', 'Segoe UI', system-ui, sans-serif`; numeric columns & prices use `font-variant-numeric: tabular-nums` and `'JetBrains Mono', 'Consolas', monospace`.

### 3.2 Frontend Directory Layout & Worker Slices

```
rust-tauri/src/
├── main.tsx                        [Frontend Core]
├── App.tsx                         [Frontend Core] - NavRail, Header, Tab Router, Global Modals, Snowfall
├── types.ts                        [Frontend Core] - Exact TS interfaces mirroring Rust DTOs
├── api.ts                          [Frontend Core] - Typed Tauri invoke() & listen() wrappers
├── styles/
│   └── theme.css                   [Frontend Core] - UI_COLORS tokens, scrollbars, pill/card/table styles
├── components/
│   ├── NavRail.tsx                 [Frontend Core] - 6 tabs + Snowfall + Updater button
│   ├── HeaderBar.tsx               [Frontend Core] - Title, KPI pills, API/Drawer triggers
│   ├── ItemIcon.tsx                [Frontend Core] - Loads icon://localhost/{id}.png with crystal SVG fallback
│   ├── ApiSettingsModal.tsx        [Frontend Core] - Mode, Region, Speed, Credentials, Test Connection
│   ├── UpdaterModal.tsx            [Frontend Core] - Release checker, Changelog viewer, Progress & Install
│   ├── SnowfallOverlay.tsx         [Frontend Core] - Lightweight requestAnimationFrame canvas snow
│   └── PriceChart.tsx              [Frontend Core] - Interactive SVG/Canvas scatter+line chart with zoom & tooltips
└── pages/
    ├── MonitorPage.tsx             [Frontend Slice 1] - Virtualized deals feed, filters, OrderBook & Categories/Watchlist drawers
    ├── MarketPage.tsx              [Frontend Slice 1] - Catalog tree, live order book, PriceChart, KPI cards, auto-refresh
    ├── BuyoutPage.tsx              [Frontend Slice 2] - Saved lists, bulk parser, rounding/margin controls, chat/PM copy
    ├── BuildsPage.tsx              [Frontend Slice 2] - Container/6-slot artifacts/armor/buffs, EHP stats, A/B comparison, pricing
    ├── PlayerPage.tsx              [Frontend Slice 3] - Search/regions/bookmarks, Overview KPIs, categorized stats, Clan & tenure
    └── LootPage.tsx                [Frontend Slice 3] - Drag/drop/paste canvas + ROI + overlays, local/vision recog, table, KPI summary
```

---

## 4. Dual-Launcher Design (`run.bat`)

To allow seamless side-by-side usage and gradual rollout without breaking the existing Python workflow:

1. **Interactive Menu (default when double-clicking `run.bat` with no arguments):**
   ```bat
   @echo off
   chcp 65001 >nul
   cd /d "%~dp0"

   if /I "%~1"=="--python" goto run_python
   if /I "%~1"=="--rust" goto run_rust

   echo ========================================
   echo   STALZONE Auction Monitor Launcher
   echo ========================================
   echo   [1] Rust + Tauri v2 (Fast Native UI)
   echo   [2] Python + PySide6 (Classic)
   echo ========================================
   choice /C 12 /N /M "Select version [1/2]: "
   if errorlevel 2 goto run_python
   if errorlevel 1 goto run_rust

   :run_rust
   set "STALZONE_BASE_DIR=%~dp0"
   if exist "rust-tauri\src-tauri\target\release\stalzone-auction-monitor.exe" (
       start "" "rust-tauri\src-tauri\target\release\stalzone-auction-monitor.exe"
       exit /b 0
   )
   if exist "rust-tauri\src-tauri\target\debug\stalzone-auction-monitor.exe" (
       start "" "rust-tauri\src-tauri\target\debug\stalzone-auction-monitor.exe"
       exit /b 0
   )
   echo Rust binary not built yet. Starting Tauri dev server...
   pushd rust-tauri
   npm run tauri dev
   popd
   if errorlevel 1 pause
   exit /b %errorlevel%

   :run_python
   python main.py %*
   if errorlevel 1 pause
   exit /b %errorlevel%
   ```
2. **Zero Impact on Python:** `python main.py` and `run.bat --python` remain 100% functional. `STALZONE_BASE_DIR` tells the Rust binary where `data/` and `assets/` live when launched from `target/release/` or `target/debug/`.

---

## 5. Critical Invariants & Rust `#[cfg(test)]` Verification Matrix

Every Rust slice MUST include `#[cfg(test)]` unit tests replicating the behavioral invariants verified by the existing Python test suite (`test_monitor.py`, `test_buyout.py`, `test_builds.py`, `test_player.py`, `test_loot.py`):

### Slice A (`rust-core`) Tests
- **Catalog (`catalog.rs`):** Untradable states (`PERSONAL_ON_GET`, etc.) & `KNOWN_NON_AUCTION_IDS` excluded; `medicine -> supply` & `weapon_modules -> attachment` aliases; `BUILTIN_EXTRA_ITEMS` (`dm6l2` Protoartifact, Season Pass `g49mp`/`zz02n`/`5l6n0`/`4q5nn`) present with Russian/English alias search; prefix matches ranked before substring matches; subcategory tree & `items_by_categories` per-item overrides; rarity hex/quality resolution for artefacts vs gear vs misc.
- **Config (`config.rs`):** Secrets stripped from `data/config.json` and persisted only in `credentials.json`; legacy secret migration; env var overrides; clamping of `commission_pct`, `min_profit_pct`, `cycle_delay_sec`, `loot_min_confidence`, `loot_index_version` upgrade `< 2 -> 2`; unknown JSON keys preserved on round-trip.
- **API Client (`api_client.rs`):** Token bucket pacing & cooldown expiry grants 1 probe token without burst accumulation; 429 backoff halves `target_rps`; header-driven `sustainable_rps` cap; single-flight in-flight deduplication coalesces concurrent identical GETs; 401 triggers single OAuth refresh in `prod` mode; 404/403 privacy error classification; transient network retry.
- **Updater (`updater.rs`):** `parse_version` & `is_newer_version` (`v2.4.1` vs `2.4.10`, `1.2` vs `1.2.0`); `select_windows_asset` prefers `STALZONE-Auction-Monitor.exe`; `parse_releases_payload` filters drafts/prereleases and sorts newest-first.

### Slice B (`rust-market`) Tests
- **Analyzer (`analyzer.rs`):** Tier isolation (`(qlt, ptn)` never leaks across qualities/upgrades); wash-trade filtering & anomaly cleaning; active order-book ceiling capping; expired lot filtering; crash capping; `format_roll_pct` Gaussian mapping (1..99); `compute_reliability_score` thresholds (`Смело`/`Осторожно`/`Риск`) & `build_deal_reason`; `build_order_book` separates bid-only vs buyout lots; `DiskCache` v2 namespacing (`{mode}:{region}:{item_id}`), compaction, dirty flags, `non_auction.json` tradable backfill; `merge_history_prices` deduplication & chronological sort; `cluster_chart_points` bucket selection.
- **Monitor (`monitor.rs`):** Lazy history fetch (zero history calls when no lots); dead item skip & non-auction exclusion; tiering & cheap-item skip; stagnation smart-skip; paginated lots & `dm6l2` deep quality scan; no cache poisoning on API errors; watchlist & active-deal queue prioritization.
- **Buyout Engine (`buyout_engine.rs`):** `floor_round_price` always rounds DOWN; `format_chat_price` (`к`/`кк`); stack-aware pricing skips dust bait undercuts while keeping wholesale stacks; artefact & protoartifact tier filtering; `from_auction` vs `net_profit` margin math with commission & per-item overrides; `parse_bulk_text` handles trailing & leading quantities + quality/upgrade tokens; chat/PM formatters & JSON persistence.

### Slice C (`rust-domain`) Tests
- **Build Catalog & Engine (`build_catalog.rs`, `build_engine.rs`):** Parsing EXBO item JSONs & cache round-trip; EHP, vitality, bullet_res, heal_per_sec, armor upgrade scaling (`0.022 * level`), container `inner_protection` & `effectiveness`, natural withdrawal & active debuffs, build A/B comparison diffs; corrupted build isolation on `builds.json` load.
- **Player Engine (`player_engine.rs`):** Official EXBO `stats.json` Russian localization & category assignment; private/empty profile handling; zero-division safety (0 deaths, 0 shots); clan info, member list & clan tenure history tracking; recent players (max 10) & bookmarks persistence.

### Slice D (`rust-loot`) Tests
- **Loot Catalog (`loot_catalog.rs`):** Full listing parsing (personal + non-auctionable kept); `is_open_world_loot` filters cosmetics/furniture; `KNOWN_FENCE_PRICES`, `BUYOUT_TABLE_PRICES` (81 items), `BUYOUT_TABLE_QLT_PRICES` (`dm6l2`); `VendorPriceCache` precedence (user override > cache > known fence).
- **Loot Recognizer (`loot_recognizer.rs`):** Pure-Rust `.npz` reader/writer round-trip AND direct load of existing `data/loot_icon_index.npz` (verifying 2790 items, `(2790, 48, 48, 3)` shape, unpacked bitmasks); synthetic inventory grid detection (including 8×7 multi-res without harmonic merging); patch matching accuracy on synthetic slots; rarity HSV hue detection; digit quantity reading.
- **Loot Valuator (`loot_valuator.rs`):** Channel selection (`auction` vs `fence` vs `personal` vs `unknown`) including low-demand fence fallback; `compute_auction_unit_price` (0.55× median guard & upgraded non-artefact `sales_24h` fallback); `summarize_loot` totals, weight, commission, and auction gain vs fence.
