"""Screenshot loot recognizer: local OpenCV icon-index matcher + optional Vision API."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Callable

import requests

try:
    import cv2
    import numpy as np

    HAS_CV2 = True
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    HAS_CV2 = False

from catalog import resolve_local_asset_path
from loot_catalog import CORE_LOOT_CATEGORIES, DB_BASE_URLS, LootCatalog, LootItemInfo, is_open_world_loot


_PATCH_SIZE = 48
_INDEX_VERSION = 3
_SLOT_BG_BGR = (29, 27, 25)
_STACKABLE_CATS = frozenset({"misc", "supply", "bullet", "grenade", "other", "trash", "barter"})
_RARITY_NAME_TO_QLT = {
    "обычный": 0,
    "обычн": 0,
    "необычный": 1,
    "необычн": 1,
    "особый": 2,
    "редкий": 3,
    "редк": 3,
    "исключительный": 4,
    "искл": 4,
    "легендарный": 5,
    "лег": 5,
    "common": 0,
    "uncommon": 1,
    "special": 2,
    "rare": 3,
    "exclusive": 4,
    "legendary": 5,
}


@dataclass(slots=True)
class DetectedLootSlot:
    cell_rect: tuple[int, int, int, int]
    item_id: str
    confidence: float
    candidates: list[tuple[str, float]] = field(default_factory=list)
    qlt: int = 0
    ptn: int = 0
    amount: int = 1
    amount_uncertain: bool = False
    grid_span: tuple[int, int] = (1, 1)
    is_unrecognized: bool = False


def _require_cv2() -> None:
    if not HAS_CV2:
        raise RuntimeError(
            "Для локального распознавания требуются opencv-python и numpy. "
            "Установите их командой: pip install opencv-python numpy"
        )


def _make_ui_mask(span: tuple[int, int] = (1, 1)) -> "np.ndarray":
    sz = _PATCH_SIZE
    m = np.ones((sz, sz), dtype=bool)
    if span[0] >= 2 and span[1] >= 2:
        m[:15, :] = False
        m[38:, :24] = False
    elif span == (1, 2):
        m[:, :11] = False
        m[:, 37:] = False
        m[:10, 26:] = False
        m[38:, :32] = False
    else:
        m[:12, 26:] = False
        m[35:, :34] = False
        m[:13, :13] = False
    m[:2, :] = False
    m[-2:, :] = False
    m[:, :2] = False
    m[:, -2:] = False
    return m


def _imread_unicode(path: Path, flags: int | None = None) -> "np.ndarray | None":
    """Read an image from a path that may contain non-ASCII (e.g. Cyrillic) characters."""
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
        if buf.size == 0:
            return None
        fl = cv2.IMREAD_UNCHANGED if flags is None else flags
        return cv2.imdecode(buf, fl)
    except Exception:
        return None


def _compute_bgr_grad_vecs(img_48: "np.ndarray", mask_48: "np.ndarray") -> tuple["np.ndarray", "np.ndarray"]:
    m3 = np.repeat(mask_48[:, :, None], 3, axis=2)
    f = img_48.astype(np.float32)
    fg = f[m3]
    mean_b = float(fg.mean()) if fg.size else 0.0
    v = np.where(m3, f - mean_b, 0.0).reshape(-1)
    nv = float(np.linalg.norm(v))
    if nv > 1e-5:
        v /= nv

    g = cv2.cvtColor(img_48, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    gm = np.sqrt(gx * gx + gy * gy)
    fg_g = gm[mask_48]
    mean_g = float(fg_g.mean()) if fg_g.size else 0.0
    gv = np.where(mask_48, gm - mean_g, 0.0).reshape(-1)
    ng = float(np.linalg.norm(gv))
    if ng > 1e-5:
        gv /= ng

    return v.astype(np.float32), gv.astype(np.float32)


def _build_vecs_from_raw(raw_comps: "np.ndarray") -> tuple["np.ndarray", "np.ndarray"]:
    """Vectorized computation of (comp_vecs, grad_vecs) from (N, 48, 48, 3) uint8 patches."""
    n = int(raw_comps.shape[0])
    if n == 0:
        return (
            np.zeros((0, _PATCH_SIZE * _PATCH_SIZE * 3), dtype=np.float32),
            np.zeros((0, _PATCH_SIZE * _PATCH_SIZE), dtype=np.float32),
        )
    ui_base = _make_ui_mask((1, 1))
    m3 = np.repeat(ui_base[:, :, None], 3, axis=2)
    f = raw_comps.astype(np.float32)
    means = f[:, m3].mean(axis=1, keepdims=True)
    comp = np.where(m3[None, ...], f - means[:, None, None, :], 0.0).reshape(n, -1)
    norms = np.linalg.norm(comp, axis=1, keepdims=True)
    comp /= np.maximum(norms, 1e-5)

    grays = (0.114 * f[..., 0] + 0.587 * f[..., 1] + 0.299 * f[..., 2]).astype(np.float32)
    grads = np.empty((n, _PATCH_SIZE * _PATCH_SIZE), dtype=np.float32)
    for i in range(n):
        gx = cv2.Sobel(grays[i], cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(grays[i], cv2.CV_32F, 0, 1, ksize=3)
        gm = np.sqrt(gx * gx + gy * gy)
        mg = float(gm[ui_base].mean())
        gv = np.where(ui_base, gm - mg, 0.0).reshape(-1)
        ng = float(np.linalg.norm(gv))
        grads[i] = gv / ng if ng > 1e-5 else gv
    return comp.astype(np.float32), grads.astype(np.float32)


class LootIconIndex:
    """Precomputed vectorized 48x48 dark-slot icon index for fast OpenCV matching."""

    def __init__(
        self,
        item_ids: list[str],
        comp_vecs: "np.ndarray",
        grad_vecs: "np.ndarray",
        raw_comps: "np.ndarray",
        masks: "np.ndarray",
    ) -> None:
        self.item_ids = item_ids
        self.comp_vecs = comp_vecs
        self.grad_vecs = grad_vecs
        self.raw_comps = raw_comps
        self.masks = masks
        self._id_to_idx = {iid: i for i, iid in enumerate(item_ids)}
        self._feat_lock = threading.Lock()
        self._tmpl_feat_cache: dict[int, tuple["np.ndarray", "np.ndarray", "np.ndarray"]] = {}

    def _get_template_features(self, idx: int) -> tuple["np.ndarray", "np.ndarray", "np.ndarray"]:
        """Lazily compute and cache (float32 BGR, gradient magnitude, float32 LAB) for a template."""
        cached = self._tmpl_feat_cache.get(idx)
        if cached is not None:
            return cached
        t_bgr = self.raw_comps[idx]
        tf = t_bgr.astype(np.float32)
        g = cv2.cvtColor(t_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
        tg = np.sqrt(gx * gx + gy * gy)
        tl = cv2.cvtColor(t_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        val = (tf, tg, tl)
        with self._feat_lock:
            self._tmpl_feat_cache[idx] = val
        return val

    @property
    def size(self) -> int:
        return len(self.item_ids)

    @classmethod
    def empty(cls) -> "LootIconIndex":
        _require_cv2()
        return cls(
            item_ids=[],
            comp_vecs=np.zeros((0, _PATCH_SIZE * _PATCH_SIZE * 3), dtype=np.float32),
            grad_vecs=np.zeros((0, _PATCH_SIZE * _PATCH_SIZE), dtype=np.float32),
            raw_comps=np.zeros((0, _PATCH_SIZE, _PATCH_SIZE, 3), dtype=np.uint8),
            masks=np.zeros((0, _PATCH_SIZE, _PATCH_SIZE), dtype=np.uint8),
        )

    @classmethod
    def _load_npz(
        cls,
        path: Path,
        catalog: LootCatalog,
        *,
        expected_stems: list[str] | None = None,
    ) -> "LootIconIndex | None":
        try:
            with open(path, "rb") as f:
                with np.load(f, allow_pickle=False) as data:
                    ver = int(data["version"][0]) if "version" in data else 1
                    if ver not in (2, _INDEX_VERSION):
                        return None
                    cached_ids = [str(x) for x in data["item_ids"].tolist()]
                    if not cached_ids:
                        return None
                    if expected_stems is not None:
                        cached_source = (
                            [str(x) for x in data["source_stems"].tolist()]
                            if "source_stems" in data
                            else cached_ids
                        )
                        if cached_source != expected_stems:
                            return None
                    raw_comps = np.array(data["raw_comps"], dtype=np.uint8)
                    if "masks_packed" in data:
                        packed = np.array(data["masks_packed"], dtype=np.uint8)
                        total_bits = len(cached_ids) * _PATCH_SIZE * _PATCH_SIZE
                        masks = np.unpackbits(packed)[:total_bits].reshape(
                            (len(cached_ids), _PATCH_SIZE, _PATCH_SIZE)
                        )
                    else:
                        masks = np.array(data["masks"], dtype=np.uint8)
                    if "comp_vecs" in data and "grad_vecs" in data:
                        comp_vecs = np.array(data["comp_vecs"], dtype=np.float32)
                        grad_vecs = np.array(data["grad_vecs"], dtype=np.float32)
                    else:
                        comp_vecs, grad_vecs = _build_vecs_from_raw(raw_comps)
            n = len(cached_ids)
            if (
                raw_comps.shape[0] != n
                or masks.shape[0] != n
                or comp_vecs.shape[0] != n
                or grad_vecs.shape[0] != n
            ):
                return None
            if catalog.by_id:
                keep = [i for i, iid in enumerate(cached_ids) if iid in catalog.by_id]
                if not keep:
                    return None
                if len(keep) < len(cached_ids):
                    keep_arr = np.array(keep, dtype=np.intp)
                    cached_ids = [cached_ids[i] for i in keep]
                    comp_vecs = comp_vecs[keep_arr]
                    grad_vecs = grad_vecs[keep_arr]
                    raw_comps = raw_comps[keep_arr]
                    masks = masks[keep_arr]
        except Exception:
            return None

        return cls(
            item_ids=cached_ids,
            comp_vecs=comp_vecs,
            grad_vecs=grad_vecs,
            raw_comps=raw_comps,
            masks=masks,
        )

    @classmethod
    def build_or_load(
        cls,
        icons_dir: str | Path,
        index_path: str | Path,
        catalog: LootCatalog,
        *,
        force_rebuild: bool = False,
        bundled_index_path: str | Path | None = None,
    ) -> "LootIconIndex":
        _require_cv2()
        i_dir = Path(icons_dir)
        idx_path = Path(index_path)
        bundled_p = (
            Path(bundled_index_path)
            if bundled_index_path is not None
            else resolve_local_asset_path("assets/loot_bundle/loot_icon_index.npz")
        )

        png_files = sorted(i_dir.glob("*.png")) if i_dir.is_dir() else []
        valid_files = [p for p in png_files if (not catalog.by_id or p.stem in catalog.by_id)]
        valid_stems = [p.stem for p in valid_files]

        if not force_rebuild:
            if valid_stems:
                # Check bundled count BEFORE loading disk_idx so we never load two NPZ files.
                if bundled_p is not None and bundled_p.is_file():
                    bundled_count = 0
                    try:
                        with open(bundled_p, "rb") as f:
                            with np.load(f, allow_pickle=False) as bdata:
                                if "item_ids" in bdata:
                                    b_ids = bdata["item_ids"]
                                    if catalog.by_id:
                                        bundled_count = sum(1 for x in b_ids.tolist() if str(x) in catalog.by_id)
                                    else:
                                        bundled_count = int(b_ids.shape[0])
                    except Exception:
                        bundled_count = 0
                    if bundled_count > len(valid_stems):
                        bundled_idx = cls._load_npz(bundled_p, catalog, expected_stems=None)
                        if bundled_idx is not None and bundled_idx.size > len(valid_stems):
                            return bundled_idx
                if idx_path.is_file():
                    disk_idx = cls._load_npz(idx_path, catalog, expected_stems=valid_stems)
                    if disk_idx is not None:
                        return disk_idx
            else:
                if idx_path.is_file():
                    disk_idx = cls._load_npz(idx_path, catalog, expected_stems=None)
                    if disk_idx is not None:
                        return disk_idx
                if bundled_p is not None and bundled_p.is_file():
                    bundled_idx = cls._load_npz(bundled_p, catalog, expected_stems=None)
                    if bundled_idx is not None:
                        return bundled_idx
                return cls.empty()

        bg = np.array(_SLOT_BG_BGR, dtype=np.float32)
        sz = _PATCH_SIZE
        pad = 2

        item_ids: list[str] = []
        raw_list: list[np.ndarray] = []
        mask_list: list[np.ndarray] = []

        for p in valid_files:
            raw = _imread_unicode(p, cv2.IMREAD_UNCHANGED)
            if raw is None or raw.ndim < 3:
                continue
            ih, iw = raw.shape[:2]
            if raw.shape[2] == 4:
                a = raw[:, :, 3:4].astype(np.float32) / 255.0
                comp_full = raw[:, :, :3].astype(np.float32) * a + bg * (1.0 - a)
                alpha_u8 = raw[:, :, 3]
            else:
                comp_full = raw[:, :, :3].astype(np.float32)
                alpha_u8 = np.full((ih, iw), 255, dtype=np.uint8)

            sc = min((sz - 2 * pad) / max(1, iw), (sz - 2 * pad) / max(1, ih))
            nw, nh = max(1, int(round(iw * sc))), max(1, int(round(ih * sc)))
            canv_c = np.full((sz, sz, 3), bg, dtype=np.float32)
            canv_a = np.zeros((sz, sz), dtype=np.uint8)
            ox, oy = (sz - nw) // 2, (sz - nh) // 2
            canv_c[oy : oy + nh, ox : ox + nw] = cv2.resize(comp_full, (nw, nh), interpolation=cv2.INTER_AREA)
            canv_a[oy : oy + nh, ox : ox + nw] = cv2.resize(alpha_u8, (nw, nh), interpolation=cv2.INTER_AREA)

            canv_u8 = np.clip(canv_c, 0, 255).astype(np.uint8)
            item_ids.append(p.stem)
            raw_list.append(canv_u8)
            mask_list.append((canv_a > 90).astype(np.uint8))

        if not item_ids:
            if bundled_p is not None and bundled_p.is_file():
                bundled_idx = cls._load_npz(bundled_p, catalog, expected_stems=None)
                if bundled_idx is not None:
                    return bundled_idx
            return cls.empty()

        raw_comps = np.stack(raw_list).astype(np.uint8)
        masks = np.stack(mask_list).astype(np.uint8)
        comp_vecs, grad_vecs = _build_vecs_from_raw(raw_comps)

        idx = cls(
            item_ids=item_ids,
            comp_vecs=comp_vecs,
            grad_vecs=grad_vecs,
            raw_comps=raw_comps,
            masks=masks,
        )
        try:
            idx_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = idx_path.with_name(f"{idx_path.name}.tmp.npz")
            with open(tmp, "wb") as f:
                np.savez_compressed(
                    f,
                    version=np.array([_INDEX_VERSION], dtype=np.int32),
                    item_ids=np.array(idx.item_ids),
                    source_stems=np.array(valid_stems),
                    raw_comps=idx.raw_comps,
                    masks_packed=np.packbits(idx.masks.reshape(-1)),
                )
            os.replace(tmp, idx_path)
        except Exception:
            pass
        return idx

    @staticmethod
    def download_missing_icons(
        catalog: LootCatalog,
        icons_dir: str | Path,
        *,
        categories: tuple[str, ...] = CORE_LOOT_CATEGORIES,
        progress_cb: Callable[[int, int, int], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> tuple[int, int]:
        """Download missing icon PNGs into icons_dir. Returns (downloaded, total_target)."""
        i_dir = Path(icons_dir)
        i_dir.mkdir(parents=True, exist_ok=True)
        cat_set = set(categories)
        use_open_world_filter = categories == CORE_LOOT_CATEGORIES
        targets = [
            it
            for it in catalog.items
            if it.icon_path
            and (not cat_set or it.category in cat_set)
            and (not use_open_world_filter or is_open_world_loot(it))
            and not (i_dir / f"{it.item_id}.png").is_file()
        ]
        total = len(targets)
        if total == 0:
            return 0, 0

        downloaded = 0
        done = 0
        thread_local = threading.local()
        sessions: list[requests.Session] = []
        lock = threading.Lock()

        def _get_sess() -> requests.Session:
            s = getattr(thread_local, "session", None)
            if s is None:
                s = requests.Session()
                thread_local.session = s
                with lock:
                    sessions.append(s)
            return s

        def _dl_one(it: LootItemInfo) -> bool:
            out_path = i_dir / f"{it.item_id}.png"
            local_asset = resolve_local_asset_path(it.icon_path)
            if local_asset is not None:
                try:
                    tmp = out_path.with_suffix(".tmp")
                    shutil.copyfile(local_asset, tmp)
                    os.replace(tmp, out_path)
                    return True
                except Exception:
                    return False

            if it.icon_path.startswith(("http://", "https://")):
                urls = [
                    it.icon_path,
                    f"https://cdn3.stalzone.wiki/exbo_item_parser/other/{it.item_id}.png",
                ]
            else:
                rel = it.icon_path if it.icon_path.startswith("/") else f"/{it.icon_path}"
                urls = [f"{base_url}{rel}" for base_url in DB_BASE_URLS]

            session = _get_sess()
            for url in urls:
                if stop_event is not None and stop_event.is_set():
                    return False
                try:
                    resp = session.get(url, timeout=6)
                    if resp.status_code == 200 and resp.content and resp.content.startswith(b"\x89PNG\r\n\x1a\n"):
                        tmp = out_path.with_suffix(".tmp")
                        tmp.write_bytes(resp.content)
                        os.replace(tmp, out_path)
                        return True
                except Exception:
                    continue
            return False

        pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="loot-icon-dl")
        cancelled = False
        try:
            futs = [pool.submit(_dl_one, it) for it in targets]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    ok = fut.result()
                except Exception:
                    ok = False
                with lock:
                    done += 1
                    if ok:
                        downloaded += 1
                    if progress_cb is not None:
                        progress_cb(done, total, downloaded)
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)
            for s in sessions:
                try:
                    s.close()
                except Exception:
                    pass
        return downloaded, total

    def match_patch(
        self,
        patch_bgr: "np.ndarray",
        *,
        span: tuple[int, int] = (1, 1),
        top_k: int = 5,
    ) -> list[tuple[str, float, "np.ndarray"]]:
        """Match an inventory cell patch against indexed icons."""
        _require_cv2()
        if self.size == 0:
            return []

        sz = _PATCH_SIZE
        ph, pw = patch_bgr.shape[:2]
        q_ui = _make_ui_mask(span)

        if span[0] != span[1]:
            canv = np.full((sz, sz, 3), _SLOT_BG_BGR, dtype=np.float32)
            sc = min((sz - 2) / max(1, pw), (sz - 2) / max(1, ph))
            nw, nh = max(1, int(round(pw * sc))), max(1, int(round(ph * sc)))
            ox, oy = (sz - nw) // 2, (sz - nh) // 2
            canv[oy : oy + nh, ox : ox + nw] = cv2.resize(patch_bgr, (nw, nh), interpolation=cv2.INTER_AREA)
            q_res = canv.astype(np.uint8)
            q_crop = q_res
        else:
            q_res = cv2.resize(patch_bgr, (sz, sz), interpolation=cv2.INTER_AREA)
            if pw >= 16 and ph >= 16:
                cx0, cy0 = max(1, pw // 16), max(1, ph // 16)
                inner_patch = patch_bgr[cy0 : ph - cy0, cx0 : pw - cx0]
                q_crop = (
                    cv2.resize(inner_patch, (sz, sz), interpolation=cv2.INTER_AREA)
                    if inner_patch.size > 0
                    else q_res
                )
            else:
                q_crop = q_res

        # Suppress outer cell border, bottom rarity bar, and bright white UI text
        q_ui[:3, :] = False
        q_ui[-5:, :] = False
        q_ui[:, :3] = False
        q_ui[:, -3:] = False
        qhsv = cv2.cvtColor(q_res, cv2.COLOR_BGR2HSV)
        white_txt = (qhsv[:, :, 2] > 165) & (qhsv[:, :, 1] < 45)
        white_zone = np.zeros((sz, sz), dtype=bool)
        white_zone[:15, :] = True
        white_zone[35:, :] = True
        eff_m = q_ui & ~(white_txt & white_zone)
        if int(eff_m.sum()) < 64:
            eff_m = q_ui

        qv, qgm = _compute_bgr_grad_vecs(q_res, eff_m)
        coarse = 0.25 * (self.comp_vecs @ qv) + 0.75 * (self.grad_vecs @ qgm)
        top_n = min(40, self.size)
        top_indices = np.argpartition(coarse, -top_n)[-top_n:]

        def _grad_mag(img_48: "np.ndarray") -> "np.ndarray":
            g = cv2.cvtColor(img_48, cv2.COLOR_BGR2GRAY).astype(np.float32)
            gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
            return np.sqrt(gx * gx + gy * gy)

        def _zncc_pair(
            af: "np.ndarray",
            ag: "np.ndarray",
            bf: "np.ndarray",
            bg: "np.ndarray",
            mask: "np.ndarray",
        ) -> tuple[float, float]:
            ap = af[mask]
            bp = bf[mask]
            if ap.size == 0:
                return 0.0, 0.0
            ac = ap - float(ap.mean())
            bc = bp - float(bp.mean())
            den = float(np.linalg.norm(ac) * np.linalg.norm(bc))
            zncc = float(np.sum(ac * bc)) / den if den > 1e-10 else 0.0

            agp = ag[mask]
            bgp = bg[mask]
            agc = agp - float(agp.mean())
            bgc = bgp - float(bgp.mean())
            gden = float(np.linalg.norm(agc) * np.linalg.norm(bgc))
            g_zncc = float(np.sum(agc * bgc)) / gden if gden > 1e-10 else 0.0
            return zncc, g_zncc

        def _grad_zncc(ag: "np.ndarray", bg: "np.ndarray", mask: "np.ndarray") -> float:
            agp = ag[mask]
            bgp = bg[mask]
            if agp.size == 0:
                return 0.0
            agc = agp - float(agp.mean())
            bgc = bgp - float(bgp.mean())
            gden = float(np.linalg.norm(agc) * np.linalg.norm(bgc))
            return float(np.sum(agc * bgc)) / gden if gden > 1e-10 else 0.0

        q_lab = cv2.cvtColor(q_res, cv2.COLOR_BGR2LAB).astype(np.float32)
        q_f = q_res.astype(np.float32)
        q_gm_full = _grad_mag(q_res)
        if q_crop is not q_res:
            q_crop_lab = cv2.cvtColor(q_crop, cv2.COLOR_BGR2LAB).astype(np.float32)
            q_crop_f = q_crop.astype(np.float32)
            q_crop_gm = _grad_mag(q_crop)
        else:
            q_crop_lab, q_crop_f, q_crop_gm = q_lab, q_f, q_gm_full
        dil_kernel = np.ones((3, 3), dtype=np.uint8)

        def _score_pair(
            qf_img: "np.ndarray",
            qg_img: "np.ndarray",
            ql_img: "np.ndarray",
            tf_img: "np.ndarray",
            tg_img: "np.ndarray",
            tl_img: "np.ndarray",
            shifted_m: "np.ndarray",
        ) -> float:
            fg_m = eff_m & (shifted_m > 0)
            if int(fg_m.sum()) >= 48:
                zncc_fg, g_zncc_fg = _zncc_pair(qf_img, qg_img, tf_img, tg_img, fg_m)

                ql_pts = ql_img[fg_m]
                tl_pts = tl_img[fg_m]
                dl_c = np.abs((ql_pts[:, 0] - ql_pts[:, 0].mean()) - (tl_pts[:, 0] - tl_pts[:, 0].mean()))
                da = np.abs(ql_pts[:, 1] - tl_pts[:, 1])
                db = np.abs(ql_pts[:, 2] - tl_pts[:, 2])
                w_diff = float((0.35 * dl_c + 1.45 * da + 1.45 * db).mean())
                lab_sim = max(0.0, 1.0 - w_diff / 45.0)

                dil_m = (cv2.dilate(shifted_m, dil_kernel, iterations=1) > 0) & eff_m
                if int(dil_m.sum()) >= 48:
                    dil_g_zncc = _grad_zncc(qg_img, tg_img, dil_m)
                else:
                    dil_g_zncc = g_zncc_fg

                return (
                    0.36 * max(0.0, zncc_fg)
                    + 0.30 * max(0.0, g_zncc_fg)
                    + 0.12 * max(0.0, dil_g_zncc)
                    + 0.22 * lab_sim
                )

            diff_l = np.abs(ql_img[eff_m] - tl_img[eff_m])
            w_diff = float((0.5 * diff_l[:, 0] + 1.4 * diff_l[:, 1] + 1.4 * diff_l[:, 2]).mean())
            lab_sim = max(0.0, 1.0 - w_diff / 45.0)
            zncc, g_zncc = _zncc_pair(qf_img, qg_img, tf_img, tg_img, eff_m)
            return 0.42 * max(0.0, zncc) + 0.28 * max(0.0, g_zncc) + 0.30 * lab_sim

        # Stage 1: fast unshifted (0, 0) score across all top_n candidates using cached template features
        stage1: list[tuple[int, float]] = []
        for idx in top_indices:
            ii = int(idx)
            full_m = self.masks[ii]
            tf, tg, tl = self._get_template_features(ii)
            s = _score_pair(q_f, q_gm_full, q_lab, tf, tg, tl, full_m)
            if q_crop is not q_res:
                s_crop = _score_pair(q_crop_f, q_crop_gm, q_crop_lab, tf, tg, tl, full_m)
                if s_crop > s:
                    s = s_crop
            stage1.append((ii, s))

        stage1.sort(key=lambda x: x[1], reverse=True)
        refine_count = min(10, len(stage1))

        # Precompute 8 integer-shifted query patches using NumPy slicing (8 slices instead of 320 warpAffine calls).
        shifted_queries: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        bg_bgr_f = np.array(_SLOT_BG_BGR, dtype=np.float32)
        bg_lab_f = np.array((0.0, 128.0, 128.0), dtype=np.float32)
        for dx in (-2, 0, 2):
            for dy in (-2, 0, 2):
                if dx == 0 and dy == 0:
                    continue
                sq_f = np.broadcast_to(bg_bgr_f, (sz, sz, 3)).copy()
                sq_g = np.zeros((sz, sz), dtype=np.float32)
                sq_l = np.broadcast_to(bg_lab_f, (sz, sz, 3)).copy()
                src_y0, src_y1 = max(0, -dy), min(sz, sz - dy)
                dst_y0, dst_y1 = max(0, dy), min(sz, sz + dy)
                src_x0, src_x1 = max(0, -dx), min(sz, sz - dx)
                dst_x0, dst_x1 = max(0, dx), min(sz, sz + dx)
                sq_f[dst_y0:dst_y1, dst_x0:dst_x1] = q_f[src_y0:src_y1, src_x0:src_x1]
                sq_g[dst_y0:dst_y1, dst_x0:dst_x1] = q_gm_full[src_y0:src_y1, src_x0:src_x1]
                sq_l[dst_y0:dst_y1, dst_x0:dst_x1] = q_lab[src_y0:src_y1, src_x0:src_x1]
                shifted_queries.append((sq_f, sq_g, sq_l))

        # Stage 2: run 3x3 shift neighborhood only for the top candidates
        scored: list[tuple[str, float, np.ndarray]] = []
        for rank, (idx, best_s) in enumerate(stage1):
            full_m = self.masks[idx]
            if rank < refine_count:
                tf0, tg0, tl0 = self._get_template_features(idx)
                for sq_f, sq_g, sq_l in shifted_queries:
                    s = _score_pair(sq_f, sq_g, sq_l, tf0, tg0, tl0, full_m)
                    if s > best_s:
                        best_s = s
            scored.append((self.item_ids[idx], float(min(1.0, best_s)), full_m))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]


def _find_axis_grid(
    sig: "np.ndarray",
    length: int,
    p_min: int,
    p_max: int,
    candidate_pitches: list[int] | None = None,
) -> tuple[float, float, float]:
    best = (-1e9, float(min(64, max(p_min, length // 2))), 0.0)
    if candidate_pitches is not None:
        top_p = [p for p in candidate_pitches if p_min <= p < length]
    else:
        ac: list[tuple[float, int]] = []
        upper = min(p_max, length // 2 + 1)
        for p in range(p_min, max(p_min + 1, upper)):
            ac.append((float(np.mean(sig[:-p] * sig[p:])), p))
        ac.sort(reverse=True)
        top_p = [p0 for _, p0 in ac[:10]]

    # Always test subharmonics (p0/2, p0/3) so fundamental period beats 2x/3x harmonics
    expanded: list[int] = []
    seen_p: set[int] = set()
    for p0 in top_p:
        for div in (1, 2, 3):
            q = int(round(p0 / div))
            if p_min <= q < length and q not in seen_p:
                seen_p.add(q)
                expanded.append(q)

    # Precompute 3-tap max-pooled signal once so inner loop uses pure NumPy indexing
    sig_max = sig.copy()
    if length > 1:
        sig_max[1:] = np.maximum(sig_max[1:], sig[:-1])
        sig_max[:-1] = np.maximum(sig_max[:-1], sig[1:])

    for p0 in expanded:
        for dp in np.linspace(-2.0, 2.0, 17):
            pf = float(p0 + dp)
            if pf < p_min or int(length / pf) < 2:
                continue
            for ox in range(0, int(np.ceil(pf))):
                ks = np.arange(0, int((length - ox) / pf) + 1)
                xs = np.round(ox + ks * pf).astype(int)
                xs = xs[(xs >= 0) & (xs < length)]
                if xs.size < 2:
                    continue
                on_sc = float(sig_max[xs].mean())

                mids2 = np.round(ox + (ks[:-1] + 0.5) * pf).astype(int)
                mids2 = mids2[(mids2 >= 0) & (mids2 < length)]
                mid2_sc = float(sig_max[mids2].mean()) if mids2.size else 0.0

                mids3 = np.concatenate(
                    [
                        np.round(ox + (ks[:-1] + (1.0 / 3.0)) * pf).astype(int),
                        np.round(ox + (ks[:-1] + (2.0 / 3.0)) * pf).astype(int),
                    ]
                )
                mids3 = mids3[(mids3 >= 0) & (mids3 < length)]
                mid3_sc = float(sig_max[mids3].mean()) if mids3.size else 0.0

                sc = on_sc - 0.85 * max(mid2_sc, mid3_sc)
                if sc > best[0]:
                    best = (sc, pf, float(ox))
    return best


def _build_axis_lines(ox: float, pitch: float, length: int) -> list[int]:
    lines = [int(round(ox + k * pitch)) for k in range(int((length - ox) / pitch) + 2)]
    lines = [v for v in lines if 0 <= v < length]
    if not lines:
        return [0, length - 1]
    if lines[0] > pitch * 0.7:
        lines.insert(0, 0)
    if length - 1 - lines[-1] > pitch * 0.7:
        lines.append(length - 1)
    return lines


def detect_inventory_grid(
    img_bgr: "np.ndarray",
    *,
    roi: tuple[int, int, int, int] | None = None,
    manual_cell_size: int | None = None,
) -> tuple[list[tuple[int, int, int, int]], dict]:
    """Detect occupied inventory cell rectangles (x, y, w, h) and multi-cell spans."""
    _require_cv2()
    img_h, img_w = img_bgr.shape[:2]
    if roi is not None:
        rx, ry, rw, rh = roi
        x0 = max(0, min(img_w - 1, int(rx)))
        y0 = max(0, min(img_h - 1, int(ry)))
        x1 = max(x0 + 1, min(img_w, x0 + int(rw)))
        y1 = max(y0 + 1, min(img_h, y0 + int(rh)))
        crop = img_bgr[y0:y1, x0:x1]
    else:
        x0, y0 = 0, 0
        crop = img_bgr

    ch, cw = crop.shape[:2]
    if ch < 20 or cw < 20:
        return [], {"pitch": 0, "cells_total": 0, "occupied": 0, "spans": []}

    # Single-slot shortcut for tightly cropped single item icons
    if max(cw, ch) <= 180 and 0.65 <= (cw / max(1, ch)) <= 1.55 and manual_cell_size is None:
        return [(x0, y0, cw, ch)], {
            "pitch": min(cw, ch),
            "cells_total": 1,
            "occupied": 1,
            "single": True,
            "spans": [(1, 1)],
        }

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    vx = gx.mean(axis=0)
    hy = gy.mean(axis=1)

    dark_thr = float(np.clip(np.percentile(gray, 12) + 6.0, 20.0, 42.0))
    dark_x = (gray < dark_thr).mean(axis=0)
    dark_y = (gray < dark_thr).mean(axis=1)
    use_dark_gap = float(dark_x.max()) >= 0.25 and float(dark_y.max()) >= 0.25

    if manual_cell_size is not None and 24 <= manual_cell_size <= 160:
        px = float(manual_cell_size)
        py = float(manual_cell_size)
        ox = float(np.argmax([vx[np.arange(k, cw, int(px))].mean() for k in range(min(int(px), cw))]))
        oy = float(np.argmax([hy[np.arange(k, ch, int(py))].mean() for k in range(min(int(py), ch))]))
    elif use_dark_gap:
        sig_x = dark_x / max(1e-6, float(dark_x.max())) + 0.35 * (vx / max(1e-6, float(vx.max())))
        sig_y = dark_y / max(1e-6, float(dark_y.max())) + 0.35 * (hy / max(1e-6, float(hy.max())))
        p_min = 28 if min(cw, ch) >= 160 else 20
        upper_j = min(160, min(cw, ch) // 2 + 1)
        ac_joint: list[tuple[float, int]] = []
        for p in range(p_min, max(p_min + 1, upper_j)):
            sx_ac = float(np.mean(sig_x[:-p] * sig_x[p:])) if p < cw else 0.0
            sy_ac = float(np.mean(sig_y[:-p] * sig_y[p:])) if p < ch else 0.0
            ac_joint.append((sx_ac + sy_ac, p))
        ac_joint.sort(reverse=True)
        joint_pitches = [p for _, p in ac_joint[:8]]
        _, px, ox = _find_axis_grid(sig_x, cw, p_min, 160, candidate_pitches=joint_pitches)
        _, py, oy = _find_axis_grid(sig_y, ch, p_min, 160, candidate_pitches=joint_pitches)
        if abs(px - py) > max(4.0, 0.08 * min(px, py)):
            # Re-lock both axes around the single best joint pitch to prevent harmonic mismatch
            best_jp = [joint_pitches[0]] if joint_pitches else None
            sx_sc, px_j, ox_j = _find_axis_grid(sig_x, cw, p_min, 160, candidate_pitches=best_jp)
            sy_sc, py_j, oy_j = _find_axis_grid(sig_y, ch, p_min, 160, candidate_pitches=best_jp)
            if sx_sc + sy_sc > 0:
                px, ox = px_j, ox_j
                py, oy = py_j, oy_j
    else:
        p_min = 30 if min(cw, ch) >= 90 else 20
        p_max = min(140, min(cw, ch) // 2)
        best_p = max(24, min(64, min(cw, ch) // 2))
        best_score = -1.0
        for p in range(p_min, max(p_min + 1, p_max + 1)):
            sx = float(np.mean(vx[:-p] * vx[p:])) if p < cw else 0.0
            sy = float(np.mean(hy[:-p] * hy[p:])) if p < ch else 0.0
            if sx + sy > best_score:
                best_score = sx + sy
                best_p = p
        px = py = float(best_p)
        ox = float(max(range(min(best_p, cw)), key=lambda k: float(vx[np.arange(k, cw, best_p)].mean())))
        oy = float(max(range(min(best_p, ch)), key=lambda k: float(hy[np.arange(k, ch, best_p)].mean())))

    xs = _build_axis_lines(ox, px, cw)
    ys = _build_axis_lines(oy, py, ch)
    cols = max(0, len(xs) - 1)
    rows = max(0, len(ys) - 1)
    if cols == 0 or rows == 0:
        return [], {"pitch": int(round(px)), "cells_total": 0, "occupied": 0, "spans": []}

    # Union-Find for multi-cell items (2x2, 1x2, 2x1) when dark divider lines are absent
    parent = {(c, r): (c, r) for r in range(rows) for c in range(cols)}

    def _find(node: tuple[int, int]) -> tuple[int, int]:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def _union(a: tuple[int, int], b: tuple[int, int]) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    if use_dark_gap:
        gap_thr = dark_thr + 2.0
        for r in range(rows):
            y1, y2 = ys[r] + 8, ys[r + 1] - 8
            if y2 <= y1:
                continue
            for c in range(cols - 1):
                xb = xs[c + 1]
                strip = gray[y1:y2, max(0, xb - 2) : min(cw, xb + 3)]
                if strip.size and float((strip.min(axis=1) < gap_thr).mean()) < 0.28:
                    _union((c, r), (c + 1, r))
        for r in range(rows - 1):
            yb = ys[r + 1]
            for c in range(cols):
                x1, x2 = xs[c] + 8, xs[c + 1] - 8
                if x2 <= x1:
                    continue
                strip = gray[max(0, yb - 2) : min(ch, yb + 3), x1:x2]
                if strip.size and float((strip.min(axis=0) < gap_thr).mean()) < 0.28:
                    _union((c, r), (c, r + 1))

    groups: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for r in range(rows):
        for c in range(cols):
            groups.setdefault(_find((c, r)), []).append((c, r))

    full_screen_mode = roi is None and img_w >= 900 and img_h >= 600
    grad_mag = np.sqrt(gx * gx + gy * gy)
    occupied_rects: list[tuple[int, int, int, int]] = []
    occupied_spans: list[tuple[int, int]] = []

    # Sort groups by top-left (r, c)
    sorted_groups = sorted(groups.values(), key=lambda g: (min(p[1] for p in g), min(p[0] for p in g)))
    for members in sorted_groups:
        c0 = min(m[0] for m in members)
        c1 = max(m[0] for m in members)
        r0 = min(m[1] for m in members)
        r1 = max(m[1] for m in members)
        sw = c1 - c0 + 1
        sh = r1 - r0 + 1
        # If non-rectangular or implausibly huge merged region, fall back to individual cells
        if len(members) != sw * sh or sw > 4 or sh > 3:
            sub_cells = [(mc, mr, 1, 1) for mc, mr in sorted(members, key=lambda p: (p[1], p[0]))]
        else:
            sub_cells = [(c0, r0, sw, sh)]

        for sc_c, sc_r, w_span, h_span in sub_cells:
            cx0, cx1 = xs[sc_c], xs[sc_c + w_span]
            cy0, cy1 = ys[sc_r], ys[sc_r + h_span]
            cell_w, cell_h = cx1 - cx0, cy1 - cy0
            if cell_w < int(px * 0.80) or cell_h < int(py * 0.80):
                continue
            cell = crop[cy0:cy1, cx0:cx1]
            pad = max(3, int(min(cell_w, cell_h) * 0.14))
            inner = cell[pad : cell_h - pad, pad : cell_w - pad]
            inner_g = grad_mag[cy0 + pad : cy1 - pad, cx0 + pad : cx1 - pad]
            if inner.size == 0:
                continue
            if float(inner.std()) < 11.0 and float(inner_g.mean()) < 6.5:
                continue
            if full_screen_mode:
                rim_strips = (
                    gray[cy0 : cy0 + 2, cx0:cx1],
                    gray[max(cy0, cy1 - 2) : cy1, cx0:cx1],
                    gray[cy0:cy1, cx0 : cx0 + 2],
                    gray[cy0:cy1, max(cx0, cx1 - 2) : cx1],
                )
                rim_mean = float(np.mean([float(s.mean()) for s in rim_strips if s.size > 0]))
                if rim_mean > 115.0:
                    continue
                dark_edges = sum(
                    1
                    for s in rim_strips
                    if s.size > 0 and float((s < (dark_thr + 18.0)).mean()) >= 0.45
                )
                if dark_edges < 2:
                    continue
            occupied_rects.append((x0 + cx0, y0 + cy0, cell_w, cell_h))
            occupied_spans.append((w_span, h_span))

    return occupied_rects, {
        "pitch": int(round((px + py) * 0.5)),
        "pitch_x": round(px, 2),
        "pitch_y": round(py, 2),
        "cells_total": rows * cols,
        "occupied": len(occupied_rects),
        "spans": occupied_spans,
    }


def _hue_to_qlt(hue: float) -> int:
    if hue <= 12 or hue >= 166:
        return 4  # Red (Исключительный)
    if 13 <= hue <= 34:
        return 5  # Gold/Yellow (Легендарный)
    if 35 <= hue <= 85:
        return 1  # Green (Необычный)
    if 86 <= hue <= 130:
        return 2  # Blue (Особый)
    if 131 <= hue <= 165:
        return 3  # Purple/Pink (Редкий)
    return 0


def detect_cell_rarity(cell_bgr: "np.ndarray", alpha_mask_48: "np.ndarray | None" = None) -> int:
    """Classify STALCRAFT rarity qlt (0..5) from bottom rarity bar or outer glow."""
    _require_cv2()
    ch, cw = cell_bgr.shape[:2]
    if ch >= 12 and cw >= 12:
        bar = cell_bgr[max(0, ch - 7) : ch - 1, 4 : max(5, cw - 4)]
        if bar.size > 0:
            bar_hsv = cv2.cvtColor(bar, cv2.COLOR_BGR2HSV).reshape(-1, 3)
            colored_bar = bar_hsv[(bar_hsv[:, 1] >= 65) & (bar_hsv[:, 2] >= 60)]
            if len(colored_bar) >= max(4, int(len(bar_hsv) * 0.25)):
                return _hue_to_qlt(float(np.median(colored_bar[:, 0])))

    sz = (_PATCH_SIZE, _PATCH_SIZE)
    cell_sz = cv2.resize(cell_bgr, sz, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(cell_sz, cv2.COLOR_BGR2HSV)
    if alpha_mask_48 is not None and alpha_mask_48.shape == sz:
        bg_mask = alpha_mask_48 == 0
    else:
        bg_mask = np.zeros(sz, dtype=bool)
    bg_mask[:4, :] = True
    bg_mask[-4:, :] = True
    bg_mask[:, :4] = True
    bg_mask[:, -4:] = True
    bg_mask[:12, 26:] = False
    bg_mask[35:, :34] = False

    pts = hsv[bg_mask]
    if len(pts) < 10:
        return 0
    colored = pts[(pts[:, 1] >= 45) & (pts[:, 2] >= 35)]
    if len(colored) < max(6, int(len(pts) * 0.08)):
        return 0
    return _hue_to_qlt(float(np.median(colored[:, 0])))


_DIGIT_TEMPLATES: dict[str, list["np.ndarray"]] | None = None
_DIGIT_TEMPLATES_FROM_QT: bool = False
_DIGIT_TEMPLATES_LOCK = threading.Lock()


def _fit_glyph(bin_img: "np.ndarray", out_w: int = 20, out_h: int = 24) -> "np.ndarray":
    h, w = bin_img.shape[:2]
    scale = min((out_w - 2) / max(1, w), (out_h - 2) / max(1, h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    res = cv2.resize(bin_img, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((out_h, out_w), dtype=np.float32)
    y0 = (out_h - nh) // 2
    x0 = (out_w - nw) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = res.astype(np.float32)
    canvas -= float(canvas.mean())
    nm = float(np.linalg.norm(canvas))
    if nm > 1e-5:
        canvas /= nm
    return canvas


def _get_digit_templates() -> dict[str, list["np.ndarray"]]:
    global _DIGIT_TEMPLATES, _DIGIT_TEMPLATES_FROM_QT
    with _DIGIT_TEMPLATES_LOCK:
        on_gui_thread = False
        try:
            from PySide6.QtCore import QThread
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            on_gui_thread = app is not None and QThread.currentThread() == app.thread()
        except Exception:
            on_gui_thread = False

        if _DIGIT_TEMPLATES is not None and (_DIGIT_TEMPLATES_FROM_QT or not on_gui_thread):
            return _DIGIT_TEMPLATES

        templates: dict[str, list[np.ndarray]] = {ch: [] for ch in "0123456789x"}
        qt_ok = False
        if on_gui_thread:
            try:
                from PySide6.QtCore import Qt
                from PySide6.QtGui import QColor, QFont, QImage, QPainter

                for ch in "0123456789x":
                    for fam in ("Segoe UI", "Arial", "Calibri", "Tahoma"):
                        for wt in (QFont.Normal, QFont.Medium, QFont.DemiBold):
                            qi = QImage(48, 48, QImage.Format_Grayscale8)
                            qi.fill(0)
                            p = QPainter(qi)
                            p.setPen(QColor(255, 255, 255))
                            p.setFont(QFont(fam, 22, wt))
                            p.drawText(qi.rect(), Qt.AlignCenter, ch)
                            p.end()
                            arr = np.frombuffer(qi.constBits(), dtype=np.uint8, count=48 * qi.bytesPerLine()).reshape(
                                (48, qi.bytesPerLine())
                            )[:, :48]
                            ry, rx = np.where(arr > 90)
                            if not len(rx):
                                continue
                            g = (arr[ry.min() : ry.max() + 1, rx.min() : rx.max() + 1] > 90).astype(np.uint8) * 255
                            templates[ch].append(_fit_glyph(g))
                qt_ok = (
                    bool(templates["0"])
                    and bool(templates["1"])
                    and bool(templates["x"])
                    and float(np.sum(templates["0"][0] * templates["1"][0])) < 0.98
                    and float(np.sum(templates["0"][0] * templates["x"][0])) < 0.98
                )
                if not qt_ok:
                    templates = {ch: [] for ch in "0123456789x"}
            except Exception:
                qt_ok = False
                templates = {ch: [] for ch in "0123456789x"}

        if not qt_ok:
            for ch in "0123456789x":
                for font in (cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX):
                    for thick in (1, 2):
                        canvas = np.zeros((48, 36), dtype=np.uint8)
                        cv2.putText(canvas, ch, (4, 34), font, 0.9, 255, thick, cv2.LINE_AA)
                        ys, xs = np.where(canvas > 80)
                        if not len(xs):
                            continue
                        g = canvas[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
                        templates[ch].append(_fit_glyph(g))

        _DIGIT_TEMPLATES = templates
        _DIGIT_TEMPLATES_FROM_QT = qt_ok
        return templates


def warm_digit_templates() -> None:
    """Pre-build digit templates on the main Qt GUI thread."""
    if HAS_CV2:
        _get_digit_templates()


def _read_digits_in_roi(roi_bgr: "np.ndarray", *, expect_trailing_x: bool) -> tuple[int, bool, bool]:
    """Return (parsed_int, uncertain, found_any)."""
    if roi_bgr.size == 0 or roi_bgr.shape[0] < 8 or roi_bgr.shape[1] < 8:
        return 1, False, False

    roi = cv2.resize(roi_bgr, (0, 0), fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    rh, rw = roi.shape[:2]

    def _extract_boxes(v_min: int, s_max: int) -> tuple["np.ndarray", list[tuple[int, int, int, int]]]:
        m = ((hsv[:, :, 2] >= v_min) & (hsv[:, :, 1] <= s_max)).astype(np.uint8) * 255
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        found_boxes: list[tuple[int, int, int, int]] = []
        for i in range(1, num_labels):
            bx, by, bw, bh, area = [int(v) for v in stats[i]]
            if bh < int(rh * 0.25) or bh > int(rh * 0.88):
                continue
            if bw < 3 or bw > int(rw * 0.45):
                continue
            if area < 15:
                continue
            if not (0.14 <= bw / max(1, bh) <= 1.25):
                continue
            found_boxes.append((bx, by, bw, bh))
        return m, found_boxes

    mask, boxes = _extract_boxes(155, 70)
    if not boxes:
        mask, boxes = _extract_boxes(200, 45)
    if not boxes:
        return 1, False, False

    boxes.sort(key=lambda b: b[0])
    ref_b = boxes[-1]
    ref_cy = ref_b[1] + ref_b[3] * 0.5
    aligned = [b for b in boxes if abs((b[1] + b[3] * 0.5) - ref_cy) <= max(12, ref_b[3] * 0.6)]
    if not aligned:
        return 1, False, False

    if expect_trailing_x and len(aligned) < 2:
        return 1, False, False

    templates = _get_digit_templates()
    chars: list[str] = []
    min_score = 1.0
    for idx_b, (bx, by, bw, bh) in enumerate(aligned):
        g = mask[by : by + bh, bx : bx + bw]
        gn = _fit_glyph(g)
        if expect_trailing_x and idx_b == len(aligned) - 1 and len(aligned) >= 2:
            best_x_s = max((float(np.sum(gn * t)) for t in templates["x"]), default=-1.0)
            best_d_s = max(
                (float(np.sum(gn * t)) for d in "0123456789" for t in templates[d]),
                default=-1.0,
            )
            if best_x_s < 0.45 or best_d_s > best_x_s + 0.08:
                return 1, False, False
            chars.append("x")
            continue

        best_c, best_s = "0", -1.0
        for ch in "0123456789":
            for t in templates[ch]:
                s = float(np.sum(gn * t))
                if s > best_s:
                    best_s, best_c = s, ch
        if best_s < 0.38:
            return 1, False, False
        chars.append(best_c)
        min_score = min(min_score, best_s)

    raw = "".join(chars)
    dig = raw[:-1] if raw.endswith("x") else raw
    dig = "".join(c for c in dig if c.isdigit())
    if not dig:
        return 1, False, False
    val = int(dig)
    if val <= 0 or val > 99999:
        return 1, True, True
    return val, (min_score < 0.48), True


def detect_cell_quantity(cell_bgr: "np.ndarray") -> tuple[int, bool]:
    """Read stack count from top-right (real STALCRAFT) or bottom-right (fallback)."""
    _require_cv2()
    h, w = cell_bgr.shape[:2]

    # 1. Top-right corner: real STALCRAFT '34x', '7x'
    top_h = min(32, max(20, int(h * 0.28)))
    left_x = max(int(w * 0.45), w - 64)
    tr_roi = cell_bgr[2:top_h, left_x : max(left_x + 1, w - 2)]
    val, unc, found = _read_digits_in_roi(tr_roi, expect_trailing_x=True)
    if found:
        return val, unc

    # 2. Fallback: bottom-right corner
    br_roi = cell_bgr[int(h * 0.56) : int(h * 0.97), int(w * 0.30) : int(w * 0.97)]
    val_br, unc_br, found_br = _read_digits_in_roi(br_roi, expect_trailing_x=False)
    if found_br:
        return val_br, unc_br

    return 1, False


def recognize_screenshot_local(
    img_bgr: "np.ndarray",
    icon_index: LootIconIndex,
    catalog: LootCatalog,
    *,
    roi: tuple[int, int, int, int] | None = None,
    min_confidence: float = 0.68,
    manual_cell_size: int | None = None,
) -> tuple[list[DetectedLootSlot], dict]:
    """Detect inventory grid slots and match items locally using OpenCV + LootIconIndex."""
    _require_cv2()
    if icon_index.size == 0:
        return [], {"pitch": 0, "cells_total": 0, "occupied": 0, "empty_index": True}

    rects, grid_meta = detect_inventory_grid(img_bgr, roi=roi, manual_cell_size=manual_cell_size)
    spans = grid_meta.get("spans") or [(1, 1)] * len(rects)

    def _recognize_one(rect: tuple[int, int, int, int], span: tuple[int, int]) -> DetectedLootSlot | None:
        x, y, w, h = rect
        patch = img_bgr[y : y + h, x : x + w]
        if patch.size == 0:
            return None
        matches = icon_index.match_patch(patch, span=span, top_k=5)
        if not matches:
            return None
        best_id, best_score, best_mask = matches[0]
        cands = [(iid, sc) for iid, sc, _ in matches]

        best_item = catalog.by_id.get(best_id)
        best_name = best_item.name_ru if best_item is not None else best_id
        second_score = 0.0
        for cid, csc in cands[1:]:
            cit = catalog.by_id.get(cid)
            cname = cit.name_ru if cit is not None else cid
            if cname != best_name:
                second_score = csc
                break

        accepted = best_score >= min_confidence or (
            best_score >= max(0.48, min_confidence - 0.08) and (best_score - second_score) >= 0.08
        )
        if not accepted:
            amount, amt_uncertain = detect_cell_quantity(patch)
            return DetectedLootSlot(
                cell_rect=rect,
                item_id="",
                confidence=best_score,
                candidates=cands,
                qlt=0,
                ptn=0,
                amount=amount,
                amount_uncertain=amt_uncertain,
                grid_span=span,
                is_unrecognized=True,
            )

        item = catalog.by_id.get(best_id)
        qlt = detect_cell_rarity(patch, best_mask) if (item is not None and item.category == "artefact") else 0
        if item is None or item.category in _STACKABLE_CATS:
            amount, amt_uncertain = detect_cell_quantity(patch)
        else:
            amount, amt_uncertain = 1, False

        return DetectedLootSlot(
            cell_rect=rect,
            item_id=best_id,
            confidence=best_score,
            candidates=cands,
            qlt=qlt,
            ptn=0,
            amount=amount,
            amount_uncertain=amt_uncertain,
            grid_span=span,
            is_unrecognized=False,
        )

    pairs = list(zip(rects, spans))
    if len(pairs) >= 6:
        workers = min(os.cpu_count() or 4, 8, len(pairs))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="loot-rec") as pool:
            raw_slots = list(pool.map(lambda rs: _recognize_one(rs[0], rs[1]), pairs))
        slots = [s for s in raw_slots if s is not None]
    else:
        slots = []
        for rect, span in pairs:
            s = _recognize_one(rect, span)
            if s is not None:
                slots.append(s)

    return slots, grid_meta


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_json_array(text: str) -> list[dict]:
    raw = text.strip()
    m = _JSON_FENCE_RE.search(raw)
    if m:
        raw = m.group(1).strip()
    start = raw.find("[")
    end = raw.rfind("]")
    if start != -1 and end != -1 and end > start:
        raw = raw[start : end + 1]
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    return []


def recognize_screenshot_vision(
    img_bytes: bytes,
    catalog: LootCatalog,
    *,
    provider: str = "gemini",
    api_key: str = "",
    model: str = "gemini-2.5-flash",
    base_url: str = "",
) -> list[DetectedLootSlot]:
    """Recognize loot items from a screenshot using Gemini or OpenAI-compatible Vision API."""
    key = api_key.strip()
    if not key:
        raise RuntimeError("Не задан API-ключ для Vision API в настройках оценки лута.")

    if img_bytes.startswith(b"\xff\xd8\xff"):
        mime_type = "image/jpeg"
    elif len(img_bytes) >= 12 and img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
        mime_type = "image/webp"
    else:
        mime_type = "image/png"

    b64 = base64.b64encode(img_bytes).decode("ascii")
    prompt = (
        "Ты распознаёшь предметы на скриншоте инвентаря игры STALCRAFT: X. "
        "Верни ТОЛЬКО JSON-массив объектов без пояснений: "
        '[{"name": "Точное русское название предмета", "quantity": 1, "rarity": "Обычный", "upgrade": 0}]. '
        "Для артефактов укажи rarity (Обычный/Необычный/Особый/Редкий/Исключительный/Легендарный) по цвету рамки/фона "
        "и upgrade (+0..+15) если видно. Для остальных предметов rarity=\"Обычный\"."
    )

    if provider == "gemini":
        mdl = model.strip() or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent"
        try:
            resp = requests.post(
                url,
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt},
                                {"inline_data": {"mime_type": mime_type, "data": b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"temperature": 0.1},
                },
                timeout=45,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Сетевая ошибка Gemini Vision API: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini Vision API ошибка ({resp.status_code}): {resp.text[:200]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Некорректный JSON от Gemini Vision API: {exc}") from exc
        candidates = payload.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            raise RuntimeError("Gemini Vision API вернул пустой ответ (возможно, сработал фильтр безопасности).")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text_out = str(parts[0].get("text", "")) if parts and isinstance(parts[0], dict) else ""
    else:
        ep = (base_url.strip().rstrip("/") or "https://api.openai.com/v1") + "/chat/completions"
        mdl = model.strip() or "gpt-4o-mini"
        try:
            resp = requests.post(
                ep,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": mdl,
                    "temperature": 0.1,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                            ],
                        }
                    ],
                },
                timeout=45,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Сетевая ошибка Vision API: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise RuntimeError(f"Vision API ошибка ({resp.status_code}): {resp.text[:200]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Некорректный JSON от Vision API: {exc}") from exc
        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError("Vision API вернул пустой ответ.")
        text_out = str((choices[0].get("message") or {}).get("content", ""))

    try:
        rows = _extract_json_array(text_out)
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Vision API вернул нераспознаваемый JSON: {exc}") from exc
    slots: list[DetectedLootSlot] = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        item, score = catalog.match_by_name(name)
        if item is None:
            continue
        try:
            qty = max(1, int(row.get("quantity") or 1))
        except (TypeError, ValueError):
            qty = 1
        rar_raw = str(row.get("rarity") or "").strip().lower().rstrip(".")
        qlt = _RARITY_NAME_TO_QLT.get(rar_raw, 0) if item.category == "artefact" else 0
        try:
            ptn = max(0, min(15, int(row.get("upgrade") or 0)))
        except (TypeError, ValueError):
            ptn = 0

        slots.append(
            DetectedLootSlot(
                cell_rect=(0, 0, 0, 0),
                item_id=item.item_id,
                confidence=score,
                candidates=[(item.item_id, score)],
                qlt=qlt,
                ptn=ptn,
                amount=qty,
                amount_uncertain=False,
            )
        )
    return slots
