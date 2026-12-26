"""PySide6 3rd Tab: Screenshot Loot Value Calculator & Sell-Channel Advisor."""

from __future__ import annotations

from pathlib import Path
import threading
import uuid
from typing import Callable

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from analyzer import ALL_QUALITIES, QUALITY_NAMES, DiskCache
from api_client import StalzoneApiClient
from catalog import get_rarity_hex, resolve_local_asset_path
from icon_loader import ItemIconLoader, make_fallback_pixmap
from loot_catalog import (
    CORE_LOOT_CATEGORIES,
    LootCatalog,
    LootItemInfo,
    VendorPriceCache,
    fetch_or_load_wiki_loot,
    is_open_world_loot,
)
from loot_recognizer import (
    HAS_CV2,
    DetectedLootSlot,
    LootIconIndex,
    recognize_screenshot_local,
    recognize_screenshot_vision,
    warm_digit_templates,
)
from loot_valuator import (
    SELL_AUCTION,
    SELL_FENCE,
    SELL_LABELS,
    SELL_PERSONAL,
    SELL_UNKNOWN,
    LootEntry,
    evaluate_loot_entry,
    fetch_entries_prices,
    format_loot_report,
    summarize_loot,
)
from monitor import MonitorConfig
from qt_market import FlowLayout
from ui_helpers import (
    UI_ANIM_MS,
    UI_COLORS,
    AnimatedStackedWidget,
    EmptyStateCard,
    InfoBanner,
    SectionHeader,
    fade_in_widget,
    fmt_rub,
    format_rich_tooltip,
    make_pill_style,
    show_toast,
)

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
_CHANNEL_COLORS = {
    SELL_AUCTION: UI_COLORS["green_soft"],
    SELL_FENCE: UI_COLORS["amber_soft"],
    SELL_PERSONAL: UI_COLORS["text_secondary"],
    SELL_UNKNOWN: UI_COLORS["text_muted"],
}

# High-contrast artifact quality palette (distinct bg, border, and crisp text for instant visual recognition)
_ARTIFACT_QUALITY_STYLES: dict[int, dict[str, object]] = {
    0: {"rgb": (148, 163, 184), "fg": "#f1f5f9", "row_alpha": 46, "badge_alpha": 72, "border": "#cbd5e1"},   # Обычный
    1: {"rgb": (34, 197, 94),   "fg": "#bbf7d0", "row_alpha": 58, "badge_alpha": 92, "border": "#4ade80"},   # Необычный
    2: {"rgb": (59, 130, 246),  "fg": "#bfdbfe", "row_alpha": 62, "badge_alpha": 96, "border": "#60a5fa"},   # Особый
    3: {"rgb": (168, 85, 247),  "fg": "#e9d5ff", "row_alpha": 66, "badge_alpha": 102, "border": "#c084fc"},  # Редкий
    4: {"rgb": (239, 68, 68),   "fg": "#fecaca", "row_alpha": 70, "badge_alpha": 108, "border": "#f87171"},  # Исключительный
    5: {"rgb": (245, 158, 11),  "fg": "#fef08a", "row_alpha": 76, "badge_alpha": 116, "border": "#fbbf24"},  # Легендарный
}


def _artifact_quality_style(qlt: int) -> dict[str, object]:
    return _ARTIFACT_QUALITY_STYLES.get(max(0, min(5, int(qlt))), _ARTIFACT_QUALITY_STYLES[0])


def _artifact_combo_qss(qlt: int) -> str:
    st = _artifact_quality_style(qlt)
    r, g, b = st["rgb"]  # type: ignore[misc]
    fg = st["fg"]
    bd = st["border"]
    a = st["badge_alpha"]
    return (
        f"QComboBox {{ background-color: rgba({r}, {g}, {b}, {a / 255.0:.2f}); "
        f"border: 2px solid {bd}; border-radius: 6px; color: {fg}; "
        "font-weight: 800; padding: 2px 6px; min-height: 22px; }"
        f"QComboBox:hover {{ background-color: rgba({r}, {g}, {b}, {min(1.0, (a + 32) / 255.0):.2f}); }}"
        f"QComboBox QAbstractItemView {{ background-color: {UI_COLORS['bg_surface']}; "
        f"border: 1px solid {bd}; color: {UI_COLORS['text_primary']}; }}"
    )


def _qimage_to_bgr(img: QImage) -> "np.ndarray":
    conv = img.convertToFormat(QImage.Format_RGB888)
    w, h = conv.width(), conv.height()
    bpl = conv.bytesPerLine()
    ptr = conv.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=h * bpl).reshape((h, bpl))
    rgb = arr[:, : w * 3].reshape((h, w, 3))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _qimage_to_png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


class LootImageCanvas(QWidget):
    """Interactive screenshot canvas with drag-and-drop, ROI selection, and slot overlay."""

    image_dropped = Signal(str)
    roi_changed = Signal(object)
    slot_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumSize(280, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._pixmap: QPixmap | None = None
        self._img_size: tuple[int, int] = (0, 0)
        self._entries: list[LootEntry] = []
        self._selected_entry_id: str | None = None
        self._show_overlay: bool = True
        self._roi: tuple[int, int, int, int] | None = None

        self._drag_over = False
        self._dragging = False
        self._drag_start = QPoint()
        self._drag_end = QPoint()
        self._draw_rect = QRectF()

    def set_image(self, image: QImage | None) -> None:
        if image is None or image.isNull():
            self._pixmap = None
            self._img_size = (0, 0)
            self._roi = None
        else:
            self._pixmap = QPixmap.fromImage(image)
            self._img_size = (image.width(), image.height())
            self._roi = None
        self.update()

    def set_entries(self, entries: list[LootEntry]) -> None:
        self._entries = list(entries)
        self.update()

    def set_selected_entry_id(self, entry_id: str | None) -> None:
        self._selected_entry_id = entry_id
        self.update()

    def set_show_overlay(self, show: bool) -> None:
        self._show_overlay = bool(show)
        self.update()

    def set_roi(self, roi: tuple[int, int, int, int] | None) -> None:
        self._roi = roi
        self.update()

    def _compute_draw_rect(self) -> QRectF:
        if self._pixmap is None or self._pixmap.isNull():
            return QRectF()
        pw, ph = self._pixmap.width(), self._pixmap.height()
        ww, wh = max(1, self.width() - 16), max(1, self.height() - 16)
        scale = min(ww / max(1, pw), wh / max(1, ph))
        dw, dh = pw * scale, ph * scale
        dx = (self.width() - dw) * 0.5
        dy = (self.height() - dh) * 0.5
        return QRectF(dx, dy, dw, dh)

    def _widget_to_image(self, pt: QPoint) -> tuple[int, int] | None:
        dr = self._compute_draw_rect()
        if dr.isEmpty() or self._img_size[0] <= 0 or self._img_size[1] <= 0:
            return None
        rx = (pt.x() - dr.x()) / max(1.0, dr.width())
        ry = (pt.y() - dr.y()) / max(1.0, dr.height())
        ix = max(0, min(self._img_size[0] - 1, int(round(rx * self._img_size[0]))))
        iy = max(0, min(self._img_size[1] - 1, int(round(ry * self._img_size[1]))))
        return ix, iy

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in _IMAGE_EXTS:
                    self._drag_over = True
                    self.update()
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self._drag_over = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._drag_over = False
        self.update()
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.suffix.lower() in _IMAGE_EXTS:
                    self.image_dropped.emit(str(p))
                    event.acceptProposedAction()
                    return

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._pixmap is not None:
            self._dragging = True
            self._drag_start = event.pos()
            self._drag_end = event.pos()
            self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._drag_end = event.pos()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            dist = (event.pos() - self._drag_start).manhattanLength()
            if dist >= 14 and self._pixmap is not None:
                p1 = self._widget_to_image(self._drag_start)
                p2 = self._widget_to_image(event.pos())
                if p1 is not None and p2 is not None:
                    x0, y0 = min(p1[0], p2[0]), min(p1[1], p2[1])
                    w, h = abs(p1[0] - p2[0]), abs(p1[1] - p2[1])
                    if w >= 24 and h >= 24:
                        self._roi = (x0, y0, w, h)
                        self.roi_changed.emit(self._roi)
                        self.update()
                        return
            elif dist < 14:
                ip = self._widget_to_image(event.pos())
                if ip is not None:
                    ix, iy = ip
                    for e in self._entries:
                        if e.cell_rect is not None:
                            cx, cy, cw, ch = e.cell_rect
                            if cx <= ix <= cx + cw and cy <= iy <= cy + ch:
                                self.slot_clicked.emit(e.entry_id)
                                break
            self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = UI_COLORS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        rect = self.rect()
        p.fillRect(rect, QColor(c["bg_input"]))

        if self._pixmap is None or self._pixmap.isNull():
            box = rect.adjusted(14, 14, -14, -14)
            if self._drag_over:
                p.setBrush(QColor(59, 130, 246, 26))
                p.setPen(QPen(QColor(c["blue_soft"]), 2.0, Qt.DashLine))
            else:
                p.setBrush(QColor(c["bg_surface"]))
                p.setPen(QPen(QColor(c["border_strong"]), 1.5, Qt.DashLine))
            p.drawRoundedRect(box, 12, 12)

            cx = rect.center().x()
            cy = rect.center().y()

            # Circular icon badge
            badge_r = 26
            p.setBrush(QColor(c["bg_surface_alt"]))
            p.setPen(QPen(QColor(c["blue_soft"] if self._drag_over else c["border_strong"]), 1.2))
            p.drawEllipse(QPoint(cx, cy - 58), badge_r, badge_r)
            p.setPen(QColor(c["text_primary"]))
            p.setFont(QFont("Segoe UI Emoji", 18))
            p.drawText(QRect(cx - badge_r, cy - 58 - badge_r, badge_r * 2, badge_r * 2), Qt.AlignCenter, "📷")

            p.setPen(QColor(c["text_primary"]))
            p.setFont(QFont("Segoe UI", 12, QFont.Bold))
            p.drawText(
                rect.adjusted(28, cy - 22, -28, 0),
                Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                "Отпустите файл для распознавания"
                if self._drag_over
                else "Перетащите скриншот сюда или нажмите Ctrl+V",
            )
            p.setPen(QColor(c["text_secondary"]))
            p.setFont(QFont("Segoe UI", 10))
            p.drawText(
                rect.adjusted(32, cy + 16, -32, 0),
                Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                "Подойдёт скриншот рюкзака, инвентаря, схрона или всего экрана\n(Win+Shift+S → Ctrl+V)",
            )
            p.end()
            return

        dr = self._compute_draw_rect()
        self._draw_rect = dr
        p.drawPixmap(dr, self._pixmap, QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))

        sx = dr.width() / max(1, self._img_size[0])
        sy = dr.height() / max(1, self._img_size[1])

        if self._roi is not None:
            rx, ry, rw, rh = self._roi
            roi_r = QRectF(dr.x() + rx * sx, dr.y() + ry * sy, rw * sx, rh * sy)
            p.setPen(QPen(QColor(c["blue_soft"]), 2.0, Qt.DashLine))
            p.setBrush(QColor(59, 130, 246, 22))
            p.drawRect(roi_r)

        if self._show_overlay:
            badge_font = QFont("Segoe UI", 8, QFont.Bold)
            p.setFont(badge_font)
            for e in self._entries:
                if e.cell_rect is None or e.cell_rect[2] <= 0 or e.cell_rect[3] <= 0:
                    continue
                cx, cy, cw, ch = e.cell_rect
                sr = QRectF(dr.x() + cx * sx, dr.y() + cy * sy, cw * sx, ch * sy)
                is_sel = e.entry_id == self._selected_entry_id
                if e.category == "artefact":
                    q_st = _artifact_quality_style(e.qlt)
                    col_hex = c["blue_soft"] if is_sel else str(q_st["border"])
                    col = QColor(col_hex)
                    fill = QColor(col)
                    fill.setAlpha(96 if is_sel else 68)
                    p.setPen(QPen(col, 3.0 if is_sel else 2.2))
                else:
                    col_hex = c["blue_soft"] if is_sel else _CHANNEL_COLORS.get(e.sell_channel, c["text_muted"])
                    col = QColor(col_hex)
                    fill = QColor(col)
                    fill.setAlpha(52 if is_sel else 24)
                    p.setPen(QPen(col, 2.5 if is_sel else 1.5))
                p.setBrush(fill)
                p.drawRect(sr)

                if e.amount > 1:
                    txt = f"×{e.amount}"
                    p.fillRect(QRectF(sr.right() - 30, sr.bottom() - 16, 29, 15), QColor(11, 15, 24, 215))
                    p.setPen(QColor(c["text_primary"]))
                    p.drawText(QRectF(sr.right() - 30, sr.bottom() - 16, 27, 15), Qt.AlignRight | Qt.AlignVCenter, txt)

        if self._dragging:
            sel_r = QRect(self._drag_start, self._drag_end).normalized()
            p.setPen(QPen(QColor(c["blue_soft"]), 1.8, Qt.DashLine))
            p.setBrush(QColor(59, 130, 246, 30))
            p.drawRect(sel_r)

        if self._drag_over:
            p.setPen(QPen(QColor(c["blue_soft"]), 2.5))
            p.setBrush(QColor(59, 130, 246, 26))
            p.drawRoundedRect(rect.adjusted(6, 6, -6, -6), 10, 10)

        p.end()


