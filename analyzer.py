"""Deal profitability analyzer and persistent namespaced disk caches."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import statistics
import threading
import time
from catalog import ItemInfo, resolve_quality_level


QUALITY_NAMES = {
    0: "Обычн.",
    1: "Необычн.",
    2: "Особый",
    3: "Редк.",
    4: "Искл.",
    5: "Лег.",
}

ALL_QUALITIES: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
MIN_UPGRADE_LEVEL = 0
MAX_UPGRADE_LEVEL = 15
ALL_UPGRADE_LEVELS: tuple[int, ...] = tuple(range(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL + 1))
UPGRADE_PRESET_LEVELS: tuple[int, ...] = (0, 5, 10, 15)

_HISTORY_ADDITIONAL_KEYS = ("qlt", "ptn", "upgrade_level", "stats_random", "buyer")
_LOT_ADDITIONAL_KEYS = ("qlt", "ptn", "upgrade_level", "stats_random")


def atomic_write_json(path: Path, payload: dict, *, indent: int | None = None) -> None:
    """Atomically write JSON payload to path using a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        if indent is None:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        else:
            raw = json.dumps(payload, ensure_ascii=False, indent=indent)
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


@dataclass(slots=True)
class DealResult:
    lot_key: str
    item_id: str
    item_name: str
    display_name: str
    category_ru: str
    amount: int
    buyout_price: int
    unit_buyout: float
    market_unit: float
    market_source: str
    profit_unit: float
    profit_total: float
    profit_pct: float
    end_time_str: str
    is_watchlist: bool
    end_time_iso: str = ""
    volatile: bool = False
    is_common_artefact: bool = False
    tier: tuple[int, int] = (0, 0)
    category: str = ""
    item_color: str = "DEFAULT"
    sales_24h: int | None = None
    sales_24h_tier: int | None = None
    sales_24h_capped: bool = False
    is_tiered: bool = False
    sales_72h: int | None = None
    order_book_count: int | None = None
    reliability_score: int = 50
    reliability_label: str = "Осторожно"
    discount_pct: float = 0.0
    start_time_iso: str = ""


def compute_reliability_score(
    sales_72h: int | None,
    order_book_count: int,
    volatility: float | None,
    market_source: str,
    is_watchlist: bool = False,
) -> tuple[int, str]:
    """Compute deal reliability score (5..99) and Russian label ('Смело', 'Осторожно', 'Риск')."""
    score = 35.0
    if sales_72h is not None:
        if sales_72h >= 30:
            score += 35
        elif sales_72h >= 15:
            score += 28
        elif sales_72h >= 7:
            score += 20
        elif sales_72h >= 3:
            score += 12
        elif sales_72h >= 1:
            score += 5
        else:
            score -= 10

    if order_book_count >= 8:
        score += 15
    elif order_book_count >= 4:
        score += 10
    elif order_book_count >= 2:
        score += 5

    if volatility is not None:
        if volatility <= 0.15:
            score += 15
        elif volatility <= 0.25:
            score += 8
        elif volatility <= 0.40:
            score -= 5
        else:
            score -= 18

    if market_source in ("рынок", "⚠ рынок"):
        score += 5
    elif market_source == "цель":
        score += 10
    elif market_source == "лоты":
        score -= 15

    if is_watchlist and market_source == "цель":
        score += 3

    clamped = max(5, min(99, round(score)))
    if clamped >= 70:
        label = "Смело"
    elif clamped >= 40:
        label = "Осторожно"
    else:
        label = "Риск"
    return clamped, label


def deal_matches_filters(
    deal: DealResult,
    *,
    allowed_qualities: set[int] | list[int] | tuple[int, ...] | None = None,
    min_upgrade: int = MIN_UPGRADE_LEVEL,
    max_upgrade: int = MAX_UPGRADE_LEVEL,
    allowed_upgrades: set[int] | list[int] | tuple[int, ...] | None = None,
    item: ItemInfo | None = None,
) -> bool:
    """Return True if deal passes quality (0..5) and enhancement (+0..+15) filters."""
    category = deal.category or (item.category if item is not None else "")
    if not category and deal.is_common_artefact:
        category = "artefact"
    item_color = deal.item_color if deal.category else (item.color if item is not None else deal.item_color)
    qlt_arg = deal.tier[0] if category == "artefact" else None
    quality = resolve_quality_level(category, item_color, qlt=qlt_arg)

    if allowed_qualities is not None and quality is not None:
        if quality not in allowed_qualities:
            return False

    lvl = int(deal.tier[1])
    if allowed_upgrades is not None:
        if lvl not in allowed_upgrades:
            return False
    elif lvl < min_upgrade or lvl > max_upgrade:
        return False

    return True


@dataclass(slots=True)
class OrderBookEntry:
    rank: int
    lot_key: str
    amount: int
    cum_amount: int
    buyout_price: int
    unit_buyout: float
    start_price: int
    current_price: int
    tier: tuple[int, int]
    variant_str: str
    end_time_iso: str
    end_time_str: str
    diff_market_pct: float | None
    is_selected: bool
    is_profitable: bool
    depth_ratio: float
    is_bid_only: bool = False


@dataclass(slots=True)
class OrderBookSummary:
    total_lots: int
    buyout_lots_all: int
    bid_only_lots: int
    shown_lots: int
    shown_units: int
    min_unit: float | None
    second_unit: float | None
    spread_to_second_pct: float | None
    active_ceiling: float | None
    market_unit: float | None
    market_source: str


def make_lot_key(item_id: str, lot: dict) -> str:
    amount = max(1, int(lot.get("amount") or 1))
    buyout = int(lot.get("buyoutPrice") or 0)
    start_time = lot.get("startTime", "")
    end_time = lot.get("endTime", "")
    return f"{item_id}|{amount}|{buyout}|{start_time}|{end_time}"


def _tier_key(additional: dict | None) -> tuple[int, int]:
    if not additional:
        return (0, 0)
    qlt = int(additional.get("qlt") or 0)
    lvl = int(additional.get("ptn") or additional.get("upgrade_level") or 0)
    return (qlt, lvl)


def format_roll_pct(stats_random: float) -> int:
    """Map Gaussian stats_random to 1..99 percentile within quality tier."""
    pct = 50.0 * (1.0 + math.erf(float(stats_random) / math.sqrt(2.0)))
    return max(1, min(99, round(pct)))


def format_item_variant(name: str, additional: dict | None) -> str:
    if not additional:
        return name
    parts: list[str] = []
    qlt = additional.get("qlt")
    lvl = additional.get("ptn") or additional.get("upgrade_level")
    if qlt is not None and int(qlt) in QUALITY_NAMES:
        parts.append(QUALITY_NAMES[int(qlt)])
    if lvl is not None and int(lvl) > 0:
        parts.append(f"+{int(lvl)}")
    if "stats_random" in additional:
        roll = format_roll_pct(float(additional["stats_random"]))
        parts.append(f"ролл {roll}%")
    base = name.strip()
    if parts:
        joined = ", ".join(parts)
        return f"{base} [{joined}]" if base else f"[{joined}]"
    return base


def _parse_iso_dt(ts_str: str | None) -> datetime | None:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def format_remaining_time(end_time_iso: str, now_utc: datetime | None = None) -> str:
    if not end_time_iso:
        return "—"
    end_dt = _parse_iso_dt(end_time_iso)
    if end_dt is None:
        return "—"
    now_dt = now_utc or datetime.now(timezone.utc)
    secs = int((end_dt - now_dt).total_seconds())
    if secs <= 0:
        return "истёк"
    if secs < 60:
        return "<1м"
    mins = secs // 60
    hours, rem_m = divmod(mins, 60)
    if hours >= 1:
        return f"{hours}ч {rem_m:02d}м"
    return f"{rem_m}м"


def format_depth_bar(ratio: float, width: int = 8) -> str:
    """Render a compact Unicode depth bar in [0.0, 1.0]."""
    clamped = max(0.0, min(1.0, float(ratio)))
    filled = round(clamped * width)
    if clamped > 0.0 and filled == 0:
        filled = 1
    filled = min(width, filled)
    return "█" * filled + "░" * (width - filled)


