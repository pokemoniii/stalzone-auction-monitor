"""GitHub Releases auto-updater and changelog utilities for STALZONE Auction Monitor."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from typing import Callable

import requests

APP_VERSION = "2.0.1"
GITHUB_REPO = "pokemoniii/stalzone-auction-monitor"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
EXPECTED_ASSET_NAME = "STALZONE-Auction-Monitor.exe"

EMBEDDED_CHANGELOG = """# Changelog

Все заметные изменения в **STALZONE Auction Monitor** документируются в этом файле.

## [2.0.1] - 2026-12-06

### Исправлено
- Исправлено отображение списка категорий на светлой теме Windows: применён стиль `Fusion` с тёмной палитрой (`QPalette`), тёмный фон для `QScrollArea` категорий, чекбоксов, разделителей (`QSplitter`) и всплывающих меню.

### Улучшено
- Ускорен переход на вкладку «Рынок и история» в ~60–400× (с ~5.8с до ~13–93мс): каталог переведён на виртуальную таблицу `QTableView` + `_CatalogTableModel` с ленивой загрузкой иконок и отложенной инициализацией.
- Убраны лишние повторные перерисовки при открытии предмета и сбросе фильтров, добавлено кэширование точек и кластеров на графике истории цен (плавное наведение без лагов).
- Добавлено кэширование сводок истории в `DiskCache` (`history_version`), кэширование `QIcon`, векторных заглушек и отсутствующих файлов иконок.
- Оптимизирована лента сделок: выделение карточки и обновление таймера больше не пересоздают все виджеты, добавлен debounce поиска, кэш шрифтов и автопауза анимации снега на вкладке рынка и при сворачивании окна.

## [2.0.0] - 2026-12-06

### Добавлено
- Полностью переработанный нативный интерфейс на **PySide6** (`qt_gui.py`, `qt_market.py`) с фирменной иконкой приложения (`assets/app_icon.ico`); старый Tkinter-интерфейс оставлен как резервный через флаг `--legacy-ui`.
- Асинхронная загрузка и кэширование иконок предметов из базы EXBO (`icon_loader.py`).
- Оценка надёжности сделки (`Смело` / `Осторожно` и числовой рейтинг), процент скидки от рынка, а также метрики продаж за 24ч и 72ч с сортировкой.
- Фильтр по категориям прямо в таблице найденных выгодных лотов.
- Статическая база заведомо неторгуемых предметов (`non_auction_seed.py`) для мгновенной фильтрации без лишних API-запросов, а также исключение статуса `PERSONAL_ON_PICKUP`.

### Улучшено
- Умная очередь сканирования: приоритетная перепроверка активных сделок, быстрая проверка устаревших позиций, приоритет торгуемых предметов, backfill торгуемых из кэша истории и асинхронное сохранение кэша.
- Повышена стабильность работы с API: дедупликация 429-ответов, более плавный адаптивный пейсинг и автоматический повтор при временных сетевых/серверных ошибках.
- Отложенное обновление каталога в Market Explorer, когда вкладка не активна.

### Удалено
- Ручной режим очистки неторгуемых предметов (`prune`), заменённый автоматической фильтрацией без затрат API-лимита.

## [1.1.0] - 2026-12-06

### Добавлено
- Встроенная проверка и установка обновлений прямо из GitHub Releases (кнопка версии в верхней панели → «Проверить обновления» и «Скачать и обновить»).
- Автоматическая замена `.exe` и перезапуск приложения при обновлении собранной версии на Windows (с проверкой целостности файла и размера).
- Тихая фоновая проверка обновлений при запуске приложения с индикацией новой версии на кнопке в правом верхнем углу.
- Встроенный просмотр истории изменений (`Changelog`) — отображает локальный `CHANGELOG.md` и описания релизов с GitHub.

## [1.0.0] - 2026-12-06

