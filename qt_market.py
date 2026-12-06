"""Native PySide6 Market & Item History Explorer page for STALZONE Auction Monitor."""

from __future__ import annotations

from datetime import datetime
import math
import statistics
import threading
from typing import Callable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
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
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from analyzer import (
    ALL_QUALITIES,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    QUALITY_NAMES,
    DiskCache,
    ItemAnalytics,
    OrderBookEntry,
    SaleRecord,
    _clean_anomalies,
    _tier_key,
    analyze_item_market,
    build_order_book,
    format_compact_price,
    format_depth_bar,
    format_tier_label,
)
from api_client import StalzoneApiClient
from catalog import (
    CATEGORY_ORDER,
    CATEGORY_RU,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    resolve_rarity_tier,
)
from icon_loader import ItemIconLoader, make_fallback_pixmap
from market_view import (
    AUTO_INTERVAL_OPTIONS,
    CATALOG_ROW_LIMIT,
    RARITY_FILTER_OPTIONS,
    TIMEFRAME_OPTIONS,
    UPGRADE_LABELS,
    ChartCluster,
    _fmt_rub,
    _parse_interval_sec,
    _parse_upgrade_str,
    cluster_chart_points,
    compute_chart_points,
    compute_pan_window,
    compute_zoom_window,
    filter_and_sort_catalog,
    sort_order_book_entries,
    sort_sales_records,
)
from monitor import AuctionMonitor, MonitorConfig


RARITY_UI_HEX: dict[str, str] = {
    "DEFAULT": "#cbd5e1",
    "RANK_NEWBIE": "#4ade80",
    "RANK_STALKER": "#818cf8",
    "RANK_VETERAN": "#f472b6",
    "RANK_MASTER": "#f87171",
    "RANK_LEGEND": "#fbbf24",
}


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
            return self._sort_val < other._sort_val  # type: ignore[operator]
        return super().__lt__(other)


