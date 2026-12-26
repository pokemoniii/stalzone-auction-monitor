use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use parking_lot::{Mutex, RwLock};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;

use crate::analyzer::{
    analyze_item_market, build_order_book, compact_lots, compute_liquidity_and_max_lot,
    deal_matches_filters, evaluate_lots, format_remaining_time, is_history_stale_or_empty,
    safe_i64, DiskCache,
};
use crate::api_client::{get_speed_preset, StalzoneApiClient};
use crate::catalog::{is_deep_qlt_scan_id, ItemCatalog};
use crate::config::MonitorConfig;
use crate::models::{
    parse_iso_dt, DealResult, ItemAnalytics, ItemInfo, OrderBookEntry, OrderBookSummary,
    SaleRecord, ScanMetrics,
};

pub const DEEP_QLT_MAX_LOTS: usize = 1200;
pub const DEEP_QLT_HISTORY_PAGES: usize = 3;
const LOTS_CACHE_TTL_SEC: f64 = 90.0;

fn unix_now_sec() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum MonitorEvent {
    Deals {
        deals: Vec<DealResult>,
        new_count: usize,
    },
    Progress {
        scanned: usize,
        total: usize,
        metrics: ScanMetrics,
        rps: f64,
        cooldown: f64,
    },
    Status {
        message: String,
    },
    Error {
        message: String,
    },
    CatalogUpdated {},
    Stopped {},
}

