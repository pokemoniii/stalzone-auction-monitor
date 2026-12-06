"""GitHub Releases auto-updater and changelog utilities for STALZONE Auction Monitor."""

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable

import requests

APP_VERSION = "2.1.1"
GITHUB_REPO = "pokemoniii/stalzone-auction-monitor"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
EXPECTED_ASSET_NAME = "STALZONE-Auction-Monitor.exe"

EMBEDDED_CHANGELOG = r"""# Changelog

Все заметные изменения в **STALZONE Auction Monitor** документируются в этом файле.

## [2.1.1] - 2026-12-07

### Добавлено
- Полный редизайн вкладки **«Рынок и история»** (`qt_market.py`, `analyzer.py`, `market_view.py`): каталог предметов в виде адаптивной сетки карточек с мини-графиками цен (спарклайнами), медианной ценой, продажами за 24ч, быстрым добавлением в избранное, вкладками категорий и сортировкой; обновлённая страница предмета с подвкладками (лоты, история, аналитика, тиры), выбором региона и выдвижной панелью расширенных фильтров лотов (цена за шт./итого, только выкуп, оставшееся время, сортировка).
- Добавлены периоды истории цен **`90д`** и **`365д`** в аналитике рынка (`TIMEFRAME_HOURS`).
- Сегментный мультивыбор уровней заточки (`все`, `+0`, `+5`, `+10`, `+15`) в фильтрах сделок (`qt_gui.py`, `gui.py`, `analyzer.py`, `monitor.py`) с сохранением `allowed_upgrades` в `config.json`, обратной совместимостью с `min_upgrade_level`/`max_upgrade_level` и корректной фильтрацией уведомлений.
- В каталог добавлена подкатегория **«Сезонный пропуск»** (`season_pass`) и 4 встроенные позиции: **«Сезонный Пропуск»** (`g49mp`), **«Сезонный Пропуск + 20 уровней»** (`zz02n`), **«Сезонный Пропуск + 50 уровней»** (`5l6n0`) и **«Передаваемый уровень Сезона»** (`4q5nn`).
- Поддержка поисковых алиасов (`ItemInfo.search_aliases`, `item_matches_query`) — предметы сезонного пропуска ищутся также по запросам «БП», «боевой пропуск», «battle pass» и т. п.

### Улучшено
- В `DiskCache` добавлено кэширование сводок карточек рынка (`get_market_card_summaries`, `MarketCardSummary`) с автоматической инвалидацией при обновлении истории.
- Расширены автотесты (`test_monitor.py`) для мультивыбора заточки, редизайна вкладки рынка и встроенных позиций сезонного пропуска.

## [2.1.0] - 2026-12-07

### Добавлено
- Новая вкладка **«🎒 Оценка лута»** (`qt_loot.py`, `loot_catalog.py`, `loot_recognizer.py`, `loot_valuator.py`, быстрая клавиша `Ctrl+3`, вставка скриншота по `Ctrl+V` и Drag&Drop): распознавание инвентаря со скриншота локальным движком на OpenCV/NumPy (индекс иконок, определение сетки, объединённых слотов, редкости и количества в стаке) и опционально через Vision API (Gemini / OpenAI-совместимые модели с хранением API-ключа в `credentials.json`).
- Расчёт стоимости лута и автоматическая рекомендация канала продажи (**🏛 Аукцион** / **🏪 Скупщик** / **🔒 Личный / Бартер**) с учётом комиссии аукциона, цен скупки у NPC (включая каталог открытого мира `stalzone.wiki` и пользовательские цены), веса и копированием отчёта.
- Иерархическое дерево категорий с подкатегориями и поштучным выбором предметов в боковой панели (`QTreeWidget` с поиском и сохранением `category_selected_items`).
- Встроенные дополнительные позиции каталога (**«Протоартефакт»** `dm6l2` и **«Крупный артефактный фрагмент»** `y4gr3`) и углублённое сканирование всех качеств (`DEEP_QLT_SCAN_IDS`: до 6000 лотов и расширенная история продаж).

### Улучшено
- В `icon_loader.py` добавлена регистрация дополнительных путей иконок (`register_icon_paths`) и загрузка по прямым URL (`cdn3.stalzone.wiki`).
- На вкладке «Рынок и история» (`qt_market.py`) бейдж выбранного тира форматируется через `format_tier_label` с учётом качеств артефактов.
- В `requirements.txt` добавлены зависимости `numpy>=1.26.0` и `opencv-python>=4.9.0`.

## [2.0.2.1] - 2026-12-06

### Прочее
- Тестовый релиз для проверки нового механизма тихого автообновления на Windows (`v2.0.2 → v2.0.2.1`).

## [2.0.2] - 2026-12-06

### Исправлено
- Исправлено наложение элементов при сужении окна и открытой боковой панели «Категории и Избранное»: карточки сделок (`DealCardWidget`) и строки «РАНЕЕ» (`EarlierDealRowWidget`) автоматически переходят в аккуратный двухстрочный режим на узкой ширине, а длинные названия и бейджи корректно обрезаются без наезда на колонки цен и прибыли.
- Панель фильтров переведена на адаптивную раскладку с переносом строк (`FlowLayout`): кнопки выбора региона (`RU/EU/NA/SEA`), поиск, категории и сортировка больше не сжимаются и не перекрывают друг друга; адаптированы заголовок стакана, боковая панель категорий и вкладка «Рынок и история», минимальная ширина окна снижена до `880px`.
- Полностью переработан механизм автообновления `.exe` на Windows: загрузка перенесена во временную директорию `%TEMP%\stalzone_update_<pid>` (без мусорных `.update.exe` рядом с приложением), реализована атомарная замена запущенного `.exe` «на месте» (in-place NTFS swap) с PowerShell-установщиком (и `.bat`-фолбэком), ожиданием родительского и дочернего процессов PyInstaller и корректным завершением перед перезапуском.

### Улучшено
- Расширена очистка переменных окружения PyInstaller (`_PYI_*`, `_MEI*`, `QT_*`, `PYSIDE_*`, записи `_MEIPASS` в `PATH`) при перезапуске после обновления и добавлена автоочистка устаревших файлов обновлений при старте приложения.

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
    source = os.environ if env is None else env
    meipass_raw = source.get("_MEIPASS") if env is not None else (source.get("_MEIPASS") or getattr(sys, "_MEIPASS", None))
    norm_mei = os.path.normcase(os.path.abspath(str(meipass_raw))) if meipass_raw else None

    cleaned: dict[str, str] = {}
    for key, val in source.items():
        if key in _PYI_ENV_KEYS or key.startswith("_PYI_") or key.startswith("_MEI"):
            continue
        if norm_mei and (
            key.startswith("QT_")
            or key.startswith("PYSIDE_")
            or key in ("PYTHONHOME", "PYTHONPATH")
        ):
            if norm_mei in os.path.normcase(str(val)):
                continue
        if key.upper() == "PATH" and norm_mei:
            parts = str(val).split(os.pathsep)
            kept: list[str] = []
            for part in parts:
                if not part:
                    continue
                norm_part = os.path.normcase(os.path.abspath(part))
                if norm_part == norm_mei or norm_part.startswith(norm_mei + os.sep):
                    continue
                kept.append(part)
            cleaned[key] = os.pathsep.join(kept)
            continue
        cleaned[key] = val
    return cleaned


def get_update_staging_path(current_exe: Path, pid: int | None = None) -> Path:
    """Return a %TEMP% staging path for downloading an update with the same filename."""
    resolved_pid = os.getpid() if pid is None else pid
    return Path(tempfile.gettempdir()) / f"stalzone_update_{resolved_pid}" / Path(current_exe).name


def cleanup_stale_update_files(current_exe: Path | None = None) -> list[Path]:
    """Remove leftover update artifacts next to the executable, returning deleted paths."""
    cur = Path(sys.executable).resolve() if current_exe is None else Path(current_exe).resolve()
    cur_norm = os.path.normcase(str(cur))
    candidates = [
        cur.with_name(f"{cur.stem}.update.exe"),
        cur.with_name(f"{cur.stem}.update.exe.part"),
        cur.with_name(f".{cur.name}.old"),
        cur.with_name(f".{cur.name}.new"),
    ]
    removed: list[Path] = []
    for cand in candidates:
        try:
            if not cand.exists():
                continue
            if os.path.normcase(str(cand.resolve())) == cur_norm:
                continue
            cand.unlink()
            removed.append(cand)
        except OSError:
            continue
    return removed


def _get_process_image_path(pid: int) -> Path | None:
    """Return the full executable path for *pid* on Windows, or None on failure."""
    if sys.platform != "win32" or pid <= 0:
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        buf_len = ctypes.c_ulong(32768)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len))
        if not ok or not buf.value:
            return None
        return Path(buf.value)
    except Exception:
        return None
    finally:
        kernel32.CloseHandle(handle)


def collect_self_process_pids(current_exe: Path, pid: int | None = None) -> list[int]:
    """Collect PIDs of the current process (and PyInstaller parent bootloader if applicable)."""
    resolved_pid = os.getpid() if pid is None else int(pid)
    pids = [resolved_pid]
    if pid is None and sys.platform == "win32":
        try:
            ppid = os.getppid()
        except Exception:
            ppid = 0
        if ppid > 0 and ppid != resolved_pid:
            parent_img = _get_process_image_path(ppid)
            if parent_img is not None:
                try:
                    if os.path.normcase(str(parent_img.resolve())) == os.path.normcase(str(current_exe.resolve())):
                        pids.append(ppid)
                except OSError:
                    pass
    return pids


def _set_windows_hidden(path: Path, hidden: bool) -> None:
    """Best-effort set or clear the Windows FILE_ATTRIBUTE_HIDDEN flag on *path*."""
    if sys.platform != "win32":
        return
    FILE_ATTRIBUTE_HIDDEN = 0x02
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
    try:
        kernel32 = ctypes.windll.kernel32
        attrs = kernel32.GetFileAttributesW(str(path))
        if attrs == INVALID_FILE_ATTRIBUTES:
            return
        if hidden:
            new_attrs = attrs | FILE_ATTRIBUTE_HIDDEN
        else:
            new_attrs = attrs & ~FILE_ATTRIBUTE_HIDDEN
            if new_attrs == 0:
                new_attrs = FILE_ATTRIBUTE_NORMAL
        kernel32.SetFileAttributesW(str(path), new_attrs)
    except Exception:
        pass


def _try_swap_exe_in_place(
    current_exe: Path,
    new_exe: Path,
    pid: int,
    stage_dir: Path | None,
) -> Path | None:
    """Swap *current_exe* with *new_exe* while running (NTFS allows renaming running exes).

    Returns the backup path of the old executable to be deleted after exit, or None if
    the in-place swap could not be completed and deferred replacement should be used.
    """
    try:
        if os.path.normcase(str(current_exe.resolve())) == os.path.normcase(str(new_exe.resolve())):
            return None
    except OSError:
        return None
    if not current_exe.exists() or not new_exe.exists():
        return None

    same_drive = bool(
        current_exe.drive
        and new_exe.drive
        and os.path.normcase(current_exe.drive) == os.path.normcase(new_exe.drive)
    )

    if same_drive:
        backup_dir = stage_dir if stage_dir is not None else Path(tempfile.gettempdir())
        backup_dir.mkdir(parents=True, exist_ok=True)
        old_backup = backup_dir / f"{current_exe.stem}.old_{pid}{current_exe.suffix}"
        try:
            os.replace(current_exe, old_backup)
        except OSError:
            return None

        moved_new = False
        for _ in range(5):
            try:
                os.replace(new_exe, current_exe)
                moved_new = True
                break
            except OSError:
                time.sleep(0.2)

        if not moved_new:
            try:
                if not current_exe.exists() and old_backup.exists():
                    os.replace(old_backup, current_exe)
            except OSError:
                pass
            return None
        return old_backup

    # Different drives: stage copy inside current_exe.parent, then swap atomically
    old_backup = current_exe.with_name(f".{current_exe.name}.old")
    tmp_copy = current_exe.with_name(f".{current_exe.name}.new")
    try:
        shutil.copy2(new_exe, tmp_copy)
        os.replace(current_exe, old_backup)
        _set_windows_hidden(old_backup, True)
        os.replace(tmp_copy, current_exe)
        _set_windows_hidden(current_exe, False)
        try:
            new_exe.unlink(missing_ok=True)
        except OSError:
            pass
        return old_backup
    except OSError:
        try:
            if tmp_copy.exists():
                tmp_copy.unlink()
        except OSError:
            pass
        try:
            if not current_exe.exists() and old_backup.exists():
                os.replace(old_backup, current_exe)
                _set_windows_hidden(current_exe, False)
        except OSError:
            pass
        return None


def _ps_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_windows_updater_ps1(
    current_exe: Path,
    new_exe: Path,
    wait_pids: list[int],
    *,
    already_swapped: bool = False,
    cleanup_paths: list[Path] | None = None,
    stage_dir: Path | None = None,
    relaunch: bool = True,
) -> str:
    """Build a PowerShell script that waits for *wait_pids*, swaps/cleans files, and relaunches."""
    pid_list = ", ".join(str(int(p)) for p in (wait_pids or [os.getpid()]))
    target_q = _ps_quote(current_exe)
    new_q = _ps_quote(new_exe)
    work_dir_q = _ps_quote(current_exe.parent)
    legacy_upd_q = _ps_quote(current_exe.with_name(f"{current_exe.stem}.update.exe"))
    legacy_part_q = _ps_quote(current_exe.with_name(f"{current_exe.stem}.update.exe.part"))
    cleanup_q_items = ", ".join(_ps_quote(p) for p in (cleanup_paths or []))
    stage_q = _ps_quote(stage_dir) if stage_dir is not None else "''"

    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$target = {target_q}",
        f"$newFile = {new_q}",
        f"$workDir = {work_dir_q}",
        f"$waitPids = @({pid_list})",
        "$deadline = (Get-Date).AddSeconds(45)",
        "while ((Get-Date) -lt $deadline) {",
        "    $alive = $false",
        "    foreach ($p in $waitPids) {",
        "        if (Get-Process -Id $p -ErrorAction SilentlyContinue) { $alive = $true; break }",
        "    }",
        "    if (-not $alive) { break }",
        "    Start-Sleep -Milliseconds 250",
        "}",
    ]

    if not already_swapped:
        lines.extend(
            [
                "$swapOk = $false",
                "$swapDeadline = (Get-Date).AddSeconds(60)",
                "while ((Get-Date) -lt $swapDeadline) {",
                "    try {",
                "        Move-Item -LiteralPath $newFile -Destination $target -Force -ErrorAction Stop",
                "        $swapOk = $true",
                "        break",
                "    } catch {",
                "        try {",
                "            [System.IO.File]::Copy($newFile, $target, $true)",
                "            Remove-Item -LiteralPath $newFile -Force -ErrorAction SilentlyContinue",
                "            $swapOk = $true",
                "            break",
                "        } catch {",
                "            Start-Sleep -Milliseconds 350",
                "        }",
                "    }",
                "}",
            ]
        )
    else:
        lines.append("$swapOk = $true")

    if cleanup_q_items:
        lines.extend(
            [
                f"$cleanupPaths = @({cleanup_q_items})",
                "foreach ($cp in $cleanupPaths) {",
                "    if (-not $cp) { continue }",
                "    $cDeadline = (Get-Date).AddSeconds(30)",
                "    while ((Get-Date) -lt $cDeadline) {",
                "        if (-not (Test-Path -LiteralPath $cp)) { break }",
                "        Remove-Item -LiteralPath $cp -Force -ErrorAction SilentlyContinue",
                "        if (-not (Test-Path -LiteralPath $cp)) { break }",
                "        Start-Sleep -Milliseconds 300",
                "    }",
                "}",
            ]
        )

    lines.extend(
        [
            f"foreach ($leg in @({legacy_upd_q}, {legacy_part_q})) {{",
            "    if ($leg -and ($leg.ToLowerInvariant() -ne $target.ToLowerInvariant())) {",
            "        if (Test-Path -LiteralPath $leg) {",
            "            Remove-Item -LiteralPath $leg -Force -ErrorAction SilentlyContinue",
            "        }",
            "    }",
            "}",
        ]
    )

    if stage_dir is not None:
        lines.extend(
            [
                f"$stageDir = {stage_q}",
                "if ($stageDir -and (Test-Path -LiteralPath $stageDir)) {",
                "    Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue",
                "}",
            ]
        )

    if relaunch:
        lines.extend(
            [
                "if (Test-Path -LiteralPath $target) {",
                "    Start-Process -FilePath $target -WorkingDirectory $workDir",
                "}",
            ]
        )

    lines.append("Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue")
    return "\r\n".join(lines) + "\r\n"


def build_windows_updater_script(
    current_exe: Path,
    new_exe: Path,
    pid: int,
    *,
    wait_pids: list[int] | None = None,
    already_swapped: bool = False,
    cleanup_paths: list[Path] | None = None,
    stage_dir: Path | None = None,
) -> str:
    """Build a Windows .bat script that waits for *pid*, replaces *current_exe*, and relaunches it."""
    cur_esc = str(current_exe).replace("%", "%%")
    new_esc = str(new_exe).replace("%", "%%")
    legacy_upd = str(current_exe.with_name(f"{current_exe.stem}.update.exe")).replace("%", "%%")
    legacy_part = str(current_exe.with_name(f"{current_exe.stem}.update.exe.part")).replace("%", "%%")
    pids_to_wait = wait_pids or [pid]

    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        f'set "TARGET={cur_esc}"',
        f'set "NEWFILE={new_esc}"',
    ]

    for idx, wpid in enumerate(pids_to_wait):
        lines.extend(
            [
                f"set /a TRIES_{idx}=0",
                f":wait_pid_{idx}",
                f'"%SystemRoot%\\System32\\tasklist.exe" /NH /FI "PID eq {int(wpid)}" 2>nul | "%SystemRoot%\\System32\\findstr.exe" /R "\\<{int(wpid)}\\>" >nul',
                "if not errorlevel 1 (",
                f"    set /a TRIES_{idx}+=1",
                f"    if %TRIES_{idx}% GEQ 45 goto after_wait_{idx}",
                "    ping -n 2 127.0.0.1 >nul",
                f"    goto wait_pid_{idx}",
                ")",
                f":after_wait_{idx}",
            ]
        )

    if not already_swapped:
        lines.extend(
            [
                "set /a MTRIES=0",
                ":move_loop",
                'move /y "%NEWFILE%" "%TARGET%" >nul 2>&1',
                "if errorlevel 1 (",
                "    set /a MTRIES+=1",
                "    if %MTRIES% GEQ 45 goto end_fail",
                "    ping -n 2 127.0.0.1 >nul",
                "    goto move_loop",
                ")",
            ]
        )

    for cp in cleanup_paths or []:
        cp_esc = str(cp).replace("%", "%%")
        lines.append(f'del /f /q "{cp_esc}" >nul 2>&1')

    if os.path.normcase(legacy_upd) != os.path.normcase(cur_esc):
        lines.append(f'del /f /q "{legacy_upd}" >nul 2>&1')
    lines.append(f'del /f /q "{legacy_part}" >nul 2>&1')

    if stage_dir is not None:
        stage_esc = str(stage_dir).replace("%", "%%")
        lines.append(f'rmdir /s /q "{stage_esc}" >nul 2>&1')

    lines.extend(
        [
            'start "" "%TARGET%"',
            ":end_fail",
            'del "%~f0" >nul 2>&1',
        ]
    )
    return "\r\n".join(lines) + "\r\n"


def _resolve_powershell_exe() -> Path | None:
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidate = sys_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.is_file():
        return candidate
    found = shutil.which("powershell.exe")
    return Path(found) if found else None


def _is_temp_stage_dir(path: Path) -> bool:
    if not path.name.startswith("stalzone_update_"):
        return False
    try:
        temp_root = os.path.normcase(str(Path(tempfile.gettempdir()).resolve()))
        parent_norm = os.path.normcase(str(path.parent.resolve()))
        return parent_norm == temp_root
    except OSError:
        return False


def apply_windows_exe_update(
    new_exe: Path,
    current_exe: Path | None = None,
    pid: int | None = None,
    *,
    relaunch: bool = True,
    allow_in_place_swap: bool = True,
) -> Path:
    """Swap the running .exe (in-place when possible), clean up old files, and restart."""
    resolved_cur = Path(sys.executable).resolve() if current_exe is None else Path(current_exe).resolve()
    resolved_new = Path(new_exe).resolve()
    resolved_pid = os.getpid() if pid is None else int(pid)

    # Collect PIDs before any rename so parent image path comparison remains accurate
    wait_pids = collect_self_process_pids(resolved_cur, pid=pid)
    stage_dir = resolved_new.parent if _is_temp_stage_dir(resolved_new.parent) else None

    old_backup: Path | None = None
    if allow_in_place_swap:
        old_backup = _try_swap_exe_in_place(resolved_cur, resolved_new, resolved_pid, stage_dir)

    already_swapped = old_backup is not None
    cleanup_paths = [old_backup] if old_backup is not None else []

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    ps_exe = _resolve_powershell_exe()

    if ps_exe is not None:
        script_path = Path(tempfile.gettempdir()) / f"stalzone_updater_{resolved_pid}.ps1"
        script_text = build_windows_updater_ps1(
            resolved_cur,
            resolved_new,
            wait_pids,
            already_swapped=already_swapped,
            cleanup_paths=cleanup_paths,
            stage_dir=stage_dir,
            relaunch=relaunch,
        )
        with open(script_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(script_text)
        cmd = [
            str(ps_exe),
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ]
    else:
        script_path = Path(tempfile.gettempdir()) / f"stalzone_updater_{resolved_pid}.bat"
        script_text = build_windows_updater_script(
            resolved_cur,
            resolved_new,
            resolved_pid,
            wait_pids=wait_pids,
            already_swapped=already_swapped,
            cleanup_paths=cleanup_paths,
            stage_dir=stage_dir,
        )
        with open(script_path, "w", encoding="utf-8", newline="") as f:
            f.write(script_text)
        comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        cmd = [comspec, "/c", str(script_path)]

    subprocess.Popen(
        cmd,
        env=clean_pyinstaller_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return script_path