def format_time_ago(ts_str: str | None, now_utc: datetime | None = None) -> str:
    """Format an ISO timestamp into a concise Russian relative age."""
    dt = _parse_iso_dt(ts_str)
    if dt is None:
        return "—"
    now_dt = now_utc or datetime.now(timezone.utc)
    secs = max(0, int((now_dt - dt).total_seconds()))
    if secs < 60:
        return "<1м назад"
    mins = secs // 60
    if mins < 60:
        return f"{mins}м назад"
    hours = mins // 60
    if hours < 24:
        return f"{hours}ч назад"
    days = hours // 24
    return f"{days}д назад"


def compact_lots(lots: list[dict]) -> list[dict]:
    """Strip unused heavy fields from raw API lot dicts for in-memory order book snapshots."""
    compacted: list[dict] = []
    for lot in lots:
        if not isinstance(lot, dict):
            continue
        slim: dict = {
            "amount": max(1, int(lot.get("amount") or 1)),
            "buyoutPrice": int(lot.get("buyoutPrice") or 0),
        }
        if "startPrice" in lot:
            slim["startPrice"] = int(lot.get("startPrice") or 0)
        if "currentPrice" in lot:
            slim["currentPrice"] = int(lot.get("currentPrice") or 0)
        if lot.get("startTime"):
            slim["startTime"] = lot["startTime"]
        if lot.get("endTime"):
            slim["endTime"] = lot["endTime"]
        raw_add = lot.get("additional")
        if isinstance(raw_add, dict) and raw_add:
            slim_add = {k: raw_add[k] for k in _LOT_ADDITIONAL_KEYS if k in raw_add}
            if slim_add:
                slim["additional"] = slim_add
        compacted.append(slim)
    return compacted


