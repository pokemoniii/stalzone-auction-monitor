/**
 * TypeScript DTOs mirroring Rust Tauri backend types (ARCHITECTURE.md §2.7).
 */

export type TabId = "monitor" | "market" | "loot" | "builds" | "buyout" | "player" | "hideout";
export type ApiMode = "demo" | "prod";
export type Region = "ru" | "eu" | "na" | "sea";
export type SpeedPreset = "careful" | "fast" | "auto_max";
export type Timeframe = "24h" | "3d" | "7d" | "30d" | "all";
export type RarityKey =
  | "DEFAULT"
  | "RANK_NEWBIE"
  | "RANK_STALKER"
  | "RANK_VETERAN"
  | "RANK_MASTER"
  | "RANK_LEGEND";

export interface MonitorConfig {
  mode: ApiMode | string;
  region: Region | string;
  speed: SpeedPreset | string;
  commission_pct: number;
  min_profit_pct: number;
  min_profit_total: number;
  cycle_delay_sec: number;
  sound_enabled: boolean;
  sound_preset?: string;
  sound_custom_path?: string;
  show_common_artefacts: boolean;
  allowed_qualities: number[];
  min_upgrade_level: number;
  max_upgrade_level: number;
  allowed_upgrades: number[] | null;
  selected_categories: string[];
  category_selected_items: Record<string, string[]>;
  watchlist: Record<string, number | null>;
  client_id: string;
  client_secret: string;
  bearer_token: string;
  min_reliability: number;
  snow_enabled: boolean;
  loot_engine: "local" | "vision" | string;
  loot_min_confidence: number;
  loot_index_version: number;
  loot_vision_provider: "gemini" | "openai" | string;
  loot_vision_model: string;
  loot_vision_base_url: string;
  loot_vision_api_key: string;
  [key: string]: unknown;
}

export interface ItemInfo {
  id: string;
  name_ru: string;
  name_en?: string;
  category: string;
  category_ru: string;
  subcategory?: string;
  subcategory_ru?: string;
  color?: string;
  rarity?: string;
  rank?: string;
  quality?: number;
  is_artefact?: boolean;
  is_gear?: boolean;
  is_tradable?: boolean;
  icon_path?: string | null;
  aliases?: string[];
  [key: string]: unknown;
}

export interface CategoryNodeDto {
  key: string;
  name_ru: string;
  count: number;
  subcategories: CategorySubNodeDto[];
}

export interface CategorySubNodeDto {
  key: string;
  name_ru: string;
  count: number;
  items?: ItemInfo[];
}

export interface CatalogSummaryDto {
  total_items: number;
  tradable_items?: number;
  excluded_count?: number;
  source?: string;
  updated_at?: string | null;
  categories?: Record<string, number>;
}

export interface InitialStateDto {
  config: MonitorConfig;
  version: string;
  catalog_summary: CatalogSummaryDto;
  category_tree: CategoryNodeDto[];
  is_running: boolean;
}

export interface TestConnectionResult {
  ok: boolean;
  message: string;
}

export interface ScanMetrics {
  scanned: number;
  total: number;
  items_per_sec: number;
  eta_sec: number;
  cycle_num: number;
  cycle_elapsed_sec: number;
  cache_hit_pct: number;
  skipped_dead: number;
  skipped_cold: number;
  skipped_cheap: number;
  skipped_filter: number;
  api_requests?: number;
  coalesced_requests?: number;
  [key: string]: unknown;
}

export interface DealResult {
  lot_key: string;
  item_id: string;
  item_name: string;
  display_name: string;
  category: string;
  category_ru: string;
  rarity?: string;
  rarity_hex?: string;
  tier: [number, number];
  is_tiered?: boolean;
  quality: number;
  upgrade_level: number;
  variant_str?: string;
  amount: number;
  buyout_price: number;
  unit_price: number;
  ref_unit_price: number;
  expected_sell_unit: number;
  expected_sell_total: number;
  net_sell_total?: number;
  profit_unit: number;
  profit_total: number;
  profit_pct: number;
  commission_pct: number;
  reliability_score: number;
  reliability_label: string;
  reason?: string;
  sales_24h: number | null;
  sales_24h_tier?: number | null;
  sales_24h_capped?: boolean;
  sales_72h?: number | null;
  end_time_iso?: string;
  end_time_str?: string;
  start_time_iso?: string;
  first_seen_ts?: number;
  found_at?: string;
  is_watchlist?: boolean;
  roll_pct?: number | null;
  depth_ratio?: number | null;
  spread_pct?: number | null;
  [key: string]: unknown;
}

