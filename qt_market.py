"""Native PySide6 Market & Item History Explorer page for STALZONE Auction Monitor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import os
import statistics
import threading
from typing import Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from analyzer import (
    ALL_QUALITIES,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    QUALITY_NAMES,
    TIMEFRAME_HOURS,
    DiskCache,
    ItemAnalytics,
    MarketCardSummary,
    OrderBookEntry,
    SaleRecord,
    _parse_iso_dt,
    _tier_key,
    analyze_item_market,
    build_order_book,
    format_compact_price,
    format_tier_label,
)
from api_client import StalzoneApiClient
from catalog import (
    ITEM_RANK_RU,
    QUALITY_FULL_NAMES,
    QUALITY_UI_HEX,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    item_matches_query,
)
from icon_loader import ItemIconLoader, make_fallback_pixmap
from monitor import AuctionMonitor, MonitorConfig
from ui_helpers import (
    AUTO_INTERVAL_OPTIONS,
    CATALOG_ROW_LIMIT,
    TIMEFRAME_OPTIONS,
    UI_ANIM_MS,
    UI_COLORS,
    UPGRADE_LABELS,
    AnimatedStackedWidget,
    ChartCluster,
    EmptyStateCard,
    InfoBanner,
    SectionHeader,
    StatusPulseDot,
    cluster_chart_points,
    compute_chart_points,
    compute_pan_window,
    compute_zoom_window,
    fmt_rub as _fmt_rub,
    format_rich_tooltip,
    get_cached_font,
    make_pill_style,
    parse_interval_sec as _parse_interval_sec,
    parse_upgrade_level as _parse_upgrade_str,
    show_toast,
)


class FlowLayout(QLayout):
    """Responsive wrapping layout that arranges child widgets into rows without overlap."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        if margin >= 0:
            self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize(0, 0)
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(left, top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_h = 0
        line_items: list[tuple[QLayoutItem, int, QSize]] = []

        def _flush_line() -> None:
            if not test_only:
                for it, ix, sz in line_items:
                    iy = y + (line_h - sz.height()) // 2
                    it.setGeometry(QRect(QPoint(ix, iy), sz))

        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            sz = item.sizeHint()
            next_x = x + sz.width()
            if line_items and next_x > effective.right() + 1:
                _flush_line()
                line_items.clear()
                x = effective.x()
                y += line_h + self._v_space
                line_h = 0
                next_x = x + sz.width()
            line_items.append((item, x, sz))
            x = next_x + self._h_space
            line_h = max(line_h, sz.height())

        _flush_line()
        return y + line_h - rect.y() + bottom


def make_inline_group(*widgets: QWidget, spacing: int = 6) -> QWidget:
    """Group related label/input widgets so they wrap together as one atomic unit in FlowLayout."""
    box = QWidget()
    box.setStyleSheet("background: transparent;")
    box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return box


class _NumericTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts by numeric/custom key when needed."""

    def __init__(self, text: str, sort_val: float | str | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericTableItem) and self._sort_val is not None and other._sort_val is not None:
            a, b = self._sort_val, other._sort_val
            if type(a) is type(b) or (isinstance(a, (int, float)) and isinstance(b, (int, float))):
                return a < b  # type: ignore[operator]
            return (0 if isinstance(a, (int, float)) else 1, str(a)) < (
                0 if isinstance(b, (int, float)) else 1,
                str(b),
            )
        return super().__lt__(other)


MARKET_CATEGORY_TABS: tuple[tuple[str, str, frozenset[str] | None], ...] = (
    ("popular", "Популярное", None),
    ("artefact", "Артефакты", frozenset({"artefact"})),
    ("weapon", "Оружие", frozenset({"weapon"})),
    ("armor", "Броня", frozenset({"armor"})),
    ("containers_backpacks", "Контейнеры и рюкзаки", frozenset({"containers", "backpacks"})),
    ("resources", "Ресурсы", frozenset({"misc"})),
    ("consumables", "Расходники", frozenset({"supply", "bullet", "grenade"})),
    ("attachments", "Модификации", frozenset({"attachment", "device"})),
    ("other", "Прочее", frozenset({"other"})),
)

_MARKET_CAT_MAP: dict[str, frozenset[str] | None] = {k: cats for k, _lbl, cats in MARKET_CATEGORY_TABS}

CATALOG_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("sales_24h", "По продажам за сутки"),
    ("price_asc", "По цене ↑"),
    ("price_desc", "По цене ↓"),
    ("name_asc", "По названию (А–Я)"),
    ("name_desc", "По названию (Я–А)"),
    ("sales_total", "По истории продаж"),
)

LOT_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("unit_asc", "Цена за единицу ↑"),
    ("unit_desc", "Цена за единицу ↓"),
    ("total_asc", "Общая цена ↑"),
    ("total_desc", "Общая цена ↓"),
    ("amount_desc", "Количество ↓"),
    ("ending_soon", "Скоро заканчиваются"),
    ("quality_desc", "Качество ↓"),
    ("upgrade_desc", "Заточка ↓"),
)

HISTORY_PERIOD_OPTIONS: tuple[tuple[str, str], ...] = (
    ("24h", "24ч"),
    ("3d", "3д"),
    ("7d", "7д"),
    ("30d", "30д"),
    ("90d", "90д"),
    ("365d", "365д"),
)

_RU_MONTHS: tuple[str, ...] = (
    "",
    "янв.",
    "февр.",
    "мар.",
    "апр.",
    "мая",
    "июн.",
    "июл.",
    "авг.",
    "сент.",
    "окт.",
    "нояб.",
    "дек.",
)


def format_market_datetime(ts_or_dt: str | datetime | None) -> str:
    """Format timestamp into reference Russian style: '7 дек. 2026 г., 01:09 GMT+3'."""
    if ts_or_dt is None or ts_or_dt == "":
        return "—"
    dt: datetime | None
    if isinstance(ts_or_dt, datetime):
        dt = ts_or_dt if ts_or_dt.tzinfo is not None else ts_or_dt.replace(tzinfo=timezone.utc)
    else:
        dt = _parse_iso_dt(str(ts_or_dt))
    if dt is None:
        return "—"
    local_dt = dt.astimezone()
    offset = local_dt.utcoffset()
    tz_str = ""
    if offset is not None:
        total_mins = int(offset.total_seconds() // 60)
        sign = "+" if total_mins >= 0 else "-"
        abs_m = abs(total_mins)
        hh, mm = divmod(abs_m, 60)
        tz_str = f" GMT{sign}{hh}" if mm == 0 else f" GMT{sign}{hh}:{mm:02d}"
    mon = _RU_MONTHS[local_dt.month]
    return f"{local_dt.day} {mon} {local_dt.year} г., {local_dt.hour:02d}:{local_dt.minute:02d}{tz_str}"


def remaining_hours(end_time_iso: str, now_utc: datetime | None = None) -> float | None:
    """Return remaining hours until end_time_iso, or None if missing/invalid."""
    if not end_time_iso:
        return None
    end_dt = _parse_iso_dt(end_time_iso)
    if end_dt is None:
        return None
    now_dt = now_utc or datetime.now(timezone.utc)
    return (end_dt - now_dt).total_seconds() / 3600.0


def format_remaining_verbose(end_time_iso: str, now_utc: datetime | None = None) -> str:
    """Format remaining time as 'Осталось: 1 д 23 ч 7 мин', 'Осталось: 11 ч 27 мин', etc."""
    if not end_time_iso:
        return "—"
    end_dt = _parse_iso_dt(end_time_iso)
    if end_dt is None:
        return "—"
    now_dt = now_utc or datetime.now(timezone.utc)
    secs = int((end_dt - now_dt).total_seconds())
    if secs <= 0:
        return "Истёк"
    if secs < 60:
        return "Осталось: < 1 мин"
    total_mins = secs // 60
    days, rem_m = divmod(total_mins, 1440)
    hours, mins = divmod(rem_m, 60)
    if days > 0:
        return f"Осталось: {days} д {hours} ч {mins} мин"
    if hours > 0:
        return f"Осталось: {hours} ч {mins} мин"
    return f"Осталось: {mins} мин"


def format_item_subtitle(item: ItemInfo) -> str:
    """Format subtitle like 'Медикаменты · Ветеран' or 'Прочее · Мастер'."""
    cat_part = item.subcategory_ru or item.category_ru or "Прочее"
    rank_key = (item.color or "DEFAULT").upper()
    rank_ru = ITEM_RANK_RU.get(rank_key)
    if rank_ru and rank_key != "DEFAULT":
        return f"{cat_part} · {rank_ru}"
    return cat_part


def resolve_entry_quality(item: ItemInfo | None, tier: tuple[int, int]) -> tuple[str, str]:
    """Return (full_quality_name, hex_color) for a lot or sale entry."""
    qlt = int(tier[0])
    is_art = item is not None and item.category == "artefact"
    if is_art or qlt > 0:
        return QUALITY_FULL_NAMES.get(qlt, "Обычный"), QUALITY_UI_HEX.get(qlt, "#cbd5e1")
    if item is not None:
        rank_qlt = {
            "DEFAULT": 0,
            "RANK_NEWBIE": 1,
            "RANK_STALKER": 2,
            "RANK_VETERAN": 3,
            "RANK_MASTER": 4,
            "RANK_LEGEND": 5,
        }.get((item.color or "DEFAULT").upper(), 0)
        return QUALITY_FULL_NAMES.get(rank_qlt, "Обычный"), QUALITY_UI_HEX.get(rank_qlt, "#cbd5e1")
    return "Обычный", "#cbd5e1"


def filter_and_sort_market_cards(
    items: list[ItemInfo],
    *,
    query: str = "",
    category_tab_key: str = "popular",
    watchlist_ids: set[str] | None = None,
    only_watchlist: bool = False,
    card_summaries: dict[str, MarketCardSummary] | None = None,
    sort_key: str = "sales_24h",
) -> list[ItemInfo]:
    """Filter and sort catalog items for the Market Card Grid."""
    q = query.strip().lower()
    wl = watchlist_ids or set()
    summaries = card_summaries or {}
    allowed_cats = _MARKET_CAT_MAP.get(category_tab_key)

    filtered: list[ItemInfo] = []
    for it in items:
        if allowed_cats is not None and it.category not in allowed_cats:
            continue
        if only_watchlist and it.item_id not in wl:
            continue
        if q and not item_matches_query(it, q):
            continue
        filtered.append(it)

    if sort_key == "price_asc":
        with_p: list[tuple[float, str, ItemInfo]] = []
        without_p: list[ItemInfo] = []
        for it in filtered:
            s = summaries.get(it.item_id)
            if s is not None and s.median_unit is not None and s.median_unit > 0:
                with_p.append((s.median_unit, it.name_ru.lower(), it))
            else:
                without_p.append(it)
        with_p.sort(key=lambda t: (t[0], t[1]))
        without_p.sort(key=lambda it: it.name_ru.lower())
        return [t[2] for t in with_p] + without_p

    if sort_key == "price_desc":
        with_p = []
        without_p = []
        for it in filtered:
            s = summaries.get(it.item_id)
            if s is not None and s.median_unit is not None and s.median_unit > 0:
                with_p.append((s.median_unit, it.name_ru.lower(), it))
            else:
                without_p.append(it)
        with_p.sort(key=lambda t: (-t[0], t[1]))
        without_p.sort(key=lambda it: it.name_ru.lower())
        return [t[2] for t in with_p] + without_p

    if sort_key == "sales_total":
        def _tot_key(it: ItemInfo) -> tuple[int, int, int, str]:
            s = summaries.get(it.item_id)
            tot = s.sales_total if s is not None else 0
            s24 = s.sales_24h if s is not None else 0
            return (0 if tot > 0 else 1, -tot, -s24, it.name_ru.lower())

        return sorted(filtered, key=_tot_key)

    if sort_key == "name_asc":
        return sorted(filtered, key=lambda it: it.name_ru.lower())

    if sort_key == "name_desc":
        return sorted(filtered, key=lambda it: it.name_ru.lower(), reverse=True)

    # Default: "sales_24h"
    def _pop_key(it: ItemInfo) -> tuple[int, int, int, int, int, str]:
        s = summaries.get(it.item_id)
        s24 = s.sales_24h if s is not None else 0
        tot = s.sales_total if s is not None else 0
        has_24 = 0 if s24 > 0 else (1 if tot > 0 else 2)
        if q:
            starts = (
                0
                if (
                    it.name_ru.lower().startswith(q)
                    or it.item_id.lower() == q
                    or any(a.lower().startswith(q) for a in it.search_aliases)
                )
                else 1
            )
            return (starts, has_24, -s24, -tot, 0 if it.item_id in wl else 1, it.name_ru.lower())
        wl_pri = 0 if (has_24 == 2 and it.item_id in wl) else 1
        return (has_24, -s24, -tot, wl_pri, 0, it.name_ru.lower())

    return sorted(filtered, key=_pop_key)


@dataclass(slots=True)
class LotFilterCriteria:
    price_mode: str = "unit"  # "unit" | "total"
    price_min: float | None = None
    price_max: float | None = None
    amount_min: int | None = None
    amount_max: int | None = None
    hours_min: float | None = None
    hours_max: float | None = None
    buyout_only: bool = False

    def active_count(self) -> int:
        cnt = 0
        if self.price_min is not None or self.price_max is not None:
            cnt += 1
        if self.amount_min is not None or self.amount_max is not None:
            cnt += 1
        if self.hours_min is not None or self.hours_max is not None:
            cnt += 1
        if self.buyout_only:
            cnt += 1
        return cnt


def filter_and_sort_lots(
    entries: list[OrderBookEntry],
    criteria: LotFilterCriteria,
    sort_key: str = "unit_asc",
    *,
    now_utc: datetime | None = None,
) -> list[OrderBookEntry]:
    """Filter and sort active OrderBookEntry rows for the Lots tab."""
    now_dt = now_utc or datetime.now(timezone.utc)
    has_time_filter = criteria.hours_min is not None or criteria.hours_max is not None
    out: list[OrderBookEntry] = []

    for e in entries:
        if criteria.buyout_only and e.is_bid_only:
            continue
        if criteria.amount_min is not None and e.amount < criteria.amount_min:
            continue
        if criteria.amount_max is not None and e.amount > criteria.amount_max:
            continue

        if criteria.price_min is not None or criteria.price_max is not None:
            if criteria.price_mode == "total":
                p_val = float(e.buyout_price) if not e.is_bid_only else float(max(e.current_price, e.start_price))
            else:
                p_val = (
                    float(e.unit_buyout)
                    if not e.is_bid_only
                    else float(max(e.current_price, e.start_price)) / max(1, e.amount)
                )
            if criteria.price_min is not None and p_val < criteria.price_min:
                continue
            if criteria.price_max is not None and p_val > criteria.price_max:
                continue

        if has_time_filter:
            rem_h = remaining_hours(e.end_time_iso, now_utc=now_dt)
            if rem_h is None:
                continue
            if criteria.hours_min is not None and rem_h < criteria.hours_min:
                continue
            if criteria.hours_max is not None and rem_h > criteria.hours_max:
                continue

        out.append(e)

    def _eff_unit(e: OrderBookEntry) -> float:
        if not e.is_bid_only:
            return float(e.unit_buyout)
        return float(max(e.current_price, e.start_price)) / max(1, e.amount)

    def _eff_total(e: OrderBookEntry) -> float:
        if not e.is_bid_only:
            return float(e.buyout_price)
        return float(max(e.current_price, e.start_price))

    if sort_key == "unit_desc":
        out.sort(key=lambda e: (1 if e.is_bid_only else 0, -_eff_unit(e), e.rank))
    elif sort_key == "total_asc":
        out.sort(key=lambda e: (1 if e.is_bid_only else 0, _eff_total(e), e.rank))
    elif sort_key == "total_desc":
        out.sort(key=lambda e: (1 if e.is_bid_only else 0, -_eff_total(e), e.rank))
    elif sort_key == "amount_desc":
        out.sort(key=lambda e: (-e.amount, _eff_unit(e), e.rank))
    elif sort_key == "ending_soon":
        def _end_key(e: OrderBookEntry) -> tuple[int, float, int]:
            dt = _parse_iso_dt(e.end_time_iso)
            if dt is None:
                return (1, 0.0, e.rank)
            return (0, dt.timestamp(), e.rank)

        out.sort(key=_end_key)
    elif sort_key == "quality_desc":
        out.sort(key=lambda e: (-int(e.tier[0]), -int(e.tier[1]), _eff_unit(e)))
    elif sort_key == "upgrade_desc":
        out.sort(key=lambda e: (-int(e.tier[1]), -int(e.tier[0]), _eff_unit(e)))
    else:
        # "unit_asc"
        out.sort(key=lambda e: (1 if e.is_bid_only else 0, _eff_unit(e), e.rank))

    return out


def _build_market_qss() -> str:
    c = UI_COLORS
    return f"""
QFrame#marketTopCard, QFrame#marketDetailCard {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#marketKpiCard {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border"]};
    border-radius: 11px;
}}
QLineEdit#marketSearchInp {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 10px;
    color: {c["text_primary"]};
    padding: 7px 13px;
    font-size: 13px;
    min-height: 26px;
}}
QLineEdit#marketSearchInp:hover {{
    border-color: #545864;
}}
QLineEdit#marketSearchInp:focus {{
    border-color: {c["blue_soft"]};
    background-color: #151a26;
}}
QComboBox#marketCombo {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    padding: 5px 10px;
    min-height: 22px;
    font-size: 12px;
    font-weight: 600;
}}
QComboBox#marketCombo:hover {{
    border-color: {c["border_strong"]};
}}
QComboBox#marketCombo:focus {{
    border-color: {c["blue_soft"]};
}}
QComboBox#marketQualityCombo {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    padding: 6px 12px;
    min-height: 30px;
    font-size: 13px;
    font-weight: 600;
}}
QComboBox#marketQualityCombo:hover, QComboBox#marketQualityCombo:focus {{
    border-color: {c["blue_soft"]};
}}
QComboBox#marketQualityCombo QAbstractItemView {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {c["bg_selected"]};
    outline: none;
}}
QComboBox#marketQualityCombo QAbstractItemView::item {{
    min-height: 28px;
    padding: 4px 10px;
    border-radius: 5px;
}}
QPushButton#marketCatTab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
    color: {c["text_secondary"]};
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#marketCatTab:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface_alt"]};
    border-color: {c["border_subtle"]};
}}
QPushButton#marketCatTab:checked {{
    background-color: rgba(59, 130, 246, 0.20);
    border-color: rgba(96, 165, 250, 0.55);
    color: #f8fafc;
}}
QPushButton#marketSubTab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
    color: {c["text_secondary"]};
    padding: 7px 15px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#marketSubTab:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface_alt"]};
}}
QPushButton#marketSubTab:checked {{
    background-color: #202229;
    border-color: rgba(96, 165, 250, 0.62);
    color: #ffffff;
}}
QPushButton#marketPeriodBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {c["text_secondary"]};
    padding: 5px 11px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#marketPeriodBtn:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface_alt"]};
}}
QPushButton#marketPeriodBtn:checked {{
    background-color: rgba(59, 130, 246, 0.22);
    border-color: rgba(96, 165, 250, 0.52);
    color: #f8fafc;
}}
QPushButton#marketFilterBtn, QPushButton#marketBackBtn {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#marketFilterBtn:hover, QPushButton#marketBackBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
}}
QPushButton#marketPrimaryBtn {{
    background-color: {c["copper"]};
    border: 1px solid {c["copper_soft"]};
    border-radius: 8px;
    color: #16130b;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#marketPrimaryBtn:hover {{
    background-color: {c["copper_soft"]};
}}
QTableWidget#marketRefTable {{
    background-color: transparent;
    border: none;
    gridline-color: transparent;
    color: {c["text_primary"]};
    selection-background-color: {c["bg_selected"]};
    font-size: 12px;
    outline: none;
}}
QTableWidget#marketRefTable::item {{
    border-bottom: 1px solid {c["border_subtle"]};
    padding: 5px 9px;
}}
QTableWidget#marketRefTable::item:hover {{
    background-color: rgba(59, 130, 246, 0.08);
}}
QTableWidget#marketRefTable QHeaderView::section {{
    background-color: transparent;
    color: {c["text_secondary"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    padding: 7px 9px;
    font-size: 11px;
    font-weight: 700;
}}
QListView#marketCardGrid {{
    background-color: transparent;
    border: none;
    outline: none;
}}
"""


MARKET_PAGE_QSS = _build_market_qss()


class _MarketCatalogModel(QAbstractListModel):
    """Virtual list model for the Market catalog card grid."""

    ROLE_ITEM = Qt.UserRole
    ROLE_SUMMARY = Qt.UserRole + 1
    ROLE_WATCHLIST = Qt.UserRole + 2
    ROLE_ITEM_ID = Qt.UserRole + 3

    def __init__(self, icon_loader: ItemIconLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_loader = icon_loader
        self._rows: list[ItemInfo] = []
        self._row_by_id: dict[str, int] = {}
        self._card_summaries: dict[str, MarketCardSummary] = {}
        self._watchlist_ids: set[str] = set()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):  # noqa: N802
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        it = self._rows[row]
        if role == self.ROLE_ITEM:
            return it
        if role == self.ROLE_SUMMARY:
            return self._card_summaries.get(it.item_id)
        if role == self.ROLE_WATCHLIST:
            return it.item_id in self._watchlist_ids
        if role == self.ROLE_ITEM_ID:
            return it.item_id
        if role == Qt.DisplayRole:
            return it.name_ru
        if role == Qt.ToolTipRole:
            s = self._card_summaries.get(it.item_id)
            p_txt = (
                f"Медиана цены: {_fmt_rub(s.median_unit)} ₽/шт · Продаж за 24ч: {_fmt_rub(s.sales_24h)}"
                if (s is not None and s.median_unit is not None and s.median_unit > 0)
                else "Нет свежих продаж в кэше — откройте карточку, чтобы загрузить актуальные данные"
            )
            return format_rich_tooltip(
                it.name_ru,
                f"{format_item_subtitle(it)}\n{p_txt}",
                "Клик — открыть лоты, историю и график · ♡ — добавить в избранное",
            )
        return None

    def set_rows(
        self,
        rows: list[ItemInfo],
        card_summaries: dict[str, MarketCardSummary],
        watchlist_ids: set[str],
    ) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self._row_by_id = {it.item_id: idx for idx, it in enumerate(self._rows)}
        self._card_summaries = card_summaries
        self._watchlist_ids = watchlist_ids
        self.endResetModel()

    def set_watchlist(self, watchlist_ids: set[str]) -> None:
        self._watchlist_ids = watchlist_ids
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0), [self.ROLE_WATCHLIST])

    def row_for_item(self, item_id: str | None) -> int:
        if not item_id:
            return -1
        return self._row_by_id.get(item_id, -1)

    def notify_icon_ready(self, item_id: str) -> None:
        row = self._row_by_id.get(item_id)
        if row is not None:
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [Qt.DecorationRole])


def _draw_cube_magnifier_icon(painter: QPainter, rect: QRectF, color: QColor) -> None:
    """Draw a crisp vector cube-with-magnifier fallback icon matching the reference."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    cx = rect.center().x()
    cy = rect.center().y()
    r = min(rect.width(), rect.height()) * 0.34
    dx = r * 0.866
    dy = r * 0.5

    pen = QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    top = QPointF(cx, cy - r)
    tr = QPointF(cx + dx, cy - dy)
    br = QPointF(cx + dx, cy + dy)
    bot = QPointF(cx, cy + r)
    bl = QPointF(cx - dx, cy + dy)
    tl = QPointF(cx - dx, cy - dy)
    mid = QPointF(cx, cy)

    cube = QPainterPath()
    cube.moveTo(top)
    cube.lineTo(tr)
    cube.lineTo(br)
    cube.lineTo(bot)
    cube.lineTo(bl)
    cube.lineTo(tl)
    cube.closeSubpath()
    painter.drawPath(cube)

    painter.drawLine(tl, mid)
    painter.drawLine(tr, mid)
    painter.drawLine(mid, bot)

    # Small magnifier badge on bottom-right
    mc = QPointF(cx + r * 0.52, cy + r * 0.48)
    mr = r * 0.32
    painter.setBrush(QColor("#101114"))
    painter.drawEllipse(mc, mr, mr)
    painter.drawLine(
        QPointF(mc.x() + mr * 0.7, mc.y() + mr * 0.7),
        QPointF(mc.x() + mr * 1.45, mc.y() + mr * 1.45),
    )
    painter.restore()