### Добавлено
- Мониторинг аукциона STALCRAFT / STALZONE по категориям и Избранному (Watchlist) с ручной целевой ценой за штуку.
- Фильтры по редкости/качеству (Обычный — Легенда) и диапазону заточки (`+0`…`+15`).
- Обозреватель рынка (Market Explorer): поиск по каталогу, интерактивный график истории цен с кластеризацией и масштабированием (`24ч` / `7д` / `30д` / `Всё`), стакан активных лотов, лента последних продаж, сводка по тирам и автообновление.
- Ускоренный многопоточный скан с Keep-Alive пулом, адаптивным лимитером скорости (`Осторожно` / `Быстро` / `Авто-макс`), ленивым кэшированием `/history` и авто-отсевом пустых/неаукционных позиций.
- Честный расчёт выгоды по медиане реальных продаж с анти-RMT фильтрацией аномалий, учётом `qlt`/`ptn` и комиссии аукциона.
- Поддержка режимов Demo (`dapi.stalzone.com`) и Prod (`eapi.stalzone.net`) с безопасным хранением учётных данных.
"""

_PYI_ENV_KEYS = (
    "_MEIPASS",
    "_MEIPASS2",
    "_PYI_ARCHIVE_FILE",
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC",
    "TCL_LIBRARY",
    "TK_LIBRARY",
)


@dataclass(frozen=True)
class ReleaseInfo:
    """Normalized metadata for a single GitHub release."""

    tag: str
    version: str
    name: str
    body: str
    html_url: str
    published_at: str
    asset_name: str | None = None
    asset_url: str | None = None
    asset_size: int | None = None


@dataclass(frozen=True)
class UpdateCheckResult:
    """Result of checking GitHub Releases against the running version."""

    current_version: str
    latest: ReleaseInfo | None
    has_update: bool
    releases: list[ReleaseInfo]


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a version string like 'v1.1.0' or '1.2.3-beta' into an integer tuple."""
    cleaned = raw.strip().lstrip("vV")
    m = re.match(r"^(\d+(?:\.\d+)*)", cleaned)
    if not m:
        return (0,)
    return tuple(int(part) for part in m.group(1).split("."))