export interface MonitorSnapshotDto {
  deals: DealResult[];
  metrics: ScanMetrics;
  is_running: boolean;
}

export interface OrderBookEntry {
  price: number;
  unit_price: number;
  amount: number;
  end_time_iso?: string;
  end_time_str?: string;
  is_bid_only?: boolean;
  bid_price?: number | null;
  tier?: [number, number];
  quality?: number;
  upgrade_level?: number;
  variant_str?: string;
  roll_pct?: number | null;
  depth_ratio?: number;
  is_deal?: boolean;
  [key: string]: unknown;
}

export interface OrderBookSummary {
  total_lots: number;
  buyout_lots: number;
  bid_only_lots: number;
  total_amount: number;
  min_unit: number | null;
  second_unit: number | null;
  spread_abs: number | null;
  spread_pct: number | null;
  ceiling_unit: number | null;
  [key: string]: unknown;
}

export interface SaleRecord {
  ts?: number;
  time_iso?: string;
  time_str?: string;
  time_ago?: string;
  price: number;
  unit_price: number;
  amount: number;
  tier: [number, number];
  quality?: number;
  upgrade_level?: number;
  variant_str?: string;
  roll_pct?: number | null;
  is_outlier?: boolean;
  [key: string]: unknown;
}

export interface TierSummaryRow {
  tier: [number, number];
  label: string;
  count: number;
  median: number;
  p25: number;
  p75: number;
  min: number;
  max: number;
  sales_24h: number;
  sales_72h: number;
  [key: string]: unknown;
}

export interface MarketCardSummary {
  median: number | null;
  p25: number | null;
  p75: number | null;
  min: number | null;
  max: number | null;
  mean?: number | null;
  sales_count: number;
  sales_24h: number;
  sales_72h: number;
  volatility_pct: number | null;
  outliers_hidden: number;
  [key: string]: unknown;
}

export interface ChartCluster {
  ts: number;
  t_min: number;
  t_max: number;
  unit_price: number;
  min_unit: number;
  max_unit: number;
  sales_count: number;
  total_amount: number;
  total_price: number;
  dominant_qlt: number;
  variants_summary: string;
  sample_record?: SaleRecord;
}

export interface ItemAnalytics {
  sales: SaleRecord[];
  tiers: TierSummaryRow[];
  summary: MarketCardSummary;
  timeframe: Timeframe | string;
  outliers_hidden: number;
  is_artefact?: boolean;
  [key: string]: unknown;
}

export interface OrderBookResponse {
  entries: OrderBookEntry[];
  summary: OrderBookSummary;
  history: SaleRecord[];
}

export interface MarketItemResponse {
  order_book: OrderBookEntry[];
  summary: OrderBookSummary;
  analytics: ItemAnalytics;
  clusters: ChartCluster[];
}

// =============================================================================
// Buyout DTOs
// =============================================================================

export interface BuyoutItem {
  id?: string;
  item_id: string;
  name: string;
  display_name?: string;
  quantity: number;
  quality?: number | null;
  upgrade_level?: number | null;
  market_unit?: number | null;
  ref_unit?: number | null;
  manual_ref_unit?: number | null;
  discount_pct?: number | null;
  discount_override_pct?: number | null;
  buyout_unit?: number | null;
  buyout_total?: number | null;
  profit_unit?: number | null;
  profit_total?: number | null;
  profit_pct?: number | null;
  sales_24h?: number | null;
  note?: string;
  [key: string]: unknown;
}

export interface BuyoutList {
  id: string;
  name: string;
  margin_mode: "from_auction" | "net_profit" | string;
  default_discount_pct: number;
  rounding_mode: "auto" | "none" | "100" | "500" | "1000" | "5000" | "10000" | string;
  chat_prefix?: string;
  chat_suffix?: string;
  compact_chat?: boolean;
  items: BuyoutItem[];
  updated_at?: string;
  [key: string]: unknown;
}

export interface BuyoutSummary {
  total_items: number;
  total_qty: number;
  total_buyout: number;
  total_market_value: number;
  total_sell_net?: number;
  total_net_profit: number;
  avg_margin_pct: number;
  [key: string]: unknown;
}

export interface BuyoutCalcResponse {
  list: BuyoutList;
  summary: BuyoutSummary;
  chat_spam: string;
  pm_offer: string;
}