class ItemPickerDialog(QDialog):
    """Dialog to choose or replace a loot item, showing Top-5 visual candidates + full search."""

    def __init__(
        self,
        catalog: LootCatalog,
        icon_loader: ItemIconLoader,
        candidates: list[tuple[str, float]] | None = None,
        initial_query: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.icon_loader = icon_loader
        self.selected_item_id: str | None = None
        self.setWindowTitle("Выбор предмета")
        self.resize(560, 580)

        c = UI_COLORS
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lay.addWidget(
            SectionHeader(
                "Выбор предмета из каталога",
                "Двойной клик по строке сразу добавит или заменит предмет",
            )
        )

        if candidates:
            cand_lbl = QLabel("Похожие по иконке (Топ-5 совпадений):")
            cand_lbl.setStyleSheet(f"font-weight: 700; font-size: 11px; color: {c['amber_soft']};")
            lay.addWidget(cand_lbl)

            self._cand_list = QListWidget()
            self._cand_list.setMaximumHeight(160)
            self._cand_list.setIconSize(QSize(26, 26))
            for iid, score in candidates[:5]:
                it = catalog.by_id.get(iid)
                if it is None:
                    continue
                tag = "Аукцион" if it.is_auctionable else ("Личный" if it.is_personal else "Скупщик")
                lw = QListWidgetItem(f"{it.name_ru}  ({it.category_ru} · {tag} · {int(round(score * 100))}%)")
                lw.setData(Qt.UserRole, iid)
                ico = self._get_icon(it)
                if ico is not None:
                    lw.setIcon(ico)
                self._cand_list.addItem(lw)
            self._cand_list.itemDoubleClicked.connect(self._accept_list_item)
            lay.addWidget(self._cand_list)

        search_lbl = QLabel("Поиск по всему каталогу STALCRAFT:")
        search_lbl.setStyleSheet(f"font-weight: 700; font-size: 11px; color: {c['text_secondary']};")
        lay.addWidget(search_lbl)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(lambda: self._refresh_search(self._search_edit.text()))

        self._search_edit = QLineEdit(initial_query)
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("Введите название предмета (например: Копыто, Осколок, Аммиак)...")
        self._search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        lay.addWidget(self._search_edit)

        self._search_list = QListWidget()
        self._search_list.setIconSize(QSize(26, 26))
        self._search_list.itemDoubleClicked.connect(self._accept_list_item)
        lay.addWidget(self._search_list, 1)

        btn_row = QHBoxLayout()
        self._match_lbl = QLabel("")
        self._match_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_muted']};")
        btn_row.addWidget(self._match_lbl)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("Отмена")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        ok_btn = QPushButton("✓ Выбрать")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.clicked.connect(self._on_ok)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)

        self._refresh_search(initial_query)
        self._search_edit.setFocus()

    def _get_icon(self, it: LootItemInfo):
        ico = self.icon_loader.get_icon(it.item_id, 26, fetch_if_missing=True)
        if ico is not None:
            return ico
        col = get_rarity_hex(it.category, it.color) or UI_COLORS["text_muted"]
        return QIcon(make_fallback_pixmap(26, col))

    def _refresh_search(self, text: str) -> None:
        self._search_list.setUpdatesEnabled(False)
        try:
            self._search_list.clear()
            hits = self.catalog.search(text, limit=80)
            for it in hits:
                tag = "Аукцион" if it.is_auctionable else ("Личный" if it.is_personal else "Скупщик")
                lw = QListWidgetItem(f"{it.name_ru}  [{it.category_ru} · {tag}]")
                lw.setData(Qt.UserRole, it.item_id)
                ico = self._get_icon(it)
                if ico is not None:
                    lw.setIcon(ico)
                self._search_list.addItem(lw)
            self._match_lbl.setText(f"Показано: {self._search_list.count()}")
            if self._search_list.count() > 0:
                self._search_list.setCurrentRow(0)
        finally:
            self._search_list.setUpdatesEnabled(True)

    def _accept_list_item(self, item: QListWidgetItem) -> None:
        iid = item.data(Qt.UserRole)
        if iid:
            self.selected_item_id = str(iid)
            self.accept()

    def _on_ok(self) -> None:
        cur = self._search_list.currentItem()
        if cur is not None and cur.data(Qt.UserRole):
            self.selected_item_id = str(cur.data(Qt.UserRole))
            self.accept()
            return
        if hasattr(self, "_cand_list"):
            c_cur = self._cand_list.currentItem()
            if c_cur is not None and c_cur.data(Qt.UserRole):
                self.selected_item_id = str(c_cur.data(Qt.UserRole))
                self.accept()
                return
        self.reject()


