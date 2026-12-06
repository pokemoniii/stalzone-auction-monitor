"""Full-page Market & Item History Explorer view for STALZONE Auction Monitor."""

from dataclasses import dataclass
from datetime import datetime
import math
import statistics
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable

from analyzer import (
    ALL_QUALITIES,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    QUALITY_NAMES,
    DiskCache,
    ItemAnalytics,
    OrderBookEntry,
    SaleRecord,
    TierSummaryRow,
    _clean_anomalies,
    analyze_item_market,
    build_order_book,
    format_compact_price,
    format_depth_bar,
)
from api_client import StalzoneApiClient
from catalog import (
    CATEGORY_ORDER,
    CATEGORY_RU,
    RARITY_HEX_COLORS,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
)
from monitor import AuctionMonitor, MonitorConfig


BG_ROOT = "#121417"
BG_PANEL = "#1B1F26"
BG_CARD = "#161A20"
BG_HEADER = "#0F1318"
BG_CANVAS = "#14181F"
BG_INPUT = "#262C36"
BG_HOVER = "#2F3744"
BORDER_SUBTLE = "#262C36"
FG_TEXT = "#E5E7EB"
FG_MUTED = "#9CA3AF"
ACCENT_GREEN = "#4ADE80"
ACCENT_BLUE = "#60A5FA"
ACCENT_CYAN = "#38BDF8"
ACCENT_YELLOW = "#FACC15"
ACCENT_RED = "#F87171"

UPGRADE_LABELS = [f"+{i}" for i in range(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL + 1)]
RARITY_FILTER_OPTIONS: list[tuple[str, str]] = [
    ("all", "Все редкости"),
    ("DEFAULT", "Обычный"),
    ("RANK_NEWBIE", "Новичок"),
    ("RANK_STALKER", "Сталкер"),
    ("RANK_VETERAN", "Ветеран"),
    ("RANK_MASTER", "Мастер"),
    ("RANK_LEGEND", "Легенда"),
]
TIMEFRAME_OPTIONS: list[tuple[str, str]] = [
    ("24h", "24ч"),
    ("7d", "7д"),
    ("30d", "30д"),
    ("all", "Всё"),
]
AUTO_INTERVAL_OPTIONS: list[str] = ["15с", "30с", "60с"]
CATALOG_ROW_LIMIT = 500


def _fmt_rub(val: float) -> str:
    return f"{round(val):,}".replace(",", " ")


def _parse_upgrade_str(raw: str, default: int = MIN_UPGRADE_LEVEL) -> int:
    cleaned = raw.strip().lstrip("+")
    try:
        val = int(cleaned)
    except ValueError:
        return default
    return max(MIN_UPGRADE_LEVEL, min(MAX_UPGRADE_LEVEL, val))


def _parse_interval_sec(raw: str) -> int:
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        val = int(digits)
    except ValueError:
        return 30
    return max(5, min(300, val))


def filter_and_sort_catalog(
    items: list[ItemInfo],
    *,
    query: str = "",
    category: str = "all",
    rarity: str = "all",
    watchlist_ids: set[str] | None = None,
    only_watchlist: bool = False,
    history_summary: dict[str, tuple[float | None, int, float]] | None = None,
    only_cached: bool = False,
    sort_col: str = "name",
    sort_desc: bool = False,
) -> list[ItemInfo]:
    """Filter and sort catalog items for the Market Explorer sidebar."""
    q = query.strip().lower()
    wl = watchlist_ids or set()
    hist = history_summary or {}

    filtered: list[ItemInfo] = []
    for it in items:
        if category != "all" and it.category != category:
            continue
        if rarity != "all" and (it.color or "DEFAULT").upper() != rarity:
            continue
        if only_watchlist and it.item_id not in wl:
            continue
        if only_cached:
            rec = hist.get(it.item_id)
            if rec is None or rec[1] <= 0:
                continue
        if q:
            if (
                q not in it.name_ru.lower()
                and q not in it.name_en.lower()
                and q not in it.item_id.lower()
            ):
                continue
        filtered.append(it)

    if sort_col == "price":
        with_val: list[tuple[float, str, ItemInfo]] = []
        without_val: list[ItemInfo] = []
        for it in filtered:
            rec = hist.get(it.item_id)
            if rec is not None and rec[0] is not None and rec[0] > 0:
                with_val.append((rec[0], it.name_ru.lower(), it))
            else:
                without_val.append(it)
        with_val.sort(key=lambda t: (t[0], t[1]), reverse=sort_desc)
        without_val.sort(key=lambda it: it.name_ru.lower())
        return [t[2] for t in with_val] + without_val

    if sort_col == "sales":
        with_cnt: list[tuple[int, str, ItemInfo]] = []
        without_cnt: list[ItemInfo] = []
        for it in filtered:
            rec = hist.get(it.item_id)
            if rec is not None and rec[1] > 0:
                with_cnt.append((rec[1], it.name_ru.lower(), it))
            else:
                without_cnt.append(it)
        with_cnt.sort(key=lambda t: (t[0], t[1]), reverse=sort_desc)
        without_cnt.sort(key=lambda it: it.name_ru.lower())
        return [t[2] for t in with_cnt] + without_cnt

    if q and not sort_desc:
        return sorted(
            filtered,
            key=lambda it: (
                0 if it.name_ru.lower().startswith(q) or it.item_id.lower() == q else 1,
                0 if it.item_id in wl else 1,
                it.name_ru.lower(),
            ),
        )

    return sorted(filtered, key=lambda it: it.name_ru.lower(), reverse=sort_desc)


def sort_sales_records(records: list[SaleRecord], col: str, desc: bool) -> list[SaleRecord]:
    """Sort SaleRecord rows by the chosen table column."""
    if col in ("time", "ago"):
        with_dt = [r for r in records if r.dt_utc is not None]
        without_dt = [r for r in records if r.dt_utc is None]
        with_dt.sort(key=lambda r: r.dt_utc.timestamp(), reverse=desc)  # type: ignore[union-attr]
        return with_dt + without_dt
    if col == "diff_pct":
        with_d = [r for r in records if r.diff_median_pct is not None]
        without_d = [r for r in records if r.diff_median_pct is None]
        with_d.sort(key=lambda r: float(r.diff_median_pct or 0.0), reverse=desc)
        return with_d + without_d
    if col == "variant":
        return sorted(records, key=lambda r: (r.variant_str.lower(), r.unit_price), reverse=desc)
    return sorted(records, key=lambda r: getattr(r, col), reverse=desc)


def sort_order_book_entries(entries: list[OrderBookEntry], col: str, desc: bool) -> list[OrderBookEntry]:
    """Sort OrderBookEntry rows while keeping bid-only lots grouped after buyouts for price sorts."""
    if col == "unit_buyout":
        buyouts = [e for e in entries if not e.is_bid_only]
        bids = [e for e in entries if e.is_bid_only]
        buyouts.sort(key=lambda e: e.unit_buyout, reverse=desc)
        bids.sort(key=lambda e: max(e.current_price, e.start_price) / max(1, e.amount), reverse=desc)
        return buyouts + bids
    if col == "diff_pct":
        with_d = [e for e in entries if e.diff_market_pct is not None]
        without_d = [e for e in entries if e.diff_market_pct is None]
        with_d.sort(key=lambda e: float(e.diff_market_pct or 0.0), reverse=desc)
        return with_d + without_d
    if col == "end_time":
        with_iso = [e for e in entries if e.end_time_iso]
        without_iso = [e for e in entries if not e.end_time_iso]
        with_iso.sort(key=lambda e: e.end_time_iso, reverse=desc)
        return with_iso + without_iso
    if col == "type":
        return sorted(entries, key=lambda e: (1 if e.is_bid_only else 0, e.rank), reverse=desc)
    if col == "bid":
        return sorted(entries, key=lambda e: max(e.current_price, e.start_price), reverse=desc)
    if col == "variant":
        return sorted(entries, key=lambda e: (e.variant_str.lower(), e.rank), reverse=desc)
    return sorted(entries, key=lambda e: getattr(e, col), reverse=desc)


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