// =============================================================================
// Builds DTOs
// =============================================================================

export interface ExtraStatBonus {
  stat_key: string;
  value: number;
}

export interface ArtifactSlot {
  item_id: string | null;
  name?: string;
  quality: number;
  percent: number;
  upgrade: number;
  extra_stats: ExtraStatBonus[];
}

export interface BuildConfig {
  id: string;
  name: string;
  container_id: string | null;
  container_name?: string;
  armor_id: string | null;
  armor_name?: string;
  armor_upgrade: number;
  artifacts: ArtifactSlot[];
  buff_ids: string[];
  notes?: string;
  updated_at?: string;
  [key: string]: unknown;
}

export interface BuildStatsResult {
  ehp: number;
  vitality_pct: number;
  bullet_res: number;
  heal_per_sec: number;
  stopping_protection: number;
  move_speed: number;
  total_weight: number;
  max_weight?: number;
  stats: Record<string, number>;
  active_debuffs: Record<string, number>;
  [key: string]: unknown;
}

export interface BuildCalcResponse {
  stats: BuildStatsResult;
  compare_stats: BuildStatsResult | null;
  diffs: Record<string, number> | null;
}

export interface BuildsStateDto {
  catalog_ready: boolean;
  counts: Record<string, number>;
  builds: BuildConfig[];
}

export interface BuildSlotPrice {
  slot_index: number;
  item_id: string | null;
  name?: string;
  min_buyout: number | null;
  lots_count: number;
}

export interface BuildPricesResponse {
  slots: BuildSlotPrice[];
  total_cost: number;
  missing_count: number;
}

// =============================================================================
// Player DTOs
// =============================================================================

export interface StatEntry {
  id: string;
  name_ru: string;
  category: "hidden" | "pvp" | "pve" | "survival" | "economy" | "modes" | string;
  value: number | string | null;
  formatted: string;
  unit?: string;
}

export interface ClanInfo {
  id: string;
  name: string;
  tag: string;
  level?: number;
  level_points?: number;
  member_count?: number;
  alliance?: string;
  alliance_ru?: string;
  alliance_color?: string;
  leader?: string;
  registration_time?: string;
  description?: string;
  [key: string]: unknown;
}

export interface ClanMember {
  name: string;
  rank?: string;
  rank_ru?: string;
  join_time?: string;
  [key: string]: unknown;
}

export interface ClanMembership {
  clan_id?: string;
  clan_name: string;
  clan_tag?: string;
  first_seen: string;
  last_seen: string;
  left_at?: string | null;
  [key: string]: unknown;
}

export interface PlayerProfile {
  region: string;
  name: string;
  uuid?: string;
  alliance?: string;
  alliance_ru?: string;
  alliance_color?: string;
  status?: string;
  last_login?: string | null;
  displayed_achievements?: string[];
  stats: StatEntry[];
  overview: Record<string, string | number | null>;
  clan: ClanInfo | null;
  clan_members: ClanMember[];
  clan_history: ClanMembership[];
  is_private?: boolean;
  [key: string]: unknown;
}

export interface RecentPlayerEntry {
  region: string;
  name: string;
  bookmarked: boolean;
  alliance?: string;
  alliance_ru?: string;
  clan_tag?: string;
  last_checked?: string;
  [key: string]: unknown;
}

// =============================================================================
// Loot DTOs
// =============================================================================

export interface LootItemInfo {
  id: string;
  name_ru: string;
  name_en?: string;
  category?: string;
  category_ru?: string;
  rarity?: string;
  is_open_world?: boolean;
  is_personal?: boolean;
  is_auctionable?: boolean;
  vendor_price?: number | null;
  weight?: number | null;
  icon_path?: string | null;
  [key: string]: unknown;
}

export interface LootEntry {
  uid?: string;
  item_id: string | null;
  name: string;
  quantity: number;
  quality: number;
  upgrade_level?: number;
  confidence?: number;
  bbox?: [number, number, number, number] | null;
  sell_channel?: "auction" | "fence" | "personal" | "unknown" | string;
  auction_unit?: number | null;
  auction_net_unit?: number | null;
  vendor_unit?: number | null;
  chosen_unit?: number | null;
  chosen_total?: number | null;
  sales_24h?: number | null;
  sales_72h?: number | null;
  reason?: string;
  source?: string;
  [key: string]: unknown;
}

export interface LootSummary {
  total_entries: number;
  total_items: number;
  recognized_count: number;
  auction_total: number;
  fence_total: number;
  grand_total: number;
  total_weight?: number;
  [key: string]: unknown;
}

