"""Native PySide6 desktop GUI for STALZONE Auction Monitor matching the reference design."""

from __future__ import annotations

import ctypes
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import random
import re
import sys
import threading
import time
import webbrowser

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None  # type: ignore[assignment]

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from analyzer import (
    ALL_QUALITIES,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    QUALITY_NAMES,
    UPGRADE_PRESET_LEVELS,
    DealResult,
    DiskCache,
    _parse_iso_dt,
    _tier_key,
    build_order_book,
    compute_sales_24h,
    format_compact_price,
    format_depth_bar,
    format_item_variant,
    format_remaining_time,
    format_sales_24h,
    format_tier_label,
    format_time_ago,
)
from api_client import SPEED_PRESETS, StalzoneApiClient
from catalog import (
    CATEGORY_ORDER,
    CATEGORY_RU,
    RARITY_FULL_RU,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    item_matches_query,
    resolve_rarity_tier,
)
from ui_helpers import (
    CATEGORY_RU_TO_KEY,
    filter_deals,
    fmt_rub,
    parse_target_price,
    resolve_app_icon_path,
    sort_deals,
)
from icon_loader import ItemIconLoader, make_fallback_pixmap
from build_catalog import BuildCatalog
from loot_catalog import LootCatalog
from monitor import AuctionMonitor, MonitorConfig
from qt_builds import QtBuildCalculatorPage
from qt_buyout import QtBuyoutCalculatorPage
from qt_loot import QtLootCalculatorPage
from qt_market import FlowLayout, QtMarketExplorerPage, make_inline_group
from qt_player import QtPlayerViewerPage
from updater import (
    APP_VERSION,
    GITHUB_RELEASES_PAGE,
    UpdateCheckResult,
    apply_windows_exe_update,
    check_for_updates,
    download_release_asset,
    format_releases_changelog,
    get_update_staging_path,
    is_frozen_exe,
    load_local_changelog,
)


CAT_SHORT_MAP: dict[str, str] = {
    "artefact": "АРТ",
    "armor": "БРОНЯ",
    "weapon": "ОРУЖ",
    "attachment": "МОДУЛЬ",
    "containers": "КОНТ",
    "backpacks": "РЮКЗ",
    "device": "УСТР",
    "bullet": "ПАТР",
    "grenade": "ГРАН",
    "supply": "МЕД",
    "misc": "РЕС",
    "other": "ПРОЧ",
}

RARITY_PALETTE: dict[str, dict[str, str]] = {
    "DEFAULT": {"border": "#64748b", "glow": "#1e293b", "text": "#cbd5e1"},
    "RANK_NEWBIE": {"border": "#22c55e", "glow": "#0f3822", "text": "#4ade80"},
    "RANK_STALKER": {"border": "#6366f1", "glow": "#1b204d", "text": "#818cf8"},
    "RANK_VETERAN": {"border": "#ec4899", "glow": "#441535", "text": "#f472b6"},
    "RANK_MASTER": {"border": "#ef4444", "glow": "#451319", "text": "#f87171"},
    "RANK_LEGEND": {"border": "#f59e0b", "glow": "#422b0b", "text": "#fbbf24"},
}

_ROLL_RE = re.compile(r"ролл\s+(\d+)%")
_FONT_CACHE: dict[tuple[str, int, int], QFont] = {}


def _get_font(family: str, size: int, weight: int = QFont.Normal) -> QFont:
    key = (family, size, int(weight))
    f = _FONT_CACHE.get(key)
    if f is None:
        f = QFont(family, size, weight)
        _FONT_CACHE[key] = f
    return f


APP_QSS = """
QMainWindow, QDialog {
    background-color: #080a10;
    color: #eef2f9;
    font-family: 'Segoe UI', system-ui, sans-serif;
    font-size: 12px;
}
QWidget {
    color: #eef2f9;
    font-family: 'Segoe UI', system-ui, sans-serif;
}
QFrame#navbar {
    background-color: #0b0e17;
    border-bottom: 1px solid #181f30;
}
QFrame#filterBar {
    background-color: #090c14;
    border-bottom: 1px solid #141a29;
}
QFrame#panelFrame {
    background-color: #0c101a;
    border: 1px solid #181f30;
    border-radius: 9px;
}
QFrame#segWrap {
    background-color: #0d111b;
    border: 1px solid #232c40;
    border-radius: 8px;
}
QFrame#statusFooter {
    background-color: #090c14;
    border-top: 1px solid #181f30;
}
QPushButton {
    background-color: #101522;
    border: 1px solid #232c40;
    border-radius: 7px;
    color: #eef2f9;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #182034;
    border-color: #364566;
}
QPushButton:disabled {
    color: #545f76;
    border-color: #181f30;
}
QPushButton:checked {
    background-color: #1d4ed8;
    border-color: #3b82f6;
    color: #ffffff;
}
QPushButton#navTab {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: #7c879e;
    padding: 5px 12px;
}
QPushButton#navTab:hover {
    color: #eef2f9;
    background-color: #121826;
}
QPushButton#navTab:checked {
    background-color: #151b2b;
    border-color: #26314a;
    color: #eef2f9;
}
QPushButton#scanBtn {
    border-radius: 14px;
    padding: 4px 14px;
    background-color: rgba(22, 101, 52, 0.45);
    border: 1px solid rgba(34, 197, 94, 0.55);
    color: #bbf7d0;
    font-weight: 700;
}
QPushButton#scanBtn[running="true"] {
    background-color: rgba(127, 29, 29, 0.55);
    border: 1px solid rgba(239, 68, 68, 0.65);
    color: #fecaca;
}
QPushButton#segBtn {
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: #7c879e;
    padding: 4px 10px;
    font-weight: 700;
    font-size: 11px;
}
QPushButton#segBtn:hover {
    color: #eef2f9;
}
QPushButton#segBtn:checked {
    background-color: #f5b82e;
    color: #090b10;
}
QPushButton#accentBtn {
    background-color: rgba(22, 101, 52, 0.48);
    border: 1px solid rgba(34, 197, 94, 0.60);
    color: #bbf7d0;
}
QPushButton#accentBtn:hover {
    background-color: rgba(22, 101, 52, 0.72);
}
QLineEdit, QComboBox {
    background-color: #0a0d15;
    border: 1px solid #232c40;
    border-radius: 7px;
    color: #eef2f9;
    padding: 4px 8px;
    min-height: 20px;
}
QLineEdit:focus, QComboBox:focus {
    border-color: #4b5d86;
}
QComboBox::drop-down {
    border: none;
    width: 18px;
}
QComboBox QAbstractItemView {
    background-color: #0e1320;
    border: 1px solid #26314a;
    color: #eef2f9;
    selection-background-color: #1e3a5f;
}
QScrollArea {
    background-color: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background-color: transparent;
}
QScrollArea#catScroll {
    background-color: #0a0d15;
    border: 1px solid #181f30;
    border-radius: 7px;
}
QTreeWidget#catTree {
    background-color: #0a0d15;
    border: 1px solid #181f30;
    border-radius: 7px;
    color: #eef2f9;
    outline: none;
    padding: 4px;
}
QTreeWidget#catTree::item {
    padding: 3px 4px;
    border-radius: 5px;
}
QTreeWidget#catTree::item:hover {
    background-color: #121826;
}
QTreeWidget#catTree::item:selected {
    background-color: #162338;
    color: #eef2f9;
}
QCheckBox {
    color: #eef2f9;
    spacing: 8px;
    padding: 4px 6px;
    border-radius: 6px;
    background-color: transparent;
}
QCheckBox:hover {
    background-color: #121826;
}
QCheckBox:disabled {
    color: #545f76;
}
QSplitter::handle {
    background-color: #181f30;
}
QSplitter::handle:horizontal {
    width: 3px;
}
QSplitter::handle:vertical {
    height: 3px;
}
QSplitter::handle:hover {
    background-color: #2c3852;
}
QToolTip {
    background-color: #0e1320;
    color: #eef2f9;
    border: 1px solid #26314a;
    padding: 4px 6px;
}
QMessageBox {
    background-color: #080a10;
    color: #eef2f9;
}
QScrollBar:vertical {
    background: #080a10;
    width: 8px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #1e2638;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #2c3852;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QTableView, QTableWidget, QListWidget {
    background-color: #0a0d15;
    border: 1px solid #181f30;
    border-radius: 7px;
    color: #eef2f9;
    gridline-color: #141a29;
    selection-background-color: #143627;
}
QHeaderView::section {
    background-color: #0e1320;
    color: #f5b82e;
    border: none;
    border-bottom: 1px solid #181f30;
    padding: 5px 8px;
    font-weight: 700;
    font-size: 11px;
}
QTabWidget::pane {
    border: 1px solid #181f30;
    background-color: #0c101a;
    border-radius: 7px;
}
QTabBar::tab {
    background-color: #0b0e17;
    color: #7c879e;
    padding: 6px 14px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #0c101a;
    color: #eef2f9;
    border-bottom: 2px solid #22c55e;
}
QProgressBar {
    background-color: #141a29;
    border: none;
    border-radius: 2px;
    height: 4px;
}
QProgressBar::chunk {
    background-color: #22c55e;
    border-radius: 2px;
}
QMenu {
    background-color: #0e1320;
    border: 1px solid #26314a;
    color: #eef2f9;
    padding: 4px;
}
QMenu::item:selected {
    background-color: #171f33;
}
"""


def _parse_shorthand_profit(raw: str) -> float:
    s = raw.strip().lower().replace(" ", "").replace(",", ".")
    if not s:
        return 0.0
    mult = 1.0
    if s.endswith(("k", "к")):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith(("m", "м")):
        mult = 1_000_000.0
        s = s[:-1]
    try:
        val = float(s) * mult
        return max(0.0, val) if math.isfinite(val) else 0.0
    except ValueError:
        return 0.0


def _fmt_shorthand_profit(val: float) -> str:
    n = round(val)
    if n <= 0:
        return "0"
    if n >= 1_000_000 and n % 100_000 == 0:
        s = f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{s}m"
    if n >= 1_000 and n % 1_000 == 0:
        return f"{n // 1_000}k"
    return str(n)


def _apply_dark_palette(app: QApplication) -> None:
    """Ensure Fusion style + dark QPalette so Windows light theme never bleeds into viewports/checkmarks."""
    if app.property("_sz_dark_applied"):
        return
    app.setProperty("_sz_dark_applied", True)
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#080a10"))
    pal.setColor(QPalette.WindowText, QColor("#eef2f9"))
    pal.setColor(QPalette.Base, QColor("#0a0d15"))
    pal.setColor(QPalette.AlternateBase, QColor("#0e1320"))
    pal.setColor(QPalette.ToolTipBase, QColor("#0e1320"))
    pal.setColor(QPalette.ToolTipText, QColor("#eef2f9"))
    pal.setColor(QPalette.Text, QColor("#eef2f9"))
    pal.setColor(QPalette.Button, QColor("#101522"))
    pal.setColor(QPalette.ButtonText, QColor("#eef2f9"))
    pal.setColor(QPalette.BrightText, QColor("#ffffff"))
    pal.setColor(QPalette.Link, QColor("#60a5fa"))
    pal.setColor(QPalette.Highlight, QColor("#22c55e"))
    pal.setColor(QPalette.HighlightedText, QColor("#080a10"))
    pal.setColor(QPalette.PlaceholderText, QColor("#7c879e"))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#545f76"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#545f76"))
    app.setPalette(pal)


