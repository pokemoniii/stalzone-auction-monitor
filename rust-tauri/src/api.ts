/**
 * Typed Tauri v2 invoke() and listen() wrappers mirroring commands.rs (ARCHITECTURE.md §2.7).
 */

import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import type {
  BuildCalcResponse,
  BuildConfig,
  BuildPricesResponse,
  BuildsCatalogProgressEvent,
  BuildsStateDto,
  BuyoutCalcResponse,
  BuyoutItem,
  BuyoutList,
  CatalogSummaryDto,
  CategoryNodeDto,
  HideoutPrefs,
  HideoutProgressEvent,
  HideoutStateDto,
  InitialStateDto,
  ItemInfo,
  LootEntry,
  LootIconProgressEvent,
  LootItemInfo,
  LootStateDto,
  MarketItemResponse,
  MonitorConfig,
  MonitorDealsEvent,
  MonitorMessageEvent,
  MonitorProgressEvent,
  MonitorSnapshotDto,
  OrderBookResponse,
  PlayerProfile,
  RecentPlayerEntry,
  RecognizeLootResponse,
  TestConnectionResult,
  UpdateCheckResult,
  UpdaterProgressEvent,
  ValuateLootResponse,
} from "./types";

/** Custom Tauri URI scheme served by the Rust IconLoader protocol handler. */
export function itemIconUrl(itemId: string): string {
  return `http://stalzone-icon.localhost/${encodeURIComponent(itemId)}.png`;
}

