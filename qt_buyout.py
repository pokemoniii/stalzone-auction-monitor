"""PySide6 5th Tab: Buyout Calculator & Chat Price-List (💰 Скупка)."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import uuid
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from analyzer import QUALITY_NAMES, DiskCache
from api_client import StalzoneApiClient
from buyout_engine import (
    DISCOUNT_MODE_FROM_AUCTION,
    DISCOUNT_MODE_NET_PROFIT,
    ROUNDING_MODES,
    STACKABLE_CATEGORIES,
    BuyoutItem,
    BuyoutList,
    evaluate_buyout_item,
    fetch_buyout_prices,
    format_buyout_variant,
    format_chat_price,
    format_chat_spam_message,
    format_deal_offer_message,
    item_supports_quality,
    item_supports_upgrade,
    load_buyout_lists,
    parse_bulk_item_lines,
    recalculate_list_with_market_data,
    save_buyout_lists,
    summarize_buyout_list,
)
from catalog import QUALITY_UI_HEX, ItemCatalog, ItemInfo, get_rarity_hex
from icon_loader import ItemIconLoader, make_fallback_pixmap
from monitor import MonitorConfig
from qt_market import FlowLayout
from ui_helpers import (
    UI_COLORS,
    AnimatedStackedWidget,
    EmptyStateCard,
    InfoBanner,
    StatusPulseDot,
    fade_in_widget,
    fmt_rub,
    format_rich_tooltip,
    make_pill_style,
    show_toast,
)


DISCOUNT_PRESETS: tuple[float, ...] = (10.0, 15.0, 20.0, 25.0)


def _set_ss_if_changed(widget: QWidget, stylesheet: str) -> None:
    """Apply stylesheet only when it changed to avoid redundant QSS re-parsing."""
    if widget.property("_last_ss") != stylesheet:
        widget.setProperty("_last_ss", stylesheet)
        widget.setStyleSheet(stylesheet)


def _animations_enabled() -> bool:
    return os.environ.get("QT_QPA_PLATFORM") != "offscreen"


def _fade_in_dialog(dlg: QDialog, duration_ms: int = 130) -> None:
    """Subtle non-blocking windowOpacity fade-in for modal dialogs."""
    if not _animations_enabled():
        return
    dlg.setWindowOpacity(0.0)
    anim = QPropertyAnimation(dlg, b"windowOpacity", dlg)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    dlg._fade_anim = anim  # type: ignore[attr-defined]
    anim.start(QPropertyAnimation.DeleteWhenStopped)


def _build_buyout_qss() -> str:
    c = UI_COLORS
    return f"""
QWidget#buyoutRoot {{
    background-color: {c["bg_app"]};
    color: {c["text_primary"]};
    font-family: 'Segoe UI', system-ui, sans-serif;
    font-size: 13px;
}}
QFrame#buyoutTopBar {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 11px;
}}
QFrame#buyoutCfgBar {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 11px;
}}
QFrame#buyoutAddBar {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 11px;
}}
QFrame#buyoutCard {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#buyoutMetricTile {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
}}
QWidget#buyoutInlineWrap, QWidget#buyoutCellWrap {{
    background: transparent;
}}
QFrame#buyoutSegWrap {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
}}
QPushButton#buyoutListTab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    color: {c["text_secondary"]};
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 700;
}}
QPushButton#buyoutListTab:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface_alt"]};
    border-color: {c["border_subtle"]};
}}
QPushButton#buyoutListTab:checked {{
    background-color: rgba(59, 130, 246, 0.20);
    border: 1px solid rgba(96, 165, 250, 0.58);
    color: #ffffff;
}}
QPushButton#buyoutSegBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: {c["text_secondary"]};
    padding: 5px 11px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#buyoutSegBtn:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_hover"]};
}}
QPushButton#buyoutSegBtn:checked {{
    background-color: #f5b82e;
    border: 1px solid #fcd34d;
    color: {c["bg_app"]};
}}
QPushButton#buyoutSegBtn:checked:hover {{
    background-color: #fbbf24;
    border: 1px solid #fde68a;
    color: {c["bg_app"]};
}}
QPushButton#buyoutIconBtn {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    color: {c["text_secondary"]};
    font-size: 13px;
    font-weight: 700;
    padding: 0px;
}}
QPushButton#buyoutIconBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
    color: {c["text_primary"]};
}}
QPushButton#buyoutIconBtn:disabled {{
    color: {c["text_disabled"]};
    border-color: {c["border_subtle"]};
}}
QPushButton#buyoutPrimaryBtn {{
    background-color: {c["copper"]};
    border: 1px solid {c["copper_soft"]};
    border-radius: 8px;
    color: #16130b;
    font-size: 13px;
    font-weight: 700;
    padding: 6px 14px;
}}
QPushButton#buyoutPrimaryBtn:hover {{
    background-color: {c["copper_soft"]};
    border-color: #f4dfb5;
}}
QPushButton#buyoutPrimaryBtn:disabled {{
    background-color: {c["bg_surface_alt"]};
    border-color: {c["border"]};
    color: {c["text_disabled"]};
}}
QPushButton#buyoutGreenBtn {{
    background-color: {c["green"]};
    border: 1px solid {c["green_soft"]};
    border-radius: 8px;
    color: #0b1912;
    font-size: 13px;
    font-weight: 700;
    padding: 6px 14px;
}}
QPushButton#buyoutGreenBtn:hover {{
    background-color: #22c55e;
    border-color: #86efac;
}}
QPushButton#buyoutCyanBtn {{
    background-color: #0f766e;
    border: 1px solid #2dd4bf;
    border-radius: 8px;
    color: #ffffff;
    font-size: 13px;
    font-weight: 700;
    padding: 7px 14px;
}}
QPushButton#buyoutCyanBtn:hover {{
    background-color: #14b8a6;
    border-color: #5eead4;
}}
QPushButton#buyoutCyanBtn:disabled {{
    background-color: {c["bg_surface_alt"]};
    border-color: {c["border"]};
    color: {c["text_disabled"]};
}}
QPushButton#buyoutOfferBtn {{
    background-color: rgba(22, 163, 74, 0.28);
    border: 1px solid rgba(74, 222, 128, 0.56);
    border-radius: 8px;
    color: #dcfce7;
    font-size: 12px;
    font-weight: 700;
    padding: 6px 14px;
}}
QPushButton#buyoutOfferBtn:hover {{
    background-color: rgba(22, 163, 74, 0.45);
    border-color: {c["green_soft"]};
    color: #ffffff;
}}
QPushButton#buyoutOfferBtn:disabled {{
    background-color: {c["bg_surface_alt"]};
    border-color: {c["border_subtle"]};
    color: {c["text_disabled"]};
}}
QPushButton#buyoutSubtleBtn {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 700;
    padding: 6px 12px;
}}
QPushButton#buyoutSubtleBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
    color: #ffffff;
}}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    font-size: 13px;
    font-weight: 600;
    padding: 4px 8px;
    min-height: 24px;
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: #545864;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {c["blue_soft"]};
    background-color: #151a26;
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background-color: #0f1013;
    border-color: {c["border_subtle"]};
    color: {c["text_disabled"]};
}}
QCheckBox {{
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 600;
    spacing: 7px;
    padding: 3px 6px;
}}
QTableWidget#buyoutTable {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 11px;
    color: {c["text_primary"]};
    outline: none;
}}
QTableWidget#buyoutTable::item {{
    border-bottom: 1px solid {c["border_subtle"]};
    padding: 0px;
}}
QTableWidget#buyoutTable::item:hover {{
    background-color: rgba(59, 130, 246, 0.08);
}}
QTableWidget#buyoutTable::item:selected {{
    background-color: {c["bg_selected"]};
}}
QTableWidget#buyoutTable QHeaderView::section {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_secondary"]};
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.4px;
    border: none;
    border-bottom: 1px solid {c["border"]};
    padding: 9px 10px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 9px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #313a50;
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #464b58;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
"""


def _build_modal_qss() -> str:
    c = UI_COLORS
    return f"""
QDialog {{
    background-color: {c["bg_app"]};
    color: {c["text_primary"]};
    font-family: 'Segoe UI', system-ui, sans-serif;
    font-size: 13px;
}}
QLabel {{
    color: {c["text_primary"]};
}}
QLineEdit, QTextEdit {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    font-size: 13px;
    padding: 7px 10px;
}}
QLineEdit:focus, QTextEdit:focus {{
    border-color: {c["blue_soft"]};
}}
QListWidget {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    font-size: 13px;
    outline: none;
}}
QListWidget::item {{
    padding: 7px 10px;
    border-bottom: 1px solid {c["border_subtle"]};
}}
QListWidget::item:selected {{
    background-color: {c["bg_selected"]};
    color: #ffffff;
}}
QListWidget::item:hover {{
    background-color: {c["bg_hover"]};
}}
QPushButton {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 8px;
    color: {c["text_primary"]};
    font-size: 13px;
    font-weight: 700;
    padding: 6px 14px;
}}
QPushButton:hover {{
    background-color: {c["bg_hover"]};
    border-color: #5c606d;
}}
"""


_BUYOUT_PAGE_QSS = _build_buyout_qss()
_MODAL_QSS = _build_modal_qss()


class _ReadableChatPreview(QTextEdit):
    """Multi-line readable chat preview box that also exposes .text() like QLineEdit."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFixedHeight(54)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setPlaceholderText("Здесь появится готовый текст для торгового чата...")
        self.setStyleSheet(
            f"QTextEdit {{ background-color: {UI_COLORS['bg_input']}; border: 1px solid {UI_COLORS['border_strong']}; "
            f"border-radius: 9px; color: {UI_COLORS['text_primary']}; "
            "font-family: 'Consolas', 'Cascadia Mono', monospace; "
            "font-size: 13px; font-weight: 600; padding: 6px 10px; }"
        )

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, value: str) -> None:  # noqa: N802
        self.setPlainText(value)