#[derive(Debug, Clone)]
pub struct CachedLots {
    pub ts: f64,
    pub total: usize,
    pub lots: Vec<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonitorSnapshotDto {
    pub deals: Vec<DealResult>,
    pub metrics: ScanMetrics,
    pub scanned: usize,
    pub total: usize,
    pub is_running: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrderBookResponse {
    pub entries: Vec<OrderBookEntry>,
    pub summary: OrderBookSummary,
    pub history: Vec<SaleRecord>,
}

pub type MonitorEventCallback = Arc<dyn Fn(MonitorEvent) + Send + Sync>;

pub fn build_scan_queue(
    catalog: &ItemCatalog,
    cfg: &MonitorConfig,
    hot_ids: &HashSet<String>,
    known_tradable_fn: impl Fn(&str, &str) -> bool,
) -> Vec<ItemInfo> {
    let mut base_items = catalog.items_by_categories(
        &cfg.selected_categories,
        (!cfg.category_selected_items.is_empty()).then_some(&cfg.category_selected_items),
    );
    let mut seen: HashSet<String> = base_items.iter().map(|i| i.item_id.clone()).collect();

    // Always include watchlist items even if outside selected categories
    for wl_id in cfg.watchlist.keys() {
        if !seen.contains(wl_id) {
            if let Some(it) = catalog.get(wl_id) {
                seen.insert(wl_id.clone());
                base_items.push(it);
            }
        }
    }

    let mut prio_hot = Vec::new();
    let mut prio_watch = Vec::new();
    let mut prio_tradable = Vec::new();
    let mut prio_rest = Vec::new();

    for it in base_items {
        if cfg.watchlist.contains_key(&it.item_id) {
            prio_watch.push(it);
        } else if hot_ids.contains(&it.item_id) {
            prio_hot.push(it);
        } else if known_tradable_fn(&cfg.region, &it.item_id) {
            prio_tradable.push(it);
        } else {
            prio_rest.push(it);
        }
    }

    let mut out = Vec::with_capacity(
        prio_watch.len() + prio_hot.len() + prio_tradable.len() + prio_rest.len(),
    );
    out.extend(prio_watch);
    out.extend(prio_hot);
    out.extend(prio_tradable);
    out.extend(prio_rest);
    out
}

pub fn should_fetch_history(
    lots: &[Value],
    cached_history: Option<&Vec<Value>>,
) -> bool {
    if lots.is_empty() {
        return false;
    }
    match cached_history {
        None => true,
        Some(h) if h.is_empty() => true,
        Some(_) => false,
    }
}

pub async fn fetch_lots_paginated(
    api: &Arc<StalzoneApiClient>,
    region: &str,
    item_id: &str,
    max_lots: usize,
    cancel: Option<&CancellationToken>,
) -> Result<(usize, Vec<Value>), crate::models::AppError> {
    let page_size = 200usize;
    if max_lots == 0 || cancel.map(|c| c.is_cancelled()).unwrap_or(false) {
        return Ok((0, Vec::new()));
    }

    // Fetch page 0 first to discover total count.
    let first_resp = api.get_lots(region, item_id, page_size, 0, cancel).await?;
    let first_lots = first_resp
        .get("lots")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let total = safe_i64(first_resp.get("total"), first_lots.len() as i64).max(0) as usize;
    let first_len = first_lots.len();

    let mut all = first_lots;
    if first_len < page_size || all.len() >= total || page_size >= max_lots {
        return Ok((total.max(all.len()), compact_lots(&all)));
    }

    // Fetch remaining pages concurrently; AdaptiveRateLimiter enforces safe global RPS.
    let target_end = total.min(max_lots);
    let mut offsets = Vec::new();
    let mut offset = page_size;
    while offset < target_end {
        offsets.push(offset);
        offset += page_size;
    }

    let mut pages_out: Vec<(usize, Vec<Value>)> = Vec::with_capacity(offsets.len());
    let mut join_set = tokio::task::JoinSet::new();
    for off in offsets {
        let api_c = api.clone();
        let reg = region.to_string();
        let iid = item_id.to_string();
        let tok = cancel.cloned();
        join_set.spawn(async move {
            if tok.as_ref().map(|c| c.is_cancelled()).unwrap_or(false) {
                return (off, Vec::new());
            }
            let resp = api_c
                .get_lots(&reg, &iid, page_size, off, tok.as_ref())
                .await;
            match resp {
                Ok(v) => {
                    let raw = v
                        .get("lots")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default();
                    (off, raw)
                }
                Err(_) => (off, Vec::new()),
            }
        });
    }
    while let Some(res) = join_set.join_next().await {
        if let Ok(pair) = res {
            pages_out.push(pair);
        }
    }
    pages_out.sort_unstable_by_key(|(off, _)| *off);
    for (_, lots) in pages_out {
        all.extend(lots);
    }

    Ok((total.max(all.len()), compact_lots(&all)))
}

pub fn sort_deals_newest_first(deals: &mut [DealResult]) {
    let key = |d: &DealResult| -> (f64, f64, f64) {
        let recency = parse_iso_dt(&d.start_time_iso)
            .map(|dt| dt.timestamp() as f64)
            .unwrap_or(d.first_seen_ts);
        (d.first_seen_ts, recency, d.profit_total)
    };
    deals.sort_by(|a, b| {
        let ka = key(a);
        let kb = key(b);
        kb.0.total_cmp(&ka.0)
            .then_with(|| kb.1.total_cmp(&ka.1))
            .then_with(|| kb.2.total_cmp(&ka.2))
    });
}

struct MonitorState {
    deals: Vec<DealResult>,
    deals_map: HashMap<String, DealResult>,
    seen_lot_keys: HashSet<String>,
    first_seen_ts: HashMap<String, f64>,
    hot_ids: HashSet<String>,
    metrics: ScanMetrics,
    scanned: usize,
    total: usize,
    lots_cache: HashMap<String, CachedLots>,
    item_lot_sig: HashMap<String, String>,
    item_unchanged_streak: HashMap<String, u32>,
    item_sales_24h: HashMap<String, i64>,
    item_max_val: HashMap<String, f64>,
}

impl Default for MonitorState {
    fn default() -> Self {
        Self {
            deals: Vec::new(),
            deals_map: HashMap::new(),
            seen_lot_keys: HashSet::new(),
            first_seen_ts: HashMap::new(),
            hot_ids: HashSet::new(),
            metrics: ScanMetrics::default(),
            scanned: 0,
            total: 0,
            lots_cache: HashMap::new(),
            item_lot_sig: HashMap::new(),
            item_unchanged_streak: HashMap::new(),
            item_sales_24h: HashMap::new(),
            item_max_val: HashMap::new(),
        }
    }
}

pub struct AuctionMonitor {
    catalog: Arc<ItemCatalog>,
    api: Arc<StalzoneApiClient>,
    cache: Arc<DiskCache>,
    live_config: RwLock<MonitorConfig>,
    state: Mutex<MonitorState>,
    running: AtomicBool,
    run_gen: std::sync::atomic::AtomicU64,
    cancel_token: Mutex<Option<CancellationToken>>,
    on_event: Mutex<Option<MonitorEventCallback>>,
}

impl AuctionMonitor {
    pub fn new(
        catalog: Arc<ItemCatalog>,
        api: Arc<StalzoneApiClient>,
        cache: Arc<DiskCache>,
        initial_config: MonitorConfig,
    ) -> Self {
        Self {
            catalog,
            api,
            cache,
            live_config: RwLock::new(initial_config),
            state: Mutex::new(MonitorState::default()),
            running: AtomicBool::new(false),
            run_gen: std::sync::atomic::AtomicU64::new(0),
            cancel_token: Mutex::new(None),
            on_event: Mutex::new(None),
        }
    }

    pub fn set_event_callback(&self, cb: MonitorEventCallback) {
        *self.on_event.lock() = Some(cb);
    }

    fn emit(&self, ev: MonitorEvent) {
        if let Some(cb) = self.on_event.lock().as_ref() {
            cb(ev);
        }
    }

    pub fn is_running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }

    pub fn update_config(&self, cfg: MonitorConfig) {
        self.api.configure(
            &cfg.mode,
            &cfg.client_id,
            &cfg.client_secret,
            &cfg.bearer_token,
            &cfg.speed,
        );
        *self.live_config.write() = cfg;
    }

    pub fn get_snapshot(&self) -> MonitorSnapshotDto {
        let st = self.state.lock();
        MonitorSnapshotDto {
            deals: st.deals.clone(),
            metrics: st.metrics.clone(),
            scanned: st.scanned,
            total: st.total,
            is_running: self.is_running(),
        }
    }

    pub fn get_cached_lots(&self, mode: &str, region: &str, item_id: &str) -> Option<CachedLots> {
        let key = DiskCache::ns_key(mode, region, item_id);
        let st = self.state.lock();
        let entry = st.lots_cache.get(&key)?;
        if (unix_now_sec() - entry.ts) <= LOTS_CACHE_TTL_SEC {
            Some(entry.clone())
        } else {
            None
        }
    }

    pub fn set_cached_lots(&self, mode: &str, region: &str, item_id: &str, total: usize, lots: Vec<Value>) {
        let key = DiskCache::ns_key(mode, region, item_id);
        let mut st = self.state.lock();
        if st.lots_cache.len() > 2000 {
            let now = unix_now_sec();
            st.lots_cache.retain(|_, v| (now - v.ts) <= LOTS_CACHE_TTL_SEC);
        }
        st.lots_cache.insert(
            key,
            CachedLots {
                ts: unix_now_sec(),
                total,
                lots,
            },
        );
    }

    pub fn start(self: &Arc<Self>) {
        // Allow immediate restart even if a previous stop() is still winding down.
        let already_active = {
            let guard = self.cancel_token.lock();
            self.running.load(Ordering::Acquire)
                && guard.as_ref().map(|t| !t.is_cancelled()).unwrap_or(false)
        };
        if already_active {
            return;
        }
        let my_gen = self.run_gen.fetch_add(1, Ordering::AcqRel) + 1;
        self.running.store(true, Ordering::Release);
        let token = CancellationToken::new();
        if let Some(prev) = self.cancel_token.lock().replace(token.clone()) {
            prev.cancel();
        }
        let me = self.clone();

        let fut = async move {
            me.run_loop(token).await;
            let is_current = me.run_gen.load(Ordering::Acquire) == my_gen;
            if is_current {
                me.running.store(false, Ordering::Release);
                *me.cancel_token.lock() = None;
            }
            me.cache.save_if_dirty_async().await;
            if is_current {
                me.emit(MonitorEvent::Stopped {});
            }
        };
        if let Ok(handle) = tokio::runtime::Handle::try_current() {
            handle.spawn(fut);
        } else {
            tauri::async_runtime::spawn(fut);
        }
    }

    pub fn stop(&self) {
        if let Some(tok) = self.cancel_token.lock().as_ref() {
            tok.cancel();
        }
    }

    pub fn clear_deals(&self) {
        {
            let mut st = self.state.lock();
            st.deals.clear();
            st.deals_map.clear();
            st.seen_lot_keys.clear();
            st.first_seen_ts.clear();
        }
        self.emit(MonitorEvent::Deals {
            deals: Vec::new(),
            new_count: 0,
        });
    }

    async fn run_loop(self: &Arc<Self>, cancel: CancellationToken) {
        let mut cycle_num = 0usize;
        self.emit(MonitorEvent::Status {
            message: "Мониторинг запущен".to_string(),
        });

        while !cancel.is_cancelled() {
            cycle_num += 1;
            let cfg = self.live_config.read().clone();
            let preset = get_speed_preset(&cfg.speed);
            let workers = preset.workers.clamp(2, 28);
            let hot_snapshot = self.state.lock().hot_ids.clone();

            let queue = build_scan_queue(&self.catalog, &cfg, &hot_snapshot, |reg, id| {
                self.cache.is_known_tradable(reg, id)
            });
            let total = queue.len();
            if total == 0 {
                self.emit(MonitorEvent::Status {
                    message: "Нет предметов для сканирования. Выберите категории.".to_string(),
                });
                tokio::select! {
                    _ = cancel.cancelled() => break,
                    _ = tokio::time::sleep(Duration::from_secs(2)) => continue,
                }
            }

            let cycle_start = Instant::now();
            let mut scanned = 0usize;
            let mut cache_hits = 0usize;
            let mut skipped_dead = 0usize;
            let mut skipped_cold = 0usize;
            let mut skipped_cheap = 0usize;
            let mut skipped_filter = 0usize;
            let mut new_deals_count = 0usize;

            let sem = Arc::new(Semaphore::new(workers));
            let (tx, mut rx) = tokio::sync::mpsc::channel(workers * 2);

            let items_for_tasks = queue;
            let me_spawn = self.clone();
            let cfg_spawn = cfg.clone();
            let cancel_spawn = cancel.clone();

            tokio::spawn(async move {
                for item in items_for_tasks {
                    if cancel_spawn.is_cancelled() {
                        break;
                    }
                    let Ok(permit) = sem.clone().acquire_owned().await else {
                        break;
                    };
                    let me = me_spawn.clone();
                    let cfg = cfg_spawn.clone();
                    let tok = cancel_spawn.clone();
                    let tx = tx.clone();
                    tokio::spawn(async move {
                        let _permit = permit;
                        let res = me.scan_one_item(&item, &cfg, &tok).await;
                        let _ = tx.send(res).await;
                    });
                }
                drop(tx);
            });

            let mut last_emit = Instant::now();
            let mut deals_dirty = false;
            while let Some(res) = rx.recv().await {
                if cancel.is_cancelled() {
                    break;
                }
                scanned += 1;
                if res.used_cache {
                    cache_hits += 1;
                }
                if res.skipped_dead {
                    skipped_dead += 1;
                }
                if res.skipped_cold {
                    skipped_cold += 1;
                }
                if res.skipped_cheap {
                    skipped_cheap += 1;
                }
                if res.skipped_filter {
                    skipped_filter += 1;
                }
                if let Some(ref scanned_iid) = res.scanned_item_id {
                    let now = unix_now_sec();
                    let new_keys: HashSet<String> =
                        res.deals.iter().map(|d| d.lot_key.clone()).collect();
                    let mut st = self.state.lock();
                    let before_len = st.deals_map.len();
                    st.deals_map.retain(|k, d| &d.item_id != scanned_iid || new_keys.contains(k));
                    if st.deals_map.len() != before_len {
                        deals_dirty = true;
                    }
                    if !res.deals.is_empty() {
                        for mut d in res.deals {
                            st.hot_ids.insert(d.item_id.clone());
                            let ts = *st.first_seen_ts.entry(d.lot_key.clone()).or_insert(now);
                            d.first_seen_ts = ts;
                            if st.seen_lot_keys.insert(d.lot_key.clone()) {
                                new_deals_count += 1;
                            }
                            st.deals_map.insert(d.lot_key.clone(), d);
                        }
                        deals_dirty = true;
                    }
                } else if !res.deals.is_empty() {
                    let now = unix_now_sec();
                    let mut st = self.state.lock();
                    for mut d in res.deals {
                        st.hot_ids.insert(d.item_id.clone());
                        let ts = *st.first_seen_ts.entry(d.lot_key.clone()).or_insert(now);
                        d.first_seen_ts = ts;
                        if st.seen_lot_keys.insert(d.lot_key.clone()) {
                            new_deals_count += 1;
                        }
                        st.deals_map.insert(d.lot_key.clone(), d);
                    }
                    deals_dirty = true;
                }
                if let Some(err_msg) = res.error {
                    self.emit(MonitorEvent::Error { message: err_msg });
                }

                if last_emit.elapsed() >= Duration::from_millis(300) || scanned == total {
                    let elapsed = cycle_start.elapsed().as_secs_f64().max(0.05);
                    let ips = scanned as f64 / elapsed;
                    let remaining = total.saturating_sub(scanned);
                    let eta = if ips > 0.01 { remaining as f64 / ips } else { 0.0 };
                    let hit_pct = if scanned > 0 {
                        (cache_hits as f64 / scanned as f64) * 100.0
                    } else {
                        0.0
                    };
                    let metrics = ScanMetrics {
                        items_per_sec: ips,
                        eta_sec: eta,
                        skipped_dead,
                        skipped_cold,
                        skipped_cheap,
                        skipped_filter,
                        cache_hit_pct: hit_pct,
                        cycle_num,
                        cycle_elapsed_sec: elapsed,
                        active_workers: workers,
                        coalesced_requests: self.api.coalesced_count() as usize,
                    };
                    {
                        let mut st = self.state.lock();
                        st.metrics = metrics.clone();
                        st.scanned = scanned;
                        st.total = total;
                        if deals_dirty {
                            let mut sorted: Vec<DealResult> =
                                st.deals_map.values().cloned().collect();
                            sort_deals_newest_first(&mut sorted);
                            if sorted.len() > 500 {
                                sorted.truncate(500);
                            }
                            st.deals = sorted.clone();
                            drop(st);
                            self.emit(MonitorEvent::Deals {
                                deals: sorted,
                                new_count: new_deals_count,
                            });
                            new_deals_count = 0;
                            deals_dirty = false;
                        }
                    }
                    self.emit(MonitorEvent::Progress {
                        scanned,
                        total,
                        metrics,
                        rps: self.api.limiter.current_rps(),
                        cooldown: self.api.limiter.cooldown_remaining(),
                    });
                    last_emit = Instant::now();
                }
            }

            if !cancel.is_cancelled() {
                let mut st = self.state.lock();
                // Prune only expired deals; keep previously seen active deals across cycles.
                let now_utc = chrono::Utc::now();
                st.deals_map.retain(|_, d| {
                    d.end_time_iso.is_empty()
                        || format_remaining_time(&d.end_time_iso, Some(now_utc)) != "истёк"
                });
                let mut sorted: Vec<DealResult> = st.deals_map.values().cloned().collect();
                sort_deals_newest_first(&mut sorted);
                if sorted.len() > 500 {
                    sorted.truncate(500);
                    let keep: HashSet<String> =
                        sorted.iter().map(|d| d.lot_key.clone()).collect();
                    st.deals_map.retain(|k, _| keep.contains(k));
                }
                let active_keys: HashSet<String> =
                    st.deals_map.keys().cloned().collect();
                st.first_seen_ts.retain(|k, _| active_keys.contains(k));
                st.deals = sorted.clone();
                drop(st);
                self.emit(MonitorEvent::Deals {
                    deals: sorted,
                    new_count: new_deals_count,
                });
            }

            self.cache.save_if_dirty_async().await;
            let delay = Duration::from_secs(cfg.cycle_delay_sec.clamp(1, 3600) as u64);
            tokio::select! {
                _ = cancel.cancelled() => break,
                _ = tokio::time::sleep(delay) => {}
            }
        }
    }

    async fn scan_one_item(
        &self,
        item: &ItemInfo,
        cfg: &MonitorConfig,
        cancel: &CancellationToken,
    ) -> OneItemScanResult {
        let mut res = OneItemScanResult::default();
        let is_wl = cfg.watchlist.contains_key(&item.item_id);

        if !is_wl && self.cache.is_dead(&item.item_id, &cfg.mode, &cfg.region) {
            res.skipped_dead = true;
            return res;
        }

        // Skip unchanged cold items occasionally when not on watchlist
        if !is_wl {
            let streak = self
                .state
                .lock()
                .item_unchanged_streak
                .get(&item.item_id)
                .copied()
                .unwrap_or(0);
            if streak >= 5 && streak % 2 == 1 {
                self.state
                    .lock()
                    .item_unchanged_streak
                    .insert(item.item_id.clone(), streak + 1);
                res.skipped_cold = true;
                return res;
            }
        }

        let max_lots = if is_deep_qlt_scan_id(&item.item_id) {
            DEEP_QLT_MAX_LOTS
        } else {
            200
        };
        let (total_lots, lots) = match fetch_lots_paginated(
            &self.api,
            &cfg.region,
            &item.item_id,
            max_lots,
            Some(cancel),
        )
        .await
        {
            Ok(v) => v,
            Err(err) => {
                if self.api.was_recent_404(&cfg.region, &item.item_id, 15.0) {
                    self.cache.mark_non_auction(&cfg.region, &item.item_id);
                    self.catalog.exclude_id(&item.item_id);
                    self.emit(MonitorEvent::CatalogUpdated {});
                    res.skipped_dead = true;
                } else {
                    res.error = Some(err.to_string());
                }
                return res;
            }
        };

        if lots.is_empty() {
            if self.api.was_recent_404(&cfg.region, &item.item_id, 15.0) {
                self.cache.mark_non_auction(&cfg.region, &item.item_id);
                self.catalog.exclude_id(&item.item_id);
                self.emit(MonitorEvent::CatalogUpdated {});
            } else if !is_wl {
                self.cache
                    .mark_dead(&item.item_id, "no_lots", &cfg.mode, &cfg.region);
            }
            res.scanned_item_id = Some(item.item_id.clone());
            res.skipped_dead = true;
            return res;
        }

        res.scanned_item_id = Some(item.item_id.clone());
        if cfg.mode == "prod" {
            self.cache.mark_tradable(&cfg.region, &item.item_id);
        }
        self.set_cached_lots(&cfg.mode, &cfg.region, &item.item_id, total_lots, lots.clone());

        // Track lot signature stagnation
        let first_bo = lots
            .first()
            .and_then(|l| l.get("buyoutPrice"))
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let sig = format!("{total_lots}:{first_bo}");
        {
            let mut st = self.state.lock();
            if st.item_lot_sig.get(&item.item_id) == Some(&sig) {
                let s = st.item_unchanged_streak.entry(item.item_id.clone()).or_insert(0);
                // Keep alternating parity above threshold so cold-skip continues indefinitely.
                *s = if *s >= 20 { 5 } else { *s + 1 };
            } else {
                st.item_lot_sig.insert(item.item_id.clone(), sig);
                st.item_unchanged_streak.insert(item.item_id.clone(), 0);
            }
        }

        // Lazy /history fetch with stale-history (<7d) fastpath:
        // 1) If fresh history exists in cache, use it directly.
        // 2) Otherwise, if <7d stale history exists, evaluate candidate deals first;
        //    only hit /history API when a candidate deal passes filters.
        let allowed_q = (!cfg.allowed_qualities.is_empty()).then_some(cfg.allowed_qualities.as_slice());
        let allowed_u = cfg.allowed_upgrades.as_deref();
        let target_price = cfg.watchlist.get(&item.item_id).copied().flatten();
        let is_deep = is_deep_qlt_scan_id(&item.item_id);

        let cached_hist = self
            .cache
            .get_history(&item.item_id, &cfg.mode, &cfg.region);
        let mut need_fresh_hist = should_fetch_history(&lots, cached_hist.as_ref());
        let mut fastpath_hist: Option<Vec<Value>> = None;

        if need_fresh_hist && !is_wl {
            if let Some(stale_h) = self.cache.get_history_max_age(
                &item.item_id,
                &cfg.mode,
                &cfg.region,
                7.0 * 86400.0,
            ) {
                if !stale_h.is_empty() {
                    let probe_deals = evaluate_lots(
                        item,
                        &lots,
                        &stale_h,
                        cfg.commission_pct,
                        cfg.min_profit_pct,
                        cfg.min_profit_total,
                        target_price,
                        is_wl,
                        None,
                        Some(true),
                        is_deep,
                    );
                    let has_candidate = probe_deals.iter().any(|d| {
                        deal_matches_filters(
                            d,
                            allowed_q,
                            cfg.min_upgrade_level,
                            cfg.max_upgrade_level,
                            allowed_u,
                            cfg.min_reliability,
                        )
                    });
                    if !has_candidate {
                        need_fresh_hist = false;
                        fastpath_hist = Some(stale_h);
                    }
                }
            }
        }

        let hist = if !need_fresh_hist {
            res.used_cache = true;
            fastpath_hist
                .or(cached_hist)
                .unwrap_or_default()
        } else {
            let pages = if is_deep {
                DEEP_QLT_HISTORY_PAGES
            } else {
                1
            };
            let mut all_prices = Vec::new();
            if !cancel.is_cancelled() {
                if let Ok(first_resp) = self
                    .api
                    .get_history(&cfg.region, &item.item_id, 200, 0, Some(cancel))
                    .await
                {
                    let p0 = first_resp
                        .get("prices")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default();
                    let got0 = p0.len();
                    all_prices.extend(p0);
                    if got0 >= 200 && pages > 1 && !cancel.is_cancelled() {
                        let mut join_set = tokio::task::JoinSet::new();
                        for page in 1..pages {
                            let api_c = self.api.clone();
                            let reg = cfg.region.clone();
                            let iid = item.item_id.clone();
                            let tok = cancel.clone();
                            join_set.spawn(async move {
                                if tok.is_cancelled() {
                                    return (page, Vec::new());
                                }
                                match api_c.get_history(&reg, &iid, 200, page * 200, Some(&tok)).await {
                                    Ok(resp) => {
                                        let p = resp
                                            .get("prices")
                                            .and_then(Value::as_array)
                                            .cloned()
                                            .unwrap_or_default();
                                        (page, p)
                                    }
                                    Err(_) => (page, Vec::new()),
                                }
                            });
                        }
                        let mut extra = Vec::with_capacity(pages - 1);
                        while let Some(res) = join_set.join_next().await {
                            if let Ok(pair) = res {
                                extra.push(pair);
                            }
                        }
                        extra.sort_unstable_by_key(|(p, _)| *p);
                        for (_, prices) in extra {
                            all_prices.extend(prices);
                        }
                    }
                }
            }
            if !all_prices.is_empty() {
                self.cache
                    .set_history(&item.item_id, all_prices.clone(), &cfg.mode, &cfg.region);
            } else {
                let (stale, reason) = is_history_stale_or_empty(&all_prices, 90, None);
                if stale && !is_wl {
                    self.cache
                        .mark_dead(&item.item_id, &reason, &cfg.mode, &cfg.region);
                }
            }
            all_prices
        };

        let (sales_24h, max_val) = compute_liquidity_and_max_lot(&hist, &lots, None);
        {
            let mut st = self.state.lock();
            st.item_sales_24h.insert(item.item_id.clone(), sales_24h);
            st.item_max_val.insert(item.item_id.clone(), max_val);
        }

        let raw_deals = evaluate_lots(
            item,
            &lots,
            &hist,
            cfg.commission_pct,
            cfg.min_profit_pct,
            cfg.min_profit_total,
            target_price,
            is_wl,
            None,
            Some(true),
            is_deep,
        );

        for d in raw_deals {
            if deal_matches_filters(
                &d,
                allowed_q,
                cfg.min_upgrade_level,
                cfg.max_upgrade_level,
                allowed_u,
                cfg.min_reliability,
            ) {
                res.deals.push(d);
            } else {
                res.skipped_filter = true;
            }
        }
        res
    }

    pub async fn get_deal_order_book(
        &self,
        item_id: &str,
        tier: (i32, i32),
    ) -> Result<OrderBookResponse, crate::models::AppError> {
        let cfg = self.live_config.read().clone();
        let lots = match self.get_cached_lots(&cfg.mode, &cfg.region, item_id) {
            Some(c) => c.lots,
            None => {
                let (total, fetched) =
                    fetch_lots_paginated(&self.api, &cfg.region, item_id, 200, None).await?;
                self.set_cached_lots(&cfg.mode, &cfg.region, item_id, total, fetched.clone());
                fetched
            }
        };
        let hist = match self.cache.get_history(item_id, &cfg.mode, &cfg.region) {
            Some(h) => h,
            None => {
                let resp = self.api.get_history(&cfg.region, item_id, 200, 0, None).await?;
                let prices = resp
                    .get("prices")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                self.cache.set_history(item_id, prices.clone(), &cfg.mode, &cfg.region);
                prices
            }
        };

        let only_tier = (tier != (0, 0)).then_some(tier);
        let (entries, summary) = build_order_book(item_id, &lots, only_tier, None, true);
        let analytics = analyze_item_market(item_id, &hist, &lots, "all", false, None);
        Ok(OrderBookResponse {
            entries,
            summary,
            history: analytics.sales,
        })
    }

    pub async fn fetch_item_snapshot(
        &self,
        item_id: &str,
        force_history: bool,
        deep: bool,
        timeframe: &str,
        hide_outliers: bool,
    ) -> Result<(Vec<OrderBookEntry>, OrderBookSummary, ItemAnalytics), crate::models::AppError> {
        let cfg = self.live_config.read().clone();
        let max_lots = if is_deep_qlt_scan_id(item_id) || deep {
            600
        } else {
            200
        };
        let (total, lots) =
            fetch_lots_paginated(&self.api, &cfg.region, item_id, max_lots, None).await?;
        self.set_cached_lots(&cfg.mode, &cfg.region, item_id, total, lots.clone());

        let hist = if !force_history && !deep {
            self.cache.get_history(item_id, &cfg.mode, &cfg.region)
        } else {
            None
        };
        let hist = match hist {
            Some(h) => h,
            None => {
                let fetched = if deep {
                    self.fetch_deep_history(&cfg.region, item_id, 5).await
                } else {
                    self.api
                        .get_history(&cfg.region, item_id, 200, 0, None)
                        .await
                        .ok()
                        .and_then(|v| v.get("prices").and_then(Value::as_array).cloned())
                        .unwrap_or_default()
                };
                self.cache.set_history(item_id, fetched.clone(), &cfg.mode, &cfg.region);
                fetched
            }
        };

        let (entries, summary) = build_order_book(item_id, &lots, None, None, true);
        let analytics = analyze_item_market(item_id, &hist, &lots, timeframe, hide_outliers, None);
        Ok((entries, summary, analytics))
    }

    pub async fn fetch_deep_history(
        &self,
        region: &str,
        item_id: &str,
        max_pages: usize,
    ) -> Vec<Value> {
        if max_pages == 0 {
            return Vec::new();
        }
        let first_resp = match self.api.get_history(region, item_id, 200, 0, None).await {
            Ok(r) => r,
            Err(_) => return Vec::new(),
        };
        let mut all = first_resp
            .get("prices")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if all.len() < 200 || max_pages <= 1 {
            return all;
        }

        let mut join_set = tokio::task::JoinSet::new();
        for page in 1..max_pages {
            let api_c = self.api.clone();
            let reg = region.to_string();
            let iid = item_id.to_string();
            join_set.spawn(async move {
                match api_c.get_history(&reg, &iid, 200, page * 200, None).await {
                    Ok(resp) => {
                        let p = resp
                            .get("prices")
                            .and_then(Value::as_array)
                            .cloned()
                            .unwrap_or_default();
                        (page, p)
                    }
                    Err(_) => (page, Vec::new()),
                }
            });
        }
        let mut extra = Vec::with_capacity(max_pages - 1);
        while let Some(res) = join_set.join_next().await {
            if let Ok(pair) = res {
                extra.push(pair);
            }
        }
        extra.sort_unstable_by_key(|(p, _)| *p);
        for (_, prices) in extra {
            all.extend(prices);
        }
        all
    }
}

#[derive(Default)]
struct OneItemScanResult {
    scanned_item_id: Option<String>,
    deals: Vec<DealResult>,
    used_cache: bool,
    skipped_dead: bool,
    skipped_cold: bool,
    skipped_cheap: bool,
    skipped_filter: bool,
    error: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_item(id: &str, cat: &str) -> ItemInfo {
        ItemInfo {
            item_id: id.to_string(),
            name_ru: id.to_string(),
            name_en: id.to_string(),
            category: cat.to_string(),
            category_ru: cat.to_string(),
            color: "DEFAULT".to_string(),
            status: "NONE".to_string(),
            icon_path: String::new(),
            subcategory: String::new(),
            subcategory_ru: String::new(),
            search_aliases: Vec::new(),
        }
    }

