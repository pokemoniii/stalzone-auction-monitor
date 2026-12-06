"""Modern dark Tkinter/ttk GUI for STALZONE Auction Monitor."""

import ctypes
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser
import winsound

from analyzer import (
    ALL_QUALITIES,
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    QUALITY_NAMES,
    UPGRADE_PRESET_LEVELS,
    DealResult,
    DiskCache,
    OrderBookEntry,
    _tier_key,
    build_order_book,
    compute_sales_24h,
    deal_matches_filters,
    format_depth_bar,
    format_item_variant,
    format_sales_24h,
    format_time_ago,
)
from api_client import SPEED_PRESETS, StalzoneApiClient
from catalog import (
    CATEGORY_ORDER,
    CATEGORY_RU,
    QLT_TO_RANK,
    RARITY_HEX_COLORS,
    ItemCatalog,
    ItemInfo,
    get_rarity_hex,
    resolve_rarity_tier,
)
from market_view import MarketExplorerPage
from monitor import AuctionMonitor, MonitorConfig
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


SPEED_KEY_TO_LABEL = {k: str(v["label"]) for k, v in SPEED_PRESETS.items()}
SPEED_LABEL_TO_KEY = {str(v["label"]): k for k, v in SPEED_PRESETS.items()}
UPGRADE_LABELS = [f"+{i}" for i in range(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL + 1)]
CATEGORY_RU_TO_KEY = {v: k for k, v in CATEGORY_RU.items()}


def parse_upgrade_level(raw: str, default: int = MIN_UPGRADE_LEVEL) -> int:
    """Parse enhancement level string like '+5' or '5' and clamp to [0, 15]."""
    cleaned = raw.strip().lstrip("+")
    try:
        val = int(cleaned)
    except ValueError:
        return default
    return max(MIN_UPGRADE_LEVEL, min(MAX_UPGRADE_LEVEL, val))


def filter_deals(
    deals: list[DealResult],
    *,
    query: str = "",
    category: str = "all",
    allowed_qualities: set[int] | list[int] | tuple[int, ...] | None = None,
    min_upgrade: int = MIN_UPGRADE_LEVEL,
    max_upgrade: int = MAX_UPGRADE_LEVEL,
    allowed_upgrades: set[int] | list[int] | tuple[int, ...] | None = None,
    catalog_by_id: dict[str, ItemInfo] | None = None,
) -> list[DealResult]:
    """Filter deals by category, quality, enhancement range or set, and text query."""
    q = query.strip().lower()
    allowed_set = set(allowed_qualities) if allowed_qualities is not None else None
    allowed_upg_set = set(allowed_upgrades) if allowed_upgrades is not None else None
    result: list[DealResult] = []
    for d in deals:
        item = catalog_by_id.get(d.item_id) if catalog_by_id is not None else None
        deal_cat = d.category or (item.category if item is not None else CATEGORY_RU_TO_KEY.get(d.category_ru, ""))
        if category and category != "all" and deal_cat != category:
            continue
        if not deal_matches_filters(
            d,
            allowed_qualities=allowed_set,
            min_upgrade=min_upgrade,
            max_upgrade=max_upgrade,
            allowed_upgrades=allowed_upg_set,
            item=item,
        ):
            continue
        if q and q not in d.display_name.lower() and q not in d.item_name.lower() and q not in d.category_ru.lower():
            continue
        result.append(d)
    return result


def parse_target_price(raw: str) -> tuple[bool, float | None]:
    """Parse optional positive target price; supports Russian comma decimals."""
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return True, None
    try:
        val = float(cleaned)
    except ValueError:
        return False, None
    if not math.isfinite(val) or val <= 0:
        return False, None
    return True, val


def sort_deals(deals: list[DealResult], col: str, desc: bool) -> list[DealResult]:
    """Sort deals by column, using ISO end time for chronological remaining-time sorting."""
    if col == "end_time_str":
        with_iso = [d for d in deals if d.end_time_iso]
        without_iso = [d for d in deals if not d.end_time_iso]
        with_iso.sort(key=lambda d: d.end_time_iso, reverse=desc)
        return with_iso + without_iso
    if col == "sales_24h":
        known = [d for d in deals if d.sales_24h is not None]
        unknown = [d for d in deals if d.sales_24h is None]
        known.sort(
            key=lambda d: (
                d.sales_24h_tier if (d.is_tiered and d.sales_24h_tier is not None) else (d.sales_24h or 0),
                d.sales_24h or 0,
                1 if d.sales_24h_capped else 0,
                d.profit_total,
            ),
            reverse=desc,
        )
        return known + unknown
    return sorted(deals, key=lambda d: getattr(d, col), reverse=desc)


def resolve_deal_tags(deal: DealResult, item: ItemInfo | None = None) -> tuple[str, ...]:
    """Resolve Treeview tags for a deal row, applying in-game rarity color for gear/artefacts."""
    category = deal.category or (item.category if item is not None else "")
    item_color = deal.item_color if deal.category else (item.color if item is not None else deal.item_color)
    qlt = deal.tier[0] if category == "artefact" else None
    rarity = resolve_rarity_tier(category, item_color, qlt=qlt)
    if rarity is not None:
        return (f"rarity_{rarity}", "watchlist_bg") if deal.is_watchlist else (f"rarity_{rarity}",)
    if deal.is_watchlist:
        return ("watchlist",)
    if deal.volatile:
        return ("volatile",)
    if deal.profit_pct >= 20.0:
        return ("deal_high",)
    return ("deal_ok",)


def resolve_order_book_tags(entry: OrderBookEntry, item: ItemInfo | None) -> tuple[str, ...]:
    """Resolve Treeview tags for an order book row, applying artefact quality colors."""
    if item is not None and item.category == "artefact":
        rarity = resolve_rarity_tier("artefact", item.color, qlt=entry.tier[0])
        if rarity is not None:
            return (f"rarity_{rarity}", "ob_selected_bg") if entry.is_selected else (f"rarity_{rarity}",)
    if entry.is_selected:
        return ("ob_selected",)
    if entry.is_profitable:
        return ("ob_profitable",)
    if entry.diff_market_pct is not None and entry.diff_market_pct <= 0.0:
        return ("ob_near",)
    if entry.diff_market_pct is not None and entry.diff_market_pct > 25.0:
        return ("ob_overpriced",)
    return ("ob_above",)