def is_history_stale_or_empty(
    history_prices: list[dict],
    max_age_days: int = 90,
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """Return (True, reason) if item has never sold or newest sale is older than max_age_days."""
    valid_dts: list[datetime] = []
    for entry in history_prices:
        price = entry.get("price")
        if price is None or price <= 0:
            continue
        dt = _parse_iso_dt(entry.get("time"))
        if dt is not None:
            valid_dts.append(dt)

    if not valid_dts:
        return True, "never_sold"

    newest = max(valid_dts)
    now_dt = now_utc or datetime.now(timezone.utc)
    if (now_dt - newest) > timedelta(days=max_age_days):
        return True, f"stale_{newest.date().isoformat()}"
    return False, "recent"


def compute_liquidity_and_max_lot(
    history_prices: list[dict],
    lots: list[dict],
    now_utc: datetime | None = None,
) -> tuple[int, float]:
    """Return (sales_24h, max_lot_value_rub) for liquidity tiering and cheap-item filtering."""
    now_dt = now_utc or datetime.now(timezone.utc)
    cutoff_24h = now_dt - timedelta(hours=24)
    sales_24h = 0
    max_val = 0.0

    for entry in history_prices:
        pr = float(entry.get("price") or 0)
        if pr <= 0:
            continue
        if pr > max_val:
            max_val = pr
        dt = _parse_iso_dt(entry.get("time"))
        if dt is not None and dt >= cutoff_24h:
            sales_24h += 1

    for lot in lots:
        bo = float(lot.get("buyoutPrice") or 0)
        if bo > max_val:
            max_val = bo

    return sales_24h, max_val


def compute_sales_24h(
    history_prices: list[dict],
    *,
    now_utc: datetime | None = None,
    page_limit: int = 200,
    history_sampled: bool = False,
) -> tuple[int, dict[tuple[int, int], int], bool, bool]:
    """Return (total_24h, by_tier_24h, is_capped, has_nonzero_tier) from history entries."""
    now_dt = now_utc or datetime.now(timezone.utc)
    cutoff_24h = now_dt - timedelta(hours=24)

    total_24h = 0
    by_tier_24h: dict[tuple[int, int], int] = {}
    has_nonzero_tier = False
    timed_valid_count = 0
    oldest_dt: datetime | None = None

    for entry in history_prices:
        if not isinstance(entry, dict):
            continue
        raw_price = entry.get("price")
        if raw_price is None or float(raw_price) <= 0:
            continue
        tk = _tier_key(entry.get("additional"))
        if tk != (0, 0):
            has_nonzero_tier = True
        dt = _parse_iso_dt(entry.get("time"))
        if dt is None:
            continue
        timed_valid_count += 1
        if oldest_dt is None or dt < oldest_dt:
            oldest_dt = dt
        if dt >= cutoff_24h:
            total_24h += 1
            by_tier_24h[tk] = by_tier_24h.get(tk, 0) + 1

    is_capped = (
        timed_valid_count >= page_limit and oldest_dt is not None and oldest_dt >= cutoff_24h
    ) or (history_sampled and total_24h >= page_limit)
    return total_24h, by_tier_24h, is_capped, has_nonzero_tier


def format_sales_24h(
    sales_24h: int | None,
    sales_24h_tier: int | None = None,
    *,
    is_tiered: bool = False,
    capped: bool = False,
) -> str:
    """Format 24h sales count for table cells and order book summary."""
    if sales_24h is None:
        return "—"
    suffix = "+" if capped else ""
    if is_tiered and sales_24h_tier is not None:
        return f"{sales_24h_tier} / {sales_24h}{suffix}"
    return f"{sales_24h}{suffix}"


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _filter_wash_trade_entries(entries: list[dict]) -> list[dict]:
    """Drop obvious wash-trade / RMT spikes when a single buyer dominates <10 entries at >=1.8x price."""
    if len(entries) >= 10 or len(entries) < 3:
        return entries

    by_buyer: dict[str, list[dict]] = {}
    for e in entries:
        buyer = (e.get("additional") or {}).get("buyer")
        if buyer:
            by_buyer.setdefault(str(buyer), []).append(e)

    if not by_buyer:
        return entries

    for buyer, b_entries in by_buyer.items():
        if len(b_entries) <= len(entries) / 2.0:
            continue
        other_units = [
            float(e["price"]) / max(1, int(e.get("amount") or 1))
            for e in entries
            if (e.get("additional") or {}).get("buyer") != buyer and (e.get("price") or 0) > 0
        ]
        buyer_units = [
            float(e["price"]) / max(1, int(e.get("amount") or 1))
            for e in b_entries
            if (e.get("price") or 0) > 0
        ]
        if other_units and buyer_units:
            if statistics.median(buyer_units) >= 1.8 * statistics.median(other_units):
                return [e for e in entries if (e.get("additional") or {}).get("buyer") != buyer]
    return entries


def _clean_anomalies(unit_prices: list[float]) -> list[float]:
    """Reject RMT spikes (>2.5x or <1/2.5x median) and MAD outliers."""
    if len(unit_prices) < 3:
        return sorted(unit_prices)
    m0 = float(statistics.median(unit_prices))
    if m0 <= 0:
        return []
    survivors = [x for x in unit_prices if (m0 / 2.5) <= x <= (m0 * 2.5)]
    if len(survivors) < 3:
        return sorted(survivors)
    if len(survivors) >= 5:
        m1 = float(statistics.median(survivors))
        mad = float(statistics.median([abs(x - m1) for x in survivors]))
        if mad > 0:
            mad_filtered = [x for x in survivors if abs(x - m1) <= 3.5 * mad]
            if len(mad_filtered) >= 3:
                survivors = mad_filtered
    return sorted(survivors)


def _summarize_price_stats(unit_prices: list[float]) -> dict[str, float] | None:
    clean = _clean_anomalies(unit_prices)
    if len(clean) < 3:
        return None
    p25 = _percentile(clean, 0.25)
    p30 = _percentile(clean, 0.30)
    p35 = _percentile(clean, 0.35)
    p40 = _percentile(clean, 0.40)
    p50 = _percentile(clean, 0.50)
    p75 = _percentile(clean, 0.75)
    vol = ((p75 - p25) / p50) if p50 > 0 else 1.0
    return {
        "p25": p25,
        "p30": p30,
        "p35": p35,
        "p40": p40,
        "p50": p50,
        "p75": p75,
        "volatility": vol,
        "count": float(len(clean)),
    }


def compute_market_stats(
    history_prices: list[dict],
    now_utc: datetime | None = None,
) -> dict[tuple[int, int], dict[str, float]]:
    """Return tier_stats_map with wash-trade & anomaly filtering per (qlt, lvl) tier."""
    now_dt = now_utc or datetime.now(timezone.utc)
    cutoff_72h = now_dt - timedelta(hours=72)
    cutoff_14d = now_dt - timedelta(days=14)

    by_tier_all: dict[tuple[int, int], list[dict]] = {}
    for entry in history_prices:
        price = entry.get("price")
        if price is None or price <= 0:
            continue
        tk = _tier_key(entry.get("additional"))
        by_tier_all.setdefault(tk, []).append(entry)

    tier_stats: dict[tuple[int, int], dict[str, float]] = {}
    for tk, t_entries in by_tier_all.items():
        t_clean_entries = _filter_wash_trade_entries(t_entries)
        t_all: list[float] = []
        t_rec_14d: list[float] = []
        t_rec_72h: list[float] = []
        for e in t_clean_entries:
            pr = e.get("price")
            if pr is None or pr <= 0:
                continue
            u = float(pr) / max(1, int(e.get("amount") or 1))
            t_all.append(u)
            dt = _parse_iso_dt(e.get("time"))
            if dt is not None:
                if dt >= cutoff_14d:
                    t_rec_14d.append(u)
                if dt >= cutoff_72h:
                    t_rec_72h.append(u)

        st = _summarize_price_stats(t_rec_72h) if len(t_rec_72h) >= 3 else None
        if st is not None and st["count"] < 4 and st["volatility"] > 0.35:
            st = None
        if st is None and len(t_rec_14d) >= 3:
            st = _summarize_price_stats(t_rec_14d)
            if st is not None and st["count"] < 4 and st["volatility"] > 0.35:
                st = None
        if st is None:
            st = _summarize_price_stats(t_all)
        if st is not None:
            tier_stats[tk] = st

    return tier_stats


def _compute_active_ceiling(lots: list[dict]) -> dict[tuple[int, int], float]:
    """Compute realistic competing sell ceiling from active buyout lots per tier."""
    by_tier_units: dict[tuple[int, int], list[float]] = {}
    for lot in lots:
        buyout = int(lot.get("buyoutPrice") or 0)
        if buyout <= 0:
            continue
        amount = max(1, int(lot.get("amount") or 1))
        tk = _tier_key(lot.get("additional"))
        by_tier_units.setdefault(tk, []).append(buyout / amount)

    ceilings: dict[tuple[int, int], float] = {}
    for tk, units in by_tier_units.items():
        if len(units) < 3:
            continue
        units.sort()
        if len(units) == 3:
            ceilings[tk] = float(units[1])
        else:
            ceilings[tk] = float(statistics.median(units[1:4]))
    return ceilings


def evaluate_lots(
    item: ItemInfo,
    lots: list[dict],
    history_prices: list[dict],
    commission_pct: float = 5.0,
    min_profit_pct: float = 8.0,
    min_profit_total: float = 0.0,
    target_unit_price: float | None = None,
    is_watchlist: bool = False,
    now_utc: datetime | None = None,
    history_known: bool | None = None,
    history_sampled: bool = False,
) -> list[DealResult]:
    """Evaluate active buyout lots with anti-RMT, volatility, tier, and roll guards."""
    tier_stats = compute_market_stats(history_prices, now_utc=now_utc)
    active_ceilings = _compute_active_ceiling(lots)
    active_counts: dict[tuple[int, int], int] = {}
    has_nonzero_lot_tier = False
    for lt in lots:
        if int(lt.get("buyoutPrice") or 0) > 0:
            tk0 = _tier_key(lt.get("additional"))
            if tk0 != (0, 0):
                has_nonzero_lot_tier = True
            active_counts[tk0] = active_counts.get(tk0, 0) + 1

    eff_history_known = (
        history_known
        if history_known is not None
        else (bool(history_prices) or target_unit_price is None or target_unit_price <= 0)
    )
    if eff_history_known:
        sales_24h_total, sales_24h_by_tier, sales_24h_capped, has_nonzero_hist_tier = compute_sales_24h(
            history_prices,
            now_utc=now_utc,
            history_sampled=history_sampled,
        )
        now_dt_72 = now_utc or datetime.now(timezone.utc)
        cutoff_72h = now_dt_72 - timedelta(hours=72)
        sales_72h_total = 0
        sales_72h_by_tier: dict[tuple[int, int], int] = {}
        for h_entry in history_prices:
            if not isinstance(h_entry, dict):
                continue
            h_pr = h_entry.get("price")
            if h_pr is None or float(h_pr) <= 0:
                continue
            h_dt = _parse_iso_dt(h_entry.get("time"))
            if h_dt is not None and h_dt >= cutoff_72h:
                sales_72h_total += 1
                htk = _tier_key(h_entry.get("additional"))
                sales_72h_by_tier[htk] = sales_72h_by_tier.get(htk, 0) + 1
    else:
        sales_24h_total = None
        sales_24h_by_tier = {}
        sales_24h_capped = False
        has_nonzero_hist_tier = False
        sales_72h_total = 0
        sales_72h_by_tier = {}

    deals: list[DealResult] = []
    seen_lot_keys: set[str] = set()
    net_factor = 1.0 - max(0.0, min(50.0, commission_pct)) / 100.0

    for lot in lots:
        buyout = int(lot.get("buyoutPrice") or 0)
        if buyout <= 0:
            continue
        amount = max(1, int(lot.get("amount") or 1))
        unit_buyout = buyout / amount
        additional = lot.get("additional") or {}
        is_common_art = item.category == "artefact" and int(additional.get("qlt") or 0) == 0
        tk = _tier_key(additional)

        is_volatile = False
        if target_unit_price is not None and target_unit_price > 0:
            market_unit = float(target_unit_price)
            market_source = "цель"
        else:
            st = tier_stats.get(tk)
            active_ref = active_ceilings.get(tk)
            has_active_ref = active_ref is not None and active_ref > 0

            if st is not None and st["count"] >= 3.0:
                cnt = st["count"]
                vol = st["volatility"]
                if cnt < 4.0 and not has_active_ref and vol > 0.35:
                    continue
                if vol > 0.80:
                    if not has_active_ref:
                        continue
                    base_fair = st["p25"]
                    is_volatile = True
                elif vol > 0.60:
                    if not has_active_ref and cnt < 5.0:
                        continue
                    base_fair = st["p30"]
                    is_volatile = True
                elif vol > 0.35:
                    base_fair = st["p40"]
                    is_volatile = True
                else:
                    base_fair = st["p40"] if (cnt < 4.0 and not has_active_ref and vol > 0.20) else st["p50"]

                # Artifact low-roll conservatism (only when roll is actually low)
                if item.category == "artefact" and "stats_random" in additional:
                    if format_roll_pct(float(additional["stats_random"])) < 25:
                        base_fair = min(base_fair, st["p35"])

                if has_active_ref:
                    market_unit = min(base_fair, float(active_ref))
                    market_source = "⚠ рынок" if is_volatile else "рынок"
                else:
                    market_unit = base_fair
                    market_source = "⚠ история" if is_volatile else "история"
            elif has_active_ref and active_counts.get(tk, 0) >= 4:
                market_unit = float(active_ref)
                market_source = "лоты"
            else:
                continue

        net_sell_unit = market_unit * net_factor
        profit_unit = net_sell_unit - unit_buyout
        profit_total = profit_unit * amount
        profit_pct = (profit_unit / unit_buyout) * 100.0

        if profit_pct < min_profit_pct or profit_total < min_profit_total:
            continue

        start_time = lot.get("startTime", "")
        end_time = lot.get("endTime", "")
        lot_key = make_lot_key(item.item_id, lot)
        if lot_key in seen_lot_keys:
            continue
        seen_lot_keys.add(lot_key)

        lot_is_tiered = (
            item.category == "artefact"
            or tk != (0, 0)
            or has_nonzero_hist_tier
            or has_nonzero_lot_tier
        )
        ob_cnt = active_counts.get(tk, 0)
        s72 = (sales_72h_by_tier.get(tk, 0) if lot_is_tiered else sales_72h_total) if eff_history_known else None
        vol_val = tier_stats[tk].get("volatility") if tk in tier_stats else None
        rel_score, rel_label = compute_reliability_score(
            s72,
            ob_cnt,
            vol_val,
            market_source,
            is_watchlist=is_watchlist,
        )
        disc_pct = ((market_unit - unit_buyout) / market_unit) * 100.0 if market_unit > 0 else 0.0
        deals.append(
            DealResult(
                lot_key=lot_key,
                item_id=item.item_id,
                item_name=item.name_ru,
                display_name=format_item_variant(item.name_ru, additional),
                category_ru=item.category_ru,
                amount=amount,
                buyout_price=buyout,
                unit_buyout=unit_buyout,
                market_unit=market_unit,
                market_source=market_source,
                profit_unit=profit_unit,
                profit_total=profit_total,
                profit_pct=profit_pct,
                end_time_str=format_remaining_time(end_time, now_utc=now_utc),
                is_watchlist=is_watchlist,
                end_time_iso=end_time,
                volatile=is_volatile,
                is_common_artefact=is_common_art,
                tier=tk,
                category=item.category,
                item_color=item.color,
                sales_24h=sales_24h_total,
                sales_24h_tier=sales_24h_by_tier.get(tk, 0) if sales_24h_total is not None else None,
                sales_24h_capped=sales_24h_capped,
                is_tiered=lot_is_tiered,
                sales_72h=s72,
                order_book_count=ob_cnt,
                reliability_score=rel_score,
                reliability_label=rel_label,
                discount_pct=disc_pct,
                start_time_iso=start_time,
            )
        )

    return deals


def build_order_book(
    item_id: str,
    lots: list[dict],
    total_lots: int | None = None,
    *,
    only_tier: tuple[int, int] | None = None,
    selected_lot_key: str | None = None,
    market_unit: float | None = None,
    market_source: str = "",
    history_prices: list[dict] | None = None,
    commission_pct: float = 5.0,
    now_utc: datetime | None = None,
    include_bid_only: bool = False,
) -> tuple[list[OrderBookEntry], OrderBookSummary]:
    """Build sorted sell-side order book entries and summary metrics from active lots."""
    active_buyout_lots: list[dict] = []
    active_bid_only_lots: list[dict] = []
    bid_only_count = 0

    for lot in lots:
        if not isinstance(lot, dict):
            continue
        end_time = lot.get("endTime", "")
        if format_remaining_time(end_time, now_utc=now_utc) == "истёк":
            continue
        buyout = int(lot.get("buyoutPrice") or 0)
        if buyout <= 0:
            bid_only_count += 1
            active_bid_only_lots.append(lot)
            continue
        active_buyout_lots.append(lot)

    buyout_lots_all = len(active_buyout_lots)
    if only_tier is not None:
        shown_raw = [lt for lt in active_buyout_lots if _tier_key(lt.get("additional")) == only_tier]
        shown_bid_raw = [lt for lt in active_bid_only_lots if _tier_key(lt.get("additional")) == only_tier]
    else:
        shown_raw = list(active_buyout_lots)
        shown_bid_raw = list(active_bid_only_lots)

    shown_raw.sort(
        key=lambda lt: (
            int(lt.get("buyoutPrice") or 0) / max(1, int(lt.get("amount") or 1)),
            int(lt.get("buyoutPrice") or 0),
            lt.get("endTime") or "",
        )
    )

    ceilings = _compute_active_ceiling(active_buyout_lots)
    ref_tier: tuple[int, int] | None = only_tier
    if ref_tier is None and shown_raw:
        shown_tiers = {_tier_key(lt.get("additional")) for lt in shown_raw}
        if len(shown_tiers) == 1:
            ref_tier = next(iter(shown_tiers))

    active_ceiling = ceilings.get(ref_tier) if ref_tier is not None else None

    eff_market_unit: float | None = None
    eff_market_source = ""
    if market_unit is not None and market_unit > 0:
        eff_market_unit = float(market_unit)
        eff_market_source = market_source
    elif ref_tier is not None:
        tier_stats = compute_market_stats(history_prices or [], now_utc=now_utc)
        st = tier_stats.get(ref_tier)
        if st is not None:
            base = float(st["p50"])
            if active_ceiling is not None and active_ceiling > 0:
                eff_market_unit = min(base, float(active_ceiling))
                eff_market_source = "рынок"
            else:
                eff_market_unit = base
                eff_market_source = "история"
        elif active_ceiling is not None and active_ceiling > 0:
            eff_market_unit = float(active_ceiling)
            eff_market_source = "лоты"

    total_shown_units = sum(max(1, int(lt.get("amount") or 1)) for lt in shown_raw)
    net_factor = 1.0 - max(0.0, min(50.0, commission_pct)) / 100.0

    entries: list[OrderBookEntry] = []
    cum_amount = 0
    for rank, lot in enumerate(shown_raw, start=1):
        amount = max(1, int(lot.get("amount") or 1))
        buyout = int(lot.get("buyoutPrice") or 0)
        unit_buyout = buyout / amount
        cum_amount += amount
        additional = lot.get("additional") or {}
        tk = _tier_key(additional)
        end_time = lot.get("endTime", "")
        end_time_str = format_remaining_time(end_time, now_utc=now_utc)
        lot_key = make_lot_key(item_id, lot)
        diff_pct = (
            ((unit_buyout - eff_market_unit) / eff_market_unit) * 100.0
            if eff_market_unit is not None and eff_market_unit > 0
            else None
        )
        is_profitable = bool(
            eff_market_unit is not None
            and eff_market_unit > 0
            and (eff_market_unit * net_factor - unit_buyout) > 0
        )
        entries.append(
            OrderBookEntry(
                rank=rank,
                lot_key=lot_key,
                amount=amount,
                cum_amount=cum_amount,
                buyout_price=buyout,
                unit_buyout=unit_buyout,
                start_price=int(lot.get("startPrice") or 0),
                current_price=int(lot.get("currentPrice") or 0),
                tier=tk,
                variant_str=format_item_variant("", additional).strip(),
                end_time_iso=end_time,
                end_time_str=end_time_str,
                diff_market_pct=diff_pct,
                is_selected=(selected_lot_key is not None and lot_key == selected_lot_key),
                is_profitable=is_profitable,
                depth_ratio=(cum_amount / total_shown_units) if total_shown_units > 0 else 0.0,
            )
        )

    min_unit = entries[0].unit_buyout if entries else None
    second_unit = entries[1].unit_buyout if len(entries) >= 2 else None
    spread_to_second_pct = (
        ((second_unit - min_unit) / min_unit) * 100.0
        if min_unit is not None and second_unit is not None and min_unit > 0
        else None
    )

    if include_bid_only and shown_bid_raw:
        shown_bid_raw.sort(
            key=lambda lt: (
                max(int(lt.get("currentPrice") or 0), int(lt.get("startPrice") or 0))
                / max(1, int(lt.get("amount") or 1)),
                max(int(lt.get("currentPrice") or 0), int(lt.get("startPrice") or 0)),
                lt.get("endTime") or "",
            )
        )
        next_rank = len(entries) + 1
        for offset_rank, lot in enumerate(shown_bid_raw):
            amount = max(1, int(lot.get("amount") or 1))
            additional = lot.get("additional") or {}
            tk = _tier_key(additional)
            end_time = lot.get("endTime", "")
            end_time_str = format_remaining_time(end_time, now_utc=now_utc)
            lot_key = make_lot_key(item_id, lot)
            entries.append(
                OrderBookEntry(
                    rank=next_rank + offset_rank,
                    lot_key=lot_key,
                    amount=amount,
                    cum_amount=total_shown_units,
                    buyout_price=0,
                    unit_buyout=0.0,
                    start_price=int(lot.get("startPrice") or 0),
                    current_price=int(lot.get("currentPrice") or 0),
                    tier=tk,
                    variant_str=format_item_variant("", additional).strip(),
                    end_time_iso=end_time,
                    end_time_str=end_time_str,
                    diff_market_pct=None,
                    is_selected=(selected_lot_key is not None and lot_key == selected_lot_key),
                    is_profitable=False,
                    depth_ratio=0.0,
                    is_bid_only=True,
                )
            )

    summary = OrderBookSummary(
        total_lots=max(int(total_lots) if total_lots is not None else len(lots), len(lots)),
        buyout_lots_all=buyout_lots_all,
        bid_only_lots=bid_only_count,
        shown_lots=len(entries),
        shown_units=total_shown_units,
        min_unit=min_unit,
        second_unit=second_unit,
        spread_to_second_pct=spread_to_second_pct,
        active_ceiling=active_ceiling,
        market_unit=eff_market_unit,
        market_source=eff_market_source,
    )
    return entries, summary


TIMEFRAME_HOURS: dict[str, int | None] = {
    "24h": 24,
    "7d": 168,
    "30d": 720,
    "90d": 2160,
    "365d": 8760,
    "all": None,
}


def format_tier_label(tier: tuple[int, int], is_artefact: bool = False) -> str:
    """Format a (qlt, upgrade_level) tier tuple into a concise Russian label."""
    qlt, lvl = int(tier[0]), int(tier[1])
    parts: list[str] = []
    if is_artefact or qlt > 0:
        parts.append(QUALITY_NAMES.get(qlt, f"Q{qlt}"))
    if lvl > 0:
        parts.append(f"+{lvl}")
    return ", ".join(parts) if parts else "Базовый"


def format_local_datetime(ts_str: str | None) -> str:
    """Format an ISO timestamp into local date/time string."""
    dt = _parse_iso_dt(ts_str)
    if dt is None:
        return "—"
    local_dt = dt.astimezone()
    cur_year = datetime.now().astimezone().year
    fmt = "%d.%m %H:%M" if local_dt.year == cur_year else "%d.%m.%y %H:%M"
    return local_dt.strftime(fmt)


def format_compact_price(val: float) -> str:
    """Format price compactly for chart axes (e.g. 1.5M, 250k, 850)."""
    av = abs(val)
    if av >= 1_000_000:
        s = f"{val / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{s}M"
    if av >= 1_000:
        s = f"{val / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{s}k"
    return str(round(val))


@dataclass(slots=True)
class SaleRecord:
    time_iso: str
    dt_utc: datetime | None
    local_time_str: str
    time_ago: str
    price: int
    amount: int
    unit_price: float
    tier: tuple[int, int]
    variant_str: str
    diff_median_pct: float | None = None


@dataclass(slots=True)
class TierSummaryRow:
    tier: tuple[int, int]
    tier_label: str
    active_lots: int
    active_units: int
    bid_only_lots: int
    min_buyout_unit: float | None
    median_unit: float | None
    p25_unit: float | None
    p75_unit: float | None
    min_sale_unit: float | None
    max_sale_unit: float | None
    sales_24h: int
    sales_7d: int
    sales_total: int
    volatility_pct: float | None


@dataclass(slots=True)
class MarketCardSummary:
    median_unit: float | None
    sales_24h: int
    sales_total: int
    sparkline: tuple[float, ...]
    cached_ts: float


@dataclass(slots=True)
class ItemAnalytics:
    filtered_sales: list[SaleRecord]
    min_sale: float | None
    median_sale: float | None
    mean_sale: float | None
    max_sale: float | None
    p25_sale: float | None
    p75_sale: float | None
    volatility_pct: float | None
    sales_24h: int
    sales_7d: int
    sales_30d: int
    sales_total: int
    units_sold_period: int
    tier_rows: list[TierSummaryRow]
    has_artefact_qualities: bool
    has_upgrades: bool


def _compute_unit_stats(unit_prices: list[float]) -> tuple[float | None, float | None, float | None, float | None]:
    """Return (median, p25, p75, volatility_pct) using anomaly cleaning for >=4 points."""
    if not unit_prices:
        return None, None, None, None
    clean = _clean_anomalies(unit_prices) if len(unit_prices) >= 4 else sorted(unit_prices)
    if not clean:
        clean = sorted(unit_prices)
    p25 = _percentile(clean, 0.25)
    p50 = _percentile(clean, 0.50)
    p75 = _percentile(clean, 0.75)
    vol_pct = ((p75 - p25) / p50) * 100.0 if (p50 > 0 and len(clean) >= 2) else None
    return p50, p25, p75, vol_pct


def analyze_item_market(
    lots: list[dict],
    history_prices: list[dict],
    *,
    timeframe: str = "all",
    only_tier: tuple[int, int] | None = None,
    allowed_qualities: set[int] | list[int] | tuple[int, ...] | None = None,
    min_upgrade: int = MIN_UPGRADE_LEVEL,
    max_upgrade: int = MAX_UPGRADE_LEVEL,
    item: ItemInfo | None = None,
    now_utc: datetime | None = None,
) -> ItemAnalytics:
    """Compute comprehensive per-item sales analytics, tier breakdown, and filtered history."""
    now_dt = now_utc or datetime.now(timezone.utc)
    cutoff_24h = now_dt - timedelta(hours=24)
    cutoff_7d = now_dt - timedelta(days=7)
    cutoff_30d = now_dt - timedelta(days=30)

    is_artefact = item is not None and item.category == "artefact"
    parsed_sales: list[SaleRecord] = []
    any_has_qlt = False
    any_has_upg = False

    for entry in history_prices:
        if not isinstance(entry, dict):
            continue
        raw_price = entry.get("price")
        if raw_price is None or int(raw_price) <= 0:
            continue
        price = int(raw_price)
        amount = max(1, int(entry.get("amount") or 1))
        unit_price = price / amount
        additional = entry.get("additional") or {}
        tk = _tier_key(additional)
        if tk[0] > 0:
            any_has_qlt = True
        if tk[1] > 0:
            any_has_upg = True
        time_iso = str(entry.get("time") or "")
        dt_utc = _parse_iso_dt(time_iso)
        parsed_sales.append(
            SaleRecord(
                time_iso=time_iso,
                dt_utc=dt_utc,
                local_time_str=format_local_datetime(time_iso),
                time_ago=format_time_ago(time_iso, now_utc=now_dt),
                price=price,
                amount=amount,
                unit_price=unit_price,
                tier=tk,
                variant_str=format_item_variant("", additional).strip(),
                diff_median_pct=None,
            )
        )

    # Group active non-expired lots by tier
    lots_by_tier_buyout: dict[tuple[int, int], list[tuple[int, float]]] = {}
    lots_by_tier_bid: dict[tuple[int, int], int] = {}
    for lot in lots:
        if not isinstance(lot, dict):
            continue
        end_time = lot.get("endTime", "")
        if format_remaining_time(end_time, now_utc=now_dt) == "истёк":
            continue
        tk = _tier_key(lot.get("additional"))
        if tk[0] > 0:
            any_has_qlt = True
        if tk[1] > 0:
            any_has_upg = True
        buyout = int(lot.get("buyoutPrice") or 0)
        if buyout <= 0:
            lots_by_tier_bid[tk] = lots_by_tier_bid.get(tk, 0) + 1
        else:
            amt = max(1, int(lot.get("amount") or 1))
            lots_by_tier_buyout.setdefault(tk, []).append((amt, buyout / amt))

    sales_by_tier: dict[tuple[int, int], list[SaleRecord]] = {}
    for rec in parsed_sales:
        sales_by_tier.setdefault(rec.tier, []).append(rec)

    all_tiers = sorted(set(lots_by_tier_buyout.keys()) | set(lots_by_tier_bid.keys()) | set(sales_by_tier.keys()))
    tier_rows: list[TierSummaryRow] = []
    for tk in all_tiers:
        b_list = lots_by_tier_buyout.get(tk, [])
        bid_cnt = lots_by_tier_bid.get(tk, 0)
        t_sales = sales_by_tier.get(tk, [])
        t_units = [s.unit_price for s in t_sales]
        med, p25, p75, vol_pct = _compute_unit_stats(t_units)
        s24 = sum(1 for s in t_sales if s.dt_utc is not None and s.dt_utc >= cutoff_24h)
        s7d = sum(1 for s in t_sales if s.dt_utc is not None and s.dt_utc >= cutoff_7d)
        tier_rows.append(
            TierSummaryRow(
                tier=tk,
                tier_label=format_tier_label(tk, is_artefact=is_artefact or any_has_qlt),
                active_lots=len(b_list),
                active_units=sum(amt for amt, _ in b_list),
                bid_only_lots=bid_cnt,
                min_buyout_unit=min((u for _, u in b_list), default=None),
                median_unit=med,
                p25_unit=p25,
                p75_unit=p75,
                min_sale_unit=min(t_units) if t_units else None,
                max_sale_unit=max(t_units) if t_units else None,
                sales_24h=s24,
                sales_7d=s7d,
                sales_total=len(t_sales),
                volatility_pct=vol_pct,
            )
        )

    # Filter sales by tier / quality / enhancement
    allowed_set = set(allowed_qualities) if allowed_qualities is not None else None
    apply_quality_filter = (is_artefact or any_has_qlt) and allowed_set is not None

    tier_filtered: list[SaleRecord] = []
    for rec in parsed_sales:
        if only_tier is not None:
            if rec.tier != only_tier:
                continue
        else:
            if apply_quality_filter and rec.tier[0] not in allowed_set:  # type: ignore[operator]
                continue
            if rec.tier[1] < min_upgrade or rec.tier[1] > max_upgrade:
                continue
        tier_filtered.append(rec)

    sales_24h = sum(1 for s in tier_filtered if s.dt_utc is not None and s.dt_utc >= cutoff_24h)
    sales_7d = sum(1 for s in tier_filtered if s.dt_utc is not None and s.dt_utc >= cutoff_7d)
    sales_30d = sum(1 for s in tier_filtered if s.dt_utc is not None and s.dt_utc >= cutoff_30d)
    sales_total = len(tier_filtered)

    hours = TIMEFRAME_HOURS.get(timeframe)
    if hours is not None:
        cutoff_tf = now_dt - timedelta(hours=hours)
        period_sales = [s for s in tier_filtered if s.dt_utc is not None and s.dt_utc >= cutoff_tf]
    else:
        period_sales = list(tier_filtered)

    period_units = [s.unit_price for s in period_sales]
    med_p, p25_p, p75_p, vol_p = _compute_unit_stats(period_units)
    min_p = min(period_units) if period_units else None
    max_p = max(period_units) if period_units else None
    mean_p = (sum(period_units) / len(period_units)) if period_units else None
    units_sold_period = sum(s.amount for s in period_sales)

    if med_p is not None and med_p > 0:
        for s in period_sales:
            s.diff_median_pct = ((s.unit_price - med_p) / med_p) * 100.0

    period_sales.sort(
        key=lambda s: (s.dt_utc is not None, s.dt_utc.timestamp() if s.dt_utc is not None else 0.0),
        reverse=True,
    )

    return ItemAnalytics(
        filtered_sales=period_sales,
        min_sale=min_p,
        median_sale=med_p,
        mean_sale=mean_p,
        max_sale=max_p,
        p25_sale=p25_p,
        p75_sale=p75_p,
        volatility_pct=vol_p,
        sales_24h=sales_24h,
        sales_7d=sales_7d,
        sales_30d=sales_30d,
        sales_total=sales_total,
        units_sold_period=units_sold_period,
        tier_rows=tier_rows,
        has_artefact_qualities=is_artefact or any_has_qlt,
        has_upgrades=any_has_upg,
    )


def _compact_history_prices(prices: list[dict]) -> tuple[list[dict], bool]:
    """Strip unused heavy fields from history entries; return (compacted, changed)."""
    compacted: list[dict] = []
    changed = False
    for entry in prices:
        if not isinstance(entry, dict):
            continue
        item: dict = {}
        if "amount" in entry:
            item["amount"] = entry["amount"]
        if "price" in entry:
            item["price"] = entry["price"]
        if "time" in entry:
            item["time"] = entry["time"]
        raw_add = entry.get("additional")
        if isinstance(raw_add, dict) and raw_add:
            slim_add = {k: raw_add[k] for k in _HISTORY_ADDITIONAL_KEYS if k in raw_add}
            if len(slim_add) != len(raw_add):
                changed = True
            if slim_add:
                item["additional"] = slim_add
        elif "additional" in entry and entry["additional"] == {}:
            changed = True
        if len(entry) != len(item):
            changed = True
        compacted.append(item)
    return compacted, changed


def _history_entry_sig(entry: dict) -> tuple:
    add = entry.get("additional") or {}
    qlt = int(add.get("qlt") or 0)
    ptn = int(add.get("ptn") or add.get("upgrade_level") or 0)
    sr = round(float(add["stats_random"]), 4) if "stats_random" in add else None
    return (
        str(entry.get("time") or ""),
        int(entry.get("price") or 0),
        max(1, int(entry.get("amount") or 1)),
        qlt,
        ptn,
        sr,
    )


def merge_history_prices(
    existing: list[dict],
    incoming: list[dict],
    *,
    max_entries: int = 4000,
) -> list[dict]:
    """Merge history batches using multiset union (deduping overlaps, keeping same-second sales)."""
    from collections import Counter

    slim_ex, _ = _compact_history_prices(existing)
    slim_in, _ = _compact_history_prices(incoming)

    ex_counts: Counter[tuple] = Counter()
    in_counts: Counter[tuple] = Counter()
    merged: list[dict] = []

    for e in slim_ex:
        sig = _history_entry_sig(e)
        ex_counts[sig] += 1
        merged.append(e)

    for e in slim_in:
        sig = _history_entry_sig(e)
        in_counts[sig] += 1
        if in_counts[sig] > ex_counts[sig]:
            merged.append(e)

    def _sort_key(e: dict) -> tuple[bool, float]:
        dt = _parse_iso_dt(e.get("time"))
        return (dt is not None, dt.timestamp() if dt is not None else 0.0)

    merged.sort(key=_sort_key, reverse=True)

    if len(merged) > max_entries:
        keep_newest = min(1000, max_entries // 2)
        head = merged[:keep_newest]
        tail = merged[keep_newest:]
        slots = max_entries - keep_newest
        if slots <= 1:
            sampled_tail = [tail[-1]] if tail else []
        else:
            n_tail = len(tail)
            indices = sorted({round(i * (n_tail - 1) / (slots - 1)) for i in range(slots)})
            sampled_tail = [tail[idx] for idx in indices]
        merged = head + sampled_tail

    return merged


class DiskCache:
    """Thread-safe persistent v2 cache namespaced by (mode, region, item_id)."""

    SCHEMA_VERSION = 2
    NON_AUCTION_SCHEMA = 2

    def __init__(
        self,
        history_path: str | Path,
        dead_path: str | Path,
        history_ttl_sec: int = 14400,
        dead_ttl_sec: int = 7200,
        non_auction_path: str | Path | None = None,
        history_prune_age_sec: int = 30 * 86400,
    ) -> None:
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.history_path = Path(history_path)
        self.dead_path = Path(dead_path)
        self.non_auction_path = (
            Path(non_auction_path) if non_auction_path is not None else self.dead_path.parent / "non_auction.json"
        )
        self.history_ttl_sec = history_ttl_sec
        self.dead_ttl_sec = dead_ttl_sec
        self.history_prune_age_sec = history_prune_age_sec
        self._history_dirty = False
        self._dead_dirty = False
        self._na_dirty = False
        self._history_version: int = 0
        self._summary_cache: dict[str, tuple[int, tuple[float | None, int, float]]] = {}
        self._card_summary_cache: dict[str, tuple[int, int, MarketCardSummary]] = {}

        self._history: dict[str, dict] = self._load_v2_entries(self.history_path)
        if self._history:
            self._history_version = 1
        for rec in self._history.values():
            if isinstance(rec, dict) and isinstance(rec.get("prices"), list):
                slim, shrunk = _compact_history_prices(rec["prices"])
                if shrunk:
                    rec["prices"] = slim
                    self._history_dirty = True

        self._dead: dict[str, float] = self._load_v2_entries(self.dead_path)
        self._excluded, self._tradable, na_migrated = self._load_non_auction(self.non_auction_path)
        if na_migrated:
            self._na_dirty = True
        self._backfill_tradable_from_history()

    def _backfill_tradable_from_history(self) -> None:
        """Mark items with non-stale prod history as verified tradable with zero API calls."""
        now_utc = datetime.now(timezone.utc)
        now_ts = time.time()
        with self._lock:
            for key, rec in self._history.items():
                if not key.startswith("prod:") or not isinstance(rec, dict):
                    continue
                parts = key.split(":", 2)
                if len(parts) != 3:
                    continue
                _, region, item_id = parts
                na_key = self._na_key(item_id, region)
                if na_key in self._tradable or na_key in self._excluded:
                    continue
                prices = rec.get("prices") or []
                if not prices:
                    continue
                stale, _ = is_history_stale_or_empty(prices, max_age_days=90, now_utc=now_utc)
                if not stale:
                    try:
                        ts_val = float(rec.get("ts") or now_ts)
                    except (TypeError, ValueError):
                        ts_val = now_ts
                    self._tradable[na_key] = ts_val
                    self._na_dirty = True

    @classmethod
    def _load_non_auction(cls, path: Path) -> tuple[dict[str, str], dict[str, float], bool]:
        if not path.exists():
            return {}, {}, False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}, {}, False
            schema = data.get("_schema")
            excl = data.get("excluded")
            trad = data.get("tradable")
            excl_d = excl if isinstance(excl, dict) else {}
            trad_d = trad if isinstance(trad, dict) else {}
            if schema == cls.NON_AUCTION_SCHEMA:
                return excl_d, trad_d, False
            if schema == 1:
                migrated_excl = {
                    (k if ":" in k else f"ru:{k}"): v for k, v in excl_d.items()
                }
                migrated_trad = {
                    (k if ":" in k else f"ru:{k}"): v for k, v in trad_d.items()
                }
                return migrated_excl, migrated_trad, True
        except Exception:
            pass
        return {}, {}, False

    @classmethod
    def _load_v2_entries(cls, path: Path) -> dict:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("_schema") == cls.SCHEMA_VERSION:
                entries = data.get("entries")
                return entries if isinstance(entries, dict) else {}
            return {}
        except Exception:
            return {}

    @staticmethod
    def _key(item_id: str, mode: str = "prod", region: str = "ru") -> str:
        return f"{mode}:{region.lower()}:{item_id}"

    @staticmethod
    def _na_key(item_id: str, region: str = "ru") -> str:
        return f"{region.lower()}:{item_id}"

    def get_history(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
        now: float | None = None,
    ) -> list[dict] | None:
        ts_now = now if now is not None else time.time()
        key = self._key(item_id, mode, region)
        with self._lock:
            rec = self._history.get(key)
            if not rec:
                return None
            if ts_now - float(rec.get("ts", 0.0)) > self.history_ttl_sec:
                return None
            return rec.get("prices", [])

    def get_history_any_age(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
    ) -> list[dict]:
        key = self._key(item_id, mode, region)
        with self._lock:
            rec = self._history.get(key)
            return list(rec.get("prices", [])) if rec else []

    def get_history_ts(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
    ) -> float | None:
        key = self._key(item_id, mode, region)
        with self._lock:
            rec = self._history.get(key)
            if not rec or "ts" not in rec:
                return None
            try:
                return float(rec["ts"])
            except (TypeError, ValueError):
                return None

    def is_history_sampled(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
    ) -> bool:
        key = self._key(item_id, mode, region)
        with self._lock:
            rec = self._history.get(key)
            return bool(rec.get("sampled", False)) if isinstance(rec, dict) else False

    @property
    def history_version(self) -> int:
        with self._lock:
            return self._history_version

    def get_history_summary_map(
        self,
        mode: str = "prod",
        region: str = "ru",
    ) -> dict[str, tuple[float | None, int, float]]:
        """Return {item_id: (median_unit_or_None, valid_sales_count, cached_ts)} for a namespace."""
        prefix = f"{mode}:{region.lower()}:"
        plen = len(prefix)
        out: dict[str, tuple[float | None, int, float]] = {}
        to_compute: list[tuple[str, str, dict]] = []
        with self._lock:
            for k, rec in self._history.items():
                if not k.startswith(prefix) or not isinstance(rec, dict):
                    continue
                item_id = k[plen:]
                cached = self._summary_cache.get(k)
                if cached is not None and cached[0] == id(rec):
                    out[item_id] = cached[1]
                else:
                    to_compute.append((k, item_id, rec))

        computed: list[tuple[str, int, tuple[float | None, int, float]]] = []
        for full_key, item_id, rec in to_compute:
            prices = rec.get("prices") or []
            units: list[float] = []
            for e in prices:
                if not isinstance(e, dict):
                    continue
                pr = e.get("price")
                if pr is None or int(pr) <= 0:
                    continue
                amt = max(1, int(e.get("amount") or 1))
                units.append(float(pr) / amt)
            med: float | None = float(statistics.median(units)) if units else None
            try:
                ts_val = float(rec.get("ts") or 0.0)
            except (TypeError, ValueError):
                ts_val = 0.0
            summary = (med, len(units), ts_val)
            out[item_id] = summary
            computed.append((full_key, id(rec), summary))

        if computed:
            with self._lock:
                for full_key, rec_id, summary in computed:
                    cur = self._history.get(full_key)
                    if id(cur) == rec_id:
                        self._summary_cache[full_key] = (rec_id, summary)
        return out

    @staticmethod
    def _build_market_card_summary(rec: dict, now_ts: float) -> MarketCardSummary:
        prices = rec.get("prices") or []
        cutoff_24h = now_ts - 86400.0
        cutoff_7d = now_ts - 7.0 * 86400.0

        all_units: list[float] = []
        timed_all: list[tuple[float, float]] = []
        timed_7d: list[tuple[float, float]] = []
        sales_24h = 0

        for e in prices:
            if not isinstance(e, dict):
                continue
            pr = e.get("price")
            if pr is None or int(pr) <= 0:
                continue
            amt = max(1, int(e.get("amount") or 1))
            unit = float(pr) / amt
            all_units.append(unit)
            dt = _parse_iso_dt(e.get("time"))
            if dt is not None:
                ts = dt.timestamp()
                timed_all.append((ts, unit))
                if ts >= cutoff_7d:
                    timed_7d.append((ts, unit))
                    if ts >= cutoff_24h:
                        sales_24h += 1

        sales_total = len(all_units)
        med_source = [u for _, u in timed_7d] if timed_7d else all_units
        med: float | None = None
        if med_source:
            if len(med_source) >= 4:
                cleaned = _clean_anomalies(med_source)
                med = float(statistics.median(cleaned)) if cleaned else float(statistics.median(med_source))
            else:
                med = float(statistics.median(med_source))

        spark_src = timed_7d if len(timed_7d) >= 2 else timed_all
        sparkline: tuple[float, ...] = ()
        if len(spark_src) >= 2:
            spark_src.sort(key=lambda pair: pair[0])
            if len(spark_src) >= 5:
                clean_vals = _clean_anomalies([u for _, u in spark_src])
                if clean_vals:
                    lo_bound, hi_bound = clean_vals[0], clean_vals[-1]
                    clipped = [(ts, u) for ts, u in spark_src if lo_bound <= u <= hi_bound]
                    if len(clipped) >= 2:
                        spark_src = clipped

            t_min = spark_src[0][0]
            t_max = spark_src[-1][0]
            n_bins = min(24, len(spark_src))
            binned: list[float] = []
            if t_max > t_min and n_bins >= 2:
                span = t_max - t_min
                buckets: list[list[float]] = [[] for _ in range(n_bins)]
                for ts, u in spark_src:
                    idx = min(n_bins - 1, max(0, int(((ts - t_min) / span) * n_bins)))
                    buckets[idx].append(u)
                for b in buckets:
                    if b:
                        binned.append(float(statistics.median(b)))
            else:
                binned = [u for _, u in spark_src[-24:]]

            if len(binned) >= 2:
                b_min = min(binned)
                b_max = max(binned)
                if b_max > b_min:
                    rng = b_max - b_min
                    sparkline = tuple(round((v - b_min) / rng, 4) for v in binned)
                else:
                    sparkline = (0.5,) * len(binned)

        try:
            ts_val = float(rec.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts_val = 0.0
        return MarketCardSummary(
            median_unit=med,
            sales_24h=sales_24h,
            sales_total=sales_total,
            sparkline=sparkline,
            cached_ts=ts_val,
        )

    def get_market_card_summaries(
        self,
        mode: str = "prod",
        region: str = "ru",
        now_utc: datetime | None = None,
    ) -> dict[str, MarketCardSummary]:
        """Return {item_id: MarketCardSummary} with 7d median, 24h sales, and 7d sparkline."""
        use_cache = now_utc is None
        now_ts = (now_utc or datetime.now(timezone.utc)).timestamp()
        time_bucket = int(now_ts // 300)
        prefix = f"{mode}:{region.lower()}:"
        plen = len(prefix)
        out: dict[str, MarketCardSummary] = {}
        to_compute: list[tuple[str, str, dict]] = []

        with self._lock:
            for k, rec in self._history.items():
                if not k.startswith(prefix) or not isinstance(rec, dict):
                    continue
                item_id = k[plen:]
                if use_cache:
                    cached = self._card_summary_cache.get(k)
                    if cached is not None and cached[0] == id(rec) and cached[1] == time_bucket:
                        out[item_id] = cached[2]
                        continue
                to_compute.append((k, item_id, rec))

        computed: list[tuple[str, int, MarketCardSummary]] = []
        for full_key, item_id, rec in to_compute:
            summary = self._build_market_card_summary(rec, now_ts)
            out[item_id] = summary
            if use_cache:
                computed.append((full_key, id(rec), summary))

        if use_cache and computed:
            with self._lock:
                for full_key, rec_id, summary in computed:
                    cur = self._history.get(full_key)
                    if id(cur) == rec_id:
                        self._card_summary_cache[full_key] = (rec_id, time_bucket, summary)
        return out

    def set_history(
        self,
        item_id: str,
        prices: list[dict],
        mode: str = "prod",
        region: str = "ru",
        now: float | None = None,
        *,
        merge: bool = False,
        total: int | None = None,
        sampled: bool | None = None,
    ) -> None:
        ts_now = now if now is not None else time.time()
        key = self._key(item_id, mode, region)
        with self._lock:
            old_rec = self._history.get(key) if merge else None
            if merge and isinstance(old_rec, dict):
                final_prices = merge_history_prices(old_rec.get("prices") or [], prices)
                eff_total = total if total is not None else old_rec.get("total")
                if sampled is None:
                    eff_sampled = bool(old_rec.get("sampled", False))
                else:
                    eff_sampled = bool(sampled) or bool(old_rec.get("sampled", False))
            else:
                final_prices, _ = _compact_history_prices(prices)
                eff_total = total
                eff_sampled = bool(sampled) if sampled is not None else False
            rec: dict = {"ts": ts_now, "prices": final_prices}
            if eff_total is not None:
                rec["total"] = int(eff_total)
            if eff_sampled:
                rec["sampled"] = True
            self._history[key] = rec
            self._history_dirty = True
            self._history_version += 1
            self._summary_cache.pop(key, None)
            self._card_summary_cache.pop(key, None)
            if mode == "prod" and final_prices:
                stale, _ = is_history_stale_or_empty(final_prices, max_age_days=90)
                if not stale:
                    na_key = self._na_key(item_id, region)
                    self._tradable[na_key] = ts_now
                    self._excluded.pop(na_key, None)
                    self._na_dirty = True

    def get_history_meta(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
        now_utc: datetime | None = None,
    ) -> dict:
        key = self._key(item_id, mode, region)
        with self._lock:
            rec = self._history.get(key)
            if not isinstance(rec, dict):
                return {
                    "ts": None,
                    "total": None,
                    "sampled": False,
                    "count": 0,
                    "oldest_dt": None,
                    "newest_dt": None,
                    "covered_days": 0.0,
                }
            prices = list(rec.get("prices") or [])
            ts_val = float(rec["ts"]) if "ts" in rec and rec["ts"] is not None else None
            total_val = int(rec["total"]) if rec.get("total") is not None else None
            sampled_val = bool(rec.get("sampled", False))

        dts = [dt for e in prices if (dt := _parse_iso_dt(e.get("time"))) is not None]
        oldest_dt = min(dts) if dts else None
        newest_dt = max(dts) if dts else None
        now_dt = now_utc or datetime.now(timezone.utc)
        covered_days = (now_dt - oldest_dt).total_seconds() / 86400.0 if oldest_dt is not None else 0.0
        return {
            "ts": ts_val,
            "total": total_val,
            "sampled": sampled_val,
            "count": len(prices),
            "oldest_dt": oldest_dt,
            "newest_dt": newest_dt,
            "covered_days": max(0.0, covered_days),
        }

    def is_dead(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
        now: float | None = None,
    ) -> bool:
        ts_now = now if now is not None else time.time()
        key = self._key(item_id, mode, region)
        with self._lock:
            ts = self._dead.get(key)
            if ts is None:
                return False
            if ts_now - float(ts) > self.dead_ttl_sec:
                del self._dead[key]
                self._dead_dirty = True
                return False
            return True

    def mark_dead(
        self,
        item_id: str,
        mode: str = "prod",
        region: str = "ru",
        now: float | None = None,
    ) -> None:
        ts_now = now if now is not None else time.time()
        key = self._key(item_id, mode, region)
        with self._lock:
            self._dead[key] = ts_now
            self._dead_dirty = True

    def unmark_dead(self, item_id: str, mode: str = "prod", region: str = "ru") -> None:
        key = self._key(item_id, mode, region)
        with self._lock:
            if key in self._dead:
                del self._dead[key]
                self._dead_dirty = True

    def clear_dead(self) -> int:
        with self._lock:
            count = len(self._dead)
            self._dead.clear()
            self._dead_dirty = True
            return count

    def get_excluded_ids(self, region: str = "ru") -> set[str]:
        prefix = f"{region.lower()}:"
        plen = len(prefix)
        with self._lock:
            return {k[plen:] for k in self._excluded if k.startswith(prefix)}

    def get_tradable_ids(self, region: str = "ru") -> set[str]:
        prefix = f"{region.lower()}:"
        plen = len(prefix)
        with self._lock:
            return {k[plen:] for k in self._tradable if k.startswith(prefix)}

    def is_excluded(self, item_id: str, region: str = "ru") -> bool:
        key = self._na_key(item_id, region)
        with self._lock:
            return key in self._excluded

    def is_verified_tradable(self, item_id: str, region: str = "ru") -> bool:
        key = self._na_key(item_id, region)
        with self._lock:
            return key in self._tradable

    def mark_excluded(self, item_id: str, reason: str = "non_auction", region: str = "ru") -> None:
        na_key = self._na_key(item_id, region)
        dead_suffix = f":{region.lower()}:{item_id}"
        with self._lock:
            self._excluded[na_key] = reason
            self._tradable.pop(na_key, None)
            self._na_dirty = True
            removed_dead = [dk for dk in self._dead if dk.endswith(dead_suffix)]
            if removed_dead:
                for dk in removed_dead:
                    del self._dead[dk]
                self._dead_dirty = True

    def mark_tradable(self, item_id: str, now: float | None = None, region: str = "ru") -> None:
        ts_now = now if now is not None else time.time()
        na_key = self._na_key(item_id, region)
        with self._lock:
            self._tradable[na_key] = ts_now
            self._excluded.pop(na_key, None)
            self._na_dirty = True

    def clear_excluded(self, region: str | None = None) -> int:
        with self._lock:
            if region is None:
                count = len(self._excluded)
                self._excluded.clear()
            else:
                prefix = f"{region.lower()}:"
                keys = [k for k in self._excluded if k.startswith(prefix)]
                count = len(keys)
                for k in keys:
                    del self._excluded[k]
            if count > 0:
                self._na_dirty = True
            return count

    def save(self, force: bool = False) -> None:
        with self._write_lock:
            hist_payload = None
            dead_payload = None
            na_payload = None
            with self._lock:
                if self.history_prune_age_sec > 0 and self._history:
                    cutoff_ts = time.time() - self.history_prune_age_sec
                    stale_keys = []
                    for hk, rec in self._history.items():
                        if isinstance(rec, dict):
                            try:
                                rts = float(rec.get("ts") or 0.0)
                            except (TypeError, ValueError):
                                rts = 0.0
                            if 1_000_000_000.0 < rts < cutoff_ts:
                                stale_keys.append(hk)
                    if stale_keys:
                        for sk in stale_keys:
                            self._history.pop(sk, None)
                            self._summary_cache.pop(sk, None)
                            self._card_summary_cache.pop(sk, None)
                        self._history_dirty = True
                        self._history_version += 1
                if force or self._history_dirty:
                    hist_payload = {"_schema": self.SCHEMA_VERSION, "entries": dict(self._history)}
                    self._history_dirty = False
                if force or self._dead_dirty:
                    dead_payload = {"_schema": self.SCHEMA_VERSION, "entries": dict(self._dead)}
                    self._dead_dirty = False
                if force or self._na_dirty:
                    na_payload = {
                        "_schema": self.NON_AUCTION_SCHEMA,
                        "excluded": dict(self._excluded),
                        "tradable": dict(self._tradable),
                    }
                    self._na_dirty = False

            if hist_payload is not None:
                try:
                    atomic_write_json(self.history_path, hist_payload)
                except Exception:
                    with self._lock:
                        self._history_dirty = True
                    raise
            if dead_payload is not None:
                try:
                    atomic_write_json(self.dead_path, dead_payload)
                except Exception:
                    with self._lock:
                        self._dead_dirty = True
                    raise
            if na_payload is not None:
                try:
                    atomic_write_json(self.non_auction_path, na_payload)
                except Exception:
                    with self._lock:
                        self._na_dirty = True
                    raise

    def save_non_auction(self) -> None:
        """Flush only non_auction.json if dirty, without touching history or dead caches."""
        with self._write_lock:
            na_payload = None
            with self._lock:
                if self._na_dirty:
                    na_payload = {
                        "_schema": self.NON_AUCTION_SCHEMA,
                        "excluded": dict(self._excluded),
                        "tradable": dict(self._tradable),
                    }
                    self._na_dirty = False
            if na_payload is not None:
                try:
                    atomic_write_json(self.non_auction_path, na_payload)
                except Exception:
                    with self._lock:
                        self._na_dirty = True
                    raise
