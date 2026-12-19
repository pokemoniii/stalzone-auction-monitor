"""Item stats catalog loader and cache for the STALCRAFT Build Calculator."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
from typing import Callable

import requests

from analyzer import atomic_write_json

DB_RAW_BASES = (
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
)

FACTOR_PREFIX = "stalker.artefact_properties.factor."

_CACHE_VERSION = 1

RANK_SORT_ORDER: dict[str, int] = {
    "RANK_LEGEND": 5,
    "RANK_MASTER": 4,
    "RANK_VETERAN": 3,
    "RANK_STALKER": 2,
    "RANK_NEWBIE": 1,
    "DEFAULT": 0,
}


def rank_sort_key(color: str) -> int:
    return RANK_SORT_ORDER.get(str(color or "DEFAULT"), 0)


def _strip_factor(key: str) -> str:
    if key.startswith(FACTOR_PREFIX):
        return key[len(FACTOR_PREFIX):]
    return key


def _extract_ru(obj: dict | str | None) -> str:
    if isinstance(obj, str):
        return obj.strip()
    if not isinstance(obj, dict):
        return ""
    lines = obj.get("lines")
    if isinstance(lines, dict) and lines.get("ru"):
        return str(lines["ru"]).strip()
    if obj.get("text"):
        txt = obj["text"]
        if isinstance(txt, dict):
            return _extract_ru(txt)
        return str(txt).strip()
    return ""


def _elem_key(elem: dict) -> str:
    for field_name in ("name", "key"):
        obj = elem.get(field_name)
        if isinstance(obj, dict) and obj.get("key"):
            return str(obj["key"])
    return ""


def _elem_is_percent(elem: dict) -> bool:
    fmt = elem.get("formatted")
    if isinstance(fmt, dict):
        val = fmt.get("value")
        ru = _extract_ru(val)
        if "%" in ru:
            return True
    return False


@dataclass(slots=True)
class StatRange:
    key: str
    name_ru: str
    min_val: float
    max_val: float
    base_100: float
    is_percent: bool = False

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "name_ru": self.name_ru,
            "min_val": self.min_val,
            "max_val": self.max_val,
            "base_100": self.base_100,
            "is_percent": self.is_percent,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StatRange":
        return cls(
            key=str(data["key"]),
            name_ru=str(data.get("name_ru", data["key"])),
            min_val=float(data.get("min_val", 0.0)),
            max_val=float(data.get("max_val", 0.0)),
            base_100=float(data.get("base_100", 0.0)),
            is_percent=bool(data.get("is_percent", False)),
        )


@dataclass(slots=True)
class ArtifactDef:
    item_id: str
    name_ru: str
    subcategory: str
    subcategory_ru: str
    icon_path: str
    weight: float = 0.0
    color: str = "DEFAULT"
    stats: list[StatRange] = field(default_factory=list)
    tradable: bool = True

    def to_dict(self) -> dict:
        return {
            "kind": "artefact",
            "item_id": self.item_id,
            "name_ru": self.name_ru,
            "subcategory": self.subcategory,
            "subcategory_ru": self.subcategory_ru,
            "icon_path": self.icon_path,
            "weight": self.weight,
            "color": self.color,
            "stats": [s.to_dict() for s in self.stats],
            "tradable": self.tradable,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ArtifactDef":
        return cls(
            item_id=str(data["item_id"]),
            name_ru=str(data["name_ru"]),
            subcategory=str(data.get("subcategory", "")),
            subcategory_ru=str(data.get("subcategory_ru", "")),
            icon_path=str(data.get("icon_path", "")),
            weight=float(data.get("weight", 0.0)),
            color=str(data.get("color", "DEFAULT")),
            stats=[StatRange.from_dict(s) for s in data.get("stats", [])],
            tradable=bool(data.get("tradable", True)),
        )


@dataclass(slots=True)
class ContainerDef:
    item_id: str
    name_ru: str
    rank_ru: str
    icon_path: str
    capacity: int = 4
    inner_protection: float = 0.0
    effectiveness: float = 100.0
    weight: float = 0.0
    color: str = "DEFAULT"
    bonus_stats: dict[str, float] = field(default_factory=dict)
    is_backpack: bool = False

    def to_dict(self) -> dict:
        return {
            "kind": "container",
            "item_id": self.item_id,
            "name_ru": self.name_ru,
            "rank_ru": self.rank_ru,
            "icon_path": self.icon_path,
            "capacity": self.capacity,
            "inner_protection": self.inner_protection,
            "effectiveness": self.effectiveness,
            "weight": self.weight,
            "color": self.color,
            "bonus_stats": dict(self.bonus_stats),
            "is_backpack": self.is_backpack,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ContainerDef":
        return cls(
            item_id=str(data["item_id"]),
            name_ru=str(data["name_ru"]),
            rank_ru=str(data.get("rank_ru", "")),
            icon_path=str(data.get("icon_path", "")),
            capacity=int(data.get("capacity", 4)),
            inner_protection=float(data.get("inner_protection", 0.0)),
            effectiveness=float(data.get("effectiveness", 100.0)),
            weight=float(data.get("weight", 0.0)),
            color=str(data.get("color", "DEFAULT")),
            bonus_stats={str(k): float(v) for k, v in data.get("bonus_stats", {}).items()},
            is_backpack=bool(data.get("is_backpack", False)),
        )


@dataclass(slots=True)
class ArmorDef:
    item_id: str
    name_ru: str
    subcategory: str
    subcategory_ru: str
    rank_ru: str
    icon_path: str
    weight: float = 0.0
    color: str = "DEFAULT"
    stats: dict[str, float] = field(default_factory=dict)
    compatible_containers: str = ""

    def to_dict(self) -> dict:
        return {
            "kind": "armor",
            "item_id": self.item_id,
            "name_ru": self.name_ru,
            "subcategory": self.subcategory,
            "subcategory_ru": self.subcategory_ru,
            "rank_ru": self.rank_ru,
            "icon_path": self.icon_path,
            "weight": self.weight,
            "color": self.color,
            "stats": dict(self.stats),
            "compatible_containers": self.compatible_containers,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ArmorDef":
        return cls(
            item_id=str(data["item_id"]),
            name_ru=str(data["name_ru"]),
            subcategory=str(data.get("subcategory", "")),
            subcategory_ru=str(data.get("subcategory_ru", "")),
            rank_ru=str(data.get("rank_ru", "")),
            icon_path=str(data.get("icon_path", "")),
            weight=float(data.get("weight", 0.0)),
            color=str(data.get("color", "DEFAULT")),
            stats={str(k): float(v) for k, v in data.get("stats", {}).items()},
            compatible_containers=str(data.get("compatible_containers", "")),
        )


@dataclass(slots=True)
class BuffDef:
    item_id: str
    name_ru: str
    subcategory: str
    subcategory_ru: str
    rank_ru: str
    icon_path: str
    duration_sec: float = 0.0
    priority: int = 0
    weight: float = 0.0
    color: str = "DEFAULT"
    stats: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "kind": "buff",
            "item_id": self.item_id,
            "name_ru": self.name_ru,
            "subcategory": self.subcategory,
            "subcategory_ru": self.subcategory_ru,
            "rank_ru": self.rank_ru,
            "icon_path": self.icon_path,
            "duration_sec": self.duration_sec,
            "priority": self.priority,
            "weight": self.weight,
            "color": self.color,
            "stats": dict(self.stats),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "BuffDef":
        return cls(
            item_id=str(data["item_id"]),
            name_ru=str(data["name_ru"]),
            subcategory=str(data.get("subcategory", "")),
            subcategory_ru=str(data.get("subcategory_ru", "")),
            rank_ru=str(data.get("rank_ru", "")),
            icon_path=str(data.get("icon_path", "")),
            duration_sec=float(data.get("duration_sec", 0.0)),
            priority=int(data.get("priority", 0)),
            weight=float(data.get("weight", 0.0)),
            color=str(data.get("color", "DEFAULT")),
            stats={str(k): float(v) for k, v in data.get("stats", {}).items()},
        )


BuildItemDef = ArtifactDef | ContainerDef | ArmorDef | BuffDef


def _extract_item_id_from_path(data_path: str) -> str:
    stem = Path(data_path).stem
    return stem


def _is_relevant_listing_path(data_path: str) -> tuple[str, str] | None:
    """Return (kind, subcategory) for listing paths relevant to build calculator."""
    parts = [p for p in data_path.strip("/").split("/") if p]
    if len(parts) < 3 or parts[0] != "items":
        return None
    cat = parts[1]
    sub = parts[2] if len(parts) >= 4 else ""
    if cat == "artefact":
        return ("artefact", sub)
    if cat == "containers":
        return ("container", sub)
    if cat == "backpacks":
        return ("container", "backpacks")
    if cat == "armor":
        return ("armor", sub)
    if cat == "supply" and sub in ("medicine", "food", "drink"):
        return ("buff", sub)
    if cat == "medicine":
        return ("buff", "medicine")
    return None


def parse_build_item_json(
    item_id: str,
    data_path: str,
    icon_path: str,
    raw: dict,
) -> BuildItemDef | None:
    """Parse a stalcraft-database item JSON into a typed build catalog definition."""
    if not isinstance(raw, dict):
        return None
    rel = _is_relevant_listing_path(data_path)
    if rel is None:
        return None
    kind, sub = rel

    name_ru = _extract_ru(raw.get("name")) or item_id
    color = str(raw.get("color") or "DEFAULT")
    raw_status = raw.get("status")
    status_state = str(raw_status.get("state") or "") if isinstance(raw_status, dict) else ""
    tradable = status_state not in {"PERSONAL_ON_GET", "PERSONAL_DROP_ON_GET", "PERSONAL_ON_PICKUP"}

    weight = 0.0
    rank_ru = ""
    sub_ru = ""
    capacity = 4
    inner_protection = 0.0
    effectiveness = 100.0
    duration_sec = 0.0
    priority = 0
    compatible_containers = ""

    art_stats: list[StatRange] = []
    numeric_factors: dict[str, float] = {}

    for block in raw.get("infoBlocks") or []:
        if not isinstance(block, dict):
            continue
        b_type = block.get("type")
        b_title = _extract_ru(block.get("title")).lower()

        if b_type == "text" and "совместимые контейнеры" in b_title:
            compatible_containers = _extract_ru(block.get("text"))
            continue

        if b_type != "list":
            continue

        for elem in block.get("elements") or []:
            if not isinstance(elem, dict):
                continue
            et = elem.get("type")
            ek = _elem_key(elem)

            if et == "key-value":
                val_ru = _extract_ru(elem.get("value"))
                if ek == "core.tooltip.info.rank":
                    rank_ru = val_ru
                elif ek == "core.tooltip.info.category":
                    sub_ru = val_ru
            elif et == "numeric":
                try:
                    val = float(elem.get("value") or 0.0)
                except (TypeError, ValueError):
                    continue
                if ek == "core.tooltip.info.weight":
                    weight = val
                elif ek == "stalker.tooltip.backpack.info.size":
                    capacity = max(1, int(round(val)))
                elif ek == "stalker.tooltip.backpack.stat_name.inner_protection":
                    inner_protection = val
                elif ek == "stalker.tooltip.backpack.stat_name.effectiveness":
                    effectiveness = val
                elif ek == "stalker.tooltip.medicine.info.duration":
                    duration_sec = val
                elif ek == "stalker.tooltip.medicine.info.priority":
                    priority = int(round(val))
                elif ek.startswith(FACTOR_PREFIX):
                    short_k = _strip_factor(ek)
                    numeric_factors[short_k] = numeric_factors.get(short_k, 0.0) + val
            elif et == "range" and ek.startswith(FACTOR_PREFIX):
                short_k = _strip_factor(ek)
                try:
                    min_v = float(elem.get("min") or 0.0)
                    max_v = float(elem.get("max") or 0.0)
                except (TypeError, ValueError):
                    continue
                base_100 = min_v if abs(min_v) >= abs(max_v) else max_v
                stat_name = _extract_ru(elem.get("name")) or short_k
                art_stats.append(
                    StatRange(
                        key=short_k,
                        name_ru=stat_name,
                        min_val=min_v,
                        max_val=max_v,
                        base_100=base_100,
                        is_percent=_elem_is_percent(elem),
                    )
                )

    if kind == "artefact":
        return ArtifactDef(
            item_id=item_id,
            name_ru=name_ru,
            subcategory=sub,
            subcategory_ru=sub_ru or sub,
            icon_path=icon_path,
            weight=weight,
            color=color,
            stats=art_stats,
            tradable=tradable,
        )
    if kind == "container":
        return ContainerDef(
            item_id=item_id,
            name_ru=name_ru,
            rank_ru=rank_ru,
            icon_path=icon_path,
            capacity=capacity,
            inner_protection=inner_protection,
            effectiveness=effectiveness,
            weight=weight,
            color=color,
            bonus_stats=numeric_factors,
            is_backpack=(sub == "backpacks"),
        )
    if kind == "armor":
        return ArmorDef(
            item_id=item_id,
            name_ru=name_ru,
            subcategory=sub,
            subcategory_ru=sub_ru or sub,
            rank_ru=rank_ru,
            icon_path=icon_path,
            weight=weight,
            color=color,
            stats=numeric_factors,
            compatible_containers=compatible_containers,
        )
    if kind == "buff":
        if not numeric_factors:
            return None
        return BuffDef(
            item_id=item_id,
            name_ru=name_ru,
            subcategory=sub,
            subcategory_ru=sub_ru or sub,
            rank_ru=rank_ru,
            icon_path=icon_path,
            duration_sec=duration_sec,
            priority=priority,
            weight=weight,
            color=color,
            stats=numeric_factors,
        )
    return None


def _item_from_dict(data: dict) -> BuildItemDef | None:
    kind = data.get("kind")
    if kind == "artefact":
        return ArtifactDef.from_dict(data)
    if kind == "container":
        return ContainerDef.from_dict(data)
    if kind == "armor":
        return ArmorDef.from_dict(data)
    if kind == "buff":
        return BuffDef.from_dict(data)
    return None


class BuildCatalog:
    """Thread-safe catalog of artifacts, containers, armors, and consumable buffs."""

    def __init__(self, listing_path: Path, cache_path: Path) -> None:
        self.listing_path = Path(listing_path)
        self.cache_path = Path(cache_path)
        self._lock = threading.Lock()
        self._artifacts: dict[str, ArtifactDef] = {}
        self._containers: dict[str, ContainerDef] = {}
        self._armors: dict[str, ArmorDef] = {}
        self._buffs: dict[str, BuffDef] = {}
        self._skipped_ids: set[str] = set()
        self._syncing = False
        self._listing_cache_key: tuple[int, int] | None = None
        self._listing_cache_targets: list[tuple[str, str, str]] = []

    def load_from_disk(self) -> int:
        if not self.cache_path.exists():
            return 0
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(payload, dict) or payload.get("version") != _CACHE_VERSION:
            return 0
        items = payload.get("items") or {}
        skipped = set(payload.get("skipped_ids") or [])
        arts: dict[str, ArtifactDef] = {}
        conts: dict[str, ContainerDef] = {}
        arms: dict[str, ArmorDef] = {}
        buffs: dict[str, BuffDef] = {}
        for item_id, entry in items.items():
            if not isinstance(entry, dict):
                continue
            try:
                parsed = _item_from_dict(entry)
            except Exception:
                continue
            if isinstance(parsed, ArtifactDef):
                arts[item_id] = parsed
            elif isinstance(parsed, ContainerDef):
                conts[item_id] = parsed
            elif isinstance(parsed, ArmorDef):
                arms[item_id] = parsed
            elif isinstance(parsed, BuffDef):
                buffs[item_id] = parsed
        with self._lock:
            self._artifacts = arts
            self._containers = conts
            self._armors = arms
            self._buffs = buffs
            self._skipped_ids = skipped
        return len(arts) + len(conts) + len(arms) + len(buffs)

    def save_to_disk(self) -> None:
        with self._lock:
            items: dict[str, dict] = {}
            for d in self._artifacts.values():
                items[d.item_id] = d.to_dict()
            for d in self._containers.values():
                items[d.item_id] = d.to_dict()
            for d in self._armors.values():
                items[d.item_id] = d.to_dict()
            for d in self._buffs.values():
                items[d.item_id] = d.to_dict()
            payload = {
                "version": _CACHE_VERSION,
                "items": items,
                "skipped_ids": sorted(self._skipped_ids),
            }
        atomic_write_json(self.cache_path, payload)

    def add_item(self, item: BuildItemDef) -> None:
        with self._lock:
            if isinstance(item, ArtifactDef):
                self._artifacts[item.item_id] = item
            elif isinstance(item, ContainerDef):
                self._containers[item.item_id] = item
            elif isinstance(item, ArmorDef):
                self._armors[item.item_id] = item
            elif isinstance(item, BuffDef):
                self._buffs[item.item_id] = item

    def _listing_targets(self) -> list[tuple[str, str, str]]:
        if not self.listing_path.exists():
            return []
        try:
            st = self.listing_path.stat()
            cache_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            return []
        with self._lock:
            if self._listing_cache_key == cache_key:
                return list(self._listing_cache_targets)
        try:
            raw_list = json.loads(self.listing_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        targets: list[tuple[str, str, str]] = []
        if isinstance(raw_list, list):
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                dp = str(entry.get("data") or "")
                if _is_relevant_listing_path(dp) is None:
                    continue
                item_id = _extract_item_id_from_path(dp)
                icon_path = str(entry.get("icon") or "")
                targets.append((item_id, dp, icon_path))
        with self._lock:
            self._listing_cache_key = cache_key
            self._listing_cache_targets = targets
        return list(targets)

    def missing_count(self) -> int:
        targets = self._listing_targets()
        with self._lock:
            known = (
                set(self._artifacts)
                | set(self._containers)
                | set(self._armors)
                | set(self._buffs)
                | self._skipped_ids
            )
        return sum(1 for item_id, _dp, _ic in targets if item_id not in known)

    def is_syncing(self) -> bool:
        with self._lock:
            return self._syncing

    def sync_missing_async(
        self,
        on_progress: Callable[[int, int], None] | None = None,
        on_done: Callable[[int, int], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> bool:
        """Fetch missing item JSONs in background threads and persist to cache."""
        with self._lock:
            if self._syncing:
                return False
            self._syncing = True

        def _worker() -> None:
            loaded_new = 0
            skipped_added = 0
            errors = 0
            sessions: list[requests.Session] = []
            sess_lock = threading.Lock()
            try:
                targets = self._listing_targets()
                with self._lock:
                    known = (
                        set(self._artifacts)
                        | set(self._containers)
                        | set(self._armors)
                        | set(self._buffs)
                        | self._skipped_ids
                    )
                pending = [(iid, dp, ic) for (iid, dp, ic) in targets if iid not in known]
                total = len(pending)
                if total == 0:
                    if on_done:
                        on_done(0, 0)
                    return

                done_cnt = 0
                session_local = threading.local()

                def _fetch_one(item_id: str, data_path: str, icon_path: str) -> tuple[str, BuildItemDef | None, bool]:
                    if stop_event is not None and stop_event.is_set():
                        return (item_id, None, False)
                    sess = getattr(session_local, "sess", None)
                    if sess is None:
                        sess = requests.Session()
                        session_local.sess = sess
                        with sess_lock:
                            sessions.append(sess)
                    for base in DB_RAW_BASES:
                        try:
                            resp = sess.get(f"{base}{data_path}", timeout=10)
                            if resp.status_code == 200:
                                parsed = parse_build_item_json(item_id, data_path, icon_path, resp.json())
                                return (item_id, parsed, True)
                        except Exception:
                            continue
                    return (item_id, None, False)

                pool = ThreadPoolExecutor(max_workers=6)
                cancelled = False
                try:
                    futures = [pool.submit(_fetch_one, iid, dp, ic) for (iid, dp, ic) in pending]
                    for fut in as_completed(futures):
                        if stop_event is not None and stop_event.is_set():
                            cancelled = True
                            break
                        done_cnt += 1
                        try:
                            iid, parsed, ok = fut.result()
                            if parsed is not None:
                                self.add_item(parsed)
                                loaded_new += 1
                            elif ok:
                                with self._lock:
                                    if iid not in self._skipped_ids:
                                        self._skipped_ids.add(iid)
                                        skipped_added += 1
                            else:
                                errors += 1
                        except Exception:
                            errors += 1
                        if on_progress and (done_cnt % 10 == 0 or done_cnt == total):
                            on_progress(done_cnt, total)
                finally:
                    pool.shutdown(wait=not cancelled, cancel_futures=cancelled)
                if loaded_new > 0 or skipped_added > 0:
                    self.save_to_disk()
            finally:
                for s in sessions:
                    try:
                        s.close()
                    except Exception:
                        pass
                with self._lock:
                    self._syncing = False
                if on_done:
                    on_done(loaded_new, errors)

        t = threading.Thread(target=_worker, name="BuildCatalogSync", daemon=True)
        t.start()
        return True

    def list_artifacts(self) -> list[ArtifactDef]:
        with self._lock:
            return sorted(self._artifacts.values(), key=lambda x: x.name_ru.lower())

    def list_containers(self) -> list[ContainerDef]:
        with self._lock:
            return sorted(
                self._containers.values(),
                key=lambda x: (-rank_sort_key(x.color), -x.capacity, x.name_ru.lower()),
            )

    def list_armors(self) -> list[ArmorDef]:
        with self._lock:
            return sorted(
                self._armors.values(),
                key=lambda x: (-rank_sort_key(x.color), -x.stats.get("bullet_dmg_factor", 0.0), x.name_ru.lower()),
            )

    def list_buffs(self) -> list[BuffDef]:
        with self._lock:
            return sorted(self._buffs.values(), key=lambda x: x.name_ru.lower())

    def get_artifact(self, item_id: str | None) -> ArtifactDef | None:
        if not item_id:
            return None
        with self._lock:
            return self._artifacts.get(item_id)

    def get_container(self, item_id: str | None) -> ContainerDef | None:
        if not item_id:
            return None
        with self._lock:
            return self._containers.get(item_id)

    def get_armor(self, item_id: str | None) -> ArmorDef | None:
        if not item_id:
            return None
        with self._lock:
            return self._armors.get(item_id)

    def get_buff(self, item_id: str | None) -> BuffDef | None:
        if not item_id:
            return None
        with self._lock:
            return self._buffs.get(item_id)
