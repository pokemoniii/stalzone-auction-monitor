"""Asynchronous item icon loader & disk cache for STALZONE Auction Monitor."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import threading
import time

from PySide6.QtCore import QObject, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QPolygonF
import requests

from catalog import ItemCatalog, resolve_local_asset_path
from updater import APP_VERSION


ICON_BASE_URLS = (
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/global",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
)

_MAX_ORIGINALS = 512
_MAX_SCALED = 1024
_MAX_ICONS = 1024
_MAX_LOADED_IMAGES = 256


def _lru_get(cache: OrderedDict, key):
    val = cache.get(key)
    if val is not None:
        cache.move_to_end(key)
    return val


def _lru_put(cache: OrderedDict, key, value, max_size: int) -> None:
    if key in cache:
        cache.move_to_end(key)
        cache[key] = value
        return
    cache[key] = value
    while len(cache) > max_size:
        cache.popitem(last=False)


class ItemIconLoader(QObject):
    """Thread-safe async loader that maps each item_id strictly to its own catalog icon."""

    icon_ready = Signal(str)

    def __init__(self, catalog: ItemCatalog, icons_dir: str | Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.icons_dir = Path(icons_dir)
        self._lock = threading.Lock()
        self._originals: OrderedDict[str, QPixmap] = OrderedDict()
        self._scaled: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._icons: OrderedDict[tuple[str, int], QIcon] = OrderedDict()
        self._loaded_images: OrderedDict[str, QImage] = OrderedDict()
        self._scaled_sizes: dict[str, set[int]] = {}
        self._icon_sizes: dict[str, set[int]] = {}
        self._missing_on_disk: set[str] = set()
        self._in_flight: set[str] = set()
        self._negative: dict[str, float] = {}
        self._extra_icon_paths: dict[str, str] = {}
        self._stopped = False

        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="icon-dl")
        self._thread_local = threading.local()
        self._sessions: list[requests.Session] = []
        self._active_workers = 0

    def _get_session(self) -> requests.Session:
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": f"STALZONE-Auction-Monitor/{APP_VERSION}"})
            self._thread_local.session = sess
            with self._lock:
                self._sessions.append(sess)
        return sess

    def _close_thread_session(self) -> None:
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            return
        self._thread_local.session = None
        with self._lock:
            try:
                self._sessions.remove(sess)
            except ValueError:
                pass
        try:
            sess.close()
        except Exception:
            pass

    def _invalidate_item_caches(self, item_id: str) -> None:
        """Invalidate RAM caches for one item_id in O(sizes_used) under self._lock."""
        self._originals.pop(item_id, None)
        s_sizes = self._scaled_sizes.pop(item_id, None)
        if s_sizes:
            for sz in s_sizes:
                self._scaled.pop((item_id, sz), None)
        i_sizes = self._icon_sizes.pop(item_id, None)
        if i_sizes:
            for sz in i_sizes:
                self._icons.pop((item_id, sz), None)

    def _record_scaled(self, item_id: str, size: int, pix: QPixmap) -> None:
        key = (item_id, size)
        _lru_put(self._scaled, key, pix, _MAX_SCALED)
        self._scaled_sizes.setdefault(item_id, set()).add(size)

    def _record_icon(self, item_id: str, size: int, icon: QIcon) -> None:
        key = (item_id, size)
        _lru_put(self._icons, key, icon, _MAX_ICONS)
        self._icon_sizes.setdefault(item_id, set()).add(size)

    def register_icon_paths(self, mapping: dict[str, str]) -> None:
        """Register additional item_id -> icon_path mappings (e.g. non-auctionable loot items)."""
        if not mapping:
            return
        with self._lock:
            for item_id, icon_path in mapping.items():
                if item_id and icon_path:
                    self._extra_icon_paths[item_id] = icon_path

    def get_pixmap(self, item_id: str, size: int = 40, *, fetch_if_missing: bool = True) -> QPixmap | None:
        """Return cached scaled QPixmap for item_id from RAM only, or schedule async disk/network load."""
        if not item_id:
            return None
        sz = int(size)
        key = (item_id, sz)
        pending_img: QImage | None = None
        with self._lock:
            cached = _lru_get(self._scaled, key)
            if cached is not None:
                return cached
            orig = _lru_get(self._originals, item_id)
            if orig is not None:
                scaled = orig.scaled(sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self._record_scaled(item_id, sz, scaled)
                return scaled
            pending_img = self._loaded_images.pop(item_id, None)
            known_missing = item_id in self._missing_on_disk

        if pending_img is not None and not pending_img.isNull():
            pix = QPixmap.fromImage(pending_img)
            if not pix.isNull():
                scaled = pix.scaled(sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                with self._lock:
                    _lru_put(self._originals, item_id, pix, _MAX_ORIGINALS)
                    self._record_scaled(item_id, sz, scaled)
                return scaled

        if fetch_if_missing or not known_missing:
            self._schedule_download(item_id, allow_network=fetch_if_missing)
        return None

    def get_icon(self, item_id: str, size: int = 20, *, fetch_if_missing: bool = True) -> QIcon | None:
        """Return cached QIcon for item_id, or None while fetching asynchronously."""
        if not item_id:
            return None
        sz = int(size)
        key = (item_id, sz)
        with self._lock:
            cached = _lru_get(self._icons, key)
            if cached is not None:
                return cached
        pix = self.get_pixmap(item_id, sz, fetch_if_missing=fetch_if_missing)
        if pix is None:
            return None
        icon = QIcon(pix)
        with self._lock:
            self._record_icon(item_id, sz, icon)
        return icon

    def _schedule_download(self, item_id: str, *, allow_network: bool = True) -> None:
        if self._stopped:
            return
        item = self.catalog.by_id.get(item_id)
        icon_path = item.icon_path if item is not None else ""

        with self._lock:
            if not icon_path:
                icon_path = self._extra_icon_paths.get(item_id, "")
            if allow_network and not icon_path:
                # Still allow local disk cache lookup even if no remote path is registered
                pass
            if item_id in self._in_flight:
                return
            if not allow_network and item_id in self._missing_on_disk:
                return
            if allow_network:
                neg_ts = self._negative.get(item_id)
                if neg_ts is not None and (time.time() - neg_ts) < 600.0 and item_id in self._missing_on_disk:
                    return
            self._in_flight.add(item_id)

        try:
            self._pool.submit(self._download_worker, item_id, icon_path, allow_network)
        except RuntimeError:
            with self._lock:
                self._in_flight.discard(item_id)

    def _download_worker(self, item_id: str, icon_path: str, allow_network: bool = True) -> None:
        with self._lock:
            self._active_workers += 1
        local_path = self.icons_dir / f"{item_id}.png"
        loaded_img: QImage | None = None
        try:
            if self._stopped:
                return

            # 1. Check already-cached local PNG on worker thread (never on UI thread)
            if local_path.is_file():
                try:
                    img = QImage(str(local_path))
                    if not img.isNull():
                        with self._lock:
                            self._missing_on_disk.discard(item_id)
                            _lru_put(self._loaded_images, item_id, img, _MAX_LOADED_IMAGES)
                        loaded_img = img
                except Exception:
                    loaded_img = None

            if loaded_img is None:
                with self._lock:
                    self._missing_on_disk.add(item_id)

            # 2. If not cached on disk, resolve bundled asset or download over HTTP
            if loaded_img is None and icon_path and not self._stopped:
                if icon_path.startswith(("http://", "https://")):
                    rel = icon_path
                    local_asset = None
                    urls = [rel, f"https://cdn3.stalzone.wiki/exbo_item_parser/other/{item_id}.png"]
                else:
                    local_asset = resolve_local_asset_path(icon_path)
                    rel = icon_path if icon_path.startswith("/") else f"/{icon_path}"
                    urls = [f"{base_url}{rel}" for base_url in ICON_BASE_URLS]

                if local_asset is not None and not self._stopped:
                    try:
                        img = QImage(str(local_asset))
                        if not img.isNull():
                            self.icons_dir.mkdir(parents=True, exist_ok=True)
                            tmp = local_path.with_suffix(".tmp")
                            shutil.copyfile(local_asset, tmp)
                            os.replace(tmp, local_path)
                            with self._lock:
                                self._missing_on_disk.discard(item_id)
                                self._invalidate_item_caches(item_id)
                                _lru_put(self._loaded_images, item_id, img, _MAX_LOADED_IMAGES)
                            loaded_img = img
                    except Exception:
                        loaded_img = None

                if loaded_img is None and local_asset is None and allow_network and not self._stopped:
                    sess = self._get_session()
                    for url in urls:
                        if self._stopped:
                            return
                        try:
                            resp = sess.get(url, timeout=6)
                            if resp.status_code == 200 and resp.content:
                                img = QImage.fromData(resp.content)
                                if not img.isNull():
                                    self.icons_dir.mkdir(parents=True, exist_ok=True)
                                    tmp = local_path.with_suffix(".tmp")
                                    tmp.write_bytes(resp.content)
                                    os.replace(tmp, local_path)
                                    with self._lock:
                                        self._missing_on_disk.discard(item_id)
                                        self._invalidate_item_caches(item_id)
                                        _lru_put(self._loaded_images, item_id, img, _MAX_LOADED_IMAGES)
                                    loaded_img = img
                                    break
                        except Exception:
                            continue

            if loaded_img is not None and not self._stopped:
                try:
                    self.icon_ready.emit(item_id)
                except RuntimeError:
                    pass
            elif allow_network and not self._stopped and icon_path:
                with self._lock:
                    self._negative[item_id] = time.time()
        finally:
            with self._lock:
                self._in_flight.discard(item_id)
                self._active_workers = max(0, self._active_workers - 1)
                should_close = self._stopped
            if should_close:
                self._close_thread_session()

    def shutdown(self) -> None:
        self._stopped = True
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        with self._lock:
            if self._active_workers == 0:
                sessions = list(self._sessions)
                self._sessions.clear()
            else:
                sessions = []
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass


_FALLBACK_CACHE: dict[tuple[int, str], QPixmap] = {}


def make_fallback_pixmap(size: int, rarity_hex: str = "#64748b") -> QPixmap:
    """Render a minimal vector diamond/crystal placeholder while an icon loads."""
    key = (int(size), str(rarity_hex or "#64748b"))
    cached = _FALLBACK_CACHE.get(key)
    if cached is not None:
        return cached
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)

    col = QColor(rarity_hex)
    if not col.isValid():
        col = QColor("#64748b")
    col.setAlpha(170)

    cx = size / 2.0
    cy = size / 2.0
    r = size * 0.30
    poly = QPolygonF(
        [
            QPointF(cx, cy - r),
            QPointF(cx + r * 0.85, cy),
            QPointF(cx, cy + r),
            QPointF(cx - r * 0.85, cy),
        ]
    )
    fill = QColor(col)
    fill.setAlpha(35)
    painter.setPen(QPen(col, 1.5))
    painter.setBrush(fill)
    painter.drawPolygon(poly)
    painter.end()
    _FALLBACK_CACHE[key] = pix
    return pix