    #[test]
    fn test_sort_deals_newest_first_orders_by_first_seen_then_recency_then_profit() {
        let mk_deal = |key: &str, first_seen: f64, start_iso: &str, profit: f64| DealResult {
            lot_key: key.to_string(),
            item_id: "i1".to_string(),
            item_name: "Item".to_string(),
            display_name: "Item".to_string(),
            category_ru: "Misc".to_string(),
            amount: 1,
            buyout_price: 1000,
            unit_buyout: 1000.0,
            market_unit: 2000.0,
            market_source: "history".to_string(),
            profit_unit: profit,
            profit_total: profit,
            profit_pct: 50.0,
            end_time_str: "10ч".to_string(),
            is_watchlist: false,
            end_time_iso: String::new(),
            volatile: false,
            is_common_artefact: false,
            tier: (0, 0),
            category: "misc".to_string(),
            item_color: "DEFAULT".to_string(),
            sales_24h: Some(1),
            sales_24h_tier: Some(1),
            sales_24h_capped: false,
            is_tiered: false,
            sales_72h: Some(1),
            order_book_count: Some(1),
            reliability_score: 80,
            reliability_label: "Надёжно".to_string(),
            discount_pct: 50.0,
            start_time_iso: start_iso.to_string(),
            first_seen_ts: first_seen,
            second_ask_unit: None,
            spread_to_second_pct: None,
            deal_reason: String::new(),
        };

        let mut deals = vec![
            mk_deal("old_huge_profit", 100.0, "2026-12-26T10:00:00Z", 500_000.0),
            mk_deal("new_low_profit", 200.0, "2026-12-26T10:01:00Z", 10_000.0),
            mk_deal("same_seen_newer_start", 200.0, "2026-12-26T10:05:00Z", 5_000.0),
            mk_deal("same_seen_same_start_hi", 200.0, "2026-12-26T10:05:00Z", 20_000.0),
        ];
        sort_deals_newest_first(&mut deals);
        let keys: Vec<&str> = deals.iter().map(|d| d.lot_key.as_str()).collect();
        assert_eq!(
            keys,
            vec![
                "same_seen_same_start_hi",
                "same_seen_newer_start",
                "new_low_profit",
                "old_huge_profit",
            ]
        );
    }

