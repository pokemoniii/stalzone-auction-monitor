"""Native PySide6 desktop GUI for STALZONE Auction Monitor matching the reference design."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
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

from PySide6.QtCore import (
    QAbstractListModel,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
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
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
    QStyleOptionViewItem,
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
from sound_engine import SOUND_PRESETS, deal_sound_tier, play_deal_sound
from ui_helpers import (
    CATEGORY_RU_TO_KEY,
    UI_ANIM_MS,
    UI_COLORS,
    AnimatedProgressBar,
    AnimatedStackedWidget,
    EmptyStateCard,
    InfoBanner,
    MetricPill,
    PresetPillBar,
    StatusPulseDot,
    apply_app_theme,
    apply_dark_palette,
    build_shared_qss,
    fade_in_widget,
    filter_deals,
    fmt_rub,
    format_rich_tooltip,
    get_cached_font,
    make_pill_style,
    open_theme_dialog,
    parse_target_price,
    reliability_badge_info,
    resolve_app_icon_path,
    show_toast,
    sort_deals,
)
from icon_loader import ItemIconLoader, make_fallback_pixmap
from build_catalog import BuildCatalog
from loot_catalog import LootCatalog
from monitor import AuctionMonitor, MonitorConfig
from qt_builds import QtBuildCalculatorPage
from qt_buyout import QtBuyoutCalculatorPage
from qt_loot import QtLootCalculatorPage
from qt_market import FlowLayout, QtMarketExplorerPage


def _make_inline_group(*widgets: QWidget, spacing: int = 6) -> QWidget:
    """Group related label/input widgets without overriding descendant QSS backgrounds."""
    box = QWidget()
    box.setObjectName("inlineGroup")
    box.setStyleSheet("QWidget#inlineGroup { background: transparent; }")
    box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return box
from qt_hideout import QtHideoutCraftPage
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
    "DEFAULT": {"border": "#687590", "glow": "#232a3a", "text": "#bcc6db"},
    "RANK_NEWBIE": {"border": "#56c596", "glow": "#19332b", "text": "#78dba9"},
    "RANK_STALKER": {"border": "#7aa2f7", "glow": "#1c2842", "text": "#9dbbfa"},
    "RANK_VETERAN": {"border": "#d484b5", "glow": "#331f30", "text": "#e6a3cb"},
    "RANK_MASTER": {"border": "#e06c75", "glow": "#381e24", "text": "#f09098"},
    "RANK_LEGEND": {"border": "#e5a96b", "glow": "#362a1c", "text": "#f3c591"},
}

_ROLL_RE = re.compile(r"ролл\s+(\d+)%")


def _get_font(family: str, size: int, weight: int = QFont.Normal) -> QFont:
    return get_cached_font(family, size, int(weight))


APP_QSS = build_shared_qss()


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
    apply_dark_palette(app)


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
        self._timer.setInterval(100)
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
        win = self.window()
        if win is not None and win.isMinimized():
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
        p.setPen(Qt.NoPen)
        for f in self._flakes:
            p.setBrush(f[5])
            p.drawEllipse(QPointF(f[0], f[1]), f[2], f[2])
        p.end()


def _build_deal_tooltip_html(deal: DealResult, commission_pct: float) -> str:
    net_sell = deal.market_unit * (1.0 - commission_pct / 100.0)
    _rel_txt, _rel_col, rel_desc = reliability_badge_info(deal.reliability_score, deal.reliability_label)
    lines = [
        f"Купить: {fmt_rub(deal.unit_buyout)} ₽/шт" + (f" (лот {deal.amount} шт = {fmt_rub(deal.buyout_price)} ₽)" if deal.amount > 1 else ""),
        f"Продать по рынку: ~{fmt_rub(deal.market_unit)} ₽ (на руки ~{fmt_rub(net_sell)} ₽ после {commission_pct:.0f}% комиссии)",
        f"Чистая прибыль: +{fmt_rub(deal.profit_total)} ₽ (доход {deal.profit_pct:.1f}%, скидка -{max(0.0, deal.discount_pct):.1f}%)",
        f"Надёжность ({deal.reliability_score}/100): {rel_desc}",
    ]
    second_ask = getattr(deal, "second_ask_unit", None)
    spread_pct = getattr(deal, "spread_to_second_pct", None)
    if isinstance(second_ask, (int, float)) and second_ask > 0:
        sp_txt = f" (запас +{float(spread_pct):.1f}%)" if isinstance(spread_pct, (int, float)) else ""
        lines.append(f"2-й лот в стакане: {fmt_rub(float(second_ask))} ₽/шт{sp_txt}")
    extra_reason = getattr(deal, "deal_reason", "") or getattr(deal, "confidence_reason", "")
    if extra_reason:
        lines.append(f"Вывод сканера: {extra_reason}")
    return format_rich_tooltip(
        deal.display_name or deal.item_name,
        "\n".join(lines),
        "Клик — открыть стакан цен и историю · Двойной клик — скопировать название",
    )


def _paint_deal_card(
    p: QPainter,
    w: float,
    h: float,
    *,
    deal: DealResult,
    palette_cfg: dict,
    cat_short: str,
    rarity_name: str,
    roll_txt: str,
    recency_ts: float,
    pix: QPixmap,
    commission_pct: float,
    snow_enabled: bool,
    selected: bool,
    hover_t: float,
    stacked: bool,
    end_time_str: str | None = None,
) -> None:
    rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

    t = 1.0 if selected else hover_t
    if selected or hover_t > 0.05:
        border_col = QColor(palette_cfg["border"])
        border_col.setAlpha(int(120 + 100 * t))
    else:
        border_col = QColor("#2c3448")

    bg_col = QColor("#242b3c") if selected else (QColor("#222838") if hover_t > 0.4 else QColor("#1d2331"))
    p.setPen(QPen(border_col, 1.5 if selected else 1.0))
    p.setBrush(bg_col)
    p.drawRoundedRect(rect, 14.0, 14.0)

    # Wavy snow cap along top edge
    if snow_enabled:
        clip = QPainterPath()
        clip.addRoundedRect(rect, 14.0, 14.0)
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
        p.setBrush(QColor(241, 245, 249, 215))
        p.drawPath(snow)
        p.restore()

    if not stacked:
        icon_box = QRectF(16.0, (h - 52.0) / 2.0, 52.0, 52.0)
        right_end = w - 16.0
        col_profit = QRectF(right_end - 134.0, (h - 58.0) / 2.0, 134.0, 58.0)
        col_disc = QRectF(col_profit.left() - 102.0, 16.0, 88.0, h - 32.0)
        col_sell = QRectF(col_disc.left() - 136.0, 16.0, 126.0, h - 32.0)
        col_price = QRectF(col_sell.left() - 114.0, 16.0, 104.0, h - 32.0)
        div_x = col_price.left() - 14.0
        p.setPen(QPen(QColor(241, 243, 248, 18), 1.0))
        p.drawLine(QPointF(div_x, 16.0), QPointF(div_x, h - 16.0))
        id_left = 82.0
        id_right = max(id_left, div_x - 14.0)
        y_top = 18.0
        y_bot = 50.0
        metric_cols = (
            (col_price, Qt.AlignRight),
            (col_sell, Qt.AlignRight),
            (col_disc, Qt.AlignRight),
            (col_profit, Qt.AlignCenter),
        )
    else:
        icon_box = QRectF(14.0, 12.0, 48.0, 48.0)
        id_left = 74.0
        id_right = max(id_left, w - 14.0)
        y_top = 14.0
        y_bot = 44.0

        p.setPen(QPen(QColor(241, 243, 248, 16), 1.0))
        p.drawLine(QPointF(14.0, 72.0), QPointF(w - 14.0, 72.0))

        avail_w = max(200.0, w - 28.0)
        gap = 10.0
        u_w = avail_w - 3.0 * gap
        w_price = 0.22 * u_w
        w_sell = 0.27 * u_w
        w_disc = 0.21 * u_w
        w_profit = 0.30 * u_w
        m_y = 76.0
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
            (col_profit, Qt.AlignCenter),
        )

    # Left specimen icon plinth with soft radial rarity glow behind the item sprite
    p.save()
    plinth_clip = QPainterPath()
    plinth_clip.addRoundedRect(icon_box, 12.0, 12.0)
    p.setClipPath(plinth_clip)
    p.fillRect(icon_box, QColor("#11151f"))
    rad = QRadialGradient(icon_box.center(), icon_box.width() * 0.62)
    aura = QColor(palette_cfg["border"])
    aura.setAlpha(int(68 + 42 * t))
    rad.setColorAt(0.0, aura)
    aura_out = QColor(palette_cfg["border"])
    aura_out.setAlpha(0)
    rad.setColorAt(1.0, aura_out)
    p.fillRect(icon_box, rad)
    p.restore()

    ring_col = QColor(palette_cfg["border"])
    ring_col.setAlpha(165 if selected else int(95 + 55 * hover_t))
    p.setPen(QPen(ring_col, 1.15))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(icon_box, 12.0, 12.0)
    px_x = icon_box.x() + (icon_box.width() - pix.width()) / 2.0
    px_y = icon_box.y() + (icon_box.height() - pix.height()) / 2.0
    p.drawPixmap(QPointF(px_x, px_y), pix)

    id_avail = max(0.0, id_right - id_left)

    badges: list[tuple[str, float, str, int]] = []
    if deal.tier[1] > 0:
        upg_txt = f"+{deal.tier[1]}"
        p.setFont(_get_font("Consolas", 10, QFont.Bold))
        badges.append(("upg", p.fontMetrics().horizontalAdvance(upg_txt) + 4.0, upg_txt, 1))
    if deal.amount > 1:
        amt_txt = f"×{deal.amount}"
        p.setFont(_get_font("Consolas", 9, QFont.Bold))
        badges.append(("amt", p.fontMetrics().horizontalAdvance(amt_txt) + 10.0, amt_txt, 4))
    if roll_txt:
        p.setFont(_get_font("Consolas", 9, QFont.Bold))
        badges.append(("roll", p.fontMetrics().horizontalAdvance(roll_txt) + 10.0, roll_txt, 5))
    badges.append(("new", 48.0, "НОВОЕ", 2))
    if deal.is_watchlist:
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
    name_txt = fm_name.elidedText(deal.item_name, Qt.ElideRight, int(max_name_w))
    name_w = fm_name.horizontalAdvance(name_txt)
    p.setPen(QColor("#f1f3f8"))
    p.drawText(QRectF(x_cur, y_top, name_w + 4.0, 22.0), Qt.AlignLeft | Qt.AlignVCenter, name_txt)
    x_cur += name_w + 8.0

    for kind, bw, txt, _prio in badges:
        if kind not in kept_kinds or x_cur + bw > id_right:
            continue
        if kind == "upg":
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            upg_w = max(bw + 6.0, 28.0)
            p.setPen(QPen(QColor(86, 197, 150, 85), 1))
            p.setBrush(QColor(86, 197, 150, 28))
            p.drawRoundedRect(QRectF(x_cur, y_top + 2, upg_w, 18), 6, 6)
            p.setPen(QColor("#78dba9"))
            p.drawText(QRectF(x_cur, y_top + 2, upg_w, 18), Qt.AlignCenter, txt)
            x_cur += upg_w + 6.0
        elif kind == "amt":
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(241, 243, 248, 20))
            p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 6, 6)
            p.setPen(QColor("#a5b0c7"))
            p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
            x_cur += bw + 6.0
        elif kind == "roll":
            p.setFont(_get_font("Consolas", 9, QFont.Bold))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(241, 243, 248, 18))
            p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 6, 6)
            p.setPen(QColor("#a5b0c7"))
            p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
            x_cur += bw + 6.0
        elif kind == "new":
            p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
            p.setPen(QPen(QColor(229, 169, 107, 95), 1))
            p.setBrush(QColor(229, 169, 107, 26))
            p.drawRoundedRect(QRectF(x_cur, y_top + 2, bw, 18), 6, 6)
            p.setPen(QColor("#f3c591"))
            p.drawText(QRectF(x_cur, y_top + 2, bw, 18), Qt.AlignCenter, txt)
            x_cur += bw + 6.0
        elif kind == "star":
            p.setFont(_get_font("Segoe UI", 10, QFont.Bold))
            p.setPen(QColor("#f3c591"))
            p.drawText(QRectF(x_cur, y_top + 1, bw, 20), Qt.AlignCenter, txt)
            x_cur += bw + 4.0

    age_secs = max(0, int(time.time() - recency_ts))
    age_str = "только что" if age_secs < 60 else (f"{age_secs // 60} мин" if age_secs < 3600 else f"{age_secs // 3600} ч")
    eff_end = end_time_str if end_time_str is not None else deal.end_time_str
    time_txt = f"{age_str} · ещё {eff_end}"
    p.setFont(_get_font("Segoe UI", 9))
    p.setPen(QColor("#74809b"))
    time_w = p.fontMetrics().horizontalAdvance(time_txt)
    if id_right - x_cur >= time_w + 12.0:
        p.drawText(QRectF(x_cur, y_top + 1, id_right - x_cur, 20), Qt.AlignRight | Qt.AlignVCenter, time_txt)
    p.restore()

    # Identity Row 2: Rarity Dot-Pill | Reliability Dot-Pill | Category | Sales velocity
    p.save()
    p.setClipRect(QRectF(id_left, y_bot - 2.0, id_avail, 24.0))
    x2 = id_left
    p.setFont(_get_font("Segoe UI", 8, QFont.Bold))

    rw = p.fontMetrics().horizontalAdvance(rarity_name) + 22.0
    if x2 + rw <= id_right:
        r_col = QColor(palette_cfg["text"])
        r_bg = QColor(r_col)
        r_bg.setAlpha(24)
        r_bd = QColor(r_col)
        r_bd.setAlpha(82)
        p.setPen(QPen(r_bd, 1))
        p.setBrush(r_bg)
        p.drawRoundedRect(QRectF(x2, y_bot, rw, 21), 10, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(palette_cfg["border"]))
        p.drawEllipse(QPointF(x2 + 9.0, y_bot + 10.5), 3.0, 3.0)
        p.setPen(r_col)
        p.drawText(QRectF(x2 + 15.0, y_bot, rw - 19.0, 21), Qt.AlignLeft | Qt.AlignVCenter, rarity_name)
        x2 += rw + 6.0

    score = int(deal.reliability_score)
    rel_col = QColor("#78dba9" if score >= 70 else ("#f5cf8e" if score >= 40 else "#f09098"))
    rel_txt = f"{score} {deal.reliability_label}"
    rel_w = p.fontMetrics().horizontalAdvance(rel_txt) + 22.0
    if x2 + rel_w <= id_right:
        rel_bg = QColor(rel_col)
        rel_bg.setAlpha(22)
        rel_bd = QColor(rel_col)
        rel_bd.setAlpha(78)
        p.setPen(QPen(rel_bd, 1))
        p.setBrush(rel_bg)
        p.drawRoundedRect(QRectF(x2, y_bot, rel_w, 21), 10, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(rel_col)
        p.drawEllipse(QPointF(x2 + 9.0, y_bot + 10.5), 3.0, 3.0)
        p.setPen(rel_col)
        p.drawText(QRectF(x2 + 15.0, y_bot, rel_w - 19.0, 21), Qt.AlignLeft | Qt.AlignVCenter, rel_txt)
        x2 += rel_w + 6.0

    cat_txt = cat_short
    cw = p.fontMetrics().horizontalAdvance(cat_txt) + 14.0
    if x2 + cw <= id_right:
        p.setPen(QPen(QColor("#2c3448"), 1))
        p.setBrush(QColor("#151923"))
        p.drawRoundedRect(QRectF(x2, y_bot, cw, 21), 10, 10)
        p.setPen(QColor("#a5b0c7"))
        p.drawText(QRectF(x2, y_bot, cw, 21), Qt.AlignCenter, cat_txt)
        x2 += cw + 8.0

    s72 = deal.sales_72h if deal.sales_72h is not None else deal.sales_24h
    ob_c = deal.order_book_count
    deal_reason = str(getattr(deal, "deal_reason", "") or "").strip()
    if deal_reason:
        s_str = deal_reason
        if deal_reason.startswith("⚡"):
            s_col = QColor("#78dba9")
        elif "⚠" in deal_reason:
            s_col = QColor("#f5cf8e")
        else:
            s_col = QColor("#a5b0c7")
    elif s72 is not None:
        s_str = f"{s72} продаж за 3д" + (f" · стакан {ob_c}" if ob_c else "")
        s_col = QColor("#e8b86d" if s72 <= 2 else "#74809b")
    elif ob_c:
        s_str = f"в стакане {ob_c}"
        s_col = QColor("#74809b")
    else:
        s_str = "нет истории"
        s_col = QColor("#74809b")
    p.setFont(_get_font("Segoe UI", 9))
    p.setPen(s_col)
    if id_right - x2 >= 50.0:
        s_elided = p.fontMetrics().elidedText(s_str, Qt.ElideRight, int(id_right - x2))
        p.drawText(QRectF(x2, y_bot, id_right - x2, 21), Qt.AlignLeft | Qt.AlignVCenter, s_elided)
    p.restore()

    lbl_font = _get_font("Segoe UI", 8, QFont.Bold)
    sub_font = _get_font("Consolas", 8)

    def draw_metric(rect_m: QRectF, align_h: Qt.AlignmentFlag, lbl: str, val: str, val_col: str, sub: str = "") -> None:
        p.save()
        p.setClipRect(rect_m)
        p.setFont(lbl_font)
        p.setPen(QColor("#74809b"))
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
        p.drawText(QRectF(rect_m.x(), rect_m.y() + 16, rect_m.width(), 22), align_h | Qt.AlignVCenter, val)
        if sub:
            p.setFont(sub_font)
            p.setPen(QColor("#a5b0c7"))
            sub_el = p.fontMetrics().elidedText(sub, Qt.ElideRight, int(rect_m.width()))
            p.drawText(QRectF(rect_m.x(), rect_m.y() + 39, rect_m.width(), 13), align_h | Qt.AlignVCenter, sub_el)
        p.restore()

    buy_sub = f"лот {format_compact_price(deal.buyout_price)}" if deal.amount > 1 else "выкуп 1 шт"
    draw_metric(metric_cols[0][0], metric_cols[0][1], "КУПИТЬ", fmt_rub(deal.unit_buyout), "#f1f3f8", buy_sub)

    net_sell = deal.market_unit * (1.0 - commission_pct / 100.0)
    draw_metric(metric_cols[1][0], metric_cols[1][1], "РЫНОК", f"→ {fmt_rub(deal.market_unit)}", "#dbe2f0", f"на руки {format_compact_price(net_sell)}")

    disc = max(0.0, float(deal.discount_pct))
    draw_metric(metric_cols[2][0], metric_cols[2][1], "СКИДКА", f"-{disc:.1f}%", "#f5cf8e")
    bar_w = min(74.0, col_disc.width() - 4.0)
    bar_x = col_disc.left() if metric_cols[2][1] == Qt.AlignLeft else (col_disc.right() - bar_w)
    bar_y = col_disc.y() + 42.0
    fill_frac = max(0.08, min(1.0, disc / 30.0))
    p.save()
    p.setClipRect(col_disc)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#262e42"))
    p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 5.0), 2.5, 2.5)
    p.setBrush(QColor("#e8b86d"))
    p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w * fill_frac, 5.0), 2.5, 2.5)
    p.restore()

    # Highlighted Profit Capsule on the far right
    p.save()
    p.setPen(QPen(QColor(120, 219, 169, 82), 1.0))
    p.setBrush(QColor(86, 197, 150, 28))
    p.drawRoundedRect(col_profit, 11.0, 11.0)
    p.setClipRect(col_profit)
    prof_val = f"+{fmt_rub(deal.profit_total)}"
    pf = _get_font("Consolas", 12, QFont.Bold)
    p.setFont(pf)
    if p.fontMetrics().horizontalAdvance(prof_val) > col_profit.width() - 12.0:
        pf = _get_font("Consolas", 10, QFont.Bold)
        p.setFont(pf)
    p.setPen(QColor("#78dba9"))
    p.drawText(QRectF(col_profit.x() + 6, col_profit.y() + 9, col_profit.width() - 12, 22), Qt.AlignCenter, prof_val)
    p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
    p.setPen(QColor("#a5e4c3"))
    p.drawText(QRectF(col_profit.x() + 6, col_profit.y() + 33, col_profit.width() - 12, 16), Qt.AlignCenter, f"доход +{deal.profit_pct:.1f}%")
    p.restore()


def _paint_earlier_deal_row(
    p: QPainter,
    w: float,
    h: float,
    *,
    deal: DealResult,
    palette_cfg: dict,
    rarity_name: str,
    pix: QPixmap,
    selected: bool,
    hovered: bool,
    hover_t: float,
    stacked: bool,
    end_time_str: str | None = None,
) -> None:
    rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

    grad = QLinearGradient(0, 0, w, 0)
    t = 1.0 if selected else hover_t
    glow_col = QColor(palette_cfg["glow"])
    glow_col.setAlpha(int(75 + 55 * t))
    grad.setColorAt(0.0, glow_col)
    grad.setColorAt(0.20, QColor("#222b28") if t > 0.5 else QColor("#1b2220"))
    grad.setColorAt(1.0, QColor("#1d2523") if t > 0.5 else QColor("#171e1c"))

    bd = QColor(palette_cfg["border"]) if selected else (QColor("#3f504c") if hovered else QColor("#283330"))
    if selected:
        bd.setAlpha(185)
    p.setPen(QPen(bd, 1.3 if selected else 1.0))
    p.setBrush(grad)
    p.drawRoundedRect(rect, 9.0, 9.0)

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

    upg_w = 0.0
    ut = ""
    if deal.tier[1] > 0:
        ut = f"+{deal.tier[1]}"
        p.setFont(_get_font("Consolas", 9, QFont.Bold))
        upg_w = p.fontMetrics().horizontalAdvance(ut) + 8.0

    p.setFont(_get_font("Segoe UI", 10, QFont.Bold))
    fm_n = p.fontMetrics()
    min_name_w = min(110.0, id_avail)
    max_name_w = max(min_name_w, id_avail - upg_w - 6.0)
    name_txt = fm_n.elidedText(deal.item_name, Qt.ElideRight, int(min(190.0, max_name_w)))
    nw = fm_n.horizontalAdvance(name_txt)
    p.setPen(QColor("#eceae3"))
    p.drawText(QRectF(x, id_y, nw + 4.0, id_h), Qt.AlignLeft | Qt.AlignVCenter, name_txt)
    x += nw + 8.0

    if ut and x + upg_w <= id_right:
        p.setFont(_get_font("Consolas", 9, QFont.Bold))
        p.setPen(QColor("#82d1a8"))
        p.drawText(QRectF(x, id_y, upg_w, id_h), Qt.AlignLeft | Qt.AlignVCenter, ut)
        x += upg_w

    p.setFont(_get_font("Segoe UI", 8, QFont.Bold))
    rw = p.fontMetrics().horizontalAdvance(rarity_name) + 12.0
    if x + rw <= id_right:
        r_col = QColor(palette_cfg["text"])
        r_bg = QColor(r_col)
        r_bg.setAlpha(32)
        p.setPen(QPen(r_col, 0.8))
        p.setBrush(r_bg)
        p.drawRoundedRect(QRectF(x, pill_y, rw, 20), 5, 5)
        p.drawText(QRectF(x, pill_y, rw, 20), Qt.AlignCenter, rarity_name)
        x += rw + 6.0

    sc = int(deal.reliability_score)
    rel_col = QColor("#82d1a8" if sc >= 70 else ("#ecc27a" if sc >= 40 else "#ea9292"))
    rel_txt = f"{sc} {deal.reliability_label}"
    rel_w = p.fontMetrics().horizontalAdvance(rel_txt) + 14.0
    if x + rel_w <= id_right:
        rel_bg = QColor(rel_col)
        rel_bg.setAlpha(24)
        p.setPen(QPen(rel_col, 0.8))
        p.setBrush(rel_bg)
        p.drawRoundedRect(QRectF(x, pill_y, rel_w, 20), 5, 5)
        p.drawText(QRectF(x, pill_y, rel_w, 20), Qt.AlignCenter, rel_txt)
        x += rel_w + 8.0

    s72 = deal.sales_72h if deal.sales_72h is not None else deal.sales_24h
    if s72 is not None and id_right - x >= 60.0:
        p.setFont(_get_font("Segoe UI", 9))
        p.setPen(QColor("#7b8983"))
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
    _draw_cell(r_price, m_align, format_compact_price(deal.unit_buyout), "#d4dcd7", f_mono)
    _draw_cell(r_sell, m_align, f"→ {format_compact_price(deal.market_unit)}", "#a8b3ad", f_mono)
    _draw_cell(r_disc, m_align, f"-{max(0.0, deal.discount_pct):.1f}%", "#ecc27a", f_mono_b)
    _draw_cell(r_prof, m_align, f"+{format_compact_price(deal.profit_total)}", "#4ade80", f_mono_b)
    eff_end = end_time_str if end_time_str is not None else deal.end_time_str
    _draw_cell(r_time, Qt.AlignRight, f"ещё {eff_end}", "#7b8983", f_ui)


@dataclass(slots=True)
class _DealRowEntry:
    kind: str  # "header" | "featured" | "earlier"
    header_text: str = ""
    header_muted: bool = False
    deal: DealResult | None = None
    item: ItemInfo | None = None
    rarity_key: str = "DEFAULT"
    palette_cfg: dict = None  # type: ignore[assignment]
    cat_short: str = "ПРОЧ"
    rarity_name: str = "Обычный"
    roll_txt: str = ""
    recency_ts: float = 0.0
    first_seen_ts: float = 0.0


class _DealsFeedModel(QAbstractListModel):
    """Virtualized list model for featured + earlier deal rows with O(1) selection/icon updates."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[_DealRowEntry] = []
        self._lot_key_to_row: dict[str, int] = {}
        self._item_id_to_rows: dict[str, list[int]] = {}
        self._selected_lot_key: str | None = None
        self._commission_pct: float = 5.0
        self._snow_enabled: bool = False
        self._end_time_overrides: dict[str, str] = {}

    def set_end_time_overrides(self, overrides: dict[str, str]) -> None:
        self._end_time_overrides = overrides

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):  # noqa: N802
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        entry = self._rows[row]
        if role == Qt.UserRole:
            return entry
        if role == Qt.ToolTipRole and entry.deal is not None:
            return _build_deal_tooltip_html(entry.deal, self._commission_pct)
        return None

    def entry_at(self, row: int) -> _DealRowEntry | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def set_entries(
        self,
        rows: list[_DealRowEntry],
        *,
        selected_lot_key: str | None,
        commission_pct: float,
        snow_enabled: bool,
    ) -> None:
        self.beginResetModel()
        self._rows = rows
        self._selected_lot_key = selected_lot_key
        self._commission_pct = commission_pct
        self._snow_enabled = snow_enabled
        lot_map: dict[str, int] = {}
        item_map: dict[str, list[int]] = {}
        for idx, entry in enumerate(rows):
            if entry.deal is not None:
                lot_map[entry.deal.lot_key] = idx
                item_map.setdefault(entry.deal.item_id, []).append(idx)
        self._lot_key_to_row = lot_map
        self._item_id_to_rows = item_map
        self.endResetModel()

    def set_selected_lot_key(self, lot_key: str | None) -> None:
        old_key = self._selected_lot_key
        if old_key == lot_key:
            return
        self._selected_lot_key = lot_key
        for key in (old_key, lot_key):
            if key is not None:
                row = self._lot_key_to_row.get(key)
                if row is not None and 0 <= row < len(self._rows):
                    idx = self.index(row, 0)
                    self.dataChanged.emit(idx, idx)

    def notify_icon_ready(self, item_id: str) -> None:
        rows = self._item_id_to_rows.get(item_id)
        if not rows:
            return
        for row in rows:
            if 0 <= row < len(self._rows):
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx)