export interface LootStateDto {
  indexed_icons: number;
  total_open_world_icons: number;
  engine: string;
  min_confidence: number;
}

export interface RecognizeLootResponse {
  entries: LootEntry[];
  meta: Record<string, unknown>;
}

export interface ValuateLootResponse {
  entries: LootEntry[];
  summary: LootSummary;
  report: string;
}

// =============================================================================
// Updater DTOs
// =============================================================================

export interface ReleaseAsset {
  name: string;
  download_url: string;
  size: number;
}

export interface ReleaseInfo {
  tag_name: string;
  version: string;
  name: string;
  body: string;
  published_at: string;
  html_url?: string;
  assets?: ReleaseAsset[];
}

export interface UpdateCheckResult {
  current_version: string;
  latest_version?: string | null;
  has_update: boolean;
  release_name?: string;
  changelog?: string;
  release_url?: string;
  asset_name?: string | null;
  asset_url?: string | null;
  asset_size?: number | null;
  error?: string | null;
  latest?: ReleaseInfo | null;
  releases?: ReleaseInfo[];
  [key: string]: unknown;
}

// =============================================================================
// Tauri Event Payloads
// =============================================================================

export interface MonitorDealsEvent {
  deals: DealResult[];
  new_count: number;
}

export interface MonitorProgressEvent {
  scanned: number;
  total: number;
  metrics: ScanMetrics;
  rps: number;
  cooldown: number;
}

export interface MonitorMessageEvent {
  message: string;
}

export interface LootIconProgressEvent {
  done: number;
  total: number;
  downloaded: number;
  stage: string;
}

export interface BuildsCatalogProgressEvent {
  done: number;
  total: number;
}

export interface UpdaterProgressEvent {
  downloaded: number;
  total: number;
}

// =============================================================================
// Hideout Craft Profit Monitor DTOs
// =============================================================================

export interface HideoutRecipeComponent {
  item_id: string;
  amount: number;
  name_ru: string;
  icon_path: string;
  tradable: boolean;
  color: string;
}

export interface HideoutRecipe {
  recipe_id: string;
  bench: string;
  bench_ru: string;
  category_ru: string;
  subcategory_ru: string;
  result_id: string;
  result_amount: number;
  result_name_ru: string;
  result_icon_path: string;
  result_tradable: boolean;
  result_color: string;
  ingredients: HideoutRecipeComponent[];
  energy: number;
  perks: Record<string, number>;
  perks_text: string;
  features: string[];
}

export interface HideoutIngredientEval {
  item_id: string;
  name_ru: string;
  icon_path: string;
  tradable: boolean;
  amount: number;
  unit_price: number | null;
  total_cost: number | null;
  source: string;
  source_label: string;
  auction_unit: number | null;
  craft_unit: number | null;
  active_lots: number;
  active_units: number;
  sales_24h: number;
  insufficient_stock: boolean;
}

export interface HideoutRecipeEvaluation {
  recipe_id: string;
  batch: number;
  ingredients: HideoutIngredientEval[];
  ingredients_cost: number | null;
  energy_cost: number;
  total_cost: number | null;
  sell_unit_gross: number | null;
  sell_total_gross: number | null;
  sell_total_net: number | null;
  profit: number | null;
  roi_pct: number | null;
  profit_per_1k_energy: number | null;
  result_min_lot: number | null;
  result_median: number | null;
  result_active_lots: number;
  result_active_units: number;
  result_sales_24h: number;
  result_sales_72h: number;
  missing_ingredients: number;
  has_non_auction_ingredient: boolean;
  used_subcraft: boolean;
  verdict_key: string;
  verdict_label: string;
}

export interface HideoutPrefs {
  favorites: string[];
  manual_prices: Record<string, number>;
  energy_price_per_1k: number;
  sell_basis: string;
  buy_basis: string;
  use_recursive_craft: boolean;
  only_tradable: boolean;
  only_profitable: boolean;
  min_sales_24h: number;
  watch_interval_sec: number;
  watch_favorites_only: boolean;
}

export interface HideoutStateDto {
  recipes: HideoutRecipe[];
  categories_ru: string[];
  prefs: HideoutPrefs;
  evaluations: Record<string, HideoutRecipeEvaluation>;
  cached_items_count: number;
  last_scan_ts: number;
}

export interface HideoutProgressEvent {
  done: number;
  total: number;
}
