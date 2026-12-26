"""Loot valuation, auction vs NPC fence sell-channel advisor, and report formatting."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Callable

from analyzer import (
    QUALITY_NAMES,
    DiskCache,
    _parse_iso_dt,
    _tier_key,
    build_order_book,
    compact_lots,
    compute_market_stats,
    compute_sales_24h,
)
from api_client import StalzoneApiClient
from loot_catalog import LootCatalog, LootItemInfo, VendorPriceCache, get_buyout_table_price
from ui_helpers import fmt_rub


SELL_AUCTION = "auction"
SELL_FENCE = "fence"
SELL_PERSONAL = "personal"
SELL_UNKNOWN = "unknown"

SELL_LABELS = {
    SELL_AUCTION: "🏛 Аукцион",
    SELL_FENCE: "🏪 Скупщик",
    SELL_PERSONAL: "🔒 Личный / Бартер",
    SELL_UNKNOWN: "❓ Уточнить",
}


@dataclass
class LootEntry:
    entry_id: str
    item_id: str
    name_ru: str
    category: str
    category_ru: str
    color: str
    amount: int = 1
    qlt: int = 0
    ptn: int = 0
    confidence: float = 1.0
    cell_rect: tuple[int, int, int, int] | None = None
    candidates: list[tuple[str, float]] = field(default_factory=list)
    amount_uncertain: bool = False
    is_manual: bool = False
    is_unrecognized: bool = False
    is_auctionable: bool = True
    is_personal: bool = False
    vendor_unit: float | None = None
    weight_unit: float | None = None
    auction_gross_unit: float | None = None
    auction_net_unit: float | None = None
    auction_source: str = ""
    sales_24h: int = 0
    sales_72h: int = 0
    sell_channel: str = SELL_UNKNOWN
    sell_reason: str = ""
    best_unit: float = 0.0
    best_total: float = 0.0
    price_loading: bool = False


@dataclass(slots=True)
class LootSummary:
    total_value: float
    auction_net_total: float
    auction_gross_total: float
    auction_commission_total: float
    auction_count: int
    fence_total: float
    fence_count: int
    other_count: int
    total_positions: int
    total_units: int
    total_weight: float
    auction_gain_vs_fence: float


def evaluate_loot_entry(entry: LootEntry, commission_pct: float = 5.0) -> LootEntry:
    """Compute auction net price, optimal sell channel, and total value for one loot entry."""
    comm = max(0.0, min(50.0, float(commission_pct)))
    amt = max(1, int(entry.amount))
    entry.amount = amt

    if entry.auction_gross_unit is not None and entry.auction_gross_unit > 0:
        entry.auction_net_unit = entry.auction_gross_unit * (1.0 - comm / 100.0)
    else:
        entry.auction_net_unit = None

    vendor = entry.vendor_unit if (entry.vendor_unit is not None and entry.vendor_unit > 0) else None
    auc_net = entry.auction_net_unit

    if entry.is_unrecognized:
        if vendor is not None:
            entry.sell_channel = SELL_FENCE
            entry.sell_reason = "Предмет не из открытой базы — указана цена Скупщика"
            entry.best_unit = vendor
        else:
            entry.sell_channel = SELL_UNKNOWN
            entry.sell_reason = (
                "Нет в открытой базе EXBO (хлам для Скупщика) — введите цену вручную или замените (✎)"
            )
            entry.best_unit = 0.0
    elif entry.category == "trash":
        entry.sell_channel = SELL_FENCE
        if vendor is not None:
            entry.sell_reason = "Хлам со спотов — сдать Скупщику"
            entry.best_unit = vendor
        else:
            entry.sell_reason = "Хлам со спотов — сдать Скупщику (впишите цену из игры 1 раз, она запомнится)"
            entry.best_unit = 0.0
    elif entry.category == "barter" and not entry.is_auctionable:
        if vendor is not None:
            entry.sell_channel = SELL_FENCE
            entry.sell_reason = "Ресурс со спотов — указана цена Скупщика"
            entry.best_unit = vendor
        else:
            entry.sell_channel = SELL_PERSONAL
            entry.sell_reason = "Бартерный ресурс со спотов — оставить на бартер"
            entry.best_unit = 0.0
    elif entry.is_personal:
        if vendor is not None:
            entry.sell_channel = SELL_FENCE
            entry.sell_reason = "Личный предмет (не на аукцион) — можно сдать Скупщику"
            entry.best_unit = vendor
        else:
            entry.sell_channel = SELL_PERSONAL
            entry.sell_reason = "Личный / бартерный предмет — не продаётся"
            entry.best_unit = 0.0
    elif not entry.is_auctionable:
        if vendor is not None:
            entry.sell_channel = SELL_FENCE
            entry.sell_reason = "Не торгуется на аукционе — сдать Скупщику"
            entry.best_unit = vendor
        else:
            entry.sell_channel = SELL_PERSONAL
            entry.sell_reason = "Нет на аукционе и нет базовой цены — оставить для бартера/крафта"
            entry.best_unit = 0.0
    else:
        if auc_net is not None and auc_net > 0:
            if vendor is not None:
                diff_total = (auc_net - vendor) * amt
                if vendor >= auc_net:
                    entry.sell_channel = SELL_FENCE
                    entry.sell_reason = f"Скупщик платит больше аукциона (после комиссии {comm:.0f}%)"
                    entry.best_unit = vendor
                elif entry.sales_24h == 0 and entry.sales_72h == 0 and (auc_net <= vendor * 1.12 or diff_total < 3000):
                    entry.sell_channel = SELL_FENCE
                    entry.sell_reason = "Почти нет спроса на аукционе — проще сдать Скупщику"
                    entry.best_unit = vendor
                else:
                    entry.sell_channel = SELL_AUCTION
                    entry.sell_reason = (
                        f"Выгоднее Скупщика на +{fmt_rub(diff_total)} ₽ (после комиссии {comm:.0f}%)"
                    )
                    entry.best_unit = auc_net
            else:
                entry.sell_channel = SELL_AUCTION
                entry.sell_reason = f"Продавать на аукционе (комиссия {comm:.0f}%)"
                entry.best_unit = auc_net
        else:
            if vendor is not None:
                entry.sell_channel = SELL_FENCE
                entry.sell_reason = "Нет актуальных цен/спроса на аукционе — сдать Скупщику"
                entry.best_unit = vendor
            else:
                entry.sell_channel = SELL_UNKNOWN
                entry.sell_reason = "Нет данных о цене — проверьте рынок вручную"
                entry.best_unit = 0.0

    entry.best_total = entry.best_unit * amt
    return entry


def compute_auction_unit_price(
    item_id: str,
    category: str,
    qlt: int,
    ptn: int,
    history_prices: list[dict],
    lots: list[dict],
    commission_pct: float = 5.0,
) -> tuple[float | None, str, int, int]:
    """Return (gross_unit_price, source, sales_24h, sales_72h) for a specific item tier."""
    target_tier = (int(qlt), int(ptn)) if category == "artefact" else ((0, int(ptn)) if ptn > 0 else (0, 0))

    tier_stats = compute_market_stats(history_prices) if history_prices else {}
    stat = tier_stats.get(target_tier)
    if stat is None and category != "artefact" and target_tier != (0, 0):
        stat = tier_stats.get((0, 0))
    hist_median = float(stat["p50"]) if (stat is not None and stat.get("p50", 0) > 0) else None

    min_lot_unit: float | None = None
    if lots:
        _, ob_summary = build_order_book(
            item_id=item_id,
            lots=lots,
            only_tier=target_tier if (category == "artefact" or ptn > 0) else None,
            history_prices=history_prices,
            commission_pct=commission_pct,
        )
        if ob_summary.min_unit is not None and ob_summary.min_unit > 0:
            min_lot_unit = float(ob_summary.min_unit)

    total_24h, by_tier_24h, _, _ = compute_sales_24h(history_prices) if history_prices else (0, {}, False, False)
    cutoff_72h = datetime.now(timezone.utc) - timedelta(hours=72)
    filter_tier = (category == "artefact" or ptn > 0)
    sales_72h = 0
    if history_prices:
        for h_entry in history_prices:
            if not isinstance(h_entry, dict):
                continue
            pr = h_entry.get("price")
            try:
                if pr is None or float(pr) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            if filter_tier and _tier_key(h_entry.get("additional")) != target_tier:
                continue
            dt = _parse_iso_dt(h_entry.get("time"))
            if dt is not None and dt >= cutoff_72h:
                sales_72h += 1

    if category == "artefact":
        sales_24h = int(by_tier_24h.get(target_tier, 0))
    elif ptn > 0:
        sales_24h = int(sum(cnt for (_q, p), cnt in by_tier_24h.items() if p == target_tier[1]))
    else:
        sales_24h = int(total_24h)

    gross_unit: float | None = None
    source = ""
    if hist_median is not None and min_lot_unit is not None:
        if min_lot_unit >= hist_median * 0.55:
            gross_unit = min(hist_median, min_lot_unit)
            source = "рынок/лоты" if min_lot_unit < hist_median else "рынок"
        else:
            gross_unit = hist_median
            source = "рынок"
    elif hist_median is not None:
        gross_unit = hist_median
        source = "рынок"
    elif min_lot_unit is not None:
        gross_unit = min_lot_unit
        source = "лоты"

    return gross_unit, source, sales_24h, sales_72h


def summarize_loot(entries: list[LootEntry], commission_pct: float = 5.0) -> LootSummary:
    """Aggregate totals, channel breakdown, weight, and auction advantage vs fence."""
    comm = max(0.0, min(50.0, float(commission_pct)))
    auc_net = 0.0
    auc_gross = 0.0
    auc_cnt = 0
    fence_tot = 0.0
    fence_cnt = 0
    other_cnt = 0
    total_units = 0
    total_weight = 0.0
    gain_vs_fence = 0.0

    for e in entries:
        amt = max(1, int(e.amount))
        total_units += amt
        if e.weight_unit is not None and e.weight_unit > 0:
            total_weight += e.weight_unit * amt
        if e.sell_channel == SELL_AUCTION:
            auc_cnt += 1
            auc_net += e.best_total
            if e.auction_gross_unit is not None and e.auction_gross_unit > 0:
                auc_gross += e.auction_gross_unit * amt
            else:
                denom = max(0.01, 1.0 - comm / 100.0)
                auc_gross += e.best_total / denom
            if e.vendor_unit is not None and e.vendor_unit > 0:
                gain_vs_fence += max(0.0, e.best_total - e.vendor_unit * amt)
        elif e.sell_channel == SELL_FENCE:
            fence_cnt += 1
            fence_tot += e.best_total
        else:
            other_cnt += 1

    return LootSummary(
        total_value=auc_net + fence_tot,
        auction_net_total=auc_net,
        auction_gross_total=auc_gross,
        auction_commission_total=max(0.0, auc_gross - auc_net),
        auction_count=auc_cnt,
        fence_total=fence_tot,
        fence_count=fence_cnt,
        other_count=other_cnt,
        total_positions=len(entries),
        total_units=total_units,
        total_weight=total_weight,
        auction_gain_vs_fence=gain_vs_fence,
    )


def format_entry_variant_label(entry: LootEntry) -> str:
    if entry.category == "artefact":
        q_name = QUALITY_NAMES.get(entry.qlt, "Обычн.")
        return f"{q_name} +{entry.ptn}" if entry.ptn > 0 else q_name
    if entry.ptn > 0:
        return f"+{entry.ptn}"
    return ""


def format_loot_report(entries: list[LootEntry], summary: LootSummary, commission_pct: float = 5.0) -> str:
    """Build human-readable Russian summary grouped by sell channel for clipboard sharing."""
    grouped: dict[tuple[str, str, int, int], dict] = {}
    for e in entries:
        key = (e.sell_channel, e.item_id, e.qlt, e.ptn)
        if key not in grouped:
            grouped[key] = {
                "name": e.name_ru,
                "variant": format_entry_variant_label(e),
                "amount": 0,
                "total": 0.0,
                "channel": e.sell_channel,
            }
        grouped[key]["amount"] += max(1, int(e.amount))
        grouped[key]["total"] += e.best_total

    lines = [
        f"Оценка лута: {fmt_rub(summary.total_value)} ₽ (позиций: {summary.total_positions}, шт: {summary.total_units}, вес: {summary.total_weight:.1f} кг)",
        "",
    ]

    for ch, title in (
        (SELL_AUCTION, f"🏛 На аукцион (чистыми, комиссия {commission_pct:.0f}%): {fmt_rub(summary.auction_net_total)} ₽"),
        (SELL_FENCE, f"🏪 Скупщику (NPC): {fmt_rub(summary.fence_total)} ₽"),
        (SELL_PERSONAL, "🔒 Личное / Бартер:"),
        (SELL_UNKNOWN, "❓ Уточнить цену:"),
    ):
        rows = [v for v in grouped.values() if v["channel"] == ch]
        if not rows:
            continue
        rows.sort(key=lambda r: r["total"], reverse=True)
        lines.append(title)
        for r in rows:
            var = f" [{r['variant']}]" if r["variant"] else ""
            tot = f" — {fmt_rub(r['total'])} ₽" if r["total"] > 0 else ""
            lines.append(f"  • {r['name']}{var} ×{r['amount']}{tot}")
        lines.append("")

    if summary.auction_gain_vs_fence > 0:
        lines.append(f"Выгода аукциона над Скупщиком: +{fmt_rub(summary.auction_gain_vs_fence)} ₽")

    return "\n".join(lines).strip()


def fetch_entries_prices(
    entries: list[LootEntry],
    loot_catalog: LootCatalog,
    vendor_cache: VendorPriceCache,
    api: StalzoneApiClient,
    cache: DiskCache,
    monitor: object | None,
    mode: str,
    region: str,
    commission_pct: float = 5.0,
    stop_event: threading.Event | None = None,
    force_refresh: bool = False,
    progress_cb: Callable[[int, int], None] | None = None,
) -> list[LootEntry]:
    """Fetch NPC vendor and auction prices for all entries and update sell recommendations."""
    unique_ids: list[str] = []
    seen: set[str] = set()
    for e in entries:
        if e.item_id and e.item_id not in seen:
            seen.add(e.item_id)
            unique_ids.append(e.item_id)

    catalog_items: list[LootItemInfo] = [
        loot_catalog.by_id[iid] for iid in unique_ids if iid in loot_catalog.by_id
    ]
    vendor_map = vendor_cache.fetch_missing(catalog_items, stop_event=stop_event)

    auc_ids = [
        iid
        for iid in unique_ids
        if iid in loot_catalog.by_id and loot_catalog.by_id[iid].is_auctionable
    ]

    market_data: dict[str, tuple[list[dict], list[dict]]] = {}
    missing_auc: list[str] = []

    for iid in auc_ids:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        cached_lots = monitor.get_cached_lots(mode, region, iid) if monitor is not None and hasattr(monitor, "get_cached_lots") else None
        lots_list: list[dict] | None = None
        if not force_refresh and cached_lots is not None:
            ts, _, l_data = cached_lots
            if (time.time() - ts) < 180.0:
                lots_list = l_data
        if hist is not None and lots_list is not None:
            market_data[iid] = (hist, lots_list)
        else:
            missing_auc.append(iid)

    total_steps = max(1, len(missing_auc))
    done_steps = 0

    def _fetch_auc_one(iid: str) -> tuple[str, list[dict], list[dict]]:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        if hist is None:
            if stop_event is not None and stop_event.is_set():
                return iid, [], []
            try:
                resp = api.get_history(region, iid, limit=200, stop_event=stop_event)
                prices = resp.get("prices", []) if isinstance(resp, dict) else []
                hist = [p for p in prices if isinstance(p, dict)]
                cache.set_history(iid, hist, mode=mode, region=region)
            except Exception:
                stale = cache.get_history_any_age(iid, mode=mode, region=region)
                hist = stale or []

        lots_list: list[dict] = []
        cached_lots = monitor.get_cached_lots(mode, region, iid) if monitor is not None and hasattr(monitor, "get_cached_lots") else None
        if not force_refresh and cached_lots is not None and (time.time() - cached_lots[0]) < 180.0:
            lots_list = cached_lots[2]
        else:
            if stop_event is not None and stop_event.is_set():
                return iid, hist, []
            try:
                resp = api.get_lots(region, iid, limit=200, stop_event=stop_event)
                raw_lots = resp.get("lots", []) if isinstance(resp, dict) else []
                total_lots = int(resp.get("total", len(raw_lots))) if isinstance(resp, dict) else len(raw_lots)
                lots_list = compact_lots([lt for lt in raw_lots if isinstance(lt, dict)])
                if monitor is not None and hasattr(monitor, "set_cached_lots"):
                    monitor.set_cached_lots(mode, region, iid, total_lots, lots_list)
            except Exception:
                lots_list = cached_lots[2] if cached_lots is not None else []

        return iid, hist, lots_list

    if missing_auc:
        pool = ThreadPoolExecutor(max_workers=min(12, len(missing_auc)), thread_name_prefix="loot-auc")
        cancelled = False
        try:
            futs = [pool.submit(_fetch_auc_one, iid) for iid in missing_auc]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    iid, hist, lots_list = fut.result()
                except Exception:
                    done_steps += 1
                    if progress_cb is not None:
                        progress_cb(done_steps, total_steps)
                    continue
                market_data[iid] = (hist, lots_list)
                done_steps += 1
                if progress_cb is not None:
                    progress_cb(done_steps, total_steps)
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)

    for e in entries:
        if e.is_unrecognized or not e.item_id:
            e.price_loading = False
            evaluate_loot_entry(e, commission_pct=commission_pct)
            continue
        bp, wt = vendor_map.get(e.item_id, (None, None))
        if bp is not None:
            e.vendor_unit = bp
        if wt is not None:
            e.weight_unit = wt

        user_override = vendor_cache.get_user_price(e.item_id)
        buyout_p = get_buyout_table_price(e.item_id, e.qlt)
        if user_override is None and buyout_p is not None and (e.vendor_unit is None or buyout_p > e.vendor_unit):
            e.vendor_unit = buyout_p

        if mode == "demo" and buyout_p is not None:
            e.auction_gross_unit = None
            e.auction_source = ""
            e.sales_24h = 0
            e.sales_72h = 0
        elif e.is_auctionable and e.item_id in market_data:
            try:
                hist, lots_list = market_data[e.item_id]
                gross, src, s24, s72 = compute_auction_unit_price(
                    e.item_id,
                    e.category,
                    e.qlt,
                    e.ptn,
                    hist,
                    lots_list,
                    commission_pct=commission_pct,
                )
                e.auction_gross_unit = gross
                e.auction_source = src
                e.sales_24h = s24
                e.sales_72h = s72
            except Exception:
                e.auction_gross_unit = None
                e.auction_source = ""
                e.sales_24h = 0
                e.sales_72h = 0
        elif not e.is_auctionable:
            e.auction_gross_unit = None
            e.auction_source = ""
            e.sales_24h = 0
            e.sales_72h = 0

        e.price_loading = False
        evaluate_loot_entry(e, commission_pct=commission_pct)

    return entries
