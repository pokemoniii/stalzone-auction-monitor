"""Offline unit & integration tests for STALZONE Auction Monitor."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import tempfile
import threading
import time

from analyzer import (
    ALL_QUALITIES,
    DealResult,
    DiskCache,
    OrderBookEntry,
    analyze_item_market,
    build_order_book,
    compact_lots,
    compute_market_stats,
    deal_matches_filters,
    evaluate_lots,
    format_compact_price,
    format_depth_bar,
    format_local_datetime,
    format_remaining_time,
    format_tier_label,
    format_time_ago,
    is_history_stale_or_empty,
    make_lot_key,
    merge_history_prices,
)
from api_client import AdaptiveRateLimiter, ApiAuthError, StalzoneApiClient
from catalog import (
    RARITY_HEX_COLORS,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    parse_listing_entries,
    resolve_quality_level,
    resolve_rarity_tier,
)
from gui import (
    MonitorApp,
    UpdateDialog,
    filter_deals,
    parse_target_price,
    parse_upgrade_level,
    resolve_deal_tags,
    resolve_order_book_tags,
    sort_deals,
)
from market_view import (
    cluster_chart_points,
    compute_chart_points,
    compute_pan_window,
    compute_zoom_window,
    filter_and_sort_catalog,
    pick_cluster_bucket_sec,
    sort_order_book_entries,
    sort_sales_records,
)
from monitor import AuctionMonitor, MonitorConfig
from updater import (
    APP_VERSION,
    ReleaseInfo,
    UpdateCheckResult,
    build_windows_updater_script,
    check_for_updates,
    clean_pyinstaller_env,
    download_release_asset,
    format_releases_changelog,
    is_newer_version,
    load_local_changelog,
    parse_releases_payload,
    parse_version,
    select_windows_asset,
)


def test_catalog_parsing_and_search() -> None:
    raw = [
        {
            "data": "/items/misc/40vn.json",
            "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
            "color": "DEFAULT",
            "status": {"state": "NON_DROP"},
        },
        {
            "data": "/items/weapon/pers1.json",
            "name": {"lines": {"ru": "Персональный ствол", "en": "Personal"}},
            "color": "RANK_MASTER",
            "status": {"state": "PERSONAL_ON_GET"},
        },
        {
            "data": "/items/artefact/y1q9.json",
            "name": {"lines": {"ru": "Осколок", "en": "Shard"}},
            "color": "RANK_MASTER",
            "status": {"state": "NONE"},
        },
    ]
    items = parse_listing_entries(raw)
    assert [i.item_id for i in items] == ["40vn", "y1q9"]
    cat = ItemCatalog(items)
    assert cat.search("амми")[0].item_id == "40vn"
    assert len(cat.items_by_categories(["artefact"])) == 1
    assert cat.exclude_id("y1q9") is True
    assert cat.by_id.get("y1q9") is None
    assert len(cat.items_by_categories(["artefact"])) == 0
    cat.apply_exclusions(set())
    assert len(cat.items_by_categories(["artefact"])) == 1
    print("[catalog] OK")


def test_analyzer_math_tiers_and_ceiling() -> None:
    item = ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")
    # 5 real entries + low/high outliers -> anomalies dropped, median = 15000
    hist = [
        {"amount": 1, "price": 1},
        {"amount": 10, "price": 150000},
        {"amount": 5, "price": 75000},
        {"amount": 4, "price": 60000},
        {"amount": 2, "price": 30000},
        {"amount": 3, "price": 45000},
        {"amount": 1, "price": 9999999},
    ]
    stats = compute_market_stats(hist)
    assert stats[(0, 0)]["p50"] == 15000.0

    lots = [
        {"amount": 50, "buyoutPrice": 600000, "startTime": "s1", "endTime": "2026-12-06T12:00:00Z"},
        {"amount": 10, "buyoutPrice": 148000, "startTime": "s2", "endTime": "2026-12-06T12:00:00Z"},
        {"amount": 1, "buyoutPrice": 0, "startTime": "s3", "endTime": "2026-12-06T12:00:00Z"},
    ]
    now = datetime(2026, 12, 6, 10, 30, tzinfo=timezone.utc)
    deals = evaluate_lots(item, lots, hist, commission_pct=5.0, min_profit_pct=8.0, now_utc=now)
    assert len(deals) == 1
    d = deals[0]
    assert round(d.profit_unit, 2) == 2250.0
    assert round(d.profit_total, 2) == 112500.0
    assert round(d.profit_pct, 2) == 18.75
    assert d.end_time_str == "1ч 30м"

    # Active-market ceiling: 4 competing active lots at 12000 cap old 15000 history -> no fake profit!
    crowded_lots = [
        {"amount": 1, "buyoutPrice": 11800},
        {"amount": 1, "buyoutPrice": 12000},
        {"amount": 1, "buyoutPrice": 12000},
        {"amount": 1, "buyoutPrice": 12000},
    ]
    no_deals = evaluate_lots(item, crowded_lots, hist, commission_pct=5.0, min_profit_pct=8.0, now_utc=now)
    assert len(no_deals) == 0, f"Active ceiling should prevent fake profit: {no_deals}"

    # Strict tier isolation: qlt=0 lot must NOT use qlt=3 history
    art = ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")
    art_hist = [
        {"amount": 1, "price": 500000, "additional": {"qlt": 3, "ptn": 10}},
        {"amount": 1, "price": 510000, "additional": {"qlt": 3, "ptn": 10}},
        {"amount": 1, "price": 520000, "additional": {"qlt": 3, "ptn": 10}},
        {"amount": 1, "price": 510000, "additional": {"qlt": 3, "ptn": 10}},
        {"amount": 1, "price": 510000, "additional": {"qlt": 3, "ptn": 10}},
    ]
    art_lots = [
        {"amount": 1, "buyoutPrice": 50000, "additional": {"qlt": 0, "ptn": 0}},
        {"amount": 1, "buyoutPrice": 400000, "additional": {"qlt": 3, "ptn": 10, "stats_random": 0.5}},
    ]
    art_deals = evaluate_lots(art, art_lots, art_hist, commission_pct=5.0, min_profit_pct=5.0)
    assert len(art_deals) == 1
    assert art_deals[0].buyout_price == 400000
    assert art_deals[0].market_unit == 510000.0
    assert "Редк." in art_deals[0].display_name and "+10" in art_deals[0].display_name and "ролл" in art_deals[0].display_name
    assert format_remaining_time("2026-12-06T10:30:20Z", now_utc=now) == "<1м"

    stale_empty, r1 = is_history_stale_or_empty([], max_age_days=90, now_utc=now)
    assert stale_empty and r1 == "never_sold"
    old_ts = (now - timedelta(days=120)).isoformat()
    stale_old, r2 = is_history_stale_or_empty([{"amount": 1, "price": 1000, "time": old_ts}], max_age_days=90, now_utc=now)
    assert stale_old and r2.startswith("stale_")
    recent_ts = (now - timedelta(days=5)).isoformat()
    stale_rec, r3 = is_history_stale_or_empty([{"amount": 1, "price": 1000, "time": recent_ts}], max_age_days=90, now_utc=now)
    assert not stale_rec and r3 == "recent"
    print("[analyzer] OK")


def test_disk_cache_v2_namespaced() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        hp = Path(tmp) / "hist.json"
        dp = Path(tmp) / "dead.json"
        # Legacy v1 un-namespaced file must be discarded cleanly
        hp.write_text(json.dumps({"40vn": {"ts": time.time(), "prices": [{"amount": 1, "price": 1000}]}}), encoding="utf-8")

        c = DiskCache(hp, dp, history_ttl_sec=60, dead_ttl_sec=60)
        assert c.get_history("40vn", mode="prod", region="ru") is None

        c.set_history("40vn", [{"amount": 1, "price": 15000}], mode="prod", region="ru", now=1000.0)
        c.set_history("40vn", [{"amount": 1, "price": 1000}], mode="demo", region="ru", now=1000.0)
        c.mark_dead("dead1", mode="prod", region="ru", now=1000.0)
        c.save()

        c2 = DiskCache(hp, dp, history_ttl_sec=60, dead_ttl_sec=60)
        assert c2.get_history("40vn", mode="prod", region="ru", now=1030.0) == [{"amount": 1, "price": 15000}]
        assert c2.get_history("40vn", mode="demo", region="ru", now=1030.0) == [{"amount": 1, "price": 1000}]
        assert c2.get_history("40vn", mode="prod", region="ru", now=1100.0) is None
        assert c2.is_dead("dead1", mode="prod", region="ru", now=1030.0) is True
        assert c2.is_dead("dead1", mode="demo", region="ru", now=1030.0) is False
        assert c2.is_dead("dead1", mode="prod", region="ru", now=1100.0) is False

        c2.mark_excluded("barter_gun", "never_sold")
        c2.mark_tradable("40vn")
        c2.save()

        c3 = DiskCache(hp, dp, history_ttl_sec=60, dead_ttl_sec=60)
        assert "barter_gun" in c3.get_excluded_ids()
        assert c3.is_verified_tradable("40vn") is True
        assert c3.clear_excluded() == 1
        assert len(c3.get_excluded_ids()) == 0
    print("[disk_cache] OK")


def test_rate_limiter_token_bucket() -> None:
    lim = AdaptiveRateLimiter(initial_rps=6.0, max_rps=6.6, min_rps=1.0, burst=12)
    t0 = time.perf_counter()
    for _ in range(10):
        lim.acquire()
    burst_dt = time.perf_counter() - t0
    assert burst_dt < 0.08, f"Token-bucket burst should be instant, took {burst_dt:.3f}s"

    lim.on_rate_limit(retry_after=0.05)
    assert lim.target_rps == 3.0
    for _ in range(10):
        lim.on_success()
    assert lim.target_rps > 3.0

    future_ms = int((time.time() + 1.5) * 1000)
    lim.on_headers(remaining=10, reset_ms=future_ms, limit=400)
    assert lim.last_remaining == 10
    assert lim.last_limit == 400
    assert lim._cooldown_until > time.monotonic()
    print("[rate_limiter] OK")


class _MockLimiter:
    current_rps = 6.2
    last_remaining = 380
    last_limit = 400


class _MockApi:
    def __init__(self) -> None:
        self.limiter = _MockLimiter()
        self.lots_calls: list[str] = []
        self.hist_calls: list[str] = []

    def configure(self, **_kwargs) -> None:
        pass

    def get_lots(self, region: str, item_id: str, limit: int = 100, stop_event=None) -> dict:
        self.lots_calls.append(item_id)
        if item_id == "40vn":
            return {"total": 1, "lots": [{"amount": 10, "buyoutPrice": 100000, "startTime": "s", "endTime": "e"}]}
        return {"total": 0, "lots": []}

    def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
        self.hist_calls.append(item_id)
        if item_id == "dead1":
            return {"total": 0, "prices": []}
        if item_id == "oos1":
            recent_iso = datetime.now(timezone.utc).isoformat()
            return {"total": 1, "prices": [{"amount": 1, "price": 5000, "time": recent_iso}]}
        return {"total": 5, "prices": [{"amount": 1, "price": 15000}] * 5}


def test_monitor_lazy_history_and_dead_skip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
                ItemInfo("dead1", "Бартерка", "Barter", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("oos1", "НетВСтоке", "OOS", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _MockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru", selected_categories=["misc"], cycle_delay_sec=1, commission_pct=5.0, min_profit_pct=8.0)

        mon.start(cfg)
        deals_seen = []
        deadline = time.time() + 4.0
        cycles = 0
        while time.time() < deadline and cycles < 2:
            try:
                ev = ev_q.get(timeout=0.5)
                if ev[0] == "deals_update":
                    deals_seen.append(ev[1])
                    cycles += 1
            except queue.Empty:
                pass
        mon.stop()
        time.sleep(0.2)

        assert cycles >= 2, f"Expected >= 2 cycles, got {cycles}"
        assert len(deals_seen[0]) == 1 and deals_seen[0][0].item_id == "40vn"
        # dead1 permanently excluded from catalog; oos1 kept in catalog as verified_tradable (temporarily dead)
        assert "dead1" in cache.get_excluded_ids()
        assert cat.by_id.get("dead1") is None
        assert cat.by_id.get("oos1") is not None
        assert cache.is_verified_tradable("oos1") is True
        assert api.hist_calls.count("40vn") == 1
        assert api.lots_calls.count("dead1") == 1
        assert api.lots_calls.count("oos1") == 1
    print("[monitor] OK")


class _IncrementalMockApi:
    def __init__(self) -> None:
        self.limiter = _MockLimiter()
        self.a_calls = 0

    def configure(self, **_kwargs) -> None:
        pass

    def get_lots(self, region: str, item_id: str, limit: int = 100, stop_event=None) -> dict:
        future_end = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        if item_id == "item_a":
            self.a_calls += 1
            if self.a_calls == 1:
                return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 10000, "startTime": "s1", "endTime": future_end}]}
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 9000, "startTime": "s2", "endTime": future_end}]}
        if item_id == "item_b":
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 11000, "startTime": "sb", "endTime": future_end}]}
        return {"total": 0, "lots": []}

    def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
        return {"total": 5, "prices": [{"amount": 1, "price": 15000}] * 5}


def test_monitor_incremental_persistence() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("item_a", "Товар А", "A", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("item_b", "Товар Б", "B", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _IncrementalMockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru", selected_categories=["misc"], cycle_delay_sec=1, commission_pct=5.0, min_profit_pct=5.0)

        mon.start(cfg)
        cycle_deals: list[list] = []
        latest_deals: list = []
        deadline = time.time() + 5.0
        while time.time() < deadline and len(cycle_deals) < 2:
            try:
                ev = ev_q.get(timeout=0.5)
                if ev[0] == "deals_update":
                    latest_deals = ev[1]
                elif ev[0] == "status" and "завершён" in ev[1]:
                    cycle_deals.append(latest_deals)
            except queue.Empty:
                pass
        mon.stop()
        time.sleep(0.2)

        assert len(cycle_deals) >= 2
        c1_keys = {d.lot_key for d in cycle_deals[0]}
        c2_keys = {d.lot_key for d in cycle_deals[1]}
        assert any(k.startswith("item_a|1|10000|") for k in c1_keys)
        assert any(k.startswith("item_b|1|11000|") for k in c1_keys)
        # Cycle 2: old item_a lot replaced by 9000, item_b preserved
        assert not any(k.startswith("item_a|1|10000|") for k in c2_keys)
        assert any(k.startswith("item_a|1|9000|") for k in c2_keys)
        assert any(k.startswith("item_b|1|11000|") for k in c2_keys)
    print("[monitor incremental] OK")


class _TierMockApi:
    def __init__(self) -> None:
        self.limiter = _MockLimiter()
        self.calls: dict[str, int] = {}

    def configure(self, **_kwargs) -> None:
        pass

    def get_lots(self, region: str, item_id: str, limit: int = 100, stop_event=None) -> dict:
        self.calls[item_id] = self.calls.get(item_id, 0) + 1
        end_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        if item_id == "hot1":
            # 16 lots of 150000 rub -> tier 0 (hot) and above min_profit_total, scanned every cycle
            lots = [{"amount": 1, "buyoutPrice": 150000, "startTime": f"s{i}", "endTime": end_iso} for i in range(16)]
            return {"total": 16, "lots": lots}
        if item_id == "cold1":
            # 1 stagnant lot, no deals -> tier 2 (cold), skipped on cycle 2
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 15000, "startTime": "sc", "endTime": end_iso}]}
        if item_id == "cheap1":
            # Cheap 500 rub item -> skipped on cycle 2 when min_profit_total=20000
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 500, "startTime": "sch", "endTime": end_iso}]}
        if item_id == "stack1":
            # Stacked 50 x 15000 = 750000 rub -> NOT skipped on cycle 2!
            return {"total": 1, "lots": [{"amount": 50, "buyoutPrice": 600000, "startTime": "ss", "endTime": end_iso}]}
        return {"total": 0, "lots": []}

    def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
        old_iso = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        if item_id == "cheap1":
            return {"total": 5, "prices": [{"amount": 1, "price": 500, "time": old_iso}] * 5}
        if item_id == "stack1":
            return {"total": 5, "prices": [{"amount": 50, "price": 750000, "time": old_iso}] * 5}
        if item_id == "hot1":
            return {"total": 5, "prices": [{"amount": 1, "price": 150000, "time": old_iso}] * 5}
        return {"total": 5, "prices": [{"amount": 1, "price": 15000, "time": old_iso}] * 5}


def test_monitor_tiering_and_cheap_skip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("hot1", "Горячий", "Hot", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("cold1", "Холодный", "Cold", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("cheap1", "Мелочь", "Cheap", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("stack1", "Стак", "Stack", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _TierMockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["misc"],
            cycle_delay_sec=1,
            commission_pct=5.0,
            min_profit_pct=5.0,
            min_profit_total=20000.0,
        )

        mon.start(cfg)
        cycles_done = 0
        deadline = time.time() + 5.0
        while time.time() < deadline and cycles_done < 2:
            try:
                ev = ev_q.get(timeout=0.5)
                if ev[0] == "status" and "завершён" in ev[1]:
                    cycles_done += 1
            except queue.Empty:
                pass
        mon.stop()
        time.sleep(0.2)

        assert cycles_done >= 2
        assert api.calls.get("hot1", 0) >= 2, f"hot1 should run every cycle: {api.calls}"
        assert api.calls.get("stack1", 0) >= 2, f"stack1 (has deals / high value) should run every cycle: {api.calls}"
        assert api.calls.get("cold1", 0) == 1, f"cold1 should be skipped on cycle 2: {api.calls}"
        assert api.calls.get("cheap1", 0) == 1, f"cheap1 should be skipped on cycle 2: {api.calls}"
    print("[monitor tiering & cheap skip] OK")


def test_anti_rmt_volatility_and_rolls() -> None:
    item = ItemInfo("t1", "Обвес", "Att", "attachment", "Оружейные модули", "RANK_MASTER", "NONE")
    # 1. RMT spikes on 5 sales ([10k, 10k, 10k, 50M, 50M]) -> spikes rejected by 2.5x filter, <4 clean -> skipped
    rmt_hist_few = [{"amount": 1, "price": 10000}] * 3 + [{"amount": 1, "price": 50000000}] * 2
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 12000}], rmt_hist_few) == []

    # 5 real + 2 RMT spikes -> spikes dropped, market stays 10k
    rmt_hist_ok = [{"amount": 1, "price": 10000}] * 5 + [{"amount": 1, "price": 50000000}] * 2
    deals_rmt = evaluate_lots(item, [{"amount": 1, "buyoutPrice": 8000}], rmt_hist_ok, commission_pct=5.0, min_profit_pct=5.0)
    assert len(deals_rmt) == 1 and deals_rmt[0].market_unit == 10000.0

    # 2. Same-buyer wash trade: 4 entries from RMT_Guy at 500k + 5 real at 100k -> wash-trader dropped
    wash_hist = (
        [{"amount": 1, "price": 500000, "additional": {"buyer": "RMT_Guy"}}] * 5
        + [{"amount": 1, "price": 100000, "additional": {"buyer": "Legit1"}}] * 2
        + [{"amount": 1, "price": 100000, "additional": {"buyer": "Legit2"}}] * 2
    )
    # 9 entries total, 5 from RMT_Guy (>50%) at 5x price -> dropped, 4 legit left (<5 without active_ref)
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 120000}], wash_hist) == []

    # 3. Extreme wild swings ([50k, 150k, 55k, 145k, 50k, 150k], vol > 0.50) with <3 active lots -> rejected
    wild_hist = [{"amount": 1, "price": p} for p in (50000, 150000, 55000, 145000, 50000, 150000)]
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 60000}], wild_hist, min_profit_pct=5.0) == []

    # 4. Moderate swings ([80k, 85k, 100k, 115k, 120k, 125k], vol ~ 0.33) -> volatile=True, P35 used
    mod_hist = [{"amount": 1, "price": p} for p in (80000, 85000, 100000, 115000, 120000, 125000)]
    mod_deals = evaluate_lots(item, [{"amount": 1, "buyoutPrice": 70000}], mod_hist, commission_pct=5.0, min_profit_pct=5.0)
    assert len(mod_deals) == 1
    assert mod_deals[0].volatile is True
    assert mod_deals[0].market_source.startswith("⚠ ")
    assert mod_deals[0].market_unit < 100000.0  # P35 < P50

    # 5. Weapon upgrade_level isolation & artifact low-roll conservatism
    wpn = ItemInfo("w1", "ВСС", "VSS", "weapon", "Оружие", "RANK_MASTER", "NONE")
    wpn_hist = [{"amount": 1, "price": 300000, "additional": {"upgrade_level": 5}}] * 5
    wpn_lots = [
        {"amount": 1, "buyoutPrice": 100000, "additional": {"upgrade_level": 0}},
        {"amount": 1, "buyoutPrice": 200000, "additional": {"upgrade_level": 5}},
    ]
    wpn_deals = evaluate_lots(wpn, wpn_lots, wpn_hist, commission_pct=5.0, min_profit_pct=5.0)
    assert len(wpn_deals) == 1 and wpn_deals[0].buyout_price == 200000 and "[+5]" in wpn_deals[0].display_name

    art = ItemInfo("a1", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")
    art_hist = [{"amount": 1, "price": p, "additional": {"qlt": 2}} for p in (100000, 105000, 110000, 115000, 120000)]
    art_hist += [{"amount": 1, "price": 50000, "additional": {"qlt": 0}}] * 5
    # qlt=0 common artifact is tagged is_common_artefact=True so GUI can toggle it in real time
    common_deals = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 20000, "additional": {"qlt": 0}}], art_hist, min_profit_pct=5.0)
    assert len(common_deals) == 1 and common_deals[0].is_common_artefact is True
    art_low = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 80000, "additional": {"qlt": 2, "stats_random": -1.5}}], art_hist, min_profit_pct=5.0)
    assert len(art_low) == 1 and art_low[0].is_common_artefact is False and "ролл" in art_low[0].display_name and art_low[0].market_unit < 110000.0
    print("[anti-RMT, volatility, rolls] OK")


class _PaginatedMockApi:
    def __init__(self) -> None:
        self.limiter = _MockLimiter()
        self.offsets_seen: list[int] = []

    def configure(self, **_kwargs) -> None:
        pass

    def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
        self.offsets_seen.append(offset)
        end_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        if offset == 0:
            lots = [{"amount": 1, "buyoutPrice": 0, "startTime": f"b{i}", "endTime": end_iso} for i in range(199)]
            lots.append({"amount": 1, "buyoutPrice": 11000, "startTime": "p1", "endTime": end_iso})
            return {"total": 250, "lots": lots}
        return {
            "total": 250,
            "lots": [{"amount": 50, "buyoutPrice": 500000, "startTime": "p2", "endTime": end_iso}],
        }

    def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
        return {"total": 5, "prices": [{"amount": 1, "price": 15000}] * 5}


def test_monitor_paginated_lots() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        api = _PaginatedMockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru", watchlist={"40vn": None}, selected_categories=[], commission_pct=5.0, min_profit_pct=5.0)
        deals = mon._scan_one_item(cat.by_id["40vn"], is_watchlist=True, config=cfg)
        assert sorted(api.offsets_seen) == [0, 200], f"Expected both pages fetched, got {api.offsets_seen}"
        assert len(deals) == 2
        assert {d.buyout_price for d in deals} == {11000, 500000}
    print("[monitor pagination] OK")


def test_mixed_tier_isolation_recent_fallback_and_dedup() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    item = ItemInfo("w4jo", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")

    # Mixed history: untiered / upgrade_bonus-only sales around 100k + (3, 15) sales around 1.2M
    mixed_hist = (
        [{"amount": 1, "price": 100000, "additional": {"upgrade_bonus": 0.0}}] * 5
        + [{"amount": 1, "price": 1200000, "additional": {"qlt": 3, "ptn": 15}}] * 8
    )
    # Untiered lot at 105k must NOT be compared to 1.2M tier (0 deals)
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 105000, "additional": {}}], mixed_hist, now_utc=now) == []
    # Untiered lot at 70k uses ~100k market
    untiered_deals = evaluate_lots(
        item,
        [{"amount": 1, "buyoutPrice": 70000, "additional": {}}],
        mixed_hist,
        commission_pct=5.0,
        min_profit_pct=5.0,
        now_utc=now,
    )
    assert len(untiered_deals) == 1 and untiered_deals[0].market_unit == 100000.0

    # Duplicate lot_key deduplication (#18)
    dup_lots = [
        {"amount": 1, "buyoutPrice": 70000, "startTime": "s1", "endTime": "e1", "additional": {}},
        {"amount": 1, "buyoutPrice": 70000, "startTime": "s1", "endTime": "e1", "additional": {}},
    ]
    deduped = evaluate_lots(item, dup_lots, mixed_hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(deduped) == 1

    # Recent 72h outlier fallback (#12): 3 recent @10k + 1 recent spike @50M + 10 older @10k -> falls back to all (10k)
    rec_ts = (now - timedelta(hours=5)).isoformat()
    old_ts = (now - timedelta(days=10)).isoformat()
    fallback_hist = (
        [{"amount": 1, "price": 10000, "time": rec_ts}] * 3
        + [{"amount": 1, "price": 50000000, "time": rec_ts}]
        + [{"amount": 1, "price": 10000, "time": old_ts}] * 10
    )
    fb_stats = compute_market_stats(fallback_hist, now_utc=now)
    assert (0, 0) in fb_stats and fb_stats[(0, 0)]["p50"] == 10000.0
    print("[mixed tier, fallback, dedup] OK")


def test_disk_cache_compaction_dirty_flags_and_region_na() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        hp = Path(tmp) / "hist.json"
        dp = Path(tmp) / "dead.json"
        np = Path(tmp) / "non_auction.json"

        # Legacy v1 non_auction.json should migrate to "ru:"
        np.write_text(
            json.dumps({"_schema": 1, "excluded": {"barter1": "never_sold"}, "tradable": {"40vn": 123.0}}),
            encoding="utf-8",
        )
        c = DiskCache(hp, dp, non_auction_path=np)
        assert "barter1" in c.get_excluded_ids(region="ru")
        assert "barter1" not in c.get_excluded_ids(region="eu")
        assert c.is_verified_tradable("40vn", region="ru") is True
        assert c.is_verified_tradable("40vn", region="eu") is False

        # Compaction strips heavy unused keys like attach/ndmg
        c.set_history(
            "w1",
            [{"amount": 1, "price": 50000, "time": "2026-12-06T00:00:00Z", "additional": {"qlt": 2, "attach": {"a": 1}, "ndmg": 1.0}}],
            mode="prod",
            region="ru",
            now=1000.0,
        )
        c.save()
        saved_hist = c.get_history("w1", mode="prod", region="ru", now=1001.0)
        assert saved_hist == [{"amount": 1, "price": 50000, "time": "2026-12-06T00:00:00Z", "additional": {"qlt": 2}}]

        # Per-file dirty flags: mark_dead + save() must NOT rewrite history_cache.json
        hp.unlink()
        c.mark_dead("d_only", mode="prod", region="ru", now=1000.0)
        c.save()
        assert not hp.exists(), "history_cache.json should not be rewritten when only dead_cache changed"
        assert dp.exists()

        # Region-isolated clear_excluded
        c.mark_excluded("eu_only", "never_sold", region="eu")
        assert c.clear_excluded(region="ru") == 1
        assert "eu_only" in c.get_excluded_ids(region="eu")
    print("[disk_cache compaction & region] OK")


def test_rate_limiter_cooldown_does_not_refill_burst() -> None:
    lim = AdaptiveRateLimiter(initial_rps=6.0, max_rps=6.6, min_rps=1.0, burst=12)
    lim.on_rate_limit(retry_after=0.15)
    assert lim.tokens == 0.0
    # Simulate 1s passing while still in cooldown
    lim._last_refill = time.monotonic() - 1.0
    lim._cooldown_until = time.monotonic() + 0.05
    lim.acquire()
    assert lim.tokens < 1.0, f"Cooldown should not accumulate burst tokens, got {lim.tokens}"
    print("[rate_limiter cooldown] OK")


class _FakeResp:
    def __init__(self, status_code: int, payload: dict | None = None, headers: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}
        self.text = text

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, get_responses: list[_FakeResp], post_responses: list[_FakeResp] | None = None) -> None:
        self._get_responses = list(get_responses)
        self._post_responses = list(post_responses or [])
        self.get_tokens: list[str] = []
        self.post_calls = 0

    def get(self, _url: str, headers=None, params=None, timeout=15):
        self.get_tokens.append((headers or {}).get("Authorization", ""))
        return self._get_responses.pop(0)

    def post(self, _url: str, data=None, timeout=12):
        self.post_calls += 1
        return self._post_responses.pop(0)


def test_api_client_401_refresh_and_429() -> None:
    client = StalzoneApiClient(mode="prod", client_id="cid", client_secret="csec", speed="careful")
    fake_sess = _FakeSession(
        post_responses=[
            _FakeResp(200, {"access_token": "tok_1", "expires_in": 3600}),
            _FakeResp(200, {"access_token": "tok_2", "expires_in": 3600}),
        ],
        get_responses=[
            _FakeResp(401, text="expired"),
            _FakeResp(200, {"total": 1, "lots": []}),
        ],
    )
    client.session = fake_sess  # type: ignore[assignment]
    res = client.get_lots("ru", "40vn", limit=1)
    assert res == {"total": 1, "lots": []}
    assert fake_sess.post_calls == 2
    assert fake_sess.get_tokens == ["Bearer tok_1", "Bearer tok_2"]

    # Stale 401 must NOT wipe a newer _cached_token
    client._cached_token = "tok_new"
    client._token_expires_at = time.time() + 3600
    stale_sess = _FakeSession(
        get_responses=[_FakeResp(401, text="stale"), _FakeResp(200, {"total": 0, "lots": []})],
    )
    client.session = stale_sess  # type: ignore[assignment]
    # Force first request to use tok_old while _cached_token is already tok_new
    orig_get_token = client._get_token
    calls = {"n": 0}

    def _patched_tok() -> str:
        calls["n"] += 1
        return "tok_old" if calls["n"] == 1 else orig_get_token()

    client._get_token = _patched_tok  # type: ignore[method-assign]
    client.get_lots("ru", "40vn", limit=1)
    assert client._cached_token == "tok_new", "Stale 401 must not wipe newly refreshed token"

    # 429 retry + 404 empty
    rl_sess = _FakeSession(
        get_responses=[
            _FakeResp(429, headers={"Retry-After": "0.01"}),
            _FakeResp(404),
        ]
    )
    client.session = rl_sess  # type: ignore[assignment]
    assert client.get_lots("ru", "40vn", limit=1) == {}
    print("[api_client 401 & 429] OK")


def test_monitor_prune_guards_and_no_cache_poisoning() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("wl1", "Избранное", "WL", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("dead1", "Бартерка", "Barter", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _MockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]

        # Demo mode must refuse to prune
        demo_cfg = MonitorConfig(mode="demo", region="ru", watchlist={"wl1": None}, selected_categories=["misc"])
        mon.start_prune(demo_cfg)
        assert "dead1" not in cache.get_excluded_ids(region="ru")

        # Prod prune excludes dead1, skips watchlist wl1
        prod_cfg = MonitorConfig(mode="prod", region="ru", watchlist={"wl1": None}, selected_categories=["misc"])
        mon.start_prune(prod_cfg)
        deadline = time.time() + 3.0
        while mon.is_running and time.time() < deadline:
            time.sleep(0.05)
        assert "dead1" in cache.get_excluded_ids(region="ru")
        assert "wl1" not in cache.get_excluded_ids(region="ru")
        assert "wl1" not in api.lots_calls

        # No cache poisoning when history fetch raises error
        class _ErrHistApi(_MockApi):
            def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
                raise RuntimeError("network timeout")

        cache2 = DiskCache(Path(tmp) / "h2.json", Path(tmp) / "d2.json")
        cat2 = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        mon2 = AuctionMonitor(cat2, _ErrHistApi(), cache2, ev_q)  # type: ignore[arg-type]
        try:
            mon2._scan_one_item(cat2.by_id["40vn"], is_watchlist=True, config=prod_cfg)
        except RuntimeError:
            pass
        assert cache2.get_history("40vn", mode="prod", region="ru") is None
    print("[monitor prune & cache safety] OK")


def test_config_secret_separation_and_gui_helpers() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "config.json"
        cred_path = Path(tmp) / "credentials.json"
        cfg_path.write_text(
            json.dumps({"mode": "prod", "client_id": "123", "client_secret": "sec", "bearer_token": "tok"}),
            encoding="utf-8",
        )
        cfg = MonitorConfig.load(cfg_path, credentials_path=cred_path)
        assert cfg.client_id == "123" and cfg.client_secret == "sec" and cfg.bearer_token == "tok"
        saved_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "client_secret" not in saved_cfg and "client_id" not in saved_cfg
        saved_cred = json.loads(cred_path.read_text(encoding="utf-8"))
        assert saved_cred["client_secret"] == "sec"

    assert parse_target_price("") == (True, None)
    assert parse_target_price("12,5") == (True, 12.5)
    assert parse_target_price("15k") == (False, None)
    assert parse_target_price("-100") == (False, None)

    d_late = DealResult("k1", "i1", "A", "A", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "11ч 40м", False, end_time_iso="2026-12-06T20:00:00Z")
    d_soon = DealResult("k2", "i2", "B", "B", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "2ч 05м", False, end_time_iso="2026-12-06T10:25:00Z")
    d_none = DealResult("k3", "i3", "C", "C", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "—", False, end_time_iso="")
    ordered = sort_deals([d_late, d_none, d_soon], "end_time_str", desc=False)
    assert [d.lot_key for d in ordered] == ["k2", "k1", "k3"]
    print("[config secrets & gui helpers] OK")


def test_order_book_building_and_helpers() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    assert format_depth_bar(0.0, width=8) == "░░░░░░░░"
    assert format_depth_bar(0.05, width=8) == "█░░░░░░░"
    assert format_depth_bar(1.0, width=8) == "████████"

    assert format_time_ago(None, now_utc=now) == "—"
    assert format_time_ago((now - timedelta(seconds=30)).isoformat(), now_utc=now) == "<1м назад"
    assert format_time_ago((now - timedelta(minutes=15)).isoformat(), now_utc=now) == "15м назад"
    assert format_time_ago((now - timedelta(hours=3)).isoformat(), now_utc=now) == "3ч назад"
    assert format_time_ago((now - timedelta(days=2)).isoformat(), now_utc=now) == "2д назад"

    raw_lots = [
        {
            "amount": 10,
            "buyoutPrice": 150000,
            "startPrice": 100000,
            "currentPrice": 0,
            "startTime": "s1",
            "endTime": "2026-12-06T14:00:00Z",
            "additional": {"qlt": 2, "ptn": 5, "buyer": "drop_me", "ndmg": 0.1},
        },
        {
            "amount": 5,
            "buyoutPrice": 60000,
            "startTime": "s2",
            "endTime": "2026-12-06T13:00:00Z",
            "additional": {"qlt": 2, "ptn": 5},
        },
        {
            "amount": 2,
            "buyoutPrice": 32000,
            "startTime": "s3",
            "endTime": "not-an-iso-date",
            "additional": {"qlt": 2, "ptn": 5},
        },
        {
            "amount": 1,
            "buyoutPrice": 10000,
            "startTime": "s_exp",
            "endTime": "2026-12-06T11:00:00Z",  # expired
            "additional": {"qlt": 2, "ptn": 5},
        },
        {
            "amount": 1,
            "buyoutPrice": 18000,
            "startTime": "s_other_tier",
            "endTime": "2026-12-06T15:00:00Z",
            "additional": {"qlt": 3, "ptn": 5},
        },
        {
            "amount": 1,
            "buyoutPrice": 0,  # bid-only
            "startTime": "s_bid",
            "endTime": "2026-12-06T15:00:00Z",
        },
    ]
    compacted = compact_lots(raw_lots)
    assert "buyer" not in (compacted[0].get("additional") or {})
    assert "ndmg" not in (compacted[0].get("additional") or {})
    assert compacted[0]["additional"] == {"qlt": 2, "ptn": 5}

    sel_key = make_lot_key("art1", raw_lots[1])
    hist = [{"amount": 1, "price": 16000, "additional": {"qlt": 2, "ptn": 5}}] * 5
    entries, summary = build_order_book(
        item_id="art1",
        lots=compacted,
        total_lots=6,
        only_tier=(2, 5),
        selected_lot_key=sel_key,
        history_prices=hist,
        commission_pct=5.0,
        now_utc=now,
    )
    assert summary.total_lots == 6
    assert summary.buyout_lots_all == 4  # expired excluded
    assert summary.bid_only_lots == 1
    assert summary.shown_lots == 3  # only (2, 5) tier
    assert summary.shown_units == 17  # 5 + 10 + 2
    assert [e.unit_buyout for e in entries] == [12000.0, 15000.0, 16000.0]
    assert [e.cum_amount for e in entries] == [5, 15, 17]
    assert entries[0].is_selected is True
    assert entries[0].is_profitable is True  # 15000 * 0.95 = 14250 > 12000
    assert entries[2].is_profitable is False
    assert entries[2].end_time_str == "—"
    assert round(entries[0].depth_ratio, 4) == round(5 / 17, 4)
    assert entries[2].depth_ratio == 1.0
    assert summary.min_unit == 12000.0
    assert summary.second_unit == 15000.0
    assert round(summary.spread_to_second_pct or 0.0, 2) == 25.0
    assert summary.active_ceiling == 15000.0
    assert summary.market_unit == 15000.0
    assert summary.market_source == "рынок"
    print("[order_book] OK")


def test_monitor_lots_cache_and_snapshot() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        api = _MockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru", selected_categories=["misc"], commission_pct=5.0, min_profit_pct=5.0)

        # _scan_one_item populates in-memory lots cache
        mon._scan_one_item(cat.by_id["40vn"], is_watchlist=False, config=cfg)
        cached = mon.get_cached_lots("prod", "ru", "40vn")
        assert cached is not None and cached[1] == 1 and len(cached[2]) == 1

        # Even if monitor._stop_event is set (scanner stopped), fetch_item_snapshot works with its own stop_event
        mon._stop_event.set()
        ob_stop = threading.Event()
        cache2 = DiskCache(Path(tmp) / "h2.json", Path(tmp) / "d2.json")
        mon2 = AuctionMonitor(cat, api, cache2, ev_q)  # type: ignore[arg-type]
        mon2._stop_event.set()
        ts, total_lots, lots, hist = mon2.fetch_item_snapshot("40vn", cfg, stop_event=ob_stop)
        assert ts > 0 and total_lots == 1 and len(lots) == 1 and len(hist) == 5
        assert mon2.get_cached_lots("prod", "ru", "40vn") is not None
        assert cache2.get_history("40vn", mode="prod", region="ru") is not None
    print("[monitor lots cache & snapshot] OK")


def test_rarity_colors_and_gui_tags() -> None:
    expected_tiers = {
        "DEFAULT": "#E5E7EB",
        "RANK_NEWBIE": "#4ADE80",
        "RANK_STALKER": "#5B9BFF",
        "RANK_VETERAN": "#D273FF",
        "RANK_MASTER": "#FF5252",
        "RANK_LEGEND": "#FFD43B",
    }
    assert RARITY_HEX_COLORS == expected_tiers

    # Gear categories use ItemInfo.color
    for cat in ("armor", "weapon", "attachment", "containers", "backpacks", "device"):
        for rank_key, hex_col in expected_tiers.items():
            assert resolve_rarity_tier(cat, rank_key) == rank_key
            assert get_rarity_hex(cat, rank_key) == hex_col

    # Artefacts use additional.qlt (0..5) and ignore item_color
    qlt_expected = [
        (0, "DEFAULT", "#E5E7EB"),
        (1, "RANK_NEWBIE", "#4ADE80"),
        (2, "RANK_STALKER", "#5B9BFF"),
        (3, "RANK_VETERAN", "#D273FF"),
        (4, "RANK_MASTER", "#FF5252"),
        (5, "RANK_LEGEND", "#FFD43B"),
    ]
    for qlt, exp_rank, exp_hex in qlt_expected:
        assert resolve_rarity_tier("artefact", "DEFAULT", qlt=qlt) == exp_rank
        assert get_rarity_hex("artefact", "RANK_MASTER", qlt=qlt) == exp_hex
    assert resolve_rarity_tier("artefact", "RANK_MASTER", qlt=None) is None
    assert get_rarity_hex("artefact", "RANK_MASTER", qlt=None) is None

    # Non-gear, non-artefact categories keep default status coloring
    for cat in ("misc", "supply", "bullet", "grenade", "other"):
        assert resolve_rarity_tier(cat, "RANK_MASTER") is None
        assert get_rarity_hex(cat, "RANK_MASTER") is None

    # evaluate_lots populates DealResult.category and DealResult.item_color
    wpn = ItemInfo("w_m", "А-545", "A-545", "weapon", "Оружие", "RANK_MASTER", "NONE")
    wpn_hist = [{"amount": 1, "price": 500000}] * 5
    wpn_deals = evaluate_lots(wpn, [{"amount": 1, "buyoutPrice": 350000}], wpn_hist, commission_pct=5.0, min_profit_pct=5.0)
    assert len(wpn_deals) == 1
    assert wpn_deals[0].category == "weapon"
    assert wpn_deals[0].item_color == "RANK_MASTER"
    assert resolve_deal_tags(wpn_deals[0]) == ("rarity_RANK_MASTER",)

    wpn_wl = evaluate_lots(
        wpn,
        [{"amount": 1, "buyoutPrice": 350000}],
        wpn_hist,
        commission_pct=5.0,
        min_profit_pct=5.0,
        is_watchlist=True,
    )
    assert resolve_deal_tags(wpn_wl[0]) == ("rarity_RANK_MASTER", "watchlist_bg")

    # Exceptional artefact (qlt=4) -> red (RANK_MASTER)
    art = ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "DEFAULT", "NONE")
    art_hist = [{"amount": 1, "price": 1000000, "additional": {"qlt": 4}}] * 5
    art_deals = evaluate_lots(
        art,
        [{"amount": 1, "buyoutPrice": 700000, "additional": {"qlt": 4, "stats_random": 0.5}}],
        art_hist,
        commission_pct=5.0,
        min_profit_pct=5.0,
    )
    assert len(art_deals) == 1
    assert art_deals[0].category == "artefact"
    assert resolve_deal_tags(art_deals[0]) == ("rarity_RANK_MASTER",)

    # Fallback to ItemInfo when DealResult.category is empty
    legacy_deal = DealResult("k", "w_m", "А-545", "А-545", "Оружие", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False)
    assert resolve_deal_tags(legacy_deal, wpn) == ("rarity_RANK_MASTER",)

    # Non-gear deals retain status tags
    misc_wl = DealResult("k1", "m1", "X", "X", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 25.0, "1ч", True, category="misc")
    misc_vol = DealResult("k2", "m1", "X", "X", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 25.0, "1ч", False, volatile=True, category="misc")
    misc_hi = DealResult("k3", "m1", "X", "X", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 25.0, "1ч", False, category="misc")
    misc_ok = DealResult("k4", "m1", "X", "X", "c", 1, 100, 100.0, 200.0, "рынок", 10.0, 10.0, 10.0, "1ч", False, category="misc")
    assert resolve_deal_tags(misc_wl) == ("watchlist",)
    assert resolve_deal_tags(misc_vol) == ("volatile",)
    assert resolve_deal_tags(misc_hi) == ("deal_high",)
    assert resolve_deal_tags(misc_ok) == ("deal_ok",)

    # Order book tags: artefacts get quality colors, others keep status tags
    ob_art_sel = OrderBookEntry(1, "k1", 1, 1, 700000, 700000.0, 0, 0, (4, 0), "Искл.", "", "1ч", -30.0, True, True, 0.5)
    ob_art_rare = OrderBookEntry(2, "k2", 1, 2, 500000, 500000.0, 0, 0, (3, 0), "Редк.", "", "1ч", -10.0, False, True, 1.0)
    ob_wpn_sel = OrderBookEntry(1, "k3", 1, 1, 350000, 350000.0, 0, 0, (0, 0), "", "", "1ч", -30.0, True, True, 0.5)
    ob_wpn_prof = OrderBookEntry(2, "k4", 1, 2, 400000, 400000.0, 0, 0, (0, 0), "", "", "1ч", -20.0, False, True, 1.0)
    assert resolve_order_book_tags(ob_art_sel, art) == ("rarity_RANK_MASTER", "ob_selected_bg")
    assert resolve_order_book_tags(ob_art_rare, art) == ("rarity_RANK_VETERAN",)
    assert resolve_order_book_tags(ob_wpn_sel, wpn) == ("ob_selected",)
    assert resolve_order_book_tags(ob_wpn_prof, wpn) == ("ob_profitable",)
    print("[rarity colors & gui tags] OK")


def test_quality_and_upgrade_filters() -> None:
    # 1. resolve_quality_level for artefacts, gear, and non-gear
    for qlt in range(6):
        assert resolve_quality_level("artefact", "DEFAULT", qlt=qlt) == qlt
    assert resolve_quality_level("weapon", "RANK_MASTER") == 4
    assert resolve_quality_level("armor", "RANK_LEGEND") == 5
    assert resolve_quality_level("attachment", "RANK_STALKER") == 2
    assert resolve_quality_level("misc", "RANK_MASTER") is None
    assert resolve_quality_level("supply", "DEFAULT") is None

    # 2. parse_upgrade_level
    assert parse_upgrade_level("+0") == 0
    assert parse_upgrade_level("+15") == 15
    assert parse_upgrade_level("7") == 7
    assert parse_upgrade_level("-2") == 0
    assert parse_upgrade_level("+99") == 15
    assert parse_upgrade_level("bad", default=3) == 3

    # 3. deal_matches_filters & filter_deals
    d_art_common = DealResult("k1", "a1", "Осколок", "Осколок [Обычн.]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, is_common_artefact=True, tier=(0, 0), category="artefact")
    d_art_rare_10 = DealResult("k2", "a1", "Осколок", "Осколок [Редк., +10]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(3, 10), category="artefact")
    d_wpn_master_5 = DealResult("k3", "w1", "А-545", "А-545 [+5]", "Оружие", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(0, 5), category="weapon", item_color="RANK_MASTER")
    d_misc = DealResult("k4", "m1", "Аммиак", "Аммиак", "Ресурсы и крафт", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(0, 0), category="misc")
    d_legacy_common = DealResult("k5", "a2", "Медуза", "Медуза [Обычн.]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, is_common_artefact=True, tier=(0, 0))

    all_deals = [d_art_common, d_art_rare_10, d_wpn_master_5, d_misc, d_legacy_common]
    assert len(filter_deals(all_deals, allowed_qualities=ALL_QUALITIES, min_upgrade=0, max_upgrade=15)) == 5
    # Hide quality 0 -> hides common artefacts (including legacy) while keeping misc
    no_q0 = filter_deals(all_deals, allowed_qualities=[1, 2, 3, 4, 5], min_upgrade=0, max_upgrade=15)
    assert [d.lot_key for d in no_q0] == ["k2", "k3", "k4"]
    # Enhancement range +5..+10 -> only +5 weapon and +10 artefact
    upg_5_10 = filter_deals(all_deals, allowed_qualities=ALL_QUALITIES, min_upgrade=5, max_upgrade=10)
    assert [d.lot_key for d in upg_5_10] == ["k2", "k3"]
    # Combined quality + enhancement + query
    combo = filter_deals(all_deals, query="оскол", allowed_qualities=[3, 4], min_upgrade=8, max_upgrade=15)
    assert [d.lot_key for d in combo] == ["k2"]
    # Legacy common artefact without category
    assert deal_matches_filters(d_legacy_common, allowed_qualities=[1, 2, 3, 4, 5]) is False
    assert deal_matches_filters(d_legacy_common, allowed_qualities=[0]) is True

    # 4. MonitorConfig load/migration/save
    with tempfile.TemporaryDirectory() as tmp:
        cfg_p = Path(tmp) / "config.json"
        cred_p = Path(tmp) / "cred.json"

        # Legacy show_common_artefacts=False migrates to [1,2,3,4,5]
        cfg_p.write_text(json.dumps({"show_common_artefacts": False}), encoding="utf-8")
        c_false = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_false.allowed_qualities == [1, 2, 3, 4, 5]
        assert c_false.show_common_artefacts is False

        # Legacy show_common_artefacts=True migrates to [0,1,2,3,4,5]
        cfg_p.write_text(json.dumps({"show_common_artefacts": True}), encoding="utf-8")
        c_true = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_true.allowed_qualities == [0, 1, 2, 3, 4, 5]
        assert c_true.show_common_artefacts is True

        # Explicit fields, deduplication, bool rejection, clamping, min>max normalization
        cfg_p.write_text(
            json.dumps(
                {
                    "allowed_qualities": [5, 3, 3, 99, True, -1],
                    "min_upgrade_level": 12,
                    "max_upgrade_level": 5,
                }
            ),
            encoding="utf-8",
        )
        c_norm = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_norm.allowed_qualities == [3, 5]
        assert c_norm.show_common_artefacts is False
        assert c_norm.min_upgrade_level == 12
        assert c_norm.max_upgrade_level == 12
        c_norm.save(cfg_p, credentials_path=cred_p)
        c_rt = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_rt.allowed_qualities == [3, 5]
        assert c_rt.min_upgrade_level == 12
        assert c_rt.max_upgrade_level == 12

    # 5. AuctionMonitor notification gating: filtered-out deal is still delivered in deals_update, but new_count == 0
    class _ArtMockApi:
        def __init__(self) -> None:
            self.limiter = _MockLimiter()

        def configure(self, **_kwargs) -> None:
            pass

        def get_lots(self, region: str, item_id: str, limit: int = 100, stop_event=None) -> dict:
            end_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 50000, "startTime": "s1", "endTime": end_iso, "additional": {"qlt": 0, "ptn": 0}}]}

        def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            return {"total": 5, "prices": [{"amount": 1, "price": 100000, "additional": {"qlt": 0, "ptn": 0}}] * 5}

    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("a_com", "Осколок", "Shard", "artefact", "Артефакты", "DEFAULT", "NONE")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, _ArtMockApi(), cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["artefact"],
            allowed_qualities=[3, 4, 5],
            min_upgrade_level=0,
            max_upgrade_level=15,
            cycle_delay_sec=1,
        )
        mon.start(cfg)
        updates: list[tuple[list[DealResult], int]] = []
        deadline = time.time() + 4.0
        while time.time() < deadline and not updates:
            try:
                ev = ev_q.get(timeout=0.5)
                if ev[0] == "deals_update":
                    updates.append((ev[1], ev[2]))
            except queue.Empty:
                pass
        mon.stop()
        time.sleep(0.2)
        assert updates, "Expected deals_update event"
        delivered_deals, new_cnt = updates[0]
        assert len(delivered_deals) == 1 and delivered_deals[0].tier == (0, 0)
        assert new_cnt == 0, f"Filtered-out deal must not trigger alert count, got {new_cnt}"

    print("[quality & upgrade filters] OK")


def test_market_analytics_and_bid_only_order_book() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    assert format_tier_label((0, 0), is_artefact=False) == "Базовый"
    assert format_tier_label((0, 0), is_artefact=True) == "Обычн."
    assert format_tier_label((4, 10), is_artefact=True) == "Искл., +10"
    assert format_tier_label((0, 5), is_artefact=False) == "+5"
    assert format_compact_price(1500000) == "1.5M"
    assert format_compact_price(250000) == "250k"
    assert format_compact_price(850) == "850"
    assert format_local_datetime(None) == "—"
    assert format_local_datetime("2026-12-06T10:00:00Z") != "—"

    art = ItemInfo("a1", "Осколок", "Shard", "artefact", "Артефакты", "DEFAULT", "NONE")
    wpn = ItemInfo("w1", "А-545", "A-545", "weapon", "Оружие", "RANK_MASTER", "NONE")
    lots = [
        {"amount": 1, "buyoutPrice": 100000, "startTime": "s1", "endTime": (now + timedelta(hours=3)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
        {"amount": 1, "buyoutPrice": 0, "startPrice": 50000, "currentPrice": 60000, "startTime": "s2", "endTime": (now + timedelta(hours=2)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
        {"amount": 1, "buyoutPrice": 40000, "startTime": "s3", "endTime": (now - timedelta(hours=1)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
    ]
    hist = [
        {"amount": 1, "price": 120000, "time": (now - timedelta(hours=2)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
        {"amount": 1, "price": 110000, "time": (now - timedelta(hours=5)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
        {"amount": 1, "price": 130000, "time": (now - timedelta(days=3)).isoformat(), "additional": {"qlt": 4, "ptn": 5}},
        {"amount": 1, "price": 90000, "time": (now - timedelta(days=15)).isoformat(), "additional": {"qlt": 3, "ptn": 0}},
    ]

    # Timeframes
    a_24h = analyze_item_market(lots, hist, timeframe="24h", item=art, now_utc=now)
    assert len(a_24h.filtered_sales) == 2
    assert a_24h.sales_24h == 2 and a_24h.sales_7d == 3 and a_24h.sales_30d == 4

    a_7d = analyze_item_market(lots, hist, timeframe="7d", item=art, now_utc=now)
    assert len(a_7d.filtered_sales) == 3

    a_all = analyze_item_market(lots, hist, timeframe="all", item=art, now_utc=now)
    assert len(a_all.filtered_sales) == 4
    assert len(a_all.tier_rows) == 2

    # Artefact quality filtering vs non-artefact preservation
    a_q4 = analyze_item_market(lots, hist, timeframe="all", allowed_qualities=[4], item=art, now_utc=now)
    assert len(a_q4.filtered_sales) == 3
    a_exact = analyze_item_market(lots, hist, timeframe="all", only_tier=(3, 0), item=art, now_utc=now)
    assert len(a_exact.filtered_sales) == 1 and a_exact.median_sale == 90000.0

    wpn_hist = [{"amount": 1, "price": 500000, "time": (now - timedelta(hours=1)).isoformat(), "additional": {"ptn": 5}}]
    a_wpn = analyze_item_market([], wpn_hist, timeframe="all", allowed_qualities=[4], min_upgrade=5, max_upgrade=5, item=wpn, now_utc=now)
    assert len(a_wpn.filtered_sales) == 1

    # Order book with include_bid_only=True vs False
    ob_no_bid, sum_no_bid = build_order_book("a1", lots, include_bid_only=False, now_utc=now)
    assert len(ob_no_bid) == 1 and sum_no_bid.bid_only_lots == 1
    ob_with_bid, sum_with_bid = build_order_book("a1", lots, include_bid_only=True, now_utc=now)
    assert len(ob_with_bid) == 2
    assert ob_with_bid[0].is_bid_only is False
    assert ob_with_bid[1].is_bid_only is True and ob_with_bid[1].current_price == 60000
    assert sum_with_bid.shown_lots == 2
    print("[market analytics & bid-only order book] OK")


def test_disk_cache_summary_and_force_refresh_history() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        now_ts = time.time()
        cache.set_history("40vn", [{"amount": 2, "price": 30000}, {"amount": 1, "price": 17000}], mode="prod", region="ru", now=now_ts)
        assert cache.get_history_ts("40vn", mode="prod", region="ru") == now_ts
        summary = cache.get_history_summary_map(mode="prod", region="ru")
        assert "40vn" in summary
        med, cnt, ts_val = summary["40vn"]
        assert med == 16000.0 and cnt == 2 and ts_val == now_ts

        class _CountingApi:
            def __init__(self) -> None:
                self.limiter = _MockLimiter()
                self.hist_calls = 0

            def configure(self, **_kwargs) -> None:
                pass

            def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 12000}]}

            def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
                self.hist_calls += 1
                return {"total": 1, "prices": [{"amount": 1, "price": 18000}]}

        cat = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        api = _CountingApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru")

        # Cached history is fresh -> force_refresh_history=False skips get_history
        mon.fetch_item_snapshot("40vn", cfg, force_refresh_history=False)
        assert api.hist_calls == 0

        # force_refresh_history=True forces API call and saves
        _, _, _, hist = mon.fetch_item_snapshot("40vn", cfg, force_refresh_history=True, save_cache=True)
        assert api.hist_calls == 1 and len(hist) == 1
        assert (Path(tmp) / "h.json").exists()
    print("[disk cache summary & force refresh] OK")


def test_market_view_helpers_and_ui_smoke() -> None:
    import tkinter as tk

    items = [
        ItemInfo("a1", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
        ItemInfo("m1", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
        ItemInfo("w1", "А-545", "A-545", "weapon", "Оружие", "RANK_MASTER", "NONE"),
    ]
    hist_sum = {"m1": (15000.0, 20, 1000.0), "a1": (500000.0, 5, 1000.0)}
    res_q = filter_and_sort_catalog(items, query="а", sort_col="name")
    assert [i.item_id for i in res_q] == ["w1", "m1"]
    res_cached = filter_and_sort_catalog(items, only_cached=True, history_summary=hist_sum, sort_col="price", sort_desc=True)
    assert [i.item_id for i in res_cached] == ["a1", "m1"]
    res_wl = filter_and_sort_catalog(items, watchlist_ids={"w1"}, only_watchlist=True)
    assert [i.item_id for i in res_wl] == ["w1"]

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    from analyzer import SaleRecord
    sales = [
        SaleRecord("", now - timedelta(hours=5), "1", "5ч", 10000, 1, 10000.0, (0, 0), ""),
        SaleRecord("", now - timedelta(hours=4), "2", "4ч", 11000, 1, 11000.0, (0, 0), ""),
        SaleRecord("", now - timedelta(hours=3), "3", "3ч", 10500, 1, 10500.0, (0, 0), ""),
        SaleRecord("", now - timedelta(hours=2), "4", "2ч", 10200, 1, 10200.0, (0, 0), ""),
        SaleRecord("", now - timedelta(hours=1), "5", "1ч", 999999, 1, 999999.0, (0, 0), ""),
    ]
    pts, clipped = compute_chart_points(sales, hide_outliers=True)
    assert clipped == 1 and len(pts) == 4
    assert len(sort_sales_records(sales, "unit_price", True)) == 5
    assert compute_chart_points([], hide_outliers=True) == ([], 0)

    ob_list = [
        OrderBookEntry(1, "k1", 1, 1, 100, 100.0, 0, 0, (0, 0), "", "", "1ч", 0.0, False, True, 1.0, False),
        OrderBookEntry(2, "k2", 1, 1, 0, 0.0, 50, 60, (0, 0), "", "", "2ч", None, False, False, 0.0, True),
    ]
    sorted_ob = sort_order_book_entries(ob_list, "unit_buyout", desc=True)
    assert [e.lot_key for e in sorted_ob] == ["k1", "k2"]

    # UI smoke test with MonitorApp + MarketExplorerPage
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(items)
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        cache.set_history(
            "a1",
            [{"amount": 1, "price": 500000, "time": (now - timedelta(hours=2)).isoformat(), "additional": {"qlt": 4}}],
            mode="demo",
            region="ru",
        )
        cfg_p = Path(tmp) / "cfg.json"
        cred_p = Path(tmp) / "cred.json"
        cred_p.write_text(
            json.dumps({"client_id": "keep_id", "client_secret": "keep_sec", "bearer_token": ""}),
            encoding="utf-8",
        )
        cfg = MonitorConfig(mode="demo", region="ru")
        cfg.save(cfg_p, credentials_path=cred_p, save_credentials=False)
        saved_cred_before = json.loads(cred_p.read_text(encoding="utf-8"))
        assert saved_cred_before["client_id"] == "keep_id"

        api = StalzoneApiClient(mode="demo")
        root = tk.Tk()
        root.withdraw()
        try:
            app = MonitorApp(root, cfg, cfg_p, cat, api, cache, credentials_path=cred_p)
            app.monitor.set_cached_lots(
                "demo",
                "ru",
                "a1",
                1,
                [{"amount": 1, "buyoutPrice": 450000, "endTime": (now + timedelta(hours=2)).isoformat(), "additional": {"qlt": 4}}],
            )
            app.open_item_in_market("a1")
            root.update_idletasks()
            assert app._active_page == "market"
            assert app.market_page._selected_item_id == "a1"
            app.toggle_watchlist_item("a1")
            assert "a1" in app.config.watchlist
            app._sync_config_from_ui()
            saved_cred_after = json.loads(cred_p.read_text(encoding="utf-8"))
            assert saved_cred_after == saved_cred_before, "Non-API saves must never overwrite credentials.json"
            app.market_page._set_timeframe("7d")
            app.switch_page("monitor")
            assert app._active_page == "monitor"
            app.market_page.shutdown()
        finally:
            root.destroy()
    print("[market view helpers & ui smoke] OK")


def test_merge_history_and_cache_meta() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    t1 = (now - timedelta(hours=1)).isoformat()
    t2 = (now - timedelta(days=40)).isoformat()
    existing = [
        {"amount": 1, "price": 1000, "time": t1},
        {"amount": 1, "price": 1000, "time": t1},  # genuine 2nd same-second sale
        {"amount": 1, "price": 800, "time": t2},
    ]
    incoming = [
        {"amount": 1, "price": 1000, "time": t1},  # overlap -> deduped
        {"amount": 1, "price": 1200, "time": (now - timedelta(minutes=10)).isoformat()},
    ]
    merged = merge_history_prices(existing, incoming)
    assert len(merged) == 4
    assert merged[0]["price"] == 1200
    assert merged[-1]["price"] == 800

    # Capping preserves newest + oldest span
    many = [{"amount": 1, "price": 1000 + i, "time": (now - timedelta(minutes=i)).isoformat()} for i in range(1500)]
    capped = merge_history_prices([], many, max_entries=600)
    assert len(capped) == 600
    assert capped[0]["price"] == 1000
    assert capped[-1]["price"] == 1000 + 1499

    with tempfile.TemporaryDirectory() as tmp:
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        cache.set_history("40vn", existing, mode="prod", region="ru", total=5000, sampled=True)
        cache.set_history("40vn", incoming, mode="prod", region="ru", merge=True, total=5005)
        meta = cache.get_history_meta("40vn", mode="prod", region="ru", now_utc=now)
        assert meta["count"] == 4
        assert meta["total"] == 5005
        assert meta["sampled"] is True
        assert round(meta["covered_days"], 1) == 40.0
    print("[merge history & cache meta] OK")


def test_deep_history_sequential_and_sampled() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

    # 1. Medium item: 550 sales spanning ~55 days -> sequential fetch, sampled=False
    class _MedApi:
        def __init__(self) -> None:
            self.limiter = _MockLimiter()
            self.calls = 0

        def configure(self, **_kwargs) -> None:
            pass

        def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            return {"total": 0, "lots": []}

        def get_history(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            self.calls += 1
            total = 550
            start = offset
            end = min(total, offset + limit)
            prices = [
                {"amount": 1, "price": 10000 + i, "time": (now - timedelta(hours=i * 2.4)).isoformat()}
                for i in range(start, end)
            ]
            return {"total": total, "prices": prices}

    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("med1", "Средний", "Med", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        mon = AuctionMonitor(cat, _MedApi(), cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru")
        prices, meta = mon.fetch_deep_history("med1", cfg, target_days=45, max_requests=10, save_cache=False, now_utc=now)
        assert meta["sampled"] is False
        assert meta["covered_days"] >= 45.0
        assert len(prices) >= 450

    # 2. Mega-liquid item: 300,000 sales (10,000/day -> 30 days) -> probing + stratified sampling
    class _MegaApi:
        def __init__(self) -> None:
            self.limiter = _MockLimiter()
            self.calls = 0

        def configure(self, **_kwargs) -> None:
            pass

        def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            return {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 12000}]}

        def get_history(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            self.calls += 1
            total = 300000
            start = offset
            end = min(total, offset + limit)
            prices = [
                {"amount": 1, "price": 15000 + (i % 500), "time": (now - timedelta(seconds=i * 8.64)).isoformat()}
                for i in range(start, end)
            ]
            return {"total": total, "prices": prices}

    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("mega1", "Мега", "Mega", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        api = _MegaApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru")
        prices, meta = mon.fetch_deep_history("mega1", cfg, target_days=30, max_requests=14, save_cache=False, now_utc=now)
        assert api.calls <= 14
        assert meta["sampled"] is True
        assert meta["covered_days"] >= 28.0
        prev_count = len(prices)

        # Refreshing with merge_history=True must NOT wipe deep history back to 200 rows
        mon.fetch_item_snapshot("mega1", cfg, force_refresh_history=True, merge_history=True, save_cache=False)
        meta_after = cache.get_history_meta("mega1", mode="prod", region="ru", now_utc=now)
        assert meta_after["count"] >= prev_count
        assert meta_after["covered_days"] >= 28.0
    print("[deep history sequential & sampled] OK")


def test_chart_clustering_and_zoom() -> None:
    from analyzer import SaleRecord

    assert pick_cluster_bucket_sec(45 * 86400, 800) >= 86400
    assert pick_cluster_bucket_sec(7 * 86400, 800) >= 10800
    assert pick_cluster_bucket_sec(24 * 3600, 800) >= 1800
    assert pick_cluster_bucket_sec(300, 800) >= 5
    assert pick_cluster_bucket_sec(10, 800) == 0

    base = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    # 5 similar-price sales + 1 distinct price level in the same bucket, plus different artefact quality
    sales = [
        SaleRecord("", base + timedelta(seconds=10), "t", "1м", 15000, 1, 15000.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=20), "t", "1м", 30200, 2, 15100.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=30), "t", "1м", 15200, 1, 15200.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=40), "t", "1м", 15300, 1, 15300.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=50), "t", "1м", 15400, 1, 15400.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=60), "t", "1м", 22000, 1, 22000.0, (2, 0), "Особый"),
        SaleRecord("", base + timedelta(seconds=70), "t", "1м", 15100, 1, 15100.0, (4, 0), "Искл."),
    ]
    t0 = (base - timedelta(hours=12)).timestamp()
    t1 = (base + timedelta(hours=12)).timestamp()

    # For non-artefact, all 5 similar sales merge into 1 cluster, 22000 is separate, 15100 (qlt 4) joins the 5 -> 6
    clusters_non_art = cluster_chart_points(sales, t_min=t0, t_max=t1, plot_width=800, enabled=True, is_artefact=False)
    assert len(clusters_non_art) == 2
    assert sorted(c.sales_count for c in clusters_non_art) == [1, 6]

    # For artefact, qlt=2 and qlt=4 are kept separate -> 3 clusters (5, 1, 1)
    clusters_art = cluster_chart_points(sales, t_min=t0, t_max=t1, plot_width=800, enabled=True, is_artefact=True)
    assert len(clusters_art) == 3
    c5 = max(clusters_art, key=lambda c: c.sales_count)
    assert c5.sales_count == 5
    assert c5.total_amount == 6
    assert c5.total_price == 91100
    assert c5.min_unit == 15000.0 and c5.max_unit == 15400.0 and c5.unit_price == 15200.0

    # Deep zoom unpacks into individual points
    z_min = base.timestamp()
    z_max = (base + timedelta(seconds=80)).timestamp()
    unpacked = cluster_chart_points(sales, t_min=z_min, t_max=z_max, plot_width=800, enabled=True, is_artefact=True)
    assert len(unpacked) == 7 and all(c.sales_count == 1 for c in unpacked)

    # Disabled clustering returns 1-to-1
    disabled = cluster_chart_points(sales, t_min=t0, t_max=t1, plot_width=800, enabled=False, is_artefact=True)
    assert len(disabled) == 7

    # Zoom & pan math
    d0, d1 = 1000.0, 11000.0
    anchor = 0.25
    anchor_ts = d0 + anchor * (d1 - d0)
    zn0, zn1 = compute_zoom_window(d0, d1, d0, d1, zoom_factor=0.5, anchor_frac=anchor)
    assert zn0 is not None and zn1 is not None
    assert abs((zn1 - zn0) - 5000.0) < 1e-6
    assert abs((zn0 + anchor * (zn1 - zn0)) - anchor_ts) < 1e-6

    # Zooming out past 99.5% snaps back to (None, None)
    assert compute_zoom_window(d0, d1, zn0, zn1, zoom_factor=2.5, anchor_frac=0.5) == (None, None)

    # Panning clamps to [d0, d1]
    p0, p1 = compute_pan_window(d0, d1, zn0, zn1, delta_px=5000.0, plot_width=500.0)
    assert p0 == d0 and p1 == d0 + (zn1 - zn0)
    p2, p3 = compute_pan_window(d0, d1, zn0, zn1, delta_px=-5000.0, plot_width=500.0)
    assert p3 == d1 and p2 == d1 - (zn1 - zn0)
    print("[chart clustering & zoom] OK")


def test_updater_and_dialog_smoke() -> None:
    import tkinter as tk

    # Version parsing & comparison
    assert parse_version("v1.1.0") == (1, 1, 0)
    assert parse_version("1.10.2-beta") == (1, 10, 2)
    assert parse_version("invalid") == (0,)
    assert is_newer_version("1.1.0", "1.0.0") is True
    assert is_newer_version("v1.10.0", "1.2.0") is True
    assert is_newer_version("1.1", "1.1.0") is False
    assert is_newer_version("1.0.9", "1.1.0") is False

    # Asset selection & releases parsing (draft/prerelease skipped, newest first)
    name, url, size = select_windows_asset(
        [
            {"name": "other.exe", "browser_download_url": "https://ex/other.exe", "size": 100},
            {"name": "STALZONE-Auction-Monitor.exe", "browser_download_url": "https://ex/main.exe", "size": 200},
        ]
    )
    assert (name, url, size) == ("STALZONE-Auction-Monitor.exe", "https://ex/main.exe", 200)

    payload = [
        {
            "tag_name": "v1.0.0",
            "name": "v1.0.0",
            "body": "Initial release",
            "html_url": "https://github.com/ex/1.0.0",
            "published_at": "2026-12-05T10:00:00Z",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": "STALZONE-Auction-Monitor.exe", "browser_download_url": "https://ex/1.0.exe", "size": 50}],
        },
        {
            "tag_name": "v1.2.0-rc1",
            "draft": False,
            "prerelease": True,
            "assets": [],
        },
        {
            "tag_name": "v1.1.0",
            "name": "STALZONE Auction Monitor v1.1.0",
            "body": "Auto-updater + Changelog",
            "html_url": "https://github.com/ex/1.1.0",
            "published_at": "2026-12-06T03:00:00Z",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": "STALZONE-Auction-Monitor.exe", "browser_download_url": "https://ex/1.1.exe", "size": 60}],
        },
    ]
    rels = parse_releases_payload(payload)
    assert [r.tag for r in rels] == ["v1.1.0", "v1.0.0"]
    cl_txt = format_releases_changelog(rels)
    assert "STALZONE Auction Monitor v1.1.0 (2026-12-06)" in cl_txt
    assert "Auto-updater + Changelog" in cl_txt
    assert "1.1.0" in load_local_changelog()

    # check_for_updates with fake Session
    class _Resp:
        def __init__(self, status_code: int, data=None, headers=None, chunks=None):
            self.status_code = status_code
            self._data = data
            self.headers = headers or {}
            self._chunks = chunks or []

        def json(self):
            return self._data

        def iter_content(self, chunk_size: int = 65536):
            for c in self._chunks:
                yield c

    class _FakeSess:
        def __init__(self, resp):
            self._resp = resp

        def get(self, *args, **kwargs):
            return self._resp

        def close(self):
            pass

    res_new = check_for_updates("1.0.0", session=_FakeSess(_Resp(200, payload)))
    assert res_new.has_update is True
    assert res_new.latest is not None and res_new.latest.tag == "v1.1.0"

    res_same = check_for_updates("1.1.0", session=_FakeSess(_Resp(200, payload)))
    assert res_same.has_update is False

    try:
        check_for_updates("1.0.0", session=_FakeSess(_Resp(403, {})))
        assert False, "Expected RuntimeError on 403"
    except RuntimeError as exc:
        assert "403" in str(exc)

    # download_release_asset: valid MZ, size mismatch, invalid header, cancel
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        valid_bytes = b"MZ" + b"\x00" * 100
        progress_calls: list[tuple[int, int]] = []
        out = download_release_asset(
            "https://ex/app.exe",
            tmp_dir / "app.exe",
            expected_size=len(valid_bytes),
            on_progress=lambda d, t: progress_calls.append((d, t)),
            session=_FakeSess(
                _Resp(200, headers={"Content-Length": str(len(valid_bytes))}, chunks=[valid_bytes[:40], valid_bytes[40:]])
            ),
        )
        assert out.exists() and out.read_bytes() == valid_bytes
        assert progress_calls[-1] == (len(valid_bytes), len(valid_bytes))

        # Invalid MZ header -> raises and removes .part
        bad_dest = tmp_dir / "bad.exe"
        try:
            download_release_asset(
                "https://ex/bad.exe",
                bad_dest,
                session=_FakeSess(_Resp(200, chunks=[b"<!DOCTYPE html>"])),
            )
            assert False, "Expected RuntimeError on non-MZ"
        except RuntimeError:
            pass
        assert not bad_dest.exists()
        assert not (tmp_dir / "bad.exe.part").exists()

        # Size mismatch -> raises
        try:
            download_release_asset(
                "https://ex/sz.exe",
                tmp_dir / "sz.exe",
                expected_size=999,
                session=_FakeSess(_Resp(200, chunks=[valid_bytes])),
            )
            assert False, "Expected RuntimeError on size mismatch"
        except RuntimeError:
            pass

        # Cancel event
        cancel_ev = threading.Event()
        cancel_ev.set()
        try:
            download_release_asset(
                "https://ex/c.exe",
                tmp_dir / "c.exe",
                cancel_event=cancel_ev,
                session=_FakeSess(_Resp(200, chunks=[valid_bytes])),
            )
            assert False, "Expected RuntimeError on cancel"
        except RuntimeError:
            pass

    # Windows updater script & PyInstaller env cleanup
    bat = build_windows_updater_script(Path(r"C:\100%App\app.exe"), Path(r"C:\100%App\app.update.exe"), 4321)
    assert "4321" in bat
    assert "100%%App" in bat
    assert 'move /y "%NEWFILE%" "%TARGET%"' in bat
    assert 'start "" "%TARGET%"' in bat

    cleaned_env = clean_pyinstaller_env({"PATH": "C:\\Windows", "_MEIPASS": "C:\\temp\\mei", "TCL_LIBRARY": "x"})
    assert cleaned_env == {"PATH": "C:\\Windows"}

    # UpdateDialog GUI smoke test
    root = tk.Tk()
    root.withdraw()
    try:
        dlg_up = UpdateDialog(root, initial_result=res_new)
        assert str(dlg_up.check_btn.cget("state")) == "normal"
        assert str(dlg_up.download_btn.cget("state")) == "normal"
        assert "1.1.0" in dlg_up.changelog_text.get("1.0", tk.END)
        dlg_up._on_close()

        dlg_cur = UpdateDialog(root, initial_result=res_same)
        assert str(dlg_cur.download_btn.cget("state")) == "disabled"
        dlg_cur._on_close()
    finally:
        root.destroy()

    print("[updater & dialog smoke] OK")


def main() -> None:
    test_catalog_parsing_and_search()
    test_analyzer_math_tiers_and_ceiling()
    test_disk_cache_v2_namespaced()
    test_rate_limiter_token_bucket()
    test_monitor_lazy_history_and_dead_skip()
    test_monitor_incremental_persistence()
    test_monitor_tiering_and_cheap_skip()
    test_anti_rmt_volatility_and_rolls()
    test_monitor_paginated_lots()
    test_mixed_tier_isolation_recent_fallback_and_dedup()
    test_disk_cache_compaction_dirty_flags_and_region_na()
    test_rate_limiter_cooldown_does_not_refill_burst()
    test_api_client_401_refresh_and_429()
    test_monitor_prune_guards_and_no_cache_poisoning()
    test_config_secret_separation_and_gui_helpers()
    test_order_book_building_and_helpers()
    test_monitor_lots_cache_and_snapshot()
    test_rarity_colors_and_gui_tags()
    test_quality_and_upgrade_filters()
    test_market_analytics_and_bid_only_order_book()
    test_disk_cache_summary_and_force_refresh_history()
    test_market_view_helpers_and_ui_smoke()
    test_merge_history_and_cache_meta()
    test_deep_history_sequential_and_sampled()
    test_chart_clustering_and_zoom()
    test_updater_and_dialog_smoke()
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