class PriceHistoryChart(tk.Frame):
    """Interactive Tkinter Canvas chart for item unit-price history with zoom, pan, and clustering."""

    def __init__(self, parent: tk.Widget) -> None:
        super().__init__(parent, bg=BG_PANEL)
        self._sales: list[SaleRecord] = []
        self._item: ItemInfo | None = None
        self._median_unit: float | None = None
        self._p25_unit: float | None = None
        self._p75_unit: float | None = None
        self._min_buyout_unit: float | None = None
        self._timeframe: str = "all"
        self._last_item_id: str | None = None
        self._last_timeframe: str | None = None

        self._hide_outliers_var = tk.BooleanVar(value=True)
        self._group_similar_var = tk.BooleanVar(value=True)

        self._data_t_min: float = 0.0
        self._data_t_max: float = 0.0
        self._view_t_min: float | None = None
        self._view_t_max: float | None = None
        self._drag_state: tuple[int, float, float] | None = None
        self._redraw_after_id: str | None = None

        self._plotted: list[tuple[float, float, ChartCluster, str]] = []
        self._plot_bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)

        hdr = tk.Frame(self, bg=BG_PANEL, padx=8, pady=4)
        hdr.pack(fill=tk.X)
        tk.Label(
            hdr,
            text="График истории цен (₽/шт)",
            bg=BG_PANEL,
            fg=FG_TEXT,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT)

        legend = tk.Frame(hdr, bg=BG_PANEL)
        legend.pack(side=tk.LEFT, padx=(12, 0))
        for sym, lbl, col in (
            ("●", "Продажа", ACCENT_CYAN),
            ("━━", "Медиана", ACCENT_BLUE),
            ("░", "P25–P75", "#3B82F6"),
            ("┅", "Мин. выкуп", ACCENT_GREEN),
        ):
            tk.Label(legend, text=sym, bg=BG_PANEL, fg=col, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
            tk.Label(legend, text=f" {lbl}  ", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8)).pack(side=tk.LEFT)

        # Right-side controls: zoom + checkboxes + outlier info
        zoom_bar = tk.Frame(hdr, bg=BG_PANEL)
        zoom_bar.pack(side=tk.RIGHT)
        ttk.Button(zoom_bar, text="−", width=2, command=lambda: self._zoom_step(1.35, 0.5)).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(zoom_bar, text="+", width=2, command=lambda: self._zoom_step(0.74, 0.5)).pack(side=tk.LEFT, padx=(0, 2))
        self._zoom_reset_btn = ttk.Button(zoom_bar, text="100%", width=5, command=self.reset_zoom)
        self._zoom_reset_btn.pack(side=tk.LEFT)

        tk.Checkbutton(
            hdr,
            text="Группировать",
            variable=self._group_similar_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            command=self._request_redraw,
            font=("Segoe UI", 8),
        ).pack(side=tk.RIGHT, padx=(4, 8))

        tk.Checkbutton(
            hdr,
            text="Скрыть выбросы",
            variable=self._hide_outliers_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            command=self._request_redraw,
            font=("Segoe UI", 8),
        ).pack(side=tk.RIGHT, padx=(4, 2))

        self._outlier_lbl = tk.Label(hdr, text="", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8))
        self._outlier_lbl.pack(side=tk.RIGHT, padx=(6, 4))

        self.canvas = tk.Canvas(self, bg=BG_CANVAS, highlightthickness=1, highlightbackground=BORDER_SUBTLE, height=220)
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))
        self.canvas.bind("<Configure>", lambda _e: self._request_redraw())
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<Leave>", lambda _e: self._clear_hover())
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._on_linux_wheel(e, 0.82))
        self.canvas.bind("<Button-5>", lambda e: self._on_linux_wheel(e, 1.0 / 0.82))
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<Double-Button-1>", lambda _e: self.reset_zoom())
        self.bind("<Destroy>", lambda _e: self.cancel_pending())

    def cancel_pending(self) -> None:
        if self._redraw_after_id is not None:
            try:
                self.after_cancel(self._redraw_after_id)
            except Exception:
                pass
            self._redraw_after_id = None

    def set_data(
        self,
        sales: list[SaleRecord],
        *,
        item: ItemInfo | None,
        median_unit: float | None,
        p25_unit: float | None,
        p75_unit: float | None,
        min_buyout_unit: float | None,
        timeframe: str,
    ) -> None:
        item_id = item.item_id if item is not None else None
        if item_id != self._last_item_id or timeframe != self._last_timeframe:
            self._view_t_min = None
            self._view_t_max = None
            self._last_item_id = item_id
            self._last_timeframe = timeframe

        self._sales = list(sales)
        self._item = item
        self._median_unit = median_unit
        self._p25_unit = p25_unit
        self._p75_unit = p75_unit
        self._min_buyout_unit = min_buyout_unit
        self._timeframe = timeframe
        self._redraw()

    def reset_zoom(self) -> None:
        if self._view_t_min is None and self._view_t_max is None:
            return
        self._view_t_min = None
        self._view_t_max = None
        self._request_redraw()

    def _request_redraw(self) -> None:
        if self._redraw_after_id is not None:
            return
        try:
            self._redraw_after_id = self.after_idle(self._flush_redraw)
        except Exception:
            pass

    def _flush_redraw(self) -> None:
        self._redraw_after_id = None
        if self.winfo_exists():
            self._redraw()

    def _zoom_step(self, zoom_factor: float, anchor_frac: float) -> None:
        if self._data_t_max <= self._data_t_min:
            return
        v_min = self._view_t_min if self._view_t_min is not None else self._data_t_min
        v_max = self._view_t_max if self._view_t_max is not None else self._data_t_max
        new_min, new_max = compute_zoom_window(
            self._data_t_min,
            self._data_t_max,
            v_min,
            v_max,
            zoom_factor=zoom_factor,
            anchor_frac=anchor_frac,
        )
        self._view_t_min = new_min
        self._view_t_max = new_max
        self._request_redraw()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        if self._data_t_max <= self._data_t_min:
            return
        x0, _y0, x1, _y1 = self._plot_bounds
        pw = max(1.0, x1 - x0)
        anchor_frac = max(0.0, min(1.0, (event.x - x0) / pw))
        steps = event.delta / 120.0 if event.delta else 0.0
        if steps == 0.0:
            return
        self._zoom_step(0.82 ** steps, anchor_frac)

    def _on_linux_wheel(self, event: tk.Event, factor: float) -> None:
        if self._data_t_max <= self._data_t_min:
            return
        x0, _y0, x1, _y1 = self._plot_bounds
        pw = max(1.0, x1 - x0)
        anchor_frac = max(0.0, min(1.0, (event.x - x0) / pw))
        self._zoom_step(factor, anchor_frac)

    def _on_drag_start(self, event: tk.Event) -> None:
        if self._view_t_min is None or self._view_t_max is None or self._data_t_max <= self._data_t_min:
            return
        self._drag_state = (event.x, self._view_t_min, self._view_t_max)
        self.canvas.configure(cursor="sb_h_double_arrow")

    def _on_drag_move(self, event: tk.Event) -> None:
        if self._drag_state is None:
            return
        start_x, start_min, start_max = self._drag_state
        x0, _y0, x1, _y1 = self._plot_bounds
        pw = max(1.0, x1 - x0)
        new_min, new_max = compute_pan_window(
            self._data_t_min,
            self._data_t_max,
            start_min,
            start_max,
            delta_px=float(event.x - start_x),
            plot_width=pw,
        )
        self._view_t_min = new_min
        self._view_t_max = new_max
        self._request_redraw()

    def _on_drag_end(self, _event: tk.Event) -> None:
        self._drag_state = None
        self.canvas.configure(cursor="")

    def _clear_hover(self) -> None:
        self.canvas.delete("hover")

    def _on_mouse_move(self, event: tk.Event) -> None:
        if self._drag_state is not None:
            self._clear_hover()
            return
        self._clear_hover()
        if not self._plotted:
            return
        x0, y0, x1, y1 = self._plot_bounds
        if event.x < x0 - 12 or event.x > x1 + 12 or event.y < y0 - 12 or event.y > y1 + 12:
            return

        best_dist = 28.0 * 28.0
        best_item: tuple[float, float, ChartCluster, str] | None = None
        for px, py, cluster, col in self._plotted:
            dx = px - event.x
            dy = py - event.y
            d2 = dx * dx + dy * dy
            if d2 <= best_dist:
                best_dist = d2
                best_item = (px, py, cluster, col)

        if best_item is None:
            return

        px, py, c, col = best_item
        self.canvas.create_line(px, y0, px, y1, fill="#475569", dash=(3, 3), tags="hover")
        self.canvas.create_line(x0, py, x1, py, fill="#475569", dash=(3, 3), tags="hover")
        self.canvas.create_oval(
            px - 8,
            py - 8,
            px + 8,
            py + 8,
            outline=ACCENT_YELLOW,
            width=2,
            tags="hover",
        )

        if c.sales_count == 1:
            rec = c.sample_record
            lines = [
                f"Цена/шт: {_fmt_rub(rec.unit_price)} ₽",
                f"Сумма: {_fmt_rub(rec.price)} ₽ ({rec.amount} шт)",
            ]
            if rec.variant_str:
                lines.append(f"Вариант: {rec.variant_str}")
            lines.append(f"{rec.local_time_str} ({rec.time_ago})")
        else:
            lines = [
                f"~{_fmt_rub(c.unit_price)} ₽/шт  (×{c.sales_count} прод.)",
                f"Всего: {c.total_amount} шт на {_fmt_rub(c.total_price)} ₽",
            ]
            if round(c.min_unit) != round(c.max_unit):
                lines.append(f"Диапазон: {_fmt_rub(c.min_unit)} – {_fmt_rub(c.max_unit)} ₽")
            if c.variants_summary:
                lines.append(f"Вариант: {c.variants_summary}")
            t0_str = datetime.fromtimestamp(c.t_min).astimezone().strftime("%d.%m %H:%M")
            t1_str = datetime.fromtimestamp(c.t_max).astimezone().strftime("%H:%M")
            lines.append(f"Период: {t0_str}–{t1_str}" if c.t_max > c.t_min else f"Дата: {t0_str}")

        tip_txt = "\n".join(lines)

        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        box_w = max(185, max(len(ln) for ln in lines) * 7 + 16)
        box_h = 16 * len(lines) + 12

        tx = px + 14
        if tx + box_w > cw - 8:
            tx = max(8.0, px - box_w - 14)
        ty = py - box_h - 10
        if ty < 8:
            ty = min(float(ch - box_h - 8), py + 14)

        self.canvas.create_rectangle(
            tx,
            ty,
            tx + box_w,
            ty + box_h,
            fill="#0F1318",
            outline="#475569",
            width=1,
            tags="hover",
        )
        self.canvas.create_text(
            tx + 8,
            ty + 6,
            text=tip_txt,
            anchor="nw",
            fill=FG_TEXT,
            font=("Segoe UI", 8),
            tags="hover",
        )

    def _redraw(self) -> None:
        self.canvas.delete("all")
        self._plotted = []
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 80 or h < 60:
            return

        points, hidden_cnt = compute_chart_points(self._sales, hide_outliers=self._hide_outliers_var.get())
        self._outlier_lbl.configure(text=f"скрыто выбросов: {hidden_cnt}" if hidden_cnt > 0 else "")

        if not points:
            self._data_t_min = 0.0
            self._data_t_max = 0.0
            self._zoom_reset_btn.configure(text="100%", state=tk.DISABLED)
            self.canvas.create_text(
                w / 2,
                h / 2,
                text="Нет данных продаж за выбранный период",
                fill=FG_MUTED,
                font=("Segoe UI", 10),
            )
            return

        ts_vals = [p.dt_utc.timestamp() for p in points if p.dt_utc is not None]
        self._data_t_min = min(ts_vals)
        self._data_t_max = max(ts_vals)

        if self._view_t_min is not None and self._view_t_max is not None and self._data_t_max > self._data_t_min:
            t_min = max(self._data_t_min, self._view_t_min)
            t_max = min(self._data_t_max, self._view_t_max)
            if t_max <= t_min:
                t_min, t_max = self._data_t_min, self._data_t_max
                self._view_t_min = None
                self._view_t_max = None
        else:
            t_min = self._data_t_min
            t_max = self._data_t_max

        is_zoomed = (
            self._view_t_min is not None
            and self._view_t_max is not None
            and self._data_t_max > self._data_t_min
            and (t_max - t_min) < (self._data_t_max - self._data_t_min) * 0.995
        )
        if is_zoomed:
            zoom_mult = (self._data_t_max - self._data_t_min) / max(1.0, t_max - t_min)
            self._zoom_reset_btn.configure(text=f"{zoom_mult:.1f}×", state=tk.NORMAL)
        else:
            self._zoom_reset_btn.configure(text="100%", state=tk.DISABLED)

        pad_l = 58
        pad_r = 18
        pad_t = 18
        pad_b = 28
        pw = max(20.0, float(w - pad_l - pad_r))
        ph = max(20.0, float(h - pad_t - pad_b))
        x0, y0 = float(pad_l), float(pad_t)
        x1, y1 = x0 + pw, y0 + ph
        self._plot_bounds = (x0, y0, x1, y1)

        is_art = self._item is not None and self._item.category == "artefact"
        clusters = cluster_chart_points(
            points,
            t_min=t_min,
            t_max=t_max,
            plot_width=pw,
            enabled=self._group_similar_var.get(),
            is_artefact=is_art,
        )
        if not clusters:
            self.canvas.create_text(
                w / 2,
                h / 2,
                text="Нет сделок в выбранном окне (двойной клик — сброс)",
                fill=FG_MUTED,
                font=("Segoe UI", 9),
            )
            return

        prices = [c.unit_price for c in clusters]
        y_min = min(prices)
        y_max = max(prices)
        if not is_zoomed:
            if self._median_unit is not None and self._median_unit > 0:
                y_min = min(y_min, self._median_unit)
                y_max = max(y_max, self._median_unit)
            if self._p25_unit is not None and self._p75_unit is not None:
                y_min = min(y_min, self._p25_unit)
                y_max = max(y_max, self._p75_unit)

        if y_max <= y_min:
            delta = max(1.0, y_min * 0.1)
            y_min = max(0.0, y_min - delta)
            y_max = y_max + delta
        else:
            pad_y = (y_max - y_min) * 0.12
            y_min = max(0.0, y_min - pad_y)
            y_max = y_max + pad_y

        def _x_for(ts: float) -> float:
            if t_max <= t_min:
                return x0 + pw * 0.5
            return x0 + ((ts - t_min) / (t_max - t_min)) * pw

        def _y_for(val: float) -> float:
            return y1 - ((val - y_min) / (y_max - y_min)) * ph

        # Horizontal grid & Y labels
        y_ticks = 4
        for i in range(y_ticks + 1):
            frac = i / y_ticks
            yy = y1 - frac * ph
            val = y_min + frac * (y_max - y_min)
            self.canvas.create_line(x0, yy, x1, yy, fill="#222731", width=1)
            self.canvas.create_text(
                x0 - 6,
                yy,
                text=format_compact_price(val),
                anchor="e",
                fill=FG_MUTED,
                font=("Consolas", 8),
            )

        # Vertical grid & X labels with adaptive format
        x_ticks = 4 if t_max > t_min else 0
        span_sec = t_max - t_min
        if span_sec < 1200:
            dt_fmt = "%H:%M:%S"
        elif span_sec <= 36 * 3600:
            dt_fmt = "%H:%M"
        elif span_sec <= 7 * 86400:
            dt_fmt = "%d.%m %H:%M"
        elif span_sec <= 180 * 86400:
            dt_fmt = "%d.%m"
        else:
            dt_fmt = "%d.%m.%y"

        if x_ticks > 0:
            for i in range(x_ticks + 1):
                frac = i / x_ticks
                xx = x0 + frac * pw
                ts = t_min + frac * span_sec
                lbl = datetime.fromtimestamp(ts).astimezone().strftime(dt_fmt)
                self.canvas.create_line(xx, y0, xx, y1, fill="#1E232C", width=1)
                anchor = "w" if i == 0 else ("e" if i == x_ticks else "center")
                self.canvas.create_text(xx, y1 + 12, text=lbl, anchor=anchor, fill=FG_MUTED, font=("Consolas", 8))
        else:
            lbl = datetime.fromtimestamp(t_min).astimezone().strftime("%d.%m %H:%M")
            self.canvas.create_text(x0 + pw * 0.5, y1 + 12, text=lbl, anchor="center", fill=FG_MUTED, font=("Consolas", 8))

        # Shaded P25-P75 band (clipped to plot Y bounds)
        if self._p25_unit is not None and self._p75_unit is not None and self._p75_unit > self._p25_unit:
            if self._p75_unit >= y_min and self._p25_unit <= y_max:
                yp25 = max(y0, min(y1, _y_for(self._p25_unit)))
                yp75 = max(y0, min(y1, _y_for(self._p75_unit)))
                if yp25 > yp75:
                    self.canvas.create_rectangle(x0, yp75, x1, yp25, fill="#1E293B", outline="")

        # Median line
        if self._median_unit is not None and y_min <= self._median_unit <= y_max:
            ym = _y_for(self._median_unit)
            self.canvas.create_line(x0, ym, x1, ym, fill=ACCENT_BLUE, width=1.5, dash=(6, 4))

        # Min buyout reference line
        if self._min_buyout_unit is not None and y_min <= self._min_buyout_unit <= y_max:
            yb = _y_for(self._min_buyout_unit)
            self.canvas.create_line(x0, yb, x1, yb, fill=ACCENT_GREEN, width=1.5, dash=(3, 3))

        # Representative trend polyline (one median point per ~16px column)
        trend_coords: list[float] = []
        col_buckets: dict[int, list[tuple[float, float]]] = {}
        for c in clusters:
            px = _x_for(c.ts)
            py = _y_for(c.unit_price)
            dot_col = ACCENT_CYAN
            if is_art:
                dot_col = get_rarity_hex("artefact", self._item.color, qlt=c.dominant_qlt) or ACCENT_CYAN
            elif self._item is not None:
                dot_col = get_rarity_hex(self._item.category, self._item.color) or ACCENT_CYAN
            self._plotted.append((px, py, c, dot_col))
            col_idx = int((px - x0) // 12.0)
            col_buckets.setdefault(col_idx, []).append((px, c.unit_price))

        for col_idx in sorted(col_buckets.keys()):
            pts_in_col = col_buckets[col_idx]
            avg_px = sum(p[0] for p in pts_in_col) / len(pts_in_col)
            med_py = _y_for(float(statistics.median(p[1] for p in pts_in_col)))
            trend_coords.extend((avg_px, med_py))

        if len(trend_coords) >= 4:
            self.canvas.create_line(*trend_coords, fill="#2563EB", width=1.5)

        # Cluster dots
        for px, py, c, dot_col in self._plotted:
            if c.sales_count > 1:
                r = min(11.0, 4.5 + 1.8 * math.log2(c.sales_count))
                outline_col = FG_TEXT
            else:
                r = 3.5 if c.total_amount <= 1 else min(6.0, 3.5 + math.log2(c.total_amount))
                outline_col = BG_CANVAS
            self.canvas.create_oval(px - r, py - r, px + r, py + r, fill=dot_col, outline=outline_col, width=1)

        # Count badges (×N) above multi-sale clusters with collision avoidance
        multi_items = [(px, py, c) for px, py, c, _ in self._plotted if c.sales_count >= 2]
        multi_items.sort(key=lambda t: t[2].sales_count, reverse=True)
        placed_boxes: list[tuple[float, float, float, float]] = []
        for px, py, c in multi_items:
            r = min(11.0, 4.5 + 1.8 * math.log2(c.sales_count))
            lx = px
            ly = max(y0 + 7, py - r - 7)
            bx0, by0, bx1, by1 = lx - 14, ly - 6, lx + 14, ly + 6
            if any(not (bx1 < ox0 or bx0 > ox1 or by1 < oy0 or by0 > oy1) for ox0, oy0, ox1, oy1 in placed_boxes):
                continue
            placed_boxes.append((bx0, by0, bx1, by1))
            self.canvas.create_text(
                lx,
                ly,
                text=f"×{c.sales_count}",
                fill=FG_TEXT,
                font=("Consolas", 7, "bold"),
            )


class MarketExplorerPage(tk.Frame):
    """Full-page Market & Item History Explorer."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        config: MonitorConfig,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        monitor: AuctionMonitor,
        on_status: Callable[[str], None],
        on_ensure_credentials: Callable[[], bool],
        on_toggle_watchlist: Callable[[str], bool],
        on_sync_config: Callable[[], None],
    ) -> None:
        super().__init__(parent, bg=BG_ROOT)
        self.config = config
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.monitor = monitor
        self._on_status = on_status
        self._on_ensure_credentials = on_ensure_credentials
        self._on_toggle_watchlist = on_toggle_watchlist
        self._on_sync_config = on_sync_config

        self._active = False
        self._catalog_dirty = False
        self._selected_item_id: str | None = None
        self._timeframe = "all"
        self._only_tier: tuple[int, int] | None = None
        self._req_seq = 0
        self._stop_event = threading.Event()
        self._search_after_id: str | None = None
        self._auto_after_id: str | None = None
        self._copy_reset_id: str | None = None
        self._auto_remaining_sec = 0

        self._history_summary: dict[str, tuple[float | None, int, float]] = {}
        self._catalog_rows: list[ItemInfo] = []
        self._cat_sort_col = "name"
        self._cat_sort_desc = False
        self._cat_label_to_key: dict[str, str] = {}
        self._rarity_label_to_key: dict[str, str] = {lbl: key for key, lbl in RARITY_FILTER_OPTIONS}

        self._sales_sort_col = "time"
        self._sales_sort_desc = True
        self._ob_sort_col = "rank"
        self._ob_sort_desc = False

        self._current_analytics: ItemAnalytics | None = None
        self._current_ob_entries: list[OrderBookEntry] = []

        self._build_ui()
        self.refresh_catalog(force=True)

    def _build_ui(self) -> None:
        pw = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # Left sidebar: Catalog browser
        left = tk.Frame(pw, bg=BG_PANEL, width=340)
        pw.add(left, weight=1)
        self._build_catalog_panel(left)

        # Right side: Item detail workspace
        right = tk.Frame(pw, bg=BG_ROOT)
        pw.add(right, weight=4)
        self._build_detail_panel(right)

    def _build_catalog_panel(self, parent: tk.Frame) -> None:
        top = tk.Frame(parent, bg=BG_PANEL, padx=8, pady=8)
        top.pack(fill=tk.X)

        title_row = tk.Frame(top, bg=BG_PANEL)
        title_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(title_row, text="Каталог предметов", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10, "bold")).pack(
            side=tk.LEFT
        )
        self.cat_count_lbl = tk.Label(title_row, text="0", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8))
        self.cat_count_lbl.pack(side=tk.RIGHT)

        search_row = tk.Frame(top, bg=BG_PANEL)
        search_row.pack(fill=tk.X, pady=(0, 6))
        self.cat_search_var = tk.StringVar()
        self.cat_search_var.trace_add("write", lambda *_: self._schedule_catalog_filter())
        tk.Entry(
            search_row,
            textvariable=self.cat_search_var,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3)
        ttk.Button(search_row, text="×", width=3, command=lambda: self.cat_search_var.set("")).pack(
            side=tk.LEFT, padx=(4, 0)
        )

        self.cat_filter_var = tk.StringVar(value="Все категории")
        self.cat_filter_cb = ttk.Combobox(top, textvariable=self.cat_filter_var, state="readonly")
        self.cat_filter_cb.pack(fill=tk.X, pady=(0, 4))
        self.cat_filter_cb.bind("<<ComboboxSelected>>", lambda _e: self._render_catalog_list())

        self.rarity_filter_var = tk.StringVar(value="Все редкости")
        rarity_cb = ttk.Combobox(
            top,
            textvariable=self.rarity_filter_var,
            values=[lbl for _, lbl in RARITY_FILTER_OPTIONS],
            state="readonly",
        )
        rarity_cb.pack(fill=tk.X, pady=(0, 4))
        rarity_cb.bind("<<ComboboxSelected>>", lambda _e: self._render_catalog_list())

        chk_row = tk.Frame(top, bg=BG_PANEL)
        chk_row.pack(fill=tk.X)
        self.only_wl_var = tk.BooleanVar(value=False)
        self.only_cached_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            chk_row,
            text="★ Избранное",
            variable=self.only_wl_var,
            bg=BG_PANEL,
            fg=ACCENT_YELLOW,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=ACCENT_YELLOW,
            command=self._render_catalog_list,
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Checkbutton(
            chk_row,
            text="💾 С кэшем",
            variable=self.only_cached_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            command=self._render_catalog_list,
        ).pack(side=tk.LEFT)

        tree_wrap = tk.Frame(parent, bg=BG_PANEL)
        tree_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 4))
        cols = [
            ("name", "Предмет", 185, tk.W),
            ("price", "Мед. ₽", 74, tk.E),
            ("sales", "Прод.", 48, tk.CENTER),
        ]
        self.cat_tree = ttk.Treeview(tree_wrap, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.cat_tree.yview)
        self.cat_tree.configure(yscrollcommand=vsb.set)
        self.cat_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in cols:
            self.cat_tree.heading(col_id, text=title, command=lambda c=col_id: self._sort_catalog_by(c))
            self.cat_tree.column(col_id, width=width, anchor=anchor, minwidth=40)

        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.cat_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.cat_tree.tag_configure("wl_item", foreground=ACCENT_YELLOW)
        self.cat_tree.bind("<<TreeviewSelect>>", self._on_catalog_select)
        self.cat_tree.bind("<Double-1>", self._on_copy_catalog_name)

        self.cat_trunc_lbl = tk.Label(parent, text="", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8))
        self.cat_trunc_lbl.pack(fill=tk.X, padx=8, pady=(0, 4))

    def _build_detail_panel(self, parent: tk.Frame) -> None:
        self.empty_frame = tk.Frame(parent, bg=BG_PANEL)
        self.empty_frame.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            self.empty_frame,
            text="📈 Рынок и история предметов\n\nВыберите любой предмет в каталоге слева,\nчтобы увидеть график цен, историю продаж и полный стакан аукциона.",
            bg=BG_PANEL,
            fg=FG_MUTED,
            font=("Segoe UI", 11),
            justify=tk.CENTER,
        ).pack(expand=True)

        self.detail_frame = tk.Frame(parent, bg=BG_ROOT)

        # 1. Item Header Bar
        hdr = tk.Frame(self.detail_frame, bg=BG_HEADER, padx=12, pady=8)
        hdr.pack(fill=tk.X, pady=(0, 4))

        hdr_left = tk.Frame(hdr, bg=BG_HEADER)
        hdr_left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.item_title_lbl = tk.Label(
            hdr_left,
            text="",
            bg=BG_HEADER,
            fg=FG_TEXT,
            font=("Segoe UI", 14, "bold"),
            anchor="w",
        )
        self.item_title_lbl.pack(fill=tk.X)
        self.item_sub_lbl = tk.Label(
            hdr_left,
            text="",
            bg=BG_HEADER,
            fg=FG_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.item_sub_lbl.pack(fill=tk.X, pady=(2, 0))

        hdr_right = tk.Frame(hdr, bg=BG_HEADER)
        hdr_right.pack(side=tk.RIGHT)

        self.wl_btn = ttk.Button(hdr_right, text="★ В избранное", command=self._toggle_selected_watchlist)
        self.wl_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.copy_btn = ttk.Button(hdr_right, text="📋 Копировать", command=self._copy_selected_name)
        self.copy_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.refresh_btn = ttk.Button(
            hdr_right,
            text="↻ Обновить",
            style="Accent.TButton",
            command=lambda: self.refresh_selected(force_history=True),
        )
        self.refresh_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.deeper_btn = ttk.Button(
            hdr_right,
            text="⏬ Глубже",
            command=self._load_deeper_history,
        )
        self.deeper_btn.pack(side=tk.LEFT, padx=(0, 10))

        self.auto_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            hdr_right,
            text="Авто:",
            variable=self.auto_var,
            bg=BG_HEADER,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_HEADER,
            activeforeground=FG_TEXT,
            command=self._on_auto_toggle,
        ).pack(side=tk.LEFT)
        self.auto_interval_var = tk.StringVar(value="30с")
        auto_cb = ttk.Combobox(
            hdr_right,
            textvariable=self.auto_interval_var,
            values=AUTO_INTERVAL_OPTIONS,
            width=4,
            state="readonly",
        )
        auto_cb.pack(side=tk.LEFT, padx=(2, 4))
        auto_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_auto_toggle())
        self.auto_cd_lbl = tk.Label(hdr_right, text="", bg=BG_HEADER, fg=FG_MUTED, font=("Consolas", 8), width=5)
        self.auto_cd_lbl.pack(side=tk.LEFT)

        # 2. Filter & Timeframe Bar
        fbar = tk.Frame(self.detail_frame, bg=BG_PANEL, padx=10, pady=6)
        fbar.pack(fill=tk.X, pady=(0, 4))

        tk.Label(fbar, text="Период:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(0, 6))
        self._tf_buttons: dict[str, tk.Button] = {}
        for tf_key, tf_lbl in TIMEFRAME_OPTIONS:
            btn = tk.Button(
                fbar,
                text=tf_lbl,
                relief=tk.FLAT,
                bd=0,
                padx=10,
                pady=3,
                cursor="hand2",
                font=("Segoe UI", 9, "bold"),
                command=lambda k=tf_key: self._set_timeframe(k),
            )
            btn.pack(side=tk.LEFT, padx=(0, 3))
            self._tf_buttons[tf_key] = btn

        tk.Label(fbar, text="Качество:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(16, 4))
        self.qlt_var = tk.StringVar(value="Все")
        self.qlt_cb = ttk.Combobox(
            fbar,
            textvariable=self.qlt_var,
            values=["Все"] + [QUALITY_NAMES[q] for q in ALL_QUALITIES],
            width=10,
            state="readonly",
        )
        self.qlt_cb.pack(side=tk.LEFT)
        self.qlt_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_filter_changed())

        tk.Label(fbar, text="Заточка:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(12, 4))
        self.min_upg_var = tk.StringVar(value="+0")
        min_cb = ttk.Combobox(fbar, textvariable=self.min_upg_var, values=UPGRADE_LABELS, width=4, state="readonly")
        min_cb.pack(side=tk.LEFT)
        min_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_filter_changed("min"))

        tk.Label(fbar, text="–", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=2)
        self.max_upg_var = tk.StringVar(value="+15")
        max_cb = ttk.Combobox(fbar, textvariable=self.max_upg_var, values=UPGRADE_LABELS, width=4, state="readonly")
        max_cb.pack(side=tk.LEFT)
        max_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_filter_changed("max"))

        self.reset_filters_btn = ttk.Button(fbar, text="Сброс", width=6, command=self._reset_item_filters)
        self.reset_filters_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.tier_badge_lbl = tk.Label(fbar, text="", bg=BG_PANEL, fg=ACCENT_YELLOW, font=("Segoe UI", 8, "bold"))
        self.tier_badge_lbl.pack(side=tk.RIGHT)

        # 3. 4 KPI Metric Cards
        cards_row = tk.Frame(self.detail_frame, bg=BG_ROOT)
        cards_row.pack(fill=tk.X, pady=(0, 4))
        for col in range(4):
            cards_row.columnconfigure(col, weight=1, uniform="kpi")

        self._kpi_cards: list[tuple[tk.Label, tk.Label]] = []
        card_titles = (
            "Стакан (Аукцион)",
            "Медиана рынка",
            "Диапазон (период)",
            "Ликвидность",
        )
        for idx, c_title in enumerate(card_titles):
            card = tk.Frame(cards_row, bg=BG_CARD, highlightbackground=BORDER_SUBTLE, highlightthickness=1, padx=10, pady=7)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0, 4 if idx < 3 else 0))
            tk.Label(card, text=c_title, bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill=tk.X)
            val_lbl = tk.Label(card, text="—", bg=BG_CARD, fg=FG_TEXT, font=("Segoe UI", 12, "bold"), anchor="w")
            val_lbl.pack(fill=tk.X, pady=(2, 2))
            sub_lbl = tk.Label(card, text="—", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 8), anchor="w")
            sub_lbl.pack(fill=tk.X)
            self._kpi_cards.append((val_lbl, sub_lbl))

        # 4. Chart + Bottom Tables PanedWindow
        vpw = ttk.PanedWindow(self.detail_frame, orient=tk.VERTICAL)
        vpw.pack(fill=tk.BOTH, expand=True)

        self.chart = PriceHistoryChart(vpw)
        vpw.add(self.chart, weight=3)

        nb_wrap = tk.Frame(vpw, bg=BG_PANEL)
        vpw.add(nb_wrap, weight=3)

        self.detail_nb = ttk.Notebook(nb_wrap)
        self.detail_nb.pack(fill=tk.BOTH, expand=True)

        sales_tab = tk.Frame(self.detail_nb, bg=BG_PANEL)
        ob_tab = tk.Frame(self.detail_nb, bg=BG_PANEL)
        tiers_tab = tk.Frame(self.detail_nb, bg=BG_PANEL)
        self.detail_nb.add(sales_tab, text="История продаж (0)")
        self.detail_nb.add(ob_tab, text="Стакан аукциона (0)")
        self.detail_nb.add(tiers_tab, text="Сводка по тирам (0)")

        self._build_sales_tab(sales_tab)
        self._build_order_book_tab(ob_tab)
        self._build_tiers_tab(tiers_tab)
        self._refresh_timeframe_buttons()

    def _build_sales_tab(self, parent: tk.Frame) -> None:
        cols = [
            ("time", "Дата и время", 120, tk.W),
            ("ago", "Когда", 95, tk.CENTER),
            ("unit_price", "Цена/шт", 105, tk.E),
            ("price", "Сумма", 110, tk.E),
            ("amount", "Шт", 52, tk.CENTER),
            ("variant", "Вариант", 180, tk.W),
            ("diff_pct", "От мед.", 82, tk.E),
        ]
        self.sales_tree = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=self.sales_tree.yview)
        self.sales_tree.configure(yscrollcommand=vsb.set)
        self.sales_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in cols:
            self.sales_tree.heading(col_id, text=title, command=lambda c=col_id: self._sort_sales_by(c))
            self.sales_tree.column(col_id, width=width, anchor=anchor, minwidth=45)

        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.sales_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.sales_tree.tag_configure("sale_low", foreground=ACCENT_GREEN)
        self.sales_tree.tag_configure("sale_high", foreground=ACCENT_RED)
        self.sales_tree.bind("<Double-1>", lambda _e: self._copy_selected_name())

    def _build_order_book_tab(self, parent: tk.Frame) -> None:
        top = tk.Frame(parent, bg=BG_PANEL, padx=8, pady=4)
        top.pack(fill=tk.X)
        self.show_bids_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            top,
            text="Показывать ставки без выкупа",
            variable=self.show_bids_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            command=self._render_item_detail,
        ).pack(side=tk.LEFT)
        self.ob_summary_lbl = tk.Label(top, text="", bg=BG_PANEL, fg=FG_MUTED, font=("Consolas", 8))
        self.ob_summary_lbl.pack(side=tk.RIGHT)

        cols = [
            ("rank", "#", 46, tk.CENTER),
            ("type", "Тип", 68, tk.CENTER),
            ("unit_buyout", "Цена/шт", 95, tk.E),
            ("buyout_price", "Выкуп", 100, tk.E),
            ("bid", "Ставка", 95, tk.E),
            ("amount", "Шт", 48, tk.CENTER),
            ("cum_amount", "Σ шт", 56, tk.CENTER),
            ("depth", "Глубина", 84, tk.CENTER),
            ("diff_pct", "От мед.", 74, tk.E),
            ("variant", "Вариант", 150, tk.W),
            ("end_time", "До конца", 72, tk.CENTER),
        ]
        wrap = tk.Frame(parent, bg=BG_PANEL)
        wrap.pack(fill=tk.BOTH, expand=True)
        self.ob_tree = ttk.Treeview(wrap, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(wrap, orient=tk.VERTICAL, command=self.ob_tree.yview)
        self.ob_tree.configure(yscrollcommand=vsb.set)
        self.ob_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in cols:
            self.ob_tree.heading(col_id, text=title, command=lambda c=col_id: self._sort_ob_by(c))
            self.ob_tree.column(col_id, width=width, anchor=anchor, minwidth=40)

        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.ob_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.ob_tree.tag_configure("ob_profitable", foreground=ACCENT_GREEN)
        self.ob_tree.tag_configure("ob_near", foreground=FG_TEXT)
        self.ob_tree.tag_configure("ob_above", foreground=FG_MUTED)
        self.ob_tree.tag_configure("ob_overpriced", foreground="#6B7280")
        self.ob_tree.tag_configure("ob_bid", foreground=ACCENT_YELLOW)
        self.ob_tree.bind("<Double-1>", lambda _e: self._copy_selected_name())

    def _build_tiers_tab(self, parent: tk.Frame) -> None:
        tk.Label(
            parent,
            text="Нажмите на строку тира, чтобы отфильтровать график, историю и стакан по этому тиру (повторный клик — сброс).",
            bg=BG_PANEL,
            fg=FG_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            padx=8,
            pady=4,
        ).pack(fill=tk.X)

        cols = [
            ("tier", "Тир", 120, tk.W),
            ("lots", "Лотов", 55, tk.CENTER),
            ("units", "Шт", 55, tk.CENTER),
            ("min_buyout", "Мин. выкуп", 98, tk.E),
            ("median", "Медиана", 98, tk.E),
            ("range", "Мин–Макс", 150, tk.E),
            ("s24", "24ч", 50, tk.CENTER),
            ("s7", "7д", 50, tk.CENTER),
            ("stotal", "Всего", 56, tk.CENTER),
            ("vol", "Волат. %", 72, tk.E),
        ]
        wrap = tk.Frame(parent, bg=BG_PANEL)
        wrap.pack(fill=tk.BOTH, expand=True)
        self.tiers_tree = ttk.Treeview(wrap, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(wrap, orient=tk.VERTICAL, command=self.tiers_tree.yview)
        self.tiers_tree.configure(yscrollcommand=vsb.set)
        self.tiers_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in cols:
            self.tiers_tree.heading(col_id, text=title)
            self.tiers_tree.column(col_id, width=width, anchor=anchor, minwidth=40)

        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.tiers_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.tiers_tree.tag_configure("tier_active", background="#1E3A5F")
        self.tiers_tree.bind("<ButtonRelease-1>", self._on_tier_row_click)

    # --- Public Lifecycle & Integration ---

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._catalog_dirty = False
            self.refresh_catalog(force=True)
            if self._selected_item_id:
                self._render_item_detail()
            if self.auto_var.get():
                self._start_auto_timer()
        else:
            self._cancel_auto_timer()

    def open_item(self, item_id: str, tier: tuple[int, int] | None = None, force_fetch: bool = False) -> None:
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return
        self._selected_item_id = item_id
        self._only_tier = tier
        if tier is not None:
            if item.category == "artefact":
                self.qlt_var.set(QUALITY_NAMES.get(tier[0], "Все"))
            else:
                self.qlt_var.set("Все")
            self.min_upg_var.set(f"+{tier[1]}")
            self.max_upg_var.set(f"+{tier[1]}")
        else:
            self.qlt_var.set("Все")
            self.min_upg_var.set("+0")
            self.max_upg_var.set("+15")

        if self.cat_tree.exists(item_id):
            self.cat_tree.selection_set(item_id)
            self.cat_tree.see(item_id)

        self._show_detail_frame()
        self._render_item_detail()

        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        meta = self.cache.get_history_meta(item_id, mode=self.config.mode, region=self.config.region)
        now_ts = datetime.now().timestamp()
        lots_stale = cached_lots is None or (now_ts - cached_lots[0] > 30.0)
        hist_stale = meta["ts"] is None or (now_ts - meta["ts"] > self.cache.history_ttl_sec)
        needs_deep = (
            meta["covered_days"] < 30.0
            and (meta["total"] is None or meta["total"] > meta["count"])
        )
        if force_fetch or lots_stale or hist_stale or needs_deep:
            self.refresh_selected(
                force_history=force_fetch or hist_stale,
                prompt_credentials=True,
                ensure_deep_days=45,
            )

        if self._active and self.auto_var.get():
            self._start_auto_timer()

    def _load_deeper_history(self) -> None:
        if not self._selected_item_id:
            return
        meta = self.cache.get_history_meta(self._selected_item_id, mode=self.config.mode, region=self.config.region)
        cov = meta["covered_days"]
        if cov < 40.0:
            next_days = 45
        elif cov < 110.0:
            next_days = 120
        elif cov < 330.0:
            next_days = 365
        else:
            next_days = min(1825, max(365, int(cov * 2)))
        self.refresh_selected(force_history=False, prompt_credentials=True, ensure_deep_days=next_days)

    def refresh_selected(
        self,
        force_history: bool = True,
        prompt_credentials: bool = True,
        ensure_deep_days: int | None = None,
    ) -> None:
        if not self._selected_item_id:
            return
        if prompt_credentials:
            self._on_sync_config()
            if not self._on_ensure_credentials():
                return
        elif self.config.mode == "prod" and not (
            self.config.bearer_token or (self.config.client_id and self.config.client_secret)
        ):
            self.auto_var.set(False)
            self._cancel_auto_timer()
            self._on_status("Автообновление остановлено: задайте ключи Prod API в ⚙ API.")
            return

        if not self.monitor.is_running:
            self.api.configure(
                mode=self.config.mode,
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                bearer_token=self.config.bearer_token,
                speed=self.config.speed,
            )

        item_id = self._selected_item_id
        self._req_seq += 1
        req_seq = self._req_seq
        cfg_snap = self.config.snapshot()
        self.refresh_btn.configure(state=tk.DISABLED)
        self.deeper_btn.configure(state=tk.DISABLED)
        self.item_sub_lbl.configure(text="Загрузка актуального стакана и истории продаж...", fg=ACCENT_YELLOW)

        def _worker() -> None:
            err_msg: str | None = None
            try:
                self.monitor.fetch_item_snapshot(
                    item_id,
                    cfg_snap,
                    max_lots=600,
                    stop_event=self._stop_event,
                    fetch_history_if_missing=True,
                    force_refresh_history=force_history,
                    save_cache=True,
                    merge_history=True,
                )
            except Exception as exc:
                err_msg = str(exc)

            if err_msg is not None or self._stop_event.is_set():
                def _on_err() -> None:
                    if not self.winfo_exists() or req_seq != self._req_seq:
                        return
                    self.refresh_btn.configure(state=tk.NORMAL)
                    self.deeper_btn.configure(state=tk.NORMAL)
                    if err_msg is not None:
                        self.item_sub_lbl.configure(text=f"Ошибка обновления: {err_msg}", fg=ACCENT_RED)
                        self._on_status(f"Ошибка обновления предмета: {err_msg}")
                try:
                    self.after(0, _on_err)
                except Exception:
                    pass
                return

            def _stage1_done() -> None:
                if not self.winfo_exists() or req_seq != self._req_seq:
                    return
                self._history_summary = self.cache.get_history_summary_map(
                    mode=self.config.mode, region=self.config.region
                )
                self._render_catalog_list()
                if self._selected_item_id == item_id:
                    self._render_item_detail()

            try:
                self.after(0, _stage1_done)
            except Exception:
                return

            if ensure_deep_days is not None and not self._stop_event.is_set():
                meta = self.cache.get_history_meta(item_id, mode=cfg_snap.mode, region=cfg_snap.region)
                has_more = meta["total"] is None or meta["total"] > meta["count"]
                if meta["covered_days"] < (ensure_deep_days - 2) and has_more:
                    def _on_deep_progress(done: int, tot: int, msg: str) -> None:
                        def _upd() -> None:
                            if self.winfo_exists() and req_seq == self._req_seq:
                                self.item_sub_lbl.configure(
                                    text=f"Догрузка истории до {ensure_deep_days}д ({done}/{tot}): {msg}",
                                    fg=ACCENT_YELLOW,
                                )
                        try:
                            self.after(0, _upd)
                        except Exception:
                            pass

                    try:
                        self.monitor.fetch_deep_history(
                            item_id,
                            cfg_snap,
                            target_days=ensure_deep_days,
                            max_requests=16,
                            stop_event=self._stop_event,
                            on_progress=_on_deep_progress,
                            save_cache=True,
                        )
                    except Exception as exc:
                        err_msg = str(exc)

            def _all_done() -> None:
                if not self.winfo_exists() or req_seq != self._req_seq:
                    return
                self.refresh_btn.configure(state=tk.NORMAL)
                if err_msg is not None:
                    self.deeper_btn.configure(state=tk.NORMAL)
                    self.item_sub_lbl.configure(text=f"Ошибка догрузки истории: {err_msg}", fg=ACCENT_RED)
                    self._on_status(f"Ошибка догрузки истории: {err_msg}")
                else:
                    self._history_summary = self.cache.get_history_summary_map(
                        mode=self.config.mode, region=self.config.region
                    )
                    self._render_catalog_list()
                    if self._selected_item_id == item_id:
                        self._render_item_detail()

            try:
                self.after(0, _all_done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def on_context_changed(self) -> None:
        self.refresh_catalog()
        if self._selected_item_id:
            self._render_item_detail()
            if self._active:
                has_creds = self.config.mode != "prod" or bool(
                    self.config.bearer_token or (self.config.client_id and self.config.client_secret)
                )
                if has_creds:
                    self.refresh_selected(force_history=True, prompt_credentials=False)

    def on_watchlist_changed(self) -> None:
        self._update_watchlist_btn()
        if self.only_wl_var.get():
            self._render_catalog_list()

    def refresh_catalog(self, force: bool = False) -> None:
        if not force and not self._active:
            self._catalog_dirty = True
            return
        self._catalog_dirty = False
        self._history_summary = self.cache.get_history_summary_map(mode=self.config.mode, region=self.config.region)
        counts = {k: c for k, _, c in self.catalog.category_counts()}
        total_cnt = len(self.catalog.items)
        cat_values = [f"Все категории ({total_cnt})"]
        self._cat_label_to_key = {cat_values[0]: "all"}
        for cat_key in CATEGORY_ORDER:
            lbl = f"{CATEGORY_RU[cat_key]} ({counts.get(cat_key, 0)})"
            cat_values.append(lbl)
            self._cat_label_to_key[lbl] = cat_key
        cur_key = self._cat_label_to_key.get(self.cat_filter_var.get(), "all")
        self.cat_filter_cb.configure(values=cat_values)
        for lbl, key in self._cat_label_to_key.items():
            if key == cur_key:
                self.cat_filter_var.set(lbl)
                break
        else:
            self.cat_filter_var.set(cat_values[0])
        self._render_catalog_list()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._cancel_auto_timer()
        if hasattr(self, "chart"):
            self.chart.cancel_pending()
        for aid_attr in ("_search_after_id", "_copy_reset_id"):
            aid = getattr(self, aid_attr, None)
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, aid_attr, None)

    # --- Catalog Helpers ---

    def _schedule_catalog_filter(self) -> None:
        if self._search_after_id is not None:
            try:
                self.after_cancel(self._search_after_id)
            except Exception:
                pass
        self._search_after_id = self.after(120, self._render_catalog_list)

    def _sort_catalog_by(self, col: str) -> None:
        if self._cat_sort_col == col:
            self._cat_sort_desc = not self._cat_sort_desc
        else:
            self._cat_sort_col = col
            self._cat_sort_desc = col != "name"
        self._render_catalog_list()

    def _render_catalog_list(self) -> None:
        self._search_after_id = None
        cat_key = self._cat_label_to_key.get(self.cat_filter_var.get(), "all")
        rarity_key = self._rarity_label_to_key.get(self.rarity_filter_var.get(), "all")
        wl_ids = set(self.config.watchlist.keys())

        all_matched = filter_and_sort_catalog(
            self.catalog.items,
            query=self.cat_search_var.get(),
            category=cat_key,
            rarity=rarity_key,
            watchlist_ids=wl_ids,
            only_watchlist=self.only_wl_var.get(),
            history_summary=self._history_summary,
            only_cached=self.only_cached_var.get(),
            sort_col=self._cat_sort_col,
            sort_desc=self._cat_sort_desc,
        )
        self._catalog_rows = all_matched[:CATALOG_ROW_LIMIT]
        self.cat_count_lbl.configure(text=f"{len(all_matched)} из {len(self.catalog.items)}")
        if len(all_matched) > CATALOG_ROW_LIMIT:
            self.cat_trunc_lbl.configure(
                text=f"Показаны первые {CATALOG_ROW_LIMIT} из {len(all_matched)} — уточните поиск."
            )
        else:
            self.cat_trunc_lbl.configure(text="")

        self.cat_tree.delete(*self.cat_tree.get_children())
        for it in self._catalog_rows:
            rec = self._history_summary.get(it.item_id)
            price_txt = _fmt_rub(rec[0]) if (rec is not None and rec[0] is not None and rec[0] > 0) else "—"
            sales_txt = str(rec[1]) if (rec is not None and rec[1] > 0) else "—"
            prefix = "★ " if it.item_id in wl_ids else ""
            tags: tuple[str, ...] = ()
            col_hex = get_rarity_hex(it.category, it.color)
            if col_hex is not None:
                tags = (f"rarity_{(it.color or 'DEFAULT').upper()}",)
            elif it.item_id in wl_ids:
                tags = ("wl_item",)
            self.cat_tree.insert(
                "",
                tk.END,
                iid=it.item_id,
                values=(f"{prefix}{it.name_ru}", price_txt, sales_txt),
                tags=tags,
            )
        if self._selected_item_id and self.cat_tree.exists(self._selected_item_id):
            self.cat_tree.selection_set(self._selected_item_id)

    def _on_catalog_select(self, _event=None) -> None:
        sel = self.cat_tree.selection()
        if not sel:
            return
        item_id = sel[0]
        if item_id != self._selected_item_id:
            self.open_item(item_id)

    def _on_copy_catalog_name(self, _event=None) -> None:
        sel = self.cat_tree.selection()
        if not sel:
            return
        it = self.catalog.by_id.get(sel[0])
        if it is None:
            return
        self.clipboard_clear()
        self.clipboard_append(it.name_ru)
        self._on_status(f"Скопировано в буфер обмена: {it.name_ru}")

    # --- Detail View Helpers ---

    def _show_detail_frame(self) -> None:
        if self.empty_frame.winfo_ismapped():
            self.empty_frame.pack_forget()
        if not self.detail_frame.winfo_ismapped():
            self.detail_frame.pack(fill=tk.BOTH, expand=True)

    def _update_watchlist_btn(self) -> None:
        if not self._selected_item_id:
            return
        in_wl = self._selected_item_id in self.config.watchlist
        self.wl_btn.configure(text="★ В избранном" if in_wl else "☆ В избранное")

    def _toggle_selected_watchlist(self) -> None:
        if not self._selected_item_id:
            return
        self._on_toggle_watchlist(self._selected_item_id)
        self._update_watchlist_btn()
        self._render_catalog_list()

    def _copy_selected_name(self) -> None:
        if not self._selected_item_id:
            return
        it = self.catalog.by_id.get(self._selected_item_id)
        if it is None:
            return
        self.clipboard_clear()
        self.clipboard_append(it.name_ru)
        self._on_status(f"Скопировано в буфер обмена: {it.name_ru}")
        if self._copy_reset_id is not None:
            try:
                self.after_cancel(self._copy_reset_id)
            except Exception:
                pass
        self.copy_btn.configure(text="✓ Скопировано")

        def _restore() -> None:
            self._copy_reset_id = None
            if self.winfo_exists():
                self.copy_btn.configure(text="📋 Копировать")

        self._copy_reset_id = self.after(1200, _restore)

    def _set_timeframe(self, tf: str) -> None:
        self._timeframe = tf
        self._refresh_timeframe_buttons()
        self._render_item_detail()

    def _refresh_timeframe_buttons(self) -> None:
        for tf_key, btn in self._tf_buttons.items():
            if tf_key == self._timeframe:
                btn.configure(bg="#2563EB", fg="#FFFFFF", activebackground="#1D4ED8", activeforeground="#FFFFFF")
            else:
                btn.configure(bg=BG_INPUT, fg=FG_MUTED, activebackground=BG_HOVER, activeforeground=FG_TEXT)

    def _on_filter_changed(self, changed: str | None = None) -> None:
        self._only_tier = None
        lo = _parse_upgrade_str(self.min_upg_var.get(), MIN_UPGRADE_LEVEL)
        hi = _parse_upgrade_str(self.max_upg_var.get(), MAX_UPGRADE_LEVEL)
        if lo > hi:
            if changed == "min":
                hi = lo
                self.max_upg_var.set(f"+{hi}")
            else:
                lo = hi
                self.min_upg_var.set(f"+{lo}")
        self._render_item_detail()

    def _reset_item_filters(self) -> None:
        self._only_tier = None
        self.qlt_var.set("Все")
        self.min_upg_var.set("+0")
        self.max_upg_var.set("+15")
        self._render_item_detail()

    def _selected_quality_filter(self) -> list[int] | None:
        val = self.qlt_var.get()
        for q, name in QUALITY_NAMES.items():
            if name == val:
                return [q]
        return None

    def _sort_sales_by(self, col: str) -> None:
        if self._sales_sort_col == col:
            self._sales_sort_desc = not self._sales_sort_desc
        else:
            self._sales_sort_col = col
            self._sales_sort_desc = col in ("time", "ago", "unit_price", "price")
        self._render_sales_table()

    def _sort_ob_by(self, col: str) -> None:
        if self._ob_sort_col == col:
            self._ob_sort_desc = not self._ob_sort_desc
        else:
            self._ob_sort_col = col
            self._ob_sort_desc = col in ("amount", "cum_amount", "buyout_price", "bid")
        self._render_order_book_table()

    def _on_tier_row_click(self, _event=None) -> None:
        sel = self.tiers_tree.selection()
        if not sel or self._current_analytics is None:
            return
        iid = sel[0]
        for row in self._current_analytics.tier_rows:
            if f"t_{row.tier[0]}_{row.tier[1]}" == iid:
                if self._only_tier == row.tier:
                    self._only_tier = None
                else:
                    self._only_tier = row.tier
                self._render_item_detail()
                return

    def _render_item_detail(self) -> None:
        item_id = self._selected_item_id
        if not item_id:
            return
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return

        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        lots = cached_lots[2] if cached_lots is not None else []
        total_lots = cached_lots[1] if cached_lots is not None else 0
        lots_ts = cached_lots[0] if cached_lots is not None else None

        history_prices = self.cache.get_history_any_age(item_id, mode=self.config.mode, region=self.config.region)
        hist_meta = self.cache.get_history_meta(item_id, mode=self.config.mode, region=self.config.region)
        hist_ts = hist_meta["ts"]

        # Header
        title_fg = get_rarity_hex(item.category, item.color) or FG_TEXT
        if item.category == "artefact":
            sel_q = self._only_tier[0] if self._only_tier is not None else (
                self._selected_quality_filter()[0] if self._selected_quality_filter() else None
            )
            if sel_q is not None:
                title_fg = get_rarity_hex("artefact", item.color, qlt=sel_q) or title_fg
        self.item_title_lbl.configure(text=item.name_ru, fg=title_fg)

        lots_txt = f"Стакан: {datetime.fromtimestamp(lots_ts).strftime('%H:%M:%S')}" if lots_ts else "Стакан: нет кэша"
        if hist_ts:
            cov_days = hist_meta["covered_days"]
            cov_str = f"{round(cov_days)}д" if cov_days >= 1.0 else f"{max(1, round(cov_days * 24))}ч"
            if hist_meta["sampled"] and hist_meta["total"]:
                hist_txt = (
                    f"История: {cov_str} ({hist_meta['count']} шт., выборка из {format_compact_price(hist_meta['total'])})"
                )
            else:
                hist_txt = f"История: {cov_str} ({hist_meta['count']} шт.)"
        else:
            hist_txt = "История: нет кэша"
        self.item_sub_lbl.configure(
            text=f"{item.category_ru}  •  ID: {item.item_id}  •  {self.config.mode.upper()} / {self.config.region.upper()}  •  {lots_txt}  •  {hist_txt}",
            fg=FG_MUTED,
        )
        all_loaded = (
            hist_meta["total"] is not None
            and not hist_meta["sampled"]
            and hist_meta["count"] >= hist_meta["total"]
        )
        self.deeper_btn.configure(state=tk.DISABLED if all_loaded else tk.NORMAL)
        self._update_watchlist_btn()

        # Enable quality filter only for artefacts
        if item.category == "artefact":
            self.qlt_cb.configure(state="readonly")
        else:
            self.qlt_var.set("Все")
            self.qlt_cb.configure(state=tk.DISABLED)

        allowed_q = self._selected_quality_filter()
        min_upg = _parse_upgrade_str(self.min_upg_var.get(), MIN_UPGRADE_LEVEL)
        max_upg = _parse_upgrade_str(self.max_upg_var.get(), MAX_UPGRADE_LEVEL)
        filters_active = self._only_tier is not None or allowed_q is not None or min_upg > 0 or max_upg < 15
        self.reset_filters_btn.configure(state=tk.NORMAL if filters_active else tk.DISABLED)

        analytics = analyze_item_market(
            lots,
            history_prices,
            timeframe=self._timeframe,
            only_tier=self._only_tier,
            allowed_qualities=allowed_q,
            min_upgrade=min_upg,
            max_upgrade=max_upg,
            item=item,
        )
        self._current_analytics = analytics

        if self._only_tier is not None:
            match_row = next((r for r in analytics.tier_rows if r.tier == self._only_tier), None)
            lbl = match_row.tier_label if match_row else f"{self._only_tier}"
            self.tier_badge_lbl.configure(text=f"Фильтр тира: {lbl}")
        else:
            self.tier_badge_lbl.configure(text="")

        # Order book (apply only_tier or quality/upgrade filter on lots)
        ob_lots = lots
        if self._only_tier is None and (allowed_q is not None or min_upg > 0 or max_upg < 15):
            ob_lots = []
            for lt in lots:
                add = lt.get("additional") or {}
                qlt = int(add.get("qlt") or 0)
                lvl = int(add.get("ptn") or add.get("upgrade_level") or 0)
                if item.category == "artefact" and allowed_q is not None and qlt not in allowed_q:
                    continue
                if lvl < min_upg or lvl > max_upg:
                    continue
                ob_lots.append(lt)

        ob_entries, ob_summary = build_order_book(
            item_id=item_id,
            lots=ob_lots,
            total_lots=total_lots if self._only_tier is None else len(ob_lots),
            only_tier=self._only_tier,
            market_unit=analytics.median_sale,
            market_source="медиана" if analytics.median_sale else "",
            history_prices=history_prices,
            commission_pct=self.config.commission_pct,
            include_bid_only=self.show_bids_var.get(),
        )
        self._current_ob_entries = ob_entries

        # Update 4 KPI cards
        if ob_summary.min_unit is not None:
            c1_val = f"{_fmt_rub(ob_summary.min_unit)} ₽"
            sp = (
                f" ({ob_summary.spread_to_second_pct:+.1f}%)"
                if ob_summary.spread_to_second_pct is not None
                else ""
            )
            second_part = f"2-й: {_fmt_rub(ob_summary.second_unit)}{sp}" if ob_summary.second_unit is not None else "2-й: —"
            c1_sub = f"{second_part} | {ob_summary.buyout_lots_all} вык. / {ob_summary.bid_only_lots} ставок"
        else:
            c1_val = "Нет выкупа" if ob_summary.bid_only_lots > 0 else "Нет лотов"
            c1_sub = f"Ставок без выкупа: {ob_summary.bid_only_lots}"
        self._kpi_cards[0][0].configure(text=c1_val, fg=ACCENT_GREEN if ob_summary.min_unit else FG_MUTED)
        self._kpi_cards[0][1].configure(text=c1_sub)

        if analytics.median_sale is not None:
            c2_val = f"{_fmt_rub(analytics.median_sale)} ₽"
            p_rng = (
                f"P25–P75: {_fmt_rub(analytics.p25_sale or 0)}–{_fmt_rub(analytics.p75_sale or 0)}"
                if analytics.p25_sale is not None and analytics.p75_sale is not None
                else "P25–P75: —"
            )
            vol_txt = f" | вол. {analytics.volatility_pct:.0f}%" if analytics.volatility_pct is not None else ""
            c2_sub = f"{p_rng}{vol_txt}"
        else:
            c2_val = "—"
            c2_sub = "Недостаточно продаж"
        self._kpi_cards[1][0].configure(text=c2_val, fg=ACCENT_BLUE if analytics.median_sale else FG_MUTED)
        self._kpi_cards[1][1].configure(text=c2_sub)

        if analytics.min_sale is not None and analytics.max_sale is not None:
            c3_val = f"{format_compact_price(analytics.min_sale)} – {format_compact_price(analytics.max_sale)} ₽"
            c3_sub = f"Средняя: {_fmt_rub(analytics.mean_sale or 0)} ₽"
        else:
            c3_val = "—"
            c3_sub = "Нет сделок за период"
        self._kpi_cards[2][0].configure(text=c3_val)
        self._kpi_cards[2][1].configure(text=c3_sub)

        if hist_meta["sampled"] and hist_meta["total"]:
            c4_val = f"~{analytics.sales_24h}+ за 24ч"
            c4_sub = (
                f"выборка {hist_meta['count']} из {format_compact_price(hist_meta['total'])} "
                f"({analytics.units_sold_period} шт/пер.)"
            )
        else:
            c4_val = f"{analytics.sales_24h} за 24ч"
            c4_sub = f"7д: {analytics.sales_7d} | всего: {analytics.sales_total} ({analytics.units_sold_period} шт/пер.)"
        self._kpi_cards[3][0].configure(text=c4_val)
        self._kpi_cards[3][1].configure(text=c4_sub)

        # Chart
        self.chart.set_data(
            analytics.filtered_sales,
            item=item,
            median_unit=analytics.median_sale,
            p25_unit=analytics.p25_sale,
            p75_unit=analytics.p75_sale,
            min_buyout_unit=ob_summary.min_unit,
            timeframe=self._timeframe,
        )

        # Bottom Tables
        self._render_sales_table()
        self._render_order_book_table(ob_summary)
        self._render_tiers_table(item)

    def _render_sales_table(self) -> None:
        self.sales_tree.delete(*self.sales_tree.get_children())
        if self._current_analytics is None or not self._selected_item_id:
            self.detail_nb.tab(0, text="История продаж (0)")
            return

        item = self.catalog.by_id.get(self._selected_item_id)
        rows = sort_sales_records(self._current_analytics.filtered_sales, self._sales_sort_col, self._sales_sort_desc)
        for idx, rec in enumerate(rows):
            diff_txt = f"{rec.diff_median_pct:+.1f}%" if rec.diff_median_pct is not None else "—"
            tags: tuple[str, ...] = ()
            if item is not None and item.category == "artefact":
                col = get_rarity_hex("artefact", item.color, qlt=rec.tier[0])
                if col:
                    from catalog import QLT_TO_RANK
                    tags = (f"rarity_{QLT_TO_RANK[rec.tier[0]]}",)
            elif rec.diff_median_pct is not None:
                if rec.diff_median_pct <= -10.0:
                    tags = ("sale_low",)
                elif rec.diff_median_pct >= 20.0:
                    tags = ("sale_high",)
            self.sales_tree.insert(
                "",
                tk.END,
                iid=f"s_{idx}",
                values=(
                    rec.local_time_str,
                    rec.time_ago,
                    _fmt_rub(rec.unit_price),
                    f"{_fmt_rub(rec.price)} ₽",
                    rec.amount,
                    rec.variant_str or "—",
                    diff_txt,
                ),
                tags=tags,
            )
        self.detail_nb.tab(0, text=f"История продаж ({len(rows)})")

    def _render_order_book_table(self, ob_summary=None) -> None:
        self.ob_tree.delete(*self.ob_tree.get_children())
        if not self._selected_item_id:
            self.detail_nb.tab(1, text="Стакан аукциона (0)")
            return

        item = self.catalog.by_id.get(self._selected_item_id)
        entries = sort_order_book_entries(self._current_ob_entries, self._ob_sort_col, self._ob_sort_desc)
        for e in entries:
            if e.is_bid_only:
                typ = "Ставка"
                unit_txt = "—"
                bo_txt = "—"
                bid_val = max(e.current_price, e.start_price)
                bid_txt = f"{_fmt_rub(bid_val)} ₽" if bid_val > 0 else "—"
                depth_txt = "—"
                diff_txt = "—"
                tags: tuple[str, ...] = ("ob_bid",)
            else:
                typ = "Выкуп"
                unit_txt = _fmt_rub(e.unit_buyout)
                bo_txt = f"{_fmt_rub(e.buyout_price)} ₽"
                bid_val = max(e.current_price, e.start_price)
                bid_txt = f"{_fmt_rub(bid_val)} ₽" if bid_val > 0 else "—"
                depth_txt = format_depth_bar(e.depth_ratio)
                diff_txt = f"{e.diff_market_pct:+.1f}%" if e.diff_market_pct is not None else "—"
                if item is not None and item.category == "artefact":
                    from catalog import QLT_TO_RANK
                    tags = (f"rarity_{QLT_TO_RANK.get(e.tier[0], 'DEFAULT')}",)
                elif e.is_profitable:
                    tags = ("ob_profitable",)
                elif e.diff_market_pct is not None and e.diff_market_pct <= 0.0:
                    tags = ("ob_near",)
                elif e.diff_market_pct is not None and e.diff_market_pct > 25.0:
                    tags = ("ob_overpriced",)
                else:
                    tags = ("ob_above",)

            self.ob_tree.insert(
                "",
                tk.END,
                iid=f"mob_{e.rank}",
                values=(
                    e.rank,
                    typ,
                    unit_txt,
                    bo_txt,
                    bid_txt,
                    e.amount,
                    e.cum_amount if not e.is_bid_only else "—",
                    depth_txt,
                    diff_txt,
                    e.variant_str or "—",
                    e.end_time_str,
                ),
                tags=tags,
            )

        if ob_summary is not None:
            self.ob_summary_lbl.configure(
                text=f"Выкупов: {ob_summary.shown_lots} ({ob_summary.shown_units} шт) | Ставок: {ob_summary.bid_only_lots}"
            )
        self.detail_nb.tab(1, text=f"Стакан аукциона ({len(entries)})")

    def _render_tiers_table(self, item: ItemInfo) -> None:
        self.tiers_tree.delete(*self.tiers_tree.get_children())
        if self._current_analytics is None:
            self.detail_nb.tab(2, text="Сводка по тирам (0)")
            return

        rows = self._current_analytics.tier_rows
        for r in rows:
            min_bo = _fmt_rub(r.min_buyout_unit) if r.min_buyout_unit is not None else "—"
            med = _fmt_rub(r.median_unit) if r.median_unit is not None else "—"
            rng = (
                f"{format_compact_price(r.min_sale_unit)}–{format_compact_price(r.max_sale_unit)}"
                if r.min_sale_unit is not None and r.max_sale_unit is not None
                else "—"
            )
            vol = f"{r.volatility_pct:.0f}%" if r.volatility_pct is not None else "—"
            tags_list: list[str] = []
            if item.category == "artefact":
                from catalog import QLT_TO_RANK
                tags_list.append(f"rarity_{QLT_TO_RANK.get(r.tier[0], 'DEFAULT')}")
            if self._only_tier == r.tier:
                tags_list.append("tier_active")
            self.tiers_tree.insert(
                "",
                tk.END,
                iid=f"t_{r.tier[0]}_{r.tier[1]}",
                values=(
                    r.tier_label,
                    r.active_lots,
                    r.active_units,
                    min_bo,
                    med,
                    rng,
                    r.sales_24h,
                    r.sales_7d,
                    r.sales_total,
                    vol,
                ),
                tags=tuple(tags_list),
            )
        self.detail_nb.tab(2, text=f"Сводка по тирам ({len(rows)})")

    # --- Auto-Refresh Timer ---

    def _on_auto_toggle(self) -> None:
        if self.auto_var.get() and self._active and self._selected_item_id:
            self._start_auto_timer()
        else:
            self._cancel_auto_timer()

    def _start_auto_timer(self) -> None:
        self._cancel_auto_timer()
        self._auto_remaining_sec = _parse_interval_sec(self.auto_interval_var.get())
        self.auto_cd_lbl.configure(text=f"{self._auto_remaining_sec}с")
        self._auto_after_id = self.after(1000, self._on_auto_tick)

    def _cancel_auto_timer(self) -> None:
        if self._auto_after_id is not None:
            try:
                self.after_cancel(self._auto_after_id)
            except Exception:
                pass
            self._auto_after_id = None
        if hasattr(self, "auto_cd_lbl") and self.winfo_exists():
            self.auto_cd_lbl.configure(text="")

    def _on_auto_tick(self) -> None:
        self._auto_after_id = None
        if not self.winfo_exists() or not self._active or not self.auto_var.get() or not self._selected_item_id:
            return
        self._auto_remaining_sec -= 1
        if self._auto_remaining_sec <= 0:
            self.refresh_selected(force_history=False, prompt_credentials=False)
            self._auto_remaining_sec = _parse_interval_sec(self.auto_interval_var.get())
        self.auto_cd_lbl.configure(text=f"{self._auto_remaining_sec}с")
        self._auto_after_id = self.after(1000, self._on_auto_tick)