class BulkPasteDialog(QDialog):
    """Dialog to quickly paste a multi-line list of items & quantities into the buyout table."""

    def __init__(self, catalog: ItemCatalog, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.parsed_items: list[BuyoutItem] = []
        self.setWindowTitle("Добавить предметы списком")
        self.resize(580, 480)
        self.setStyleSheet(_MODAL_QSS)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hint = QLabel(
            "Вставьте список предметов (по одному на строку или через «;»).\n"
            "Можно указывать количество, редкость и заточку, например:\n"
            "  • Аммиак 200\n"
            "  • Кисель искл +15\n"
            "  • Протоартефакт редк x25"
        )
        hint.setStyleSheet("color: #cbd5e1; font-size: 13px; line-height: 1.4;")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(150)
        self._preview_timer.timeout.connect(self._update_preview)

        self._text = QTextEdit()
        self._text.setPlaceholderText("Аммиак 200\nКисель искл +15\nПротоартефакт редк 10")
        self._text.textChanged.connect(self._on_text_changed)
        lay.addWidget(self._text, 1)

        self._preview_lbl = QLabel("Распознано: 0")
        self._preview_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600;")
        self._preview_lbl.setWordWrap(True)
        lay.addWidget(self._preview_lbl)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = btns.button(QDialogButtonBox.Ok)
        self._ok_btn.setText("Добавить в список")
        self._ok_btn.setEnabled(False)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._text.setFocus()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        _fade_in_dialog(self, 130)

    def _on_text_changed(self) -> None:
        if len(self._text.toPlainText()) <= 2000:
            self._preview_timer.stop()
            self._update_preview()
        else:
            self._preview_timer.start()

    def accept(self) -> None:  # noqa: N802
        if self._preview_timer.isActive():
            self._preview_timer.stop()
            self._update_preview()
        super().accept()

    def _update_preview(self) -> None:
        parsed, unmatched = parse_bulk_item_lines(self._text.toPlainText(), self.catalog)
        self.parsed_items = parsed
        self._ok_btn.setEnabled(bool(parsed))
        if not parsed and not unmatched:
            self._preview_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600;")
            self._preview_lbl.setText("Распознано: 0")
            return
        lines: list[str] = []
        if parsed:
            sample = ", ".join(
                f"{it.name_ru}"
                + (f" [{format_buyout_variant(it)}]" if format_buyout_variant(it) else "")
                + (f" ×{it.amount}" if it.amount > 1 else "")
                for it in parsed[:6]
            )
            if len(parsed) > 6:
                sample += f" и ещё {len(parsed) - 6}"
            lines.append(f"✓ Найдено ({len(parsed)}): {sample}")
        if unmatched:
            miss = ", ".join(unmatched[:4])
            if len(unmatched) > 4:
                miss += f" (+{len(unmatched) - 4})"
            lines.append(f"⚠ Не найдено ({len(unmatched)}): {miss}")
        self._preview_lbl.setStyleSheet(
            "color: #4ade80; font-size: 12px; font-weight: 600;"
            if not unmatched
            else "color: #fbbf24; font-size: 12px; font-weight: 600;"
        )
        self._preview_lbl.setText("\n".join(lines))


class BuyoutItemPickerDialog(QDialog):
    """Full catalog search picker modal for adding an item to the buyout list."""

    def __init__(
        self,
        catalog: ItemCatalog,
        icon_loader: ItemIconLoader,
        initial_query: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.icon_loader = icon_loader
        self.selected_item_id: str | None = None
        self.setWindowTitle("Выбрать предмет для скупки")
        self.resize(560, 540)
        self.setStyleSheet(_MODAL_QSS)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(lambda: self._refresh(self._search.text()))

        self._search = QLineEdit(initial_query)
        self._search.setPlaceholderText("Введите название, ID или алиас (например: БП, Аммиак, Кисель)...")
        self._search.textChanged.connect(lambda _t: self._search_timer.start())
        lay.addWidget(self._search)

        self._list = QListWidget()
        self._list.setIconSize(QSize(28, 28))
        self._list.itemDoubleClicked.connect(self._accept_item)
        lay.addWidget(self._list, 1)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._refresh(initial_query)
        self._search.setFocus()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        _fade_in_dialog(self, 130)

    def _get_icon(self, it: ItemInfo) -> QIcon:
        ico = self.icon_loader.get_icon(it.item_id, 28, fetch_if_missing=True)
        if ico is not None:
            return ico
        col = get_rarity_hex(it.category, it.color) or "#64748b"
        return QIcon(make_fallback_pixmap(28, col))

    def _refresh(self, query: str) -> None:
        self._list.setUpdatesEnabled(False)
        try:
            self._list.clear()
            hits = self.catalog.search(query, limit=100)
            for it in hits:
                lw = QListWidgetItem(f"{it.name_ru}   —   {it.category_ru}")
                lw.setData(Qt.UserRole, it.item_id)
                lw.setIcon(self._get_icon(it))
                col = get_rarity_hex(it.category, it.color)
                if col:
                    lw.setForeground(QColor(col))
                self._list.addItem(lw)
            if self._list.count() > 0:
                self._list.setCurrentRow(0)
        finally:
            self._list.setUpdatesEnabled(True)

    def _accept_item(self, item: QListWidgetItem) -> None:
        iid = item.data(Qt.UserRole)
        if iid:
            self.selected_item_id = str(iid)
            self.accept()

    def _on_ok(self) -> None:
        cur = self._list.currentItem()
        if cur is not None and cur.data(Qt.UserRole):
            self.selected_item_id = str(cur.data(Qt.UserRole))
            self.accept()
            return
        self.reject()


class QtBuyoutCalculatorPage(QWidget):
    """5th Tab: Buyout Calculator (fast PM deals) & Chat Price-List generator."""

    _fetch_progress_sig = Signal(int, int, int)  # gen, done, total
    _fetch_done_sig = Signal(int, str, object)  # gen, list_id, market_data
    _fetch_error_sig = Signal(int, str)  # gen, err_msg

    def __init__(
        self,
        config: MonitorConfig,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        monitor: object | None,
        icon_loader: ItemIconLoader,
        data_dir: Path,
        on_status: Callable[[str], None],
        on_ensure_credentials: Callable[[], bool],
        on_open_in_market: Callable[[str, tuple[int, int] | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("buyoutRoot")
        self.config = config
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.monitor = monitor
        self.icon_loader = icon_loader
        self.data_dir = Path(data_dir)
        self.lists_path = self.data_dir / "buyout_lists.json"
        self.on_status = on_status
        self.on_ensure_credentials = on_ensure_credentials
        self.on_open_in_market = on_open_in_market

        self._active = False
        self._stop_event = threading.Event()
        self._fetch_gen = 0
        self._fetching = False
        self._rebuilding_ui = False
        self._selected_search_item_id: str | None = None
        self._metric_anims: dict[str, QVariantAnimation] = {}
        self._metric_vals: dict[str, float] = {"buy": 0.0, "sell": 0.0, "profit": 0.0}
        self._popup_anim: QPropertyAnimation | None = None
        self._row_pulse_anims: list[QVariantAnimation] = []

        self._lists: list[BuyoutList] = load_buyout_lists(self.lists_path, catalog=self.catalog)
        self._current_idx: int = 0
        # Local in-memory market cache per active (mode, region): item_id -> (history, active_lots)
        self._market_data: dict[str, tuple[list[dict], list[dict]]] = {}

        self._fetch_progress_sig.connect(self._on_fetch_progress)
        self._fetch_done_sig.connect(self._on_fetch_done)
        self._fetch_error_sig.connect(self._on_fetch_error)
        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._icon_refresh_timer = QTimer(self)
        self._icon_refresh_timer.setSingleShot(True)
        self._icon_refresh_timer.setInterval(180)
        self._icon_refresh_timer.timeout.connect(self._refresh_table_icons_only)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._flush_save_lists)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_search_popup)

        self._popup_hide_timer = QTimer(self)
        self._popup_hide_timer.setSingleShot(True)
        self._popup_hide_timer.setInterval(140)
        self._popup_hide_timer.timeout.connect(self._hide_search_popup)

        self._copy_chat_timer = QTimer(self)
        self._copy_chat_timer.setSingleShot(True)
        self._copy_chat_timer.setInterval(1400)
        self._copy_chat_timer.timeout.connect(lambda: self._copy_chat_btn.setText("📢 Копировать"))

        self._copy_offer_timer = QTimer(self)
        self._copy_offer_timer.setSingleShot(True)
        self._copy_offer_timer.setInterval(1400)
        self._copy_offer_timer.timeout.connect(lambda: self._copy_offer_btn.setText("🤝 Копировать оффер"))

        self._build_ui()
        self._sync_controls_from_current_list()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()

    @property
    def current_list(self) -> BuyoutList:
        self._current_idx = max(0, min(len(self._lists) - 1, self._current_idx))
        return self._lists[self._current_idx]

    def _save_lists(self, *, immediate: bool = False) -> None:
        if immediate:
            self._save_timer.stop()
            self._flush_save_lists()
            return
        self._save_timer.start()

    def _flush_save_lists(self) -> None:
        try:
            save_buyout_lists(self.lists_path, self._lists)
        except Exception as exc:
            self.on_status(f"Ошибка сохранения списков скупки: {exc}")

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._update_context_badge()
            recalculate_list_with_market_data(
                self.current_list,
                self._market_data,
                commission_pct=self.config.commission_pct,
            )
            self._rebuild_table()
            self._update_summary_and_chat()
            if any(it.optimal_sell_unit is None and it.manual_ref_unit is None for it in self.current_list.items):
                if not self._fetching:
                    self._start_fetch_prices(force_refresh=False)
        else:
            self._hide_search_popup()

    def on_context_changed(self) -> None:
        self._fetch_gen += 1
        self._fetching = False
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("↻ Обновить цены")
        self._fetch_pulse_dot.set_state("idle")
        self._market_data.clear()
        for bl in self._lists:
            for it in bl.items:
                it.price_loading = False
                it.min_lot_unit = None
                it.optimal_sell_unit = None
                it.median_sell_unit = None
                it.ref_source = ""
                it.stack_note = ""
                it.active_lots_count = 0
                it.active_units_total = 0
                it.sales_24h = 0
                it.sales_72h = 0
                evaluate_buyout_item(
                    it,
                    default_discount_pct=bl.discount_pct,
                    discount_mode=bl.discount_mode,
                    rounding_mode=bl.rounding_mode,
                    commission_pct=self.config.commission_pct,
                )
        self._update_context_badge()
        self._rebuild_table()
        self._update_summary_and_chat()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._fetch_gen += 1
        for t in (
            self._icon_refresh_timer,
            self._save_timer,
            self._search_timer,
            self._popup_hide_timer,
            self._copy_chat_timer,
            self._copy_offer_timer,
        ):
            t.stop()
        self._stop_metric_anims()
        if self._popup_anim is not None:
            try:
                self._popup_anim.stop()
            except RuntimeError:
                pass
            self._popup_anim = None
        for anim in list(self._row_pulse_anims):
            try:
                anim.stop()
            except RuntimeError:
                pass
        self._row_pulse_anims.clear()
        self._flush_save_lists()

    def _stop_metric_anims(self) -> None:
        for anim in list(self._metric_anims.values()):
            try:
                anim.stop()
            except RuntimeError:
                pass
        self._metric_anims.clear()

    # ---------------- UI Construction ----------------

    def _build_ui(self) -> None:
        c = UI_COLORS
        self.setStyleSheet(_BUYOUT_PAGE_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(10)

        # 1. Top List-Tabs Bar
        top_bar = QFrame()
        top_bar.setObjectName("buyoutTopBar")
        tbl = QHBoxLayout(top_bar)
        tbl.setContentsMargins(12, 8, 12, 8)
        tbl.setSpacing(8)

        self._tabs_lay = QHBoxLayout()
        self._tabs_lay.setContentsMargins(0, 0, 0, 0)
        self._tabs_lay.setSpacing(6)
        tbl.addLayout(self._tabs_lay)

        sep1 = QFrame()
        sep1.setFixedSize(1, 22)
        sep1.setStyleSheet(f"background-color: {c['border']};")
        tbl.addWidget(sep1)

        b_new = QPushButton("+ Список")
        b_new.setObjectName("buyoutSubtleBtn")
        b_new.setCursor(Qt.PointingHandCursor)
        b_new.setToolTip(
            format_rich_tooltip(
                "Создать новый список",
                "Удобно держать отдельные прайсы: например «Сделка в ЛС», «Скупка артефактов», «Ресурсы».",
            )
        )
        b_new.clicked.connect(self._create_new_list)
        tbl.addWidget(b_new)

        b_ren = QPushButton("✎")
        b_ren.setObjectName("buyoutIconBtn")
        b_ren.setFixedSize(32, 32)
        b_ren.setCursor(Qt.PointingHandCursor)
        b_ren.setToolTip("Переименовать текущий список скупки")
        b_ren.clicked.connect(self._rename_current_list)
        tbl.addWidget(b_ren)

        b_dup = QPushButton("⧉")
        b_dup.setObjectName("buyoutIconBtn")
        b_dup.setFixedSize(32, 32)
        b_dup.setCursor(Qt.PointingHandCursor)
        b_dup.setToolTip("Сделать копию текущего списка (удобно для вариантов скидки)")
        b_dup.clicked.connect(self._duplicate_current_list)
        tbl.addWidget(b_dup)

        self._del_list_btn = QPushButton("🗑")
        self._del_list_btn.setObjectName("buyoutIconBtn")
        self._del_list_btn.setFixedSize(32, 32)
        self._del_list_btn.setCursor(Qt.PointingHandCursor)
        self._del_list_btn.setToolTip("Удалить текущий список")
        self._del_list_btn.clicked.connect(self._delete_current_list)
        tbl.addWidget(self._del_list_btn)

        tbl.addStretch(1)

        self._fetch_pulse_dot = StatusPulseDot(size=10)
        tbl.addWidget(self._fetch_pulse_dot)

        self._ctx_badge = QLabel()
        self._ctx_badge.setStyleSheet(
            f"font-size: 12px; font-weight: 700; color: {c['text_secondary']}; "
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; "
            "border-radius: 7px; padding: 5px 10px;"
        )
        self._ctx_badge.setToolTip(
            format_rich_tooltip(
                "Текущий рынок и комиссия",
                "Цены скупки и чистый плюс рассчитываются для этого региона с учётом указанной комиссии аукциона.",
            )
        )
        tbl.addWidget(self._ctx_badge)

        self._refresh_btn = QPushButton("↻ Обновить цены")
        self._refresh_btn.setObjectName("buyoutPrimaryBtn")
        self._refresh_btn.setCursor(Qt.PointingHandCursor)
        self._refresh_btn.setToolTip("Загрузить свежие лоты и историю с аукциона для всех предметов списка")
        self._refresh_btn.clicked.connect(lambda: self._start_fetch_prices(force_refresh=True))
        tbl.addWidget(self._refresh_btn)

        b_clear = QPushButton("🧹 Очистить")
        b_clear.setObjectName("buyoutSubtleBtn")
        b_clear.setCursor(Qt.PointingHandCursor)
        b_clear.setToolTip("Удалить все предметы из текущего списка")
        b_clear.clicked.connect(self._clear_current_list)
        tbl.addWidget(b_clear)

        root.addWidget(top_bar)

        # 1.5. Dismissible Quick-Start Guide Banner
        self._guide_banner = InfoBanner(
            "1. Выберите нужную скидку (-15% / -20%) → 2. Добавьте предметы поиском или кнопкой «📋 Списком» → "
            "3. Скопируйте готовый оффер продавцу в ЛС или текст прайса для торгового чата.",
            kind="tip",
            title="Как быстро посчитать скупку",
            dismissible=True,
        )
        root.addWidget(self._guide_banner)

        # 2. Pricing Settings Bar
        cfg_bar = QFrame()
        cfg_bar.setObjectName("buyoutCfgBar")
        cfg_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        cfl = FlowLayout(cfg_bar, h_spacing=18, v_spacing=8)
        cfl.setContentsMargins(14, 9, 14, 9)

        def _flbl(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setStyleSheet(
                f"font-size: 11px; font-weight: 800; color: {c['text_secondary']}; letter-spacing: 0.6px; background: transparent;"
            )
            return lbl

        disc_wrap = QWidget()
        disc_wrap.setObjectName("buyoutInlineWrap")
        dwl = QHBoxLayout(disc_wrap)
        dwl.setContentsMargins(0, 0, 0, 0)
        dwl.setSpacing(6)

        seg_wrap = QFrame()
        seg_wrap.setObjectName("buyoutSegWrap")
        swl = QHBoxLayout(seg_wrap)
        swl.setContentsMargins(3, 3, 3, 3)
        swl.setSpacing(3)
        self._disc_preset_btns: dict[float, QPushButton] = {}
        for pct in DISCOUNT_PRESETS:
            b = QPushButton(f"-{int(pct)}%")
            b.setObjectName("buyoutSegBtn")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumWidth(46)
            b.setToolTip(f"Установить общую скидку -{int(pct)}% для всего списка")
            b.clicked.connect(lambda _c=False, p=pct: self._set_discount_preset(p))
            swl.addWidget(b)
            self._disc_preset_btns[pct] = b
        dwl.addWidget(seg_wrap)

        self._disc_spin = QDoubleSpinBox()
        self._disc_spin.setRange(0.0, 80.0)
        self._disc_spin.setSingleStep(1.0)
        self._disc_spin.setDecimals(1)
        self._disc_spin.setPrefix("-")
        self._disc_spin.setSuffix("%")
        self._disc_spin.setFixedWidth(96)
        self._disc_spin.setToolTip(
            format_rich_tooltip(
                "Своя скидка",
                "Введите любой точный процент скидки/маржи. Применяется ко всем строкам, у которых не задана своя скидка.",
            )
        )
        self._disc_spin.valueChanged.connect(self._on_discount_changed)
        dwl.addWidget(self._disc_spin)

        def _make_group(*widgets: QWidget, spacing: int = 8) -> QWidget:
            box = QWidget()
            box.setObjectName("buyoutInlineWrap")
            box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            gl = QHBoxLayout(box)
            gl.setContentsMargins(0, 0, 0, 0)
            gl.setSpacing(spacing)
            for w in widgets:
                gl.addWidget(w)
            return box

        cfl.addWidget(_make_group(_flbl("СКИДКА"), disc_wrap))

        self._mode_cb = QComboBox()
        self._mode_cb.addItem("От цены аука (-X%)", DISCOUNT_MODE_FROM_AUCTION)
        self._mode_cb.addItem("Чистый плюс (+X% сверх комиссии)", DISCOUNT_MODE_NET_PROFIT)
        self._mode_cb.setMinimumWidth(258)
        self._mode_cb.setToolTip(
            format_rich_tooltip(
                "Формула расчёта цены скупки",
                "• От цены аука (-X%): например, аук 1 000 000 ₽ и -15% → скупаете за 850 000 ₽. После 5% комиссии аука чистый плюс ≈ 100 000 ₽.\n"
                "• Чистый плюс (+X%): цена скупки подбирается так, чтобы ваша чистая прибыль ПОСЛЕ комиссии аука была ровно +X%.",
            )
        )
        self._mode_cb.currentIndexChanged.connect(self._on_mode_or_rounding_changed)
        cfl.addWidget(_make_group(_flbl("КАК СЧИТАТЬ"), self._mode_cb))

        self._round_cb = QComboBox()
        for key, label in ROUNDING_MODES:
            self._round_cb.addItem(label, key)
        self._round_cb.setMinimumWidth(152)
        self._round_cb.setToolTip(
            format_rich_tooltip(
                "Округление цены скупки",
                "Делает цены красивыми для чата (например 850к вместо 854 312 ₽). Округление всегда идёт ВНИЗ, чтобы вы не теряли прибыль.",
            )
        )
        self._round_cb.currentIndexChanged.connect(self._on_mode_or_rounding_changed)
        cfl.addWidget(_make_group(_flbl("ОКРУГЛЕНИЕ"), self._round_cb))

        root.addWidget(cfg_bar)

        # 3. Quick Add Item Bar
        add_frame = QFrame()
        add_frame.setObjectName("buyoutAddBar")
        afl = QHBoxLayout(add_frame)
        afl.setContentsMargins(12, 9, 12, 9)
        afl.setSpacing(8)

        self._search_inp = QLineEdit()
        self._search_inp.setPlaceholderText("🔍 Введите предмет (Аммиак, Кисель, Протоартефакт, БП...) и нажмите Enter")
        self._search_inp.setClearButtonEnabled(True)
        self._search_inp.setMinimumHeight(34)
        self._search_inp.setToolTip(
            format_rich_tooltip(
                "Быстрое добавление предмета",
                "Начните вводить название или сокращение, выберите из подсказки стрелками ↑/↓ и нажмите Enter.",
                "Можно сразу написать с количеством, например «Аммиак 200» или «Кисель искл +15».",
            )
        )
        self._search_inp.textChanged.connect(self._on_search_text_changed)
        self._search_inp.returnPressed.connect(self._on_search_enter)
        self._search_inp.installEventFilter(self)
        afl.addWidget(self._search_inp, 3)

        b_pick = QPushButton("Каталог")
        b_pick.setObjectName("buyoutSubtleBtn")
        b_pick.setMinimumHeight(34)
        b_pick.setCursor(Qt.PointingHandCursor)
        b_pick.setToolTip("Открыть окно выбора предмета из полного каталога с иконками")
        b_pick.clicked.connect(self._open_catalog_picker)
        afl.addWidget(b_pick)

        lbl_q = QLabel("Шт:")
        lbl_q.setStyleSheet(f"color: {c['text_secondary']}; font-size: 12px; font-weight: 700; background: transparent;")
        afl.addWidget(lbl_q)

        self._add_qty_spin = QSpinBox()
        self._add_qty_spin.setRange(1, 999_999)
        self._add_qty_spin.setValue(1)
        self._add_qty_spin.setFixedWidth(84)
        self._add_qty_spin.setMinimumHeight(34)
        self._add_qty_spin.setToolTip(
            format_rich_tooltip(
                "Количество штук",
                "Сколько единиц вы покупаете. Для стакаемых ресурсов алгоритм автоматически отсеивает мелкие «пылевые» лоты по 1–2 шт.",
            )
        )
        afl.addWidget(self._add_qty_spin)

        self._add_qlt_cb = QComboBox()
        for q in range(6):
            self._add_qlt_cb.addItem(QUALITY_NAMES[q], q)
        self._add_qlt_cb.setFixedWidth(116)
        self._add_qlt_cb.setMinimumHeight(34)
        self._add_qlt_cb.setToolTip("Редкость (активируется автоматически, когда выбран артефакт или протоартефакт)")
        self._add_qlt_cb.setEnabled(False)
        afl.addWidget(self._add_qlt_cb)

        self._add_ptn_cb = QComboBox()
        for p in range(16):
            self._add_ptn_cb.addItem(f"+{p}", p)
        self._add_ptn_cb.setFixedWidth(68)
        self._add_ptn_cb.setMinimumHeight(34)
        self._add_ptn_cb.setToolTip("Заточка +0…+15 (активируется автоматически для артефактов, брони и оружия)")
        self._add_ptn_cb.setEnabled(False)
        afl.addWidget(self._add_ptn_cb)

        self._add_btn = QPushButton("+ Добавить")
        self._add_btn.setObjectName("buyoutGreenBtn")
        self._add_btn.setMinimumHeight(34)
        self._add_btn.setCursor(Qt.PointingHandCursor)
        self._add_btn.setToolTip("Добавить выбранный предмет в таблицу скупки и загрузить его цену")
        self._add_btn.clicked.connect(self._on_add_clicked)
        afl.addWidget(self._add_btn)

        b_bulk = QPushButton("📋 Списком")
        b_bulk.setObjectName("buyoutSubtleBtn")
        b_bulk.setMinimumHeight(34)
        b_bulk.setCursor(Qt.PointingHandCursor)
        b_bulk.setToolTip(
            format_rich_tooltip(
                "Вставить сразу несколько предметов",
                "Удобно, когда продавец прислал список в ЛС: вставьте строками (например «Аммиак 200», «Кисель искл +15»).",
            )
        )
        b_bulk.clicked.connect(self._open_bulk_paste)
        afl.addWidget(b_bulk)

        root.addWidget(add_frame)

        # 4. Main Content Area (Empty State <-> Spacious Buyout Table with smooth settle)
        self._body_stack = AnimatedStackedWidget(self, duration_ms=145, start_opacity=0.86)

        empty_card = EmptyStateCard(
            "💰",
            "Список скупки пока пуст",
            "Введите название предмета в строке поиска выше или вставьте сразу список от продавца.\n"
            "Программа сама найдёт реальную цену на аукционе с учётом стаков, вычтет скидку и покажет вашу чистую прибыль.",
            action_text="🔍 Выбрать из каталога",
            on_action=self._open_catalog_picker,
            secondary_text="📋 Вставить списком",
            on_secondary=self._open_bulk_paste,
        )
        self._body_stack.addWidget(empty_card)

        self._table = QTableWidget(0, 10)
        self._table.setObjectName("buyoutTable")
        col_headers = [
            ("ПРЕДМЕТ", Qt.AlignLeft | Qt.AlignVCenter, "Название и категория предмета. Двойной клик открывает предмет на вкладке «Рынок»."),
            ("ТИР", Qt.AlignCenter, "Редкость и уровень заточки (можно менять прямо в таблице)."),
            ("КОЛ-ВО", Qt.AlignCenter, "Количество штук в сделке (меняется прямо в таблице)."),
            ("АУКЦИОН / ШТ", Qt.AlignRight | Qt.AlignVCenter, "Оптимальная цена продажи 1 шт на аукционе. Двойной клик — ввести цену вручную."),
            ("СКИДКА", Qt.AlignCenter, "Индивидуальная скидка для строки. Уменьшите до минимума, чтобы вернуть общую скидку списка."),
            ("СКУПКА / ШТ", Qt.AlignRight | Qt.AlignVCenter, "Сколько платить продавцу за 1 штуку с учётом скидки и округления."),
            ("ИТОГО СКУП.", Qt.AlignRight | Qt.AlignVCenter, "Полная сумма, которую вы отдаёте продавцу за эту позицию."),
            ("ЧИСТЫЙ ПЛЮС", Qt.AlignRight | Qt.AlignVCenter, "Ваша чистая прибыль и ROI% после перепродажи на аукционе с учётом комиссии."),
            ("РЫНОК / 24Ч", Qt.AlignCenter, "Сколько продаж за 24 часа и сколько штук сейчас выставлено на аукционе."),
            ("ДЕЙСТВИЯ", Qt.AlignCenter, "Открыть на рынке (📈), задать цену аука вручную (✎) или удалить строку (✕)."),
        ]
        for idx, (text, align, tip) in enumerate(col_headers):
            hi = QTableWidgetItem(text)
            hi.setTextAlignment(align)
            hi.setToolTip(tip)
            self._table.setHorizontalHeaderItem(idx, hi)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.Fixed)
        hdr.setSectionResizeMode(3, QHeaderView.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        hdr.setSectionResizeMode(5, QHeaderView.Fixed)
        hdr.setSectionResizeMode(6, QHeaderView.Fixed)
        hdr.setSectionResizeMode(7, QHeaderView.Fixed)
        hdr.setSectionResizeMode(8, QHeaderView.Fixed)
        hdr.setSectionResizeMode(9, QHeaderView.Fixed)
        self._table.setColumnWidth(1, 166)
        self._table.setColumnWidth(2, 82)
        self._table.setColumnWidth(3, 128)
        self._table.setColumnWidth(4, 106)
        self._table.setColumnWidth(5, 118)
        self._table.setColumnWidth(6, 122)
        self._table.setColumnWidth(7, 130)
        self._table.setColumnWidth(8, 108)
        self._table.setColumnWidth(9, 98)
        self._table.cellDoubleClicked.connect(self._on_table_double_click)
        self._body_stack.addWidget(self._table)

        root.addWidget(self._body_stack, 1)

        # 5. Bottom Dual Dashboard Cards: Deal Summary (left) + Chat Spam Generator (right)
        bottom = QHBoxLayout()
        bottom.setSpacing(12)

        # Left Card: Deal Summary
        deal_card = QFrame()
        deal_card.setObjectName("buyoutCard")
        dcl = QVBoxLayout(deal_card)
        dcl.setContentsMargins(14, 12, 14, 12)
        dcl.setSpacing(10)

        dc_hdr = QHBoxLayout()
        dc_title = QLabel("🤝 Итог сделки")
        dc_title.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {c['text_primary']}; background: transparent;")
        dc_hdr.addWidget(dc_title)
        dc_hdr.addStretch(1)
        self._deal_counts_lbl = QLabel("Позиций: 0 · Шт: 0")
        self._deal_counts_lbl.setStyleSheet(
            f"font-size: 12px; font-weight: 700; color: {c['text_secondary']}; "
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 2px 9px;"
        )
        dc_hdr.addWidget(self._deal_counts_lbl)
        dcl.addLayout(dc_hdr)

        tiles_row = QHBoxLayout()
        tiles_row.setSpacing(8)

        def _make_metric_tile(
            title: str,
            accent_hex: str,
            val_color: str,
            tip_title: str,
            tip_body: str,
            val_size: int = 16,
        ) -> tuple[QFrame, QLabel, QLabel]:
            tile = QFrame()
            tile.setObjectName("buyoutMetricTile")
            tile.setStyleSheet(
                f"QFrame#buyoutMetricTile {{ background-color: {c['bg_input']}; border: 1px solid {c['border']}; "
                f"border-radius: 10px; }}"
            )
            tile.setToolTip(format_rich_tooltip(tip_title, tip_body))
            tl = QVBoxLayout(tile)
            tl.setContentsMargins(10, 7, 10, 7)
            tl.setSpacing(2)
            t_lbl = QLabel(title)
            t_lbl.setStyleSheet(
                f"font-size: 10px; font-weight: 800; color: {c['text_secondary']}; letter-spacing: 0.5px; background: transparent;"
            )
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet(
                f"font-size: {val_size}px; font-weight: 800; color: {val_color}; "
                "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
            )
            sub_lbl = QLabel("")
            sub_lbl.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {c['text_muted']}; background: transparent;")
            tl.addWidget(t_lbl)
            tl.addWidget(v_lbl)
            tl.addWidget(sub_lbl)
            return tile, v_lbl, sub_lbl

        tile_buy, self._tot_buy_lbl, self._tot_buy_sub = _make_metric_tile(
            "ОТДАТЬ ПРОДАВЦУ",
            "#2dd4bf",
            "#2dd4bf",
            "Сумма к оплате продавцу",
            "Итоговая сумма, которую вы отдаёте продавцу за все позиции в списке.",
            17,
        )
        tile_sell, self._tot_sell_lbl, self._tot_sell_sub = _make_metric_tile(
            "АУКЦИОН (ЧИСТЫМИ)",
            c["text_muted"],
            c["text_primary"],
            "Выручка с аукциона после комиссии",
            "Сколько денег придёт на ваш баланс после продажи всех предметов на аукционе за вычетом комиссии.",
            15,
        )
        tile_prof, self._tot_profit_lbl, self._tot_profit_sub = _make_metric_tile(
            "ЧИСТАЯ ПРИБЫЛЬ",
            c["green"],
            c["green_soft"],
            "Ваш чистый заработок",
            "Разница между выручкой с аукциона (после комиссии) и суммой, отданной продавцу.",
            17,
        )
        self._tile_prof = tile_prof

        tiles_row.addWidget(tile_buy, 1)
        tiles_row.addWidget(tile_sell, 1)
        tiles_row.addWidget(tile_prof, 1)
        dcl.addLayout(tiles_row)

        dc_foot = QHBoxLayout()
        dc_foot.setSpacing(10)
        self._tot_hint_lbl = QLabel("Добавьте предметы выше — цены подтянутся автоматически.")
        self._tot_hint_lbl.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']}; background: transparent;")
        dc_foot.addWidget(self._tot_hint_lbl, 1)

        self._copy_offer_btn = QPushButton("🤝 Копировать оффер")
        self._copy_offer_btn.setObjectName("buyoutOfferBtn")
        self._copy_offer_btn.setCursor(Qt.PointingHandCursor)
        self._copy_offer_btn.setToolTip(
            format_rich_tooltip(
                "Оффер для продавца в ЛС",
                "Копирует аккуратный список предметов с вашими ценами скупки и итоговой суммой. Ваша прибыль и ROI в текст НЕ попадают.",
            )
        )
        self._copy_offer_btn.clicked.connect(self._copy_deal_offer)
        dc_foot.addWidget(self._copy_offer_btn)
        dcl.addLayout(dc_foot)

        bottom.addWidget(deal_card, 11)

        # Right Card: Chat Spam Generator
        chat_card = QFrame()
        chat_card.setObjectName("buyoutCard")
        ccl = QVBoxLayout(chat_card)
        ccl.setContentsMargins(14, 12, 14, 12)
        ccl.setSpacing(8)

        cc_hdr = QHBoxLayout()
        cc_title = QLabel("📢 Текст для торгового чата")
        cc_title.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {c['text_primary']}; background: transparent;")
        cc_hdr.addWidget(cc_title)
        cc_hdr.addStretch(1)
        self._chat_len_lbl = QLabel("0 симв.")
        self._chat_len_lbl.setToolTip("Длина сообщения в символах (если больше 220, игровой чат может обрезать конец)")
        self._chat_len_lbl.setStyleSheet(
            f"font-size: 12px; font-weight: 700; color: {c['text_secondary']}; "
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 2px 9px;"
        )
        cc_hdr.addWidget(self._chat_len_lbl)
        ccl.addLayout(cc_hdr)

        cc_opts = QHBoxLayout()
        cc_opts.setSpacing(8)
        p_lbl = QLabel("Начало:")
        p_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {c['text_secondary']}; background: transparent;")
        cc_opts.addWidget(p_lbl)
        self._chat_prefix_inp = QLineEdit()
        self._chat_prefix_inp.setFixedWidth(106)
        self._chat_prefix_inp.setPlaceholderText("Скупаю:")
        self._chat_prefix_inp.setToolTip("Текст в начале сообщения для торгового чата")
        self._chat_prefix_inp.textChanged.connect(self._on_chat_opts_changed)
        cc_opts.addWidget(self._chat_prefix_inp)

        s_lbl = QLabel("Конец:")
        s_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {c['text_secondary']}; background: transparent;")
        cc_opts.addWidget(s_lbl)
        self._chat_suffix_inp = QLineEdit()
        self._chat_suffix_inp.setFixedWidth(82)
        self._chat_suffix_inp.setPlaceholderText("в ЛС")
        self._chat_suffix_inp.setToolTip("Текст в конце сообщения (например «в ЛС» или ваш ник)")
        self._chat_suffix_inp.textChanged.connect(self._on_chat_opts_changed)
        cc_opts.addWidget(self._chat_suffix_inp)

        self._chat_compact_chk = QCheckBox("Компактно (850к)")
        self._chat_compact_chk.setToolTip("Сокращает цены в сообщении: 850к вместо 850 000, 1.25кк вместо 1 250 000")
        self._chat_compact_chk.toggled.connect(self._on_chat_opts_changed)
        cc_opts.addWidget(self._chat_compact_chk)
        cc_opts.addStretch(1)
        ccl.addLayout(cc_opts)

        cc_msg_row = QHBoxLayout()
        cc_msg_row.setSpacing(8)
        self._chat_preview = _ReadableChatPreview()
        cc_msg_row.addWidget(self._chat_preview, 1)

        self._copy_chat_btn = QPushButton("📢 Копировать")
        self._copy_chat_btn.setObjectName("buyoutCyanBtn")
        self._copy_chat_btn.setCursor(Qt.PointingHandCursor)
        self._copy_chat_btn.setFixedHeight(54)
        self._copy_chat_btn.setToolTip("Скопировать готовый текст прайса для вставки в игровой торговый чат")
        self._copy_chat_btn.clicked.connect(self._copy_chat_message)
        cc_msg_row.addWidget(self._copy_chat_btn)
        ccl.addLayout(cc_msg_row)

        bottom.addWidget(chat_card, 10)
        root.addLayout(bottom)

        # Floating non-focus-stealing autocomplete popup for quick item search
        self._search_popup = QListWidget(self)
        self._search_popup.setIconSize(QSize(24, 24))
        self._search_popup.setFocusPolicy(Qt.NoFocus)
        self._search_popup.setStyleSheet(
            f"QListWidget {{ background-color: {c['bg_surface']}; border: 1px solid {c['blue_soft']}; border-radius: 9px; padding: 4px; font-size: 13px; }}"
            f"QListWidget::item {{ padding: 6px 8px; border-radius: 6px; color: {c['text_primary']}; }}"
            f"QListWidget::item:selected {{ background-color: {c['bg_selected']}; color: #ffffff; }}"
            f"QListWidget::item:hover {{ background-color: {c['bg_hover']}; }}"
        )
        self._search_popup.hide()
        self._search_popup.itemClicked.connect(self._on_search_popup_clicked)

        self._update_context_badge()

    # ---------------- Event Filter (Keyboard Nav for Search Popup) ----------------

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._search_inp:
            if event.type() == QEvent.KeyPress and self._search_popup.isVisible():
                key = event.key()
                cnt = self._search_popup.count()
                if key == Qt.Key_Down and cnt > 0:
                    cur = self._search_popup.currentRow()
                    self._search_popup.setCurrentRow((cur + 1) % cnt)
                    return True
                if key == Qt.Key_Up and cnt > 0:
                    cur = self._search_popup.currentRow()
                    self._search_popup.setCurrentRow((cur - 1) % cnt)
                    return True
                if key == Qt.Key_Escape:
                    self._hide_search_popup()
                    return True
            elif event.type() == QEvent.FocusOut:
                self._popup_hide_timer.start()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_search_popup") and self._search_popup.isVisible():
            self._position_search_popup()

    def _position_search_popup(self, *, animate: bool = False) -> None:
        pos = self._search_inp.mapTo(self, QPoint(0, self._search_inp.height() + 4))
        width = max(360, self._search_inp.width())
        rows = min(8, self._search_popup.count())
        height = max(48, rows * 34 + 12)
        target = QRect(pos.x(), pos.y(), width, height)
        if animate and _animations_enabled():
            if self._popup_anim is not None:
                try:
                    self._popup_anim.stop()
                except RuntimeError:
                    pass
            start_h = max(24, height - 18)
            self._search_popup.setGeometry(QRect(pos.x(), pos.y() - 4, width, start_h))
            anim = QPropertyAnimation(self._search_popup, b"geometry", self)
            anim.setDuration(110)
            anim.setStartValue(QRect(pos.x(), pos.y() - 4, width, start_h))
            anim.setEndValue(target)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            self._popup_anim = anim
            anim.start(QPropertyAnimation.DeleteWhenStopped)
        else:
            self._search_popup.setGeometry(target)
        self._search_popup.raise_()

    def _hide_search_popup(self) -> None:
        if hasattr(self, "_search_popup"):
            self._search_popup.hide()

    # ---------------- Quick Search & Add ----------------

    def _get_item_icon(self, item_id: str, category: str, color: str, size: int = 28) -> QIcon:
        ico = self.icon_loader.get_icon(item_id, size, fetch_if_missing=True)
        if ico is not None:
            return ico
        col = get_rarity_hex(category, color) or "#64748b"
        return QIcon(make_fallback_pixmap(size, col))

    def _on_search_text_changed(self, text: str) -> None:
        self._selected_search_item_id = None
        if len(text.strip()) < 2:
            self._search_timer.stop()
            self._hide_search_popup()
            self._update_add_tier_controls(None)
            return
        self._search_timer.start()

    def _apply_search_popup(self) -> None:
        q = self._search_inp.text().strip()
        if len(q) < 2:
            self._hide_search_popup()
            self._update_add_tier_controls(None)
            return

        hits = self.catalog.search(q, limit=12)
        if not hits:
            self._hide_search_popup()
            self._update_add_tier_controls(None)
            return

        exact = next((h for h in hits if h.name_ru.lower() == q.lower()), hits[0])
        self._update_add_tier_controls(exact)

        self._search_popup.setUpdatesEnabled(False)
        try:
            self._search_popup.clear()
            for it in hits:
                lw = QListWidgetItem(f"{it.name_ru}   —   {it.category_ru}")
                lw.setData(Qt.UserRole, it.item_id)
                lw.setIcon(self._get_item_icon(it.item_id, it.category, it.color, 24))
                col = get_rarity_hex(it.category, it.color)
                if col:
                    lw.setForeground(QColor(col))
                self._search_popup.addItem(lw)
            self._search_popup.setCurrentRow(0)
        finally:
            self._search_popup.setUpdatesEnabled(True)
        was_hidden = not self._search_popup.isVisible()
        self._search_popup.show()
        self._position_search_popup(animate=was_hidden)

    def _on_search_popup_clicked(self, item: QListWidgetItem) -> None:
        iid = str(item.data(Qt.UserRole) or "")
        info = self.catalog.by_id.get(iid)
        if info is None:
            return
        self._selected_search_item_id = info.item_id
        self._search_inp.blockSignals(True)
        self._search_inp.setText(info.name_ru)
        self._search_inp.blockSignals(False)
        self._hide_search_popup()
        self._update_add_tier_controls(info)
        self._add_qty_spin.setFocus()
        self._add_qty_spin.selectAll()

    def _update_add_tier_controls(self, info: ItemInfo | None) -> None:
        if info is None:
            self._add_qlt_cb.setEnabled(False)
            self._add_ptn_cb.setEnabled(False)
            return
        sup_q = item_supports_quality(info.item_id, info.category)
        sup_p = item_supports_upgrade(info.category)
        self._add_qlt_cb.setEnabled(sup_q)
        if not sup_q:
            self._add_qlt_cb.setCurrentIndex(0)
        self._add_ptn_cb.setEnabled(sup_p)
        if not sup_p:
            self._add_ptn_cb.setCurrentIndex(0)

    def _resolve_search_item(self) -> ItemInfo | None:
        if self._selected_search_item_id and self._selected_search_item_id in self.catalog.by_id:
            return self.catalog.by_id[self._selected_search_item_id]
        if self._search_popup.isVisible() and self._search_popup.currentItem() is not None:
            iid = str(self._search_popup.currentItem().data(Qt.UserRole) or "")
            if iid in self.catalog.by_id:
                return self.catalog.by_id[iid]
        q = self._search_inp.text().strip()
        if not q:
            return None
        hits = self.catalog.search(q, limit=5)
        if not hits:
            return None
        for h in hits:
            if h.name_ru.lower() == q.lower() or h.item_id.lower() == q.lower():
                return h
        return hits[0]

    def _on_search_enter(self) -> None:
        if self._search_popup.isVisible() and self._search_popup.currentItem() is not None:
            iid = str(self._search_popup.currentItem().data(Qt.UserRole) or "")
            info = self.catalog.by_id.get(iid)
            if info is not None and self._selected_search_item_id != info.item_id:
                self._selected_search_item_id = info.item_id
        self._on_add_clicked()

    def _on_add_clicked(self) -> None:
        info = self._resolve_search_item()
        if info is None:
            q = self._search_inp.text().strip()
            if q:
                parsed, _ = parse_bulk_item_lines(q, self.catalog)
                if parsed:
                    self._add_items_and_fetch(parsed)
                    self._search_inp.clear()
                    self._hide_search_popup()
                    return
            self.on_status("Введите название предмета из каталога для добавления в скупку.")
            return

        qty = max(1, int(self._add_qty_spin.value()))
        qlt = int(self._add_qlt_cb.currentData() or 0) if item_supports_quality(info.item_id, info.category) else 0
        ptn = int(self._add_ptn_cb.currentData() or 0) if item_supports_upgrade(info.category) else 0

        entry = BuyoutItem(
            entry_id=uuid.uuid4().hex[:10],
            item_id=info.item_id,
            name_ru=info.name_ru,
            category=info.category,
            category_ru=info.category_ru,
            color=info.color,
            amount=qty,
            qlt=qlt,
            ptn=ptn,
            is_stackable=(info.category in STACKABLE_CATEGORIES or qty > 1),
        )
        self._add_items_and_fetch([entry])
        self._search_inp.clear()
        self._selected_search_item_id = None
        self._add_qty_spin.setValue(1)
        self._hide_search_popup()
        self._search_inp.setFocus()

    def _open_catalog_picker(self) -> None:
        dlg = BuyoutItemPickerDialog(self.catalog, self.icon_loader, self._search_inp.text().strip(), self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_item_id:
            info = self.catalog.by_id.get(dlg.selected_item_id)
            if info is not None:
                self._selected_search_item_id = info.item_id
                self._search_inp.blockSignals(True)
                self._search_inp.setText(info.name_ru)
                self._search_inp.blockSignals(False)
                self._update_add_tier_controls(info)
                self._on_add_clicked()

    def _open_bulk_paste(self) -> None:
        dlg = BulkPasteDialog(self.catalog, self)
        if dlg.exec() == QDialog.Accepted and dlg.parsed_items:
            self._add_items_and_fetch(dlg.parsed_items)

    def _add_items_and_fetch(self, new_items: list[BuyoutItem]) -> None:
        bl = self.current_list
        need_fetch = False
        touched_ids: set[str] = set()
        for new_it in new_items:
            existing = next(
                (
                    x
                    for x in bl.items
                    if x.item_id == new_it.item_id and x.qlt == new_it.qlt and x.ptn == new_it.ptn
                ),
                None,
            )
            if existing is not None:
                existing.amount = min(999_999, existing.amount + max(1, int(new_it.amount)))
                existing.is_stackable = existing.is_stackable or existing.amount > 1
                touched_ids.add(existing.entry_id)
            else:
                if new_it.item_id not in self._market_data:
                    new_it.price_loading = True
                    need_fetch = True
                bl.items.append(new_it)
                touched_ids.add(new_it.entry_id)

        recalculate_list_with_market_data(
            bl,
            self._market_data,
            commission_pct=self.config.commission_pct,
        )
        self._save_lists()
        self._rebuild_table()
        self._update_summary_and_chat()
        pulse_rows = [idx for idx, x in enumerate(bl.items) if x.entry_id in touched_ids]
        if pulse_rows:
            self._pulse_rows(pulse_rows, rgb=(56, 189, 248))
        if need_fetch:
            self._start_fetch_prices(force_refresh=False)

    # ---------------- Saved Lists Management ----------------

    def _rebuild_list_tabs(self) -> None:
        # Detach immediately (setParent(None)) so removed tabs never paint over siblings
        while self._tabs_lay.count():
            item = self._tabs_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        for idx, bl in enumerate(self._lists):
            cnt = len(bl.items)
            label = f"{bl.name}  ({cnt})" if cnt > 0 else bl.name
            btn = QPushButton(label)
            btn.setObjectName("buyoutListTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(idx == self._current_idx)
            btn.clicked.connect(lambda _c=False, i=idx: self._switch_list(i))
            self._tabs_lay.addWidget(btn)

        self._del_list_btn.setEnabled(len(self._lists) > 1)

    def _switch_list(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._lists):
            return
        self._current_idx = idx
        self._sync_controls_from_current_list()
        recalculate_list_with_market_data(
            self.current_list,
            self._market_data,
            commission_pct=self.config.commission_pct,
        )
        prev_stack_idx = self._body_stack.currentIndex()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()
        if self._body_stack.currentIndex() == prev_stack_idx:
            fade_in_widget(self._body_stack.currentWidget(), duration_ms=125, start_opacity=0.86)
        if any(it.optimal_sell_unit is None and it.manual_ref_unit is None for it in self.current_list.items):
            self._start_fetch_prices(force_refresh=False)

    def _create_new_list(self) -> None:
        name, ok = QInputDialog.getText(self, "Новый список скупки", "Название списка:", text="Новый прайс")
        if not ok or not name.strip():
            return
        bl = BuyoutList(
            list_id=uuid.uuid4().hex[:10],
            name=name.strip(),
            discount_pct=self.current_list.discount_pct,
            discount_mode=self.current_list.discount_mode,
            rounding_mode=self.current_list.rounding_mode,
        )
        self._lists.append(bl)
        self._current_idx = len(self._lists) - 1
        self._save_lists()
        self._sync_controls_from_current_list()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()

    def _rename_current_list(self) -> None:
        bl = self.current_list
        name, ok = QInputDialog.getText(self, "Переименовать список", "Новое название:", text=bl.name)
        if not ok or not name.strip():
            return
        bl.name = name.strip()
        self._save_lists()
        self._rebuild_list_tabs()

    def _duplicate_current_list(self) -> None:
        src = self.current_list
        raw = src.to_persist_dict()
        raw["list_id"] = uuid.uuid4().hex[:10]
        raw["name"] = f"{src.name} (копия)"
        for it_d in raw["items"]:
            it_d["entry_id"] = uuid.uuid4().hex[:10]
        copy_bl = BuyoutList.from_persist_dict(raw, catalog=self.catalog)
        self._lists.append(copy_bl)
        self._current_idx = len(self._lists) - 1
        recalculate_list_with_market_data(copy_bl, self._market_data, commission_pct=self.config.commission_pct)
        self._save_lists()
        self._sync_controls_from_current_list()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()

    def _delete_current_list(self) -> None:
        if len(self._lists) <= 1:
            return
        bl = self.current_list
        if bl.items:
            ans = QMessageBox.question(self, "Удалить список", f"Удалить список «{bl.name}» ({len(bl.items)} поз.)?")
            if ans != QMessageBox.Yes:
                return
        del self._lists[self._current_idx]
        self._current_idx = max(0, min(self._current_idx, len(self._lists) - 1))
        self._save_lists()
        self._sync_controls_from_current_list()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()

    def _clear_current_list(self) -> None:
        bl = self.current_list
        if not bl.items:
            return
        if len(bl.items) >= 3:
            ans = QMessageBox.question(self, "Очистить список", f"Удалить все {len(bl.items)} поз. из «{bl.name}»?")
            if ans != QMessageBox.Yes:
                return
        bl.items.clear()
        self._save_lists()
        self._rebuild_list_tabs()
        self._rebuild_table()
        self._update_summary_and_chat()

    # ---------------- Controls Sync ----------------

    def _update_context_badge(self) -> None:
        mode_tag = "PROD" if self.config.mode == "prod" else "DEMO"
        self._ctx_badge.setText(
            f"{self.config.region.upper()} · {mode_tag} · комиссия {self.config.commission_pct:.0f}%"
        )

    def _sync_controls_from_current_list(self) -> None:
        self._rebuilding_ui = True
        try:
            bl = self.current_list
            self._disc_spin.setValue(bl.discount_pct)
            self._sync_discount_preset_buttons(bl.discount_pct)
            idx_m = self._mode_cb.findData(bl.discount_mode)
            if idx_m >= 0:
                self._mode_cb.setCurrentIndex(idx_m)
            idx_r = self._round_cb.findData(bl.rounding_mode)
            if idx_r >= 0:
                self._round_cb.setCurrentIndex(idx_r)
            self._chat_prefix_inp.setText(bl.chat_prefix)
            self._chat_suffix_inp.setText(bl.chat_suffix)
            self._chat_compact_chk.setChecked(bl.chat_compact)
        finally:
            self._rebuilding_ui = False

    def _sync_discount_preset_buttons(self, pct: float) -> None:
        for p, btn in self._disc_preset_btns.items():
            btn.setChecked(abs(pct - p) < 0.05)

    def _set_discount_preset(self, pct: float) -> None:
        self._disc_spin.setValue(pct)

    def _on_discount_changed(self, val: float) -> None:
        if self._rebuilding_ui:
            return
        bl = self.current_list
        bl.discount_pct = float(val)
        self._sync_discount_preset_buttons(bl.discount_pct)
        self._recalculate_and_refresh()

    def _on_mode_or_rounding_changed(self) -> None:
        if self._rebuilding_ui:
            return
        bl = self.current_list
        bl.discount_mode = str(self._mode_cb.currentData() or DISCOUNT_MODE_FROM_AUCTION)
        bl.rounding_mode = str(self._round_cb.currentData() or "auto")
        self._recalculate_and_refresh()

    def _on_chat_opts_changed(self) -> None:
        if self._rebuilding_ui:
            return
        bl = self.current_list
        bl.chat_prefix = self._chat_prefix_inp.text()
        bl.chat_suffix = self._chat_suffix_inp.text()
        bl.chat_compact = self._chat_compact_chk.isChecked()
        self._save_lists()
        self._refresh_row_numbers_only()
        self._update_summary_and_chat()

    def _recalculate_and_refresh(self, *, rebuild_rows: bool = False) -> None:
        recalculate_list_with_market_data(
            self.current_list,
            self._market_data,
            commission_pct=self.config.commission_pct,
        )
        self._save_lists()
        if rebuild_rows or self._table.rowCount() != len(self.current_list.items):
            self._rebuild_table()
        else:
            self._refresh_row_numbers_only()
        self._update_summary_and_chat()

    # ---------------- Async Price Fetching ----------------

    def _start_fetch_prices(self, *, force_refresh: bool = True) -> None:
        bl = self.current_list
        if not bl.items:
            self.on_status("Список скупки пуст — добавьте предметы.")
            return
        if self.config.mode == "prod" and not self.on_ensure_credentials():
            return

        self._fetch_gen += 1
        gen = self._fetch_gen
        self._fetching = True
        list_id = bl.list_id
        for it in bl.items:
            if force_refresh or it.item_id not in self._market_data:
                it.price_loading = True
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("⏳ Загрузка...")
        self._fetch_pulse_dot.set_state("paused")
        if self._table.rowCount() == len(bl.items):
            self._refresh_row_numbers_only()
        else:
            self._rebuild_table()

        snapshot_list = BuyoutList.from_persist_dict(bl.to_persist_dict(), catalog=self.catalog)
        mode = self.config.mode
        region = self.config.region
        comm = self.config.commission_pct

        def _worker() -> None:
            def _emit_prog(d: int, t: int) -> None:
                try:
                    self._fetch_progress_sig.emit(gen, d, t)
                except RuntimeError:
                    pass

            try:
                mdata = fetch_buyout_prices(
                    snapshot_list,
                    self.api,
                    self.cache,
                    self.monitor,
                    mode=mode,
                    region=region,
                    commission_pct=comm,
                    stop_event=self._stop_event,
                    force_refresh=force_refresh,
                    progress_cb=_emit_prog,
                )
                try:
                    self._fetch_done_sig.emit(gen, list_id, mdata)
                except RuntimeError:
                    pass
            except Exception as exc:
                try:
                    self._fetch_error_sig.emit(gen, str(exc))
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, name="buyout-fetch", daemon=True).start()

    def _on_fetch_progress(self, gen: int, done: int, total: int) -> None:
        if gen != self._fetch_gen:
            return
        self._refresh_btn.setText(f"⏳ {done}/{total}")
        self.on_status(f"Скупка: загрузка цен аукциона ({done}/{total})...")

    def _on_fetch_done(self, gen: int, _list_id: str, mdata_obj: object) -> None:
        if gen != self._fetch_gen:
            return
        self._fetching = False
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("↻ Обновить цены")
        self._fetch_pulse_dot.set_state("idle")
        if isinstance(mdata_obj, dict):
            self._market_data.update(mdata_obj)
        recalculate_list_with_market_data(
            self.current_list,
            self._market_data,
            commission_pct=self.config.commission_pct,
        )
        if self._table.rowCount() == len(self.current_list.items):
            self._refresh_row_numbers_only()
        else:
            self._rebuild_table()
        self._update_summary_and_chat()
        if self.current_list.items:
            self._pulse_rows(list(range(len(self.current_list.items))), rgb=(74, 222, 128))
        self.on_status(f"Скупка: цены обновлены ({len(self.current_list.items)} поз.).")
        show_toast(self, f"Цены обновлены ({len(self.current_list.items)} поз.)", kind="success", duration_ms=2000)

    def _on_fetch_error(self, gen: int, err: str) -> None:
        if gen != self._fetch_gen:
            return
        self._fetching = False
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("↻ Обновить цены")
        self._fetch_pulse_dot.set_state("error")
        for it in self.current_list.items:
            it.price_loading = False
        if self._table.rowCount() == len(self.current_list.items):
            self._refresh_row_numbers_only()
        else:
            self._rebuild_table()
        self.on_status(f"Ошибка обновления цен скупки: {err}")
        show_toast(self, f"Ошибка обновления цен: {err}", kind="error", duration_ms=3000)

    def _on_icon_ready(self, _item_id: str) -> None:
        if self._active and not self._icon_refresh_timer.isActive():
            self._icon_refresh_timer.start()

    def _refresh_table_icons_only(self) -> None:
        bl = self.current_list
        for row, it in enumerate(bl.items):
            if row >= self._table.rowCount():
                break
            cell_w = self._table.cellWidget(row, 0)
            if cell_w is None:
                continue
            ico_lbl = cell_w.findChild(QLabel, "buyoutRowIcon")
            if ico_lbl is not None:
                ico = self._get_item_icon(it.item_id, it.category, it.color, 30)
                ico_lbl.setPixmap(ico.pixmap(30, 30))

    # ---------------- Table Rendering ----------------

    @staticmethod
    def _make_two_line_cell(align: Qt.AlignmentFlag, primary_name: str, secondary_name: str) -> QWidget:
        w = QWidget()
        w.setObjectName("buyoutRowCell")
        w.setStyleSheet("QWidget#buyoutRowCell { background: transparent; }")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 6, 10, 6)
        lay.setSpacing(2)
        lay.setAlignment(Qt.AlignVCenter)
        top = QLabel("—")
        top.setObjectName(primary_name)
        top.setAlignment(align)
        top.setStyleSheet(
            "font-size: 13px; font-weight: 700; color: #f1f5f9; "
            "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
        )
        bot = QLabel("")
        bot.setObjectName(secondary_name)
        bot.setAlignment(align)
        bot.setStyleSheet("font-size: 11px; font-weight: 600; color: #94a3b8; background: transparent;")
        lay.addWidget(top)
        lay.addWidget(bot)
        return w

    def _rebuild_table(self) -> None:
        bl = self.current_list
        self._rebuild_list_tabs()
        self._body_stack.setCurrentIndex(1 if bl.items else 0)

        # Dynamically adjust Tier column width so it never clips or wastes space
        has_both_tier = any(
            item_supports_quality(it.item_id, it.category) and item_supports_upgrade(it.category)
            for it in bl.items
        )
        has_any_tier = any(
            item_supports_quality(it.item_id, it.category) or item_supports_upgrade(it.category)
            for it in bl.items
        )
        if has_both_tier:
            self._table.setColumnWidth(1, 166)
        elif has_any_tier:
            self._table.setColumnWidth(1, 112)
        else:
            self._table.setColumnWidth(1, 48)

        self._rebuilding_ui = True
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(len(bl.items))
            for row, it in enumerate(bl.items):
                self._table.setRowHeight(row, 62)
                self._populate_row(row, it, bl)
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
            self._rebuilding_ui = False

    def _populate_row(self, row: int, it: BuyoutItem, bl: BuyoutList) -> None:
        # Col 0: Framed Icon + High-Contrast Name + Category/Stack/Warning Subtitle
        name_w = QWidget()
        name_w.setObjectName("buyoutRowCell")
        name_w.setStyleSheet("QWidget#buyoutRowCell { background: transparent; }")
        nl = QHBoxLayout(name_w)
        nl.setContentsMargins(10, 6, 8, 6)
        nl.setSpacing(10)

        border_hex = (
            QUALITY_UI_HEX.get(it.qlt, "#383c46")
            if item_supports_quality(it.item_id, it.category)
            else (get_rarity_hex(it.category, it.color) or "#383c46")
        )
        ico_frame = QFrame()
        ico_frame.setObjectName("buyoutIconFrame")
        ico_frame.setFixedSize(40, 40)
        ico_frame.setStyleSheet(
            f"QFrame#buyoutIconFrame {{ background-color: #131519; border: 1px solid {border_hex}; border-radius: 8px; }}"
        )
        ifl = QVBoxLayout(ico_frame)
        ifl.setContentsMargins(4, 4, 4, 4)
        ico_lbl = QLabel()
        ico_lbl.setObjectName("buyoutRowIcon")
        ico_lbl.setAlignment(Qt.AlignCenter)
        ico_lbl.setStyleSheet("background: transparent; border: none;")
        ico_lbl.setPixmap(self._get_item_icon(it.item_id, it.category, it.color, 30).pixmap(30, 30))
        ifl.addWidget(ico_lbl)
        nl.addWidget(ico_frame)

        txt_col = QVBoxLayout()
        txt_col.setContentsMargins(0, 0, 0, 0)
        txt_col.setSpacing(3)
        txt_col.setAlignment(Qt.AlignVCenter)

        n_lbl = QLabel(it.name_ru)
        n_lbl.setObjectName("buyoutRowName")
        n_lbl.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {border_hex}; background: transparent;")
        txt_col.addWidget(n_lbl)

        sub_lbl = QLabel("")
        sub_lbl.setObjectName("buyoutRowSub")
        txt_col.addWidget(sub_lbl)
        nl.addLayout(txt_col, 1)
        self._table.setCellWidget(row, 0, name_w)

        # Col 1: Tier (Quality / Upgrade selectors with generous spacing, never overlapping)
        sup_q = item_supports_quality(it.item_id, it.category)
        sup_p = item_supports_upgrade(it.category)
        if sup_q or sup_p:
            tier_w = QWidget()
            tier_w.setObjectName("buyoutCellWrap")
            tl = QHBoxLayout(tier_w)
            tl.setContentsMargins(6, 8, 6, 8)
            tl.setSpacing(6)
            if sup_q:
                q_cb = QComboBox()
                q_cb.setFixedWidth(96)
                q_cb.setMinimumHeight(30)
                q_cb.setStyleSheet("font-size: 12px; padding: 2px 6px;")
                for q in range(6):
                    q_cb.addItem(QUALITY_NAMES[q], q)
                q_cb.setCurrentIndex(it.qlt)
                q_cb.currentIndexChanged.connect(
                    lambda idx, eid=it.entry_id: self._on_row_tier_changed(eid, qlt=idx)
                )
                tl.addWidget(q_cb)
            if sup_p:
                p_cb = QComboBox()
                p_cb.setFixedWidth(56)
                p_cb.setMinimumHeight(30)
                p_cb.setStyleSheet("font-size: 12px; padding: 2px 6px;")
                for p in range(16):
                    p_cb.addItem(f"+{p}", p)
                p_cb.setCurrentIndex(it.ptn)
                p_cb.currentIndexChanged.connect(
                    lambda idx, eid=it.entry_id: self._on_row_tier_changed(eid, ptn=idx)
                )
                tl.addWidget(p_cb)
            tl.addStretch(1)
            self._table.setCellWidget(row, 1, tier_w)
        else:
            dash_w = QLabel("—")
            dash_w.setAlignment(Qt.AlignCenter)
            dash_w.setStyleSheet("font-size: 13px; color: #4e525d; background: transparent;")
            self._table.setCellWidget(row, 1, dash_w)

        # Col 2: Quantity SpinBox inside vertically centered wrapper (zero margin distortion)
        qty_wrap = QWidget()
        qty_wrap.setObjectName("buyoutCellWrap")
        qwl = QHBoxLayout(qty_wrap)
        qwl.setContentsMargins(4, 0, 4, 0)
        qwl.setAlignment(Qt.AlignCenter)
        qty_spin = QSpinBox()
        qty_spin.setRange(1, 999_999)
        qty_spin.setValue(max(1, int(it.amount)))
        qty_spin.setFixedSize(72, 32)
        qty_spin.setAlignment(Qt.AlignCenter)
        qty_spin.setStyleSheet("font-size: 13px; font-weight: 700; padding: 2px 4px;")
        qty_spin.valueChanged.connect(lambda val, eid=it.entry_id: self._on_row_qty_changed(eid, val))
        qwl.addWidget(qty_spin)
        self._table.setCellWidget(row, 2, qty_wrap)

        # Col 3: Optimal Auction Reference Price / unit (2-line crisp widget)
        self._table.setCellWidget(row, 3, self._make_two_line_cell(Qt.AlignRight, "aucTop", "aucBot"))

        # Col 4: Per-row Discount Override SpinBox (-1.0 sentinel = use global discount)
        disc_wrap = QWidget()
        disc_wrap.setObjectName("buyoutCellWrap")
        dwl2 = QHBoxLayout(disc_wrap)
        dwl2.setContentsMargins(4, 0, 4, 0)
        dwl2.setAlignment(Qt.AlignCenter)
        disc_spin = QDoubleSpinBox()
        disc_spin.setObjectName("buyoutRowDiscSpin")
        disc_spin.setRange(-1.0, 80.0)
        disc_spin.setSingleStep(1.0)
        disc_spin.setDecimals(1)
        disc_spin.setPrefix("-")
        disc_spin.setSuffix("%")
        disc_spin.setSpecialValueText(f"общ -{bl.discount_pct:g}%")
        disc_spin.setFixedSize(96, 32)
        disc_spin.setAlignment(Qt.AlignCenter)
        disc_spin.setValue(it.discount_override_pct if it.discount_override_pct is not None else -1.0)
        disc_spin.setToolTip("Индивидуальная скидка для этой строки. Уменьшите до минимума, чтобы вернуть общую.")
        disc_spin.valueChanged.connect(lambda val, eid=it.entry_id: self._on_row_discount_changed(eid, val))
        dwl2.addWidget(disc_spin)
        self._table.setCellWidget(row, 4, disc_wrap)

        # Col 5: Buyout Price / unit
        self._table.setCellWidget(row, 5, self._make_two_line_cell(Qt.AlignRight, "buyTop", "buyBot"))

        # Col 6: Total Buyout Cost
        self._table.setCellWidget(row, 6, self._make_two_line_cell(Qt.AlignRight, "totTop", "totBot"))

        # Col 7: Net Profit & ROI
        self._table.setCellWidget(row, 7, self._make_two_line_cell(Qt.AlignRight, "profTop", "profBot"))

        # Col 8: Liquidity / 24h Sales
        self._table.setCellWidget(row, 8, self._make_two_line_cell(Qt.AlignCenter, "liqTop", "liqBot"))

        # Col 9: Action Buttons (Market + Manual Price + Remove)
        act_w = QWidget()
        act_w.setObjectName("buyoutCellWrap")
        al = QHBoxLayout(act_w)
        al.setContentsMargins(4, 0, 8, 0)
        al.setSpacing(4)
        al.setAlignment(Qt.AlignCenter)

        b_mkt = QPushButton("📈")
        b_mkt.setFixedSize(28, 28)
        b_mkt.setToolTip("Открыть предмет на вкладке «Рынок и история»")
        b_mkt.setStyleSheet(
            "QPushButton { background: #181a1f; border: 1px solid #31353f; border-radius: 6px; padding: 0; font-size: 13px; }"
            "QPushButton:hover { background: #2a2118; border-color: #2dd4bf; }"
        )
        b_mkt.clicked.connect(lambda _c=False, eid=it.entry_id: self._open_row_in_market(eid))
        al.addWidget(b_mkt)

        b_man = QPushButton("✎")
        b_man.setFixedSize(28, 28)
        b_man.setToolTip("Задать цену аукциона вручную (или сбросить на авто)")
        b_man.setStyleSheet(
            "QPushButton { background: #181a1f; border: 1px solid #31353f; border-radius: 6px; padding: 0; font-size: 13px; color: #e2e8f0; }"
            "QPushButton:hover { background: #3b2d12; border-color: #f59e0b; color: #fde68a; }"
        )
        b_man.clicked.connect(lambda _c=False, eid=it.entry_id: self._edit_row_manual_price(eid))
        al.addWidget(b_man)

        b_rm = QPushButton("✕")
        b_rm.setFixedSize(28, 28)
        b_rm.setToolTip("Удалить строку")
        b_rm.setStyleSheet(
            "QPushButton { background: #181a1f; border: 1px solid #31353f; border-radius: 6px; padding: 0; font-size: 12px; font-weight: 800; color: #cbd5e1; }"
            "QPushButton:hover { background: #45151a; border-color: #ef4444; color: #fecaca; }"
        )
        b_rm.clicked.connect(lambda _c=False, eid=it.entry_id: self._remove_row(eid))
        al.addWidget(b_rm)

        self._table.setCellWidget(row, 9, act_w)

        self._update_row_computed_cells(row, it, bl)

    def _refresh_row_numbers_only(self) -> None:
        bl = self.current_list
        self._rebuilding_ui = True
        try:
            for row, it in enumerate(bl.items):
                if row < self._table.rowCount():
                    self._update_row_computed_cells(row, it, bl)
        finally:
            self._rebuilding_ui = False

    def _update_row_computed_cells(self, row: int, it: BuyoutItem, bl: BuyoutList) -> None:
        # Col 0: Name color, icon frame border, and readable subtitle
        cell0 = self._table.cellWidget(row, 0)
        if cell0 is not None:
            name_color = (
                QUALITY_UI_HEX.get(it.qlt, "#f1f5f9")
                if item_supports_quality(it.item_id, it.category)
                else (get_rarity_hex(it.category, it.color) or "#f8fafc")
            )
            ico_fr = cell0.findChild(QFrame, "buyoutIconFrame")
            if ico_fr is not None:
                _set_ss_if_changed(
                    ico_fr,
                    f"QFrame#buyoutIconFrame {{ background-color: #131519; border: 1px solid {name_color}; border-radius: 8px; }}",
                )
            n_lbl = cell0.findChild(QLabel, "buyoutRowName")
            if n_lbl is not None:
                _set_ss_if_changed(
                    n_lbl,
                    f"font-size: 14px; font-weight: 700; color: {name_color}; background: transparent;",
                )
            sub_lbl = cell0.findChild(QLabel, "buyoutRowSub")
            if sub_lbl is not None:
                sub_parts = [it.category_ru]
                if it.is_stackable:
                    sub_parts.append("📦 стак")
                if it.warning:
                    sub_parts.append(f"⚠ {it.warning}")
                sub_lbl.setText("  ·  ".join(sub_parts))
                _set_ss_if_changed(
                    sub_lbl,
                    "font-size: 11px; font-weight: 600; color: #fbbf24; background: transparent;"
                    if it.warning
                    else "font-size: 11px; font-weight: 600; color: #94a3b8; background: transparent;",
                )

        # Col 4: Discount spinbox special value text & override highlight
        cell4 = self._table.cellWidget(row, 4)
        disc_w = cell4.findChild(QDoubleSpinBox, "buyoutRowDiscSpin") if cell4 is not None else None
        if isinstance(disc_w, QDoubleSpinBox):
            disc_w.setSpecialValueText(f"общ -{bl.discount_pct:g}%")
            if it.discount_override_pct is not None:
                _set_ss_if_changed(
                    disc_w,
                    "font-size: 12px; font-weight: 700; color: #fbbf24; border-color: #d97706; padding: 2px 4px;",
                )
            else:
                _set_ss_if_changed(
                    disc_w,
                    "font-size: 12px; font-weight: 600; color: #e2e8f0; padding: 2px 4px;",
                )

        # Col 3: Optimal Auction Reference Price / unit
        cell3 = self._table.cellWidget(row, 3)
        if cell3 is not None:
            top3 = cell3.findChild(QLabel, "aucTop")
            bot3 = cell3.findChild(QLabel, "aucBot")
            ref_val = it.manual_ref_unit if (it.manual_ref_unit and it.manual_ref_unit > 0) else it.optimal_sell_unit
            if it.price_loading:
                t3, b3, c3, bc3 = "⏳ ...", "загрузка", "#94a3b8", "#64748b"
                tip3 = "Загрузка лотов и истории с аукциона..."
            elif ref_val is not None and ref_val > 0:
                src_lbl = it.ref_source or "аукцион"
                t3 = f"{fmt_rub(ref_val)} ₽"
                b3 = src_lbl
                c3 = "#fbbf24" if it.manual_ref_unit is not None else "#f1f5f9"
                bc3 = "#fbbf24" if it.manual_ref_unit is not None else "#94a3b8"
                tip_lines = [f"Оптимальная цена продажи на ауке: {fmt_rub(ref_val)} ₽/шт ({src_lbl})"]
                if it.min_lot_unit is not None:
                    tip_lines.append(f"Абсолютный мин. лот: {fmt_rub(it.min_lot_unit)} ₽ (стак: {it.min_lot_amount} шт)")
                if it.median_sell_unit is not None:
                    tip_lines.append(f"Медиана продаж (история): {fmt_rub(it.median_sell_unit)} ₽")
                if it.stack_note:
                    tip_lines.append(it.stack_note)
                tip_lines.append("Двойной клик — задать цену аукциона вручную.")
                tip3 = "\n".join(tip_lines)
            else:
                t3, b3, c3, bc3 = "нет цены", "2×клик: ввод", "#f87171", "#fca5a5"
                tip3 = (it.stack_note or "Нет данных на аукционе") + "\nДвойной клик — задать цену вручную."
            if top3 is not None:
                top3.setText(t3)
                top3.setStyleSheet(
                    f"font-size: 13px; font-weight: 700; color: {c3}; "
                    "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
                )
            if bot3 is not None:
                bot3.setText(b3)
                bot3.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {bc3}; background: transparent;")
            cell3.setToolTip(tip3)

        # Col 5: Buyout Price / unit
        cell5 = self._table.cellWidget(row, 5)
        if cell5 is not None:
            top5 = cell5.findChild(QLabel, "buyTop")
            bot5 = cell5.findChild(QLabel, "buyBot")
            if it.buy_unit is not None and it.buy_unit > 0:
                t5 = f"{fmt_rub(it.buy_unit)} ₽"
                b5 = format_chat_price(it.buy_unit, True) if (bl.chat_compact and it.buy_unit >= 1000) else "за 1 шт"
                c5, bc5 = "#2dd4bf", "#5eead4"
            else:
                t5, b5, c5, bc5 = "—", "", "#4e525d", "#4e525d"
            if top5 is not None:
                top5.setText(t5)
                top5.setStyleSheet(
                    f"font-size: 14px; font-weight: 800; color: {c5}; "
                    "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
                )
            if bot5 is not None:
                bot5.setText(b5)
                bot5.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {bc5}; background: transparent;")

        # Col 6: Total Buyout Cost
        cell6 = self._table.cellWidget(row, 6)
        if cell6 is not None:
            top6 = cell6.findChild(QLabel, "totTop")
            bot6 = cell6.findChild(QLabel, "totBot")
            if it.buy_total is not None and it.buy_total > 0:
                t6 = f"{fmt_rub(it.buy_total)} ₽"
                b6 = f"{format_chat_price(it.buy_total, True)} (×{it.amount})" if it.amount > 1 else ""
                c6, bc6 = "#ffffff", "#94a3b8"
            else:
                t6, b6, c6, bc6 = "—", "", "#4e525d", "#4e525d"
            if top6 is not None:
                top6.setText(t6)
                top6.setStyleSheet(
                    f"font-size: 14px; font-weight: 800; color: {c6}; "
                    "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
                )
            if bot6 is not None:
                bot6.setText(b6)
                bot6.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {bc6}; background: transparent;")

        # Col 7: Net Profit & ROI (after auction commission)
        cell7 = self._table.cellWidget(row, 7)
        if cell7 is not None:
            top7 = cell7.findChild(QLabel, "profTop")
            bot7 = cell7.findChild(QLabel, "profBot")
            if it.profit_total is not None and it.roi_pct is not None:
                sign = "+" if it.profit_total > 0 else ""
                t7 = f"{sign}{fmt_rub(it.profit_total)} ₽"
                b7 = f"ROI {sign}{it.roi_pct:.1f}%"
                if it.profit_total > 0:
                    c7, bc7 = "#4ade80", "#86efac"
                elif it.profit_total < 0:
                    c7, bc7 = "#f87171", "#fca5a5"
                else:
                    c7, bc7 = "#e2e8f0", "#94a3b8"
            else:
                t7, b7, c7, bc7 = "—", "", "#4e525d", "#4e525d"
            if top7 is not None:
                top7.setText(t7)
                _set_ss_if_changed(
                    top7,
                    f"font-size: 14px; font-weight: 800; color: {c7}; "
                    "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;",
                )
            if bot7 is not None:
                bot7.setText(b7)
                _set_ss_if_changed(bot7, f"font-size: 11px; font-weight: 700; color: {bc7}; background: transparent;")
            cell7.setToolTip(
                f"Чистая прибыль после перепродажи на ауке с комиссией {self.config.commission_pct:.1f}%"
            )

        # Col 8: Liquidity / Active volume
        cell8 = self._table.cellWidget(row, 8)
        if cell8 is not None:
            top8 = cell8.findChild(QLabel, "liqTop")
            bot8 = cell8.findChild(QLabel, "liqBot")
            if it.active_lots_count > 0 or it.sales_24h > 0:
                t8 = f"24ч: {it.sales_24h} прод."
                b8 = f"аук: {it.active_units_total} шт"
                c8 = "#e2e8f0" if it.sales_24h > 0 else "#fbbf24"
                bc8 = "#94a3b8"
            else:
                t8, b8, c8, bc8 = "—", "", "#4e525d", "#4e525d"
            if top8 is not None:
                top8.setText(t8)
                top8.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {c8}; background: transparent;")
            if bot8 is not None:
                bot8.setText(b8)
                bot8.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {bc8}; background: transparent;")
            cell8.setToolTip(
                f"Продаж за 24ч: {it.sales_24h} | за 72ч: {it.sales_72h}\n"
                f"Активных лотов: {it.active_lots_count} ({it.active_units_total} шт)"
            )

    # ---------------- Row Mutations ----------------

    def _find_entry(self, entry_id: str) -> BuyoutItem | None:
        return next((x for x in self.current_list.items if x.entry_id == entry_id), None)

    def _on_row_qty_changed(self, entry_id: str, val: int) -> None:
        if self._rebuilding_ui:
            return
        it = self._find_entry(entry_id)
        if it is None:
            return
        it.amount = max(1, int(val))
        it.is_stackable = (it.category in STACKABLE_CATEGORIES) or (it.amount > 1) or (it.min_lot_amount > 1)
        self._recalculate_and_refresh()

    def _on_row_tier_changed(self, entry_id: str, *, qlt: int | None = None, ptn: int | None = None) -> None:
        if self._rebuilding_ui:
            return
        it = self._find_entry(entry_id)
        if it is None:
            return
        if qlt is not None:
            it.qlt = int(qlt)
        if ptn is not None:
            it.ptn = int(ptn)
        self._recalculate_and_refresh()

    def _on_row_discount_changed(self, entry_id: str, val: float) -> None:
        if self._rebuilding_ui:
            return
        it = self._find_entry(entry_id)
        if it is None:
            return
        it.discount_override_pct = None if val < 0 else float(val)
        self._recalculate_and_refresh()

    def _on_table_double_click(self, row: int, col: int) -> None:
        bl = self.current_list
        if row < 0 or row >= len(bl.items):
            return
        it = bl.items[row]
        if col == 3:
            self._edit_row_manual_price(it.entry_id)
        elif col == 0:
            self._open_row_in_market(it.entry_id)

    def _edit_row_manual_price(self, entry_id: str) -> None:
        it = self._find_entry(entry_id)
        if it is None:
            return
        cur = int(round(it.manual_ref_unit or it.optimal_sell_unit or 0))
        val, ok = QInputDialog.getInt(
            self,
            "Цена на аукционе (вручную)",
            f"Цена продажи 1 шт «{it.name_ru}» на аукционе (₽).\nУкажите 0, чтобы вернуть авто-расчёт по аукциону:",
            value=cur,
            minValue=0,
            maxValue=2_000_000_000,
        )
        if not ok:
            return
        it.manual_ref_unit = float(val) if val > 0 else None
        self._recalculate_and_refresh()

    def _open_row_in_market(self, entry_id: str) -> None:
        it = self._find_entry(entry_id)
        if it is None:
            return
        tier = (
            (it.qlt if item_supports_quality(it.item_id, it.category) else 0, it.ptn if item_supports_upgrade(it.category) else 0)
            if (item_supports_quality(it.item_id, it.category) or it.ptn > 0)
            else None
        )
        self.on_open_in_market(it.item_id, tier)

    def _remove_row(self, entry_id: str) -> None:
        bl = self.current_list
        bl.items = [x for x in bl.items if x.entry_id != entry_id]
        self._save_lists()
        self._rebuild_table()
        self._update_summary_and_chat()

    # ---------------- Summary & Clipboard Copy ----------------

    def _animate_metric_label(
        self,
        key: str,
        label: QLabel,
        target: float,
        *,
        signed: bool = False,
        duration_ms: int = 175,
    ) -> None:
        """Smoothly roll a numeric metric label to `target` without blocking input."""
        prev_anim = self._metric_anims.get(key)
        if prev_anim is not None:
            try:
                prev_anim.stop()
            except RuntimeError:
                pass

        start_val = self._metric_vals.get(key, 0.0)
        self._metric_vals[key] = float(target)

        def _fmt(v: float) -> str:
            if signed:
                s = "+" if v > 0 else ""
                return f"{s}{fmt_rub(v)} ₽"
            return f"{fmt_rub(v)} ₽"

        if not _animations_enabled() or not self.isVisible() or abs(target - start_val) < 1.0:
            label.setText(_fmt(target))
            return

        anim = QVariantAnimation(self)
        anim.setDuration(duration_ms)
        anim.setStartValue(float(start_val))
        anim.setEndValue(float(target))
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(lambda val, lbl=label: lbl.setText(_fmt(float(val))))
        self._metric_anims[key] = anim
        anim.start(QVariantAnimation.DeleteWhenStopped)

    def _pulse_rows(self, rows: list[int], *, rgb: tuple[int, int, int] = (56, 189, 248)) -> None:
        """Very gentle 200ms accent tint fade on col 0 of updated/added rows."""
        if not _animations_enabled() or not self.isVisible() or not rows:
            return
        targets: list[QWidget] = []
        for r in rows[:24]:
            if r < 0 or r >= self._table.rowCount():
                continue
            w = self._table.cellWidget(r, 0)
            if w is not None:
                targets.append(w)
        if not targets:
            return

        red, grn, blu = rgb
        anim = QVariantAnimation(self)
        anim.setDuration(200)
        anim.setStartValue(36)
        anim.setEndValue(0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        last_step = [-1]

        def _apply(val: object) -> None:
            alpha = (max(0, int(val)) // 6) * 6
            if alpha == last_step[0]:
                return
            last_step[0] = alpha
            ss = (
                f"QWidget#buyoutRowCell {{ background-color: rgba({red}, {grn}, {blu}, {alpha}); }}"
                if alpha > 0
                else "QWidget#buyoutRowCell { background: transparent; }"
            )
            for w in targets:
                try:
                    w.setStyleSheet(ss)
                except RuntimeError:
                    pass

        def _done() -> None:
            _apply(0)
            if anim in self._row_pulse_anims:
                self._row_pulse_anims.remove(anim)

        anim.valueChanged.connect(_apply)
        anim.finished.connect(_done)
        self._row_pulse_anims.append(anim)
        anim.start(QVariantAnimation.DeleteWhenStopped)

    def _update_summary_and_chat(self) -> None:
        bl = self.current_list
        summary = summarize_buyout_list(bl, commission_pct=self.config.commission_pct)

        self._deal_counts_lbl.setText(
            f"Позиций: {summary.total_positions} · Шт: {summary.total_units}"
            + (f" · без цены: {summary.unpriced_positions}" if summary.unpriced_positions > 0 else "")
        )

        if summary.priced_positions > 0:
            self._animate_metric_label("buy", self._tot_buy_lbl, summary.total_buy_cost, signed=False)
            self._tot_buy_sub.setText(f"≈ {format_chat_price(summary.total_buy_cost, True)}")
            self._animate_metric_label("sell", self._tot_sell_lbl, summary.total_sell_net, signed=False)
            self._tot_sell_sub.setText(f"ком. -{fmt_rub(summary.total_commission)} ₽")

            sign = "+" if summary.total_profit > 0 else ""
            self._animate_metric_label("profit", self._tot_profit_lbl, summary.total_profit, signed=True)
            self._tot_profit_sub.setText(f"ROI {sign}{summary.total_roi_pct:.1f}%")

            if summary.total_profit > 0:
                p_color, p_sub_color, p_accent = "#4ade80", "#86efac", "#22c55e"
            elif summary.total_profit < 0:
                p_color, p_sub_color, p_accent = "#f87171", "#fca5a5", "#ef4444"
            else:
                p_color, p_sub_color, p_accent = "#e2e8f0", "#94a3b8", UI_COLORS["border"]
            _set_ss_if_changed(
                self._tot_profit_lbl,
                f"font-size: 17px; font-weight: 800; color: {p_color}; "
                "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;",
            )
            _set_ss_if_changed(
                self._tot_profit_sub,
                f"font-size: 11px; font-weight: 700; color: {p_sub_color}; background: transparent;",
            )
            _set_ss_if_changed(
                self._tile_prof,
                f"QFrame#buyoutMetricTile {{ background-color: {UI_COLORS['bg_input']}; border: 1px solid {p_accent}; "
                f"border-radius: 10px; }}",
            )
            self._tot_hint_lbl.setText(
                f"Валовая продажа: {fmt_rub(summary.total_sell_gross)} ₽ (комиссия {self.config.commission_pct:.0f}%)"
            )
        else:
            self._stop_metric_anims()
            self._metric_vals["buy"] = 0.0
            self._metric_vals["sell"] = 0.0
            self._metric_vals["profit"] = 0.0
            self._tot_buy_lbl.setText("—")
            self._tot_buy_sub.setText("")
            self._tot_sell_lbl.setText("—")
            self._tot_sell_sub.setText("")
            self._tot_profit_lbl.setText("—")
            self._tot_profit_sub.setText("")
            self._tot_profit_lbl.setStyleSheet(
                "font-size: 17px; font-weight: 800; color: #4ade80; "
                "font-family: 'Consolas', 'Cascadia Mono', monospace; background: transparent;"
            )
            self._tile_prof.setStyleSheet(
                f"QFrame#buyoutMetricTile {{ background-color: {UI_COLORS['bg_input']}; border: 1px solid {UI_COLORS['border']}; "
                f"border-radius: 10px; }}"
            )
            self._tot_hint_lbl.setText("Добавьте предметы выше — цены подтянутся автоматически.")

        chat_msg = format_chat_spam_message(bl)
        self._chat_preview.setText(chat_msg)
        n_chars = len(chat_msg)
        self._chat_len_lbl.setText(f"{n_chars} симв.")
        if n_chars > 220:
            self._chat_len_lbl.setStyleSheet(
                make_pill_style(UI_COLORS["amber_soft"], bg_alpha=0.18, border_alpha=0.55, radius=6, padding="2px 9px", font_size=12)
            )
        else:
            self._chat_len_lbl.setStyleSheet(
                f"font-size: 12px; font-weight: 700; color: {UI_COLORS['text_secondary']}; "
                f"background-color: {UI_COLORS['bg_input']}; border: 1px solid {UI_COLORS['border']}; border-radius: 6px; padding: 2px 9px;"
            )
        self._copy_chat_btn.setEnabled(bool(chat_msg))
        self._copy_offer_btn.setEnabled(summary.priced_positions > 0)

    def _copy_chat_message(self) -> None:
        msg = self._chat_preview.text().strip()
        if not msg:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(msg)
        self._copy_chat_btn.setText("✓ Скопировано")
        self._copy_chat_timer.start()
        self.on_status("Текст скупки для чата скопирован в буфер обмена.")
        show_toast(self, "Текст для торгового чата скопирован!", kind="success", duration_ms=2000)

    def _copy_deal_offer(self) -> None:
        bl = self.current_list
        summary = summarize_buyout_list(bl, commission_pct=self.config.commission_pct)
        offer = format_deal_offer_message(bl, summary)
        if not offer:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(offer)
        self._copy_offer_btn.setText("✓ Скопировано")
        self._copy_offer_timer.start()
        self.on_status("Оффер для продавца скопирован в буфер обмена.")
        show_toast(self, "Оффер для продавца скопирован в буфер!", kind="success", duration_ms=2000)
