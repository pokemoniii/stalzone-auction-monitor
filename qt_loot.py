"""PySide6 3rd Tab: Screenshot Loot Value Calculator & Sell-Channel Advisor."""

from __future__ import annotations

from pathlib import Path
import threading
import uuid
from typing import Callable

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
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
    QDialogButtonBox,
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
from ui_helpers import fmt_rub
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

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
_CHANNEL_COLORS = {
    SELL_AUCTION: "#22c55e",
    SELL_FENCE: "#f59e0b",
    SELL_PERSONAL: "#94a3b8",
    SELL_UNKNOWN: "#64748b",
}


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
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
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
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        rect = self.rect()
        p.fillRect(rect, QColor("#090d16"))

        if self._pixmap is None or self._pixmap.isNull():
            pen = QPen(QColor("#2b3650"), 1.5, Qt.DashLine)
            p.setPen(pen)
            p.drawRoundedRect(rect.adjusted(14, 14, -14, -14), 10, 10)
            p.setPen(QColor("#94a3b8"))
            f = QFont("Segoe UI", 11, QFont.DemiBold)
            p.setFont(f)
            p.drawText(
                rect.adjusted(24, 0, -24, -16),
                Qt.AlignCenter | Qt.TextWordWrap,
                "Перетащите скриншот лута сюда\nили нажмите Ctrl+V, чтобы вставить из буфера обмена",
            )
            p.setPen(QColor("#64748b"))
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(
                rect.adjusted(24, 38, -24, 0),
                Qt.AlignCenter | Qt.TextWordWrap,
                "Поддерживается инвентарь, рюкзак, схрон или выделенная область экрана",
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
            p.setPen(QPen(QColor("#38bdf8"), 2.0, Qt.DashLine))
            p.setBrush(QColor(56, 189, 248, 22))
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
                col_hex = "#38bdf8" if is_sel else _CHANNEL_COLORS.get(e.sell_channel, "#64748b")
                col = QColor(col_hex)
                fill = QColor(col)
                fill.setAlpha(48 if is_sel else 24)
                p.setPen(QPen(col, 2.4 if is_sel else 1.5))
                p.setBrush(fill)
                p.drawRect(sr)

                if e.amount > 1:
                    txt = f"×{e.amount}"
                    p.fillRect(QRectF(sr.right() - 28, sr.bottom() - 15, 27, 14), QColor(8, 10, 16, 200))
                    p.setPen(QColor("#f8fafc"))
                    p.drawText(QRectF(sr.right() - 28, sr.bottom() - 15, 26, 14), Qt.AlignRight | Qt.AlignVCenter, txt)

        if self._dragging:
            sel_r = QRect(self._drag_start, self._drag_end).normalized()
            p.setPen(QPen(QColor("#38bdf8"), 1.8, Qt.DashLine))
            p.setBrush(QColor(56, 189, 248, 30))
            p.drawRect(sel_r)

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
        self.resize(520, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        if candidates:
            cand_lbl = QLabel("Похожие по иконке (Топ-5):")
            cand_lbl.setStyleSheet("font-weight: 700; color: #94a3b8;")
            lay.addWidget(cand_lbl)

            self._cand_list = QListWidget()
            self._cand_list.setMaximumHeight(150)
            self._cand_list.setIconSize(QSize(24, 24))
            for iid, score in candidates[:5]:
                it = catalog.by_id.get(iid)
                if it is None:
                    continue
                tag = "Аукц." if it.is_auctionable else ("Личн." if it.is_personal else "Скупщ.")
                lw = QListWidgetItem(f"{it.name_ru}  ({it.category_ru} · {tag} · {int(round(score * 100))}%)")
                lw.setData(Qt.UserRole, iid)
                ico = self._get_icon(it)
                if ico is not None:
                    lw.setIcon(ico)
                self._cand_list.addItem(lw)
            self._cand_list.itemDoubleClicked.connect(self._accept_list_item)
            lay.addWidget(self._cand_list)

        search_lbl = QLabel("Поиск по каталогу STALCRAFT:")
        search_lbl.setStyleSheet("font-weight: 700; color: #94a3b8;")
        lay.addWidget(search_lbl)

        self._search_edit = QLineEdit(initial_query)
        self._search_edit.setPlaceholderText("Введите название предмета (например: Копыто, Осколок, Аммиак)...")
        self._search_edit.textChanged.connect(self._refresh_search)
        lay.addWidget(self._search_edit)

        self._search_list = QListWidget()
        self._search_list.setIconSize(QSize(24, 24))
        self._search_list.itemDoubleClicked.connect(self._accept_list_item)
        lay.addWidget(self._search_list, 1)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._refresh_search(initial_query)
        self._search_edit.setFocus()

    def _get_icon(self, it: LootItemInfo):
        ico = self.icon_loader.get_icon(it.item_id, 24, fetch_if_missing=True)
        if ico is not None:
            return ico
        col = get_rarity_hex(it.category, it.color) or "#64748b"
        from PySide6.QtGui import QIcon

        return QIcon(make_fallback_pixmap(24, col))

    def _refresh_search(self, text: str) -> None:
        self._search_list.clear()
        hits = self.catalog.search(text, limit=80)
        for it in hits:
            tag = "Аукц." if it.is_auctionable else ("Личн." if it.is_personal else "Скупщ.")
            lw = QListWidgetItem(f"{it.name_ru}  [{it.category_ru} · {tag}]")
            lw.setData(Qt.UserRole, it.item_id)
            ico = self._get_icon(it)
            if ico is not None:
                lw.setIcon(ico)
            self._search_list.addItem(lw)
        if self._search_list.count() > 0:
            self._search_list.setCurrentRow(0)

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
        self.resize(480, 460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # Engine selection
        eng_row = QHBoxLayout()
        eng_row.addWidget(QLabel("Движок распознавания:"))
        self._engine_cb = QComboBox()
        self._engine_cb.addItem("Локально (OpenCV по иконкам, без API)", "local")
        self._engine_cb.addItem("AI Vision (Gemini / OpenAI API)", "vision")
        self._engine_cb.setCurrentIndex(0 if config.loot_engine == "local" else 1)
        eng_row.addWidget(self._engine_cb, 1)
        lay.addLayout(eng_row)

        # Confidence slider
        conf_row = QHBoxLayout()
        conf_row.addWidget(QLabel("Порог совпадения иконок:"))
        self._conf_slider = QSlider(Qt.Horizontal)
        self._conf_slider.setRange(35, 90)
        self._conf_slider.setValue(int(round(config.loot_min_confidence * 100)))
        self._conf_val_lbl = QLabel(f"{self._conf_slider.value()}%")
        self._conf_val_lbl.setFixedWidth(40)
        self._conf_slider.valueChanged.connect(lambda v: self._conf_val_lbl.setText(f"{v}%"))
        conf_row.addWidget(self._conf_slider, 1)
        conf_row.addWidget(self._conf_val_lbl)
        lay.addLayout(conf_row)

        # Icon pack box
        icon_frame = QFrame()
        icon_frame.setObjectName("panelFrame")
        il = QVBoxLayout(icon_frame)
        il.setContentsMargins(10, 8, 10, 8)
        il.setSpacing(6)
        il.addWidget(QLabel(f"Локальная база иконок: загружено {icons_loaded_count} из {total_catalog_count} предметов"))
        btn_row = QHBoxLayout()
        dl_core = QPushButton("📥 Скачать иконки лута (~1000)")
        dl_core.clicked.connect(lambda: on_download_icons(CORE_LOOT_CATEGORIES))
        dl_all = QPushButton("📥 Скачать все (2406)")
        dl_all.clicked.connect(lambda: on_download_icons(()))
        rebuild_btn = QPushButton("↻ Пересобрать индекс")
        rebuild_btn.clicked.connect(on_rebuild_index)
        btn_row.addWidget(dl_core)
        btn_row.addWidget(dl_all)
        btn_row.addWidget(rebuild_btn)
        il.addLayout(btn_row)
        lay.addWidget(icon_frame)

        # Vision API box
        vis_frame = QFrame()
        vis_frame.setObjectName("panelFrame")
        vl = QVBoxLayout(vis_frame)
        vl.setContentsMargins(10, 8, 10, 8)
        vl.setSpacing(6)
        vl.addWidget(QLabel("Параметры AI Vision (опционально):"))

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

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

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

        self._stop_event = threading.Event()
        self._recog_gen = 0
        self._price_gen = 0
        self._icon_index: LootIconIndex | None = None
        self._index_lock = threading.Lock()
        self._current_image: QImage | None = None
        self._current_roi: tuple[int, int, int, int] | None = None
        self._entries: list[LootEntry] = []
        self._channel_filter: str = "all"
        self._downloading_icons = False
        self._core_icons_checked = False
        self._bundled_icon_count: int | None = None

        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._build_ui()
        self._update_icon_pack_button()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top toolbar
        tbar = QFrame()
        tbar.setObjectName("filterBar")
        t_flow = FlowLayout(tbar, margin=10, h_spacing=8, v_spacing=6)

        open_btn = QPushButton("📂 Открыть скрин")
        open_btn.clicked.connect(self._open_file_dialog)
        t_flow.addWidget(open_btn)

        paste_btn = QPushButton("📋 Вставить (Ctrl+V)")
        paste_btn.clicked.connect(self.paste_from_clipboard)
        t_flow.addWidget(paste_btn)

        self._rescan_btn = QPushButton("🔄 Пересчитать")
        self._rescan_btn.setEnabled(False)
        self._rescan_btn.clicked.connect(self._start_recognition)
        t_flow.addWidget(self._rescan_btn)

        add_btn = QPushButton("➕ Добавить предмет")
        add_btn.clicked.connect(self._add_manual_item_dialog)
        t_flow.addWidget(add_btn)

        self._reset_roi_btn = QPushButton("✂ Сброс области")
        self._reset_roi_btn.setVisible(False)
        self._reset_roi_btn.clicked.connect(self._clear_roi)
        t_flow.addWidget(self._reset_roi_btn)

        clear_btn = QPushButton("🗑 Очистить")
        clear_btn.clicked.connect(self._clear_all)
        t_flow.addWidget(clear_btn)

        self._icon_pack_btn = QPushButton("📥 Иконки")
        self._icon_pack_btn.clicked.connect(lambda: self._start_icon_download(CORE_LOOT_CATEGORIES))
        t_flow.addWidget(self._icon_pack_btn)

        settings_btn = QPushButton("⚙ Настройки")
        settings_btn.clicked.connect(self._open_settings)
        t_flow.addWidget(settings_btn)

        self._engine_badge = QLabel()
        self._engine_badge.setStyleSheet("color: #7c879e; font-size: 11px; padding: 4px 6px;")
        self._refresh_engine_badge()
        t_flow.addWidget(self._engine_badge)

        root.addWidget(tbar)

        # Main horizontal splitter
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        root.addWidget(split, 1)

        # Left: Screenshot Canvas
        left_panel = QFrame()
        left_panel.setObjectName("panelFrame")
        ll = QVBoxLayout(left_panel)
        ll.setContentsMargins(8, 8, 8, 8)
        ll.setSpacing(6)

        self._canvas = LootImageCanvas()
        self._canvas.image_dropped.connect(self.load_image_file)
        self._canvas.roi_changed.connect(self._on_roi_changed)
        self._canvas.slot_clicked.connect(self._select_row_by_entry_id)
        ll.addWidget(self._canvas, 1)

        c_foot = QHBoxLayout()
        self._overlay_chk = QCheckBox("Показать разметку")
        self._overlay_chk.setChecked(True)
        self._overlay_chk.toggled.connect(self._canvas.set_show_overlay)
        c_foot.addWidget(self._overlay_chk)

        self._grid_info_lbl = QLabel("Выделите мышкой область рюкзака, если на скрине весь экран")
        self._grid_info_lbl.setStyleSheet("color: #7c879e; font-size: 11px;")
        self._grid_info_lbl.setWordWrap(True)
        c_foot.addWidget(self._grid_info_lbl, 1)
        ll.addLayout(c_foot)

        split.addWidget(left_panel)

        # Right: KPIs, Table, Report
        right_w = QWidget()
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(8, 8, 8, 8)
        rl.setSpacing(8)

        # KPI Cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total_val, self._kpi_total_sub = self._make_kpi_card(kpi_row, "ИТОГО ЛУТ", "#38bdf8")
        self._kpi_auc_val, self._kpi_auc_sub = self._make_kpi_card(kpi_row, "🏛 НА АУКЦИОН", "#22c55e")
        self._kpi_fence_val, self._kpi_fence_sub = self._make_kpi_card(kpi_row, "🏪 СКУПЩИКУ (NPC)", "#f59e0b")
        self._kpi_meta_val, self._kpi_meta_sub = self._make_kpi_card(kpi_row, "⚖ ПОЗИЦИЙ / ВЕС", "#cbd5e1")
        rl.addLayout(kpi_row)

        # Filter + Actions bar
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("all", "Все"),
            (SELL_AUCTION, "🏛 Аукцион"),
            (SELL_FENCE, "🏪 Скупщик"),
            ("other", "🔒 Прочее"),
        ):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _=False, k=key: self._set_channel_filter(k))
            self._filter_btns[key] = b
            act_row.addWidget(b)

        self._show_unrec_chk = QCheckBox("Показывать нераспознанные")
        self._show_unrec_chk.setChecked(True)
        self._show_unrec_chk.toggled.connect(lambda _: self._render_table_and_summary())
        act_row.addWidget(self._show_unrec_chk)

        act_row.addStretch(1)

        self._refresh_prices_btn = QPushButton("↻ Обновить цены")
        self._refresh_prices_btn.clicked.connect(lambda: self._start_price_fetch(force_refresh=True))
        act_row.addWidget(self._refresh_prices_btn)

        self._copy_report_btn = QPushButton("📋 Копировать отчёт")
        self._copy_report_btn.clicked.connect(self._copy_report)
        act_row.addWidget(self._copy_report_btn)
        rl.addLayout(act_row)

        # Progress bar for async recognition/price fetch
        self._busy_bar = QProgressBar()
        self._busy_bar.setFixedHeight(4)
        self._busy_bar.setRange(0, 0)
        self._busy_bar.setVisible(False)
        rl.addWidget(self._busy_bar)

        # Loot Table
        self._table = QTableWidget(0, 8)
        self._table.setHorizontalHeaderLabels(
            ["Предмет", "Вариант", "Кол-во", "Аукцион (чист.)", "Скупщик", "Куда продать", "Итого ₽", "Действия"]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(34)
        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Fixed)
        self._table.setColumnWidth(2, 74)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.Fixed)
        self._table.setColumnWidth(7, 102)
        rl.addWidget(self._table, 1)

        # Recommendation banner
        self._summary_banner = QLabel("Загрузите скриншот или добавьте предметы вручную для расчёта стоимости.")
        self._summary_banner.setObjectName("panelFrame")
        self._summary_banner.setStyleSheet(
            "background-color: #0c101a; border: 1px solid #181f30; border-radius: 8px; padding: 8px 12px; color: #cbd5e1;"
        )
        self._summary_banner.setWordWrap(True)
        rl.addWidget(self._summary_banner)

        split.addWidget(right_w)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)

    def _make_kpi_card(self, parent_lay: QHBoxLayout, title: str, accent: str) -> tuple[QLabel, QLabel]:
        card = QFrame()
        card.setObjectName("panelFrame")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet("color: #7c879e; font-size: 10px; font-weight: 700; letter-spacing: 0.5px;")
        v_lbl = QLabel("0 ₽")
        v_lbl.setStyleSheet(f"color: {accent}; font-size: 17px; font-weight: 800;")
        s_lbl = QLabel("—")
        s_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        cl.addWidget(t_lbl)
        cl.addWidget(v_lbl)
        cl.addWidget(s_lbl)
        parent_lay.addWidget(card, 1)
        return v_lbl, s_lbl

    def _refresh_engine_badge(self) -> None:
        if self.config.loot_engine == "vision":
            self._engine_badge.setText(f"Режим: AI Vision ({self.config.loot_vision_model})")
        else:
            self._engine_badge.setText(f"Режим: Локально (порог {int(round(self.config.loot_min_confidence * 100))}%)")

    def _count_local_icons(self) -> int:
        if not self.icons_dir.is_dir():
            return 0
        return sum(1 for _ in self.icons_dir.glob("*.png"))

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
        img = cb.image()
        if img.isNull():
            mime = cb.mimeData()
            if mime is not None and mime.hasUrls():
                for u in mime.urls():
                    if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in _IMAGE_EXTS:
                        self.load_image_file(u.toLocalFile())
                        return True
            self._on_status("В буфере обмена нет изображения. Скопируйте скриншот (Win+Shift+S / PrtSc) и нажмите Ctrl+V.")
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
        self._grid_info_lbl.setText("Выделите мышкой область рюкзака, если на скрине весь экран")
        self._busy_bar.setVisible(False)
        self._render_table_and_summary()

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
        if cfg.loot_engine == "local" and HAS_CV2:
            warm_digit_templates()
        self._busy_bar.setVisible(True)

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
                    if not self.loot_catalog.has_category("trash"):
                        wiki_items = fetch_or_load_wiki_loot(self.icons_dir.parent / "stalzone_wiki_loot.json")
                        if wiki_items:
                            self.loot_catalog.merge_items(wiki_items)
                            self.icon_loader.register_icon_paths(self.loot_catalog.icon_paths_map())
                    idx = self._ensure_icon_index()
                    if idx.size == 0 and not self._core_icons_checked:
                        self._core_icons_checked = True
                        dl, _tot = LootIconIndex.download_missing_icons(
                            self.loot_catalog,
                            self.icons_dir,
                            categories=CORE_LOOT_CATEGORIES,
                            progress_cb=lambda d, t, ok: self._signals.icons_progress.emit(d, t, ok),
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
                    bgr = _qimage_to_bgr(img_copy)
                    slots, meta = recognize_screenshot_local(
                        bgr,
                        idx,
                        self.loot_catalog,
                        roi=roi,
                        min_confidence=cfg.loot_min_confidence,
                    )
                if not self._stop_event.is_set():
                    self._signals.recog_done.emit(gen, slots, meta)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._signals.recog_error.emit(gen, str(exc))

        threading.Thread(target=_worker, daemon=True, name="loot-recog").start()

    def _handle_recog_done(self, gen: int, slots: list[DetectedLootSlot], meta: dict) -> None:
        if gen != self._recog_gen:
            return
        self._busy_bar.setVisible(False)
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
            self._on_status(
                "Предметы не распознаны. Попробуйте выделить мышкой область рюкзака или скачать полную базу иконок."
            )

    def _handle_recog_error(self, gen: int, err: str) -> None:
        if gen != self._recog_gen:
            return
        self._busy_bar.setVisible(False)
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
        self._busy_bar.setVisible(True)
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
                    self._signals.prices_done.emit(gen, updated)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._signals.prices_error.emit(gen, str(exc))

        threading.Thread(target=_worker, daemon=True, name="loot-prices").start()

    def _handle_prices_done(self, gen: int, updated: list[LootEntry]) -> None:
        if gen != self._price_gen:
            return
        self._busy_bar.setVisible(False)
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
        self._on_status(f"Оценка лута завершена: {fmt_rub(summary.total_value)} ₽ ({summary.total_positions} поз.)")

    def _handle_prices_error(self, gen: int, err: str) -> None:
        if gen != self._price_gen:
            return
        self._busy_bar.setVisible(False)
        for e in self._entries:
            e.price_loading = False
        self._render_table_and_summary()
        self._summary_banner.setText(f"⚠ Ошибка загрузки цен: {err}")
        self._on_status(f"Ошибка загрузки цен: {err}")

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
        self._canvas.set_entries(self._entries)
        # Update total cell in place without rebuilding spinboxes
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            if item0 is not None and item0.data(Qt.UserRole) == entry_id:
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
                    f"Сохранена цена Скупщика для «{entry.name_ru}»: {fmt_rub(new_price)} ₽ (запомнится для будущих скриншотов)"
                )

        updated_ids = {entry.entry_id}
        for e in self._entries:
            if e.entry_id == entry_id or (entry.item_id and e.item_id == entry.item_id):
                e.vendor_unit = new_price
                evaluate_loot_entry(e, commission_pct=self.config.commission_pct)
                updated_ids.add(e.entry_id)

        self._update_summary_widgets()
        self._canvas.set_entries(self._entries)
        for r in range(self._table.rowCount()):
            item0 = self._table.item(r, 0)
            eid_row = item0.data(Qt.UserRole) if item0 is not None else None
            if eid_row in updated_ids:
                row_e = next((x for x in self._entries if x.entry_id == eid_row), None)
                if row_e is None:
                    continue
                ch_item = self._table.item(r, 5)
                if ch_item is not None:
                    ch_txt = "🏪 Вне базы" if (row_e.is_unrecognized and row_e.best_total <= 0) else SELL_LABELS.get(row_e.sell_channel, "—")
                    ch_item.setText(ch_txt)
                    ch_col = "#d97706" if (row_e.is_unrecognized and row_e.best_total <= 0) else _CHANNEL_COLORS.get(row_e.sell_channel, "#94a3b8")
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
        self._canvas.set_entries(self._entries)
        shown = self._filtered_entries()

        self._table.setUpdatesEnabled(False)
        try:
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
                if e.is_unrecognized:
                    name_item.setForeground(QColor("#94a3b8"))
                    from PySide6.QtGui import QIcon

                    crop_ico = None
                    if e.cell_rect is not None and self._current_image is not None and not self._current_image.isNull():
                        cx, cy, cw, ch = e.cell_rect
                        if cw > 4 and ch > 4:
                            crop_img = self._current_image.copy(cx, cy, cw, ch)
                            crop_ico = QIcon(QPixmap.fromImage(crop_img).scaled(22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    name_item.setIcon(crop_ico if crop_ico is not None else QIcon(make_fallback_pixmap(22, "#64748b")))
                    name_item.setToolTip("Предмет отсутствует в открытой базе EXBO. Нажмите ✎ чтобы выбрать вручную.")
                else:
                    if rarity_col:
                        name_item.setForeground(QColor(rarity_col))
                    ico = self.icon_loader.get_icon(e.item_id, 22, fetch_if_missing=True)
                    if ico is not None:
                        name_item.setIcon(ico)
                    else:
                        from PySide6.QtGui import QIcon

                        name_item.setIcon(QIcon(make_fallback_pixmap(22, rarity_col or "#64748b")))
                    name_item.setToolTip(f"{e.name_ru} [{e.category_ru}] · ID: {e.item_id}")
                self._table.setItem(r_i, 0, name_item)

                # Col 1: Variant (Rarity + Upgrade for artefacts/gear)
                if e.category == "artefact":
                    var_w = QWidget()
                    vl = QHBoxLayout(var_w)
                    vl.setContentsMargins(2, 2, 2, 2)
                    vl.setSpacing(3)
                    q_cb = QComboBox()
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
                    p_sb.setFixedWidth(52)
                    p_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_ptn_changed(eid, v))
                    vl.addWidget(q_cb)
                    vl.addWidget(p_sb)
                    self._table.setCellWidget(r_i, 1, var_w)
                else:
                    var_item = QTableWidgetItem("—")
                    var_item.setTextAlignment(Qt.AlignCenter)
                    var_item.setForeground(QColor("#64748b"))
                    self._table.setItem(r_i, 1, var_item)

                # Col 2: Quantity
                qty_sb = QSpinBox()
                qty_sb.setRange(1, 99999)
                qty_sb.setValue(e.amount)
                if e.amount_uncertain:
                    qty_sb.setStyleSheet("border: 1px solid #f59e0b;")
                    qty_sb.setToolTip("Количество распознано неуверенно — проверьте")
                qty_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_amount_changed(eid, v))
                self._table.setCellWidget(r_i, 2, qty_sb)

                # Col 3: Auction net unit
                auc_txt = "..." if e.price_loading else (f"{fmt_rub(e.auction_net_unit)} ₽" if e.auction_net_unit else "—")
                auc_item = QTableWidgetItem(auc_txt)
                auc_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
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
                    fnc_sb.setToolTip("Укажите цену Скупщика за 1 шт. из игры — программа запомнит её навсегда")
                    fnc_sb.valueChanged.connect(lambda v, eid=e.entry_id: self._on_manual_vendor_price_changed(eid, v))
                    self._table.setCellWidget(r_i, 4, fnc_sb)
                else:
                    fnc_txt = "..." if e.price_loading else (f"{fmt_rub(e.vendor_unit)} ₽" if e.vendor_unit else "—")
                    fnc_item = QTableWidgetItem(fnc_txt)
                    fnc_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self._table.setItem(r_i, 4, fnc_item)

                # Col 5: Sell channel
                if e.price_loading:
                    ch_txt = "Загрузка..."
                    ch_col = _CHANNEL_COLORS.get(e.sell_channel, "#94a3b8")
                elif e.is_unrecognized and e.best_total <= 0:
                    ch_txt = "🏪 Вне базы"
                    ch_col = "#d97706"
                else:
                    ch_txt = SELL_LABELS.get(e.sell_channel, "—")
                    ch_col = _CHANNEL_COLORS.get(e.sell_channel, "#94a3b8")
                ch_item = QTableWidgetItem(ch_txt)
                ch_item.setTextAlignment(Qt.AlignCenter)
                ch_item.setForeground(QColor(ch_col))
                ch_item.setToolTip(e.sell_reason)
                self._table.setItem(r_i, 5, ch_item)

                # Col 6: Total
                tot_txt = f"{fmt_rub(e.best_total)} ₽" if e.best_total > 0 else "—"
                tot_item = QTableWidgetItem(tot_txt)
                tot_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                tot_item.setForeground(QColor("#eef2f9"))
                self._table.setItem(r_i, 6, tot_item)

                # Col 7: Actions
                act_w = QWidget()
                al = QHBoxLayout(act_w)
                al.setContentsMargins(2, 2, 2, 2)
                al.setSpacing(3)
                mkt_b = QPushButton("📈")
                mkt_b.setFixedSize(28, 24)
                mkt_b.setToolTip("Открыть в «Рынок и история»")
                mkt_b.setEnabled(e.is_auctionable)
                mkt_b.clicked.connect(
                    lambda _=False, iid=e.item_id, cat=e.category, q=e.qlt, p=e.ptn: self._on_open_in_market(
                        iid, (q, p) if cat == "artefact" else None
                    )
                )
                swap_b = QPushButton("✎")
                swap_b.setFixedSize(28, 24)
                swap_b.setToolTip("Заменить предмет")
                swap_b.clicked.connect(lambda _=False, eid=e.entry_id: self._swap_entry_item(eid))
                del_b = QPushButton("✕")
                del_b.setFixedSize(28, 24)
                del_b.setToolTip("Удалить строку")
                del_b.clicked.connect(lambda _=False, eid=e.entry_id: self._delete_entry(eid))
                al.addWidget(mkt_b)
                al.addWidget(swap_b)
                al.addWidget(del_b)
                self._table.setCellWidget(r_i, 7, act_w)
        finally:
            self._table.setUpdatesEnabled(True)

        self._update_summary_widgets()

    def _update_summary_widgets(self) -> None:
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
                    f"Ещё {unrec_cnt} поз. нет в открытой базе EXBO (хлам Скупщика — можно вписать цену в столбце «Скупщик» или заменить через ✎)"
                )
            self._summary_banner.setText(" | ".join(parts))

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
        if any(e.item_id == item_id for e in self._entries):
            self._render_table_and_summary()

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

    def _start_icon_download(self, categories: tuple[str, ...]) -> None:
        if self._downloading_icons:
            self._on_status("Скачивание иконок уже выполняется...")
            return
        self._downloading_icons = True
        self._busy_bar.setVisible(True)
        self._icon_pack_btn.setEnabled(False)

        def _worker() -> None:
            dl, tot = LootIconIndex.download_missing_icons(
                self.loot_catalog,
                self.icons_dir,
                categories=categories,
                progress_cb=lambda d, t, ok: self._signals.icons_progress.emit(d, t, ok),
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
                self._signals.icons_done.emit(dl, tot)

        threading.Thread(target=_worker, daemon=True, name="loot-icons-dl").start()

    def _handle_icons_progress(self, done: int, total: int, downloaded: int) -> None:
        self._icon_pack_btn.setText(f"📥 {done}/{total}")
        self._on_status(f"Скачивание иконок лута: {done}/{total} (загружено {downloaded})...")

    def _handle_icons_done(self, downloaded: int, total: int) -> None:
        self._downloading_icons = False
        self._busy_bar.setVisible(False)
        self._icon_pack_btn.setEnabled(True)
        self._update_icon_pack_button()
        self._on_status(f"База иконок обновлена: скачано {downloaded} из {total}.")
        if self._current_image is not None:
            self._start_recognition()

    def _start_rebuild_index(self) -> None:
        if not HAS_CV2:
            return
        self._busy_bar.setVisible(True)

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
                self._signals.index_done.emit(idx.size)

        threading.Thread(target=_worker, daemon=True, name="loot-idx-rebuild").start()

    def _handle_index_done(self, count: int) -> None:
        self._busy_bar.setVisible(False)
        self._on_status(f"Индекс иконок пересобран: {count} предметов.")

    def _copy_report(self) -> None:
        if not self._entries:
            self._on_status("Нет позиций для отчёта.")
            return
        s = summarize_loot(self._entries, self.config.commission_pct)
        report = format_loot_report(self._entries, s, commission_pct=self.config.commission_pct)
        QApplication.clipboard().setText(report)
        self._on_status("Отчёт по луту скопирован в буфер обмена.")

    def shutdown(self) -> None:
        self._stop_event.set()
        self._recog_gen += 1
        self._price_gen += 1
