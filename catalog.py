"""Item catalog loader and Russian search for STALZONE / STALCRAFT."""

from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time
import requests

from non_auction_seed import KNOWN_NON_AUCTION_IDS


LISTING_URLS = [
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/listing.json",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru/listing.json",
]

UNTRADABLE_STATES = {"PERSONAL_ON_GET", "PERSONAL_DROP_ON_GET", "PERSONAL_ON_PICKUP"}

CATEGORY_RU = {
    "artefact": "Артефакты",
    "armor": "Костюмы",
    "weapon": "Оружие",
    "attachment": "Оружейные модули",
    "containers": "Контейнеры",
    "backpacks": "Рюкзаки и сумки",
    "device": "Устройства",
    "bullet": "Патроны",
    "grenade": "Гранаты",
    "supply": "Медикаменты и еда",
    "misc": "Ресурсы и крафт",
    "other": "Прочее",
}

CATEGORY_ALIASES = {
    "medicine": "supply",
    "weapon_modules": "attachment",
}

CATEGORY_ORDER = list(CATEGORY_RU.keys())

GEAR_CATEGORIES = frozenset({
    "armor",
    "weapon",
    "attachment",
    "containers",
    "backpacks",
    "device",
})

QLT_TO_RANK = {
    0: "DEFAULT",
    1: "RANK_NEWBIE",
    2: "RANK_STALKER",
    3: "RANK_VETERAN",
    4: "RANK_MASTER",
    5: "RANK_LEGEND",
}

RANK_TO_QLT = {rank: qlt for qlt, rank in QLT_TO_RANK.items()}

RARITY_HEX_COLORS = {
    "DEFAULT": "#E5E7EB",
    "RANK_NEWBIE": "#4ADE80",
    "RANK_STALKER": "#5B9BFF",
    "RANK_VETERAN": "#D273FF",
    "RANK_MASTER": "#FF5252",
    "RANK_LEGEND": "#FFD43B",
}


def resolve_rarity_tier(
    category: str,
    item_color: str = "DEFAULT",
    qlt: int | None = None,
) -> str | None:
    """Resolve canonical rarity tier key for gear items or artefacts."""
    if category == "artefact":
        if qlt is None:
            return None
        return QLT_TO_RANK.get(int(qlt), "DEFAULT")
    if category in GEAR_CATEGORIES:
        col = (item_color or "DEFAULT").upper()
        return col if col in RARITY_HEX_COLORS else "DEFAULT"
    return None


def resolve_quality_level(
    category: str,
    item_color: str = "DEFAULT",
    qlt: int | None = None,
) -> int | None:
    """Resolve numeric quality tier (0..5) for artefacts and gear, or None for other categories."""
    tier = resolve_rarity_tier(category, item_color, qlt=qlt)
    if tier is None:
        return None
    return RANK_TO_QLT.get(tier, 0)


def get_rarity_hex(
    category: str,
    item_color: str = "DEFAULT",
    qlt: int | None = None,
) -> str | None:
    """Return hex color for gear/artefact rarity tier, or None for other categories."""
    tier = resolve_rarity_tier(category, item_color, qlt=qlt)
    return RARITY_HEX_COLORS[tier] if tier is not None else None


@dataclass(slots=True)
class ItemInfo:
    item_id: str
    name_ru: str
    name_en: str
    category: str
    category_ru: str
    color: str
    status: str
    icon_path: str = ""


def parse_listing_entries(raw_entries: list[dict]) -> list[ItemInfo]:
    """Parse raw listing.json entries into tradable ItemInfo objects."""
    items: list[ItemInfo] = []
    seen_ids: set[str] = set()

    for entry in raw_entries:
        data_path = entry.get("data", "")
        parts = [p for p in data_path.split("/") if p]
        if len(parts) < 3 or parts[0] != "items":
            continue

        raw_cat = parts[1]
        category = CATEGORY_ALIASES.get(raw_cat, raw_cat)
        if category not in CATEGORY_RU:
            category = "other"

        filename = parts[-1]
        item_id = filename[:-5] if filename.endswith(".json") else filename
        if not item_id or item_id in seen_ids or item_id in KNOWN_NON_AUCTION_IDS:
            continue

        status_state = entry.get("status", {}).get("state", "NONE")
        if status_state in UNTRADABLE_STATES:
            continue

        lines = entry.get("name", {}).get("lines", {})
        name_ru = (lines.get("ru") or lines.get("en") or item_id).strip()
        name_en = (lines.get("en") or name_ru).strip()
        if not name_ru:
            continue

        seen_ids.add(item_id)
        items.append(
            ItemInfo(
                item_id=item_id,
                name_ru=name_ru,
                name_en=name_en,
                category=category,
                category_ru=CATEGORY_RU[category],
                color=entry.get("color", "DEFAULT"),
                status=status_state,
                icon_path=str(entry.get("icon") or ""),
            )
        )
    return items