    #[test]
    fn test_should_fetch_history_is_lazy() {
        assert!(!should_fetch_history(&[], None));
        assert!(should_fetch_history(&[serde_json::json!({"buyoutPrice": 100})], None));
        assert!(!should_fetch_history(
            &[serde_json::json!({"buyoutPrice": 100})],
            Some(&vec![serde_json::json!({"price": 100})])
        ));
    }

    #[test]
    fn test_build_scan_queue_prioritizes_watchlist_and_hot() {
        let cat = ItemCatalog::new(
            vec![
                mk_item("cold1", "misc"),
                mk_item("trad1", "misc"),
                mk_item("hot1", "misc"),
                mk_item("wl1", "artefact"),
            ],
            None,
        );
        let mut cfg = MonitorConfig::default();
        cfg.selected_categories = vec!["misc".to_string()];
        cfg.watchlist.insert("wl1".to_string(), None);

        let mut hot = HashSet::new();
        hot.insert("hot1".to_string());

        let q = build_scan_queue(&cat, &cfg, &hot, |_, id| id == "trad1");
        let ids: Vec<&str> = q.iter().map(|i| i.item_id.as_str()).collect();
        assert_eq!(ids, vec!["wl1", "hot1", "trad1", "cold1"]);
    }

    #[tokio::test]
    async fn test_monitor_start_stop_inside_tokio_runtime() {
        let dir = std::env::temp_dir().join(format!("stalzone_mon_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let cat = Arc::new(ItemCatalog::new(Vec::new(), None));
        let api = Arc::new(StalzoneApiClient::new("demo", "", "", "", "careful"));
        let cache = Arc::new(DiskCache::new(
            dir.join("history_cache.json"),
            dir.join("dead_cache.json"),
            dir.join("non_auction.json"),
            3600.0,
            3600.0,
        ));
        let monitor = Arc::new(AuctionMonitor::new(cat, api, cache, MonitorConfig::default()));
        monitor.start();
        assert!(monitor.is_running());
        tokio::time::sleep(Duration::from_millis(50)).await;
        monitor.stop();
        tokio::time::sleep(Duration::from_millis(100)).await;
        assert!(!monitor.is_running());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_monitor_start_stop_outside_tokio_runtime() {
        let dir = std::env::temp_dir().join(format!("stalzone_mon_sync_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let cat = Arc::new(ItemCatalog::new(Vec::new(), None));
        let api = Arc::new(StalzoneApiClient::new("demo", "", "", "", "careful"));
        let cache = Arc::new(DiskCache::new(
            dir.join("history_cache.json"),
            dir.join("dead_cache.json"),
            dir.join("non_auction.json"),
            3600.0,
            3600.0,
        ));
        let monitor = Arc::new(AuctionMonitor::new(cat, api, cache, MonitorConfig::default()));
        monitor.start();
        assert!(monitor.is_running());
        std::thread::sleep(Duration::from_millis(50));
        monitor.stop();
        std::thread::sleep(Duration::from_millis(100));
        assert!(!monitor.is_running());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
