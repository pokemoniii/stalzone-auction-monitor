"""PySide6 6th Tab: STALZONE Player Profile & Clan Viewer (👤 Игрок)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Callable

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor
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
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from api_client import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiPrivateProfileError,
    ApiRateLimitError,
    StalzoneApiClient,
)
from monitor import MonitorConfig
from player_engine import (
    ASSISTS_STAT_IDS,
    REGIONS,
    STAT_CATEGORY_LABELS,
    STAT_CATEGORY_ORDER,
    STAT_CATEGORY_SHORT,
    ClanHistoryEvent,
    ClanInfo,
    ClanMemberRecord,
    PlayerProfile,
    RecentPlayerEntry,
    StatEntry,
    build_clan_activity_summary,
    extract_profile_bio,
    format_duration_ms,
    format_elapsed_since,
    format_iso_date,
    format_number,
    format_status_display,
    load_recent_players,
    parse_clan_info,
    parse_clan_members,
    parse_player_profile,
    record_player_clan_snapshot,
    record_recent_player,
    resolve_alliance,
    save_recent_players,
    toggle_pin_player,
)
from qt_market import FlowLayout, make_inline_group


_CATEGORY_ACCENTS: dict[str, str] = {
    "hidden": "#f59e0b",
    "pvp": "#f87171",
    "pve": "#4ade80",
    "survival": "#38bdf8",
    "economy": "#fbbf24",
    "modes": "#c084fc",
}

_EVENT_BADGES: dict[str, tuple[str, str]] = {
    "joined": ("Вступил", "#4ade80"),
    "changed": ("Сменил клан", "#fbbf24"),
    "rank_changed": ("Сменил ранг", "#38bdf8"),
    "left": ("Вышел из клана", "#f87171"),
    "snapshot": ("Зафиксировано", "#94a3b8"),
}


# ── Background Workers ───────────────────────────────────────────────────────


class _ProfileFetchWorker(QThread):
    finished_profile = Signal(int, object)
    failed_profile = Signal(int, str, str)

    def __init__(
        self,
        request_id: int,
        api: StalzoneApiClient,
        region: str,
        character: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self._api = api
        self._region = region
        self._character = character
        self.stop_event = threading.Event()

    def cancel(self) -> None:
        self.stop_event.set()

    def run(self) -> None:  # noqa: N802
        try:
            payload = self._api.get_character_profile(
                self._region,
                self._character,
                stop_event=self.stop_event,
            )
            if self.stop_event.is_set():
                return
            profile = parse_player_profile(
                payload,
                region=self._region,
                fallback_name=self._character,
            )
            self.finished_profile.emit(self.request_id, profile)
        except ApiNotFoundError as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "not_found", str(exc))
        except ApiPrivateProfileError as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "private", str(exc))
        except ApiAuthError as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "auth", str(exc))
        except ApiRateLimitError as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "rate_limit", str(exc))
        except ApiError as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "error", str(exc))
        except Exception as exc:
            if not self.stop_event.is_set():
                self.failed_profile.emit(self.request_id, "error", f"Ошибка загрузки профиля: {exc}")


class _ClanFetchWorker(QThread):
    finished_clan = Signal(int, object)
    failed_clan = Signal(int, str)

    def __init__(
        self,
        request_id: int,
        api: StalzoneApiClient,
        region: str,
        clan_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self._api = api
        self._region = region
        self._clan_id = clan_id
        self.stop_event = threading.Event()

    def cancel(self) -> None:
        self.stop_event.set()

    def run(self) -> None:  # noqa: N802
        try:
            payload = self._api.get_clan_info(
                self._region,
                self._clan_id,
                stop_event=self.stop_event,
            )
            if self.stop_event.is_set():
                return
            info = parse_clan_info(payload, clan_id=self._clan_id)
            self.finished_clan.emit(self.request_id, info)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.failed_clan.emit(self.request_id, str(exc))


class _ClanMembersWorker(QThread):
    finished_members = Signal(int, object)
    failed_members = Signal(int, str)

    def __init__(
        self,
        request_id: int,
        api: StalzoneApiClient,
        region: str,
        clan_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self._api = api
        self._region = region
        self._clan_id = clan_id
        self.stop_event = threading.Event()

    def cancel(self) -> None:
        self.stop_event.set()

    def run(self) -> None:  # noqa: N802
        try:
            payload = self._api.get_clan_members(
                self._region,
                self._clan_id,
                stop_event=self.stop_event,
            )
            if self.stop_event.is_set():
                return
            members = parse_clan_members(payload)
            self.finished_members.emit(self.request_id, members)
        except ApiAuthError:
            if not self.stop_event.is_set():
                self.failed_members.emit(
                    self.request_id,
                    "Список участников клана недоступен с текущим токеном API (EXBO ограничивает этот метод).",
                )
        except Exception as exc:
            if not self.stop_event.is_set():
                self.failed_members.emit(self.request_id, str(exc))


# ── Reusable Clean Dark Components ───────────────────────────────────────────


class _CollapsibleTextBox(QFrame):
    """Word-wrapped text block that NEVER expands parent window width and collapses long text."""

    PREVIEW_CHARS = 220
    PREVIEW_LINES = 3

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self._expanded = False
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setStyleSheet(
            "QFrame { background-color: #090d16; border: 1px solid #181f30; border-radius: 8px; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)

        if title:
            t_lbl = QLabel(title.upper())
            t_lbl.setStyleSheet(
                "color: #64748b; font-size: 10px; font-weight: 700; letter-spacing: 0.6px; "
                "border: none; background: transparent;"
            )
            lay.addWidget(t_lbl)

        self.text_lbl = QLabel("")
        self.text_lbl.setWordWrap(True)
        self.text_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.text_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text_lbl.setStyleSheet(
            "color: #cbd5e1; font-size: 12px; font-weight: 500; border: none; background: transparent;"
        )
        lay.addWidget(self.text_lbl)

        self.toggle_btn = QPushButton("Показать полностью ▾")
        self.toggle_btn.setVisible(False)
        self.toggle_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #38bdf8; "
            "font-size: 11px; font-weight: 700; padding: 2px 0; text-align: left; }"
            "QPushButton:hover { color: #7dd3fc; }"
        )
        self.toggle_btn.clicked.connect(self._toggle)
        lay.addWidget(self.toggle_btn, 0, Qt.AlignLeft)

    def set_text(self, text: str) -> None:
        self._full_text = (text or "").strip()
        self._expanded = False
        if not self._full_text:
            self.setVisible(False)
            return
        self.setVisible(True)
        self._apply_text()

    def _is_long(self) -> bool:
        return len(self._full_text) > self.PREVIEW_CHARS or self._full_text.count("\n") >= self.PREVIEW_LINES

    def _preview_text(self) -> str:
        lines = self._full_text.splitlines()
        clipped = "\n".join(lines[: self.PREVIEW_LINES])
        if len(clipped) > self.PREVIEW_CHARS:
            clipped = clipped[: self.PREVIEW_CHARS].rstrip()
        if clipped != self._full_text:
            return clipped + "…"
        return clipped

    def _apply_text(self) -> None:
        is_long = self._is_long()
        self.toggle_btn.setVisible(is_long)
        if not is_long or self._expanded:
            self.text_lbl.setText(self._full_text)
            self.toggle_btn.setText("Свернуть ▴")
        else:
            self.text_lbl.setText(self._preview_text())
            self.toggle_btn.setText("Показать полностью ▾")

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        self._apply_text()


class _KpiTile(QFrame):
    """Compact metric card with title, prominent value, and optional muted subtitle."""

    def __init__(self, title: str, accent: str = "#eef2f9", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = accent
        self.setStyleSheet(
            "QFrame { background-color: #090d16; border: 1px solid #1a2236; border-radius: 9px; }"
        )
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 10, 13, 10)
        lay.setSpacing(3)

        self.title_lbl = QLabel(title.upper())
        self.title_lbl.setStyleSheet(
            "color: #7c879e; font-size: 10px; font-weight: 700; letter-spacing: 0.6px; border: none; background: transparent;"
        )
        lay.addWidget(self.title_lbl)

        self.val_lbl = QLabel("—")
        self.val_lbl.setStyleSheet(
            f"color: {accent}; font-size: 17px; font-weight: 800; border: none; background: transparent;"
        )
        self.val_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.val_lbl)

        self.sub_lbl = QLabel("")
        self.sub_lbl.setStyleSheet(
            "color: #64748b; font-size: 11px; font-weight: 600; border: none; background: transparent;"
        )
        lay.addWidget(self.sub_lbl)

    def set_data(self, value: str, sub: str = "", accent: str | None = None) -> None:
        col = accent or self._accent
        self.val_lbl.setText(value)
        self.val_lbl.setStyleSheet(
            f"color: {col}; font-size: 17px; font-weight: 800; border: none; background: transparent;"
        )
        self.sub_lbl.setText(sub)
        self.sub_lbl.setVisible(bool(sub))


class _StatTile(QFrame):
    """Sleek compact stat card: label above big bold value + optional mini progress bar for %."""

    def __init__(self, entry: StatEntry, accent: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statTile")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(68)
        self.setToolTip(f"Ключ API: {entry.stat_id}")
        self.setStyleSheet(
            "QFrame#statTile { background-color: #0d121d; border: 1px solid #1b2438; border-radius: 9px; }"
            "QFrame#statTile:hover { background-color: #111827; border-color: #2e3d5c; }"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)

        lbl = QLabel(entry.label_ru)
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lbl_col = "#64748b" if entry.is_zero else "#94a3b8"
        lbl.setStyleSheet(
            f"color: {lbl_col}; font-size: 11px; font-weight: 600; border: none; background: transparent;"
        )
        lay.addWidget(lbl)

        # Pick semantic value color for K/D, KDA, winrates, percentages
        val_col = "#475569" if entry.is_zero else "#f8fafc"
        pct_val: float | None = None
        if not entry.is_zero:
            if entry.formatted_value.endswith("%"):
                try:
                    pct_val = max(0.0, min(100.0, float(entry.formatted_value.rstrip("%").replace(" ", ""))))
                except ValueError:
                    pct_val = None
            sid = entry.stat_id.lower()
            if any(tok in sid for tok in ("kda", "-kd", "dmg-ratio")) and isinstance(entry.raw_value, (int, float)):
                v = float(entry.raw_value)
                val_col = "#4ade80" if v >= 1.5 else ("#38bdf8" if v >= 1.0 else "#fbbf24")
            elif "wr" in sid and pct_val is not None:
                val_col = "#4ade80" if pct_val >= 55.0 else ("#38bdf8" if pct_val >= 45.0 else "#fbbf24")
            elif entry.formatted_value.endswith("₽"):
                val_col = "#fbbf24"

        val_lbl = QLabel(entry.formatted_value)
        val_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        val_lbl.setStyleSheet(
            f"color: {val_col}; font-family: 'Segoe UI', Consolas, sans-serif; "
            f"font-size: 16px; font-weight: 800; border: none; background: transparent;"
        )
        lay.addWidget(val_lbl)

        if pct_val is not None:
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(round(pct_val)))
            bar.setTextVisible(False)
            bar.setFixedHeight(4)
            bar_col = val_col if val_col != "#f8fafc" else accent
            bar.setStyleSheet(
                "QProgressBar { background-color: #182135; border: none; border-radius: 2px; }"
                f"QProgressBar::chunk {{ background-color: {bar_col}; border-radius: 2px; }}"
            )
            lay.addWidget(bar)


class _StatSectionWidget(QWidget):
    """Category section with crisp header + 3-column grid of _StatTile cards."""

    def __init__(self, cat_key: str, entries: list[StatEntry], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        accent = _CATEGORY_ACCENTS.get(cat_key, "#38bdf8")
        title = STAT_CATEGORY_LABELS.get(cat_key, "Статистика")
        self.setStyleSheet("background: transparent;")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 2, 0, 8)
        outer.setSpacing(10)

        # Clean header row with accent bar + title + count badge
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        hdr.setSpacing(8)

        bar = QFrame()
        bar.setFixedSize(4, 16)
        bar.setStyleSheet(f"background-color: {accent}; border-radius: 2px; border: none;")
        hdr.addWidget(bar)

        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(f"color: #f1f5f9; font-size: 13px; font-weight: 800; border: none;")
        hdr.addWidget(t_lbl)

        cnt_lbl = QLabel(str(len(entries)))
        cnt_lbl.setStyleSheet(
            f"background-color: #141c2e; border: 1px solid #24304a; color: {accent}; "
            "font-size: 11px; font-weight: 800; padding: 1px 8px; border-radius: 9px;"
        )
        hdr.addWidget(cnt_lbl)
        hdr.addStretch(1)
        outer.addLayout(hdr)

        # 3-column responsive tile grid
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        cols = 3
        for idx, entry in enumerate(entries):
            tile = _StatTile(entry, accent, parent=self)
            grid.addWidget(tile, idx // cols, idx % cols)
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        outer.addLayout(grid)


class _KeyValueCard(QFrame):
    """Clean dark card with colored top accent header and alternating key-value rows."""

    def __init__(
        self,
        title: str,
        accent: str = "#38bdf8",
        count_badge: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("kvCard")
        self.setStyleSheet(
            "QFrame#kvCard { background-color: #0c101a; border: 1px solid #1a2236; border-radius: 10px; }"
        )
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 6)
        self._outer.setSpacing(0)

        hdr = QFrame()
        hdr.setStyleSheet(
            f"QFrame {{ background-color: #101625; border-bottom: 1px solid #1b2438; "
            f"border-top: 2px solid {accent}; border-top-left-radius: 9px; border-top-right-radius: 9px; }}"
        )
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(14, 9, 14, 9)
        hl.setSpacing(8)

        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(f"color: {accent}; font-size: 12px; font-weight: 800; border: none; background: transparent;")
        hl.addWidget(t_lbl)
        hl.addStretch(1)

        self._badge_lbl = QLabel(count_badge)
        self._badge_lbl.setVisible(bool(count_badge))
        self._badge_lbl.setStyleSheet(
            "background-color: #182135; color: #94a3b8; font-size: 10px; font-weight: 700; "
            "padding: 1px 7px; border-radius: 8px; border: none;"
        )
        hl.addWidget(self._badge_lbl)
        self._outer.addWidget(hdr)

        self._rows_host = QWidget()
        self._rows_host.setStyleSheet("background: transparent;")
        self._rows_lay = QVBoxLayout(self._rows_host)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(0)
        self._outer.addWidget(self._rows_host)

    def set_rows(self, rows: list[tuple[str, str, str, bool]]) -> None:
        """Populate rows: list of (label, value, tooltip, is_muted)."""
        while self._rows_lay.count():
            item = self._rows_lay.takeAt(0)
            if item is not None:
                w = item.widget()
                if w is not None:
                    w.deleteLater()

        for idx, (label, value, tooltip, is_muted) in enumerate(rows):
            row_w = QWidget()
            bg = "#0d121d" if idx % 2 == 1 else "transparent"
            row_w.setStyleSheet(f"background-color: {bg}; border: none;")
            if tooltip:
                row_w.setToolTip(tooltip)
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(14, 6, 14, 6)
            rl.setSpacing(10)

            k_lbl = QLabel(label)
            k_lbl.setWordWrap(True)
            k_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            k_color = "#64748b" if is_muted else "#cbd5e1"
            k_lbl.setStyleSheet(f"color: {k_color}; font-size: 12px; font-weight: 500; border: none; background: transparent;")
            rl.addWidget(k_lbl, 1)

            v_lbl = QLabel(value)
            v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v_color = "#475569" if is_muted else "#f8fafc"
            v_lbl.setStyleSheet(
                f"color: {v_color}; font-family: 'Segoe UI', Consolas, sans-serif; "
                f"font-size: 12px; font-weight: 700; border: none; background: transparent;"
            )
            v_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            rl.addWidget(v_lbl, 0)
            self._rows_lay.addWidget(row_w)


# ── Main Player Viewer Tab ───────────────────────────────────────────────────


class QtPlayerViewerPage(QWidget):
    """Player Profile & Clan Viewer tab with 3 clean sub-tabs: Overview, Clan & History, All Stats."""

    def __init__(
        self,
        *,
        config: MonitorConfig,
        api: StalzoneApiClient,
        data_dir: Path,
        on_status: Callable[[str], None] | None = None,
        on_ensure_credentials: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.api = api
        self._data_dir = Path(data_dir)
        self._history_path = self._data_dir / "player_history.json"
        self._clan_history_path = self._data_dir / "player_clan_history.json"
        self._on_status = on_status
        self._on_ensure_credentials = on_ensure_credentials

        self._active = False
        self._request_seq = 0
        self._clan_request_seq = 0
        self._members_request_seq = 0
        self._profile_worker: _ProfileFetchWorker | None = None
        self._clan_worker: _ClanFetchWorker | None = None
        self._members_worker: _ClanMembersWorker | None = None
        self._current_profile: PlayerProfile | None = None
        self._current_clan_history: list[ClanHistoryEvent] = []
        self._selected_stat_cat = "all"
        self._visible_stat_count = 0
        self._recent_entries: list[RecentPlayerEntry] = load_recent_players(self._history_path)

        self._build_ui()
        self._sync_region_from_config()
        self._update_mode_badge()
        self._rebuild_recent_chips()

    # ── UI Construction ──────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Top Search & Controls Bar
        sbar = QFrame()
        sbar.setObjectName("filterBar")
        sbar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        sl = FlowLayout(sbar, h_spacing=10, v_spacing=6)
        sl.setContentsMargins(14, 8, 14, 8)

        def _flbl(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: #7c879e; letter-spacing: 0.6px;")
            return lbl

        self._region_cb = QComboBox()
        self._region_cb.setFixedWidth(74)
        for reg in REGIONS:
            self._region_cb.addItem(reg.upper(), reg)
        sl.addWidget(make_inline_group(_flbl("РЕГИОН"), self._region_cb))

        self._nick_inp = QLineEdit()
        self._nick_inp.setPlaceholderText("Введите ник игрока...")
        self._nick_inp.setMinimumWidth(220)
        self._nick_inp.setMaximumWidth(320)
        self._nick_inp.setClearButtonEnabled(True)
        self._nick_inp.returnPressed.connect(self.search_player)
        sl.addWidget(make_inline_group(_flbl("ИГРОК"), self._nick_inp))

        self._search_btn = QPushButton("🔍 Найти")
        self._search_btn.setObjectName("accentBtn")
        self._search_btn.setMinimumWidth(96)
        self._search_btn.clicked.connect(self.search_player)
        sl.addWidget(self._search_btn)

        self._refresh_btn = QPushButton("↻ Обновить")
        self._refresh_btn.setToolTip("Обновить текущий профиль (F5)")
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.clicked.connect(self.refresh_current)
        sl.addWidget(self._refresh_btn)

        self._pin_btn = QPushButton("☆ В закладки")
        self._pin_btn.setCheckable(True)
        self._pin_btn.setEnabled(False)
        self._pin_btn.setToolTip("Закрепить игрока в быстрых закладках")
        self._pin_btn.clicked.connect(self._toggle_current_pin)
        sl.addWidget(self._pin_btn)

        self._mode_badge = QLabel("")
        self._mode_badge.setStyleSheet(
            "font-size: 10px; font-weight: 700; padding: 3px 8px; border-radius: 6px;"
        )
        sl.addWidget(self._mode_badge)

        root.addWidget(sbar)

        # 2. Recent Searches & Bookmarks Strip
        self._recent_bar = QFrame()
        self._recent_bar.setStyleSheet(
            "QFrame { background-color: #080b12; border-bottom: 1px solid #141a29; }"
        )
        r_outer = QHBoxLayout(self._recent_bar)
        r_outer.setContentsMargins(14, 5, 14, 5)
        r_outer.setSpacing(8)

        r_lbl = QLabel("НЕДАВНИЕ:")
        r_lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: #545f76; letter-spacing: 0.6px; border: none;")
        r_outer.addWidget(r_lbl, 0, Qt.AlignTop)

        self._recent_host = QWidget()
        self._recent_host.setStyleSheet("background: transparent;")
        self._recent_flow = FlowLayout(self._recent_host, margin=0, h_spacing=6, v_spacing=4)
        r_outer.addWidget(self._recent_host, 1)

        self._clear_hist_btn = QPushButton("Очистить")
        self._clear_hist_btn.setToolTip("Очистить незакреплённую историю поиска")
        self._clear_hist_btn.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid #1d263a; color: #7c879e; "
            "font-size: 10px; padding: 2px 7px; border-radius: 5px; }"
            "QPushButton:hover { color: #eef2f9; border-color: #364566; }"
        )
        self._clear_hist_btn.clicked.connect(self._clear_unpinned_history)
        r_outer.addWidget(self._clear_hist_btn, 0, Qt.AlignTop)

        root.addWidget(self._recent_bar)

        # 3. Main Content Stack (Empty / Loading / Error / Profile)
        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        # Page 0: Empty State
        self._empty_page = self._build_message_page(
            icon_text="👤",
            title="Просмотр профиля игрока",
            subtitle=(
                "Введите никнейм и выберите регион (RU / EU / NA / SEA), чтобы открыть сводку, "
                "историю кланов и подробную статистику персонажа."
            ),
            accent="#eef2f9",
        )
        self._stack.addWidget(self._empty_page)

        # Page 1: Loading State
        self._loading_page = QWidget()
        ll = QVBoxLayout(self._loading_page)
        ll.setAlignment(Qt.AlignCenter)
        self._loading_lbl = QLabel("⏳ Загрузка профиля...")
        self._loading_lbl.setAlignment(Qt.AlignCenter)
        self._loading_lbl.setStyleSheet("color: #f5b82e; font-size: 14px; font-weight: 700;")
        ll.addWidget(self._loading_lbl)
        self._stack.addWidget(self._loading_page)

        # Page 2: Error / Notice State
        self._error_page = QWidget()
        el = QVBoxLayout(self._error_page)
        el.setAlignment(Qt.AlignCenter)
        el.setContentsMargins(24, 24, 24, 24)
        err_card = QFrame()
        err_card.setObjectName("panelFrame")
        err_card.setMaximumWidth(540)
        ec_lay = QVBoxLayout(err_card)
        ec_lay.setContentsMargins(24, 20, 24, 20)
        ec_lay.setSpacing(10)

        self._err_icon_lbl = QLabel("⚠")
        self._err_icon_lbl.setAlignment(Qt.AlignCenter)
        self._err_icon_lbl.setStyleSheet("font-size: 28px; border: none;")
        ec_lay.addWidget(self._err_icon_lbl)

        self._err_title_lbl = QLabel("Не удалось загрузить профиль")
        self._err_title_lbl.setAlignment(Qt.AlignCenter)
        self._err_title_lbl.setStyleSheet("font-size: 15px; font-weight: 800; color: #f87171; border: none;")
        ec_lay.addWidget(self._err_title_lbl)

        self._err_msg_lbl = QLabel("")
        self._err_msg_lbl.setAlignment(Qt.AlignCenter)
        self._err_msg_lbl.setWordWrap(True)
        self._err_msg_lbl.setStyleSheet("font-size: 12px; color: #cbd5e1; border: none;")
        ec_lay.addWidget(self._err_msg_lbl)

        el.addWidget(err_card)
        self._stack.addWidget(self._error_page)

        # Page 3: Loaded Profile Container (Pinned Hero Header + Sub-Tab Bar + Scrollable Sub-Pages)
        profile_container = QWidget()
        pc_lay = QVBoxLayout(profile_container)
        pc_lay.setContentsMargins(16, 12, 16, 12)
        pc_lay.setSpacing(10)

        # 3a. Compact Hero Profile Header
        self._header_card = QFrame()
        self._header_card.setObjectName("heroCard")
        self._header_card.setStyleSheet(
            "QFrame#heroCard { background-color: #0c101a; border: 1px solid #1b2438; "
            "border-left: 4px solid #38bdf8; border-radius: 10px; }"
        )
        hc_lay = QVBoxLayout(self._header_card)
        hc_lay.setContentsMargins(16, 12, 16, 12)
        hc_lay.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        self._clan_tag_pill = QPushButton("")
        self._clan_tag_pill.setVisible(False)
        self._clan_tag_pill.setCursor(Qt.PointingHandCursor)
        self._clan_tag_pill.setToolTip("Открыть вкладку «Клан и история»")
        self._clan_tag_pill.setStyleSheet(
            "QPushButton { background-color: rgba(245, 184, 46, 0.14); border: 1px solid rgba(245, 184, 46, 0.5); "
            "border-radius: 6px; color: #fbbf24; font-size: 13px; font-weight: 800; padding: 2px 8px; }"
            "QPushButton:hover { background-color: rgba(245, 184, 46, 0.28); }"
        )
        self._clan_tag_pill.clicked.connect(lambda: self._switch_subtab(1))
        top_row.addWidget(self._clan_tag_pill)

        self._name_lbl = QLabel("—")
        self._name_lbl.setStyleSheet("font-size: 21px; font-weight: 800; color: #f8fafc; border: none;")
        self._name_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        top_row.addWidget(self._name_lbl)

        self._region_pill = QLabel("RU")
        self._region_pill.setStyleSheet(
            "background-color: #151c2e; border: 1px solid #2b3854; border-radius: 6px; "
            "color: #cbd5e1; font-size: 11px; font-weight: 800; padding: 3px 8px;"
        )
        top_row.addWidget(self._region_pill)

        self._alliance_pill = QLabel("Без группировки")
        self._alliance_pill.setStyleSheet(
            "background-color: #141c2c; border: 1px solid #334155; border-radius: 6px; "
            "color: #94a3b8; font-size: 11px; font-weight: 700; padding: 3px 10px;"
        )
        top_row.addWidget(self._alliance_pill)
        top_row.addStretch(1)

        self._status_lbl = QLabel("")
        self._status_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #94a3b8; border: none;")
        top_row.addWidget(self._status_lbl)
        hc_lay.addLayout(top_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)

        self._reg_date_lbl = QLabel("")
        self._reg_date_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 600; border: none;")
        self._reg_date_lbl.setVisible(False)
        meta_row.addWidget(self._reg_date_lbl)

        uuid_t = QLabel("UUID:")
        uuid_t.setStyleSheet("color: #64748b; font-size: 11px; font-weight: 700; border: none;")
        meta_row.addWidget(uuid_t)

        self._uuid_lbl = QLabel("—")
        self._uuid_lbl.setStyleSheet(
            "color: #94a3b8; font-family: Consolas, monospace; font-size: 11px; border: none;"
        )
        self._uuid_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        meta_row.addWidget(self._uuid_lbl)

        self._copy_uuid_btn = QPushButton("📋 Копировать")
        self._copy_uuid_btn.setStyleSheet(
            "QPushButton { background-color: #121826; border: 1px solid #26314a; border-radius: 5px; "
            "color: #cbd5e1; font-size: 11px; padding: 2px 8px; }"
            "QPushButton:hover { background-color: #1b253a; color: #ffffff; }"
        )
        self._copy_uuid_btn.clicked.connect(self._copy_uuid)
        meta_row.addWidget(self._copy_uuid_btn)
        meta_row.addStretch(1)
        hc_lay.addLayout(meta_row)

        self._bio_box = _CollapsibleTextBox("Описание профиля")
        self._bio_box.setVisible(False)
        hc_lay.addWidget(self._bio_box)

        pc_lay.addWidget(self._header_card)

        # 3b. Clean Sub-Tab Navigation Strip
        sub_bar = QHBoxLayout()
        sub_bar.setSpacing(6)
        self._subtab_btns: list[QPushButton] = []
        subtab_defs = [
            ("📊 Обзор", 0),
            ("🏰 Клан и история", 1),
            ("📈 Все показатели", 2),
        ]
        for label, idx in subtab_defs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.setStyleSheet(
                "QPushButton { background-color: #0c101a; border: 1px solid #1b2438; border-radius: 8px; "
                "color: #94a3b8; font-size: 12px; font-weight: 700; padding: 7px 16px; }"
                "QPushButton:hover { background-color: #131a2b; color: #eef2f9; }"
                "QPushButton:checked { background-color: #18233a; border-color: #f5b82e; color: #f8fafc; }"
            )
            btn.clicked.connect(lambda _c=False, i=idx: self._switch_subtab(i))
            sub_bar.addWidget(btn)
            self._subtab_btns.append(btn)
        sub_bar.addStretch(1)
        pc_lay.addLayout(sub_bar)

        # 3c. Sub-Pages Stack
        self._sub_stack = QStackedWidget()
        pc_lay.addWidget(self._sub_stack, 1)

        self._sub_stack.addWidget(self._build_overview_subtab())
        self._sub_stack.addWidget(self._build_clan_subtab())
        self._sub_stack.addWidget(self._build_all_stats_subtab())

        self._stack.addWidget(profile_container)
        self._stack.setCurrentIndex(0)

    def _make_scroll_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background-color: #080a10; border: none; }")
        scroll.viewport().setStyleSheet("background-color: #080a10;")
        host = QWidget()
        host.setMinimumWidth(0)
        host.setStyleSheet("background-color: #080a10;")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 4, 6, 14)
        lay.setSpacing(12)
        scroll.setWidget(host)
        return scroll, lay

    def _build_overview_subtab(self) -> QWidget:
        scroll, lay = self._make_scroll_page()

        # 6 Highlight KPI Tiles (3x2 grid)
        kpi_grid = QGridLayout()
        kpi_grid.setHorizontalSpacing(10)
        kpi_grid.setVerticalSpacing(10)

        self._kpi_playtime = _KpiTile("Наиграно", "#f5b82e")
        self._kpi_kills = _KpiTile("Убийства / Смерти", "#f8fafc")
        self._kpi_kd = _KpiTile("Соотношение K/D", "#38bdf8")
        self._kpi_accuracy = _KpiTile("Стрельба", "#60a5fa")
        self._kpi_pve = _KpiTile("PvE активность", "#4ade80")
        self._kpi_economy = _KpiTile("Макс. баланс", "#fbbf24")

        kpi_grid.addWidget(self._kpi_playtime, 0, 0)
        kpi_grid.addWidget(self._kpi_kills, 0, 1)
        kpi_grid.addWidget(self._kpi_kd, 0, 2)
        kpi_grid.addWidget(self._kpi_accuracy, 1, 0)
        kpi_grid.addWidget(self._kpi_pve, 1, 1)
        kpi_grid.addWidget(self._kpi_economy, 1, 2)
        for col in range(3):
            kpi_grid.setColumnStretch(col, 1)
        lay.addLayout(kpi_grid)

        self._overview_private_banner = QLabel(
            "🔒 Профиль скрыт настройками приватности или игровая статистика недоступна."
        )
        self._overview_private_banner.setAlignment(Qt.AlignCenter)
        self._overview_private_banner.setWordWrap(True)
        self._overview_private_banner.setStyleSheet(
            "background-color: #101522; border: 1px solid #2b3854; border-radius: 10px; "
            "color: #fbbf24; font-size: 13px; font-weight: 600; padding: 24px;"
        )
        self._overview_private_banner.setVisible(False)
        lay.addWidget(self._overview_private_banner)

        # 2-column executive summary cards
        self._overview_cards_host = QWidget()
        self._overview_cards_host.setStyleSheet("background: transparent;")
        oc_grid = QGridLayout(self._overview_cards_host)
        oc_grid.setContentsMargins(0, 0, 0, 0)
        oc_grid.setHorizontalSpacing(12)
        oc_grid.setVerticalSpacing(12)

        self._ov_combat_card = _KeyValueCard("⚔ Боевая сводка", "#f87171")
        self._ov_activity_card = _KeyValueCard("☣ Активность и Зона", "#4ade80")
        oc_grid.addWidget(self._ov_combat_card, 0, 0, Qt.AlignTop)
        oc_grid.addWidget(self._ov_activity_card, 0, 1, Qt.AlignTop)
        oc_grid.setColumnStretch(0, 1)
        oc_grid.setColumnStretch(1, 1)
        lay.addWidget(self._overview_cards_host)

        # Quick Clan Summary Strip on Overview
        self._ov_clan_bar = QFrame()
        self._ov_clan_bar.setObjectName("panelFrame")
        ocb = QHBoxLayout(self._ov_clan_bar)
        ocb.setContentsMargins(14, 10, 14, 10)
        ocb.setSpacing(10)

        self._ov_clan_lbl = QLabel("Клан: —")
        self._ov_clan_lbl.setWordWrap(True)
        self._ov_clan_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._ov_clan_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 600; border: none;")
        ocb.addWidget(self._ov_clan_lbl, 1)

        open_clan_btn = QPushButton("🏰 Клан и история →")
        open_clan_btn.clicked.connect(lambda: self._switch_subtab(1))
        ocb.addWidget(open_clan_btn)

        open_all_btn = QPushButton("📈 Все показатели →")
        open_all_btn.clicked.connect(lambda: self._switch_subtab(2))
        ocb.addWidget(open_all_btn)
        lay.addWidget(self._ov_clan_bar)

        lay.addStretch(1)
        return scroll

    def _build_clan_subtab(self) -> QWidget:
        scroll, lay = self._make_scroll_page()

        # 1. Current Clan Hero Card
        self._clan_card = QFrame()
        self._clan_card.setObjectName("panelFrame")
        cc_lay = QVBoxLayout(self._clan_card)
        cc_lay.setContentsMargins(16, 14, 16, 14)
        cc_lay.setSpacing(10)

        clan_top = QHBoxLayout()
        clan_top.setSpacing(10)

        self._clan_title_lbl = QLabel("Игрок не состоит в клане")
        self._clan_title_lbl.setStyleSheet("font-size: 16px; font-weight: 800; color: #f8fafc; border: none;")
        self._clan_title_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        clan_top.addWidget(self._clan_title_lbl)

        self._clan_rank_pill = QLabel("")
        self._clan_rank_pill.setVisible(False)
        self._clan_rank_pill.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.14); border: 1px solid rgba(56, 189, 248, 0.45); "
            "border-radius: 6px; color: #7dd3fc; font-size: 11px; font-weight: 700; padding: 2px 9px;"
        )
        clan_top.addWidget(self._clan_rank_pill)
        clan_top.addStretch(1)

        self._clan_tenure_lbl = QLabel("")
        self._clan_tenure_lbl.setStyleSheet("font-size: 12px; color: #94a3b8; font-weight: 600; border: none;")
        clan_top.addWidget(self._clan_tenure_lbl)
        cc_lay.addLayout(clan_top)

        self._clan_details_status = QLabel("")
        self._clan_details_status.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
        self._clan_details_status.setVisible(False)
        cc_lay.addWidget(self._clan_details_status)

        # Clan metadata grid
        self._clan_details_box = QFrame()
        self._clan_details_box.setStyleSheet(
            "QFrame { background-color: #090d16; border: 1px solid #181f30; border-radius: 8px; }"
        )
        cd_lay = QVBoxLayout(self._clan_details_box)
        cd_lay.setContentsMargins(14, 10, 14, 10)
        cd_lay.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        self._clan_field_lbls: dict[str, QLabel] = {}

        # Row 0: Leader (clickable button to open leader profile!) + Level
        k_lead = QLabel("Лидер:")
        k_lead.setStyleSheet("color: #7c879e; font-size: 11px; font-weight: 700; border: none;")
        self._clan_leader_btn = QPushButton("—")
        self._clan_leader_btn.setCursor(Qt.PointingHandCursor)
        self._clan_leader_btn.setToolTip("Открыть профиль лидера клана")
        self._clan_leader_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #38bdf8; "
            "font-size: 12px; font-weight: 700; padding: 0; text-align: left; }"
            "QPushButton:hover { color: #7dd3fc; text-decoration: underline; }"
            "QPushButton:disabled { color: #94a3b8; }"
        )
        self._clan_leader_btn.clicked.connect(self._open_clan_leader)
        grid.addWidget(k_lead, 0, 0)
        grid.addWidget(self._clan_leader_btn, 0, 1, Qt.AlignLeft)

        clan_fields = [
            ("level", "Уровень:", 0, 2),
            ("level_points", "Очки уровня:", 1, 0),
            ("member_count", "Участников:", 1, 2),
            ("registration_time", "Создан:", 2, 0),
            ("alliance", "Фракция клана:", 2, 2),
        ]
        for key, label_txt, row, col in clan_fields:
            k_lbl = QLabel(label_txt)
            k_lbl.setStyleSheet("color: #7c879e; font-size: 11px; font-weight: 700; border: none;")
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet("color: #eef2f9; font-size: 12px; font-weight: 600; border: none;")
            v_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(k_lbl, row, col)
            grid.addWidget(v_lbl, row, col + 1)
            self._clan_field_lbls[key] = v_lbl
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        cd_lay.addLayout(grid)

        self._clan_desc_box = _CollapsibleTextBox("Описание клана")
        self._clan_desc_box.setVisible(False)
        cd_lay.addWidget(self._clan_desc_box)

        cc_lay.addWidget(self._clan_details_box)
        lay.addWidget(self._clan_card)

        # 2. Two-column Clan Activity (API) + Local Clan History Timeline
        mid_grid = QGridLayout()
        mid_grid.setHorizontalSpacing(12)
        mid_grid.setVerticalSpacing(12)

        self._clan_activity_card = _KeyValueCard("⚔ Клановая активность (API)", "#f5b82e")
        mid_grid.addWidget(self._clan_activity_card, 0, 0, Qt.AlignTop)

        # Clan History Timeline Card
        hist_card = QFrame()
        hist_card.setObjectName("kvCard")
        hist_card.setStyleSheet(
            "QFrame#kvCard { background-color: #0c101a; border: 1px solid #1a2236; border-radius: 10px; }"
        )
        hc_outer = QVBoxLayout(hist_card)
        hc_outer.setContentsMargins(0, 0, 0, 10)
        hc_outer.setSpacing(0)

        h_hdr = QFrame()
        h_hdr.setStyleSheet(
            "QFrame { background-color: #101625; border-bottom: 1px solid #1b2438; "
            "border-top: 2px solid #38bdf8; border-top-left-radius: 9px; border-top-right-radius: 9px; }"
        )
        hhl = QHBoxLayout(h_hdr)
        hhl.setContentsMargins(14, 9, 14, 9)
        h_title = QLabel("🕒 История кланов игрока")
        h_title.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: 800; border: none; background: transparent;")
        hhl.addWidget(h_title)
        hhl.addStretch(1)
        hc_outer.addWidget(h_hdr)

        self._clan_hist_lay = QVBoxLayout()
        self._clan_hist_lay.setContentsMargins(12, 8, 12, 4)
        self._clan_hist_lay.setSpacing(6)
        hc_outer.addLayout(self._clan_hist_lay)

        hist_note = QLabel(
            "ℹ EXBO API отдаёт только текущий клан. История смен клана и ранга автоматически "
            "сохраняется локально при каждой проверке игрока."
        )
        hist_note.setWordWrap(True)
        hist_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        hist_note.setStyleSheet("color: #64748b; font-size: 11px; padding: 4px 12px 2px 12px; border: none;")
        hc_outer.addWidget(hist_note)

        mid_grid.addWidget(hist_card, 0, 1, Qt.AlignTop)
        mid_grid.setColumnStretch(0, 1)
        mid_grid.setColumnStretch(1, 1)
        lay.addLayout(mid_grid)

        # 3. Clan Roster Section (lazy load via GET /{region}/clan/{clan-id}/members)
        self._roster_card = QFrame()
        self._roster_card.setObjectName("panelFrame")
        rc_lay = QVBoxLayout(self._roster_card)
        rc_lay.setContentsMargins(14, 12, 14, 12)
        rc_lay.setSpacing(8)

        r_top = QHBoxLayout()
        r_lbl = QLabel("👥 СОСТАВ КЛАНА")
        r_lbl.setStyleSheet("color: #f5b82e; font-size: 11px; font-weight: 800; letter-spacing: 0.8px; border: none;")
        r_top.addWidget(r_lbl)
        r_top.addStretch(1)

        self._load_roster_btn = QPushButton("Загрузить состав клана")
        self._load_roster_btn.clicked.connect(self._fetch_clan_members)
        r_top.addWidget(self._load_roster_btn)
        rc_lay.addLayout(r_top)

        self._roster_status_lbl = QLabel("")
        self._roster_status_lbl.setWordWrap(True)
        self._roster_status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
        self._roster_status_lbl.setVisible(False)
        rc_lay.addWidget(self._roster_status_lbl)

        self._roster_table = QTableWidget(0, 4)
        self._roster_table.setHorizontalHeaderLabels(["Игрок", "Ранг", "В клане с", "Стаж"])
        self._roster_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._roster_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._roster_table.verticalHeader().setVisible(False)
        self._roster_table.setVisible(False)
        self._roster_table.cellDoubleClicked.connect(self._on_roster_double_click)
        rh = self._roster_table.horizontalHeader()
        rh.setSectionResizeMode(0, QHeaderView.Stretch)
        rh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        rh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        rh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        rc_lay.addWidget(self._roster_table)

        lay.addWidget(self._roster_card)
        lay.addStretch(1)
        return scroll

    def _build_all_stats_subtab(self) -> QWidget:
        scroll, lay = self._make_scroll_page()

        # Clean Filter Toolbar with high-contrast category pills
        stats_bar = QFrame()
        stats_bar.setObjectName("panelFrame")
        sb_lay = FlowLayout(stats_bar, h_spacing=8, v_spacing=6)
        sb_lay.setContentsMargins(12, 9, 12, 9)

        pill_qss = (
            "QPushButton { background-color: #0e1422; border: 1px solid #1f2a40; border-radius: 7px; "
            "color: #94a3b8; font-size: 11px; font-weight: 700; padding: 4px 9px; }"
            "QPushButton:hover { background-color: #162035; border-color: #334566; color: #f8fafc; }"
            "QPushButton:checked { background-color: #f5b82e; border-color: #f5b82e; color: #090b10; }"
        )
        self._cat_btns: dict[str, QPushButton] = {}
        cat_defs = [("all", "Все")] + [(k, STAT_CATEGORY_SHORT[k]) for k in STAT_CATEGORY_ORDER]
        for key, lbl in cat_defs:
            btn = QPushButton(lbl)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(pill_qss)
            btn.clicked.connect(lambda _c=False, k=key: self._set_stat_category(k))
            sb_lay.addWidget(btn)
            self._cat_btns[key] = btn

        self._hide_zeros_chk = QPushButton("👁 Скрыть нулевые")
        self._hide_zeros_chk.setCheckable(True)
        self._hide_zeros_chk.setChecked(True)
        self._hide_zeros_chk.setCursor(Qt.PointingHandCursor)
        self._hide_zeros_chk.setToolTip("Скрыть показатели со значением 0, чтобы не захламлять экран")
        self._hide_zeros_chk.setStyleSheet(
            "QPushButton { background-color: #0e1422; border: 1px solid #1f2a40; border-radius: 7px; "
            "color: #7c879e; font-size: 11px; font-weight: 700; padding: 5px 11px; }"
            "QPushButton:hover { border-color: #334566; color: #eef2f9; }"
            "QPushButton:checked { background-color: rgba(56, 189, 248, 0.14); border-color: rgba(56, 189, 248, 0.55); color: #7dd3fc; }"
        )
        self._hide_zeros_chk.toggled.connect(self._render_stats_cards)
        sb_lay.addWidget(self._hide_zeros_chk)

        self._stat_filter_inp = QLineEdit()
        self._stat_filter_inp.setPlaceholderText("Поиск показателя...")
        self._stat_filter_inp.setFixedWidth(165)
        self._stat_filter_inp.setClearButtonEnabled(True)
        self._stat_filter_inp.textChanged.connect(self._render_stats_cards)
        sb_lay.addWidget(self._stat_filter_inp)

        lay.addWidget(stats_bar)

        self._private_banner = QLabel(
            "🔒 Профиль скрыт настройками приватности или игровая статистика недоступна."
        )
        self._private_banner.setAlignment(Qt.AlignCenter)
        self._private_banner.setWordWrap(True)
        self._private_banner.setStyleSheet(
            "background-color: #101522; border: 1px solid #2b3854; border-radius: 10px; "
            "color: #fbbf24; font-size: 13px; font-weight: 600; padding: 28px;"
        )
        self._private_banner.setVisible(False)
        lay.addWidget(self._private_banner)

        self._cards_host = QWidget()
        self._cards_host.setStyleSheet("background: transparent;")
        self._cards_lay = QVBoxLayout(self._cards_host)
        self._cards_lay.setContentsMargins(0, 4, 0, 0)
        self._cards_lay.setSpacing(14)
        lay.addWidget(self._cards_host)

        self._no_match_lbl = QLabel("По выбранному фильтру показателей не найдено.")
        self._no_match_lbl.setAlignment(Qt.AlignCenter)
        self._no_match_lbl.setStyleSheet("color: #64748b; font-size: 12px; padding: 20px;")
        self._no_match_lbl.setVisible(False)
        lay.addWidget(self._no_match_lbl)

        lay.addStretch(1)
        return scroll

    def _build_message_page(self, icon_text: str, title: str, subtitle: str, accent: str) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setAlignment(Qt.AlignCenter)
        lay.setContentsMargins(24, 24, 24, 24)

        ico = QLabel(icon_text)
        ico.setAlignment(Qt.AlignCenter)
        ico.setStyleSheet("font-size: 34px;")
        lay.addWidget(ico)

        t_lbl = QLabel(title)
        t_lbl.setAlignment(Qt.AlignCenter)
        t_lbl.setStyleSheet(f"font-size: 16px; font-weight: 800; color: {accent}; margin-top: 6px;")
        lay.addWidget(t_lbl)

        s_lbl = QLabel(subtitle)
        s_lbl.setAlignment(Qt.AlignCenter)
        s_lbl.setWordWrap(True)
        s_lbl.setMaximumWidth(480)
        s_lbl.setStyleSheet("font-size: 12px; color: #7c879e; margin-top: 4px;")
        lay.addWidget(s_lbl)
        return page

    def _switch_subtab(self, idx: int) -> None:
        self._sub_stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._subtab_btns):
            btn.setChecked(i == idx)

    # ── Lifecycle Hooks ──────────────────────────────────────────────────────

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._update_mode_badge()

    def on_context_changed(self) -> None:
        self._sync_region_from_config()
        self._update_mode_badge()

    def shutdown(self) -> None:
        self._stop_workers()

    def _sync_region_from_config(self) -> None:
        reg = (self.config.region or "ru").strip().lower()
        idx = self._region_cb.findData(reg)
        if idx >= 0:
            self._region_cb.setCurrentIndex(idx)

    def _update_mode_badge(self) -> None:
        if self.config.mode == "demo":
            self._mode_badge.setText("DEMO API")
            self._mode_badge.setToolTip(
                "Активен Demo API. Для реальных профилей игроков переключитесь на Prod API в «⚙ API»."
            )
            self._mode_badge.setStyleSheet(
                "background-color: rgba(245, 184, 46, 0.14); border: 1px solid rgba(245, 184, 46, 0.45); "
                "color: #fbbf24; font-size: 10px; font-weight: 800; padding: 3px 8px; border-radius: 6px;"
            )
        else:
            self._mode_badge.setText("PROD API")
            self._mode_badge.setToolTip("Используется Prod API с вашими OAuth-ключами.")
            self._mode_badge.setStyleSheet(
                "background-color: rgba(34, 197, 94, 0.14); border: 1px solid rgba(34, 197, 94, 0.45); "
                "color: #4ade80; font-size: 10px; font-weight: 800; padding: 3px 8px; border-radius: 6px;"
            )

    def _stop_workers(self) -> None:
        for w in (self._profile_worker, self._clan_worker, self._members_worker):
            if w is not None:
                w.cancel()
                if w.isRunning():
                    w.wait(1500)
        self._profile_worker = None
        self._clan_worker = None
        self._members_worker = None

    # ── Search & Fetch ───────────────────────────────────────────────────────

    def search_player(self, nickname: str | None = None, region: str | None = None) -> None:
        if isinstance(nickname, str):
            self._nick_inp.setText(nickname)
        if isinstance(region, str):
            idx = self._region_cb.findData(region.strip().lower())
            if idx >= 0:
                self._region_cb.setCurrentIndex(idx)

        char_name = self._nick_inp.text().strip()
        reg = str(self._region_cb.currentData() or self.config.region or "ru").strip().lower()
        if not char_name:
            self._show_error("error", "Укажите никнейм", "Введите никнейм игрока в поле поиска.")
            return

        if self.config.mode == "prod" and self._on_ensure_credentials is not None:
            if not self._on_ensure_credentials():
                return

        self._start_profile_fetch(reg, char_name)

    def refresh_current(self) -> None:
        if self._current_profile is not None:
            self._start_profile_fetch(self._current_profile.region, self._current_profile.username)
        elif self._nick_inp.text().strip():
            self.search_player()

    def _start_profile_fetch(self, region: str, character: str) -> None:
        for w in (self._profile_worker, self._clan_worker, self._members_worker):
            if w is not None:
                w.cancel()

        self._request_seq += 1
        req_id = self._request_seq

        self._search_btn.setEnabled(False)
        self._refresh_btn.setEnabled(False)
        self._loading_lbl.setText(f"⏳ Загрузка профиля «{character}» ({region.upper()})...")
        self._stack.setCurrentIndex(1)
        if self._on_status is not None:
            self._on_status(f"Игрок: запрос профиля «{character}» ({region.upper()})...")

        worker = _ProfileFetchWorker(req_id, self.api, region, character, parent=self)
        worker.finished_profile.connect(self._on_profile_loaded)
        worker.failed_profile.connect(self._on_profile_failed)
        self._profile_worker = worker
        worker.start()

    def _on_profile_loaded(self, request_id: int, profile: PlayerProfile) -> None:
        if request_id != self._request_seq:
            return
        self._search_btn.setEnabled(True)
        self._refresh_btn.setEnabled(True)
        self._current_profile = profile

        clan_tag = profile.clan.tag if profile.clan else ""
        self._recent_entries = record_recent_player(
            self._recent_entries,
            name=profile.username,
            region=profile.region,
            alliance_ru=profile.alliance_ru,
            clan_tag=clan_tag,
        )
        save_recent_players(self._history_path, self._recent_entries)
        self._rebuild_recent_chips()

        self._current_clan_history = record_player_clan_snapshot(self._clan_history_path, profile)

        self._render_profile(profile)
        self._stack.setCurrentIndex(3)

        # Automatically fetch full clan info in the background if not embedded yet
        if profile.clan is not None and profile.clan.clan_id:
            info = profile.clan.info
            if info is None or (not info.leader and info.member_count is None and info.level is None):
                self._fetch_clan_info_bg(profile.region, profile.clan.clan_id)

        if self._on_status is not None:
            self._on_status(
                f"Игрок: загружен профиль «{profile.username}» ({profile.region.upper()}), "
                f"показателей статистики: {len(profile.stats)}."
            )

    def _on_profile_failed(self, request_id: int, error_kind: str, message: str) -> None:
        if request_id != self._request_seq:
            return
        self._search_btn.setEnabled(True)
        self._refresh_btn.setEnabled(self._current_profile is not None)

        titles = {
            "not_found": "Игрок не найден",
            "private": "Профиль скрыт",
            "auth": "Нет доступа к API",
            "rate_limit": "Превышен лимит запросов",
            "error": "Ошибка загрузки профиля",
        }
        title = titles.get(error_kind, "Ошибка загрузки профиля")
        self._show_error(error_kind, title, message)
        if self._on_status is not None:
            self._on_status(f"Игрок: {message}")

    def _show_error(self, error_kind: str, title: str, message: str) -> None:
        icons = {
            "not_found": ("🔎", "#f5b82e"),
            "private": ("🔒", "#fbbf24"),
            "auth": ("🔑", "#f87171"),
            "rate_limit": ("⏱", "#fb923c"),
            "error": ("⚠", "#f87171"),
        }
        ico, color = icons.get(error_kind, ("⚠", "#f87171"))
        self._err_icon_lbl.setText(ico)
        self._err_title_lbl.setText(title)
        self._err_title_lbl.setStyleSheet(f"font-size: 15px; font-weight: 800; color: {color}; border: none;")
        self._err_msg_lbl.setText(message)
        self._stack.setCurrentIndex(2)

    # ── Profile Rendering ────────────────────────────────────────────────────

    def _render_profile(self, profile: PlayerProfile) -> None:
        # 1. Hero Header
        ac = profile.alliance_color
        self._header_card.setStyleSheet(
            f"QFrame#heroCard {{ background-color: #0c101a; border: 1px solid #1b2438; "
            f"border-left: 4px solid {ac}; border-radius: 10px; }}"
        )

        if profile.clan and profile.clan.tag:
            self._clan_tag_pill.setText(f"[{profile.clan.tag}]")
            self._clan_tag_pill.setVisible(True)
        else:
            self._clan_tag_pill.setVisible(False)

        self._name_lbl.setText(profile.username or "—")
        self._region_pill.setText(profile.region.upper())

        self._alliance_pill.setText(profile.alliance_ru)
        self._alliance_pill.setStyleSheet(
            f"background-color: #111827; border: 1px solid {ac}; border-radius: 6px; "
            f"color: {ac}; font-size: 11px; font-weight: 700; padding: 3px 10px;"
        )

        st_text, st_color = format_status_display(profile.status, profile.last_login)
        self._status_lbl.setText(st_text)
        self._status_lbl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {st_color}; border: none;")

        if profile.registration_time:
            reg_d = format_iso_date(profile.registration_time, include_time=False)
            reg_age = format_elapsed_since(profile.registration_time)
            self._reg_date_lbl.setText(f"В Зоне с {reg_d} ({reg_age})  •")
            self._reg_date_lbl.setVisible(True)
        else:
            self._reg_date_lbl.setVisible(False)

        self._uuid_lbl.setText(profile.uuid or "—")
        self._copy_uuid_btn.setEnabled(bool(profile.uuid))
        self._copy_uuid_btn.setText("📋 Копировать")
        self._bio_box.set_text(extract_profile_bio(profile.status))

        is_pinned = any(
            e.pinned and e.name.lower() == profile.username.lower() and e.region.lower() == profile.region.lower()
            for e in self._recent_entries
        )
        self._pin_btn.setEnabled(True)
        self._pin_btn.setChecked(is_pinned)
        self._pin_btn.setText("★ В закладках" if is_pinned else "☆ В закладки")

        # 2. Overview Sub-Tab
        self._render_overview(profile)

        # 3. Clan & History Sub-Tab
        self._render_clan_tab(profile)

        # 4. All Stats Sub-Tab
        if profile.is_private or not profile.has_stats:
            self._private_banner.setVisible(True)
            self._cards_host.setVisible(False)
            self._no_match_lbl.setVisible(False)
            self._clear_stat_cards()
            self._visible_stat_count = 0
        else:
            self._private_banner.setVisible(False)
            self._cards_host.setVisible(True)
            self._render_stats_cards()

    def _render_overview(self, profile: PlayerProfile) -> None:
        if profile.playtime_ms is not None:
            total_h = int(max(0, profile.playtime_ms) // 3_600_000)
            days, rem_h = divmod(total_h, 24)
            pt_main = f"{format_number(total_h)} ч" if total_h >= 1 else format_duration_ms(profile.playtime_ms)
            pt_sub = f"{days} дн. {rem_h} ч в Зоне" if days > 0 else ""
            self._kpi_playtime.set_data(pt_main, pt_sub)
        else:
            self._kpi_playtime.set_data("—", "")

        kills = profile.kills
        deaths = profile.deaths
        assists = profile.find_numeric_stat(ASSISTS_STAT_IDS)
        if kills is not None or deaths is not None:
            k_txt = format_number(kills) if kills is not None else "—"
            d_txt = format_number(deaths) if deaths is not None else "—"
            a_sub = f"Помощь в убийстве: {format_number(int(assists))}" if assists is not None else ""
            self._kpi_kills.set_data(f"{k_txt} / {d_txt}", a_sub)
        else:
            self._kpi_kills.set_data("—", "")

        kd = profile.kd_ratio
        max_ser = profile.find_numeric_stat(frozenset({"max-kil-ser"}))
        if kd is not None:
            kd_col = "#4ade80" if kd >= 1.5 else ("#38bdf8" if kd >= 1.0 else "#fbbf24")
            ser_sub = f"Макс. серия: {format_number(int(max_ser))}" if max_ser is not None and max_ser > 0 else ""
            self._kpi_kd.set_data(f"{kd:.2f}", ser_sub, accent=kd_col)
        else:
            self._kpi_kd.set_data("—", "")

        acc = profile.accuracy_pct
        hs = profile.headshot_pct
        if acc is not None:
            hs_sub = f"В голову: {hs:.1f}%" if hs is not None else ""
            self._kpi_accuracy.set_data(f"{acc:.1f}%", hs_sub)
        else:
            self._kpi_accuracy.set_data("—", "")

        muts = profile.mutants_killed
        arts = profile.artefacts_collected
        if muts is not None:
            art_sub = f"Артефактов: {format_number(arts)}" if arts is not None else ""
            self._kpi_pve.set_data(f"{format_number(muts)} мут.", art_sub)
        elif arts is not None:
            self._kpi_pve.set_data(f"{format_number(arts)} арт.", "")
        else:
            self._kpi_pve.set_data("—", "")

        max_mon = profile.max_money
        ach = profile.find_numeric_stat(frozenset({"ach-gai"}))
        if max_mon is not None:
            ach_sub = f"Достижений: {format_number(int(ach))}" if ach is not None else ""
            self._kpi_economy.set_data(f"{format_number(max_mon)} ₽", ach_sub)
        elif ach is not None:
            self._kpi_economy.set_data(f"{format_number(int(ach))} дост.", "")
        else:
            self._kpi_economy.set_data("—", "")

        if profile.is_private or not profile.has_stats:
            self._overview_private_banner.setVisible(True)
            self._overview_cards_host.setVisible(False)
        else:
            self._overview_private_banner.setVisible(False)
            self._overview_cards_host.setVisible(True)
            by_id = {s.stat_id.lower(): s for s in profile.stats}

            combat_keys = [
                "calc-kda",
                "max-kil-ser",
                "dam-dea-pla",
                "calc-dmg-kill",
                "calc-dmg-ratio",
                "calc-acc",
                "calc-hs",
                "kni-kil",
                "exp-kil",
            ]
            combat_rows: list[tuple[str, str, str, bool]] = []
            for k in combat_keys:
                st = by_id.get(k)
                if st is not None and not st.is_zero:
                    combat_rows.append((st.label_ru, st.formatted_value, f"Ключ: {st.stat_id}", False))
            if not combat_rows:
                combat_rows.append(("Нет боевых данных", "—", "", True))
            self._ov_combat_card.set_rows(combat_rows)

            act_keys = [
                "mut-kil",
                "npc-kil",
                "art-col",
                "sgn-fnd",
                "mining-count",
                "dun-pas",
                "completed-ops",
                "dis-on-foo",
                "calc-upg-rate",
            ]
            act_rows: list[tuple[str, str, str, bool]] = []
            for k in act_keys:
                st = by_id.get(k)
                if st is not None and not st.is_zero:
                    act_rows.append((st.label_ru, st.formatted_value, f"Ключ: {st.stat_id}", False))
            if not act_rows:
                act_rows.append(("Нет данных активности", "—", "", True))
            self._ov_activity_card.set_rows(act_rows)

        # Quick clan bar on Overview
        if profile.clan is not None:
            tag = f"[{profile.clan.tag}] " if profile.clan.tag else ""
            tenure = format_elapsed_since(profile.clan.join_time) if profile.clan.join_time else ""
            t_part = f" • Стаж: {tenure}" if tenure and tenure != "—" else ""
            self._ov_clan_lbl.setText(
                f"🏰 Текущий клан: {tag}{profile.clan.name or profile.clan.clan_id} ({profile.clan.rank_ru}){t_part}"
            )
        else:
            self._ov_clan_lbl.setText("🏰 Игрок сейчас не состоит в клане")

    def _render_clan_tab(self, profile: PlayerProfile) -> None:
        # Reset roster table for new player
        self._roster_table.setVisible(False)
        self._roster_table.setRowCount(0)
        self._roster_status_lbl.setVisible(False)

        if profile.clan is not None:
            tag = f"[{profile.clan.tag}] " if profile.clan.tag else ""
            self._clan_title_lbl.setText(f"{tag}{profile.clan.name or profile.clan.clan_id}")
            self._clan_rank_pill.setText(f"Ранг: {profile.clan.rank_ru}")
            self._clan_rank_pill.setVisible(True)
            if profile.clan.join_time:
                jt = format_iso_date(profile.clan.join_time, include_time=False)
                tenure = format_elapsed_since(profile.clan.join_time)
                self._clan_tenure_lbl.setText(f"В клане с {jt} • Стаж: {tenure}")
            else:
                self._clan_tenure_lbl.setText("")

            self._clan_details_box.setVisible(True)
            self._roster_card.setVisible(bool(profile.clan.clan_id))
            self._load_roster_btn.setEnabled(bool(profile.clan.clan_id))
            self._load_roster_btn.setText("Загрузить состав клана")

            if profile.clan.info is not None:
                self._clan_details_status.setVisible(False)
                self._populate_clan_details(profile.clan.info)
            else:
                self._clan_leader_btn.setText("—")
                self._clan_leader_btn.setEnabled(False)
                for lbl in self._clan_field_lbls.values():
                    lbl.setText("—")
                self._clan_desc_box.set_text("")
        else:
            self._clan_title_lbl.setText("Игрок сейчас не состоит в клане")
            self._clan_rank_pill.setVisible(False)
            self._clan_tenure_lbl.setText("")
            self._clan_details_status.setVisible(False)
            self._clan_details_box.setVisible(False)
            self._roster_card.setVisible(False)

        # Clan Activity Stats (from API)
        act_pairs = build_clan_activity_summary(profile)
        if act_pairs:
            self._clan_activity_card.set_rows([(k, v, "", v in ("0", "—")) for k, v in act_pairs])
        else:
            self._clan_activity_card.set_rows([("Нет данных о клановой активности", "—", "", True)])

        # Local Clan History Timeline
        while self._clan_hist_lay.count():
            item = self._clan_hist_lay.takeAt(0)
            if item is not None:
                w = item.widget()
                if w is not None:
                    w.deleteLater()

        if not self._current_clan_history:
            empty_h = QLabel("Пока нет записей в истории.")
            empty_h.setStyleSheet("color: #64748b; font-size: 12px; padding: 6px; border: none;")
            self._clan_hist_lay.addWidget(empty_h)
        else:
            for ev in self._current_clan_history[:12]:
                row_f = QFrame()
                row_f.setStyleSheet(
                    "QFrame { background-color: #090d16; border: 1px solid #181f30; border-radius: 7px; }"
                )
                rl = QHBoxLayout(row_f)
                rl.setContentsMargins(10, 7, 10, 7)
                rl.setSpacing(8)

                badge_txt, badge_col = _EVENT_BADGES.get(ev.event_type, ("Запись", "#94a3b8"))
                b_lbl = QLabel(badge_txt)
                b_lbl.setStyleSheet(
                    f"background-color: #111827; border: 1px solid {badge_col}; border-radius: 5px; "
                    f"color: {badge_col}; font-size: 10px; font-weight: 800; padding: 1px 6px;"
                )
                rl.addWidget(b_lbl, 0, Qt.AlignTop)

                if ev.clan_name or ev.clan_tag:
                    t_pfx = f"[{ev.clan_tag}] " if ev.clan_tag else ""
                    desc = f"{t_pfx}{ev.clan_name or ev.clan_id}"
                    if ev.rank_ru:
                        desc += f" ({ev.rank_ru})"
                else:
                    desc = f"Без клана ({ev.alliance_ru or '—'})"

                d_lbl = QLabel(desc)
                d_lbl.setWordWrap(True)
                d_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                d_lbl.setStyleSheet("color: #eef2f9; font-size: 12px; font-weight: 600; border: none; background: transparent;")
                rl.addWidget(d_lbl, 1)

                dt_txt = format_iso_date(ev.observed_at, include_time=False)
                dt_lbl = QLabel(dt_txt)
                dt_lbl.setStyleSheet("color: #64748b; font-size: 11px; border: none; background: transparent;")
                rl.addWidget(dt_lbl, 0, Qt.AlignTop)

                self._clan_hist_lay.addWidget(row_f)

    # ── All Stats Cards ──────────────────────────────────────────────────────

    def _set_stat_category(self, category: str) -> None:
        self._selected_stat_cat = category
        for key, btn in self._cat_btns.items():
            btn.setChecked(key == category)
        self._render_stats_cards()

    def _clear_stat_cards(self) -> None:
        while self._cards_lay.count():
            item = self._cards_lay.takeAt(0)
            if item is not None:
                w = item.widget()
                if w is not None:
                    w.deleteLater()

    def _render_stats_cards(self) -> None:
        self._clear_stat_cards()
        profile = self._current_profile
        if profile is None or not profile.has_stats:
            self._visible_stat_count = 0
            self._no_match_lbl.setVisible(False)
            return

        hide_zeros = self._hide_zeros_chk.isChecked()
        query = self._stat_filter_inp.text().strip().lower()
        grouped = profile.stats_by_category(hide_zeros=hide_zeros)
        cats = STAT_CATEGORY_ORDER if self._selected_stat_cat == "all" else (self._selected_stat_cat,)

        active_sections: list[tuple[str, list[StatEntry]]] = []
        total_rows = 0
        for cat in cats:
            entries = grouped.get(cat, [])
            if query:
                entries = [
                    e
                    for e in entries
                    if query in f"{e.label_ru} {e.stat_id} {e.formatted_value}".lower()
                ]
            if entries:
                active_sections.append((cat, entries))
                total_rows += len(entries)

        self._visible_stat_count = total_rows
        if not active_sections:
            self._cards_host.setVisible(False)
            self._no_match_lbl.setVisible(True)
            return

        self._no_match_lbl.setVisible(False)
        self._cards_host.setVisible(True)

        for cat_key, entries in active_sections:
            section = _StatSectionWidget(cat_key, entries, parent=self._cards_host)
            self._cards_lay.addWidget(section)

    # ── Clan Info & Roster Async Fetches ─────────────────────────────────────

    def _fetch_clan_info_bg(self, region: str, clan_id: str) -> None:
        if self._clan_worker is not None:
            self._clan_worker.cancel()
        self._clan_request_seq += 1
        req_id = self._clan_request_seq
        self._clan_details_status.setText("⏳ Загрузка подробностей о клане...")
        self._clan_details_status.setVisible(True)

        worker = _ClanFetchWorker(req_id, self.api, region, clan_id, parent=self)
        worker.finished_clan.connect(self._on_clan_loaded)
        worker.failed_clan.connect(self._on_clan_failed)
        self._clan_worker = worker
        worker.start()

    def _on_clan_loaded(self, request_id: int, info: ClanInfo) -> None:
        if request_id != self._clan_request_seq:
            return
        if self._current_profile is not None and self._current_profile.clan is not None:
            self._current_profile.clan.info = info
        self._clan_details_status.setVisible(False)
        self._populate_clan_details(info)

    def _on_clan_failed(self, request_id: int, message: str) -> None:
        if request_id != self._clan_request_seq:
            return
        self._clan_details_status.setText(f"⚠ Не удалось загрузить данные клана: {message}")
        self._clan_details_status.setVisible(True)

    def _populate_clan_details(self, info: ClanInfo) -> None:
        _, ally_ru, _ = resolve_alliance(info.alliance)
        if info.leader:
            self._clan_leader_btn.setText(f"👤 {info.leader}")
            self._clan_leader_btn.setEnabled(True)
        else:
            self._clan_leader_btn.setText("—")
            self._clan_leader_btn.setEnabled(False)

        self._clan_field_lbls["level"].setText(str(info.level) if info.level is not None else "—")
        self._clan_field_lbls["level_points"].setText(
            format_number(info.level_points) if info.level_points is not None else "—"
        )
        self._clan_field_lbls["member_count"].setText(
            format_number(info.member_count) if info.member_count is not None else "—"
        )
        if info.registration_time:
            reg_d = format_iso_date(info.registration_time, include_time=False)
            age = format_elapsed_since(info.registration_time)
            self._clan_field_lbls["registration_time"].setText(f"{reg_d} ({age})")
        else:
            self._clan_field_lbls["registration_time"].setText("—")
        self._clan_field_lbls["alliance"].setText(ally_ru if info.alliance else "—")
        self._clan_desc_box.set_text(info.description)

    def _open_clan_leader(self) -> None:
        if self._current_profile is None or self._current_profile.clan is None:
            return
        info = self._current_profile.clan.info
        if info is not None and info.leader:
            self.search_player(info.leader, self._current_profile.region)

    def _fetch_clan_members(self) -> None:
        if self._current_profile is None or self._current_profile.clan is None:
            return
        cid = self._current_profile.clan.clan_id
        if not cid:
            return
        if self._members_worker is not None:
            self._members_worker.cancel()
        self._members_request_seq += 1
        req_id = self._members_request_seq
        self._load_roster_btn.setEnabled(False)
        self._roster_status_lbl.setText("⏳ Загрузка состава клана...")
        self._roster_status_lbl.setVisible(True)

        worker = _ClanMembersWorker(req_id, self.api, self._current_profile.region, cid, parent=self)
        worker.finished_members.connect(self._on_members_loaded)
        worker.failed_members.connect(self._on_members_failed)
        self._members_worker = worker
        worker.start()

    def _on_members_loaded(self, request_id: int, members: list[ClanMemberRecord]) -> None:
        if request_id != self._members_request_seq:
            return
        self._load_roster_btn.setEnabled(True)
        self._load_roster_btn.setText("↻ Обновить состав")
        if not members:
            self._roster_status_lbl.setText("Список участников пуст или скрыт.")
            self._roster_status_lbl.setVisible(True)
            self._roster_table.setVisible(False)
            return

        self._roster_status_lbl.setText(
            f"Участников: {len(members)} • Двойной клик по игроку открывает его профиль."
        )
        self._roster_status_lbl.setVisible(True)
        self._roster_table.setRowCount(len(members))
        for r_idx, m in enumerate(members):
            c0 = QTableWidgetItem(m.name)
            c0.setForeground(QColor("#f8fafc"))
            self._roster_table.setItem(r_idx, 0, c0)

            c1 = QTableWidgetItem(m.rank_ru)
            c1.setForeground(QColor("#fbbf24" if m.rank.upper() == "LEADER" else "#cbd5e1"))
            self._roster_table.setItem(r_idx, 1, c1)

            jt = format_iso_date(m.join_time, include_time=False) if m.join_time else "—"
            self._roster_table.setItem(r_idx, 2, QTableWidgetItem(jt))

            ten = format_elapsed_since(m.join_time) if m.join_time else "—"
            self._roster_table.setItem(r_idx, 3, QTableWidgetItem(ten))
            self._roster_table.setRowHeight(r_idx, 27)

        self._roster_table.setMinimumHeight(min(360, max(160, 34 + len(members) * 27)))
        self._roster_table.setVisible(True)

    def _on_members_failed(self, request_id: int, message: str) -> None:
        if request_id != self._members_request_seq:
            return
        self._load_roster_btn.setEnabled(True)
        self._roster_status_lbl.setText(f"ℹ {message}")
        self._roster_status_lbl.setVisible(True)

    def _on_roster_double_click(self, row: int, _col: int) -> None:
        item = self._roster_table.item(row, 0)
        if item is not None and self._current_profile is not None:
            nick = item.text().strip()
            if nick:
                self.search_player(nick, self._current_profile.region)

    # ── Clipboard & History / Bookmarks ──────────────────────────────────────

    def _copy_uuid(self) -> None:
        if self._current_profile is None or not self._current_profile.uuid:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._current_profile.uuid)
        self._copy_uuid_btn.setText("✓ Скопировано")
        QTimer.singleShot(1400, lambda: self._copy_uuid_btn.setText("📋 Копировать"))
        if self._on_status is not None:
            self._on_status(f"UUID игрока «{self._current_profile.username}» скопирован в буфер обмена.")

    def _toggle_current_pin(self) -> None:
        if self._current_profile is None:
            return
        self._recent_entries = toggle_pin_player(
            self._recent_entries,
            self._current_profile.username,
            self._current_profile.region,
        )
        save_recent_players(self._history_path, self._recent_entries)
        is_pinned = any(
            e.pinned
            and e.name.lower() == self._current_profile.username.lower()
            and e.region.lower() == self._current_profile.region.lower()
            for e in self._recent_entries
        )
        self._pin_btn.setChecked(is_pinned)
        self._pin_btn.setText("★ В закладках" if is_pinned else "☆ В закладки")
        self._rebuild_recent_chips()

    def _clear_unpinned_history(self) -> None:
        self._recent_entries = [e for e in self._recent_entries if e.pinned]
        save_recent_players(self._history_path, self._recent_entries)
        self._rebuild_recent_chips()

    def _remove_recent_entry(self, name: str, region: str) -> None:
        key = (name.lower(), region.lower())
        self._recent_entries = [
            e for e in self._recent_entries if (e.name.lower(), e.region.lower()) != key
        ]
        save_recent_players(self._history_path, self._recent_entries)
        self._rebuild_recent_chips()

    def _rebuild_recent_chips(self) -> None:
        while self._recent_flow.count():
            item = self._recent_flow.takeAt(0)
            if item is not None:
                w = item.widget()
                if w is not None:
                    w.deleteLater()

        has_entries = bool(self._recent_entries)
        self._recent_bar.setVisible(has_entries)
        if not has_entries:
            return

        for entry in self._recent_entries:
            prefix = "★ " if entry.pinned else ""
            tag_txt = f"[{entry.clan_tag}] " if entry.clan_tag else ""
            btn = QPushButton(f"{prefix}{tag_txt}{entry.name} · {entry.region.upper()}")
            btn.setToolTip("ЛКМ — открыть профиль • ПКМ — закрепить / удалить")
            if entry.pinned:
                btn.setStyleSheet(
                    "QPushButton { background-color: rgba(245, 184, 46, 0.14); "
                    "border: 1px solid rgba(245, 184, 46, 0.45); border-radius: 6px; "
                    "color: #fde68a; font-size: 11px; font-weight: 700; padding: 2px 8px; }"
                    "QPushButton:hover { background-color: rgba(245, 184, 46, 0.25); }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background-color: #101522; border: 1px solid #202a40; "
                    "border-radius: 6px; color: #cbd5e1; font-size: 11px; font-weight: 600; padding: 2px 8px; }"
                    "QPushButton:hover { background-color: #182034; border-color: #364566; color: #ffffff; }"
                )
            btn.clicked.connect(
                lambda _c=False, n=entry.name, r=entry.region: self.search_player(n, r)
            )
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, e=entry: self._show_chip_menu(b, pos, e)
            )
            self._recent_flow.addWidget(btn)

    def _show_chip_menu(self, btn: QPushButton, pos, entry: RecentPlayerEntry) -> None:
        menu = QMenu(self)
        pin_act = QAction("Убрать из закладок" if entry.pinned else "Закрепить в закладках ★", self)
        pin_act.triggered.connect(lambda: self._toggle_entry_pin(entry))
        menu.addAction(pin_act)

        del_act = QAction("Удалить из истории", self)
        del_act.triggered.connect(lambda: self._remove_recent_entry(entry.name, entry.region))
        menu.addAction(del_act)
        menu.exec(btn.mapToGlobal(pos))

    def _toggle_entry_pin(self, entry: RecentPlayerEntry) -> None:
        self._recent_entries = toggle_pin_player(self._recent_entries, entry.name, entry.region)
        save_recent_players(self._history_path, self._recent_entries)
        self._rebuild_recent_chips()