class LootSettingsDialog(QDialog):
    """Settings dialog for loot recognition engine, icon pack, and Vision API."""

    def __init__(
        self,
        config: MonitorConfig,
        icons_loaded_count: int,
        total_catalog_count: int,
        on_download_icons: Callable[[tuple[str, ...]], None],
        on_rebuild_index: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Настройки оценки лута")
        self.resize(520, 520)

        c = UI_COLORS
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        lay.addWidget(
            SectionHeader(
                "Настройки распознавания скриншотов",
                "По умолчанию работает быстрое локальное распознавание по иконкам — бесплатно и без ключей",
            )
        )

        # Recognition Card
        rec_card = QFrame()
        rec_card.setObjectName("cardFrame")
        rl = QVBoxLayout(rec_card)
        rl.setContentsMargins(12, 10, 12, 10)
        rl.setSpacing(8)

        eng_row = QHBoxLayout()
        eng_lbl = QLabel("Способ распознавания:")
        eng_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-weight: 600;")
        eng_row.addWidget(eng_lbl)
        self._engine_cb = QComboBox()
        self._engine_cb.addItem("Локально (по иконкам, бесплатно и быстро)", "local")
        self._engine_cb.addItem("AI Vision (нейросеть Gemini / OpenAI)", "vision")
        self._engine_cb.setCurrentIndex(0 if config.loot_engine == "local" else 1)
        self._engine_cb.setToolTip(
            format_rich_tooltip(
                "Движок распознавания",
                "• Локально — сравнивает иконки со встроенной базой, не требует API-ключей.\n"
                "• AI Vision — отправляет картинку в нейросеть (нужен ваш API-ключ).",
            )
        )
        eng_row.addWidget(self._engine_cb, 1)
        rl.addLayout(eng_row)

        conf_row = QHBoxLayout()
        conf_lbl = QLabel("Точность совпадения:")
        conf_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-weight: 600;")
        conf_row.addWidget(conf_lbl)
        self._conf_slider = QSlider(Qt.Horizontal)
        self._conf_slider.setRange(35, 90)
        self._conf_slider.setValue(int(round(config.loot_min_confidence * 100)))
        self._conf_slider.setToolTip(
            format_rich_tooltip(
                "Порог совпадения иконок",
                "Ниже (50–60%) — находит больше предметов, но может ошибаться.\n"
                "Выше (68–80%) — меньше ложных срабатываний. Рекомендуется 68%.",
            )
        )
        self._conf_val_lbl = QLabel(f"{self._conf_slider.value()}%")
        self._conf_val_lbl.setFixedWidth(42)
        self._conf_val_lbl.setStyleSheet(f"color: {c['blue_soft']}; font-weight: 700;")
        self._conf_slider.valueChanged.connect(lambda v: self._conf_val_lbl.setText(f"{v}%"))
        conf_row.addWidget(self._conf_slider, 1)
        conf_row.addWidget(self._conf_val_lbl)
        rl.addLayout(conf_row)
        lay.addWidget(rec_card)

        # Icon pack box
        icon_frame = QFrame()
        icon_frame.setObjectName("cardFrame")
        il = QVBoxLayout(icon_frame)
        il.setContentsMargins(12, 10, 12, 10)
        il.setSpacing(8)
        il.addWidget(
            SectionHeader(
                "Локальная база иконок",
                f"Загружено {icons_loaded_count} из {total_catalog_count} предметов",
            )
        )
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        dl_core = QPushButton("📥 Иконки лута (~1000)")
        dl_core.setCursor(Qt.PointingHandCursor)
        dl_core.setToolTip("Скачать иконки только для лута (хлам, ресурсы, артефакты) — быстрее")
        dl_core.clicked.connect(lambda: on_download_icons(CORE_LOOT_CATEGORIES))
        dl_all = QPushButton("📥 Все предметы")
        dl_all.setCursor(Qt.PointingHandCursor)
        dl_all.setToolTip("Скачать полную базу иконок всех предметов STALCRAFT")
        dl_all.clicked.connect(lambda: on_download_icons(()))
        rebuild_btn = QPushButton("↻ Пересобрать индекс")
        rebuild_btn.setCursor(Qt.PointingHandCursor)
        rebuild_btn.setToolTip("Перестроить индекс локального поиска по уже скачанным иконкам")
        rebuild_btn.clicked.connect(on_rebuild_index)
        btn_row.addWidget(dl_core)
        btn_row.addWidget(dl_all)
        btn_row.addWidget(rebuild_btn)
        il.addLayout(btn_row)
        lay.addWidget(icon_frame)

        # Vision API box
        vis_frame = QFrame()
        vis_frame.setObjectName("cardFrame")
        vl = QVBoxLayout(vis_frame)
        vl.setContentsMargins(12, 10, 12, 10)
        vl.setSpacing(8)
        vl.addWidget(
            SectionHeader(
                "AI Vision (опционально)",
                "Заполните только если выбрали режим AI Vision выше",
            )
        )

        p_row = QHBoxLayout()
        p_row.addWidget(QLabel("Провайдер:"))
        self._prov_cb = QComboBox()
        self._prov_cb.addItem("Google Gemini", "gemini")
        self._prov_cb.addItem("OpenAI-совместимый", "openai")
        self._prov_cb.setCurrentIndex(0 if config.loot_vision_provider == "gemini" else 1)
        p_row.addWidget(self._prov_cb, 1)
        vl.addLayout(p_row)

        k_row = QHBoxLayout()
        k_row.addWidget(QLabel("API Key:"))
        self._key_edit = QLineEdit(config.loot_vision_api_key)
        self._key_edit.setEchoMode(QLineEdit.Password)
        self._key_edit.setPlaceholderText("Хранится локально в credentials.json")
        k_row.addWidget(self._key_edit, 1)
        vl.addLayout(k_row)

        m_row = QHBoxLayout()
        m_row.addWidget(QLabel("Модель:"))
        self._model_edit = QLineEdit(config.loot_vision_model)
        self._model_edit.setPlaceholderText("gemini-2.5-flash или gpt-4o-mini")
        m_row.addWidget(self._model_edit, 1)
        vl.addLayout(m_row)

        u_row = QHBoxLayout()
        u_row.addWidget(QLabel("Base URL:"))
        self._url_edit = QLineEdit(config.loot_vision_base_url)
        self._url_edit.setPlaceholderText("Опционально для OpenAI-совместимых прокси")
        u_row.addWidget(self._url_edit, 1)
        vl.addLayout(u_row)

        lay.addWidget(vis_frame)

        btn_bot = QHBoxLayout()
        btn_bot.addStretch(1)
        cancel_btn = QPushButton("Отмена")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_bot.addWidget(cancel_btn)
        save_btn = QPushButton("✓ Сохранить")
        save_btn.setObjectName("primaryBtn")
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.clicked.connect(self._on_save)
        btn_bot.addWidget(save_btn)
        lay.addLayout(btn_bot)

    def _on_save(self) -> None:
        self.config.loot_engine = str(self._engine_cb.currentData() or "local")
        self.config.loot_min_confidence = round(self._conf_slider.value() / 100.0, 2)
        self.config.loot_vision_provider = str(self._prov_cb.currentData() or "gemini")
        self.config.loot_vision_api_key = self._key_edit.text().strip()
        self.config.loot_vision_model = self._model_edit.text().strip() or "gemini-2.5-flash"
        self.config.loot_vision_base_url = self._url_edit.text().strip()
        self.accept()


class _LootSignals(QObject):
    recog_done = Signal(int, object, object)
    recog_error = Signal(int, str)
    prices_done = Signal(int, object)
    prices_error = Signal(int, str)
    icons_progress = Signal(int, int, int)
    icons_done = Signal(int, int)
    index_done = Signal(int)
    wiki_items_ready = Signal(object, object)  # wiki_items, done_event
    auto_dl_state = Signal(bool)


class QtLootCalculatorPage(QWidget):
    """3rd Tab: Screenshot Loot Calculator & Auction-vs-Fence Sell Advisor."""

    def __init__(
        self,
        *,
        config: MonitorConfig,
        loot_catalog: LootCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        monitor: object | None,
        icon_loader: ItemIconLoader,
        icons_dir: Path,
        vendor_cache_path: Path,
        index_path: Path,
        on_status: Callable[[str], None],
        on_open_in_market: Callable[[str, tuple[int, int] | None], None],
        on_sync_config: Callable[[bool], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.loot_catalog = loot_catalog
        self.api = api
        self.cache = cache
        self.monitor = monitor
        self.icon_loader = icon_loader
        self.icons_dir = Path(icons_dir)
        self.index_path = Path(index_path)
        self.vendor_cache = VendorPriceCache(vendor_cache_path)
        self._on_status = on_status
        self._on_open_in_market = on_open_in_market
        self._on_sync_config = on_sync_config

        self._signals = _LootSignals(self)
        self._signals.recog_done.connect(self._handle_recog_done)
        self._signals.recog_error.connect(self._handle_recog_error)
        self._signals.prices_done.connect(self._handle_prices_done)
        self._signals.prices_error.connect(self._handle_prices_error)
        self._signals.icons_progress.connect(self._handle_icons_progress)
        self._signals.icons_done.connect(self._handle_icons_done)
        self._signals.index_done.connect(self._handle_index_done)
        self._signals.wiki_items_ready.connect(self._handle_wiki_items_ready)
        self._signals.auto_dl_state.connect(self._handle_auto_dl_state)

        self._stop_event = threading.Event()
        self._recog_gen = 0
        self._price_gen = 0
        self._icon_index: LootIconIndex | None = None
        self._index_lock = threading.Lock()
        self._dl_lock = threading.Lock()
        self._busy_tasks: set[str] = set()
        self._current_image: QImage | None = None
        self._current_roi: tuple[int, int, int, int] | None = None
        self._entries: list[LootEntry] = []
        self._channel_filter: str = "all"
        self._downloading_icons = False
        self._core_icons_checked = False
        self._bundled_icon_count: int | None = None
        self._local_icon_count_cache: int | None = None

        self._icon_refresh_timer = QTimer(self)
        self._icon_refresh_timer.setSingleShot(True)
        self._icon_refresh_timer.setInterval(180)
        self._icon_refresh_timer.timeout.connect(self._refresh_table_icons_only)

        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._build_ui()
        self._update_icon_pack_button()

    def _build_ui(self) -> None:
        c = UI_COLORS
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Top Toolbar with clear primary vs secondary hierarchy
        tbar = QFrame()
        tbar.setObjectName("filterBar")
        t_flow = FlowLayout(tbar, margin=12, h_spacing=8, v_spacing=6)

        paste_btn = QPushButton("📋 Вставить скрин (Ctrl+V)")
        paste_btn.setObjectName("primaryBtn")
        paste_btn.setCursor(Qt.PointingHandCursor)
        paste_btn.setToolTip(
            format_rich_tooltip(
                "Вставить скриншот из буфера обмена",
                "Сделайте скриншот рюкзака в игре (Win+Shift+S или PrtSc) и нажмите сюда или Ctrl+V.",
            )
        )
        paste_btn.clicked.connect(self.paste_from_clipboard)
        t_flow.addWidget(paste_btn)

        open_btn = QPushButton("📂 Открыть файл")
        open_btn.setObjectName("accentBtn")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.setToolTip("Выбрать сохранённый скриншот инвентаря или схрона с диска")
        open_btn.clicked.connect(self._open_file_dialog)
        t_flow.addWidget(open_btn)

        self._rescan_btn = QPushButton("🔄 Пересчитать")
        self._rescan_btn.setEnabled(False)
        self._rescan_btn.setCursor(Qt.PointingHandCursor)
        self._rescan_btn.setToolTip("Заново распознать предметы на загруженном скриншоте")
        self._rescan_btn.clicked.connect(self._start_recognition)
        t_flow.addWidget(self._rescan_btn)

        add_btn = QPushButton("➕ Добавить вручную")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.setToolTip("Добавить любой предмет из каталога без скриншота")
        add_btn.clicked.connect(self._add_manual_item_dialog)
        t_flow.addWidget(add_btn)

        self._reset_roi_btn = QPushButton("✂ Сбросить область")
        self._reset_roi_btn.setVisible(False)
        self._reset_roi_btn.setCursor(Qt.PointingHandCursor)
        self._reset_roi_btn.setToolTip("Убрать выделенную рамку и распознать весь скриншот целиком")
        self._reset_roi_btn.clicked.connect(self._clear_roi)
        t_flow.addWidget(self._reset_roi_btn)

        clear_btn = QPushButton("🗑 Очистить")
        clear_btn.setObjectName("ghostBtn")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.setToolTip("Убрать скриншот и очистить список предметов")
        clear_btn.clicked.connect(self._clear_all)
        t_flow.addWidget(clear_btn)

        self._icon_pack_btn = QPushButton("📥 Иконки")
        self._icon_pack_btn.setObjectName("pillBtn")
        self._icon_pack_btn.setCursor(Qt.PointingHandCursor)
        self._icon_pack_btn.setToolTip(
            format_rich_tooltip(
                "База иконок для распознавания",
                "Нажмите, чтобы докачать недостающие иконки лута для точного локального распознавания.",
            )
        )
        self._icon_pack_btn.clicked.connect(lambda: self._start_icon_download(CORE_LOOT_CATEGORIES))
        t_flow.addWidget(self._icon_pack_btn)

        settings_btn = QPushButton("⚙ Настройки")
        settings_btn.setObjectName("ghostBtn")
        settings_btn.setCursor(Qt.PointingHandCursor)
        settings_btn.setToolTip("Настроить порог совпадения иконок, базу или AI Vision")
        settings_btn.clicked.connect(self._open_settings)
        t_flow.addWidget(settings_btn)

        self._engine_badge = QLabel()
        self._engine_badge.setStyleSheet(make_pill_style(c["blue_soft"], bg_alpha=0.12, border_alpha=0.32))
        self._refresh_engine_badge()
        t_flow.addWidget(self._engine_badge)

        root.addWidget(tbar)

        # Body
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(14, 10, 14, 12)
        body_lay.setSpacing(10)

        # Beginner-friendly dismissible step banner
        self._guide_banner = InfoBanner(
            "Сделайте скриншот рюкзака (Win+Shift+S), нажмите Ctrl+V или перетащите картинку в окно слева — "
            "программа сама распознает лут и покажет, что выгоднее продать на Аукционе, а что сдать Скупщику.",
            kind="info",
            title="Как оценить лут за 5 секунд",
            dismissible=True,
        )
        body_lay.addWidget(self._guide_banner)

        # Main horizontal splitter
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        body_lay.addWidget(split, 1)

        # Left: Screenshot Canvas Card
        left_panel = QFrame()
        left_panel.setObjectName("cardFrame")
        ll = QVBoxLayout(left_panel)
        ll.setContentsMargins(12, 10, 12, 10)
        ll.setSpacing(8)

        ll.addWidget(
            SectionHeader(
                "Скриншот инвентаря",
                "Клик по ячейке выделяет строку в таблице • Протяните мышкой рамку, чтобы вырезать рюкзак",
            )
        )

        self._canvas = LootImageCanvas()
        self._canvas.image_dropped.connect(self.load_image_file)
        self._canvas.roi_changed.connect(self._on_roi_changed)
        self._canvas.slot_clicked.connect(self._select_row_by_entry_id)
        ll.addWidget(self._canvas, 1)

        c_foot = QHBoxLayout()
        c_foot.setSpacing(8)
        self._overlay_chk = QCheckBox("Подсветка ячеек")
        self._overlay_chk.setChecked(True)
        self._overlay_chk.setToolTip(
            format_rich_tooltip(
                "Цветная разметка на скриншоте",
                "Зелёная рамка — выгоднее на Аукцион, жёлтая — Скупщику, серая — личный/неизвестный предмет.",
            )
        )
        self._overlay_chk.toggled.connect(self._canvas.set_show_overlay)
        c_foot.addWidget(self._overlay_chk)

        self._grid_info_lbl = QLabel("Если на скрине весь экран — просто обведите мышкой область рюкзака")
        self._grid_info_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 11px;")
        self._grid_info_lbl.setWordWrap(True)
        c_foot.addWidget(self._grid_info_lbl, 1)
        ll.addLayout(c_foot)

        split.addWidget(left_panel)

        # Right: KPIs, Filters, Animated Table/Empty State, Summary Banner
        right_w = QWidget()
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(2, 0, 0, 0)
        rl.setSpacing(10)

        # KPI Cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total_val, self._kpi_total_sub = self._make_kpi_card(
            kpi_row,
            "ИТОГО ЛУТ",
            c["blue_soft"],
            format_rich_tooltip("Общая стоимость вылазки", "Сумма лучшего способа продажи (Аукцион или Скупщик) по всем найденным позициям."),
        )
        self._kpi_auc_val, self._kpi_auc_sub = self._make_kpi_card(
            kpi_row,
            "🏛 НА АУКЦИОН",
            c["green_soft"],
            format_rich_tooltip("Чистая выручка на аукционе", "Уже за вычетом комиссии аукциона. Сюда попадают предметы, которые на аукционе дороже Скупщика."),
        )
        self._kpi_fence_val, self._kpi_fence_sub = self._make_kpi_card(
            kpi_row,
            "🏪 СКУПЩИКУ (NPC)",
            c["amber_soft"],
            format_rich_tooltip("Выручка у Скупщика", "Моментальная продажа NPC без комиссии. Сюда попадает хлам и невыгодные для аукциона лоты."),
        )
        self._kpi_meta_val, self._kpi_meta_sub = self._make_kpi_card(
            kpi_row,
            "⚖ ВЕС / ПРОЧЕЕ",
            c["text_primary"],
            format_rich_tooltip("Суммарный вес и прочие предметы", "Общий вес распознанного лута и количество персональных / нераспознанных позиций."),
        )
        rl.addLayout(kpi_row)

        # Filter + Actions bar
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, label, tip in (
            ("all", "Все", "Показать весь найденный лут"),
            (SELL_AUCTION, "🏛 Аукцион", "Только предметы, которые выгоднее выставить на аукцион"),
            (SELL_FENCE, "🏪 Скупщик", "Только предметы, которые проще и выгоднее сдать Скупщику"),
            ("other", "🔒 Прочее", "Личные предметы и позиции без цены"),
        ):
            b = QPushButton(label)
            b.setObjectName("pillBtn")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, k=key: self._set_channel_filter(k))
            self._filter_btns[key] = b
            act_row.addWidget(b)

        self._show_unrec_chk = QCheckBox("Нераспознанные")
        self._show_unrec_chk.setChecked(True)
        self._show_unrec_chk.setToolTip("Показывать предметы, которых нет в базе — их цену Скупщика можно вписать вручную")
        self._show_unrec_chk.toggled.connect(lambda _: self._render_table_and_summary())
        act_row.addWidget(self._show_unrec_chk)

        act_row.addStretch(1)

        self._refresh_prices_btn = QPushButton("↻ Обновить цены")
        self._refresh_prices_btn.setCursor(Qt.PointingHandCursor)
        self._refresh_prices_btn.setToolTip("Запросить свежие цены аукциона для всех предметов в таблице")
        self._refresh_prices_btn.clicked.connect(lambda: self._start_price_fetch(force_refresh=True))
        act_row.addWidget(self._refresh_prices_btn)

        self._copy_report_btn = QPushButton("📋 Копировать отчёт")
        self._copy_report_btn.setCursor(Qt.PointingHandCursor)
        self._copy_report_btn.setToolTip("Скопировать текстовую сводку (что на аукцион, что Скупщику) в буфер обмена")
        self._copy_report_btn.clicked.connect(self._copy_report)
        act_row.addWidget(self._copy_report_btn)
        rl.addLayout(act_row)

        # Progress bar for async recognition/price fetch
        self._busy_bar = QProgressBar()
        self._busy_bar.setFixedHeight(4)
        self._busy_bar.setRange(0, 0)
        self._busy_bar.setVisible(False)
        rl.addWidget(self._busy_bar)

        # Smooth animated stack: Empty State Card (0) vs Loot Table (1)
        self._table_stack = AnimatedStackedWidget(duration_ms=UI_ANIM_MS["fast"], start_opacity=0.86)

        self._empty_card = EmptyStateCard(
            "🎒",
            "Список лута пока пуст",
            "Вставьте скриншот рюкзака из буфера (Ctrl+V), перетащите файл на область слева или добавьте предметы вручную.",
            action_text="📋 Вставить скрин (Ctrl+V)",
            on_action=self.paste_from_clipboard,
            secondary_text="➕ Добавить вручную",
            on_secondary=self._add_manual_item_dialog,
        )
        self._table_stack.addWidget(self._empty_card)

        # Loot Table
        self._table = QTableWidget(0, 8)
        self._table.setAlternatingRowColors(True)
        headers = [
            ("Предмет", "Название предмета и процент уверенности распознавания"),
            ("Вариант", "Редкость и уровень заточки (для артефактов)"),
            ("Кол-во", "Количество штук в стаке — можно поправить вручную"),
            ("Аукцион (чист.)", "Рыночная цена за 1 шт. уже за вычетом комиссии аукциона"),
            ("Скупщик", "Цена продажи NPC за 1 шт. (можно вписать вручную — запомнится навсегда)"),
            ("Куда продать", "Рекомендация программы: Аукцион или Скупщик"),
            ("Итого ₽", "Лучшая итоговая сумма за весь стак"),
            ("Действия", "📈 Открыть в Рынке • ✎ Заменить предмет • ✕ Удалить строку"),
        ]
        self._table.setHorizontalHeaderLabels([h[0] for h in headers])
        for col_i, (_, tip) in enumerate(headers):
            hi = self._table.horizontalHeaderItem(col_i)
            if hi is not None:
                hi.setToolTip(tip)

        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(38)
        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Fixed)
        self._table.setColumnWidth(2, 78)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.Fixed)
        self._table.setColumnWidth(7, 108)
        self._table_stack.addWidget(self._table)
        self._table_stack.setCurrentIndex(0)
        rl.addWidget(self._table_stack, 1)

        # Recommendation banner
        self._summary_banner = QLabel("Загрузите скриншот или добавьте предметы вручную для расчёта стоимости.")
        self._summary_banner.setObjectName("panelFrame")
        self._summary_banner.setStyleSheet(
            f"background-color: {c['bg_surface']}; border: 1px solid {c['border']}; "
            f"border-radius: 10px; "
            f"padding: 10px 14px; color: {c['text_secondary']}; font-size: 12px;"
        )
        self._summary_banner.setWordWrap(True)
        rl.addWidget(self._summary_banner)

        split.addWidget(right_w)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)

        root.addWidget(body, 1)

    def _make_kpi_card(
        self,
        parent_lay: QHBoxLayout,
        title: str,
        accent: str,
        tooltip: str = "",
    ) -> tuple[QLabel, QLabel]:
        c = UI_COLORS
        card = QFrame()
        card.setObjectName("cardFrame")
        card.setStyleSheet(
            f"QFrame#cardFrame {{ background-color: {c['bg_card']}; border: 1px solid {c['border']}; "
            f"border-top: 2px solid {accent}; border-radius: 10px; }}"
        )
        if tooltip:
            card.setToolTip(tooltip)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 9, 12, 9)
        cl.setSpacing(3)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 10px; font-weight: 700; letter-spacing: 0.5px; border: none;"
        )
        v_lbl = QLabel("0 ₽")
        v_lbl.setStyleSheet(f"color: {accent}; font-size: 18px; font-weight: 800; border: none;")
        s_lbl = QLabel("—")
        s_lbl.setStyleSheet(f"color: {c['text_secondary']}; font-size: 11px; border: none;")
        cl.addWidget(t_lbl)
        cl.addWidget(v_lbl)
        cl.addWidget(s_lbl)
        parent_lay.addWidget(card, 1)
        return v_lbl, s_lbl

    def _refresh_engine_badge(self) -> None:
        if self.config.loot_engine == "vision":
            self._engine_badge.setText(f"AI Vision · {self.config.loot_vision_model}")
            self._engine_badge.setToolTip("Активно распознавание через AI Vision. Переключить можно в «⚙ Настройки».")
        else:
            self._engine_badge.setText(f"Локально · порог {int(round(self.config.loot_min_confidence * 100))}%")
            self._engine_badge.setToolTip("Быстрое локальное распознавание по иконкам без API-ключей.")

    def _set_busy(self, task: str, active: bool) -> None:
        if active:
            self._busy_tasks.add(task)
        else:
            self._busy_tasks.discard(task)
        self._busy_bar.setVisible(bool(self._busy_tasks))

    def _safe_emit(self, sig, *args) -> None:
        try:
            sig.emit(*args)
        except RuntimeError:
            pass

    def _handle_wiki_items_ready(self, wiki_items: object, done_evt: object) -> None:
        try:
            if isinstance(wiki_items, list) and wiki_items:
                self.loot_catalog.merge_items(wiki_items)
                self.icon_loader.register_icon_paths(self.loot_catalog.icon_paths_map())
        finally:
            if isinstance(done_evt, threading.Event):
                done_evt.set()

    def _handle_auto_dl_state(self, active: bool) -> None:
        self._set_busy("icons", active)
        self._icon_pack_btn.setEnabled(not active)
        if not active:
            self._local_icon_count_cache = None
            self._update_icon_pack_button()

    def _count_local_icons(self) -> int:
        if self._local_icon_count_cache is None:
            if not self.icons_dir.is_dir():
                self._local_icon_count_cache = 0
            else:
                self._local_icon_count_cache = sum(1 for _ in self.icons_dir.glob("*.png"))
        return self._local_icon_count_cache

    def _get_bundled_icon_count(self) -> int:
        if self._bundled_icon_count is None:
            cnt = 0
            bp = resolve_local_asset_path("assets/loot_bundle/loot_icon_index.npz")
            if bp is not None and bp.is_file() and np is not None:
                try:
                    with open(bp, "rb") as f:
                        with np.load(f, allow_pickle=False) as d:
                            cnt = int(len(d["item_ids"])) if "item_ids" in d else 0
                except Exception:
                    cnt = 0
            self._bundled_icon_count = cnt
        return self._bundled_icon_count

    def _indexed_icons_count(self) -> int:
        idx_sz = self._icon_index.size if self._icon_index is not None else 0
        return max(self._count_local_icons(), idx_sz, self._get_bundled_icon_count())

    def _update_icon_pack_button(self) -> None:
        cnt = self._indexed_icons_count()
        if cnt < 400:
            self._icon_pack_btn.setText(f"📥 Скачать базу иконок ({cnt})")
        else:
            self._icon_pack_btn.setText(f"✓ База: {cnt}")

    def set_active(self, active: bool) -> None:
        if active:
            self._refresh_engine_badge()
            self._update_icon_pack_button()

    def on_context_changed(self) -> None:
        self._refresh_engine_badge()
        if self._entries:
            self._start_price_fetch(force_refresh=False)

    # --- Image Input ---

    def _open_file_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите скриншот лута",
            "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp);;Все файлы (*.*)",
        )
        if path:
            self.load_image_file(path)

    def load_image_file(self, path: str) -> None:
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "Ошибка", f"Не удалось открыть изображение:\n{path}")
            return
        self._set_screenshot(img, source_label=Path(path).name)

    def paste_from_clipboard(self) -> bool:
        cb = QApplication.clipboard()
        if cb is None:
            return False
        img = cb.image()
        if img.isNull():
            mime = cb.mimeData()
            if mime is not None and mime.hasUrls():
                for u in mime.urls():
                    if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in _IMAGE_EXTS:
                        self.load_image_file(u.toLocalFile())
                        return True
            msg = "В буфере обмена нет картинки. Сделайте скриншот (Win+Shift+S) и нажмите Ctrl+V."
            self._on_status(msg)
            show_toast(self, msg, kind="warning")
            return False
        self._set_screenshot(img, source_label="Буфер обмена")
        return True

    def _set_screenshot(self, img: QImage, source_label: str) -> None:
        self._current_image = img
        self._current_roi = None
        self._reset_roi_btn.setVisible(False)
        self._rescan_btn.setEnabled(True)
        self._canvas.set_image(img)
        self._on_status(f"Загружен скриншот ({source_label}, {img.width()}×{img.height()}). Распознавание...")
        self._start_recognition()

    def _on_roi_changed(self, roi: tuple[int, int, int, int]) -> None:
        self._current_roi = roi
        self._reset_roi_btn.setVisible(True)
        self._start_recognition()

    def _clear_roi(self) -> None:
        self._current_roi = None
        self._reset_roi_btn.setVisible(False)
        self._canvas.set_roi(None)
        if self._current_image is not None:
            self._start_recognition()

    def _clear_all(self) -> None:
        self._recog_gen += 1
        self._price_gen += 1
        self._current_image = None
        self._current_roi = None
        self._entries.clear()
        self._reset_roi_btn.setVisible(False)
        self._rescan_btn.setEnabled(False)
        self._canvas.set_image(None)
        self._canvas.set_entries([])
        self._grid_info_lbl.setText("Если на скрине весь экран — просто обведите мышкой область рюкзака")
        self._busy_tasks.discard("recog")
        self._busy_tasks.discard("prices")
        self._busy_bar.setVisible(bool(self._busy_tasks))
        self._render_table_and_summary()
        show_toast(self, "Список лута очищен", kind="info")

    # --- Recognition ---

    def _ensure_icon_index(self) -> LootIconIndex:
        with self._index_lock:
            if self._icon_index is None:
                self._icon_index = LootIconIndex.build_or_load(
                    self.icons_dir,
                    self.index_path,
                    self.loot_catalog,
                )
            return self._icon_index

    def _core_icon_coverage(self) -> tuple[int, int]:
        cat_set = set(CORE_LOOT_CATEGORIES)
        targets = [
            it
            for it in self.loot_catalog.items
            if it.icon_path and it.category in cat_set and is_open_world_loot(it)
        ]
        if not targets:
            return 0, 0
        have = sum(1 for it in targets if (self.icons_dir / f"{it.item_id}.png").is_file())
        return have, len(targets)

    def _start_recognition(self) -> None:
        if self._current_image is None or self._current_image.isNull():
            return
        self._recog_gen += 1
        gen = self._recog_gen
        img_copy = self._current_image.copy()
        roi = self._current_roi
        cfg = self.config.snapshot()
        # Build Qt Segoe UI/Arial digit OCR templates on the GUI thread before spawning worker.
        if cfg.loot_engine != "vision" and HAS_CV2:
            try:
                warm_digit_templates()
            except Exception:
                pass
        self._set_busy("recog", True)

        def _worker() -> None:
            try:
                if cfg.loot_engine == "vision":
                    target_img = img_copy.copy(*roi) if roi is not None else img_copy
                    png_bytes = _qimage_to_png_bytes(target_img)
                    slots = recognize_screenshot_vision(
                        png_bytes,
                        self.loot_catalog,
                        provider=cfg.loot_vision_provider,
                        api_key=cfg.loot_vision_api_key,
                        model=cfg.loot_vision_model,
                        base_url=cfg.loot_vision_base_url,
                    )
                    meta = {"engine": "vision", "occupied": len(slots)}
                else:
                    if not HAS_CV2:
                        raise RuntimeError("Не установлены opencv-python / numpy для локального распознавания.")
                    warm_digit_templates()
                    if not self.loot_catalog.has_category("trash"):
                        wiki_items = fetch_or_load_wiki_loot(self.icons_dir.parent / "stalzone_wiki_loot.json")
                        if wiki_items and not self._stop_event.is_set():
                            done_evt = threading.Event()
                            self._safe_emit(self._signals.wiki_items_ready, wiki_items, done_evt)
                            done_evt.wait(timeout=2.0)
                    idx = self._ensure_icon_index()
                    if idx.size == 0 and not self._core_icons_checked:
                        self._core_icons_checked = True
                        acquired = False
                        with self._dl_lock:
                            if not self._downloading_icons:
                                self._downloading_icons = True
                                acquired = True
                        if acquired:
                            self._safe_emit(self._signals.auto_dl_state, True)
                            try:
                                dl, _tot = LootIconIndex.download_missing_icons(
                                    self.loot_catalog,
                                    self.icons_dir,
                                    categories=CORE_LOOT_CATEGORIES,
                                    progress_cb=lambda d, t, ok: self._safe_emit(self._signals.icons_progress, d, t, ok),
                                    stop_event=self._stop_event,
                                )
                                if dl > 0 and not self._stop_event.is_set():
                                    idx = LootIconIndex.build_or_load(
                                        self.icons_dir,
                                        self.index_path,
                                        self.loot_catalog,
                                        force_rebuild=True,
                                    )
                                    with self._index_lock:
                                        self._icon_index = idx
                            finally:
                                with self._dl_lock:
                                    self._downloading_icons = False
                                self._safe_emit(self._signals.auto_dl_state, False)
                    bgr = _qimage_to_bgr(img_copy)
                    slots, meta = recognize_screenshot_local(
                        bgr,
                        idx,
                        self.loot_catalog,
                        roi=roi,
                        min_confidence=cfg.loot_min_confidence,
                    )
                if not self._stop_event.is_set():
                    self._safe_emit(self._signals.recog_done, gen, slots, meta)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._safe_emit(self._signals.recog_error, gen, str(exc))

        threading.Thread(target=_worker, daemon=True, name="loot-recog").start()

    def _handle_recog_done(self, gen: int, slots: list[DetectedLootSlot], meta: dict) -> None:
        if gen != self._recog_gen:
            return
        self._set_busy("recog", False)
        if meta.get("empty_index"):
            self._grid_info_lbl.setText("База иконок пуста — нажмите «📥 Скачать базу иконок»")
            self._on_status("Для локального распознавания скачайте базу иконок (кнопка на панели).")
            return

        if meta.get("engine") == "vision":
            self._grid_info_lbl.setText(f"AI Vision: распознано {len(slots)} поз.")
        else:
            pitch = meta.get("pitch", 0)
            occ = meta.get("occupied", 0)
            rec_cnt = sum(1 for s in slots if not s.is_unrecognized)
            unrec_cnt = len(slots) - rec_cnt
            self._grid_info_lbl.setText(
                f"Сетка: {pitch}px · ячеек: {occ} · в базе: {rec_cnt} · нет в базе: {unrec_cnt}"
            )

        new_entries: list[LootEntry] = []
        for sl in slots:
            if sl.is_unrecognized or not sl.item_id:
                e_unrec = LootEntry(
                    entry_id=uuid.uuid4().hex[:10],
                    item_id="",
                    name_ru="Не в базе EXBO (хлам Скупщика?)",
                    category="other",
                    category_ru="Нет в базе",
                    color="DEFAULT",
                    amount=sl.amount,
                    qlt=0,
                    ptn=0,
                    confidence=sl.confidence,
                    cell_rect=sl.cell_rect,
                    candidates=list(sl.candidates),
                    amount_uncertain=sl.amount_uncertain,
                    is_manual=False,
                    is_unrecognized=True,
                    is_auctionable=False,
                    is_personal=False,
                    price_loading=False,
                )
                evaluate_loot_entry(e_unrec, commission_pct=self.config.commission_pct)
                new_entries.append(e_unrec)
                continue

            it = self.loot_catalog.by_id.get(sl.item_id)
            if it is None:
                continue
            new_entries.append(
                LootEntry(
                    entry_id=uuid.uuid4().hex[:10],
                    item_id=it.item_id,
                    name_ru=it.name_ru,
                    category=it.category,
                    category_ru=it.category_ru,
                    color=it.color,
                    amount=sl.amount,
                    qlt=sl.qlt,
                    ptn=sl.ptn,
                    confidence=sl.confidence,
                    cell_rect=sl.cell_rect,
                    candidates=list(sl.candidates),
                    amount_uncertain=sl.amount_uncertain,
                    is_manual=False,
                    is_unrecognized=False,
                    is_auctionable=it.is_auctionable,
                    is_personal=it.is_personal,
                    price_loading=True,
                )
            )

        self._entries = new_entries
        self._render_table_and_summary()
        if new_entries:
            self._start_price_fetch(force_refresh=False)
        else:
            msg = "Предметы не распознаны. Обведите мышкой область рюкзака на скрине слева."
            self._on_status(msg)
            show_toast(self, msg, kind="warning")

    def _handle_recog_error(self, gen: int, err: str) -> None:
        if gen != self._recog_gen:
            return
        self._set_busy("recog", False)
        self._on_status(f"Ошибка распознавания: {err}")
        QMessageBox.warning(self, "Распознавание лута", err)

    # --- Pricing ---

    def _start_price_fetch(self, *, force_refresh: bool = False) -> None:
        if not self._entries:
            return
        self._price_gen += 1
        gen = self._price_gen
        for e in self._entries:
            e.price_loading = True
        self._set_busy("prices", True)
        snapshot_entries = [LootEntry(**{k: getattr(e, k) for k in e.__dataclass_fields__}) for e in self._entries]
        mode = self.config.mode
        region = self.config.region
        comm = self.config.commission_pct
        if not (self.monitor is not None and getattr(self.monitor, "is_running", False)):
            self.api.configure(
                mode=mode,
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                bearer_token=self.config.bearer_token,
                speed=self.config.speed,
            )

        def _worker() -> None:
            try:
                updated = fetch_entries_prices(
                    snapshot_entries,
                    self.loot_catalog,
                    self.vendor_cache,
                    self.api,
                    self.cache,
                    self.monitor,
                    mode=mode,
                    region=region,
                    commission_pct=comm,
                    stop_event=self._stop_event,
                    force_refresh=force_refresh,
                )
                if not self._stop_event.is_set():
                    self._safe_emit(self._signals.prices_done, gen, updated)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._safe_emit(self._signals.prices_error, gen, str(exc))

        threading.Thread(target=_worker, daemon=True, name="loot-prices").start()

    def _handle_prices_done(self, gen: int, updated: list[LootEntry]) -> None:
        if gen != self._price_gen:
            return
        self._set_busy("prices", False)
        by_id = {u.entry_id: u for u in updated}
        for i, e in enumerate(self._entries):
            if e.entry_id in by_id:
                u = by_id[e.entry_id]
                # Preserve any user edits made while prices were loading
                u.amount = e.amount
                u.qlt = e.qlt
                u.ptn = e.ptn
                if e.is_unrecognized and e.vendor_unit is not None and e.vendor_unit > 0:
                    u.vendor_unit = e.vendor_unit
                elif e.item_id:
                    u_saved = self.vendor_cache.get_user_price(e.item_id)
                    if u_saved is not None:
                        u.vendor_unit = u_saved
                evaluate_loot_entry(u, commission_pct=self.config.commission_pct)
                self._entries[i] = u
        self._render_table_and_summary()
        summary = summarize_loot(self._entries, self.config.commission_pct)
        msg = f"Оценка лута готова: {fmt_rub(summary.total_value)} ₽ ({summary.total_positions} поз.)"
        self._on_status(msg)
        show_toast(self, msg, kind="success")
        fade_in_widget(self._summary_banner, duration_ms=UI_ANIM_MS["fast"], start_opacity=0.72)

    def _handle_prices_error(self, gen: int, err: str) -> None:
        if gen != self._price_gen:
            return
        self._set_busy("prices", False)
        for e in self._entries:
            e.price_loading = False
        self._render_table_and_summary()
        c = UI_COLORS
        self._summary_banner.setStyleSheet(
            f"background-color: {c['red_bg']}; border: 1px solid {c['red_border']}; "
            f"border-radius: 10px; "
            f"padding: 10px 14px; color: {c['text_primary']}; font-size: 12px;"
        )
        self._summary_banner.setText(f"⚠ Ошибка загрузки цен: {err}")
        self._on_status(f"Ошибка загрузки цен: {err}")
        show_toast(self, f"Ошибка загрузки цен: {err}", kind="error")

    # --- Manual editing & Item Picker ---

    def add_manual_entry(self, item_id: str, amount: int = 1, qlt: int = 0, ptn: int = 0) -> LootEntry | None:
        it = self.loot_catalog.by_id.get(item_id)
        if it is None:
            return None
        entry = LootEntry(
            entry_id=uuid.uuid4().hex[:10],
            item_id=it.item_id,
            name_ru=it.name_ru,
            category=it.category,
            category_ru=it.category_ru,
            color=it.color,
            amount=max(1, int(amount)),
            qlt=qlt if it.category == "artefact" else 0,
            ptn=ptn,
            confidence=1.0,
            is_manual=True,
            is_auctionable=it.is_auctionable,
            is_personal=it.is_personal,
            price_loading=True,
        )
        evaluate_loot_entry(entry, commission_pct=self.config.commission_pct)
        self._entries.append(entry)
        self._render_table_and_summary()
        return entry

    def get_entries(self) -> list[LootEntry]:
        return list(self._entries)

    def _add_manual_item_dialog(self) -> None:
        dlg = ItemPickerDialog(self.loot_catalog, self.icon_loader, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_item_id:
            if self.add_manual_entry(dlg.selected_item_id) is not None:
                self._start_price_fetch(force_refresh=False)

    def _swap_entry_item(self, entry_id: str) -> None:
        entry = next((e for e in self._entries if e.entry_id == entry_id), None)
        if entry is None:
            return
        dlg = ItemPickerDialog(
            self.loot_catalog,
            self.icon_loader,
            candidates=entry.candidates,
            parent=self,
        )
        if dlg.exec() == QDialog.Accepted and dlg.selected_item_id:
            it = self.loot_catalog.by_id.get(dlg.selected_item_id)
            if it is None:
                return
            entry.item_id = it.item_id
            entry.name_ru = it.name_ru
            entry.category = it.category
            entry.category_ru = it.category_ru
            entry.color = it.color
            entry.is_auctionable = it.is_auctionable
            entry.is_personal = it.is_personal
            entry.is_unrecognized = False
            entry.confidence = 1.0
            if it.category != "artefact":
                entry.qlt = 0
            entry.vendor_unit = None
            entry.auction_gross_unit = None
            entry.price_loading = True
            self._render_table_and_summary()
            self._start_price_fetch(force_refresh=False)

    def _delete_entry(self, entry_id: str) -> None:
        self._entries = [e for e in self._entries if e.entry_id != entry_id]
        self._render_table_and_summary()

    def _on_amount_changed(self, entry_id: str, val: int) -> None:
        entry = next((e for e in self._entries if e.entry_id == entry_id), None)
        if entry is None:
            return
        entry.amount = max(1, int(val))
        entry.amount_uncertain = False
        evaluate_loot_entry(entry, commission_pct=self.config.commission_pct)
        self._update_summary_widgets()
        self._canvas.set_entries(self._filtered_entries())
        # Update channel & total cells in place without rebuilding spinboxes
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            if item0 is not None and item0.data(Qt.UserRole) == entry_id:
                ch_item = self._table.item(r, 5)
                if ch_item is not None:
                    ch_txt = (
                        "🏪 Вне базы"
                        if (entry.is_unrecognized and entry.best_total <= 0)
                        else SELL_LABELS.get(entry.sell_channel, "—")
                    )
                    ch_item.setText(ch_txt)
                    ch_col = (
                        UI_COLORS["amber"]
                        if (entry.is_unrecognized and entry.best_total <= 0)
                        else _CHANNEL_COLORS.get(entry.sell_channel, UI_COLORS["text_secondary"])
                    )
                    ch_item.setForeground(QColor(ch_col))
                    ch_item.setToolTip(entry.sell_reason)
                tot_item = self._table.item(r, 6)
                if tot_item is not None:
                    tot_item.setText(f"{fmt_rub(entry.best_total)} ₽" if entry.best_total > 0 else "—")
                break

    def _on_manual_vendor_price_changed(self, entry_id: str, val: int) -> None:
        entry = next((e for e in self._entries if e.entry_id == entry_id), None)
        if entry is None:
            return
        new_price = float(val) if val > 0 else None
        if entry.item_id:
            self.vendor_cache.set_user_price(entry.item_id, new_price)
            if new_price is not None:
                self._on_status(
                    f"Сохранена цена Скупщика для «{entry.name_ru}»: {fmt_rub(new_price)} ₽ (запомнится навсегда)"
                )

        updated_ids = {entry.entry_id}
        for e in self._entries:
            if e.entry_id == entry_id or (entry.item_id and e.item_id == entry.item_id):
                e.vendor_unit = new_price
                evaluate_loot_entry(e, commission_pct=self.config.commission_pct)
                updated_ids.add(e.entry_id)

        self._update_summary_widgets()
        self._canvas.set_entries(self._filtered_entries())
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            eid_row = item0.data(Qt.UserRole) if item0 is not None else None
            if eid_row in updated_ids:
                row_e = next((x for x in self._entries if x.entry_id == eid_row), None)
                if row_e is None:
                    continue
                ch_item = self._table.item(r, 5)
                if ch_item is not None:
                    ch_txt = (
                        "🏪 Вне базы"
                        if (row_e.is_unrecognized and row_e.best_total <= 0)
                        else SELL_LABELS.get(row_e.sell_channel, "—")
                    )
                    ch_item.setText(ch_txt)
                    ch_col = (
                        UI_COLORS["amber"]
                        if (row_e.is_unrecognized and row_e.best_total <= 0)
                        else _CHANNEL_COLORS.get(row_e.sell_channel, UI_COLORS["text_secondary"])
                    )
                    ch_item.setForeground(QColor(ch_col))
                    ch_item.setToolTip(row_e.sell_reason)
                tot_item = self._table.item(r, 6)
                if tot_item is not None:
                    tot_item.setText(f"{fmt_rub(row_e.best_total)} ₽" if row_e.best_total > 0 else "—")

    def _on_artefact_qlt_changed(self, entry_id: str, qlt: int) -> None:
        entry = next((e for e in self._entries if e.entry_id == entry_id), None)
        if entry is None:
            return
        entry.qlt = int(qlt)
        self._render_table_and_summary()
        self._start_price_fetch(force_refresh=False)

    def _on_ptn_changed(self, entry_id: str, ptn: int) -> None:
        entry = next((e for e in self._entries if e.entry_id == entry_id), None)
        if entry is None:
            return
        entry.ptn = int(ptn)
        self._start_price_fetch(force_refresh=False)

    # --- Rendering ---

    def _set_channel_filter(self, key: str) -> None:
        self._channel_filter = key
        for k, b in self._filter_btns.items():
            b.setChecked(k == key)
        self._render_table_and_summary()

    def _filtered_entries(self) -> list[LootEntry]:
        base = self._entries
        if hasattr(self, "_show_unrec_chk") and not self._show_unrec_chk.isChecked():
            base = [e for e in base if not e.is_unrecognized]
        if self._channel_filter == "all":
            return base
        if self._channel_filter == "other":
            return [e for e in base if e.sell_channel in (SELL_PERSONAL, SELL_UNKNOWN)]
        return [e for e in base if e.sell_channel == self._channel_filter]

    def _render_table_and_summary(self) -> None:
        c = UI_COLORS
        shown = self._filtered_entries()
        self._canvas.set_entries(shown)

        # Switch smoothly between Empty State (no entries) and Table
        self._table_stack.setCurrentIndex(1 if self._entries else 0)

        self._table.setUpdatesEnabled(False)
        try:
            # Immediately detach existing cell widgets so deferred deleteLater() never ghosts at (0, 0)
            for old_r in range(self._table.rowCount()):
                for old_c in (1, 2, 4, 7):
                    old_w = self._table.cellWidget(old_r, old_c)
                    if old_w is not None:
                        self._table.removeCellWidget(old_r, old_c)
                        old_w.hide()
                        old_w.setParent(None)
                        old_w.deleteLater()
            self._table.setRowCount(0)
            self._table.setRowCount(len(shown))
            for r_i, e in enumerate(shown):
                # Col 0: Name + Icon
                conf_tag = f" ({int(round(e.confidence * 100))}%)" if (not e.is_manual and e.confidence < 0.75) else ""
                name_item = QTableWidgetItem(f"{e.name_ru}{conf_tag}")
                name_item.setData(Qt.UserRole, e.entry_id)
                rarity_col = (
                    get_rarity_hex("artefact", e.color, qlt=e.qlt)
                    if e.category == "artefact"
                    else get_rarity_hex(e.category, e.color)
                )
                if e.category == "artefact":
                    q_st = _artifact_quality_style(e.qlt)
                    qr, qg, qb = q_st["rgb"]  # type: ignore[misc]
                    q_row_bg = QBrush(QColor(qr, qg, qb, int(q_st["row_alpha"])))
                    q_badge_bg = QBrush(QColor(qr, qg, qb, int(q_st["badge_alpha"])))
                    q_fg = QColor(str(q_st["fg"]))
                    q_border = str(q_st["border"])
                else:
                    q_row_bg = None
                    q_badge_bg = None
                    q_fg = None
                    q_border = ""

                if e.is_unrecognized:
                    name_item.setForeground(QColor(c["text_secondary"]))
                    crop_ico = None
                    if e.cell_rect is not None and self._current_image is not None and not self._current_image.isNull():
                        cx, cy, cw, ch = e.cell_rect
                        if cw > 4 and ch > 4:
                            crop_img = self._current_image.copy(cx, cy, cw, ch)
                            crop_ico = QIcon(
                                QPixmap.fromImage(crop_img).scaled(24, 24, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                            )
                    name_item.setIcon(crop_ico if crop_ico is not None else QIcon(make_fallback_pixmap(24, c["text_muted"])))
                    name_item.setToolTip("Предмет отсутствует в открытой базе EXBO. Нажмите ✎ чтобы выбрать вручную.")
                else:
                    if q_fg is not None:
                        name_item.setForeground(q_fg)
                        name_f = name_item.font()
                        name_f.setBold(True)
                        name_item.setFont(name_f)
                    elif rarity_col:
                        name_item.setForeground(QColor(rarity_col))
                    if q_badge_bg is not None:
                        name_item.setBackground(q_badge_bg)
                    ico = self.icon_loader.get_icon(e.item_id, 24, fetch_if_missing=True)
                    if ico is not None:
                        name_item.setIcon(ico)
                    else:
                        name_item.setIcon(QIcon(make_fallback_pixmap(24, rarity_col or c["text_muted"])))
                    name_item.setToolTip(f"{e.name_ru} [{e.category_ru}] · ID: {e.item_id}")
                self._table.setItem(r_i, 0, name_item)

                # Col 1: Variant (Rarity + Upgrade for artefacts/gear)
                if e.category == "artefact":
                    var_w = QWidget()
                    if q_border:
                        var_w.setStyleSheet(
                            f"background-color: rgba({qr}, {qg}, {qb}, {int(q_st['row_alpha']) / 255.0:.2f}); border-radius: 6px;"
                        )
                    vl = QHBoxLayout(var_w)
                    vl.setContentsMargins(2, 2, 2, 2)
                    vl.setSpacing(4)
                    q_cb = QComboBox()
                    q_cb.setStyleSheet(_artifact_combo_qss(e.qlt))
                    for q in ALL_QUALITIES:
                        q_cb.addItem(QUALITY_NAMES.get(q, str(q)), q)
                    q_cb.setCurrentIndex(max(0, min(5, e.qlt)))
                    q_cb.currentIndexChanged.connect(
                        lambda _idx, eid=e.entry_id, cb=q_cb: self._on_artefact_qlt_changed(eid, int(cb.currentData()))
                    )
                    p_sb = QSpinBox()
                    p_sb.setRange(0, 15)
                    p_sb.setPrefix("+")
                    p_sb.setValue(e.ptn)
                    p_sb.setFixedWidth(54)
                    if q_border:
                        p_sb.setStyleSheet(
                            f"QSpinBox {{ border: 1px solid {q_border}; border-radius: 5px; font-weight: 700; }}"
                        )
                    p_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_ptn_changed(eid, v))
                    vl.addWidget(q_cb)
                    vl.addWidget(p_sb)
                    self._table.setCellWidget(r_i, 1, var_w)
                else:
                    var_item = QTableWidgetItem("—")
                    var_item.setTextAlignment(Qt.AlignCenter)
                    var_item.setForeground(QColor(c["text_muted"]))
                    self._table.setItem(r_i, 1, var_item)

                # Col 2: Quantity
                qty_sb = QSpinBox()
                qty_sb.setRange(1, 99999)
                qty_sb.setValue(e.amount)
                if e.amount_uncertain:
                    qty_sb.setStyleSheet(f"border: 1px solid {c['amber']};")
                    qty_sb.setToolTip("Количество распознано неуверенно — проверьте и при необходимости поправьте")
                qty_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_amount_changed(eid, v))
                self._table.setCellWidget(r_i, 2, qty_sb)

                # Col 3: Auction net unit
                auc_txt = "..." if e.price_loading else (f"{fmt_rub(e.auction_net_unit)} ₽" if e.auction_net_unit else "—")
                auc_item = QTableWidgetItem(auc_txt)
                auc_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if q_row_bg is not None:
                    auc_item.setBackground(q_row_bg)
                if e.auction_source:
                    auc_item.setToolTip(f"Источник: {e.auction_source} | Продаж 24ч: {e.sales_24h}, 72ч: {e.sales_72h}")
                self._table.setItem(r_i, 3, auc_item)

                # Col 4: Fence unit
                editable_fence = (
                    e.is_unrecognized
                    or (e.category == "trash" and not e.price_loading)
                    or (not e.is_auctionable and not e.is_personal and e.vendor_unit is None and not e.price_loading)
                )
                if editable_fence:
                    fnc_sb = QSpinBox()
                    fnc_sb.setKeyboardTracking(False)
                    fnc_sb.setRange(0, 99999999)
                    fnc_sb.setSingleStep(100)
                    fnc_sb.setSpecialValueText("Ввести ₽")
                    fnc_sb.setSuffix(" ₽")
                    fnc_sb.setValue(int(round(e.vendor_unit)) if (e.vendor_unit and e.vendor_unit > 0) else 0)
                    fnc_sb.setToolTip(
                        "Укажите цену Скупщика за 1 шт. из игры"
                        if e.is_unrecognized
                        else "Укажите цену Скупщика за 1 шт. из игры — программа запомнит её навсегда"
                    )
                    fnc_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_manual_vendor_price_changed(eid, v))
                    self._table.setCellWidget(r_i, 4, fnc_sb)
                else:
                    fnc_txt = "..." if e.price_loading else (f"{fmt_rub(e.vendor_unit)} ₽" if e.vendor_unit else "—")
                    fnc_item = QTableWidgetItem(fnc_txt)
                    fnc_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if q_row_bg is not None:
                        fnc_item.setBackground(q_row_bg)
                    self._table.setItem(r_i, 4, fnc_item)

                # Col 5: Sell channel
                if e.price_loading:
                    ch_txt = "Загрузка..."
                    ch_col = _CHANNEL_COLORS.get(e.sell_channel, c["text_secondary"])
                elif e.is_unrecognized and e.best_total <= 0:
                    ch_txt = "🏪 Вне базы"
                    ch_col = c["amber"]
                else:
                    ch_txt = SELL_LABELS.get(e.sell_channel, "—")
                    ch_col = _CHANNEL_COLORS.get(e.sell_channel, c["text_secondary"])
                ch_item = QTableWidgetItem(ch_txt)
                ch_item.setTextAlignment(Qt.AlignCenter)
                ch_item.setForeground(QColor(ch_col))
                if q_row_bg is not None:
                    ch_item.setBackground(q_row_bg)
                ch_item.setToolTip(e.sell_reason)
                self._table.setItem(r_i, 5, ch_item)

                # Col 6: Total
                tot_txt = f"{fmt_rub(e.best_total)} ₽" if e.best_total > 0 else "—"
                tot_item = QTableWidgetItem(tot_txt)
                tot_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                tot_item.setForeground(QColor(c["text_primary"]))
                if q_row_bg is not None:
                    tot_item.setBackground(q_row_bg)
                self._table.setItem(r_i, 6, tot_item)

                # Col 7: Actions
                act_w = QWidget()
                al = QHBoxLayout(act_w)
                al.setContentsMargins(3, 3, 3, 3)
                al.setSpacing(4)
                mkt_b = QPushButton("📈")
                mkt_b.setObjectName("ghostBtn")
                mkt_b.setFixedSize(28, 26)
                mkt_b.setCursor(Qt.PointingHandCursor)
                mkt_b.setToolTip("Открыть предмет во вкладке «Рынок и история»")
                mkt_b.setEnabled(e.is_auctionable)
                mkt_b.clicked.connect(
                    lambda _=False, iid=e.item_id, cat=e.category, q=e.qlt, p=e.ptn: self._on_open_in_market(
                        iid, (q, p) if cat == "artefact" else None
                    )
                )
                swap_b = QPushButton("✎")
                swap_b.setObjectName("ghostBtn")
                swap_b.setFixedSize(28, 26)
                swap_b.setCursor(Qt.PointingHandCursor)
                swap_b.setToolTip("Заменить предмет на другой из каталога")
                swap_b.clicked.connect(lambda _=False, eid=e.entry_id: self._swap_entry_item(eid))
                del_b = QPushButton("✕")
                del_b.setObjectName("ghostBtn")
                del_b.setFixedSize(28, 26)
                del_b.setCursor(Qt.PointingHandCursor)
                del_b.setToolTip("Удалить строку из расчёта")
                del_b.clicked.connect(lambda _=False, eid=e.entry_id: self._delete_entry(eid))
                al.addWidget(mkt_b)
                al.addWidget(swap_b)
                al.addWidget(del_b)
                self._table.setCellWidget(r_i, 7, act_w)
        finally:
            self._table.setUpdatesEnabled(True)

        self._update_summary_widgets()

    def _update_summary_widgets(self) -> None:
        c = UI_COLORS
        s = summarize_loot(self._entries, self.config.commission_pct)
        self._kpi_total_val.setText(f"{fmt_rub(s.total_value)} ₽")
        self._kpi_total_sub.setText(f"{s.total_positions} поз. · {s.total_units} шт")

        self._kpi_auc_val.setText(f"{fmt_rub(s.auction_net_total)} ₽")
        self._kpi_auc_sub.setText(f"{s.auction_count} поз. (ком. -{fmt_rub(s.auction_commission_total)} ₽)")

        self._kpi_fence_val.setText(f"{fmt_rub(s.fence_total)} ₽")
        self._kpi_fence_sub.setText(f"{s.fence_count} поз. (без комиссии)")

        self._kpi_meta_val.setText(f"{s.total_weight:.1f} кг")
        self._kpi_meta_sub.setText(f"Прочее/личное: {s.other_count} поз.")

        if not self._entries:
            self._summary_banner.setStyleSheet(
                f"background-color: {c['bg_surface']}; border: 1px solid {c['border']}; "
                f"border-left: 3px solid {c['blue_soft']}; border-radius: 9px; "
                f"padding: 10px 14px; color: {c['text_secondary']}; font-size: 12px;"
            )
            self._summary_banner.setText("Загрузите скриншот или добавьте предметы вручную для расчёта стоимости.")
        else:
            parts = [
                f"Итого: {fmt_rub(s.total_value)} ₽",
                f"на Аукцион — {s.auction_count} поз. ({fmt_rub(s.auction_net_total)} ₽)",
                f"Скупщику — {s.fence_count} поз. ({fmt_rub(s.fence_total)} ₽)",
            ]
            if s.auction_gain_vs_fence > 0:
                parts.append(f"выгода аукциона vs скупщика: +{fmt_rub(s.auction_gain_vs_fence)} ₽")
            unrec_cnt = sum(1 for e in self._entries if e.is_unrecognized and e.best_total <= 0)
            if unrec_cnt > 0:
                parts.append(
                    f"Ещё {unrec_cnt} поз. нет в базе EXBO (можно вписать цену в столбце «Скупщик» или заменить через ✎)"
                )
            self._summary_banner.setStyleSheet(
                f"background-color: {c['bg_surface']}; border: 1px solid {c['border']}; "
                f"border-radius: 10px; "
                f"padding: 10px 14px; color: {c['text_primary']}; font-size: 12px;"
            )
            self._summary_banner.setText("  •  ".join(parts))

    def _on_table_selection_changed(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            self._canvas.set_selected_entry_id(None)
            return
        item0 = self._table.item(row, 0)
        eid = item0.data(Qt.UserRole) if item0 is not None else None
        self._canvas.set_selected_entry_id(str(eid) if eid else None)

    def _select_row_by_entry_id(self, entry_id: str) -> None:
        self._canvas.set_selected_entry_id(entry_id)
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            if item0 is not None and item0.data(Qt.UserRole) == entry_id:
                self._table.selectRow(r)
                self._table.scrollToItem(item0)
                break

    def _on_icon_ready(self, item_id: str) -> None:
        if any(e.item_id == item_id for e in self._entries) and not self._icon_refresh_timer.isActive():
            self._icon_refresh_timer.start()

    def _refresh_table_icons_only(self) -> None:
        by_id = {e.entry_id: e for e in self._entries}
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            if item0 is None:
                continue
            eid = item0.data(Qt.UserRole)
            e = by_id.get(str(eid)) if eid else None
            if e is None or e.is_unrecognized or not e.item_id:
                continue
            ico = self.icon_loader.get_icon(e.item_id, 24, fetch_if_missing=False)
            if ico is not None:
                item0.setIcon(ico)

    # --- Settings & Icon Pack Download ---

    def _open_settings(self) -> None:
        dlg = LootSettingsDialog(
            config=self.config,
            icons_loaded_count=self._indexed_icons_count(),
            total_catalog_count=len(self.loot_catalog.items),
            on_download_icons=self._start_icon_download,
            on_rebuild_index=self._start_rebuild_index,
            parent=self,
        )
        if dlg.exec() == QDialog.Accepted:
            self._on_sync_config(True)
            self._refresh_engine_badge()
            show_toast(self, "Настройки оценки лута сохранены", kind="success")

    def _start_icon_download(self, categories: tuple[str, ...]) -> None:
        with self._dl_lock:
            if self._downloading_icons:
                self._on_status("Скачивание иконок уже выполняется...")
                return
            self._downloading_icons = True
        self._set_busy("icons", True)
        self._icon_pack_btn.setEnabled(False)

        def _worker() -> None:
            try:
                dl, tot = LootIconIndex.download_missing_icons(
                    self.loot_catalog,
                    self.icons_dir,
                    categories=categories,
                    progress_cb=lambda d, t, ok: self._safe_emit(self._signals.icons_progress, d, t, ok),
                    stop_event=self._stop_event,
                )
                if HAS_CV2 and not self._stop_event.is_set():
                    idx = LootIconIndex.build_or_load(
                        self.icons_dir,
                        self.index_path,
                        self.loot_catalog,
                        force_rebuild=True,
                    )
                    with self._index_lock:
                        self._icon_index = idx
                if not self._stop_event.is_set():
                    self._safe_emit(self._signals.icons_done, dl, tot)
            finally:
                with self._dl_lock:
                    self._downloading_icons = False

        threading.Thread(target=_worker, daemon=True, name="loot-icons-dl").start()

    def _handle_icons_progress(self, done: int, total: int, downloaded: int) -> None:
        self._icon_pack_btn.setText(f"📥 {done}/{total}")
        self._on_status(f"Скачивание иконок лута: {done}/{total} (загружено {downloaded})...")

    def _handle_icons_done(self, downloaded: int, total: int) -> None:
        with self._dl_lock:
            self._downloading_icons = False
        self._local_icon_count_cache = None
        self._set_busy("icons", False)
        self._icon_pack_btn.setEnabled(True)
        self._update_icon_pack_button()
        msg = f"База иконок обновлена: скачано {downloaded} из {total}."
        self._on_status(msg)
        show_toast(self, msg, kind="success")
        if self._current_image is not None:
            self._start_recognition()

    def _start_rebuild_index(self) -> None:
        if not HAS_CV2:
            return
        self._set_busy("index", True)

        def _worker() -> None:
            idx = LootIconIndex.build_or_load(
                self.icons_dir,
                self.index_path,
                self.loot_catalog,
                force_rebuild=True,
            )
            with self._index_lock:
                self._icon_index = idx
            if not self._stop_event.is_set():
                self._safe_emit(self._signals.index_done, idx.size)

        threading.Thread(target=_worker, daemon=True, name="loot-idx-rebuild").start()

    def _handle_index_done(self, count: int) -> None:
        self._local_icon_count_cache = None
        self._set_busy("index", False)
        msg = f"Индекс иконок пересобран: {count} предметов."
        self._on_status(msg)
        show_toast(self, msg, kind="success")

    def _copy_report(self) -> None:
        if not self._entries:
            self._on_status("Нет позиций для отчёта.")
            show_toast(self, "Сначала добавьте предметы или скриншот", kind="warning")
            return
        cb = QApplication.clipboard()
        if cb is None:
            return
        s = summarize_loot(self._entries, self.config.commission_pct)
        report = format_loot_report(self._entries, s, commission_pct=self.config.commission_pct)
        cb.setText(report)
        self._on_status("Отчёт по луту скопирован в буфер обмена.")
        show_toast(self, "Отчёт по луту скопирован в буфер обмена", kind="success")

    def shutdown(self) -> None:
        self._stop_event.set()
        self._icon_refresh_timer.stop()
        self._recog_gen += 1
        self._price_gen += 1
