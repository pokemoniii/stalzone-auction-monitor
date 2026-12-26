"""Full STALCRAFT item catalog (EXBO + stalzone.wiki open-world loot) and NPC vendor price cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import threading
import time
import requests

from analyzer import atomic_write_json
from catalog import BUILTIN_EXTRA_ITEMS, CATEGORY_ALIASES, CATEGORY_RU, UNTRADABLE_STATES, ItemCatalog, resolve_local_asset_path
from non_auction_seed import KNOWN_NON_AUCTION_IDS


DB_BASE_URLS = (
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/global",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
)

STALZONE_WIKI_OTHER_URL = "https://stalzone.wiki/items/other"
STALZONE_WIKI_CDN = "https://cdn3.stalzone.wiki/exbo_item_parser"

LOOT_CATEGORY_RU = {
    **CATEGORY_RU,
    "trash": "Хлам (Скупщик)",
    "barter": "Бартер (споты)",
}

CORE_LOOT_CATEGORIES: tuple[str, ...] = (
    "artefact",
    "trash",
    "barter",
    "misc",
    "supply",
    "bullet",
    "grenade",
    "attachment",
    "containers",
    "backpacks",
    "device",
    "other",
)

_VENDOR_TTL_SEC = 30 * 86400
_NAME_CLEAN_RE = re.compile(r"[«»\"'`\[\](){}+.,:;!?—–\-]+")

# Verified NPC Fence ("Скупщик") base sell prices and unit weights (kg) from in-game tooltips.
# Used as fallback when EXBO DB / stalzone.wiki do not expose base_price.
KNOWN_FENCE_PRICES: dict[str, tuple[float, float]] = {
    "kF5w8dfj": (20000.0, 0.2),       # Драгоценности
    "FTTRhnGd": (15000.0, 0.2),       # Данные «Шепота»
    "iQt2o7wz": (500.0, 0.15),        # Пси-органический препарат
    "rGXyBfEO": (900.0, 0.15),        # Псалмы «Шепота»
    "custom_bezoar": (80.0, 0.019),   # Безоар
    "EjU0RVUv": (2500.0, 0.55),       # Сердце мутанта
    "PGuLMxZD": (3000.0, 0.55),       # Селезенка мутанта
    "mQa1w5wX": (12000.0, 0.4),       # Коллекционные предметы
    "h8DbEcAu": (1000.0, 0.25),       # Странный гребень
    "tnuv02f7": (2400.0, 0.4),        # Подшерсток дикой гончей
    "9W18dq9t": (1800.0, 0.25),       # Детали имплантов «Шепота»
    "FDVzVqEA": (2400.0, 0.5),        # Рука сильного шныря
    "klwv": (880.0, 0.1),             # Нефть
    "rFggScZT": (1600.0, 0.4),        # Щупальца сильного упыря
}

# Community buyout price table (from Discord price_sell.png):
# Per-rarity buyout prices for items whose value depends on quality tier (qlt 0..5).
BUYOUT_TABLE_QLT_PRICES: dict[str, dict[int, float]] = {
    "dm6l2": {0: 1100.0, 1: 1100.0, 2: 2000.0, 3: 5000.0, 4: 10000.0, 5: 20000.0},  # Протоартефакт
}

# Fixed unit buyout prices (RUB) for 81 items from the Discord buyout table.
BUYOUT_TABLE_PRICES: dict[str, float] = {
    # Column 1
    "w3923": 1250.0,   # Сменный аккумулятор
    "9mmq": 2300.0,    # Мякоть солевика
    "g00n": 8600.0,    # Мякоть сластены
    "5ddo": 600.0,     # Мякоть куборбуза
    "y770": 1000.0,    # Мякоть лимонника
    "prrd": 1000.0,    # Янтарная полынь
    "npp9": 200.0,     # Чертоцвет
    "ovv5": 70.0,      # Гнозис
    "rrrz": 20.0,      # Бледнолист
    "m22k": 30.0,      # Водонос
    "033k": 10.0,      # Кислотная крапива
    "lll2": 1500.0,    # Золотые минералы
    "jlll": 400.0,     # Алые минералы
    "qvv4": 150.0,     # Пурпурные минералы
    "wooz": 25.0,      # Тусклые минералы
    "kllj": 65.0,      # Лазурные минералы
    "400j": 35.0,      # Изумрудные минералы
    "ovj0": 5000.0,    # Гипофиз мертвеца
    "woro": 5000.0,    # Опухоль мертвеца
    "z3ozm": 3990.0,   # Сахар («Светящийся сахар»)
    # Column 2
    "03p1": 5750.0,    # Газовый баллон
    "jl66": 5700.0,    # Защитное снаряжение
    "dj92": 3500.0,    # Набор кухонных ножей
    "55olq": 24000.0,  # Остатки приборов «Шепота»
    "dq2n": 2950.0,    # Мультитул
    "2d56": 6200.0,    # Набор болтов
    "401j": 3800.0,    # Батарея холодного синтеза
    "z7pn": 250.0,     # Ткань
    "5lo3o": 3500.0,   # Копыто сильного кабана
    "7l127": 280.0,    # Аномальная пыль
    "npq3": 1000.0,    # Аномальная плазма
    "5logg": 1200.0,   # Странный артефакт
    "w39k3": 1400.0,   # Огромный артефактный фрагмент
    "y4gr3": 750.0,    # Крупный артефактный фрагмент
    "55ymq": 500.0,    # Обычный артефактный фрагмент
    "z3k1m": 250.0,    # Малый артефактный фрагмент
    "4koro": 97.0,     # Образцы
    "npz3": 700.0,     # Кастрюля
    "ov50": 600.0,     # Сковорода
    "gnpr5": 140000.0, # Темный Лимб
    "rjvwy": 700000.0, # Сердце Лимб
    # Column 3
    "dryl2": 8000.0,   # Селезенка мутанта из Любеча
    "l0ryo": 100000.0, # Черная селезенка
    "21065": 8000.0,   # Сердце мутанта из Любеча
    "40vn": 10000.0,   # Аммиак
    "j5456": 1300.0,   # Отличная тушенка
    "qjmjk": 1000.0,   # Боевой горох
    "jl77": 500.0,     # Железо
    "y7po": 350.0,     # Реагенты
    "w732": 500.0,     # Селитра
    "qvwk": 500.0,     # Клей
    "dm1ln": 500.0,    # Красная икра
    "ll6q": 2500.0,    # Едкий Натрий
    "qvm9": 7250.0,    # Азотная Кислота
    "4njo": 500.0,     # Хлорид алюминия
    "jon0": 500.0,     # Нашатырь
    "g0gp": 250.0,     # Гнилые доски
    "wokd": 2000.0,    # Смазочные материалы
    "l2oo": 875.0,     # Зажигательное покрытие
    "1r246": 2250.0,   # Хорог
    "1rl71": 1300.0,   # Пыль изменения
    # Column 4
    "dqg5": 500.0,     # Животный жир
    "y391o": 500.0,    # Колбасная нарезка
    "6rpy": 1000.0,    # Помидор
    "7rp7": 100.0,     # Чеснок
    "5dp0": 1000.0,    # Банка с пшеном
    "03v1": 600.0,     # Колба с раствором
    "rr05": 1000.0,    # Дрожжи
    "1dk6": 4000.0,    # Набор специй
    "3rpg": 3250.0,    # Полутухлая рыба
    "dq0n": 1500.0,    # Мясо хрюши
    "2d76": 1500.0,    # Мясо кабана
    "vrpd": 1500.0,    # Мясо шавки
    "prl2": 100.0,     # Кофе
    "zz1o2": 1750.0,   # Фасолевый суп
    "3g12z": 1000.0,   # Жаркое из мутантов
    "g4lz0": 6500.0,   # «Биозаплатка»
    "6w59j": 2000.0,   # «УДАР»
    "vjy3n": 3500.0,   # Эпинефрин
    "g4l10": 3500.0,   # Анаболик «ATLAS»
    "17k6": 5000.0,    # Фермент мутации
}


def get_buyout_table_price(item_id: str, qlt: int = 0) -> float | None:
    """Return community buyout table price (RUB) for an item and quality tier, if listed."""
    if item_id in BUYOUT_TABLE_QLT_PRICES:
        q_map = BUYOUT_TABLE_QLT_PRICES[item_id]
        return q_map.get(int(qlt), q_map.get(0))
    return BUYOUT_TABLE_PRICES.get(item_id)
_NEXT_F_RE = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', re.DOTALL)
_COSMETIC_WORDS = (
    "краска",
    "камуфляж",
    "брелок",
    "стикер",
    "облик",
    "мотив",
    "скин",
    "узор",
    "набор краски",
    "фон «",
)
_HIDEOUT_FURNITURE_WORDS = (
    "ковер",
    "диван",
    "кресло",
    "стул",
    "табурет",
    "кровать",
    "матрас",
    "шкаф",
    "тумба",
    "стеллаж",
    "полки",
    "телевизор",
    "чайник",
    "проигрыватель",
    "раковина",
    "ванна",
    "туалет",
    "мусорное ведро",
    "кухонный стол",
    "кухонная плита",
    "круглый стол",
    "металлический стол",
    "стол",
)


def _normalize_name(text: str) -> str:
    cleaned = _NAME_CLEAN_RE.sub(" ", text.strip().lower())
    return " ".join(cleaned.split())


@dataclass(slots=True)
class LootItemInfo:
    item_id: str
    name_ru: str
    name_en: str
    category: str
    category_ru: str
    color: str
    status: str
    data_path: str
    icon_path: str
    is_personal: bool
    is_auctionable: bool


BUILTIN_CUSTOM_LOOT: tuple[LootItemInfo, ...] = (
    LootItemInfo(
        item_id="custom_bezoar",
        name_ru="Безоар",
        name_en="Bezoar",
        category="trash",
        category_ru="Хлам (Скупщик)",
        color="DEFAULT",
        status="NONE",
        data_path="",
        icon_path="assets/custom_icons/custom_bezoar.png",
        is_personal=False,
        is_auctionable=False,
    ),
)


def is_open_world_loot(it: LootItemInfo) -> bool:
    """Return True if item is realistic open-world/inventory loot (skips skins, paints, furniture)."""
    if it.category in ("weapon", "armor"):
        return False
    if it.category in ("artefact", "trash", "barter", "misc", "supply", "bullet", "grenade", "attachment", "containers", "backpacks", "device"):
        return True
    if it.category == "other":
        nl = it.name_ru.lower().strip()
        if any(w in nl for w in _COSMETIC_WORDS):
            return False
        if nl in _HIDEOUT_FURNITURE_WORDS:
            return False
        if it.status == "PERSONAL_ON_USE" and nl.startswith("«") and nl.endswith("»"):
            return False
        return True
    return False


def parse_full_listing_entries(
    raw_entries: list[dict],
    excluded_ids: set[str] | None = None,
) -> list[LootItemInfo]:
    """Parse all listing.json entries including non-auctionable and personal loot."""
    items: list[LootItemInfo] = []
    seen_ids: set[str] = set()
    excl = excluded_ids or set()

    for entry in raw_entries:
        data_path = str(entry.get("data") or "")
        parts = [p for p in data_path.split("/") if p]
        if len(parts) < 3 or parts[0] != "items":
            continue

        raw_cat = parts[1]
        category = CATEGORY_ALIASES.get(raw_cat, raw_cat)
        if category not in LOOT_CATEGORY_RU:
            category = "other"

        filename = parts[-1]
        item_id = filename[:-5] if filename.endswith(".json") else filename
        if not item_id or item_id in seen_ids:
            continue

        status_state = str(entry.get("status", {}).get("state", "NONE") or "NONE")
        lines = entry.get("name", {}).get("lines", {})
        name_ru = str(lines.get("ru") or lines.get("en") or item_id).strip()
        name_en = str(lines.get("en") or name_ru).strip()
        if not name_ru:
            continue

        is_personal = status_state in UNTRADABLE_STATES
        is_auctionable = (not is_personal) and (item_id not in KNOWN_NON_AUCTION_IDS) and (item_id not in excl)

        seen_ids.add(item_id)
        items.append(
            LootItemInfo(
                item_id=item_id,
                name_ru=name_ru,
                name_en=name_en,
                category=category,
                category_ru=LOOT_CATEGORY_RU[category],
                color=str(entry.get("color", "DEFAULT") or "DEFAULT"),
                status=status_state,
                data_path=data_path,
                icon_path=str(entry.get("icon") or ""),
                is_personal=is_personal,
                is_auctionable=is_auctionable,
            )
        )
    return items


def parse_stalzone_wiki_other_html(html: str) -> list[dict]:
    """Extract raw item dicts from stalzone.wiki/items/other Next.js RSC payload."""
    chunks = _NEXT_F_RE.findall(html)
    decoded: list[str] = []
    for ch in chunks:
        if ch.startswith("error"):
            continue
        try:
            decoded.append(json.loads('"' + ch + '"'))
        except Exception:
            continue
    blob = "".join(decoded)
    idx = blob.find('[{"exbo_id":')
    if idx == -1:
        return []
    try:
        arr, _ = json.JSONDecoder().raw_decode(blob, idx)
        return [x for x in arr if isinstance(x, dict)] if isinstance(arr, list) else []
    except Exception:
        return []


def _wiki_raw_to_loot_items(raw_items: list[dict]) -> list[LootItemInfo]:
    out: list[LootItemInfo] = []
    seen: set[str] = set()
    for it in raw_items:
        iid = str(it.get("exbo_id") or "").strip()
        if not iid or iid in seen:
            continue
        raw_cat = str(it.get("category") or "").strip()
        name_obj = it.get("name", {})
        key = str(name_obj.get("key") or "")
        lines = name_obj.get("lines", {})
        name_ru = str(lines.get("ru") or lines.get("en") or iid).strip()
        name_en = str(lines.get("en") or name_ru).strip()
        if not name_ru:
            continue

        if raw_cat == "other/trash":
            cat = "trash"
            is_auc = False
        elif raw_cat == "other/barter":
            cat = "barter"
            is_auc = False
        elif raw_cat == "other/hideout":
            cat = "misc"
            is_auc = True
        elif raw_cat == "other/misc" and key.startswith(("item.misc.", "item.filler.", "item.brt.", "item.loot.")):
            cat = "trash"
            is_auc = False
        elif raw_cat == "other/useful":
            cat = "other"
            is_auc = False
        else:
            continue

        seen.add(iid)
        out.append(
            LootItemInfo(
                item_id=iid,
                name_ru=name_ru,
                name_en=name_en,
                category=cat,
                category_ru=LOOT_CATEGORY_RU[cat],
                color=str(it.get("color") or "DEFAULT"),
                status="NONE",
                data_path=f"wiki:{iid}",
                icon_path=f"{STALZONE_WIKI_CDN}/{raw_cat}/{iid}.png",
                is_personal=False,
                is_auctionable=is_auc,
            )
        )
    return out


_LOOT_ITEM_FIELDS = frozenset(LootItemInfo.__dataclass_fields__.keys())


def _safe_loot_item_from_dict(row: dict) -> LootItemInfo | None:
    try:
        filtered = {k: v for k, v in row.items() if k in _LOOT_ITEM_FIELDS}
        if not filtered.get("item_id"):
            return None
        return LootItemInfo(**filtered)
    except Exception:
        return None


def fetch_or_load_wiki_loot(
    cache_path: str | Path,
    *,
    max_age_sec: int = 7 * 86400,
    force_refresh: bool = False,
) -> list[LootItemInfo]:
    """Load or fetch open-world trash/barter/mutant loot items from stalzone.wiki."""
    path = Path(cache_path)
    if not force_refresh and path.is_file():
        if max_age_sec <= 0 or (time.time() - path.stat().st_mtime) < max_age_sec:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list) and raw:
                    loaded = [
                        it
                        for row in raw
                        if isinstance(row, dict) and (it := _safe_loot_item_from_dict(row)) is not None
                    ]
                    if loaded:
                        return loaded
            except Exception:
                pass

    try:
        resp = requests.get(STALZONE_WIKI_OTHER_URL, timeout=15)
        resp.raise_for_status()
        raw_items = parse_stalzone_wiki_other_html(resp.text)
        loot_items = _wiki_raw_to_loot_items(raw_items)
        if loot_items:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(path, [asdict(it) for it in loot_items])  # type: ignore[arg-type]
            return loot_items
    except Exception:
        pass

    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [
                    it
                    for row in raw
                    if isinstance(row, dict) and (it := _safe_loot_item_from_dict(row)) is not None
                ]
        except Exception:
            pass
    return []


class LootCatalog:
    """In-memory catalog of all STALCRAFT items for loot recognition and valuation."""

    def __init__(self, items: list[LootItemInfo] | None = None) -> None:
        self._lock = threading.Lock()
        self.items: list[LootItemInfo] = list(items or [])
        self.by_id: dict[str, LootItemInfo] = {it.item_id: it for it in self.items}
        self._norm_ru: dict[str, LootItemInfo] = {}
        self._norm_en: dict[str, LootItemInfo] = {}
        self._match_cache: list[tuple[LootItemInfo, tuple[tuple[str, frozenset[str]], ...]]] = []
        self._rebuild_name_maps()

    def _rebuild_name_maps(self) -> None:
        self._norm_ru.clear()
        self._norm_en.clear()
        self._match_cache.clear()
        for it in self.items:
            n_ru = _normalize_name(it.name_ru)
            n_en = _normalize_name(it.name_en)
            if n_ru and n_ru not in self._norm_ru:
                self._norm_ru[n_ru] = it
            if n_en and n_en not in self._norm_en:
                self._norm_en[n_en] = it
            cands: list[tuple[str, frozenset[str]]] = []
            if n_ru:
                cands.append((n_ru, frozenset(n_ru.split())))
            if n_en and n_en != n_ru:
                cands.append((n_en, frozenset(n_en.split())))
            if cands:
                self._match_cache.append((it, tuple(cands)))

    def has_category(self, cat: str) -> bool:
        with self._lock:
            return any(it.category == cat for it in self.items)

    def merge_items(self, extra_items: list[LootItemInfo]) -> int:
        added = 0
        with self._lock:
            for it in extra_items:
                if it.item_id and it.item_id not in self.by_id:
                    self.items.append(it)
                    self.by_id[it.item_id] = it
                    added += 1
            if added:
                self._rebuild_name_maps()
        return added

    def apply_exclusions(self, excluded_ids: set[str]) -> None:
        """Recompute auctionability flags when the active region's excluded IDs change."""
        excl = set(excluded_ids or ())
        with self._lock:
            for it in self.items:
                if it.is_personal or it.category in ("trash", "barter") or it.item_id == "custom_bezoar":
                    it.is_auctionable = False
                elif it.data_path.startswith("wiki:") and it.category != "misc":
                    it.is_auctionable = False
                else:
                    it.is_auctionable = (it.item_id not in KNOWN_NON_AUCTION_IDS) and (it.item_id not in excl)

    @classmethod
    def from_item_catalog(cls, catalog: ItemCatalog) -> "LootCatalog":
        converted = [
            LootItemInfo(
                item_id=it.item_id,
                name_ru=it.name_ru,
                name_en=it.name_en,
                category=it.category,
                category_ru=it.category_ru,
                color=it.color,
                status=it.status,
                data_path="",
                icon_path=it.icon_path,
                is_personal=it.status in UNTRADABLE_STATES,
                is_auctionable=True,
            )
            for it in catalog.all_items
        ]
        return cls(converted)

    @classmethod
    def load(
        cls,
        listing_path: str | Path,
        excluded_ids: set[str] | None = None,
        fallback_catalog: ItemCatalog | None = None,
        wiki_cache_path: str | Path | None = None,
    ) -> "LootCatalog":
        path = Path(listing_path)
        cat: LootCatalog | None = None
        src_listing = path if path.is_file() else resolve_local_asset_path("assets/loot_bundle/listing_ru.json")
        if src_listing is not None and src_listing.is_file():
            try:
                raw = json.loads(src_listing.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    cat = cls(parse_full_listing_entries(raw, excluded_ids=excluded_ids))
            except Exception:
                cat = None
        if cat is None:
            cat = cls.from_item_catalog(fallback_catalog) if fallback_catalog is not None else cls([])

        excl = excluded_ids or set()
        extra_loot = [
            LootItemInfo(
                item_id=it.item_id,
                name_ru=it.name_ru,
                name_en=it.name_en,
                category=it.category,
                category_ru=it.category_ru,
                color=it.color,
                status=it.status,
                data_path="",
                icon_path=it.icon_path,
                is_personal=False,
                is_auctionable=(it.item_id not in excl and it.item_id not in KNOWN_NON_AUCTION_IDS),
            )
            for it in BUILTIN_EXTRA_ITEMS
        ]
        cat.merge_items(extra_loot)

        if wiki_cache_path is not None:
            w_path = Path(wiki_cache_path)
            src_wiki = w_path if w_path.is_file() else resolve_local_asset_path("assets/loot_bundle/stalzone_wiki_loot.json")
            if src_wiki is not None and src_wiki.is_file():
                try:
                    raw_w = json.loads(src_wiki.read_text(encoding="utf-8"))
                    if isinstance(raw_w, list):
                        cat.merge_items(
                            [
                                it
                                for row in raw_w
                                if isinstance(row, dict) and (it := _safe_loot_item_from_dict(row)) is not None
                            ]
                        )
                except Exception:
                    pass
        cat.merge_items(list(BUILTIN_CUSTOM_LOOT))
        return cat

    def icon_paths_map(self) -> dict[str, str]:
        with self._lock:
            return {it.item_id: it.icon_path for it in self.items if it.icon_path}

    def search(self, query: str, limit: int = 80) -> list[LootItemInfo]:
        q = query.strip().lower()
        with self._lock:
            snapshot = list(self.items)
        if not q:
            return snapshot[:limit]

        prefix_hits: list[LootItemInfo] = []
        sub_hits: list[LootItemInfo] = []
        for it in snapshot:
            ru_l = it.name_ru.lower()
            en_l = it.name_en.lower()
            id_l = it.item_id.lower()
            if ru_l.startswith(q) or en_l.startswith(q) or id_l == q:
                prefix_hits.append(it)
            elif q in ru_l or q in en_l or q in id_l:
                sub_hits.append(it)
        return (prefix_hits + sub_hits)[:limit]

    def match_by_name(self, query: str) -> tuple[LootItemInfo | None, float]:
        """Match an item name (e.g. from Vision API) to the closest LootItemInfo."""
        q_raw = query.strip()
        if not q_raw:
            return None, 0.0
        q_norm = _normalize_name(q_raw)
        if not q_norm:
            return None, 0.0

        with self._lock:
            exact = self._norm_ru.get(q_norm) or self._norm_en.get(q_norm)
            if exact is not None:
                return exact, 1.0
            match_snapshot = list(self._match_cache)

        best_item: LootItemInfo | None = None
        best_score = 0.0
        q_tokens = frozenset(q_norm.split())

        for it, cands in match_snapshot:
            score = 0.0
            for cand, c_tokens in cands:
                if q_norm in cand or cand in q_norm:
                    ratio = min(len(q_norm), len(cand)) / max(len(q_norm), len(cand))
                    score = max(score, 0.72 + 0.25 * ratio)
                else:
                    seq = SequenceMatcher(None, q_norm, cand).ratio()
                    tok = len(q_tokens & c_tokens) / max(1, len(q_tokens | c_tokens))
                    score = max(score, 0.65 * seq + 0.35 * tok)
            if score > best_score:
                best_score = score
                best_item = it

        if best_item is None or best_score < 0.45:
            return None, best_score
        return best_item, min(0.99, best_score)


def parse_item_json_metadata(payload: dict) -> tuple[float | None, float | None]:
    """Extract (base_sell_price, weight) from stalcraft-database or stalzone.wiki item JSON."""
    base_price: float | None = None
    weight: float | None = None

    blocks = payload.get("infoBlocks") or payload.get("info_blocks") or []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        for el in block.get("elements", []):
            if not isinstance(el, dict) or el.get("type") != "numeric":
                continue
            name_obj = el.get("name", {})
            key = str(name_obj.get("key") or "")
            ru_name = str(name_obj.get("lines", {}).get("ru") or "").strip().lower()
            val = el.get("value")
            if val is None:
                continue
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue

            if key == "core.tooltip.info.base_price" or ru_name == "базовая цена продажи":
                base_price = num
            elif key == "core.tooltip.info.weight" or ru_name == "вес":
                weight = num

    return base_price, weight


class VendorPriceCache:
    """Persistent disk cache for NPC vendor (Скупщик) base_price, weight, and user overrides."""

    def __init__(self, cache_path: str | Path, user_prices_path: str | Path | None = None) -> None:
        self.path = Path(cache_path)
        self.user_path = Path(user_prices_path) if user_prices_path is not None else self.path.with_name("user_vendor_prices.json")
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._user_prices: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = raw
            except Exception:
                self._data = {}
        if self.user_path.is_file():
            try:
                raw_u = json.loads(self.user_path.read_text(encoding="utf-8"))
                if isinstance(raw_u, dict):
                    loaded_u: dict[str, float] = {}
                    for k, v in raw_u.items():
                        if v is None:
                            continue
                        try:
                            fv = float(v)
                        except (TypeError, ValueError):
                            continue
                        if fv > 0:
                            loaded_u[str(k)] = fv
                    self._user_prices = loaded_u
            except Exception:
                self._user_prices = {}

    def save(self) -> None:
        with self._lock:
            payload = dict(self._data)
        try:
            atomic_write_json(self.path, payload)
        except Exception:
            pass

    def save_user_prices(self) -> None:
        with self._lock:
            payload = dict(self._user_prices)
        try:
            atomic_write_json(self.user_path, payload)
        except Exception:
            pass

    def get_user_price(self, item_id: str) -> float | None:
        with self._lock:
            return self._user_prices.get(item_id)

    def set_user_price(self, item_id: str, price: float | None) -> None:
        if not item_id:
            return
        with self._lock:
            if price is not None and price > 0:
                self._user_prices[item_id] = float(price)
            else:
                self._user_prices.pop(item_id, None)
        self.save_user_prices()

    def get(self, item_id: str, max_age_sec: int = _VENDOR_TTL_SEC) -> tuple[float | None, float | None] | None:
        known = KNOWN_FENCE_PRICES.get(item_id)
        with self._lock:
            u_price = self._user_prices.get(item_id)
            rec = self._data.get(item_id)
        if not isinstance(rec, dict):
            if u_price is not None:
                return (u_price, known[1] if known else None)
            return known
        ts = float(rec.get("ts") or 0.0)
        if max_age_sec > 0 and (time.time() - ts) > max_age_sec:
            if u_price is not None:
                return (u_price, known[1] if known else None)
            return known
        bp = rec.get("base_price")
        wt = rec.get("weight")
        eff_bp = (
            u_price
            if u_price is not None
            else (float(bp) if bp is not None else (known[0] if known else None))
        )
        eff_wt = float(wt) if wt is not None else (known[1] if known else None)
        return (eff_bp, eff_wt)

    def set(self, item_id: str, base_price: float | None, weight: float | None) -> None:
        with self._lock:
            self._data[item_id] = {
                "base_price": base_price,
                "weight": weight,
                "ts": time.time(),
            }

    def fetch_missing(
        self,
        items: list[LootItemInfo],
        stop_event: threading.Event | None = None,
    ) -> dict[str, tuple[float | None, float | None]]:
        """Return {item_id: (base_price, weight)} for all requested items, fetching uncached ones."""
        results: dict[str, tuple[float | None, float | None]] = {}
        missing: list[LootItemInfo] = []
        missing_ids: set[str] = set()

        now_ts = time.time()
        for it in items:
            if it.item_id in results or it.item_id in missing_ids:
                continue
            cached = self.get(it.item_id)
            with self._lock:
                rec = self._data.get(it.item_id)
                rec_fresh = isinstance(rec, dict) and (now_ts - float(rec.get("ts") or 0.0)) < _VENDOR_TTL_SEC
            if rec_fresh or (cached is not None and (it.item_id in KNOWN_FENCE_PRICES or not it.data_path)):
                results[it.item_id] = cached if cached is not None else (None, None)
                continue
            if it.data_path:
                missing.append(it)
                missing_ids.add(it.item_id)
            else:
                results[it.item_id] = cached if cached is not None else (None, None)

        if not missing:
            return results

        thread_local = threading.local()
        sessions: list[requests.Session] = []
        sess_lock = threading.Lock()

        def _get_sess() -> requests.Session:
            s = getattr(thread_local, "session", None)
            if s is None:
                s = requests.Session()
                thread_local.session = s
                with sess_lock:
                    sessions.append(s)
            return s

        def _fetch_one(it: LootItemInfo) -> tuple[str, float | None, float | None, bool]:
            session = _get_sess()
            if it.data_path.startswith("wiki:"):
                wiki_id = it.data_path[5:]
                try:
                    resp = session.get(f"{STALZONE_WIKI_OTHER_URL}/{wiki_id}", timeout=8)
                    if resp.status_code == 200:
                        chunks = _NEXT_F_RE.findall(resp.text)
                        decoded: list[str] = []
                        for ch in chunks:
                            if ch.startswith("error"):
                                continue
                            try:
                                decoded.append(json.loads('"' + ch + '"'))
                            except Exception:
                                continue
                        b = "".join(decoded)
                        key = f'"id":"{wiki_id}","data":'
                        pos = b.find(key)
                        if pos != -1:
                            obj, _ = json.JSONDecoder().raw_decode(b, pos + len(key))
                            if isinstance(obj, dict):
                                bp, wt = parse_item_json_metadata(obj)
                                return it.item_id, bp, wt, True
                        return it.item_id, None, None, True
                    if resp.status_code == 404:
                        return it.item_id, None, None, True
                except Exception:
                    pass
                return it.item_id, None, None, False

            rel = it.data_path if it.data_path.startswith("/") else f"/{it.data_path}"
            saw_404 = False
            for base_url in DB_BASE_URLS:
                if stop_event is not None and stop_event.is_set():
                    return it.item_id, None, None, False
                try:
                    resp = session.get(f"{base_url}{rel}", timeout=6)
                    if resp.status_code == 200:
                        bp, wt = parse_item_json_metadata(resp.json())
                        return it.item_id, bp, wt, True
                    if resp.status_code == 404:
                        saw_404 = True
                except Exception:
                    continue
            return it.item_id, None, None, saw_404

        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="vendor-dl")
        cancelled = False
        try:
            futs = [pool.submit(_fetch_one, it) for it in missing]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    item_id, bp, wt, ok = fut.result()
                except Exception:
                    continue
                if ok:
                    self.set(item_id, bp, wt)
                known = KNOWN_FENCE_PRICES.get(item_id)
                u_price = self.get_user_price(item_id)
                eff_bp = u_price if u_price is not None else (bp if bp is not None else (known[0] if known else None))
                eff_wt = wt if wt is not None else (known[1] if known else None)
                results[item_id] = (eff_bp, eff_wt)
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)
            for s in sessions:
                try:
                    s.close()
                except Exception:
                    pass
            self.save()

        return results