def _apply_dark_titlebar(win: QWidget) -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        hwnd = int(win.winId())
        val = ctypes.c_int(1)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class SnowOverlayWidget(QWidget):
    """Subtle mouse-transparent snowfall overlay for the dark night background."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._enabled = True
        self._paused = False
        self._flakes = [
            [
                random.uniform(0, 1440),
                random.uniform(0, 900),
                random.uniform(1.0, 2.5),
                random.uniform(0.45, 1.15),
                random.uniform(-0.3, 0.3),
                QColor(226, 232, 240, int(random.uniform(45, 135))),
            ]
            for _ in range(40)
        ]
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.CoarseTimer)
        self._timer.setInterval(66)
        self._timer.timeout.connect(self._step)
        self._timer.start()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.setVisible(self._enabled)
        if self._enabled and not self._paused and not self._timer.isActive():
            self._timer.start()
        elif not self._enabled:
            self._timer.stop()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if self._paused:
            self._timer.stop()
        elif self._enabled and not self._timer.isActive():
            self._timer.start()

    def _step(self) -> None:
        if not self._enabled or self._paused or not self.isVisible():
            return
        w = max(400, self.width())
        h = max(300, self.height())
        for f in self._flakes:
            f[1] += f[3]
            f[0] += f[4]
            if f[1] > h + 6:
                f[1] = -6
                f[0] = random.uniform(0, w)
            if f[0] < -6:
                f[0] = w + 6
            elif f[0] > w + 6:
                f[0] = -6
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._enabled:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for f in self._flakes:
            p.setBrush(f[5])
            p.drawEllipse(QPointF(f[0], f[1]), f[2], f[2])
        p.end()


class _BaseDealItemWidget(QWidget):
    """Shared base for featured DealCardWidget and compact EarlierDealRowWidget."""

    clicked = Signal(object)
    double_clicked = Signal(object)

    def __init__(
        self,
        deal: DealResult,
        item: ItemInfo | None,
        icon_loader: ItemIconLoader,
        *,
        commission_pct: float,
        first_seen_ts: float,
        snow_enabled: bool,
        selected: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.deal = deal
        self.item = item
        self.icon_loader = icon_loader
        self.commission_pct = commission_pct
        self.first_seen_ts = first_seen_ts
        self.snow_enabled = snow_enabled
        self.selected = selected
        self._hovered = False

        cat = deal.category or (item.category if item is not None else "")
        col = deal.item_color if deal.category else (item.color if item is not None else deal.item_color)
        qlt = deal.tier[0] if cat == "artefact" else None
        self.rarity_key = resolve_rarity_tier(cat, col, qlt=qlt) or "DEFAULT"
        self.palette_cfg = RARITY_PALETTE.get(self.rarity_key, RARITY_PALETTE["DEFAULT"])
        self.cat_short = CAT_SHORT_MAP.get(cat, "ПРОЧ")
        self.rarity_name = RARITY_FULL_RU.get(self.rarity_key, "Обычный")
        m_roll = _ROLL_RE.search(deal.display_name)
        self._roll_txt = f"ролл {m_roll.group(1)}%" if m_roll else ""
        dt_start = _parse_iso_dt(deal.start_time_iso) if deal.start_time_iso else None
        self._recency_ts = dt_start.timestamp() if dt_start is not None else first_seen_ts
        self.setCursor(Qt.PointingHandCursor)

    def _pixmap(self, size: int) -> QPixmap:
        pix = self.icon_loader.get_pixmap(self.deal.item_id, size)
        if pix is not None:
            return pix
        return make_fallback_pixmap(size, self.palette_cfg["text"])

    def on_icon_ready(self, item_id: str) -> None:
        if item_id == self.deal.item_id:
            self.update()

    def enterEvent(self, _event) -> None:  # noqa: N802
        self._hovered = True
        self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.deal)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.deal)


class DealCardWidget(_BaseDealItemWidget):
    """Featured 'НОВОЕ' deal card painted with QPainter, switching to 2-row stacked layout when narrow."""

    WIDE_MIN_W = 880
    WIDE_HEIGHT = 86
    STACKED_HEIGHT = 132

    def __init__(self, *args, initial_width: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._stacked = False
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(self.WIDE_HEIGHT)

        if initial_width is not None and initial_width > 0:
            self._update_responsive_mode(initial_width)

    def _update_responsive_mode(self, width: int) -> None:
        want_stacked = width < self.WIDE_MIN_W
        if want_stacked == self._stacked:
            return
        self._stacked = want_stacked
        self.setFixedHeight(self.STACKED_HEIGHT if want_stacked else self.WIDE_HEIGHT)
        self.updateGeometry()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_responsive_mode(self.width())

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

        w = float(self.width())
        h = float(self.height())
        rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

        border_col = QColor(self.palette_cfg["border"])
        border_col.setAlpha(215 if (self._hovered or self.selected) else 170)

        grad = QLinearGradient(0, 0, w, 0)
        glow_col = QColor(self.palette_cfg["glow"])
        glow_col.setAlpha(210 if self._hovered else 175)
        grad.setColorAt(0.0, glow_col)
        grad.setColorAt(0.28, QColor("#0d111b"))
        grad.setColorAt(1.0, QColor("#0b0e17"))

        p.setPen(QPen(border_col, 1.6 if self.selected else 1.15))
        p.setBrush(grad)
        p.drawRoundedRect(rect, 12.0, 12.0)

        # Wavy snow cap along top edge
        if self.snow_enabled:
            clip = QPainterPath()
            clip.addRoundedRect(rect, 12.0, 12.0)
            p.save()
            p.setClipPath(clip)
            snow = QPainterPath()
            snow.moveTo(0, 0)
            snow.lineTo(w, 0)
            snow.lineTo(w, 4.5)
            step = 55.0
            x = w
            toggle = True
            while x > 0:
                nx = max(0.0, x - step)
                mid = (x + nx) * 0.5
                cy = 8.0 if toggle else 3.2
                snow.quadTo(mid, cy, nx, 5.2)
                toggle = not toggle
                x = nx
            snow.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(241, 245, 249, 225))
            p.drawPath(snow)
            p.restore()

        stacked = self._stacked or (w < self.WIDE_MIN_W)

        if not stacked:
            icon_box = QRectF(16.0, (h - 48.0) / 2.0, 48.0, 48.0)
            right_end = w - 16.0
            col_profit = QRectF(right_end - 116.0, 14.0, 112.0, h - 28.0)
            col_disc = QRectF(col_profit.left() - 94.0, 14.0, 86.0, h - 28.0)
            col_sell = QRectF(col_disc.left() - 130.0, 14.0, 122.0, h - 28.0)
            col_price = QRectF(col_sell.left() - 112.0, 14.0, 104.0, h - 28.0)
            id_left = 78.0
            id_right = max(id_left, col_price.left() - 12.0)
            y_top = 18.0
            y_bot = 48.0
            metric_cols = (
                (col_price, Qt.AlignRight),
                (col_sell, Qt.AlignRight),
                (col_disc, Qt.AlignRight),
                (col_profit, Qt.AlignRight),
            )
        else:
            icon_box = QRectF(14.0, 13.0, 48.0, 48.0)
            id_left = 74.0
            id_right = max(id_left, w - 14.0)
            y_top = 14.0
            y_bot = 44.0

            p.setPen(QPen(QColor(255, 255, 255, 16), 1.0))
            p.drawLine(QPointF(14.0, 73.0), QPointF(w - 14.0, 73.0))

            avail_w = max(200.0, w - 28.0)
            gap = 10.0
            u_w = avail_w - 3.0 * gap
            w_price = 0.23 * u_w
            w_sell = 0.29 * u_w
            w_disc = 0.21 * u_w
            w_profit = 0.27 * u_w
            m_y = 77.0
            m_h = 50.0
            x_m = 14.0
            col_price = QRectF(x_m, m_y, w_price, m_h)
            x_m += w_price + gap
            col_sell = QRectF(x_m, m_y, w_sell, m_h)
            x_m += w_sell + gap
            col_disc = QRectF(x_m, m_y, w_disc, m_h)
            x_m += w_disc + gap
            col_profit = QRectF(x_m, m_y, w_profit, m_h)
            metric_cols = (
                (col_price, Qt.AlignLeft),
                (col_sell, Qt.AlignLeft),
                (col_disc, Qt.AlignLeft),
                (col_profit, Qt.AlignRight),
            )

        # Left 48x48 icon box
        p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
        p.setBrush(QColor(8, 10, 16, 195))
        p.drawRoundedRect(icon_box, 10.0, 10.0)
        pix = self._pixmap(40)
        px_x = icon_box.x() + (48.0 - pix.width()) / 2.0
        px_y = icon_box.y() + (48.0 - pix.height()) / 2.0
        p.drawPixmap(QPointF(px_x, px_y), pix)

        id_avail = max(0.0, id_right - id_left)

        # Identity Row 1: pre-measure optional badges and reserve space while preserving min_name_w
        badges: list[tuple[str, float, str, int]] = []
        if self.deal.tier[1] > 0:
            upg_txt = f"+{self.deal.tier[1]}"
            p.setFont(_get_font("Consolas", 10, QFont.Bold))
            badges.append(("upg", p.fontMetrics().horizontalAdvance(upg_txt) + 4.0, upg_txt, 1))
        if self.deal.amount > 1:
            amt_txt = f"×{self.deal.amount}"
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            badges.append(("amt", p.fontMetrics().horizontalAdvance(amt_txt) + 10.0, amt_txt, 4))
        if self._roll_txt:
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            badges.append(("roll", p.fontMetrics().horizontalAdvance(self._roll_txt) + 10.0, self._roll_txt, 5))
        badges.append(("new", 48.0, "НОВОЕ", 2))
        if self.deal.is_watchlist:
            badges.append(("star", 16.0, "★", 3))

        min_name_w = min(110.0, id_avail)
        budget = max(0.0, id_avail - min_name_w)
        kept_kinds: set[str] = set()
        used_badge_w = 0.0
        for kind, bw, _txt, _prio in sorted(badges, key=lambda b: b[3]):
            need = bw + 6.0
            if used_badge_w + need <= budget + 0.5:
                kept_kinds.add(kind)
                used_badge_w += need

        p.save()
        p.setClipRect(QRectF(id_left, y_top - 2.0, id_avail, 26.0))
        x_cur = id_left
        name_font = _get_font("Segoe UI", 12, QFont.Bold)
        p.setFont(name_font)
        fm_name = p.fontMetrics()
        max_name_w = max(0.0, id_avail - used_badge_w - 6.0)
        name_txt = fm_name.elidedText(self.deal.item_name, Qt.ElideRight, int(max_name_w))
        name_w = fm_name.horizontalAdvance(name_txt)
        p.setPen(QColor("#f8fafc"))
        p.drawText(QRectF(x_cur, y_top, name_w + 4.0, 22.0), Qt.AlignLeft | Qt.AlignVCenter, name_txt)
        x_cur += name_w + 8.0

        for kind, bw, txt, _prio in badges:
            if kind not in kept_kinds or x_cur + bw > id_right:
                continue
            if kind == "upg":
                p.setFont(_get_font("Consolas", 10, QFont.Bold))
                p.setPen(QColor("#4ade80"))
                p.drawText(QRectF(x_cur, y_top + 1, bw, 20), Qt.AlignLeft | Qt.AlignVCenter, txt)
                x_cur += bw + 4.0
            elif kind == "amt":
                p.setFont(_get_font("Consolas", 9, QFont.Bold))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 22))
                p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 4, 4)
                p.setPen(QColor("#cbd5e1"))
                p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
                x_cur += bw + 6.0
            elif kind == "roll":
                p.setFont(_get_font("Consolas", 9, QFont.Bold))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 20))
                p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 4, 4)
                p.setPen(QColor("#cbd5e1"))
                p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
                x_cur += bw + 6.0
            elif kind == "new":
                p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
                p.setPen(QPen(QColor(250, 204, 21, 95), 1))
                p.setBrush(QColor(250, 204, 21, 35))
                p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 4, 4)
                p.setPen(QColor("#facc15"))
                p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
                x_cur += bw + 6.0
            elif kind == "star":
                p.setFont(_get_font("Segoe UI", 10, QFont.Bold))
                p.setPen(QColor("#f5b82e"))
                p.drawText(QRectF(x_cur, y_top + 1, bw, 20), Qt.AlignCenter, txt)
                x_cur += bw + 4.0

        # Time meta right-aligned inside identity column only when it fits cleanly
        age_secs = max(0, int(time.time() - self._recency_ts))
        age_str = "только что" if age_secs < 60 else (f"{age_secs // 60} мин" if age_secs < 3600 else f"{age_secs // 3600} ч")
        time_txt = f"{age_str} · ещё {self.deal.end_time_str}"
        p.setFont(_get_font("Segoe UI", 9))
        p.setPen(QColor("#7c879e"))
        time_w = p.fontMetrics().horizontalAdvance(time_txt)
        if id_right - x_cur >= time_w + 12.0:
            p.drawText(QRectF(x_cur, y_top + 1, id_right - x_cur, 20), Qt.AlignRight | Qt.AlignVCenter, time_txt)
        p.restore()

        # Identity Row 2: • CAT | Rarity | Reliability Ring | Sales + OB count
        p.save()
        p.setClipRect(QRectF(id_left, y_bot - 2.0, id_avail, 24.0))
        x2 = id_left
        p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
        cat_txt = f"• {self.cat_short}"
        cw = p.fontMetrics().horizontalAdvance(cat_txt) + 12.0
        if x2 + cw <= id_right:
            p.setPen(QPen(QColor(139, 92, 246, 85), 1))
            p.setBrush(QColor(139, 92, 246, 40))
            p.drawRoundedRect(QRectF(x2, y_bot, cw, 20), 5, 5)
            p.setPen(QColor("#c4b5fd"))
            p.drawText(QRectF(x2, y_bot, cw, 20), Qt.AlignCenter, cat_txt)
            x2 += cw + 6.0

        # Rarity pill
        rw = p.fontMetrics().horizontalAdvance(self.rarity_name) + 14.0
        if x2 + rw <= id_right:
            r_col = QColor(self.palette_cfg["text"])
            r_bg = QColor(r_col)
            r_bg.setAlpha(45)
            r_bd = QColor(r_col)
            r_bd.setAlpha(130)
            p.setPen(QPen(r_bd, 1))
            p.setBrush(r_bg)
            p.drawRoundedRect(QRectF(x2, y_bot, rw, 20), 5, 5)
            p.setPen(r_col)
            p.drawText(QRectF(x2, y_bot, rw, 20), Qt.AlignCenter, self.rarity_name)
            x2 += rw + 6.0

        # Reliability pill with circular ring
        score = int(self.deal.reliability_score)
        rel_col = QColor("#4ade80" if score >= 70 else ("#fbbf24" if score >= 40 else "#f87171"))
        rel_txt = f"{score} {self.deal.reliability_label}"
        rel_w = p.fontMetrics().horizontalAdvance(rel_txt) + 28.0
        if x2 + rel_w <= id_right:
            rel_bg = QColor(rel_col)
            rel_bg.setAlpha(30)
            rel_bd = QColor(rel_col)
            rel_bd.setAlpha(90)
            p.setPen(QPen(rel_bd, 1))
            p.setBrush(rel_bg)
            p.drawRoundedRect(QRectF(x2, y_bot, rel_w, 20), 5, 5)

            ring_rect = QRectF(x2 + 6, y_bot + 4, 12, 12)
            p.setPen(QPen(QColor(255, 255, 255, 38), 2.0))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(ring_rect)
            p.setPen(QPen(rel_col, 2.0, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring_rect, 90 * 16, -int((score / 100.0) * 360 * 16))

            p.setPen(rel_col)
            p.drawText(QRectF(x2 + 21, y_bot, rel_w - 24, 20), Qt.AlignLeft | Qt.AlignVCenter, rel_txt)
            x2 += rel_w + 8.0

        # Sales & order book text
        s72 = self.deal.sales_72h if self.deal.sales_72h is not None else self.deal.sales_24h
        ob_c = self.deal.order_book_count
        if s72 is not None:
            s_str = f"{s72} продаж за 3 дня" + (f" · в стакане {ob_c}" if ob_c else "")
        elif ob_c:
            s_str = f"в стакане {ob_c}"
        else:
            s_str = "нет истории"
        p.setFont(_get_font("Segoe UI", 9))
        p.setPen(QColor("#f59e0b" if (s72 is not None and s72 <= 2) else "#7c879e"))
        if id_right - x2 >= 50.0:
            s_elided = p.fontMetrics().elidedText(s_str, Qt.ElideRight, int(id_right - x2))
            p.drawText(QRectF(x2, y_bot, id_right - x2, 20), Qt.AlignLeft | Qt.AlignVCenter, s_elided)
        p.restore()

        # Metric Columns
        lbl_font = _get_font("Segoe UI", 8, QFont.Bold)
        sub_font = _get_font("Consolas", 8)

        def draw_metric(rect_m: QRectF, align_h: Qt.AlignmentFlag, lbl: str, val: str, val_col: str, sub: str = "") -> None:
            p.save()
            p.setClipRect(rect_m)
            p.setFont(lbl_font)
            p.setPen(QColor("#545f76"))
            p.drawText(QRectF(rect_m.x(), rect_m.y(), rect_m.width(), 14), align_h | Qt.AlignVCenter, lbl)

            val_f = _get_font("Consolas", 12, QFont.Bold)
            p.setFont(val_f)
            if p.fontMetrics().horizontalAdvance(val) > rect_m.width():
                val_f = _get_font("Consolas", 10, QFont.Bold)
                p.setFont(val_f)
                if p.fontMetrics().horizontalAdvance(val) > rect_m.width():
                    val_f = _get_font("Consolas", 9, QFont.Bold)
                    p.setFont(val_f)
            p.setPen(QColor(val_col))
            p.drawText(QRectF(rect_m.x(), rect_m.y() + 15, rect_m.width(), 21), align_h | Qt.AlignVCenter, val)
            if sub:
                p.setFont(sub_font)
                p.setPen(QColor("#7c879e"))
                sub_el = p.fontMetrics().elidedText(sub, Qt.ElideRight, int(rect_m.width()))
                p.drawText(QRectF(rect_m.x(), rect_m.y() + 37, rect_m.width(), 13), align_h | Qt.AlignVCenter, sub_el)
            p.restore()

        buy_sub = f"выкуп {format_compact_price(self.deal.buyout_price)}" if self.deal.amount > 1 else ""
        draw_metric(metric_cols[0][0], metric_cols[0][1], "ЦЕНА/ШТ", fmt_rub(self.deal.unit_buyout), "#f8fafc", buy_sub)

        net_sell = self.deal.market_unit * (1.0 - self.commission_pct / 100.0)
        draw_metric(metric_cols[1][0], metric_cols[1][1], "ВЫСТАВИТЬ", f"→ {fmt_rub(self.deal.market_unit)}", "#f8fafc", f"чист. {format_compact_price(net_sell)}")

        disc = max(0.0, float(self.deal.discount_pct))
        draw_metric(metric_cols[2][0], metric_cols[2][1], "СКИДКА", f"-{disc:.1f}%", "#fbbf24")
        # 10-segment discount bar
        segs_on = max(1, min(10, round(disc / 3.0)))
        bar_w = 10 * 7 - 2
        bar_x = col_disc.left() if metric_cols[2][1] == Qt.AlignLeft else (col_disc.right() - bar_w)
        bar_y = col_disc.y() + 40
        p.save()
        p.setClipRect(col_disc)
        p.setPen(Qt.NoPen)
        for i in range(10):
            p.setBrush(QColor("#f59e0b" if i < segs_on else "#1f2738"))
            p.drawRoundedRect(QRectF(bar_x + i * 7, bar_y, 5, 5), 1, 1)
        p.restore()

        draw_metric(metric_cols[3][0], metric_cols[3][1], "ПРИБЫЛЬ", f"+{fmt_rub(self.deal.profit_total)}", "#4ade80", f"ROI {self.deal.profit_pct:.1f}%")
        p.end()


class EarlierDealRowWidget(_BaseDealItemWidget):
    """Compact 'РАНЕЕ' row painted with QPainter, switching to 2-row stacked layout when narrow."""

    WIDE_MIN_W = 840
    WIDE_HEIGHT = 42
    STACKED_HEIGHT = 68

    def __init__(self, *args, initial_width: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._stacked = False
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(self.WIDE_HEIGHT)

        if initial_width is not None and initial_width > 0:
            self._update_responsive_mode(initial_width)

    def _update_responsive_mode(self, width: int) -> None:
        want_stacked = width < self.WIDE_MIN_W
        if want_stacked == self._stacked:
            return
        self._stacked = want_stacked
        self.setFixedHeight(self.STACKED_HEIGHT if want_stacked else self.WIDE_HEIGHT)
        self.updateGeometry()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_responsive_mode(self.width())

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

        w = float(self.width())
        h = float(self.height())
        rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

        grad = QLinearGradient(0, 0, w, 0)
        glow_col = QColor(self.palette_cfg["glow"])
        glow_col.setAlpha(150 if self._hovered else 115)
        grad.setColorAt(0.0, glow_col)
        grad.setColorAt(0.18, QColor("#0b0e17"))
        grad.setColorAt(1.0, QColor("#0a0d15"))

        p.setPen(QPen(QColor("#25304a" if self._hovered else "#161d2d"), 1.0))
        p.setBrush(grad)
        p.drawRoundedRect(rect, 8.0, 8.0)

        # Left 3px colored accent strip
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.palette_cfg["border"]))
        p.drawRoundedRect(QRectF(1.0, 4.0, 3.0, h - 8.0), 1.5, 1.5)

        stacked = self._stacked or (w < self.WIDE_MIN_W)
        pix = self._pixmap(22)

        if not stacked:
            p.drawPixmap(QPointF(14.0, (h - pix.height()) / 2.0), pix)
            r_end = w - 10.0
            r_time = QRectF(r_end - 76.0, 0, 72.0, h)
            r_prof = QRectF(r_time.left() - 80.0, 0, 76.0, h)
            r_disc = QRectF(r_prof.left() - 66.0, 0, 62.0, h)
            r_sell = QRectF(r_disc.left() - 82.0, 0, 78.0, h)
            r_price = QRectF(r_sell.left() - 78.0, 0, 74.0, h)
            id_left = 46.0
            id_right = max(id_left, r_price.left() - 8.0)
            id_y = 0.0
            id_h = h
            pill_y = 11.0
            m_align = Qt.AlignRight
        else:
            p.drawPixmap(QPointF(14.0, 8.0), pix)
            id_left = 44.0
            id_right = max(id_left, w - 14.0)
            id_y = 4.0
            id_h = 30.0
            pill_y = 9.0

            p.setPen(QPen(QColor(255, 255, 255, 12), 1.0))
            p.drawLine(QPointF(14.0, 36.0), QPointF(w - 14.0, 36.0))

            avail_w = max(200.0, w - 26.0)
            gap = 6.0
            u_w = avail_w - 4.0 * gap
            w_p = 0.21 * u_w
            w_s = 0.23 * u_w
            w_d = 0.16 * u_w
            w_pr = 0.22 * u_w
            w_t = 0.18 * u_w
            my = 38.0
            mh = 26.0
            xm = 14.0
            r_price = QRectF(xm, my, w_p, mh)
            xm += w_p + gap
            r_sell = QRectF(xm, my, w_s, mh)
            xm += w_s + gap
            r_disc = QRectF(xm, my, w_d, mh)
            xm += w_d + gap
            r_prof = QRectF(xm, my, w_pr, mh)
            xm += w_pr + gap
            r_time = QRectF(xm, my, w_t, mh)
            m_align = Qt.AlignLeft

        id_avail = max(0.0, id_right - id_left)
        p.save()
        p.setClipRect(QRectF(id_left, id_y, id_avail, id_h))
        x = id_left

        # Reserve space for +N if present while keeping at least min_name_w for name
        upg_w = 0.0
        ut = ""
        if self.deal.tier[1] > 0:
            ut = f"+{self.deal.tier[1]}"
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            upg_w = p.fontMetrics().horizontalAdvance(ut) + 8.0

        p.setFont(_get_font("Segoe UI", 10, QFont.Bold))
        fm_n = p.fontMetrics()
        min_name_w = min(110.0, id_avail)
        max_name_w = max(min_name_w, id_avail - upg_w - 6.0)
        name_txt = fm_n.elidedText(self.deal.item_name, Qt.ElideRight, int(min(190.0, max_name_w)))
        nw = fm_n.horizontalAdvance(name_txt)
        p.setPen(QColor("#eef2f9"))
        p.drawText(QRectF(x, id_y, nw + 4.0, id_h), Qt.AlignLeft | Qt.AlignVCenter, name_txt)
        x += nw + 8.0

        if ut and x + upg_w <= id_right:
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            p.setPen(QColor("#4ade80"))
            p.drawText(QRectF(x, id_y, upg_w, id_h), Qt.AlignLeft | Qt.AlignVCenter, ut)
            x += upg_w

        # Rarity pill
        p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
        rw = p.fontMetrics().horizontalAdvance(self.rarity_name) + 12.0
        if x + rw <= id_right:
            r_col = QColor(self.palette_cfg["text"])
            r_bg = QColor(r_col)
            r_bg.setAlpha(40)
            p.setPen(QPen(r_col, 0.8))
            p.setBrush(r_bg)
            p.drawRoundedRect(QRectF(x, pill_y, rw, 20), 4, 4)
            p.drawText(QRectF(x, pill_y, rw, 20), Qt.AlignCenter, self.rarity_name)
            x += rw + 6.0

        # Reliability pill
        sc = int(self.deal.reliability_score)
        rel_col = QColor("#4ade80" if sc >= 70 else ("#fbbf24" if sc >= 40 else "#f87171"))
        rel_txt = f"{sc} {self.deal.reliability_label}"
        rel_w = p.fontMetrics().horizontalAdvance(rel_txt) + 14.0
        if x + rel_w <= id_right:
            rel_bg = QColor(rel_col)
            rel_bg.setAlpha(28)
            p.setPen(QPen(rel_col, 0.8))
            p.setBrush(rel_bg)
            p.drawRoundedRect(QRectF(x, pill_y, rel_w, 20), 4, 4)
            p.drawText(QRectF(x, pill_y, rel_w, 20), Qt.AlignCenter, rel_txt)
            x += rel_w + 8.0

        s72 = self.deal.sales_72h if self.deal.sales_72h is not None else self.deal.sales_24h
        if s72 is not None and id_right - x >= 60.0:
            p.setFont(_get_font("Segoe UI", 9))
            p.setPen(QColor("#7c879e"))
            p.drawText(QRectF(x, id_y, id_right - x, id_h), Qt.AlignLeft | Qt.AlignVCenter, f"{s72} продаж")
        p.restore()

        def _draw_cell(rect_c: QRectF, align_c: Qt.AlignmentFlag, txt: str, col: str, font: QFont) -> None:
            p.save()
            p.setClipRect(rect_c)
            p.setFont(font)
            p.setPen(QColor(col))
            p.drawText(rect_c, align_c | Qt.AlignVCenter, txt)
            p.restore()

        f_mono = _get_font("Consolas", 9)
        f_mono_b = _get_font("Consolas", 9, QFont.Bold)
        f_ui = _get_font("Segoe UI", 9)
        _draw_cell(r_price, m_align, format_compact_price(self.deal.unit_buyout), "#cbd5e1", f_mono)
        _draw_cell(r_sell, m_align, f"→ {format_compact_price(self.deal.market_unit)}", "#94a3b8", f_mono)
        _draw_cell(r_disc, m_align, f"-{max(0.0, self.deal.discount_pct):.1f}%", "#fbbf24", f_mono_b)
        _draw_cell(r_prof, m_align, f"+{format_compact_price(self.deal.profit_total)}", "#4ade80", f_mono_b)
        _draw_cell(r_time, Qt.AlignRight, f"ещё {self.deal.end_time_str}", "#7c879e", f_ui)
        p.end()


class QtApiSettingsDialog(QDialog):
    """Modal dialog for EXBO API credentials and connection test."""

    _test_done = Signal(bool, str)

    def __init__(self, parent: QWidget, config: MonitorConfig, api: StalzoneApiClient, on_save) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройки EXBO API")
        self.setFixedWidth(480)
        _apply_dark_titlebar(self)
        self.config_obj = config
        self.api = api
        self.on_save = on_save

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        info = QLabel(
            "Demo API работает сразу без ключей (синтетические тестовые данные).\n"
            "Для живого аукциона получите Client ID и Client Secret через бота EXBO (/newapp):"
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        links = QHBoxLayout()
        for text, url in (
            ("Telegram-бот @stalzone_api_bot ↗", "https://t.me/stalzone_api_bot"),
            ("Документация eapi.stalzone.net ↗", "https://eapi.stalzone.net"),
        ):
            lbl = QLabel(f"<a href='{url}' style='color:#60a5fa;text-decoration:none;'>{text}</a>")
            lbl.setOpenExternalLinks(True)
            links.addWidget(lbl)
        links.addStretch(1)
        lay.addLayout(links)

        grid = QGridLayout()
        self._cid = QLineEdit(config.client_id)
        self._csec = QLineEdit(config.client_secret)
        self._csec.setEchoMode(QLineEdit.Password)
        self._tok = QLineEdit(config.bearer_token)
        self._tok.setEchoMode(QLineEdit.Password)

        grid.addWidget(QLabel("Client ID:"), 0, 0)
        grid.addWidget(self._cid, 0, 1)
        grid.addWidget(QLabel("Client Secret:"), 1, 0)
        grid.addWidget(self._csec, 1, 1)
        grid.addWidget(QLabel("Bearer Token:"), 2, 0)
        grid.addWidget(self._tok, 2, 1)
        lay.addLayout(grid)

        self._status = QLabel("")
        lay.addWidget(self._status)

        btns = QHBoxLayout()
        self._test_btn = QPushButton("Проверить подключение")
        self._test_btn.clicked.connect(self._test_conn)
        btns.addWidget(self._test_btn)
        btns.addStretch(1)

        save_btn = QPushButton("Сохранить")
        save_btn.setObjectName("accentBtn")
        save_btn.clicked.connect(self._save)
        btns.addWidget(save_btn)

        cancel_btn = QPushButton("Отмена")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)
        lay.addLayout(btns)

        self._test_done.connect(self._on_test_done)

    def _test_conn(self) -> None:
        self._test_btn.setEnabled(False)
        self._status.setStyleSheet("color: #facc15;")
        self._status.setText("Проверка подключения...")
        cid, csec, tok = self._cid.text().strip(), self._csec.text().strip(), self._tok.text().strip()
        mode, region, speed = self.config_obj.mode, self.config_obj.region, self.config_obj.speed

        def _w() -> None:
            tmp = StalzoneApiClient(mode=mode, client_id=cid, client_secret=csec, bearer_token=tok, speed=speed)
            try:
                ok, msg = tmp.test_connection(region)
            finally:
                tmp.close()
            self._test_done.emit(ok, msg)

        threading.Thread(target=_w, daemon=True).start()

    def _on_test_done(self, ok: bool, msg: str) -> None:
        self._test_btn.setEnabled(True)
        self._status.setStyleSheet("color: #4ade80;" if ok else "color: #f87171;")
        self._status.setText(msg)

    def _save(self) -> None:
        self.config_obj.client_id = self._cid.text().strip()
        self.config_obj.client_secret = self._csec.text().strip()
        self.config_obj.bearer_token = self._tok.text().strip()
        self.api.configure(
            mode=self.config_obj.mode,
            client_id=self.config_obj.client_id,
            client_secret=self.config_obj.client_secret,
            bearer_token=self.config_obj.bearer_token,
            speed=self.config_obj.speed,
        )
        self.on_save()
        self.accept()


class QtUpdateDialog(QDialog):
    """Modal dialog for checking GitHub Releases, downloading updates, and viewing Changelog."""

    _check_done = Signal(object, object)
    _dl_progress = Signal(int, int)
    _dl_done = Signal(object, object)

    def __init__(
        self,
        parent: QWidget,
        *,
        initial_result: UpdateCheckResult | None = None,
        on_result=None,
        on_restart_requested=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Обновления и Changelog")
        self.resize(640, 520)
        _apply_dark_titlebar(self)

        self._on_result = on_result
        self._on_restart_requested = on_restart_requested
        self._result = initial_result
        self._cancel_event = threading.Event()
        self._busy = False

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("panelFrame")
        c_lay = QVBoxLayout(card)
        top_r = QHBoxLayout()
        ver = QLabel(f"Текущая версия: v{APP_VERSION}")
        ver.setStyleSheet("font-weight: 700; font-size: 13px;")
        top_r.addWidget(ver)
        top_r.addStretch(1)
        gh = QLabel(f"<a href='{GITHUB_RELEASES_PAGE}' style='color:#60a5fa;text-decoration:none;'>GitHub Releases ↗</a>")
        gh.setOpenExternalLinks(True)
        top_r.addWidget(gh)
        c_lay.addLayout(top_r)

        self._latest_lbl = QLabel("Последняя на GitHub: не проверялось")
        self._latest_lbl.setStyleSheet("color: #7c879e;")
        c_lay.addWidget(self._latest_lbl)

        self._status_lbl = QLabel("Нажмите «Проверить обновления» для поиска новой версии на GitHub.")
        self._status_lbl.setStyleSheet("color: #7c879e;")
        c_lay.addWidget(self._status_lbl)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        c_lay.addWidget(self._progress)
        lay.addWidget(card)

        btns = QHBoxLayout()
        self._check_btn = QPushButton("↻ Проверить обновления")
        self._check_btn.clicked.connect(self._start_check)
        btns.addWidget(self._check_btn)

        self._dl_btn = QPushButton("⬇ Скачать и обновить")
        self._dl_btn.setObjectName("accentBtn")
        self._dl_btn.setEnabled(False)
        self._dl_btn.clicked.connect(self._start_download)
        btns.addWidget(self._dl_btn)
        btns.addStretch(1)

        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        btns.addWidget(close_btn)
        lay.addLayout(btns)

        cl_hdr = QHBoxLayout()
        cl_t = QLabel("История изменений (Changelog)")
        cl_t.setStyleSheet("font-weight: 700;")
        cl_hdr.addWidget(cl_t)
        cl_hdr.addStretch(1)
        self._cl_src = QLabel("Локальный")
        self._cl_src.setStyleSheet("color: #7c879e;")
        cl_hdr.addWidget(self._cl_src)
        lay.addLayout(cl_hdr)

        self._cl_box = QTextEdit()
        self._cl_box.setReadOnly(True)
        self._cl_box.setPlainText(load_local_changelog())
        self._cl_box.setStyleSheet("background: #080a10; border: 1px solid #181f30; font-family: Consolas; font-size: 11px;")
        lay.addWidget(self._cl_box, 1)

        self._check_done.connect(self._on_check_done)
        self._dl_progress.connect(self._on_dl_progress)
        self._dl_done.connect(self._on_dl_done)

        if initial_result is not None:
            self._apply_result(initial_result)

    def _apply_result(self, result: UpdateCheckResult) -> None:
        self._result = result
        latest = result.latest
        if latest is None:
            self._latest_lbl.setText("Последняя на GitHub: релизы не найдены")
            self._status_lbl.setText("На GitHub пока нет опубликованных релизов.")
            self._dl_btn.setEnabled(False)
            return
        d_str = latest.published_at[:10] if latest.published_at else "—"
        self._latest_lbl.setText(f"Последняя на GitHub: v{latest.version} ({d_str})")
        gh_cl = format_releases_changelog(result.releases)
        if gh_cl.strip():
            self._cl_src.setText("GitHub Releases")
            self._cl_box.setPlainText(gh_cl)
        if result.has_update:
            self._dl_btn.setEnabled(True)
            self._dl_btn.setText(
                f"⬇ Скачать и обновить (v{latest.version})" if is_frozen_exe() else f"⬇ Скачать v{latest.version}"
            )
            self._status_lbl.setStyleSheet("color: #4ade80;")
            self._status_lbl.setText(f"Доступна новая версия v{latest.version}!")
        else:
            self._dl_btn.setEnabled(False)
            self._status_lbl.setStyleSheet("color: #4ade80;")
            self._status_lbl.setText("У вас установлена последняя версия.")

    def _start_check(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._check_btn.setEnabled(False)
        self._dl_btn.setEnabled(False)
        self._progress.setValue(0)
        self._status_lbl.setStyleSheet("color: #facc15;")
        self._status_lbl.setText("Проверка обновлений на GitHub...")

        def _w() -> None:
            try:
                res = check_for_updates(APP_VERSION)
                self._check_done.emit(res, None)
            except Exception as exc:
                self._check_done.emit(None, str(exc))

        threading.Thread(target=_w, daemon=True).start()

    def _on_check_done(self, res: object, err: object) -> None:
        self._busy = False
        self._check_btn.setEnabled(True)
        if err is not None:
            self._status_lbl.setStyleSheet("color: #f87171;")
            self._status_lbl.setText(f"Ошибка проверки: {err}")
        elif isinstance(res, UpdateCheckResult):
            self._apply_result(res)
            if self._on_result is not None:
                self._on_result(res)

    def _start_download(self) -> None:
        if self._busy or self._result is None or self._result.latest is None:
            return
        latest = self._result.latest
        if not latest.asset_url:
            webbrowser.open(latest.html_url or GITHUB_RELEASES_PAGE)
            return
        if is_frozen_exe():
            cur_exe = Path(sys.executable).resolve()
            dest = get_update_staging_path(cur_exe)
        else:
            dest = Path(__file__).resolve().parent / "updates" / (latest.asset_name or "STALZONE-Auction-Monitor.exe")

        self._busy = True
        self._cancel_event.clear()
        self._check_btn.setEnabled(False)
        self._dl_btn.setEnabled(False)
        self._progress.setValue(0)
        self._status_lbl.setStyleSheet("color: #facc15;")
        self._status_lbl.setText("Подключение к GitHub для скачивания...")

        def _w() -> None:
            try:
                saved = download_release_asset(
                    latest.asset_url,  # type: ignore[arg-type]
                    dest,
                    expected_size=latest.asset_size,
                    on_progress=lambda d, t: self._dl_progress.emit(d, t),
                    cancel_event=self._cancel_event,
                )
                self._dl_done.emit(saved, None)
            except Exception as exc:
                self._dl_done.emit(None, str(exc))

        threading.Thread(target=_w, daemon=True).start()

    def _on_dl_progress(self, downloaded: int, total: int) -> None:
        mb_d = downloaded / (1024 * 1024)
        if total > 0:
            pct = min(100, int((downloaded / total) * 100))
            self._progress.setValue(pct)
            self._status_lbl.setText(f"Скачивание... {mb_d:.1f} / {total / (1024 * 1024):.1f} МБ ({pct}%)")
        else:
            self._status_lbl.setText(f"Скачивание... {mb_d:.1f} МБ")

    def _on_dl_done(self, saved: object, err: object) -> None:
        self._busy = False
        self._check_btn.setEnabled(True)
        if err is not None:
            self._dl_btn.setEnabled(True)
            self._status_lbl.setStyleSheet("color: #f87171;")
            self._status_lbl.setText(f"Ошибка скачивания: {err}")
            return
        self._progress.setValue(100)
        if isinstance(saved, Path):
            if is_frozen_exe():
                try:
                    apply_windows_exe_update(saved)
                except Exception as exc:
                    self._dl_btn.setEnabled(True)
                    self._status_lbl.setStyleSheet("color: #f87171;")
                    self._status_lbl.setText(f"Ошибка запуска установщика: {exc}")
                    return
                self._status_lbl.setStyleSheet("color: #4ade80;")
                self._status_lbl.setText("Обновление скачано. Перезапуск...")
                self.close()
                if self._on_restart_requested is not None:
                    self._on_restart_requested()
            else:
                self._dl_btn.setEnabled(True)
                self._status_lbl.setStyleSheet("color: #4ade80;")
                self._status_lbl.setText(f"Скачано: {saved}")
                if QMessageBox.question(self, "Обновление скачано", f"Файл сохранён:\n{saved}\n\nОткрыть папку?") == QMessageBox.Yes:
                    try:
                        os.startfile(str(saved.parent))
                    except Exception:
                        pass

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_event.set()
        super().closeEvent(event)


class QtMonitorWindow(QMainWindow):
    """Native PySide6 main window for STALZONE Auction Monitor."""

    _silent_update_signal = Signal(object)
    _ob_fetch_done = Signal(int, object)

    def __init__(
        self,
        config: MonitorConfig,
        config_path: str | Path,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        *,
        credentials_path: str | Path | None = None,
        check_updates_on_start: bool = False,
    ) -> None:
        super().__init__()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            _apply_dark_palette(app)
        self.config = config
        self.config_path = Path(config_path)
        self.credentials_path = Path(credentials_path) if credentials_path is not None else None
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.event_queue: queue.Queue = queue.Queue()
        self.monitor = AuctionMonitor(catalog, api, cache, self.event_queue)
        self.icon_loader = ItemIconLoader(catalog, self.config_path.parent / "icons", self)
        self.loot_catalog = LootCatalog.load(
            self.config_path.parent / "listing_ru.json",
            excluded_ids=self.cache.get_excluded_ids(region=self.config.region),
            fallback_catalog=catalog,
            wiki_cache_path=self.config_path.parent / "stalzone_wiki_loot.json",
        )
        self.icon_loader.register_icon_paths(self.loot_catalog.icon_paths_map())
        self.build_catalog = BuildCatalog(
            listing_path=self.config_path.parent / "listing_ru.json",
            cache_path=self.config_path.parent / "build_items_cache.json",
        )
        self.build_catalog.load_from_disk()

        self.deals: list[DealResult] = []
        self._visible_deals: list[DealResult] = []
        self._first_seen_ts: dict[str, float] = {}
        self._deal_widgets: list[_BaseDealItemWidget] = []

        self._sort_col = "newest"
        self._sort_desc = True
        self._deals_cat_key = "all"
        self._active_page = "monitor"
        self._update_check_result: UpdateCheckResult | None = None
        self._did_shutdown = False

        self._inspected_item_id: str | None = None
        self._inspected_item_name: str = ""
        self._inspected_tier: tuple[int, int] | None = None
        self._inspected_lot_key: str | None = None
        self._inspected_market_unit: float | None = None
        self._inspected_market_source: str = ""
        self._inspected_from_deal = False
        self._inspected_lots_ts = 0.0
        self._ob_req_seq = 0
        self._ob_stop_event = threading.Event()

        self._cat_nodes: dict[str, QTreeWidgetItem] = {}
        self._cat_sub_nodes: dict[tuple[str, str], QTreeWidgetItem] = {}
        self._cat_item_nodes: dict[str, QTreeWidgetItem] = {}
        self._updating_cat_tree = False
        self._last_cat_tree_sig: tuple[str, ...] | None = None
        self._cat_filter_active = False
        self._cat_pre_search_expanded: set[tuple[str, ...]] = set()
        self._quality_actions: dict[int, QAction] = {}
        self._search_results: list[ItemInfo] = []
        self._watchlist_ids: list[str] = []
        self._last_cat_refresh_mono = 0.0
        self._cat_refresh_pending = False
        self._deals_render_dirty = False
        self._has_been_shown = False
        self._last_deals_render_mono = 0.0
        self._last_progress_render_mono = 0.0
        self._pending_progress: tuple | None = None
        self._last_deals_cat_sig: tuple | None = None

        self._cat_search_timer = QTimer(self)
        self._cat_search_timer.setSingleShot(True)
        self._cat_search_timer.setInterval(120)
        self._cat_search_timer.timeout.connect(self._apply_cat_tree_filter)

        self._deals_search_timer = QTimer(self)
        self._deals_search_timer.setSingleShot(True)
        self._deals_search_timer.setInterval(100)
        self._deals_search_timer.timeout.connect(self._render_deals)

        self._wl_search_timer = QTimer(self)
        self._wl_search_timer.setSingleShot(True)
        self._wl_search_timer.setInterval(100)
        self._wl_search_timer.timeout.connect(self._refresh_search_results)

        self.setWindowTitle(f"STALZONE Auction Monitor v{APP_VERSION}")
        icon_path = resolve_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1420, 860)
        self.setMinimumSize(880, 600)
        self.setStyleSheet(APP_QSS)
        _apply_dark_titlebar(self)

        self._build_ui()
        self._snow = SnowOverlayWidget(self._central)
        self._snow.set_enabled(self.config.snow_enabled)
        self._snow.lower()
        self._snow.setGeometry(self._central.rect())

        self._sync_ui_from_config()
        self._refresh_watchlist_box()
        self._bind_shortcuts()

        self.icon_loader.icon_ready.connect(self._on_icon_ready)
        self._silent_update_signal.connect(self._on_update_check_result)
        self._ob_fetch_done.connect(self._on_ob_fetch_done)

        self._poll_timer = QTimer(self)
        self._poll_timer.setTimerType(Qt.CoarseTimer)
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._poll_events)
        self._poll_timer.start()

        self._freshness_timer = QTimer(self)
        self._freshness_timer.setTimerType(Qt.CoarseTimer)
        self._freshness_timer.setInterval(15000)
        self._freshness_timer.timeout.connect(self._on_freshness_tick)
        self._freshness_timer.start()

        if check_updates_on_start:
            QTimer.singleShot(1500, self._start_silent_update_check)

    def _is_window_hidden_or_minimized(self) -> bool:
        return self.isMinimized() or (self._has_been_shown and not self.isVisible())

    def _should_pause_snow(self) -> bool:
        return (
            self._is_window_hidden_or_minimized()
            or not self.isActiveWindow()
            or self._active_page != "monitor"
        )

    def _sync_poll_timer_interval(self) -> None:
        if not hasattr(self, "_poll_timer"):
            return
        if not self.monitor.is_running:
            target = 500
        elif self._is_window_hidden_or_minimized() or not self.isActiveWindow():
            target = 300
        else:
            target = 100
        if self._poll_timer.interval() != target:
            self._poll_timer.setInterval(target)

    def _on_window_activity_changed(self) -> None:
        if hasattr(self, "_snow"):
            self._snow.set_paused(self._should_pause_snow())
        self._sync_poll_timer_interval()
        if not self._is_window_hidden_or_minimized() and self.isActiveWindow():
            if self._pending_progress is not None:
                prog = self._pending_progress
                self._pending_progress = None
                self._apply_progress_ui(prog)
            if self._deals_render_dirty and self._active_page == "monitor":
                self._deals_render_dirty = False
                self._render_deals()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_snow") and hasattr(self, "_central"):
            self._snow.setGeometry(self._central.rect())

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (
            QEvent.WindowStateChange,
            QEvent.ActivationChange,
            QEvent.WindowActivate,
            QEvent.WindowDeactivate,
        ):
            self._on_window_activity_changed()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._on_window_activity_changed()

    def showEvent(self, event) -> None:  # noqa: N802
        self._has_been_shown = True
        super().showEvent(event)
        self._on_window_activity_changed()

    def _build_ui(self) -> None:
        self._central = QWidget()
        self.setCentralWidget(self._central)
        root = QVBoxLayout(self._central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Navbar
        nav = QFrame()
        nav.setObjectName("navbar")
        nav.setFixedHeight(44)
        nl = QHBoxLayout(nav)
        nl.setContentsMargins(12, 0, 12, 0)
        nl.setSpacing(6)

        brand = QLabel("STALZONE")
        brand.setStyleSheet("font-weight: 800; font-size: 13px; letter-spacing: 1px; color: #f8fafc;")
        nl.addWidget(brand)
        nl.addSpacing(6)

        self._tab_monitor = QPushButton("⚡ Монитор")
        self._tab_monitor.setObjectName("navTab")
        self._tab_monitor.setCheckable(True)
        self._tab_monitor.setChecked(True)
        self._tab_monitor.clicked.connect(lambda: self.switch_page("monitor"))
        nl.addWidget(self._tab_monitor)

        self._tab_market = QPushButton("📈 Рынок и история")
        self._tab_market.setObjectName("navTab")
        self._tab_market.setCheckable(True)
        self._tab_market.clicked.connect(lambda: self.switch_page("market"))
        nl.addWidget(self._tab_market)

        self._tab_loot = QPushButton("🎒 Оценка лута")
        self._tab_loot.setObjectName("navTab")
        self._tab_loot.setCheckable(True)
        self._tab_loot.clicked.connect(lambda: self.switch_page("loot"))
        nl.addWidget(self._tab_loot)

        self._tab_builds = QPushButton("🧪 Сборки")
        self._tab_builds.setObjectName("navTab")
        self._tab_builds.setCheckable(True)
        self._tab_builds.clicked.connect(lambda: self.switch_page("builds"))
        nl.addWidget(self._tab_builds)

        self._tab_buyout = QPushButton("💰 Скупка")
        self._tab_buyout.setObjectName("navTab")
        self._tab_buyout.setCheckable(True)
        self._tab_buyout.clicked.connect(lambda: self.switch_page("buyout"))
        nl.addWidget(self._tab_buyout)

        self._tab_player = QPushButton("👤 Игрок")
        self._tab_player.setObjectName("navTab")
        self._tab_player.setCheckable(True)
        self._tab_player.clicked.connect(lambda: self.switch_page("player"))
        nl.addWidget(self._tab_player)

        self._start_btn = QPushButton("▶ Старт")
        self._start_btn.setObjectName("scanBtn")
        self._start_btn.setProperty("running", "false")
        self._start_btn.clicked.connect(self._toggle_monitor)
        nl.addWidget(self._start_btn)

        nl.addStretch(1)

        self._snow_btn = QPushButton("❄")
        self._snow_btn.setCheckable(True)
        self._snow_btn.setChecked(self.config.snow_enabled)
        self._snow_btn.setToolTip("Переключить снег")
        self._snow_btn.clicked.connect(self._toggle_snow)
        nl.addWidget(self._snow_btn)

        self._drawer_btn = QPushButton("Категории & ★")
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.clicked.connect(self._toggle_side_panel)
        nl.addWidget(self._drawer_btn)

        self._params_btn = QPushButton("Параметры ▾")
        self._params_btn.clicked.connect(self._open_params_menu)
        nl.addWidget(self._params_btn)

        api_btn = QPushButton("⚙ API")
        api_btn.clicked.connect(self._open_api_dialog)
        nl.addWidget(api_btn)

        self._update_btn = QPushButton(f"v{APP_VERSION}")
        self._update_btn.clicked.connect(self._open_update_dialog)
        nl.addWidget(self._update_btn)

        root.addWidget(nav)

        # 2. Stacked Pages
        self._pages = QStackedWidget()
        root.addWidget(self._pages, 1)

        # Monitor page
        mon_page = QWidget()
        mp_lay = QVBoxLayout(mon_page)
        mp_lay.setContentsMargins(0, 0, 0, 0)
        mp_lay.setSpacing(0)

        # Reference Filter Bar (responsive FlowLayout so narrow windows wrap instead of crushing controls)
        fbar = QFrame()
        fbar.setObjectName("filterBar")
        fbar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._filter_bar = fbar
        fl = FlowLayout(fbar, h_spacing=10, v_spacing=6)
        fl.setContentsMargins(14, 7, 14, 7)

        def flbl(t: str) -> QLabel:
            l = QLabel(t)
            l.setStyleSheet("font-size: 10px; font-weight: 700; color: #7c879e; letter-spacing: 0.6px;")
            return l

        seg_wrap = QFrame()
        seg_wrap.setObjectName("segWrap")
        seg_wrap.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        sl = QHBoxLayout(seg_wrap)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(2)
        self._region_btns: dict[str, QPushButton] = {}
        for reg in ("ru", "eu", "na", "sea"):
            b = QPushButton(reg.upper())
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setMinimumWidth(34)
            b.clicked.connect(lambda _c=False, r=reg: self._set_region(r))
            sl.addWidget(b)
            self._region_btns[reg] = b
        fl.addWidget(make_inline_group(flbl("РЫНОК"), seg_wrap))

        self._rarity_btn = QPushButton("все ▾")
        self._rarity_menu = QMenu(self)
        allowed_q = set(self.config.allowed_qualities)
        for qlt in ALL_QUALITIES:
            act = QAction(QUALITY_NAMES[qlt], self)
            act.setCheckable(True)
            act.setChecked(qlt in allowed_q)
            act.triggered.connect(self._on_quality_filter_changed)
            self._rarity_menu.addAction(act)
            self._quality_actions[qlt] = act
        self._rarity_btn.setMenu(self._rarity_menu)
        fl.addWidget(make_inline_group(flbl("РЕДКОСТЬ"), self._rarity_btn))

        self._min_profit_inp = QLineEdit(_fmt_shorthand_profit(self.config.min_profit_total))
        self._min_profit_inp.setFixedWidth(72)
        self._min_profit_inp.setAlignment(Qt.AlignCenter)
        self._min_profit_inp.setStyleSheet("font-family: Consolas;")
        self._min_profit_inp.editingFinished.connect(self._on_profit_rel_changed)
        fl.addWidget(make_inline_group(flbl("ПРИБЫЛЬ ≥"), self._min_profit_inp))

        self._min_rel_inp = QLineEdit(str(self.config.min_reliability))
        self._min_rel_inp.setFixedWidth(48)
        self._min_rel_inp.setAlignment(Qt.AlignCenter)
        self._min_rel_inp.setStyleSheet("font-family: Consolas;")
        self._min_rel_inp.editingFinished.connect(self._on_profit_rel_changed)
        fl.addWidget(make_inline_group(flbl("НАДЁЖНОСТЬ ≥"), self._min_rel_inp))

        upg_seg_wrap = QFrame()
        upg_seg_wrap.setObjectName("segWrap")
        upg_seg_wrap.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        upg_seg_wrap.setToolTip("Выбор уровней заточки (можно выбрать несколько, например +0 и +15)")
        usl = QHBoxLayout(upg_seg_wrap)
        usl.setContentsMargins(2, 2, 2, 2)
        usl.setSpacing(2)
        self._upg_all_btn = QPushButton("все")
        self._upg_all_btn.setObjectName("segBtn")
        self._upg_all_btn.setCheckable(True)
        self._upg_all_btn.setMinimumWidth(36)
        self._upg_all_btn.clicked.connect(self._on_upgrade_all_clicked)
        usl.addWidget(self._upg_all_btn)
        self._upg_preset_btns: dict[int, QPushButton] = {}
        for lvl in UPGRADE_PRESET_LEVELS:
            b = QPushButton(f"+{lvl}")
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setMinimumWidth(34)
            b.clicked.connect(lambda _c=False, lv=lvl: self._on_upgrade_preset_clicked(lv))
            usl.addWidget(b)
            self._upg_preset_btns[lvl] = b
        fl.addWidget(make_inline_group(flbl("ЗАТОЧКА"), upg_seg_wrap))

        self._deals_search_inp = QLineEdit()
        self._deals_search_inp.setPlaceholderText("Поиск по лотам...")
        self._deals_search_inp.setFixedWidth(155)
        self._deals_search_inp.textChanged.connect(lambda: self._deals_search_timer.start())
        fl.addWidget(self._deals_search_inp)

        self._deals_cat_cb = QComboBox()
        self._deals_cat_cb.setMinimumWidth(130)
        self._deals_cat_cb.setMaximumWidth(165)
        self._deals_cat_cb.currentIndexChanged.connect(self._on_deals_cat_changed)
        fl.addWidget(self._deals_cat_cb)

        self._sort_cb = QComboBox()
        self._sort_cb.setMinimumWidth(115)
        self._sort_cb.addItem("Свежие ↓", ("newest", True))
        self._sort_cb.addItem("Прибыль ↓", ("profit_total", True))
        self._sort_cb.addItem("ROI % ↓", ("profit_pct", True))
        self._sort_cb.addItem("Скидка ↓", ("discount_pct", True))
        self._sort_cb.addItem("Надёжность ↓", ("reliability_score", True))
        self._sort_cb.addItem("Скоро истекает", ("end_time_str", False))
        self._sort_cb.currentIndexChanged.connect(self._on_sort_changed)
        fl.addWidget(self._sort_cb)

        self._reset_btn = QPushButton("Сброс")
        self._reset_btn.clicked.connect(self._reset_filters)
        self._reset_btn.setVisible(False)
        fl.addWidget(self._reset_btn)

        mp_lay.addWidget(fbar)

        # Horizontal splitter: Left (Feed + OrderBook) | Right (Categories & Watchlist Drawer)
        main_hsplit = QSplitter(Qt.Horizontal)
        main_hsplit.setChildrenCollapsible(False)
        mp_lay.addWidget(main_hsplit, 1)

        left_vsplit = QSplitter(Qt.Vertical)
        left_vsplit.setChildrenCollapsible(False)
        main_hsplit.addWidget(left_vsplit)

        # Feed scroll area
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.viewport().setStyleSheet("background: transparent;")
        feed_host = QWidget()
        feed_host.setStyleSheet("background: transparent;")
        self._feed_lay = QVBoxLayout(feed_host)
        self._feed_lay.setContentsMargins(18, 12, 18, 18)
        self._feed_lay.setSpacing(10)

        self._empty_lbl = QLabel(
            "⚡ Нет активных выгодных лотов\n\nНажмите «▶ Старт» в верхней панели, чтобы запустить сканер, или измените фильтры."
        )
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setStyleSheet("color: #7c879e; font-size: 13px; padding: 48px;")
        self._feed_lay.addWidget(self._empty_lbl)

        self._feat_lay = QVBoxLayout()
        self._feat_lay.setSpacing(10)
        self._feed_lay.addLayout(self._feat_lay)

        self._earlier_hdr = QLabel("РАНЕЕ")
        self._earlier_hdr.setStyleSheet("color: #545f76; font-size: 11px; font-weight: 700; letter-spacing: 1px; margin-top: 12px;")
        self._earlier_hdr.setVisible(False)
        self._feed_lay.addWidget(self._earlier_hdr)

        self._earlier_lay = QVBoxLayout()
        self._earlier_lay.setSpacing(6)
        self._feed_lay.addLayout(self._earlier_lay)

        self._feed_lay.addStretch(1)
        self._scroll.setWidget(feed_host)
        left_vsplit.addWidget(self._scroll)

        # Bottom Order Book Inspector (hidden until item selected)
        self._ob_panel = self._build_order_book_panel()
        self._ob_panel.setVisible(False)
        left_vsplit.addWidget(self._ob_panel)
        left_vsplit.setStretchFactor(0, 3)
        left_vsplit.setStretchFactor(1, 2)

        # Collapsible Side Drawer (Categories & Watchlist)
        self._side_panel = self._build_side_panel()
        self._side_panel.setVisible(False)
        main_hsplit.addWidget(self._side_panel)
        main_hsplit.setStretchFactor(0, 4)
        main_hsplit.setStretchFactor(1, 1)

        self._pages.addWidget(mon_page)

        # Market Explorer page
        self.market_page = QtMarketExplorerPage(
            config=self.config,
            catalog=self.catalog,
            api=self.api,
            cache=self.cache,
            monitor=self.monitor,
            icon_loader=self.icon_loader,
            on_status=self._set_status_safe,
            on_ensure_credentials=self._ensure_prod_credentials,
            on_toggle_watchlist=self.toggle_watchlist_item,
            on_sync_config=self._sync_config_from_ui,
            on_region_change=self._set_region,
        )
        self._pages.addWidget(self.market_page)

        # Loot Calculator page
        data_dir = self.config_path.parent
        self.loot_page = QtLootCalculatorPage(
            config=self.config,
            loot_catalog=self.loot_catalog,
            api=self.api,
            cache=self.cache,
            monitor=self.monitor,
            icon_loader=self.icon_loader,
            icons_dir=data_dir / "icons",
            vendor_cache_path=data_dir / "vendor_prices_cache.json",
            index_path=data_dir / "loot_icon_index.npz",
            on_status=self._set_status_safe,
            on_open_in_market=self.open_item_in_market,
            on_sync_config=lambda save_creds: self._save_config(save_credentials=save_creds),
        )
        self._pages.addWidget(self.loot_page)

        # Build Calculator page
        self.builds_page = QtBuildCalculatorPage(
            config=self.config,
            catalog=self.build_catalog,
            api=self.api,
            icon_loader=self.icon_loader,
            data_dir=data_dir,
            on_status=self._set_status_safe,
            on_ensure_credentials=self._ensure_prod_credentials,
            on_open_in_market=self.open_item_in_market,
        )
        self._pages.addWidget(self.builds_page)

        # Buyout Calculator & Chat Price-List page
        self.buyout_page = QtBuyoutCalculatorPage(
            config=self.config,
            catalog=self.catalog,
            api=self.api,
            cache=self.cache,
            monitor=self.monitor,
            icon_loader=self.icon_loader,
            data_dir=data_dir,
            on_status=self._set_status_safe,
            on_ensure_credentials=self._ensure_prod_credentials,
            on_open_in_market=self.open_item_in_market,
        )
        self._pages.addWidget(self.buyout_page)

        # Player Profile & Clan Viewer page
        self.player_page = QtPlayerViewerPage(
            config=self.config,
            api=self.api,
            data_dir=data_dir,
            on_status=self._set_status_safe,
            on_ensure_credentials=self._ensure_prod_credentials,
        )
        self._pages.addWidget(self.player_page)

        # 3. Footer
        footer = QFrame()
        footer.setObjectName("statusFooter")
        footer.setFixedHeight(34)
        ft_lay = QVBoxLayout(footer)
        ft_lay.setContentsMargins(14, 4, 14, 4)
        ft_lay.setSpacing(3)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        ft_lay.addWidget(self._progress)
        self._status_lbl = QLabel(
            f"Каталог загружен ({len(self.catalog.items)} торгуемых предметов). Режим: {self.config.mode.upper()}."
        )
        self._status_lbl.setStyleSheet("color: #7c879e; font-size: 11px;")
        ft_lay.addWidget(self._status_lbl)
        root.addWidget(footer)

    def _build_order_book_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panelFrame")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        top_flow_box = QWidget()
        top_flow_box.setStyleSheet("background: transparent;")
        top_flow = FlowLayout(top_flow_box, margin=0, h_spacing=8, v_spacing=4)

        self._ob_title_lbl = QLabel("Стакан")
        self._ob_title_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        top_flow.addWidget(self._ob_title_lbl)

        self._ob_copy_btn = QPushButton("📋 Копировать")
        self._ob_copy_btn.clicked.connect(self._on_copy_inspected_name)
        top_flow.addWidget(self._ob_copy_btn)

        self._ob_market_btn = QPushButton("📈 В аналитику ↗")
        self._ob_market_btn.clicked.connect(self._open_inspected_in_market)
        top_flow.addWidget(self._ob_market_btn)

        self._ob_same_tier_chk = QCheckBox("Только этот тир")
        self._ob_same_tier_chk.setChecked(True)
        self._ob_same_tier_chk.toggled.connect(self._render_order_book)
        top_flow.addWidget(self._ob_same_tier_chk)

        self._ob_refresh_btn = QPushButton("↻ Обновить")
        self._ob_refresh_btn.setObjectName("accentBtn")
        self._ob_refresh_btn.clicked.connect(self._refresh_order_book_live)
        top_flow.addWidget(self._ob_refresh_btn)

        top.addWidget(top_flow_box, 1)

        close_ob = QPushButton("✕")
        close_ob.setFixedWidth(26)
        close_ob.clicked.connect(self._close_order_book)
        top.addWidget(close_ob, 0, Qt.AlignTop)
        lay.addLayout(top)

        self._ob_stats_lbl = QLabel("")
        self._ob_stats_lbl.setWordWrap(True)
        self._ob_stats_lbl.setStyleSheet("color: #7c879e; font-family: Consolas; font-size: 11px;")
        lay.addWidget(self._ob_stats_lbl)

        self._ob_tabs = QTabWidget()
        self._ob_table = QTableWidget(0, 9)
        self._ob_table.setHorizontalHeaderLabels(["#", "Цена/шт", "Выкуп", "Шт", "Σ шт", "Глубина", "От рынка", "Вариант", "До конца"])
        self._ob_table.verticalHeader().setVisible(False)
        self._ob_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ob_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ob_table.setShowGrid(False)
        self._ob_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Stretch)
        self._ob_tabs.addTab(self._ob_table, "Стакан")

        self._ob_hist_table = QTableWidget(0, 5)
        self._ob_hist_table.setHorizontalHeaderLabels(["Цена/шт", "Сумма", "Шт", "Вариант", "Когда"])
        self._ob_hist_table.verticalHeader().setVisible(False)
        self._ob_hist_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ob_hist_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ob_hist_table.setShowGrid(False)
        self._ob_hist_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self._ob_tabs.addTab(self._ob_hist_table, "История продаж")
        lay.addWidget(self._ob_tabs, 1)
        return panel

    def _build_side_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panelFrame")
        panel.setMinimumWidth(260)
        panel.setMaximumWidth(400)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(8, 8, 8, 8)

        tabs = QTabWidget()
        lay.addWidget(tabs)

        # Categories tab
        cat_w = QWidget()
        cat_w.setStyleSheet("background: transparent;")
        cl = QVBoxLayout(cat_w)
        cl.setContentsMargins(6, 6, 6, 6)
        cl.setSpacing(6)
        btns = QHBoxLayout()
        btns.setSpacing(4)
        b_all = QPushButton("Все")
        b_all.clicked.connect(lambda: self._set_all_cats(True))
        b_none = QPushButton("Снять")
        b_none.clicked.connect(lambda: self._set_all_cats(False))
        b_dead = QPushButton("Сброс пустых")
        b_dead.clicked.connect(self._clear_dead_cache)
        btns.addWidget(b_all)
        btns.addWidget(b_none)
        btns.addStretch(1)
        btns.addWidget(b_dead)
        cl.addLayout(btns)

        self._cat_search_inp = QLineEdit()
        self._cat_search_inp.setPlaceholderText("Поиск категории или предмета...")
        self._cat_search_inp.setClearButtonEnabled(True)
        self._cat_search_inp.textChanged.connect(lambda: self._cat_search_timer.start())
        cl.addWidget(self._cat_search_inp)

        self._cat_tree = QTreeWidget()
        self._cat_tree.setObjectName("catTree")
        self._cat_tree.setHeaderHidden(True)
        self._cat_tree.setRootIsDecorated(True)
        self._cat_tree.setAnimated(True)
        self._cat_tree.setUniformRowHeights(True)
        self._cat_tree.setIndentation(16)
        self._cat_tree.setIconSize(QSize(16, 16))
        self._cat_tree.setTextElideMode(Qt.ElideRight)
        self._cat_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._cat_tree.viewport().setStyleSheet("background-color: #0a0d15;")
        self._cat_tree.itemChanged.connect(self._on_cat_tree_item_changed)
        self._cat_tree.itemExpanded.connect(self._on_cat_node_expanded)
        cl.addWidget(self._cat_tree, 1)

        self._cat_summary_lbl = QLabel()
        self._cat_summary_lbl.setStyleSheet("font-size: 11px; color: #7c879e; padding: 0 2px;")
        cl.addWidget(self._cat_summary_lbl)

        self._rebuild_category_tree(force=True)
        tabs.addTab(cat_w, "Категории")

        # Watchlist tab
        wl_w = QWidget()
        wl_w.setStyleSheet("background: transparent;")
        wl_lay = QVBoxLayout(wl_w)
        wl_lay.addWidget(QLabel("Поиск предмета:"))
        self._wl_search = QLineEdit()
        self._wl_search.setPlaceholderText("Название или ID...")
        self._wl_search.textChanged.connect(lambda: self._wl_search_timer.start())
        wl_lay.addWidget(self._wl_search)

        self._search_lb = QListWidget()
        self._search_lb.setMaximumHeight(165)
        self._search_lb.itemDoubleClicked.connect(lambda: self._inspect_selected_left_item(from_search=True))
        wl_lay.addWidget(self._search_lb)

        add_row = QHBoxLayout()
        self._target_inp = QLineEdit()
        self._target_inp.setPlaceholderText("Цель ₽/шт")
        add_row.addWidget(self._target_inp, 1)
        add_btn = QPushButton("+ Добавить")
        add_btn.setObjectName("accentBtn")
        add_btn.clicked.connect(self._add_to_watchlist)
        add_row.addWidget(add_btn)
        wl_lay.addLayout(add_row)

        wl_lay.addWidget(QLabel("Отслеживаемые (в приоритете):"))
        self._wl_lb = QListWidget()
        self._wl_lb.itemDoubleClicked.connect(lambda: self._inspect_selected_left_item(from_search=False))
        wl_lay.addWidget(self._wl_lb, 1)

        wl_btns = QHBoxLayout()
        b_ob = QPushButton("📊 Стакан")
        b_ob.clicked.connect(lambda: self._inspect_selected_left_item())
        b_del = QPushButton("Удалить")
        b_del.clicked.connect(self._remove_from_watchlist)
        wl_btns.addWidget(b_ob, 1)
        wl_btns.addWidget(b_del, 1)
        wl_lay.addLayout(wl_btns)

        tabs.addTab(wl_w, "Избранное")
        return panel

    # --- Actions & Config Sync ---

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.switch_page("monitor"))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.switch_page("market"))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.switch_page("loot"))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.switch_page("builds"))
        QShortcut(QKeySequence("Ctrl+5"), self, activated=lambda: self.switch_page("buyout"))
        QShortcut(QKeySequence("Ctrl+V"), self, activated=self._on_ctrl_v)
        QShortcut(
            QKeySequence("F5"),
            self,
            activated=self._on_f5_refresh,
        )
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)

    def _on_f5_refresh(self) -> None:
        if self._active_page == "market":
            self.market_page.refresh_selected(force_history=True)
        elif self._active_page == "buyout":
            self.buyout_page._start_fetch_prices(force_refresh=True)
        elif self._active_page == "player":
            self.player_page.refresh_current()

    def _on_ctrl_v(self) -> None:
        if self._active_page != "loot":
            return
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit)) and QApplication.clipboard().image().isNull():
            return
        self.loot_page.paste_from_clipboard()

    def _on_escape(self) -> None:
        if self._ob_panel.isVisible():
            self._close_order_book()
        elif self._side_panel.isVisible():
            self._side_panel.setVisible(False)
            self._drawer_btn.setChecked(False)

    def _open_params_menu(self) -> None:
        menu = QMenu(self)
        box = QWidget()
        box.setStyleSheet("background-color: #0e1320;")
        gl = QGridLayout(box)
        gl.setContentsMargins(10, 8, 10, 8)
        gl.setSpacing(6)

        mode_cb = QComboBox()
        mode_cb.addItems(["demo", "prod"])
        mode_cb.setCurrentText(self.config.mode)
        gl.addWidget(QLabel("Режим API:"), 0, 0)
        gl.addWidget(mode_cb, 0, 1)

        speed_cb = QComboBox()
        for k, v in SPEED_PRESETS.items():
            speed_cb.addItem(str(v["label"]), k)
        s_idx = speed_cb.findData(self.config.speed)
        speed_cb.setCurrentIndex(max(0, s_idx))
        gl.addWidget(QLabel("Скорость:"), 1, 0)
        gl.addWidget(speed_cb, 1, 1)

        comm_inp = QLineEdit(str(self.config.commission_pct))
        comm_inp.setFixedWidth(70)
        gl.addWidget(QLabel("Комиссия %:"), 2, 0)
        gl.addWidget(comm_inp, 2, 1)

        pct_inp = QLineEdit(str(self.config.min_profit_pct))
        pct_inp.setFixedWidth(70)
        gl.addWidget(QLabel("Мин. ROI %:"), 3, 0)
        gl.addWidget(pct_inp, 3, 1)

        snd_chk = QCheckBox("Звук при новых лотах")
        snd_chk.setChecked(self.config.sound_enabled)
        gl.addWidget(snd_chk, 4, 0, 1, 2)

        def _apply() -> None:
            prev_mode = self.config.mode
            self.config.mode = mode_cb.currentText()
            self.config.speed = str(speed_cb.currentData() or "auto_max")
            try:
                self.config.commission_pct = max(0.0, min(50.0, float(comm_inp.text().replace(",", "."))))
            except ValueError:
                pass
            try:
                self.config.min_profit_pct = float(pct_inp.text().replace(",", "."))
            except ValueError:
                pass
            self.config.sound_enabled = snd_chk.isChecked()
            self._save_config(save_credentials=False)
            self.monitor.update_config(self.config)
            if not self.monitor.is_running:
                self.api.configure(
                    mode=self.config.mode,
                    client_id=self.config.client_id,
                    client_secret=self.config.client_secret,
                    bearer_token=self.config.bearer_token,
                    speed=self.config.speed,
                )
            if self.config.mode != prev_mode:
                self.market_page.on_context_changed()
            self.loot_page.on_context_changed()
            self.builds_page.on_context_changed()
            self.buyout_page.on_context_changed()
            self.player_page.on_context_changed()
            self._render_deals()

        mode_cb.currentIndexChanged.connect(_apply)
        speed_cb.currentIndexChanged.connect(_apply)
        comm_inp.editingFinished.connect(_apply)
        pct_inp.editingFinished.connect(_apply)
        snd_chk.toggled.connect(_apply)

        wa = QWidgetAction(menu)
        wa.setDefaultWidget(box)
        menu.addAction(wa)
        menu.exec(self._params_btn.mapToGlobal(self._params_btn.rect().bottomLeft()))

    def _toggle_snow(self) -> None:
        self.config.snow_enabled = self._snow_btn.isChecked()
        self._snow.set_enabled(self.config.snow_enabled)
        self._save_config(save_credentials=False)
        self._render_deals()

    def _toggle_side_panel(self) -> None:
        vis = self._drawer_btn.isChecked()
        self._side_panel.setVisible(vis)
        if vis:
            self._refresh_search_results()
            self._refresh_watchlist_box()

    def _set_region(self, region: str) -> None:
        prev = self.config.region
        self.config.region = region
        self._sync_ui_from_config()
        if region != prev:
            excl = self.cache.get_excluded_ids(region=region)
            self.catalog.apply_exclusions(excl)
            self.loot_catalog.apply_exclusions(excl)
            self._refresh_category_labels()
            self._refresh_watchlist_box()
            self.market_page.on_context_changed()
            self.loot_page.on_context_changed()
            self.builds_page.on_context_changed()
            self.buyout_page.on_context_changed()
            self.player_page.on_context_changed()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)

    def _on_quality_filter_changed(self) -> None:
        allowed = [q for q in ALL_QUALITIES if self._quality_actions[q].isChecked()]
        self.config.allowed_qualities = allowed
        self.config.show_common_artefacts = 0 in allowed
        self._update_rarity_btn_text()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _update_rarity_btn_text(self) -> None:
        cnt = len(self.config.allowed_qualities)
        if cnt == len(ALL_QUALITIES):
            self._rarity_btn.setText("все ▾")
        elif cnt == 0:
            self._rarity_btn.setText("нет ▾")
        elif cnt == 1:
            self._rarity_btn.setText(f"{QUALITY_NAMES[self.config.allowed_qualities[0]]} ▾")
        else:
            self._rarity_btn.setText(f"{cnt} из 6 ▾")

    def _on_profit_rel_changed(self) -> None:
        self.config.min_profit_total = _parse_shorthand_profit(self._min_profit_inp.text())
        try:
            self.config.min_reliability = max(0, min(100, int(self._min_rel_inp.text().strip() or "0")))
        except ValueError:
            self.config.min_reliability = 0
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _sync_upgrade_buttons_from_config(self) -> None:
        is_all = self.config.allowed_upgrades is None
        self._upg_all_btn.setChecked(is_all)
        selected = set(self.config.allowed_upgrades) if self.config.allowed_upgrades is not None else set()
        for lvl, btn in self._upg_preset_btns.items():
            btn.setChecked((not is_all) and (lvl in selected))

    def _on_upgrade_all_clicked(self) -> None:
        self.config.allowed_upgrades = None
        self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
        self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
        self._sync_upgrade_buttons_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _on_upgrade_preset_clicked(self, lvl: int) -> None:
        if self.config.allowed_upgrades is None:
            selected = {lvl}
        else:
            selected = set(self.config.allowed_upgrades) & set(UPGRADE_PRESET_LEVELS)
            if lvl in selected:
                selected.discard(lvl)
            else:
                selected.add(lvl)
        if not selected:
            self.config.allowed_upgrades = None
            self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
            self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
        else:
            sorted_sel = sorted(selected)
            self.config.allowed_upgrades = sorted_sel
            self.config.min_upgrade_level = sorted_sel[0]
            self.config.max_upgrade_level = sorted_sel[-1]
        self._sync_upgrade_buttons_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _on_deals_cat_changed(self) -> None:
        data = self._deals_cat_cb.currentData()
        self._deals_cat_key = str(data) if data else "all"
        self._render_deals()

    def _on_sort_changed(self) -> None:
        data = self._sort_cb.currentData()
        if isinstance(data, tuple):
            self._sort_col, self._sort_desc = data
            self._render_deals()

    def _reset_filters(self) -> None:
        self._deals_search_inp.setText("")
        self._deals_cat_key = "all"
        self.config.allowed_qualities = list(ALL_QUALITIES)
        self.config.show_common_artefacts = True
        self.config.allowed_upgrades = None
        self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
        self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
        self.config.min_profit_total = 0.0
        self.config.min_reliability = 0
        self._sync_ui_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _sync_ui_from_config(self) -> None:
        for reg, btn in self._region_btns.items():
            btn.setChecked(reg == self.config.region)
        allowed = set(self.config.allowed_qualities)
        for q, act in self._quality_actions.items():
            act.setChecked(q in allowed)
        self._update_rarity_btn_text()
        self._min_profit_inp.setText(_fmt_shorthand_profit(self.config.min_profit_total))
        self._min_rel_inp.setText(str(self.config.min_reliability))
        self._sync_upgrade_buttons_from_config()
        self._snow_btn.setChecked(self.config.snow_enabled)

    def _sync_config_from_ui(self) -> None:
        self._on_profit_rel_changed()

    def _save_config(self, *, save_credentials: bool = False) -> None:
        self.config.save(
            self.config_path,
            credentials_path=self.credentials_path,
            save_credentials=save_credentials,
        )

    def _set_status_safe(self, msg: str) -> None:
        self._status_lbl.setText(msg)

    def switch_page(self, page_name: str) -> None:
        if page_name not in ("monitor", "market", "loot", "builds", "buyout", "player"):
            return
        self._active_page = page_name
        self._tab_monitor.setChecked(page_name == "monitor")
        self._tab_market.setChecked(page_name == "market")
        self._tab_loot.setChecked(page_name == "loot")
        self._tab_builds.setChecked(page_name == "builds")
        self._tab_buyout.setChecked(page_name == "buyout")
        self._tab_player.setChecked(page_name == "player")
        prev_idx = self._pages.currentIndex()
        if page_name == "monitor":
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(0)
            self._snow.set_paused(self._should_pause_snow())
            if self._deals_render_dirty and not self._is_window_hidden_or_minimized():
                self._deals_render_dirty = False
                self._render_deals()
        elif page_name == "market":
            self._snow.set_paused(True)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(1)
            self.market_page.set_active(True)
        elif page_name == "loot":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(2)
            self.loot_page.set_active(True)
        elif page_name == "builds":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(3)
            self.builds_page.set_active(True)
        elif page_name == "buyout":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(4)
            self.buyout_page.set_active(True)
        else:
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self._pages.setCurrentIndex(5)
            self.player_page.set_active(True)

        if self._pages.currentIndex() != prev_idx:
            self._animate_page_enter(self._pages.currentWidget())

    def _animate_page_enter(self, widget: QWidget | None) -> None:
        """Fast, gentle 120ms opacity settle on tab switch; cleans up effect immediately."""
        if widget is None or os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not self.isVisible():
            return
        prev = getattr(widget, "_page_fade_anim", None)
        if prev is not None:
            try:
                prev.stop()
            except RuntimeError:
                pass
        eff = QGraphicsOpacityEffect(widget)
        eff.setOpacity(0.84)
        widget.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", widget)
        anim.setDuration(120)
        anim.setStartValue(0.84)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _cleanup() -> None:
            try:
                if widget.graphicsEffect() is eff:
                    widget.setGraphicsEffect(None)
            except RuntimeError:
                pass

        anim.finished.connect(_cleanup)
        widget._page_fade_anim = anim  # type: ignore[attr-defined]
        anim.start(QPropertyAnimation.DeleteWhenStopped)

    def open_item_in_market(self, item_id: str, tier: tuple[int, int] | None = None) -> None:
        self.switch_page("market")
        self.market_page.open_item(item_id, tier=tier)

    def _open_inspected_in_market(self) -> None:
        if not self._inspected_item_id:
            return
        tier = self._inspected_tier if (self._inspected_tier is not None and self._ob_same_tier_chk.isChecked()) else None
        self.open_item_in_market(self._inspected_item_id, tier=tier)

    # --- Categories & Watchlist ---

    def _capture_cat_expanded_keys(self) -> set[tuple[str, ...]]:
        keys: set[tuple[str, ...]] = set()
        for cat_key, node in self._cat_nodes.items():
            if node.isExpanded():
                keys.add(("cat", cat_key))
        for (cat_key, sub_key), node in self._cat_sub_nodes.items():
            if node.isExpanded():
                keys.add(("sub", cat_key, sub_key))
        return keys

    def _restore_cat_expanded_keys(self, keys: set[tuple[str, ...]]) -> None:
        for key in keys:
            if not key:
                continue
            if key[0] == "cat" and len(key) >= 2:
                node = self._cat_nodes.get(key[1])
                if node is not None:
                    node.setExpanded(True)
            elif key[0] == "sub" and len(key) >= 3:
                node = self._cat_sub_nodes.get((key[1], key[2]))
                if node is not None:
                    node.setExpanded(True)

    @staticmethod
    def _set_subtree_check_state(node: QTreeWidgetItem, state: Qt.CheckState) -> None:
        node.setCheckState(0, state)
        for i in range(node.childCount()):
            QtMonitorWindow._set_subtree_check_state(node.child(i), state)

    @staticmethod
    def _collect_item_nodes(node: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        out: list[QTreeWidgetItem] = []
        for i in range(node.childCount()):
            ch = node.child(i)
            meta = ch.data(0, Qt.UserRole)
            if isinstance(meta, tuple) and meta and meta[0] == "item":
                out.append(ch)
            else:
                out.extend(QtMonitorWindow._collect_item_nodes(ch))
        return out

    def _refresh_cat_node_state(self, cat_key: str) -> None:
        cat_node = self._cat_nodes.get(cat_key)
        if cat_node is None:
            return
        cat_meta = cat_node.data(0, Qt.UserRole)
        cat_ru = cat_meta[2] if isinstance(cat_meta, tuple) and len(cat_meta) >= 3 else CATEGORY_RU.get(cat_key, cat_key)

        total = 0
        selected = 0
        for i in range(cat_node.childCount()):
            ch = cat_node.child(i)
            ch_meta = ch.data(0, Qt.UserRole)
            if isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "sub":
                sub_ru = ch_meta[3] if len(ch_meta) >= 4 else ""
                sub_tot = ch.childCount()
                sub_sel = sum(1 for j in range(sub_tot) if ch.child(j).checkState(0) == Qt.Checked)
                total += sub_tot
                selected += sub_sel
                if sub_tot == 0 or sub_sel == 0:
                    ch.setCheckState(0, Qt.Unchecked)
                    ch.setText(0, f"{sub_ru} ({sub_tot})")
                elif sub_sel == sub_tot:
                    ch.setCheckState(0, Qt.Checked)
                    ch.setText(0, f"{sub_ru} ({sub_tot})")
                else:
                    ch.setCheckState(0, Qt.PartiallyChecked)
                    ch.setText(0, f"{sub_ru} ({sub_sel}/{sub_tot})")
            elif isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "item":
                total += 1
                if ch.checkState(0) == Qt.Checked:
                    selected += 1

        if total == 0:
            cat_node.setText(0, f"{cat_ru} (0)")
        elif selected == 0:
            cat_node.setCheckState(0, Qt.Unchecked)
            cat_node.setText(0, f"{cat_ru} ({total})")
        elif selected == total:
            cat_node.setCheckState(0, Qt.Checked)
            cat_node.setText(0, f"{cat_ru} ({total})")
        else:
            cat_node.setCheckState(0, Qt.PartiallyChecked)
            cat_node.setText(0, f"{cat_ru} ({selected}/{total})")

    def _update_cat_summary(self) -> None:
        total = len(self._cat_item_nodes)
        selected = sum(1 for n in self._cat_item_nodes.values() if n.checkState(0) == Qt.Checked)
        self._cat_summary_lbl.setText(f"Выбрано: {selected} из {total} предм.")

    def _rebuild_category_tree(self, force: bool = False) -> None:
        with self.catalog._lock:
            sig = tuple(it.item_id for it in self.catalog.items)
        if not force and sig == self._last_cat_tree_sig:
            self._update_cat_summary()
            return
        self._last_cat_tree_sig = sig

        expanded_keys = self._capture_cat_expanded_keys()
        scroll_val = self._cat_tree.verticalScrollBar().value()

        self._updating_cat_tree = True
        self._cat_tree.setUpdatesEnabled(False)
        try:
            self._cat_tree.clear()
            self._cat_nodes.clear()
            self._cat_sub_nodes.clear()
            self._cat_item_nodes.clear()

            selected_cats = set(self.config.selected_categories)
            cat_overrides = {
                k: set(v) for k, v in self.config.category_selected_items.items()
            }

            cat_font = _get_font("Segoe UI", 12, QFont.Bold)
            sub_font = _get_font("Segoe UI", 11, QFont.DemiBold)
            sub_fg = QColor("#94a3b8")

            for cat_key, cat_ru, subgroups in self.catalog.category_tree():
                cat_node = QTreeWidgetItem(self._cat_tree)
                cat_node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                cat_node.setData(0, Qt.UserRole, ("cat", cat_key, cat_ru))
                cat_node.setFont(0, cat_font)
                self._cat_nodes[cat_key] = cat_node

                cat_active = cat_key in selected_cats
                allowed_ids = cat_overrides.get(cat_key) if cat_active else None

                if not subgroups:
                    cat_node.setCheckState(0, Qt.Checked if cat_active else Qt.Unchecked)
                    cat_node.setText(0, f"{cat_ru} (0)")
                    continue

                is_flat = len(subgroups) == 1 and subgroups[0][0] == ""
                for sub_key, sub_ru, sub_items in subgroups:
                    if is_flat:
                        parent_node = cat_node
                    else:
                        parent_node = QTreeWidgetItem(cat_node)
                        parent_node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                        parent_node.setData(0, Qt.UserRole, ("sub", cat_key, sub_key, sub_ru))
                        parent_node.setFont(0, sub_font)
                        parent_node.setForeground(0, sub_fg)
                        self._cat_sub_nodes[(cat_key, sub_key)] = parent_node

                    for it in sub_items:
                        item_node = QTreeWidgetItem(parent_node)
                        item_node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                        item_node.setData(0, Qt.UserRole, ("item", cat_key, it.item_id))
                        item_node.setText(0, it.name_ru)
                        item_node.setToolTip(
                            0,
                            f"{it.name_ru} [{it.subcategory_ru or it.category_ru}] · ID: {it.item_id}",
                        )
                        col = get_rarity_hex(it.category, it.color)
                        if col:
                            item_node.setForeground(0, QColor(col))
                        pix = self.icon_loader.get_pixmap(it.item_id, 16, fetch_if_missing=False)
                        if pix is not None:
                            item_node.setIcon(0, QIcon(pix))
                        checked = cat_active and (allowed_ids is None or it.item_id in allowed_ids)
                        item_node.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
                        self._cat_item_nodes[it.item_id] = item_node

                self._refresh_cat_node_state(cat_key)

            self._restore_cat_expanded_keys(expanded_keys)
            self._update_cat_summary()
        finally:
            self._cat_tree.setUpdatesEnabled(True)
            self._updating_cat_tree = False

        if self._cat_search_inp.text().strip():
            self._apply_cat_tree_filter()
        self._cat_tree.verticalScrollBar().setValue(scroll_val)

    def _on_cat_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._updating_cat_tree or column != 0:
            return
        meta = item.data(0, Qt.UserRole)
        if not isinstance(meta, tuple) or not meta:
            return
        kind = meta[0]
        cat_key = meta[1] if len(meta) >= 2 else ""

        self._updating_cat_tree = True
        try:
            if kind in ("cat", "sub"):
                target = Qt.Checked if item.checkState(0) != Qt.Unchecked else Qt.Unchecked
                self._set_subtree_check_state(item, target)
            if cat_key:
                self._refresh_cat_node_state(cat_key)
        finally:
            self._updating_cat_tree = False

        self._on_cats_changed()

    def _on_cat_node_expanded(self, node: QTreeWidgetItem) -> None:
        fetched = 0
        for i in range(node.childCount()):
            ch = node.child(i)
            meta = ch.data(0, Qt.UserRole)
            if not isinstance(meta, tuple) or len(meta) < 3 or meta[0] != "item":
                continue
            item_id = meta[2]
            if not ch.icon(0).isNull():
                continue
            can_fetch = fetched < 60
            pix = self.icon_loader.get_pixmap(item_id, 16, fetch_if_missing=can_fetch)
            if pix is not None:
                ch.setIcon(0, QIcon(pix))
            elif can_fetch:
                fetched += 1

    def _apply_cat_tree_filter(self) -> None:
        q = self._cat_search_inp.text().strip().lower()
        if not q:
            if self._cat_filter_active:
                self._cat_filter_active = False
                self._cat_tree.setUpdatesEnabled(False)
                try:
                    for cat_node in self._cat_nodes.values():
                        cat_node.setHidden(False)
                        cat_node.setExpanded(False)
                    for sub_node in self._cat_sub_nodes.values():
                        sub_node.setHidden(False)
                        sub_node.setExpanded(False)
                    for item_node in self._cat_item_nodes.values():
                        item_node.setHidden(False)
                    self._restore_cat_expanded_keys(self._cat_pre_search_expanded)
                    self._cat_pre_search_expanded.clear()
                finally:
                    self._cat_tree.setUpdatesEnabled(True)
            return

        if not self._cat_filter_active:
            self._cat_pre_search_expanded = self._capture_cat_expanded_keys()
            self._cat_filter_active = True

        self._cat_tree.setUpdatesEnabled(False)
        fetched_icons = 0
        try:
            for cat_key, cat_node in self._cat_nodes.items():
                cat_meta = cat_node.data(0, Qt.UserRole)
                cat_ru = (cat_meta[2] if isinstance(cat_meta, tuple) and len(cat_meta) >= 3 else "").lower()
                cat_match = q in cat_ru or q in cat_key.lower()

                any_child_visible = False
                for i in range(cat_node.childCount()):
                    ch = cat_node.child(i)
                    ch_meta = ch.data(0, Qt.UserRole)
                    if isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "sub":
                        sub_key = ch_meta[2] if len(ch_meta) >= 3 else ""
                        sub_ru = (ch_meta[3] if len(ch_meta) >= 4 else "").lower()
                        sub_match = cat_match or (q in sub_ru) or (q in sub_key.lower())
                        any_sub_item_visible = False
                        for j in range(ch.childCount()):
                            item_node = ch.child(j)
                            i_meta = item_node.data(0, Qt.UserRole)
                            item_id = i_meta[2] if isinstance(i_meta, tuple) and len(i_meta) >= 3 else ""
                            it = self.catalog.by_id.get(item_id)
                            item_match = sub_match or (
                                it is not None and item_matches_query(it, q)
                            )
                            item_node.setHidden(not item_match)
                            if item_match:
                                any_sub_item_visible = True
                                if item_node.icon(0).isNull() and fetched_icons < 40:
                                    pix = self.icon_loader.get_pixmap(item_id, 16, fetch_if_missing=True)
                                    if pix is not None:
                                        item_node.setIcon(0, QIcon(pix))
                                    else:
                                        fetched_icons += 1
                        ch.setHidden(not any_sub_item_visible)
                        if any_sub_item_visible:
                            ch.setExpanded(True)
                            any_child_visible = True
                    elif isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "item":
                        item_id = ch_meta[2] if len(ch_meta) >= 3 else ""
                        it = self.catalog.by_id.get(item_id)
                        item_match = cat_match or (
                            it is not None and item_matches_query(it, q)
                        )
                        ch.setHidden(not item_match)
                        if item_match:
                            any_child_visible = True
                            if ch.icon(0).isNull() and fetched_icons < 40:
                                pix = self.icon_loader.get_pixmap(item_id, 16, fetch_if_missing=True)
                                if pix is not None:
                                    ch.setIcon(0, QIcon(pix))
                                else:
                                    fetched_icons += 1

                if cat_node.childCount() == 0:
                    cat_node.setHidden(not cat_match)
                else:
                    cat_node.setHidden(not any_child_visible)
                    if any_child_visible:
                        cat_node.setExpanded(True)
        finally:
            self._cat_tree.setUpdatesEnabled(True)

    def _on_cats_changed(self) -> None:
        new_selected: list[str] = []
        new_overrides: dict[str, list[str]] = {}
        for cat_key in CATEGORY_ORDER:
            cat_node = self._cat_nodes.get(cat_key)
            if cat_node is None:
                continue
            item_nodes = self._collect_item_nodes(cat_node)
            if not item_nodes:
                if cat_node.checkState(0) == Qt.Checked:
                    new_selected.append(cat_key)
                    if cat_key in self.config.category_selected_items:
                        new_overrides[cat_key] = list(self.config.category_selected_items[cat_key])
                continue
            checked_ids: list[str] = []
            for n in item_nodes:
                if n.checkState(0) == Qt.Checked:
                    meta = n.data(0, Qt.UserRole)
                    if isinstance(meta, tuple) and len(meta) >= 3:
                        checked_ids.append(meta[2])
            if len(checked_ids) == len(item_nodes):
                new_selected.append(cat_key)
            elif checked_ids:
                new_selected.append(cat_key)
                new_overrides[cat_key] = checked_ids

        self.config.selected_categories = new_selected
        self.config.category_selected_items = new_overrides
        self._update_cat_summary()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)

    def _set_all_cats(self, state: bool) -> None:
        target = Qt.Checked if state else Qt.Unchecked
        self._updating_cat_tree = True
        try:
            for cat_key, cat_node in self._cat_nodes.items():
                self._set_subtree_check_state(cat_node, target)
                self._refresh_cat_node_state(cat_key)
        finally:
            self._updating_cat_tree = False
        self._on_cats_changed()

    def _clear_dead_cache(self) -> None:
        removed = self.cache.clear_dead()
        self.cache.save()
        self._status_lbl.setText(f"Кэш временно пустых предметов очищен ({removed} записей).")

    def _refresh_category_labels(self) -> None:
        self._rebuild_category_tree()
        if self._side_panel.isVisible():
            self._refresh_search_results()
        self.market_page.refresh_catalog()

    def _refresh_search_results(self) -> None:
        q = self._wl_search.text()
        self._search_results = self.catalog.search(q, limit=60)
        self._search_lb.clear()
        for it in self._search_results:
            item_w = QListWidgetItem(f"{it.name_ru} [{it.category_ru}]")
            col = get_rarity_hex(it.category, it.color)
            if col:
                item_w.setForeground(QColor(col))
            pix = self.icon_loader.get_pixmap(it.item_id, 18, fetch_if_missing=self._side_panel.isVisible())
            if pix is not None:
                item_w.setIcon(QIcon(pix))
            self._search_lb.addItem(item_w)

    def _refresh_watchlist_box(self) -> None:
        self._wl_lb.clear()
        self._watchlist_ids = list(self.config.watchlist.keys())
        for item_id in self._watchlist_ids:
            it = self.catalog.by_id.get(item_id)
            name = it.name_ru if it else item_id
            tgt = self.config.watchlist[item_id]
            suffix = f" (цель ≤ {fmt_rub(tgt)} ₽)" if tgt else " (авто-рынок)"
            item_w = QListWidgetItem(f"{name}{suffix}")
            if it is not None:
                col = get_rarity_hex(it.category, it.color)
                if col:
                    item_w.setForeground(QColor(col))
                pix = self.icon_loader.get_pixmap(it.item_id, 18)
                if pix is not None:
                    item_w.setIcon(QIcon(pix))
            self._wl_lb.addItem(item_w)

    def _add_to_watchlist(self) -> None:
        row = self._search_lb.currentRow()
        if row < 0 or row >= len(self._search_results):
            return
        item = self._search_results[row]
        ok, target = parse_target_price(self._target_inp.text())
        if not ok:
            self._status_lbl.setText("Некорректная целевая цена: введите положительное число.")
            return
        self.config.watchlist[item.item_id] = target
        self.cache.unmark_dead(item.item_id, mode=self.config.mode, region=self.config.region)
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._target_inp.setText("")
        self._refresh_watchlist_box()
        self.market_page.on_watchlist_changed()

    def _remove_from_watchlist(self) -> None:
        row = self._wl_lb.currentRow()
        if row < 0 or row >= len(self._watchlist_ids):
            return
        item_id = self._watchlist_ids[row]
        self.config.watchlist.pop(item_id, None)
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._refresh_watchlist_box()
        self.market_page.on_watchlist_changed()

    def toggle_watchlist_item(self, item_id: str) -> bool:
        if item_id in self.config.watchlist:
            self.config.watchlist.pop(item_id, None)
            added = False
        else:
            self.config.watchlist[item_id] = None
            self.cache.unmark_dead(item_id, mode=self.config.mode, region=self.config.region)
            added = True
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._refresh_watchlist_box()
        return added

    # --- Deals Feed Rendering ---

    def populate_deals(self, deals: list[DealResult], *, throttle: bool = False) -> None:
        now = time.time()
        active_keys = {d.lot_key for d in deals}
        for stale in [k for k in self._first_seen_ts if k not in active_keys]:
            del self._first_seen_ts[stale]
        for d in deals:
            if d.lot_key not in self._first_seen_ts:
                self._first_seen_ts[d.lot_key] = now
        self.deals = list(deals)
        if self._active_page != "monitor" or (throttle and self._is_window_hidden_or_minimized()):
            self._deals_render_dirty = True
            return
        if throttle and self._has_been_shown and not self.isActiveWindow():
            now_mono = time.monotonic()
            if (now_mono - self._last_deals_render_mono) < 2.0:
                self._deals_render_dirty = True
                return
        self._deals_render_dirty = False
        self._render_deals()

    def _refresh_deals_category_options(self) -> None:
        counts: dict[str, int] = {}
        for d in self.deals:
            item = self.catalog.by_id.get(d.item_id)
            cat_key = d.category or (item.category if item is not None else CATEGORY_RU_TO_KEY.get(d.category_ru, ""))
            if cat_key:
                counts[cat_key] = counts.get(cat_key, 0) + 1

        sig = (len(self.deals), tuple(counts.get(k, 0) for k in CATEGORY_ORDER), self._deals_cat_key)
        if sig == self._last_deals_cat_sig:
            return
        self._last_deals_cat_sig = sig

        self._deals_cat_cb.blockSignals(True)
        self._deals_cat_cb.clear()
        self._deals_cat_cb.addItem(f"Все категории ({len(self.deals)})", "all")
        for cat_key in CATEGORY_ORDER:
            self._deals_cat_cb.addItem(f"{CATEGORY_RU[cat_key]} ({counts.get(cat_key, 0)})", cat_key)
        idx = self._deals_cat_cb.findData(self._deals_cat_key)
        self._deals_cat_cb.setCurrentIndex(max(0, idx))
        self._deals_cat_cb.blockSignals(False)

    def _clear_layout_widgets(self, lay: QVBoxLayout) -> None:
        while lay.count():
            child = lay.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

    def _deal_recency_ts(self, deal: DealResult) -> float:
        if deal.start_time_iso:
            dt = _parse_iso_dt(deal.start_time_iso)
            if dt is not None:
                return dt.timestamp()
        return self._first_seen_ts.get(deal.lot_key, 0.0)

    def _on_freshness_tick(self) -> None:
        if not self.deals:
            return
        kept: list[DealResult] = []
        removed_any = False
        for d in self.deals:
            if d.end_time_iso:
                new_str = format_remaining_time(d.end_time_iso)
                if new_str == "истёк":
                    removed_any = True
                    continue
                if new_str != d.end_time_str:
                    d.end_time_str = new_str
            kept.append(d)
        if removed_any:
            self.deals = kept
            if self._active_page != "monitor" or self._is_window_hidden_or_minimized():
                self._deals_render_dirty = True
            else:
                self._render_deals()
        elif (
            self._active_page == "monitor"
            and self._deal_widgets
            and not self._is_window_hidden_or_minimized()
        ):
            for w in self._deal_widgets:
                w.update()

    def _render_deals(self) -> None:
        self._last_deals_render_mono = time.monotonic()
        self._refresh_deals_category_options()
        if self._sort_col == "newest":
            sorted_all = sorted(
                self.deals,
                key=lambda d: (
                    self._first_seen_ts.get(d.lot_key, 0.0),
                    self._deal_recency_ts(d),
                    d.profit_total,
                ),
                reverse=True,
            )
        else:
            sorted_all = sort_deals(self.deals, self._sort_col, self._sort_desc)
        q = self._deals_search_inp.text().strip()
        allowed_q = list(self.config.allowed_qualities)
        min_upg = self.config.min_upgrade_level
        max_upg = self.config.max_upgrade_level
        allowed_u = list(self.config.allowed_upgrades) if self.config.allowed_upgrades is not None else None

        filtered = filter_deals(
            sorted_all,
            query=q,
            category=self._deals_cat_key,
            allowed_qualities=allowed_q,
            min_upgrade=min_upg,
            max_upgrade=max_upg,
            allowed_upgrades=allowed_u,
            catalog_by_id=self.catalog.by_id,
        )
        self._visible_deals = [
            d
            for d in filtered
            if d.profit_total >= self.config.min_profit_total
            and d.reliability_score >= self.config.min_reliability
        ]

        has_filters = (
            bool(q)
            or self._deals_cat_key != "all"
            or len(allowed_q) < len(ALL_QUALITIES)
            or allowed_u is not None
            or min_upg > MIN_UPGRADE_LEVEL
            or max_upg < MAX_UPGRADE_LEVEL
            or self.config.min_profit_total > 0
            or self.config.min_reliability > 0
        )
        self._reset_btn.setVisible(has_filters)
        self._filter_bar.updateGeometry()

        vp_w = self._scroll.viewport().width()
        feed_w = (vp_w - 36) if vp_w > 100 else None

        self._scroll.setUpdatesEnabled(False)
        try:
            self._clear_layout_widgets(self._feat_lay)
            self._clear_layout_widgets(self._earlier_lay)
            self._deal_widgets.clear()

            if not self._visible_deals:
                self._empty_lbl.setVisible(True)
                self._earlier_hdr.setVisible(False)
                return

            self._empty_lbl.setVisible(False)
            now = time.time()
            fresh_candidates = [
                d
                for d in self._visible_deals
                if (now - self._deal_recency_ts(d)) <= 900.0
                or (now - self._first_seen_ts.get(d.lot_key, now)) <= 180.0
            ]
            fresh_candidates.sort(
                key=lambda d: (
                    self._first_seen_ts.get(d.lot_key, 0.0),
                    self._deal_recency_ts(d),
                    d.profit_total,
                ),
                reverse=True,
            )
            featured = fresh_candidates[:6] if fresh_candidates else self._visible_deals[: min(5, len(self._visible_deals))]

            feat_keys = {d.lot_key for d in featured}
            earlier = [d for d in self._visible_deals if d.lot_key not in feat_keys]

            for d in featured:
                w = DealCardWidget(
                    d,
                    self.catalog.by_id.get(d.item_id),
                    self.icon_loader,
                    commission_pct=self.config.commission_pct,
                    first_seen_ts=self._first_seen_ts.get(d.lot_key, now),
                    snow_enabled=self.config.snow_enabled,
                    selected=(d.lot_key == self._inspected_lot_key),
                    initial_width=feed_w,
                )
                self._connect_deal_widget(w)
                self._feat_lay.addWidget(w)
                self._deal_widgets.append(w)

            if earlier:
                self._earlier_hdr.setText(f"РАНЕЕ · {len(earlier)}")
                self._earlier_hdr.setVisible(True)
                for d in earlier:
                    w = EarlierDealRowWidget(
                        d,
                        self.catalog.by_id.get(d.item_id),
                        self.icon_loader,
                        commission_pct=self.config.commission_pct,
                        first_seen_ts=self._first_seen_ts.get(d.lot_key, now),
                        snow_enabled=self.config.snow_enabled,
                        selected=(d.lot_key == self._inspected_lot_key),
                        initial_width=feed_w,
                    )
                    self._connect_deal_widget(w)
                    self._earlier_lay.addWidget(w)
                    self._deal_widgets.append(w)
            else:
                self._earlier_hdr.setVisible(False)
        finally:
            self._scroll.setUpdatesEnabled(True)

    def _connect_deal_widget(self, w: _BaseDealItemWidget) -> None:
        w.clicked.connect(self._on_deal_clicked)
        w.double_clicked.connect(self._on_deal_double_clicked)

    def _on_icon_ready(self, item_id: str) -> None:
        for w in self._deal_widgets:
            w.on_icon_ready(item_id)
        node = self._cat_item_nodes.get(item_id)
        if node is not None:
            pix = self.icon_loader.get_pixmap(item_id, 16, fetch_if_missing=False)
            if pix is not None:
                node.setIcon(0, QIcon(pix))

    def _update_deal_selection(self) -> None:
        for w in self._deal_widgets:
            want = w.deal.lot_key == self._inspected_lot_key
            if w.selected != want:
                w.selected = want
                w.update()

    def _on_deal_clicked(self, deal: DealResult) -> None:
        self._inspected_item_id = deal.item_id
        self._inspected_item_name = deal.item_name
        self._inspected_tier = deal.tier
        self._inspected_lot_key = deal.lot_key
        self._inspected_market_unit = deal.market_unit
        self._inspected_market_source = deal.market_source
        self._inspected_from_deal = True
        self._ob_same_tier_chk.setEnabled(True)
        self._ob_panel.setVisible(True)
        self._render_order_book()
        self._update_deal_selection()

    def _on_deal_double_clicked(self, deal: DealResult) -> None:
        QApplication.clipboard().setText(deal.item_name)
        self._status_lbl.setText(f"Скопировано в буфер обмена: {deal.item_name}")

    # --- Order Book Inspector ---

    def _close_order_book(self) -> None:
        self._ob_panel.setVisible(False)
        self._inspected_lot_key = None
        self._update_deal_selection()

    def _inspect_selected_left_item(self, from_search: bool | None = None) -> None:
        if from_search is not False:
            row_s = self._search_lb.currentRow()
            if 0 <= row_s < len(self._search_results) and (from_search is True or self._wl_lb.currentRow() < 0):
                self._inspect_item(self._search_results[row_s])
                return
        row_w = self._wl_lb.currentRow()
        if 0 <= row_w < len(self._watchlist_ids):
            it = self.catalog.by_id.get(self._watchlist_ids[row_w])
            if it is not None:
                self._inspect_item(it)

    def _inspect_item(self, item: ItemInfo, force_fetch: bool = False) -> None:
        self._inspected_item_id = item.item_id
        self._inspected_item_name = item.name_ru
        self._inspected_tier = None
        self._inspected_lot_key = None
        self._inspected_from_deal = False
        tgt = self.config.watchlist.get(item.item_id)
        if tgt is not None and tgt > 0:
            self._inspected_market_unit = float(tgt)
            self._inspected_market_source = "цель"
        else:
            self._inspected_market_unit = None
            self._inspected_market_source = ""
        self._ob_same_tier_chk.setEnabled(False)
        self._ob_panel.setVisible(True)

        cached = self.monitor.get_cached_lots(self.config.mode, self.config.region, item.item_id)
        self._render_order_book()
        if force_fetch or cached is None or (time.time() - cached[0] > 30.0):
            self._refresh_order_book_live()

    def _refresh_order_book_live(self) -> None:
        if not self._inspected_item_id or not self._ensure_prod_credentials():
            return
        if not self.monitor.is_running:
            self.api.configure(
                mode=self.config.mode,
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                bearer_token=self.config.bearer_token,
                speed=self.config.speed,
            )
        self._ob_req_seq += 1
        req_seq = self._ob_req_seq
        item_id = self._inspected_item_id
        cfg_snap = self.config.snapshot()
        self._ob_refresh_btn.setEnabled(False)
        self._ob_stats_lbl.setText("Загрузка актуального стакана...")

        def _w() -> None:
            err = None
            try:
                self.monitor.fetch_item_snapshot(
                    item_id,
                    cfg_snap,
                    max_lots=400,
                    stop_event=self._ob_stop_event,
                    fetch_history_if_missing=True,
                )
            except Exception as exc:
                err = str(exc)
            self._ob_fetch_done.emit(req_seq, err)

        threading.Thread(target=_w, daemon=True).start()

    def _on_ob_fetch_done(self, req_seq: int, err: object) -> None:
        if req_seq != self._ob_req_seq:
            return
        self._ob_refresh_btn.setEnabled(True)
        if err is not None:
            self._ob_stats_lbl.setText(f"Ошибка загрузки стакана: {err}")
        else:
            self._render_order_book()

    def _render_order_book(self) -> None:
        self._ob_table.setRowCount(0)
        self._ob_hist_table.setRowCount(0)
        item_id = self._inspected_item_id
        if not item_id:
            return
        item = self.catalog.by_id.get(item_id)
        cached = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        prices = self.cache.get_history_any_age(item_id, mode=self.config.mode, region=self.config.region)

        only_tier = self._inspected_tier if (self._inspected_tier is not None and self._ob_same_tier_chk.isChecked()) else None
        tier_label = ""
        if only_tier is not None:
            is_art = item is not None and item.category == "artefact"
            if is_art or only_tier != (0, 0):
                tier_label = f" [{format_tier_label(only_tier, is_artefact=is_art)}]"

        title_fg = "#eef2f9"
        if item is not None:
            if item.category == "artefact":
                if only_tier is not None:
                    title_fg = get_rarity_hex("artefact", item.color, qlt=only_tier[0]) or "#eef2f9"
            else:
                title_fg = get_rarity_hex(item.category, item.color) or "#eef2f9"
        self._ob_title_lbl.setText(f"Стакан: {self._inspected_item_name}{tier_label}")
        self._ob_title_lbl.setStyleSheet(f"font-weight: 700; font-size: 13px; color: {title_fg};")

        shown_hist = [p for p in prices if _tier_key(p.get("additional")) == only_tier][:100] if only_tier is not None else prices[:100]
        self._ob_hist_table.setUpdatesEnabled(False)
        try:
            self._ob_hist_table.setRowCount(len(shown_hist))
            for idx, entry in enumerate(shown_hist):
                amt = max(1, int(entry.get("amount") or 1))
                pr = int(entry.get("price") or 0)
                unit = pr / amt
                var = format_item_variant("", entry.get("additional")).strip() or "—"
                ago = format_time_ago(entry.get("time"))
                row_cells = [
                    QTableWidgetItem(fmt_rub(unit)),
                    QTableWidgetItem(f"{fmt_rub(pr)} ₽"),
                    QTableWidgetItem(str(amt)),
                    QTableWidgetItem(var),
                    QTableWidgetItem(ago),
                ]
                row_cells[0].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                row_cells[1].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                row_cells[2].setTextAlignment(Qt.AlignCenter)
                row_cells[4].setTextAlignment(Qt.AlignCenter)
                for c_i, cell in enumerate(row_cells):
                    self._ob_hist_table.setItem(idx, c_i, cell)
        finally:
            self._ob_hist_table.setUpdatesEnabled(True)
        self._ob_tabs.setTabText(1, f"История продаж ({len(shown_hist)})")

        if cached is None:
            self._inspected_lots_ts = 0.0
            self._ob_tabs.setTabText(0, "Стакан (0)")
            self._ob_stats_lbl.setText("Нет данных стакана в кэше — нажмите «↻ Обновить» для загрузки.")
            return

        ts, total_lots, lots = cached
        self._inspected_lots_ts = ts
        entries, summary = build_order_book(
            item_id=item_id,
            lots=lots,
            total_lots=total_lots,
            only_tier=only_tier,
            selected_lot_key=self._inspected_lot_key,
            market_unit=self._inspected_market_unit,
            market_source=self._inspected_market_source,
            history_prices=prices,
            commission_pct=self.config.commission_pct,
        )
        self._ob_table.setUpdatesEnabled(False)
        try:
            self._ob_table.setRowCount(len(entries))
            for r_i, e in enumerate(entries):
                diff_str = f"{e.diff_market_pct:+.1f}%" if e.diff_market_pct is not None else "—"
                row_cells = [
                    QTableWidgetItem(f"▶ {e.rank}" if e.is_selected else str(e.rank)),
                    QTableWidgetItem(fmt_rub(e.unit_buyout)),
                    QTableWidgetItem(f"{fmt_rub(e.buyout_price)} ₽"),
                    QTableWidgetItem(str(e.amount)),
                    QTableWidgetItem(str(e.cum_amount)),
                    QTableWidgetItem(format_depth_bar(e.depth_ratio)),
                    QTableWidgetItem(diff_str),
                    QTableWidgetItem(e.variant_str or "—"),
                    QTableWidgetItem(e.end_time_str),
                ]
                for c_i, cell in enumerate(row_cells):
                    if c_i in (0, 3, 4, 5, 8):
                        cell.setTextAlignment(Qt.AlignCenter)
                    elif c_i in (1, 2, 6):
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if e.is_selected:
                        cell.setBackground(QColor("#14532d"))
                    self._ob_table.setItem(r_i, c_i, cell)
        finally:
            self._ob_table.setUpdatesEnabled(True)

        self._ob_tabs.setTabText(0, f"Стакан ({summary.shown_lots})")
        parts = [f"Лотов: {summary.shown_lots} ({summary.shown_units} шт)"]
        if summary.min_unit is not None:
            parts.append(f"Мин: {fmt_rub(summary.min_unit)}")
        if summary.market_unit is not None:
            src = f" ({summary.market_source})" if summary.market_source else ""
            parts.append(f"Рынок: {fmt_rub(summary.market_unit)}{src}")

        total_24h, by_tier_24h, is_capped, _ = compute_sales_24h(prices)
        sales_txt = format_sales_24h(
            total_24h,
            by_tier_24h.get(only_tier, 0) if only_tier is not None else None,
            is_tiered=(only_tier is not None),
            capped=is_capped,
        )
        parts.append(f"Продаж/24ч: {sales_txt}")
        parts.append(f"Обновлено: {datetime.fromtimestamp(ts).strftime('%H:%M:%S')}")
        self._ob_stats_lbl.setText(" | ".join(parts))

    def _on_copy_inspected_name(self) -> None:
        if self._inspected_item_name:
            QApplication.clipboard().setText(self._inspected_item_name)
            self._status_lbl.setText(f"Скопировано в буфер обмена: {self._inspected_item_name}")

    # --- Monitor Controls, API, Updates & Event Polling ---

    def _ensure_prod_credentials(self) -> bool:
        if self.config.mode != "prod":
            return True
        if self.config.bearer_token or (self.config.client_id and self.config.client_secret):
            return True
        self._open_api_dialog()
        return bool(self.config.bearer_token or (self.config.client_id and self.config.client_secret))

    def _open_api_dialog(self) -> None:
        def _on_save() -> None:
            self._save_config(save_credentials=True)
            self.monitor.update_config(self.config)

        dlg = QtApiSettingsDialog(self, self.config, self.api, _on_save)
        dlg.exec()

    def _start_silent_update_check(self) -> None:
        def _w() -> None:
            try:
                res = check_for_updates(APP_VERSION)
                self._silent_update_signal.emit(res)
            except Exception:
                pass

        threading.Thread(target=_w, daemon=True).start()

    def _on_update_check_result(self, result: object) -> None:
        if not isinstance(result, UpdateCheckResult):
            return
        self._update_check_result = result
        if result.has_update and result.latest is not None:
            self._update_btn.setText(f"⬆ v{result.latest.version}")
            self._update_btn.setObjectName("accentBtn")
            self._update_btn.style().unpolish(self._update_btn)
            self._update_btn.style().polish(self._update_btn)
        else:
            self._update_btn.setText(f"v{APP_VERSION}")

    def _open_update_dialog(self) -> None:
        dlg = QtUpdateDialog(
            self,
            initial_result=self._update_check_result,
            on_result=self._on_update_check_result,
            on_restart_requested=self._restart_for_update,
        )
        dlg.exec()

    def _toggle_monitor(self) -> None:
        if self.monitor.is_running:
            self.monitor.stop()
            self._start_btn.setText("Остановка...")
            return
        self._sync_config_from_ui()
        if not self._ensure_prod_credentials():
            return
        self._start_btn.setText("⏹ Стоп")
        self._start_btn.setProperty("running", "true")
        self._start_btn.style().unpolish(self._start_btn)
        self._start_btn.style().polish(self._start_btn)
        self.monitor.start(self.config)
        self._sync_poll_timer_interval()

    def _apply_progress_ui(self, latest_progress: tuple) -> None:
        self._last_progress_render_mono = time.monotonic()
        checked, total, skipped, found, rps, cur_name, rem, lim = latest_progress[1:9]
        cd = float(latest_progress[9]) if len(latest_progress) > 9 else 0.0
        self._progress.setValue(int((checked / max(1, total)) * 100.0))
        rl_txt = f" | Лимит: {rem}/{lim}" if rem is not None and lim is not None else ""
        if cd >= 0.5:
            self._status_lbl.setText(
                f"Проверено {checked}/{total} | Пауза лимита {cd:.0f}с{rl_txt} | Найдено: {found} | {cur_name}"
            )
        else:
            self._status_lbl.setText(
                f"Проверено {checked}/{total} (пустых: {skipped}) | ~{rps:.1f} запр/с{rl_txt} | Найдено: {found} | {cur_name}"
            )

    def _poll_events(self) -> None:
        cat_dirty = False
        stopped_seen = False
        latest_progress = None
        latest_deals = None
        total_new_deals = 0

        try:
            while True:
                ev = self.event_queue.get_nowait()
                kind = ev[0]
                if kind == "progress":
                    latest_progress = ev
                elif kind == "deals_update":
                    latest_deals = ev[1]
                    total_new_deals += int(ev[2])
                elif kind == "catalog_updated":
                    cat_dirty = True
                elif kind == "status":
                    self._status_lbl.setText(str(ev[1]))
                elif kind == "error":
                    self._status_lbl.setText(f"Ошибка: {ev[1]}")
                    QMessageBox.critical(self, "Ошибка API", str(ev[1]))
                elif kind == "stopped":
                    stopped_seen = True
                    self._start_btn.setText("▶ Старт")
                    self._start_btn.setProperty("running", "false")
                    self._start_btn.style().unpolish(self._start_btn)
                    self._start_btn.style().polish(self._start_btn)
                    self._sync_poll_timer_interval()
        except queue.Empty:
            pass

        if latest_deals is not None:
            self.populate_deals(latest_deals, throttle=True)
            if total_new_deals > 0 and self.config.sound_enabled and winsound is not None:
                try:
                    winsound.MessageBeep(winsound.MB_OK)
                except Exception:
                    pass
        elif (
            self._deals_render_dirty
            and self._active_page == "monitor"
            and not self._is_window_hidden_or_minimized()
            and (self.isActiveWindow() or (time.monotonic() - self._last_deals_render_mono) >= 2.0)
        ):
            self._deals_render_dirty = False
            self._render_deals()

        if latest_progress is not None:
            if self._is_window_hidden_or_minimized():
                self._pending_progress = latest_progress
            elif self.isActiveWindow() or (time.monotonic() - self._last_progress_render_mono) >= 0.5:
                self._pending_progress = None
                self._apply_progress_ui(latest_progress)
            else:
                self._pending_progress = latest_progress

        if cat_dirty:
            self._cat_refresh_pending = True
        if self._cat_refresh_pending:
            now_mono = time.monotonic()
            if stopped_seen or (now_mono - self._last_cat_refresh_mono >= 1.0):
                self._cat_refresh_pending = False
                self._last_cat_refresh_mono = now_mono
                self._refresh_category_labels()

    def _shutdown_before_exit(self) -> None:
        if self._did_shutdown:
            return
        self._did_shutdown = True
        self._poll_timer.stop()
        self._freshness_timer.stop()
        self._ob_stop_event.set()
        self.market_page.shutdown()
        self.loot_page.shutdown()
        self.builds_page.shutdown()
        self.buyout_page.shutdown()
        self.player_page.shutdown()
        self.icon_loader.shutdown()
        self._sync_config_from_ui()
        self.monitor.stop()
        if hasattr(self.api, "close"):
            self.api.close()
        self.cache.save()

    def _restart_for_update(self) -> None:
        self._shutdown_before_exit()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()
        if is_frozen_exe():
            os._exit(0)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._shutdown_before_exit()
        super().closeEvent(event)


def launch_qt_app(
    config: MonitorConfig,
    config_path: str | Path,
    catalog: ItemCatalog,
    api: StalzoneApiClient,
    cache: DiskCache,
    *,
    credentials_path: str | Path | None = None,
    check_updates_on_start: bool = True,
    smoke_test: bool = False,
    sample_deals: list[DealResult] | None = None,
    screenshot_path: str | Path | None = None,
) -> None:
    """Launch the native PySide6 desktop UI."""
    app = QApplication.instance() or QApplication(sys.argv)
    _apply_dark_palette(app)
    win = QtMonitorWindow(
        config,
        config_path,
        catalog,
        api,
        cache,
        credentials_path=credentials_path,
        check_updates_on_start=check_updates_on_start and not smoke_test,
    )
    if sample_deals:
        win.populate_deals(sample_deals)
    win.show()

    if smoke_test:
        def _finish_smoke() -> None:
            if screenshot_path is not None:
                Path(screenshot_path).parent.mkdir(parents=True, exist_ok=True)
                win.grab().save(str(screenshot_path))
            win.close()
            app.quit()

        delay_ms = 2200 if screenshot_path is not None else 500
        QTimer.singleShot(delay_ms, _finish_smoke)

    app.exec()