class ItemCatalog:
    """In-memory Russian item catalog backed by local JSON cache."""

    def __init__(
        self,
        items: list[ItemInfo] | None = None,
        excluded_ids: set[str] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.all_items: list[ItemInfo] = list(items or [])
        self._excluded_ids: set[str] = set(excluded_ids or ())
        self.items: list[ItemInfo] = []
        self.by_id: dict[str, ItemInfo] = {}
        self._rebuild_filtered()

    def _rebuild_filtered(self) -> None:
        if not self._excluded_ids:
            self.items = list(self.all_items)
        else:
            self.items = [it for it in self.all_items if it.item_id not in self._excluded_ids]
        self.by_id = {it.item_id: it for it in self.items}

    def apply_exclusions(self, excluded_ids: set[str]) -> None:
        with self._lock:
            self._excluded_ids = set(excluded_ids)
            self._rebuild_filtered()

    def exclude_id(self, item_id: str) -> bool:
        with self._lock:
            if item_id in self._excluded_ids:
                return False
            self._excluded_ids.add(item_id)
            self._rebuild_filtered()
            return True

    @classmethod
    def load(
        cls,
        cache_path: str | Path,
        force_refresh: bool = False,
        max_age_sec: int = 86400,
        excluded_ids: set[str] | None = None,
    ) -> "ItemCatalog":
        path = Path(cache_path)
        raw_entries: list[dict] | None = None

        if not force_refresh and path.exists():
            age = time.time() - path.stat().st_mtime
            if age < max_age_sec:
                try:
                    raw_entries = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    raw_entries = None

        if raw_entries is None:
            last_err: Exception | None = None
            for url in LISTING_URLS:
                try:
                    resp = requests.get(url, timeout=15)
                    resp.raise_for_status()
                    raw_entries = resp.json()
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(raw_entries, ensure_ascii=False), encoding="utf-8")
                    break
                except Exception as exc:
                    last_err = exc
            if raw_entries is None:
                if path.exists():
                    raw_entries = json.loads(path.read_text(encoding="utf-8"))
                else:
                    raise RuntimeError(f"Не удалось скачать каталог предметов: {last_err}")

        return cls(parse_listing_entries(raw_entries), excluded_ids=excluded_ids)

    def search(self, query: str, limit: int = 80) -> list[ItemInfo]:
        q = query.strip().lower()
        with self._lock:
            snapshot = list(self.items)
        if not q:
            return snapshot[:limit]

        prefix_hits: list[ItemInfo] = []
        sub_hits: list[ItemInfo] = []
        for it in snapshot:
            ru_l = it.name_ru.lower()
            en_l = it.name_en.lower()
            id_l = it.item_id.lower()
            if ru_l.startswith(q) or en_l.startswith(q) or id_l == q:
                prefix_hits.append(it)
            elif q in ru_l or q in en_l or q in id_l:
                sub_hits.append(it)
        return (prefix_hits + sub_hits)[:limit]

    def items_by_categories(self, categories: list[str] | set[str]) -> list[ItemInfo]:
        cat_set = set(categories)
        with self._lock:
            return [it for it in self.items if it.category in cat_set]

    def category_counts(self) -> list[tuple[str, str, int]]:
        counts = {k: 0 for k in CATEGORY_ORDER}
        with self._lock:
            snapshot = list(self.items)
        for it in snapshot:
            counts[it.category] = counts.get(it.category, 0) + 1
        return [(k, CATEGORY_RU[k], counts.get(k, 0)) for k in CATEGORY_ORDER]
