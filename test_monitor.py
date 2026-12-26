"""Offline unit & integration tests for STALZONE Auction Monitor."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import sys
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
    compute_sales_24h,
    deal_matches_filters,
    evaluate_lots,
    format_compact_price,
    format_depth_bar,
    format_local_datetime,
    format_remaining_time,
    format_sales_24h,
    format_tier_label,
    format_time_ago,
    is_history_stale_or_empty,
    make_lot_key,
    merge_history_prices,
)
from api_client import AdaptiveRateLimiter, StalzoneApiClient
from catalog import (
    RARITY_HEX_COLORS,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    parse_listing_entries,
    resolve_quality_level,
    resolve_rarity_tier,
)
from monitor import AuctionMonitor, MonitorConfig
from ui_helpers import (
    cluster_chart_points,
    compute_chart_points,
    compute_pan_window,
    compute_zoom_window,
    filter_deals,
    parse_target_price,
    parse_upgrade_level,
    pick_cluster_bucket_sec,
    sort_deals,
)
from updater import (
    apply_windows_exe_update,
    build_windows_updater_ps1,
    build_windows_updater_script,
    check_for_updates,
    clean_pyinstaller_env,
    cleanup_stale_update_files,
    download_release_asset,
    format_releases_changelog,
    get_update_staging_path,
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
        {
            "data": "/items/containers/p99d.json",
            "name": {"lines": {"ru": "Контейнер «ИУ-2»", "en": "IU-2"}},
            "color": "RANK_VETERAN",
            "status": {"state": "PERSONAL_ON_USE"},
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

    # 4. Moderate swings ([70k, 80k, 95k, 115k, 125k, 130k], vol ~ 0.37) -> volatile=True, P40 used
    mod_hist = [{"amount": 1, "price": p} for p in (70000, 80000, 95000, 115000, 125000, 130000)]
    mod_deals = evaluate_lots(item, [{"amount": 1, "buyoutPrice": 70000}], mod_hist, commission_pct=5.0, min_profit_pct=5.0)
    assert len(mod_deals) == 1
    assert mod_deals[0].volatile is True
    assert mod_deals[0].market_source.startswith("⚠ ")
    assert mod_deals[0].market_unit < 105000.0  # P40 < P50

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

    # 6. Less picky thresholds without BS:
    # - n=3 tight clean sales (vol <= 0.35, no active_ref) accepted; n=3 scattered (vol > 0.35) rejected
    tight_3 = [{"amount": 1, "price": p} for p in (100000, 105000, 110000)]
    assert len(evaluate_lots(item, [{"amount": 1, "buyoutPrice": 80000}], tight_3, min_profit_pct=5.0)) == 1
    noisy_3 = [{"amount": 1, "price": p} for p in (60000, 100000, 140000)]
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 50000}], noisy_3, min_profit_pct=5.0) == []

    # - n=4 clean sales without active_ref accepted
    clean_4 = [{"amount": 1, "price": p} for p in (100000, 105000, 110000, 115000)]
    assert len(evaluate_lots(item, [{"amount": 1, "buyoutPrice": 80000}], clean_4, min_profit_pct=5.0)) == 1

    # - High volatility (0.60 < vol <= 0.80): count >= 5 without active_ref accepts deep snipes <= p30, rejects near p50; count == 4 rejected
    high_vol_5 = [{"amount": 1, "price": p} for p in (50000, 70000, 100000, 130000, 140000)]  # p30=76k, p50=100k, vol=0.60 -> test 0.65
    high_vol_5[0]["price"] = 45000
    high_vol_5[1]["price"] = 60000
    # p25=60k, p30=68k, p50=100k, p75=130k -> vol=0.70
    assert len(evaluate_lots(item, [{"amount": 1, "buyoutPrice": 55000}], high_vol_5, min_profit_pct=5.0)) == 1
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 80000}], high_vol_5, min_profit_pct=5.0) == []
    high_vol_4 = [{"amount": 1, "price": p} for p in (45000, 60000, 100000, 135000)]  # vol ~ 0.67, cnt=4 -> rejected
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 40000}], high_vol_4, min_profit_pct=5.0) == []

    # - Unrolled artefacts & decent-roll artefacts (>=25%) are NOT penalized below p50
    art_unrolled = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 90000, "additional": {"qlt": 2}}], art_hist, min_profit_pct=5.0)
    assert len(art_unrolled) == 1 and art_unrolled[0].market_unit == 110000.0
    art_decent = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 90000, "additional": {"qlt": 2, "stats_random": -0.5}}], art_hist, min_profit_pct=5.0)
    assert len(art_decent) == 1 and art_decent[0].market_unit == 110000.0

    # - 14-day recency cascade & noisy 72h fallback
    now_r = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    ts_10d = (now_r - timedelta(days=10)).isoformat()
    ts_60d = (now_r - timedelta(days=60)).isoformat()
    ts_2h = (now_r - timedelta(hours=2)).isoformat()
    hist_14d = [{"amount": 1, "price": p, "time": ts_10d} for p in (200000, 205000, 210000)] + [
        {"amount": 1, "price": 100000, "time": ts_60d} for _ in range(10)
    ]
    st_14d = compute_market_stats(hist_14d, now_utc=now_r)
    assert st_14d[(0, 0)]["p50"] == 205000.0

    hist_noisy_72h = [{"amount": 1, "price": p, "time": ts_2h} for p in (60000, 100000, 140000)] + [
        {"amount": 1, "price": 100000, "time": ts_60d} for _ in range(10)
    ]
    st_fb = compute_market_stats(hist_noisy_72h, now_utc=now_r)
    assert st_fb[(0, 0)]["p50"] == 100000.0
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


def test_monitor_no_cache_poisoning() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ev_q: queue.Queue = queue.Queue()
        prod_cfg = MonitorConfig(mode="prod", region="ru", watchlist={"wl1": None}, selected_categories=["misc"])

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
    print("[monitor cache safety] OK")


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
    assert resolve_rarity_tier(art_deals[0].category, art_deals[0].item_color, qlt=art_deals[0].tier[0]) == "RANK_MASTER"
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
    # Discrete multi-select allowed_upgrades (+0 and +15 simultaneously, +0/+5/+10/+15 excluding +7, None = all)
    d_art_15 = DealResult("k6", "a1", "Осколок", "Осколок [Искл., +15]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(4, 15), category="artefact")
    d_art_7 = DealResult("k7", "a1", "Осколок", "Осколок [Редк., +7]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(3, 7), category="artefact")
    ext_deals = [d_art_common, d_art_rare_10, d_wpn_master_5, d_art_15, d_art_7]
    upg_0_15 = filter_deals(ext_deals, allowed_qualities=ALL_QUALITIES, allowed_upgrades=[0, 15])
    assert [d.lot_key for d in upg_0_15] == ["k1", "k6"]
    upg_presets = filter_deals(ext_deals, allowed_qualities=ALL_QUALITIES, allowed_upgrades=[0, 5, 10, 15])
    assert [d.lot_key for d in upg_presets] == ["k1", "k2", "k3", "k6"]
    assert len(filter_deals(ext_deals, allowed_qualities=ALL_QUALITIES, allowed_upgrades=None)) == 5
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
        assert c_norm.allowed_upgrades == [12]
        c_norm.save(cfg_p, credentials_path=cred_p)
        c_rt = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_rt.allowed_qualities == [3, 5]
        assert c_rt.min_upgrade_level == 12
        assert c_rt.max_upgrade_level == 12
        assert c_rt.allowed_upgrades == [12]

        # Explicit allowed_upgrades normalization & round-trip
        cfg_p.write_text(
            json.dumps({"allowed_upgrades": [15, 0, 0, 99, True, -1]}),
            encoding="utf-8",
        )
        c_up = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert c_up.allowed_upgrades == [0, 15]
        c_up.save(cfg_p, credentials_path=cred_p)
        assert MonitorConfig.load(cfg_p, credentials_path=cred_p).allowed_upgrades == [0, 15]

        for empty_or_all in ([], None, list(range(16))):
            cfg_p.write_text(json.dumps({"allowed_upgrades": empty_or_all}), encoding="utf-8")
            assert MonitorConfig.load(cfg_p, credentials_path=cred_p).allowed_upgrades is None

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

    # 6. AuctionMonitor notification gating with discrete allowed_upgrades=[0, 15]
    class _MultiUpgMockApi:
        def __init__(self) -> None:
            self.limiter = _MockLimiter()

        def configure(self, **_kwargs) -> None:
            pass

        def get_lots(self, region: str, item_id: str, limit: int = 100, stop_event=None) -> dict:
            end_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            return {
                "total": 3,
                "lots": [
                    {"amount": 1, "buyoutPrice": 50000, "startTime": "s0", "endTime": end_iso, "additional": {"qlt": 4, "ptn": 0}},
                    {"amount": 1, "buyoutPrice": 50000, "startTime": "s10", "endTime": end_iso, "additional": {"qlt": 4, "ptn": 10}},
                    {"amount": 1, "buyoutPrice": 50000, "startTime": "s15", "endTime": end_iso, "additional": {"qlt": 4, "ptn": 15}},
                ],
            }

        def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            return {
                "total": 15,
                "prices": (
                    [{"amount": 1, "price": 100000, "additional": {"qlt": 4, "ptn": 0}}] * 5
                    + [{"amount": 1, "price": 100000, "additional": {"qlt": 4, "ptn": 10}}] * 5
                    + [{"amount": 1, "price": 100000, "additional": {"qlt": 4, "ptn": 15}}] * 5
                ),
            }

    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("a_multi", "Осколок", "Shard", "artefact", "Артефакты", "DEFAULT", "NONE")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, _MultiUpgMockApi(), cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["artefact"],
            allowed_qualities=[4],
            allowed_upgrades=[0, 15],
            cycle_delay_sec=1,
        )
        mon.start(cfg)
        updates = []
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
        assert updates, "Expected deals_update event for multi-upgrade test"
        delivered_deals, new_cnt = updates[0]
        assert len(delivered_deals) == 3
        assert new_cnt == 2, f"Expected only +0 and +15 deals counted, got {new_cnt}"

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
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtMonitorWindow
    from qt_market import filter_and_sort_market_cards

    items = [
        ItemInfo("a1", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
        ItemInfo("m1", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
        ItemInfo("w1", "А-545", "A-545", "weapon", "Оружие", "RANK_MASTER", "NONE"),
    ]
    res_q = filter_and_sort_market_cards(items, query="а", sort_key="name_asc")
    assert [i.item_id for i in res_q] == ["w1", "m1"]
    res_wl = filter_and_sort_market_cards(items, watchlist_ids={"w1"}, only_watchlist=True)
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
    assert compute_chart_points([], hide_outliers=True) == ([], 0)

    # UI smoke test with QtMonitorWindow + QtMarketExplorerPage
    app = QApplication.instance() or QApplication([])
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

        api = _MockApi()
        win = QtMonitorWindow(cfg, cfg_p, cat, api, cache, credentials_path=cred_p)  # type: ignore[arg-type]
        try:
            win.monitor.set_cached_lots(
                "demo",
                "ru",
                "a1",
                1,
                [{"amount": 1, "buyoutPrice": 450000, "endTime": (now + timedelta(hours=2)).isoformat(), "additional": {"qlt": 4}}],
            )
            win.open_item_in_market("a1")
            app.processEvents()
            assert win._active_page == "market"
            assert win.market_page._selected_item_id == "a1"
            win.toggle_watchlist_item("a1")
            assert "a1" in win.config.watchlist
            win._sync_config_from_ui()
            saved_cred_after = json.loads(cred_p.read_text(encoding="utf-8"))
            assert saved_cred_after == saved_cred_before, "Non-API saves must never overwrite credentials.json"
            win.market_page._set_timeframe("7d")
            win.switch_page("monitor")
            assert win._active_page == "monitor"
        finally:
            win._shutdown_before_exit()
            win.close()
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

    # download_release_asset: valid MZ, untrusted host block, size mismatch, invalid header, cancel
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        valid_bytes = b"MZ" + b"\x00" * 100
        valid_base = "https://github.com/pokemoniii/stalzone-auction-monitor/releases/download/v1.1.0"
        progress_calls: list[tuple[int, int]] = []
        out = download_release_asset(
            f"{valid_base}/app.exe",
            tmp_dir / "app.exe",
            expected_size=len(valid_bytes),
            on_progress=lambda d, t: progress_calls.append((d, t)),
            session=_FakeSess(
                _Resp(200, headers={"Content-Length": str(len(valid_bytes))}, chunks=[valid_bytes[:40], valid_bytes[40:]])
            ),
        )
        assert out.exists() and out.read_bytes() == valid_bytes
        assert progress_calls[-1] == (len(valid_bytes), len(valid_bytes))

        # Untrusted host must be rejected before download
        try:
            download_release_asset(
                "https://evil.example/app.exe",
                tmp_dir / "evil.exe",
                session=_FakeSess(_Resp(200, chunks=[valid_bytes])),
            )
            assert False, "Expected RuntimeError on untrusted host"
        except RuntimeError:
            pass

        # Invalid MZ header -> raises and removes .part
        bad_dest = tmp_dir / "bad.exe"
        try:
            download_release_asset(
                f"{valid_base}/bad.exe",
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
                f"{valid_base}/sz.exe",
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
                f"{valid_base}/c.exe",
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

    # Staging path lives in %TEMP%, never next to the running exe with .update.exe suffix
    staged = get_update_staging_path(Path(r"C:\MyFolder\MyApp.exe"), pid=777)
    assert staged.name == "MyApp.exe"
    assert staged.parent.name == "stalzone_update_777"
    assert staged.parent.parent.resolve() == Path(tempfile.gettempdir()).resolve()

    # Stale update artifact cleanup
    with tempfile.TemporaryDirectory() as tmp_c:
        c_dir = Path(tmp_c)
        main_exe = c_dir / "MyApp.exe"
        upd_exe = c_dir / "MyApp.update.exe"
        upd_part = c_dir / "MyApp.update.exe.part"
        old_dot = c_dir / ".MyApp.exe.old"
        new_dot = c_dir / ".MyApp.exe.new"
        for p in (main_exe, upd_exe, upd_part, old_dot, new_dot):
            p.write_bytes(b"x")
        removed = cleanup_stale_update_files(main_exe)
        assert len(removed) == 4
        assert [p.name for p in c_dir.iterdir()] == ["MyApp.exe"]
        # Never deletes itself if current_exe happens to be named *.update.exe
        upd_exe.write_bytes(b"self")
        assert cleanup_stale_update_files(upd_exe) == []
        assert upd_exe.exists()

    # Extended clean_pyinstaller_env: strips _PYI_*, _MEI*, _MEIPASS PATH entries, QT_* pointing inside _MEIPASS
    ext_env = clean_pyinstaller_env(
        {
            "PATH": r"C:\temp\mei\bin;C:\Windows\System32;C:\temp\mei",
            "_MEIPASS": r"C:\temp\mei",
            "_PYI_CUSTOM": "1",
            "_MEI12345": "1",
            "QT_PLUGIN_PATH": r"C:\temp\mei\PySide6\plugins",
            "KEEP_VAR": "ok",
        }
    )
    assert ext_env == {"PATH": r"C:\Windows\System32", "KEEP_VAR": "ok"}

    # PowerShell script builder sanity check
    ps1_text = build_windows_updater_ps1(
        Path(r"C:\Игры & Тест (100%)\app'1.exe"),
        Path(r"C:\Temp\stalzone_update_1\app'1.exe"),
        [111, 222],
        already_swapped=False,
        stage_dir=Path(r"C:\Temp\stalzone_update_1"),
        relaunch=True,
    )
    assert "app''1.exe" in ps1_text
    assert "111, 222" in ps1_text
    assert "if ($swapOk -and $stageDir" in ps1_text
    assert "if ($swapOk -and (Test-Path" in ps1_text

    bat_no_relaunch = build_windows_updater_script(
        Path(r"C:\App\MyApp.exe"),
        Path(r"C:\Temp\MyApp.exe"),
        123,
        relaunch=False,
    )
    assert 'start "" "%TARGET%"' not in bat_no_relaunch

    # Real end-to-end Windows self-update tests (in-place NTFS swap + deferred fallback)
    if sys.platform == "win32":
        import shutil
        import subprocess
        import time

        for allow_in_place in (True, False):
            with tempfile.TemporaryDirectory() as tmp_e2e:
                e2e_root = Path(tmp_e2e)
                app_dir = e2e_root / "Игры & Тест (100%)"
                app_dir.mkdir(parents=True)
                live_exe = app_dir / "STALZONE-Auction-Monitor.exe"
                legacy_upd = app_dir / "STALZONE-Auction-Monitor.update.exe"
                legacy_upd.write_bytes(b"LEGACY_STALE")

                shutil.copy2(sys.executable, live_exe)
                proc = subprocess.Popen([str(live_exe), "-c", "import time; time.sleep(1.0)"])
                try:
                    staged_exe = get_update_staging_path(live_exe, pid=proc.pid)
                    staged_exe.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sys.executable, staged_exe)
                    with open(staged_exe, "ab") as f:
                        f.write(b"UPDATED_V2")

                    script_path = apply_windows_exe_update(
                        staged_exe,
                        current_exe=live_exe,
                        pid=proc.pid,
                        relaunch=False,
                        allow_in_place_swap=allow_in_place,
                    )

                    if allow_in_place:
                        assert live_exe.read_bytes().endswith(b"UPDATED_V2")
                        assert not staged_exe.exists()

                    proc.wait(timeout=15)
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        if not script_path.exists() and not staged_exe.parent.exists() and not legacy_upd.exists():
                            break
                        time.sleep(0.2)

                    assert [p.name for p in app_dir.iterdir()] == ["STALZONE-Auction-Monitor.exe"]
                    assert live_exe.read_bytes().endswith(b"UPDATED_V2")
                    assert not staged_exe.parent.exists()
                    assert not script_path.exists()
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
                    shutil.rmtree(Path(tempfile.gettempdir()) / f"stalzone_update_{proc.pid}", ignore_errors=True)

    # QtUpdateDialog GUI smoke test
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtUpdateDialog

    _app = QApplication.instance() or QApplication([])
    dlg_up = QtUpdateDialog(None, initial_result=res_new)  # type: ignore[arg-type]
    assert dlg_up._check_btn.isEnabled()
    assert dlg_up._dl_btn.isEnabled()
    assert "1.1.0" in dlg_up._cl_box.toPlainText()
    dlg_up.close()

    dlg_cur = QtUpdateDialog(None, initial_result=res_same)  # type: ignore[arg-type]
    assert not dlg_cur._dl_btn.isEnabled()
    dlg_cur.close()

    print("[updater & dialog smoke] OK")


def test_disk_cache_tradable_backfill_and_save_non_auction() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        hp = Path(tmp) / "hist.json"
        dp = Path(tmp) / "dead.json"
        np = Path(tmp) / "non_auction.json"
        recent_iso = datetime.now(timezone.utc).isoformat()
        old_iso = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        hp.write_text(
            json.dumps(
                {
                    "_schema": 2,
                    "entries": {
                        "prod:ru:trad1": {"ts": 1000.0, "prices": [{"amount": 1, "price": 5000, "time": recent_iso}]},
                        "prod:ru:stale1": {"ts": 1000.0, "prices": [{"amount": 1, "price": 5000, "time": old_iso}]},
                        "demo:ru:demo1": {"ts": 1000.0, "prices": [{"amount": 1, "price": 5000, "time": recent_iso}]},
                    },
                }
            ),
            encoding="utf-8",
        )
        c = DiskCache(hp, dp, non_auction_path=np)
        trad_ids = c.get_tradable_ids(region="ru")
        assert "trad1" in trad_ids
        assert "stale1" not in trad_ids
        assert "demo1" not in trad_ids

        # save_non_auction must write non_auction.json without touching history_cache.json
        hp.unlink()
        c.save_non_auction()
        assert np.exists()
        assert not hp.exists()
    print("[disk_cache backfill & save_non_auction] OK")


def test_monitor_queue_auctionable_priority() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["misc"],
            watchlist={"wl1": None},
        )
        cat = ItemCatalog(
            [
                ItemInfo("uncl1", "Непровер1", "U1", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("ver1", "Проверен1", "V1", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("wl1", "Избранный", "W1", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        cache.mark_tradable("ver1", region="ru")
        mon = AuctionMonitor(cat, _MockApi(), cache, queue.Queue())  # type: ignore[arg-type]

        q, skipped_dead, skipped_cold, skipped_cheap = mon._build_scan_queue(cfg, cycle_num=1)
        assert [it.item_id for it, _ in q] == ["wl1", "ver1", "uncl1"]
        assert (skipped_dead, skipped_cold, skipped_cheap) == (0, 0, 0)
    print("[monitor queue auctionable priority] OK")


def test_zero_api_classification_from_cached_history() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("cached_ok", "КэшОк", "C1", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("cached_stale", "КэшСтар", "C2", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _MockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        recent_iso = datetime.now(timezone.utc).isoformat()
        old_iso = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        cache.set_history("cached_ok", [{"amount": 1, "price": 5000, "time": recent_iso}], mode="prod", region="ru")
        # Clear _tradable to prove _check_and_exclude_if_stale restores it with 0 API calls
        cache._tradable.clear()
        cache.set_history("cached_stale", [{"amount": 1, "price": 5000, "time": old_iso}], mode="prod", region="ru")

        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="prod", region="ru", selected_categories=["misc"])

        assert mon._check_and_exclude_if_stale(cat.by_id["cached_ok"], cfg) is False
        assert cache.is_verified_tradable("cached_ok", region="ru") is True
        assert api.lots_calls == []
        assert api.hist_calls == []

        assert mon._check_and_exclude_if_stale(cat.by_id["cached_stale"], cfg) is True
        assert "cached_stale" in cache.get_excluded_ids(region="ru")
        assert api.hist_calls == []
    print("[zero-api classification] OK")


def test_rate_limiter_429_dedup_and_smooth_header_pacing() -> None:
    lim = AdaptiveRateLimiter(initial_rps=6.0, max_rps=6.6, min_rps=1.0, burst=8)
    # Concurrent 429s during an active cooldown should halve target_rps only once
    lim.on_rate_limit(retry_after=0.5)
    assert lim.target_rps == 3.0
    lim.on_rate_limit(retry_after=0.5)
    lim.on_rate_limit(retry_after=0.5)
    assert lim.target_rps == 3.0, f"Concurrent 429s should not cascade-halve: {lim.target_rps}"

    # Smooth proactive pacing when remaining <= 40% of limit and > 10
    lim2 = AdaptiveRateLimiter(initial_rps=6.4, max_rps=6.6, min_rps=1.0, burst=8)
    now_srv = 1700000000.0
    lim2.on_headers(remaining=40, reset_ms=int((now_srv + 30.0) * 1000), limit=400, server_time=now_srv)
    assert lim2.cooldown_remaining == 0.0
    assert lim2._header_cap_rps is not None and lim2._header_cap_rps < 2.0

    # Window reset (remaining jumps up) clears _header_cap_rps and cooldown
    lim2.on_headers(remaining=398, reset_ms=int((now_srv + 60.0) * 1000), limit=400, server_time=now_srv)
    assert lim2._header_cap_rps is None
    assert lim2.cooldown_remaining == 0.0

    # Out-of-order stale response from an older reset window must be ignored
    lim2.on_headers(remaining=5, reset_ms=int((now_srv + 30.0) * 1000), limit=400, server_time=now_srv)
    assert lim2.cooldown_remaining == 0.0
    assert lim2.last_remaining == 398
    assert lim2._header_cap_rps is None

    # Expired cooldown clears stale _header_cap_rps on next acquire()
    lim2._header_cap_rps = 1.5
    lim2._cooldown_until = time.monotonic() - 0.01
    lim2.acquire()
    assert lim2._cooldown_until == 0.0
    assert lim2._header_cap_rps is None
    print("[rate_limiter 429 dedup & smooth pacing] OK")


def test_api_client_transient_network_retry() -> None:
    import requests as _req

    class _FlakySession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, _url: str, headers=None, params=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise _req.ReadTimeout("timed out")
            return _FakeResp(200, {"total": 1, "lots": []})

    client = StalzoneApiClient(mode="demo", speed="careful")
    sess = _FlakySession()
    client.session = sess  # type: ignore[assignment]
    res = client.get_lots("ru", "40vn", limit=1)
    assert res == {"total": 1, "lots": []}
    assert sess.calls == 2
    print("[api_client transient retry] OK")


def test_market_view_deferred_refresh_when_inactive() -> None:
    from PySide6.QtWidgets import QApplication
    from icon_loader import ItemIconLoader
    from qt_market import QtMarketExplorerPage

    _app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        api = _MockApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="demo", region="ru")
        loader = ItemIconLoader(cat, Path(tmp) / "icons")
        page = QtMarketExplorerPage(
            config=cfg,
            catalog=cat,
            api=api,  # type: ignore[arg-type]
            cache=cache,
            monitor=mon,
            icon_loader=loader,
            on_status=lambda _s: None,
            on_ensure_credentials=lambda: True,
            on_toggle_watchlist=lambda _id: True,
            on_sync_config=lambda: None,
        )
        try:
            assert page._active is False
            cat.exclude_id("40vn")
            page.refresh_catalog()
            assert page._catalog_dirty is True
            assert len(page._catalog_rows) == 0

            page.set_active(True)
            assert page._catalog_dirty is False
            assert len(page._catalog_rows) == 0
        finally:
            page.shutdown()
            loader.shutdown()
    print("[market_view deferred refresh] OK")


def test_deals_category_filter() -> None:
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtMonitorWindow

    d_art = DealResult(
        lot_key="y1q9|1|100000||",
        item_id="y1q9",
        item_name="Осколок",
        display_name="Осколок",
        category_ru="Артефакты",
        amount=1,
        buyout_price=100000,
        unit_buyout=100000.0,
        market_unit=130000.0,
        market_source="рынок",
        profit_unit=23500.0,
        profit_total=23500.0,
        profit_pct=23.5,
        end_time_str="1ч",
        is_watchlist=False,
        category="artefact",
    )
    d_misc = DealResult(
        lot_key="40vn|10|100000||",
        item_id="40vn",
        item_name="Аммиак",
        display_name="Аммиак",
        category_ru="Ресурсы и крафт",
        amount=10,
        buyout_price=100000,
        unit_buyout=10000.0,
        market_unit=13000.0,
        market_source="рынок",
        profit_unit=2350.0,
        profit_total=23500.0,
        profit_pct=23.5,
        end_time_str="1ч",
        is_watchlist=False,
        category="",  # tests catalog_by_id fallback
    )
    d_armor = DealResult(
        lot_key="arm1|1|200000||",
        item_id="arm1",
        item_name="Броня",
        display_name="Броня",
        category_ru="Костюмы",
        amount=1,
        buyout_price=200000,
        unit_buyout=200000.0,
        market_unit=250000.0,
        market_source="рынок",
        profit_unit=37500.0,
        profit_total=37500.0,
        profit_pct=18.75,
        end_time_str="1ч",
        is_watchlist=False,
        category="",  # tests category_ru fallback (arm1 not in catalog_by_id)
    )
    cat_map = {
        "40vn": ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
        "y1q9": ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
    }
    all_deals = [d_art, d_misc, d_armor]
    assert len(filter_deals(all_deals, category="all", catalog_by_id=cat_map)) == 3
    assert [d.item_id for d in filter_deals(all_deals, category="artefact", catalog_by_id=cat_map)] == ["y1q9"]
    assert [d.item_id for d in filter_deals(all_deals, category="misc", catalog_by_id=cat_map)] == ["40vn"]
    assert [d.item_id for d in filter_deals(all_deals, category="armor", catalog_by_id=cat_map)] == ["arm1"]

    _app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(list(cat_map.values()))
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        api = _MockApi()
        cfg = MonitorConfig(mode="demo", region="ru")
        win = QtMonitorWindow(
            cfg,
            Path(tmp) / "cfg.json",
            cat,
            api,  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
        )
        try:
            win.populate_deals(all_deals)
            labels = [win._deals_cat_cb.itemText(i) for i in range(win._deals_cat_cb.count())]
            assert "Все категории (3)" in labels
            assert "Артефакты (1)" in labels
            assert "Ресурсы и крафт (1)" in labels
            assert "Костюмы (1)" in labels

            idx_art = win._deals_cat_cb.findData("artefact")
            win._deals_cat_cb.setCurrentIndex(idx_art)
            assert [d.item_id for d in win._visible_deals] == ["y1q9"]
            assert not win._reset_btn.isHidden()

            from dataclasses import replace

            d_art2 = replace(d_art, lot_key="y1q9|1|95000||", buyout_price=95000)
            win.populate_deals([d_art, d_art2, d_misc])
            idx_art2 = win._deals_cat_cb.findData("artefact")
            assert win._deals_cat_cb.itemText(idx_art2) == "Артефакты (2)"
            assert len(win._visible_deals) == 2

            win._reset_filters()
            assert win._deals_cat_key == "all"
            assert win._deals_cat_cb.itemText(0) == "Все категории (3)"
            assert len(win._visible_deals) == 3
        finally:
            win._shutdown_before_exit()
            win.close()
    print("[deals category filter] OK")


def test_sales_24h_metrics_sorting_and_gui() -> None:
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtMonitorWindow

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    ts_in_23h59 = (now - timedelta(hours=23, minutes=59)).isoformat()
    ts_out_24h01 = (now - timedelta(hours=24, minutes=1)).isoformat()
    ts_recent = (now - timedelta(hours=2)).isoformat()

    # 1. compute_sales_24h & format_sales_24h
    hist = [
        {"amount": 1, "price": 1000, "time": ts_in_23h59},
        {"amount": 2, "price": 2000, "time": ts_out_24h01},
        {"amount": 1, "price": 0, "time": ts_recent},
        {"amount": 1, "price": 5000, "time": ts_recent, "additional": {"qlt": 3, "ptn": 10}},
        {"amount": 1, "price": 4000, "time": ts_recent, "additional": {"ptn": 5}},
    ]
    tot, by_tier, capped, has_tier = compute_sales_24h(hist, now_utc=now)
    assert tot == 3
    assert by_tier[(0, 0)] == 1
    assert by_tier[(3, 10)] == 1
    assert by_tier[(0, 5)] == 1
    assert capped is False
    assert has_tier is True
    assert format_sales_24h(None) == "—"
    assert format_sales_24h(45, is_tiered=False, capped=False) == "45"
    assert format_sales_24h(200, is_tiered=False, capped=True) == "200+"
    assert format_sales_24h(45, 3, is_tiered=True, capped=False) == "3 / 45"
    assert format_sales_24h(200, 12, is_tiered=True, capped=True) == "12 / 200+"

    # Capped detection: 200 entries all within 24h -> capped=True
    dense_200 = [{"amount": 1, "price": 1000, "time": (now - timedelta(minutes=i)).isoformat()} for i in range(200)]
    tot_d, _, capped_d, _ = compute_sales_24h(dense_200, now_utc=now)
    assert tot_d == 200 and capped_d is True

    # 200 entries spanning >24h -> capped=False
    spread_200 = (
        [{"amount": 1, "price": 1000, "time": ts_recent} for _ in range(199)]
        + [{"amount": 1, "price": 1000, "time": ts_out_24h01}]
    )
    tot_s, _, capped_s, _ = compute_sales_24h(spread_200, now_utc=now)
    assert tot_s == 199 and capped_s is False

    # Sampled history with >= 200 entries in 24h -> capped=True
    sampled_200 = [{"amount": 1, "price": 1000, "time": ts_recent} for _ in range(205)]
    tot_sm, _, capped_sm, _ = compute_sales_24h(sampled_200, now_utc=now, history_sampled=True)
    assert tot_sm == 205 and capped_sm is True

    # 2. evaluate_lots integration
    misc_item = ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")
    misc_hist = [{"amount": 1, "price": 15000, "time": ts_recent} for _ in range(6)]
    misc_lots = [{"amount": 1, "buyoutPrice": 10000, "startTime": "s1", "endTime": "2026-12-06T18:00:00Z"}]
    misc_deals = evaluate_lots(misc_item, misc_lots, misc_hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(misc_deals) == 1
    assert misc_deals[0].is_tiered is False
    assert misc_deals[0].sales_24h == 6 and misc_deals[0].sales_24h_tier == 6

    art_item = ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")
    art_hist = (
        [{"amount": 1, "price": 500000, "time": ts_recent, "additional": {"qlt": 3, "ptn": 10}} for _ in range(5)]
        + [{"amount": 1, "price": 100000, "time": ts_recent, "additional": {"qlt": 0, "ptn": 0}} for _ in range(5)]
    )
    art_lots = [
        {"amount": 1, "buyoutPrice": 350000, "additional": {"qlt": 3, "ptn": 10, "stats_random": 0.5}},
        {"amount": 1, "buyoutPrice": 70000, "additional": {"qlt": 0, "ptn": 0}},
    ]
    art_deals = evaluate_lots(art_item, art_lots, art_hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(art_deals) == 2
    assert all(d.is_tiered and d.sales_24h == 10 and d.sales_24h_tier == 5 for d in art_deals)

    wpn_item = ItemInfo("w1", "А-545", "A-545", "weapon", "Оружие", "RANK_MASTER", "NONE")
    wpn_hist = (
        [{"amount": 1, "price": 1000000, "time": ts_recent, "additional": {"ptn": 0}} for _ in range(5)]
        + [{"amount": 1, "price": 1500000, "time": ts_recent, "additional": {"ptn": 5}} for _ in range(2)]
    )
    wpn_lots = [{"amount": 1, "buyoutPrice": 700000, "additional": {"ptn": 0}}]
    wpn_deals = evaluate_lots(wpn_item, wpn_lots, wpn_hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(wpn_deals) == 1
    assert wpn_deals[0].is_tiered is True and wpn_deals[0].sales_24h == 7 and wpn_deals[0].sales_24h_tier == 5

    # Watchlist item with target_unit_price > 0 and unknown history -> sales_24h is None
    wl_no_hist = evaluate_lots(
        misc_item, misc_lots, [], target_unit_price=15000.0, is_watchlist=True, now_utc=now, history_known=False
    )
    assert len(wl_no_hist) == 1 and wl_no_hist[0].sales_24h is None and wl_no_hist[0].sales_24h_tier is None
    wl_with_hist = evaluate_lots(
        misc_item, misc_lots, misc_hist, target_unit_price=15000.0, is_watchlist=True, now_utc=now, history_known=True
    )
    assert len(wl_with_hist) == 1 and wl_with_hist[0].sales_24h == 6

    # 3. sort_deals("sales_24h")
    d_45 = DealResult("k1", "m1", "A", "A", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, sales_24h=45, sales_24h_tier=45)
    d_tier = DealResult("k2", "y1q9", "Осколок", "Осколок [Редк., +10]", "Артефакты", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, tier=(3, 10), category="artefact", sales_24h=45, sales_24h_tier=3, is_tiered=True)
    d_cap = DealResult("k3", "m2", "C", "C", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, sales_24h=200, sales_24h_tier=200, sales_24h_capped=True)
    d_none = DealResult("k4", "m3", "D", "D", "c", 1, 100, 100.0, 200.0, "рынок", 90.0, 90.0, 90.0, "1ч", False, sales_24h=None)

    desc_sorted = sort_deals([d_none, d_tier, d_45, d_cap], "sales_24h", desc=True)
    assert [d.lot_key for d in desc_sorted] == ["k3", "k1", "k2", "k4"]
    asc_sorted = sort_deals([d_none, d_cap, d_45, d_tier], "sales_24h", desc=False)
    assert [d.lot_key for d in asc_sorted] == ["k2", "k1", "k3", "k4"]

    # 4. QtMonitorWindow order-book sales_24h tier vs total check
    _app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([misc_item, art_item])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        now_iso = datetime.now(timezone.utc).isoformat()
        cache.set_history(
            "y1q9",
            [{"amount": 1, "price": 500000, "time": now_iso, "additional": {"qlt": 3, "ptn": 10}} for _ in range(3)]
            + [{"amount": 1, "price": 100000, "time": now_iso, "additional": {"qlt": 0, "ptn": 0}} for _ in range(42)],
            mode="demo",
            region="ru",
        )
        api = _MockApi()
        cfg = MonitorConfig(mode="demo", region="ru")
        win = QtMonitorWindow(
            cfg,
            Path(tmp) / "cfg.json",
            cat,
            api,  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
        )
        try:
            win.monitor.set_cached_lots(
                "demo",
                "ru",
                "y1q9",
                1,
                [{"amount": 1, "buyoutPrice": 350000, "additional": {"qlt": 3, "ptn": 10}}],
            )
            win.populate_deals([d_45, d_tier, d_cap, d_none])
            assert len(win._visible_deals) == 4
            win._on_deal_clicked(d_tier)
            assert "Продаж/24ч: 3 / 45" in win._ob_stats_lbl.text()

            win._ob_same_tier_chk.setChecked(False)
            assert "Продаж/24ч: 45" in win._ob_stats_lbl.text()
            assert "Продаж/24ч: 3 / 45" not in win._ob_stats_lbl.text()
        finally:
            win._shutdown_before_exit()
            win.close()
    print("[sales 24h metrics, sorting & gui] OK")


def test_catalog_icon_path_parsing() -> None:
    raw = [
        {
            "data": "/items/artefact/y1q9.json",
            "icon": "/icons/artefact/y1q9.png",
            "name": {"lines": {"ru": "Осколок", "en": "Shard"}},
            "color": "RANK_MASTER",
            "status": {"state": "NONE"},
        }
    ]
    items = parse_listing_entries(raw)
    assert len(items) == 1
    assert items[0].icon_path == "/icons/artefact/y1q9.png"
    legacy_item = ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")
    assert legacy_item.icon_path == ""
    print("[catalog icon_path] OK")


def test_deal_reliability_and_discount_metrics() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=10)).isoformat()
    art = ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "DEFAULT", "NONE")
    hist = [{"amount": 1, "price": 100000, "time": recent, "additional": {"qlt": 4}} for _ in range(35)]
    lots = [
        {"amount": 1, "buyoutPrice": 78000, "startTime": "2026-12-06T10:00:00Z", "endTime": "2026-12-06T22:00:00Z", "additional": {"qlt": 4, "ptn": 15, "stats_random": 0.5}},
        {"amount": 1, "buyoutPrice": 100000, "additional": {"qlt": 4, "ptn": 15}},
        {"amount": 1, "buyoutPrice": 102000, "additional": {"qlt": 4, "ptn": 15}},
        {"amount": 1, "buyoutPrice": 105000, "additional": {"qlt": 4, "ptn": 15}},
    ]
    # Note: first lot has ptn=15 while others have ptn=15 -> tier (4,15) has 4 active lots, no hist for (4,15) -> uses "лоты"
    # Test with ptn=0 so hist matches (4,0):
    lots_0 = [
        {"amount": 1, "buyoutPrice": 78000, "startTime": "2026-12-06T10:00:00Z", "endTime": "2026-12-06T22:00:00Z", "additional": {"qlt": 4, "stats_random": 0.5}},
        {"amount": 1, "buyoutPrice": 100000, "additional": {"qlt": 4}},
        {"amount": 1, "buyoutPrice": 102000, "additional": {"qlt": 4}},
        {"amount": 1, "buyoutPrice": 105000, "additional": {"qlt": 4}},
    ]
    deals = evaluate_lots(art, lots_0, hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(deals) == 1
    d = deals[0]
    assert d.sales_72h == 35
    assert d.order_book_count == 4
    assert d.reliability_score >= 70
    assert d.reliability_label == "Смело"
    assert round(d.discount_pct, 1) == 22.0
    assert d.start_time_iso == "2026-12-06T10:00:00Z"
    print("[deal reliability & discount] OK")


def test_qt_app_and_icon_loader_smoke() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication
    from qt_gui import DealCardWidget, EarlierDealRowWidget, QtMonitorWindow

    listing_path = Path(__file__).resolve().parent / "data" / "listing_ru.json"
    if listing_path.is_file():
        real_cat = ItemCatalog.load(listing_path)
        assert real_cat.by_id["4l1r"].name_ru == "Протоцибуля"
        assert real_cat.by_id["4l1r"].icon_path == "/icons/artefact/gravity/4l1r.png"
        assert real_cat.by_id["40vn"].name_ru == "Аммиак"
        assert real_cat.by_id["40vn"].icon_path == "/icons/misc/40vn.png"

    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP", "/icons/misc/40vn.png"),
                ItemInfo("4l1r", "Протоцибуля", "Protoonion", "artefact", "Артефакты", "DEFAULT", "NONE", "/icons/artefact/gravity/4l1r.png"),
            ]
        )
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        now_iso = datetime.now(timezone.utc).isoformat()
        cache.set_history("4l1r", [{"amount": 1, "price": 1600000, "time": now_iso, "additional": {"qlt": 4, "ptn": 15}}] * 5, mode="demo", region="ru")
        api = _MockApi()
        cfg = MonitorConfig(mode="demo", region="ru", min_profit_total=0, min_reliability=0)
        win = QtMonitorWindow(
            cfg,
            Path(tmp) / "cfg.json",
            cat,
            api,  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
        )
        deals = [
            DealResult(f"4l1r|1|{1299999 + i}||", "4l1r", "Протоцибуля", "Протоцибуля [Искл., +15]", "Артефакты", 1, 1299999 + i, 1299999.0 + i, 1601874.0, "рынок", 221782.0, 221782.0, 17.1, "1д 23ч", False, category="artefact", tier=(4, 15), sales_72h=18, order_book_count=8, reliability_score=83, reliability_label="Смело", discount_pct=21.2)
            for i in range(7)
        ]
        win.populate_deals(deals)
        rows = win._deals_model._rows
        assert any(r.kind == "featured" for r in rows)
        assert any(r.kind == "earlier" for r in rows)
        assert len(win._visible_deals) == 7

        # Clicking a deal card must update selection without rebuilding model rows
        old_rows_id = id(win._deals_model._rows)
        win._on_deal_clicked(deals[1])
        assert not win._ob_panel.isHidden()
        assert id(win._deals_model._rows) == old_rows_id
        assert win._deals_model._selected_lot_key == deals[1].lot_key

        # Verify DiskCache history_version and summary cache invalidation
        v0 = cache.history_version
        s0 = cache.get_history_summary_map(mode="demo", region="ru")
        assert s0["4l1r"][0] == 1600000.0
        cache.set_history("4l1r", [{"amount": 1, "price": 2000000, "time": now_iso, "additional": {"qlt": 4, "ptn": 15}}] * 5, mode="demo", region="ru")
        assert cache.history_version == v0 + 1
        s1 = cache.get_history_summary_map(mode="demo", region="ru")
        assert s1["4l1r"][0] == 2000000.0

        # Verify dark palette and readable dark background on Categories drawer
        assert app.palette().color(QPalette.Base).lightness() < 40
        win._drawer_btn.click()
        app.processEvents()
        assert not win._side_panel.isHidden()
        expected_nonempty_cats = sum(1 for _, _, cnt in cat.category_counts() if cnt > 0)
        assert win._cat_tree.topLevelItemCount() == expected_nonempty_cats and len(win._cat_nodes) >= 2
        assert win._cat_tree.objectName() == "catTree"
        vp_ss = win._cat_tree.viewport().styleSheet()
        assert "#0e0f12" in vp_ss or "#0a0d15" in vp_ss

        win.switch_page("hideout")
        assert win._active_page == "hideout"

        win.switch_page("market")
        assert win._active_page == "market"
        assert win.market_page._cat_model.rowCount() == 2
        win.open_item_in_market("4l1r", tier=(4, 15))
        app.processEvents()
        assert win.market_page._selected_item_id == "4l1r"

        # Verify segmented multi-select upgrade buttons (все / +0 / +5 / +10 / +15)
        win.switch_page("monitor")
        upg_deals = [
            DealResult("u0", "4l1r", "Протоцибуля", "Протоцибуля [Искл.]", "Артефакты", 1, 100000, 100000.0, 200000.0, "рынок", 90000.0, 90000.0, 90.0, "1ч", False, category="artefact", tier=(4, 0), reliability_score=80, reliability_label="Смело"),
            DealResult("u10", "4l1r", "Протоцибуля", "Протоцибуля [Искл., +10]", "Артефакты", 1, 100000, 100000.0, 200000.0, "рынок", 90000.0, 90000.0, 90.0, "1ч", False, category="artefact", tier=(4, 10), reliability_score=80, reliability_label="Смело"),
            DealResult("u15", "4l1r", "Протоцибуля", "Протоцибуля [Искл., +15]", "Артефакты", 1, 100000, 100000.0, 200000.0, "рынок", 90000.0, 90000.0, 90.0, "1ч", False, category="artefact", tier=(4, 15), reliability_score=80, reliability_label="Смело"),
        ]
        win.populate_deals(upg_deals)
        assert win._upg_all_btn.isChecked() and win.config.allowed_upgrades is None
        win._upg_preset_btns[0].click()
        assert win.config.allowed_upgrades == [0]
        assert not win._upg_all_btn.isChecked() and win._upg_preset_btns[0].isChecked()
        win._upg_preset_btns[15].click()
        assert win.config.allowed_upgrades == [0, 15]
        assert [d.lot_key for d in win._visible_deals] == ["u0", "u15"]
        assert not win._reset_btn.isHidden()
        win._upg_preset_btns[0].click()
        assert win.config.allowed_upgrades == [15]
        win._upg_preset_btns[15].click()
        assert win.config.allowed_upgrades is None and win._upg_all_btn.isChecked()
        win._upg_preset_btns[0].click()
        win._upg_preset_btns[15].click()
        win._upg_all_btn.click()
        assert win.config.allowed_upgrades is None and len(win._visible_deals) == 3
        win._upg_preset_btns[0].click()
        win._upg_preset_btns[15].click()
        win._reset_btn.click()
        assert win.config.allowed_upgrades is None and win._upg_all_btn.isChecked()
        win.close()
    print("[qt app & icon loader smoke] OK")


def test_qt_responsive_layout_no_overlap() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from qt_gui import DealCardWidget, EarlierDealRowWidget, QtMonitorWindow

    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("y1q9", "Рюкзак «Хелбой-У» длинное название", "Backpack", "backpacks", "Рюкзаки и сумки", "RANK_STALKER", "NONE"),
                ItemInfo("4l1r", "Нервяк", "Nervyak", "artefact", "Артефакты", "DEFAULT", "NONE"),
            ]
        )
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        now_iso = datetime.now(timezone.utc).isoformat()
        cache.set_history("4l1r", [{"amount": 1, "price": 1794250, "time": now_iso, "additional": {"qlt": 3, "ptn": 15}}] * 5, mode="demo", region="ru")
        api = _MockApi()
        cfg = MonitorConfig(mode="demo", region="ru", min_profit_total=0, min_reliability=0)
        win = QtMonitorWindow(
            cfg,
            Path(tmp) / "cfg.json",
            cat,
            api,  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
        )
        deals = [
            DealResult(
                f"4l1r|1|{1550000 + i}||",
                "4l1r" if i % 2 else "y1q9",
                "Нервяк" if i % 2 else "Рюкзак «Хелбой-У» очень длинное название",
                "Нервяк [Редкий, +15] (ролл 98%)",
                "Артефакты" if i % 2 else "Рюкзаки и сумки",
                1 if i % 2 else 3,
                1550000 + i * 1000,
                1550000.0 + i * 1000,
                1794250.0,
                "рынок",
                154537.0,
                154537.0,
                10.0,
                "1д 2ч",
                i == 0,
                category="artefact" if i % 2 else "backpacks",
                tier=(3, 15) if i % 2 else (2, 0),
                sales_72h=18,
                order_book_count=8,
                reliability_score=99,
                reliability_label="Смело",
                discount_pct=27.6,
            )
            for i in range(8)
        ]
        win.show()
        win.populate_deals(deals)
        win._drawer_btn.click()
        win._on_deal_clicked(deals[0])
        app.processEvents()

        for w_size, h_size in ((960, 820), (1024, 900)):
            win.resize(w_size, h_size)
            app.processEvents()

            fb_rect = win._filter_bar.rect()
            fb_children = [
                c for c in win._filter_bar.children()
                if hasattr(c, "geometry") and c.isWidgetType() and not c.isHidden()
            ]
            for c in fb_children:
                g = c.geometry()
                assert fb_rect.contains(g), f"Filter child {c} {g} outside {fb_rect} at {w_size}x{h_size}"
            for idx_a in range(len(fb_children)):
                for idx_b in range(idx_a + 1, len(fb_children)):
                    ra = fb_children[idx_a].geometry()
                    rb = fb_children[idx_b].geometry()
                    assert not ra.intersects(rb), f"Filter children overlap at {w_size}x{h_size}: {ra} vs {rb}"

            for reg_btn in win._region_btns.values():
                assert reg_btn.width() >= 30, f"Region button crushed: {reg_btn.width()}"
            assert win._upg_all_btn.width() >= 30, f"Upgrade all button crushed: {win._upg_all_btn.width()}"
            for upg_btn in win._upg_preset_btns.values():
                assert upg_btn.width() >= 30, f"Upgrade button crushed: {upg_btn.width()}"

            from PySide6.QtWidgets import QStyleOptionViewItem

            opt = QStyleOptionViewItem()
            opt.rect = win._deals_view.viewport().rect()
            feat_rows = [
                i for i, r in enumerate(win._deals_model._rows) if r.kind == "featured"
            ]
            earlier_rows = [
                i for i, r in enumerate(win._deals_model._rows) if r.kind == "earlier"
            ]
            assert feat_rows and all(
                win._deals_delegate.sizeHint(opt, win._deals_model.index(i, 0)).height()
                == DealCardWidget.STACKED_HEIGHT + win._deals_delegate.FEAT_GAP
                for i in feat_rows
            )
            assert earlier_rows and all(
                win._deals_delegate.sizeHint(opt, win._deals_model.index(i, 0)).height()
                == EarlierDealRowWidget.STACKED_HEIGHT + win._deals_delegate.ROW_GAP
                for i in earlier_rows
            )
            pix = win.grab()
            assert not pix.isNull()

        # Expand to wide layout with sidebar closed -> cards/rows switch back to single-row mode
        win._drawer_btn.click()
        win.resize(1420, 860)
        app.processEvents()
        opt_wide = QStyleOptionViewItem()
        opt_wide.rect = win._deals_view.viewport().rect()
        feat_rows = [i for i, r in enumerate(win._deals_model._rows) if r.kind == "featured"]
        earlier_rows = [i for i, r in enumerate(win._deals_model._rows) if r.kind == "earlier"]
        assert feat_rows and all(
            win._deals_delegate.sizeHint(opt_wide, win._deals_model.index(i, 0)).height()
            == DealCardWidget.WIDE_HEIGHT + win._deals_delegate.FEAT_GAP
            for i in feat_rows
        )
        assert earlier_rows and all(
            win._deals_delegate.sizeHint(opt_wide, win._deals_model.index(i, 0)).height()
            == EarlierDealRowWidget.WIDE_HEIGHT + win._deals_delegate.ROW_GAP
            for i in earlier_rows
        )
        win.close()
    print("[qt responsive layout no overlap] OK")


def test_monitor_active_deals_priority_and_stale_history_fastpath() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("wl1", "Избр", "WL", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("act1", "АктивСделка", "Act", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("cold1", "Холод", "Cold", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
                ItemInfo("no_deal", "БезСделки", "NoDeal", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ]
        )
        api = _MockApi()
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json", history_ttl_sec=60)
        # Seed stale-but-<24h history (120s old > 60s TTL)
        stale_ts = time.time() - 120.0
        now_iso = datetime.now(timezone.utc).isoformat()
        cache.set_history("no_deal", [{"amount": 1, "price": 5000, "time": now_iso}] * 5, mode="prod", region="ru", now=stale_ts)
        cache.set_history("act1", [{"amount": 1, "price": 15000, "time": now_iso}] * 5, mode="prod", region="ru", now=stale_ts)
        cache.mark_tradable("act1", region="ru")
        cache.mark_tradable("cold1", region="ru")
        cache.mark_tradable("no_deal", region="ru")

        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        mon._item_tier["act1"] = 2
        mon._item_tier["cold1"] = 2

        cfg = MonitorConfig(mode="prod", region="ru", watchlist={"wl1": None}, selected_categories=["misc"], commission_pct=5.0, min_profit_pct=5.0)
        q_items, _, _, _ = mon._build_scan_queue(cfg, cycle_num=2, active_deal_ids={"act1"})
        q_ids = [it.item_id for it, _ in q_items]
        assert q_ids[0] == "wl1"
        assert q_ids[1] == "act1"  # prioritized right after watchlist and not skipped by cold tier
        assert "cold1" not in q_ids  # skipped on cycle 2

        # _scan_one_item on no_deal with stale (<24h) history: 0 /history calls when no candidate deals!
        api.hist_calls.clear()
        api.get_lots = lambda reg, iid, limit=200, stop_event=None: (  # type: ignore[method-assign]
            {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 10000, "startTime": "s", "endTime": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}]}
            if iid == "act1"
            else {"total": 1, "lots": [{"amount": 1, "buyoutPrice": 5000, "startTime": "s", "endTime": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}]}
        )
        res_no = mon._scan_one_item(cat.by_id["no_deal"], is_watchlist=False, config=cfg)
        assert res_no == []
        assert api.hist_calls.count("no_deal") == 0

        # _scan_one_item on act1 with candidate deal: confirms against fresh /history (1 call)
        res_yes = mon._scan_one_item(cat.by_id["act1"], is_watchlist=False, config=cfg)
        assert len(res_yes) == 1
        assert api.hist_calls.count("act1") == 1

        # Hot item with <24h stale history and no deals must NOT bypass stale fastpath
        mon._hot_ids.add("no_deal")
        api.hist_calls.clear()
        res_hot = mon._scan_one_item(cat.by_id["no_deal"], is_watchlist=False, config=cfg)
        assert res_hot == []
        assert api.hist_calls.count("no_deal") == 0

        # _fetch_lots_paginated early-stops on page 1 when >=100 buyout lots are on page 1
        offsets_seen: list[int] = []

        def _paged_lots(reg, iid, limit=200, offset=0, stop_event=None):
            offsets_seen.append(offset)
            if iid == "full_p1":
                lots = [{"amount": 1, "buyoutPrice": 1000 + i} for i in range(200)]
                return {"total": 450, "lots": lots}
            lots = [{"amount": 1, "buyoutPrice": 0} for _ in range(195)] + [
                {"amount": 1, "buyoutPrice": 1000 + i} for i in range(5)
            ]
            return {"total": 450, "lots": lots}

        api.get_lots = _paged_lots  # type: ignore[method-assign]
        offsets_seen.clear()
        mon._fetch_lots_paginated("ru", "full_p1", max_lots=400, category="misc")
        assert offsets_seen == [0], f"Expected early stop at page 1, got {offsets_seen}"

        offsets_seen.clear()
        mon._fetch_lots_paginated("ru", "bid_heavy", max_lots=400, category="misc")
        assert sorted(offsets_seen) == [0, 200], f"Expected page 2 for bid-heavy page 1, got {offsets_seen}"
    print("[monitor active deals priority & stale fastpath] OK")


def test_protoartefact_catalog_and_deep_qlt_scan() -> None:
    from analyzer import _tier_key
    from loot_catalog import LootCatalog

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        listing_p = tmp_path / "listing.json"
        raw_listing = [
            {
                "data": "/items/misc/40vn.json",
                "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
                "color": "DEFAULT",
                "status": {"state": "NON_DROP"},
            }
        ]
        listing_p.write_text(json.dumps(raw_listing, ensure_ascii=False), encoding="utf-8")

        cat = ItemCatalog.load(listing_p)
        assert "dm6l2" in cat.by_id
        assert cat.by_id["dm6l2"].name_ru == "Протоартефакт"
        assert cat.by_id["dm6l2"].category == "artefact"
        assert "y4gr3" in cat.by_id
        assert cat.by_id["y4gr3"].category == "misc"

        # No duplication if already present in listing.json
        raw_with_dm6l2 = raw_listing + [
            {
                "data": "/items/artefact/dm6l2.json",
                "name": {"lines": {"ru": "Протоартефакт", "en": "Protoartifact"}},
                "color": "DEFAULT",
                "status": {"state": "NONE"},
            }
        ]
        listing_dup = tmp_path / "listing_dup.json"
        listing_dup.write_text(json.dumps(raw_with_dm6l2, ensure_ascii=False), encoding="utf-8")
        cat_dup = ItemCatalog.load(listing_dup)
        assert sum(1 for it in cat_dup.items if it.item_id == "dm6l2") == 1

        # Excluded IDs respected
        cat_excl = ItemCatalog.load(listing_p, excluded_ids={"dm6l2"})
        assert "dm6l2" not in cat_excl.by_id

        # LootCatalog maps Протоартефакт to auctionable dm6l2
        loot_cat = LootCatalog.load(listing_p)
        assert "dm6l2" in loot_cat.by_id
        assert loot_cat.by_id["dm6l2"].is_auctionable is True
        matched, score = loot_cat.match_by_name("Протоартефакт")
        assert matched is not None and matched.item_id == "dm6l2" and score == 1.0

        # evaluate_lots & filter_deals separate qlt=0..4 independently with stacks
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(hours=2)).isoformat()
        proto = cat.by_id["dm6l2"]
        hist_tiers = (
            [{"amount": 10, "price": 23000, "time": recent, "additional": {}} for _ in range(5)]
            + [{"amount": 10, "price": 45000, "time": recent, "additional": {"qlt": 1}} for _ in range(5)]
            + [{"amount": 10, "price": 120000, "time": recent, "additional": {"qlt": 2}} for _ in range(5)]
            + [{"amount": 5, "price": 150000, "time": recent, "additional": {"qlt": 3}} for _ in range(5)]
            + [{"amount": 2, "price": 200000, "time": recent, "additional": {"qlt": 4}} for _ in range(5)]
        )
        lots_tiers = [
            {"amount": 10, "buyoutPrice": 15000, "additional": {}},         # 1500 vs 2300 (qlt 0)
            {"amount": 10, "buyoutPrice": 30000, "additional": {"qlt": 1}}, # 3000 vs 4500 (qlt 1)
            {"amount": 5, "buyoutPrice": 40000, "additional": {"qlt": 2}},  # 8000 vs 12000 (qlt 2)
            {"amount": 4, "buyoutPrice": 80000, "additional": {"qlt": 3}},  # 20000 vs 30000 (qlt 3)
            {"amount": 2, "buyoutPrice": 140000, "additional": {"qlt": 4}}, # 70000 vs 100000 (qlt 4)
        ]
        deals = evaluate_lots(proto, lots_tiers, hist_tiers, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
        assert len(deals) == 5
        by_q = {d.tier[0]: d for d in deals}
        assert by_q[0].is_common_artefact is True
        for q in (1, 2, 3, 4):
            assert by_q[q].is_common_artefact is False
        assert round(by_q[4].profit_total) == round((100000 * 0.95 - 70000) * 2)
        filtered_rare = filter_deals(deals, allowed_qualities=[3, 4], catalog_by_id=cat.by_id)
        assert {d.tier[0] for d in filtered_rare} == {3, 4}

        # Deep pagination & multi-page merged history in AuctionMonitor for dm6l2
        cache = DiskCache(tmp_path / "h.json", tmp_path / "d.json")
        now_iso = datetime.now(timezone.utc).isoformat()

        class _DeepMockApi:
            def __init__(self) -> None:
                self.lot_offsets: list[int] = []
                self.hist_offsets: list[int] = []

            def get_lots(self, reg, iid, limit=200, offset=0, stop_event=None):
                self.lot_offsets.append(offset)
                if offset == 0:
                    lots = [{"amount": 1, "buyoutPrice": 2500, "additional": {}} for _ in range(200)]
                elif offset == 200:
                    lots = [{"amount": 1, "buyoutPrice": 4500, "additional": {"qlt": 1}} for _ in range(200)]
                elif offset == 400:
                    lots = [{"amount": 1, "buyoutPrice": 12000, "additional": {"qlt": 2}} for _ in range(200)]
                else:
                    lots = [{"amount": 2, "buyoutPrice": 120000, "additional": {"qlt": 4}}] + [
                        {"amount": 1, "buyoutPrice": 100000, "additional": {"qlt": 4}} for _ in range(99)
                    ]
                return {"total": 700, "lots": lots}

            def get_history(self, reg, iid, limit=200, offset=0, stop_event=None):
                self.hist_offsets.append(offset)
                if offset in (0, 200):
                    prices = [{"amount": 1, "price": 2300, "time": now_iso, "additional": {}} for _ in range(200)]
                elif offset == 400:
                    prices = [{"amount": 1, "price": 100000, "time": now_iso, "additional": {"qlt": 4}} for _ in range(10)]
                else:
                    prices = []
                return {"total": 410, "prices": prices}

        api = _DeepMockApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())
        cfg = MonitorConfig(mode="prod", region="ru", selected_categories=["artefact"], commission_pct=5.0, min_profit_pct=5.0)
        found = mon._scan_one_item(proto, is_watchlist=False, config=cfg)
        assert sorted(api.lot_offsets) == [0, 200, 400, 600], f"Expected full lot pagination, got {api.lot_offsets}"
        assert sorted(api.hist_offsets) == [0, 200, 400], f"Expected multi-page history, got {api.hist_offsets}"
        assert any(d.tier == (4, 0) for d in found), f"Expected qlt=4 deal from offset 600, got {found}"

        # fetch_item_snapshot preserves merged history
        api.lot_offsets.clear()
        api.hist_offsets.clear()
        _ts, tot, snap_lots, snap_hist = mon.fetch_item_snapshot("dm6l2", cfg, force_refresh_history=True)
        assert tot == 700 and len(snap_lots) == 700
        assert any(_tier_key(p.get("additional")) == (4, 0) for p in snap_hist)
    print("[protoartefact catalog & deep qlt scan] OK")


def test_subcategory_tree_and_per_item_selection() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtMonitorWindow

    # 1. parse_listing_entries subcategory parsing & category_tree()
    raw_entries = [
        {"data": "/items/artefact/thermal/t1.json", "color": "DEFAULT", "status": {"state": "NONE"}, "name": {"lines": {"ru": "Огонек", "en": "Ogonek"}}},
        {"data": "/items/artefact/gravity/g1.json", "color": "DEFAULT", "status": {"state": "NONE"}, "name": {"lines": {"ru": "Ягодка", "en": "Berry"}}},
        {"data": "/items/weapon/assault_rifle/w1.json", "color": "RANK_MASTER", "status": {"state": "NONE"}, "name": {"lines": {"ru": "А-545", "en": "A-545"}}},
        {"data": "/items/medicine/m1.json", "color": "DEFAULT", "status": {"state": "NONE"}, "name": {"lines": {"ru": "Аптечка", "en": "Medkit"}}},
        {"data": "/items/weapon_modules/weapon_module_core/wm1.json", "color": "DEFAULT", "status": {"state": "NONE"}, "name": {"lines": {"ru": "Ядро модуля", "en": "Core"}}},
        {"data": "/items/misc/c1.json", "color": "DEFAULT", "status": {"state": "NONE"}, "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}}},
    ]
    parsed = parse_listing_entries(raw_entries)
    by_id = {it.item_id: it for it in parsed}
    assert by_id["t1"].category == "artefact" and by_id["t1"].subcategory == "thermal" and by_id["t1"].subcategory_ru == "Термические"
    assert by_id["w1"].category == "weapon" and by_id["w1"].subcategory == "assault_rifle" and by_id["w1"].subcategory_ru == "Автоматы"
    assert by_id["m1"].category == "supply" and by_id["m1"].subcategory == "medicine" and by_id["m1"].subcategory_ru == "Медикаменты"
    assert by_id["wm1"].category == "attachment" and by_id["wm1"].subcategory == "weapon_modules" and by_id["wm1"].subcategory_ru == "Модули оружия"
    assert by_id["c1"].category == "misc" and by_id["c1"].subcategory == "" and by_id["c1"].subcategory_ru == ""

    cat = ItemCatalog(parsed)
    tree = dict((k, subs) for k, _ru, subs in cat.category_tree())
    assert [s[0] for s in tree["artefact"]] == ["thermal", "gravity"]
    assert len(tree["misc"]) == 1 and tree["misc"][0][0] == "" and tree["misc"][0][2][0].item_id == "c1"

    # 2. items_by_categories with category_selected_items
    assert {it.item_id for it in cat.items_by_categories(["artefact"])} == {"t1", "g1"}
    assert {it.item_id for it in cat.items_by_categories(["artefact"], {"artefact": ["t1"]})} == {"t1"}
    assert {it.item_id for it in cat.items_by_categories(["artefact"], {"artefact": []})} == set()
    assert {it.item_id for it in cat.items_by_categories(["misc"], {"artefact": ["t1"]})} == {"c1"}

    # 3. MonitorConfig save/load/snapshot round-trip & backwards compatibility
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "cfg.json"
        cred_path = Path(tmp) / "cred.json"
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["artefact"],
            category_selected_items={"artefact": ["t1"]},
        )
        snap = cfg.snapshot()
        assert snap.category_selected_items == {"artefact": ["t1"]}
        snap.category_selected_items["artefact"].append("g1")
        assert cfg.category_selected_items == {"artefact": ["t1"]}
        cfg.save(cfg_path, credentials_path=cred_path)
        loaded = MonitorConfig.load(cfg_path, credentials_path=cred_path)
        assert loaded.selected_categories == ["artefact"]
        assert loaded.category_selected_items == {"artefact": ["t1"]}

        # Config without category_selected_items loads cleanly
        legacy_path = Path(tmp) / "legacy.json"
        legacy_path.write_text(json.dumps({"selected_categories": ["artefact", "misc"]}), encoding="utf-8")
        legacy_cfg = MonitorConfig.load(legacy_path, credentials_path=cred_path)
        assert legacy_cfg.selected_categories == ["artefact", "misc"]
        assert legacy_cfg.category_selected_items == {}

        # 4. AuctionMonitor._build_scan_queue respects category_selected_items
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        mon = AuctionMonitor(cat, _MockApi(), cache, queue.Queue())  # type: ignore[arg-type]
        q_items, *_ = mon._build_scan_queue(loaded, cycle_num=1)
        assert [it.item_id for it, _ in q_items] == ["t1"]

        # 5. QtMonitorWindow tri-state tree & search filter
        app = QApplication.instance() or QApplication([])
        qt_cat = ItemCatalog([
            ItemInfo("t1", "Огонек", "Ogonek", "artefact", "Артефакты", "DEFAULT", "NONE", "", "thermal", "Термические"),
            ItemInfo("t2", "Пиявка", "Leech", "artefact", "Артефакты", "DEFAULT", "NONE", "", "thermal", "Термические"),
            ItemInfo("g1", "Ягодка", "Berry", "artefact", "Артефакты", "DEFAULT", "NONE", "", "gravity", "Гравитационные"),
            ItemInfo("c1", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
        ])
        qt_cfg = MonitorConfig(mode="demo", region="ru", selected_categories=["artefact"])
        win = QtMonitorWindow(
            qt_cfg,
            Path(tmp) / "qt_cfg.json",
            qt_cat,
            _MockApi(),  # type: ignore[arg-type]
            cache,
            credentials_path=cred_path,
        )
        assert win._cat_nodes["artefact"].checkState(0) == Qt.Checked
        assert win._cat_nodes["misc"].checkState(0) == Qt.Unchecked
        assert win._cat_sub_nodes[("artefact", "thermal")].checkState(0) == Qt.Checked

        # Uncheck single item -> subnode & catnode become PartiallyChecked and override is persisted
        win._cat_item_nodes["t2"].setCheckState(0, Qt.Unchecked)
        app.processEvents()
        assert win._cat_sub_nodes[("artefact", "thermal")].checkState(0) == Qt.PartiallyChecked
        assert win._cat_nodes["artefact"].checkState(0) == Qt.PartiallyChecked
        assert win.config.selected_categories == ["artefact"]
        assert set(win.config.category_selected_items["artefact"]) == {"t1", "g1"}

        # Check whole subcategory -> both t1 & t2 checked; catnode now Checked -> override removed
        win._cat_sub_nodes[("artefact", "thermal")].setCheckState(0, Qt.Checked)
        app.processEvents()
        assert win._cat_item_nodes["t2"].checkState(0) == Qt.Checked
        assert win._cat_nodes["artefact"].checkState(0) == Qt.Checked
        assert "artefact" not in win.config.category_selected_items

        # Uncheck g1, then test _refresh_category_labels preserves partial selection on catalog exclusion
        win._cat_item_nodes["g1"].setCheckState(0, Qt.Unchecked)
        app.processEvents()
        assert set(win.config.category_selected_items["artefact"]) == {"t1", "t2"}
        qt_cat.exclude_id("c1")
        win._refresh_category_labels()
        assert set(win.config.category_selected_items["artefact"]) == {"t1", "t2"}
        assert win._cat_item_nodes["t1"].checkState(0) == Qt.Checked
        assert win._cat_item_nodes["g1"].checkState(0) == Qt.Unchecked

        # Search filter hides non-matching items and restores on clear
        win._cat_search_inp.setText("Огонек")
        win._apply_cat_tree_filter()
        assert not win._cat_nodes["artefact"].isHidden()
        assert not win._cat_sub_nodes[("artefact", "thermal")].isHidden()
        assert not win._cat_item_nodes["t1"].isHidden()
        assert win._cat_item_nodes["t2"].isHidden()
        assert win._cat_sub_nodes[("artefact", "gravity")].isHidden()
        win._cat_search_inp.setText("")
        win._apply_cat_tree_filter()
        assert not win._cat_item_nodes["t2"].isHidden()
        assert not win._cat_sub_nodes[("artefact", "gravity")].isHidden()
        win.close()
    print("[subcategory tree & per-item selection] OK")


def test_qt_market_redesign_catalog_lots_history_and_analytics() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from analyzer import OrderBookEntry, analyze_item_market
    from qt_gui import QtMonitorWindow
    from qt_market import (
        LotFilterCriteria,
        filter_and_sort_lots,
        filter_and_sort_market_cards,
    )

    now = datetime(2026, 12, 7, 1, 0, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        # 1. DiskCache.get_market_card_summaries + cache invalidation
        prices_a = [
            {"amount": 1, "price": 10000, "time": (now - timedelta(days=5)).isoformat()},
            {"amount": 1, "price": 12000, "time": (now - timedelta(days=3)).isoformat()},
            {"amount": 1, "price": 11000, "time": (now - timedelta(hours=12)).isoformat()},
            {"amount": 1, "price": 14000, "time": (now - timedelta(hours=2)).isoformat()},
        ]
        prices_b = [
            {"amount": 1, "price": 50000, "time": (now - timedelta(days=45)).isoformat()},
            {"amount": 1, "price": 52000, "time": (now - timedelta(days=200)).isoformat()},
        ]
        cache.set_history("a1", prices_a, mode="demo", region="ru")
        cache.set_history("b1", prices_b, mode="demo", region="ru")
        sums = cache.get_market_card_summaries(mode="demo", region="ru", now_utc=now)
        assert sums["a1"].sales_24h == 2
        assert sums["a1"].sales_total == 4
        assert sums["a1"].median_unit == 11500.0
        assert len(sums["a1"].sparkline) >= 2
        assert all(0.0 <= v <= 1.0 for v in sums["a1"].sparkline)
        assert sums["b1"].sales_24h == 0
        assert sums["b1"].sales_total == 2

        # Live cache invalidation on set_history
        s_live0 = cache.get_market_card_summaries(mode="demo", region="ru")
        assert s_live0["a1"].sales_total == 4
        cache.set_history("a1", prices_a + [{"amount": 1, "price": 15000, "time": now.isoformat()}], mode="demo", region="ru")
        s_live1 = cache.get_market_card_summaries(mode="demo", region="ru")
        assert s_live1["a1"].sales_total == 5

        # 2. TIMEFRAME_HOURS 90d and 365d
        art = ItemInfo("b1", "Б1", "B1", "artefact", "Артефакты", "DEFAULT", "NONE")
        a90 = analyze_item_market([], prices_b, timeframe="90d", item=art, now_utc=now)
        a365 = analyze_item_market([], prices_b, timeframe="365d", item=art, now_utc=now)
        assert len(a90.filtered_sales) == 1
        assert len(a365.filtered_sales) == 2

        # 3. filter_and_sort_market_cards
        items = [
            ItemInfo("a1", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ItemInfo("b1", "Кисель", "Kisel", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
            ItemInfo("c1", "Контейнер", "Container", "containers", "Контейнеры", "RANK_VETERAN", "NONE"),
            ItemInfo("d1", "Бинт", "Bandage", "supply", "Медикаменты и еда", "DEFAULT", "NONE"),
            ItemInfo("e1", "Глушитель", "Silencer", "attachment", "Оружейные модули", "RANK_STALKER", "NONE"),
            ItemInfo("f1", "Брелок", "Charm", "other", "Прочее", "DEFAULT", "NONE"),
        ]
        res_pop = filter_and_sort_market_cards(items, category_tab_key="popular", card_summaries=sums, sort_key="sales_24h")
        assert res_pop[0].item_id == "a1"
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="artefact")] == ["b1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="containers_backpacks")] == ["c1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="consumables")] == ["d1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="attachments")] == ["e1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="resources")] == ["a1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, category_tab_key="other")] == ["f1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, query="кис")] == ["b1"]
        assert [it.item_id for it in filter_and_sort_market_cards(items, watchlist_ids={"c1"}, only_watchlist=True)] == ["c1"]
        res_pasc = filter_and_sort_market_cards(items, card_summaries=sums, sort_key="price_asc")
        assert res_pasc[0].item_id == "a1" and res_pasc[1].item_id == "b1"
        res_pdesc = filter_and_sort_market_cards(items, card_summaries=sums, sort_key="price_desc")
        assert res_pdesc[0].item_id == "b1" and res_pdesc[1].item_id == "a1"

        # 4. filter_and_sort_lots
        ob = [
            OrderBookEntry(1, "k1", 10, 10, 30000, 3000.0, 0, 0, (1, 0), "Необычн.", (now + timedelta(hours=5)).isoformat(), "5ч", None, False, False, 0.2, False),
            OrderBookEntry(2, "k2", 2, 12, 10000, 5000.0, 0, 0, (4, 10), "Искл., +10", (now + timedelta(hours=20)).isoformat(), "20ч", None, False, False, 0.5, False),
            OrderBookEntry(3, "k3", 1, 13, 0, 0.0, 2000, 2500, (2, 5), "Особый, +5", "", "—", None, False, False, 0.0, True),
        ]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(buyout_only=True), "unit_asc", now_utc=now)] == ["k1", "k2"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "unit_desc", now_utc=now)] == ["k2", "k1", "k3"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "total_desc", now_utc=now)] == ["k1", "k2", "k3"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "amount_desc", now_utc=now)] == ["k1", "k2", "k3"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "ending_soon", now_utc=now)] == ["k1", "k2", "k3"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "quality_desc", now_utc=now)] == ["k2", "k3", "k1"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(), "upgrade_desc", now_utc=now)] == ["k2", "k3", "k1"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(price_mode="total", price_min=15000), "unit_asc", now_utc=now)] == ["k1"]
        assert [e.lot_key for e in filter_and_sort_lots(ob, LotFilterCriteria(hours_min=1, hours_max=10), "unit_asc", now_utc=now)] == ["k1"]

        # 5. Offscreen Qt UI smoke across catalog grid, 4 sub-tabs, and drawer
        app = QApplication.instance() or QApplication([])
        qt_cat = ItemCatalog(items)
        qt_cfg = MonitorConfig(mode="demo", region="ru")
        win = QtMonitorWindow(
            qt_cfg,
            Path(tmp) / "qt_cfg.json",
            qt_cat,
            _MockApi(),  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
        )
        win.show()
        win.resize(1360, 860)
        win.switch_page("market")
        app.processEvents()
        mp = win.market_page
        assert mp._page_stack.currentIndex() == 0
        assert mp._cat_model.rowCount() == len(items)

        mp._set_category_tab("artefact")
        assert mp._cat_model.rowCount() == 1
        mp._set_category_tab("popular")
        assert mp._cat_model.rowCount() == len(items)

        win.open_item_in_market("a1")
        app.processEvents()
        assert mp._page_stack.currentIndex() == 1
        assert mp._selected_item_id == "a1"

        for sub_idx in (0, 1, 2, 3):
            mp._set_sub_tab(sub_idx)
            app.processEvents()
            assert mp._sub_stack.currentIndex() == sub_idx
            assert not win.grab().isNull()

        # Drawer open & apply on Лоты
        mp._set_sub_tab(1)
        mp._open_lots_drawer()
        assert mp._lots_drawer.isVisible()
        mp._lots_drawer._buyout_only_chk.setChecked(True)
        mp._lots_drawer._on_apply()
        assert not mp._lots_drawer.isVisible()
        assert mp._lot_filter_criteria.buyout_only

        # History period buttons & item-level quality selector visibility/filtering
        assert mp._item_qlt_card.isHidden()  # a1 is misc (non-artefact)
        for pk in ("24h", "7d", "30d", "90d", "365d"):
            mp._set_history_period(pk)
            assert mp._history_period == pk

        # Artefact item-level quality selector filters История, Лоты, and syncs with Аналитика
        now_live = datetime.now(timezone.utc)
        cache.set_history(
            "b1",
            [
                {"amount": 1, "price": 100000, "time": (now_live - timedelta(hours=2)).isoformat(), "additional": {"qlt": 1, "ptn": 0}},
                {"amount": 1, "price": 500000, "time": (now_live - timedelta(hours=1)).isoformat(), "additional": {"qlt": 4, "ptn": 0}},
                {"amount": 1, "price": 200000, "time": (now_live - timedelta(days=35)).isoformat(), "additional": {"qlt": 2, "ptn": 0}},
            ],
            mode="demo",
            region="ru",
        )
        win.monitor.set_cached_lots(
            "demo",
            "ru",
            "b1",
            2,
            [
                {"amount": 1, "buyoutPrice": 110000, "endTime": (now_live + timedelta(hours=5)).isoformat(), "additional": {"qlt": 1, "ptn": 0}},
                {"amount": 1, "buyoutPrice": 520000, "endTime": (now_live + timedelta(hours=6)).isoformat(), "additional": {"qlt": 4, "ptn": 0}},
            ],
        )
        win.open_item_in_market("b1")
        mp._set_sub_tab(2)
        mp._set_history_period("7d")
        app.processEvents()
        assert not mp._item_qlt_card.isHidden()
        assert mp._sales_table.rowCount() == 2
        assert mp._lots_table.rowCount() == 2
        mp._item_qlt_cb.setCurrentIndex(mp._item_qlt_cb.findData("4"))
        app.processEvents()
        assert mp._qlt_cb.currentData() == "4"
        assert mp._sales_table.rowCount() == 1
        assert "Исключительный" in mp._sales_table.item(0, 1).text()
        assert mp._lots_table.rowCount() == 1
        mp._item_qlt_cb.setCurrentIndex(mp._item_qlt_cb.findData("1"))
        app.processEvents()
        assert mp._sales_table.rowCount() == 1
        assert "Необычный" in mp._sales_table.item(0, 1).text()
        assert mp._lots_table.rowCount() == 1
        mp._item_qlt_cb.setCurrentIndex(0)
        app.processEvents()
        assert mp._sales_table.rowCount() == 2
        assert mp._lots_table.rowCount() == 2

        # Narrow resize & back to catalog
        win.resize(960, 760)
        app.processEvents()
        assert not win.grab().isNull()
        mp._back_to_catalog()
        assert mp._page_stack.currentIndex() == 0
        win.close()
    print("[qt market redesign catalog, lots, history, analytics] OK")


def test_season_pass_builtin_items_and_aliases() -> None:
    from loot_catalog import LootCatalog

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        listing_p = tmp_path / "listing.json"
        raw_listing = [
            {
                "data": "/items/misc/40vn.json",
                "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
                "color": "DEFAULT",
                "status": {"state": "NON_DROP"},
            }
        ]
        listing_p.write_text(json.dumps(raw_listing, ensure_ascii=False), encoding="utf-8")

        cat = ItemCatalog.load(listing_p)
        expected_ids = ("g49mp", "zz02n", "5l6n0", "4q5nn")
        for iid in expected_ids:
            it = cat.by_id.get(iid)
            assert it is not None
            assert it.category == "other"
            assert it.subcategory == "season_pass"
            assert it.subcategory_ru == "Сезонный пропуск"
            assert it.color == "RANK_LEGEND"
            assert it.icon_path

        # Category tree places all 4 under Прочее -> Сезонный пропуск
        tree_by_cat = {ck: subs for ck, _cru, subs in cat.category_tree()}
        other_subs = {sk: (sru, items) for sk, sru, items in tree_by_cat["other"]}
        assert "season_pass" in other_subs
        assert other_subs["season_pass"][0] == "Сезонный пропуск"
        assert {it.item_id for it in other_subs["season_pass"][1]} == set(expected_ids)

        # Search by aliases in ItemCatalog.search and Market Explorer filter
        assert {it.item_id for it in cat.search("боевой пропуск")} >= {"g49mp", "zz02n", "5l6n0"}
        assert {it.item_id for it in cat.search("бп")} >= set(expected_ids)
        assert any(it.item_id == "4q5nn" for it in cat.search("уровни сезонного пропуска"))

        from qt_market import filter_and_sort_market_cards

        mkt_bp = filter_and_sort_market_cards(cat.items, query="боевой пропуск")
        assert {it.item_id for it in mkt_bp} >= {"g49mp", "zz02n", "5l6n0"}
        mkt_bp_short = filter_and_sort_market_cards(cat.items, query="бп")
        assert {it.item_id for it in mkt_bp_short} >= set(expected_ids)
        mkt_lvl = filter_and_sort_market_cards(cat.items, query="уровни сезонного пропуска")
        assert [it.item_id for it in mkt_lvl] == ["4q5nn"]

        # Deduplication if upstream listing.json includes one of the IDs
        raw_dup = raw_listing + [
            {
                "data": "/items/other/4q5nn.json",
                "name": {"lines": {"ru": "Передаваемый уровень Сезона", "en": "Transferable Season Level"}},
                "color": "RANK_LEGEND",
                "status": {"state": "NON_DROP"},
            }
        ]
        dup_p = tmp_path / "listing_dup.json"
        dup_p.write_text(json.dumps(raw_dup, ensure_ascii=False), encoding="utf-8")
        cat_dup = ItemCatalog.load(dup_p)
        assert sum(1 for it in cat_dup.items if it.item_id == "4q5nn") == 1

        # LootCatalog exposes all 4 as auctionable
        loot_cat = LootCatalog.load(listing_p)
        for iid in expected_ids:
            assert iid in loot_cat.by_id
            assert loot_cat.by_id[iid].is_auctionable is True

    print("[season pass builtin items and aliases] OK")


def test_audit_regressions_backend_and_qt_market() -> None:
    from PySide6.QtWidgets import QApplication
    from api_client import ApiError
    from icon_loader import ItemIconLoader
    from qt_market import QtMarketExplorerPage

    # 1. api_client retries malformed 200 JSON and wraps OAuth failures in ApiError
    class _BadJsonResp:
        status_code = 200
        headers: dict = {}
        text = "<html>502</html>"

        def json(self):
            raise ValueError("Expecting value")

    class _GoodResp:
        status_code = 200
        headers: dict = {}

        def json(self):
            return {"total": 0, "lots": []}

    class _BadJsonSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, *_a, **_kw):
            self.calls += 1
            return _BadJsonResp() if self.calls == 1 else _GoodResp()

    client = StalzoneApiClient(mode="demo")
    client.session = _BadJsonSession()  # type: ignore[assignment]
    assert client.get_lots("ru", "40vn") == {"total": 0, "lots": []}
    assert client.session.calls == 2  # type: ignore[attr-defined]

    class _AlwaysBadJsonSession:
        def get(self, *_a, **_kw):
            return _BadJsonResp()

    client2 = StalzoneApiClient(mode="demo")
    client2.session = _AlwaysBadJsonSession()  # type: ignore[assignment]
    try:
        client2.get_lots("ru", "40vn")
        raise AssertionError("Expected ApiError on persistent invalid JSON")
    except ApiError:
        pass

    # 2. DiskCache.save() prunes history entries older than history_prune_age_sec
    with tempfile.TemporaryDirectory() as tmp:
        hp = Path(tmp) / "h.json"
        dp = Path(tmp) / "d.json"
        cache = DiskCache(hp, dp, history_prune_age_sec=100)
        now_ts = time.time()
        cache.set_history("old1", [{"amount": 1, "price": 100, "time": "2026-01-01T00:00:00Z"}], mode="demo", region="ru", now=now_ts - 500)
        cache.set_history("new1", [{"amount": 1, "price": 200, "time": "2026-12-07T00:00:00Z"}], mode="demo", region="ru", now=now_ts)
        cache.save()
        reloaded = DiskCache(hp, dp, history_prune_age_sec=100)
        assert reloaded.get_history_any_age("old1", mode="demo", region="ru") == []
        assert len(reloaded.get_history_any_age("new1", mode="demo", region="ru")) == 1

        # 3. QtMarketExplorerPage._back_to_catalog stops _auto_timer
        _app = QApplication.instance() or QApplication([])
        cat = ItemCatalog([ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP")])
        api = _MockApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg = MonitorConfig(mode="demo", region="ru")
        loader = ItemIconLoader(cat, Path(tmp) / "icons")
        page = QtMarketExplorerPage(
            config=cfg,
            catalog=cat,
            api=api,  # type: ignore[arg-type]
            cache=cache,
            monitor=mon,
            icon_loader=loader,
            on_status=lambda _s: None,
            on_ensure_credentials=lambda: True,
            on_toggle_watchlist=lambda _id: True,
            on_sync_config=lambda: None,
        )
        try:
            page.set_active(True)
            page._auto_chk.setChecked(True)
            page.open_item("40vn")
            assert page._auto_timer.isActive()
            page._back_to_catalog()
            assert not page._auto_timer.isActive()
        finally:
            page.shutdown()
            loader.shutdown()

    print("[audit regressions backend & qt_market] OK")


def test_api_client_session_pool_and_inflight_dedup() -> None:
    from concurrent.futures import ThreadPoolExecutor

    # 1. LIFO session pool reuses warm sessions across short-lived threads without unbounded growth
    client_pool = StalzoneApiClient(mode="demo", speed="auto_max")
    try:
        checked_ids: list[int] = []
        for _ in range(10):
            s, pooled = client_pool._checkout_session()
            assert pooled is True
            checked_ids.append(id(s))
            client_pool._checkin_session(s, pooled)
        assert len(set(checked_ids)) == 1, f"LIFO pool should reuse the warmest session, saw {len(set(checked_ids))}"
        assert len(client_pool._all_sessions) == 1
    finally:
        client_pool.close()

    # 2. In-flight single-flight deduplication coalesces simultaneous identical GET calls
    class _SlowMockResp:
        status_code = 200
        headers: dict = {}
        content = b'{"total": 2, "lots": [{"amount": 1, "buyoutPrice": 12000}]}'

        def json(self) -> dict:
            return {"total": 2, "lots": [{"amount": 1, "buyoutPrice": 12000}]}

    class _SlowSession:
        def __init__(self) -> None:
            self.calls = 0
            self.lock = threading.Lock()

        def get(self, _url: str, headers=None, params=None, timeout=None):
            with self.lock:
                self.calls += 1
            time.sleep(0.08)
            return _SlowMockResp()

    client = StalzoneApiClient(mode="demo", speed="auto_max")
    slow_sess = _SlowSession()
    client.session = slow_sess  # type: ignore[assignment]
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(client.get_lots, "ru", "40vn", 200) for _ in range(4)]
        results = [f.result() for f in futs]
    assert all(r["total"] == 2 for r in results)
    assert slow_sess.calls == 1, f"Expected 1 coalesced HTTP call, got {slow_sess.calls}"
    assert client.coalesced_requests == 3

    # Sequential call after completion is NOT served from inflight cache
    res_seq = client.get_lots("ru", "40vn", limit=200)
    assert res_seq["total"] == 2
    assert slow_sess.calls == 2

    # 3. Rate limiter: short Retry-After respected and window-reset boosts recovery
    lim = AdaptiveRateLimiter(initial_rps=6.0, max_rps=6.6, min_rps=1.0, burst=12)
    t0 = time.perf_counter()
    lim.on_rate_limit(retry_after=0.05)
    lim.acquire()
    dt_ra = time.perf_counter() - t0
    assert dt_ra < 0.35, f"Short Retry-After should not force 1s stall, took {dt_ra:.3f}s"

    now_srv = 1700000000.0
    lim.on_headers(remaining=15, reset_ms=int((now_srv + 20.0) * 1000), limit=400, server_time=now_srv)
    rps_before = lim.target_rps
    lim.on_headers(remaining=398, reset_ms=int((now_srv + 60.0) * 1000), limit=400, server_time=now_srv)
    assert lim.target_rps > rps_before, "Window reset should accelerate target_rps recovery"
    print("[api_client session pool & inflight dedup] OK")


def test_deal_quality_expired_crash_wash_trade_rolls_and_reason() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    recent_iso = (now - timedelta(hours=3)).isoformat()
    old_iso = (now - timedelta(days=25)).isoformat()
    future_end = (now + timedelta(hours=4)).isoformat()
    past_end = (now - timedelta(minutes=5)).isoformat()

    item = ItemInfo("q1", "Ресурс", "Res", "misc", "Ресурсы и крафт", "DEFAULT", "NONE")

    # 1. Expired lots are excluded from deals AND from active ceiling
    hist = [{"amount": 1, "price": 100000, "time": recent_iso}] * 10
    lots_with_expired = [
        {"amount": 1, "buyoutPrice": 50000, "startTime": "s1", "endTime": past_end},  # expired!
        {"amount": 1, "buyoutPrice": 50000, "startTime": "s2", "endTime": past_end},  # expired!
        {"amount": 1, "buyoutPrice": 50000, "startTime": "s3", "endTime": past_end},  # expired!
        {"amount": 1, "buyoutPrice": 75000, "startTime": "s4", "endTime": future_end},  # active snipe
        {"amount": 1, "buyoutPrice": 100000, "startTime": "s5", "endTime": future_end},
        {"amount": 1, "buyoutPrice": 102000, "startTime": "s6", "endTime": future_end},
    ]
    deals_exp = evaluate_lots(item, lots_with_expired, hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(deals_exp) == 1
    d0 = deals_exp[0]
    assert d0.buyout_price == 75000
    assert d0.order_book_count == 3  # expired lots must NOT inflate order book count
    assert d0.second_ask_unit == 100000.0
    assert d0.spread_to_second_pct is not None and round(d0.spread_to_second_pct, 1) == 33.3
    assert "Снайп" in d0.deal_reason

    # 2. Large-sample wash-trade pump (12 entries, 7 by one buyer at 5x price) is rejected
    big_wash = (
        [{"amount": 1, "price": 500000, "time": recent_iso, "additional": {"buyer": "PumpBot"}}] * 7
        + [{"amount": 1, "price": 100000, "time": recent_iso, "additional": {"buyer": f"Real{i}"}} for i in range(5)]
    )
    st_wash = compute_market_stats(big_wash, now_utc=now)
    assert st_wash[(0, 0)]["p50"] == 100000.0, f"Wash trade pump leaked into median: {st_wash}"
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 120000, "endTime": future_end}], big_wash, now_utc=now) == []

    # 3. Recent price crash guard: 10 old @100k + 2 tightly clustered 72h @55k -> cap fair value at ~55k
    crash_hist = (
        [{"amount": 1, "price": 100000, "time": old_iso}] * 10
        + [{"amount": 1, "price": 54000, "time": recent_iso}, {"amount": 1, "price": 56000, "time": recent_iso}]
    )
    # 60k lot would look +58% profitable vs stale 100k, but crash cap blocks this trap!
    assert evaluate_lots(item, [{"amount": 1, "buyoutPrice": 60000, "endTime": future_end}], crash_hist, commission_pct=5.0, min_profit_pct=8.0, now_utc=now) == []
    # Genuine snipe at 40k below crashed 56k still caught and flagged
    crash_snipe = evaluate_lots(item, [{"amount": 1, "buyoutPrice": 40000, "endTime": future_end}], crash_hist, commission_pct=5.0, min_profit_pct=8.0, now_utc=now)
    assert len(crash_snipe) == 1
    assert crash_snipe[0].market_unit <= 56000.0
    assert crash_snipe[0].volatile is True
    assert "падение цены" in crash_snipe[0].deal_reason

    # 4. Tiered artefact low-roll conservatism: roll <10% -> p25, 10..24% -> p35
    art = ItemInfo("a_roll", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")
    art_hist = [{"amount": 1, "price": p, "time": recent_iso, "additional": {"qlt": 2}} for p in (100000, 110000, 120000, 130000, 140000)]
    d_bottom = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 80000, "endTime": future_end, "additional": {"qlt": 2, "stats_random": -1.6}}], art_hist, min_profit_pct=5.0, now_utc=now)
    d_low = evaluate_lots(art, [{"amount": 1, "buyoutPrice": 80000, "endTime": future_end, "additional": {"qlt": 2, "stats_random": -1.0}}], art_hist, min_profit_pct=5.0, now_utc=now)
    assert len(d_bottom) == 1 and len(d_low) == 1
    assert d_bottom[0].market_unit < d_low[0].market_unit  # p25 (110k) < p35 (114k)

    # 5. Mega-stack on slow item lowers reliability & flags reason
    slow_hist = [{"amount": 1, "price": 10000, "time": recent_iso}] * 4
    d_single = evaluate_lots(item, [{"amount": 1, "buyoutPrice": 7000, "endTime": future_end}], slow_hist, min_profit_pct=5.0, now_utc=now)[0]
    d_mega = evaluate_lots(item, [{"amount": 100, "buyoutPrice": 700000, "endTime": future_end}], slow_hist, min_profit_pct=5.0, now_utc=now)[0]
    assert d_mega.reliability_score < d_single.reliability_score
    assert "крупный стак" in d_mega.deal_reason
    print("[deal quality guards & reason] OK")


def test_monitor_smart_skip_stagnation_and_metrics_benchmark() -> None:
    now_dt = datetime.now(timezone.utc)
    recent_iso = (now_dt - timedelta(hours=2)).isoformat()
    old_iso = (now_dt - timedelta(days=2)).isoformat()
    end_iso = (now_dt + timedelta(hours=4)).isoformat()

    # Deterministic CPU speed check: cached eval bundle & indexed catalog
    hist_200 = [
        {"amount": 1, "price": 100000 + (i % 7) * 1500, "time": (now_dt - timedelta(hours=i * 0.5)).isoformat(), "additional": {"qlt": i % 4}}
        for i in range(200)
    ]
    lots_40 = [
        {"amount": 1, "buyoutPrice": 95000 + i * 500, "startTime": "s", "endTime": end_iso, "additional": {"qlt": i % 4, "stats_random": 0.2}}
        for i in range(40)
    ]
    art_bench = ItemInfo("b_art", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE")
    with tempfile.TemporaryDirectory() as tmp:
        c_bench = DiskCache(Path(tmp) / "hb.json", Path(tmp) / "db.json")
        c_bench.set_history("b_art", hist_200, mode="prod", region="ru")
        t0 = time.perf_counter()
        for _ in range(150):
            evaluate_lots(art_bench, lots_40, hist_200, now_utc=now_dt)
        dt_uncached = time.perf_counter() - t0
        t0 = time.perf_counter()
        for _ in range(150):
            hp, bundle = c_bench.get_eval_history_bundle("b_art", mode="prod", region="ru")
            evaluate_lots(art_bench, lots_40, hp, now_utc=now_dt, _precomputed_hist=bundle)
        dt_cached = time.perf_counter() - t0
        assert dt_cached < dt_uncached * 0.65, f"Cached bundle should be much faster: {dt_cached:.4f}s vs {dt_uncached:.4f}s"

        cat_3k = ItemCatalog(
            [
                ItemInfo(f"id{i}", f"Предмет {i}", f"Item {i}", ["artefact", "weapon", "misc"][i % 3], "Cat", "DEFAULT", "NONE")
                for i in range(1500)
            ]
        )
        t0 = time.perf_counter()
        for _ in range(100):
            assert len(cat_3k.items_by_categories(["artefact"])) == 500
            assert len(cat_3k.search("предмет 12")) > 0
        dt_cat = time.perf_counter() - t0
        assert dt_cat < 0.8, f"Indexed catalog lookup too slow: {dt_cat:.4f}s"

        # End-to-end AuctionMonitor smart skip, 72h stale fastpath, priority ordering, stagnation demotion & metrics
        items = [
            ItemInfo("wpn_low", "СтволНовичок", "LowWpn", "weapon", "Оружие", "RANK_NEWBIE", "NONE"),
            ItemInfo("wpn_hi", "СтволМастер", "HiWpn", "weapon", "Оружие", "RANK_MASTER", "NONE"),
            ItemInfo("cheap_cached", "Мелочь", "Cheap", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ItemInfo("stag_hot", "Застой", "Stag", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ItemInfo("snipe_hot", "СнайпАрт", "Snipe", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
        ]
        cat = ItemCatalog(items)
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json", history_ttl_sec=60)
        ts_36h = time.time() - 36 * 3600
        for it in items:
            cache.mark_tradable(it.item_id, region="ru")
        cache.set_history("wpn_low", [{"amount": 1, "price": 100000, "time": recent_iso}] * 5, mode="prod", region="ru", now=ts_36h)
        cache.set_history("wpn_hi", [{"amount": 1, "price": 150000, "time": recent_iso}] * 5, mode="prod", region="ru", now=ts_36h)
        cache.set_history("cheap_cached", [{"amount": 1, "price": 500, "time": old_iso}] * 5, mode="prod", region="ru", now=ts_36h)
        cache.set_history("stag_hot", [{"amount": 1, "price": 100000, "time": old_iso}] * 5, mode="prod", region="ru", now=ts_36h)
        cache.set_history(
            "snipe_hot",
            [{"amount": 1, "price": 200000, "time": recent_iso, "additional": {"qlt": 4}}] * 12,
            mode="prod",
            region="ru",
            now=ts_36h,
        )

        class _SmartBenchApi:
            def __init__(self) -> None:
                self.limiter = _MockLimiter()
                self.lots_calls: list[str] = []
                self.hist_calls: list[str] = []

            def configure(self, **_kw) -> None:
                pass

            def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                self.lots_calls.append(item_id)
                if item_id == "stag_hot":
                    return {"total": 16, "lots": [{"amount": 1, "buyoutPrice": 100000, "startTime": f"s{i}", "endTime": end_iso} for i in range(16)]}
                if item_id == "snipe_hot":
                    return {"total": 4, "lots": [
                        {"amount": 1, "buyoutPrice": 120000, "startTime": "s0", "endTime": end_iso, "additional": {"qlt": 4}},
                        {"amount": 1, "buyoutPrice": 200000, "startTime": "s1", "endTime": end_iso, "additional": {"qlt": 4}},
                        {"amount": 1, "buyoutPrice": 205000, "startTime": "s2", "endTime": end_iso, "additional": {"qlt": 4}},
                        {"amount": 1, "buyoutPrice": 210000, "startTime": "s3", "endTime": end_iso, "additional": {"qlt": 4}},
                    ]}
                return {"total": 5, "lots": [{"amount": 1, "buyoutPrice": 150000, "startTime": "s", "endTime": end_iso}] * 5}

            def get_history(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                self.hist_calls.append(item_id)
                if item_id == "snipe_hot":
                    return {"total": 12, "prices": [{"amount": 1, "price": 200000, "time": recent_iso, "additional": {"qlt": 4}}] * 12}
                return {"total": 5, "prices": [{"amount": 1, "price": 150000, "time": recent_iso}] * 5}

        api = _SmartBenchApi()
        ev_q: queue.Queue = queue.Queue()
        mon = AuctionMonitor(cat, api, cache, ev_q)  # type: ignore[arg-type]
        cfg = MonitorConfig(
            mode="prod",
            region="ru",
            selected_categories=["artefact", "weapon", "misc"],
            allowed_qualities=[3, 4, 5],
            min_profit_pct=8.0,
            min_profit_total=20000.0,
            cycle_delay_sec=1,
        )

        # Verify Cycle-1 queue skips filtered-out gear AND cached cheap item, and puts liquid high-value snipe_hot FIRST
        q1, sd, sc, sch = mon._build_scan_queue(cfg, cycle_num=1)
        q1_ids = [it.item_id for it, _ in q1]
        assert "wpn_low" not in q1_ids, "Excluded-rarity gear should be fast-skipped"
        assert "cheap_cached" not in q1_ids, "Cached cheap item should be fast-skipped on Cycle 1"
        assert sch == 1
        assert mon._last_queue_filtered == 1
        assert q1_ids[0] == "snipe_hot", f"Most liquid/high-value item should be scanned first, got {q1_ids}"

        # Run 3 cycles of stagnation on stag_hot -> demotes from tier 0 to tier 1 after 2 unchanged scans
        for _ in range(3):
            mon._scan_one_item(cat.by_id["stag_hot"], is_watchlist=False, config=cfg)
        assert mon._item_tier["stag_hot"] == 1, f"Stagnant unchanging item should demote to tier 1, got {mon._item_tier}"
        assert api.hist_calls.count("stag_hot") == 0, "36h stale history fastpath should skip /history when no deals"

        # Run 1 full live cycle to verify progress[10] & monitor.scan_metrics
        mon.start(cfg)
        progress_metrics = None
        cycles_done = 0
        deadline = time.time() + 4.0
        while time.time() < deadline and cycles_done < 1:
            try:
                ev = ev_q.get(timeout=0.5)
                if ev[0] == "progress" and len(ev) > 10 and isinstance(ev[10], dict):
                    progress_metrics = ev[10]
                elif ev[0] == "status" and "завершён" in ev[1]:
                    cycles_done += 1
            except queue.Empty:
                pass
        mon.stop()
        time.sleep(0.15)

        assert cycles_done >= 1
        assert progress_metrics is not None
        assert progress_metrics["skipped_filtered"] == 1
        assert progress_metrics["skipped_cheap"] == 1
        assert progress_metrics["skipped_total"] >= 2
        assert progress_metrics["items_per_sec"] > 0.0
        assert "wpn_low" not in api.lots_calls
        assert "cheap_cached" not in api.lots_calls
        assert api.hist_calls.count("snipe_hot") == 1  # confirmed candidate deal against fresh history
        assert api.hist_calls.count("wpn_hi") == 0  # skipped via 72h stale fastpath
    print("[monitor smart skip, stagnation & benchmark] OK")


def test_scan_speed_optimizations_and_virtualized_feed_perf() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from qt_gui import QtMonitorWindow

    # 1. AdaptiveRateLimiter proactively paces on a 200/min endpoint before hitting remaining <= 10
    lim = AdaptiveRateLimiter(initial_rps=6.55, max_rps=6.66, min_rps=1.0, burst=20)
    now_srv = 1700000000.0
    lim.on_headers(remaining=180, reset_ms=int((now_srv + 55.0) * 1000), limit=200, server_time=now_srv)
    assert lim.cooldown_remaining == 0.0
    assert lim._header_cap_rps is not None and 2.5 < lim._header_cap_rps < 3.5

    # 1b. AdaptiveRateLimiter auto-detects 2-unit/request cost (e.g. eapi.stalzone.net 400 units = 200 req/min)
    lim_cost = AdaptiveRateLimiter(initial_rps=6.55, max_rps=6.66, min_rps=1.0, burst=20)
    rst_ms = int((now_srv + 60.0) * 1000)
    for rem_v in (398, 394, 396, 392):  # slightly out-of-order concurrent arrivals
        lim_cost.on_headers(remaining=rem_v, reset_ms=rst_ms, limit=400, server_time=now_srv)
    assert lim_cost._units_per_req == 2.0, f"Expected 2.0 units/req, got {lim_cost._units_per_req}"
    assert lim_cost._header_cap_rps is not None and 2.8 < lim_cost._header_cap_rps < 3.4
    assert lim_cost.cooldown_remaining == 0.0

    # Verify high-latency concurrency presets and session pool sizing
    from api_client import SPEED_PRESETS
    assert SPEED_PRESETS["auto_max"]["workers"] >= 24
    assert StalzoneApiClient._SESSION_POOL_MAX >= 48

    # 2. Stale-history fastpath skips /history confirmation fetch when candidate deals are excluded by upgrade filter
    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog(
            [
                ItemInfo("art_upg", "АртефактТест", "ArtTest", "artefact", "Артефакты", "DEFAULT", "NONE"),
            ]
        )
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json", history_ttl_sec=60)
        now_iso = datetime.now(timezone.utc).isoformat()
        stale_ts = time.time() - 3600.0  # older than 60s TTL, within 7d stale fastpath
        cache.set_history(
            "art_upg",
            [
                {"amount": 1, "price": 1000000, "time": now_iso, "additional": {"qlt": 3, "ptn": 5}},
                {"amount": 1, "price": 1000000, "time": now_iso, "additional": {"qlt": 3, "ptn": 5}},
                {"amount": 1, "price": 1000000, "time": now_iso, "additional": {"qlt": 3, "ptn": 5}},
                {"amount": 1, "price": 1000000, "time": now_iso, "additional": {"qlt": 3, "ptn": 5}},
            ],
            mode="demo",
            region="ru",
            now=stale_ts,
        )

        class _FilterFastpathApi(_MockApi):
            def __init__(self) -> None:
                super().__init__()
                self.hist_calls = 0

            def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                # Only a +5 deal (which is excluded when allowed_upgrades=[0, 15])
                return {
                    "total": 1,
                    "lots": [
                        {
                            "amount": 1,
                            "buyoutPrice": 600000,
                            "startTime": now_iso,
                            "endTime": (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
                            "additional": {"qlt": 3, "ptn": 5},
                        }
                    ],
                }

            def get_history(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                self.hist_calls += 1
                return {"prices": [], "total": 0}

        api = _FilterFastpathApi()
        mon = AuctionMonitor(cat, api, cache, queue.Queue())  # type: ignore[arg-type]
        cfg_filtered = MonitorConfig(
            mode="demo",
            region="ru",
            selected_categories=["artefact"],
            allowed_upgrades=[0, 15],
            min_profit_pct=8.0,
        )
        mon._scan_one_item(cat.by_id["art_upg"], False, cfg_filtered)
        assert api.hist_calls == 0, f"Filtered-out +5 deal should not trigger /history confirmation, got {api.hist_calls}"

        # 3. Per-item DiskCache priority hints cache only recomputes changed items
        for i in range(40):
            cache.set_history(
                f"it_{i}",
                [{"amount": 1, "price": 100000 + i, "time": now_iso}] * 10,
                mode="demo",
                region="ru",
            )
        h1 = cache.get_item_priority_hints(mode="demo", region="ru")
        assert len(h1) >= 40
        cache.set_history(
            "it_0",
            [{"amount": 1, "price": 999999, "time": now_iso}] * 10,
            mode="demo",
            region="ru",
        )
        h2 = cache.get_item_priority_hints(mode="demo", region="ru")
        assert h2["it_0"][1] == 999999.0 and h2["it_1"][1] == h1["it_1"][1]

        # 4. Virtualized feed renders and updates 500 deals smoothly without UI freeze
        app = QApplication.instance() or QApplication([])
        win = QtMonitorWindow(
            MonitorConfig(mode="demo", region="ru", min_profit_total=0, min_reliability=0),
            Path(tmp) / "cfg.json",
            cat,
            api,  # type: ignore[arg-type]
            cache,
            credentials_path=Path(tmp) / "cred.json",
            check_updates_on_start=False,
        )
        win.show()
        app.processEvents()
        big_deals = [
            DealResult(
                f"art_upg|1|{500000 + i}||",
                "art_upg",
                "АртефактТест",
                "АртефактТест [Редк.]",
                "Артефакты",
                1,
                500000 + i,
                500000.0 + i,
                900000.0,
                "рынок",
                355000.0 - i,
                355000.0 - i,
                70.0,
                "12ч 00м",
                False,
                category="artefact",
                tier=(3, 0),
                sales_72h=15,
                order_book_count=6,
                reliability_score=82,
                reliability_label="Смело",
                discount_pct=44.0,
            )
            for i in range(500)
        ]
        t0 = time.perf_counter()
        win.populate_deals(big_deals, throttle=False)
        app.processEvents()
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert len(win._visible_deals) == 500
        assert dt_ms < 500.0, f"500-deal virtualized render took too long: {dt_ms:.1f}ms"
        win.close()
    print("[scan speed optimizations & virtualized feed perf] OK")


def test_phase3_core_regressions() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    recent_iso = (now - timedelta(hours=1)).isoformat()
    end_iso = (now + timedelta(hours=2)).isoformat()

    # 1. Malformed numeric API fields (None / bad strings) must not crash analyzer
    item = ItemInfo("m1", "Ресурс", "Res", "misc", "Ресурсы и крафт", "DEFAULT", "NONE")
    dirty_hist = [
        {"amount": "bad", "price": None, "time": recent_iso},
        {"amount": None, "price": "not_num", "time": recent_iso},
        *[{"amount": 1, "price": 100000, "time": recent_iso} for _ in range(5)],
    ]
    dirty_lots = [
        {"amount": "oops", "buyoutPrice": None, "endTime": end_iso},
        {"amount": 1, "buyoutPrice": 70000, "endTime": end_iso},
    ]
    deals = evaluate_lots(item, dirty_lots, dirty_hist, commission_pct=5.0, min_profit_pct=5.0, now_utc=now)
    assert len(deals) == 1 and deals[0].buyout_price == 70000

    # 2. HTTP 404 tracking in api_client does not mark item dead in monitor
    client = StalzoneApiClient(mode="demo", speed="careful")
    client.session = _FakeSession([_FakeResp(404), _FakeResp(404)])  # type: ignore[assignment]
    res404 = client.get_lots("ru", "miss_404")
    assert res404 == {}
    assert client.was_recent_404("ru", "miss_404") is True

    with tempfile.TemporaryDirectory() as tmp:
        cat = ItemCatalog([ItemInfo("miss_404", "404", "404", "misc", "Ресурсы и крафт", "DEFAULT", "NONE")])
        cache = DiskCache(Path(tmp) / "h.json", Path(tmp) / "d.json")
        mon = AuctionMonitor(cat, client, cache, queue.Queue())
        cfg = MonitorConfig(mode="demo", region="ru", selected_categories=["misc"])
        assert mon._scan_one_item(cat.by_id["miss_404"], is_watchlist=False, config=cfg) == []
        assert cache.is_dead("miss_404", mode="demo", region="ru") is False

        # 3. MonitorConfig.load() clamping for out-of-range / invalid values
        cfg_p = Path(tmp) / "cfg.json"
        cred_p = Path(tmp) / "cred.json"
        cfg_p.write_text(
            json.dumps(
                {
                    "commission_pct": 999,
                    "min_profit_pct": -50,
                    "min_profit_total": -100,
                    "cycle_delay_sec": 0,
                    "watchlist": {"a1": "bad", "a2": 5000, "": 100},
                }
            ),
            encoding="utf-8",
        )
        loaded = MonitorConfig.load(cfg_p, credentials_path=cred_p)
        assert 0.0 <= loaded.commission_pct <= 50.0
        assert loaded.min_profit_pct >= 0.0
        assert loaded.min_profit_total >= 0.0
        assert loaded.cycle_delay_sec >= 1
        assert "" not in loaded.watchlist

        # 4. eval_cache swap sensitivity past index 8
        live_now = datetime.now(timezone.utc)
        live_recent_iso = (live_now - timedelta(hours=1)).isoformat()
        live_end_iso = (live_now + timedelta(hours=2)).isoformat()
        cache.set_history("m1", [{"amount": 1, "price": 100000, "time": live_recent_iso}] * 5, mode="demo", region="ru")
        mon2 = AuctionMonitor(ItemCatalog([item]), _MockApi(), cache, queue.Queue())  # type: ignore[arg-type]
        lots_a = [
            {"amount": 1, "buyoutPrice": 100000 + i * 100, "startTime": f"s{i}", "endTime": live_end_iso}
            for i in range(10)
        ]
        lots_b = list(lots_a)
        lots_b[8] = {"amount": 1, "buyoutPrice": 50000, "startTime": "s8", "endTime": live_end_iso}
        lots_b[9] = {"amount": 1, "buyoutPrice": 151700, "startTime": "s9", "endTime": live_end_iso}
        assert sum(lt["buyoutPrice"] for lt in lots_a) == sum(lt["buyoutPrice"] for lt in lots_b)

        class _SwapApi(_MockApi):
            def __init__(self) -> None:
                super().__init__()
                self.lots = lots_a

            def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
                return {"total": len(self.lots), "lots": self.lots}

        swap_api = _SwapApi()
        mon2.api = swap_api  # type: ignore[assignment]
        cfg2 = MonitorConfig(mode="demo", region="ru", selected_categories=["misc"], min_profit_pct=8.0)
        assert mon2._scan_one_item(item, is_watchlist=False, config=cfg2) == []
        swap_api.lots = lots_b
        swapped_deals = mon2._scan_one_item(item, is_watchlist=False, config=cfg2)
        assert len(swapped_deals) == 1 and swapped_deals[0].buyout_price == 50000
    print("[phase3 core regressions] OK")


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
    test_monitor_no_cache_poisoning()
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
    test_disk_cache_tradable_backfill_and_save_non_auction()
    test_monitor_queue_auctionable_priority()
    test_zero_api_classification_from_cached_history()
    test_rate_limiter_429_dedup_and_smooth_header_pacing()
    test_api_client_transient_network_retry()
    test_market_view_deferred_refresh_when_inactive()
    test_deals_category_filter()
    test_sales_24h_metrics_sorting_and_gui()
    test_catalog_icon_path_parsing()
    test_deal_reliability_and_discount_metrics()
    test_qt_app_and_icon_loader_smoke()
    test_qt_responsive_layout_no_overlap()
    test_monitor_active_deals_priority_and_stale_history_fastpath()
    test_protoartefact_catalog_and_deep_qlt_scan()
    test_subcategory_tree_and_per_item_selection()
    test_qt_market_redesign_catalog_lots_history_and_analytics()
    test_season_pass_builtin_items_and_aliases()
    test_audit_regressions_backend_and_qt_market()
    test_api_client_session_pool_and_inflight_dedup()
    test_deal_quality_expired_crash_wash_trade_rolls_and_reason()
    test_monitor_smart_skip_stagnation_and_metrics_benchmark()
    test_scan_speed_optimizations_and_virtualized_feed_perf()
    test_phase3_core_regressions()
    print("ALL TESTS PASSED")


def test_theme_presets_custom_colors_and_persistence() -> None:
    from ui_helpers import THEME_PRESETS, UI_COLORS, apply_theme_colors, build_shared_qss

    assert len(THEME_PRESETS) >= 5
    orig_preset = "twilight"
    try:
        apply_theme_colors("emerald")
        assert UI_COLORS["copper"] == THEME_PRESETS["emerald"]["copper"]
        assert UI_COLORS["bg_app"] == THEME_PRESETS["emerald"]["bg_app"]

        apply_theme_colors(
            "obsidian",
            {"bg_app": "#112233", "bg_surface": "#223344", "accent": "#ff8800", "text_primary": "#fafafa"},
        )
        assert UI_COLORS["bg_app"] == "#112233"
        assert UI_COLORS["bg_surface"] == "#223344"
        assert UI_COLORS["copper"] == "#ff8800"
        assert UI_COLORS["text_primary"] == "#fafafa"
        qss = build_shared_qss()
        assert "#ff8800" in qss and "#112233" in qss

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cred_path = Path(td) / "credentials.json"
            cfg = MonitorConfig(
                theme_preset="cobalt",
                theme_custom={"accent": "#00ccff", "bad_key": "nope"},
            )
            cfg.save(cfg_path, credentials_path=cred_path)
            loaded = MonitorConfig.load(cfg_path, credentials_path=cred_path)
            assert loaded.theme_preset == "cobalt"
            assert loaded.theme_custom == {"accent": "#00ccff"}
    finally:
        apply_theme_colors(orig_preset)


if __name__ == "__main__":
    main()
