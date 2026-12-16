"""Shared non-UI helpers for STALZONE Auction Monitor (formatting, filtering, sorting, chart math)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import math
from pathlib import Path
import statistics

from analyzer import (
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    DealResult,
    SaleRecord,
    _clean_anomalies,
    deal_matches_filters,
)
from catalog import (
    CATEGORY_RU,
    ItemInfo,
    item_matches_query,
    resolve_local_asset_path,
)


UPGRADE_LABELS = [f"+{i}" for i in range(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL + 1)]
CATEGORY_RU_TO_KEY = {v: k for k, v in CATEGORY_RU.items()}
TIMEFRAME_OPTIONS: list[tuple[str, str]] = [
    ("24h", "24ч"),
    ("7d", "7д"),
    ("30d", "30д"),
    ("all", "Всё"),
]
AUTO_INTERVAL_OPTIONS: list[str] = ["15с", "30с", "60с"]
CATALOG_ROW_LIMIT = 500


def fmt_rub(val: float) -> str:
    """Format a ruble amount with space thousands separators."""
    return f"{round(val):,}".replace(",", " ")


def parse_upgrade_level(raw: str, default: int = MIN_UPGRADE_LEVEL) -> int:
    """Parse enhancement level string like '+5' or '5' and clamp to [0, 15]."""
    cleaned = raw.strip().lstrip("+")
    try:
        val = int(cleaned)
    except ValueError:
        return default
    return max(MIN_UPGRADE_LEVEL, min(MAX_UPGRADE_LEVEL, val))


def parse_interval_sec(raw: str) -> int:
    """Parse auto-refresh interval string like '30с' into clamped seconds [5, 300]."""
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        val = int(digits)
    except ValueError:
        return 30
    return max(5, min(300, val))


def parse_target_price(raw: str) -> tuple[bool, float | None]:
    """Parse optional positive target price; supports Russian comma decimals."""
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return True, None
    try:
        val = float(cleaned)
    except ValueError:
        return False, None
    if not math.isfinite(val) or val <= 0:
        return False, None
    return True, val


def filter_deals(
    deals: list[DealResult],
    *,
    query: str = "",
    category: str = "all",
    allowed_qualities: set[int] | list[int] | tuple[int, ...] | None = None,
    min_upgrade: int = MIN_UPGRADE_LEVEL,
    max_upgrade: int = MAX_UPGRADE_LEVEL,
    allowed_upgrades: set[int] | list[int] | tuple[int, ...] | None = None,
    catalog_by_id: dict[str, ItemInfo] | None = None,
) -> list[DealResult]:
    """Filter deals by category, quality, enhancement range or set, and text query."""
    q = query.strip().lower()
    allowed_set = set(allowed_qualities) if allowed_qualities is not None else None
    allowed_upg_set = set(allowed_upgrades) if allowed_upgrades is not None else None
    result: list[DealResult] = []
    for d in deals:
        item = catalog_by_id.get(d.item_id) if catalog_by_id is not None else None
        deal_cat = d.category or (item.category if item is not None else CATEGORY_RU_TO_KEY.get(d.category_ru, ""))
        if category and category != "all" and deal_cat != category:
            continue
        if not deal_matches_filters(
            d,
            allowed_qualities=allowed_set,
            min_upgrade=min_upgrade,
            max_upgrade=max_upgrade,
            allowed_upgrades=allowed_upg_set,
            item=item,
        ):
            continue
        if q:
            matched_text = (
                q in d.display_name.lower()
                or q in d.item_name.lower()
                or q in d.category_ru.lower()
                or (item is not None and item_matches_query(item, q))
            )
            if not matched_text:
                continue
        result.append(d)
    return result


def sort_deals(deals: list[DealResult], col: str, desc: bool) -> list[DealResult]:
    """Sort deals by column, using ISO end time for chronological remaining-time sorting."""
    if col == "end_time_str":
        with_iso = [d for d in deals if d.end_time_iso]
        without_iso = [d for d in deals if not d.end_time_iso]
        with_iso.sort(key=lambda d: d.end_time_iso, reverse=desc)
        return with_iso + without_iso
    if col == "sales_24h":
        known = [d for d in deals if d.sales_24h is not None]
        unknown = [d for d in deals if d.sales_24h is None]
        known.sort(
            key=lambda d: (
                d.sales_24h_tier if (d.is_tiered and d.sales_24h_tier is not None) else (d.sales_24h or 0),
                d.sales_24h or 0,
                1 if d.sales_24h_capped else 0,
                d.profit_total,
            ),
            reverse=desc,
        )
        return known + unknown
    return sorted(deals, key=lambda d: getattr(d, col), reverse=desc)


def enable_dpi_awareness() -> None:
    """Enable Windows DPI awareness and taskbar AppUserModelID."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("stalzone.auction.monitor")
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def set_low_process_priority() -> bool:
    """Lower Windows process priority to BELOW_NORMAL so active games never stutter."""
    BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentProcess()
        return bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def resolve_app_icon_path() -> Path | None:
    """Locate the application .ico file in frozen or source execution mode."""
    return resolve_local_asset_path("assets/app_icon.ico")