class _CatalogTableModel(QAbstractTableModel):
    """Virtual table model for the catalog sidebar — renders only visible rows."""

    _HEADERS = ("Предмет", "Мед. ₽", "Прод.")

    def __init__(self, icon_loader: ItemIconLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_loader = icon_loader
        self._rows: list[ItemInfo] = []
        self._row_by_id: dict[str, int] = {}
        self._history_summary: dict[str, tuple[float | None, int, float]] = {}
        self._watchlist_ids: set[str] = set()
        self._rarity_colors: dict[str, QColor] = {}

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else 3

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):  # noqa: N802
        if orientation == Qt.Horizontal and role == Qt.DisplayRole and 0 <= section < 3:
            return self._HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):  # noqa: N802
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if row < 0 or row >= len(self._rows):
            return None
        it = self._rows[row]

        if role == Qt.DisplayRole:
            if col == 0:
                return f"★ {it.name_ru}" if it.item_id in self._watchlist_ids else it.name_ru
            rec = self._history_summary.get(it.item_id)
            if col == 1:
                return format_compact_price(rec[0]) if (rec is not None and rec[0] is not None) else "—"
            if col == 2:
                return str(rec[1]) if (rec is not None and rec[1] > 0) else "—"
        elif role == Qt.ForegroundRole and col == 0:
            hex_col = get_rarity_hex(it.category, it.color) or "#eef2f9"
            qcol = self._rarity_colors.get(hex_col)
            if qcol is None:
                qcol = QColor(hex_col)
                self._rarity_colors[hex_col] = qcol
            return qcol
        elif role == Qt.DecorationRole and col == 0:
            return self._icon_loader.get_icon(it.item_id, 20, fetch_if_missing=False)
        elif role == Qt.TextAlignmentRole:
            if col == 1:
                return int(Qt.AlignRight | Qt.AlignVCenter)
            if col == 2:
                return int(Qt.AlignCenter)
        elif role == Qt.UserRole:
            return it.item_id
        return None

    def set_rows(
        self,
        rows: list[ItemInfo],
        history_summary: dict[str, tuple[float | None, int, float]],
        watchlist_ids: set[str],
    ) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self._row_by_id = {it.item_id: idx for idx, it in enumerate(self._rows)}
        self._history_summary = history_summary
        self._watchlist_ids = watchlist_ids
        self.endResetModel()

    def row_for_item(self, item_id: str | None) -> int:
        if not item_id:
            return -1
        return self._row_by_id.get(item_id, -1)

    def notify_icon_ready(self, item_id: str) -> None:
        row = self._row_by_id.get(item_id)
        if row is not None:
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [Qt.DecorationRole])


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
        title.setStyleSheet("font-weight: 700; font-size: 12px; color: #eef2f9;")
        hdr.addWidget(title)

        for sym, lbl, col in (
            ("●", "Продажа", "#38bdf8"),
            ("━━", "Медиана", "#60a5fa"),
            ("░", "P25–P75", "#3b82f6"),
            ("┅", "Мин. выкуп", "#4ade80"),
        ):
            s_lbl = QLabel(f"<span style='color:{col};font-weight:700'>{sym}</span> <span style='color:#7c879e'>{lbl}</span>")
            s_lbl.setStyleSheet("font-size: 11px;")
            hdr.addWidget(s_lbl)

        self._outlier_lbl = QLabel("")
        self._outlier_lbl.setStyleSheet("color: #7c879e; font-size: 11px;")
        hdr.addWidget(self._outlier_lbl)

        self._hide_outliers_chk = QCheckBox("Скрыть выбросы")
        self._hide_outliers_chk.setChecked(True)
        self._hide_outliers_chk.toggled.connect(self._on_opts_changed)
        hdr.addWidget(self._hide_outliers_chk)

        self._group_chk = QCheckBox("Группировать")
        self._group_chk.setChecked(True)
        self._group_chk.toggled.connect(self._on_opts_changed)
        hdr.addWidget(self._group_chk)

        self._zoom_out_btn = QPushButton("−")
        self._zoom_out_btn.setFixedWidth(26)
        self._zoom_out_btn.clicked.connect(lambda: self._zoom_step(1.35, 0.5))

        self._zoom_in_btn = QPushButton("+")
        self._zoom_in_btn.setFixedWidth(26)
        self._zoom_in_btn.clicked.connect(lambda: self._zoom_step(0.74, 0.5))

        self._zoom_reset_btn = QPushButton("100%")
        self._zoom_reset_btn.setFixedWidth(48)
        self._zoom_reset_btn.setEnabled(False)
        self._zoom_reset_btn.clicked.connect(self.reset_zoom)
        hdr.addWidget(make_inline_group(self._zoom_out_btn, self._zoom_in_btn, self._zoom_reset_btn, spacing=4))

        root.addWidget(hdr_box)

        self._canvas = _ChartCanvas(self)
        self._canvas.setMinimumHeight(195)
        root.addWidget(self._canvas, 1)

    def _on_opts_changed(self) -> None:
        self._hover_item = None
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
        key = (self._pts_cache_key, round(t_min, 3), round(t_max, 3), round(pw, 1), grouped, is_art)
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
        p.setPen(QPen(QColor("#161d2f"), 1))
        p.setBrush(QColor("#090c14"))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 7, 7)

        o._plotted = []
        points, hidden_cnt = o._get_points()
        out_txt = f"скрыто выбросов: {hidden_cnt}" if hidden_cnt > 0 else ""
        if out_txt != o._last_outlier_txt:
            o._last_outlier_txt = out_txt
            o._outlier_lbl.setText(out_txt)

        if not points:
            o._data_t_min = 0.0
            o._data_t_max = 0.0
            if o._last_zoom_state != ("100%", False):
                o._last_zoom_state = ("100%", False)
                o._zoom_reset_btn.setText("100%")
                o._zoom_reset_btn.setEnabled(False)
            p.setPen(QColor("#7c879e"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "Нет данных продаж за выбранный период")
            p.end()
            return

        ts_vals = [pt.dt_utc.timestamp() for pt in points if pt.dt_utc is not None]
        o._data_t_min = min(ts_vals)
        o._data_t_max = max(ts_vals)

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
        if is_zoomed:
            mult = (o._data_t_max - o._data_t_min) / max(1.0, t_max - t_min)
            z_state = (f"{mult:.1f}×", True)
        else:
            z_state = ("100%", False)
        if z_state != o._last_zoom_state:
            o._last_zoom_state = z_state
            o._zoom_reset_btn.setText(z_state[0])
            o._zoom_reset_btn.setEnabled(z_state[1])

        x0, y0 = 58.0, 16.0
        x1, y1 = max(x0 + 20.0, w - 18.0), max(y0 + 20.0, h - 26.0)
        pw = x1 - x0
        ph = y1 - y0
        o._plot_rect = QRectF(x0, y0, pw, ph)

        is_art = o._item is not None and o._item.category == "artefact"
        clusters = o._get_clusters(points, t_min, t_max, pw, is_art)
        if not clusters:
            p.setPen(QColor("#7c879e"))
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

        mono_font = QFont("Consolas", 8)
        p.setFont(mono_font)
        for i in range(5):
            frac = i / 4.0
            yy = y1 - frac * ph
            val = y_min + frac * (y_max - y_min)
            p.setPen(QPen(QColor("#182032"), 1))
            p.drawLine(QPointF(x0, yy), QPointF(x1, yy))
            p.setPen(QColor("#7c879e"))
            p.drawText(QRectF(2, yy - 8, x0 - 8, 16), Qt.AlignRight | Qt.AlignVCenter, format_compact_price(val))

        span_sec = t_max - t_min
        dt_fmt = "%H:%M" if span_sec <= 36 * 3600 else ("%d.%m %H:%M" if span_sec <= 7 * 86400 else "%d.%m")
        for i in range(5):
            frac = i / 4.0
            xx = x0 + frac * pw
            ts = t_min + frac * span_sec
            lbl = datetime.fromtimestamp(ts).astimezone().strftime(dt_fmt)
            p.setPen(QPen(QColor("#141b2b"), 1))
            p.drawLine(QPointF(xx, y0), QPointF(xx, y1))
            p.setPen(QColor("#7c879e"))
            align = Qt.AlignLeft if i == 0 else (Qt.AlignRight if i == 4 else Qt.AlignHCenter)
            p.drawText(QRectF(xx - 36, y1 + 4, 72, 16), align | Qt.AlignVCenter, lbl)

        if o._p25_unit is not None and o._p75_unit is not None and o._p75_unit > o._p25_unit:
            yp25 = max(y0, min(y1, y_for(o._p25_unit)))
            yp75 = max(y0, min(y1, y_for(o._p75_unit)))
            if yp25 > yp75:
                p.fillRect(QRectF(x0, yp75, pw, yp25 - yp75), QColor(59, 130, 246, 36))

        if o._median_unit is not None and y_min <= o._median_unit <= y_max:
            ym = y_for(o._median_unit)
            pen = QPen(QColor("#60a5fa"), 1.5, Qt.DashLine)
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
            dot_col = "#38bdf8"
            if is_art and o._item is not None:
                dot_col = get_rarity_hex("artefact", o._item.color, qlt=c.dominant_qlt) or "#38bdf8"
            elif o._item is not None:
                dot_col = get_rarity_hex(o._item.category, o._item.color) or "#38bdf8"
            o._plotted.append((px, py, c, dot_col))
            col_buckets.setdefault(int((px - x0) // 12.0), []).append((px, c.unit_price))

        trend_path = QPainterPath()
        first_pt = True
        for col_idx in sorted(col_buckets.keys()):
            pts_c = col_buckets[col_idx]
            avg_px = sum(pt[0] for pt in pts_c) / len(pts_c)
            med_py = y_for(float(statistics.median(pt[1] for pt in pts_c)))
            if first_pt:
                trend_path.moveTo(avg_px, med_py)
                first_pt = False
            else:
                trend_path.lineTo(avg_px, med_py)
        if len(col_buckets) >= 2:
            p.setPen(QPen(QColor("#2563eb"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawPath(trend_path)

        for px, py, c, dot_col in o._plotted:
            r = min(10.0, 4.5 + 1.6 * math.log2(c.sales_count)) if c.sales_count > 1 else 3.5
            p.setPen(QPen(QColor("#eef2f9" if c.sales_count > 1 else "#090c14"), 1.2))
            p.setBrush(QColor(dot_col))
            p.drawEllipse(QPointF(px, py), r, r)
            if c.sales_count >= 2:
                p.setPen(QColor("#eef2f9"))
                p.drawText(QRectF(px - 18, max(y0, py - r - 14), 36, 12), Qt.AlignCenter, f"×{c.sales_count}")

        if o._hover_item is not None:
            px, py, c, _col = o._hover_item
            p.setPen(QPen(QColor("#475569"), 1, Qt.DashLine))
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
            p.setPen(QPen(QColor("#334155"), 1))
            p.setBrush(QColor(11, 15, 25, 240))
            p.drawRoundedRect(QRectF(tx, ty, box_w, box_h), 6, 6)
            p.setPen(QColor("#eef2f9"))
            p.setFont(QFont("Segoe UI", 8))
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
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

        self._active = False
        self._loaded_once = False
        self._catalog_dirty = True
        self._last_hist_ver = -1
        self._last_ctx: tuple[str, str] = ("", "")
        self._last_detail_sig: tuple | None = None
        self._last_cat_filter_sig: tuple | None = None
        self._selected_item_id: str | None = None
        self._timeframe = "all"
        self._only_tier: tuple[int, int] | None = None
        self._req_seq = 0
        self._stop_event = threading.Event()
        self._auto_remaining_sec = 0

        self._history_summary: dict[str, tuple[float | None, int, float]] = {}
        self._catalog_rows: list[ItemInfo] = []
        self._cat_sort_col = "name"
        self._cat_sort_desc = False
        self._rarity_label_to_key: dict[str, str] = {lbl: key for key, lbl in RARITY_FILTER_OPTIONS}
        self._current_analytics: ItemAnalytics | None = None
        self._current_ob_entries: list[OrderBookEntry] = []

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._render_catalog_list)

        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(1000)
        self._auto_timer.timeout.connect(self._on_auto_tick)

        self._refresh_stage1.connect(self._on_stage1_done)
        self._refresh_deep_progress.connect(self._on_deep_progress)
        self._refresh_done.connect(self._on_refresh_all_done)
        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter)

        # Left sidebar
        left = QFrame()
        left.setObjectName("panelFrame")
        left.setMinimumWidth(260)
        left.setMaximumWidth(400)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(10, 10, 10, 10)
        l_lay.setSpacing(6)

        head_row = QHBoxLayout()
        t_lbl = QLabel("Каталог предметов")
        t_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        head_row.addWidget(t_lbl)
        head_row.addStretch(1)
        self._cat_count_lbl = QLabel("0")
        self._cat_count_lbl.setStyleSheet("color: #7c879e; font-family: Consolas;")
        head_row.addWidget(self._cat_count_lbl)
        l_lay.addLayout(head_row)

        s_row = QHBoxLayout()
        s_row.setSpacing(4)
        self._cat_search_inp = QLineEdit()
        self._cat_search_inp.setPlaceholderText("Поиск предмета...")
        self._cat_search_inp.textChanged.connect(lambda: self._search_timer.start())
        s_row.addWidget(self._cat_search_inp, 1)
        clr_btn = QPushButton("×")
        clr_btn.setFixedWidth(26)
        clr_btn.clicked.connect(lambda: self._cat_search_inp.setText(""))
        s_row.addWidget(clr_btn)
        l_lay.addLayout(s_row)

        self._cat_filter_cb = QComboBox()
        self._cat_filter_cb.currentIndexChanged.connect(self._render_catalog_list)
        l_lay.addWidget(self._cat_filter_cb)

        self._rarity_filter_cb = QComboBox()
        for _k, lbl in RARITY_FILTER_OPTIONS:
            self._rarity_filter_cb.addItem(lbl)
        self._rarity_filter_cb.currentIndexChanged.connect(self._render_catalog_list)
        l_lay.addWidget(self._rarity_filter_cb)

        chk_row = QHBoxLayout()
        self._only_wl_chk = QCheckBox("★ Избранное")
        self._only_wl_chk.setStyleSheet("color: #f5b82e;")
        self._only_wl_chk.toggled.connect(self._render_catalog_list)
        chk_row.addWidget(self._only_wl_chk)

        self._only_cached_chk = QCheckBox("💾 С кэшем")
        self._only_cached_chk.toggled.connect(self._render_catalog_list)
        chk_row.addWidget(self._only_cached_chk)
        chk_row.addStretch(1)
        l_lay.addLayout(chk_row)

        self._cat_model = _CatalogTableModel(self.icon_loader, self)
        self._cat_table = QTableView()
        self._cat_table.setModel(self._cat_model)
        self._cat_table.verticalHeader().setVisible(False)
        self._cat_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self._cat_table.verticalHeader().setDefaultSectionSize(24)
        self._cat_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._cat_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._cat_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._cat_table.setShowGrid(False)
        self._cat_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._cat_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self._cat_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self._cat_table.setColumnWidth(1, 76)
        self._cat_table.setColumnWidth(2, 48)
        self._cat_table.horizontalHeader().sectionClicked.connect(self._on_catalog_header_click)
        self._cat_table.selectionModel().selectionChanged.connect(self._on_catalog_select)
        l_lay.addWidget(self._cat_table, 1)

        self._cat_trunc_lbl = QLabel("")
        self._cat_trunc_lbl.setStyleSheet("color: #7c879e; font-size: 11px;")
        l_lay.addWidget(self._cat_trunc_lbl)

        splitter.addWidget(left)

        # Right workspace
        self._right_stack = QStackedWidget()
        splitter.addWidget(self._right_stack)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)

        empty_w = QFrame()
        empty_w.setObjectName("panelFrame")
        el = QVBoxLayout(empty_w)
        el.setAlignment(Qt.AlignCenter)
        empty_lbl = QLabel(
            "📈 Рынок и история предметов\n\nВыберите любой предмет в каталоге слева,\n"
            "чтобы увидеть график цен, историю продаж и полный стакан аукциона."
        )
        empty_lbl.setAlignment(Qt.AlignCenter)
        empty_lbl.setStyleSheet("color: #7c879e; font-size: 14px;")
        el.addWidget(empty_lbl)
        self._right_stack.addWidget(empty_w)

        detail_w = QWidget()
        d_lay = QVBoxLayout(detail_w)
        d_lay.setContentsMargins(10, 0, 0, 0)
        d_lay.setSpacing(8)

        # 1. Header bar
        hdr_card = QFrame()
        hdr_card.setObjectName("panelFrame")
        h_lay = QVBoxLayout(hdr_card)
        h_lay.setContentsMargins(12, 8, 12, 8)
        h_lay.setSpacing(6)

        h_top = QHBoxLayout()
        h_top.setSpacing(10)
        self._item_icon_lbl = QLabel()
        self._item_icon_lbl.setFixedSize(40, 40)
        self._item_icon_lbl.setAlignment(Qt.AlignCenter)
        self._item_icon_lbl.setStyleSheet("background: #080a10; border: 1px solid #232c40; border-radius: 8px;")
        h_top.addWidget(self._item_icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._item_title_lbl = QLabel("")
        self._item_title_lbl.setMinimumWidth(80)
        self._item_title_lbl.setWordWrap(True)
        self._item_title_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
        title_col.addWidget(self._item_title_lbl)
        self._item_sub_lbl = QLabel("")
        self._item_sub_lbl.setStyleSheet("font-size: 11px; color: #7c879e;")
        title_col.addWidget(self._item_sub_lbl)
        h_top.addLayout(title_col, 1)
        h_lay.addLayout(h_top)

        hdr_btns = QWidget()
        hdr_btns.setStyleSheet("background: transparent;")
        hb_lay = FlowLayout(hdr_btns, margin=0, h_spacing=6, v_spacing=4)

        self._wl_btn = QPushButton("★ В избранное")
        self._wl_btn.clicked.connect(self._toggle_selected_watchlist)
        hb_lay.addWidget(self._wl_btn)

        self._copy_btn = QPushButton("📋 Копировать")
        self._copy_btn.clicked.connect(self._copy_selected_name)
        hb_lay.addWidget(self._copy_btn)

        self._refresh_btn = QPushButton("↻ Обновить")
        self._refresh_btn.setObjectName("accentBtn")
        self._refresh_btn.clicked.connect(lambda: self.refresh_selected(force_history=True))
        hb_lay.addWidget(self._refresh_btn)

        self._deeper_btn = QPushButton("⏬ Глубже")
        self._deeper_btn.clicked.connect(self._load_deeper_history)
        hb_lay.addWidget(self._deeper_btn)

        self._auto_chk = QCheckBox("Авто:")
        self._auto_chk.toggled.connect(self._on_auto_toggle)

        self._auto_cb = QComboBox()
        self._auto_cb.addItems(AUTO_INTERVAL_OPTIONS)
        self._auto_cb.setCurrentText("30с")
        self._auto_cb.currentIndexChanged.connect(self._on_auto_toggle)

        self._auto_cd_lbl = QLabel("")
        self._auto_cd_lbl.setFixedWidth(36)
        self._auto_cd_lbl.setStyleSheet("color: #7c879e; font-family: Consolas;")
        hb_lay.addWidget(make_inline_group(self._auto_chk, self._auto_cb, self._auto_cd_lbl, spacing=4))

        h_lay.addWidget(hdr_btns)
        d_lay.addWidget(hdr_card)

        # 2. Filter & timeframe bar
        fbar = QFrame()
        fbar.setObjectName("panelFrame")
        fb_lay = FlowLayout(fbar, h_spacing=8, v_spacing=6)
        fb_lay.setContentsMargins(10, 6, 10, 6)

        self._tf_buttons: dict[str, QPushButton] = {}
        tf_widgets: list[QWidget] = [QLabel("Период:")]
        for tf_key, tf_lbl in TIMEFRAME_OPTIONS:
            btn = QPushButton(tf_lbl)
            btn.setCheckable(True)
            btn.setChecked(tf_key == "all")
            btn.clicked.connect(lambda _c=False, k=tf_key: self._set_timeframe(k))
            tf_widgets.append(btn)
            self._tf_buttons[tf_key] = btn
        fb_lay.addWidget(make_inline_group(*tf_widgets, spacing=4))

        self._qlt_cb = QComboBox()
        self._qlt_cb.addItem("Все", "all")
        for q in ALL_QUALITIES:
            self._qlt_cb.addItem(QUALITY_NAMES[q], str(q))
        self._qlt_cb.currentIndexChanged.connect(lambda: self._on_filter_changed())
        fb_lay.addWidget(make_inline_group(QLabel("Качество:"), self._qlt_cb, spacing=6))

        self._min_upg_cb = QComboBox()
        self._min_upg_cb.addItems(UPGRADE_LABELS)
        self._min_upg_cb.currentIndexChanged.connect(lambda: self._on_filter_changed("min"))

        self._max_upg_cb = QComboBox()
        self._max_upg_cb.addItems(UPGRADE_LABELS)
        self._max_upg_cb.setCurrentText("+15")
        self._max_upg_cb.currentIndexChanged.connect(lambda: self._on_filter_changed("max"))
        fb_lay.addWidget(make_inline_group(QLabel("Заточка:"), self._min_upg_cb, QLabel("–"), self._max_upg_cb, spacing=4))

        reset_btn = QPushButton("Сброс")
        reset_btn.clicked.connect(self._reset_item_filters)
        fb_lay.addWidget(reset_btn)

        self._tier_badge_lbl = QLabel("")
        self._tier_badge_lbl.setStyleSheet("color: #f5b82e; font-weight: 700; font-size: 11px;")
        fb_lay.addWidget(self._tier_badge_lbl)
        d_lay.addWidget(fbar)

        # 3. 4 KPI cards
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(8)
        self._kpi_cards: list[tuple[QLabel, QLabel]] = []
        for idx, title in enumerate(("Стакан (Аукцион)", "Медиана рынка", "Диапазон (период)", "Ликвидность")):
            card = QFrame()
            card.setObjectName("panelFrame")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(12, 8, 12, 8)
            c_lay.setSpacing(2)
            t = QLabel(title)
            t.setStyleSheet("color: #7c879e; font-size: 11px;")
            v = QLabel("—")
            v.setStyleSheet("font-size: 15px; font-weight: 700; font-family: Consolas;")
            s = QLabel("—")
            s.setStyleSheet("color: #7c879e; font-size: 11px;")
            c_lay.addWidget(t)
            c_lay.addWidget(v)
            c_lay.addWidget(s)
            kpi_grid.addWidget(card, 0, idx)
            self._kpi_cards.append((v, s))
        d_lay.addLayout(kpi_grid)

        # 4. Chart + Bottom Tabs
        vsplit = QSplitter(Qt.Vertical)
        self._chart = QtPriceHistoryChart()
        self._chart.setObjectName("panelFrame")
        vsplit.addWidget(self._chart)

        self._detail_tabs = QTabWidget()

        # Sales tab
        self._sales_table = QTableWidget(0, 7)
        self._sales_table.setHorizontalHeaderLabels(["Дата и время", "Когда", "Цена/шт", "Сумма", "Шт", "Вариант", "От мед."])
        self._sales_table.verticalHeader().setVisible(False)
        self._sales_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._sales_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._sales_table.setSortingEnabled(True)
        self._sales_table.setShowGrid(False)
        self._sales_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self._detail_tabs.addTab(self._sales_table, "История продаж (0)")

        # Order book tab
        ob_tab = QWidget()
        ob_lay = QVBoxLayout(ob_tab)
        ob_lay.setContentsMargins(6, 6, 6, 6)
        ob_top = QHBoxLayout()
        self._show_bids_chk = QCheckBox("Показывать ставки без выкупа")
        self._show_bids_chk.setChecked(True)
        self._show_bids_chk.toggled.connect(self._render_item_detail)
        ob_top.addWidget(self._show_bids_chk)
        ob_top.addStretch(1)
        self._ob_summary_lbl = QLabel("")
        self._ob_summary_lbl.setStyleSheet("color: #7c879e; font-family: Consolas; font-size: 11px;")
        ob_top.addWidget(self._ob_summary_lbl)
        ob_lay.addLayout(ob_top)

        self._ob_table = QTableWidget(0, 11)
        self._ob_table.setHorizontalHeaderLabels(
            ["#", "Тип", "Цена/шт", "Выкуп", "Ставка", "Шт", "Σ шт", "Глубина", "От мед.", "Вариант", "До конца"]
        )
        self._ob_table.verticalHeader().setVisible(False)
        self._ob_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ob_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ob_table.setShowGrid(False)
        self._ob_table.horizontalHeader().setSectionResizeMode(9, QHeaderView.Stretch)
        ob_lay.addWidget(self._ob_table, 1)
        self._detail_tabs.addTab(ob_tab, "Стакан аукциона (0)")

        # Tiers tab
        tiers_tab = QWidget()
        t_lay = QVBoxLayout(tiers_tab)
        t_lay.setContentsMargins(6, 6, 6, 6)
        hint = QLabel("Нажмите на строку тира, чтобы отфильтровать график, историю и стакан по этому тиру (повторный клик — сброс).")
        hint.setStyleSheet("color: #7c879e; font-size: 11px;")
        t_lay.addWidget(hint)
        self._tiers_table = QTableWidget(0, 10)
        self._tiers_table.setHorizontalHeaderLabels(
            ["Тир", "Лотов", "Шт", "Мин. выкуп", "Медиана", "Мин–Макс", "24ч", "7д", "Всего", "Волат. %"]
        )
        self._tiers_table.verticalHeader().setVisible(False)
        self._tiers_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._tiers_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._tiers_table.setShowGrid(False)
        self._tiers_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._tiers_table.cellClicked.connect(self._on_tier_row_click)
        t_lay.addWidget(self._tiers_table, 1)
        self._detail_tabs.addTab(tiers_tab, "Сводка по тирам (0)")

        vsplit.addWidget(self._detail_tabs)
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 3)
        d_lay.addWidget(vsplit, 1)

        self._right_stack.addWidget(detail_w)
        self._right_stack.setCurrentIndex(0)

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
            self._only_tier,
            self._qlt_cb.currentData(),
            self._min_upg_cb.currentText(),
            self._max_upg_cb.currentText(),
            self._show_bids_chk.isChecked(),
            item_id in self.config.watchlist,
            lots_ts,
            hist_ts,
        )

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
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
            if self._auto_chk.isChecked():
                self._start_auto_timer()
        else:
            self._auto_timer.stop()

    def open_item(self, item_id: str, tier: tuple[int, int] | None = None, force_fetch: bool = False) -> None:
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return
        self._last_detail_sig = self._detail_signature()
        self._selected_item_id = item_id
        self._only_tier = tier
        self._qlt_cb.blockSignals(True)
        self._min_upg_cb.blockSignals(True)
        self._max_upg_cb.blockSignals(True)
        try:
            if tier is not None:
                if item.category == "artefact":
                    idx = self._qlt_cb.findData(str(tier[0]))
                    self._qlt_cb.setCurrentIndex(max(0, idx))
                else:
                    self._qlt_cb.setCurrentIndex(0)
                self._min_upg_cb.setCurrentText(f"+{tier[1]}")
                self._max_upg_cb.setCurrentText(f"+{tier[1]}")
            else:
                self._qlt_cb.setCurrentIndex(0)
                self._min_upg_cb.setCurrentText("+0")
                self._max_upg_cb.setCurrentText("+15")
        finally:
            self._qlt_cb.blockSignals(False)
            self._min_upg_cb.blockSignals(False)
            self._max_upg_cb.blockSignals(False)

        self._right_stack.setCurrentIndex(1)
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
        self._item_sub_lbl.setText("Загрузка актуального стакана и истории продаж...")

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
                self._refresh_done.emit(req_seq, item_id, err_msg)
                return

            self._refresh_stage1.emit(req_seq, item_id)

            if ensure_deep_days is not None and not self._stop_event.is_set():
                meta = self.cache.get_history_meta(item_id, mode=cfg_snap.mode, region=cfg_snap.region)
                has_more = meta["total"] is None or meta["total"] > meta["count"]
                if meta["covered_days"] < (ensure_deep_days - 2) and has_more:
                    try:
                        self.monitor.fetch_deep_history(
                            item_id,
                            cfg_snap,
                            target_days=ensure_deep_days,
                            max_requests=16,
                            stop_event=self._stop_event,
                            on_progress=lambda d, t, m: self._refresh_deep_progress.emit(
                                req_seq, d, t, m, ensure_deep_days
                            ),
                            save_cache=True,
                        )
                    except Exception as exc:
                        err_msg = str(exc)

            self._refresh_done.emit(req_seq, item_id, err_msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_stage1_done(self, req_seq: int, item_id: str) -> None:
        if req_seq != self._req_seq:
            return
        self._history_summary = self.cache.get_history_summary_map(mode=self.config.mode, region=self.config.region)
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
            self._item_sub_lbl.setText(f"Ошибка обновления: {err_msg}")
            self._on_status(f"Ошибка обновления: {err_msg}")
        else:
            self._history_summary = self.cache.get_history_summary_map(mode=self.config.mode, region=self.config.region)
            self._last_hist_ver = self.cache.history_version
            self._render_catalog_list()
            if self._selected_item_id == item_id:
                self._last_detail_sig = None
                self._render_item_detail()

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
        if self._selected_item_id:
            in_wl = self._selected_item_id in self.config.watchlist
            self._wl_btn.setText("★ В избранном ✓" if in_wl else "★ В избранное")
        if self._only_wl_chk.isChecked():
            self._render_catalog_list()

    def refresh_catalog(self, force: bool = False) -> None:
        if not force and not self._active:
            self._catalog_dirty = True
            return
        self._catalog_dirty = False
        self._loaded_once = True
        self._last_hist_ver = self.cache.history_version
        self._last_ctx = (self.config.mode, self.config.region)
        self._history_summary = self.cache.get_history_summary_map(mode=self.config.mode, region=self.config.region)
        counts = {k: c for k, _, c in self.catalog.category_counts()}
        total_cnt = len(self.catalog.items)
        filter_sig = (total_cnt, tuple(counts.get(k, 0) for k in CATEGORY_ORDER))
        if filter_sig != self._last_cat_filter_sig:
            self._last_cat_filter_sig = filter_sig
            cur_key = self._cat_filter_cb.currentData() or "all"
            self._cat_filter_cb.blockSignals(True)
            self._cat_filter_cb.clear()
            self._cat_filter_cb.addItem(f"Все категории ({total_cnt})", "all")
            for cat_key in CATEGORY_ORDER:
                self._cat_filter_cb.addItem(f"{CATEGORY_RU[cat_key]} ({counts.get(cat_key, 0)})", cat_key)
            idx = self._cat_filter_cb.findData(cur_key)
            self._cat_filter_cb.setCurrentIndex(max(0, idx))
            self._cat_filter_cb.blockSignals(False)
        self._render_catalog_list()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._auto_timer.stop()
        self._search_timer.stop()

    # --- Internal Helpers ---

    def _on_catalog_header_click(self, col_idx: int) -> None:
        col_map = {0: "name", 1: "price", 2: "sales"}
        col = col_map.get(col_idx, "name")
        if self._cat_sort_col == col:
            self._cat_sort_desc = not self._cat_sort_desc
        else:
            self._cat_sort_col = col
            self._cat_sort_desc = col != "name"
        self._render_catalog_list()

    def _render_catalog_list(self) -> None:
        cat_key = self._cat_filter_cb.currentData() or "all"
        rarity_key = self._rarity_label_to_key.get(self._rarity_filter_cb.currentText(), "all")
        wl_ids = set(self.config.watchlist.keys())

        matched = filter_and_sort_catalog(
            self.catalog.items,
            query=self._cat_search_inp.text(),
            category=cat_key,
            rarity=rarity_key,
            watchlist_ids=wl_ids,
            only_watchlist=self._only_wl_chk.isChecked(),
            history_summary=self._history_summary,
            only_cached=self._only_cached_chk.isChecked(),
            sort_col=self._cat_sort_col,
            sort_desc=self._cat_sort_desc,
        )
        self._catalog_rows = matched[:CATALOG_ROW_LIMIT]
        self._cat_count_lbl.setText(str(len(matched)))
        self._cat_trunc_lbl.setText(
            f"Показано первых {CATALOG_ROW_LIMIT} из {len(matched)} (уточните поиск)"
            if len(matched) > CATALOG_ROW_LIMIT
            else ""
        )

        sel_model = self._cat_table.selectionModel()
        sel_model.blockSignals(True)
        try:
            self._cat_model.set_rows(self._catalog_rows, self._history_summary, wl_ids)
            sel_row = self._cat_model.row_for_item(self._selected_item_id)
            if sel_row >= 0:
                self._cat_table.selectRow(sel_row)
        finally:
            sel_model.blockSignals(False)

    def _on_catalog_select(self) -> None:
        row = self._cat_table.currentIndex().row()
        if row < 0 or row >= len(self._catalog_rows):
            return
        self.open_item(self._catalog_rows[row].item_id, tier=None, force_fetch=False)

    def _on_icon_ready(self, item_id: str) -> None:
        if item_id == self._selected_item_id:
            pix = self.icon_loader.get_pixmap(item_id, 34)
            if pix is not None:
                self._item_icon_lbl.setPixmap(pix)
        self._cat_model.notify_icon_ready(item_id)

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
                self._max_upg_cb.setCurrentText(f"+{lo}")
            else:
                self._min_upg_cb.setCurrentText(f"+{hi}")
        self._only_tier = None
        self._render_item_detail()

    def _reset_item_filters(self) -> None:
        self._timeframe = "all"
        for k, btn in self._tf_buttons.items():
            btn.setChecked(k == "all")
        self._qlt_cb.blockSignals(True)
        self._min_upg_cb.blockSignals(True)
        self._max_upg_cb.blockSignals(True)
        try:
            self._qlt_cb.setCurrentIndex(0)
            self._min_upg_cb.setCurrentText("+0")
            self._max_upg_cb.setCurrentText("+15")
        finally:
            self._qlt_cb.blockSignals(False)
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

    def _toggle_selected_watchlist(self) -> None:
        if not self._selected_item_id:
            return
        self._on_toggle_watchlist(self._selected_item_id)
        self.on_watchlist_changed()

    def _copy_selected_name(self) -> None:
        if not self._selected_item_id:
            return
        it = self.catalog.by_id.get(self._selected_item_id)
        if it is not None:
            QApplication.clipboard().setText(it.name_ru)
            self._on_status(f"Скопировано в буфер обмена: {it.name_ru}")

    def _on_auto_toggle(self) -> None:
        if self._auto_chk.isChecked():
            self._start_auto_timer()
        else:
            self._auto_timer.stop()
            self._auto_cd_lbl.setText("")

    def _start_auto_timer(self) -> None:
        self._auto_remaining_sec = _parse_interval_sec(self._auto_cb.currentText())
        self._auto_cd_lbl.setText(f"{self._auto_remaining_sec}с")
        self._auto_timer.start()

    def _on_auto_tick(self) -> None:
        if not self._active or not self._selected_item_id:
            return
        self._auto_remaining_sec -= 1
        if self._auto_remaining_sec <= 0:
            self._auto_remaining_sec = _parse_interval_sec(self._auto_cb.currentText())
            self.refresh_selected(force_history=True, prompt_credentials=False)
        self._auto_cd_lbl.setText(f"{self._auto_remaining_sec}с")

    def _on_tier_row_click(self, row: int, _col: int) -> None:
        if self._current_analytics is None or row < 0 or row >= len(self._current_analytics.tier_rows):
            return
        tk = self._current_analytics.tier_rows[row].tier
        self._only_tier = None if self._only_tier == tk else tk
        self._render_item_detail()

    def _render_item_detail(self) -> None:
        item_id = self._selected_item_id
        if not item_id:
            return
        item = self.catalog.by_id.get(item_id)
        if item is None:
            return
        self._last_detail_sig = self._detail_signature()

        r_hex = get_rarity_hex(item.category, item.color) or "#eef2f9"
        self._item_title_lbl.setText(item.name_ru)
        self._item_title_lbl.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {r_hex};")

        pix = self.icon_loader.get_pixmap(item_id, 34)
        self._item_icon_lbl.setPixmap(pix if pix is not None else make_fallback_pixmap(30, r_hex))
        self._wl_btn.setText("★ В избранном ✓" if item_id in self.config.watchlist else "★ В избранное")

        cached_lots = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        lots = cached_lots[2] if cached_lots is not None else []
        total_lots = cached_lots[1] if cached_lots is not None else 0
        prices = self.cache.get_history_any_age(item_id, mode=self.config.mode, region=self.config.region)
        meta = self.cache.get_history_meta(item_id, mode=self.config.mode, region=self.config.region)
        self._item_sub_lbl.setText(
            f"{item.category_ru} · ID: {item.item_id} · История: {meta['count']} зап. ({meta['covered_days']:.0f}д)"
        )

        qlt_data = self._qlt_cb.currentData()
        allowed_q = {int(qlt_data)} if (qlt_data and qlt_data != "all") else None
        min_upg = _parse_upgrade_str(self._min_upg_cb.currentText(), MIN_UPGRADE_LEVEL)
        max_upg = _parse_upgrade_str(self._max_upg_cb.currentText(), MAX_UPGRADE_LEVEL)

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

        self._tier_badge_lbl.setText(
            f"Тир: {format_tier_label(self._only_tier, is_artefact=analytics.has_artefact_qualities)} (клик — сброс)"
            if self._only_tier
            else ""
        )

        eff_lots = lots
        if self._only_tier is not None:
            eff_lots = [lt for lt in lots if _tier_key(lt.get("additional")) == self._only_tier]
        else:
            eff_lots = [
                lt
                for lt in lots
                if (
                    (allowed_q is None or not (item.category == "artefact" or analytics.has_artefact_qualities) or _tier_key(lt.get("additional"))[0] in allowed_q)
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
            include_bid_only=self._show_bids_chk.isChecked(),
        )
        self._current_ob_entries = ob_entries

        # KPI cards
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

        # Sales table
        shown_sales = analytics.filtered_sales[:500]
        self._detail_tabs.setTabText(0, f"История продаж ({len(shown_sales)})")
        self._sales_table.setUpdatesEnabled(False)
        self._sales_table.setSortingEnabled(False)
        try:
            self._sales_table.setRowCount(len(shown_sales))
            for r_idx, s in enumerate(shown_sales):
                ts_v = s.dt_utc.timestamp() if s.dt_utc is not None else 0.0
                diff_txt = f"{s.diff_median_pct:+.1f}%" if s.diff_median_pct is not None else "—"
                vals = [
                    _NumericTableItem(s.local_time_str, ts_v),
                    _NumericTableItem(s.time_ago, ts_v),
                    _NumericTableItem(_fmt_rub(s.unit_price), s.unit_price),
                    _NumericTableItem(f"{_fmt_rub(s.price)} ₽", s.price),
                    _NumericTableItem(str(s.amount), s.amount),
                    QTableWidgetItem(s.variant_str or "—"),
                    _NumericTableItem(diff_txt, s.diff_median_pct or 0.0),
                ]
                vals[1].setTextAlignment(Qt.AlignCenter)
                vals[2].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                vals[3].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                vals[4].setTextAlignment(Qt.AlignCenter)
                vals[6].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                for c_idx, cell in enumerate(vals):
                    self._sales_table.setItem(r_idx, c_idx, cell)
        finally:
            self._sales_table.setSortingEnabled(True)
            self._sales_table.setUpdatesEnabled(True)

        # Order book table
        self._detail_tabs.setTabText(1, f"Стакан аукциона ({len(ob_entries)})")
        self._ob_summary_lbl.setText(f"Лотов: {ob_summary.shown_lots} ({ob_summary.shown_units} шт)")
        self._ob_table.setUpdatesEnabled(False)
        try:
            self._ob_table.setRowCount(len(ob_entries))
            for r_idx, e in enumerate(ob_entries):
                bid_val = max(e.current_price, e.start_price)
                diff_txt = f"{e.diff_market_pct:+.1f}%" if e.diff_market_pct is not None else "—"
                row_items = [
                    QTableWidgetItem(str(e.rank)),
                    QTableWidgetItem("Ставка" if e.is_bid_only else "Выкуп"),
                    QTableWidgetItem("—" if e.is_bid_only else _fmt_rub(e.unit_buyout)),
                    QTableWidgetItem("—" if e.is_bid_only else f"{_fmt_rub(e.buyout_price)} ₽"),
                    QTableWidgetItem(f"{_fmt_rub(bid_val)} ₽" if bid_val > 0 else "—"),
                    QTableWidgetItem(str(e.amount)),
                    QTableWidgetItem(str(e.cum_amount)),
                    QTableWidgetItem(format_depth_bar(e.depth_ratio)),
                    QTableWidgetItem(diff_txt),
                    QTableWidgetItem(e.variant_str or "—"),
                    QTableWidgetItem(e.end_time_str),
                ]
                for c_idx, cell in enumerate(row_items):
                    if c_idx in (0, 1, 5, 6, 7, 10):
                        cell.setTextAlignment(Qt.AlignCenter)
                    elif c_idx in (2, 3, 4, 8):
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self._ob_table.setItem(r_idx, c_idx, cell)
        finally:
            self._ob_table.setUpdatesEnabled(True)

        # Tiers table
        self._detail_tabs.setTabText(2, f"Сводка по тирам ({len(analytics.tier_rows)})")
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
                        cell.setBackground(QColor("#1e3a5f"))
                    self._tiers_table.setItem(r_idx, c_idx, cell)
        finally:
            self._tiers_table.setUpdatesEnabled(True)
