"""Item catalog loader and Russian search for STALZONE / STALCRAFT."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import threading
import time
import requests

from non_auction_seed import KNOWN_NON_AUCTION_IDS


LISTING_URLS = [
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/listing.json",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru/listing.json",
]

UNTRADABLE_STATES = {"PERSONAL_ON_GET", "PERSONAL_DROP_ON_GET", "PERSONAL_ON_PICKUP"}

# Translation key prefixes (name.key) for item classes that can never be listed on the auction
NON_AUCTION_KEY_PREFIXES: tuple[str, ...] = (
    "item.amm.",
    "item.12738.",
    "item.exp.",
    "item.plate.",
    "item.part.",
    "item.tmp.",
    "item.clan.",
    "item.coupon.",
    "item.keyholder.",
    "item.stash_placer.",
    "item.28625.",
)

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

SUBCATEGORY_RU: dict[str, dict[str, str]] = {
    "artefact": {
        "thermal": "Термические",
        "electrophysical": "Электрофизические",
        "biochemical": "Биохимические",
        "gravity": "Гравитационные",
        "other_arts": "Прочие артефакты",
    },
    "armor": {
        "combat": "Боевые",
        "combined": "Комбинированные",
        "scientist": "Научные",
        "clothes": "Одежда",
        "device": "Устройства",
    },
    "weapon": {
        "assault_rifle": "Автоматы",
        "submachine_gun": "Пистолеты-пулемёты",
        "sniper_rifle": "Снайперские винтовки",
        "shotgun_rifle": "Дробовики и ружья",
        "machine_gun": "Пулемёты",
        "pistol": "Пистолеты",
        "melee": "Ближний бой",
        "heavy": "Тяжёлое",
    },
    "attachment": {
        "collimator_sights": "Прицелы",
        "barrel": "Надульники и глушители",
        "mag": "Магазины",
        "handgrips": "Рукоятки",
        "forend": "Цевья",
        "pistol_handle": "Пистолетные рукояти",
        "accessory": "Аксессуары",
        "weapon_modules": "Модули оружия",
        "other": "Подствольники и прочее",
    },
    "supply": {
        "medicine": "Медикаменты",
        "food": "Еда",
        "drink": "Напитки",
    },
    "other": {
        "season_pass": "Сезонный пропуск",
        "skins": "Облики",
        "armor_motif": "Мотивы",
        "": "Прочее",
    },
}

SUBCATEGORY_ALIASES: dict[tuple[str, str], str] = {
    ("attachment", "weapon_module"): "weapon_modules",
    ("attachment", "weapon_module_core"): "weapon_modules",
    ("attachment", "weapon_module_remover"): "weapon_modules",
}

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

QUALITY_FULL_NAMES: dict[int, str] = {
    0: "Обычный",
    1: "Необычный",
    2: "Особый",
    3: "Редкий",
    4: "Исключительный",
    5: "Легендарный",
}

RARITY_FULL_RU: dict[str, str] = {
    rank: QUALITY_FULL_NAMES[qlt] for qlt, rank in QLT_TO_RANK.items()
}

ITEM_RANK_RU: dict[str, str] = {
    "DEFAULT": "Обычный",
    "RANK_NEWBIE": "Новичок",
    "RANK_STALKER": "Сталкер",
    "RANK_VETERAN": "Ветеран",
    "RANK_MASTER": "Мастер",
    "RANK_LEGEND": "Легенда",
}

QUALITY_UI_HEX: dict[int, str] = {
    0: "#cbd5e1",
    1: "#4ade80",
    2: "#60a5fa",
    3: "#c084fc",
    4: "#f87171",
    5: "#fbbf24",
}


def resolve_local_asset_path(rel_path: str) -> Path | None:
    """Resolve a bundled relative asset path in PyInstaller _MEIPASS, source dir, or exe dir."""
    if not rel_path or rel_path.startswith(("http://", "https://", "/")):
        return None
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel_path)
    candidates.append(Path(__file__).resolve().parent / rel_path)
    candidates.append(Path(sys.executable).resolve().parent / rel_path)
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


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
    subcategory: str = ""
    subcategory_ru: str = ""
    search_aliases: tuple[str, ...] = ()


def item_matches_query(item: ItemInfo, query_lower: str) -> bool:
    """Return True if lowercased query matches item name, ID, or search aliases."""
    return (
        query_lower in item.name_ru.lower()
        or query_lower in item.name_en.lower()
        or query_lower in item.item_id.lower()
        or any(query_lower in alias.lower() for alias in item.search_aliases)
    )


BUILTIN_EXTRA_ITEMS: tuple[ItemInfo, ...] = (
    ItemInfo(
        item_id="dm6l2",
        name_ru="Протоартефакт",
        name_en="Protoartifact",
        category="artefact",
        category_ru=CATEGORY_RU["artefact"],
        color="DEFAULT",
        status="NONE",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/rdt1m5ve.png",
        subcategory="other_arts",
        subcategory_ru=SUBCATEGORY_RU["artefact"]["other_arts"],
    ),
    ItemInfo(
        item_id="y4gr3",
        name_ru="Крупный артефактный фрагмент",
        name_en="Large Artifact Fragment",
        category="misc",
        category_ru=CATEGORY_RU["misc"],
        color="DEFAULT",
        status="NONE",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/trash/HgdnRiQ6.png",
    ),
    ItemInfo(
        item_id="g49mp",
        name_ru="Сезонный Пропуск",
        name_en="Season Pass",
        category="other",
        category_ru=CATEGORY_RU["other"],
        color="RANK_LEGEND",
        status="NON_DROP",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/8AjTFOVB.png",
        subcategory="season_pass",
        subcategory_ru=SUBCATEGORY_RU["other"]["season_pass"],
        search_aliases=("боевой пропуск", "бп", "battle pass", "bp"),
    ),
    ItemInfo(
        item_id="zz02n",
        name_ru="Сезонный Пропуск + 20 уровней",
        name_en="Season Pass + 20 levels",
        category="other",
        category_ru=CATEGORY_RU["other"],
        color="RANK_LEGEND",
        status="NON_DROP",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/kJD59qaP.png",
        subcategory="season_pass",
        subcategory_ru=SUBCATEGORY_RU["other"]["season_pass"],
        search_aliases=(
            "боевой пропуск + 20 уровней",
            "боевой пропуск 20",
            "бп + 20",
            "бп 20",
            "battle pass + 20 levels",
            "bp 20",
        ),
    ),
    ItemInfo(
        item_id="5l6n0",
        name_ru="Сезонный Пропуск + 50 уровней",
        name_en="Season Pass + 50 levels",
        category="other",
        category_ru=CATEGORY_RU["other"],
        color="RANK_LEGEND",
        status="NON_DROP",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/cpe1d8xz.png",
        subcategory="season_pass",
        subcategory_ru=SUBCATEGORY_RU["other"]["season_pass"],
        search_aliases=(
            "боевой пропуск + 50 уровней",
            "боевой пропуск 50",
            "бп + 50",
            "бп 50",
            "battle pass + 50 levels",
            "bp 50",
        ),
    ),
    ItemInfo(
        item_id="4q5nn",
        name_ru="Передаваемый уровень Сезона",
        name_en="Transferable Season Level",
        category="other",
        category_ru=CATEGORY_RU["other"],
        color="RANK_LEGEND",
        status="NON_DROP",
        icon_path="https://cdn3.stalzone.wiki/exbo_item_parser/other/useful/0HTPXbZ6.png",
        subcategory="season_pass",
        subcategory_ru=SUBCATEGORY_RU["other"]["season_pass"],
        search_aliases=(
            "уровень сезонного пропуска",
            "уровни сезонного пропуска",
            "уровень боевого пропуска",
            "уровни боевого пропуска",
            "уровень бп",
            "бп уровень",
            "season pass level",
            "battle pass level",
            "bp level",
        ),
    ),
)

DEEP_QLT_SCAN_IDS: frozenset[str] = frozenset({"dm6l2"})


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

        status_obj = entry.get("status")
        status_state = status_obj.get("state", "NONE") if isinstance(status_obj, dict) else "NONE"
        if status_state in UNTRADABLE_STATES:
            continue

        name_obj = entry.get("name")
        name_key = name_obj.get("key", "") if isinstance(name_obj, dict) else ""
        if isinstance(name_key, str) and name_key.startswith(NON_AUCTION_KEY_PREFIXES):
            continue
        lines_obj = name_obj.get("lines") if isinstance(name_obj, dict) else None
        lines = lines_obj if isinstance(lines_obj, dict) else {}
        name_ru = (lines.get("ru") or lines.get("en") or item_id).strip()
        name_en = (lines.get("en") or name_ru).strip()
        if not name_ru:
            continue

        seen_ids.add(item_id)
        if len(parts) >= 4:
            raw_sub = parts[2]
        elif raw_cat == "medicine" and category == "supply":
            raw_sub = "medicine"
        else:
            raw_sub = ""
        subcategory = SUBCATEGORY_ALIASES.get((category, raw_sub), raw_sub)
        subcategory_ru = SUBCATEGORY_RU.get(category, {}).get(subcategory, "")
        if not subcategory_ru and subcategory:
            subcategory_ru = subcategory.replace("_", " ").capitalize()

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
                subcategory=subcategory,
                subcategory_ru=subcategory_ru,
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
        self._by_category: dict[str, list[ItemInfo]] = {}
        self._search_index: list[tuple[ItemInfo, str, str, str, tuple[str, ...]]] = []
        self._cat_counts: list[tuple[str, str, int]] = []
        self._rebuild_filtered()

    def _rebuild_filtered(self) -> None:
        if not self._excluded_ids:
            self.items = list(self.all_items)
        else:
            self.items = [it for it in self.all_items if it.item_id not in self._excluded_ids]
        by_id: dict[str, ItemInfo] = {}
        by_cat: dict[str, list[ItemInfo]] = {}
        search_idx: list[tuple[ItemInfo, str, str, str, tuple[str, ...]]] = []
        for it in self.items:
            by_id[it.item_id] = it
            by_cat.setdefault(it.category, []).append(it)
            aliases_l = tuple(a.lower() for a in it.search_aliases) if it.search_aliases else ()
            search_idx.append((it, it.name_ru.lower(), it.name_en.lower(), it.item_id.lower(), aliases_l))
        self.by_id = by_id
        self._by_category = by_cat
        self._search_index = search_idx
        self._cat_counts = [(k, CATEGORY_RU[k], len(by_cat.get(k, ()))) for k in CATEGORY_ORDER]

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
        *,
        local_only: bool = False,
    ) -> "ItemCatalog":
        path = Path(cache_path)
        raw_entries: list[dict] | None = None

        if not force_refresh and path.exists():
            age = time.time() - path.stat().st_mtime
            if local_only or age < max_age_sec:
                try:
                    loaded = json.loads(path.read_bytes())
                    if isinstance(loaded, list) and loaded:
                        raw_entries = loaded
                except Exception:
                    raw_entries = None

        if raw_entries is None and not local_only:
            last_err: Exception | None = None
            for url in LISTING_URLS:
                try:
                    resp = requests.get(url, timeout=15)
                    resp.raise_for_status()
                    cand = resp.json()
                    if not isinstance(cand, list) or not parse_listing_entries(cand):
                        raise ValueError("Invalid listing payload schema")
                    raw_entries = cand
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                    try:
                        with open(tmp_path, "w", encoding="utf-8", buffering=512 * 1024) as f:
                            json.dump(raw_entries, f, ensure_ascii=False)
                        os.replace(tmp_path, path)
                    except Exception:
                        try:
                            if tmp_path.exists():
                                tmp_path.unlink()
                        except OSError:
                            pass
                        raise
                    break
                except Exception as exc:
                    last_err = exc
        else:
            last_err = None

        if raw_entries is None:
            if path.exists():
                try:
                    loaded = json.loads(path.read_bytes())
                    if isinstance(loaded, list) and loaded:
                        raw_entries = loaded
                except Exception:
                    raw_entries = None
            if raw_entries is None:
                bundled = resolve_local_asset_path("assets/loot_bundle/listing_ru.json")
                if bundled is not None:
                    raw_entries = json.loads(bundled.read_bytes())
                else:
                    raise RuntimeError(f"Не удалось скачать каталог предметов: {last_err}")

        parsed = parse_listing_entries(raw_entries)
        existing_ids = {it.item_id for it in parsed}
        for extra in BUILTIN_EXTRA_ITEMS:
            if extra.item_id not in existing_ids and extra.item_id not in KNOWN_NON_AUCTION_IDS:
                parsed.append(extra)
                existing_ids.add(extra.item_id)
        return cls(parsed, excluded_ids=excluded_ids)

    def search(self, query: str, limit: int = 80) -> list[ItemInfo]:
        q = query.strip().lower()
        with self._lock:
            if not q:
                return list(self.items[:limit])
            search_idx = self._search_index

        prefix_hits: list[ItemInfo] = []
        sub_hits: list[ItemInfo] = []
        for it, ru_l, en_l, id_l, aliases_l in search_idx:
            if (
                ru_l.startswith(q)
                or en_l.startswith(q)
                or id_l == q
                or (aliases_l and any(a.startswith(q) for a in aliases_l))
            ):
                prefix_hits.append(it)
            elif (
                q in ru_l
                or q in en_l
                or q in id_l
                or (aliases_l and any(q in a for a in aliases_l))
            ):
                sub_hits.append(it)
        if len(prefix_hits) >= limit:
            return prefix_hits[:limit]
        return (prefix_hits + sub_hits)[:limit]

    def items_by_categories(
        self,
        categories: list[str] | set[str],
        category_selected_items: dict[str, list[str]] | dict[str, set[str]] | None = None,
    ) -> list[ItemInfo]:
        cat_set = set(categories)
        if not cat_set:
            return []
        overrides: dict[str, set[str]] = {}
        if category_selected_items:
            for cat_k, item_ids in category_selected_items.items():
                if cat_k in cat_set and item_ids is not None:
                    overrides[cat_k] = set(item_ids)
        with self._lock:
            if len(cat_set) == 1:
                only_cat = next(iter(cat_set))
                cat_list = self._by_category.get(only_cat, ())
                allowed = overrides.get(only_cat)
                if allowed is None:
                    return list(cat_list)
                return [it for it in cat_list if it.item_id in allowed]
            result: list[ItemInfo] = []
            seen_cats: set[str] = set()
            for cat_k in CATEGORY_ORDER:
                if cat_k not in cat_set:
                    continue
                seen_cats.add(cat_k)
                cat_list = self._by_category.get(cat_k, ())
                allowed = overrides.get(cat_k)
                if allowed is None:
                    result.extend(cat_list)
                else:
                    result.extend(it for it in cat_list if it.item_id in allowed)
            for cat_k in cat_set:
                if cat_k in seen_cats:
                    continue
                cat_list = self._by_category.get(cat_k, ())
                allowed = overrides.get(cat_k)
                if allowed is None:
                    result.extend(cat_list)
                else:
                    result.extend(it for it in cat_list if it.item_id in allowed)
            return result

    def category_tree(self) -> list[tuple[str, str, list[tuple[str, str, list[ItemInfo]]]]]:
        """Return [(cat_key, cat_ru, [(sub_key, sub_ru, [ItemInfo, ...]), ...]), ...]."""
        with self._lock:
            snapshot = list(self.items)

        by_cat: dict[str, list[ItemInfo]] = {k: [] for k in CATEGORY_ORDER}
        for it in snapshot:
            by_cat.setdefault(it.category, []).append(it)

        tree: list[tuple[str, str, list[tuple[str, str, list[ItemInfo]]]]] = []
        for cat_key in CATEGORY_ORDER:
            cat_ru = CATEGORY_RU[cat_key]
            cat_items = by_cat.get(cat_key, [])
            if not cat_items:
                continue

            has_named_subs = any(it.subcategory for it in cat_items)
            if not has_named_subs:
                sorted_items = sorted(cat_items, key=lambda it: (it.name_ru.lower(), it.item_id))
                tree.append((cat_key, cat_ru, [("", "", sorted_items)]))
                continue

            by_sub: dict[str, list[ItemInfo]] = {}
            for it in cat_items:
                by_sub.setdefault(it.subcategory, []).append(it)

            sub_labels = SUBCATEGORY_RU.get(cat_key, {})
            ordered_subs: list[str] = [sk for sk in sub_labels.keys() if sk in by_sub and sk != ""]
            extra_subs = sorted(sk for sk in by_sub.keys() if sk and sk not in sub_labels)
            ordered_subs.extend(extra_subs)
            if "" in by_sub:
                ordered_subs.append("")

            subgroups: list[tuple[str, str, list[ItemInfo]]] = []
            for sub_key in ordered_subs:
                sub_items = sorted(by_sub[sub_key], key=lambda it: (it.name_ru.lower(), it.item_id))
                sub_ru = sub_labels.get(sub_key, "")
                if not sub_ru:
                    if sub_items[0].subcategory_ru:
                        sub_ru = sub_items[0].subcategory_ru
                    elif sub_key == "":
                        sub_ru = "Прочее"
                    else:
                        sub_ru = sub_key.replace("_", " ").capitalize()
                subgroups.append((sub_key, sub_ru, sub_items))

            tree.append((cat_key, cat_ru, subgroups))
        return tree

    def category_counts(self) -> list[tuple[str, str, int]]:
        with self._lock:
            return list(self._cat_counts)
