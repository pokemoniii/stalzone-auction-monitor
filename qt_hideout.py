"""PySide6 7th Tab: Hideout Craft Profit Monitor (🛠 Убежище)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Callable

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from analyzer import DiskCache
from api_client import StalzoneApiClient
from catalog import ItemCatalog
from hideout_engine import (
    BENCH_ICONS,
    BENCH_ORDER,
    BENCH_RU,
    BUY_BASIS_MODES,
    SELL_BASIS_MODES,
    WATCH_INTERVAL_OPTIONS,
    HideoutCatalog,
    HideoutPrefs,
    HideoutRecipe,
    IngredientEval,
    ItemMarketSnapshot,
    RecipeEvaluation,
    evaluate_all_recipes,
    fetch_hideout_market_data,
    format_shopping_list,
    load_hideout_catalog,
    load_hideout_prefs,
    save_hideout_prefs,
)
from icon_loader import ItemIconLoader, make_fallback_pixmap
from monitor import MonitorConfig
from qt_market import FlowLayout
from ui_helpers import (
    UI_COLORS,
    MetricPill,
    StatusPulseDot,
    fmt_rub,
    format_rich_tooltip,
    show_toast,
)


_SORT_ROLE = Qt.UserRole + 10
_ID_ROLE = Qt.UserRole + 11


class _NumericTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts by numeric _SORT_ROLE instead of display string."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        a = self.data(_SORT_ROLE)
        b = other.data(_SORT_ROLE)
        if a is not None and b is not None:
            try:
                return float(a) < float(b)
            except (TypeError, ValueError):
                pass
        return super().__lt__(other)


def _build_hideout_qss() -> str:
    c = UI_COLORS
    return f"""