class _MarketCardDelegate(QStyledItemDelegate):
    """Custom card painter matching the 5-column market grid reference."""

    def __init__(self, icon_loader: ItemIconLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_loader = icon_loader
        self.card_size = QSize(220, 258)
        self._f_sym = get_cached_font("Segoe UI", 11)
        self._f_title = get_cached_font("Segoe UI", 10, QFont.Bold)
        self._f_sub = get_cached_font("Segoe UI", 8)
        self._f_price = get_cached_font("Segoe UI", 10, QFont.Bold)
        self._f_sales = get_cached_font("Segoe UI", 10)
        self._fm_title = QFontMetrics(self._f_title)
        self._fm_sub = QFontMetrics(self._f_sub)

    @staticmethod
    def heart_rect_for_card(item_rect: QRect) -> QRect:
        card = item_rect.adjusted(6, 6, -6, -6)
        return QRect(card.left() + 8, card.top() + 8, 24, 24)

    def sizeHint(self, _option, _index) -> QSize:  # noqa: N802
        return self.card_size

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        item: ItemInfo | None = index.data(_MarketCatalogModel.ROLE_ITEM)
        if item is None:
            return
        summary: MarketCardSummary | None = index.data(_MarketCatalogModel.ROLE_SUMMARY)
        in_wl: bool = bool(index.data(_MarketCatalogModel.ROLE_WATCHLIST))

        hovered = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        card = QRectF(option.rect.adjusted(6, 6, -6, -6))
        bg = QColor(UI_COLORS["bg_card_hover"]) if hovered else QColor(UI_COLORS["bg_card"])
        r_hex = get_rarity_hex(item.category, item.color)
        accent_c = QColor(r_hex) if r_hex else QColor(UI_COLORS["blue"])
        if hovered or selected:
            border = QColor(accent_c)
            border.setAlpha(150)
        else:
            border = QColor(UI_COLORS["border"])

        painter.setPen(QPen(border, 1.3 if hovered else 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(card, 14, 14)

        # Heart indicator (top-left)
        if in_wl or hovered:
            hr = self.heart_rect_for_card(option.rect)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(224, 108, 117, 36) if in_wl else QColor(165, 176, 199, 24))
            painter.drawRoundedRect(QRectF(hr), 8, 8)
            painter.setFont(self._f_sym)
            painter.setPen(QColor("#f09098") if in_wl else QColor(UI_COLORS["text_secondary"]))
            painter.drawText(hr, Qt.AlignCenter, "♥" if in_wl else "♡")

        # Arrow indicator (top-right)
        painter.setFont(self._f_sym)
        painter.setPen(QColor(UI_COLORS["copper_soft"]) if hovered else QColor(UI_COLORS["text_muted"]))
        painter.drawText(QRectF(card.right() - 30, card.top() + 8, 20, 20), Qt.AlignCenter, "→")

        # Centered 54x54 specimen icon plinth with soft rarity ring
        plinth = QRectF(card.center().x() - 27, card.top() + 14, 54, 54)
        p_bd = QColor(accent_c)
        p_bd.setAlpha(155 if hovered else 80)
        painter.setPen(QPen(p_bd, 1.1))
        painter.setBrush(QColor(UI_COLORS["bg_input"]))
        painter.drawRoundedRect(plinth, 13, 13)

        icon_rect = QRectF(card.center().x() - 22, card.top() + 19, 44, 44)
        pix = self._icon_loader.get_pixmap(item.item_id, 44, fetch_if_missing=True)
        if pix is not None and not pix.isNull():
            pw, ph = pix.width(), pix.height()
            dx = icon_rect.left() + (icon_rect.width() - pw) * 0.5
            dy = icon_rect.top() + (icon_rect.height() - ph) * 0.5
            painter.drawPixmap(QPointF(dx, dy), pix)
        else:
            _draw_cube_magnifier_icon(painter, icon_rect, QColor(UI_COLORS["text_muted"]))

        pad_x = 14.0
        inner_w = card.width() - pad_x * 2.0

        # Title (up to 2 lines)
        painter.setFont(self._f_title)
        painter.setPen(QColor("#f1f5f9"))
        title_rect = QRectF(card.left() + pad_x, card.top() + 74, inner_w, 38)
        fm = self._fm_title
        # Elide only if text exceeds 2 lines
        elided_title = item.name_ru
        if fm.boundingRect(QRect(0, 0, int(inner_w), 200), Qt.TextWordWrap, item.name_ru).height() > 38:
            elided_title = fm.elidedText(item.name_ru, Qt.ElideRight, int(inner_w * 1.85))
        painter.drawText(title_rect, Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, elided_title)

        # Subtitle
        painter.setFont(self._f_sub)
        painter.setPen(QColor("#74809b"))
        sub_rect = QRectF(card.left() + pad_x, card.top() + 114, inner_w, 16)
        sub_text = self._fm_sub.elidedText(format_item_subtitle(item), Qt.ElideRight, int(inner_w))
        painter.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter, sub_text)

        # Divider
        div_y = card.top() + 136
        painter.setPen(QPen(QColor(UI_COLORS["border_subtle"]), 1))
        painter.drawLine(QPointF(card.left() + pad_x, div_y), QPointF(card.right() - pad_x, div_y))

        # Sparkline caption
        painter.setFont(self._f_sub)
        painter.setPen(QColor("#64748b"))
        painter.drawText(QRectF(card.left() + pad_x, div_y + 6, inner_w, 14), Qt.AlignLeft | Qt.AlignVCenter, "История цены · 7д")

        # Sparkline area
        sp_rect = QRectF(card.left() + pad_x, div_y + 24, inner_w, 30)
        pts = summary.sparkline if summary is not None else ()
        if len(pts) >= 2:
            line_path = QPainterPath()
            n = len(pts)
            coords: list[QPointF] = []
            for idx_p, val in enumerate(pts):
                px = sp_rect.left() + (idx_p / (n - 1)) * sp_rect.width()
                py = sp_rect.bottom() - 3.0 - val * (sp_rect.height() - 6.0)
                coords.append(QPointF(px, py))
            line_path.moveTo(coords[0])
            for pt in coords[1:]:
                line_path.lineTo(pt)

            fill_path = QPainterPath(line_path)
            fill_path.lineTo(coords[-1].x(), sp_rect.bottom())
            fill_path.lineTo(coords[0].x(), sp_rect.bottom())
            fill_path.closeSubpath()

            grad = QLinearGradient(sp_rect.left(), sp_rect.top(), sp_rect.left(), sp_rect.bottom())
            grad.setColorAt(0.0, QColor(52, 211, 153, 38))
            grad.setColorAt(1.0, QColor(52, 211, 153, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(grad)
            painter.drawPath(fill_path)

            painter.setPen(QPen(QColor("#34d399"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(line_path)
        else:
            mid_y = sp_rect.center().y()
            painter.setPen(QPen(QColor("#2c3038"), 1.2, Qt.DashLine))
            painter.drawLine(QPointF(sp_rect.left(), mid_y), QPointF(sp_rect.right(), mid_y))

        # Bottom footer (Price left, Sales 24h right)
        foot_y = card.bottom() - 44
        painter.setFont(self._f_sub)
        painter.setPen(QColor("#64748b"))
        painter.drawText(QRectF(card.left() + pad_x, foot_y, inner_w * 0.58, 14), Qt.AlignLeft | Qt.AlignVCenter, "Цена за единицу")
        painter.drawText(QRectF(card.left() + pad_x + inner_w * 0.5, foot_y, inner_w * 0.5, 14), Qt.AlignRight | Qt.AlignVCenter, "Продаж за 24ч")

        price_str = (
            f"{_fmt_rub(summary.median_unit)} ₽"
            if (summary is not None and summary.median_unit is not None and summary.median_unit > 0)
            else "—"
        )
        sales_str = _fmt_rub(summary.sales_24h) if summary is not None else "—"

        painter.setFont(self._f_price)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(QRectF(card.left() + pad_x, foot_y + 15, inner_w * 0.62, 20), Qt.AlignLeft | Qt.AlignVCenter, price_str)

        painter.setFont(self._f_sales)
        painter.setPen(QColor("#cbd5e1"))
        painter.drawText(QRectF(card.left() + pad_x + inner_w * 0.55, foot_y + 15, inner_w * 0.45, 20), Qt.AlignRight | Qt.AlignVCenter, sales_str)

        painter.restore()


class _MarketCardGridView(QListView):
    """Responsive 5-column virtualized card grid for Market catalog items."""

    item_activated = Signal(str)
    favorite_toggled = Signal(str)

    CARD_HEIGHT = 258

    def __init__(self, model: _MarketCatalogModel, icon_loader: ItemIconLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("marketCardGrid")
        self.setModel(model)
        self._delegate = _MarketCardDelegate(icon_loader, self)
        self.setItemDelegate(self._delegate)
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSpacing(0)
        self._update_grid_size()

    def _update_grid_size(self) -> None:
        vw = max(240, self.viewport().width())
        if vw >= 1120:
            cols = 5
        elif vw >= 880:
            cols = 4
        elif vw >= 640:
            cols = 3
        else:
            cols = 2
        card_w = max(185, (vw - 8) // cols)
        sz = QSize(card_w, self.CARD_HEIGHT)
        if self._delegate.card_size != sz:
            self._delegate.card_size = sz
            self.setGridSize(sz)
            self.scheduleDelayedItemsLayout()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_grid_size()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            idx = self.indexAt(pos)
            if idx.isValid():
                item_id = idx.data(_MarketCatalogModel.ROLE_ITEM_ID)
                if item_id:
                    hr = _MarketCardDelegate.heart_rect_for_card(self.visualRect(idx))
                    if hr.contains(pos):
                        self.favorite_toggled.emit(str(item_id))
                        event.accept()
                        return
                    self.setCurrentIndex(idx)
                    self.item_activated.emit(str(item_id))
                    event.accept()
                    return
        super().mousePressEvent(event)


class _ExpiryCellDelegate(QStyledItemDelegate):
    """Two-line cell delegate for the 'Завершение' column in active lots."""

    ROLE_LINES = Qt.UserRole + 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._f_primary = get_cached_font("Segoe UI", 9)
        self._f_secondary = get_cached_font("Segoe UI", 8)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        lines = index.data(self.ROLE_LINES)
        if not isinstance(lines, tuple) or len(lines) != 2:
            super().paint(painter, option, index)
            return
        primary, secondary = str(lines[0]), str(lines[1])

        painter.save()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor(UI_COLORS["bg_selected"]))
        painter.setPen(QPen(QColor(UI_COLORS["border_subtle"]), 1))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())

        r = option.rect.adjusted(8, 6, -8, -6)
        painter.setFont(self._f_primary)
        painter.setPen(QColor(UI_COLORS["text_primary"]))
        painter.drawText(QRect(r.left(), r.top(), r.width(), 18), Qt.AlignLeft | Qt.AlignVCenter, primary)

        painter.setFont(self._f_secondary)
        painter.setPen(QColor(UI_COLORS["text_secondary"]))
        painter.drawText(QRect(r.left(), r.top() + 20, r.width(), 16), Qt.AlignLeft | Qt.AlignVCenter, secondary)
        painter.restore()


class _LotsFilterDrawer(QWidget):
    """Right-side slide-over filter overlay with smooth OutQuart slide-in."""

    applied = Signal(object)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.hide()
        self._slide_anim: QPropertyAnimation | None = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scrim = QWidget()
        self._scrim.setStyleSheet("background: transparent;")
        outer.addWidget(self._scrim, 1)

        c = UI_COLORS
        self._panel = QFrame()
        self._panel.setFixedWidth(342)
        self._panel.setStyleSheet(
            f"QFrame {{ background-color: {c['bg_surface']}; border-left: 1px solid {c['border_strong']}; }}"
            f"QLabel {{ color: {c['text_secondary']}; font-size: 11px; border: none; background: transparent; }}"
            f"QLineEdit {{ background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 6px 10px; color: {c['text_primary']}; }}"
            f"QLineEdit:focus {{ border-color: {c['blue_soft']}; }}"
        )
        p_lay = QVBoxLayout(self._panel)
        p_lay.setContentsMargins(20, 18, 20, 18)
        p_lay.setSpacing(12)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Фильтры лотов")
        title.setStyleSheet(f"color: {c['text_primary']}; font-size: 16px; font-weight: 700;")
        title_col.addWidget(title)
        sub_t = QLabel("Оставьте поля пустыми, если ограничение не нужно")
        sub_t.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px;")
        title_col.addWidget(sub_t)
        hdr.addLayout(title_col, 1)
        close_btn = QPushButton("×")
        close_btn.setFixedSize(32, 32)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setToolTip("Закрыть панель фильтров (Esc)")
        close_btn.setStyleSheet(
            f"QPushButton {{ background-color: {c['bg_surface_alt']}; border: 1px solid {c['border_strong']}; border-radius: 8px; color: {c['text_primary']}; font-size: 16px; }}"
            f"QPushButton:hover {{ background-color: {c['bg_hover']}; }}"
        )
        close_btn.clicked.connect(lambda: self.close_drawer(animate=True))
        hdr.addWidget(close_btn, 0, Qt.AlignTop)
        p_lay.addLayout(hdr)

        p_lay.addWidget(QLabel("По какой цене фильтровать"))
        self._price_mode_cb = QComboBox()
        self._price_mode_cb.setObjectName("marketCombo")
        self._price_mode_cb.addItem("Цена за единицу", "unit")
        self._price_mode_cb.addItem("Общая цена лота", "total")
        self._price_mode_cb.setToolTip(
            format_rich_tooltip(
                "Режим фильтра цены",
                "«Цена за единицу» сравнивает цену 1 штуки (удобно для стаков).\n«Общая цена лота» — полная стоимость всего лота целиком.",
            )
        )
        p_lay.addWidget(self._price_mode_cb)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)

        self._p_min = QLineEdit()
        self._p_min.setPlaceholderText("напр. 10000")
        self._p_max = QLineEdit()
        self._p_max.setPlaceholderText("напр. 500000")
        self._a_min = QLineEdit()
        self._a_min.setPlaceholderText("напр. 10")
        self._a_max = QLineEdit()
        self._a_max.setPlaceholderText("напр. 200")
        self._h_min = QLineEdit()
        self._h_min.setPlaceholderText("часов от")
        self._h_max = QLineEdit()
        self._h_max.setPlaceholderText("часов до")

        for row_idx, (lbl_a, inp_a, lbl_b, inp_b) in enumerate(
            (
                ("Цена от (₽)", self._p_min, "Цена до (₽)", self._p_max),
                ("Количество от (шт)", self._a_min, "Количество до (шт)", self._a_max),
                ("Осталось от (ч)", self._h_min, "Осталось до (ч)", self._h_max),
            )
        ):
            grid.addWidget(QLabel(lbl_a), row_idx * 2, 0)
            grid.addWidget(QLabel(lbl_b), row_idx * 2, 1)
            grid.addWidget(inp_a, row_idx * 2 + 1, 0)
            grid.addWidget(inp_b, row_idx * 2 + 1, 1)

        p_lay.addLayout(grid)

        note = QLabel("Оставшееся время указывается в часах. Лоты без времени окончания скрываются при фильтре по сроку.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px; line-height: 1.35;")
        p_lay.addWidget(note)

        self._buyout_only_chk = QCheckBox("Только с ценой выкупа (без голых ставок)")
        self._buyout_only_chk.setStyleSheet(f"color: {c['text_primary']}; font-size: 12px;")
        self._buyout_only_chk.setToolTip("Скрывает аукционы без кнопки мгновенного выкупа.")
        p_lay.addWidget(self._buyout_only_chk)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        apply_btn = QPushButton("Применить")
        apply_btn.setObjectName("marketPrimaryBtn")
        apply_btn.setCursor(Qt.PointingHandCursor)
        apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(apply_btn)

        reset_btn = QPushButton("Сбросить")
        reset_btn.setObjectName("marketFilterBtn")
        reset_btn.setCursor(Qt.PointingHandCursor)
        reset_btn.clicked.connect(self._on_reset)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        p_lay.addLayout(btn_row)
        p_lay.addStretch(1)

        outer.addWidget(self._panel)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(6, 9, 16, 175))
        p.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.position().x() < self._scrim.width():
            self.close_drawer(animate=True)
            event.accept()
            return
        super().mousePressEvent(event)

    @staticmethod
    def _parse_float(raw: str) -> float | None:
        s = raw.strip().replace(" ", "").replace(",", ".")
        if not s:
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) and v >= 0 else None
        except ValueError:
            return None

    @staticmethod
    def _parse_int(raw: str) -> int | None:
        s = raw.strip().replace(" ", "")
        if not s:
            return None
        try:
            v = int(s)
            return v if v >= 0 else None
        except ValueError:
            return None

    def set_criteria(self, criteria: LotFilterCriteria) -> None:
        idx = self._price_mode_cb.findData(criteria.price_mode)
        self._price_mode_cb.setCurrentIndex(max(0, idx))
        self._p_min.setText("" if criteria.price_min is None else str(int(criteria.price_min) if criteria.price_min.is_integer() else criteria.price_min))
        self._p_max.setText("" if criteria.price_max is None else str(int(criteria.price_max) if criteria.price_max.is_integer() else criteria.price_max))
        self._a_min.setText("" if criteria.amount_min is None else str(criteria.amount_min))
        self._a_max.setText("" if criteria.amount_max is None else str(criteria.amount_max))
        self._h_min.setText("" if criteria.hours_min is None else str(int(criteria.hours_min) if criteria.hours_min.is_integer() else criteria.hours_min))
        self._h_max.setText("" if criteria.hours_max is None else str(int(criteria.hours_max) if criteria.hours_max.is_integer() else criteria.hours_max))
        self._buyout_only_chk.setChecked(criteria.buyout_only)

    def current_criteria(self) -> LotFilterCriteria:
        p_min = self._parse_float(self._p_min.text())
        p_max = self._parse_float(self._p_max.text())
        if p_min is not None and p_max is not None and p_min > p_max:
            p_min, p_max = p_max, p_min
        a_min = self._parse_int(self._a_min.text())
        a_max = self._parse_int(self._a_max.text())
        if a_min is not None and a_max is not None and a_min > a_max:
            a_min, a_max = a_max, a_min
        h_min = self._parse_float(self._h_min.text())
        h_max = self._parse_float(self._h_max.text())
        if h_min is not None and h_max is not None and h_min > h_max:
            h_min, h_max = h_max, h_min
        return LotFilterCriteria(
            price_mode=str(self._price_mode_cb.currentData() or "unit"),
            price_min=p_min,
            price_max=p_max,
            amount_min=a_min,
            amount_max=a_max,
            hours_min=h_min,
            hours_max=h_max,
            buyout_only=self._buyout_only_chk.isChecked(),
        )

    def _stop_slide_anim(self) -> None:
        if self._slide_anim is not None:
            try:
                self._slide_anim.stop()
            except RuntimeError:
                pass
            self._slide_anim = None

    def open_drawer(self) -> None:
        self._stop_slide_anim()
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        win = self.window()
        if win is None or not win.isVisible():
            return
        # Smooth slide-in of the right panel from off-edge
        pw = self._panel.width()
        end_pos = QPoint(max(0, self.width() - pw), 0)
        start_pos = QPoint(self.width(), 0)
        self._panel.move(start_pos)
        anim = QPropertyAnimation(self._panel, b"pos", self)
        anim.setDuration(UI_ANIM_MS["normal"])
        anim.setStartValue(start_pos)
        anim.setEndValue(end_pos)
        anim.setEasingCurve(QEasingCurve.OutQuart)
        self._slide_anim = anim
        anim.start(QPropertyAnimation.DeleteWhenStopped)

    def close_drawer(self, *, animate: bool = False) -> None:
        self._stop_slide_anim()
        if not animate or not self.isVisible() or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.hide()
            return
        win = self.window()
        if win is None or not win.isVisible():
            self.hide()
            return
        start_pos = self._panel.pos()
        end_pos = QPoint(self.width(), 0)
        anim = QPropertyAnimation(self._panel, b"pos", self)
        anim.setDuration(UI_ANIM_MS["fast"])
        anim.setStartValue(start_pos)
        anim.setEndValue(end_pos)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.finished.connect(self.hide)
        self._slide_anim = anim
        anim.start(QPropertyAnimation.DeleteWhenStopped)

    def _on_apply(self) -> None:
        self.applied.emit(self.current_criteria())
        self.close_drawer(animate=False)

    def _on_reset(self) -> None:
        empty = LotFilterCriteria()
        self.set_criteria(empty)
        self.applied.emit(empty)
        self.close_drawer(animate=False)


class QtPriceHistoryChart(QWidget):
    """Interactive QPainter chart for item unit-price history with zoom, pan, and clustering."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sales: list[SaleRecord] = []
        self._item: ItemInfo | None = None
        self._median_unit: float | None = None
        self._p25_unit: float | None = None
        self._p75_unit: float | None = None
        self._min_buyout_unit: float | None = None
        self._timeframe: str = "all"
        self._last_item_id: str | None = None
        self._last_timeframe: str | None = None

        self._data_t_min: float = 0.0
        self._data_t_max: float = 0.0
        self._view_t_min: float | None = None
        self._view_t_max: float | None = None
        self._drag_state: tuple[float, float, float] | None = None

        self._plotted: list[tuple[float, float, ChartCluster, str]] = []
        self._plot_rect = QRectF(56, 16, 300, 160)
        self._hover_item: tuple[float, float, ChartCluster, str] | None = None
        self._data_rev = 0
        self._pts_cache_key: tuple | None = None
        self._pts_cache: tuple[list, int] = ([], 0)
        self._cls_cache_key: tuple | None = None
        self._cls_cache: list[ChartCluster] = []
        self._last_outlier_txt: str | None = None
        self._last_zoom_state: tuple[str, bool] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        hdr_box = QWidget()
        hdr_box.setStyleSheet("background: transparent;")
        hdr = FlowLayout(hdr_box, margin=0, h_spacing=8, v_spacing=4)
        title = QLabel("График истории цен (₽/шт)")
        title.setStyleSheet("font-weight: 700; font-size: 12px; color: #f3f1ed;")
        hdr.addWidget(title)

        for sym, lbl, col in (
            ("●", "Продажа", "#2dd4bf"),
            ("━━", "Медиана", "#e8cb92"),
            ("░", "P25–P75", "#d9b36c"),
            ("┅", "Мин. выкуп", "#4ade80"),
        ):
            s_lbl = QLabel(f"<span style='color:{col};font-weight:700'>{sym}</span> <span style='color:#7b8983'>{lbl}</span>")
            s_lbl.setStyleSheet("font-size: 11px;")
            hdr.addWidget(s_lbl)

        self._outlier_lbl = QLabel("")
        self._outlier_lbl.setStyleSheet(f"color: {UI_COLORS['amber_soft']}; font-size: 11px; font-weight: 600;")

        self._hide_outliers_chk = QCheckBox("Скрыть выбросы")
        self._hide_outliers_chk.setChecked(True)
        self._hide_outliers_chk.setToolTip(
            format_rich_tooltip(
                "Скрыть выбросы",
                "Убирает случайные аномально дорогие или дешёвые сделки, чтобы график оставался читаемым.",
            )
        )
        self._hide_outliers_chk.toggled.connect(self._on_opts_changed)
        hdr.addWidget(self._hide_outliers_chk)

        self._group_chk = QCheckBox("Группировать")
        self._group_chk.setChecked(True)
        self._group_chk.setToolTip(
            format_rich_tooltip(
                "Группировать сделки",
                "Объединяет близкие по времени и цене продажи в аккуратные точки (×N).",
                "Снимите галочку, чтобы увидеть каждую отдельную продажу.",
            )
        )
        self._group_chk.toggled.connect(self._on_opts_changed)
        hdr.addWidget(self._group_chk)

        zoom_btn_ss = (
            f"QPushButton {{ background-color: {UI_COLORS['bg_surface_alt']}; border: 1px solid {UI_COLORS['border']}; "
            f"border-radius: 6px; color: {UI_COLORS['text_primary']}; padding: 2px 4px; font-size: 12px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {UI_COLORS['bg_hover']}; border-color: {UI_COLORS['border_strong']}; }}"
            f"QPushButton:disabled {{ color: {UI_COLORS['text_disabled']}; border-color: {UI_COLORS['border_subtle']}; }}"
        )
        self._zoom_out_btn = QPushButton("−")
        self._zoom_out_btn.setFixedSize(28, 24)
        self._zoom_out_btn.setStyleSheet(zoom_btn_ss)
        self._zoom_out_btn.setCursor(Qt.PointingHandCursor)
        self._zoom_out_btn.setToolTip("Отдалить график")
        self._zoom_out_btn.clicked.connect(lambda: self._zoom_step(1.35, 0.5))

        self._zoom_in_btn = QPushButton("+")
        self._zoom_in_btn.setFixedSize(28, 24)
        self._zoom_in_btn.setStyleSheet(zoom_btn_ss)
        self._zoom_in_btn.setCursor(Qt.PointingHandCursor)
        self._zoom_in_btn.setToolTip("Приблизить график")
        self._zoom_in_btn.clicked.connect(lambda: self._zoom_step(0.74, 0.5))

        self._zoom_reset_btn = QPushButton("100%")
        self._zoom_reset_btn.setFixedSize(52, 24)
        self._zoom_reset_btn.setStyleSheet(zoom_btn_ss)
        self._zoom_reset_btn.setCursor(Qt.PointingHandCursor)
        self._zoom_reset_btn.setEnabled(False)
        self._zoom_reset_btn.setToolTip("Сбросить масштаб графика (или двойной клик по графику)")
        self._zoom_reset_btn.clicked.connect(self.reset_zoom)
        hdr.addWidget(make_inline_group(self._zoom_out_btn, self._zoom_in_btn, self._zoom_reset_btn, spacing=4))

        root.addWidget(hdr_box)

        self._canvas = _ChartCanvas(self)
        self._canvas.setMinimumHeight(145)
        root.addWidget(self._canvas, 1)

        foot_row = QHBoxLayout()
        foot_row.setContentsMargins(2, 0, 2, 0)
        foot_row.setSpacing(10)
        foot_row.addWidget(self._outlier_lbl)
        foot_row.addStretch(1)
        nav_hint = QLabel("Колёсико — масштаб · ЛКМ — сдвиг · 2×клик — 100%")
        nav_hint.setStyleSheet(f"color: {UI_COLORS['text_muted']}; font-size: 11px;")
        foot_row.addWidget(nav_hint)
        root.addLayout(foot_row)

    def _sync_outlier_label(self, hidden_cnt: int) -> None:
        out_txt = f"Скрыто выбросов: {hidden_cnt}" if hidden_cnt > 0 else ""
        if out_txt != self._last_outlier_txt:
            self._last_outlier_txt = out_txt
            self._outlier_lbl.setText(out_txt)

    def _sync_zoom_button(self) -> None:
        if (
            self._view_t_min is not None
            and self._view_t_max is not None
            and self._data_t_max > self._data_t_min
            and (self._view_t_max - self._view_t_min) < (self._data_t_max - self._data_t_min) * 0.995
        ):
            mult = (self._data_t_max - self._data_t_min) / max(1.0, self._view_t_max - self._view_t_min)
            z_state = (f"{mult:.1f}×", True)
        else:
            z_state = ("100%", False)
        if z_state != self._last_zoom_state:
            self._last_zoom_state = z_state
            self._zoom_reset_btn.setText(z_state[0])
            self._zoom_reset_btn.setEnabled(z_state[1])

    def _on_opts_changed(self) -> None:
        self._hover_item = None
        _, hidden_cnt = self._get_points()
        self._sync_outlier_label(hidden_cnt)
        self._canvas.update()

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
        self._hover_item = None
        self._data_rev += 1
        self._pts_cache_key = None
        self._cls_cache_key = None
        points, hidden_cnt = self._get_points()
        if points:
            ts_vals = [pt.dt_utc.timestamp() for pt in points if pt.dt_utc is not None]
            self._data_t_min = min(ts_vals) if ts_vals else 0.0
            self._data_t_max = max(ts_vals) if ts_vals else 0.0
        else:
            self._data_t_min = 0.0
            self._data_t_max = 0.0
        self._sync_outlier_label(hidden_cnt)
        self._sync_zoom_button()
        self._canvas.update()

    def _get_points(self) -> tuple[list, int]:
        hide_out = self._hide_outliers_chk.isChecked()
        key = (self._data_rev, hide_out)
        if self._pts_cache_key != key:
            self._pts_cache = compute_chart_points(self._sales, hide_outliers=hide_out)
            self._pts_cache_key = key
            self._cls_cache_key = None
        return self._pts_cache

    def _get_clusters(
        self,
        points: list,
        t_min: float,
        t_max: float,
        pw: float,
        is_art: bool,
    ) -> list[ChartCluster]:
        grouped = self._group_chk.isChecked()
        span = max(1.0, t_max - t_min)
        quant = max(1.0, span / 200.0)
        key = (self._pts_cache_key, int(t_min // quant), int(t_max // quant), round(pw, 0), grouped, is_art)
        if self._cls_cache_key != key:
            self._cls_cache = cluster_chart_points(
                points,
                t_min=t_min,
                t_max=t_max,
                plot_width=pw,
                enabled=grouped,
                is_artefact=is_art,
            )
            self._cls_cache_key = key
        return self._cls_cache

    def reset_zoom(self) -> None:
        if self._view_t_min is None and self._view_t_max is None:
            return
        self._view_t_min = None
        self._view_t_max = None
        self._hover_item = None
        self._sync_zoom_button()
        self._canvas.update()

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
        self._hover_item = None
        self._sync_zoom_button()
        self._canvas.update()


class _ChartCanvas(QWidget):
    def __init__(self, owner: QtPriceHistoryChart) -> None:
        super().__init__(owner)
        self.owner = owner
        self.setMouseTracking(True)

    def wheelEvent(self, event) -> None:  # noqa: N802
        o = self.owner
        if o._data_t_max <= o._data_t_min:
            return
        r = o._plot_rect
        pw = max(1.0, r.width())
        anchor = max(0.0, min(1.0, (event.position().x() - r.left()) / pw))
        steps = event.angleDelta().y() / 120.0
        if steps != 0.0:
            o._zoom_step(0.82**steps, anchor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        o = self.owner
        if event.button() == Qt.LeftButton and o._view_t_min is not None and o._view_t_max is not None:
            o._drag_state = (event.position().x(), o._view_t_min, o._view_t_max)
            self.setCursor(Qt.SizeHorCursor)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        o = self.owner
        if o._drag_state is not None:
            sx, s_min, s_max = o._drag_state
            pw = max(1.0, o._plot_rect.width())
            n_min, n_max = compute_pan_window(
                o._data_t_min,
                o._data_t_max,
                s_min,
                s_max,
                delta_px=float(event.position().x() - sx),
                plot_width=pw,
            )
            o._view_t_min = n_min
            o._view_t_max = n_max
            o._hover_item = None
            self.update()
            return

        mx, my = event.position().x(), event.position().y()
        best = None
        best_d2 = 26.0 * 26.0
        for px, py, cluster, col in o._plotted:
            d2 = (px - mx) ** 2 + (py - my) ** 2
            if d2 <= best_d2:
                best_d2 = d2
                best = (px, py, cluster, col)
        if best != o._hover_item:
            o._hover_item = best
            self.update()

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self.owner._drag_state = None
        self.setCursor(Qt.ArrowCursor)

    def mouseDoubleClickEvent(self, _event) -> None:  # noqa: N802
        self.owner.reset_zoom()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        if self.owner._hover_item is not None:
            self.owner._hover_item = None
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        o = self.owner
        w = self.width()
        h = self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # Background card
        p.setPen(QPen(QColor(UI_COLORS["border"]), 1))
        p.setBrush(QColor(UI_COLORS["bg_input"]))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 9, 9)

        o._plotted = []
        points, _hidden_cnt = o._get_points()

        if not points:
            o._data_t_min = 0.0
            o._data_t_max = 0.0
            p.setPen(QColor("#7b8983"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "Нет данных продаж за выбранный период")
            p.end()
            return

        if o._view_t_min is not None and o._view_t_max is not None and o._data_t_max > o._data_t_min:
            t_min = max(o._data_t_min, o._view_t_min)
            t_max = min(o._data_t_max, o._view_t_max)
            if t_max <= t_min:
                t_min, t_max = o._data_t_min, o._data_t_max
                o._view_t_min = None
                o._view_t_max = None
        else:
            t_min, t_max = o._data_t_min, o._data_t_max

        is_zoomed = (
            o._view_t_min is not None
            and o._view_t_max is not None
            and o._data_t_max > o._data_t_min
            and (t_max - t_min) < (o._data_t_max - o._data_t_min) * 0.995
        )

        x0, y0 = 60.0, 16.0
        x1, y1 = max(x0 + 20.0, w - 22.0), max(y0 + 20.0, h - 26.0)
        pw = x1 - x0
        ph = y1 - y0
        o._plot_rect = QRectF(x0, y0, pw, ph)

        is_art = o._item is not None and o._item.category == "artefact"
        clusters = o._get_clusters(points, t_min, t_max, pw, is_art)
        if not clusters:
            p.setPen(QColor("#7b8983"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "Нет сделок в выбранном окне (двойной клик — сброс)")
            p.end()
            return

        prices = [c.unit_price for c in clusters]
        y_min, y_max = min(prices), max(prices)
        if not is_zoomed:
            if o._median_unit and o._median_unit > 0:
                y_min = min(y_min, o._median_unit)
                y_max = max(y_max, o._median_unit)
            if o._p25_unit is not None and o._p75_unit is not None:
                y_min = min(y_min, o._p25_unit)
                y_max = max(y_max, o._p75_unit)
        if y_max <= y_min:
            d = max(1.0, y_min * 0.1)
            y_min = max(0.0, y_min - d)
            y_max += d
        else:
            pad_y = (y_max - y_min) * 0.12
            y_min = max(0.0, y_min - pad_y)
            y_max += pad_y

        def x_for(ts: float) -> float:
            if t_max <= t_min:
                return x0 + pw * 0.5
            return x0 + ((ts - t_min) / (t_max - t_min)) * pw

        def y_for(val: float) -> float:
            return y1 - ((val - y_min) / (y_max - y_min)) * ph

        mono_font = get_cached_font("Consolas", 8)
        p.setFont(mono_font)
        for i in range(5):
            frac = i / 4.0
            yy = y1 - frac * ph
            val = y_min + frac * (y_max - y_min)
            p.setPen(QPen(QColor("#1e2026"), 1))
            p.drawLine(QPointF(x0, yy), QPointF(x1, yy))
            p.setPen(QColor("#7b8983"))
            p.drawText(QRectF(2, yy - 8, x0 - 8, 16), Qt.AlignRight | Qt.AlignVCenter, format_compact_price(val))

        span_sec = t_max - t_min
        dt_fmt = "%H:%M" if span_sec <= 36 * 3600 else ("%d.%m %H:%M" if span_sec <= 7 * 86400 else "%d.%m")
        for i in range(5):
            frac = i / 4.0
            xx = x0 + frac * pw
            ts = t_min + frac * span_sec
            lbl = datetime.fromtimestamp(ts).astimezone().strftime(dt_fmt)
            p.setPen(QPen(QColor("#181a20"), 1))
            p.drawLine(QPointF(xx, y0), QPointF(xx, y1))
            p.setPen(QColor("#7b8983"))
            if i == 0:
                p.drawText(QRectF(xx, y1 + 4, 84, 16), Qt.AlignLeft | Qt.AlignVCenter, lbl)
            elif i == 4:
                p.drawText(QRectF(xx - 84, y1 + 4, 84, 16), Qt.AlignRight | Qt.AlignVCenter, lbl)
            else:
                p.drawText(QRectF(xx - 42, y1 + 4, 84, 16), Qt.AlignHCenter | Qt.AlignVCenter, lbl)

        if o._p25_unit is not None and o._p75_unit is not None and o._p75_unit > o._p25_unit:
            yp25 = max(y0, min(y1, y_for(o._p25_unit)))
            yp75 = max(y0, min(y1, y_for(o._p75_unit)))
            if yp25 > yp75:
                p.fillRect(QRectF(x0, yp75, pw, yp25 - yp75), QColor(59, 130, 246, 36))

        if o._median_unit is not None and y_min <= o._median_unit <= y_max:
            ym = y_for(o._median_unit)
            pen = QPen(QColor("#e8cb92"), 1.5, Qt.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(x0, ym), QPointF(x1, ym))

        if o._min_buyout_unit is not None and y_min <= o._min_buyout_unit <= y_max:
            yb = y_for(o._min_buyout_unit)
            pen = QPen(QColor("#4ade80"), 1.5, Qt.DotLine)
            p.setPen(pen)
            p.drawLine(QPointF(x0, yb), QPointF(x1, yb))

        col_buckets: dict[int, list[tuple[float, float]]] = {}
        for c in clusters:
            px = x_for(c.ts)
            py = y_for(c.unit_price)
            dot_col = "#2dd4bf"
            if is_art and o._item is not None:
                dot_col = get_rarity_hex("artefact", o._item.color, qlt=c.dominant_qlt) or "#2dd4bf"
            elif o._item is not None:
                dot_col = get_rarity_hex(o._item.category, o._item.color) or "#2dd4bf"
            o._plotted.append((px, py, c, dot_col))
            col_buckets.setdefault(int((px - x0) // 12.0), []).append((px, c.unit_price))

        trend_path = QPainterPath()
        trend_pts: list[tuple[float, float]] = []
        first_pt = True
        for col_idx in sorted(col_buckets.keys()):
            pts_c = col_buckets[col_idx]
            avg_px = sum(pt[0] for pt in pts_c) / len(pts_c)
            med_py = y_for(float(statistics.median(pt[1] for pt in pts_c)))
            trend_pts.append((avg_px, med_py))
            if first_pt:
                trend_path.moveTo(avg_px, med_py)
                first_pt = False
            else:
                trend_path.lineTo(avg_px, med_py)
        if len(trend_pts) >= 2:
            fill_path = QPainterPath(trend_path)
            fill_path.lineTo(trend_pts[-1][0], y1)
            fill_path.lineTo(trend_pts[0][0], y1)
            fill_path.closeSubpath()
            t_grad = QLinearGradient(x0, y0, x0, y1)
            t_grad.setColorAt(0.0, QColor(59, 130, 246, 46))
            t_grad.setColorAt(1.0, QColor(59, 130, 246, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(t_grad)
            p.drawPath(fill_path)

            p.setPen(QPen(QColor("#e8cb92"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(trend_path)

        for px, py, c, dot_col in o._plotted:
            r = min(10.0, 4.5 + 1.6 * math.log2(c.sales_count)) if c.sales_count > 1 else 3.5
            p.setPen(QPen(QColor("#f3f1ed" if c.sales_count > 1 else "#0c0d10"), 1.2))
            p.setBrush(QColor(dot_col))
            p.drawEllipse(QPointF(px, py), r, r)
            if c.sales_count >= 2:
                p.setPen(QColor("#f3f1ed"))
                p.drawText(QRectF(px - 18, max(y0, py - r - 14), 36, 12), Qt.AlignCenter, f"×{c.sales_count}")

        if o._hover_item is not None:
            px, py, c, _col = o._hover_item
            p.setPen(QPen(QColor("#525f5a"), 1, Qt.DashLine))
            p.drawLine(QPointF(px, y0), QPointF(px, y1))
            p.drawLine(QPointF(x0, py), QPointF(x1, py))
            p.setPen(QPen(QColor("#facc15"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(px, py), 8, 8)

            if c.sales_count == 1:
                rec = c.sample_record
                lines = [
                    f"Цена/шт: {_fmt_rub(rec.unit_price)} ₽",
                    f"Сумма: {_fmt_rub(rec.price)} ₽ ({rec.amount} шт)",
                    f"{rec.local_time_str} ({rec.time_ago})",
                ]
            else:
                lines = [
                    f"~{_fmt_rub(c.unit_price)} ₽/шт (×{c.sales_count})",
                    f"Всего: {c.total_amount} шт на {_fmt_rub(c.total_price)} ₽",
                    f"Диапазон: {format_compact_price(c.min_unit)}–{format_compact_price(c.max_unit)}",
                ]
            box_w = 205.0
            box_h = 16.0 * len(lines) + 12.0
            tx = min(w - box_w - 8.0, max(8.0, px + 12.0))
            ty = max(8.0, py - box_h - 10.0)
            p.setPen(QPen(QColor("#383c46"), 1))
            p.setBrush(QColor(11, 15, 25, 240))
            p.drawRoundedRect(QRectF(tx, ty, box_w, box_h), 6, 6)
            p.setPen(QColor("#f3f1ed"))
            p.setFont(get_cached_font("Segoe UI", 8))
            p.drawText(QRectF(tx + 8, ty + 6, box_w - 16, box_h - 12), Qt.AlignLeft | Qt.AlignVCenter, "\n".join(lines))

        p.end()


class QtMarketExplorerPage(QWidget):
    """Full-page native PySide6 Market & Item History Explorer."""

    _refresh_stage1 = Signal(int, str)
    _refresh_deep_progress = Signal(int, int, int, str, int)
    _refresh_done = Signal(int, str, object)

    def __init__(
        self,
        *,
        config: MonitorConfig,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        monitor: AuctionMonitor,
        icon_loader: ItemIconLoader,
        on_status: Callable[[str], None],
        on_ensure_credentials: Callable[[], bool],
        on_toggle_watchlist: Callable[[str], bool],
        on_sync_config: Callable[[], None],
        on_region_change: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setStyleSheet(MARKET_PAGE_QSS)
        self.config = config
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.monitor = monitor
        self.icon_loader = icon_loader
        self._on_status = on_status
        self._on_ensure_credentials = on_ensure_credentials
        self._on_toggle_watchlist = on_toggle_watchlist
        self._on_sync_config = on_sync_config
        self._on_region_change = on_region_change

        self._active = False
        self._loaded_once = False
        self._catalog_dirty = True
        self._last_hist_ver = -1
        self._last_ctx: tuple[str, str] = ("", "")
        self._last_detail_sig: tuple | None = None
        self._last_title_color: str = ""
        self._selected_item_id: str | None = None
        self._timeframe = "all"
        self._history_period = "3d"
        self._only_tier: tuple[int, int] | None = None
        self._lot_filter_criteria = LotFilterCriteria()
        self._lot_sort_key = "unit_asc"
        self._active_cat_tab = "popular"
        self._only_wl = False
        self._active_sub_tab = 0
        self._req_seq = 0
        self._stop_event = threading.Event()
        self._auto_remaining_sec = 0

        self._card_summaries: dict[str, MarketCardSummary] = {}
        self._catalog_rows: list[ItemInfo] = []
        self._current_analytics: ItemAnalytics | None = None
        self._current_ob_entries: list[OrderBookEntry] = []

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._render_catalog_list)

        self._auto_timer = QTimer(self)
        self._auto_timer.setTimerType(Qt.CoarseTimer)
        self._auto_timer.setInterval(1000)
        self._auto_timer.timeout.connect(self._on_auto_tick)

        self._refresh_stage1.connect(self._on_stage1_done)
        self._refresh_deep_progress.connect(self._on_deep_progress)
        self._refresh_done.connect(self._on_refresh_all_done)
        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._build_ui()

    def _build_ui(self) -> None:
        c = UI_COLORS
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(0)

        self._page_stack = AnimatedStackedWidget(self, duration_ms=160, start_opacity=0.84)
        outer.addWidget(self._page_stack, 1)

        # =====================================================================
        # SCREEN 0: Catalog Card Grid
        # =====================================================================
        catalog_w = QWidget()
        c_lay = QVBoxLayout(catalog_w)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(10)

        self._cat_guide_banner = InfoBanner(
            "Найдите предмет по названию или сокращению (например «Аммиак», «Кисель» или «БП») "
            "и нажмите на карточку, чтобы увидеть реальные лоты, историю продаж и график цены. "
            "Нажмите ♡ на карточке — предмет добавится в Избранное.",
            kind="info",
            title="Как пользоваться рынком",
            dismissible=True,
        )
        c_lay.addWidget(self._cat_guide_banner)

        top_card = QFrame()
        top_card.setObjectName("marketTopCard")
        tc_lay = QVBoxLayout(top_card)
        tc_lay.setContentsMargins(14, 12, 14, 12)
        tc_lay.setSpacing(10)

        # Search bar
        s_row = QHBoxLayout()
        s_row.setSpacing(6)
        self._cat_search_inp = QLineEdit()
        self._cat_search_inp.setObjectName("marketSearchInp")
        self._cat_search_inp.setPlaceholderText("🔍  Поиск предмета (например: Аммиак, Кисель, БП, ID)...")
        self._cat_search_inp.setToolTip(
            format_rich_tooltip(
                "Быстрый поиск по каталогу",
                "Ищет по русскому и английскому названию, ID предмета и популярным сокращениям (например «БП»).",
            )
        )
        self._cat_search_inp.textChanged.connect(lambda: self._search_timer.start())
        s_row.addWidget(self._cat_search_inp, 1)

        clr_btn = QPushButton("×")
        clr_btn.setObjectName("marketFilterBtn")
        clr_btn.setFixedSize(36, 36)
        clr_btn.setCursor(Qt.PointingHandCursor)
        clr_btn.setToolTip("Очистить строку поиска")
        clr_btn.clicked.connect(lambda: self._cat_search_inp.setText(""))
        s_row.addWidget(clr_btn)
        tc_lay.addLayout(s_row)

        # Controls row: Region | spacer | Favorites dropdown | Sort dropdown
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)

        reg_lbl = QLabel("Регион рынка")
        reg_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        ctrl_row.addWidget(reg_lbl)

        self._region_cb = QComboBox()
        self._region_cb.setObjectName("marketCombo")
        self._region_cb.setMinimumWidth(84)
        self._region_cb.setToolTip(
            format_rich_tooltip(
                "Регион аукциона",
                "Переключает сервер, по которому показываются активные лоты и история продаж (RU / EU / NA / SEA).",
            )
        )
        for reg in ("RU", "EU", "NA", "SEA"):
            self._region_cb.addItem(reg, reg.lower())
        self._sync_region_combo()
        self._region_cb.currentIndexChanged.connect(self._on_region_combo_changed)
        ctrl_row.addWidget(self._region_cb)

        ctrl_row.addStretch(1)

        self._fav_btn = QPushButton("♡ Избранное ▾")
        self._fav_btn.setObjectName("marketFilterBtn")
        self._fav_btn.setCursor(Qt.PointingHandCursor)
        self._fav_btn.setToolTip(
            format_rich_tooltip(
                "Избранные предметы",
                "Быстрый фильтр по вашему списку отслеживания и быстрый переход к любимым предметам.",
            )
        )
        self._fav_menu = QMenu(self)
        self._fav_menu.aboutToShow.connect(self._rebuild_fav_menu)
        self._fav_btn.setMenu(self._fav_menu)
        ctrl_row.addWidget(self._fav_btn)

        sort_lbl = QLabel("Сортировка")
        sort_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        ctrl_row.addWidget(sort_lbl)

        self._sort_cb = QComboBox()
        self._sort_cb.setObjectName("marketCombo")
        self._sort_cb.setMinimumWidth(196)
        self._sort_cb.setToolTip(
            format_rich_tooltip(
                "Сортировка каталога",
                "По умолчанию сверху показаны самые ликвидные предметы с наибольшим числом продаж за последние 24 часа.",
            )
        )
        for s_key, s_lbl in CATALOG_SORT_OPTIONS:
            self._sort_cb.addItem(s_lbl, s_key)
        self._sort_cb.currentIndexChanged.connect(self._render_catalog_list)
        ctrl_row.addWidget(self._sort_cb)

        tc_lay.addLayout(ctrl_row)

        # Category pills bar
        cat_bar = QWidget()
        cat_bar.setStyleSheet("background: transparent;")
        cat_flow = FlowLayout(cat_bar, margin=0, h_spacing=6, v_spacing=6)
        self._cat_tab_btns: dict[str, QPushButton] = {}
        for c_key, c_lbl, _ in MARKET_CATEGORY_TABS:
            btn = QPushButton(c_lbl)
            btn.setObjectName("marketCatTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(c_key == self._active_cat_tab)
            btn.setToolTip(f"Показать категорию «{c_lbl}»")
            btn.clicked.connect(lambda _c=False, k=c_key: self._set_category_tab(k))
            cat_flow.addWidget(btn)
            self._cat_tab_btns[c_key] = btn
        tc_lay.addWidget(cat_bar)

        c_lay.addWidget(top_card)

        # Found count bar
        stat_row = QHBoxLayout()
        stat_row.setContentsMargins(4, 0, 4, 0)
        self._cat_count_lbl = QLabel("Найдено: 0")
        self._cat_count_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        stat_row.addWidget(self._cat_count_lbl)
        stat_row.addStretch(1)
        hint_r = QLabel("Клик по карточке → лоты, продажи и график цены")
        hint_r.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px;")
        stat_row.addWidget(hint_r)
        c_lay.addLayout(stat_row)

        # Virtualized Card Grid <-> Friendly Empty State
        self._cat_body_stack = AnimatedStackedWidget(self, duration_ms=130, start_opacity=0.88)
        self._cat_model = _MarketCatalogModel(self.icon_loader, self)
        self._card_grid = _MarketCardGridView(self._cat_model, self.icon_loader, self)
        self._card_grid.item_activated.connect(lambda iid: self.open_item(iid, tier=None, force_fetch=False))
        self._card_grid.favorite_toggled.connect(self._toggle_watchlist_item_id)
        self._cat_body_stack.addWidget(self._card_grid)

        self._cat_empty_card = EmptyStateCard(
            "🔎",
            "Ничего не найдено",
            "По вашему запросу или выбранному фильтру нет подходящих предметов. Попробуйте очистить поиск или выбрать категорию «Популярное».",
            action_text="Сбросить фильтры каталога",
            on_action=self._reset_catalog_filters,
        )
        self._cat_body_stack.addWidget(self._cat_empty_card)
        c_lay.addWidget(self._cat_body_stack, 1)

        self._page_stack.addWidget(catalog_w)

        # =====================================================================
        # SCREEN 1: Item Detail View
        # =====================================================================
        self._detail_w = QWidget()
        self._detail_w.installEventFilter(self)
        d_lay = QVBoxLayout(self._detail_w)
        d_lay.setContentsMargins(0, 0, 0, 0)
        d_lay.setSpacing(10)

        # 1. Header Card
        hdr_card = QFrame()
        hdr_card.setObjectName("marketDetailCard")
        h_lay = QVBoxLayout(hdr_card)
        h_lay.setContentsMargins(14, 12, 14, 12)
        h_lay.setSpacing(10)

        h_top = QHBoxLayout()
        h_top.setSpacing(12)

        self._back_btn = QPushButton("← Каталог")
        self._back_btn.setObjectName("marketBackBtn")
        self._back_btn.setCursor(Qt.PointingHandCursor)
        self._back_btn.setToolTip("Вернуться к каталогу предметов (Esc)")
        self._back_btn.clicked.connect(self._back_to_catalog)
        h_top.addWidget(self._back_btn, 0, Qt.AlignTop)

        self._item_icon_lbl = QLabel()
        self._item_icon_lbl.setFixedSize(50, 50)
        self._item_icon_lbl.setAlignment(Qt.AlignCenter)
        self._item_icon_lbl.setStyleSheet(
            f"background: {c['bg_input']}; border: 1px solid {c['border_strong']}; border-radius: 10px;"
        )
        h_top.addWidget(self._item_icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        eyebrow_row = QHBoxLayout()
        eyebrow_row.setContentsMargins(0, 0, 0, 0)
        eyebrow_row.setSpacing(6)
        self._detail_pulse_dot = StatusPulseDot(size=10)
        eyebrow_row.addWidget(self._detail_pulse_dot)
        eyebrow = QLabel("ОБЗОР ПРЕДМЕТА НА РЫНКЕ")
        eyebrow.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {c['text_muted']}; letter-spacing: 0.8px;")
        eyebrow_row.addWidget(eyebrow)
        eyebrow_row.addStretch(1)
        title_col.addLayout(eyebrow_row)

        self._item_title_lbl = QLabel("")
        self._item_title_lbl.setMinimumWidth(100)
        self._item_title_lbl.setWordWrap(True)
        self._item_title_lbl.setStyleSheet(f"font-size: 18px; font-weight: 700; color: {c['text_primary']};")
        title_col.addWidget(self._item_title_lbl)
        self._item_sub_lbl = QLabel("")
        self._item_sub_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']};")
        title_col.addWidget(self._item_sub_lbl)
        h_top.addLayout(title_col, 1)
        h_lay.addLayout(h_top)

        hdr_btns = QWidget()
        hdr_btns.setStyleSheet("background: transparent;")
        hb_lay = FlowLayout(hdr_btns, margin=0, h_spacing=6, v_spacing=6)

        self._wl_btn = QPushButton("♡ В избранное")
        self._wl_btn.setObjectName("marketFilterBtn")
        self._wl_btn.setCursor(Qt.PointingHandCursor)
        self._wl_btn.setToolTip(
            format_rich_tooltip(
                "Избранное",
                "Добавляет предмет в личный список отслеживания для быстрого доступа и приоритета в сканере.",
            )
        )
        self._wl_btn.clicked.connect(self._toggle_selected_watchlist)
        hb_lay.addWidget(self._wl_btn)

        self._copy_btn = QPushButton("📋 Копировать")
        self._copy_btn.setObjectName("marketFilterBtn")
        self._copy_btn.setCursor(Qt.PointingHandCursor)
        self._copy_btn.setToolTip("Скопировать название предмета в буфер обмена (удобно вставить в поиск аукциона в игре)")
        self._copy_btn.clicked.connect(self._copy_selected_name)
        hb_lay.addWidget(self._copy_btn)

        self._refresh_btn = QPushButton("↻ Обновить")
        self._refresh_btn.setObjectName("accentBtn")
        self._refresh_btn.setCursor(Qt.PointingHandCursor)
        self._refresh_btn.setToolTip("Загрузить свежие активные лоты и последние продажи прямо сейчас")
        self._refresh_btn.clicked.connect(lambda: self.refresh_selected(force_history=True))
        hb_lay.addWidget(self._refresh_btn)

        self._deeper_btn = QPushButton("⏬ Глубже")
        self._deeper_btn.setObjectName("marketFilterBtn")
        self._deeper_btn.setCursor(Qt.PointingHandCursor)
        self._deeper_btn.setToolTip(
            format_rich_tooltip(
                "Догрузить старую историю",
                "Пошагово догружает более старые сделки (45 → 120 → 365 → 730 дней), чтобы точнее видеть тренд цены.",
            )
        )
        self._deeper_btn.clicked.connect(self._load_deeper_history)
        hb_lay.addWidget(self._deeper_btn)

        self._auto_chk = QCheckBox("Автообновление:")
        self._auto_chk.setToolTip("Автоматически обновляет лоты и продажи этого предмета через выбранный интервал")
        self._auto_chk.toggled.connect(self._on_auto_toggle)

        self._auto_cb = QComboBox()
        self._auto_cb.setObjectName("marketCombo")
        self._auto_cb.addItems(AUTO_INTERVAL_OPTIONS)
        self._auto_cb.setCurrentText("30с")
        self._auto_cb.setToolTip("Интервал автоматического обновления")
        self._auto_cb.currentIndexChanged.connect(self._on_auto_toggle)

        self._auto_cd_lbl = QLabel("")
        self._auto_cd_lbl.setFixedWidth(36)
        self._auto_cd_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-family: Consolas;")
        hb_lay.addWidget(make_inline_group(self._auto_chk, self._auto_cb, self._auto_cd_lbl, spacing=4))

        h_lay.addWidget(hdr_btns)
        d_lay.addWidget(hdr_card)

        # 1.5. Item-level Quality Selector Card (shown for artefacts / variable-quality items)
        self._item_qlt_card = QFrame()
        self._item_qlt_card.setObjectName("marketDetailCard")
        iq_lay = QHBoxLayout(self._item_qlt_card)
        iq_lay.setContentsMargins(14, 8, 14, 8)
        iq_lay.setSpacing(12)
        iq_lbl = QLabel("Качество артефакта:")
        iq_lbl.setStyleSheet(f"color: {c['text_primary']}; font-size: 12px; font-weight: 700;")
        iq_lay.addWidget(iq_lbl)

        self._item_qlt_cb = QComboBox()
        self._item_qlt_cb.setObjectName("marketQualityCombo")
        self._item_qlt_cb.setMinimumWidth(240)
        self._item_qlt_cb.setMaximumWidth(340)
        self._item_qlt_cb.addItem("Любое качество", "all")
        for q in ALL_QUALITIES:
            self._item_qlt_cb.addItem(QUALITY_FULL_NAMES[q], str(q))
            idx_q = self._item_qlt_cb.count() - 1
            self._item_qlt_cb.setItemData(idx_q, QColor(QUALITY_UI_HEX[q]), Qt.ForegroundRole)
        self._item_qlt_cb.currentIndexChanged.connect(self._on_item_quality_changed)
        iq_lay.addWidget(self._item_qlt_cb)

        iq_hint = QLabel("Применяется сразу ко всем вкладкам: Обзор, Лоты, История и График")
        iq_hint.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px;")
        iq_lay.addWidget(iq_hint, 1)
        self._item_qlt_card.hide()
        d_lay.addWidget(self._item_qlt_card)

        # 2. Sub-tabs Bar
        sub_bar = QHBoxLayout()
        sub_bar.setSpacing(6)
        self._sub_tab_btns: list[QPushButton] = []
        sub_tabs_meta = (
            ("⊞ Обзор", "Главные цифры, 5 лучших лотов, 5 последних продаж и сводка по тирам"),
            ("☰ Лоты", "Все активные лоты на аукционе с сортировкой и фильтрами"),
            ("↺ История", "Таблица реальных совершённых продаж за выбранный период"),
            ("📊 Аналитика", "Интерактивный график цены с фильтрами по периоду, качеству и заточке"),
        )
        for idx, (lbl, tip) in enumerate(sub_tabs_meta):
            btn = QPushButton(lbl)
            btn.setObjectName("marketSubTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(idx == 0)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c=False, i=idx: self._set_sub_tab(i))
            sub_bar.addWidget(btn)
            self._sub_tab_btns.append(btn)

        sub_bar.addStretch(1)
        self._detail_tier_badge_btn = QPushButton("")
        self._detail_tier_badge_btn.setObjectName("marketFilterBtn")
        self._detail_tier_badge_btn.setCursor(Qt.PointingHandCursor)
        self._detail_tier_badge_btn.setToolTip("Нажмите, чтобы снять фильтр по выбранному тиру")
        self._detail_tier_badge_btn.setStyleSheet(
            make_pill_style(c["amber_soft"], bg_alpha=0.16, border_alpha=0.55, radius=8, padding="4px 11px", font_size=11)
        )
        self._detail_tier_badge_btn.clicked.connect(self._clear_only_tier)
        self._detail_tier_badge_btn.hide()
        sub_bar.addWidget(self._detail_tier_badge_btn)
        d_lay.addLayout(sub_bar)

        # 3. Sub-tabs Stack (smooth fade transition)
        self._sub_stack = AnimatedStackedWidget(self, duration_ms=140, start_opacity=0.88)
        d_lay.addWidget(self._sub_stack, 1)

        def _make_kpi_card(
            title: str,
            accent_hex: str,
            val_hex: str,
            tooltip_title: str,
            tooltip_body: str,
            *,
            val_size: int = 17,
        ) -> tuple[QFrame, QLabel, QLabel]:
            card = QFrame()
            card.setObjectName("marketKpiCard")
            card.setStyleSheet(
                f"QFrame#marketKpiCard {{ background-color: {c['bg_card']}; border: 1px solid {c['border']}; "
                f"border-left: 3px solid {accent_hex}; border-radius: 10px; }}"
            )
            card.setToolTip(format_rich_tooltip(tooltip_title, tooltip_body))
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(3)
            t = QLabel(title)
            t.setStyleSheet(f"color: {c['text_secondary']}; font-size: 11px; font-weight: 600; background: transparent;")
            v = QLabel("—")
            v.setStyleSheet(
                f"font-size: {val_size}px; font-weight: 700; font-family: Consolas; color: {val_hex}; background: transparent;"
            )
            s = QLabel("—")
            s.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px; background: transparent;")
            cl.addWidget(t)
            cl.addWidget(v)
            cl.addWidget(s)
            return card, v, s

        # --- Sub-tab 0: Обзор ---
        ov_w = QWidget()
        ov_lay = QVBoxLayout(ov_w)
        ov_lay.setContentsMargins(0, 0, 0, 0)
        ov_lay.setSpacing(10)

        ov_kpi_grid = QGridLayout()
        ov_kpi_grid.setSpacing(10)
        self._ov_kpi_cards: list[tuple[QLabel, QLabel]] = []
        ov_kpi_defs = (
            (
                "Мин. выкуп",
                c["green"],
                c["green_soft"],
                "Минимальная цена выкупа",
                "Самая низкая цена за 1 штуку среди текущих лотов на аукционе. Спред показывает разрыв до второго по дешевизне лота.",
            ),
            (
                "Медиана рынка",
                c["blue"],
                c["text_primary"],
                "Медианная цена продаж",
                "Серединная реальная цена продаж без влияния случайных выбросов. P25–P75 — рабочий коридор, в котором проходит половина всех сделок.",
            ),
            (
                "Диапазон цен",
                c["purple"],
                c["text_primary"],
                "Диапазон и волатильность",
                "Минимум и максимум реальных продаж. Волатильность показывает разброс цены — чем меньше %, тем стабильнее цена.",
            ),
            (
                "Продаж за 24ч",
                c["amber"],
                c["amber_soft"],
                "Активность и ликвидность",
                "Сколько раз предмет купили за последние сутки, неделю и месяц. Чем выше число, тем быстрее он перепродаётся.",
            ),
        )
        for idx, (title, acc, val_c, tt_t, tt_b) in enumerate(ov_kpi_defs):
            card, v, s = _make_kpi_card(title, acc, val_c, tt_t, tt_b, val_size=17)
            ov_kpi_grid.addWidget(card, 0, idx)
            self._ov_kpi_cards.append((v, s))
        ov_lay.addLayout(ov_kpi_grid)

        prev_row = QHBoxLayout()
        prev_row.setSpacing(10)

        # Left preview: Top 5 Lots
        ov_lots_card = QFrame()
        ov_lots_card.setObjectName("marketDetailCard")
        olc = QVBoxLayout(ov_lots_card)
        olc.setContentsMargins(14, 10, 14, 10)
        olc.setSpacing(6)
        ol_hdr = SectionHeader("Топ-5 активных лотов", "Самые выгодные предложения прямо сейчас")
        ol_go = QPushButton("Все лоты →")
        ol_go.setObjectName("marketPeriodBtn")
        ol_go.setCursor(Qt.PointingHandCursor)
        ol_go.clicked.connect(lambda: self._set_sub_tab(1))
        ol_hdr.add_action(ol_go)
        olc.addWidget(ol_hdr)

        self._ov_lots_table = QTableWidget(0, 4)
        self._ov_lots_table.setObjectName("marketRefTable")
        self._ov_lots_table.setHorizontalHeaderLabels(["Цена/шт", "Шт", "Качество", "До конца"])
        self._ov_lots_table.verticalHeader().setVisible(False)
        self._ov_lots_table.verticalHeader().setDefaultSectionSize(34)
        self._ov_lots_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ov_lots_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ov_lots_table.setShowGrid(False)
        self._ov_lots_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        olc.addWidget(self._ov_lots_table, 1)
        prev_row.addWidget(ov_lots_card, 1)

        # Right preview: Last 5 Sales
        ov_sales_card = QFrame()
        ov_sales_card.setObjectName("marketDetailCard")
        osc = QVBoxLayout(ov_sales_card)
        osc.setContentsMargins(14, 10, 14, 10)
        osc.setSpacing(6)
        os_hdr = SectionHeader("Последние 5 продаж", "Свежие завершённые сделки на аукционе")
        os_go = QPushButton("Вся история →")
        os_go.setObjectName("marketPeriodBtn")
        os_go.setCursor(Qt.PointingHandCursor)
        os_go.clicked.connect(lambda: self._set_sub_tab(2))
        os_hdr.add_action(os_go)
        osc.addWidget(os_hdr)

        self._ov_sales_table = QTableWidget(0, 4)
        self._ov_sales_table.setObjectName("marketRefTable")
        self._ov_sales_table.setHorizontalHeaderLabels(["Когда", "Цена/шт", "Шт", "Вариант"])
        self._ov_sales_table.verticalHeader().setVisible(False)
        self._ov_sales_table.verticalHeader().setDefaultSectionSize(34)
        self._ov_sales_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ov_sales_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ov_sales_table.setShowGrid(False)
        self._ov_sales_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        osc.addWidget(self._ov_sales_table, 1)
        prev_row.addWidget(ov_sales_card, 1)

        ov_lay.addLayout(prev_row, 2)

        # Tiers summary card
        tiers_card = QFrame()
        tiers_card.setObjectName("marketDetailCard")
        t_lay = QVBoxLayout(tiers_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(6)
        t_hdr = SectionHeader(
            "Сводка по тирам и вариантам",
            "Нажмите на любую строку, чтобы отфильтровать лоты, историю и график только для этого качества/заточки",
        )
        t_lay.addWidget(t_hdr)

        self._tiers_table = QTableWidget(0, 10)
        self._tiers_table.setObjectName("marketRefTable")
        tier_headers = (
            ("Тир", "Комбинация редкости и уровня заточки"),
            ("Лотов", "Сколько активных лотов сейчас на аукционе"),
            ("Шт", "Общее количество единиц во всех лотах"),
            ("Мин. выкуп", "Минимальная цена выкупа за 1 шт"),
            ("Медиана", "Медианная реальная цена продаж"),
            ("Мин–Макс", "Диапазон цен продаж за период"),
            ("24ч", "Количество продаж за последние 24 часа"),
            ("7д", "Количество продаж за 7 дней"),
            ("Всего", "Всего записей продаж в загруженной истории"),
            ("Волат. %", "Разброс цен в процентах — чем ниже, тем стабильнее цена"),
        )
        self._tiers_table.setHorizontalHeaderLabels([h[0] for h in tier_headers])
        for c_idx, (_h_lbl, h_tip) in enumerate(tier_headers):
            hi = self._tiers_table.horizontalHeaderItem(c_idx)
            if hi is not None:
                hi.setToolTip(h_tip)
        self._tiers_table.verticalHeader().setVisible(False)
        self._tiers_table.verticalHeader().setDefaultSectionSize(32)
        self._tiers_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._tiers_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._tiers_table.setShowGrid(False)
        self._tiers_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._tiers_table.setCursor(Qt.PointingHandCursor)
        self._tiers_table.cellClicked.connect(self._on_tier_row_click)
        t_lay.addWidget(self._tiers_table, 1)
        ov_lay.addWidget(tiers_card, 3)

        self._sub_stack.addWidget(ov_w)

        # --- Sub-tab 1: Лоты ---
        lots_card = QFrame()
        lots_card.setObjectName("marketDetailCard")
        lc_lay = QVBoxLayout(lots_card)
        lc_lay.setContentsMargins(16, 14, 16, 14)
        lc_lay.setSpacing(10)

        lots_hdr = QHBoxLayout()
        lots_hdr.setSpacing(10)
        lh_left = QVBoxLayout()
        lh_left.setSpacing(2)
        lh_title = QLabel("Все активные лоты")
        lh_title.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {c['text_primary']};")
        lh_left.addWidget(lh_title)
        self._lots_sub_lbl = QLabel("По условиям: 0 · Всего для варианта: 0")
        self._lots_sub_lbl.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']};")
        lh_left.addWidget(self._lots_sub_lbl)
        lots_hdr.addLayout(lh_left, 1)

        lh_right = QHBoxLayout()
        lh_right.setSpacing(8)
        self._lots_sort_cb = QComboBox()
        self._lots_sort_cb.setObjectName("marketCombo")
        self._lots_sort_cb.setMinimumWidth(205)
        self._lots_sort_cb.setToolTip("Как упорядочить список активных лотов")
        for sk, sl in LOT_SORT_OPTIONS:
            self._lots_sort_cb.addItem(sl, sk)
        self._lots_sort_cb.currentIndexChanged.connect(self._on_lots_sort_changed)
        lh_right.addWidget(self._lots_sort_cb)

        self._lots_filter_btn = QPushButton("⚙ Фильтры")
        self._lots_filter_btn.setObjectName("marketFilterBtn")
        self._lots_filter_btn.setCursor(Qt.PointingHandCursor)
        self._lots_filter_btn.setToolTip("Открыть боковую панель фильтров по цене, количеству, времени и выкупу")
        self._lots_filter_btn.clicked.connect(self._open_lots_drawer)
        lh_right.addWidget(self._lots_filter_btn)

        self._lots_quick_reset_btn = QPushButton("Сбросить")
        self._lots_quick_reset_btn.setObjectName("ghostBtn")
        self._lots_quick_reset_btn.setCursor(Qt.PointingHandCursor)
        self._lots_quick_reset_btn.setToolTip("Снять все фильтры лотов")
        self._lots_quick_reset_btn.clicked.connect(self._quick_reset_lot_filters)
        self._lots_quick_reset_btn.hide()
        lh_right.addWidget(self._lots_quick_reset_btn)

        lots_hdr.addLayout(lh_right)
        lc_lay.addLayout(lots_hdr)

        self._lots_body_stack = AnimatedStackedWidget(self, duration_ms=130, start_opacity=0.90)

        self._lots_table = QTableWidget(0, 6)
        self._lots_table.setObjectName("marketRefTable")
        lot_headers = (
            ("Цена за единицу", "Стоимость 1 штуки в лоте (для быстрого сравнения стаков)"),
            ("Количество", "Сколько штук выставлено в одном лоте"),
            ("Общая стоимость", "Полная цена выкупа или текущая ставка за весь лот"),
            ("Качество", "Редкость предмета или артефакта"),
            ("Заточка", "Уровень усиления предмета (+0…+15)"),
            ("Завершение", "Точное время окончания лота и сколько осталось"),
        )
        self._lots_table.setHorizontalHeaderLabels([h[0] for h in lot_headers])
        for c_idx, (_h_lbl, h_tip) in enumerate(lot_headers):
            hi = self._lots_table.horizontalHeaderItem(c_idx)
            if hi is not None:
                hi.setToolTip(h_tip)
        self._lots_table.verticalHeader().setVisible(False)
        self._lots_table.verticalHeader().setDefaultSectionSize(54)
        self._lots_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._lots_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._lots_table.setShowGrid(False)
        self._lots_table.setItemDelegateForColumn(5, _ExpiryCellDelegate(self._lots_table))
        lh = self._lots_table.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.Stretch)
        lh.setSectionResizeMode(1, QHeaderView.Stretch)
        lh.setSectionResizeMode(2, QHeaderView.Stretch)
        lh.setSectionResizeMode(3, QHeaderView.Stretch)
        lh.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        lh.setSectionResizeMode(5, QHeaderView.Stretch)
        self._lots_body_stack.addWidget(self._lots_table)

        self._lots_empty_card = EmptyStateCard(
            "📦",
            "Активных лотов не найдено",
            "Сейчас на аукционе нет лотов под выбранные условия — обновите данные или сбросьте фильтры.",
            action_text="↻ Обновить с аукциона",
            on_action=lambda: self.refresh_selected(force_history=False),
            secondary_text="Сбросить фильтры",
            on_secondary=self._quick_reset_lot_filters,
        )
        self._lots_body_stack.addWidget(self._lots_empty_card)
        lc_lay.addWidget(self._lots_body_stack, 1)

        self._sub_stack.addWidget(lots_card)

        # --- Sub-tab 2: История ---
        hist_card = QFrame()
        hist_card.setObjectName("marketDetailCard")
        hc_lay = QVBoxLayout(hist_card)
        hc_lay.setContentsMargins(16, 14, 16, 14)
        hc_lay.setSpacing(10)

        hist_hdr = QHBoxLayout()
        hh_left = QVBoxLayout()
        hh_left.setSpacing(2)
        hh_title = QLabel("История продаж")
        hh_title.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {c['text_primary']};")
        hh_left.addWidget(hh_title)
        hh_sub = QLabel("Реальные завершённые продажи. Нажмите на заголовок столбца, чтобы отсортировать.")
        hh_sub.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']};")
        hh_left.addWidget(hh_sub)
        hist_hdr.addLayout(hh_left, 1)

        hh_periods = QHBoxLayout()
        hh_periods.setSpacing(4)
        self._hist_period_btns: dict[str, QPushButton] = {}
        for pk, pl in HISTORY_PERIOD_OPTIONS:
            btn = QPushButton(pl)
            btn.setObjectName("marketPeriodBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(pk == self._history_period)
            btn.setToolTip(f"Показать продажи за последние {pl}")
            btn.clicked.connect(lambda _c=False, k=pk: self._set_history_period(k))
            hh_periods.addWidget(btn)
            self._hist_period_btns[pk] = btn
        hist_hdr.addLayout(hh_periods)
        hc_lay.addLayout(hist_hdr)

        hist_empty_row = QHBoxLayout()
        hist_empty_row.setSpacing(8)
        self._hist_empty_lbl = QLabel("")
        self._hist_empty_lbl.setWordWrap(True)
        self._hist_empty_lbl.setStyleSheet(f"color: {c['amber_soft']}; font-size: 12px; padding: 4px 0;")
        self._hist_empty_lbl.hide()
        hist_empty_row.addWidget(self._hist_empty_lbl, 1)

        self._hist_widen_btn = QPushButton("Показать за 365д")
        self._hist_widen_btn.setObjectName("pillBtn")
        self._hist_widen_btn.setCursor(Qt.PointingHandCursor)
        self._hist_widen_btn.clicked.connect(lambda: self._set_history_period("365d"))
        self._hist_widen_btn.hide()
        hist_empty_row.addWidget(self._hist_widen_btn)
        hc_lay.addLayout(hist_empty_row)

        self._sales_table = QTableWidget(0, 5)
        self._sales_table.setObjectName("marketRefTable")
        sales_headers = (
            ("Время продажи", "Дата и время, когда лот был выкуплен (ваше локальное время)"),
            ("Вариант", "Качество и уровень заточки проданного предмета"),
            ("Количество", "Сколько штук было в проданном лоте"),
            ("Общая стоимость", "Полная сумма сделки"),
            ("Цена за единицу", "Фактическая цена за 1 штуку"),
        )
        self._sales_table.setHorizontalHeaderLabels([h[0] for h in sales_headers])
        for c_idx, (_h_lbl, h_tip) in enumerate(sales_headers):
            hi = self._sales_table.horizontalHeaderItem(c_idx)
            if hi is not None:
                hi.setToolTip(h_tip)
        self._sales_table.verticalHeader().setVisible(False)
        self._sales_table.verticalHeader().setDefaultSectionSize(42)
        self._sales_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._sales_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._sales_table.setSortingEnabled(True)
        self._sales_table.setWordWrap(False)
        self._sales_table.setShowGrid(False)
        sh = self._sales_table.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.Stretch)
        sh.setSectionResizeMode(1, QHeaderView.Stretch)
        sh.setSectionResizeMode(2, QHeaderView.Stretch)
        sh.setSectionResizeMode(3, QHeaderView.Stretch)
        sh.setSectionResizeMode(4, QHeaderView.Stretch)
        hc_lay.addWidget(self._sales_table, 1)

        self._sub_stack.addWidget(hist_card)

        # --- Sub-tab 3: Аналитика ---
        ana_w = QWidget()
        a_lay = QVBoxLayout(ana_w)
        a_lay.setContentsMargins(0, 0, 0, 0)
        a_lay.setSpacing(10)

        fbar = QFrame()
        fbar.setObjectName("panelFrame")
        fb_lay = FlowLayout(fbar, h_spacing=10, v_spacing=6)
        fb_lay.setContentsMargins(12, 8, 12, 8)

        self._tf_buttons: dict[str, QPushButton] = {}
        tf_lbl_w = QLabel("Период:")
        tf_lbl_w.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        tf_widgets: list[QWidget] = [tf_lbl_w]
        for tf_key, tf_lbl in TIMEFRAME_OPTIONS:
            btn = QPushButton(tf_lbl)
            btn.setObjectName("marketPeriodBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(tf_key == "all")
            btn.setToolTip(f"Показать статистику и график за период: {tf_lbl}")
            btn.clicked.connect(lambda _c=False, k=tf_key: self._set_timeframe(k))
            tf_widgets.append(btn)
            self._tf_buttons[tf_key] = btn
        fb_lay.addWidget(make_inline_group(*tf_widgets, spacing=4))

        self._qlt_cb = QComboBox()
        self._qlt_cb.setObjectName("marketCombo")
        self._qlt_cb.setToolTip("Фильтр по качеству артефакта на графике")
        self._qlt_cb.addItem("Все", "all")
        for q in ALL_QUALITIES:
            self._qlt_cb.addItem(QUALITY_NAMES[q], str(q))
        self._qlt_cb.currentIndexChanged.connect(lambda: self._on_filter_changed())
        qlt_lbl_w = QLabel("Качество:")
        qlt_lbl_w.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        fb_lay.addWidget(make_inline_group(qlt_lbl_w, self._qlt_cb, spacing=6))

        self._min_upg_cb = QComboBox()
        self._min_upg_cb.setObjectName("marketCombo")
        self._min_upg_cb.setToolTip("Минимальный уровень заточки")
        self._min_upg_cb.addItems(UPGRADE_LABELS)
        self._min_upg_cb.currentIndexChanged.connect(lambda: self._on_filter_changed("min"))

        self._max_upg_cb = QComboBox()
        self._max_upg_cb.setObjectName("marketCombo")
        self._max_upg_cb.setToolTip("Максимальный уровень заточки")
        self._max_upg_cb.addItems(UPGRADE_LABELS)
        self._max_upg_cb.setCurrentText("+15")
        self._max_upg_cb.currentIndexChanged.connect(lambda: self._on_filter_changed("max"))
        upg_lbl_w = QLabel("Заточка:")
        upg_lbl_w.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 600;")
        fb_lay.addWidget(make_inline_group(upg_lbl_w, self._min_upg_cb, QLabel("–"), self._max_upg_cb, spacing=4))

        reset_btn = QPushButton("Сброс")
        reset_btn.setObjectName("marketFilterBtn")
        reset_btn.setCursor(Qt.PointingHandCursor)
        reset_btn.setToolTip("Вернуть период «Всё», любое качество и заточку +0–+15")
        reset_btn.clicked.connect(self._reset_item_filters)
        fb_lay.addWidget(reset_btn)

        self._tier_badge_lbl = QLabel("")
        self._tier_badge_lbl.setStyleSheet(f"color: {c['amber_soft']}; font-weight: 700; font-size: 11px;")
        fb_lay.addWidget(self._tier_badge_lbl)
        a_lay.addWidget(fbar)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self._kpi_cards: list[tuple[QLabel, QLabel]] = []
        ana_kpi_defs = (
            (
                "Стакан (Аукцион)",
                c["green"],
                c["green_soft"],
                "Текущий стакан аукциона",
                "Минимальный лот прямо сейчас, количество активных лотов и спред (разрыв) до второго лота.",
            ),
            (
                "Медиана рынка",
                c["blue"],
                c["text_primary"],
                "Медиана продаж за период",
                "Реальная серединная цена продаж и рабочий коридор P25–P75 (средние 50% сделок).",
            ),
            (
                "Диапазон (период)",
                c["purple"],
                c["text_primary"],
                "Разброс и волатильность",
                "Минимальная и максимальная цена сделок за выбранный период + процент волатильности.",
            ),
            (
                "Ликвидность",
                c["amber"],
                c["amber_soft"],
                "Скорость продаж",
                "Количество реальных продаж за 24ч, 7д, 30д и за всё время.",
            ),
        )
        for idx, (title, acc, val_c, tt_t, tt_b) in enumerate(ana_kpi_defs):
            card, v, s = _make_kpi_card(title, acc, val_c, tt_t, tt_b, val_size=15)
            kpi_grid.addWidget(card, 0, idx)
            self._kpi_cards.append((v, s))
        a_lay.addLayout(kpi_grid)

        self._chart = QtPriceHistoryChart()
        self._chart.setObjectName("panelFrame")
        a_lay.addWidget(self._chart, 1)

        self._sub_stack.addWidget(ana_w)

        # Slide-over filter drawer over detail_w
        self._lots_drawer = _LotsFilterDrawer(self._detail_w)
        self._lots_drawer.applied.connect(self._on_lots_filter_applied)

        esc_sc = QShortcut(QKeySequence(Qt.Key_Escape), self._detail_w)
        esc_sc.setContext(Qt.WidgetWithChildrenShortcut)
        esc_sc.activated.connect(self._on_escape_pressed)

        self._page_stack.addWidget(self._detail_w)
        self._page_stack.setCurrentIndex(0)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._detail_w and event.type() == QEvent.Resize and self._lots_drawer.isVisible():
            self._lots_drawer.setGeometry(self._detail_w.rect())
        return super().eventFilter(obj, event)

    # --- Public Lifecycle ---

    def _detail_signature(self) -> tuple | None:
        item_id = self._selected_item_id
        if not item_id:
            return None
        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        lots_ts = cached_lots[0] if cached_lots is not None else None
        hist_ts = self.cache.get_history_ts(item_id, mode=self.config.mode, region=self.config.region)
        return (
            item_id,
            self.config.mode,
            self.config.region,
            self.config.commission_pct,
            self._timeframe,
            self._history_period,
            self._item_qlt_cb.currentData(),
            self._only_tier,
            self._qlt_cb.currentData(),
            self._min_upg_cb.currentText(),
            self._max_upg_cb.currentText(),
            self._lot_sort_key,
            self._lot_filter_criteria.price_mode,
            self._lot_filter_criteria.price_min,
            self._lot_filter_criteria.price_max,
            self._lot_filter_criteria.amount_min,
            self._lot_filter_criteria.amount_max,
            self._lot_filter_criteria.hours_min,
            self._lot_filter_criteria.hours_max,
            self._lot_filter_criteria.buyout_only,
            item_id in self.config.watchlist,
            lots_ts,
            hist_ts,
        )

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._sync_region_combo()
            ctx = (self.config.mode, self.config.region)
            hist_ver = self.cache.history_version
            if (
                not self._loaded_once
                or self._catalog_dirty
                or hist_ver != self._last_hist_ver
                or ctx != self._last_ctx
            ):
                self._catalog_dirty = False
                self.refresh_catalog(force=True)
            if self._selected_item_id and self._detail_signature() != self._last_detail_sig:
                self._render_item_detail()
            if self._auto_chk.isChecked() and self._page_stack.currentIndex() == 1:
                self._start_auto_timer()
        else:
            self._auto_timer.stop()

    def open_item(self, item_id: str, tier: tuple[int, int] | None = None, force_fetch: bool = False) -> None:
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return
        if item_id != self._selected_item_id:
            self._lot_filter_criteria = LotFilterCriteria()
            self._lots_drawer.set_criteria(self._lot_filter_criteria)
            self._update_filter_btn_label()
            self._lots_drawer.close_drawer()

        self._last_detail_sig = self._detail_signature()
        self._selected_item_id = item_id
        self._only_tier = tier
        self._qlt_cb.blockSignals(True)
        self._item_qlt_cb.blockSignals(True)
        self._min_upg_cb.blockSignals(True)
        self._max_upg_cb.blockSignals(True)
        try:
            if tier is not None:
                if item.category == "artefact":
                    idx = self._qlt_cb.findData(str(tier[0]))
                    self._qlt_cb.setCurrentIndex(max(0, idx))
                    i_idx = self._item_qlt_cb.findData(str(tier[0]))
                    self._item_qlt_cb.setCurrentIndex(max(0, i_idx))
                else:
                    self._qlt_cb.setCurrentIndex(0)
                    self._item_qlt_cb.setCurrentIndex(0)
                self._min_upg_cb.setCurrentText(f"+{tier[1]}")
                self._max_upg_cb.setCurrentText(f"+{tier[1]}")
            else:
                self._qlt_cb.setCurrentIndex(0)
                self._item_qlt_cb.setCurrentIndex(0)
                self._min_upg_cb.setCurrentText("+0")
                self._max_upg_cb.setCurrentText("+15")
        finally:
            self._qlt_cb.blockSignals(False)
            self._item_qlt_cb.blockSignals(False)
            self._min_upg_cb.blockSignals(False)
            self._max_upg_cb.blockSignals(False)

        self._page_stack.setCurrentIndex(1)
        self._render_item_detail()

        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        meta = self.cache.get_history_meta(item_id, mode=self.config.mode, region=self.config.region)
        now_ts = datetime.now().timestamp()
        lots_stale = cached_lots is None or (now_ts - cached_lots[0] > 30.0)
        hist_stale = meta["ts"] is None or (now_ts - meta["ts"] > self.cache.history_ttl_sec)
        needs_deep = meta["covered_days"] < 30.0 and (meta["total"] is None or meta["total"] > meta["count"])
        if force_fetch or lots_stale or hist_stale or needs_deep:
            self.refresh_selected(
                force_history=force_fetch or hist_stale,
                prompt_credentials=True,
                ensure_deep_days=45,
            )

        if self._active and self._auto_chk.isChecked():
            self._start_auto_timer()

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
            self._auto_chk.setChecked(False)
            self._auto_timer.stop()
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
        self._refresh_btn.setEnabled(False)
        self._deeper_btn.setEnabled(False)
        self._detail_pulse_dot.set_state("paused")
        self._item_sub_lbl.setText("Загрузка актуального стакана и истории продаж...")

        def _worker() -> None:
            err_msg: str | None = None
            saved_in_stage1 = ensure_deep_days is None
            try:
                self.monitor.fetch_item_snapshot(
                    item_id,
                    cfg_snap,
                    max_lots=600,
                    stop_event=self._stop_event,
                    fetch_history_if_missing=True,
                    force_refresh_history=force_history,
                    save_cache=saved_in_stage1,
                    merge_history=True,
                )
            except Exception as exc:
                err_msg = str(exc)

            if err_msg is not None or self._stop_event.is_set():
                try:
                    self._refresh_done.emit(req_seq, item_id, err_msg)
                except RuntimeError:
                    pass
                return

            try:
                self._refresh_stage1.emit(req_seq, item_id)
            except RuntimeError:
                return

            if ensure_deep_days is not None and not self._stop_event.is_set():
                meta = self.cache.get_history_meta(item_id, mode=cfg_snap.mode, region=cfg_snap.region)
                has_more = meta["total"] is None or meta["total"] > meta["count"]
                if meta["covered_days"] < (ensure_deep_days - 2) and has_more:
                    def _emit_deep(d: int, t: int, m: str) -> None:
                        if self._stop_event.is_set():
                            return
                        try:
                            self._refresh_deep_progress.emit(req_seq, d, t, m, ensure_deep_days)
                        except RuntimeError:
                            pass

                    try:
                        self.monitor.fetch_deep_history(
                            item_id,
                            cfg_snap,
                            target_days=ensure_deep_days,
                            max_requests=16,
                            stop_event=self._stop_event,
                            on_progress=_emit_deep,
                            save_cache=True,
                        )
                    except Exception as exc:
                        err_msg = str(exc)
                else:
                    try:
                        self.cache.save()
                    except Exception:
                        pass

            try:
                self._refresh_done.emit(req_seq, item_id, err_msg)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_stage1_done(self, req_seq: int, item_id: str) -> None:
        if req_seq != self._req_seq:
            return
        if self._page_stack.currentIndex() == 1:
            self._catalog_dirty = True
        else:
            self._card_summaries = self.cache.get_market_card_summaries(mode=self.config.mode, region=self.config.region)
            self._last_hist_ver = self.cache.history_version
            self._render_catalog_list()
        if self._selected_item_id == item_id:
            self._last_detail_sig = None
            self._render_item_detail()

    def _on_deep_progress(self, req_seq: int, done: int, tot: int, msg: str, days: int) -> None:
        if req_seq == self._req_seq:
            self._item_sub_lbl.setText(f"Догрузка истории до {days}д ({done}/{tot}): {msg}")

    def _on_refresh_all_done(self, req_seq: int, item_id: str, err_msg: object) -> None:
        if req_seq != self._req_seq:
            return
        self._refresh_btn.setEnabled(True)
        self._deeper_btn.setEnabled(True)
        if err_msg is not None:
            self._detail_pulse_dot.set_state("error")
            self._item_sub_lbl.setText(f"Ошибка обновления: {err_msg}")
            self._on_status(f"Ошибка обновления: {err_msg}")
        else:
            self._detail_pulse_dot.set_state("running" if self._auto_chk.isChecked() else "idle")
            if self._page_stack.currentIndex() == 1:
                self._catalog_dirty = True
            else:
                self._card_summaries = self.cache.get_market_card_summaries(mode=self.config.mode, region=self.config.region)
                self._last_hist_ver = self.cache.history_version
                self._render_catalog_list()
            if self._selected_item_id == item_id:
                self._last_detail_sig = None
                self._render_item_detail()

    def on_context_changed(self) -> None:
        self._sync_region_combo()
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
        wl_ids = set(self.config.watchlist.keys())
        self._cat_model.set_watchlist(wl_ids)
        self._update_fav_button_text()
        if self._selected_item_id:
            in_wl = self._selected_item_id in wl_ids
            self._wl_btn.setText("♥ В избранном ✓" if in_wl else "♡ В избранное")
        if self._only_wl:
            self._render_catalog_list()

    def refresh_catalog(self, force: bool = False) -> None:
        if not force and not self._active:
            self._catalog_dirty = True
            return
        self._catalog_dirty = False
        self._loaded_once = True
        self._last_hist_ver = self.cache.history_version
        self._last_ctx = (self.config.mode, self.config.region)
        self._card_summaries = self.cache.get_market_card_summaries(mode=self.config.mode, region=self.config.region)
        self._update_fav_button_text()
        self._render_catalog_list()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._auto_timer.stop()
        self._search_timer.stop()

    # --- Internal Helpers ---

    def _sync_region_combo(self) -> None:
        self._region_cb.blockSignals(True)
        try:
            idx = self._region_cb.findData(self.config.region.lower())
            self._region_cb.setCurrentIndex(max(0, idx))
        finally:
            self._region_cb.blockSignals(False)

    def _on_region_combo_changed(self) -> None:
        reg = str(self._region_cb.currentData() or "ru").lower()
        if reg == self.config.region.lower():
            return
        if self._on_region_change is not None:
            self._on_region_change(reg)
        else:
            self.config.region = reg
            self.on_context_changed()

    def _update_fav_button_text(self) -> None:
        cnt = len(self.config.watchlist)
        if self._only_wl:
            self._fav_btn.setText(f"♥ Избранное ({cnt}) ▾")
        else:
            self._fav_btn.setText("♡ Избранное ▾")

    def _rebuild_fav_menu(self) -> None:
        self._fav_menu.clear()
        all_act = QAction("Все предметы", self)
        all_act.setCheckable(True)
        all_act.setChecked(not self._only_wl)
        all_act.triggered.connect(lambda: self._set_only_watchlist(False))
        self._fav_menu.addAction(all_act)

        cnt = len(self.config.watchlist)
        wl_act = QAction(f"Только избранное ({cnt})", self)
        wl_act.setCheckable(True)
        wl_act.setChecked(self._only_wl)
        wl_act.triggered.connect(lambda: self._set_only_watchlist(True))
        self._fav_menu.addAction(wl_act)

        if self.config.watchlist:
            self._fav_menu.addSeparator()
            shown = 0
            for iid in self.config.watchlist:
                it = self.catalog.by_id.get(iid)
                if it is None:
                    continue
                act = QAction(f"♥ {it.name_ru}", self)
                act.triggered.connect(lambda _c=False, target_id=iid: self.open_item(target_id))
                self._fav_menu.addAction(act)
                shown += 1
                if shown >= 15:
                    break

    def _set_only_watchlist(self, only_wl: bool) -> None:
        self._only_wl = only_wl
        self._update_fav_button_text()
        self._render_catalog_list()

    def _set_category_tab(self, cat_key: str) -> None:
        self._active_cat_tab = cat_key
        for k, btn in self._cat_tab_btns.items():
            btn.setChecked(k == cat_key)
        self._render_catalog_list()

    def _reset_catalog_filters(self) -> None:
        self._cat_search_inp.blockSignals(True)
        self._cat_search_inp.setText("")
        self._cat_search_inp.blockSignals(False)
        self._only_wl = False
        self._active_cat_tab = "popular"
        for k, btn in self._cat_tab_btns.items():
            btn.setChecked(k == "popular")
        self._update_fav_button_text()
        self._render_catalog_list()

    def _render_catalog_list(self) -> None:
        wl_ids = set(self.config.watchlist.keys())
        sort_key = str(self._sort_cb.currentData() or "sales_24h")
        matched = filter_and_sort_market_cards(
            self.catalog.items,
            query=self._cat_search_inp.text(),
            category_tab_key=self._active_cat_tab,
            watchlist_ids=wl_ids,
            only_watchlist=self._only_wl,
            card_summaries=self._card_summaries,
            sort_key=sort_key,
        )
        self._catalog_rows = matched[:CATALOG_ROW_LIMIT]
        self._cat_count_lbl.setText(f"Найдено: {_fmt_rub(len(matched))}")
        self._cat_model.set_rows(self._catalog_rows, self._card_summaries, wl_ids)
        if self._catalog_rows:
            self._cat_body_stack.setCurrentIndex(0)
        else:
            if self._only_wl and not wl_ids:
                self._cat_empty_card.set_content(
                    icon_text="♡",
                    title="В избранном пока пусто",
                    description="Нажмите на сердечко ♡ на любой карточке предмета, чтобы добавить его в быстрый список отслеживания.",
                    action_text="Показать все предметы",
                )
            else:
                self._cat_empty_card.set_content(
                    icon_text="🔎",
                    title="Предметы не найдены",
                    description="По вашему запросу или выбранной категории нет совпадений. Попробуйте изменить поиск или сбросить фильтры.",
                    action_text="Сбросить фильтры каталога",
                )
            self._cat_body_stack.setCurrentIndex(1)

    def _on_icon_ready(self, item_id: str) -> None:
        if item_id == self._selected_item_id:
            pix = self.icon_loader.get_pixmap(item_id, 40)
            if pix is not None:
                self._item_icon_lbl.setPixmap(pix)
        self._cat_model.notify_icon_ready(item_id)

    def _back_to_catalog(self) -> None:
        self._auto_timer.stop()
        self._auto_cd_lbl.setText("")
        self._lots_drawer.close_drawer()
        if self._catalog_dirty:
            self.refresh_catalog(force=True)
        self._page_stack.setCurrentIndex(0)

    def _on_escape_pressed(self) -> None:
        if self._lots_drawer.isVisible():
            self._lots_drawer.close_drawer(animate=True)
        elif self._page_stack.currentIndex() == 1:
            self._back_to_catalog()

    def _set_sub_tab(self, idx: int) -> None:
        self._active_sub_tab = idx
        for i, btn in enumerate(self._sub_tab_btns):
            btn.setChecked(i == idx)
        self._sub_stack.setCurrentIndex(idx)
        if idx != 1 and self._lots_drawer.isVisible():
            self._lots_drawer.close_drawer()

    def _clear_only_tier(self) -> None:
        self._only_tier = None
        self._render_item_detail()
        show_toast(self, "Фильтр по тиру снят", kind="info", duration_ms=1500)

    def _set_history_period(self, period_key: str) -> None:
        self._history_period = period_key
        for k, btn in self._hist_period_btns.items():
            btn.setChecked(k == period_key)
        self._render_item_detail()

    def _on_item_quality_changed(self) -> None:
        q_data = self._item_qlt_cb.currentData()
        self._qlt_cb.blockSignals(True)
        try:
            idx = self._qlt_cb.findData(q_data)
            self._qlt_cb.setCurrentIndex(max(0, idx))
        finally:
            self._qlt_cb.blockSignals(False)
        self._only_tier = None
        self._render_item_detail()

    def _on_lots_sort_changed(self) -> None:
        self._lot_sort_key = str(self._lots_sort_cb.currentData() or "unit_asc")
        self._render_item_detail()

    def _open_lots_drawer(self) -> None:
        self._lots_drawer.set_criteria(self._lot_filter_criteria)
        self._lots_drawer.open_drawer()

    def _on_lots_filter_applied(self, criteria: LotFilterCriteria) -> None:
        self._lot_filter_criteria = criteria
        self._update_filter_btn_label()
        self._render_item_detail()
        cnt = criteria.active_count()
        if cnt > 0:
            show_toast(self, f"Применено фильтров лотов: {cnt}", kind="info", duration_ms=1800)
        else:
            show_toast(self, "Фильтры лотов сброшены", kind="info", duration_ms=1600)

    def _quick_reset_lot_filters(self) -> None:
        empty = LotFilterCriteria()
        self._lots_drawer.set_criteria(empty)
        self._lot_filter_criteria = empty
        self._update_filter_btn_label()
        self._render_item_detail()
        show_toast(self, "Фильтры лотов сброшены", kind="info", duration_ms=1600)

    def _update_filter_btn_label(self) -> None:
        cnt = self._lot_filter_criteria.active_count()
        self._lots_filter_btn.setText(f"⚙ Фильтры ({cnt})" if cnt > 0 else "⚙ Фильтры")
        self._lots_quick_reset_btn.setVisible(cnt > 0)

    def _set_timeframe(self, tf_key: str) -> None:
        self._timeframe = tf_key
        for k, btn in self._tf_buttons.items():
            btn.setChecked(k == tf_key)
        self._render_item_detail()

    def _on_filter_changed(self, changed: str | None = None) -> None:
        lo = _parse_upgrade_str(self._min_upg_cb.currentText(), MIN_UPGRADE_LEVEL)
        hi = _parse_upgrade_str(self._max_upg_cb.currentText(), MAX_UPGRADE_LEVEL)
        if lo > hi:
            if changed == "min":
                self._max_upg_cb.blockSignals(True)
                try:
                    self._max_upg_cb.setCurrentText(f"+{lo}")
                finally:
                    self._max_upg_cb.blockSignals(False)
            else:
                self._min_upg_cb.blockSignals(True)
                try:
                    self._min_upg_cb.setCurrentText(f"+{hi}")
                finally:
                    self._min_upg_cb.blockSignals(False)
        q_data = self._qlt_cb.currentData()
        self._item_qlt_cb.blockSignals(True)
        try:
            idx = self._item_qlt_cb.findData(q_data)
            self._item_qlt_cb.setCurrentIndex(max(0, idx))
        finally:
            self._item_qlt_cb.blockSignals(False)
        self._only_tier = None
        self._render_item_detail()

    def _reset_item_filters(self) -> None:
        self._timeframe = "all"
        for k, btn in self._tf_buttons.items():
            btn.setChecked(k == "all")
        self._qlt_cb.blockSignals(True)
        self._item_qlt_cb.blockSignals(True)
        self._min_upg_cb.blockSignals(True)
        self._max_upg_cb.blockSignals(True)
        try:
            self._qlt_cb.setCurrentIndex(0)
            self._item_qlt_cb.setCurrentIndex(0)
            self._min_upg_cb.setCurrentText("+0")
            self._max_upg_cb.setCurrentText("+15")
        finally:
            self._qlt_cb.blockSignals(False)
            self._item_qlt_cb.blockSignals(False)
            self._min_upg_cb.blockSignals(False)
            self._max_upg_cb.blockSignals(False)
        self._only_tier = None
        self._render_item_detail()

    def _load_deeper_history(self) -> None:
        if not self._selected_item_id:
            return
        meta = self.cache.get_history_meta(self._selected_item_id, mode=self.config.mode, region=self.config.region)
        cov = meta["covered_days"]
        next_days = 45 if cov < 40.0 else (120 if cov < 110.0 else (365 if cov < 330.0 else 730))
        self.refresh_selected(force_history=False, prompt_credentials=True, ensure_deep_days=next_days)

    def _toggle_watchlist_item_id(self, item_id: str) -> None:
        added = self._on_toggle_watchlist(item_id)
        self.on_watchlist_changed()
        it = self.catalog.by_id.get(item_id)
        nm = it.name_ru if it is not None else item_id
        if added:
            show_toast(self, f"Добавлено в избранное: {nm}", kind="success", duration_ms=1900)
        else:
            show_toast(self, f"Убрано из избранного: {nm}", kind="info", duration_ms=1800)

    def _toggle_selected_watchlist(self) -> None:
        if not self._selected_item_id:
            return
        self._toggle_watchlist_item_id(self._selected_item_id)

    def _copy_selected_name(self) -> None:
        if not self._selected_item_id:
            return
        it = self.catalog.by_id.get(self._selected_item_id)
        if it is not None:
            QApplication.clipboard().setText(it.name_ru)
            self._on_status(f"Скопировано в буфер обмена: {it.name_ru}")
            show_toast(self, f"Скопировано: {it.name_ru}", kind="success", duration_ms=1800)

    def _on_auto_toggle(self) -> None:
        if self._auto_chk.isChecked():
            self._start_auto_timer()
            self._detail_pulse_dot.set_state("running")
        else:
            self._auto_timer.stop()
            self._auto_cd_lbl.setText("")
            self._detail_pulse_dot.set_state("idle")

    def _start_auto_timer(self) -> None:
        self._auto_remaining_sec = _parse_interval_sec(self._auto_cb.currentText())
        self._auto_cd_lbl.setText(f"{self._auto_remaining_sec}с")
        self._auto_timer.start()

    def _on_auto_tick(self) -> None:
        if not self._active or not self._selected_item_id or self._page_stack.currentIndex() != 1:
            return
        win = self.window()
        if win is not None and (win.isMinimized() or not win.isVisible()):
            return
        self._auto_remaining_sec -= 1
        if self._auto_remaining_sec <= 0:
            if not self._refresh_btn.isEnabled():
                return
            self._auto_remaining_sec = _parse_interval_sec(self._auto_cb.currentText())
            self.refresh_selected(force_history=True, prompt_credentials=False)
        self._auto_cd_lbl.setText(f"{self._auto_remaining_sec}с")

    def _on_tier_row_click(self, row: int, _col: int) -> None:
        if self._current_analytics is None or row < 0 or row >= len(self._current_analytics.tier_rows):
            return
        tr = self._current_analytics.tier_rows[row]
        tk = tr.tier
        if self._only_tier == tk:
            self._only_tier = None
            show_toast(self, "Фильтр по тиру снят", kind="info", duration_ms=1500)
        else:
            self._only_tier = tk
            show_toast(self, f"Фильтр по тиру: {tr.tier_label}", kind="info", duration_ms=1800)
        self._render_item_detail()

    def _render_item_detail(self) -> None:
        item_id = self._selected_item_id
        if not item_id:
            return
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return
        self._last_detail_sig = self._detail_signature()

        r_hex = get_rarity_hex(item.category, item.color) or "#f3f1ed"
        self._item_title_lbl.setText(item.name_ru)
        if r_hex != self._last_title_color:
            self._last_title_color = r_hex
            self._item_title_lbl.setStyleSheet(f"font-size: 18px; font-weight: 700; color: {r_hex};")

        pix = self.icon_loader.get_pixmap(item_id, 40)
        self._item_icon_lbl.setPixmap(pix if pix is not None else make_fallback_pixmap(32, r_hex))
        self._wl_btn.setText("♥ В избранном ✓" if item_id in self.config.watchlist else "♡ В избранное")

        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        lots = cached_lots[2] if cached_lots is not None else []
        total_lots = cached_lots[1] if cached_lots is not None else 0
        prices = self.cache.get_history_any_age(item_id, mode=self.config.mode, region=self.config.region)
        meta = self.cache.get_history_meta(item_id, mode=self.config.mode, region=self.config.region)
        self._item_sub_lbl.setText(
            f"{format_item_subtitle(item)} · ID: {item.item_id} · История: {meta['count']} зап. ({meta['covered_days']:.0f}д)"
        )

        qlt_data = self._item_qlt_cb.currentData()
        allowed_q = {int(qlt_data)} if (qlt_data and qlt_data != "all") else None
        min_upg = _parse_upgrade_str(self._min_upg_cb.currentText(), MIN_UPGRADE_LEVEL)
        max_upg = _parse_upgrade_str(self._max_upg_cb.currentText(), MAX_UPGRADE_LEVEL)

        # Analytics for Аналитика tab & Overview/Tiers
        analytics = analyze_item_market(
            lots,
            prices,
            timeframe=self._timeframe,
            only_tier=self._only_tier,
            allowed_qualities=allowed_q,
            min_upgrade=min_upg,
            max_upgrade=max_upg,
            item=item,
        )
        self._current_analytics = analytics

        has_var_qlt = item.category == "artefact" or analytics.has_artefact_qualities
        self._item_qlt_card.setVisible(has_var_qlt)
        eff_allowed_q = allowed_q if has_var_qlt else None

        # History tab analytics (uses self._history_period: 24h / 7d / 30d / 90d / 365d)
        if self._history_period == self._timeframe and eff_allowed_q == allowed_q:
            hist_sales = analytics.filtered_sales
            hist_sales_total = analytics.sales_total
        elif self._timeframe == "all" and eff_allowed_q == allowed_q:
            hours_hp = TIMEFRAME_HOURS.get(self._history_period)
            if hours_hp is not None:
                cutoff_hp = datetime.now(timezone.utc) - timedelta(hours=hours_hp)
                hist_sales = [s for s in analytics.filtered_sales if s.dt_utc is not None and s.dt_utc >= cutoff_hp]
            else:
                hist_sales = analytics.filtered_sales
            hist_sales_total = analytics.sales_total
        else:
            hist_analytics = analyze_item_market(
                lots,
                prices,
                timeframe=self._history_period,
                only_tier=self._only_tier,
                allowed_qualities=eff_allowed_q,
                min_upgrade=min_upg,
                max_upgrade=max_upg,
                item=item,
            )
            hist_sales = hist_analytics.filtered_sales
            hist_sales_total = hist_analytics.sales_total

        if self._only_tier is not None:
            t_lbl = format_tier_label(self._only_tier, is_artefact=analytics.has_artefact_qualities)
            self._tier_badge_lbl.setText(f"Тир: {t_lbl} (клик — сброс)")
            self._detail_tier_badge_btn.setText(f"Тир: {t_lbl} ×")
            self._detail_tier_badge_btn.show()
        else:
            self._tier_badge_lbl.setText("")
            self._detail_tier_badge_btn.hide()

        if self._only_tier is not None:
            eff_lots = [lt for lt in lots if _tier_key(lt.get("additional")) == self._only_tier]
        else:
            eff_lots = [
                lt
                for lt in lots
                if (
                    (
                        allowed_q is None
                        or not (item.category == "artefact" or analytics.has_artefact_qualities)
                        or _tier_key(lt.get("additional"))[0] in allowed_q
                    )
                    and min_upg <= _tier_key(lt.get("additional"))[1] <= max_upg
                )
            ]

        ob_entries, ob_summary = build_order_book(
            item_id=item_id,
            lots=eff_lots,
            total_lots=total_lots if self._only_tier is None else len(eff_lots),
            only_tier=None,
            market_unit=analytics.median_sale,
            market_source="медиана" if analytics.median_sale else "",
            history_prices=prices,
            commission_pct=self.config.commission_pct,
            include_bid_only=True,
        )
        self._current_ob_entries = ob_entries

        # --- Update Аналитика KPI cards + Chart (unchanged behavior) ---
        self._kpi_cards[0][0].setText(f"{_fmt_rub(ob_summary.min_unit)} ₽" if ob_summary.min_unit else "—")
        sp = f" · спред {ob_summary.spread_to_second_pct:.1f}%" if ob_summary.spread_to_second_pct is not None else ""
        self._kpi_cards[0][1].setText(f"Лотов: {ob_summary.buyout_lots_all} ({ob_summary.shown_units} шт){sp}")

        self._kpi_cards[1][0].setText(f"{_fmt_rub(analytics.median_sale)} ₽" if analytics.median_sale else "—")
        self._kpi_cards[1][1].setText(
            f"P25–P75: {format_compact_price(analytics.p25_sale)} – {format_compact_price(analytics.p75_sale)}"
            if analytics.p25_sale is not None and analytics.p75_sale is not None
            else "нет данных"
        )

        self._kpi_cards[2][0].setText(
            f"{format_compact_price(analytics.min_sale)} – {format_compact_price(analytics.max_sale)}"
            if analytics.min_sale is not None and analytics.max_sale is not None
            else "—"
        )
        self._kpi_cards[2][1].setText(
            f"Волатильность: {analytics.volatility_pct:.1f}%" if analytics.volatility_pct is not None else "—"
        )

        self._kpi_cards[3][0].setText(f"{analytics.sales_24h} / 24ч")
        self._kpi_cards[3][1].setText(f"7д: {analytics.sales_7d} · 30д: {analytics.sales_30d} · Всего: {analytics.sales_total}")

        self._chart.set_data(
            analytics.filtered_sales,
            item=item,
            median_unit=analytics.median_sale,
            p25_unit=analytics.p25_sale,
            p75_unit=analytics.p75_sale,
            min_buyout_unit=ob_summary.min_unit,
            timeframe=self._timeframe,
        )

        # --- Update Обзор KPI cards & previews ---
        self._ov_kpi_cards[0][0].setText(f"{_fmt_rub(ob_summary.min_unit)} ₽" if ob_summary.min_unit else "—")
        self._ov_kpi_cards[0][1].setText(f"Лотов: {ob_summary.buyout_lots_all} ({ob_summary.shown_units} шт){sp}")
        self._ov_kpi_cards[1][0].setText(f"{_fmt_rub(analytics.median_sale)} ₽" if analytics.median_sale else "—")
        self._ov_kpi_cards[1][1].setText(
            f"P25–P75: {format_compact_price(analytics.p25_sale)} – {format_compact_price(analytics.p75_sale)}"
            if analytics.p25_sale is not None and analytics.p75_sale is not None
            else "нет данных"
        )
        self._ov_kpi_cards[2][0].setText(
            f"{format_compact_price(analytics.min_sale)} – {format_compact_price(analytics.max_sale)}"
            if analytics.min_sale is not None and analytics.max_sale is not None
            else "—"
        )
        self._ov_kpi_cards[2][1].setText(
            f"Волатильность: {analytics.volatility_pct:.1f}%" if analytics.volatility_pct is not None else "—"
        )
        self._ov_kpi_cards[3][0].setText(f"{analytics.sales_24h} / 24ч")
        self._ov_kpi_cards[3][1].setText(f"7д: {analytics.sales_7d} · 30д: {analytics.sales_30d} · Всего: {analytics.sales_total}")

        f_tbl_9b = get_cached_font("Segoe UI", 9, QFont.Bold)
        f_tbl_10b = get_cached_font("Segoe UI", 10, QFont.Bold)

        # Top 5 lots preview
        top_lots = ob_entries[:5]
        self._ov_lots_table.setUpdatesEnabled(False)
        try:
            self._ov_lots_table.setRowCount(len(top_lots))
            for r_idx, e in enumerate(top_lots):
                q_name, q_col = resolve_entry_quality(item, e.tier)
                u_str = "Ставка" if e.is_bid_only else f"{_fmt_rub(e.unit_buyout)} ₽"
                cells = [
                    QTableWidgetItem(u_str),
                    QTableWidgetItem(str(e.amount)),
                    QTableWidgetItem(q_name),
                    QTableWidgetItem(e.end_time_str),
                ]
                cells[0].setFont(f_tbl_9b)
                cells[1].setTextAlignment(Qt.AlignCenter)
                cells[2].setForeground(QColor(q_col))
                for c_idx, cell in enumerate(cells):
                    self._ov_lots_table.setItem(r_idx, c_idx, cell)
        finally:
            self._ov_lots_table.setUpdatesEnabled(True)

        # Last 5 sales preview
        top_sales = analytics.filtered_sales[:5]
        self._ov_sales_table.setUpdatesEnabled(False)
        try:
            self._ov_sales_table.setRowCount(len(top_sales))
            for r_idx, s in enumerate(top_sales):
                q_name, q_col = resolve_entry_quality(item, s.tier)
                var_txt = q_name if not s.tier[1] else f"{q_name} +{s.tier[1]}"
                cells = [
                    QTableWidgetItem(s.time_ago),
                    QTableWidgetItem(f"{_fmt_rub(s.unit_price)} ₽"),
                    QTableWidgetItem(str(s.amount)),
                    QTableWidgetItem(var_txt),
                ]
                cells[1].setFont(f_tbl_9b)
                cells[2].setTextAlignment(Qt.AlignCenter)
                cells[3].setForeground(QColor(q_col))
                for c_idx, cell in enumerate(cells):
                    self._ov_sales_table.setItem(r_idx, c_idx, cell)
        finally:
            self._ov_sales_table.setUpdatesEnabled(True)

        # --- Sub-tab 1: Лоты ---
        filtered_lots = filter_and_sort_lots(ob_entries, self._lot_filter_criteria, self._lot_sort_key)
        self._lots_sub_lbl.setText(f"По условиям: {len(filtered_lots)} · Всего для варианта: {len(ob_entries)}")
        if filtered_lots:
            self._lots_body_stack.setCurrentIndex(0)
        else:
            has_f = self._lot_filter_criteria.active_count() > 0 or self._only_tier is not None
            if has_f and ob_entries:
                self._lots_empty_card.set_content(
                    icon_text="⚙",
                    title="Нет лотов под выбранные фильтры",
                    description=f"Всего на аукционе для этого варианта {len(ob_entries)} лот(ов), но все скрыты фильтрами.",
                    action_text="↻ Обновить с аукциона",
                    secondary_text="Сбросить фильтры",
                )
            else:
                self._lots_empty_card.set_content(
                    icon_text="📦",
                    title="Активных лотов пока нет",
                    description="Сейчас на аукционе нет выставленных лотов этого варианта. Нажмите «Обновить», чтобы проверить свежие предложения.",
                    action_text="↻ Обновить с аукциона",
                    secondary_text="Сбросить фильтры" if has_f else "",
                )
            self._lots_body_stack.setCurrentIndex(1)
        self._lots_table.setUpdatesEnabled(False)
        try:
            self._lots_table.setRowCount(len(filtered_lots))
            for r_idx, e in enumerate(filtered_lots):
                q_name, q_col = resolve_entry_quality(item, e.tier)
                if e.is_bid_only:
                    bid_v = max(e.current_price, e.start_price)
                    unit_s = f"{_fmt_rub(bid_v / max(1, e.amount))} ₽ (ставка)" if bid_v > 0 else "Ставка"
                    tot_s = f"{_fmt_rub(bid_v)} ₽" if bid_v > 0 else "—"
                else:
                    unit_s = f"{_fmt_rub(e.unit_buyout)} ₽"
                    tot_s = f"{_fmt_rub(e.buyout_price)} ₽"

                dt_primary = format_market_datetime(e.end_time_iso)
                dt_secondary = format_remaining_verbose(e.end_time_iso)
                exp_item = QTableWidgetItem(dt_primary)
                exp_item.setData(_ExpiryCellDelegate.ROLE_LINES, (dt_primary, dt_secondary))

                row_items = [
                    QTableWidgetItem(unit_s),
                    QTableWidgetItem(str(e.amount)),
                    QTableWidgetItem(tot_s),
                    QTableWidgetItem(q_name),
                    QTableWidgetItem(f"+{e.tier[1]}"),
                    exp_item,
                ]
                row_items[0].setFont(f_tbl_10b)
                row_items[0].setForeground(QColor("#f8fafc" if not e.is_bid_only else "#94a3b8"))
                row_items[3].setForeground(QColor(q_col))
                for c_idx, cell in enumerate(row_items):
                    self._lots_table.setItem(r_idx, c_idx, cell)
        finally:
            self._lots_table.setUpdatesEnabled(True)

        # --- Sub-tab 2: История ---
        shown_sales = hist_sales[:500]
        if not shown_sales and (hist_sales_total > 0 or analytics.sales_total > 0):
            period_lbl = dict(HISTORY_PERIOD_OPTIONS).get(self._history_period, self._history_period)
            if eff_allowed_q is not None:
                q_lbl = QUALITY_FULL_NAMES.get(next(iter(eff_allowed_q)), "")
                self._hist_empty_lbl.setText(
                    f"Нет продаж качества «{q_lbl}» за период {period_lbl} — попробуйте другой период или «Любое качество»."
                )
            else:
                self._hist_empty_lbl.setText(
                    f"Нет продаж за выбранный период ({period_lbl}). "
                    f"Всего в истории: {hist_sales_total} — выберите более широкий период."
                )
            self._hist_empty_lbl.show()
            self._hist_widen_btn.setVisible(self._history_period != "365d")
        else:
            self._hist_empty_lbl.hide()
            self._hist_widen_btn.hide()

        self._sales_table.setUpdatesEnabled(False)
        self._sales_table.setSortingEnabled(False)
        try:
            self._sales_table.setRowCount(len(shown_sales))
            for r_idx, s in enumerate(shown_sales):
                ts_v = s.dt_utc.timestamp() if s.dt_utc is not None else 0.0
                q_name, q_col = resolve_entry_quality(item, s.tier)
                var_txt = q_name if not s.tier[1] else f"{q_name} +{s.tier[1]}"
                vals = [
                    _NumericTableItem(format_market_datetime(s.dt_utc or s.time_iso), ts_v),
                    QTableWidgetItem(var_txt),
                    _NumericTableItem(_fmt_rub(s.amount), s.amount),
                    _NumericTableItem(f"{_fmt_rub(s.price)} ₽", s.price),
                    _NumericTableItem(f"{_fmt_rub(s.unit_price)} ₽", s.unit_price),
                ]
                vals[1].setForeground(QColor(q_col))
                vals[2].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                vals[3].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                vals[4].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                vals[4].setFont(f_tbl_10b)
                for c_idx, cell in enumerate(vals):
                    self._sales_table.setItem(r_idx, c_idx, cell)
        finally:
            self._sales_table.setSortingEnabled(True)
            self._sales_table.setUpdatesEnabled(True)

        # --- Tiers table (in Обзор) ---
        self._tiers_table.setUpdatesEnabled(False)
        try:
            self._tiers_table.setRowCount(len(analytics.tier_rows))
            for r_idx, t in enumerate(analytics.tier_rows):
                rng = (
                    f"{format_compact_price(t.min_sale_unit)}–{format_compact_price(t.max_sale_unit)}"
                    if t.min_sale_unit is not None and t.max_sale_unit is not None
                    else "—"
                )
                row_items = [
                    QTableWidgetItem(t.tier_label),
                    QTableWidgetItem(str(t.active_lots)),
                    QTableWidgetItem(str(t.active_units)),
                    QTableWidgetItem(_fmt_rub(t.min_buyout_unit) if t.min_buyout_unit is not None else "—"),
                    QTableWidgetItem(_fmt_rub(t.median_unit) if t.median_unit is not None else "—"),
                    QTableWidgetItem(rng),
                    QTableWidgetItem(str(t.sales_24h)),
                    QTableWidgetItem(str(t.sales_7d)),
                    QTableWidgetItem(str(t.sales_total)),
                    QTableWidgetItem(f"{t.volatility_pct:.1f}%" if t.volatility_pct is not None else "—"),
                ]
                for c_idx, cell in enumerate(row_items):
                    if c_idx in (1, 2, 6, 7, 8):
                        cell.setTextAlignment(Qt.AlignCenter)
                    elif c_idx in (3, 4, 5, 9):
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if self._only_tier == t.tier:
                        cell.setBackground(QColor("#2c2218"))
                    self._tiers_table.setItem(r_idx, c_idx, cell)
        finally:
            self._tiers_table.setUpdatesEnabled(True)