def _pad_versions(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if *latest* represents a strictly higher version than *current*."""
    lat_t, cur_t = _pad_versions(parse_version(latest), parse_version(current))
    return lat_t > cur_t


def select_windows_asset(assets: list[dict]) -> tuple[str | None, str | None, int | None]:
    """Pick the preferred Windows .exe asset from a GitHub release assets list."""
    fallback: tuple[str, str, int | None] | None = None
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        raw_size = asset.get("size")
        size = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else None
        if name.lower() == EXPECTED_ASSET_NAME.lower():
            return name, url, size
        if fallback is None and name.lower().endswith(".exe"):
            fallback = (name, url, size)
    if fallback is not None:
        return fallback
    return None, None, None


def parse_releases_payload(payload: list[dict] | dict) -> list[ReleaseInfo]:
    """Parse GitHub Releases JSON payload into ReleaseInfo objects sorted newest-first."""
    items = [payload] if isinstance(payload, dict) else list(payload or [])
    releases: list[ReleaseInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("draft") or item.get("prerelease"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        if not tag:
            continue
        version = tag.lstrip("vV")
        name = str(item.get("name") or tag).strip()
        body = str(item.get("body") or "").strip()
        html_url = str(item.get("html_url") or GITHUB_RELEASES_PAGE).strip()
        published_at = str(item.get("published_at") or "").strip()
        asset_name, asset_url, asset_size = select_windows_asset(item.get("assets") or [])
        releases.append(
            ReleaseInfo(
                tag=tag,
                version=version,
                name=name,
                body=body,
                html_url=html_url,
                published_at=published_at,
                asset_name=asset_name,
                asset_url=asset_url,
                asset_size=asset_size,
            )
        )

    def _sort_key(rel: ReleaseInfo) -> tuple[int, ...]:
        v = parse_version(rel.version)
        return v + (0,) * max(0, 4 - len(v))

    releases.sort(key=_sort_key, reverse=True)
    return releases


def check_for_updates(
    current_version: str = APP_VERSION,
    *,
    repo: str = GITHUB_REPO,
    timeout: float = 10.0,
    session: requests.Session | None = None,
) -> UpdateCheckResult:
    """Query GitHub Releases API and compare the latest release with *current_version*."""
    url = f"https://api.github.com/repos/{repo}/releases?per_page=15"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"STALZONE-Auction-Monitor/{current_version}",
    }
    own_session = session is None
    sess = session or requests.Session()
    try:
        resp = sess.get(url, headers=headers, timeout=timeout)
        if resp.status_code == 403:
            raise RuntimeError("Превышен лимит запросов к GitHub API (HTTP 403). Попробуйте позже.")
        if resp.status_code == 404:
            raise RuntimeError("Релизы не найдены на GitHub (HTTP 404).")
        if resp.status_code != 200:
            raise RuntimeError(f"Ошибка GitHub API: HTTP {resp.status_code}")
        payload = resp.json()
    finally:
        if own_session:
            sess.close()

    releases = parse_releases_payload(payload)
    latest = releases[0] if releases else None
    has_update = bool(latest and is_newer_version(latest.version, current_version))
    return UpdateCheckResult(
        current_version=current_version,
        latest=latest,
        has_update=has_update,
        releases=releases,
    )


def format_releases_changelog(releases: list[ReleaseInfo]) -> str:
    """Format a list of GitHub releases into a readable changelog string."""
    blocks: list[str] = []
    for rel in releases:
        date_str = rel.published_at[:10] if rel.published_at else "—"
        title = rel.name or rel.tag
        header = f"=== {title} ({date_str}) ==="
        body = rel.body or "Описание изменений отсутствует."
        blocks.append(f"{header}\n{body}")
    return "\n\n".join(blocks)


def load_local_changelog() -> str:
    """Load local CHANGELOG.md from PyInstaller bundle, exe dir, or repo dir, with embedded fallback."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "CHANGELOG.md")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "CHANGELOG.md")
    candidates.append(Path(__file__).resolve().parent / "CHANGELOG.md")

    for path in candidates:
        try:
            if path.is_file():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except OSError:
            continue
    return EMBEDDED_CHANGELOG.strip()


def download_release_asset(
    url: str,
    dest_path: Path,
    *,
    expected_size: int | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 30.0,
    session: requests.Session | None = None,
) -> Path:
    """Stream-download a release asset to *dest_path* via a .part file and validate integrity."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")

    own_session = session is None
    sess = session or requests.Session()
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Загрузка отменена.")

        resp = sess.get(url, stream=True, allow_redirects=True, timeout=timeout)
        if resp.status_code != 200:
            raise RuntimeError(f"Ошибка скачивания файла: HTTP {resp.status_code}")

        raw_len = resp.headers.get("Content-Length")
        total = int(raw_len) if raw_len and raw_len.isdigit() else (expected_size or 0)
        downloaded = 0
        first_bytes = b""

        with open(part_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Загрузка отменена.")
                if not chunk:
                    continue
                if len(first_bytes) < 2:
                    first_bytes += chunk[: 2 - len(first_bytes)]
                f.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None:
                    on_progress(downloaded, total)

        if downloaded <= 0:
            raise RuntimeError("Скачанный файл пуст.")
        if expected_size is not None and expected_size > 0 and downloaded != expected_size:
            raise RuntimeError(f"Размер файла не совпадает: получено {downloaded} Б, ожидалось {expected_size} Б.")
        if dest_path.suffix.lower() == ".exe" and first_bytes[:2] != b"MZ":
            raise RuntimeError("Скачанный файл не является корректным Windows .exe.")

        os.replace(part_path, dest_path)
        return dest_path
    except Exception:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass
        raise
    finally:
        if own_session:
            sess.close()


def is_frozen_exe() -> bool:
    """Return True when running as a frozen Windows executable."""
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


def clean_pyinstaller_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of *env* stripped of PyInstaller onefile environment variables."""
    cleaned = dict(os.environ if env is None else env)
    for key in _PYI_ENV_KEYS:
        cleaned.pop(key, None)
    return cleaned


def build_windows_updater_script(current_exe: Path, new_exe: Path, pid: int) -> str:
    """Build a Windows .bat script that waits for *pid*, replaces *current_exe*, and relaunches it."""
    cur_esc = str(current_exe).replace("%", "%%")
    new_esc = str(new_exe).replace("%", "%%")
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        f'set "TARGET={cur_esc}"',
        f'set "NEWFILE={new_esc}"',
        "set /a TRIES=0",
        ":wait_pid",
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
        "if not errorlevel 1 (",
        "    set /a TRIES+=1",
        "    if %TRIES% GEQ 30 goto do_move",
        "    timeout /t 1 /nobreak >nul",
        "    goto wait_pid",
        ")",
        ":do_move",
        "set /a MTRIES=0",
        ":move_loop",
        'move /y "%NEWFILE%" "%TARGET%" >nul 2>&1',
        "if errorlevel 1 (",
        "    set /a MTRIES+=1",
        "    if %MTRIES% GEQ 15 goto end_fail",
        "    timeout /t 1 /nobreak >nul",
        "    goto move_loop",
        ")",
        'start "" "%TARGET%"',
        ":end_fail",
        'del "%~f0" >nul 2>&1',
    ]
    return "\r\n".join(lines) + "\r\n"


def apply_windows_exe_update(
    new_exe: Path,
    current_exe: Path | None = None,
    pid: int | None = None,
) -> Path:
    """Write and launch a detached Windows .bat updater to swap the running .exe and restart."""
    resolved_cur = Path(sys.executable).resolve() if current_exe is None else Path(current_exe).resolve()
    resolved_pid = os.getpid() if pid is None else pid
    bat_path = Path(tempfile.gettempdir()) / f"stalzone_updater_{resolved_pid}.bat"
    script = build_windows_updater_script(resolved_cur, Path(new_exe).resolve(), resolved_pid)
    with open(bat_path, "w", encoding="utf-8", newline="") as f:
        f.write(script)

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        env=clean_pyinstaller_env(),
        creationflags=flags,
        close_fds=True,
    )
    return bat_path