QWidget#hideoutRoot {{
    background-color: {c["bg_app"]};
    color: {c["text_primary"]};
    font-family: 'Segoe UI', system-ui, sans-serif;
    font-size: 13px;
}}
QFrame#hideoutTopBar, QFrame#hideoutFilterBar, QFrame#hideoutKpiBar, QFrame#hideoutDetailPanel {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}
QFrame#hideoutStatCard {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 8px;
}}
QPushButton#benchPill {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_secondary"]};
    border: 1px solid {c["border"]};
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#benchPill:hover {{
    background-color: {c["bg_hover"]};
    color: {c["text_primary"]};
}}
QPushButton#benchPill:checked {{
    background-color: {c["copper_bg"]};
    color: {c["copper_soft"]};
    border-color: {c["copper_border"]};
}}
QPushButton#hideoutScanBtn {{
    background-color: {c["copper_bg"]};
    color: {c["copper_soft"]};
    border: 1px solid {c["copper_border"]};
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#hideoutScanBtn:hover {{
    background-color: rgba(217, 119, 6, 0.28);
}}
QPushButton#hideoutScanBtn[running="true"] {{
    background-color: rgba(239, 68, 68, 0.18);
    color: #fca5a5;
    border-color: rgba(239, 68, 68, 0.45);
}}
QPushButton#hideoutWatchBtn {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_secondary"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    padding: 6px 11px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#hideoutWatchBtn:checked {{
    background-color: rgba(34, 197, 94, 0.16);
    color: #86efac;
    border-color: rgba(34, 197, 94, 0.45);
}}
QPushButton#hideoutSmallBtn {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#hideoutSmallBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
}}
QTableWidget#hideoutTable, QTableWidget#hideoutIngTable {{
    background-color: {c["bg_surface"]};
    alternate-background-color: rgba(255, 255, 255, 0.02);
    border: 1px solid {c["border"]};
    border-radius: 10px;
    gridline-color: {c["border_subtle"]};
    selection-background-color: rgba(217, 119, 6, 0.22);
    selection-color: {c["text_primary"]};
    outline: none;
}}
QTableWidget#hideoutTable::item, QTableWidget#hideoutIngTable::item {{
    padding: 4px 6px;
}}
QHeaderView::section {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_secondary"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    padding: 6px 8px;
    font-size: 11px;
    font-weight: 700;
}}
"""


class QtHideoutCraftPage(QWidget):
    """Hideout craft profitability monitor: tracks ingredients, crafted items, and live ROI."""

    _fetch_progress = Signal(int, int, str)
    _fetch_finished = Signal(dict, bool, str)  # snapshots, is_error, status_msg
    _recipes_reloaded = Signal(object, str)

    def __init__(
        self,
        *,
        config: MonitorConfig,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        monitor: object | None,
        icon_loader: ItemIconLoader,
        data_dir: Path,
        on_status: Callable[[str], None],
        on_ensure_credentials: Callable[[], bool],
        on_open_in_market: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("hideoutRoot")
        self.config = config
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.monitor = monitor
        self.icon_loader = icon_loader
        self.data_dir = data_dir
        self._on_status = on_status
        self._on_ensure_credentials = on_ensure_credentials
        self._on_open_in_market = on_open_in_market

        self._prefs_path = data_dir / "hideout_prefs.json"
        self.prefs: HideoutPrefs = load_hideout_prefs(self._prefs_path)
        self.hideout_catalog: HideoutCatalog = load_hideout_catalog(data_dir, catalog)

        self._snapshots: dict[str, ItemMarketSnapshot] = {}
        self._evaluations: dict[str, RecipeEvaluation] = {}
        self._selected_recipe_id: str | None = None
        self._active_bench: str = "all"
        self._is_active: bool = False
        self._last_scan_ts: float = 0.0

        self._fetching: bool = False
        self._stop_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        self._icon_cache: dict[str, QIcon] = {}

        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._on_watch_tick)

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(140)
        self._search_debounce.timeout.connect(self._render_table)

        self._fetch_progress.connect(self._on_fetch_progress)
        self._fetch_finished.connect(self._on_fetch_finished)
        self._recipes_reloaded.connect(self._on_recipes_reloaded)

        self._icon_refresh_timer = QTimer(self)
        self._icon_refresh_timer.setSingleShot(True)
        self._icon_refresh_timer.setInterval(120)
        self._icon_refresh_timer.timeout.connect(self._on_icons_batch_ready)
        self._pending_icon_ids: set[str] = set()
        if hasattr(self.icon_loader, "icon_ready"):
            self.icon_loader.icon_ready.connect(self._on_icon_ready)

        self.setStyleSheet(_build_hideout_qss())
        self._build_ui()
        self._sync_ui_from_prefs()
        self._recalculate_and_render()

    # ── UI Construction ──────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 8)
        root.setSpacing(8)

        # 1. Top bar: Benches + Category + Scan + Auto-Watch + Reload recipes
        top = QFrame()
        top.setObjectName("hideoutTopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(10, 8, 10, 8)
        tl.setSpacing(8)

        self._bench_btns: dict[str, QPushButton] = {}
        all_btn = self._make_bench_btn("all", "Все станки", checked=True)
        tl.addWidget(all_btn)
        for bkey in BENCH_ORDER:
            btn = self._make_bench_btn(bkey, f"{BENCH_ICONS.get(bkey, '')} {BENCH_RU[bkey]}")
            tl.addWidget(btn)

        self._cat_combo = QComboBox()
        self._cat_combo.setMinimumWidth(165)
        self._cat_combo.addItem("Все категории", "")
        for cat_ru in self.hideout_catalog.categories_ru:
            self._cat_combo.addItem(cat_ru, cat_ru)
        self._cat_combo.currentIndexChanged.connect(lambda _i: self._render_table())
        tl.addWidget(self._cat_combo)

        tl.addStretch(1)

        self._watch_dot = StatusPulseDot(size=8)
        self._watch_dot.setToolTip("Индикатор авто-слежения за ценами убежища")
        tl.addWidget(self._watch_dot)

        self._watch_btn = QPushButton("👁 Следить")
        self._watch_btn.setObjectName("hideoutWatchBtn")
        self._watch_btn.setCheckable(True)
        self._watch_btn.setCursor(Qt.PointingHandCursor)
        self._watch_btn.setToolTip(
            format_rich_tooltip(
                "Авто-слежение за ценами",
                "Периодически обновляет цены ингредиентов и готовых крафтов в текущем фильтре (или только избранных).",
            )
        )
        self._watch_btn.toggled.connect(self._on_watch_toggled)
        tl.addWidget(self._watch_btn)

        self._watch_int_combo = QComboBox()
        self._watch_int_combo.setFixedWidth(82)
        for sec, lbl in WATCH_INTERVAL_OPTIONS:
            self._watch_int_combo.addItem(lbl, sec)
        self._watch_int_combo.currentIndexChanged.connect(self._on_watch_interval_changed)
        tl.addWidget(self._watch_int_combo)

        self._scan_btn = QPushButton("🔄 Сканировать цены")
        self._scan_btn.setObjectName("hideoutScanBtn")
        self._scan_btn.setProperty("running", "false")
        self._scan_btn.setCursor(Qt.PointingHandCursor)
        self._scan_btn.setToolTip(
            format_rich_tooltip(
                "Сканировать цены ингредиентов и крафтов",
                "Загружает актуальные лоты и историю продаж с аукциона для всех рецептов в текущем фильтре.",
                "Выберите категорию или «★ Избранные», чтобы обновлять цены за пару секунд.",
            )
        )
        self._scan_btn.clicked.connect(self._on_scan_clicked)
        tl.addWidget(self._scan_btn)

        self._reload_db_btn = QPushButton("↻")
        self._reload_db_btn.setObjectName("hideoutSmallBtn")
        self._reload_db_btn.setFixedWidth(32)
        self._reload_db_btn.setCursor(Qt.PointingHandCursor)
        self._reload_db_btn.setToolTip(
            format_rich_tooltip("Обновить базу рецептов", "Скачать свежий hideout_recipes.json из базы EXBO-Studio.")
        )
        self._reload_db_btn.clicked.connect(self._on_reload_recipes_clicked)
        tl.addWidget(self._reload_db_btn)

        root.addWidget(top)

        # 2. Filter & Pricing Controls Bar (FlowLayout so it adapts cleanly to narrow windows)
        fbar = QFrame()
        fbar.setObjectName("hideoutFilterBar")
        fl = FlowLayout(fbar, margin=8, h_spacing=10, v_spacing=6)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("🔍 Поиск крафта или ингредиента...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMinimumWidth(210)
        self._search_edit.setMaximumWidth(280)
        self._search_edit.textChanged.connect(lambda _t: self._search_debounce.start())
        fl.addWidget(self._search_edit)

        self._chk_only_profit = QCheckBox("Только в плюс")
        self._chk_only_profit.toggled.connect(self._on_pref_changed)
        fl.addWidget(self._chk_only_profit)

        self._chk_only_tradable = QCheckBox("Только продаваемые")
        self._chk_only_tradable.toggled.connect(self._on_pref_changed)
        fl.addWidget(self._chk_only_tradable)

        self._chk_only_fav = QCheckBox("★ Избранные")
        self._chk_only_fav.toggled.connect(lambda _c: self._render_table())
        fl.addWidget(self._chk_only_fav)

        self._chk_recursive = QCheckBox("Крафт заготовок")
        self._chk_recursive.setToolTip(
            format_rich_tooltip(
                "Учитывать крафт промежуточных заготовок",
                "Если ингредиент сам крафтится в убежище дешевле, чем стоит на аукционе — считать его по себестоимости крафта.",
            )
        )
        self._chk_recursive.toggled.connect(self._on_eval_param_changed)
        fl.addWidget(self._chk_recursive)

        fl.addWidget(self._make_labeled_control("Продажа:", self._build_sell_basis_combo()))
        fl.addWidget(self._make_labeled_control("Закупка:", self._build_buy_basis_combo()))
        fl.addWidget(self._make_labeled_control("Мин. 24ч:", self._build_min_sales_spin()))
        fl.addWidget(self._make_labeled_control("1к⚡ ₽:", self._build_energy_spin()))
        fl.addWidget(self._make_labeled_control("Партия ×:", self._build_batch_spin()))

        root.addWidget(fbar)

        # 3. KPI Summary Bar
        kpi = QFrame()
        kpi.setObjectName("hideoutKpiBar")
        kl = QHBoxLayout(kpi)
        kl.setContentsMargins(10, 6, 10, 6)
        kl.setSpacing(10)

        self._pill_total = MetricPill("Рецептов", "0", accent=UI_COLORS["text_primary"])
        kl.addWidget(self._pill_total)

        self._pill_profit_cnt = MetricPill("В плюсе", "0", accent=UI_COLORS["green_soft"])
        kl.addWidget(self._pill_profit_cnt)

        self._pill_best_profit = MetricPill("Макс. прибыль", "—", accent=UI_COLORS["green_soft"])
        kl.addWidget(self._pill_best_profit)

        self._pill_best_roi = MetricPill("Макс. ROI", "—", accent=UI_COLORS["copper_soft"])
        kl.addWidget(self._pill_best_roi)

        self._pill_best_energy = MetricPill("Топ ₽/1к⚡", "—", accent="#60a5fa")
        kl.addWidget(self._pill_best_energy)

        kl.addStretch(1)

        self._scan_info_lbl = QLabel("Нажмите «Сканировать цены» для расчёта выгоды")
        self._scan_info_lbl.setStyleSheet(
            f"color: {UI_COLORS['text_muted']}; font-size: 11px; background: transparent;"
        )
        kl.addWidget(self._scan_info_lbl)

        root.addWidget(kpi)

        # 4. Main Horizontal Splitter: Recipes Table (left) + Detail Inspector (right)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(6)

        # Left: Recipes table
        self._table = QTableWidget(0, 10)
        self._table.setObjectName("hideoutTable")
        self._table.setHorizontalHeaderLabels([
            "★",
            "Крафт",
            "Категория",
            "Себестоимость",
            "Продажа (чист.)",
            "Прибыль",
            "ROI %",
            "₽ / 1к⚡",
            "24ч",
            "Вердикт",
        ])
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(34)
        self._table.setIconSize(QSize(24, 24))
        self._table.setSortingEnabled(True)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_table_context_menu)
        self._table.cellClicked.connect(self._on_table_cell_clicked)
        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self._table.setColumnWidth(0, 32)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(8, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(9, QHeaderView.ResizeToContents)
        self._table.sortByColumn(5, Qt.DescendingOrder)

        splitter.addWidget(self._table)

        # Right: Recipe Inspector / Shopping List
        detail = self._build_detail_panel()
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 13)
        splitter.setStretchFactor(1, 8)
        splitter.setSizes([760, 440])

        root.addWidget(splitter, 1)

    def _make_bench_btn(self, bkey: str, text: str, *, checked: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("benchPill")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(lambda _c=False, k=bkey: self._select_bench(k))
        self._bench_btns[bkey] = btn
        return btn

    def _make_labeled_control(self, label_text: str, widget: QWidget) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lbl = QLabel(label_text)
        lbl.setStyleSheet(f"color: {UI_COLORS['text_secondary']}; font-size: 12px; background: transparent;")
        lay.addWidget(lbl)
        lay.addWidget(widget)
        return box

    def _build_sell_basis_combo(self) -> QComboBox:
        self._sell_combo = QComboBox()
        for key, lbl in SELL_BASIS_MODES:
            self._sell_combo.addItem(lbl, key)
        self._sell_combo.currentIndexChanged.connect(self._on_eval_param_changed)
        return self._sell_combo

    def _build_buy_basis_combo(self) -> QComboBox:
        self._buy_combo = QComboBox()
        for key, lbl in BUY_BASIS_MODES:
            self._buy_combo.addItem(lbl, key)
        self._buy_combo.currentIndexChanged.connect(self._on_eval_param_changed)
        return self._buy_combo

    def _build_min_sales_spin(self) -> QSpinBox:
        self._min_sales_spin = QSpinBox()
        self._min_sales_spin.setRange(0, 500)
        self._min_sales_spin.setFixedWidth(58)
        self._min_sales_spin.valueChanged.connect(self._on_pref_changed)
        return self._min_sales_spin

    def _build_energy_spin(self) -> QSpinBox:
        self._energy_spin = QSpinBox()
        self._energy_spin.setRange(0, 500_000)
        self._energy_spin.setSingleStep(100)
        self._energy_spin.setFixedWidth(82)
        self._energy_spin.setToolTip("Стоимость 1000 ед. энергии генератора (0 = не учитывать)")
        self._energy_spin.valueChanged.connect(self._on_eval_param_changed)
        return self._energy_spin

    def _build_batch_spin(self) -> QSpinBox:
        self._batch_spin = QSpinBox()
        self._batch_spin.setRange(1, 100)
        self._batch_spin.setValue(1)
        self._batch_spin.setFixedWidth(56)
        self._batch_spin.setToolTip("Количество крафтов в партии (учитывается при расчёте выкупа стакана!)")
        self._batch_spin.valueChanged.connect(self._on_eval_param_changed)
        return self._batch_spin

    def _build_detail_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("hideoutDetailPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        # Header row
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._det_icon = QLabel()
        self._det_icon.setFixedSize(36, 36)
        self._det_icon.setAlignment(Qt.AlignCenter)
        hdr.addWidget(self._det_icon)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self._det_title = QLabel("Выберите рецепт в таблице")
        self._det_title.setWordWrap(True)
        self._det_title.setStyleSheet(
            f"font-size: 14px; font-weight: 800; color: {UI_COLORS['text_primary']}; background: transparent;"
        )
        title_col.addWidget(self._det_title)

        self._det_meta = QLabel("Здесь появится раскладка ингредиентов и расчёт выгоды")
        self._det_meta.setWordWrap(True)
        self._det_meta.setStyleSheet(
            f"font-size: 11px; color: {UI_COLORS['text_muted']}; background: transparent;"
        )
        title_col.addWidget(self._det_meta)
        hdr.addLayout(title_col, 1)
        lay.addLayout(hdr)

        # Quick action buttons
        act = QHBoxLayout()
        act.setSpacing(6)
        self._det_refresh_btn = QPushButton("🔄 Обновить рецепт")
        self._det_refresh_btn.setObjectName("hideoutSmallBtn")
        self._det_refresh_btn.setCursor(Qt.PointingHandCursor)
        self._det_refresh_btn.clicked.connect(self._on_refresh_selected_recipe)
        act.addWidget(self._det_refresh_btn)

        self._det_market_btn = QPushButton("📈 На рынок")
        self._det_market_btn.setObjectName("hideoutSmallBtn")
        self._det_market_btn.setCursor(Qt.PointingHandCursor)
        self._det_market_btn.clicked.connect(self._on_open_selected_in_market)
        act.addWidget(self._det_market_btn)

        self._det_copy_btn = QPushButton("📋 Закупки")
        self._det_copy_btn.setObjectName("hideoutSmallBtn")
        self._det_copy_btn.setCursor(Qt.PointingHandCursor)
        self._det_copy_btn.setToolTip("Скопировать список ингредиентов и расчёт прибыли в буфер обмена")
        self._det_copy_btn.clicked.connect(self._on_copy_shopping_list)
        act.addWidget(self._det_copy_btn)
        act.addStretch(1)
        lay.addLayout(act)

        # 2x2 Summary cards
        grid = QGridLayout()
        grid.setSpacing(6)
        self._card_cost_val, card_cost = self._make_stat_card("Себестоимость")
        self._card_sell_val, card_sell = self._make_stat_card("Выручка (чист.)")
        self._card_profit_val, card_profit = self._make_stat_card("Прибыль / ROI")
        self._card_market_val, card_market = self._make_stat_card("Рынок результата")
        grid.addWidget(card_cost, 0, 0)
        grid.addWidget(card_sell, 0, 1)
        grid.addWidget(card_profit, 1, 0)
        grid.addWidget(card_market, 1, 1)
        lay.addLayout(grid)

        ing_hdr = QLabel("Ингредиенты (ПКМ — задать свою цену или открыть на рынке)")
        ing_hdr.setStyleSheet(
            f"font-size: 11px; font-weight: 700; color: {UI_COLORS['text_secondary']}; background: transparent;"
        )
        lay.addWidget(ing_hdr)

        self._ing_table = QTableWidget(0, 6)
        self._ing_table.setObjectName("hideoutIngTable")
        self._ing_table.setHorizontalHeaderLabels([
            "Ингредиент",
            "Кол-во",
            "Цена/шт",
            "Сумма",
            "Источник",
            "На ауке",
        ])
        self._ing_table.setAlternatingRowColors(True)
        self._ing_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._ing_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._ing_table.verticalHeader().setVisible(False)
        self._ing_table.verticalHeader().setDefaultSectionSize(30)
        self._ing_table.setIconSize(QSize(20, 20))
        self._ing_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._ing_table.customContextMenuRequested.connect(self._on_ing_context_menu)
        self._ing_table.cellDoubleClicked.connect(self._on_ing_double_clicked)

        ih = self._ing_table.horizontalHeader()
        ih.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 6):
            ih.setSectionResizeMode(col, QHeaderView.ResizeToContents)

        lay.addWidget(self._ing_table, 1)

        self._det_hint = QLabel("")
        self._det_hint.setWordWrap(True)
        self._det_hint.setStyleSheet(
            f"font-size: 11px; color: {UI_COLORS['text_muted']}; background: transparent;"
        )
        lay.addWidget(self._det_hint)

        return panel

    def _make_stat_card(self, title: str) -> tuple[QLabel, QFrame]:
        card = QFrame()
        card.setObjectName("hideoutStatCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(8, 6, 8, 6)
        cl.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(f"font-size: 10px; color: {UI_COLORS['text_muted']}; background: transparent;")
        cl.addWidget(t_lbl)
        v_lbl = QLabel("—")
        v_lbl.setWordWrap(True)
        v_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {UI_COLORS['text_primary']}; background: transparent;"
        )
        cl.addWidget(v_lbl)
        return v_lbl, card

    # ── Prefs & Controls Sync ────────────────────────────────────────────────────

    def _sync_ui_from_prefs(self) -> None:
        self._chk_only_profit.blockSignals(True)
        self._chk_only_tradable.blockSignals(True)
        self._chk_recursive.blockSignals(True)
        self._sell_combo.blockSignals(True)
        self._buy_combo.blockSignals(True)
        self._min_sales_spin.blockSignals(True)
        self._energy_spin.blockSignals(True)
        self._watch_int_combo.blockSignals(True)

        self._chk_only_profit.setChecked(self.prefs.only_profitable)
        self._chk_only_tradable.setChecked(self.prefs.only_tradable)
        self._chk_recursive.setChecked(self.prefs.use_recursive_craft)
        idx = self._sell_combo.findData(self.prefs.sell_basis)
        if idx >= 0:
            self._sell_combo.setCurrentIndex(idx)
        idx = self._buy_combo.findData(self.prefs.buy_basis)
        if idx >= 0:
            self._buy_combo.setCurrentIndex(idx)
        self._min_sales_spin.setValue(self.prefs.min_sales_24h)
        self._energy_spin.setValue(int(round(self.prefs.energy_price_per_1k)))
        idx = self._watch_int_combo.findData(self.prefs.watch_interval_sec)
        if idx >= 0:
            self._watch_int_combo.setCurrentIndex(idx)

        self._chk_only_profit.blockSignals(False)
        self._chk_only_tradable.blockSignals(False)
        self._chk_recursive.blockSignals(False)
        self._sell_combo.blockSignals(False)
        self._buy_combo.blockSignals(False)
        self._min_sales_spin.blockSignals(False)
        self._energy_spin.blockSignals(False)
        self._watch_int_combo.blockSignals(False)

    def _save_prefs(self) -> None:
        self.prefs.only_profitable = self._chk_only_profit.isChecked()
        self.prefs.only_tradable = self._chk_only_tradable.isChecked()
        self.prefs.use_recursive_craft = self._chk_recursive.isChecked()
        self.prefs.sell_basis = str(self._sell_combo.currentData() or "conservative")
        self.prefs.buy_basis = str(self._buy_combo.currentData() or "order_book")
        self.prefs.min_sales_24h = int(self._min_sales_spin.value())
        self.prefs.energy_price_per_1k = float(self._energy_spin.value())
        self.prefs.watch_interval_sec = int(self._watch_int_combo.currentData() or 300)
        save_hideout_prefs(self._prefs_path, self.prefs)

    def _select_bench(self, bench_key: str) -> None:
        self._active_bench = bench_key
        for k, btn in self._bench_btns.items():
            btn.setChecked(k == bench_key)
        self._render_table()

    def _on_pref_changed(self, *_args) -> None:
        self._save_prefs()
        self._render_table()

    def _on_eval_param_changed(self, *_args) -> None:
        self._save_prefs()
        self._recalculate_and_render()

    # ── Lifecycle hooks (called by qt_gui.py) ────────────────────────────────────

    def set_active(self, active: bool) -> None:
        self._is_active = active
        if active:
            if self._watch_btn.isChecked() and not self._watch_timer.isActive():
                self._watch_timer.start(self.prefs.watch_interval_sec * 1000)
        else:
            if self._watch_timer.isActive():
                self._watch_timer.stop()

    def on_context_changed(self) -> None:
        """Called when region, mode, or commission_pct changes in main settings."""
        self._snapshots.clear()
        self._recalculate_and_render()

    def refresh_current(self) -> None:
        """F5 shortcut handler."""
        if not self._fetching:
            self._start_scan(force_refresh=True)

    def shutdown(self) -> None:
        self._watch_timer.stop()
        self._search_debounce.stop()
        self._icon_refresh_timer.stop()
        if self._stop_event is not None:
            self._stop_event.set()

    # ── Filtering & Rendering ────────────────────────────────────────────────────

    def _get_filtered_recipes(self, *, ignore_profit_filter: bool = False) -> list[HideoutRecipe]:
        q = self._search_edit.text().strip().lower()
        cat_filter = str(self._cat_combo.currentData() or "")
        only_trad = self._chk_only_tradable.isChecked()
        only_fav = self._chk_only_fav.isChecked()
        only_prof = (not ignore_profit_filter) and self._chk_only_profit.isChecked()
        min_s24 = 0 if ignore_profit_filter else int(self._min_sales_spin.value())

        out: list[HideoutRecipe] = []
        for rec in self.hideout_catalog.recipes:
            if self._active_bench != "all" and rec.bench != self._active_bench:
                continue
            if cat_filter and rec.category_ru != cat_filter:
                continue
            if only_trad and not rec.result_tradable:
                continue
            if only_fav and rec.recipe_id not in self.prefs.favorites:
                continue
            if q and q not in rec.search_blob:
                continue
            if only_prof or min_s24 > 0:
                ev = self._evaluations.get(rec.recipe_id)
                if only_prof and (ev is None or ev.profit is None or ev.profit <= 0):
                    continue
                if min_s24 > 0 and (ev is None or ev.result_sales_24h < min_s24):
                    continue
            out.append(rec)
        return out

    def _recalculate_and_render(self) -> None:
        self._evaluations = evaluate_all_recipes(
            self.hideout_catalog,
            self._snapshots,
            commission_pct=float(getattr(self.config, "commission_pct", 5.0)),
            energy_price_per_1k=float(self._energy_spin.value()),
            sell_basis=str(self._sell_combo.currentData() or "conservative"),
            buy_basis=str(self._buy_combo.currentData() or "order_book"),
            use_recursive_craft=self._chk_recursive.isChecked(),
            manual_prices=self.prefs.manual_prices,
            batch=int(self._batch_spin.value()),
        )
        self._render_table()
        self._render_detail()

    def _on_icon_ready(self, item_id: str) -> None:
        self._icon_cache.pop(item_id, None)
        if not self._is_active:
            return
        self._pending_icon_ids.add(item_id)
        if not self._icon_refresh_timer.isActive():
            self._icon_refresh_timer.start()

    def _on_icons_batch_ready(self) -> None:
        ids = set(self._pending_icon_ids)
        self._pending_icon_ids.clear()
        if not ids or not self._is_active:
            return
        for row in range(self._table.rowCount()):
            it0 = self._table.item(row, 0)
            it1 = self._table.item(row, 1)
            if it0 is None or it1 is None:
                continue
            rid = str(it0.data(_ID_ROLE) or "")
            rec = self.hideout_catalog.by_id.get(rid)
            if rec is not None and rec.result_id in ids:
                it1.setIcon(self._get_item_icon(rec.result_id))
        ev = self._evaluations.get(self._selected_recipe_id or "")
        if ev is not None and (ev.recipe.result_id in ids or any(i.item_id in ids for i in ev.ingredients)):
            self._render_detail()

    def _get_item_icon(self, item_id: str, _icon_path: str = "") -> QIcon:
        cached = self._icon_cache.get(item_id)
        if cached is not None:
            return cached
        pm = self.icon_loader.get_pixmap(item_id, size=24) if item_id else None
        if pm is None or pm.isNull():
            pm = make_fallback_pixmap(24, "#d97706")
        ic = QIcon(pm)
        self._icon_cache[item_id] = ic
        return ic

    def _render_table(self) -> None:
        recipes = self._get_filtered_recipes()
        was_sorting = self._table.isSortingEnabled()
        self._table.setSortingEnabled(False)
        self._table.setUpdatesEnabled(False)
        self._table.setRowCount(len(recipes))

        profit_cnt = 0
        best_profit_ev: RecipeEvaluation | None = None
        best_roi_ev: RecipeEvaluation | None = None
        best_energy_ev: RecipeEvaluation | None = None

        selected_row = -1
        for row, rec in enumerate(recipes):
            ev = self._evaluations.get(rec.recipe_id)
            is_fav = rec.recipe_id in self.prefs.favorites
            if rec.recipe_id == self._selected_recipe_id:
                selected_row = row

            if ev is not None and ev.profit is not None and ev.profit > 0:
                profit_cnt += 1
                if best_profit_ev is None or (ev.profit > (best_profit_ev.profit or 0)):
                    best_profit_ev = ev
                if ev.roi_pct is not None and (best_roi_ev is None or ev.roi_pct > (best_roi_ev.roi_pct or -1e9)):
                    best_roi_ev = ev
                if ev.profit_per_1k_energy is not None and (
                    best_energy_ev is None or ev.profit_per_1k_energy > (best_energy_ev.profit_per_1k_energy or -1e9)
                ):
                    best_energy_ev = ev

            # Col 0: Favorite star
            fav_it = _NumericTableItem("★" if is_fav else "☆")
            fav_it.setData(_SORT_ROLE, 1 if is_fav else 0)
            fav_it.setData(_ID_ROLE, rec.recipe_id)
            fav_it.setTextAlignment(Qt.AlignCenter)
            fav_it.setForeground(QColor("#fbbf24" if is_fav else UI_COLORS["text_muted"]))
            self._table.setItem(row, 0, fav_it)

            # Col 1: Craft result name
            out_qty = rec.result_amount * (ev.batch if ev else 1)
            qty_sfx = f" ×{out_qty}" if out_qty > 1 else ""
            bench_ic = BENCH_ICONS.get(rec.bench, "")
            name_it = QTableWidgetItem(f"{rec.result_name_ru}{qty_sfx}")
            name_it.setIcon(self._get_item_icon(rec.result_id, rec.result_icon_path))
            name_it.setData(_ID_ROLE, rec.recipe_id)
            name_it.setToolTip(f"{bench_ic} {rec.bench_ru} · {rec.perks_text} · ⚡{int(rec.energy)}")
            self._table.setItem(row, 1, name_it)

            # Col 2: Category
            cat_it = QTableWidgetItem(f"{bench_ic} {rec.category_ru}")
            cat_it.setForeground(QColor(UI_COLORS["text_secondary"]))
            self._table.setItem(row, 2, cat_it)

            # Col 3: Cost
            cost_val = ev.total_cost if ev else None
            cost_it = _NumericTableItem(f"{fmt_rub(cost_val)} ₽" if cost_val is not None else "—")
            cost_it.setData(_SORT_ROLE, cost_val if cost_val is not None else -1e15)
            cost_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._table.setItem(row, 3, cost_it)

            # Col 4: Net sell
            sell_val = ev.sell_total_net if ev else None
            sell_it = _NumericTableItem(f"{fmt_rub(sell_val)} ₽" if sell_val is not None else "—")
            sell_it.setData(_SORT_ROLE, sell_val if sell_val is not None else -1e15)
            sell_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._table.setItem(row, 4, sell_it)

            # Col 5: Profit
            prof_val = ev.profit if ev else None
            if prof_val is not None:
                sign = "+" if prof_val > 0 else ""
                prof_txt = f"{sign}{fmt_rub(prof_val)} ₽"
                prof_col = UI_COLORS["green_soft"] if prof_val > 0 else "#f87171"
            else:
                prof_txt = "—"
                prof_col = UI_COLORS["text_muted"]
            prof_it = _NumericTableItem(prof_txt)
            prof_it.setData(_SORT_ROLE, prof_val if prof_val is not None else -1e15)
            prof_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            prof_it.setForeground(QColor(prof_col))
            self._table.setItem(row, 5, prof_it)

            # Col 6: ROI %
            roi_val = ev.roi_pct if ev else None
            roi_it = _NumericTableItem(f"{roi_val:+.1f}%" if roi_val is not None else "—")
            roi_it.setData(_SORT_ROLE, roi_val if roi_val is not None else -1e15)
            roi_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if roi_val is not None:
                roi_it.setForeground(QColor(UI_COLORS["green_soft"] if roi_val > 0 else "#f87171"))
            self._table.setItem(row, 6, roi_it)

            # Col 7: Profit per 1k energy
            pe_val = ev.profit_per_1k_energy if ev else None
            pe_it = _NumericTableItem(f"{fmt_rub(pe_val)} ₽" if pe_val is not None else "—")
            pe_it.setData(_SORT_ROLE, pe_val if pe_val is not None else -1e15)
            pe_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if pe_val is not None:
                pe_it.setForeground(QColor("#60a5fa" if pe_val > 0 else "#f87171"))
            self._table.setItem(row, 7, pe_it)

            # Col 8: 24h sales
            s24 = ev.result_sales_24h if ev else 0
            s24_it = _NumericTableItem(str(s24) if (ev and rec.result_id in self._snapshots) else "—")
            s24_it.setData(_SORT_ROLE, s24 if (ev and rec.result_id in self._snapshots) else -1)
            s24_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._table.setItem(row, 8, s24_it)

            # Col 9: Verdict
            v_lbl = ev.verdict_label if ev else "⏳ Нет цен"
            v_key = ev.verdict_key if ev else "no_data"
            v_rank = {"top": 5, "profitable": 4, "low_demand": 3, "loss": 2, "personal": 1, "no_data": 0}.get(v_key, 0)
            v_it = _NumericTableItem(v_lbl)
            v_it.setData(_SORT_ROLE, v_rank)
            v_color = {
                "top": "#fbbf24",
                "profitable": UI_COLORS["green_soft"],
                "low_demand": "#f59e0b",
                "loss": "#f87171",
                "personal": "#a78bfa",
                "no_data": UI_COLORS["text_muted"],
            }.get(v_key, UI_COLORS["text_secondary"])
            v_it.setForeground(QColor(v_color))
            self._table.setItem(row, 9, v_it)

        self._table.setUpdatesEnabled(True)
        self._table.setSortingEnabled(was_sorting)

        if selected_row >= 0:
            # Find row after sorting
            for r in range(self._table.rowCount()):
                it0 = self._table.item(r, 0)
                if it0 and it0.data(_ID_ROLE) == self._selected_recipe_id:
                    self._table.selectRow(r)
                    break

        # Update KPI pills
        self._pill_total.set_value(f"{len(recipes)} / {len(self.hideout_catalog.recipes)}")
        self._pill_profit_cnt.set_value(str(profit_cnt))
        self._pill_best_profit.set_value(
            f"+{fmt_rub(best_profit_ev.profit)} ₽" if best_profit_ev and best_profit_ev.profit else "—"
        )
        self._pill_best_roi.set_value(
            f"{best_roi_ev.roi_pct:+.1f}%" if best_roi_ev and best_roi_ev.roi_pct is not None else "—"
        )
        self._pill_best_energy.set_value(
            f"+{fmt_rub(best_energy_ev.profit_per_1k_energy)} ₽"
            if best_energy_ev and best_energy_ev.profit_per_1k_energy
            else "—"
        )

    def _render_detail(self) -> None:
        ev = self._evaluations.get(self._selected_recipe_id or "")
        if ev is None:
            self._det_icon.clear()
            self._det_title.setText("Выберите рецепт в таблице")
            self._det_meta.setText("Здесь появится раскладка ингредиентов и расчёт выгоды")
            self._card_cost_val.setText("—")
            self._card_sell_val.setText("—")
            self._card_profit_val.setText("—")
            self._card_market_val.setText("—")
            self._ing_table.setRowCount(0)
            self._det_hint.setText("")
            return

        rec = ev.recipe
        out_qty = rec.result_amount * ev.batch
        pm = self.icon_loader.get_pixmap(rec.result_id, size=34) if rec.result_id else None
        if pm is None or pm.isNull():
            pm = make_fallback_pixmap(34, "#d97706")
        self._det_icon.setPixmap(pm)

        qty_s = f" ×{out_qty}" if out_qty > 1 else ""
        self._det_title.setText(f"{rec.result_name_ru}{qty_s}")
        self._det_meta.setText(
            f"{BENCH_ICONS.get(rec.bench, '')} {rec.bench_ru} · {rec.category_ru} · "
            f"{rec.perks_text} · ⚡{int(round(rec.energy * ev.batch))}"
        )

        # Summary cards
        if ev.total_cost is not None:
            e_note = f"\n(+{fmt_rub(ev.energy_cost)} ₽ ⚡)" if ev.energy_cost > 0 else ""
            self._card_cost_val.setText(f"{fmt_rub(ev.total_cost)} ₽{e_note}")
        else:
            self._card_cost_val.setText(f"Нет цен ({ev.missing_ingredients} ингр.)")

        if ev.sell_total_net is not None and ev.sell_total_gross is not None:
            self._card_sell_val.setText(
                f"{fmt_rub(ev.sell_total_net)} ₽\n(грязн. {fmt_rub(ev.sell_total_gross)} ₽)"
            )
        else:
            self._card_sell_val.setText("Не на ауке" if not rec.result_tradable else "Нет данных")

        if ev.profit is not None:
            sign = "+" if ev.profit > 0 else ""
            roi_s = f"{ev.roi_pct:+.1f}%" if ev.roi_pct is not None else ""
            col = UI_COLORS["green_soft"] if ev.profit > 0 else "#f87171"
            self._card_profit_val.setStyleSheet(
                f"font-size: 13px; font-weight: 800; color: {col}; background: transparent;"
            )
            self._card_profit_val.setText(f"{sign}{fmt_rub(ev.profit)} ₽\nROI {roi_s}")
        else:
            self._card_profit_val.setStyleSheet(
                f"font-size: 13px; font-weight: 700; color: {UI_COLORS['text_muted']}; background: transparent;"
            )
            self._card_profit_val.setText("—")

        m_parts: list[str] = []
        if ev.result_min_lot is not None:
            m_parts.append(f"Мин: {fmt_rub(ev.result_min_lot)} ₽")
        if ev.result_median is not None:
            m_parts.append(f"Мед: {fmt_rub(ev.result_median)} ₽")
        m_parts.append(f"Лотов: {ev.result_active_lots} · 24ч: {ev.result_sales_24h}")
        self._card_market_val.setText("\n".join(m_parts) if m_parts else "—")

        # Ingredients table
        self._ing_table.setRowCount(len(ev.ingredients))
        for row, ing in enumerate(ev.ingredients):
            n_it = QTableWidgetItem(ing.name_ru)
            n_it.setIcon(self._get_item_icon(ing.item_id, ing.icon_path))
            n_it.setData(_ID_ROLE, ing.item_id)
            self._ing_table.setItem(row, 0, n_it)

            q_it = QTableWidgetItem(f"×{ing.amount}")
            q_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._ing_table.setItem(row, 1, q_it)

            u_it = QTableWidgetItem(f"{fmt_rub(ing.unit_price)} ₽" if ing.unit_price is not None else "—")
            u_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if ing.source == "manual":
                u_it.setForeground(QColor("#60a5fa"))
            self._ing_table.setItem(row, 2, u_it)

            t_it = QTableWidgetItem(f"{fmt_rub(ing.total_cost)} ₽" if ing.total_cost is not None else "—")
            t_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._ing_table.setItem(row, 3, t_it)

            s_it = QTableWidgetItem(ing.source_label)
            if ing.source == "craft":
                s_it.setForeground(QColor("#34d399"))
                if ing.auction_unit is not None and ing.craft_unit is not None:
                    s_it.setToolTip(
                        f"Скрафтить: {fmt_rub(ing.craft_unit)} ₽/шт vs Аукцион: {fmt_rub(ing.auction_unit)} ₽/шт"
                    )
            elif ing.source == "manual":
                s_it.setForeground(QColor("#60a5fa"))
            elif ing.source in ("missing", "non_auction"):
                s_it.setForeground(QColor("#f87171"))
            self._ing_table.setItem(row, 4, s_it)

            stock_txt = f"{ing.active_units} шт" if ing.tradable else "—"
            st_it = QTableWidgetItem(stock_txt)
            st_it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if ing.tradable and ing.insufficient_stock:
                st_it.setForeground(QColor("#f59e0b"))
            self._ing_table.setItem(row, 5, st_it)

        hints: list[str] = []
        if ev.used_subcraft:
            hints.append("💡 В расчёте учтён крафт более дешёвых заготовок.")
        if ev.has_non_auction_ingredient:
            hints.append("🔒 Есть неторгуемый ингредиент — задайте его цену вручную через ПКМ (например, 0 ₽ если нафармлен).")
        self._det_hint.setText(" ".join(hints))

    # ── Table & Detail Interactions ──────────────────────────────────────────────

    def _on_table_cell_clicked(self, row: int, col: int) -> None:
        it0 = self._table.item(row, 0)
        if it0 is None:
            return
        rid = str(it0.data(_ID_ROLE) or "")
        if not rid:
            return
        if col == 0:
            if rid in self.prefs.favorites:
                self.prefs.favorites.remove(rid)
            else:
                self.prefs.favorites.add(rid)
            self._save_prefs()
            self._render_table()

    def _on_table_selection_changed(self) -> None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return
        it0 = self._table.item(rows[0].row(), 0)
        if it0 is None:
            return
        rid = str(it0.data(_ID_ROLE) or "")
        if rid and rid != self._selected_recipe_id:
            self._selected_recipe_id = rid
            self._render_detail()

    def _on_table_context_menu(self, pos) -> None:
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        it0 = self._table.item(idx.row(), 0)
        if it0 is None:
            return
        rid = str(it0.data(_ID_ROLE) or "")
        rec = self.hideout_catalog.by_id.get(rid)
        if rec is None:
            return
        self._selected_recipe_id = rid
        self._render_detail()

        menu = QMenu(self)
        is_fav = rid in self.prefs.favorites
        act_fav = menu.addAction("☆ Убрать из избранного" if is_fav else "★ В избранное")
        act_ref = menu.addAction("🔄 Обновить цены этого рецепта")
        act_mkt = menu.addAction("📈 Открыть результат на Рынке")
        act_mkt.setEnabled(rec.result_tradable)
        act_copy = menu.addAction("📋 Копировать список покупок")

        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_fav:
            if is_fav:
                self.prefs.favorites.remove(rid)
            else:
                self.prefs.favorites.add(rid)
            self._save_prefs()
            self._render_table()
        elif chosen == act_ref:
            self._start_scan(force_refresh=True, recipes_override=[rec])
        elif chosen == act_mkt:
            self._on_open_in_market(rec.result_id)
        elif chosen == act_copy:
            self._on_copy_shopping_list()

    def _on_ing_double_clicked(self, row: int, _col: int) -> None:
        it0 = self._ing_table.item(row, 0)
        if it0 is None:
            return
        iid = str(it0.data(_ID_ROLE) or "")
        meta = self.hideout_catalog.items_meta.get(iid)
        if meta and meta.tradable:
            self._on_open_in_market(iid)

    def _on_ing_context_menu(self, pos) -> None:
        idx = self._ing_table.indexAt(pos)
        if not idx.isValid():
            return
        it0 = self._ing_table.item(idx.row(), 0)
        if it0 is None:
            return
        iid = str(it0.data(_ID_ROLE) or "")
        meta = self.hideout_catalog.items_meta.get(iid)
        if not iid:
            return

        menu = QMenu(self)
        act_mkt = menu.addAction("📈 Открыть на Рынке")
        act_mkt.setEnabled(bool(meta and meta.tradable))
        act_set = menu.addAction("✏ Задать свою цену (₽/шт)...")
        act_clr = menu.addAction("↺ Сбросить свою цену")
        act_clr.setEnabled(iid in self.prefs.manual_prices)

        chosen = menu.exec(self._ing_table.viewport().mapToGlobal(pos))
        if chosen == act_mkt:
            self._on_open_in_market(iid)
        elif chosen == act_set:
            cur = self.prefs.manual_prices.get(iid, 0.0)
            val, ok = QInputDialog.getDouble(
                self,
                "Своя цена ингредиента",
                f"{meta.name_ru if meta else iid} (₽ за 1 шт; 0 = уже есть в схроне):",
                cur,
                0.0,
                100_000_000.0,
                0,
            )
            if ok:
                self.prefs.manual_prices[iid] = float(val)
                self._save_prefs()
                self._recalculate_and_render()
        elif chosen == act_clr:
            self.prefs.manual_prices.pop(iid, None)
            self._save_prefs()
            self._recalculate_and_render()

    def _on_refresh_selected_recipe(self) -> None:
        rec = self.hideout_catalog.by_id.get(self._selected_recipe_id or "")
        if rec is None:
            return
        self._start_scan(force_refresh=True, recipes_override=[rec])

    def _on_open_selected_in_market(self) -> None:
        rec = self.hideout_catalog.by_id.get(self._selected_recipe_id or "")
        if rec is not None and rec.result_tradable:
            self._on_open_in_market(rec.result_id)

    def _on_copy_shopping_list(self) -> None:
        ev = self._evaluations.get(self._selected_recipe_id or "")
        if ev is None:
            return
        txt = format_shopping_list(ev)
        QApplication.clipboard().setText(txt)
        show_toast(self, "Список покупок скопирован в буфер обмена", kind="success")

    # ── Live Scanning & Auto-Watch ───────────────────────────────────────────────

    def _on_watch_toggled(self, checked: bool) -> None:
        if checked:
            self._watch_dot.set_state("running")
            self._watch_timer.start(self.prefs.watch_interval_sec * 1000)
            if not self._fetching:
                self._start_scan(force_refresh=False)
        else:
            self._watch_dot.set_state("idle")
            self._watch_timer.stop()

    def _on_watch_interval_changed(self, _idx: int) -> None:
        self._save_prefs()
        if self._watch_timer.isActive():
            self._watch_timer.start(self.prefs.watch_interval_sec * 1000)

    def _on_watch_tick(self) -> None:
        if self._fetching or not self._watch_btn.isChecked():
            return
        self._start_scan(force_refresh=True)

    def _on_scan_clicked(self) -> None:
        if self._fetching:
            if self._stop_event is not None:
                self._stop_event.set()
            self._scan_info_lbl.setText("Остановка сканирования...")
            return
        self._start_scan(force_refresh=True)

    def _start_scan(
        self,
        *,
        force_refresh: bool = False,
        recipes_override: list[HideoutRecipe] | None = None,
    ) -> None:
        if self._fetching:
            return
        if self.config.mode == "prod" and not self._on_ensure_credentials():
            return

        target_recipes = recipes_override if recipes_override is not None else self._get_filtered_recipes(ignore_profit_filter=True)
        if not target_recipes:
            show_toast(self, "Нет рецептов под текущие фильтры", kind="info")
            return

        item_ids = self.hideout_catalog.collect_tradable_item_ids(
            target_recipes,
            include_subcrafts=self._chk_recursive.isChecked(),
        )
        if not item_ids:
            show_toast(self, "Нет торгуемых предметов для сканирования", kind="info")
            return

        self._fetching = True
        self._stop_event = threading.Event()
        self._scan_btn.setProperty("running", "true")
        self._scan_btn.setText("⏹ Стоп")
        self._scan_btn.style().unpolish(self._scan_btn)
        self._scan_btn.style().polish(self._scan_btn)
        self._scan_info_lbl.setText(f"Сканирование: 0 / {len(item_ids)} предметов...")
        self._on_status(f"Убежище: сканирование {len(item_ids)} предметов...")

        mode = self.config.mode
        region = self.config.region
        stop_ev = self._stop_event

        def _worker() -> None:
            try:
                snaps = fetch_hideout_market_data(
                    item_ids,
                    self.api,
                    self.cache,
                    self.monitor,
                    mode=mode,
                    region=region,
                    stop_event=stop_ev,
                    force_refresh=force_refresh,
                    progress_cb=lambda done, total: self._fetch_progress.emit(done, total, ""),
                )
                self._fetch_finished.emit(snaps, False, f"Обновлено {len(snaps)} предметов")
            except Exception as exc:
                self._fetch_finished.emit({}, True, f"Ошибка загрузки цен: {exc}")

        self._worker_thread = threading.Thread(target=_worker, name="hideout-scan", daemon=True)
        self._worker_thread.start()

    def _on_fetch_progress(self, done: int, total: int, _msg: str) -> None:
        self._scan_info_lbl.setText(f"Сканирование: {done} / {total} предметов...")

    def _on_fetch_finished(self, snaps: dict, is_error: bool, status_msg: str) -> None:
        self._fetching = False
        self._scan_btn.setProperty("running", "false")
        self._scan_btn.setText("🔄 Сканировать цены")
        self._scan_btn.style().unpolish(self._scan_btn)
        self._scan_btn.style().polish(self._scan_btn)

        if is_error:
            self._scan_info_lbl.setText(status_msg)
            self._on_status(f"Убежище: {status_msg}")
            return

        if snaps:
            self._snapshots.update(snaps)
            self._last_scan_ts = time.time()
            self._recalculate_and_render()

        ts_str = datetime.now().strftime("%H:%M:%S")
        self._scan_info_lbl.setText(f"Обновлено в {ts_str} · {len(self._snapshots)} предм. в кэше")
        self._on_status(f"Убежище: {status_msg} ({ts_str})")

    def _on_reload_recipes_clicked(self) -> None:
        self._reload_db_btn.setEnabled(False)
        self._scan_info_lbl.setText("Загрузка свежей базы рецептов с GitHub...")

        def _worker() -> None:
            try:
                hc = load_hideout_catalog(self.data_dir, self.catalog, force_download=True)
                self._recipes_reloaded.emit(hc, f"Загружено {len(hc.recipes)} рецептов")
            except Exception as exc:
                self._recipes_reloaded.emit(None, f"Ошибка обновления рецептов: {exc}")

        threading.Thread(target=_worker, name="hideout-db-reload", daemon=True).start()

    def _on_recipes_reloaded(self, new_catalog: object, msg: str) -> None:
        self._reload_db_btn.setEnabled(True)
        if isinstance(new_catalog, HideoutCatalog) and new_catalog.recipes:
            self.hideout_catalog = new_catalog
            cur_cat = str(self._cat_combo.currentData() or "")
            self._cat_combo.blockSignals(True)
            self._cat_combo.clear()
            self._cat_combo.addItem("Все категории", "")
            for c_ru in self.hideout_catalog.categories_ru:
                self._cat_combo.addItem(c_ru, c_ru)
            idx = self._cat_combo.findData(cur_cat)
            if idx >= 0:
                self._cat_combo.setCurrentIndex(idx)
            self._cat_combo.blockSignals(False)
            self._recalculate_and_render()
            show_toast(self, msg, kind="success")
        else:
            show_toast(self, msg, kind="error")
        self._scan_info_lbl.setText(msg)
