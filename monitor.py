"""Background multi-threaded auction monitor and config persistence."""

from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import threading
import time
from typing import Callable

from analyzer import (
    ALL_QUALITIES,
    ALL_UPGRADE_LEVELS,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    DealResult,
    DiskCache,
    _parse_iso_dt,
    atomic_write_json,
    compact_lots,
    compute_liquidity_and_max_lot,
    deal_matches_filters,
    evaluate_lots,
    format_remaining_time,
    is_history_stale_or_empty,
)
from api_client import SPEED_PRESETS, ApiAuthError, ApiError, StalzoneApiClient
from catalog import DEEP_QLT_SCAN_IDS, GEAR_CATEGORIES, ItemCatalog, ItemInfo, resolve_quality_level


_SECRET_FIELDS = ("client_id", "client_secret", "bearer_token", "loot_vision_api_key")
DEEP_QLT_MAX_LOTS = 1200
DEEP_QLT_HISTORY_PAGES = 3


def _default_credentials_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return base / "StalzoneAuctionMonitor" / "credentials.json"


@dataclass
class MonitorConfig:
    mode: str = "demo"
    region: str = "ru"
    speed: str = "auto_max"
    commission_pct: float = 5.0
    min_profit_pct: float = 8.0
    min_profit_total: float = 0.0
    cycle_delay_sec: int = 1
    sound_enabled: bool = True
    sound_preset: str = "kawaii"
    sound_custom_path: str = ""
    show_common_artefacts: bool = True
    allowed_qualities: list[int] = field(default_factory=lambda: list(ALL_QUALITIES))
    min_upgrade_level: int = MIN_UPGRADE_LEVEL
    max_upgrade_level: int = MAX_UPGRADE_LEVEL
    allowed_upgrades: list[int] | None = None
    selected_categories: list[str] = field(default_factory=lambda: ["artefact", "misc"])
    category_selected_items: dict[str, list[str]] = field(default_factory=dict)
    watchlist: dict[str, float | None] = field(default_factory=dict)
    client_id: str = ""
    client_secret: str = ""
    bearer_token: str = ""
    min_reliability: int = 0
    snow_enabled: bool = True
    loot_engine: str = "local"
    loot_min_confidence: float = 0.68
    loot_index_version: int = 2
    loot_vision_provider: str = "gemini"
    loot_vision_model: str = "gemini-2.5-flash"
    loot_vision_base_url: str = ""
    loot_vision_api_key: str = ""
    theme_preset: str = "twilight"
    theme_custom: dict[str, str] = field(default_factory=dict)

    def snapshot(self) -> "MonitorConfig":
        return MonitorConfig(
            mode=self.mode,
            region=self.region,
            speed=self.speed,
            commission_pct=self.commission_pct,
            min_profit_pct=self.min_profit_pct,
            min_profit_total=self.min_profit_total,
            cycle_delay_sec=self.cycle_delay_sec,
            sound_enabled=self.sound_enabled,
            sound_preset=self.sound_preset,
            sound_custom_path=self.sound_custom_path,
            show_common_artefacts=(0 in self.allowed_qualities),
            allowed_qualities=list(self.allowed_qualities),
            min_upgrade_level=self.min_upgrade_level,
            max_upgrade_level=self.max_upgrade_level,
            allowed_upgrades=list(self.allowed_upgrades) if self.allowed_upgrades is not None else None,
            selected_categories=list(self.selected_categories),
            category_selected_items={k: list(v) for k, v in self.category_selected_items.items()},
            watchlist=dict(self.watchlist),
            client_id=self.client_id,
            client_secret=self.client_secret,
            bearer_token=self.bearer_token,
            min_reliability=self.min_reliability,
            snow_enabled=self.snow_enabled,
            loot_engine=self.loot_engine,
            loot_min_confidence=self.loot_min_confidence,
            loot_index_version=self.loot_index_version,
            loot_vision_provider=self.loot_vision_provider,
            loot_vision_model=self.loot_vision_model,
            loot_vision_base_url=self.loot_vision_base_url,
            loot_vision_api_key=self.loot_vision_api_key,
            theme_preset=self.theme_preset,
            theme_custom=dict(self.theme_custom),
        )

    @classmethod
    def load(
        cls,
        path: str | Path,
        credentials_path: str | Path | None = None,
    ) -> "MonitorConfig":
        p = Path(path)
        cred_path = Path(credentials_path) if credentials_path is not None else _default_credentials_path()
        cfg = cls()
        legacy_secrets: dict[str, str] = {}
        has_allowed_qualities = False
        has_allowed_upgrades = False
        has_show_common = False
        raw_show_common = True
        raw_loot_idx_ver = 0

        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    has_allowed_qualities = "allowed_qualities" in raw
                    has_allowed_upgrades = "allowed_upgrades" in raw
                    has_show_common = "show_common_artefacts" in raw
                    try:
                        raw_loot_idx_ver = int(raw.get("loot_index_version") or 0)
                    except (TypeError, ValueError):
                        raw_loot_idx_ver = 0
                    if has_show_common:
                        raw_show_common = bool(raw["show_common_artefacts"])
                    for k, v in raw.items():
                        if k in _SECRET_FIELDS:
                            if isinstance(v, str) and v.strip():
                                legacy_secrets[k] = v.strip()
                        elif hasattr(cfg, k):
                            setattr(cfg, k, v)
            except Exception:
                pass

        if not has_allowed_qualities:
            if has_show_common and not raw_show_common:
                cfg.allowed_qualities = [q for q in ALL_QUALITIES if q != 0]
            else:
                cfg.allowed_qualities = list(ALL_QUALITIES)
        elif isinstance(cfg.allowed_qualities, list):
            cfg.allowed_qualities = sorted(
                {
                    int(q)
                    for q in cfg.allowed_qualities
                    if isinstance(q, int) and not isinstance(q, bool) and q in ALL_QUALITIES
                }
            )
        else:
            cfg.allowed_qualities = list(ALL_QUALITIES)

        def _clamp_upgrade(val: object, default: int) -> int:
            if isinstance(val, bool):
                return default
            try:
                parsed = int(val)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return default
            return max(MIN_UPGRADE_LEVEL, min(MAX_UPGRADE_LEVEL, parsed))

        cfg.min_upgrade_level = _clamp_upgrade(cfg.min_upgrade_level, MIN_UPGRADE_LEVEL)
        cfg.max_upgrade_level = _clamp_upgrade(cfg.max_upgrade_level, MAX_UPGRADE_LEVEL)
        try:
            comm = float(cfg.commission_pct)
            cfg.commission_pct = max(0.0, min(50.0, comm)) if comm == comm else 5.0
        except (TypeError, ValueError):
            cfg.commission_pct = 5.0
        try:
            mp = float(cfg.min_profit_pct)
            cfg.min_profit_pct = max(0.0, min(10000.0, mp)) if mp == mp else 8.0
        except (TypeError, ValueError):
            cfg.min_profit_pct = 8.0
        try:
            mpt = float(cfg.min_profit_total)
            cfg.min_profit_total = max(0.0, mpt) if mpt == mpt else 0.0
        except (TypeError, ValueError):
            cfg.min_profit_total = 0.0
        if isinstance(cfg.cycle_delay_sec, bool):
            cfg.cycle_delay_sec = 1
        else:
            try:
                cfg.cycle_delay_sec = max(1, min(3600, int(cfg.cycle_delay_sec)))
            except (TypeError, ValueError):
                cfg.cycle_delay_sec = 1
        if isinstance(cfg.watchlist, dict):
            clean_wl: dict[str, float | None] = {}
            for wk, wv in cfg.watchlist.items():
                if not isinstance(wk, str) or not wk.strip():
                    continue
                if wv is None or isinstance(wv, bool):
                    clean_wl[wk.strip()] = None
                else:
                    try:
                        fv = float(wv)
                        clean_wl[wk.strip()] = fv if (fv == fv and fv > 0.0) else None
                    except (TypeError, ValueError):
                        clean_wl[wk.strip()] = None
            cfg.watchlist = clean_wl
        else:
            cfg.watchlist = {}
        if cfg.min_upgrade_level > cfg.max_upgrade_level:
            cfg.max_upgrade_level = cfg.min_upgrade_level
        if has_allowed_upgrades:
            if cfg.allowed_upgrades is None:
                cfg.allowed_upgrades = None
            elif isinstance(cfg.allowed_upgrades, list):
                cleaned_upgs = sorted(
                    {
                        int(u)
                        for u in cfg.allowed_upgrades
                        if isinstance(u, int)
                        and not isinstance(u, bool)
                        and MIN_UPGRADE_LEVEL <= u <= MAX_UPGRADE_LEVEL
                    }
                )
                if not cleaned_upgs or len(cleaned_upgs) == len(ALL_UPGRADE_LEVELS):
                    cfg.allowed_upgrades = None
                else:
                    cfg.allowed_upgrades = cleaned_upgs
            else:
                cfg.allowed_upgrades = None
        elif cfg.min_upgrade_level > MIN_UPGRADE_LEVEL or cfg.max_upgrade_level < MAX_UPGRADE_LEVEL:
            cfg.allowed_upgrades = list(range(cfg.min_upgrade_level, cfg.max_upgrade_level + 1))
        else:
            cfg.allowed_upgrades = None
        cfg.show_common_artefacts = 0 in cfg.allowed_qualities
        try:
            cfg.min_reliability = max(0, min(100, int(cfg.min_reliability)))
        except (TypeError, ValueError):
            cfg.min_reliability = 0
        cfg.snow_enabled = bool(cfg.snow_enabled)
        if cfg.loot_engine not in ("local", "vision"):
            cfg.loot_engine = "local"
        try:
            cfg.loot_min_confidence = max(0.35, min(0.90, float(cfg.loot_min_confidence)))
        except (TypeError, ValueError):
            cfg.loot_min_confidence = 0.68
        if raw_loot_idx_ver < 2:
            if cfg.loot_min_confidence < 0.65:
                cfg.loot_min_confidence = 0.68
            cfg.loot_index_version = 2
        if cfg.loot_vision_provider not in ("gemini", "openai"):
            cfg.loot_vision_provider = "gemini"
        cfg.loot_vision_model = str(cfg.loot_vision_model or "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        cfg.loot_vision_base_url = str(cfg.loot_vision_base_url or "").strip()
        cfg.theme_preset = str(cfg.theme_preset or "twilight").strip().lower() or "twilight"
        if isinstance(cfg.theme_custom, dict):
            clean_theme: dict[str, str] = {}
            for tk in ("bg_app", "bg_surface", "accent", "text_primary"):
                tv = cfg.theme_custom.get(tk)
                if isinstance(tv, str) and tv.strip().startswith("#") and len(tv.strip()) in (4, 7):
                    clean_theme[tk] = tv.strip()
            cfg.theme_custom = clean_theme
        else:
            cfg.theme_custom = {}

        if isinstance(cfg.selected_categories, list):
            clean_cats: list[str] = []
            seen_cats: set[str] = set()
            for c in cfg.selected_categories:
                if isinstance(c, str):
                    cs = c.strip()
                    if cs and cs not in seen_cats:
                        seen_cats.add(cs)
                        clean_cats.append(cs)
            cfg.selected_categories = clean_cats
        else:
            cfg.selected_categories = ["artefact", "misc"]

        clean_cat_items: dict[str, list[str]] = {}
        if isinstance(cfg.category_selected_items, dict):
            selected_set = set(cfg.selected_categories)
            for raw_cat, raw_ids in cfg.category_selected_items.items():
                if not isinstance(raw_cat, str):
                    continue
                cat_k = raw_cat.strip()
                if not cat_k or not isinstance(raw_ids, list):
                    continue
                dedup_ids: list[str] = []
                seen_item_ids: set[str] = set()
                for raw_id in raw_ids:
                    if isinstance(raw_id, str):
                        iid = raw_id.strip()
                        if iid and iid not in seen_item_ids:
                            seen_item_ids.add(iid)
                            dedup_ids.append(iid)
                if dedup_ids:
                    clean_cat_items[cat_k] = dedup_ids
                    if cat_k not in selected_set:
                        cfg.selected_categories.append(cat_k)
                        selected_set.add(cat_k)
        cfg.category_selected_items = clean_cat_items

        cred_has_secrets = False
        if cred_path.exists():
            try:
                raw_cred = json.loads(cred_path.read_text(encoding="utf-8"))
                if isinstance(raw_cred, dict):
                    for k in _SECRET_FIELDS:
                        val = raw_cred.get(k)
                        if isinstance(val, str) and val.strip():
                            setattr(cfg, k, val.strip())
                            cred_has_secrets = True
            except Exception:
                pass

        if legacy_secrets:
            if not cred_has_secrets:
                for k, v in legacy_secrets.items():
                    setattr(cfg, k, v)
            try:
                cfg.save(p, credentials_path=cred_path)
            except Exception:
                pass

        env_map = {
            "client_id": os.environ.get("STALZONE_CLIENT_ID", "").strip(),
            "client_secret": os.environ.get("STALZONE_CLIENT_SECRET", "").strip(),
            "bearer_token": os.environ.get("STALZONE_BEARER_TOKEN", "").strip(),
            "loot_vision_api_key": os.environ.get("STALZONE_VISION_API_KEY", "").strip(),
        }
        env_sourced: dict[str, str] = {}
        for k, v in env_map.items():
            if v:
                setattr(cfg, k, v)
                env_sourced[k] = v
        object.__setattr__(cfg, "_env_sourced_secrets", env_sourced)

        return cfg

    def save(
        self,
        path: str | Path,
        credentials_path: str | Path | None = None,
        *,
        save_credentials: bool = True,
    ) -> None:
        p = Path(path)
        cred_path = Path(credentials_path) if credentials_path is not None else _default_credentials_path()
        self.show_common_artefacts = 0 in self.allowed_qualities
        data = asdict(self)
        env_sourced = getattr(self, "_env_sourced_secrets", {}) or {}
        secrets = {}
        for k in _SECRET_FIELDS:
            val = str(data.pop(k, "") or "")
            # Never silently persist ephemeral env-var secrets to plaintext credentials.json
            if k in env_sourced and val == env_sourced[k]:
                secrets[k] = ""
            else:
                secrets[k] = val
        atomic_write_json(p, data, indent=2)
        if save_credentials:
            # Preserve existing disk credentials for fields overridden by env vars
            if env_sourced and cred_path.is_file():
                try:
                    existing_creds = json.loads(cred_path.read_text(encoding="utf-8"))
                    if isinstance(existing_creds, dict):
                        for k in env_sourced:
                            if not secrets[k] and isinstance(existing_creds.get(k), str):
                                secrets[k] = existing_creds[k]
                except Exception:
                    pass
            atomic_write_json(cred_path, secrets, indent=2)


class AuctionMonitor:
    """Coordinates prioritized multi-threaded scanning with lazy /history fetching."""

    def __init__(
        self,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        event_queue: queue.Queue,
    ) -> None:
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.event_queue = event_queue

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._config_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._live_config: MonitorConfig | None = None
        self._hot_ids: set[str] = set()
        self._seen_lot_keys: set[str] = set()
        self._item_tier: dict[str, int] = {}
        self._item_lot_sig: dict[str, tuple] = {}
        self._item_unchanged_streak: dict[str, int] = {}
        self._item_sales_24h: dict[str, int] = {}
        self._item_deal_hits: dict[str, int] = {}
        self._item_max_value: dict[str, float] = {}
        self._lots_cache: dict[tuple[str, str, str], tuple[float, int, list[dict]]] = {}
        self._save_lock = threading.Lock()
        self._save_in_progress = False
        self._na_save_in_progress = False
        self._last_cache_save_mono = 0.0
        self._newly_classified_count = 0
        self._aux_pool_lock = threading.Lock()
        self._page_pool: ThreadPoolExecutor | None = None
        self._hist_pool: ThreadPoolExecutor | None = None
        self._last_queue_filtered: int = 0
        self._last_selected_cat_ids: set[str] = set()
        self._cycle_hist_hits: int = 0
        self._cycle_hist_fetches: int = 0
        self._eval_cache: OrderedDict[str, tuple[tuple, list[DealResult]]] = OrderedDict()
        self._scan_metrics: dict[str, object] = {
            "items_per_sec": 0.0,
            "eta_sec": None,
            "skipped_dead": 0,
            "skipped_cold": 0,
            "skipped_cheap": 0,
            "skipped_filtered": 0,
            "skipped_total": 0,
            "cache_hit_pct": 0.0,
            "cycle_num": 0,
            "cycle_elapsed_sec": 0.0,
        }

    def _get_page_pool(self) -> ThreadPoolExecutor:
        with self._aux_pool_lock:
            if self._page_pool is None:
                self._page_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="scan-page")
            return self._page_pool

    def _get_hist_pool(self) -> ThreadPoolExecutor:
        with self._aux_pool_lock:
            if self._hist_pool is None:
                self._hist_pool = ThreadPoolExecutor(max_workers=10, thread_name_prefix="scan-hist")
            return self._hist_pool

    def _shutdown_aux_pools(self) -> None:
        with self._aux_pool_lock:
            page_pool = self._page_pool
            hist_pool = self._hist_pool
            self._page_pool = None
            self._hist_pool = None
        if page_pool is not None:
            page_pool.shutdown(wait=False, cancel_futures=True)
        if hist_pool is not None:
            hist_pool.shutdown(wait=False, cancel_futures=True)

    @property
    def scan_metrics(self) -> dict[str, object]:
        """Thread-safe snapshot of live scanner throughput, ETA, and fast-skip metrics."""
        with self._state_lock:
            return dict(self._scan_metrics)

    def _save_cache_async(self, *, min_interval_sec: float = 60.0) -> None:
        now_mono = time.monotonic()
        with self._save_lock:
            if self._save_in_progress:
                return
            if min_interval_sec > 0.0 and self._last_cache_save_mono > 0.0 and (now_mono - self._last_cache_save_mono) < min_interval_sec:
                return
            self._save_in_progress = True
            self._last_cache_save_mono = now_mono

        def _worker() -> None:
            try:
                self.cache.save()
            except Exception:
                pass
            finally:
                with self._save_lock:
                    self._save_in_progress = False

        threading.Thread(target=_worker, daemon=True).start()

    def _note_classified(self) -> None:
        should_flush = False
        with self._state_lock:
            self._newly_classified_count += 1
            if self._newly_classified_count >= 25:
                self._newly_classified_count = 0
                should_flush = True
        if not should_flush:
            return
        with self._save_lock:
            if self._na_save_in_progress:
                return
            self._na_save_in_progress = True

        def _flush_na() -> None:
            try:
                self.cache.save_non_auction()
            except Exception:
                pass
            finally:
                with self._save_lock:
                    self._na_save_in_progress = False

        threading.Thread(target=_flush_na, daemon=True).start()

    def set_cached_lots(
        self,
        mode: str,
        region: str,
        item_id: str,
        total_lots: int,
        lots: list[dict],
        ts: float | None = None,
    ) -> None:
        key = (mode, region.lower(), item_id)
        compacted = compact_lots(lots)
        val = (ts if ts is not None else time.time(), max(int(total_lots), len(compacted)), compacted)
        with self._state_lock:
            self._lots_cache.pop(key, None)
            self._lots_cache[key] = val
            while len(self._lots_cache) > 3000:
                oldest_key = next(iter(self._lots_cache))
                del self._lots_cache[oldest_key]

    def get_cached_lots(
        self,
        mode: str,
        region: str,
        item_id: str,
    ) -> tuple[float, int, list[dict]] | None:
        key = (mode, region.lower(), item_id)
        with self._state_lock:
            entry = self._lots_cache.get(key)
            if entry is None:
                return None
            return entry[0], entry[1], list(entry[2])

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def update_config(self, config: MonitorConfig) -> None:
        with self._config_lock:
            self._live_config = config.snapshot()

    def _get_config_snapshot(self) -> MonitorConfig:
        with self._config_lock:
            if self._live_config is None:
                return MonitorConfig()
            return self._live_config.snapshot()

    def start(self, config: MonitorConfig) -> None:
        if self.is_running:
            return
        # Allocate a fresh Event per run so zombie threads from a previous pool stay stopped.
        self._stop_event = threading.Event()
        self._seen_lot_keys.clear()
        with self._state_lock:
            self._hot_ids.clear()
            self._item_tier.clear()
            self._item_lot_sig.clear()
            self._item_unchanged_streak.clear()
            self._item_sales_24h.clear()
            self._item_deal_hits.clear()
            self._item_max_value.clear()
            self._cycle_hist_hits = 0
            self._cycle_hist_fetches = 0
        cfg_snap = config.snapshot()
        self.update_config(cfg_snap)
        self.api.configure(
            mode=cfg_snap.mode,
            client_id=cfg_snap.client_id,
            client_secret=cfg_snap.client_secret,
            bearer_token=cfg_snap.bearer_token,
            speed=cfg_snap.speed,
        )
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(cfg_snap,),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _build_scan_queue(
        self,
        config: MonitorConfig,
        cycle_num: int = 1,
        active_deal_ids: set[str] | None = None,
    ) -> tuple[list[tuple[ItemInfo, bool]], int, int, int]:
        watchlist_items: list[tuple[ItemInfo, bool]] = []
        seen_ids: set[str] = set()
        active_ids = set(active_deal_ids or ())

        for item_id in config.watchlist:
            it = self.catalog.by_id.get(item_id)
            if it is not None:
                watchlist_items.append((it, True))
                seen_ids.add(item_id)

        cat_items = self.catalog.items_by_categories(
            config.selected_categories,
            config.category_selected_items,
        )
        tradable_ids = self.cache.get_tradable_ids(region=config.region)
        priority_hints = self.cache.get_item_priority_hints(mode=config.mode, region=config.region)
        allowed_q = set(config.allowed_qualities)
        filter_gear_quality = len(allowed_q) < len(ALL_QUALITIES)
        net_factor = 1.0 - max(0.0, min(50.0, config.commission_pct)) / 100.0
        cheap_threshold = (
            config.min_profit_total * max(1.15, 1.0 / max(0.5, net_factor))
            if config.min_profit_total > 0
            else 0.0
        )

        active_deal_items: list[tuple[ItemInfo, bool]] = []
        hot_items: list[tuple[ItemInfo, bool]] = []
        warm_items: list[tuple[ItemInfo, bool]] = []
        cold_items: list[tuple[ItemInfo, bool]] = []
        unclassified_items: list[tuple[ItemInfo, bool]] = []
        skipped_dead = 0
        skipped_cold = 0
        skipped_cheap = 0
        skipped_filtered = 0
        selected_cat_ids: set[str] = set()

        with self._state_lock:
            hot_ids = set(self._hot_ids)
            item_tier = dict(self._item_tier)
            item_max_value = dict(self._item_max_value)
            item_sales_24h = dict(self._item_sales_24h)
            item_deal_hits = dict(self._item_deal_hits)

        for it in cat_items:
            selected_cat_ids.add(it.item_id)
            if it.item_id in seen_ids:
                continue
            seen_ids.add(it.item_id)
            is_active_deal = it.item_id in active_ids

            if is_active_deal:
                active_deal_items.append((it, False))
                continue

            if self.cache.is_dead(it.item_id, mode=config.mode, region=config.region):
                skipped_dead += 1
                continue

            # Skip gear whose static rarity is excluded by user's quality filter (0 API calls wasted)
            if filter_gear_quality and it.category in GEAR_CATEGORIES:
                static_q = resolve_quality_level(it.category, it.color)
                if static_q is not None and static_q not in allowed_q:
                    skipped_filtered += 1
                    continue

            is_verified = (config.mode != "prod") or (it.item_id in tradable_ids)
            if not is_verified:
                unclassified_items.append((it, False))
                continue

            if cheap_threshold > 0.0:
                known_max = item_max_value.get(it.item_id)
                if known_max is None:
                    hint = priority_hints.get(it.item_id)
                    if hint is not None and hint[1] > 0.0:
                        known_max = hint[1]
                if known_max is not None and 0.0 < known_max < cheap_threshold:
                    skipped_cheap += 1
                    continue

            if cycle_num >= 2:
                tier = item_tier.get(it.item_id, 0)
                if tier == 1 and (cycle_num % 3) != 0:
                    skipped_cold += 1
                    continue
                if tier == 2 and (cycle_num % 8) != 0:
                    skipped_cold += 1
                    continue

            tier = item_tier.get(it.item_id, 0)
            if tier == 0 or it.item_id in hot_ids:
                hot_items.append((it, False))
            elif tier == 1:
                warm_items.append((it, False))
            else:
                cold_items.append((it, False))

        def _prio_key(pair: tuple[ItemInfo, bool]) -> tuple[int, int, int, float]:
            iid = pair[0].item_id
            hint = priority_hints.get(iid)
            hits = item_deal_hits.get(iid, 0)
            s24 = item_sales_24h.get(iid, hint[0] if hint is not None else 0)
            val = item_max_value.get(iid, hint[1] if hint is not None else 0.0)
            # Defer heavy multi-page DEEP_QLT items behind normal hot items so scan starts fast
            not_deep = 0 if iid in DEEP_QLT_SCAN_IDS else 1
            return (not_deep, hits, s24, val)

        if len(hot_items) > 1:
            hot_items.sort(key=_prio_key, reverse=True)
        if len(warm_items) > 1:
            warm_items.sort(key=_prio_key, reverse=True)

        with self._state_lock:
            self._last_queue_filtered = skipped_filtered
            self._last_selected_cat_ids = selected_cat_ids

        return (
            watchlist_items + active_deal_items + hot_items + warm_items + cold_items + unclassified_items,
            skipped_dead,
            skipped_cold,
            skipped_cheap,
        )

    def _fetch_lots_paginated(
        self,
        region: str,
        item_id: str,
        max_lots: int,
        stop_event: threading.Event | None = None,
        category: str = "",
    ) -> dict:
        ev = stop_event if stop_event is not None else self._stop_event
        first = self.api.get_lots(region, item_id, limit=200, stop_event=ev)
        if ev.is_set() or not first:
            return first
        lots = list(first.get("lots") or [])
        total = int(first.get("total", len(lots)))
        if total <= len(lots) or len(lots) < 200 or max_lots <= 200:
            return first

        if category and item_id not in DEEP_QLT_SCAN_IDS:
            buyout_p1 = [lt for lt in lots if int(lt.get("buyoutPrice") or 0) > 0]
            if category == "artefact":
                non_common_p1 = sum(
                    1 for lt in buyout_p1 if int((lt.get("additional") or {}).get("qlt") or 0) > 0
                )
                if (len(buyout_p1) >= 40 and non_common_p1 >= 10) or len(buyout_p1) >= 120:
                    return first
            elif category in GEAR_CATEGORIES:
                if len(buyout_p1) >= 25:
                    return first
            elif len(buyout_p1) >= 35:
                return first

        offsets = list(range(200, min(total, max_lots), 200))
        if not offsets:
            return first

        if len(offsets) == 1:
            resp = self.api.get_lots(region, item_id, limit=200, offset=offsets[0], stop_event=ev)
            if ev.is_set():
                return {}
            lots.extend(list(resp.get("lots") or []))
            return {"total": total, "lots": lots}

        page_results: dict[int, list[dict]] = {}
        page_pool = self._get_page_pool()
        futs = {
            page_pool.submit(self.api.get_lots, region, item_id, limit=200, offset=off, stop_event=ev): off
            for off in offsets
        }
        try:
            for fut in as_completed(futs):
                off = futs[fut]
                if ev.is_set():
                    break
                try:
                    resp = fut.result()
                    if isinstance(resp, dict):
                        page_results[off] = list(resp.get("lots") or [])
                except ApiAuthError:
                    for pf in futs:
                        pf.cancel()
                    raise
                except Exception:
                    continue
        finally:
            if ev.is_set():
                for pf in futs:
                    pf.cancel()

        if ev.is_set():
            return {}

        for off in offsets:
            lots.extend(page_results.get(off, ()))
        return {"total": total, "lots": lots}

    def _fetch_item_history(
        self,
        region: str,
        item_id: str,
        stop_event: threading.Event | None = None,
    ) -> tuple[list[dict], int | None]:
        ev = stop_event if stop_event is not None else self._stop_event
        first = self.api.get_history(region, item_id, limit=200, stop_event=ev)
        prices = list(first.get("prices") or [])
        total = int(first["total"]) if first.get("total") is not None else None
        if ev.is_set() or item_id not in DEEP_QLT_SCAN_IDS or len(prices) < 200:
            return prices, total

        max_hist = DEEP_QLT_HISTORY_PAGES * 200
        limit_end = min(total, max_hist) if total is not None else max_hist
        offsets = list(range(200, limit_end, 200))
        if not offsets:
            return prices, total

        page_results: dict[int, list[dict]] = {}
        page_pool = self._get_page_pool()
        futs = {
            page_pool.submit(
                self.api.get_history,
                region,
                item_id,
                limit=200,
                offset=off,
                stop_event=ev,
            ): off
            for off in offsets
        }
        try:
            for fut in as_completed(futs):
                off = futs[fut]
                if ev.is_set():
                    break
                try:
                    resp = fut.result()
                    if isinstance(resp, dict):
                        page_results[off] = list(resp.get("prices") or [])
                except ApiAuthError:
                    for pf in futs:
                        pf.cancel()
                    raise
                except Exception:
                    continue
        finally:
            if ev.is_set():
                for pf in futs:
                    pf.cancel()

        if ev.is_set():
            return prices, total

        for off in offsets:
            prices.extend(page_results.get(off, ()))
        return prices, total

    def fetch_item_snapshot(
        self,
        item_id: str,
        config: MonitorConfig,
        max_lots: int = 400,
        stop_event: threading.Event | None = None,
        fetch_history_if_missing: bool = True,
        force_refresh_history: bool = False,
        save_cache: bool = False,
        merge_history: bool = False,
    ) -> tuple[float, int, list[dict], list[dict]]:
        """Fetch live lots (and optionally history) for one item and update caches."""
        ev = stop_event if stop_event is not None else threading.Event()
        is_deep = item_id in DEEP_QLT_SCAN_IDS
        eff_max_lots = max(max_lots, DEEP_QLT_MAX_LOTS) if is_deep else max_lots
        cached_hist: list[dict] | None = None
        if not force_refresh_history and fetch_history_if_missing:
            cached_hist = self.cache.get_history(item_id, mode=config.mode, region=config.region)

        need_fetch_hist = force_refresh_history or (fetch_history_if_missing and cached_hist is None)

        history_prices: list[dict] = []
        if need_fetch_hist:
            hist_holder: dict = {}
            hist_errors: list[BaseException] = []

            def _fetch_hist() -> None:
                try:
                    fetched_prices, fetched_total = self._fetch_item_history(
                        config.region,
                        item_id,
                        stop_event=ev,
                    )
                    if not ev.is_set():
                        hist_holder["prices"] = fetched_prices
                        if fetched_total is not None:
                            hist_holder["total"] = fetched_total
                except BaseException as exc:
                    hist_errors.append(exc)

            t_hist = threading.Thread(target=_fetch_hist, daemon=True)
            t_hist.start()
            lots_resp = self._fetch_lots_paginated(config.region, item_id, max_lots=eff_max_lots, stop_event=ev)
            t_hist.join()

            if ev.is_set():
                return time.time(), 0, [], []
            if hist_errors:
                for exc in hist_errors:
                    if isinstance(exc, ApiAuthError):
                        raise exc
                raise hist_errors[0]
            history_prices = hist_holder.get("prices", [])
            hist_total = hist_holder.get("total")
            eff_merge = merge_history or is_deep
            self.cache.set_history(
                item_id,
                history_prices,
                mode=config.mode,
                region=config.region,
                merge=eff_merge,
                total=hist_total,
            )
            if eff_merge:
                history_prices = self.cache.get_history_any_age(item_id, mode=config.mode, region=config.region)
            if save_cache:
                self.cache.save()
        else:
            lots_resp = self._fetch_lots_paginated(config.region, item_id, max_lots=eff_max_lots, stop_event=ev)
            if ev.is_set():
                return time.time(), 0, [], []
            if cached_hist is not None:
                history_prices = cached_hist

        lots = list(lots_resp.get("lots") or [])
        total_lots = int(lots_resp.get("total", len(lots)))
        ts = time.time()
        self.set_cached_lots(config.mode, config.region, item_id, total_lots, lots, ts=ts)

        return ts, total_lots, lots, history_prices

    @staticmethod
    def _history_dt_bounds(prices: list[dict]) -> tuple[datetime | None, datetime | None]:
        dts = [dt for e in prices if (dt := _parse_iso_dt(e.get("time"))) is not None]
        if not dts:
            return None, None
        return min(dts), max(dts)

    def fetch_deep_history(
        self,
        item_id: str,
        config: MonitorConfig,
        *,
        target_days: int = 45,
        max_requests: int = 16,
        stop_event: threading.Event | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        save_cache: bool = True,
        now_utc: datetime | None = None,
    ) -> tuple[list[dict], dict]:
        """Adaptively fetch up to target_days of sales history (sequential or stratified)."""
        ev = stop_event if stop_event is not None else threading.Event()
        now_dt = now_utc or datetime.now(timezone.utc)
        target_cutoff = now_dt - timedelta(days=max(1, int(target_days)))

        def _call_hist(limit: int, offset: int) -> dict:
            if offset <= 0:
                return self.api.get_history(config.region, item_id, limit=limit, stop_event=ev)
            return self.api.get_history(config.region, item_id, limit=limit, offset=offset, stop_event=ev)

        def _report(done: int, tot: int, msg: str) -> None:
            if on_progress is not None and not ev.is_set():
                try:
                    on_progress(done, tot, msg)
                except Exception:
                    pass

        existing_meta = self.cache.get_history_meta(item_id, mode=config.mode, region=config.region, now_utc=now_dt)
        _report(0, max_requests, "Загрузка свежих продаж...")
        p0_resp = _call_hist(200, 0)
        if ev.is_set():
            return self.cache.get_history_any_age(item_id, mode=config.mode, region=config.region), existing_meta

        p0 = list(p0_resp.get("prices") or [])
        total = int(p0_resp.get("total") or len(p0))
        collected: list[dict] = list(p0)

        p0_oldest, p0_newest = self._history_dt_bounds(p0)
        if (
            total <= len(p0)
            or len(p0) < 200
            or (p0_oldest is not None and p0_oldest <= target_cutoff)
            or (existing_meta["oldest_dt"] is not None and existing_meta["oldest_dt"] <= target_cutoff)
        ):
            self.cache.set_history(
                item_id,
                collected,
                mode=config.mode,
                region=config.region,
                merge=True,
                total=total,
                sampled=False if (total <= len(p0) or len(p0) < 200) else None,
            )
            if save_cache:
                self.cache.save()
            return (
                self.cache.get_history_any_age(item_id, mode=config.mode, region=config.region),
                self.cache.get_history_meta(item_id, mode=config.mode, region=config.region, now_utc=now_dt),
            )

        if p0_oldest is not None and p0_newest is not None:
            span_hours = max(0.05, (p0_newest - p0_oldest).total_seconds() / 3600.0)
        else:
            span_hours = 24.0
        sales_per_hour = len(p0) / span_hours
        est_needed = min(total, int(sales_per_hour * target_days * 24))

        requests_used = 1
        budget_left = max(1, max_requests - 1)
        sampled = False
        probed_offsets: set[int] = {0}
        reached_cutoff = False
        next_seq_offset = 200

        # Branch 1: Sequential full fetch for low/medium-liquidity items
        if total <= 1800 or est_needed <= 1800:
            while budget_left > 0 and next_seq_offset < total and not ev.is_set():
                chunk_offsets: list[int] = []
                while len(chunk_offsets) < 4 and budget_left > 0 and next_seq_offset < total:
                    chunk_offsets.append(next_seq_offset)
                    probed_offsets.add(next_seq_offset)
                    next_seq_offset += 200
                    budget_left -= 1

                if not chunk_offsets:
                    break

                chunk_res: dict[int, list[dict]] = {}
                pool_seq = ThreadPoolExecutor(max_workers=len(chunk_offsets))
                futs = {pool_seq.submit(_call_hist, 200, off): off for off in chunk_offsets}
                try:
                    for fut in as_completed(futs):
                        if ev.is_set():
                            break
                        off = futs[fut]
                        try:
                            r = fut.result()
                            chunk_res[off] = list(r.get("prices") or [])
                        except ApiAuthError:
                            for pf in futs:
                                pf.cancel()
                            raise
                        except Exception:
                            chunk_res[off] = []
                        requests_used += 1
                        _report(requests_used, max_requests, f"Загрузка истории ({requests_used}/{max_requests})...")
                finally:
                    if ev.is_set():
                        for pf in futs:
                            pf.cancel()
                    pool_seq.shutdown(wait=not ev.is_set(), cancel_futures=True)

                stop_seq = False
                for off in chunk_offsets:
                    batch = chunk_res.get(off, [])
                    if not batch:
                        stop_seq = True
                        break
                    collected.extend(batch)
                    b_oldest, _ = self._history_dt_bounds(batch)
                    if b_oldest is not None and b_oldest <= target_cutoff:
                        reached_cutoff = True
                        stop_seq = True
                        break
                    if len(batch) < 200:
                        stop_seq = True
                        break
                if stop_seq:
                    break

        # Branch 2: Adaptive probing + parallel stratified sampling for high-liquidity items
        if not reached_cutoff and next_seq_offset < total and budget_left > 0 and not ev.is_set():
            sampled = True
            max_probes = min(4, budget_left)
            probe_off = min(max(next_seq_offset, int(est_needed * 0.85)), max(0, total - 50))
            if probe_off <= next_seq_offset:
                probe_off = min(next_seq_offset + 1000, max(0, total - 50))

            target_off = probe_off
            for _ in range(max_probes):
                if ev.is_set() or budget_left <= 0 or probe_off < 0:
                    break
                probed_offsets.add(probe_off)
                budget_left -= 1
                requests_used += 1
                _report(requests_used, max_requests, f"Поиск границы {target_days}д...")
                try:
                    pr_resp = _call_hist(50, probe_off)
                except ApiAuthError:
                    raise
                except Exception:
                    break
                batch = list(pr_resp.get("prices") or [])
                if not batch:
                    break
                collected.extend(batch)
                b_oldest, _ = self._history_dt_bounds(batch)
                target_off = probe_off
                if b_oldest is not None and b_oldest <= target_cutoff:
                    reached_cutoff = True
                    break
                if probe_off >= max(0, total - 50):
                    break

                # Extrapolate remaining distance proportionally
                if b_oldest is not None and p0_newest is not None:
                    covered_h = max(0.1, (p0_newest - b_oldest).total_seconds() / 3600.0)
                    target_h = float(target_days) * 24.0
                    ratio = min(4.0, max(1.3, target_h / covered_h))
                    next_probe = min(int(probe_off * ratio), max(0, total - 50))
                else:
                    next_probe = min(probe_off * 2, max(0, total - 50))
                if next_probe <= probe_off:
                    break
                probe_off = next_probe

            n_samples = min(10, budget_left)
            if n_samples > 0 and target_off > next_seq_offset and not ev.is_set():
                sample_offsets: list[int] = []
                span_off = target_off - next_seq_offset
                for i in range(1, n_samples + 1):
                    off = int(next_seq_offset + span_off * ((i / (n_samples + 1)) ** 1.6))
                    off = max(next_seq_offset, min(target_off, off))
                    if off not in probed_offsets and off not in sample_offsets:
                        sample_offsets.append(off)

                if sample_offsets:
                    pool_samp = self._get_page_pool()
                    futs = {pool_samp.submit(_call_hist, 50, off): off for off in sample_offsets}
                    try:
                        for fut in as_completed(futs):
                            if ev.is_set():
                                break
                            try:
                                s_resp = fut.result()
                                s_batch = list(s_resp.get("prices") or [])
                                if s_batch:
                                    collected.extend(s_batch)
                            except ApiAuthError:
                                for pf in futs:
                                    pf.cancel()
                                raise
                            except Exception:
                                pass
                            requests_used += 1
                            _report(
                                requests_used,
                                max_requests,
                                f"Догрузка выборки ({requests_used}/{max_requests})...",
                            )
                    finally:
                        if ev.is_set():
                            for pf in futs:
                                pf.cancel()

        if ev.is_set():
            return self.cache.get_history_any_age(item_id, mode=config.mode, region=config.region), existing_meta

        self.cache.set_history(
            item_id,
            collected,
            mode=config.mode,
            region=config.region,
            merge=True,
            total=total,
            sampled=sampled,
        )
        if save_cache:
            self.cache.save()
        return (
            self.cache.get_history_any_age(item_id, mode=config.mode, region=config.region),
            self.cache.get_history_meta(item_id, mode=config.mode, region=config.region, now_utc=now_dt),
        )

    def _check_and_exclude_if_stale(self, item: ItemInfo, config: MonitorConfig) -> bool:
        """Check 1-item history; exclude from catalog if never sold or >90d stale."""
        cached_any = self.cache.get_history_any_age(item.item_id, mode=config.mode, region=config.region)
        if cached_any:
            stale_cached, reason_cached = is_history_stale_or_empty(cached_any, max_age_days=90)
            if not stale_cached:
                self.cache.mark_tradable(item.item_id, region=config.region)
                self._note_classified()
                return False
            if self.cache.get_history(item.item_id, mode=config.mode, region=config.region) is not None:
                self.cache.mark_excluded(item.item_id, reason_cached, region=config.region)
                if self.catalog.exclude_id(item.item_id):
                    self.event_queue.put(("catalog_updated",))
                with self._state_lock:
                    self._hot_ids.discard(item.item_id)
                self._note_classified()
                return True

        hist_resp = self.api.get_history(
            config.region,
            item.item_id,
            limit=1,
            stop_event=self._stop_event,
        )
        if self._stop_event.is_set():
            return False
        prices = hist_resp.get("prices") or []
        stale, reason = is_history_stale_or_empty(prices, max_age_days=90)
        if stale:
            self.cache.mark_excluded(item.item_id, reason, region=config.region)
            if self.catalog.exclude_id(item.item_id):
                self.event_queue.put(("catalog_updated",))
            with self._state_lock:
                self._hot_ids.discard(item.item_id)
            self._note_classified()
            return True
        self.cache.mark_tradable(item.item_id, region=config.region)
        self._note_classified()
        return False

    def _scan_one_item(
        self,
        item: ItemInfo,
        is_watchlist: bool,
        config: MonitorConfig,
        max_lots_override: int | None = None,
    ) -> list[DealResult]:
        if self._stop_event.is_set():
            return []

        is_deep = item.item_id in DEEP_QLT_SCAN_IDS
        max_lots = (
            max_lots_override
            if max_lots_override is not None
            else (
                DEEP_QLT_MAX_LOTS
                if is_deep
                else (600 if is_watchlist else (400 if item.category == "artefact" else 200))
            )
        )
        target_price = config.watchlist.get(item.item_id) if is_watchlist else None
        need_history = target_price is None or target_price <= 0
        cached_hist = (
            self.cache.get_history(item.item_id, mode=config.mode, region=config.region)
            if need_history
            else []
        )

        stale_hist: list[dict] = []
        if need_history and cached_hist is None:
            stale_ts = self.cache.get_history_ts(item.item_id, mode=config.mode, region=config.region)
            if stale_ts is not None and (time.time() - stale_ts) < 604800.0:
                stale_hist = self.cache.get_history_any_age(item.item_id, mode=config.mode, region=config.region)

        with self._state_lock:
            is_hot = item.item_id in self._hot_ids

        # If item is already known hot/watchlist and neither fresh nor <72h history is cached, fetch both concurrently
        prefetched_hist: list[dict] | None = None
        if need_history and cached_hist is None and not stale_hist and (is_watchlist or is_hot):
            hist_pool = self._get_hist_pool()
            hist_fut = hist_pool.submit(
                self._fetch_item_history,
                config.region,
                item.item_id,
                self._stop_event,
            )
            try:
                lots_resp = self._fetch_lots_paginated(
                    config.region,
                    item.item_id,
                    max_lots=max_lots,
                    category=item.category,
                )
            except BaseException:
                hist_fut.cancel()
                raise
            if self._stop_event.is_set():
                hist_fut.cancel()
                return []
            fetched_prices, fetched_total = hist_fut.result()
            if self._stop_event.is_set():
                return []
            with self._state_lock:
                self._cycle_hist_fetches += 1
            prefetched_hist = fetched_prices
            self.cache.set_history(
                item.item_id,
                prefetched_hist,
                mode=config.mode,
                region=config.region,
                merge=is_deep,
                total=fetched_total,
            )
            if is_deep:
                prefetched_hist = self.cache.get_history_any_age(item.item_id, mode=config.mode, region=config.region)
        else:
            lots_resp = self._fetch_lots_paginated(
                config.region,
                item.item_id,
                max_lots=max_lots,
                category=item.category,
            )

        if self._stop_event.is_set():
            return []
        was_404_fn = getattr(self.api, "was_recent_404", None)
        if not lots_resp and callable(was_404_fn) and was_404_fn(config.region, item.item_id):
            return []

        lots = lots_resp.get("lots") or []
        total_lots = int(lots_resp.get("total", len(lots)))
        self.set_cached_lots(config.mode, config.region, item.item_id, total_lots, lots)
        buyout_lots = [lt for lt in lots if int(lt.get("buyoutPrice") or 0) > 0]

        if total_lots > 0 or buyout_lots:
            if config.mode == "prod" and not self.cache.is_verified_tradable(item.item_id, region=config.region):
                self.cache.mark_tradable(item.item_id, region=config.region)
                self._note_classified()

        if not buyout_lots:
            if not is_watchlist and total_lots == 0:
                if config.mode == "prod" and not self.cache.is_verified_tradable(item.item_id, region=config.region):
                    if self._check_and_exclude_if_stale(item, config):
                        return []
                    if self._stop_event.is_set():
                        return []
                self.cache.mark_dead(item.item_id, mode=config.mode, region=config.region)
                with self._state_lock:
                    self._hot_ids.discard(item.item_id)
            return []

        with self._state_lock:
            self._hot_ids.add(item.item_id)
        self.cache.unmark_dead(item.item_id, mode=config.mode, region=config.region)

        history_prices: list[dict] = []
        precomputed_bundle: dict | None = None
        history_known = True
        used_stale_fastpath = False
        if need_history:
            if prefetched_hist is not None:
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
            elif cached_hist is not None:
                with self._state_lock:
                    self._cycle_hist_hits += 1
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
            elif stale_hist:
                with self._state_lock:
                    self._cycle_hist_hits += 1
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
                used_stale_fastpath = True
            else:
                fetched_prices, fetched_total = self._fetch_item_history(
                    config.region,
                    item.item_id,
                    stop_event=self._stop_event,
                )
                if self._stop_event.is_set():
                    return []
                with self._state_lock:
                    self._cycle_hist_fetches += 1
                self.cache.set_history(
                    item.item_id,
                    fetched_prices,
                    mode=config.mode,
                    region=config.region,
                    merge=is_deep,
                    total=fetched_total,
                )
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
        else:
            fresh_hist = self.cache.get_history(item.item_id, mode=config.mode, region=config.region)
            if fresh_hist is not None:
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
            else:
                history_known = False

        eval_min_pct = (
            max(0.0, config.min_profit_pct - 3.0)
            if used_stale_fastpath
            else config.min_profit_pct
        )
        # Fast evaluation memoization: skip expensive evaluate_lots() when lots, history_ts, and pricing params are unchanged
        hist_ts_cur = self.cache.get_history_ts(item.item_id, mode=config.mode, region=config.region)
        buyout_sig = (
            len(buyout_lots),
            tuple(
                (
                    int(lt.get("amount") or 1),
                    int(lt.get("buyoutPrice") or 0),
                    lt.get("endTime", ""),
                    (lt.get("additional") or {}).get("qlt"),
                    (lt.get("additional") or {}).get("ptn") or (lt.get("additional") or {}).get("upgrade_level"),
                )
                for lt in buyout_lots
            ),
        )
        eval_key = (
            config.mode,
            config.region,
            buyout_sig,
            hist_ts_cur,
            used_stale_fastpath,
            config.commission_pct,
            eval_min_pct,
            config.min_profit_total,
            target_price,
            is_watchlist,
            history_known,
        )
        cached_eval = None
        with self._state_lock:
            entry = self._eval_cache.get(item.item_id)
            if entry is not None and entry[0] == eval_key:
                self._eval_cache.move_to_end(item.item_id)
                cached_eval = [replace(d) for d in entry[1]]

        if cached_eval is not None:
            deals = cached_eval
        else:
            deals = evaluate_lots(
                item=item,
                lots=buyout_lots,
                history_prices=history_prices,
                commission_pct=config.commission_pct,
                min_profit_pct=eval_min_pct,
                min_profit_total=config.min_profit_total,
                target_unit_price=target_price,
                is_watchlist=is_watchlist,
                history_known=history_known,
                history_sampled=self.cache.is_history_sampled(item.item_id, mode=config.mode, region=config.region),
                _precomputed_hist=precomputed_bundle,
            )
            if (not used_stale_fastpath) or (not deals):
                with self._state_lock:
                    self._eval_cache[item.item_id] = (eval_key, [replace(d) for d in deals])
                    self._eval_cache.move_to_end(item.item_id)
                    while len(self._eval_cache) > 1500:
                        self._eval_cache.popitem(last=False)

        # Confirm candidate deals against fresh /history when we skipped it via stale-history fastpath,
        # but only if at least one candidate passes the user's active quality/upgrade/profit filters.
        if used_stale_fastpath and deals and not self._stop_event.is_set():
            allowed_q = set(config.allowed_qualities)
            allowed_u = set(config.allowed_upgrades) if config.allowed_upgrades is not None else None
            rel_floor = max(0, int(config.min_reliability) - 15)
            has_visible_candidate = any(
                deal_matches_filters(
                    d,
                    allowed_qualities=allowed_q,
                    min_upgrade=config.min_upgrade_level,
                    max_upgrade=config.max_upgrade_level,
                    allowed_upgrades=allowed_u,
                    item=item,
                )
                and d.profit_total >= config.min_profit_total
                and d.reliability_score >= rel_floor
                for d in deals
            )
            if has_visible_candidate:
                fetched_prices, fetched_total = self._fetch_item_history(
                    config.region,
                    item.item_id,
                    stop_event=self._stop_event,
                )
                if self._stop_event.is_set():
                    return []
                with self._state_lock:
                    self._cycle_hist_fetches += 1
                self.cache.set_history(
                    item.item_id,
                    fetched_prices,
                    mode=config.mode,
                    region=config.region,
                    merge=is_deep,
                    total=fetched_total,
                )
                history_prices, precomputed_bundle = self.cache.get_eval_history_bundle(
                    item.item_id, mode=config.mode, region=config.region
                )
                deals = evaluate_lots(
                    item=item,
                    lots=buyout_lots,
                    history_prices=history_prices,
                    commission_pct=config.commission_pct,
                    min_profit_pct=config.min_profit_pct,
                    min_profit_total=config.min_profit_total,
                    target_unit_price=target_price,
                    is_watchlist=is_watchlist,
                    history_known=history_known,
                    history_sampled=self.cache.is_history_sampled(item.item_id, mode=config.mode, region=config.region),
                    _precomputed_hist=precomputed_bundle,
                )
            else:
                deals = [d for d in deals if d.profit_pct >= config.min_profit_pct]

        # Update liquidity tier, stagnation streak & max lot value for smart scheduling
        lot_sig = (
            total_lots,
            tuple((int(lt.get("amount") or 1), int(lt.get("buyoutPrice") or 0)) for lt in buyout_lots[:5]),
        )
        if precomputed_bundle is not None:
            sales_24h = int(precomputed_bundle["sales_24h_total"])
            max_val = float(precomputed_bundle["max_hist_price"])
            for lt in buyout_lots:
                bo = float(lt.get("buyoutPrice") or 0)
                if bo > max_val:
                    max_val = bo
        else:
            hist_for_liq = (
                history_prices
                if history_prices
                else self.cache.get_history_any_age(item.item_id, mode=config.mode, region=config.region)
            )
            sales_24h, max_val = compute_liquidity_and_max_lot(hist_for_liq, buyout_lots)

        with self._state_lock:
            prev_sig = self._item_lot_sig.get(item.item_id)
            changed = prev_sig is not None and lot_sig != prev_sig
            self._item_lot_sig[item.item_id] = lot_sig
            self._item_sales_24h[item.item_id] = sales_24h
            if deals:
                self._item_deal_hits[item.item_id] = self._item_deal_hits.get(item.item_id, 0) + 1
                unchanged_streak = 0
            elif changed:
                unchanged_streak = 0
            elif prev_sig is not None:
                unchanged_streak = self._item_unchanged_streak.get(item.item_id, 0) + 1
            else:
                unchanged_streak = 0
            self._item_unchanged_streak[item.item_id] = unchanged_streak
            if max_val > 0:
                self._item_max_value[item.item_id] = max(self._item_max_value.get(item.item_id, 0.0), max_val)
            if is_watchlist or deals or changed or sales_24h >= 8:
                self._item_tier[item.item_id] = 0
            elif total_lots >= 15:
                if unchanged_streak >= 5 and sales_24h == 0:
                    self._item_tier[item.item_id] = 2
                elif unchanged_streak >= 2 and sales_24h < 4:
                    self._item_tier[item.item_id] = 1
                else:
                    self._item_tier[item.item_id] = 0
            elif total_lots >= 3 or sales_24h >= 2:
                self._item_tier[item.item_id] = 2 if (unchanged_streak >= 4 and sales_24h == 0) else 1
            else:
                self._item_tier[item.item_id] = 2

        return deals

    @staticmethod
    def _flatten_active_deals(deals_by_item: dict[str, list[DealResult]]) -> list[DealResult]:
        now_utc = datetime.now(timezone.utc)
        active: list[DealResult] = []
        for item_id, item_deals in list(deals_by_item.items()):
            kept: list[DealResult] = []
            for d in item_deals:
                if d.end_time_iso:
                    d.end_time_str = format_remaining_time(d.end_time_iso, now_utc=now_utc)
                    if d.end_time_str == "истёк":
                        continue
                kept.append(d)
            if kept:
                deals_by_item[item_id] = kept
                active.extend(kept)
            else:
                deals_by_item.pop(item_id, None)
        active.sort(key=lambda d: (d.profit_total, d.profit_pct), reverse=True)
        return active

    @staticmethod
    def _visible_deal_item_ids(
        deals_by_item: dict[str, list[DealResult]],
        cfg: MonitorConfig,
    ) -> set[str]:
        allowed_q = set(cfg.allowed_qualities)
        allowed_u = set(cfg.allowed_upgrades) if cfg.allowed_upgrades is not None else None
        out: set[str] = set()
        for item_id, item_deals in deals_by_item.items():
            for d in item_deals:
                if (
                    deal_matches_filters(
                        d,
                        allowed_qualities=allowed_q,
                        min_upgrade=cfg.min_upgrade_level,
                        max_upgrade=cfg.max_upgrade_level,
                        allowed_upgrades=allowed_u,
                    )
                    and d.reliability_score >= cfg.min_reliability
                    and d.profit_total >= cfg.min_profit_total
                ):
                    out.add(item_id)
                    break
        return out

    def _run_loop(self, initial_config: MonitorConfig) -> None:
        cycle_num = 0
        deals_by_item: dict[str, list[DealResult]] = {}
        last_api_cfg = (
            initial_config.mode,
            initial_config.client_id,
            initial_config.client_secret,
            initial_config.bearer_token,
            initial_config.speed,
        )
        pool: ThreadPoolExecutor | None = None
        pool_workers = 0

        try:
            while not self._stop_event.is_set():
                cycle_num += 1
                config = self._get_config_snapshot()
                api_cfg = (
                    config.mode,
                    config.client_id,
                    config.client_secret,
                    config.bearer_token,
                    config.speed,
                )
                if api_cfg != last_api_cfg:
                    self.api.configure(
                        mode=config.mode,
                        client_id=config.client_id,
                        client_secret=config.client_secret,
                        bearer_token=config.bearer_token,
                        speed=config.speed,
                    )
                    last_api_cfg = api_cfg

                preset = SPEED_PRESETS.get(config.speed, SPEED_PRESETS["auto_max"])
                workers = int(preset["workers"])
                if pool is None or workers != pool_workers:
                    if pool is not None:
                        pool.shutdown(wait=False, cancel_futures=True)
                    pool = ThreadPoolExecutor(max_workers=workers)
                    pool_workers = workers

                items_queue, skipped_dead, skipped_cold, skipped_cheap = (
                    self._build_scan_queue(
                        config,
                        cycle_num,
                        active_deal_ids=self._visible_deal_item_ids(deals_by_item, config),
                    )
                )
                with self._state_lock:
                    skipped_filtered = self._last_queue_filtered
                    selected_cat_ids = set(self._last_selected_cat_ids)
                    self._cycle_hist_hits = 0
                    self._cycle_hist_fetches = 0
                total = len(items_queue)
                skipped_total = skipped_dead + skipped_cold + skipped_cheap + skipped_filtered

                # Prune deals ONLY for unchecked categories or permanently excluded items
                # (keep deals for warm/cold items skipped in this cycle!)
                all_selected_ids = set(config.watchlist.keys()) | selected_cat_ids
                pruned = False
                for old_id in [k for k in deals_by_item if k not in all_selected_ids]:
                    del deals_by_item[old_id]
                    pruned = True
                if pruned:
                    snap = self._flatten_active_deals(deals_by_item)
                    self._seen_lot_keys = {d.lot_key for d in snap}
                    self.event_queue.put(("deals_update", snap, 0))

                if total == 0:
                    self.event_queue.put(
                        ("status", "Нет предметов для скана — выберите категории или добавьте в Избранное.")
                    )
                    self._stop_event.wait(2.0)
                    continue

                skip_parts = []
                if skipped_cold:
                    skip_parts.append(f"{skipped_cold} холодн.")
                if skipped_cheap:
                    skip_parts.append(f"{skipped_cheap} дешёвых")
                if skipped_filtered:
                    skip_parts.append(f"{skipped_filtered} по фильтру")
                if skipped_dead:
                    skip_parts.append(f"{skipped_dead} пустых")
                skip_txt = f" (пропущено: {', '.join(skip_parts)})" if skip_parts else ""
                self.event_queue.put(
                    ("status", f"Круг #{cycle_num}: скан {total} предм.{skip_txt}...")
                )

                checked = 0
                cycle_start_mono = time.monotonic()
                last_ui_push = 0.0
                last_deals_push = 0.0
                last_recheck_mono = cycle_start_mono
                item_last_scan_mono: dict[str, float] = {}
                deals_dirty = False
                urgent_deal_dirty = False
                last_item_name = items_queue[0][0].name_ru
                max_in_flight = max(workers, workers + 6)
                queue_iter = iter(items_queue)
                pending: dict[Future, ItemInfo] = {}
                recheck_futs: set[Future] = set()

                def _build_metrics(now_mono: float) -> dict[str, object]:
                    elapsed = max(0.001, now_mono - cycle_start_mono)
                    ips = checked / elapsed if checked > 0 else 0.0
                    eta = ((total - checked) / ips) if (ips > 0.05 and checked < total) else (0.0 if checked >= total else None)
                    with self._state_lock:
                        hits = self._cycle_hist_hits
                        fetches = self._cycle_hist_fetches
                        hit_pct = (hits * 100.0 / (hits + fetches)) if (hits + fetches) > 0 else 0.0
                        m: dict[str, object] = {
                            "items_per_sec": round(ips, 2),
                            "eta_sec": round(eta, 1) if eta is not None else None,
                            "skipped_dead": skipped_dead,
                            "skipped_cold": skipped_cold,
                            "skipped_cheap": skipped_cheap,
                            "skipped_filtered": skipped_filtered,
                            "skipped_total": skipped_total,
                            "cache_hit_pct": round(hit_pct, 1),
                            "cycle_num": cycle_num,
                            "cycle_elapsed_sec": round(elapsed, 2),
                        }
                        self._scan_metrics = m
                        return dict(m)

                def _flush_deals_if_dirty(now_mono: float) -> None:
                    nonlocal last_deals_push, deals_dirty, urgent_deal_dirty
                    if not deals_dirty:
                        return
                    min_gap = 0.35 if urgent_deal_dirty else 0.75
                    if last_deals_push > 0.0 and (now_mono - last_deals_push < min_gap):
                        return
                    last_deals_push = now_mono
                    deals_dirty = False
                    urgent_deal_dirty = False
                    snapshot = self._flatten_active_deals(deals_by_item)
                    live_cfg = self._get_config_snapshot()
                    allowed_q = set(live_cfg.allowed_qualities)
                    allowed_u = set(live_cfg.allowed_upgrades) if live_cfg.allowed_upgrades is not None else None
                    visible_keys = {
                        d.lot_key
                        for d in snapshot
                        if deal_matches_filters(
                            d,
                            allowed_qualities=allowed_q,
                            min_upgrade=live_cfg.min_upgrade_level,
                            max_upgrade=live_cfg.max_upgrade_level,
                            allowed_upgrades=allowed_u,
                        )
                        and d.reliability_score >= live_cfg.min_reliability
                        and d.profit_total >= live_cfg.min_profit_total
                    }
                    new_keys = visible_keys - self._seen_lot_keys
                    if new_keys:
                        self._seen_lot_keys.update(new_keys)
                    self.event_queue.put(("deals_update", snapshot, len(new_keys)))

                for _ in range(max_in_flight):
                    pair = next(queue_iter, None)
                    if pair is None:
                        break
                    it_0, is_wl_0 = pair
                    pending[pool.submit(self._scan_one_item, it_0, is_wl_0, config)] = it_0

                while pending and not self._stop_event.is_set():
                    done, _ = wait(pending.keys(), timeout=0.4, return_when=FIRST_COMPLETED)
                    now = time.monotonic()
                    cd = float(getattr(self.api.limiter, "cooldown_remaining", 0.0))

                    if not done:
                        _flush_deals_if_dirty(now)
                        if now - last_ui_push >= 0.35:
                            last_ui_push = now
                            total_active = sum(len(v) for v in deals_by_item.values())
                            self.event_queue.put(
                                (
                                    "progress",
                                    checked,
                                    total,
                                    skipped_dead,
                                    total_active,
                                    self.api.limiter.current_rps,
                                    last_item_name,
                                    self.api.limiter.last_remaining,
                                    self.api.limiter.last_limit,
                                    cd,
                                    _build_metrics(now),
                                )
                            )
                        continue

                    for fut in done:
                        it = pending.pop(fut)
                        is_recheck = fut in recheck_futs
                        if is_recheck:
                            recheck_futs.discard(fut)
                        last_item_name = it.name_ru
                        item_last_scan_mono[it.item_id] = now
                        if self._stop_event.is_set():
                            continue
                        try:
                            deals = fut.result()
                            old_keys = [d.lot_key for d in deals_by_item.get(it.item_id, [])]
                            new_keys_list = [d.lot_key for d in deals]
                            if deals:
                                deals_by_item[it.item_id] = deals
                            elif it.item_id in deals_by_item:
                                del deals_by_item[it.item_id]
                            if old_keys != new_keys_list:
                                deals_dirty = True
                                if any(k not in self._seen_lot_keys for k in new_keys_list):
                                    urgent_deal_dirty = True
                        except ApiAuthError as exc:
                            self.event_queue.put(("error", str(exc)))
                            self._stop_event.set()
                            break
                        except ApiError as exc:
                            self.event_queue.put(("status", f"API предупреждение ({it.name_ru}): {exc}"))
                        except Exception as exc:
                            self.event_queue.put(("status", f"Ошибка ({it.name_ru}): {exc}"))

                        if not is_recheck:
                            checked += 1
                            if not self._stop_event.is_set():
                                nxt = next(queue_iter, None)
                                if nxt is not None:
                                    nxt_it, nxt_wl = nxt
                                    pending[pool.submit(self._scan_one_item, nxt_it, nxt_wl, config)] = nxt_it

                    if self._stop_event.is_set():
                        break

                    now = time.monotonic()
                    # Mid-cycle re-check of items currently showing visible deals so bought/sold lots clear quickly
                    if cd < 0.5 and (now - last_recheck_mono >= 20.0) and deals_by_item:
                        last_recheck_mono = now
                        pending_ids = {p_it.item_id for p_it in pending.values()}
                        live_recheck_cfg = self._get_config_snapshot()
                        visible_ids = self._visible_deal_item_ids(deals_by_item, live_recheck_cfg)
                        recheck_count = 0
                        for active_id in list(visible_ids):
                            if recheck_count >= 3:
                                break
                            if active_id in pending_ids:
                                continue
                            if (now - item_last_scan_mono.get(active_id, 0.0)) < 18.0:
                                continue
                            active_it = self.catalog.by_id.get(active_id)
                            if active_it is not None:
                                is_wl_act = active_id in config.watchlist
                                recheck_max = (
                                    200
                                    if (
                                        not is_wl_act
                                        and active_it.category != "artefact"
                                        and active_id not in DEEP_QLT_SCAN_IDS
                                    )
                                    else None
                                )
                                rf = pool.submit(
                                    self._scan_one_item,
                                    active_it,
                                    is_wl_act,
                                    config,
                                    max_lots_override=recheck_max,
                                )
                                pending[rf] = active_it
                                recheck_futs.add(rf)
                                item_last_scan_mono[active_id] = now
                                recheck_count += 1

                    _flush_deals_if_dirty(now)

                    if now - last_ui_push >= 0.35 or checked == total:
                        last_ui_push = now
                        total_active = sum(len(v) for v in deals_by_item.values())
                        self.event_queue.put(
                            (
                                "progress",
                                checked,
                                total,
                                skipped_dead,
                                total_active,
                                self.api.limiter.current_rps,
                                last_item_name,
                                self.api.limiter.last_remaining,
                                self.api.limiter.last_limit,
                                cd,
                                _build_metrics(now),
                            )
                        )

                if self._stop_event.is_set():
                    for fut in pending:
                        fut.cancel()
                    break

                cycle_deals = self._flatten_active_deals(deals_by_item)
                live_cfg = self._get_config_snapshot()
                allowed_q = set(live_cfg.allowed_qualities)
                allowed_u = set(live_cfg.allowed_upgrades) if live_cfg.allowed_upgrades is not None else None
                current_keys = {
                    d.lot_key
                    for d in cycle_deals
                    if deal_matches_filters(
                        d,
                        allowed_qualities=allowed_q,
                        min_upgrade=live_cfg.min_upgrade_level,
                        max_upgrade=live_cfg.max_upgrade_level,
                        allowed_upgrades=allowed_u,
                    )
                    and d.reliability_score >= live_cfg.min_reliability
                    and d.profit_total >= live_cfg.min_profit_total
                }
                new_count = len(current_keys - self._seen_lot_keys)
                self._seen_lot_keys = current_keys

                self.event_queue.put(("deals_update", cycle_deals, new_count))
                self._save_cache_async()

                delay = max(1, int(live_cfg.cycle_delay_sec))
                self.event_queue.put(
                    (
                        "status",
                        f"Круг #{cycle_num} завершён: {len(cycle_deals)} выгодных лотов. Пауза {delay}с...",
                    )
                )
                self._stop_event.wait(delay)
        except Exception as exc:
            self.event_queue.put(("error", f"Ошибка сканера: {exc}"))
        finally:
            if pool is not None:
                pool.shutdown(wait=not self._stop_event.is_set(), cancel_futures=True)
            self._shutdown_aux_pools()
            try:
                self.cache.save()
            except Exception as save_exc:
                self.event_queue.put(("status", f"Предупреждение: не удалось сохранить кэш ({save_exc})"))
            self.event_queue.put(("stopped",))
