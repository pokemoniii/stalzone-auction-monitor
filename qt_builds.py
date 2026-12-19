"""PySide6 4th Tab: STALCRAFT Build Calculator & Live Auction Price Evaluator."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import uuid
from typing import Callable

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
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
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from api_client import StalzoneApiClient
from build_catalog import (
    ArmorDef,
    ArtifactDef,
    BuildCatalog,
)
from build_engine import (
    NATURAL_WITHDRAWAL,
    QUALITY_PERCENT_RANGES,
    ArtifactSlot,
    BuildConfig,
    BuildPriceSummary,
    ExtraStatBonus,
    artifact_negative_stat_keys,
    artifact_positive_stat_keys,
    calculate_artifact_stats,
    calculate_build_stats,
    clamp_percent_to_quality,
    compare_builds,
    fetch_build_artifact_prices,
    get_artifact_extra_stat_options,
    get_stat_meta,
    load_builds,
    quality_for_percent,
    save_builds,
)
from catalog import ITEM_RANK_RU, QUALITY_FULL_NAMES, QUALITY_UI_HEX, RARITY_HEX_COLORS, get_rarity_hex
from icon_loader import ItemIconLoader, make_fallback_pixmap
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


def _item_color_hex(category: str, color: str | None) -> str:
    """Resolve display hex color for build catalog items with safe fallback."""
    resolved = get_rarity_hex(category, color or "DEFAULT")
    if resolved:
        return resolved
    col = (color or "DEFAULT").upper()
    if col in RARITY_HEX_COLORS:
        return RARITY_HEX_COLORS[col]
    return UI_COLORS["text_primary"]


def _clear_layout(lay) -> None:
    """Immediately detach, hide, and schedule deletion of all child widgets in a layout."""
    while lay.count():
        it = lay.takeAt(0)
        if it is not None:
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()


def _fmt_stat_val(val: float, unit: str = "", signed: bool = False) -> str:
    if abs(val) < 1e-4:
        val = 0.0
    txt = f"{val:+.2f}" if signed else f"{val:.2f}"
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return f"{txt}{unit}"


def _format_artifact_preview(art: ArtifactDef) -> str:
    parts: list[str] = []
    for s in art.stats[:4]:
        unit = "%" if s.is_percent else ""
        meta = get_stat_meta(s.key, s.name_ru)
        parts.append(f"{meta.name_ru}: {_fmt_stat_val(s.base_100, unit, signed=True)}")
    return "  •  ".join(parts)


def _format_armor_preview(arm: ArmorDef) -> str:
    br = arm.stats.get("bullet_dmg_factor", 0.0)
    spd = arm.stats.get("speed_modifier", 0.0)
    rad = arm.stats.get("radiation_protection", 0.0)
    parts = [f"Пулестойкость: {br:.0f}"]
    if abs(spd) > 1e-4:
        parts.append(f"Скорость: {spd:+.1f}%")
    if rad > 0:
        parts.append(f"Рад: {rad:.0f}")
    return "  •  ".join(parts)


_SCROLLBAR_QSS = (
    "QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }"
    "QScrollBar::handle:vertical { background: #313a50; border-radius: 4px; min-height: 26px; }"
    "QScrollBar::handle:vertical:hover { background: #e5a96b; }"
    "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
    "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
)


class _FramelessModalDialog(QDialog):
    """Frameless dark modal dialog with draggable custom title bar and smooth fade-in."""

    def __init__(
        self,
        title: str,
        width: int = 640,
        height: int = 580,
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(width, height)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._drag_pos: QPoint | None = None
        self._fade_anim: QPropertyAnimation | None = None

        c = UI_COLORS
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._chrome = QFrame()
        self._chrome.setObjectName("modalChrome")
        self._chrome.setStyleSheet(
            f"QFrame#modalChrome {{ background-color: {c['bg_app']}; border: 1px solid {c['border_strong']}; border-radius: 13px; }}"
            f"QLabel {{ color: {c['text_primary']}; background: transparent; border: none; }}"
            f"QLineEdit, QComboBox {{ background-color: {c['bg_input']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 8px; padding: 6px 10px; font-weight: 600; }}"
            f"QLineEdit:hover, QComboBox:hover {{ border-color: {c['border_strong']}; }}"
            f"QLineEdit:focus, QComboBox:focus {{ border: 1px solid {c['blue']}; background-color: #151a26; }}"
            f"QListWidget {{ background-color: {c['bg_input']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 10px; outline: none; padding: 3px; }}"
            f"QListWidget::item {{ padding: 8px 10px; border-bottom: 1px solid {c['border_subtle']}; "
            f"border-radius: 6px; color: {c['text_primary']}; }}"
            f"QListWidget::item:hover {{ background-color: {c['bg_surface_alt']}; }}"
            f"QListWidget::item:selected {{ background-color: {c['bg_selected']}; border: 1px solid {c['copper_border']}; }}"
            f"QTableWidget {{ background-color: {c['bg_input']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 10px; gridline-color: {c['border_subtle']}; }}"
            f"QHeaderView::section {{ background-color: {c['bg_surface_alt']}; color: {c['copper_soft']}; "
            f"border: none; border-bottom: 1px solid {c['border']}; padding: 7px 9px; font-weight: 700; font-size: 11px; }}"
            f"QPushButton {{ background-color: {c['bg_surface_alt']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 8px; padding: 6px 13px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {c['bg_hover']}; border-color: {c['border_strong']}; }}"
            f"QPushButton:checked {{ background-color: {c['copper_bg']}; border-color: {c['copper_border']}; color: #f8eedb; }}"
            f"QPushButton#primaryBtn {{ background-color: {c['copper']}; border: 1px solid {c['copper_soft']}; color: #16130b; font-weight: 700; }}"
            f"QPushButton#primaryBtn:hover {{ background-color: {c['copper_soft']}; }}"
            + _SCROLLBAR_QSS
        )
        outer.addWidget(self._chrome)

        chrome_lay = QVBoxLayout(self._chrome)
        chrome_lay.setContentsMargins(0, 0, 0, 0)
        chrome_lay.setSpacing(0)

        self._title_bar = QFrame()
        self._title_bar.setFixedHeight(46 if subtitle else 42)
        self._title_bar.setStyleSheet(
            f"QFrame {{ background-color: {c['bg_surface']}; border-bottom: 1px solid {c['border']}; "
            "border-top-left-radius: 12px; border-top-right-radius: 12px; }"
        )
        tb = QHBoxLayout(self._title_bar)
        tb.setContentsMargins(16, 4, 10, 4)

        tb_col = QVBoxLayout()
        tb_col.setContentsMargins(0, 0, 0, 0)
        tb_col.setSpacing(1)
        tb_lbl = QLabel(title)
        tb_lbl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {c['text_primary']};")
        tb_col.addWidget(tb_lbl)
        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']};")
            tb_col.addWidget(sub_lbl)
        tb.addLayout(tb_col, 1)

        close_x = QPushButton("✕")
        close_x.setFixedSize(28, 28)
        close_x.setCursor(Qt.PointingHandCursor)
        close_x.setToolTip("Закрыть окно (Esc)")
        close_x.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {c['text_secondary']}; "
            "font-weight: 700; border-radius: 7px; padding: 0; }"
            "QPushButton:hover { background-color: rgba(239, 68, 68, 0.25); color: #fecaca; }"
        )
        close_x.clicked.connect(self.reject)
        tb.addWidget(close_x)
        chrome_lay.addWidget(self._title_bar)

        body = QWidget()
        self.content_layout = QVBoxLayout(body)
        self.content_layout.setContentsMargins(16, 14, 16, 16)
        self.content_layout.setSpacing(10)
        chrome_lay.addWidget(body, 1)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if self._fade_anim is not None:
            try:
                self._fade_anim.stop()
            except RuntimeError:
                pass
            self._fade_anim = None
        self.setWindowOpacity(0.0)
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(UI_ANIM_MS["fast"])
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        self._fade_anim = anim
        anim.start()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and event.position().y() <= 46:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class ItemPickerDialog(_FramelessModalDialog):
    """Searchable picker dialog for artifacts, containers, and armor."""

    def __init__(
        self,
        title: str,
        kind: str,  # "artefact" | "container" | "armor"
        catalog: BuildCatalog,
        icon_loader: ItemIconLoader,
        parent: QWidget | None = None,
    ) -> None:
        sub_map = {
            "artefact": "Найдите нужный артефакт по названию или отфильтруйте по свойствам",
            "container": "Выберите контейнер или рюкзак — от него зависят ячейки, защита и эффективность",
            "armor": "Выберите бронекостюм для расчёта пулестойкости, скорости и приведённого ХП",
        }
        super().__init__(title, width=680, height=580, subtitle=sub_map.get(kind, ""), parent=parent)
        self.kind = kind
        self.catalog = catalog
        self.icon_loader = icon_loader
        self.selected_id: str | None = None

        lay = self.content_layout

        top = QHBoxLayout()
        top.setSpacing(8)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._populate)

        self._search = QLineEdit()
        self._search.setClearButtonEnabled(True)
        self._search.setPlaceholderText("Поиск по названию...")
        self._search.setToolTip(
            format_rich_tooltip("Поиск", "Начните вводить название предмета на русском языке.")
        )
        self._search.textChanged.connect(lambda _t: self._search_timer.start())
        top.addWidget(self._search, 1)

        self._pos_cb = QComboBox()
        self._neg_cb = QComboBox()
        self._sub_cb = QComboBox()

        if kind == "artefact":
            self._pos_cb.addItem("Любой плюс", "")
            for sk, sr in artifact_positive_stat_keys(catalog):
                self._pos_cb.addItem(sr, sk)
            self._pos_cb.setToolTip(
                format_rich_tooltip(
                    "Фильтр по положительному свойству",
                    "Показывает только артефакты с выбранным бонусом и сортирует от самых сильных к слабым.",
                )
            )
            self._pos_cb.currentIndexChanged.connect(self._populate)
            top.addWidget(self._pos_cb)

            self._neg_cb.addItem("Любой минус", "")
            for sk, sr in artifact_negative_stat_keys(catalog):
                self._neg_cb.addItem(sr, sk)
            self._neg_cb.setToolTip(
                format_rich_tooltip(
                    "Фильтр по отрицательному свойству",
                    "Помогает подобрать артефакт по типу заражения или дебаффа.",
                )
            )
            self._neg_cb.currentIndexChanged.connect(self._populate)
            top.addWidget(self._neg_cb)
            self._sub_cb.setVisible(False)
        elif kind == "container":
            self._pos_cb.setVisible(False)
            self._neg_cb.setVisible(False)
            self._sub_cb.addItem("Все (контейнеры и рюкзаки)", "all")
            self._sub_cb.addItem("Только контейнеры", "containers")
            self._sub_cb.addItem("Только рюкзаки", "backpacks")
            self._sub_cb.setToolTip("Показать все варианты или только контейнеры / рюкзаки.")
            self._sub_cb.currentIndexChanged.connect(self._populate)
            top.addWidget(self._sub_cb)
        elif kind == "armor":
            self._pos_cb.setVisible(False)
            self._neg_cb.setVisible(False)
            self._sub_cb.addItem("Все классы брони", "")
            items = catalog.list_armors()
            subs = sorted({(a.subcategory, a.subcategory_ru) for a in items if a.subcategory})
            for sk, sr in subs:
                self._sub_cb.addItem(sr or sk, sk)
            self._sub_cb.setToolTip("Отфильтровать бронекостюмы по классу (боевые, научные, комбинированные и т.д.).")
            self._sub_cb.currentIndexChanged.connect(self._populate)
            top.addWidget(self._sub_cb)
        lay.addLayout(top)

        self._list = QListWidget()
        self._list.setIconSize(QSize(36, 36))
        self._list.itemDoubleClicked.connect(self._accept_selected)
        lay.addWidget(self._list, 1)

        self._empty_hint = QLabel("Ничего не найдено. Попробуйте очистить поиск или изменить фильтр.")
        self._empty_hint.setAlignment(Qt.AlignCenter)
        self._empty_hint.setStyleSheet(f"color: {UI_COLORS['text_muted']}; font-size: 12px; padding: 8px;")
        self._empty_hint.setVisible(False)
        lay.addWidget(self._empty_hint)

        btns = QHBoxLayout()
        self._count_lbl = QLabel("")
        self._count_lbl.setStyleSheet(f"color: {UI_COLORS['text_secondary']}; font-size: 11px;")
        btns.addWidget(self._count_lbl)
        btns.addStretch(1)

        cancel_btn = QPushButton("Отмена")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)

        ok_btn = QPushButton("✓ Выбрать")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.clicked.connect(self._accept_selected)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

        self._populate()
        self._search.setFocus()

    def _populate(self) -> None:
        q = self._search.text().strip().lower()
        self._list.setUpdatesEnabled(False)
        try:
            self._list.clear()

            entries: list[tuple[str, str, str, str]] = []
            if self.kind == "artefact":
                pos_key = self._pos_cb.currentData() or ""
                neg_key = self._neg_cb.currentData() or ""
                matched: list[tuple[float, float, ArtifactDef]] = []
                for a in self.catalog.list_artifacts():
                    if q and q not in a.name_ru.lower():
                        continue
                    pos_val = 0.0
                    neg_val = 0.0
                    has_pos = not pos_key
                    has_neg = not neg_key
                    for st in a.stats:
                        meta = get_stat_meta(st.key, st.name_ru)
                        is_ben = (meta.higher_is_better and st.base_100 > 0) or (meta.is_debuff and st.base_100 < 0)
                        is_harm = (meta.is_debuff and st.base_100 > 0) or (meta.higher_is_better and st.base_100 < 0)
                        if pos_key and st.key == pos_key and is_ben:
                            has_pos = True
                            pos_val = abs(st.base_100)
                        if neg_key and st.key == neg_key and is_harm:
                            has_neg = True
                            neg_val = abs(st.base_100)
                    if has_pos and has_neg:
                        matched.append((pos_val, neg_val, a))
                if pos_key or neg_key:
                    matched.sort(key=lambda row: (-row[0], row[1], row[2].name_ru.lower()))
                for _pv, _nv, a in matched:
                    entries.append((a.item_id, a.name_ru, _format_artifact_preview(a), _item_color_hex("artefact", a.color)))
            elif self.kind == "container":
                mode = self._sub_cb.currentData() or "all"
                for c in self.catalog.list_containers():
                    if mode == "containers" and c.is_backpack:
                        continue
                    if mode == "backpacks" and not c.is_backpack:
                        continue
                    if q and q not in c.name_ru.lower():
                        continue
                    tier = c.rank_ru or ITEM_RANK_RU.get(c.color, "Обычный")
                    kind_tag = "Рюкзак" if c.is_backpack else "Контейнер"
                    sub = f"[{tier}] {kind_tag}  •  Ячеек: {c.capacity}  •  Защита: {c.inner_protection:.1f}%  •  Эфф.: {c.effectiveness:.0f}%"
                    cat_key = "backpacks" if c.is_backpack else "containers"
                    entries.append((c.item_id, c.name_ru, sub, _item_color_hex(cat_key, c.color)))
            elif self.kind == "armor":
                sub_filter = self._sub_cb.currentData() or ""
                for arm in self.catalog.list_armors():
                    if sub_filter and arm.subcategory != sub_filter:
                        continue
                    if q and q not in arm.name_ru.lower():
                        continue
                    tier = arm.rank_ru or ITEM_RANK_RU.get(arm.color, "Обычный")
                    sub = f"[{tier}] {_format_armor_preview(arm)}"
                    entries.append((arm.item_id, arm.name_ru, sub, _item_color_hex("armor", arm.color)))

            for iid, name, subtitle, color_hex in entries:
                item = QListWidgetItem(f"{name}\n{subtitle}")
                item.setData(Qt.UserRole, iid)
                item.setForeground(QColor(color_hex))
                pix = self.icon_loader.get_pixmap(iid, 36)
                if pix is None:
                    pix = make_fallback_pixmap(36, color_hex)
                item.setIcon(QIcon(pix))
                self._list.addItem(item)

            cnt = self._list.count()
            self._count_lbl.setText(f"Найдено: {cnt}  •  Двойной клик для быстрого выбора")
            self._empty_hint.setVisible(cnt == 0)
            if cnt > 0:
                self._list.setCurrentRow(0)
        finally:
            self._list.setUpdatesEnabled(True)

    def _accept_selected(self) -> None:
        cur = self._list.currentItem()
        if cur is None:
            return
        self.selected_id = cur.data(Qt.UserRole)
        self.accept()


class BuffPickerDialog(_FramelessModalDialog):
    """Popup overlay dialog to toggle active buffs/consumables for a build."""

    def __init__(
        self,
        catalog: BuildCatalog,
        icon_loader: ItemIconLoader,
        selected_ids: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "Выбор усилений",
            width=640,
            height=570,
            subtitle="Отметьте еду, напитки или медикаменты — их бонусы сразу добавятся к итогу сборки",
            parent=parent,
        )
        self.catalog = catalog
        self.icon_loader = icon_loader
        self.selected_buff_ids: list[str] = list(dict.fromkeys(selected_ids))
        self._cat_filter = ""
        self._populating = False

        lay = self.content_layout

        top = QHBoxLayout()
        top.setSpacing(6)
        self._cat_btns: dict[str, QPushButton] = {}
        for cat_key, cat_lbl in (("", "Все"), ("medicine", "Медикаменты"), ("food", "Еда"), ("drink", "Напитки")):
            b = QPushButton(cat_lbl)
            b.setCheckable(True)
            b.setChecked(cat_key == "")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=cat_key: self._set_cat(k))
            top.addWidget(b)
            self._cat_btns[cat_key] = b
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._populate)

        self._search = QLineEdit()
        self._search.setClearButtonEnabled(True)
        self._search.setPlaceholderText("Поиск усиления...")
        self._search.textChanged.connect(lambda _t: self._search_timer.start())
        top.addWidget(self._search, 1)
        lay.addLayout(top)

        self._list = QListWidget()
        self._list.setIconSize(QSize(34, 34))
        self._list.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self._list, 1)

        btns = QHBoxLayout()
        self._cnt_lbl = QLabel("")
        self._cnt_lbl.setStyleSheet(f"color: {UI_COLORS['text_secondary']}; font-weight: 700; font-size: 12px;")
        btns.addWidget(self._cnt_lbl)
        btns.addStretch(1)
        clr_btn = QPushButton("Сбросить все")
        clr_btn.setCursor(Qt.PointingHandCursor)
        clr_btn.clicked.connect(self._clear_all)
        btns.addWidget(clr_btn)
        ok_btn = QPushButton("✓ Готово")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

        self._populate()
        self._search.setFocus()

    def _set_cat(self, cat_key: str) -> None:
        self._cat_filter = cat_key
        for k, b in self._cat_btns.items():
            b.setChecked(k == cat_key)
        self._populate()

    def _populate(self) -> None:
        q = self._search.text().strip().lower()
        active_set = set(self.selected_buff_ids)
        self._populating = True
        self._list.setUpdatesEnabled(False)
        try:
            self._list.clear()
            for bf in self.catalog.list_buffs():
                if self._cat_filter and bf.subcategory != self._cat_filter:
                    continue
                if q and q not in bf.name_ru.lower():
                    continue
                stat_tip = ", ".join(
                    f"{get_stat_meta(k).name_ru}: {_fmt_stat_val(v, get_stat_meta(k).unit, signed=True)}"
                    for k, v in bf.stats.items()
                )
                item = QListWidgetItem(f"{bf.name_ru}\n{stat_tip}")
                item.setData(Qt.UserRole, bf.item_id)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if bf.item_id in active_set else Qt.Unchecked)
                item.setForeground(QColor(UI_COLORS["text_primary"]))
                pix = self.icon_loader.get_pixmap(bf.item_id, 34)
                if pix is None:
                    pix = make_fallback_pixmap(34, _item_color_hex("medicine", bf.color))
                item.setIcon(QIcon(pix))
                self._list.addItem(item)
        finally:
            self._list.setUpdatesEnabled(True)
            self._populating = False
        self._update_count()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        if self._populating:
            return
        bid = item.data(Qt.UserRole)
        if not bid:
            return
        if item.checkState() == Qt.Checked:
            if bid not in self.selected_buff_ids:
                self.selected_buff_ids.append(bid)
        else:
            if bid in self.selected_buff_ids:
                self.selected_buff_ids.remove(bid)
        self._update_count()

    def _clear_all(self) -> None:
        self.selected_buff_ids.clear()
        self._populate()

    def _update_count(self) -> None:
        self._cnt_lbl.setText(f"Выбрано усилений: {len(self.selected_buff_ids)}")


class BuildCompareDialog(_FramelessModalDialog):
    """Side-by-side comparison of two saved builds (stats delta + artifact price diff)."""

    def __init__(
        self,
        builds: list[BuildConfig],
        catalog: BuildCatalog,
        prices_by_build: dict[str, BuildPriceSummary],
        on_request_prices: Callable[[BuildConfig], None] | None = None,
        initial_a_idx: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "Сравнение сборок",
            width=800,
            height=630,
            subtitle="Зелёным отмечены показатели, где сборка B лучше сборки A; красным — где уступает",
            parent=parent,
        )
        self.builds = builds
        self.catalog = catalog
        self.prices_by_build = prices_by_build
        self.on_request_prices = on_request_prices

        lay = self.content_layout
        c = UI_COLORS

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        lbl_a = QLabel("Сборка A:")
        lbl_a.setStyleSheet(f"color: {c['text_secondary']}; font-weight: 700;")
        sel_row.addWidget(lbl_a)
        self._cb_a = QComboBox()
        sel_row.addWidget(self._cb_a, 1)
        sel_row.addSpacing(8)
        lbl_b = QLabel("Сборка B:")
        lbl_b.setStyleSheet(f"color: {c['text_secondary']}; font-weight: 700;")
        sel_row.addWidget(lbl_b)
        self._cb_b = QComboBox()
        sel_row.addWidget(self._cb_b, 1)

        for b in builds:
            self._cb_a.addItem(b.name, b.id)
            self._cb_b.addItem(b.name, b.id)
        if 0 <= initial_a_idx < len(builds):
            self._cb_a.setCurrentIndex(initial_a_idx)
        if len(builds) > 1:
            self._cb_b.setCurrentIndex(1 if initial_a_idx == 0 else 0)

        self._cb_a.currentIndexChanged.connect(self.refresh)
        self._cb_b.currentIndexChanged.connect(self.refresh)

        if self.on_request_prices is not None:
            ref_btn = QPushButton("💰 Обновить цены обеих")
            ref_btn.setObjectName("primaryBtn")
            ref_btn.setCursor(Qt.PointingHandCursor)
            ref_btn.setToolTip("Запросить актуальные минимальные цены выкупа для обеих сборок")
            ref_btn.clicked.connect(self._refresh_both_prices)
            sel_row.addWidget(ref_btn)
        lay.addLayout(sel_row)

        self._price_bar = QFrame()
        self._price_bar.setStyleSheet(
            f"background-color: {c['bg_surface']}; border: 1px solid {c['border']}; border-radius: 10px;"
        )
        pb_lay = QHBoxLayout(self._price_bar)
        pb_lay.setContentsMargins(14, 10, 14, 10)
        pb_lay.setSpacing(12)
        self._lbl_pa = QLabel("Цена A: —")
        self._lbl_pa.setStyleSheet(f"font-weight: 700; color: {c['text_primary']};")
        self._lbl_pb = QLabel("Цена B: —")
        self._lbl_pb.setStyleSheet(f"font-weight: 700; color: {c['text_primary']};")
        self._lbl_pdiff = QLabel("Разница: —")
        self._lbl_pdiff.setStyleSheet(f"font-weight: 700; color: {c['text_secondary']};")
        pb_lay.addWidget(self._lbl_pa, 1)
        pb_lay.addWidget(self._lbl_pb, 1)
        pb_lay.addWidget(self._lbl_pdiff, 1)
        lay.addWidget(self._price_bar)

        self._table = QTableWidget(0, 4)
        self._table.setAlternatingRowColors(True)
        self._table.setHorizontalHeaderLabels(["Характеристика", "Сборка A", "Сборка B", "Δ (B − A)"])
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2, 3):
            self._table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(30)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._table.setSelectionMode(QTableWidget.NoSelection)
        lay.addWidget(self._table, 1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        lay.addLayout(close_row)

        self.refresh()

    def _refresh_both_prices(self) -> None:
        if self.on_request_prices is None:
            return
        ia = self._cb_a.currentIndex()
        ib = self._cb_b.currentIndex()
        if 0 <= ia < len(self.builds):
            self.on_request_prices(self.builds[ia])
        if 0 <= ib < len(self.builds) and ib != ia:
            self.on_request_prices(self.builds[ib])

    def refresh(self) -> None:
        ia = self._cb_a.currentIndex()
        ib = self._cb_b.currentIndex()
        if not (0 <= ia < len(self.builds) and 0 <= ib < len(self.builds)):
            return
        ba = self.builds[ia]
        bb = self.builds[ib]
        sa = calculate_build_stats(ba, self.catalog)
        sb = calculate_build_stats(bb, self.catalog)
        pa_sum = self.prices_by_build.get(ba.id)
        pb_sum = self.prices_by_build.get(bb.id)
        pa = pa_sum.total_buyout if pa_sum is not None else None
        pb = pb_sum.total_buyout if pb_sum is not None else None

        self._lbl_pa.setText(f"Цена A: {fmt_rub(pa) + ' ₽' if pa is not None else 'не обновл.'}")
        self._lbl_pb.setText(f"Цена B: {fmt_rub(pb) + ' ₽' if pb is not None else 'не обновл.'}")
        cmp = compare_builds(sa, pa, sb, pb)
        if cmp.price_diff is not None:
            sign = "+" if cmp.price_diff > 0 else ""
            col = UI_COLORS["red_soft"] if cmp.price_diff > 0 else (UI_COLORS["green_soft"] if cmp.price_diff < 0 else UI_COLORS["text_secondary"])
            self._lbl_pdiff.setText(f"Разница (B − A): {sign}{fmt_rub(cmp.price_diff)} ₽")
            self._lbl_pdiff.setStyleSheet(f"font-weight: 700; color: {col};")
        else:
            self._lbl_pdiff.setText("Разница: —")
            self._lbl_pdiff.setStyleSheet(f"font-weight: 700; color: {UI_COLORS['text_secondary']};")

        self._table.setRowCount(len(cmp.rows))
        for r, row in enumerate(cmp.rows):
            self._table.setItem(r, 0, QTableWidgetItem(row.name_ru))
            it_a = QTableWidgetItem(_fmt_stat_val(row.val_a, row.unit))
            it_b = QTableWidgetItem(_fmt_stat_val(row.val_b, row.unit))
            it_d = QTableWidgetItem(_fmt_stat_val(row.delta, row.unit, signed=True))
            for it in (it_a, it_b, it_d):
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if row.is_improvement is True:
                it_d.setForeground(QColor(UI_COLORS["green_soft"]))
            elif row.is_improvement is False:
                it_d.setForeground(QColor(UI_COLORS["red_soft"]))
            else:
                it_d.setForeground(QColor(UI_COLORS["text_secondary"]))
            self._table.setItem(r, 1, it_a)
            self._table.setItem(r, 2, it_b)
            self._table.setItem(r, 3, it_d)


class QtBuildCalculatorPage(QWidget):
    """4th Tab: STALCRAFT Build Calculator with live auction pricing."""

    _sync_progress_sig = Signal(int, int)
    _sync_done_sig = Signal(int, int)
    _prices_ready_sig = Signal(int, str, object)
    _prices_error_sig = Signal(int, str, str)

    def __init__(
        self,
        config: MonitorConfig,
        catalog: BuildCatalog,
        api: StalzoneApiClient,
        icon_loader: ItemIconLoader,
        data_dir: Path,
        on_status: Callable[[str], None],
        on_ensure_credentials: Callable[[], bool],
        on_open_in_market: Callable[[str, tuple[int, int] | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.catalog = catalog
        self.api = api
        self.icon_loader = icon_loader
        self.data_dir = Path(data_dir)
        self.builds_path = self.data_dir / "builds.json"
        self.on_status = on_status
        self.on_ensure_credentials = on_ensure_credentials
        self.on_open_in_market = on_open_in_market

        self._stop_event = threading.Event()
        self._active = False
        self._sync_started = False
        self._updating_editor = False
        self._selected_slot_idx: int = 0
        self._buff_filter_cat: str = ""
        self._builds: list[BuildConfig] = load_builds(self.builds_path)
        self._current_build_idx: int = 0
        self._prices_by_build: dict[str, BuildPriceSummary] = {}
        self._prices_gen = 0
        self._inflight_price_fetches = 0
        self._compare_dlg: BuildCompareDialog | None = None

        self._sync_progress_sig.connect(self._on_sync_progress)
        self._sync_done_sig.connect(self._on_sync_done)
        self._prices_ready_sig.connect(self._on_prices_ready)
        self._prices_error_sig.connect(self._on_prices_error)
        self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self._icon_refresh_timer = QTimer(self)
        self._icon_refresh_timer.setSingleShot(True)
        self._icon_refresh_timer.setInterval(180)
        self._icon_refresh_timer.timeout.connect(self._refresh_icons_only)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._flush_save_builds)

        self._build_ui()
        self._register_catalog_icons()
        self._refresh_all()

    @property
    def current_build(self) -> BuildConfig:
        self._current_build_idx = max(0, min(len(self._builds) - 1, self._current_build_idx))
        return self._builds[self._current_build_idx]

    def _save_builds(self, *, immediate: bool = False) -> None:
        if immediate:
            self._save_timer.stop()
            self._flush_save_builds()
            return
        self._save_timer.start()

    def _flush_save_builds(self) -> None:
        try:
            save_builds(self.builds_path, self._builds)
        except Exception as exc:
            self.on_status(f"Ошибка сохранения сборок: {exc}")

    def _register_catalog_icons(self) -> None:
        mapping: dict[str, str] = {}
        for d in self.catalog.list_artifacts():
            if d.icon_path:
                mapping[d.item_id] = d.icon_path
        for d in self.catalog.list_containers():
            if d.icon_path:
                mapping[d.item_id] = d.icon_path
        for d in self.catalog.list_armors():
            if d.icon_path:
                mapping[d.item_id] = d.icon_path
        for d in self.catalog.list_buffs():
            if d.icon_path:
                mapping[d.item_id] = d.icon_path
        self.icon_loader.register_icon_paths(mapping)

    def _start_catalog_sync(self) -> None:
        self._sync_started = True
        self._sync_lbl.setVisible(True)
        self._sync_lbl.setText("⏳ Загрузка базы предметов...")
        self.catalog.sync_missing_async(
            on_progress=lambda d, t: self._sync_progress_sig.emit(d, t),
            on_done=lambda n, e: self._sync_done_sig.emit(n, e),
            stop_event=self._stop_event,
        )

    def _on_sync_progress(self, done: int, total: int) -> None:
        self._sync_lbl.setVisible(True)
        self._sync_lbl.setText(f"⏳ База: {done}/{total}")

    def _on_sync_done(self, loaded_new: int, errors: int) -> None:
        if loaded_new > 0:
            self._register_catalog_icons()
        if errors > 0:
            self._sync_lbl.setText(f"⚠ База: +{loaded_new} (ошибок: {errors})")
        else:
            self._sync_lbl.setVisible(False)
        self._refresh_all()

    def _on_icon_ready(self, _item_id: str) -> None:
        if self._active and not self._icon_refresh_timer.isActive():
            self._icon_refresh_timer.start()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._refresh_all()
            if not self._sync_started and self.catalog.missing_count() > 0:
                self._start_catalog_sync()

    def _refresh_icons_only(self) -> None:
        """Update only visible icon pixmaps without tearing down layouts."""
        c = UI_COLORS
        b = self.current_build
        cont = self.catalog.get_container(b.container_id)
        if cont is not None:
            cat_key = "backpacks" if cont.is_backpack else "containers"
            pix = self.icon_loader.get_pixmap(cont.item_id, 46)
            self._cont_icon.setPixmap(pix or make_fallback_pixmap(46, _item_color_hex(cat_key, cont.color)))
        arm = self.catalog.get_armor(b.armor_id)
        if arm is not None:
            pix = self.icon_loader.get_pixmap(arm.item_id, 46)
            self._armor_icon.setPixmap(pix or make_fallback_pixmap(46, _item_color_hex("armor", arm.color)))
        slot = self._current_slot()
        if slot is not None:
            q_hex = QUALITY_UI_HEX.get(slot.quality, c["text_primary"])
            pix = self.icon_loader.get_pixmap(slot.item_id, 40)
            self._art_icon.setPixmap(pix or make_fallback_pixmap(40, q_hex))
        self._refresh_container_and_slots()
        self._refresh_buffs_chips()

    def on_context_changed(self) -> None:
        # Clear cached prices and invalidate in-flight fetches when region or API mode changes.
        self._prices_gen += 1
        self._inflight_price_fetches = 0
        self._fetch_prices_btn.setEnabled(True)
        self._fetch_prices_btn.setText("💰 Обновить цены")
        self._prices_by_build.clear()
        self._refresh_price_panel()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._prices_gen += 1
        self._icon_refresh_timer.stop()
        self._save_timer.stop()
        self._flush_save_builds()

    # ---------------- UI Construction ----------------

    def _build_ui(self) -> None:
        c = UI_COLORS
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Top Build Management Bar
        top_bar = QFrame()
        top_bar.setObjectName("filterBar")
        tbl = QHBoxLayout(top_bar)
        tbl.setContentsMargins(14, 8, 14, 8)
        tbl.setSpacing(8)

        self._tabs_lay = QHBoxLayout()
        self._tabs_lay.setContentsMargins(0, 0, 0, 0)
        self._tabs_lay.setSpacing(6)
        tbl.addLayout(self._tabs_lay)

        add_build_btn = QPushButton("+ Новая")
        add_build_btn.setObjectName("pillBtn")
        add_build_btn.setCursor(Qt.PointingHandCursor)
        add_build_btn.setToolTip(
            format_rich_tooltip("Создать новую сборку", "Добавляет чистую вкладку для новой сборки (до 20 сборок).")
        )
        add_build_btn.clicked.connect(self._add_build)
        tbl.addWidget(add_build_btn)

        dup_btn = QPushButton("Копия")
        dup_btn.setObjectName("ghostBtn")
        dup_btn.setCursor(Qt.PointingHandCursor)
        dup_btn.setToolTip(
            format_rich_tooltip(
                "Дублировать сборку",
                "Создаёт копию текущей сборки — удобно, чтобы заменить 1–2 артефакта и сравнить варианты.",
            )
        )
        dup_btn.clicked.connect(self._duplicate_build)
        tbl.addWidget(dup_btn)

        ren_btn = QPushButton("✏")
        ren_btn.setObjectName("ghostBtn")
        ren_btn.setFixedWidth(30)
        ren_btn.setCursor(Qt.PointingHandCursor)
        ren_btn.setToolTip("Переименовать текущую сборку")
        ren_btn.clicked.connect(self._rename_build)
        tbl.addWidget(ren_btn)

        del_btn = QPushButton("✕")
        del_btn.setObjectName("ghostBtn")
        del_btn.setFixedWidth(30)
        del_btn.setCursor(Qt.PointingHandCursor)
        del_btn.setToolTip("Удалить текущую сборку (или очистить, если она единственная)")
        del_btn.clicked.connect(self._delete_build)
        tbl.addWidget(del_btn)

        tbl.addStretch(1)

        sep_v = QFrame()
        sep_v.setFixedSize(1, 22)
        sep_v.setStyleSheet(f"background-color: {c['border']};")
        tbl.addWidget(sep_v)

        self._sync_lbl = QLabel("")
        self._sync_lbl.setStyleSheet(make_pill_style(c["amber_soft"], bg_alpha=0.14, border_alpha=0.35))
        self._sync_lbl.setVisible(False)
        tbl.addWidget(self._sync_lbl)

        self._top_price_lbl = QLabel("Цена сборки: —")
        self._top_price_lbl.setStyleSheet(make_pill_style(c["amber_soft"], bg_alpha=0.14, border_alpha=0.38, radius=8, padding="5px 11px", font_size=12))
        self._top_price_lbl.setToolTip(
            format_rich_tooltip(
                "Суммарная цена артефактов",
                "Сумма минимальных цен выкупа на аукционе для всех артефактов в сборке с учётом их редкости и заточки.",
            )
        )
        tbl.addWidget(self._top_price_lbl)

        self._fetch_prices_btn = QPushButton("💰 Обновить цены")
        self._fetch_prices_btn.setObjectName("primaryBtn")
        self._fetch_prices_btn.setCursor(Qt.PointingHandCursor)
        self._fetch_prices_btn.setToolTip(
            format_rich_tooltip(
                "Узнать живые цены на аукционе",
                "Запрашивает активные лоты аукциона для каждого артефакта в вашей сборке и считает минимальный бюджет.",
            )
        )
        self._fetch_prices_btn.clicked.connect(lambda: self._fetch_prices_for_build(self.current_build))
        tbl.addWidget(self._fetch_prices_btn)

        compare_btn = QPushButton("⚖ Сравнить")
        compare_btn.setCursor(Qt.PointingHandCursor)
        compare_btn.setToolTip(
            format_rich_tooltip(
                "Сравнить две сборки",
                "Открывает таблицу сравнения характеристик и стоимости двух любых ваших сборок рядом.",
            )
        )
        compare_btn.clicked.connect(self._open_compare_dialog)
        tbl.addWidget(compare_btn)

        clear_btn = QPushButton("🗑 Очистить")
        clear_btn.setObjectName("ghostBtn")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.setToolTip("Убрать контейнер, броню, артефакты и усиления из текущей сборки")
        clear_btn.clicked.connect(self._clear_build)
        tbl.addWidget(clear_btn)

        root.addWidget(top_bar)

        # Body container
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(14, 10, 14, 12)
        body_lay.setSpacing(10)

        # Beginner-friendly dismissible step banner
        self._guide_banner = InfoBanner(
            "1) Слева выберите контейнер и броню  →  2) Нажмите на пустую ячейку, чтобы добавить артефакт  →  "
            "3) Настройте заточку/качество по центру и нажмите «💰 Обновить цены» для оценки на аукционе.",
            kind="tip",
            title="Конструктор сборок STALCRAFT",
            dismissible=True,
        )
        body_lay.addWidget(self._guide_banner)

        # 3-Column Splitter
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)
        body_lay.addWidget(splitter, 1)

        splitter.addWidget(self._build_left_column())
        splitter.addWidget(self._build_middle_column())
        splitter.addWidget(self._build_right_column())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        splitter.setStretchFactor(2, 3)

        root.addWidget(body, 1)

    def _make_card(self, title: str = "", subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("cardFrame")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        if title:
            lay.addWidget(SectionHeader(title, subtitle))
        return card, lay

    def _build_left_column(self) -> QWidget:
        c = UI_COLORS
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        # Container slots card
        slots_card, sc_lay = self._make_card(
            "Ячейки контейнера",
            "Нажмите на ячейку, чтобы добавить или настроить артефакт",
        )
        self._slots_lay = QVBoxLayout()
        self._slots_lay.setSpacing(6)
        sc_lay.addLayout(self._slots_lay)
        lay.addWidget(slots_card)

        # Selected container card
        cont_card, cc_lay = self._make_card("Контейнер / рюкзак")
        c_row = QHBoxLayout()
        c_row.setSpacing(10)
        self._cont_icon = QLabel()
        self._cont_icon.setFixedSize(52, 52)
        self._cont_icon.setAlignment(Qt.AlignCenter)
        self._cont_icon.setStyleSheet(
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 9px;"
        )
        c_row.addWidget(self._cont_icon)

        c_info = QVBoxLayout()
        c_info.setSpacing(4)
        self._cont_name = QLabel("Контейнер не выбран")
        self._cont_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {c['amber_soft']};")
        self._cont_name.setWordWrap(True)
        c_info.addWidget(self._cont_name)
        self._cont_meta = QLabel("По умолчанию: 6 ячеек, 100% эфф.")
        self._cont_meta.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']};")
        self._cont_meta.setWordWrap(True)
        self._cont_meta.setToolTip(
            format_rich_tooltip(
                "Параметры контейнера",
                "• Защита (%) — снижает вредное заражение от артефактов внутри.\n"
                "• Эффективность (%) — усиливает полезные свойства артефактов.",
            )
        )
        c_info.addWidget(self._cont_meta)

        c_btns = QHBoxLayout()
        c_btns.setSpacing(6)
        pick_cont_btn = QPushButton("Выбрать контейнер / рюкзак")
        pick_cont_btn.setCursor(Qt.PointingHandCursor)
        pick_cont_btn.setToolTip("Открыть каталог контейнеров и рюкзаков")
        pick_cont_btn.clicked.connect(self._pick_container)
        c_btns.addWidget(pick_cont_btn, 1)

        clr_cont_btn = QPushButton("✕")
        clr_cont_btn.setObjectName("ghostBtn")
        clr_cont_btn.setFixedWidth(30)
        clr_cont_btn.setCursor(Qt.PointingHandCursor)
        clr_cont_btn.setToolTip("Снять контейнер (вернуться к 6 стандартным ячейкам)")
        clr_cont_btn.clicked.connect(self._clear_container)
        c_btns.addWidget(clr_cont_btn)
        c_info.addLayout(c_btns)

        c_row.addLayout(c_info, 1)
        cc_lay.addLayout(c_row)
        lay.addWidget(cont_card)

        # Armor card
        armor_card, ac_lay = self._make_card("Бронекостюм")
        a_row = QHBoxLayout()
        a_row.setSpacing(10)
        self._armor_icon = QLabel()
        self._armor_icon.setFixedSize(52, 52)
        self._armor_icon.setAlignment(Qt.AlignCenter)
        self._armor_icon.setStyleSheet(
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 9px;"
        )
        a_row.addWidget(self._armor_icon)

        a_info = QVBoxLayout()
        a_info.setSpacing(4)
        self._armor_name = QLabel("Броня не выбрана")
        self._armor_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {c['text_primary']};")
        self._armor_name.setWordWrap(True)
        a_info.addWidget(self._armor_name)
        self._armor_meta = QLabel("Добавьте броню для расчёта EHP и скорости")
        self._armor_meta.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']};")
        self._armor_meta.setWordWrap(True)
        a_info.addWidget(self._armor_meta)

        a_ctrl = QHBoxLayout()
        a_ctrl.setSpacing(6)
        upg_lbl = QLabel("Заточка:")
        upg_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']};")
        a_ctrl.addWidget(upg_lbl)
        self._armor_upg = QSpinBox()
        self._armor_upg.setRange(0, 15)
        self._armor_upg.setPrefix("+")
        self._armor_upg.setFixedWidth(62)
        self._armor_upg.setToolTip(
            format_rich_tooltip("Заточка брони", "Каждый уровень заточки (+0..+15) увеличивает пулестойкость брони на 2.2%.")
        )
        self._armor_upg.valueChanged.connect(self._on_armor_upgrade_changed)
        a_ctrl.addWidget(self._armor_upg)

        pick_arm_btn = QPushButton("Выбрать")
        pick_arm_btn.setCursor(Qt.PointingHandCursor)
        pick_arm_btn.setToolTip("Выбрать бронекостюм из каталога")
        pick_arm_btn.clicked.connect(self._pick_armor)
        a_ctrl.addWidget(pick_arm_btn, 1)

        clr_arm_btn = QPushButton("✕")
        clr_arm_btn.setObjectName("ghostBtn")
        clr_arm_btn.setFixedWidth(30)
        clr_arm_btn.setCursor(Qt.PointingHandCursor)
        clr_arm_btn.setToolTip("Снять бронекостюм")
        clr_arm_btn.clicked.connect(self._clear_armor)
        a_ctrl.addWidget(clr_arm_btn)
        a_info.addLayout(a_ctrl)

        a_row.addLayout(a_info, 1)
        ac_lay.addLayout(a_row)
        lay.addWidget(armor_card)

        lay.addStretch(1)
        scroll.setWidget(host)
        return scroll

    def _build_middle_column(self) -> QWidget:
        c = UI_COLORS
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(10)

        # Artifact Properties Editor Card with smooth AnimatedStackedWidget (Empty vs Editor)
        art_card, ae_lay = self._make_card(
            "Настройка артефакта",
            "Заточка, процент качества, редкость и доп. свойства выбранной ячейки",
        )

        self._art_stack = AnimatedStackedWidget(duration_ms=UI_ANIM_MS["fast"], start_opacity=0.84)

        self._art_empty_card = EmptyStateCard(
            "✨",
            "Ячейка пока пуста",
            "Нажмите кнопку ниже, чтобы вставить артефакт в выбранную ячейку, или кликните по любой ячейке слева.",
            action_text="+ Выбрать артефакт",
            on_action=lambda: self._pick_artifact_for_slot(self._selected_slot_idx),
        )
        self._art_stack.addWidget(self._art_empty_card)

        self._art_editor_box = QWidget()
        eb = QVBoxLayout(self._art_editor_box)
        eb.setContentsMargins(0, 0, 0, 0)
        eb.setSpacing(10)

        # Header row
        ah = QHBoxLayout()
        ah.setSpacing(10)
        self._art_icon = QLabel()
        self._art_icon.setFixedSize(46, 46)
        self._art_icon.setAlignment(Qt.AlignCenter)
        self._art_icon.setStyleSheet(
            f"background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 9px;"
        )
        ah.addWidget(self._art_icon)

        ah_text = QVBoxLayout()
        ah_text.setSpacing(2)
        self._art_title = QLabel("—")
        self._art_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        self._art_title.setWordWrap(True)
        ah_text.addWidget(self._art_title)
        self._art_price_lbl = QLabel("Цена на аукционе: —")
        self._art_price_lbl.setStyleSheet(f"font-size: 11px; color: {c['amber_soft']}; font-weight: 600;")
        ah_text.addWidget(self._art_price_lbl)
        ah.addLayout(ah_text, 1)

        swap_btn = QPushButton("Сменить")
        swap_btn.setCursor(Qt.PointingHandCursor)
        swap_btn.setToolTip("Заменить артефакт в этой ячейке на другой")
        swap_btn.clicked.connect(lambda: self._pick_artifact_for_slot(self._selected_slot_idx))
        ah.addWidget(swap_btn)

        mkt_btn = QPushButton("📈 Рынок")
        mkt_btn.setCursor(Qt.PointingHandCursor)
        mkt_btn.setToolTip("Открыть историю продаж и активные лоты этого артефакта во вкладке «Рынок и история»")
        mkt_btn.clicked.connect(self._open_selected_in_market)
        ah.addWidget(mkt_btn)
        eb.addLayout(ah)

        # Two-column artifact stats preview box
        stats_box = QFrame()
        stats_box.setObjectName("artStatsBox")
        stats_box.setStyleSheet(
            f"QFrame#artStatsBox {{ background-color: {c['bg_input']}; border: 1px solid {c['border_subtle']}; border-radius: 8px; }}"
            "QFrame#artStatsBox QLabel { border: none; background: transparent; }"
        )
        self._art_stats_lay = QVBoxLayout(stats_box)
        self._art_stats_lay.setContentsMargins(10, 8, 10, 8)
        self._art_stats_lay.setSpacing(3)
        eb.addWidget(stats_box)

        # Уровень (0..15 + presets 0, 5, 10, 15)
        up_top = QHBoxLayout()
        up_lbl = QLabel("Уровень заточки")
        up_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {c['text_secondary']};")
        up_top.addWidget(up_lbl)
        up_top.addStretch(1)
        self._upg_spin = QSpinBox()
        self._upg_spin.setRange(0, 15)
        self._upg_spin.setPrefix("+")
        self._upg_spin.setFixedWidth(74)
        self._upg_spin.setToolTip(
            format_rich_tooltip(
                "Заточка артефакта (+0..+15)",
                "Усиливает полезные свойства артефакта. На +5, +10 и +15 открываются дополнительные свойства.",
            )
        )
        self._upg_spin.valueChanged.connect(self._on_upgrade_changed)
        up_top.addWidget(self._upg_spin)
        eb.addLayout(up_top)

        up_btns = QHBoxLayout()
        up_btns.setSpacing(6)
        self._upg_preset_btns: dict[int, QPushButton] = {}
        for lv in (0, 5, 10, 15):
            qb = QPushButton(f"+{lv}")
            qb.setObjectName("pillBtn")
            qb.setCheckable(True)
            qb.setCursor(Qt.PointingHandCursor)
            qb.setToolTip(
                f"Установить заточку +{lv}"
                + (f" (открывает {lv // 5} доп. св-в)" if lv > 0 else " (без доп. свойств)")
            )
            qb.clicked.connect(lambda _c=False, v=lv: self._upg_spin.setValue(v))
            up_btns.addWidget(qb, 1)
            self._upg_preset_btns[lv] = qb
        eb.addLayout(up_btns)

        # Качество (85..175 + colored presets 100, 115, 130, 145, 160, 175)
        pct_top = QHBoxLayout()
        pct_lbl = QLabel("Качество (процент)")
        pct_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {c['text_secondary']};")
        pct_top.addWidget(pct_lbl)
        pct_top.addStretch(1)
        self._pct_spin = QDoubleSpinBox()
        self._pct_spin.setRange(85.0, 175.0)
        self._pct_spin.setSingleStep(0.5)
        self._pct_spin.setDecimals(1)
        self._pct_spin.setSuffix("%")
        self._pct_spin.setFixedWidth(86)
        self._pct_spin.setToolTip(
            format_rich_tooltip(
                "Процент качества артефакта",
                "Чем выше процент (85%–175%), тем сильнее характеристики и выше редкость артефакта.",
                "Можно быстро выбрать максимум для нужной редкости кнопками ниже.",
            )
        )
        self._pct_spin.valueChanged.connect(self._on_percent_spin_changed)
        pct_top.addWidget(self._pct_spin)
        eb.addLayout(pct_top)

        pct_btns = QHBoxLayout()
        pct_btns.setSpacing(5)
        _pct_presets = (
            (0, 100, "#374151", "#6b7280"),
            (1, 115, "#166534", "#22c55e"),
            (2, 130, "#c26227", "#e07a38"),
            (3, 145, "#6b21a8", "#a855f7"),
            (4, 160, "#991b1b", "#ef4444"),
            (5, 175, "#854d0e", "#eab308"),
        )
        self._pct_preset_btns: dict[int, QPushButton] = {}
        for q_preset, p_val, bg, brd in _pct_presets:
            q_name = QUALITY_FULL_NAMES.get(q_preset, "")
            lo, hi = QUALITY_PERCENT_RANGES.get(q_preset, (85.0, 175.0))
            pb = QPushButton(f"{p_val}%")
            pb.setCursor(Qt.PointingHandCursor)
            pb.setToolTip(
                format_rich_tooltip(
                    f"{q_name} ({p_val}%)",
                    f"Выставляет редкость «{q_name}» (диапазон {lo:.0f}%–{hi:.0f}%) на максимум {p_val}%.",
                )
            )
            pb.setStyleSheet(
                f"QPushButton {{ background-color: {bg}; border: 1px solid {brd}; border-radius: 6px; "
                "padding: 4px 0; color: #ffffff; font-weight: 700; font-size: 11px; }"
                "QPushButton:hover { border: 1px solid #ffffff; }"
            )
            pb.clicked.connect(lambda _c=False, q=q_preset, v=float(p_val): self._set_quality_preset(q, v))
            pct_btns.addWidget(pb, 1)
            self._pct_preset_btns[p_val] = pb
        eb.addLayout(pct_btns)

        # Редкость (label + colored square buttons)
        rar_top = QHBoxLayout()
        rar_lbl = QLabel("Редкость")
        rar_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {c['text_secondary']};")
        rar_top.addWidget(rar_lbl)
        rar_top.addStretch(1)
        self._rarity_name_lbl = QLabel("Обычный")
        self._rarity_name_lbl.setStyleSheet("font-weight: 700;")
        rar_top.addWidget(self._rarity_name_lbl)
        eb.addLayout(rar_top)

        rar_row = QHBoxLayout()
        rar_row.setSpacing(7)
        self._rarity_btns: dict[int, QPushButton] = {}
        for qlt in range(6):
            q_hex = QUALITY_UI_HEX[qlt]
            q_name = QUALITY_FULL_NAMES[qlt]
            lo, hi = QUALITY_PERCENT_RANGES.get(qlt, (85.0, 175.0))
            rb = QPushButton("")
            rb.setFixedSize(28, 28)
            rb.setCheckable(True)
            rb.setCursor(Qt.PointingHandCursor)
            rb.setToolTip(f"{q_name} ({lo:.0f}%–{hi:.0f}%)")
            rb.setStyleSheet(
                f"QPushButton {{ background-color: {q_hex}; border: 2px solid {c['border']}; border-radius: 7px; }}"
                "QPushButton:hover { border: 2px solid #cbd5e1; }"
                "QPushButton:checked { border: 2px solid #ffffff; }"
            )
            rb.clicked.connect(lambda _c=False, q=qlt: self._on_rarity_btn_clicked(q))
            rar_row.addWidget(rb)
            self._rarity_btns[qlt] = rb
        rar_row.addStretch(1)
        eb.addLayout(rar_row)

        # Дополнительные свойства (+5 / +10 / +15)
        self._ext_hdr = QLabel("Дополнительные свойства (0/3)")
        self._ext_hdr.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {c['text_primary']}; margin-top: 2px;")
        eb.addWidget(self._ext_hdr)

        ext_hint = QLabel("Открываются на +5, +10 и +15 (при +15 заполняются автоматически)")
        ext_hint.setStyleSheet(f"font-size: 11px; color: {c['text_muted']};")
        ext_hint.setWordWrap(True)
        eb.addWidget(ext_hint)

        self._extra_chips_host = QWidget()
        self._extra_chips_lay = FlowLayout(self._extra_chips_host, margin=0, h_spacing=6, v_spacing=6)
        eb.addWidget(self._extra_chips_host)

        self._extra_add_cb = QComboBox()
        self._extra_add_cb.setToolTip("Выберите дополнительное свойство из списка доступных для этого артефакта")
        self._extra_add_cb.currentIndexChanged.connect(self._on_extra_add_selected)
        eb.addWidget(self._extra_add_cb)

        self._art_stack.addWidget(self._art_editor_box)
        ae_lay.addWidget(self._art_stack)
        lay.addWidget(art_card)

        # Buffs / Consumables Card
        buff_card, bf_lay = self._make_card()
        bf_hdr = SectionHeader("Усиления", "Временные бонусы от еды, напитков и медицины")
        pick_buff_btn = QPushButton("+ Выбрать")
        pick_buff_btn.setObjectName("primaryBtn")
        pick_buff_btn.setCursor(Qt.PointingHandCursor)
        pick_buff_btn.setToolTip("Открыть список медикаментов, еды и напитков")
        pick_buff_btn.clicked.connect(self._open_buff_picker)
        bf_hdr.add_action(pick_buff_btn)

        self._clr_buffs_btn = QPushButton("Сбросить")
        self._clr_buffs_btn.setObjectName("ghostBtn")
        self._clr_buffs_btn.setCursor(Qt.PointingHandCursor)
        self._clr_buffs_btn.setToolTip("Убрать все активные усиления")
        self._clr_buffs_btn.clicked.connect(self._clear_buffs)
        bf_hdr.add_action(self._clr_buffs_btn)
        bf_lay.addWidget(bf_hdr)

        self._buffs_empty_lbl = QLabel("Нет активных усилений — нажмите «+ Выбрать», чтобы добавить баффы")
        self._buffs_empty_lbl.setWordWrap(True)
        self._buffs_empty_lbl.setStyleSheet(f"font-size: 12px; color: {c['text_muted']}; padding: 4px 0;")
        bf_lay.addWidget(self._buffs_empty_lbl)

        self._buff_chips_host = QWidget()
        self._buff_chips_lay = FlowLayout(self._buff_chips_host, margin=0, h_spacing=6, v_spacing=6)
        bf_lay.addWidget(self._buff_chips_host)

        lay.addWidget(buff_card)
        lay.addStretch(1)
        scroll.setWidget(host)
        return scroll

    def _build_right_column(self) -> QWidget:
        c = UI_COLORS
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.setSpacing(10)

        # Price Summary Card
        price_card, pc_lay = self._make_card(
            "Стоимость сборки",
            "Расчёт по минимальному выкупу артефактов на аукционе",
        )
        self._total_price_big = QLabel("—")
        self._total_price_big.setStyleSheet(f"font-size: 22px; font-weight: 800; color: {c['amber_soft']};")
        pc_lay.addWidget(self._total_price_big)

        self._price_sub_lbl = QLabel("Нажмите «💰 Обновить цены», чтобы узнать актуальную стоимость артефактов.")
        self._price_sub_lbl.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']};")
        self._price_sub_lbl.setWordWrap(True)
        pc_lay.addWidget(self._price_sub_lbl)

        self._price_breakdown_lay = QVBoxLayout()
        self._price_breakdown_lay.setSpacing(5)
        pc_lay.addLayout(self._price_breakdown_lay)
        lay.addWidget(price_card)

        # Result Stats Card with quick-glance KPI strip
        res_card, rc_lay = self._make_card(
            "Итог сборки",
            "Все бонусы от контейнера, брони, артефактов и усилений",
        )

        # Quick-glance summary strip (EHP / Speed / Safety)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(6)
        self._sum_ehp_val = self._make_mini_kpi(
            kpi_row,
            "Привед. ХП",
            c["amber_soft"],
            format_rich_tooltip("Приведённое здоровье (EHP)", "Сколько урона персонаж выдержит с учётом пулестойкости и живучести."),
        )
        self._sum_spd_val = self._make_mini_kpi(
            kpi_row,
            "Скорость",
            c["green_soft"],
            format_rich_tooltip("Скорость передвижения", "Базовая скорость — 100%. Выше 100% — бежите быстрее, ниже — медленнее."),
        )
        self._sum_safe_val = self._make_mini_kpi(
            kpi_row,
            "Заражения",
            c["green_soft"],
            format_rich_tooltip(
                "Баланс заражений",
                "Показывает, хватает ли защиты контейнера и естественного вывода, чтобы сборка не травила персонажа.",
            ),
        )
        rc_lay.addLayout(kpi_row)

        self._stats_lay = QVBoxLayout()
        self._stats_lay.setSpacing(5)
        rc_lay.addLayout(self._stats_lay)
        rc_lay.addStretch(1)
        lay.addWidget(res_card, 1)

        scroll.setWidget(host)
        return scroll

    def _make_mini_kpi(self, parent_lay: QHBoxLayout, label: str, accent: str, tooltip: str) -> QLabel:
        c = UI_COLORS
        box = QFrame()
        box.setStyleSheet(
            f"QFrame {{ background-color: {c['bg_input']}; border: 1px solid {c['border']}; border-radius: 8px; }}"
        )
        box.setToolTip(tooltip)
        bl = QVBoxLayout(box)
        bl.setContentsMargins(9, 7, 9, 7)
        bl.setSpacing(2)
        t = QLabel(label.upper())
        t.setStyleSheet(f"font-size: 9px; font-weight: 700; color: {c['text_muted']}; letter-spacing: 0.5px; border: none;")
        v = QLabel("—")
        v.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {accent}; border: none;")
        bl.addWidget(t)
        bl.addWidget(v)
        parent_lay.addWidget(box, 1)
        return v

    # ---------------- Build Tabs Management ----------------

    def _refresh_tabs(self) -> None:
        _clear_layout(self._tabs_lay)
        for idx, b in enumerate(self._builds):
            btn = QPushButton(b.name)
            btn.setObjectName("pillBtn")
            btn.setCheckable(True)
            btn.setChecked(idx == self._current_build_idx)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(f"Переключиться на сборку «{b.name}»")
            btn.clicked.connect(lambda _c=False, i=idx: self._select_build(i))
            self._tabs_lay.addWidget(btn)

    def _select_build(self, idx: int) -> None:
        if 0 <= idx < len(self._builds):
            self._current_build_idx = idx
            self._selected_slot_idx = 0
            self._refresh_all()

    def _add_build(self) -> None:
        if len(self._builds) >= 20:
            QMessageBox.information(self, "Лимит", "Максимум 20 сохранённых сборок.")
            return
        nb = BuildConfig(name=f"Сборка {len(self._builds) + 1}")
        self._builds.append(nb)
        self._current_build_idx = len(self._builds) - 1
        self._selected_slot_idx = 0
        self._save_builds()
        self._refresh_all()
        show_toast(self, f"Создана «{nb.name}»", kind="success")

    def _duplicate_build(self) -> None:
        if len(self._builds) >= 20:
            return
        cur = self.current_build
        clone = BuildConfig.from_dict(cur.to_dict())
        clone.id = uuid.uuid4().hex[:10]
        clone.name = f"{cur.name} (копия)"
        self._builds.append(clone)
        self._current_build_idx = len(self._builds) - 1
        self._save_builds()
        self._refresh_all()
        show_toast(self, f"Создана копия «{clone.name}»", kind="info")

    def _rename_build(self) -> None:
        cur = self.current_build
        name, ok = QInputDialog.getText(self, "Переименовать сборку", "Новое название:", text=cur.name)
        if ok and name.strip():
            cur.name = name.strip()[:40]
            self._save_builds()
            self._refresh_tabs()
            show_toast(self, f"Сборка переименована в «{cur.name}»", kind="info")

    def _delete_build(self) -> None:
        if len(self._builds) <= 1:
            self._clear_build()
            return
        b = self._builds.pop(self._current_build_idx)
        self._prices_by_build.pop(b.id, None)
        self._current_build_idx = max(0, self._current_build_idx - 1)
        self._save_builds()
        self._refresh_all()
        show_toast(self, f"Сборка «{b.name}» удалена", kind="info")

    def _clear_build(self) -> None:
        b = self.current_build
        b.container_id = None
        b.slots = [None] * 6
        b.armor_id = None
        b.armor_upgrade = 0
        b.buff_ids = []
        self._prices_by_build.pop(b.id, None)
        self._selected_slot_idx = 0
        self._save_builds()
        self._refresh_all()
        show_toast(self, "Сборка очищена", kind="info")

    # ---------------- Refresh UI ----------------

    def _refresh_all(self) -> None:
        self._refresh_tabs()
        self._refresh_container_and_slots()
        self._refresh_armor_card()
        self._refresh_artifact_editor()
        self._refresh_buffs_chips()
        self._refresh_price_panel()
        self._refresh_stats_panel()

    def _refresh_container_and_slots(self) -> None:
        c = UI_COLORS
        b = self.current_build
        cont = self.catalog.get_container(b.container_id)
        capacity = cont.capacity if cont is not None else 6
        while len(b.slots) < capacity:
            b.slots.append(None)

        if cont is not None:
            cat_key = "backpacks" if cont.is_backpack else "containers"
            cont_col = _item_color_hex(cat_key, cont.color)
            self._cont_name.setText(cont.name_ru)
            self._cont_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {cont_col};")
            self._cont_meta.setText(
                f"Ячеек: {cont.capacity}  •  Защита: {cont.inner_protection:.1f}%  •  Эфф.: {cont.effectiveness:.0f}%"
            )
            pix = self.icon_loader.get_pixmap(cont.item_id, 46)
            self._cont_icon.setPixmap(pix or make_fallback_pixmap(46, cont_col))
        else:
            self._cont_name.setText("Контейнер не выбран")
            self._cont_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {c['amber_soft']};")
            self._cont_meta.setText("По умолчанию: 6 ячеек · 100% эфф. · 0% защита")
            self._cont_icon.setPixmap(make_fallback_pixmap(46, c["text_muted"]))

        _clear_layout(self._slots_lay)

        summary = self._prices_by_build.get(b.id)
        for idx in range(capacity):
            slot = b.slots[idx]
            is_sel = idx == self._selected_slot_idx
            frame = QFrame()
            frame.setObjectName("slotRow")
            if slot is None:
                border_col = c["blue_soft"] if is_sel else c["border"]
                bg_col = c["bg_selected"] if is_sel else c["bg_input"]
                frame.setStyleSheet(
                    f"QFrame#slotRow {{ background-color: {bg_col}; border: 1px dashed {border_col}; border-radius: 9px; }}"
                    f"QFrame#slotRow:hover {{ background-color: {c['bg_surface_alt']}; border-color: {c['border_strong']}; }}"
                )
            else:
                q_hex = QUALITY_UI_HEX.get(slot.quality, c["text_secondary"])
                border_col = c["blue_soft"] if is_sel else c["border"]
                bg_col = c["bg_selected"] if is_sel else c["bg_surface_alt"]
                frame.setStyleSheet(
                    f"QFrame#slotRow {{ background-color: {bg_col}; border: 1px solid {border_col}; "
                    f"border-left: 3px solid {q_hex}; border-radius: 9px; }}"
                    f"QFrame#slotRow:hover {{ border-color: {c['border_strong']}; }}"
                )

            fl = QHBoxLayout(frame)
            fl.setContentsMargins(10, 7, 8, 7)
            fl.setSpacing(8)

            if slot is None:
                btn = QPushButton(f"+ Ячейка #{idx + 1} — нажмите, чтобы добавить артефакт")
                btn.setCursor(Qt.PointingHandCursor)
                btn.setStyleSheet(
                    f"QPushButton {{ text-align: left; border: none; background: transparent; "
                    f"color: {c['text_secondary'] if is_sel else c['text_muted']}; font-weight: 600; padding: 4px 2px; }}"
                    f"QPushButton:hover {{ color: {c['text_primary']}; }}"
                )
                btn.clicked.connect(lambda _c=False, i=idx: self._pick_artifact_for_slot(i))
                fl.addWidget(btn, 1)
            else:
                art = self.catalog.get_artifact(slot.item_id)
                art_name = art.name_ru if art is not None else slot.item_id
                q_hex = QUALITY_UI_HEX.get(slot.quality, c["text_primary"])
                ic = QLabel()
                ic.setFixedSize(34, 34)
                pix = self.icon_loader.get_pixmap(slot.item_id, 34)
                ic.setPixmap(pix or make_fallback_pixmap(34, q_hex))
                fl.addWidget(ic)

                info_btn = QPushButton(
                    f"{art_name}\n{QUALITY_FULL_NAMES.get(slot.quality, '')}  +{slot.upgrade}  •  {slot.percent:.1f}%"
                )
                info_btn.setCursor(Qt.PointingHandCursor)
                info_btn.setToolTip("Нажмите, чтобы настроить заточку, качество и доп. свойства")
                info_btn.setStyleSheet(
                    f"QPushButton {{ text-align: left; border: none; background: transparent; "
                    f"color: {q_hex}; font-weight: 700; font-size: 12px; padding: 0; }}"
                )
                info_btn.clicked.connect(lambda _c=False, i=idx: self._select_slot(i))
                fl.addWidget(info_btn, 1)

                q = summary.quotes.get(idx) if summary is not None else None
                if q is not None:
                    if q.min_buyout is not None:
                        p_txt = f"{fmt_rub(q.min_buyout)} ₽"
                        p_col = c["amber_soft"]
                    else:
                        p_txt = "Нет лотов"
                        p_col = c["red_soft"]
                else:
                    p_txt = "—"
                    p_col = c["text_muted"]
                p_lbl = QLabel(p_txt)
                p_lbl.setStyleSheet(f"color: {p_col}; font-weight: 700; font-size: 11px;")
                fl.addWidget(p_lbl)

                mkt_b = QPushButton("📈")
                mkt_b.setObjectName("ghostBtn")
                mkt_b.setFixedSize(28, 28)
                mkt_b.setCursor(Qt.PointingHandCursor)
                mkt_b.setToolTip("Открыть этот артефакт в разделе «Рынок и история»")
                mkt_b.clicked.connect(
                    lambda _c=False, iid=slot.item_id, t=(slot.quality, slot.upgrade): self.on_open_in_market(iid, t)
                )
                fl.addWidget(mkt_b)

                rem_b = QPushButton("✕")
                rem_b.setObjectName("ghostBtn")
                rem_b.setFixedSize(28, 28)
                rem_b.setCursor(Qt.PointingHandCursor)
                rem_b.setToolTip("Убрать артефакт из ячейки")
                rem_b.clicked.connect(lambda _c=False, i=idx: self._clear_slot(i))
                fl.addWidget(rem_b)

            self._slots_lay.addWidget(frame)

    def _refresh_armor_card(self) -> None:
        c = UI_COLORS
        b = self.current_build
        arm = self.catalog.get_armor(b.armor_id)
        self._updating_editor = True
        try:
            self._armor_upg.setValue(b.armor_upgrade)
        finally:
            self._updating_editor = False
        if arm is not None:
            arm_col = _item_color_hex("armor", arm.color)
            self._armor_name.setText(arm.name_ru)
            self._armor_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {arm_col};")
            br = arm.stats.get("bullet_dmg_factor", 0.0) * (1.0 + 0.022 * b.armor_upgrade)
            spd = arm.stats.get("speed_modifier", 0.0)
            self._armor_meta.setText(f"Пулестойкость: {br:.1f}  •  Скорость: {spd:+.1f}%")
            pix = self.icon_loader.get_pixmap(arm.item_id, 46)
            self._armor_icon.setPixmap(pix or make_fallback_pixmap(46, arm_col))
        else:
            self._armor_name.setText("Броня не выбрана")
            self._armor_name.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {c['text_primary']};")
            self._armor_meta.setText("Добавьте броню для расчёта EHP и скорости")
            self._armor_icon.setPixmap(make_fallback_pixmap(46, c["text_muted"]))

    def _refresh_artifact_editor(self) -> None:
        c = UI_COLORS
        b = self.current_build
        idx = self._selected_slot_idx
        slot = b.slots[idx] if (0 <= idx < len(b.slots)) else None
        if slot is None:
            self._art_empty_card.set_content(
                title=f"Ячейка #{idx + 1} пуста",
                description="Добавьте артефакт в эту ячейку, чтобы настроить заточку, качество и увидеть его вклад в сборку.",
                action_text=f"+ Выбрать артефакт для ячейки #{idx + 1}",
            )
            self._art_stack.setCurrentIndex(0)
            return

        self._art_stack.setCurrentIndex(1)
        art = self.catalog.get_artifact(slot.item_id)
        q_hex = QUALITY_UI_HEX.get(slot.quality, c["text_primary"])
        self._art_title.setText(f"{art.name_ru if art else slot.item_id}  ·  ячейка #{idx + 1}")
        self._art_title.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {q_hex};")
        pix = self.icon_loader.get_pixmap(slot.item_id, 40)
        self._art_icon.setPixmap(pix or make_fallback_pixmap(40, q_hex))

        summary = self._prices_by_build.get(b.id)
        q = summary.quotes.get(idx) if summary is not None else None
        if q is not None:
            if q.min_buyout is not None:
                self._art_price_lbl.setText(f"Мин. выкуп: {fmt_rub(q.min_buyout)} ₽ (лотов: {q.lots_count})")
                self._art_price_lbl.setStyleSheet(f"font-size: 11px; color: {c['amber_soft']}; font-weight: 700;")
            elif q.fallback_any_upgrade_min is not None:
                self._art_price_lbl.setText(
                    f"Нет лотов +{slot.upgrade} (другие заточки от {fmt_rub(q.fallback_any_upgrade_min)} ₽)"
                )
                self._art_price_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_secondary']}; font-weight: 600;")
            else:
                self._art_price_lbl.setText("Нет активных лотов этого тира на аукционе")
                self._art_price_lbl.setStyleSheet(f"font-size: 11px; color: {c['red_soft']}; font-weight: 600;")
        else:
            self._art_price_lbl.setText("Цена на аукционе: нажмите «💰 Обновить цены»")
            self._art_price_lbl.setStyleSheet(f"font-size: 11px; color: {c['text_muted']};")

        self._updating_editor = True
        try:
            self._upg_spin.setValue(slot.upgrade)
            for lv, qb in self._upg_preset_btns.items():
                qb.setChecked(slot.upgrade == lv)
            self._pct_spin.setValue(slot.percent)
            self._rarity_name_lbl.setText(QUALITY_FULL_NAMES.get(slot.quality, ""))
            self._rarity_name_lbl.setStyleSheet(f"font-weight: 700; color: {q_hex};")
            for qlt, rb in self._rarity_btns.items():
                rb.setChecked(qlt == slot.quality)
        finally:
            self._updating_editor = False

        # Two-column artifact stats preview
        _clear_layout(self._art_stats_lay)

        if art is not None:
            cont = self.catalog.get_container(b.container_id)
            eff = cont.effectiveness if cont else 100.0
            prot = cont.inner_protection if cont else 0.0
            contrib = calculate_artifact_stats(slot, art, effectiveness_pct=eff, inner_protection_pct=prot)
            for k, v in contrib.items():
                m = get_stat_meta(k)
                is_good = (v >= 0 and m.higher_is_better) or (v <= 0 and not m.higher_is_better)
                v_col = c["green_soft"] if is_good else c["red_soft"]
                row_w = QWidget()
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(2, 2, 2, 2)
                nl = QLabel(m.name_ru)
                nl.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']};")
                vl = QLabel(_fmt_stat_val(v, m.unit, signed=True))
                vl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {v_col};")
                vl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                rl.addWidget(nl, 1)
                rl.addWidget(vl)
                self._art_stats_lay.addWidget(row_w)

        # Extra stats chips & non-repeating dropdown
        unlocked = slot.upgrade // 5
        active_extras = slot.extra_stats[:unlocked]
        self._ext_hdr.setText(f"Дополнительные свойства ({len(active_extras)}/{unlocked})")

        _clear_layout(self._extra_chips_lay)

        chosen_keys: set[str] = set()
        for es in active_extras:
            if not es.stat_key:
                continue
            chosen_keys.add(es.stat_key)
            m = get_stat_meta(es.stat_key)
            chip = QFrame()
            chip.setStyleSheet(
                f"QFrame {{ background-color: {c['bg_surface_alt']}; border: 1px solid {c['border_strong']}; border-radius: 7px; }}"
                f"QLabel {{ border: none; background: transparent; color: {c['text_primary']}; font-weight: 600; font-size: 11px; }}"
            )
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(8, 3, 5, 3)
            cl.setSpacing(5)
            cl.addWidget(QLabel(m.name_ru))
            rem = QPushButton("✕")
            rem.setFixedSize(16, 16)
            rem.setCursor(Qt.PointingHandCursor)
            rem.setToolTip(f"Удалить доп. свойство «{m.name_ru}»")
            rem.setStyleSheet(
                f"QPushButton {{ border: none; background: transparent; color: {c['red_soft']}; font-weight: 700; padding: 0; }}"
            )
            rem.clicked.connect(lambda _c=False, sk=es.stat_key: self._remove_extra_stat(sk))
            cl.addWidget(rem)
            self._extra_chips_lay.addWidget(chip)

        self._extra_chips_host.setVisible(bool(chosen_keys))

        self._updating_editor = True
        try:
            self._extra_add_cb.clear()
            if unlocked == 0:
                self._extra_add_cb.addItem("Откроется на +5, +10 и +15", "")
                self._extra_add_cb.setEnabled(False)
            elif len(chosen_keys) >= unlocked:
                self._extra_add_cb.addItem("Все доступные доп. свойства выбраны", "")
                self._extra_add_cb.setEnabled(False)
            elif art is not None:
                self._extra_add_cb.addItem("+ Добавить дополнительное свойство...", "")
                opts = get_artifact_extra_stat_options(art, slot.percent, slot.upgrade)
                avail = [o for o in opts if o.stat_key not in chosen_keys]
                for opt in avail:
                    self._extra_add_cb.addItem(
                        f"{opt.name_ru}   ({_fmt_stat_val(opt.value, opt.unit, signed=True)})",
                        opt.stat_key,
                    )
                self._extra_add_cb.setEnabled(bool(avail))
            else:
                self._extra_add_cb.setEnabled(False)
        finally:
            self._updating_editor = False

    def _refresh_buffs_chips(self) -> None:
        c = UI_COLORS
        _clear_layout(self._buff_chips_lay)

        b = self.current_build
        has_buffs = False
        for bid in list(b.buff_ids):
            bf = self.catalog.get_buff(bid)
            if bf is None:
                continue
            has_buffs = True
            chip = QFrame()
            chip.setStyleSheet(
                f"QFrame {{ background-color: {c['blue_bg']}; border: 1px solid {c['blue_border']}; border-radius: 8px; }}"
                f"QLabel {{ border: none; background: transparent; color: {c['text_primary']}; font-weight: 600; font-size: 11px; }}"
            )
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(7, 4, 5, 4)
            cl.setSpacing(6)
            ic = QLabel()
            ic.setFixedSize(20, 20)
            pix = self.icon_loader.get_pixmap(bf.item_id, 20)
            ic.setPixmap(pix or make_fallback_pixmap(20, _item_color_hex("medicine", bf.color)))
            cl.addWidget(ic)
            lbl = QLabel(bf.name_ru)
            stat_tip = "\n".join(
                f"• {get_stat_meta(k).name_ru}: {_fmt_stat_val(v, get_stat_meta(k).unit, signed=True)}"
                for k, v in bf.stats.items()
            )
            chip.setToolTip(format_rich_tooltip(bf.name_ru, stat_tip))
            cl.addWidget(lbl)
            rem = QPushButton("✕")
            rem.setFixedSize(18, 18)
            rem.setCursor(Qt.PointingHandCursor)
            rem.setToolTip(f"Убрать усиление «{bf.name_ru}»")
            rem.setStyleSheet(
                f"QPushButton {{ border: none; background: transparent; color: {c['red_soft']}; font-weight: 700; padding: 0; }}"
            )
            rem.clicked.connect(lambda _c=False, id_rem=bf.item_id: self._remove_buff(id_rem))
            cl.addWidget(rem)
            self._buff_chips_lay.addWidget(chip)

        self._buffs_empty_lbl.setVisible(not has_buffs)
        self._buff_chips_host.setVisible(has_buffs)
        self._clr_buffs_btn.setEnabled(has_buffs)

    def _refresh_price_panel(self) -> None:
        c = UI_COLORS
        b = self.current_build
        summary = self._prices_by_build.get(b.id)
        _clear_layout(self._price_breakdown_lay)

        if summary is None:
            self._top_price_lbl.setText("Цена сборки: —")
            self._total_price_big.setText("—")
            self._price_sub_lbl.setText("Нажмите «💰 Обновить цены», чтобы узнать минимальный выкуп всех артефактов.")
            return

        total_txt = f"{fmt_rub(summary.total_buyout)} ₽" if summary.priced_count > 0 else "0 ₽"
        self._top_price_lbl.setText(f"Цена сборки: {total_txt}")
        self._total_price_big.setText(total_txt)
        if summary.missing_slots:
            self._price_sub_lbl.setText(
                f"Оценено: {summary.priced_count} из {summary.total_artifacts} артефактов "
                f"(нет активных лотов для {len(summary.missing_slots)} яч.)"
            )
        else:
            self._price_sub_lbl.setText(
                f"Оценено: {summary.priced_count} из {summary.total_artifacts} артефактов ({self.config.region.upper()})"
            )

        for idx, quote in sorted(summary.quotes.items()):
            art = self.catalog.get_artifact(quote.item_id)
            name = art.name_ru if art else quote.item_id
            price_part = f"{fmt_rub(quote.min_buyout)} ₽" if quote.min_buyout is not None else "нет лотов"
            row_btn = QPushButton(
                f"#{idx + 1}  {name} ({QUALITY_FULL_NAMES.get(quote.tier[0], '')} +{quote.tier[1]})  —  {price_part}"
            )
            row_btn.setCursor(Qt.PointingHandCursor)
            row_btn.setToolTip("Нажмите, чтобы открыть этот артефакт во вкладке «Рынок и история»")
            row_btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background-color: {c['bg_input']}; border: 1px solid {c['border']}; "
                f"border-radius: 7px; padding: 6px 10px; font-size: 11px; color: {c['text_primary']}; }}"
                f"QPushButton:hover {{ background-color: {c['bg_hover']}; border-color: {c['border_strong']}; }}"
            )
            row_btn.clicked.connect(
                lambda _c=False, iid=quote.item_id, t=quote.tier: self.on_open_in_market(iid, t)
            )
            self._price_breakdown_lay.addWidget(row_btn)

    def _refresh_stats_panel(self) -> None:
        c = UI_COLORS
        _clear_layout(self._stats_lay)

        res = calculate_build_stats(self.current_build, self.catalog)

        # Update quick-glance KPI strip
        self._sum_ehp_val.setText(f"{res.ehp:.1f}")
        spd_col = c["green_soft"] if res.move_speed >= 100.0 else c["red_soft"]
        self._sum_spd_val.setText(f"{res.move_speed:.1f}%")
        self._sum_spd_val.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {spd_col}; border: none;")

        inf_keys = [
            k
            for k in (
                "psycho_accumulation",
                "thermal_accumulation",
                "radiation_accumulation",
                "biological_accumulation",
                "frost_accumulation",
            )
            if abs(res.stats.get(k, 0.0)) > 1e-4
        ]
        over_limit = [k for k in inf_keys if res.stats.get(k, 0.0) > NATURAL_WITHDRAWAL.get(k, 0.0) + 1e-6]
        if over_limit:
            self._sum_safe_val.setText(f"⚠ +{len(over_limit)} опасно")
            self._sum_safe_val.setStyleSheet(f"font-size: 13px; font-weight: 800; color: {c['red_soft']}; border: none;")
        else:
            self._sum_safe_val.setText("✅ Безопасно")
            self._sum_safe_val.setStyleSheet(f"font-size: 13px; font-weight: 800; color: {c['green_soft']}; border: none;")

        row_counter = [0]

        def _add_group_hdr(title: str) -> None:
            row_counter[0] = 0
            lbl = QLabel(title)
            lbl.setStyleSheet(
                f"font-size: 10px; font-weight: 800; color: {c['text_muted']}; "
                "letter-spacing: 0.8px; margin-top: 8px; padding-bottom: 2px;"
            )
            self._stats_lay.addWidget(lbl)

        def _add_row(name: str, val_str: str, color: str = "", tooltip: str = "") -> None:
            val_col = color or c["text_primary"]
            w = QFrame()
            bg = c["bg_input"] if row_counter[0] % 2 == 1 else "transparent"
            row_counter[0] += 1
            w.setStyleSheet(f"QFrame {{ background-color: {bg}; border-radius: 5px; border: none; }}")
            if tooltip:
                w.setToolTip(tooltip)
            rl = QHBoxLayout(w)
            rl.setContentsMargins(7, 3, 7, 3)
            nl = QLabel(name)
            nl.setStyleSheet(f"font-size: 12px; color: {c['text_secondary']};")
            vl = QLabel(val_str)
            vl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {val_col};")
            vl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            rl.addWidget(nl, 1)
            rl.addWidget(vl)
            self._stats_lay.addWidget(w)

        _add_group_hdr("ВЫЖИВАЕМОСТЬ")
        _add_row(
            "Приведённое здоровье (EHP)",
            f"{res.ehp:.2f}",
            c["amber_soft"],
            "Эффективное здоровье с учётом брони и живучести.",
        )
        _add_row(
            "Лечение в секунду",
            f"{res.heal_per_sec:.2f}%",
            c["amber_soft"],
            "Суммарная скорость восстановления здоровья в секунду.",
        )
        _add_row("Общая стойкость", f"{res.stopping_protection:.2f}%", c["amber_soft"])
        surv_keys = (
            "bleeding_accumulation",
            "periodic_healing",
            "health_bonus",
            "heal_efficiency",
            "regeneration_bonus",
        )
        for k in surv_keys:
            val = res.stats.get(k, 0.0)
            if abs(val) > 1e-4:
                m = get_stat_meta(k)
                is_good = (val >= 0 and m.higher_is_better) or (val <= 0 and not m.higher_is_better)
                _add_row(m.name_ru, _fmt_stat_val(val, m.unit), c["green_soft"] if is_good else c["red_soft"])

        _add_group_hdr("ПОДВИЖНОСТЬ")
        _add_row("Скорость передвижения", f"{res.move_speed:.2f}%", spd_col)
        for k in ("sprint_speed_modifier", "stamina_bonus", "stamina_regeneration_bonus", "max_weight_bonus"):
            val = res.stats.get(k, 0.0)
            if abs(val) > 1e-4:
                m = get_stat_meta(k)
                _add_row(m.name_ru, _fmt_stat_val(val, m.unit), c["green_soft"] if val >= 0 else c["red_soft"])

        prot_order = (
            "bullet_dmg_factor",
            "tear_dmg_factor",
            "stopping_protection",
            "explosion_dmg_factor",
            "burn_dmg_factor",
            "electra_dmg_factor",
            "chemical_burn_dmg_factor",
            "radiation_protection",
            "thermal_protection",
            "biological_protection",
            "psycho_protection",
            "bleeding_protection",
        )
        shown_prot = [k for k in prot_order if abs(res.stats.get(k, 0.0)) > 1e-4]
        if shown_prot:
            _add_group_hdr("ЗАЩИТА")
            for k in shown_prot:
                m = get_stat_meta(k)
                val = res.stats[k]
                _add_row(m.name_ru, _fmt_stat_val(val, m.unit), c["green_soft"] if val >= 0 else c["red_soft"])

        if inf_keys:
            _add_group_hdr("НАКОПЛЕНИЕ ЗАРАЖЕНИЙ")
            for k in inf_keys:
                val = res.stats[k]
                m = get_stat_meta(k)
                wdr = NATURAL_WITHDRAWAL.get(k, 0.0)
                is_bad = val > wdr + 1e-6
                col = c["red_soft"] if is_bad else c["green_soft"]
                tip = (
                    f"Порог естественного вывода: {wdr:.2f}. "
                    + ("Превышен — сборка будет накапливать заражение!" if is_bad else "В пределах нормы — выводится само.")
                )
                _add_row(m.name_ru, _fmt_stat_val(val, "") + (" ⚠" if is_bad else ""), col, tip)

        handled = set(surv_keys) | set(prot_order) | set(inf_keys) | {
            "speed_modifier",
            "sprint_speed_modifier",
            "stamina_bonus",
            "stamina_regeneration_bonus",
            "max_weight_bonus",
        }
        other_keys = [k for k, v in sorted(res.stats.items()) if abs(v) > 1e-4 and k not in handled]
        if other_keys:
            _add_group_hdr("ДРУГОЕ")
            for k in other_keys:
                m = get_stat_meta(k, res.stat_names_ru.get(k, k))
                _add_row(m.name_ru, _fmt_stat_val(res.stats[k], m.unit), c["green_soft"])

    # ---------------- Interactions ----------------

    def _select_slot(self, idx: int) -> None:
        self._selected_slot_idx = idx
        self._refresh_container_and_slots()
        self._refresh_artifact_editor()

    def _clear_slot(self, idx: int) -> None:
        b = self.current_build
        if 0 <= idx < len(b.slots):
            b.slots[idx] = None
            self._prices_by_build.pop(b.id, None)
            self._save_builds()
            self._refresh_all()

    def _pick_artifact_for_slot(self, idx: int) -> None:
        dlg = ItemPickerDialog("Выбор артефакта", "artefact", self.catalog, self.icon_loader, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_id:
            b = self.current_build
            while len(b.slots) <= idx:
                b.slots.append(None)
            b.slots[idx] = ArtifactSlot(item_id=dlg.selected_id, quality=0, percent=100.0, upgrade=0)
            self._selected_slot_idx = idx
            self._prices_by_build.pop(b.id, None)
            self._save_builds()
            self._refresh_all()

    def _pick_container(self) -> None:
        dlg = ItemPickerDialog("Выбор контейнера", "container", self.catalog, self.icon_loader, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_id:
            b = self.current_build
            b.container_id = dlg.selected_id
            cont = self.catalog.get_container(dlg.selected_id)
            if cont is not None:
                while len(b.slots) < cont.capacity:
                    b.slots.append(None)
                if self._selected_slot_idx >= cont.capacity:
                    self._selected_slot_idx = 0
            self._prices_by_build.pop(b.id, None)
            self._save_builds()
            self._refresh_all()

    def _clear_container(self) -> None:
        b = self.current_build
        b.container_id = None
        self._prices_by_build.pop(b.id, None)
        self._save_builds()
        self._refresh_all()

    def _pick_armor(self) -> None:
        dlg = ItemPickerDialog("Выбор брони", "armor", self.catalog, self.icon_loader, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_id:
            self.current_build.armor_id = dlg.selected_id
            self._save_builds()
            self._refresh_all()

    def _clear_armor(self) -> None:
        self.current_build.armor_id = None
        self._save_builds()
        self._refresh_all()

    def _on_armor_upgrade_changed(self, val: int) -> None:
        if self._updating_editor:
            return
        self.current_build.armor_upgrade = int(val)
        self._save_builds()
        self._refresh_armor_card()
        self._refresh_stats_panel()

    def _current_slot(self) -> ArtifactSlot | None:
        b = self.current_build
        if 0 <= self._selected_slot_idx < len(b.slots):
            return b.slots[self._selected_slot_idx]
        return None

    def _set_quality_preset(self, qlt: int, pct: float) -> None:
        slot = self._current_slot()
        if slot is None:
            return
        slot.quality = int(qlt)
        slot.percent = float(pct)
        self._prices_by_build.pop(self.current_build.id, None)
        self._save_builds()
        self._refresh_container_and_slots()
        self._refresh_artifact_editor()
        self._refresh_price_panel()
        self._refresh_stats_panel()

    def _on_rarity_btn_clicked(self, qlt: int) -> None:
        if self._updating_editor:
            return
        slot = self._current_slot()
        if slot is None:
            return
        slot.quality = int(qlt)
        slot.percent = clamp_percent_to_quality(slot.percent, slot.quality)
        self._prices_by_build.pop(self.current_build.id, None)
        self._save_builds()
        self._refresh_container_and_slots()
        self._refresh_artifact_editor()
        self._refresh_price_panel()
        self._refresh_stats_panel()

    def _on_percent_spin_changed(self, val: float) -> None:
        if self._updating_editor:
            return
        slot = self._current_slot()
        if slot is None:
            return
        slot.percent = float(val)
        slot.quality = quality_for_percent(slot.percent)
        self._prices_by_build.pop(self.current_build.id, None)
        self._save_builds()
        self._refresh_artifact_editor()
        self._refresh_stats_panel()
        self._refresh_price_panel()

    def _on_upgrade_changed(self, val: int) -> None:
        if self._updating_editor:
            return
        slot = self._current_slot()
        if slot is None:
            return
        slot.upgrade = int(val)
        max_ext = slot.upgrade // 5
        if len(slot.extra_stats) > max_ext:
            slot.extra_stats = slot.extra_stats[:max_ext]
        if slot.upgrade == 15:
            art = self.catalog.get_artifact(slot.item_id)
            if art is not None:
                existing = {e.stat_key for e in slot.extra_stats if e.stat_key}
                for opt in get_artifact_extra_stat_options(art, slot.percent, 15):
                    if len(slot.extra_stats) >= 3:
                        break
                    if opt.stat_key not in existing:
                        slot.extra_stats.append(ExtraStatBonus(stat_key=opt.stat_key, value=0.0))
                        existing.add(opt.stat_key)
        self._prices_by_build.pop(self.current_build.id, None)
        self._save_builds()
        self._refresh_all()

    def _on_extra_add_selected(self, idx: int) -> None:
        if self._updating_editor or idx <= 0:
            return
        slot = self._current_slot()
        if slot is None:
            return
        sk = self._extra_add_cb.itemData(idx) or ""
        if not sk:
            return
        max_ext = slot.upgrade // 5
        if len(slot.extra_stats) >= max_ext:
            return
        if any(e.stat_key == sk for e in slot.extra_stats):
            return
        slot.extra_stats.append(ExtraStatBonus(stat_key=sk, value=0.0))
        self._save_builds()
        self._refresh_artifact_editor()
        self._refresh_stats_panel()

    def _remove_extra_stat(self, stat_key: str) -> None:
        slot = self._current_slot()
        if slot is None:
            return
        slot.extra_stats = [e for e in slot.extra_stats if e.stat_key != stat_key]
        self._save_builds()
        self._refresh_artifact_editor()
        self._refresh_stats_panel()

    def _open_buff_picker(self) -> None:
        dlg = BuffPickerDialog(self.catalog, self.icon_loader, self.current_build.buff_ids, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.current_build.buff_ids = list(dlg.selected_buff_ids)
            self._save_builds()
            self._refresh_buffs_chips()
            self._refresh_stats_panel()

    def _remove_buff(self, buff_id: str) -> None:
        b = self.current_build
        if buff_id in b.buff_ids:
            b.buff_ids.remove(buff_id)
            self._save_builds()
            self._refresh_buffs_chips()
            self._refresh_stats_panel()

    def _clear_buffs(self) -> None:
        self.current_build.buff_ids.clear()
        self._save_builds()
        self._refresh_buffs_chips()
        self._refresh_stats_panel()

    def _open_selected_in_market(self) -> None:
        slot = self._current_slot()
        if slot is None:
            return
        self.on_open_in_market(slot.item_id, (slot.quality, slot.upgrade))

    def _open_compare_dialog(self) -> None:
        self._compare_dlg = BuildCompareDialog(
            self._builds,
            self.catalog,
            self._prices_by_build,
            on_request_prices=self._fetch_prices_for_build,
            initial_a_idx=self._current_build_idx,
            parent=self,
        )
        self._compare_dlg.exec()
        self._compare_dlg = None

    # ---------------- Live Auction Pricing ----------------

    def _fetch_prices_for_build(self, build: BuildConfig) -> None:
        if self.config.mode == "prod" and not self.on_ensure_credentials():
            return
        gen = self._prices_gen
        build_snapshot = BuildConfig.from_dict(build.to_dict())
        region = self.config.region
        self._inflight_price_fetches += 1
        self._fetch_prices_btn.setEnabled(False)
        self._fetch_prices_btn.setText("⏳ Загрузка цен...")
        self.on_status(f"Загрузка цен аукциона для сборки «{build_snapshot.name}»...")

        def _worker() -> None:
            try:
                summary = fetch_build_artifact_prices(
                    build_snapshot,
                    self.catalog,
                    self.api,
                    region,
                    stop_event=self._stop_event,
                )
                try:
                    self._prices_ready_sig.emit(gen, build_snapshot.id, summary)
                except RuntimeError:
                    pass
            except Exception as exc:
                try:
                    self._prices_error_sig.emit(gen, build_snapshot.id, str(exc))
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, name="BuildPriceFetch", daemon=True).start()

    def _on_prices_ready(self, gen: int, build_id: str, summary_obj: object) -> None:
        if gen != self._prices_gen:
            return
        self._inflight_price_fetches = max(0, self._inflight_price_fetches - 1)
        if self._inflight_price_fetches == 0:
            self._fetch_prices_btn.setEnabled(True)
            self._fetch_prices_btn.setText("💰 Обновить цены")
        if isinstance(summary_obj, BuildPriceSummary):
            self._prices_by_build[build_id] = summary_obj
            msg = (
                f"Цены сборки обновлены: {fmt_rub(summary_obj.total_buyout)} ₽ "
                f"({summary_obj.priced_count}/{summary_obj.total_artifacts} арт.)"
            )
            self.on_status(msg)
            show_toast(self, msg, kind="success")
        self._refresh_container_and_slots()
        self._refresh_artifact_editor()
        self._refresh_price_panel()
        fade_in_widget(self._total_price_big, duration_ms=UI_ANIM_MS["fast"], start_opacity=0.65)
        if self._compare_dlg is not None and self._compare_dlg.isVisible():
            self._compare_dlg.refresh()

    def _on_prices_error(self, gen: int, _build_id: str, err: str) -> None:
        if gen != self._prices_gen:
            return
        self._inflight_price_fetches = max(0, self._inflight_price_fetches - 1)
        if self._inflight_price_fetches == 0:
            self._fetch_prices_btn.setEnabled(True)
            self._fetch_prices_btn.setText("💰 Обновить цены")
        self.on_status(f"Ошибка загрузки цен сборки: {err}")
        show_toast(self, f"Ошибка загрузки цен: {err}", kind="error")