/** Detect whether we are running inside a Tauri WebView. */
export function isTauriEnv(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

// =============================================================================
// Core / Config Commands
// =============================================================================

export const getInitialState = (): Promise<InitialStateDto> =>
  invoke<InitialStateDto>("get_initial_state");

export const saveConfig = (config: MonitorConfig): Promise<MonitorConfig> =>
  invoke<MonitorConfig>("save_config", { config });

export const testApiConnection = (params: {
  mode: string;
  region: string;
  client_id: string;
  client_secret: string;
  bearer_token: string;
}): Promise<TestConnectionResult> =>
  invoke<TestConnectionResult>("test_api_connection", params);

export const refreshCatalog = (force: boolean): Promise<CatalogSummaryDto> =>
  invoke<CatalogSummaryDto>("refresh_catalog", { force });

export const searchCatalog = (
  query: string,
  limit?: number
): Promise<ItemInfo[]> =>
  invoke<ItemInfo[]>("search_catalog", { query, limit: limit ?? null });

export const getCategoryTree = (): Promise<CategoryNodeDto[]> =>
  invoke<CategoryNodeDto[]>("get_category_tree");

// =============================================================================
// Monitor Commands
// =============================================================================

export const startMonitor = (): Promise<void> => invoke<void>("start_monitor");

export const stopMonitor = (): Promise<void> => invoke<void>("stop_monitor");

export const clearDeadCache = (): Promise<number> =>
  invoke<number>("clear_dead_cache");

export const clearMonitorDeals = (): Promise<void> =>
  invoke<void>("clear_monitor_deals");

export const getMonitorSnapshot = (): Promise<MonitorSnapshotDto> =>
  invoke<MonitorSnapshotDto>("get_monitor_snapshot");

export const getDealOrderBook = (
  itemId: string,
  tier: [number, number]
): Promise<OrderBookResponse> =>
  invoke<OrderBookResponse>("get_deal_order_book", {
    item_id: itemId,
    tier,
  });

// =============================================================================
// Market Commands
// =============================================================================

export const fetchMarketItem = (params: {
  itemId: string;
  forceHistory?: boolean;
  deep?: boolean;
  timeframe?: string;
  hideOutliers?: boolean;
  cluster?: boolean;
  plotWidth?: number;
}): Promise<MarketItemResponse> =>
  invoke<MarketItemResponse>("fetch_market_item", {
    item_id: params.itemId,
    force_history: params.forceHistory ?? false,
    deep: params.deep ?? false,
    timeframe: params.timeframe ?? "7d",
    hide_outliers: params.hideOutliers ?? true,
    cluster: params.cluster ?? true,
    plot_width: params.plotWidth ?? 800,
  });

// =============================================================================
// Buyout Commands
// =============================================================================

export const getBuyoutLists = (): Promise<BuyoutList[]> =>
  invoke<BuyoutList[]>("get_buyout_lists");

export const saveBuyoutLists = (lists: BuyoutList[]): Promise<void> =>
  invoke<void>("save_buyout_lists", { lists });

export const parseBuyoutBulkText = (text: string): Promise<BuyoutItem[]> =>
  invoke<BuyoutItem[]>("parse_buyout_bulk_text", { text });

export const recalcBuyoutList = (
  list: BuyoutList,
  commissionPct: number
): Promise<BuyoutCalcResponse> =>
  invoke<BuyoutCalcResponse>("recalc_buyout_list", {
    list,
    commission_pct: commissionPct,
  });

export const fetchBuyoutPrices = (
  list: BuyoutList,
  commissionPct: number,
  forceRefresh = false
): Promise<BuyoutCalcResponse> =>
  invoke<BuyoutCalcResponse>("fetch_buyout_prices", {
    list,
    commission_pct: commissionPct,
    force_refresh: forceRefresh,
  });

// =============================================================================
// Builds Commands
// =============================================================================

export const getBuildsState = (): Promise<BuildsStateDto> =>
  invoke<BuildsStateDto>("get_builds_state");

export const syncBuildCatalog = (force = false): Promise<BuildsStateDto> =>
  invoke<BuildsStateDto>("sync_build_catalog", { force });

export const searchBuildItems = (
  kind: string,
  query: string
): Promise<unknown> => invoke<unknown>("search_build_items", { kind, query });

export const calculateBuild = (
  build: BuildConfig,
  compareTo?: BuildConfig | null
): Promise<BuildCalcResponse> =>
  invoke<BuildCalcResponse>("calculate_build", {
    build,
    compare_to: compareTo ?? null,
  });

export const saveBuilds = (builds: BuildConfig[]): Promise<void> =>
  invoke<void>("save_builds", { builds });

export const fetchBuildPrices = (
  build: BuildConfig
): Promise<BuildPricesResponse> =>
  invoke<BuildPricesResponse>("fetch_build_prices", { build });

// =============================================================================
// Player Commands
// =============================================================================

export const fetchPlayerProfile = (
  region: string,
  nickname: string
): Promise<PlayerProfile> =>
  invoke<PlayerProfile>("fetch_player_profile", { region, nickname });

export const getRecentPlayers = (): Promise<RecentPlayerEntry[]> =>
  invoke<RecentPlayerEntry[]>("get_recent_players");

export const togglePlayerBookmark = (
  region: string,
  nickname: string
): Promise<RecentPlayerEntry[]> =>
  invoke<RecentPlayerEntry[]>("toggle_player_bookmark", { region, nickname });

export const removeRecentPlayer = (
  region: string,
  nickname: string
): Promise<RecentPlayerEntry[]> =>
  invoke<RecentPlayerEntry[]>("remove_recent_player", { region, nickname });

// =============================================================================
// Loot Commands
// =============================================================================

export const getLootState = (): Promise<LootStateDto> =>
  invoke<LootStateDto>("get_loot_state");

export const recognizeLootImage = (
  imageBase64: string,
  roi?: [number, number, number, number] | null,
  useVision = false
): Promise<RecognizeLootResponse> =>
  invoke<RecognizeLootResponse>("recognize_loot_image", {
    image_base64: imageBase64,
    roi: roi ?? null,
    use_vision: useVision,
  });

export const valuateLootEntries = (
  entries: LootEntry[],
  forceRefresh = false
): Promise<ValuateLootResponse> =>
  invoke<ValuateLootResponse>("valuate_loot_entries", {
    entries,
    force_refresh: forceRefresh,
  });

export const setUserVendorPrice = (
  itemId: string,
  price: number | null
): Promise<void> =>
  invoke<void>("set_user_vendor_price", { item_id: itemId, price });

export const searchLootCatalog = (
  query: string,
  limit?: number
): Promise<LootItemInfo[]> =>
  invoke<LootItemInfo[]>("search_loot_catalog", {
    query,
    limit: limit ?? null,
  });

export const downloadLootIcons = (rebuildIndex = true): Promise<void> =>
  invoke<void>("download_loot_icons", { rebuild_index: rebuildIndex });

// =============================================================================
// Updater Commands
// =============================================================================

export const checkUpdates = (): Promise<UpdateCheckResult> =>
  invoke<UpdateCheckResult>("check_updates");

export const getLocalChangelog = (): Promise<string> =>
  invoke<string>("get_local_changelog");

export const downloadAndApplyUpdate = (
  assetUrl: string,
  assetSize?: number | null
): Promise<void> =>
  invoke<void>("download_and_apply_update", {
    asset_url: assetUrl,
    asset_size: assetSize ?? null,
  });

// =============================================================================
// Hideout Craft Profit Monitor Commands
// =============================================================================

export const getHideoutState = (batch = 1): Promise<HideoutStateDto> =>
  invoke<HideoutStateDto>("get_hideout_state", { batch });

export const saveHideoutPrefs = (
  prefs: HideoutPrefs,
  batch = 1
): Promise<HideoutStateDto> =>
  invoke<HideoutStateDto>("save_hideout_prefs", { prefs, batch });

export const recalcHideout = (batch = 1): Promise<HideoutStateDto> =>
  invoke<HideoutStateDto>("recalc_hideout", { batch });

export const fetchHideoutPrices = (
  recipeIds: string[],
  options?: {
    forceRefresh?: boolean;
    useRecursiveCraft?: boolean;
    batch?: number;
  }
): Promise<HideoutStateDto> =>
  invoke<HideoutStateDto>("fetch_hideout_prices", {
    recipe_ids: recipeIds,
    force_refresh: options?.forceRefresh ?? true,
    use_recursive_craft: options?.useRecursiveCraft ?? true,
    batch: options?.batch ?? 1,
  });

export const stopHideoutScan = (): Promise<void> =>
  invoke<void>("stop_hideout_scan");

export const reloadHideoutRecipes = (batch = 1): Promise<HideoutStateDto> =>
  invoke<HideoutStateDto>("reload_hideout_recipes", { batch });

// =============================================================================
// Typed Event Listeners
// =============================================================================

export const onMonitorDeals = (
  handler: (payload: MonitorDealsEvent) => void
): Promise<UnlistenFn> =>
  listen<MonitorDealsEvent>("monitor:deals", (e) => handler(e.payload));

export const onMonitorProgress = (
  handler: (payload: MonitorProgressEvent) => void
): Promise<UnlistenFn> =>
  listen<MonitorProgressEvent>("monitor:progress", (e) => handler(e.payload));

export const onMonitorStatus = (
  handler: (payload: MonitorMessageEvent) => void
): Promise<UnlistenFn> =>
  listen<MonitorMessageEvent>("monitor:status", (e) => handler(e.payload));

export const onMonitorError = (
  handler: (payload: MonitorMessageEvent) => void
): Promise<UnlistenFn> =>
  listen<MonitorMessageEvent>("monitor:error", (e) => handler(e.payload));

export const onMonitorCatalogUpdated = (
  handler: () => void
): Promise<UnlistenFn> =>
  listen<Record<string, never>>("monitor:catalog_updated", () => handler());

export const onMonitorStopped = (handler: () => void): Promise<UnlistenFn> =>
  listen<Record<string, never>>("monitor:stopped", () => handler());

export const onLootIconProgress = (
  handler: (payload: LootIconProgressEvent) => void
): Promise<UnlistenFn> =>
  listen<LootIconProgressEvent>("loot:icon_progress", (e) => handler(e.payload));

export const onBuildsCatalogProgress = (
  handler: (payload: BuildsCatalogProgressEvent) => void
): Promise<UnlistenFn> =>
  listen<BuildsCatalogProgressEvent>("builds:catalog_progress", (e) =>
    handler(e.payload)
  );

export const onUpdaterProgress = (
  handler: (payload: UpdaterProgressEvent) => void
): Promise<UnlistenFn> =>
  listen<UpdaterProgressEvent>("updater:progress", (e) => handler(e.payload));

export const onHideoutProgress = (
  handler: (payload: HideoutProgressEvent) => void
): Promise<UnlistenFn> =>
  listen<HideoutProgressEvent>("hideout:progress", (e) => handler(e.payload));

export const pickCustomSoundFile = (): Promise<string | null> =>
  invoke("pick_custom_sound_file");

export const readAudioDataUrl = (path: string): Promise<string> =>
  invoke("read_audio_data_url", { path });

// =============================================================================
// Small Formatting Helpers
// =============================================================================

export function fmtRub(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return "—";
  return Math.round(val)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

export function fmtCompactRub(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return "—";
  const abs = Math.abs(val);
  if (abs >= 1_000_000_000) return `${(val / 1_000_000_000).toFixed(2)} млрд`;
  if (abs >= 1_000_000) return `${(val / 1_000_000).toFixed(2)} млн`;
  if (abs >= 1_000) return `${(val / 1_000).toFixed(abs >= 100_000 ? 0 : 1)}к`;
  return Math.round(val).toString();
}