class _DealsFeedDelegate(QStyledItemDelegate):
    """Paints virtualized section headers, featured deal cards, and compact earlier rows."""

    FEAT_GAP = 10
    ROW_GAP = 6
    HEADER_H = 26
    HEADER_MUTED_H = 34

    def __init__(self, icon_loader: ItemIconLoader, view: "_DealsFeedView", parent=None) -> None:
        super().__init__(parent)
        self._icon_loader = icon_loader
        self._view = view
        self._cached_w: int = -1
        self._sz_hdr = QSize(240, self.HEADER_H)
        self._sz_hdr_muted = QSize(240, self.HEADER_MUTED_H)
        self._sz_feat = QSize(240, DealCardWidget.WIDE_HEIGHT + self.FEAT_GAP)
        self._sz_row = QSize(240, EarlierDealRowWidget.WIDE_HEIGHT + self.ROW_GAP)

    def _pixmap(self, item_id: str, size: int, text_hex: str) -> QPixmap:
        pix = self._icon_loader.get_pixmap(item_id, size)
        if pix is not None:
            return pix
        return make_fallback_pixmap(size, text_hex)

    def _refresh_size_cache(self, w: int) -> None:
        if w == self._cached_w:
            return
        self._cached_w = w
        self._sz_hdr = QSize(w, self.HEADER_H)
        self._sz_hdr_muted = QSize(w, self.HEADER_MUTED_H)
        feat_h = DealCardWidget.STACKED_HEIGHT if w < DealCardWidget.WIDE_MIN_W else DealCardWidget.WIDE_HEIGHT
        row_h = EarlierDealRowWidget.STACKED_HEIGHT if w < EarlierDealRowWidget.WIDE_MIN_W else EarlierDealRowWidget.WIDE_HEIGHT
        self._sz_feat = QSize(w, feat_h + self.FEAT_GAP)
        self._sz_row = QSize(w, row_h + self.ROW_GAP)

    def _content_width(self, option: QStyleOptionViewItem) -> int:
        w = option.rect.width()
        if w <= 0:
            w = self._view._cached_vp_w if self._view._cached_vp_w > 0 else self._view.viewport().width()
        return max(240, int(w))

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        w = self._content_width(option)
        if w != self._cached_w:
            self._refresh_size_cache(w)
        model: _DealsFeedModel = self._view.model()  # type: ignore[assignment]
        rows = model._rows
        r = index.row()
        if r < 0 or r >= len(rows):
            return QSize(w, 0)
        entry = rows[r]
        if entry.kind == "header":
            return self._sz_hdr_muted if entry.header_muted else self._sz_hdr
        if entry.kind == "featured":
            return self._sz_feat
        return self._sz_row

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:  # noqa: N802
        entry: _DealRowEntry | None = index.data(Qt.UserRole)
        if entry is None:
            return
        r = option.rect
        w = float(r.width())
        if w <= 4.0:
            return

        if entry.kind == "header":
            painter.save()
            painter.setFont(_get_font("Segoe UI", 8, QFont.Bold))
            col = UI_COLORS["text_muted"] if entry.header_muted else UI_COLORS["text_secondary"]
            painter.setPen(QColor(col))
            top_pad = 10.0 if entry.header_muted else 2.0
            painter.drawText(
                QRectF(r.x() + 2.0, r.y() + top_pad, w - 4.0, r.height() - top_pad),
                Qt.AlignLeft | Qt.AlignVCenter,
                entry.header_text,
            )
            painter.restore()
            return

        deal = entry.deal
        if deal is None:
            return
        model: _DealsFeedModel = self._view.model()  # type: ignore[assignment]
        selected = deal.lot_key == model._selected_lot_key
        hovered = index.row() == self._view._hovered_row
        hover_t = 1.0 if hovered else 0.0

        painter.save()
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if entry.kind == "featured":
            card_h = float(r.height() - self.FEAT_GAP)
            painter.translate(r.x(), r.y())
            stacked = w < DealCardWidget.WIDE_MIN_W
            pix = self._pixmap(deal.item_id, 40, entry.palette_cfg["text"])
            _paint_deal_card(
                painter,
                w,
                card_h,
                deal=deal,
                palette_cfg=entry.palette_cfg,
                cat_short=entry.cat_short,
                rarity_name=entry.rarity_name,
                roll_txt=entry.roll_txt,
                recency_ts=entry.recency_ts,
                pix=pix,
                commission_pct=model._commission_pct,
                snow_enabled=model._snow_enabled,
                selected=selected,
                hover_t=hover_t,
                stacked=stacked,
                end_time_str=model._end_time_overrides.get(deal.lot_key),
            )
        else:
            row_h = float(r.height() - self.ROW_GAP)
            painter.translate(r.x(), r.y())
            stacked = w < EarlierDealRowWidget.WIDE_MIN_W
            pix = self._pixmap(deal.item_id, 22, entry.palette_cfg["text"])
            _paint_earlier_deal_row(
                painter,
                w,
                row_h,
                deal=deal,
                palette_cfg=entry.palette_cfg,
                rarity_name=entry.rarity_name,
                pix=pix,
                selected=selected,
                hovered=hovered,
                hover_t=hover_t,
                stacked=stacked,
                end_time_str=model._end_time_overrides.get(deal.lot_key),
            )
        painter.restore()