BG_ROOT = "#121417"
BG_PANEL = "#1B1F26"
BG_INPUT = "#262C36"
BG_HOVER = "#2F3744"
FG_TEXT = "#E5E7EB"
FG_MUTED = "#9CA3AF"
ACCENT_GREEN = "#4ADE80"
ACCENT_YELLOW = "#FACC15"
ACCENT_RED = "#F87171"


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("stalzone.auction.monitor")
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def resolve_app_icon_path() -> Path | None:
    """Locate the application .ico file in frozen or source execution mode."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "app_icon.ico")
    candidates.append(Path(__file__).resolve().parent / "assets" / "app_icon.ico")
    candidates.append(Path(sys.executable).resolve().parent / "assets" / "app_icon.ico")
    for path in candidates:
        if path.is_file():
            return path
    return None


def fmt_rub(val: float) -> str:
    return f"{round(val):,}".replace(",", " ")


class ApiSettingsDialog(tk.Toplevel):
    """Modal dialog for EXBO API credentials and connection test."""

    def __init__(self, parent: tk.Tk, config: MonitorConfig, api: StalzoneApiClient, on_save) -> None:
        super().__init__(parent)
        self.title("Настройки EXBO API")
        self.configure(bg=BG_PANEL)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.config_obj = config
        self.api = api
        self.on_save = on_save

        pad = {"padx": 12, "pady": 6}
        info = tk.Label(
            self,
            text=(
                "Demo API работает сразу без ключей (синтетические тестовые данные).\n"
                "Для живого аукциона получите Client ID и Client Secret через бота EXBO (/newapp):"
            ),
            bg=BG_PANEL,
            fg=FG_TEXT,
            justify=tk.LEFT,
            font=("Segoe UI", 9),
        )
        info.grid(row=0, column=0, columnspan=2, sticky="w", **pad)

        links_frame = tk.Frame(self, bg=BG_PANEL)
        links_frame.grid(row=1, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 8))
        for label, url in (
            ("Telegram-бот @stalzone_api_bot", "https://t.me/stalzone_api_bot"),
            ("Документация eapi.stalzone.net", "https://eapi.stalzone.net"),
        ):
            btn = tk.Label(
                links_frame,
                text=label,
                bg=BG_PANEL,
                fg="#60A5FA",
                cursor="hand2",
                font=("Segoe UI", 9, "underline"),
            )
            btn.pack(side=tk.LEFT, padx=(0, 16))
            btn.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))

        self.cid_var = tk.StringVar(value=config.client_id)
        self.csec_var = tk.StringVar(value=config.client_secret)
        self.tok_var = tk.StringVar(value=config.bearer_token)

        fields = [
            ("Client ID:", self.cid_var, False),
            ("Client Secret:", self.csec_var, True),
            ("Или готовый Bearer Token:", self.tok_var, True),
        ]
        for idx, (lbl, var, secret) in enumerate(fields, start=2):
            tk.Label(self, text=lbl, bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 9)).grid(
                row=idx, column=0, sticky="w", **pad
            )
            ent = tk.Entry(
                self,
                textvariable=var,
                width=46,
                show="*" if secret else "",
                bg=BG_INPUT,
                fg=FG_TEXT,
                insertbackground=FG_TEXT,
                relief=tk.FLAT,
                font=("Segoe UI", 9),
            )
            ent.grid(row=idx, column=1, sticky="ew", **pad)

        self.status_lbl = tk.Label(self, text="", bg=BG_PANEL, fg=ACCENT_YELLOW, font=("Segoe UI", 9))
        self.status_lbl.grid(row=5, column=0, columnspan=2, sticky="w", padx=12, pady=4)

        btn_row = tk.Frame(self, bg=BG_PANEL)
        btn_row.grid(row=6, column=0, columnspan=2, sticky="e", padx=12, pady=10)
        self.test_btn = ttk.Button(btn_row, text="Проверить подключение", command=self._test_conn)
        self.test_btn.pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Сохранить", command=self._save).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Отмена", command=self.destroy).pack(side=tk.LEFT)

    def _test_conn(self) -> None:
        cid = self.cid_var.get().strip()
        csec = self.csec_var.get().strip()
        tok = self.tok_var.get().strip()
        mode = self.config_obj.mode
        region = self.config_obj.region
        speed = self.config_obj.speed

        self.test_btn.configure(state=tk.DISABLED)
        self.status_lbl.configure(text="Проверка подключения...", fg=ACCENT_YELLOW)

        def _worker() -> None:
            tmp_api = StalzoneApiClient(
                mode=mode,
                client_id=cid,
                client_secret=csec,
                bearer_token=tok,
                speed=speed,
            )
            try:
                ok, msg = tmp_api.test_connection(region)
            finally:
                tmp_api.session.close()

            def _done() -> None:
                if not self.winfo_exists():
                    return
                self.test_btn.configure(state=tk.NORMAL)
                self.status_lbl.configure(text=msg, fg=ACCENT_GREEN if ok else ACCENT_RED)

            self.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _save(self) -> None:
        self.config_obj.client_id = self.cid_var.get().strip()
        self.config_obj.client_secret = self.csec_var.get().strip()
        self.config_obj.bearer_token = self.tok_var.get().strip()
        self.api.configure(
            mode=self.config_obj.mode,
            client_id=self.config_obj.client_id,
            client_secret=self.config_obj.client_secret,
            bearer_token=self.config_obj.bearer_token,
            speed=self.config_obj.speed,
        )
        self.on_save()
        self.destroy()


class UpdateDialog(tk.Toplevel):
    """Modal dialog for checking GitHub Releases, downloading updates, and viewing Changelog."""

    def __init__(
        self,
        parent: tk.Tk,
        *,
        initial_result: UpdateCheckResult | None = None,
        on_result=None,
        on_restart_requested=None,
        download_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Обновления и Changelog")
        self.configure(bg=BG_PANEL)
        self.geometry("640x520")
        self.minsize(520, 420)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._on_result = on_result
        self._on_restart_requested = on_restart_requested
        self._download_dir = download_dir
        self._result: UpdateCheckResult | None = initial_result
        self._cancel_event = threading.Event()
        self._busy = False

        # Top info card
        info_card = tk.Frame(self, bg=BG_ROOT, padx=12, pady=10)
        info_card.pack(fill=tk.X, padx=12, pady=(12, 8))

        ver_row = tk.Frame(info_card, bg=BG_ROOT)
        ver_row.pack(fill=tk.X)
        tk.Label(
            ver_row,
            text=f"Текущая версия: v{APP_VERSION}",
            bg=BG_ROOT,
            fg=FG_TEXT,
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        gh_link = tk.Label(
            ver_row,
            text="GitHub Releases ↗",
            bg=BG_ROOT,
            fg="#60A5FA",
            cursor="hand2",
            font=("Segoe UI", 9, "underline"),
        )
        gh_link.pack(side=tk.RIGHT)
        gh_link.bind("<Button-1>", lambda _e: webbrowser.open(GITHUB_RELEASES_PAGE))

        self.latest_lbl = tk.Label(
            info_card,
            text="Последняя на GitHub: не проверялось",
            bg=BG_ROOT,
            fg=FG_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self.latest_lbl.pack(fill=tk.X, pady=(4, 2))

        self.status_lbl = tk.Label(
            info_card,
            text="Нажмите «Проверить обновления» для поиска новой версии на GitHub.",
            bg=BG_ROOT,
            fg=FG_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self.status_lbl.pack(fill=tk.X, pady=(2, 6))

        self.progress = ttk.Progressbar(info_card, mode="determinate", maximum=100)
        self.progress.pack(fill=tk.X)

        # Action buttons row (two main update buttons + Close)
        btn_row = tk.Frame(self, bg=BG_PANEL)
        btn_row.pack(fill=tk.X, padx=12, pady=(0, 8))

        self.check_btn = ttk.Button(
            btn_row,
            text="↻ Проверить обновления",
            command=self._start_check,
        )
        self.check_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.download_btn = ttk.Button(
            btn_row,
            text="⬇ Скачать и обновить",
            style="Accent.TButton",
            command=self._start_download,
            state=tk.DISABLED,
        )
        self.download_btn.pack(side=tk.LEFT)

        ttk.Button(btn_row, text="Закрыть", command=self._on_close).pack(side=tk.RIGHT)

        # Changelog header & text area
        cl_header = tk.Frame(self, bg=BG_PANEL)
        cl_header.pack(fill=tk.X, padx=12, pady=(0, 4))
        tk.Label(
            cl_header,
            text="История изменений (Changelog)",
            bg=BG_PANEL,
            fg=FG_TEXT,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT)
        self.changelog_source_lbl = tk.Label(
            cl_header,
            text="Локальный",
            bg=BG_INPUT,
            fg=FG_MUTED,
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        )
        self.changelog_source_lbl.pack(side=tk.RIGHT)

        cl_wrap = tk.Frame(self, bg=BG_ROOT)
        cl_wrap.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        self.changelog_text = tk.Text(
            cl_wrap,
            bg=BG_ROOT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
            wrap=tk.WORD,
            padx=10,
            pady=8,
            font=("Consolas", 9),
        )
        cl_sb = ttk.Scrollbar(cl_wrap, orient=tk.VERTICAL, command=self.changelog_text.yview)
        self.changelog_text.configure(yscrollcommand=cl_sb.set)
        self.changelog_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        cl_sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.changelog_text.tag_configure("heading", foreground=ACCENT_YELLOW, font=("Consolas", 10, "bold"))
        self.changelog_text.tag_configure("subheading", foreground=ACCENT_GREEN, font=("Consolas", 9, "bold"))
        self.changelog_text.tag_configure("body", foreground=FG_TEXT, font=("Consolas", 9))

        self._set_changelog_text(load_local_changelog(), source="Локальный")
        if initial_result is not None:
            self._apply_check_result(initial_result)

    def _set_changelog_text(self, text: str, *, source: str) -> None:
        self.changelog_source_lbl.configure(text=source)
        self.changelog_text.configure(state=tk.NORMAL)
        self.changelog_text.delete("1.0", tk.END)
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("# ") or stripped.startswith("## ") or stripped.startswith("==="):
                tag = "heading"
            elif stripped.startswith("### "):
                tag = "subheading"
            else:
                tag = "body"
            self.changelog_text.insert(tk.END, line + "\n", tag)
        self.changelog_text.configure(state=tk.DISABLED)

    def _apply_check_result(self, result: UpdateCheckResult) -> None:
        self._result = result
        latest = result.latest
        if latest is None:
            self.latest_lbl.configure(text="Последняя на GitHub: релизы не найдены", fg=FG_MUTED)
            self.status_lbl.configure(text="На GitHub пока нет опубликованных релизов.", fg=FG_MUTED)
            self.download_btn.configure(text="⬇ Скачать и обновить", state=tk.DISABLED)
            return

        date_str = latest.published_at[:10] if latest.published_at else "—"
        self.latest_lbl.configure(text=f"Последняя на GitHub: v{latest.version} ({date_str})", fg=FG_TEXT)

        gh_changelog = format_releases_changelog(result.releases)
        if gh_changelog.strip():
            self._set_changelog_text(gh_changelog, source="GitHub Releases")

        if result.has_update:
            if latest.asset_url:
                btn_lbl = (
                    f"⬇ Скачать и обновить (v{latest.version})"
                    if is_frozen_exe()
                    else f"⬇ Скачать v{latest.version}"
                )
                self.download_btn.configure(text=btn_lbl, state=tk.NORMAL)
            else:
                self.download_btn.configure(text="🌐 Открыть релиз на GitHub", state=tk.NORMAL)
            self.status_lbl.configure(text=f"Доступна новая версия v{latest.version}!", fg=ACCENT_GREEN)
        else:
            self.download_btn.configure(text="⬇ Скачать и обновить", state=tk.DISABLED)
            self.status_lbl.configure(text="У вас установлена последняя версия.", fg=ACCENT_GREEN)

    def _start_check(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.check_btn.configure(state=tk.DISABLED)
        self.download_btn.configure(state=tk.DISABLED)
        self.progress["value"] = 0
        self.status_lbl.configure(text="Проверка обновлений на GitHub...", fg=ACCENT_YELLOW)

        def _worker() -> None:
            res: UpdateCheckResult | None = None
            err: str | None = None
            try:
                res = check_for_updates(APP_VERSION)
            except Exception as exc:
                err = str(exc)

            def _done() -> None:
                if not self.winfo_exists():
                    return
                self._busy = False
                self.check_btn.configure(state=tk.NORMAL)
                if err is not None:
                    self.status_lbl.configure(text=f"Ошибка проверки: {err}", fg=ACCENT_RED)
                elif res is not None:
                    self._apply_check_result(res)
                    if self._on_result is not None:
                        self._on_result(res)

            try:
                self.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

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
            base = self._download_dir or (Path(__file__).resolve().parent / "updates")
            dest = base / (latest.asset_name or "STALZONE-Auction-Monitor.exe")

        self._busy = True
        self._cancel_event.clear()
        self.check_btn.configure(state=tk.DISABLED)
        self.download_btn.configure(state=tk.DISABLED)
        self.progress["value"] = 0
        self.status_lbl.configure(text="Подключение к GitHub для скачивания...", fg=ACCENT_YELLOW)

        def _on_progress(downloaded: int, total: int) -> None:
            def _ui() -> None:
                if not self.winfo_exists():
                    return
                mb_done = downloaded / (1024 * 1024)
                if total > 0:
                    pct = min(100.0, (downloaded / total) * 100.0)
                    mb_tot = total / (1024 * 1024)
                    self.progress["value"] = pct
                    self.status_lbl.configure(
                        text=f"Скачивание... {mb_done:.1f} / {mb_tot:.1f} МБ ({pct:.0f}%)",
                        fg=ACCENT_YELLOW,
                    )
                else:
                    self.status_lbl.configure(text=f"Скачивание... {mb_done:.1f} МБ", fg=ACCENT_YELLOW)

            try:
                self.after(0, _ui)
            except Exception:
                pass

        def _worker() -> None:
            err: str | None = None
            saved_path: Path | None = None
            try:
                saved_path = download_release_asset(
                    latest.asset_url,
                    dest,
                    expected_size=latest.asset_size,
                    on_progress=_on_progress,
                    cancel_event=self._cancel_event,
                )
            except Exception as exc:
                err = str(exc)

            def _done() -> None:
                if not self.winfo_exists():
                    return
                self._busy = False
                self.check_btn.configure(state=tk.NORMAL)
                if err is not None:
                    self.download_btn.configure(state=tk.NORMAL)
                    self.status_lbl.configure(text=f"Ошибка скачивания: {err}", fg=ACCENT_RED)
                    return

                self.progress["value"] = 100
                if is_frozen_exe() and saved_path is not None:
                    try:
                        apply_windows_exe_update(saved_path)
                    except Exception as exc:
                        self.download_btn.configure(state=tk.NORMAL)
                        self.status_lbl.configure(text=f"Ошибка запуска установщика: {exc}", fg=ACCENT_RED)
                        return
                    self.status_lbl.configure(text="Обновление скачано. Перезапуск...", fg=ACCENT_GREEN)
                    self.destroy()
                    if self._on_restart_requested is not None:
                        self._on_restart_requested()
                elif saved_path is not None:
                    self.download_btn.configure(state=tk.NORMAL)
                    self.status_lbl.configure(text=f"Скачано: {saved_path}", fg=ACCENT_GREEN)
                    if messagebox.askyesno(
                        "Обновление скачано",
                        f"Файл сохранён:\n{saved_path}\n\nОткрыть папку с загруженным файлом?",
                        parent=self,
                    ):
                        try:
                            os.startfile(str(saved_path.parent))
                        except Exception:
                            pass

            try:
                self.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self) -> None:
        self._cancel_event.set()
        self.destroy()


class MonitorApp:
    """Main application window for STALZONE Auction Monitor."""

    def __init__(
        self,
        root: tk.Tk,
        config: MonitorConfig,
        config_path,
        catalog: ItemCatalog,
        api: StalzoneApiClient,
        cache: DiskCache,
        credentials_path: str | Path | None = None,
        check_updates_on_start: bool = False,
    ) -> None:
        self.root = root
        self.config = config
        self.config_path = config_path
        self.credentials_path = credentials_path
        self.catalog = catalog
        self.api = api
        self.cache = cache
        self.event_queue: queue.Queue = queue.Queue()
        self.monitor = AuctionMonitor(catalog, api, cache, self.event_queue)
        self._update_check_result: UpdateCheckResult | None = None

        self.deals: list[DealResult] = []
        self._visible_deals: list[DealResult] = []
        self._search_results: list[ItemInfo] = []
        self._watchlist_ids: list[str] = []
        self._sort_col = "profit_total"
        self._sort_desc = True
        self._cat_vars: dict[str, tk.BooleanVar] = {}
        self._cat_cbs: dict[str, tk.Checkbutton] = {}
        self._quality_vars: dict[int, tk.BooleanVar] = {}
        self._deals_cat_key: str = "all"
        self._deals_cat_label_to_key: dict[str, str] = {}
        self._inspected_item_id: str | None = None
        self._inspected_item_name: str = ""
        self._inspected_tier: tuple[int, int] | None = None
        self._inspected_lot_key: str | None = None
        self._inspected_market_unit: float | None = None
        self._inspected_market_source: str = ""
        self._inspected_from_deal: bool = False
        self._inspected_lots_ts: float = 0.0
        self._ob_req_seq: int = 0
        self._ob_stop_event = threading.Event()
        self._ob_copy_reset_id: str | None = None
        self._active_page: str = "monitor"
        self._nav_buttons: dict[str, tuple[tk.Button, tk.Frame]] = {}
        self._last_cat_refresh_mono: float = 0.0
        self._cat_refresh_pending: bool = False

        self._setup_window_and_styles()
        self._build_top_bar()
        self._build_main_panes()
        self._refresh_watchlist_box()
        self._refresh_search_results()
        self._bind_shortcuts()
        self.switch_page("monitor")
        self._poll_events()
        if check_updates_on_start:
            self.root.after(1500, self._start_silent_update_check)

    def _setup_window_and_styles(self) -> None:
        self.root.title(f"STALZONE Auction Monitor v{APP_VERSION}")
        icon_path = resolve_app_icon_path()
        if icon_path is not None:
            try:
                self.root.iconbitmap(default=str(icon_path))
            except Exception:
                pass
        self.root.geometry("1360x820")
        self.root.minsize(1060, 640)
        self.root.configure(bg=BG_ROOT)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=BG_PANEL, foreground=FG_TEXT, fieldbackground=BG_INPUT, font=("Segoe UI", 9))
        style.configure("TFrame", background=BG_ROOT)
        style.configure("TPanedwindow", background=BG_ROOT)
        style.configure("Panel.TFrame", background=BG_PANEL)
        style.configure("TLabel", background=BG_PANEL, foreground=FG_TEXT)
        style.configure("TButton", background=BG_INPUT, foreground=FG_TEXT, borderwidth=0, padding=(10, 5))
        style.map("TButton", background=[("active", BG_HOVER)])
        style.configure("Accent.TButton", background="#166534", foreground="#ECFDF5", padding=(12, 5))
        style.map("Accent.TButton", background=[("active", "#15803D")])
        style.configure("TNotebook", background=BG_PANEL, borderwidth=0)
        style.configure("TNotebook.Tab", background=BG_INPUT, foreground=FG_MUTED, padding=(12, 5))
        style.map("TNotebook.Tab", background=[("selected", BG_PANEL)], foreground=[("selected", FG_TEXT)])
        style.configure(
            "Treeview",
            background=BG_PANEL,
            foreground=FG_TEXT,
            fieldbackground=BG_PANEL,
            rowheight=25,
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            background=BG_INPUT,
            foreground=ACCENT_YELLOW,
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Treeview", background=[("selected", "#1E3A5F")])
        style.configure("Horizontal.TProgressbar", troughcolor=BG_INPUT, background=ACCENT_GREEN, thickness=8)

    def _build_top_bar(self) -> None:
        nav = tk.Frame(self.root, bg="#0D1014", padx=12, pady=0, highlightbackground="#262C36", highlightthickness=1)
        nav.pack(fill=tk.X, padx=8, pady=(8, 4))

        self.mode_var = tk.StringVar(value=self.config.mode)
        self.region_var = tk.StringVar(value=self.config.region.upper())
        self.speed_var = tk.StringVar(
            value=SPEED_KEY_TO_LABEL.get(self.config.speed, SPEED_KEY_TO_LABEL["auto_max"])
        )
        self.comm_var = tk.StringVar(value=str(self.config.commission_pct))
        self.min_pct_var = tk.StringVar(value=str(self.config.min_profit_pct))
        self.min_rub_var = tk.StringVar(value=str(int(self.config.min_profit_total)))
        self.sound_var = tk.BooleanVar(value=self.config.sound_enabled)

        tk.Label(
            nav,
            text="STALZONE",
            bg="#0D1014",
            fg=FG_TEXT,
            font=("Segoe UI", 11, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 18), pady=8)

        pages = [
            ("monitor", "⚡ Монитор сделок"),
            ("market", "📈 Рынок и история"),
        ]
        for key, label in pages:
            wrap = tk.Frame(nav, bg="#0D1014")
            wrap.pack(side=tk.LEFT, padx=(0, 6), fill=tk.Y)
            btn = tk.Button(
                wrap,
                text=label,
                bg="#0D1014",
                fg=FG_MUTED,
                activebackground="#1B222C",
                activeforeground=FG_TEXT,
                relief=tk.FLAT,
                bd=0,
                padx=14,
                pady=8,
                cursor="hand2",
                font=("Segoe UI", 10, "bold"),
                command=lambda k=key: self.switch_page(k),
            )
            btn.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
            underline = tk.Frame(wrap, bg="#0D1014", height=3)
            underline.pack(side=tk.BOTTOM, fill=tk.X)
            btn.bind("<Enter>", lambda _e, b=btn, k=key: b.configure(bg="#171C24") if k != self._active_page else None)
            btn.bind("<Leave>", lambda _e, b=btn, k=key: b.configure(bg="#0D1014") if k != self._active_page else None)
            self._nav_buttons[key] = (btn, underline)

        self.monitor_running_dot = tk.Label(
            nav,
            text="",
            bg="#0D1014",
            fg=ACCENT_GREEN,
            font=("Segoe UI", 9, "bold"),
        )
        self.monitor_running_dot.pack(side=tk.LEFT, padx=(6, 0))

        right_ctrl = tk.Frame(nav, bg="#0D1014")
        right_ctrl.pack(side=tk.RIGHT, pady=6)

        def add_lbl(txt: str) -> None:
            tk.Label(right_ctrl, text=txt, bg="#0D1014", fg=FG_MUTED, font=("Segoe UI", 9)).pack(
                side=tk.LEFT, padx=(8, 3)
            )

        add_lbl("Режим:")
        mode_cb = ttk.Combobox(right_ctrl, textvariable=self.mode_var, values=["demo", "prod"], width=6, state="readonly")
        mode_cb.pack(side=tk.LEFT)
        mode_cb.bind("<<ComboboxSelected>>", lambda _e: self._sync_config_from_ui())

        add_lbl("Сервер:")
        reg_cb = ttk.Combobox(
            right_ctrl, textvariable=self.region_var, values=["RU", "EU", "NA", "SEA"], width=5, state="readonly"
        )
        reg_cb.pack(side=tk.LEFT)
        reg_cb.bind("<<ComboboxSelected>>", lambda _e: self._sync_config_from_ui())

        ttk.Button(right_ctrl, text="⚙ API", command=self._open_api_dialog).pack(side=tk.LEFT, padx=(10, 0))
        self.update_btn = ttk.Button(
            right_ctrl,
            text=f"v{APP_VERSION}",
            command=self._open_update_dialog,
        )
        self.update_btn.pack(side=tk.LEFT, padx=(6, 0))

    def _build_main_panes(self) -> None:
        self.page_container = tk.Frame(self.root, bg=BG_ROOT)
        self.page_container.pack(fill=tk.BOTH, expand=True)

        self.monitor_page = tk.Frame(self.page_container, bg=BG_ROOT)

        # Monitor-specific controls bar
        bar = tk.Frame(self.monitor_page, bg=BG_PANEL, padx=10, pady=6)
        bar.pack(fill=tk.X, padx=8, pady=(0, 4))

        def add_m_lbl(txt: str) -> None:
            tk.Label(bar, text=txt, bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(6, 3))

        add_m_lbl("Скорость:")
        speed_cb = ttk.Combobox(
            bar,
            textvariable=self.speed_var,
            values=list(SPEED_KEY_TO_LABEL.values()),
            width=11,
            state="readonly",
        )
        speed_cb.pack(side=tk.LEFT)
        speed_cb.bind("<<ComboboxSelected>>", lambda _e: self._sync_config_from_ui())

        add_m_lbl("Комиссия %:")
        tk.Entry(bar, textvariable=self.comm_var, width=5, bg=BG_INPUT, fg=FG_TEXT, relief=tk.FLAT).pack(side=tk.LEFT)

        add_m_lbl("Мин. %:")
        tk.Entry(bar, textvariable=self.min_pct_var, width=5, bg=BG_INPUT, fg=FG_TEXT, relief=tk.FLAT).pack(side=tk.LEFT)

        add_m_lbl("Мин. ₽:")
        tk.Entry(bar, textvariable=self.min_rub_var, width=7, bg=BG_INPUT, fg=FG_TEXT, relief=tk.FLAT).pack(side=tk.LEFT)

        self.start_btn = ttk.Button(bar, text="▶ Старт", style="Accent.TButton", command=self._toggle_monitor)
        self.start_btn.pack(side=tk.LEFT, padx=(14, 6))

        tk.Checkbutton(
            bar,
            text="Звук",
            variable=self.sound_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            command=self._sync_config_from_ui,
        ).pack(side=tk.LEFT, padx=4)

        pw = ttk.PanedWindow(self.monitor_page, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # Left side: Categories & Watchlist tabs
        left = tk.Frame(pw, bg=BG_PANEL, width=320)
        pw.add(left, weight=1)

        nb = ttk.Notebook(left)
        nb.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        cat_tab = tk.Frame(nb, bg=BG_PANEL)
        wl_tab = tk.Frame(nb, bg=BG_PANEL)
        nb.add(cat_tab, text="Категории")
        nb.add(wl_tab, text="Избранное")

        self._build_categories_tab(cat_tab)
        self._build_watchlist_tab(wl_tab)

        # Right side: Filter bar + Deals table + bottom inspector
        right = tk.Frame(pw, bg=BG_PANEL)
        pw.add(right, weight=3)

        filter_bar = tk.Frame(right, bg=BG_PANEL, padx=6)
        filter_bar.pack(fill=tk.X, pady=(6, 2))
        tk.Label(filter_bar, text="Поиск по найденным:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(0, 6))
        self.deals_filter_var = tk.StringVar()
        self.deals_filter_var.trace_add("write", lambda *_: self._render_deals())
        tk.Entry(
            filter_bar,
            textvariable=self.deals_filter_var,
            width=30,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(filter_bar, text="×", width=3, command=lambda: self.deals_filter_var.set("")).pack(
            side=tk.LEFT, padx=(4, 8)
        )
        tk.Label(filter_bar, text="Категория:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(0, 4))
        self.deals_cat_var = tk.StringVar(value="Все категории (0)")
        self.deals_cat_cb = ttk.Combobox(
            filter_bar,
            textvariable=self.deals_cat_var,
            values=["Все категории (0)"],
            width=23,
            state="readonly",
        )
        self.deals_cat_cb.pack(side=tk.LEFT, padx=(0, 8))
        self.deals_cat_cb.bind("<<ComboboxSelected>>", self._on_deals_category_changed)
        self._refresh_deals_category_options()

        self.deals_count_lbl = tk.Label(filter_bar, text="Всего: 0", bg=BG_PANEL, fg=FG_MUTED)
        self.deals_count_lbl.pack(side=tk.RIGHT)

        tier_bar = tk.Frame(right, bg=BG_PANEL, padx=6)
        tier_bar.pack(fill=tk.X, pady=(2, 2))
        tk.Label(tier_bar, text="Качество:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(0, 4))
        allowed_set = set(self.config.allowed_qualities)
        for qlt in ALL_QUALITIES:
            var = tk.BooleanVar(value=qlt in allowed_set)
            self._quality_vars[qlt] = var
            qlt_hex = RARITY_HEX_COLORS[QLT_TO_RANK[qlt]]
            tk.Checkbutton(
                tier_bar,
                text=QUALITY_NAMES[qlt],
                variable=var,
                bg=BG_PANEL,
                fg=qlt_hex,
                selectcolor=BG_INPUT,
                activebackground=BG_PANEL,
                activeforeground=qlt_hex,
                padx=2,
                pady=0,
                command=self._on_quality_filter_changed,
            ).pack(side=tk.LEFT, padx=(0, 2))

        tk.Label(tier_bar, text="Заточка:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT, padx=(10, 4))
        is_all_upg = self.config.allowed_upgrades is None
        selected_upg = set(self.config.allowed_upgrades) if self.config.allowed_upgrades is not None else set()
        self._upgrade_all_var = tk.BooleanVar(value=is_all_upg)
        tk.Checkbutton(
            tier_bar,
            text="все",
            variable=self._upgrade_all_var,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            padx=2,
            pady=0,
            command=self._on_upgrade_all_clicked,
        ).pack(side=tk.LEFT, padx=(0, 2))
        self._upgrade_preset_vars: dict[int, tk.BooleanVar] = {}
        for lvl in UPGRADE_PRESET_LEVELS:
            var = tk.BooleanVar(value=(not is_all_upg) and (lvl in selected_upg))
            self._upgrade_preset_vars[lvl] = var
            tk.Checkbutton(
                tier_bar,
                text=f"+{lvl}",
                variable=var,
                bg=BG_PANEL,
                fg=FG_TEXT,
                selectcolor=BG_INPUT,
                activebackground=BG_PANEL,
                activeforeground=FG_TEXT,
                padx=2,
                pady=0,
                command=lambda lv=lvl: self._on_upgrade_preset_clicked(lv),
            ).pack(side=tk.LEFT, padx=(0, 2))

        self.reset_tier_filters_btn = ttk.Button(
            tier_bar,
            text="Сброс",
            width=6,
            command=self._reset_tier_filters,
        )
        self.reset_tier_filters_btn.pack(side=tk.LEFT, padx=(8, 0))
        self._update_tier_reset_btn()

        cols = [
            ("display_name", "Предмет", 215, tk.W),
            ("amount", "Шт", 48, tk.CENTER),
            ("buyout_price", "Выкуп", 92, tk.E),
            ("unit_buyout", "За шт", 82, tk.E),
            ("market_unit", "Рынок/шт", 88, tk.E),
            ("profit_unit", "Профит/шт", 88, tk.E),
            ("profit_total", "Профит", 94, tk.E),
            ("profit_pct", "%", 60, tk.E),
            ("sales_24h", "Продаж/24ч", 84, tk.CENTER),
            ("end_time_str", "До конца", 72, tk.CENTER),
        ]

        right_pw = ttk.PanedWindow(right, orient=tk.VERTICAL)
        right_pw.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6, 4))

        tree_wrap = tk.Frame(right_pw, bg=BG_PANEL)
        right_pw.add(tree_wrap, weight=3)

        self.tree = ttk.Treeview(tree_wrap, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in cols:
            self.tree.heading(col_id, text=title, command=lambda c=col_id: self._sort_by(c))
            self.tree.column(col_id, width=width, anchor=anchor, minwidth=45)

        self.tree.tag_configure("deal_high", foreground=ACCENT_GREEN)
        self.tree.tag_configure("deal_ok", foreground="#A7F3D0")
        self.tree.tag_configure("watchlist", foreground=ACCENT_YELLOW)
        self.tree.tag_configure("volatile", foreground="#F59E0B")
        self.tree.tag_configure("watchlist_bg", background="#282416")
        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.tree.bind("<<TreeviewSelect>>", self._on_select_deal)
        self.tree.bind("<Double-1>", self._on_copy_deal_name)

        # Bottom order book & history inspector
        inspector = tk.Frame(right_pw, bg=BG_PANEL)
        right_pw.add(inspector, weight=2)

        ob_header = tk.Frame(inspector, bg=BG_ROOT, padx=8, pady=5)
        ob_header.pack(fill=tk.X, pady=(0, 4))

        ob_top_row = tk.Frame(ob_header, bg=BG_ROOT)
        ob_top_row.pack(fill=tk.X)
        self.ob_title_lbl = tk.Label(
            ob_top_row,
            text="Стакан — выберите лот в таблице или предмет в Избранном",
            bg=BG_ROOT,
            fg=FG_TEXT,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.ob_title_lbl.pack(side=tk.LEFT)

        self.ob_copy_btn = ttk.Button(
            ob_top_row,
            text="📋 Копировать",
            command=self._on_copy_inspected_name,
            state=tk.DISABLED,
        )
        self.ob_copy_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.ob_open_market_btn = ttk.Button(
            ob_top_row,
            text="📈 В аналитику ↗",
            command=self._open_inspected_in_market,
            state=tk.DISABLED,
        )
        self.ob_open_market_btn.pack(side=tk.LEFT, padx=(6, 0))

        self.ob_refresh_btn = ttk.Button(ob_top_row, text="↻ Обновить", command=self._refresh_order_book_live)
        self.ob_refresh_btn.pack(side=tk.RIGHT, padx=(6, 0))

        self.ob_same_tier_var = tk.BooleanVar(value=True)
        self.ob_same_tier_cb = tk.Checkbutton(
            ob_top_row,
            text="Только этот тир",
            variable=self.ob_same_tier_var,
            bg=BG_ROOT,
            fg=FG_TEXT,
            selectcolor=BG_INPUT,
            activebackground=BG_ROOT,
            activeforeground=FG_TEXT,
            command=self._render_order_book,
            state=tk.DISABLED,
        )
        self.ob_same_tier_cb.pack(side=tk.RIGHT, padx=(6, 0))

        self.ob_stats_lbl = tk.Label(
            ob_header,
            text="Двойной клик по лоту копирует название предмета.",
            bg=BG_ROOT,
            fg=FG_MUTED,
            font=("Consolas", 9),
            justify=tk.LEFT,
            anchor="w",
        )
        self.ob_stats_lbl.pack(fill=tk.X, pady=(2, 0))

        self.inspector_nb = ttk.Notebook(inspector)
        self.inspector_nb.pack(fill=tk.BOTH, expand=True)

        ob_tab = tk.Frame(self.inspector_nb, bg=BG_PANEL)
        hist_tab = tk.Frame(self.inspector_nb, bg=BG_PANEL)
        self.inspector_nb.add(ob_tab, text="Стакан")
        self.inspector_nb.add(hist_tab, text="История продаж")

        ob_cols = [
            ("rank", "#", 46, tk.CENTER),
            ("unit_buyout", "Цена/шт", 92, tk.E),
            ("buyout_price", "Выкуп", 98, tk.E),
            ("amount", "Шт", 48, tk.CENTER),
            ("cum_amount", "Σ шт", 56, tk.CENTER),
            ("depth", "Глубина", 84, tk.CENTER),
            ("diff_pct", "От рынка", 76, tk.E),
            ("variant", "Вариант", 160, tk.W),
            ("end_time", "До конца", 72, tk.CENTER),
        ]
        self.ob_tree = ttk.Treeview(ob_tab, columns=[c[0] for c in ob_cols], show="headings", selectmode="browse")
        ob_vsb = ttk.Scrollbar(ob_tab, orient=tk.VERTICAL, command=self.ob_tree.yview)
        self.ob_tree.configure(yscrollcommand=ob_vsb.set)
        self.ob_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ob_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in ob_cols:
            self.ob_tree.heading(col_id, text=title)
            self.ob_tree.column(col_id, width=width, anchor=anchor, minwidth=40)

        self.ob_tree.tag_configure("ob_selected", background="#14532D", foreground=ACCENT_YELLOW)
        self.ob_tree.tag_configure("ob_selected_bg", background="#14532D")
        self.ob_tree.tag_configure("ob_profitable", foreground=ACCENT_GREEN)
        self.ob_tree.tag_configure("ob_near", foreground=FG_TEXT)
        self.ob_tree.tag_configure("ob_above", foreground=FG_MUTED)
        self.ob_tree.tag_configure("ob_overpriced", foreground="#6B7280")
        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.ob_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        self.ob_tree.bind("<Double-1>", self._on_copy_inspected_name)

        hist_cols = [
            ("unit_price", "Цена/шт", 100, tk.E),
            ("price", "Сумма", 104, tk.E),
            ("amount", "Шт", 52, tk.CENTER),
            ("variant", "Вариант", 190, tk.W),
            ("time_ago", "Когда", 100, tk.CENTER),
        ]
        self.hist_tree = ttk.Treeview(hist_tab, columns=[c[0] for c in hist_cols], show="headings", selectmode="browse")
        for rank_key, hex_col in RARITY_HEX_COLORS.items():
            self.hist_tree.tag_configure(f"rarity_{rank_key}", foreground=hex_col)
        hist_vsb = ttk.Scrollbar(hist_tab, orient=tk.VERTICAL, command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=hist_vsb.set)
        self.hist_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        hist_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for col_id, title, width, anchor in hist_cols:
            self.hist_tree.heading(col_id, text=title)
            self.hist_tree.column(col_id, width=width, anchor=anchor, minwidth=40)

        self.market_page = MarketExplorerPage(
            self.page_container,
            config=self.config,
            catalog=self.catalog,
            api=self.api,
            cache=self.cache,
            monitor=self.monitor,
            on_status=self._set_status_safe,
            on_ensure_credentials=self._ensure_prod_credentials,
            on_toggle_watchlist=self.toggle_watchlist_item,
            on_sync_config=self._sync_config_from_ui,
        )

        # Progress & status footer
        footer = tk.Frame(self.root, bg=BG_PANEL, padx=10, pady=6)
        footer.pack(fill=tk.X, padx=8, pady=(0, 8))
        self.progress = ttk.Progressbar(footer, mode="determinate", maximum=100)
        self.progress.pack(fill=tk.X, pady=(0, 4))
        self.status_var = tk.StringVar(
            value=f"Каталог загружен ({len(self.catalog.items)} торгуемых предметов). Режим: {self.config.mode.upper()}."
        )
        tk.Label(footer, textvariable=self.status_var, bg=BG_PANEL, fg=FG_MUTED, anchor="w").pack(fill=tk.X)

    def _save_config(self, *, save_credentials: bool = False) -> None:
        self.config.save(
            self.config_path,
            credentials_path=self.credentials_path,
            save_credentials=save_credentials,
        )

    def _set_status_safe(self, msg: str) -> None:
        if hasattr(self, "status_var"):
            self.status_var.set(msg)

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-Key-1>", lambda _e: self.switch_page("monitor"))
        self.root.bind("<Control-Key-2>", lambda _e: self.switch_page("market"))
        self.root.bind(
            "<F5>",
            lambda _e: self.market_page.refresh_selected(force_history=True)
            if self._active_page == "market"
            else None,
        )

    def switch_page(self, page_name: str) -> None:
        if page_name not in ("monitor", "market"):
            return
        self._active_page = page_name
        if page_name == "monitor":
            self.market_page.pack_forget()
            self.market_page.set_active(False)
            self.monitor_page.pack(fill=tk.BOTH, expand=True)
        else:
            self.monitor_page.pack_forget()
            self.market_page.pack(fill=tk.BOTH, expand=True)
            self.market_page.set_active(True)

        for key, (btn, underline) in self._nav_buttons.items():
            if key == page_name:
                btn.configure(bg="#1B222C", fg=FG_TEXT)
                underline.configure(bg=ACCENT_GREEN)
            else:
                btn.configure(bg="#0D1014", fg=FG_MUTED)
                underline.configure(bg="#0D1014")

    def open_item_in_market(self, item_id: str, tier: tuple[int, int] | None = None) -> None:
        self.switch_page("market")
        self.market_page.open_item(item_id, tier=tier)

    def _open_inspected_in_market(self) -> None:
        if not self._inspected_item_id:
            return
        tier = self._inspected_tier if (self._inspected_tier is not None and self.ob_same_tier_var.get()) else None
        self.open_item_in_market(self._inspected_item_id, tier=tier)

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

    def _update_nav_running_dot(self, running: bool) -> None:
        if hasattr(self, "monitor_running_dot"):
            self.monitor_running_dot.configure(text="● Скан" if running else "")

    def _build_categories_tab(self, parent: tk.Frame) -> None:
        btns = tk.Frame(parent, bg=BG_PANEL, pady=4, padx=6)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="Все", command=lambda: self._set_all_cats(True)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btns, text="Снять", command=lambda: self._set_all_cats(False)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btns, text="Сброс пустых", command=self._clear_dead_cache).pack(side=tk.RIGHT)

        canvas = tk.Canvas(parent, bg=BG_PANEL, highlightthickness=0)
        sb = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG_PANEL)
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=4, pady=4)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        selected = set(self.config.selected_categories)
        for cat_key, cat_ru, count in self.catalog.category_counts():
            var = tk.BooleanVar(value=cat_key in selected)
            self._cat_vars[cat_key] = var
            cb = tk.Checkbutton(
                inner,
                text=f"{cat_ru} ({count})",
                variable=var,
                bg=BG_PANEL,
                fg=FG_TEXT,
                selectcolor=BG_INPUT,
                activebackground=BG_PANEL,
                activeforeground=FG_TEXT,
                anchor="w",
                command=self._sync_config_from_ui,
            )
            cb.pack(fill=tk.X, padx=6, pady=2)
            self._cat_cbs[cat_key] = cb

    def _build_watchlist_tab(self, parent: tk.Frame) -> None:
        top = tk.Frame(parent, bg=BG_PANEL, padx=6, pady=6)
        top.pack(fill=tk.X)
        tk.Label(top, text="Поиск предмета:", bg=BG_PANEL, fg=FG_MUTED).pack(anchor="w")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_search_results())
        tk.Entry(
            top,
            textvariable=self.search_var,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
        ).pack(fill=tk.X, pady=(2, 6))

        self.search_lb = tk.Listbox(
            top,
            height=8,
            bg=BG_INPUT,
            fg=FG_TEXT,
            selectbackground="#2563EB",
            selectforeground="#FFFFFF",
            relief=tk.FLAT,
            highlightthickness=0,
        )
        self.search_lb.pack(fill=tk.X)
        self.search_lb.bind("<Double-1>", self._inspect_from_search)

        add_row = tk.Frame(parent, bg=BG_PANEL, padx=6, pady=6)
        add_row.pack(fill=tk.X)
        tk.Label(add_row, text="Цель ₽/шт:", bg=BG_PANEL, fg=FG_MUTED).pack(side=tk.LEFT)
        self.target_var = tk.StringVar()
        tk.Entry(add_row, textvariable=self.target_var, width=10, bg=BG_INPUT, fg=FG_TEXT, relief=tk.FLAT).pack(
            side=tk.LEFT, padx=6
        )
        ttk.Button(add_row, text="+ Добавить", command=self._add_to_watchlist).pack(side=tk.RIGHT)

        tk.Label(parent, text="Отслеживаемые (всегда в приоритете):", bg=BG_PANEL, fg=FG_MUTED).pack(
            anchor="w", padx=6
        )
        self.wl_lb = tk.Listbox(
            parent,
            bg=BG_INPUT,
            fg=ACCENT_YELLOW,
            selectbackground="#2563EB",
            selectforeground="#FFFFFF",
            relief=tk.FLAT,
            highlightthickness=0,
        )
        self.wl_lb.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.wl_lb.bind("<Double-1>", self._inspect_from_watchlist)
        wl_btns = tk.Frame(parent, bg=BG_PANEL)
        wl_btns.pack(fill=tk.X, padx=6, pady=(0, 6))
        ttk.Button(wl_btns, text="📊 Стакан", command=self._inspect_selected_left_item).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4)
        )
        ttk.Button(wl_btns, text="Удалить выбранный", command=self._remove_from_watchlist).pack(
            side=tk.RIGHT, fill=tk.X, expand=True
        )

    def _set_all_cats(self, state: bool) -> None:
        for var in self._cat_vars.values():
            var.set(state)
        self._sync_config_from_ui()

    def _clear_dead_cache(self) -> None:
        removed = self.cache.clear_dead()
        self.cache.save()
        self.status_var.set(f"Кэш временно пустых предметов очищен ({removed} записей).")

    def _refresh_category_labels(self) -> None:
        for cat_key, cat_ru, count in self.catalog.category_counts():
            cb = self._cat_cbs.get(cat_key)
            if cb is not None:
                cb.configure(text=f"{cat_ru} ({count})")
        self._refresh_search_results()
        if hasattr(self, "market_page"):
            self.market_page.refresh_catalog()

    def _ensure_prod_credentials(self) -> bool:
        if self.config.mode != "prod":
            return True
        if self.config.bearer_token or (self.config.client_id and self.config.client_secret):
            return True
        self._open_api_dialog()
        return bool(self.config.bearer_token or (self.config.client_id and self.config.client_secret))

    def _refresh_search_results(self) -> None:
        q = self.search_var.get()
        self._search_results = self.catalog.search(q, limit=60)
        self.search_lb.delete(0, tk.END)
        for idx, it in enumerate(self._search_results):
            self.search_lb.insert(tk.END, f"{it.name_ru} [{it.category_ru}]")
            col = get_rarity_hex(it.category, it.color)
            if col:
                self.search_lb.itemconfig(idx, fg=col)

    def _refresh_watchlist_box(self) -> None:
        self.wl_lb.delete(0, tk.END)
        self._watchlist_ids = list(self.config.watchlist.keys())
        for idx, item_id in enumerate(self._watchlist_ids):
            it = self.catalog.by_id.get(item_id)
            name = it.name_ru if it else item_id
            tgt = self.config.watchlist[item_id]
            suffix = f" (цель ≤ {fmt_rub(tgt)} ₽)" if tgt else " (авто-рынок)"
            self.wl_lb.insert(tk.END, f"{name}{suffix}")
            if it is not None:
                col = get_rarity_hex(it.category, it.color)
                if col:
                    self.wl_lb.itemconfig(idx, fg=col)

    def _add_to_watchlist(self) -> None:
        sel = self.search_lb.curselection()
        if not sel:
            return
        item = self._search_results[sel[0]]
        ok, target = parse_target_price(self.target_var.get())
        if not ok:
            self.status_var.set("Некорректная целевая цена: введите положительное число.")
            return
        self.config.watchlist[item.item_id] = target
        self.cache.unmark_dead(item.item_id, mode=self.config.mode, region=self.config.region)
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self.target_var.set("")
        self._refresh_watchlist_box()
        if hasattr(self, "market_page"):
            self.market_page.on_watchlist_changed()

    def _remove_from_watchlist(self) -> None:
        sel = self.wl_lb.curselection()
        if not sel:
            return
        item_id = self._watchlist_ids[sel[0]]
        self.config.watchlist.pop(item_id, None)
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._refresh_watchlist_box()
        if hasattr(self, "market_page"):
            self.market_page.on_watchlist_changed()

    def _current_tier_filters(self) -> tuple[list[int], list[int] | None]:
        if self._quality_vars:
            allowed = [q for q in ALL_QUALITIES if self._quality_vars[q].get()]
        else:
            allowed = list(self.config.allowed_qualities)
        allowed_upg = (
            list(self.config.allowed_upgrades)
            if self.config.allowed_upgrades is not None
            else None
        )
        return allowed, allowed_upg

    def _sync_upgrade_vars_from_config(self) -> None:
        is_all = self.config.allowed_upgrades is None
        if hasattr(self, "_upgrade_all_var"):
            self._upgrade_all_var.set(is_all)
        selected = set(self.config.allowed_upgrades) if self.config.allowed_upgrades is not None else set()
        if hasattr(self, "_upgrade_preset_vars"):
            for lvl, var in self._upgrade_preset_vars.items():
                var.set((not is_all) and (lvl in selected))

    def _update_tier_reset_btn(self) -> None:
        if not hasattr(self, "reset_tier_filters_btn"):
            return
        allowed, allowed_upg = self._current_tier_filters()
        has_active = (
            len(allowed) < len(ALL_QUALITIES)
            or allowed_upg is not None
            or self._deals_cat_key != "all"
        )
        self.reset_tier_filters_btn.configure(state=tk.NORMAL if has_active else tk.DISABLED)

    def _on_quality_filter_changed(self) -> None:
        allowed, _ = self._current_tier_filters()
        self.config.allowed_qualities = allowed
        self.config.show_common_artefacts = 0 in allowed
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _on_upgrade_all_clicked(self) -> None:
        self.config.allowed_upgrades = None
        self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
        self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
        self._sync_upgrade_vars_from_config()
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
        self._sync_upgrade_vars_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _reset_tier_filters(self) -> None:
        for q in ALL_QUALITIES:
            if q in self._quality_vars:
                self._quality_vars[q].set(True)
        self._deals_cat_key = "all"
        self.config.allowed_qualities = list(ALL_QUALITIES)
        self.config.show_common_artefacts = True
        self.config.allowed_upgrades = None
        self.config.min_upgrade_level = MIN_UPGRADE_LEVEL
        self.config.max_upgrade_level = MAX_UPGRADE_LEVEL
        self._sync_upgrade_vars_from_config()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        self._render_deals()

    def _sync_config_from_ui(self) -> None:
        prev_mode = self.config.mode
        prev_region = self.config.region
        self.config.mode = self.mode_var.get()
        self.config.region = self.region_var.get().lower()
        raw_speed = self.speed_var.get()
        self.config.speed = SPEED_LABEL_TO_KEY.get(raw_speed, raw_speed if raw_speed in SPEED_PRESETS else "auto_max")
        self.config.sound_enabled = self.sound_var.get()
        allowed, _ = self._current_tier_filters()
        self.config.allowed_qualities = allowed
        self.config.show_common_artefacts = 0 in allowed
        self.config.selected_categories = [k for k, v in self._cat_vars.items() if v.get()]
        selected_set = set(self.config.selected_categories)
        self.config.category_selected_items = {
            k: v for k, v in self.config.category_selected_items.items() if k in selected_set
        }
        try:
            self.config.commission_pct = float(self.comm_var.get().replace(",", "."))
        except ValueError:
            pass
        try:
            self.config.min_profit_pct = float(self.min_pct_var.get().replace(",", "."))
        except ValueError:
            pass
        try:
            self.config.min_profit_total = float(self.min_rub_var.get().replace(" ", "").replace(",", "."))
        except ValueError:
            pass
        if self.config.region != prev_region:
            self.catalog.apply_exclusions(self.cache.get_excluded_ids(region=self.config.region))
            self._refresh_category_labels()
            self._refresh_watchlist_box()
        self._save_config(save_credentials=False)
        self.monitor.update_config(self.config)
        if (self.config.mode != prev_mode or self.config.region != prev_region) and hasattr(self, "market_page"):
            self.market_page.on_context_changed()

    def _open_api_dialog(self) -> None:
        self._sync_config_from_ui()

        def _on_dialog_save() -> None:
            self._save_config(save_credentials=True)
            self.monitor.update_config(self.config)

        dlg = ApiSettingsDialog(self.root, self.config, self.api, _on_dialog_save)
        self.root.wait_window(dlg)

    def _on_update_check_result(self, result: UpdateCheckResult) -> None:
        self._update_check_result = result
        if hasattr(self, "update_btn"):
            if result.has_update and result.latest is not None:
                self.update_btn.configure(
                    text=f"⬆ v{result.latest.version}",
                    style="Accent.TButton",
                )
            else:
                self.update_btn.configure(
                    text=f"v{APP_VERSION}",
                    style="TButton",
                )

    def _start_silent_update_check(self) -> None:
        def _worker() -> None:
            try:
                res = check_for_updates(APP_VERSION)
            except Exception:
                return

            def _apply() -> None:
                if self.root.winfo_exists():
                    self._on_update_check_result(res)

            try:
                self.root.after(0, _apply)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _open_update_dialog(self) -> None:
        dlg = UpdateDialog(
            self.root,
            initial_result=self._update_check_result,
            on_result=self._on_update_check_result,
            on_restart_requested=self._restart_for_update,
        )
        self.root.wait_window(dlg)

    def _toggle_monitor(self) -> None:
        if self.monitor.is_running:
            self.monitor.stop()
            self.start_btn.configure(text="Остановка...")
            return

        self._sync_config_from_ui()
        if not self._ensure_prod_credentials():
            return

        self.start_btn.configure(text="⏹ Стоп")
        self._update_nav_running_dot(True)
        self.monitor.start(self.config)

    def _sort_by(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = col != "display_name"
        self._render_deals()

    def _refresh_deals_category_options(self) -> None:
        if not hasattr(self, "deals_cat_cb"):
            return
        counts: dict[str, int] = {}
        for d in self.deals:
            item = self.catalog.by_id.get(d.item_id)
            cat_key = d.category or (item.category if item is not None else CATEGORY_RU_TO_KEY.get(d.category_ru, ""))
            if cat_key:
                counts[cat_key] = counts.get(cat_key, 0) + 1

        all_lbl = f"Все категории ({len(self.deals)})"
        values = [all_lbl]
        label_to_key = {all_lbl: "all"}
        selected_lbl = all_lbl
        for cat_key in CATEGORY_ORDER:
            lbl = f"{CATEGORY_RU[cat_key]} ({counts.get(cat_key, 0)})"
            values.append(lbl)
            label_to_key[lbl] = cat_key
            if cat_key == self._deals_cat_key:
                selected_lbl = lbl

        self._deals_cat_label_to_key = label_to_key
        self.deals_cat_cb.configure(values=values)
        self.deals_cat_var.set(selected_lbl)

    def _on_deals_category_changed(self, _event=None) -> None:
        self._deals_cat_key = self._deals_cat_label_to_key.get(self.deals_cat_var.get(), "all")
        self._render_deals()

    def _render_deals(self) -> None:
        selected_key = None
        cur_sel = self.tree.selection()
        if cur_sel:
            try:
                old_idx = int(cur_sel[0])
                if 0 <= old_idx < len(self._visible_deals):
                    selected_key = self._visible_deals[old_idx].lot_key
            except ValueError:
                pass

        self._refresh_deals_category_options()
        self.deals = sort_deals(self.deals, self._sort_col, self._sort_desc)
        allowed, allowed_upg = self._current_tier_filters()
        q = self.deals_filter_var.get().strip() if hasattr(self, "deals_filter_var") else ""
        self._visible_deals = filter_deals(
            self.deals,
            query=q,
            category=self._deals_cat_key,
            allowed_qualities=allowed,
            min_upgrade=self.config.min_upgrade_level,
            max_upgrade=self.config.max_upgrade_level,
            allowed_upgrades=allowed_upg,
            catalog_by_id=self.catalog.by_id,
        )
        filters_active = (
            bool(q)
            or self._deals_cat_key != "all"
            or len(allowed) < len(ALL_QUALITIES)
            or allowed_upg is not None
        )
        if filters_active:
            self.deals_count_lbl.configure(text=f"Показано {len(self._visible_deals)} из {len(self.deals)}")
        else:
            self.deals_count_lbl.configure(text=f"Всего: {len(self.deals)}")
        self._update_tier_reset_btn()

        self.tree.delete(*self.tree.get_children())
        new_sel_iid = None
        for idx, d in enumerate(self._visible_deals):
            tags = resolve_deal_tags(d, self.catalog.by_id.get(d.item_id))

            mkt_txt = f"{fmt_rub(d.market_unit)} ({d.market_source})"
            sales_txt = format_sales_24h(
                d.sales_24h,
                d.sales_24h_tier,
                is_tiered=d.is_tiered,
                capped=d.sales_24h_capped,
            )
            iid = str(idx)
            if selected_key is not None and d.lot_key == selected_key:
                new_sel_iid = iid
            self.tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    d.display_name,
                    d.amount,
                    f"{fmt_rub(d.buyout_price)} ₽",
                    fmt_rub(d.unit_buyout),
                    mkt_txt,
                    f"+{fmt_rub(d.profit_unit)}",
                    f"+{fmt_rub(d.profit_total)} ₽",
                    f"{d.profit_pct:+.1f}%",
                    sales_txt,
                    d.end_time_str,
                ),
                tags=tags,
            )
        if new_sel_iid is not None:
            self.tree.selection_set(new_sel_iid)
            if self._inspected_from_deal:
                sel_deal = self._visible_deals[int(new_sel_iid)]
                self._inspected_market_unit = sel_deal.market_unit
                self._inspected_market_source = sel_deal.market_source

        if self._inspected_item_id is not None:
            cached = self.monitor.get_cached_lots(
                self.config.mode,
                self.config.region,
                self._inspected_item_id,
            )
            if cached is not None and cached[0] > self._inspected_lots_ts:
                self._render_order_book()

    def populate_deals(self, deals: list[DealResult]) -> None:
        self.deals = list(deals)
        self._render_deals()

    def _on_select_deal(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if not (0 <= idx < len(self._visible_deals)):
            return
        deal = self._visible_deals[idx]
        self._inspected_item_id = deal.item_id
        self._inspected_item_name = deal.item_name
        self._inspected_tier = deal.tier
        self._inspected_lot_key = deal.lot_key
        self._inspected_market_unit = deal.market_unit
        self._inspected_market_source = deal.market_source
        self._inspected_from_deal = True
        self.ob_same_tier_cb.configure(state=tk.NORMAL)
        self._render_order_book()

    def _inspect_from_search(self, _event=None) -> None:
        sel = self.search_lb.curselection()
        if not sel or sel[0] >= len(self._search_results):
            return
        self._inspect_item(self._search_results[sel[0]])

    def _inspect_from_watchlist(self, _event=None) -> None:
        sel = self.wl_lb.curselection()
        if not sel or sel[0] >= len(self._watchlist_ids):
            return
        item_id = self._watchlist_ids[sel[0]]
        item = self.catalog.by_id.get(item_id)
        if item is not None:
            self._inspect_item(item)

    def _inspect_selected_left_item(self) -> None:
        sel_wl = self.wl_lb.curselection()
        if sel_wl and sel_wl[0] < len(self._watchlist_ids):
            item = self.catalog.by_id.get(self._watchlist_ids[sel_wl[0]])
            if item is not None:
                self._inspect_item(item)
                return
        sel_s = self.search_lb.curselection()
        if sel_s and sel_s[0] < len(self._search_results):
            self._inspect_item(self._search_results[sel_s[0]])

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
        self.ob_same_tier_cb.configure(state=tk.DISABLED)

        cached = self.monitor.get_cached_lots(self.config.mode, self.config.region, item.item_id)
        self._render_order_book()

        is_stale = cached is None or (datetime.now().timestamp() - cached[0] > 30.0)
        if force_fetch or is_stale:
            self._sync_config_from_ui()
            if not self._ensure_prod_credentials():
                return
            if not self.monitor.is_running:
                self.api.configure(
                    mode=self.config.mode,
                    client_id=self.config.client_id,
                    client_secret=self.config.client_secret,
                    bearer_token=self.config.bearer_token,
                    speed=self.config.speed,
                )
            self._fetch_order_book_async(item.item_id)

    def _refresh_order_book_live(self) -> None:
        if not self._inspected_item_id:
            return
        self._sync_config_from_ui()
        if not self._ensure_prod_credentials():
            return
        if not self.monitor.is_running:
            self.api.configure(
                mode=self.config.mode,
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                bearer_token=self.config.bearer_token,
                speed=self.config.speed,
            )
        self._fetch_order_book_async(self._inspected_item_id)

    def _fetch_order_book_async(self, item_id: str) -> None:
        self._ob_req_seq += 1
        req_seq = self._ob_req_seq
        cfg_snap = self.config.snapshot()
        self.ob_refresh_btn.configure(state=tk.DISABLED)
        self.ob_stats_lbl.configure(text="Загрузка актуального стакана...", fg=ACCENT_YELLOW)

        def _worker() -> None:
            err_msg: str | None = None
            try:
                self.monitor.fetch_item_snapshot(
                    item_id,
                    cfg_snap,
                    max_lots=400,
                    stop_event=self._ob_stop_event,
                    fetch_history_if_missing=True,
                )
            except Exception as exc:
                err_msg = str(exc)

            def _done() -> None:
                if not self.root.winfo_exists():
                    return
                if req_seq != self._ob_req_seq:
                    return
                self.ob_refresh_btn.configure(state=tk.NORMAL)
                if err_msg is not None:
                    self.ob_stats_lbl.configure(text=f"Ошибка загрузки стакана: {err_msg}", fg=ACCENT_RED)
                else:
                    self._render_order_book()

            try:
                self.root.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _render_order_book(self) -> None:
        self.ob_tree.delete(*self.ob_tree.get_children())
        self.hist_tree.delete(*self.hist_tree.get_children())

        item_id = self._inspected_item_id
        if not item_id:
            self.ob_title_lbl.configure(text="Стакан — выберите лот в таблице или предмет в Избранном", fg=FG_TEXT)
            self.ob_copy_btn.configure(state=tk.DISABLED)
            self.ob_open_market_btn.configure(state=tk.DISABLED)
            self.ob_stats_lbl.configure(text="Двойной клик по лоту копирует название предмета.", fg=FG_MUTED)
            self.inspector_nb.tab(0, text="Стакан")
            self.inspector_nb.tab(1, text="История продаж")
            return

        self.ob_copy_btn.configure(state=tk.NORMAL)
        self.ob_open_market_btn.configure(state=tk.NORMAL)

        item = self.catalog.by_id.get(item_id)
        cached = self.monitor.get_cached_lots(self.config.mode, self.config.region, item_id)
        prices = self.cache.get_history_any_age(item_id, mode=self.config.mode, region=self.config.region)

        only_tier = (
            self._inspected_tier
            if (self._inspected_tier is not None and self.ob_same_tier_var.get())
            else None
        )

        tier_label = ""
        if only_tier is not None:
            tier_add: dict = {}
            if only_tier[0] > 0:
                tier_add["qlt"] = only_tier[0]
            if only_tier[1] > 0:
                tier_add["ptn"] = only_tier[1]
            v = format_item_variant("", tier_add).strip()
            if v:
                tier_label = f" {v}"

        title_fg = FG_TEXT
        if item is not None:
            if item.category == "artefact":
                if only_tier is not None:
                    title_fg = get_rarity_hex("artefact", item.color, qlt=only_tier[0]) or FG_TEXT
            else:
                title_fg = get_rarity_hex(item.category, item.color) or FG_TEXT
        self.ob_title_lbl.configure(text=f"Стакан: {self._inspected_item_name}{tier_label}", fg=title_fg)

        # Populate History tab
        if only_tier is not None:
            shown_hist = [p for p in prices if _tier_key(p.get("additional")) == only_tier][:100]
        else:
            shown_hist = prices[:100]

        for idx, entry in enumerate(shown_hist):
            amt = max(1, int(entry.get("amount") or 1))
            pr = int(entry.get("price") or 0)
            unit = pr / amt
            var = format_item_variant("", entry.get("additional")).strip() or "—"
            ago = format_time_ago(entry.get("time"))
            h_tags: tuple[str, ...] = ()
            if item is not None:
                h_qlt = _tier_key(entry.get("additional"))[0] if item.category == "artefact" else None
                h_rarity = resolve_rarity_tier(item.category, item.color, qlt=h_qlt)
                if h_rarity is not None:
                    h_tags = (f"rarity_{h_rarity}",)
            self.hist_tree.insert(
                "",
                tk.END,
                iid=f"h_{idx}",
                values=(fmt_rub(unit), f"{fmt_rub(pr)} ₽", amt, var, ago),
                tags=h_tags,
            )
        self.inspector_nb.tab(1, text=f"История продаж ({len(shown_hist)})")

        if cached is None:
            self._inspected_lots_ts = 0.0
            self.inspector_nb.tab(0, text="Стакан (0)")
            self.ob_stats_lbl.configure(
                text="Нет данных стакана в кэше — нажмите «↻ Обновить» для загрузки с аукциона.",
                fg=FG_MUTED,
            )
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

        for e in entries:
            rank_str = f"▶ {e.rank}" if e.is_selected else str(e.rank)
            diff_str = f"{e.diff_market_pct:+.1f}%" if e.diff_market_pct is not None else "—"
            var_str = e.variant_str or "—"
            tags = resolve_order_book_tags(e, item)

            self.ob_tree.insert(
                "",
                tk.END,
                iid=f"ob_{e.rank}",
                values=(
                    rank_str,
                    fmt_rub(e.unit_buyout),
                    f"{fmt_rub(e.buyout_price)} ₽",
                    e.amount,
                    e.cum_amount,
                    format_depth_bar(e.depth_ratio),
                    diff_str,
                    var_str,
                    e.end_time_str,
                ),
                tags=tags,
            )

        self.inspector_nb.tab(0, text=f"Стакан ({summary.shown_lots})")

        parts = [f"Лотов: {summary.shown_lots} ({summary.shown_units} шт)"]
        if summary.bid_only_lots > 0:
            parts.append(f"Без выкупа: {summary.bid_only_lots}")
        if summary.min_unit is not None:
            parts.append(f"Мин: {fmt_rub(summary.min_unit)}")
        if summary.second_unit is not None:
            sp = f" ({summary.spread_to_second_pct:+.1f}%)" if summary.spread_to_second_pct is not None else ""
            parts.append(f"2-й: {fmt_rub(summary.second_unit)}{sp}")
        if summary.active_ceiling is not None:
            parts.append(f"Потолок: {fmt_rub(summary.active_ceiling)}")
        if summary.market_unit is not None:
            src = f" ({summary.market_source})" if summary.market_source else ""
            parts.append(f"Рынок: {fmt_rub(summary.market_unit)}{src}")

        has_history = bool(prices) or (
            self.cache.get_history_ts(item_id, mode=self.config.mode, region=self.config.region) is not None
        )
        if has_history:
            total_24h, by_tier_24h, is_capped, has_nonzero_hist_tier = compute_sales_24h(
                prices,
                history_sampled=self.cache.is_history_sampled(
                    item_id,
                    mode=self.config.mode,
                    region=self.config.region,
                ),
            )
            if only_tier is not None:
                has_nonzero_lot_tier = any(
                    _tier_key(lt.get("additional")) != (0, 0) for lt in lots if isinstance(lt, dict)
                )
                is_tiered = (
                    (item is not None and item.category == "artefact")
                    or only_tier != (0, 0)
                    or has_nonzero_hist_tier
                    or has_nonzero_lot_tier
                )
                sales_txt = format_sales_24h(
                    total_24h,
                    by_tier_24h.get(only_tier, 0),
                    is_tiered=is_tiered,
                    capped=is_capped,
                )
            else:
                sales_txt = format_sales_24h(total_24h, is_tiered=False, capped=is_capped)
        else:
            sales_txt = "—"
        parts.append(f"Продаж/24ч: {sales_txt}")

        parts.append(f"Обновлено: {datetime.fromtimestamp(ts).strftime('%H:%M:%S')}")

        self.ob_stats_lbl.configure(text=" | ".join(parts), fg=FG_MUTED)

    def _on_copy_inspected_name(self, _event=None) -> None:
        if not self._inspected_item_name:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self._inspected_item_name)
        self.status_var.set(f"Скопировано в буфер обмена: {self._inspected_item_name}")
        if self._ob_copy_reset_id is not None:
            try:
                self.root.after_cancel(self._ob_copy_reset_id)
            except Exception:
                pass
            self._ob_copy_reset_id = None
        self.ob_copy_btn.configure(text="✓ Скопировано")

        def _restore_copy_btn() -> None:
            self._ob_copy_reset_id = None
            if self.root.winfo_exists():
                self.ob_copy_btn.configure(text="📋 Копировать")

        self._ob_copy_reset_id = self.root.after(1200, _restore_copy_btn)

    def _on_copy_deal_name(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if not (0 <= idx < len(self._visible_deals)):
            return
        name = self._visible_deals[idx].item_name
        self.root.clipboard_clear()
        self.root.clipboard_append(name)
        self.status_var.set(f"Скопировано в буфер обмена: {name}")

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
                    self.status_var.set(ev[1])
                elif kind == "error":
                    self.status_var.set(f"Ошибка: {ev[1]}")
                    messagebox.showerror("Ошибка API", ev[1], parent=self.root)
                elif kind == "stopped":
                    stopped_seen = True
                    self.start_btn.configure(text="▶ Старт")
                    self._update_nav_running_dot(False)
        except queue.Empty:
            pass

        if latest_deals is not None:
            self.populate_deals(latest_deals)
            if total_new_deals > 0 and self.config.sound_enabled:
                try:
                    winsound.MessageBeep(winsound.MB_OK)
                except Exception:
                    pass

        if latest_progress is not None:
            checked = latest_progress[1]
            total = latest_progress[2]
            skipped = latest_progress[3]
            found = latest_progress[4]
            rps = latest_progress[5]
            cur_name = latest_progress[6]
            rem = latest_progress[7]
            lim = latest_progress[8]
            cd = float(latest_progress[9]) if len(latest_progress) > 9 else 0.0
            pct = (checked / max(1, total)) * 100.0
            self.progress["value"] = pct
            rl_txt = f" | Лимит: {rem}/{lim}" if rem is not None and lim is not None else ""
            if cd >= 0.5:
                self.status_var.set(
                    f"Проверено {checked}/{total} | Пауза лимита {cd:.0f}с{rl_txt} | Найдено: {found} | {cur_name}"
                )
            else:
                self.status_var.set(
                    f"Проверено {checked}/{total} (пустых: {skipped}) | "
                    f"~{rps:.1f} запр/с{rl_txt} | Найдено: {found} | {cur_name}"
                )

        if cat_dirty:
            self._cat_refresh_pending = True
        if self._cat_refresh_pending:
            now_mono = time.monotonic()
            if stopped_seen or (now_mono - self._last_cat_refresh_mono >= 1.0):
                self._cat_refresh_pending = False
                self._last_cat_refresh_mono = now_mono
                self._refresh_category_labels()

        self.root.after(100, self._poll_events)

    def _restart_for_update(self) -> None:
        self._on_close()
        if is_frozen_exe():
            os._exit(0)

    def _on_close(self) -> None:
        self._ob_stop_event.set()
        if hasattr(self, "market_page"):
            self.market_page.shutdown()
        self._sync_config_from_ui()
        self.monitor.stop()
        self.cache.save()
        self.root.destroy()