def compute_chart_points(
    sales: list[SaleRecord],
    hide_outliers: bool = True,
) -> tuple[list[SaleRecord], int]:
    """Return chronologically sorted sales with valid timestamps and clipped outlier count."""
    valid = [s for s in sales if s.dt_utc is not None]
    valid.sort(key=lambda s: s.dt_utc.timestamp())  # type: ignore[union-attr]
    if not hide_outliers or len(valid) < 5:
        return valid, 0
    clean = _clean_anomalies([s.unit_price for s in valid])
    if not clean:
        return valid, 0
    lo = clean[0]
    hi = clean[-1]
    kept = [s for s in valid if lo <= s.unit_price <= hi]
    if not kept:
        return valid, 0
    return kept, len(valid) - len(kept)


NICE_BUCKET_SECS: tuple[int, ...] = (
    1,
    5,
    15,
    60,
    300,
    900,
    1800,
    3600,
    10800,
    21600,
    43200,
    86400,
    172800,
    345600,
    604800,
)


@dataclass(slots=True)
class ChartCluster:
    ts: float
    t_min: float
    t_max: float
    unit_price: float
    min_unit: float
    max_unit: float
    sales_count: int
    total_amount: int
    total_price: int
    sample_record: SaleRecord
    dominant_qlt: int
    variants_summary: str


def pick_cluster_bucket_sec(view_span_sec: float, plot_width: float, target_px: float = 20.0) -> int:
    """Pick a clean epoch-aligned time bucket in seconds for the current zoom span."""
    if view_span_sec <= 0:
        return 0
    raw = view_span_sec * (target_px / max(100.0, float(plot_width)))
    if raw < 1.0:
        return 0
    chosen = NICE_BUCKET_SECS[0]
    for b in NICE_BUCKET_SECS:
        if b <= raw:
            chosen = b
        else:
            break
    return chosen