class _DealsFeedView(QListView):
    """Virtualized QListView for deals feed with O(1) hover repaint and responsive relayout."""

    deal_clicked = Signal(object)
    deal_double_clicked = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered_row: int = -1
        self._last_layout_w: int = -1
        self._cached_vp_w: int = -1
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(40)
        self._relayout_timer.timeout.connect(self.doItemsLayout)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setLayoutMode(QListView.Batched)
        self.setBatchSize(40)
        self.verticalScrollBar().setSingleStep(28)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setStyleSheet("QListView { background: transparent; border: none; outline: none; }")
        self.viewport().setStyleSheet("background: transparent;")

    def _set_hovered_row(self, row: int) -> None:
        if row == self._hovered_row:
            return
        old = self._hovered_row
        self._hovered_row = row
        m = self.model()
        if m is None:
            return
        for r in (old, row):
            if 0 <= r < m.rowCount():
                self.update(m.index(r, 0))
        entry = m.entry_at(row) if hasattr(m, "entry_at") else None  # type: ignore[attr-defined]
        self.viewport().setCursor(Qt.PointingHandCursor if (entry is not None and entry.deal is not None) else Qt.ArrowCursor)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        idx = self.indexAt(event.position().toPoint())
        self._set_hovered_row(idx.row() if idx.isValid() else -1)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._set_hovered_row(-1)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            idx = self.indexAt(event.position().toPoint())
            if idx.isValid():
                entry = idx.data(Qt.UserRole)
                if isinstance(entry, _DealRowEntry) and entry.deal is not None:
                    self.deal_clicked.emit(entry.deal)
                    return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            idx = self.indexAt(event.position().toPoint())
            if idx.isValid():
                entry = idx.data(Qt.UserRole)
                if isinstance(entry, _DealRowEntry) and entry.deal is not None:
                    self.deal_double_clicked.emit(entry.deal)
                    return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.viewport().width()
        self._cached_vp_w = w
        if w != self._last_layout_w:
            prev_w = self._last_layout_w
            self._last_layout_w = w
            crossed_bp = prev_w <= 0 or (
                (prev_w < DealCardWidget.WIDE_MIN_W) != (w < DealCardWidget.WIDE_MIN_W)
                or (prev_w < EarlierDealRowWidget.WIDE_MIN_W) != (w < EarlierDealRowWidget.WIDE_MIN_W)
            )
            if crossed_bp:
                self._relayout_timer.stop()
                self.doItemsLayout()
            else:
                self._relayout_timer.start()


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
        self._hover_t = 0.0
        self._hover_anim: QVariantAnimation | None = None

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
        self.setToolTip(self._build_deal_tooltip())

    def _build_deal_tooltip(self) -> str:
        return _build_deal_tooltip_html(self.deal, self.commission_pct)

    def _animate_hover(self, target: float) -> None:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not self.isVisible():
            self._hover_t = target
            self.update()
            return
        if self._hover_anim is not None:
            try:
                self._hover_anim.stop()
            except RuntimeError:
                pass
        anim = QVariantAnimation(self)
        anim.setDuration(UI_ANIM_MS["fast"])
        anim.setStartValue(float(self._hover_t))
        anim.setEndValue(float(target))
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _on_val(val: object) -> None:
            try:
                self._hover_t = float(val)  # type: ignore[arg-type]
                self.update()
            except (TypeError, ValueError):
                pass

        anim.valueChanged.connect(_on_val)
        self._hover_anim = anim
        anim.start(QVariantAnimation.DeleteWhenStopped)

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
        self._animate_hover(1.0)

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hovered = False
        self._animate_hover(0.0)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.deal)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.deal)


class DealCardWidget(_BaseDealItemWidget):
    """Featured 'НОВОЕ' deal card painted with QPainter, switching to 2-row stacked layout when narrow."""

    WIDE_MIN_W = 880
    WIDE_HEIGHT = 92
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
        stacked = self._stacked or (w < self.WIDE_MIN_W)
        _paint_deal_card(
            p,
            w,
            h,
            deal=self.deal,
            palette_cfg=self.palette_cfg,
            cat_short=self.cat_short,
            rarity_name=self.rarity_name,
            roll_txt=self._roll_txt,
            recency_ts=self._recency_ts,
            pix=self._pixmap(40),
            commission_pct=self.commission_pct,
            snow_enabled=self.snow_enabled,
            selected=self.selected,
            hover_t=self._hover_t,
            stacked=stacked,
        )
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
        stacked = self._stacked or (w < self.WIDE_MIN_W)
        _paint_earlier_deal_row(
            p,
            w,
            h,
            deal=self.deal,
            palette_cfg=self.palette_cfg,
            rarity_name=self.rarity_name,
            pix=self._pixmap(22),
            selected=self.selected,
            hovered=self._hovered,
            hover_t=self._hover_t,
            stacked=stacked,
        )
        p.end()


class QtApiSettingsDialog(QDialog):
    """Modal dialog for EXBO API credentials and connection test."""

    _test_done = Signal(bool, str)

    def __init__(self, parent: QWidget, config: MonitorConfig, api: StalzoneApiClient, on_save) -> None:
        super().__init__(parent)
        self.setWindowTitle("Подключение к EXBO API")
        self.setFixedWidth(520)
        _apply_dark_titlebar(self)
        self.config_obj = config
        self.api = api
        self.on_save = on_save

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        banner = InfoBanner(
            "Режим DEMO работает сразу без ключей (на тестовых данных).\n"
            "Для реального аукциона получите Client ID и Client Secret через бота EXBO (/newapp) и вставьте их ниже.",
            kind="info",
            title="Как подключить реальный аукцион",
            dismissible=False,
        )
        lay.addWidget(banner)

        links = QHBoxLayout()
        links.setSpacing(14)
        for text, url in (
            ("Telegram-бот @stalzone_api_bot ↗", "https://t.me/stalzone_api_bot"),
            ("Документация eapi.stalzone.net ↗", "https://eapi.stalzone.net"),
        ):
            lbl = QLabel(f"<a href='{url}' style='color:{UI_COLORS['copper_soft']};text-decoration:none;font-weight:600;'>{text}</a>")
            lbl.setOpenExternalLinks(True)
            links.addWidget(lbl)
        links.addStretch(1)
        lay.addLayout(links)

        card = QFrame()
        card.setObjectName("panelFrame")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 12, 14, 12)
        c_lay.setSpacing(10)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self._cid = QLineEdit(config.client_id)
        self._cid.setPlaceholderText("Например: 1234")
        self._csec = QLineEdit(config.client_secret)
        self._csec.setPlaceholderText("Секретный ключ приложения EXBO")
        self._csec.setEchoMode(QLineEdit.Password)
        self._tok = QLineEdit(config.bearer_token)
        self._tok.setPlaceholderText("Опционально — если используете готовый токен")
        self._tok.setEchoMode(QLineEdit.Password)

        grid.addWidget(QLabel("Client ID:"), 0, 0)
        grid.addWidget(self._cid, 0, 1)
        grid.addWidget(QLabel("Client Secret:"), 1, 0)
        grid.addWidget(self._csec, 1, 1)
        grid.addWidget(QLabel("Bearer Token:"), 2, 0)
        grid.addWidget(self._tok, 2, 1)
        c_lay.addLayout(grid)

        show_chk = QCheckBox("Показать введённые ключи")
        show_chk.toggled.connect(
            lambda checked: (
                self._csec.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password),
                self._tok.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password),
            )
        )
        c_lay.addWidget(show_chk)
        lay.addWidget(card)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        lay.addWidget(self._status)

        btns = QHBoxLayout()
        self._test_btn = QPushButton("🔌 Проверить подключение")
        self._test_btn.setCursor(Qt.PointingHandCursor)
        self._test_btn.clicked.connect(self._test_conn)
        btns.addWidget(self._test_btn)
        btns.addStretch(1)

        save_btn = QPushButton("✓ Сохранить")
        save_btn.setObjectName("accentBtn")
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.clicked.connect(self._save)
        btns.addWidget(save_btn)

        cancel_btn = QPushButton("Отмена")
        cancel_btn.setCursor(Qt.PointingHandCursor)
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
            try:
                self._test_done.emit(ok, msg)
            except RuntimeError:
                pass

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
        gh = QLabel(f"<a href='{GITHUB_RELEASES_PAGE}' style='color:{UI_COLORS['copper_soft']};text-decoration:none;'>GitHub Releases ↗</a>")
        gh.setOpenExternalLinks(True)
        top_r.addWidget(gh)
        c_lay.addLayout(top_r)

        self._latest_lbl = QLabel("Последняя на GitHub: не проверялось")
        self._latest_lbl.setStyleSheet(f"color: {UI_COLORS['text_muted']};")
        c_lay.addWidget(self._latest_lbl)

        self._status_lbl = QLabel("Нажмите «Проверить обновления» для поиска новой версии на GitHub.")
        self._status_lbl.setStyleSheet(f"color: {UI_COLORS['text_muted']};")
        c_lay.addWidget(self._status_lbl)

        self._progress = AnimatedProgressBar()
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
        self._cl_src.setStyleSheet(f"color: {UI_COLORS['text_muted']};")
        cl_hdr.addWidget(self._cl_src)
        lay.addLayout(cl_hdr)

        self._cl_box = QTextEdit()
        self._cl_box.setReadOnly(True)
        self._cl_box.setPlainText(load_local_changelog())
        self._cl_box.setStyleSheet(f"background: {UI_COLORS['bg_input']}; border: 1px solid {UI_COLORS['border']}; border-radius: 8px; font-family: Consolas; font-size: 11px;")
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
            if self._cancel_event.is_set():
                return
            try:
                res = check_for_updates(APP_VERSION)
                if not self._cancel_event.is_set():
                    self._check_done.emit(res, None)
            except RuntimeError:
                pass
            except Exception as exc:
                try:
                    if not self._cancel_event.is_set():
                        self._check_done.emit(None, str(exc))
                except RuntimeError:
                    pass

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

        def _emit_progress(d: int, t: int) -> None:
            if self._cancel_event.is_set():
                return
            try:
                self._dl_progress.emit(d, t)
            except RuntimeError:
                pass

        def _w() -> None:
            try:
                saved = download_release_asset(
                    latest.asset_url,  # type: ignore[arg-type]
                    dest,
                    expected_size=latest.asset_size,
                    on_progress=_emit_progress,
                    cancel_event=self._cancel_event,
                )
                if not self._cancel_event.is_set():
                    self._dl_done.emit(saved, None)
            except RuntimeError:
                pass
            except Exception as exc:
                try:
                    if not self._cancel_event.is_set():
                        self._dl_done.emit(None, str(exc))
                except RuntimeError:
                    pass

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


