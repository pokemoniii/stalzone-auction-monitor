"""Asynchronous item icon loader & disk cache for STALZONE Auction Monitor."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import threading
import time

from PySide6.QtCore import QObject, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QPolygonF
import requests

from catalog import ItemCatalog
from updater import APP_VERSION


ICON_BASE_URLS = (
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/global",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
)


class ItemIconLoader(QObject):
    """Thread-safe async loader that maps each item_id strictly to its own catalog icon."""

    icon_ready = Signal(str)

    def __init__(self, catalog: ItemCatalog, icons_dir: str | Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.icons_dir = Path(icons_dir)
        self._lock = threading.Lock()
        self._originals: dict[str, QPixmap] = {}
        self._scaled: dict[tuple[str, int], QPixmap] = {}
        self._icons: dict[tuple[str, int], QIcon] = {}
        self._missing_on_disk: set[str] = set()
        self._in_flight: set[str] = set()
        self._negative: dict[str, float] = {}
        self._stopped = False

        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="icon-dl")
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": f"STALZONE-Auction-Monitor/{APP_VERSION}"})

    def get_pixmap(self, item_id: str, size: int = 40, *, fetch_if_missing: bool = True) -> QPixmap | None:
        """Return cached scaled QPixmap for item_id, or None while fetching asynchronously."""
        if not item_id:
            return None
        key = (item_id, int(size))
        with self._lock:
            cached = self._scaled.get(key)
            if cached is not None:
                return cached
            orig = self._originals.get(item_id)
            if orig is not None:
                scaled = orig.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self._scaled[key] = scaled
                return scaled
            known_missing = item_id in self._missing_on_disk

        if not known_missing:
            local_path = self.icons_dir / f"{item_id}.png"
            if local_path.is_file():
                try:
                    img = QImage(str(local_path))
                    if not img.isNull():
                        pix = QPixmap.fromImage(img)
                        scaled = pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                        with self._lock:
                            self._originals[item_id] = pix
                            self._scaled[key] = scaled
                        return scaled
                except Exception:
                    pass
            with self._lock:
                self._missing_on_disk.add(item_id)

        if fetch_if_missing:
            self._schedule_download(item_id)
        return None

    def get_icon(self, item_id: str, size: int = 20, *, fetch_if_missing: bool = True) -> QIcon | None:
        """Return cached QIcon for item_id, or None while fetching asynchronously."""
        if not item_id:
            return None
        key = (item_id, int(size))
        with self._lock:
            cached = self._icons.get(key)
            if cached is not None:
                return cached
        pix = self.get_pixmap(item_id, size, fetch_if_missing=fetch_if_missing)
        if pix is None:
            return None
        icon = QIcon(pix)
        with self._lock:
            self._icons[key] = icon
        return icon

    def _schedule_download(self, item_id: str) -> None:
        if self._stopped:
            return
        item = self.catalog.by_id.get(item_id)
        if item is None or not item.icon_path:
            return

        with self._lock:
            if item_id in self._in_flight:
                return
            neg_ts = self._negative.get(item_id)
            if neg_ts is not None and (time.time() - neg_ts) < 600.0:
                return
            self._in_flight.add(item_id)

        rel = item.icon_path if item.icon_path.startswith("/") else f"/{item.icon_path}"
        try:
            self._pool.submit(self._download_worker, item_id, rel)
        except RuntimeError:
            with self._lock:
                self._in_flight.discard(item_id)

    def _download_worker(self, item_id: str, rel_path: str) -> None:
        local_path = self.icons_dir / f"{item_id}.png"
        loaded_img: QImage | None = None
        try:
            for base_url in ICON_BASE_URLS:
                if self._stopped:
                    return
                try:
                    resp = self._session.get(f"{base_url}{rel_path}", timeout=6)
                    if resp.status_code == 200 and resp.content:
                        img = QImage.fromData(resp.content)
                        if not img.isNull():
                            self.icons_dir.mkdir(parents=True, exist_ok=True)
                            tmp = local_path.with_suffix(".tmp")
                            tmp.write_bytes(resp.content)
                            os.replace(tmp, local_path)
                            with self._lock:
                                self._missing_on_disk.discard(item_id)
                                self._originals.pop(item_id, None)
                                for k in [k for k in self._scaled if k[0] == item_id]:
                                    del self._scaled[k]
                                for k in [k for k in self._icons if k[0] == item_id]:
                                    del self._icons[k]
                            loaded_img = img
                            break
                except Exception:
                    continue

            if loaded_img is not None and not self._stopped:
                self.icon_ready.emit(item_id)
            elif not self._stopped:
                with self._lock:
                    self._negative[item_id] = time.time()
        finally:
            with self._lock:
                self._in_flight.discard(item_id)

    def shutdown(self) -> None:
        self._stopped = True
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        try:
            self._session.close()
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