def cluster_chart_points(
    points: list[SaleRecord],
    *,
    t_min: float,
    t_max: float,
    plot_width: float,
    enabled: bool = True,
    is_artefact: bool = False,
    price_tol_pct: float = 0.035,
) -> list[ChartCluster]:
    """Group similar-price sales in the same time bucket into annotated ChartCluster points."""
    visible: list[tuple[float, SaleRecord]] = []
    for rec in points:
        if rec.dt_utc is None:
            continue
        ts = rec.dt_utc.timestamp()
        if t_min <= ts <= t_max:
            visible.append((ts, rec))

    if not visible:
        return []

    bucket_sec = pick_cluster_bucket_sec(t_max - t_min, plot_width) if (enabled and t_max > t_min) else 0
    if bucket_sec == 0:
        out: list[ChartCluster] = []
        for ts, rec in visible:
            out.append(
                ChartCluster(
                    ts=ts,
                    t_min=ts,
                    t_max=ts,
                    unit_price=rec.unit_price,
                    min_unit=rec.unit_price,
                    max_unit=rec.unit_price,
                    sales_count=1,
                    total_amount=rec.amount,
                    total_price=rec.price,
                    sample_record=rec,
                    dominant_qlt=rec.tier[0],
                    variants_summary=rec.variant_str,
                )
            )
        out.sort(key=lambda c: (c.ts, c.unit_price))
        return out

    buckets: dict[tuple[int, int], list[tuple[float, SaleRecord]]] = {}
    for ts, rec in visible:
        b_idx = int(ts // bucket_sec)
        q_key = rec.tier[0] if is_artefact else 0
        buckets.setdefault((b_idx, q_key), []).append((ts, rec))

    clusters: list[ChartCluster] = []
    max_ratio = 1.0 + max(0.0, price_tol_pct) * 2.0

    for (_b_idx, q_key), items in buckets.items():
        items.sort(key=lambda pair: pair[1].unit_price)
        groups: list[list[tuple[float, SaleRecord]]] = []
        cur_group: list[tuple[float, SaleRecord]] = [items[0]]
        anchor_price = items[0][1].unit_price

        for pair in items[1:]:
            if pair[1].unit_price <= anchor_price * max_ratio:
                cur_group.append(pair)
            else:
                groups.append(cur_group)
                cur_group = [pair]
                anchor_price = pair[1].unit_price
        groups.append(cur_group)

        for grp in groups:
            grp_ts = [p[0] for p in grp]
            grp_recs = [p[1] for p in grp]
            grp_units = [r.unit_price for r in grp_recs]
            med_u = float(statistics.median(grp_units))
            mean_ts = sum(grp_ts) / len(grp_ts)
            unique_vars = list(dict.fromkeys(r.variant_str for r in grp_recs if r.variant_str))
            if len(unique_vars) <= 2:
                var_sum = ", ".join(unique_vars)
            else:
                var_sum = f"{unique_vars[0]} (+{len(unique_vars) - 1})"
            clusters.append(
                ChartCluster(
                    ts=mean_ts,
                    t_min=min(grp_ts),
                    t_max=max(grp_ts),
                    unit_price=med_u,
                    min_unit=min(grp_units),
                    max_unit=max(grp_units),
                    sales_count=len(grp_recs),
                    total_amount=sum(r.amount for r in grp_recs),
                    total_price=sum(r.price for r in grp_recs),
                    sample_record=grp_recs[len(grp_recs) // 2],
                    dominant_qlt=q_key if is_artefact else grp_recs[0].tier[0],
                    variants_summary=var_sum,
                )
            )

    clusters.sort(key=lambda c: (c.ts, c.unit_price))
    return clusters


def compute_zoom_window(
    data_min: float,
    data_max: float,
    view_min: float,
    view_max: float,
    *,
    zoom_factor: float,
    anchor_frac: float = 0.5,
) -> tuple[float | None, float | None]:
    """Compute a clamped X-axis zoom window around anchor_frac, returning (None, None) at 100%."""
    full_span = data_max - data_min
    if full_span <= 0:
        return None, None
    cur_span = max(1.0, view_max - view_min)
    min_span = min(full_span, max(10.0, full_span * 0.0005))
    new_span = max(min_span, min(full_span, cur_span * zoom_factor))
    if new_span >= full_span * 0.995:
        return None, None

    af = max(0.0, min(1.0, anchor_frac))
    anchor_ts = view_min + af * cur_span
    new_min = anchor_ts - af * new_span
    new_max = new_min + new_span

    if new_min < data_min:
        new_min = data_min
        new_max = data_min + new_span
    if new_max > data_max:
        new_max = data_max
        new_min = max(data_min, data_max - new_span)
    return new_min, new_max


def compute_pan_window(
    data_min: float,
    data_max: float,
    start_min: float,
    start_max: float,
    *,
    delta_px: float,
    plot_width: float,
) -> tuple[float, float]:
    """Compute a clamped X-axis pan window from horizontal pixel delta."""
    span = start_max - start_min
    if span <= 0 or data_max <= data_min:
        return data_min, data_max
    shift = -(delta_px / max(1.0, float(plot_width))) * span
    new_min = start_min + shift
    new_max = start_max + shift
    if new_min < data_min:
        new_min = data_min
        new_max = data_min + span
    if new_max > data_max:
        new_max = data_max
        new_min = max(data_min, data_max - span)
    return new_min, new_max