class _LazyCatItemNodes(dict):
    """Dict of materialized QTreeWidgetItems that lazily populates on explicit indexing."""

    def __init__(self, win: "QtMonitorWindow") -> None:
        super().__init__()
        self._win = win

    def _materialize_for_item(self, item_id: str) -> None:
        win = self._win
        for (cat_key, sub_key), pending in list(win._cat_pending_items.items()):
            if any(it.item_id == item_id for it in pending):
                node = win._cat_nodes.get(cat_key) if sub_key == "" else win._cat_sub_nodes.get((cat_key, sub_key))
                if node is not None:
                    win._materialize_node_items(node, cat_key, sub_key)
                return

    def __getitem__(self, item_id: str) -> QTreeWidgetItem:
        if not super().__contains__(item_id):
            self._materialize_for_item(item_id)
        return super().__getitem__(item_id)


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
        self.config = config
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_app_theme(app, config.theme_preset, config.theme_custom)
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
        self._deal_end_time_overrides: dict[str, str] = {}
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
        self._cat_item_nodes: dict[str, QTreeWidgetItem] = _LazyCatItemNodes(self)
        self._cat_pending_items: dict[tuple[str, str], list[ItemInfo]] = {}
        self._cat_checked_by_cat: dict[str, set[str]] = {}
        self._cat_all_ids_by_cat: dict[str, list[str]] = {}
        self._cat_total_items_count = 0
        self._updating_cat_tree = False
        self._last_cat_tree_sig: tuple[str, ...] | None = None
        self._cat_filter_active = False
        self._cat_pre_search_expanded: set[tuple[str, ...]] = set()
        self._quality_actions: dict[int, QAction] = {}
        self._search_results: list[ItemInfo] = []
        self._watchlist_ids: list[str] = []
        self._nav_compact = False
        self._start_stopping = False
        self._last_cat_refresh_mono = 0.0
        self._cat_refresh_pending = False
        self._cat_tree_dirty = False
        self._market_cat_dirty = False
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

        self._save_config_timer = QTimer(self)
        self._save_config_timer.setSingleShot(True)
        self._save_config_timer.setInterval(350)
        self._save_config_timer.timeout.connect(self._flush_config_save)
        self._pending_save_credentials = False

        self.setWindowTitle(f"STALZONE Auction Monitor v{APP_VERSION}")
        icon_path = resolve_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1420, 860)
        self.setMinimumSize(880, 600)
        _apply_dark_titlebar(self)

        self._build_ui()
        self._snow = SnowOverlayWidget(self._central)
        self._snow.set_enabled(self.config.snow_enabled)
        self._snow.lower()
        self._snow.setGeometry(self._central.rect())

        self._sync_ui_from_config()
        self._refresh_deals_category_options()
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
            target = 400
        else:
            target = 220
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

    def _sync_start_btn_text(self) -> None:
        if not hasattr(self, "_start_btn"):
            return
        if self._start_stopping:
            self._start_btn.setText("Остановка..." if not self._nav_compact else "Стоп...")
        elif self.monitor.is_running:
            self._start_btn.setText("⏹ Стоп" if self._nav_compact else "⏹ Остановить")
        else:
            self._start_btn.setText("▶ Старт" if self._nav_compact else "▶ Запустить скан")

    def _update_navbar_responsive(self, width: int) -> None:
        if not hasattr(self, "_start_btn"):
            return
        want_compact = width < 1260
        want_ultra = width < 1040
        if want_compact != self._nav_compact or getattr(self, "_nav_ultra", None) != want_ultra:
            self._nav_compact = want_compact
            self._nav_ultra = want_ultra
            self._sync_start_btn_text()
            self._drawer_btn.setText("📂 Кат." if want_ultra else ("📂 Кат. и ★" if want_compact else "📂 Категории"))
            self._params_btn.setText("⚙" if want_ultra else ("⚙ Опции" if want_compact else "⚙ Настройки"))
            self._api_btn.setText("API" if want_ultra else "🔑 API")
            if hasattr(self, "_header_metrics_wrap"):
                self._header_metrics_wrap.setVisible(not want_ultra)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_navbar_responsive(self.width())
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
        self._central.setObjectName("centralRoot")
        self._central.setStyleSheet(f"QWidget#centralRoot {{ background-color: {UI_COLORS['bg_rail']}; }}")
        self.setCentralWidget(self._central)
        shell_root = QHBoxLayout(self._central)
        shell_root.setContentsMargins(0, 0, 10, 10)
        shell_root.setSpacing(0)

        # 1. Slim Icon-First Left Dock Rail (76px — frees +130px for workspace data)
        sidebar = QFrame()
        sidebar.setObjectName("dockRail")
        sidebar.setFixedWidth(76)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(8, 12, 8, 2)
        sb.setSpacing(6)
        sb.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        # Brand Squircle Emblem
        brand_emblem = QLabel("✦")
        brand_emblem.setAlignment(Qt.AlignCenter)
        brand_emblem.setFixedSize(40, 40)
        brand_emblem.setStyleSheet(
            f"background-color: {UI_COLORS['copper_bg']};"
            f"border: 1px solid {UI_COLORS['copper_border']};"
            f"border-radius: 12px;"
            f"color: {UI_COLORS['copper_soft']};"
            f"font-size: 17px; font-weight: 800;"
        )
        brand_emblem.setToolTip(
            format_rich_tooltip(
                f"STALZONE Auction Monitor v{APP_VERSION}",
                "Десктопный терминал для поиска выгодных лотов, анализа рынка и расчёта сборок STALCRAFT.",
            )
        )
        sb.addWidget(brand_emblem, 0, Qt.AlignHCenter)
        sb.addSpacing(10)

        def _make_dock_tab(icon: str, label: str, tip_title: str, tip_body: str, page_key: str, *, checked: bool = False) -> QPushButton:
            btn = QPushButton(f"{icon}\n{label}")
            btn.setObjectName("dockTab")
            btn.setCheckable(True)
            btn.setChecked(checked)
            btn.setFixedSize(60, 52)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(format_rich_tooltip(tip_title, tip_body))
            btn.clicked.connect(lambda _c=False, pk=page_key: self.switch_page(pk))
            return btn

        self._tab_monitor = _make_dock_tab(
            "⚡", "Сканер",
            "Сканер выгодных лотов (Ctrl+1)",
            "Автоматически ищет предметы дешевле рынка и сразу считает чистую прибыль с учётом комиссии.",
            "monitor",
            checked=True,
        )
        sb.addWidget(self._tab_monitor, 0, Qt.AlignHCenter)

        self._tab_market = _make_dock_tab(
            "📈", "Рынок",
            "Рынок и история цен (Ctrl+2)",
            "Графики продаж, стакан актуальных лотов и подробная статистика по любому предмету.",
            "market",
        )
        sb.addWidget(self._tab_market, 0, Qt.AlignHCenter)

        self._tab_loot = _make_dock_tab(
            "🎒", "Лут",
            "Оценка лута (Ctrl+3)",
            "Оцените добычу по скриншоту (Ctrl+V) или списку: покажет, что выгоднее продать скупщику, а что на аукционе.",
            "loot",
        )
        sb.addWidget(self._tab_loot, 0, Qt.AlignHCenter)

        self._tab_builds = _make_dock_tab(
            "🧪", "Сборки",
            "Калькулятор сборок (Ctrl+4)",
            "Соберите сборку артефактов в контейнер, посмотрите характеристики и актуальную стоимость.",
            "builds",
        )
        sb.addWidget(self._tab_builds, 0, Qt.AlignHCenter)

        self._tab_buyout = _make_dock_tab(
            "💰", "Скупка",
            "Калькулятор скупки (Ctrl+5)",
            "Рассчитайте выгодные цены скупки и соберите готовый прайс-лист для торгового чата.",
            "buyout",
        )
        sb.addWidget(self._tab_buyout, 0, Qt.AlignHCenter)

        self._tab_player = _make_dock_tab(
            "👤", "Игрок",
            "Профиль игрока и клана (Ctrl+6)",
            "Поиск персонажа, просмотр статистики, достижений и состава клана.",
            "player",
        )
        sb.addWidget(self._tab_player, 0, Qt.AlignHCenter)

        self._tab_hideout = _make_dock_tab(
            "🛠", "Убежище",
            "Крафт в убежище (Ctrl+7)",
            "Мониторинг цен ингредиентов и готового крафта: показывает, что выгодно покупать и крафтить в убежище.",
            "hideout",
        )
        sb.addWidget(self._tab_hideout, 0, Qt.AlignHCenter)

        sb.addStretch(1)

        self._snow_btn = QPushButton("❄")
        self._snow_btn.setObjectName("sideUtilBtn")
        self._snow_btn.setCheckable(True)
        self._snow_btn.setChecked(self.config.snow_enabled)
        self._snow_btn.setFixedSize(44, 32)
        self._snow_btn.setCursor(Qt.PointingHandCursor)
        self._snow_btn.setToolTip(
            format_rich_tooltip("Эффект снега", "Включить или отключить декоративный снегопад на фоне.")
        )
        self._snow_btn.clicked.connect(self._toggle_snow)
        sb.addWidget(self._snow_btn, 0, Qt.AlignHCenter)

        self._update_btn = QPushButton(f"v{APP_VERSION.rsplit('.', 1)[0]}")
        self._update_btn.setObjectName("sideUtilBtn")
        self._update_btn.setFixedSize(54, 28)
        self._update_btn.setCursor(Qt.PointingHandCursor)
        self._update_btn.setToolTip(
            format_rich_tooltip(f"STALZONE v{APP_VERSION}", "Проверить обновления и историю изменений на GitHub.")
        )
        self._update_btn.clicked.connect(self._open_update_dialog)
        sb.addWidget(self._update_btn, 0, Qt.AlignHCenter)

        shell_root.addWidget(sidebar)

        # 2. Right Column: Floating Command Header + Inset Rounded Workspace Canvas
        right_col = QWidget()
        right_col.setObjectName("rightCol")
        right_col.setStyleSheet("QWidget#rightCol { background: transparent; }")
        right_lay = QVBoxLayout(right_col)
        right_lay.setContentsMargins(0, 6, 0, 0)
        right_lay.setSpacing(6)
        shell_root.addWidget(right_col, 1)

        # Floating Top Command Header (dynamic title + live telemetry + utilities + hero scan control)
        cmd_hdr = QFrame()
        cmd_hdr.setObjectName("commandHeader")
        cmd_hdr.setFixedHeight(48)
        ch = QHBoxLayout(cmd_hdr)
        ch.setContentsMargins(6, 2, 4, 2)
        ch.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        self._page_title_lbl = QLabel("Сканер аукциона")
        self._page_title_lbl.setStyleSheet(
            f"font-size: 15px; font-weight: 800; color: {UI_COLORS['text_primary']}; letter-spacing: 0.2px; background: transparent;"
        )
        title_col.addWidget(self._page_title_lbl)
        self._page_sub_lbl = QLabel("STALZONE · поиск выгодных лотов в реальном времени")
        self._page_sub_lbl.setStyleSheet(
            f"font-size: 11px; color: {UI_COLORS['text_muted']}; background: transparent;"
        )
        title_col.addWidget(self._page_sub_lbl)
        ch.addLayout(title_col)
        ch.addStretch(1)

        # Live Telemetry Pills in Command Header
        self._header_metrics_wrap = QWidget()
        self._header_metrics_wrap.setObjectName("headerMetricsWrap")
        self._header_metrics_wrap.setStyleSheet("QWidget#headerMetricsWrap { background: transparent; }")
        hm_lay = QHBoxLayout(self._header_metrics_wrap)
        hm_lay.setContentsMargins(0, 0, 0, 0)
        hm_lay.setSpacing(6)

        self._pill_deals = MetricPill(
            "Сделок",
            "0",
            accent=UI_COLORS["text_primary"],
            tooltip=format_rich_tooltip("Показано сделок", "Количество выгодных лотов, подходящих под текущие фильтры."),
        )
        hm_lay.addWidget(self._pill_deals)

        self._pill_best = MetricPill(
            "Макс.",
            "—",
            accent=UI_COLORS["green_soft"],
            tooltip=format_rich_tooltip("Лучшая сделка в списке", "Самая высокая чистая прибыль среди отображаемых лотов."),
        )
        hm_lay.addWidget(self._pill_best)

        self._pill_speed = MetricPill(
            "Темп",
            "пауза",
            accent=UI_COLORS["text_secondary"],
            tooltip=format_rich_tooltip("Скорость сканирования", "Текущее число запросов/предметов в секунду во время работы сканера."),
        )
        hm_lay.addWidget(self._pill_speed)
        ch.addWidget(self._header_metrics_wrap)

        # Utility Buttons Cluster
        self._drawer_btn = QPushButton("📂 Категории")
        self._drawer_btn.setObjectName("headerUtilBtn")
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setCursor(Qt.PointingHandCursor)
        self._drawer_btn.setToolTip(
            format_rich_tooltip(
                "Категории сканирования и Избранное",
                "Откройте боковую панель, чтобы выбрать нужные категории предметов или добавить любимые лоты в приоритетный список.",
                "Чем меньше лишних категорий отмечено — тем быстрее идёт сканирование.",
            )
        )
        self._drawer_btn.clicked.connect(self._toggle_side_panel)
        ch.addWidget(self._drawer_btn)

        self._params_btn = QPushButton("⚙ Настройки")
        self._params_btn.setObjectName("headerUtilBtn")
        self._params_btn.setCursor(Qt.PointingHandCursor)
        self._params_btn.setToolTip(
            format_rich_tooltip(
                "Настройки сканера",
                "Режим работы (Demo / Prod), скорость запросов, комиссия аукциона, минимальный доход % и звук.",
            )
        )
        self._params_btn.clicked.connect(self._open_params_menu)
        ch.addWidget(self._params_btn)

        self._theme_btn = QPushButton("🎨 Тема")
        self._theme_btn.setObjectName("headerUtilBtn")
        self._theme_btn.setCursor(Qt.PointingHandCursor)
        self._theme_btn.setToolTip(
            format_rich_tooltip(
                "Цветовая тема интерфейса",
                "Выберите готовую палитру или настройте цвета фона, карточек, акцента и текста вручную.",
            )
        )
        self._theme_btn.clicked.connect(self._open_theme_dialog)
        ch.addWidget(self._theme_btn)

        self._api_btn = QPushButton("🔑 API")
        self._api_btn.setObjectName("headerUtilBtn")
        self._api_btn.setCursor(Qt.PointingHandCursor)
        self._api_btn.setToolTip(
            format_rich_tooltip(
                "Ключи EXBO API",
                "Укажите Client ID / Secret или Bearer Token для подключения к реальному аукциону.",
            )
        )
        self._api_btn.clicked.connect(self._open_api_dialog)
        ch.addWidget(self._api_btn)

        # Hero Split Pill Scanner Control
        scan_box = QFrame()
        scan_box.setObjectName("scanPillBox")
        sc_lay = QHBoxLayout(scan_box)
        sc_lay.setContentsMargins(8, 3, 4, 3)
        sc_lay.setSpacing(6)

        self._nav_pulse_dot = StatusPulseDot(size=9)
        self._nav_pulse_dot.setToolTip("Индикатор работы сканера (серый — пауза, зелёный — сканирует, жёлтый — ожидание лимита)")
        sc_lay.addWidget(self._nav_pulse_dot)

        self._start_btn = QPushButton("▶ Запустить скан")
        self._start_btn.setObjectName("scanBtn")
        self._start_btn.setProperty("running", "false")
        self._start_btn.setCursor(Qt.PointingHandCursor)
        self._start_btn.setToolTip(
            format_rich_tooltip(
                "Запуск / остановка сканера аукциона",
                "Нажмите, чтобы начать поиск выгодных лотов по выбранным категориям и фильтрам.",
                "В режиме DEMO можно попробовать сразу без ключей API.",
            )
        )
        self._start_btn.clicked.connect(self._toggle_monitor)
        sc_lay.addWidget(self._start_btn)
        ch.addWidget(scan_box)

        right_lay.addWidget(cmd_hdr)

        # Inset Elevated Workspace Canvas (Pages + Slim Telemetry Footer)
        workspace = QFrame()
        workspace.setObjectName("workspaceCanvas")
        root = QVBoxLayout(workspace)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        right_lay.addWidget(workspace, 1)

        # 3. Animated Stacked Pages
        self._pages = AnimatedStackedWidget(duration_ms=150, start_opacity=0.88)
        self._pages.setObjectName("pagesStack")
        self._pages.setStyleSheet("QStackedWidget#pagesStack { background: transparent; }")
        root.addWidget(self._pages, 1)

        # Monitor page
        mon_page = QWidget()
        mon_page.setObjectName("monitorPage")
        mon_page.setStyleSheet("QWidget#monitorPage { background: transparent; }")
        mp_lay = QVBoxLayout(mon_page)
        mp_lay.setContentsMargins(14, 12, 14, 6)
        mp_lay.setSpacing(8)

        # Unified Floating Filter & Preset Deck (single rounded card instead of stacked full-width bars)
        deck = QFrame()
        deck.setObjectName("filterDeck")
        deck.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._filter_bar = deck
        deck_lay = QVBoxLayout(deck)
        deck_lay.setContentsMargins(12, 9, 12, 9)
        deck_lay.setSpacing(8)

        # Deck Row 1: Quick Presets on left + Search / Category / Sort on right
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(8)

        self._preset_bar = PresetPillBar(
            [
                (
                    "reliable",
                    "🛡 Надёжные",
                    format_rich_tooltip(
                        "Пресет «Надёжные» — лучший выбор для новичка",
                        "Показывает только проверенные сделки: надёжность ≥ 70 («Смело») и чистая прибыль от 50 000 ₽.",
                        "Минимум риска: такие предметы быстро перепродаются.",
                    ),
                ),
                (
                    "all",
                    "⚡ Все сделки",
                    format_rich_tooltip(
                        "Пресет «Все сделки»",
                        "Снимает ограничения по прибыли, надёжности и заточке, показывая все найденные выгодные лоты.",
                    ),
                ),
                (
                    "big",
                    "💎 Крупный профит",
                    format_rich_tooltip(
                        "Пресет «Крупный профит»",
                        "Фокус на дорогих сделках: чистая прибыль от 200 000 ₽ и надёжность ≥ 50.",
                    ),
                ),
                (
                    "arts",
                    "🔥 Артефакты +0/+15",
                    format_rich_tooltip(
                        "Пресет «Артефакты +0/+15»",
                        "Фильтрует артефакты самых популярных уровней заточки (+0 и +15) с надёжностью ≥ 40.",
                    ),
                ),
            ],
            label="",
        )
        self._preset_bar.preset_selected.connect(self._apply_quick_preset)
        row1.addWidget(self._preset_bar)
        row1.addStretch(1)

        self._deals_search_inp = QLineEdit()
        self._deals_search_inp.setPlaceholderText("🔍 Поиск предмета...")
        self._deals_search_inp.setClearButtonEnabled(True)
        self._deals_search_inp.setFixedWidth(180)
        self._deals_search_inp.setToolTip(
            format_rich_tooltip("Быстрый поиск", "Отфильтровать найденные сделки по названию предмета или категории.")
        )
        self._deals_search_inp.textChanged.connect(lambda: self._deals_search_timer.start())
        row1.addWidget(self._deals_search_inp)

        self._deals_cat_cb = QComboBox()
        self._deals_cat_cb.setMinimumWidth(132)
        self._deals_cat_cb.setMaximumWidth(156)
        self._deals_cat_cb.setToolTip(
            format_rich_tooltip("Категория сделок", "Показать найденные лоты только из выбранной категории.")
        )
        self._deals_cat_cb.currentIndexChanged.connect(self._on_deals_cat_changed)
        row1.addWidget(self._deals_cat_cb)

        self._sort_cb = QComboBox()
        self._sort_cb.setMinimumWidth(122)
        self._sort_cb.setMaximumWidth(136)
        self._sort_cb.setToolTip(format_rich_tooltip("Сортировка ленты", "Выберите, какие выгодные лоты показывать в самом верху."))
        self._sort_cb.addItem("Свежие ↓", ("newest", True))
        self._sort_cb.addItem("Прибыль ↓", ("profit_total", True))
        self._sort_cb.addItem("Доход % ↓", ("profit_pct", True))
        self._sort_cb.addItem("Скидка ↓", ("discount_pct", True))
        self._sort_cb.addItem("Надёжность ↓", ("reliability_score", True))
        self._sort_cb.addItem("Истекают ↑", ("end_time_str", False))
        self._sort_cb.currentIndexChanged.connect(self._on_sort_changed)
        row1.addWidget(self._sort_cb)

        self._reset_btn = QPushButton("✕ Сброс")
        self._reset_btn.setObjectName("dangerBtn")
        self._reset_btn.setCursor(Qt.PointingHandCursor)
        self._reset_btn.setToolTip(format_rich_tooltip("Сбросить фильтры", "Вернуть отображение всех найденных лотов без ограничений."))
        self._reset_btn.clicked.connect(self._reset_filters)
        self._reset_btn.setVisible(False)
        row1.addWidget(self._reset_btn)

        deck_lay.addLayout(row1)

        deck_div = QFrame()
        deck_div.setObjectName("deckDivider")
        deck_lay.addWidget(deck_div)

        # Deck Row 2: Precision Filters (responsive FlowLayout)
        fbar_inner = QWidget()
        fbar_inner.setObjectName("filterDeckRow2")
        fbar_inner.setStyleSheet("QWidget#filterDeckRow2 { background: transparent; }")
        fl = FlowLayout(fbar_inner, h_spacing=10, v_spacing=6)
        fl.setContentsMargins(0, 0, 0, 0)

        def flbl(t: str, tip: str = "") -> QLabel:
            l = QLabel(t)
            l.setStyleSheet(
                f"font-size: 10px; font-weight: 700; color: {UI_COLORS['text_muted']}; letter-spacing: 0.6px; background: transparent;"
            )
            if tip:
                l.setToolTip(tip)
            return l

        reg_tip = format_rich_tooltip("Игровой сервер", "Выберите регион аукциона STALCRAFT (обычно RU).")
        seg_wrap = QFrame()
        seg_wrap.setObjectName("segWrap")
        seg_wrap.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        seg_wrap.setToolTip(reg_tip)
        sl = QHBoxLayout(seg_wrap)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(2)
        self._region_btns: dict[str, QPushButton] = {}
        for reg in ("ru", "eu", "na", "sea"):
            b = QPushButton(reg.upper())
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setMinimumWidth(34)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(reg_tip)
            b.clicked.connect(lambda _c=False, r=reg: self._set_region(r))
            sl.addWidget(b)
            self._region_btns[reg] = b
        fl.addWidget(_make_inline_group(flbl("СЕРВЕР", reg_tip), seg_wrap))

        rarity_tip = format_rich_tooltip(
            "Редкость предметов",
            "Отметьте, предметы какого качества показывать в ленте сделок.",
        )
        self._rarity_btn = QPushButton("все ▾")
        self._rarity_btn.setCursor(Qt.PointingHandCursor)
        self._rarity_btn.setToolTip(rarity_tip)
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
        fl.addWidget(_make_inline_group(flbl("РЕДКОСТЬ", rarity_tip), self._rarity_btn))

        profit_tip = format_rich_tooltip(
            "Минимальная чистая прибыль",
            "Скрывать лоты, приносящие меньше указанной суммы (уже с вычетом комиссии аукциона).",
            "Можно вводить коротко: 50k = 50 000 ₽, 1m = 1 000 000 ₽.",
        )
        self._min_profit_inp = QLineEdit(_fmt_shorthand_profit(self.config.min_profit_total))
        self._min_profit_inp.setFixedWidth(64)
        self._min_profit_inp.setAlignment(Qt.AlignCenter)
        self._min_profit_inp.setStyleSheet("font-family: Consolas;")
        self._min_profit_inp.setToolTip(profit_tip)
        self._min_profit_inp.editingFinished.connect(self._on_profit_rel_changed)
        fl.addWidget(_make_inline_group(flbl("ПРИБЫЛЬ ≥", profit_tip), self._min_profit_inp))

        rel_tip = format_rich_tooltip(
            "Минимальная надёжность (0–100)",
            "Показывает, насколько уверенно можно перепродать предмет:\n• 70–100 «Смело» — частые продажи, низкий риск\n• 40–69 «Осторожно» — проверяйте стакан\n• 0–39 «Риск» — мало продаж",
            "Новичкам рекомендуется ставить 60–70.",
        )
        self._min_rel_inp = QLineEdit(str(self.config.min_reliability))
        self._min_rel_inp.setFixedWidth(48)
        self._min_rel_inp.setAlignment(Qt.AlignCenter)
        self._min_rel_inp.setStyleSheet("font-family: Consolas;")
        self._min_rel_inp.setToolTip(rel_tip)
        self._min_rel_inp.editingFinished.connect(self._on_profit_rel_changed)
        fl.addWidget(_make_inline_group(flbl("НАДЁЖН. ≥", rel_tip), self._min_rel_inp))

        upg_tip = format_rich_tooltip(
            "Уровень заточки",
            "Выберите один или несколько уровней заточки (например +0 и +15) или нажмите «все».",
        )
        upg_seg_wrap = QFrame()
        upg_seg_wrap.setObjectName("segWrap")
        upg_seg_wrap.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        upg_seg_wrap.setToolTip(upg_tip)
        usl = QHBoxLayout(upg_seg_wrap)
        usl.setContentsMargins(2, 2, 2, 2)
        usl.setSpacing(2)
        self._upg_all_btn = QPushButton("все")
        self._upg_all_btn.setObjectName("segBtn")
        self._upg_all_btn.setCheckable(True)
        self._upg_all_btn.setMinimumWidth(34)
        self._upg_all_btn.setCursor(Qt.PointingHandCursor)
        self._upg_all_btn.setToolTip(upg_tip)
        self._upg_all_btn.clicked.connect(self._on_upgrade_all_clicked)
        usl.addWidget(self._upg_all_btn)
        self._upg_preset_btns: dict[int, QPushButton] = {}
        for lvl in UPGRADE_PRESET_LEVELS:
            b = QPushButton(f"+{lvl}")
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setMinimumWidth(34)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(upg_tip)
            b.clicked.connect(lambda _c=False, lv=lvl: self._on_upgrade_preset_clicked(lv))
            usl.addWidget(b)
            self._upg_preset_btns[lvl] = b
        fl.addWidget(_make_inline_group(flbl("ЗАТОЧКА", upg_tip), upg_seg_wrap))

        deck_lay.addWidget(fbar_inner)
        mp_lay.addWidget(deck)

        # Horizontal splitter: Left (Feed + OrderBook) | Right (Categories & Watchlist Drawer)
        main_hsplit = QSplitter(Qt.Horizontal)
        main_hsplit.setChildrenCollapsible(False)
        mp_lay.addWidget(main_hsplit, 1)

        left_vsplit = QSplitter(Qt.Vertical)
        left_vsplit.setChildrenCollapsible(False)
        main_hsplit.addWidget(left_vsplit)

        # Virtualized Deals Feed container (zero widget churn on scan updates)
        feed_host = QWidget()
        feed_host.setStyleSheet("background: transparent;")
        self._feed_lay = QVBoxLayout(feed_host)
        self._feed_lay.setContentsMargins(2, 4, 2, 4)
        self._feed_lay.setSpacing(8)

        self._guide_banner = InfoBanner(
            "1) Нажмите зелёную кнопку «▶ Запустить скан» сверху  →  2) Ищите карточки со значком «Смело»  →  3) Кликните по сделке, чтобы открыть стакан цен и убедиться в выгоде (двойной клик копирует название).",
            kind="info",
            title="Быстрая памятка по работе со сканером",
            dismissible=True,
        )
        self._feed_lay.addWidget(self._guide_banner)

        self._empty_card = EmptyStateCard(
            "⚡",
            "Сканер готов к поиску выгодных лотов",
            "Нажмите «▶ Запустить скан», чтобы начать проверку аукциона. Для спокойного старта без риска выберите пресет «🛡 Надёжные» выше.",
            action_text="▶ Запустить скан",
            on_action=self._on_empty_primary_action,
            secondary_text="📂 Выбрать категории",
            on_secondary=self._on_empty_secondary_action,
        )
        self._empty_lbl = self._empty_card
        self._feed_lay.addWidget(self._empty_card)

        self._deals_model = _DealsFeedModel(self)
        self._deals_view = _DealsFeedView(feed_host)
        self._deals_delegate = _DealsFeedDelegate(self.icon_loader, self._deals_view, self)
        self._deals_view.setModel(self._deals_model)
        self._deals_view.setItemDelegate(self._deals_delegate)
        self._deals_view.deal_clicked.connect(self._on_deal_clicked)
        self._deals_view.deal_double_clicked.connect(self._on_deal_double_clicked)
        self._deals_view.setVisible(False)
        self._scroll = self._deals_view
        self._feed_lay.addWidget(self._deals_view, 1)

        left_vsplit.addWidget(feed_host)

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

        # Hideout Craft Profit Monitor page
        self.hideout_page = QtHideoutCraftPage(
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
        self._pages.addWidget(self.hideout_page)

        # 3. Footer
        footer = QFrame()
        footer.setObjectName("statusFooter")
        footer.setFixedHeight(46)
        ft_lay = QVBoxLayout(footer)
        ft_lay.setContentsMargins(14, 4, 14, 5)
        ft_lay.setSpacing(4)
        self._progress = AnimatedProgressBar()
        self._progress.setRange(0, 100)
        ft_lay.addWidget(self._progress)

        st_row = QHBoxLayout()
        st_row.setContentsMargins(0, 0, 0, 0)
        st_row.setSpacing(6)
        self._footer_pulse_dot = StatusPulseDot(size=8)
        st_row.addWidget(self._footer_pulse_dot)

        self._status_lbl = QLabel(
            f"Готово к работе · в каталоге {len(self.catalog.items)} торгуемых предметов · нажмите «Запустить скан»"
        )
        self._status_lbl.setStyleSheet(f"color: {UI_COLORS['text_secondary']}; font-size: 11px; background: transparent;")
        st_row.addWidget(self._status_lbl, 1)

        self._mode_badge = QPushButton()
        self._mode_badge.setFixedHeight(22)
        self._mode_badge.setCursor(Qt.PointingHandCursor)
        self._mode_badge.setToolTip(
            format_rich_tooltip("Текущий режим API и сервер", "Нажмите, чтобы открыть настройки подключения EXBO API.")
        )
        self._mode_badge.clicked.connect(self._open_api_dialog)
        st_row.addWidget(self._mode_badge)
        self._refresh_mode_badge()

        ft_lay.addLayout(st_row)
        root.addWidget(footer)

    def _build_order_book_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panelFrame")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        top_flow_box = QWidget()
        top_flow_box.setStyleSheet("background: transparent;")
        top_flow = FlowLayout(top_flow_box, margin=0, h_spacing=8, v_spacing=4)

        self._ob_title_lbl = QLabel("Стакан")
        self._ob_title_lbl.setStyleSheet("font-weight: 700; font-size: 13px; background: transparent;")
        top_flow.addWidget(self._ob_title_lbl)

        self._ob_copy_btn = QPushButton("📋 Копировать название")
        self._ob_copy_btn.setCursor(Qt.PointingHandCursor)
        self._ob_copy_btn.setToolTip(
            format_rich_tooltip("Скопировать название предмета", "Удобно сразу вставить в поиск аукциона в игре (Ctrl+V).")
        )
        self._ob_copy_btn.clicked.connect(self._on_copy_inspected_name)
        top_flow.addWidget(self._ob_copy_btn)

        self._ob_market_btn = QPushButton("📈 Подробный график ↗")
        self._ob_market_btn.setCursor(Qt.PointingHandCursor)
        self._ob_market_btn.setToolTip(
            format_rich_tooltip("Открыть в разделе «Рынок»", "Перейти к графику цен и полной аналитике этого предмета.")
        )
        self._ob_market_btn.clicked.connect(self._open_inspected_in_market)
        top_flow.addWidget(self._ob_market_btn)

        self._ob_same_tier_chk = QCheckBox("Только этот тир")
        self._ob_same_tier_chk.setChecked(True)
        self._ob_same_tier_chk.setToolTip(
            format_rich_tooltip(
                "Фильтр по тиру",
                "Показывать только лоты с такой же редкостью и уровнем заточки, как у выбранной сделки.",
            )
        )
        self._ob_same_tier_chk.toggled.connect(self._render_order_book)
        top_flow.addWidget(self._ob_same_tier_chk)

        self._ob_refresh_btn = QPushButton("↻ Обновить")
        self._ob_refresh_btn.setObjectName("accentBtn")
        self._ob_refresh_btn.setCursor(Qt.PointingHandCursor)
        self._ob_refresh_btn.setToolTip(format_rich_tooltip("Обновить стакан", "Загрузить свежий список лотов прямо сейчас."))
        self._ob_refresh_btn.clicked.connect(self._refresh_order_book_live)
        top_flow.addWidget(self._ob_refresh_btn)

        top.addWidget(top_flow_box, 1)

        close_ob = QPushButton("✕")
        close_ob.setObjectName("ghostBtn")
        close_ob.setFixedWidth(28)
        close_ob.setCursor(Qt.PointingHandCursor)
        close_ob.setToolTip("Закрыть стакан (Esc)")
        close_ob.clicked.connect(self._close_order_book)
        top.addWidget(close_ob, 0, Qt.AlignTop)
        lay.addLayout(top)

        ob_hint = QLabel("💡 Стакан показывает все текущие лоты от самых дешёвых. Зелёным выделена выбранная сделка — сверьте цену с «Историей продаж».")
        ob_hint.setWordWrap(True)
        ob_hint.setStyleSheet(f"color: {UI_COLORS['text_muted']}; font-size: 11px; background: transparent;")
        lay.addWidget(ob_hint)

        self._ob_stats_lbl = QLabel("")
        self._ob_stats_lbl.setWordWrap(True)
        self._ob_stats_lbl.setStyleSheet(
            f"color: {UI_COLORS['text_secondary']}; font-family: Consolas; font-size: 11px; background: transparent;"
        )
        lay.addWidget(self._ob_stats_lbl)

        self._ob_tabs = QTabWidget()
        self._ob_table = QTableWidget(0, 9)
        self._ob_table.setHorizontalHeaderLabels(["#", "Цена/шт", "Выкуп", "Шт", "Σ шт", "Глубина", "От рынка", "Вариант", "До конца"])
        self._ob_table.verticalHeader().setVisible(False)
        self._ob_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ob_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ob_table.setAlternatingRowColors(True)
        self._ob_table.setShowGrid(False)
        self._ob_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Stretch)
        self._ob_tabs.addTab(self._ob_table, "Стакан")

        self._ob_hist_table = QTableWidget(0, 5)
        self._ob_hist_table.setHorizontalHeaderLabels(["Цена/шт", "Сумма", "Шт", "Вариант", "Когда"])
        self._ob_hist_table.verticalHeader().setVisible(False)
        self._ob_hist_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ob_hist_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ob_hist_table.setAlternatingRowColors(True)
        self._ob_hist_table.setShowGrid(False)
        self._ob_hist_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self._ob_tabs.addTab(self._ob_hist_table, "История продаж")
        lay.addWidget(self._ob_tabs, 1)
        return panel

    def _build_side_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panelFrame")
        panel.setMinimumWidth(290)
        panel.setMaximumWidth(400)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        tabs = QTabWidget()
        lay.addWidget(tabs)

        # Categories tab
        cat_w = QWidget()
        cat_w.setStyleSheet("background: transparent;")
        cl = QVBoxLayout(cat_w)
        cl.setContentsMargins(6, 6, 6, 6)
        cl.setSpacing(6)

        cat_hint = QLabel("Отметьте категории или конкретные предметы, которые должен проверять сканер.")
        cat_hint.setWordWrap(True)
        cat_hint.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']}; background: transparent;")
        cl.addWidget(cat_hint)

        btns = QHBoxLayout()
        btns.setSpacing(5)
        b_all = QPushButton("Все")
        b_all.setCursor(Qt.PointingHandCursor)
        b_all.setToolTip("Выбрать все категории для сканирования")
        b_all.clicked.connect(lambda: self._set_all_cats(True))
        b_none = QPushButton("Снять")
        b_none.setCursor(Qt.PointingHandCursor)
        b_none.setToolTip("Снять выделение со всех категорий")
        b_none.clicked.connect(lambda: self._set_all_cats(False))
        b_dead = QPushButton("Сброс пустых")
        b_dead.setCursor(Qt.PointingHandCursor)
        b_dead.setToolTip(
            format_rich_tooltip(
                "Сбросить кэш пустых предметов",
                "Сканер временно пропускает предметы без лотов для ускорения. Нажмите, чтобы проверить их снова.",
            )
        )
        b_dead.clicked.connect(self._clear_dead_cache)
        btns.addWidget(b_all)
        btns.addWidget(b_none)
        btns.addStretch(1)
        btns.addWidget(b_dead)
        cl.addLayout(btns)

        self._cat_search_inp = QLineEdit()
        self._cat_search_inp.setPlaceholderText("🔍 Поиск категории или предмета...")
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
        self._cat_tree.viewport().setStyleSheet("background-color: #0e0f12;")
        self._cat_tree.itemChanged.connect(self._on_cat_tree_item_changed)
        self._cat_tree.itemExpanded.connect(self._on_cat_node_expanded)
        cl.addWidget(self._cat_tree, 1)

        self._cat_summary_lbl = QLabel()
        self._cat_summary_lbl.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']}; padding: 0 2px;")
        cl.addWidget(self._cat_summary_lbl)

        self._rebuild_category_tree(force=True)
        tabs.addTab(cat_w, "📂 Категории")

        # Watchlist tab
        wl_w = QWidget()
        wl_w.setStyleSheet("background: transparent;")
        wl_lay = QVBoxLayout(wl_w)
        wl_lay.setContentsMargins(6, 6, 6, 6)
        wl_lay.setSpacing(6)

        wl_hint = QLabel("Предметы из «Избранного» проверяются в первую очередь. Можно указать свою целевую цену покупки.")
        wl_hint.setWordWrap(True)
        wl_hint.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']}; background: transparent;")
        wl_lay.addWidget(wl_hint)

        wl_lay.addWidget(QLabel("Найти предмет:"))
        self._wl_search = QLineEdit()
        self._wl_search.setPlaceholderText("🔍 Название или ID...")
        self._wl_search.setClearButtonEnabled(True)
        self._wl_search.textChanged.connect(lambda: self._wl_search_timer.start())
        wl_lay.addWidget(self._wl_search)

        self._search_lb = QListWidget()
        self._search_lb.setMaximumHeight(165)
        self._search_lb.itemDoubleClicked.connect(lambda: self._inspect_selected_left_item(from_search=True))
        wl_lay.addWidget(self._search_lb)

        add_row = QHBoxLayout()
        self._target_inp = QLineEdit()
        self._target_inp.setPlaceholderText("Цель ₽/шт (необяз.)")
        self._target_inp.setToolTip(
            format_rich_tooltip(
                "Целевая цена покупки",
                "Если оставить пустым — сканер сам определит рыночную цену. Если ввести число — сообщит о лотах дешевле этой цены.",
            )
        )
        add_row.addWidget(self._target_inp, 1)
        add_btn = QPushButton("+ Добавить")
        add_btn.setObjectName("accentBtn")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.clicked.connect(self._add_to_watchlist)
        add_row.addWidget(add_btn)
        wl_lay.addLayout(add_row)

        wl_lay.addWidget(QLabel("★ Отслеживаемые (в приоритете):"))
        self._wl_lb = QListWidget()
        self._wl_lb.itemDoubleClicked.connect(lambda: self._inspect_selected_left_item(from_search=False))
        wl_lay.addWidget(self._wl_lb, 1)

        wl_btns = QHBoxLayout()
        b_ob = QPushButton("📊 Стакан")
        b_ob.setCursor(Qt.PointingHandCursor)
        b_ob.clicked.connect(lambda: self._inspect_selected_left_item())
        b_del = QPushButton("Удалить")
        b_del.setObjectName("dangerBtn")
        b_del.setCursor(Qt.PointingHandCursor)
        b_del.clicked.connect(self._remove_from_watchlist)
        wl_btns.addWidget(b_ob, 1)
        wl_btns.addWidget(b_del, 1)
        wl_lay.addLayout(wl_btns)

        tabs.addTab(wl_w, "★ Избранное")
        return panel

    # --- Actions & Config Sync ---

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.switch_page("monitor"))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.switch_page("market"))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.switch_page("loot"))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.switch_page("builds"))
        QShortcut(QKeySequence("Ctrl+5"), self, activated=lambda: self.switch_page("buyout"))
        QShortcut(QKeySequence("Ctrl+6"), self, activated=lambda: self.switch_page("player"))
        QShortcut(QKeySequence("Ctrl+7"), self, activated=lambda: self.switch_page("hideout"))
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
        elif self._active_page == "hideout":
            self.hideout_page.refresh_current()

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

    def _refresh_mode_badge(self) -> None:
        if not hasattr(self, "_mode_badge"):
            return
        mode = self.config.mode.upper()
        reg = self.config.region.upper()
        if self.config.mode == "prod":
            self._mode_badge.setText(f"● LIVE · {reg}")
            self._mode_badge.setStyleSheet(make_pill_style(UI_COLORS["green_soft"], padding="1px 9px", font_size=10))
        else:
            self._mode_badge.setText(f"● DEMO · {reg}")
            self._mode_badge.setStyleSheet(make_pill_style(UI_COLORS["amber_soft"], padding="1px 9px", font_size=10))

    def _set_pulse_state(self, state: str) -> None:
        if hasattr(self, "_nav_pulse_dot"):
            self._nav_pulse_dot.set_state(state)
        if hasattr(self, "_footer_pulse_dot"):
            self._footer_pulse_dot.set_state(state)

    def _apply_quick_preset(self, key: str) -> None:
        labels = {
            "reliable": "Надёжные",
            "all": "Все сделки",
            "big": "Крупный профит",
            "arts": "Артефакты +0/+15",
        }
        if key == "reliable":
            self._deals_search_inp.setText("")
            self._deals_cat_key = "all"
            self.config.allowed_qualities = list(ALL_QUALITIES)
            self.config.show_common_artefacts = True
            self.config.allowed_upgrades = None
            self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
            self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
            self.config.min_profit_total = 50_000.0
            self.config.min_reliability = 70
        elif key == "all":
            self._deals_search_inp.setText("")
            self._deals_cat_key = "all"
            self.config.allowed_qualities = list(ALL_QUALITIES)
            self.config.show_common_artefacts = True
            self.config.allowed_upgrades = None
            self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
            self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
            self.config.min_profit_total = 0.0
            self.config.min_reliability = 0
        elif key == "big":
            self._deals_search_inp.setText("")
            self._deals_cat_key = "all"
            self.config.allowed_qualities = list(ALL_QUALITIES)
            self.config.show_common_artefacts = True
            self.config.allowed_upgrades = None
            self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
            self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
            self.config.min_profit_total = 200_000.0
            self.config.min_reliability = 50
        elif key == "arts":
            self._deals_search_inp.setText("")
            self._deals_cat_key = "artefact"
            self.config.allowed_qualities = list(ALL_QUALITIES)
            self.config.show_common_artefacts = True
            self.config.allowed_upgrades = [0, 15]
            self.config.min_upgrade_level = 0
            self.config.max_upgrade_level = 15
            self.config.min_profit_total = 0.0
            self.config.min_reliability = 40
        else:
            return
        self._sync_ui_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()
        show_toast(self, f"Пресет «{labels.get(key, key)}» применён", kind="info")

    def _sync_preset_highlight(self) -> None:
        if not hasattr(self, "_preset_bar"):
            return
        q = self._deals_search_inp.text().strip()
        all_q = len(self.config.allowed_qualities) == len(ALL_QUALITIES)
        active: str | None = None
        if not q and all_q:
            if (
                self._deals_cat_key == "all"
                and self.config.allowed_upgrades is None
                and self.config.min_profit_total == 50_000.0
                and self.config.min_reliability == 70
            ):
                active = "reliable"
            elif (
                self._deals_cat_key == "all"
                and self.config.allowed_upgrades is None
                and self.config.min_profit_total == 0.0
                and self.config.min_reliability == 0
            ):
                active = "all"
            elif (
                self._deals_cat_key == "all"
                and self.config.allowed_upgrades is None
                and self.config.min_profit_total == 200_000.0
                and self.config.min_reliability == 50
            ):
                active = "big"
            elif (
                self._deals_cat_key == "artefact"
                and self.config.allowed_upgrades == [0, 15]
                and self.config.min_profit_total == 0.0
                and self.config.min_reliability == 40
            ):
                active = "arts"
        self._preset_bar.set_active(active)

    def _on_empty_primary_action(self) -> None:
        if self.deals and not self._visible_deals:
            self._reset_filters()
        else:
            self._toggle_monitor()

    def _on_empty_secondary_action(self) -> None:
        if not self._side_panel.isVisible():
            self._drawer_btn.setChecked(True)
            self._toggle_side_panel()

    def _update_empty_card_state(self) -> None:
        if not hasattr(self, "_empty_card"):
            return
        if self.deals and not self._visible_deals:
            self._empty_card.set_content(
                icon_text="🎛",
                title="По текущим фильтрам ничего не найдено",
                description=(
                    f"Сканер нашёл {len(self.deals)} выгодных лотов, но сейчас они скрыты фильтрами "
                    "(минимальная прибыль, надёжность, заточка, категория или поиск)."
                ),
                action_text="✕ Сбросить все фильтры",
                secondary_text="",
            )
        elif self.monitor.is_running:
            self._empty_card.set_content(
                icon_text="🔎",
                title="Идёт сканирование аукциона...",
                description=(
                    "Сканер проверяет актуальные лоты и сравнивает их с историей продаж. "
                    "Выгодные предложения появятся здесь автоматически."
                ),
                action_text="⏹ Остановить скан",
                secondary_text="📂 Настроить категории",
            )
        else:
            self._empty_card.set_content(
                icon_text="⚡",
                title="Сканер готов к поиску выгодных лотов",
                description=(
                    "Нажмите «▶ Запустить скан», чтобы начать проверку аукциона. "
                    "Для спокойного старта без риска выберите пресет «🛡 Надёжные» выше."
                ),
                action_text="▶ Запустить скан",
                secondary_text="📂 Выбрать категории",
            )

    def _update_summary_pills(self) -> None:
        if not hasattr(self, "_pill_deals"):
            return
        vis_cnt = len(self._visible_deals)
        tot_cnt = len(self.deals)
        if tot_cnt > vis_cnt:
            self._pill_deals.set_value(f"{vis_cnt} / {tot_cnt}", accent=UI_COLORS["amber_soft"])
        else:
            self._pill_deals.set_value(str(vis_cnt), accent=UI_COLORS["green_soft"] if vis_cnt else UI_COLORS["text_primary"])
        if self._visible_deals:
            best = max(d.profit_total for d in self._visible_deals)
            self._pill_best.set_value(f"+{format_compact_price(best)} ₽", accent=UI_COLORS["green_soft"])
        else:
            self._pill_best.set_value("—", accent=UI_COLORS["text_muted"])

    def _open_theme_dialog(self) -> None:
        def _on_theme_change(preset_key: str, custom: dict[str, str]) -> None:
            self.config.theme_preset = preset_key
            self.config.theme_custom = dict(custom)
            self._save_config(save_credentials=False)
            self._render_deals()

        open_theme_dialog(self, self.config.theme_preset, self.config.theme_custom, _on_theme_change)

    def _open_params_menu(self) -> None:
        menu = QMenu(self)
        box = QWidget()
        box.setStyleSheet(f"background-color: {UI_COLORS['bg_surface']};")
        gl = QGridLayout(box)
        gl.setContentsMargins(14, 12, 14, 12)
        gl.setHorizontalSpacing(10)
        gl.setVerticalSpacing(8)

        hdr = QLabel("Настройки сканера")
        hdr.setStyleSheet(f"font-weight: 700; font-size: 13px; color: {UI_COLORS['text_primary']};")
        gl.addWidget(hdr, 0, 0, 1, 2)

        mode_cb = QComboBox()
        mode_cb.addItem("DEMO (тестовые данные)", "demo")
        mode_cb.addItem("PROD (живой аукцион)", "prod")
        mode_cb.setCurrentIndex(1 if self.config.mode == "prod" else 0)
        mode_cb.setToolTip("DEMO работает без ключей. PROD требует ключи EXBO API (кнопка «🔑 API»).")
        gl.addWidget(QLabel("Режим API:"), 1, 0)
        gl.addWidget(mode_cb, 1, 1)

        speed_cb = QComboBox()
        for k, v in SPEED_PRESETS.items():
            speed_cb.addItem(str(v["label"]), k)
        s_idx = speed_cb.findData(self.config.speed)
        speed_cb.setCurrentIndex(max(0, s_idx))
        speed_cb.setToolTip("Как быстро отправлять запросы к API. «Авто-макс» сам подстраивается под лимиты.")
        gl.addWidget(QLabel("Скорость скана:"), 2, 0)
        gl.addWidget(speed_cb, 2, 1)

        comm_inp = QLineEdit(str(self.config.commission_pct))
        comm_inp.setFixedWidth(80)
        comm_inp.setToolTip("Комиссия аукциона при перепродаже (в STALCRAFT обычно 5%).")
        gl.addWidget(QLabel("Комиссия аукциона %:"), 3, 0)
        gl.addWidget(comm_inp, 3, 1)

        pct_inp = QLineEdit(str(self.config.min_profit_pct))
        pct_inp.setFixedWidth(80)
        pct_inp.setToolTip("Минимальный процент чистой доходности, чтобы лот попал в ленту.")
        gl.addWidget(QLabel("Мин. доходность %:"), 4, 0)
        gl.addWidget(pct_inp, 4, 1)

        snd_chk = QCheckBox("Звуковой сигнал при новых выгодных лотах")
        snd_chk.setChecked(self.config.sound_enabled)
        gl.addWidget(snd_chk, 5, 0, 1, 2)

        sound_cb = QComboBox()
        for sk, slbl in SOUND_PRESETS:
            sound_cb.addItem(slbl, sk)
        cur_snd_idx = sound_cb.findData(self.config.sound_preset)
        sound_cb.setCurrentIndex(max(0, cur_snd_idx))
        gl.addWidget(QLabel("Звук уведомления:"), 6, 0)

        snd_row = QWidget()
        snd_rl = QHBoxLayout(snd_row)
        snd_rl.setContentsMargins(0, 0, 0, 0)
        snd_rl.setSpacing(6)
        snd_rl.addWidget(sound_cb, 1)
        snd_test_btn = QPushButton("▶")
        snd_test_btn.setFixedWidth(30)
        snd_test_btn.setToolTip("Прослушать выбранный звук (перебирает 3 уровня)")
        snd_test_btn.setCursor(Qt.PointingHandCursor)
        snd_rl.addWidget(snd_test_btn)
        gl.addWidget(snd_row, 6, 1)

        custom_snd_row = QWidget()
        cs_rl = QHBoxLayout(custom_snd_row)
        cs_rl.setContentsMargins(0, 0, 0, 0)
        cs_rl.setSpacing(6)
        custom_snd_path = [self.config.sound_custom_path or ""]
        custom_snd_lbl = QLabel(
            Path(custom_snd_path[0]).name if custom_snd_path[0] else "Файл не выбран"
        )
        custom_snd_lbl.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']};")
        custom_snd_btn = QPushButton("Выбрать...")
        custom_snd_btn.setObjectName("pillBtn")
        custom_snd_btn.setCursor(Qt.PointingHandCursor)
        cs_rl.addWidget(custom_snd_lbl, 1)
        cs_rl.addWidget(custom_snd_btn)
        custom_snd_row.setVisible(sound_cb.currentData() == "custom")
        gl.addWidget(custom_snd_row, 7, 0, 1, 2)

        _test_tier = [1]

        def _on_test_sound() -> None:
            t = _test_tier[0]
            _test_tier[0] = 1 if t >= 3 else t + 1
            play_deal_sound(
                preset=str(sound_cb.currentData() or "kawaii"),
                tier=t,
                custom_path=custom_snd_path[0],
            )

        def _on_pick_custom_sound() -> None:
            fp, _ = QFileDialog.getOpenFileName(
                self,
                "Выберите аудиофайл уведомления",
                str(Path(custom_snd_path[0]).parent) if custom_snd_path[0] else "",
                "Аудио (*.wav *.mp3 *.ogg *.m4a);;Все файлы (*)",
            )
            if fp:
                custom_snd_path[0] = fp
                custom_snd_lbl.setText(Path(fp).name)
                play_deal_sound(preset="custom", tier=2, custom_path=fp)

        snd_test_btn.clicked.connect(_on_test_sound)
        custom_snd_btn.clicked.connect(_on_pick_custom_sound)
        sound_cb.currentIndexChanged.connect(
            lambda _i: custom_snd_row.setVisible(sound_cb.currentData() == "custom")
        )

        if hasattr(self, "_guide_banner") and not self._guide_banner.isVisible():
            show_guide_btn = QPushButton("💡 Показать памятку новичка")
            show_guide_btn.setObjectName("pillBtn")
            show_guide_btn.setCursor(Qt.PointingHandCursor)

            def _restore_guide() -> None:
                self._guide_banner.setMaximumHeight(16777215)
                self._guide_banner.setVisible(True)
                fade_in_widget(self._guide_banner, duration_ms=150)
                menu.close()

            show_guide_btn.clicked.connect(_restore_guide)
            gl.addWidget(show_guide_btn, 8, 0, 1, 2)

        def _apply() -> None:
            prev_mode = self.config.mode
            prev_comm = self.config.commission_pct
            prev_pct = self.config.min_profit_pct
            self.config.mode = str(mode_cb.currentData() or "demo")
            self.config.speed = str(speed_cb.currentData() or "auto_max")
            try:
                val = float(comm_inp.text().replace(",", "."))
                if math.isfinite(val):
                    self.config.commission_pct = max(0.0, min(50.0, val))
            except ValueError:
                pass
            try:
                val = float(pct_inp.text().replace(",", "."))
                if math.isfinite(val):
                    self.config.min_profit_pct = max(0.0, min(10_000.0, val))
            except ValueError:
                pass
            self.config.sound_enabled = snd_chk.isChecked()
            self.config.sound_preset = str(sound_cb.currentData() or "kawaii")
            self.config.sound_custom_path = custom_snd_path[0]
            self._save_config(save_credentials=False)
            self.monitor.update_config(self.config)
            self._refresh_mode_badge()
            mode_changed = self.config.mode != prev_mode
            comm_changed = self.config.commission_pct != prev_comm
            pct_changed = self.config.min_profit_pct != prev_pct
            if not self.monitor.is_running:
                self.api.configure(
                    mode=self.config.mode,
                    client_id=self.config.client_id,
                    client_secret=self.config.client_secret,
                    bearer_token=self.config.bearer_token,
                    speed=self.config.speed,
                )
            if mode_changed:
                self.market_page.on_context_changed()
                self.loot_page.on_context_changed()
                self.builds_page.on_context_changed()
                self.buyout_page.on_context_changed()
                self.player_page.on_context_changed()
                self.hideout_page.on_context_changed()
            elif comm_changed:
                self.loot_page.on_context_changed()
                self.buyout_page.on_context_changed()
                self.hideout_page._recalculate_and_render()
            if mode_changed or comm_changed or pct_changed:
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
            if self._cat_tree_dirty:
                self._cat_tree_dirty = False
                self._rebuild_category_tree()
            fade_in_widget(self._side_panel, duration_ms=140, start_opacity=0.82)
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
            self.hideout_page.on_context_changed()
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
        new_profit = _parse_shorthand_profit(self._min_profit_inp.text())
        try:
            new_rel = max(0, min(100, int(self._min_rel_inp.text().strip() or "0")))
        except ValueError:
            new_rel = 0
        if new_profit == self.config.min_profit_total and new_rel == self.config.min_reliability:
            return
        self.config.min_profit_total = new_profit
        self.config.min_reliability = new_rel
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
        show_toast(self, "Фильтры сброшены", kind="info")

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
        self._refresh_mode_badge()
        self._sync_preset_highlight()

    def _sync_config_from_ui(self) -> None:
        self._on_profit_rel_changed()

    def _flush_config_save(self) -> None:
        save_creds = self._pending_save_credentials
        self._pending_save_credentials = False
        if hasattr(self, "_save_config_timer") and self._save_config_timer.isActive():
            self._save_config_timer.stop()
        self.config.save(
            self.config_path,
            credentials_path=self.credentials_path,
            save_credentials=save_creds,
        )

    def _save_config(self, *, save_credentials: bool = False, immediate: bool = False) -> None:
        if save_credentials:
            self._pending_save_credentials = True
        if immediate or save_credentials or not hasattr(self, "_save_config_timer"):
            self._flush_config_save()
            return
        self._save_config_timer.start()

    def _set_status_safe(self, msg: str) -> None:
        self._status_lbl.setText(msg)

    def switch_page(self, page_name: str) -> None:
        if page_name not in ("monitor", "market", "loot", "builds", "buyout", "player", "hideout"):
            return
        self._active_page = page_name
        _PAGE_META = {
            "monitor": ("Сканер аукциона", "STALZONE · поиск выгодных лотов в реальном времени"),
            "market": ("Рынок и аналитика", "Графики продаж, стакан актуальных лотов и динамика цен"),
            "loot": ("Оценка лута", "Распознавание инвентаря и сравнение: Аукцион vs Скупщик"),
            "builds": ("Конструктор сборок", "Подбор артефактов, контейнеров, брони и расчёт стоимости"),
            "buyout": ("Калькулятор скупки", "Быстрый расчёт офферов и генератор прайс-листов в чат"),
            "player": ("Профиль игрока и клана", "Поиск персонажа, статистика, достижения и состав клана"),
            "hideout": ("Крафт в убежище", "Мониторинг ингредиентов и готовых крафтов · расчёт чистой прибыли и ROI"),
        }
        if hasattr(self, "_page_title_lbl") and page_name in _PAGE_META:
            t_txt, s_txt = _PAGE_META[page_name]
            self._page_title_lbl.setText(t_txt)
            self._page_sub_lbl.setText(s_txt)
        self._tab_monitor.setChecked(page_name == "monitor")
        self._tab_market.setChecked(page_name == "market")
        self._tab_loot.setChecked(page_name == "loot")
        self._tab_builds.setChecked(page_name == "builds")
        self._tab_buyout.setChecked(page_name == "buyout")
        self._tab_player.setChecked(page_name == "player")
        self._tab_hideout.setChecked(page_name == "hideout")
        prev_idx = self._pages.currentIndex()
        if page_name == "monitor":
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self.hideout_page.set_active(False)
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
            self.hideout_page.set_active(False)
            self._pages.setCurrentIndex(1)
            if self._market_cat_dirty:
                self._market_cat_dirty = False
                self.market_page.refresh_catalog()
            self.market_page.set_active(True)
        elif page_name == "loot":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self.hideout_page.set_active(False)
            self._pages.setCurrentIndex(2)
            self.loot_page.set_active(True)
        elif page_name == "builds":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self.hideout_page.set_active(False)
            self._pages.setCurrentIndex(3)
            self.builds_page.set_active(True)
        elif page_name == "buyout":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.player_page.set_active(False)
            self.hideout_page.set_active(False)
            self._pages.setCurrentIndex(4)
            self.buyout_page.set_active(True)
        elif page_name == "player":
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.hideout_page.set_active(False)
            self._pages.setCurrentIndex(5)
            self.player_page.set_active(True)
        else:
            self._snow.set_paused(True)
            self.market_page.set_active(False)
            self.loot_page.set_active(False)
            self.builds_page.set_active(False)
            self.buyout_page.set_active(False)
            self.player_page.set_active(False)
            self._pages.setCurrentIndex(6)
            self.hideout_page.set_active(True)

        # AnimatedStackedWidget handles page transition automatically on setCurrentIndex

    def _animate_page_enter(self, widget: QWidget | None) -> None:
        """Delegate gentle page-enter settle to shared fade_in_widget helper."""
        fade_in_widget(widget, duration_ms=150, start_opacity=0.88)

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
        checked_set = self._cat_checked_by_cat.get(cat_key, set())

        total = 0
        selected = 0
        if cat_node.childCount() == 0 and (cat_key, "") in self._cat_pending_items:
            all_ids = self._cat_all_ids_by_cat.get(cat_key, [])
            total = len(all_ids)
            selected = sum(1 for iid in all_ids if iid in checked_set)
        else:
            for i in range(cat_node.childCount()):
                ch = cat_node.child(i)
                ch_meta = ch.data(0, Qt.UserRole)
                if isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "sub":
                    sub_key = ch_meta[2] if len(ch_meta) >= 3 else ""
                    sub_ru = ch_meta[3] if len(ch_meta) >= 4 else ""
                    pending = self._cat_pending_items.get((cat_key, sub_key))
                    if pending is not None:
                        sub_tot = len(pending)
                        sub_sel = sum(1 for it in pending if it.item_id in checked_set)
                    else:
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
        total = self._cat_total_items_count
        selected = sum(len(s) for s in self._cat_checked_by_cat.values())
        self._cat_summary_lbl.setText(f"Выбрано: {selected} из {total} предм.")

    def _materialize_node_items(self, node: QTreeWidgetItem, cat_key: str, sub_key: str) -> None:
        pending = self._cat_pending_items.pop((cat_key, sub_key), None)
        if not pending:
            return
        checked_set = self._cat_checked_by_cat.get(cat_key, set())
        prev_updating = self._updating_cat_tree
        self._updating_cat_tree = True
        try:
            for it in pending:
                item_node = QTreeWidgetItem(node)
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
                item_node.setCheckState(0, Qt.Checked if it.item_id in checked_set else Qt.Unchecked)
                self._cat_item_nodes[it.item_id] = item_node
        finally:
            self._updating_cat_tree = prev_updating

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
            self._cat_pending_items.clear()
            self._cat_checked_by_cat.clear()
            self._cat_all_ids_by_cat.clear()
            self._cat_total_items_count = 0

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
                all_ids: list[str] = []
                checked_ids: set[str] = set()

                if not subgroups:
                    cat_node.setCheckState(0, Qt.Checked if cat_active else Qt.Unchecked)
                    cat_node.setText(0, f"{cat_ru} (0)")
                    self._cat_all_ids_by_cat[cat_key] = all_ids
                    self._cat_checked_by_cat[cat_key] = checked_ids
                    continue

                is_flat = len(subgroups) == 1 and subgroups[0][0] == ""
                for sub_key, sub_ru, sub_items in subgroups:
                    for it in sub_items:
                        all_ids.append(it.item_id)
                        if cat_active and (allowed_ids is None or it.item_id in allowed_ids):
                            checked_ids.add(it.item_id)

                    if is_flat:
                        self._cat_pending_items[(cat_key, "")] = list(sub_items)
                        if sub_items:
                            cat_node.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                    else:
                        parent_node = QTreeWidgetItem(cat_node)
                        parent_node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                        parent_node.setData(0, Qt.UserRole, ("sub", cat_key, sub_key, sub_ru))
                        parent_node.setFont(0, sub_font)
                        parent_node.setForeground(0, sub_fg)
                        self._cat_sub_nodes[(cat_key, sub_key)] = parent_node
                        self._cat_pending_items[(cat_key, sub_key)] = list(sub_items)
                        if sub_items:
                            parent_node.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

                self._cat_all_ids_by_cat[cat_key] = all_ids
                self._cat_checked_by_cat[cat_key] = checked_ids
                self._cat_total_items_count += len(all_ids)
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
            if kind == "cat":
                want_checked = item.checkState(0) != Qt.Unchecked
                target = Qt.Checked if want_checked else Qt.Unchecked
                if want_checked:
                    self._cat_checked_by_cat[cat_key] = set(self._cat_all_ids_by_cat.get(cat_key, []))
                else:
                    self._cat_checked_by_cat[cat_key] = set()
                self._set_subtree_check_state(item, target)
            elif kind == "sub":
                sub_key = meta[2] if len(meta) >= 3 else ""
                want_checked = item.checkState(0) != Qt.Unchecked
                target = Qt.Checked if want_checked else Qt.Unchecked
                checked_set = self._cat_checked_by_cat.setdefault(cat_key, set())
                pending = self._cat_pending_items.get((cat_key, sub_key))
                if pending is not None:
                    for it in pending:
                        if want_checked:
                            checked_set.add(it.item_id)
                        else:
                            checked_set.discard(it.item_id)
                else:
                    for j in range(item.childCount()):
                        ch_meta = item.child(j).data(0, Qt.UserRole)
                        if isinstance(ch_meta, tuple) and len(ch_meta) >= 3:
                            if want_checked:
                                checked_set.add(ch_meta[2])
                            else:
                                checked_set.discard(ch_meta[2])
                self._set_subtree_check_state(item, target)
            elif kind == "item" and len(meta) >= 3:
                checked_set = self._cat_checked_by_cat.setdefault(cat_key, set())
                if item.checkState(0) == Qt.Checked:
                    checked_set.add(meta[2])
                else:
                    checked_set.discard(meta[2])
            if cat_key:
                self._refresh_cat_node_state(cat_key)
        finally:
            self._updating_cat_tree = False

        self._on_cats_changed()

    def _on_cat_node_expanded(self, node: QTreeWidgetItem) -> None:
        meta_node = node.data(0, Qt.UserRole)
        if isinstance(meta_node, tuple) and len(meta_node) >= 2:
            if meta_node[0] == "cat":
                self._materialize_node_items(node, meta_node[1], "")
            elif meta_node[0] == "sub" and len(meta_node) >= 3:
                self._materialize_node_items(node, meta_node[1], meta_node[2])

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

                pending_flat = self._cat_pending_items.get((cat_key, ""))
                if pending_flat is not None:
                    has_flat_match = cat_match or any(item_matches_query(it, q) for it in pending_flat)
                    if has_flat_match:
                        self._materialize_node_items(cat_node, cat_key, "")

                any_child_visible = False
                for i in range(cat_node.childCount()):
                    ch = cat_node.child(i)
                    ch_meta = ch.data(0, Qt.UserRole)
                    if isinstance(ch_meta, tuple) and ch_meta and ch_meta[0] == "sub":
                        sub_key = ch_meta[2] if len(ch_meta) >= 3 else ""
                        sub_ru = (ch_meta[3] if len(ch_meta) >= 4 else "").lower()
                        sub_match = cat_match or (q in sub_ru) or (q in sub_key.lower())

                        pending_sub = self._cat_pending_items.get((cat_key, sub_key))
                        if pending_sub is not None:
                            has_sub_match = sub_match or any(item_matches_query(it, q) for it in pending_sub)
                            if has_sub_match:
                                self._materialize_node_items(ch, cat_key, sub_key)
                            else:
                                ch.setHidden(True)
                                continue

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
            all_ids = self._cat_all_ids_by_cat.get(cat_key, [])
            if not all_ids:
                if cat_node.checkState(0) == Qt.Checked:
                    new_selected.append(cat_key)
                    if cat_key in self.config.category_selected_items:
                        new_overrides[cat_key] = list(self.config.category_selected_items[cat_key])
                continue
            checked_set = self._cat_checked_by_cat.get(cat_key, set())
            checked_ids = [iid for iid in all_ids if iid in checked_set]
            if len(checked_ids) == len(all_ids):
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
                if state:
                    self._cat_checked_by_cat[cat_key] = set(self._cat_all_ids_by_cat.get(cat_key, []))
                else:
                    self._cat_checked_by_cat[cat_key] = set()
                self._set_subtree_check_state(cat_node, target)
                self._refresh_cat_node_state(cat_key)
        finally:
            self._updating_cat_tree = False
        self._on_cats_changed()

    def _clear_dead_cache(self) -> None:
        removed = self.cache.clear_dead()
        threading.Thread(target=self.cache.save, daemon=True, name="cache-save").start()
        msg = f"Кэш пустых предметов очищен ({removed} записей)."
        self._status_lbl.setText(msg)
        show_toast(self, msg, kind="success")

    def _refresh_category_labels(self) -> None:
        if self._side_panel.isVisible():
            self._cat_tree_dirty = False
            self._rebuild_category_tree()
            self._refresh_search_results()
        else:
            self._cat_tree_dirty = True
            self._update_cat_summary()
        if self._active_page == "market":
            self._market_cat_dirty = False
            self.market_page.refresh_catalog()
        else:
            self._market_cat_dirty = True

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
        show_toast(self, f"Добавлено в Избранное: {item.name_ru}", kind="success")

    def _remove_from_watchlist(self) -> None:
        row = self._wl_lb.currentRow()
        if row < 0 or row >= len(self._watchlist_ids):
            return
        item_id = self._watchlist_ids[row]
        it = self.catalog.by_id.get(item_id)
        self.config.watchlist.pop(item_id, None)
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._refresh_watchlist_box()
        self.market_page.on_watchlist_changed()
        show_toast(self, f"Удалено из Избранного: {it.name_ru if it else item_id}", kind="info")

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
        for stale in [k for k in self._deal_end_time_overrides if k not in active_keys]:
            del self._deal_end_time_overrides[stale]
        for d in deals:
            if d.lot_key not in self._first_seen_ts:
                self._first_seen_ts[d.lot_key] = now
        self.deals = list(deals)
        if self._active_page != "monitor" or (throttle and self._is_window_hidden_or_minimized()):
            self._deals_render_dirty = True
            return
        if throttle:
            now_mono = time.monotonic()
            min_render_gap = 0.80 if self.isActiveWindow() else 2.0
            if self._has_been_shown and (now_mono - self._last_deals_render_mono) < min_render_gap:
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
        changed_time = False
        for d in self.deals:
            if d.end_time_iso:
                new_str = format_remaining_time(d.end_time_iso)
                if new_str == "истёк":
                    removed_any = True
                    self._deal_end_time_overrides.pop(d.lot_key, None)
                    continue
                prev_str = self._deal_end_time_overrides.get(d.lot_key, d.end_time_str)
                if new_str != prev_str:
                    self._deal_end_time_overrides[d.lot_key] = new_str
                    changed_time = True
            kept.append(d)
        self._deals_model.set_end_time_overrides(self._deal_end_time_overrides)
        if removed_any:
            self.deals = kept
            if self._active_page != "monitor" or self._is_window_hidden_or_minimized():
                self._deals_render_dirty = True
            else:
                self._render_deals()
        elif (
            changed_time
            and self._active_page == "monitor"
            and self._deals_model.rowCount() > 0
            and not self._is_window_hidden_or_minimized()
        ):
            self._deals_view.viewport().update()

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
        self._sync_preset_highlight()
        self._update_summary_pills()
        if not self._visible_deals:
            self._update_empty_card_state()

        # Skip model reset if the visible deals list & visual config are unchanged
        render_sig = (
            self._inspected_lot_key,
            self._sort_col,
            self._sort_desc,
            self.config.commission_pct,
            self.config.snow_enabled,
            tuple(
                (d.lot_key, d.buyout_price, int(d.profit_total), d.reliability_score)
                for d in self._visible_deals
            ),
        )
        self._deals_model.set_end_time_overrides(self._deal_end_time_overrides)
        if getattr(self, "_last_rendered_deals_sig", None) == render_sig and (self._deals_model.rowCount() > 0) == bool(self._visible_deals):
            return
        self._last_rendered_deals_sig = render_sig

        if not self._visible_deals:
            self._deals_model.set_entries(
                [],
                selected_lot_key=self._inspected_lot_key,
                commission_pct=self.config.commission_pct,
                snow_enabled=self.config.snow_enabled,
            )
            self._deals_view.setVisible(False)
            self._empty_card.setVisible(True)
            return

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

        def _make_entry(kind: str, d: DealResult) -> _DealRowEntry:
            it = self.catalog.by_id.get(d.item_id)
            cat = d.category or (it.category if it is not None else "")
            col = d.item_color if d.category else (it.color if it is not None else d.item_color)
            qlt = d.tier[0] if cat == "artefact" else None
            rkey = resolve_rarity_tier(cat, col, qlt=qlt) or "DEFAULT"
            pcfg = RARITY_PALETTE.get(rkey, RARITY_PALETTE["DEFAULT"])
            m_roll = _ROLL_RE.search(d.display_name)
            r_txt = f"ролл {m_roll.group(1)}%" if m_roll else ""
            fs_ts = self._first_seen_ts.get(d.lot_key, now)
            rec_ts = self._deal_recency_ts(d) if d.start_time_iso else fs_ts
            return _DealRowEntry(
                kind=kind,
                deal=d,
                item=it,
                rarity_key=rkey,
                palette_cfg=pcfg,
                cat_short=CAT_SHORT_MAP.get(cat, "ПРОЧ"),
                rarity_name=RARITY_FULL_RU.get(rkey, "Обычный"),
                roll_txt=r_txt,
                recency_ts=rec_ts,
                first_seen_ts=fs_ts,
            )

        rows: list[_DealRowEntry] = []
        if featured:
            rows.append(_DealRowEntry(kind="header", header_text=f"🔥 СВЕЖИЕ ВЫГОДНЫЕ ЛОТЫ · {len(featured)}", header_muted=False))
            for d in featured:
                rows.append(_make_entry("featured", d))
        if earlier:
            rows.append(_DealRowEntry(kind="header", header_text=f"🕒 РАНЕЕ НАЙДЕННЫЕ · {len(earlier)}", header_muted=True))
            for d in earlier:
                rows.append(_make_entry("earlier", d))

        vbar = self._deals_view.verticalScrollBar()
        prev_scroll = vbar.value() if vbar is not None else 0
        self._empty_card.setVisible(False)
        self._deals_view.setVisible(True)
        self._deals_model.set_entries(
            rows,
            selected_lot_key=self._inspected_lot_key,
            commission_pct=self.config.commission_pct,
            snow_enabled=self.config.snow_enabled,
        )
        if vbar is not None and prev_scroll > 0:
            vbar.setValue(min(prev_scroll, vbar.maximum()))

    def _on_icon_ready(self, item_id: str) -> None:
        self._deals_model.notify_icon_ready(item_id)
        node = self._cat_item_nodes.get(item_id)
        if node is not None:
            pix = self.icon_loader.get_pixmap(item_id, 16, fetch_if_missing=False)
            if pix is not None:
                node.setIcon(0, QIcon(pix))

    def _update_deal_selection(self) -> None:
        self._deals_model.set_selected_lot_key(self._inspected_lot_key)

    def _on_deal_clicked(self, deal: DealResult) -> None:
        if self._ob_panel.isVisible() and self._inspected_lot_key == deal.lot_key:
            self._close_order_book()
            return
        self._inspected_item_id = deal.item_id
        self._inspected_item_name = deal.item_name
        self._inspected_tier = deal.tier
        self._inspected_lot_key = deal.lot_key
        self._inspected_market_unit = deal.market_unit
        self._inspected_market_source = deal.market_source
        self._inspected_from_deal = True
        self._ob_same_tier_chk.setEnabled(True)
        was_hidden = not self._ob_panel.isVisible()
        self._ob_panel.setVisible(True)
        if was_hidden:
            fade_in_widget(self._ob_panel, duration_ms=140, start_opacity=0.82)
        self._render_order_book()
        self._update_deal_selection()

    def _on_deal_double_clicked(self, deal: DealResult) -> None:
        QApplication.clipboard().setText(deal.item_name)
        self._status_lbl.setText(f"Скопировано в буфер обмена: {deal.item_name}")
        show_toast(self, f"Скопировано: {deal.item_name}", kind="success")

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
        was_hidden = not self._ob_panel.isVisible()
        self._ob_panel.setVisible(True)
        if was_hidden:
            fade_in_widget(self._ob_panel, duration_ms=140, start_opacity=0.82)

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
            if not self._ob_stop_event.is_set():
                try:
                    self._ob_fetch_done.emit(req_seq, err)
                except RuntimeError:
                    pass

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
        item_id = self._inspected_item_id
        if not item_id:
            self._ob_table.setRowCount(0)
            self._ob_hist_table.setRowCount(0)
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

        title_fg = "#f3f1ed"
        if item is not None:
            if item.category == "artefact":
                if only_tier is not None:
                    title_fg = get_rarity_hex("artefact", item.color, qlt=only_tier[0]) or "#f3f1ed"
            else:
                title_fg = get_rarity_hex(item.category, item.color) or "#f3f1ed"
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
            self._ob_table.setRowCount(0)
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
            show_toast(self, f"Скопировано: {self._inspected_item_name}", kind="success")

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
            self._refresh_mode_badge()
            show_toast(self, "Настройки EXBO API сохранены", kind="success")

        dlg = QtApiSettingsDialog(self, self.config, self.api, _on_save)
        dlg.exec()

    def _start_silent_update_check(self) -> None:
        def _w() -> None:
            try:
                res = check_for_updates(APP_VERSION)
                if not self._did_shutdown:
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
            self._start_stopping = True
            self.monitor.stop()
            self._sync_start_btn_text()
            self._set_pulse_state("paused")
            self._pill_speed.set_value("остановка...", accent=UI_COLORS["amber_soft"])
            return
        self._sync_config_from_ui()
        if not self._ensure_prod_credentials():
            return
        self._start_stopping = False
        self._start_btn.setProperty("running", "true")
        self._start_btn.style().unpolish(self._start_btn)
        self._start_btn.style().polish(self._start_btn)
        self._set_pulse_state("running")
        self._pill_speed.set_value("старт...", accent=UI_COLORS["green_soft"])
        self.monitor.start(self.config)
        self._sync_start_btn_text()
        self._update_empty_card_state()
        self._sync_poll_timer_interval()
        show_toast(self, "Сканер запущен", kind="success")

    def _apply_progress_ui(self, latest_progress: tuple) -> None:
        self._last_progress_render_mono = time.monotonic()
        checked, total, skipped, found, rps, cur_name, rem, lim = latest_progress[1:9]
        cd = float(latest_progress[9]) if len(latest_progress) > 9 else 0.0
        pct = int((checked / max(1, total)) * 100.0)
        if self._progress.value() != pct:
            self._progress.setValue(pct)

        # Safely read optional extended speed/ETA metrics from progress[10] or monitor.scan_metrics
        metrics = (
            latest_progress[10]
            if len(latest_progress) > 10 and isinstance(latest_progress[10], dict)
            else (getattr(self.monitor, "scan_metrics", None) or {})
        )
        if not isinstance(metrics, dict):
            metrics = {}
        ips = metrics.get("items_per_sec")
        eta_sec = metrics.get("eta_sec")
        skipped_tot = metrics.get("skipped_total")
        cache_hit = metrics.get("cache_hit_pct")
        eta_txt = ""
        if isinstance(eta_sec, (int, float)) and eta_sec > 0:
            eta_i = int(round(eta_sec))
            eta_txt = f" · ~{eta_i // 60}м {eta_i % 60:02d}с" if eta_i >= 60 else f" · ~{eta_i}с"

        skip_display = int(skipped_tot) if isinstance(skipped_tot, (int, float)) and skipped_tot > skipped else skipped
        cache_txt = f" | Кэш: {float(cache_hit):.0f}%" if isinstance(cache_hit, (int, float)) and cache_hit > 0 else ""
        rl_txt = f" | Лимит API: {rem}/{lim}" if rem is not None and lim is not None else ""
        if cd >= 0.5:
            self._set_pulse_state("paused")
            self._pill_speed.set_value(f"пауза {cd:.0f}с", accent=UI_COLORS["amber_soft"])
            self._status_lbl.setText(
                f"Проверено {checked}/{total} | Пауза лимита {cd:.0f}с{rl_txt} | Найдено: {found} | {cur_name}"
            )
        else:
            self._set_pulse_state("running")
            speed_str = (
                f"{float(ips):.1f} пр/с{eta_txt}"
                if isinstance(ips, (int, float)) and ips > 0
                else f"~{rps:.1f} запр/с{eta_txt}"
            )
            self._pill_speed.set_value(speed_str, accent=UI_COLORS["green_soft"])
            self._status_lbl.setText(
                f"Проверено {checked}/{total} (пропущено: {skip_display}) | {speed_str}{cache_txt}{rl_txt} | Найдено: {found} | {cur_name}"
            )

    def _poll_events(self) -> None:
        cat_dirty = False
        stopped_seen = False
        latest_progress = None
        latest_deals = None
        total_new_deals = 0
        error_msgs: list[str] = []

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
                    msg = str(ev[1])
                    if msg not in error_msgs:
                        error_msgs.append(msg)
                elif kind == "stopped":
                    stopped_seen = True
                    self._start_stopping = False
                    self._start_btn.setProperty("running", "false")
                    self._start_btn.style().unpolish(self._start_btn)
                    self._start_btn.style().polish(self._start_btn)
                    self._sync_start_btn_text()
                    self._set_pulse_state("idle")
                    self._pill_speed.set_value("пауза", accent=UI_COLORS["text_secondary"])
                    self._update_empty_card_state()
                    self._sync_poll_timer_interval()
                    show_toast(self, "Сканер остановлен", kind="info")
        except queue.Empty:
            pass

        if error_msgs:
            self._set_pulse_state("error")
            shown_err = error_msgs[-1] if len(error_msgs) == 1 else f"{error_msgs[-1]}\n(+ ещё {len(error_msgs) - 1} ошибок)"
            self._status_lbl.setText(f"Ошибка: {error_msgs[-1]}")
            QMessageBox.critical(self, "Ошибка API", shown_err)

        if latest_deals is not None:
            self.populate_deals(latest_deals, throttle=True)
            if total_new_deals > 0 and self.config.sound_enabled:
                best_tier = 1
                for d in latest_deals[: max(1, total_new_deals)]:
                    best_tier = max(best_tier, deal_sound_tier(d))
                play_deal_sound(
                    preset=self.config.sound_preset,
                    tier=best_tier,
                    custom_path=self.config.sound_custom_path,
                )
        elif (
            self._deals_render_dirty
            and self._active_page == "monitor"
            and not self._is_window_hidden_or_minimized()
            and (
                (time.monotonic() - self._last_deals_render_mono)
                >= (0.80 if self.isActiveWindow() else 2.0)
            )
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
        self._save_config_timer.stop()
        self._ob_stop_event.set()
        self.market_page.shutdown()
        self.loot_page.shutdown()
        self.builds_page.shutdown()
        self.buyout_page.shutdown()
        self.player_page.shutdown()
        self.hideout_page.shutdown()
        self.icon_loader.shutdown()
        self._sync_config_from_ui()
        self._flush_config_save()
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
