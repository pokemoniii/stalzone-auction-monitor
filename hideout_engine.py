"""Hideout crafting profitability engine for STALZONE Auction Monitor.

Loads official EXBO-Studio hideout recipes (373+ recipes across Workbench,
Laboratory Table, and Kitchen Table), resolves item metadata against the
local ItemCatalog + raw listing_ru.json, fetches stack-aware live auction
lots and sales history via StalzoneApiClient/DiskCache, and evaluates direct
and recursive (sub-craft) crafting profitability, ROI%, profit per 1k energy,
and 24h demand.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import statistics
import threading
import time
from typing import Callable

import requests

from analyzer import (
    DiskCache,
    _parse_iso_dt,
    atomic_write_json,
    compact_lots,
    compute_sales_24h,
)
from api_client import StalzoneApiClient
from catalog import (
    UNTRADABLE_STATES,
    ItemCatalog,
    resolve_local_asset_path,
)
from ui_helpers import fmt_rub


HIDEOUT_RECIPES_URLS: tuple[str, ...] = (
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru/hideout_recipes.json",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/hideout_recipes.json",
)

BENCH_RU: dict[str, str] = {
    "workbench": "Верстак",
    "laboratory_table": "Лаборатория",
    "kitchen_table": "Кухня",
}

BENCH_FULL_RU: dict[str, str] = {
    "workbench": "Верстак",
    "laboratory_table": "Лабораторный стол",
    "kitchen_table": "Кухонный стол",
}

BENCH_ICONS: dict[str, str] = {
    "workbench": "🔧",
    "laboratory_table": "🧪",
    "kitchen_table": "🍳",
}

BENCH_ORDER: tuple[str, ...] = ("workbench", "laboratory_table", "kitchen_table")

SELL_BASIS_MODES: tuple[tuple[str, str], ...] = (
    ("conservative", "Консервативно (мин.)"),
    ("min_lot", "По мин. лоту"),
    ("median", "По медиане продаж"),
)

BUY_BASIS_MODES: tuple[tuple[str, str], ...] = (
    ("order_book", "По стакану (выкуп)"),
    ("min_lot", "По мин. лоту"),
    ("median", "По медиане продаж"),
)

WATCH_INTERVAL_OPTIONS: tuple[tuple[int, str], ...] = (
    (120, "2 мин"),
    (300, "5 мин"),
    (600, "10 мин"),
)


@dataclass(slots=True)
class HideoutItemMeta:
    item_id: str
    name_ru: str
    name_en: str = ""
    category: str = "misc"
    color: str = "DEFAULT"
    icon_path: str = ""
    tradable: bool = True


@dataclass(slots=True)
class RecipeComponent:
    item_id: str
    amount: int
    name_ru: str
    icon_path: str = ""
    tradable: bool = True
    color: str = "DEFAULT"


@dataclass(slots=True)
class HideoutRecipe:
    recipe_id: str
    bench: str
    bench_ru: str
    category_ru: str
    subcategory_ru: str
    result_id: str
    result_amount: int
    result_name_ru: str
    result_icon_path: str
    result_tradable: bool
    result_color: str
    ingredients: tuple[RecipeComponent, ...]
    energy: float
    perks: dict[str, int]
    perks_text: str
    features: tuple[str, ...] = ()
    search_blob: str = ""


@dataclass(slots=True)
class ItemMarketSnapshot:
    item_id: str
    min_buyout_unit: float | None = None
    median_unit: float | None = None
    active_lots: int = 0
    active_units: int = 0
    sales_24h: int = 0
    sales_72h: int = 0
    # Sorted ascending by unit_price: ((unit_price, lot_amount), ...)
    buyout_lots: tuple[tuple[float, int], ...] = ()
    updated_at: float = 0.0


@dataclass(slots=True)
class IngredientEval:
    item_id: str
    name_ru: str
    icon_path: str
    tradable: bool
    amount: int  # Required amount for the evaluated batch
    unit_price: float | None
    total_cost: float | None
    source: str  # "auction" | "craft" | "manual" | "median" | "missing" | "non_auction"
    source_label: str
    auction_unit: float | None = None
    craft_unit: float | None = None
    active_lots: int = 0
    active_units: int = 0
    sales_24h: int = 0
    insufficient_stock: bool = False


@dataclass(slots=True)
class RecipeEvaluation:
    recipe: HideoutRecipe
    batch: int
    ingredients: tuple[IngredientEval, ...]
    ingredients_cost: float | None
    energy_cost: float
    total_cost: float | None
    sell_unit_gross: float | None
    sell_total_gross: float | None
    sell_total_net: float | None
    profit: float | None
    roi_pct: float | None
    profit_per_1k_energy: float | None
    result_min_lot: float | None
    result_median: float | None
    result_active_lots: int
    result_active_units: int
    result_sales_24h: int
    result_sales_72h: int
    missing_ingredients: int
    has_non_auction_ingredient: bool
    used_subcraft: bool
    verdict_key: str  # "top" | "profitable" | "low_demand" | "loss" | "personal" | "no_data"
    verdict_label: str


@dataclass
class HideoutPrefs:
    favorites: set[str] = field(default_factory=set)
    manual_prices: dict[str, float] = field(default_factory=dict)
    energy_price_per_1k: float = 0.0
    sell_basis: str = "conservative"
    buy_basis: str = "order_book"
    use_recursive_craft: bool = True
    only_tradable: bool = True
    only_profitable: bool = False
    min_sales_24h: int = 0
    watch_interval_sec: int = 300
    watch_favorites_only: bool = False

    def to_dict(self) -> dict:
        return {
            "favorites": sorted(self.favorites),
            "manual_prices": {k: float(v) for k, v in self.manual_prices.items() if v >= 0},
            "energy_price_per_1k": float(self.energy_price_per_1k),
            "sell_basis": self.sell_basis,
            "buy_basis": self.buy_basis,
            "use_recursive_craft": bool(self.use_recursive_craft),
            "only_tradable": bool(self.only_tradable),
            "only_profitable": bool(self.only_profitable),
            "min_sales_24h": max(0, int(self.min_sales_24h)),
            "watch_interval_sec": max(60, int(self.watch_interval_sec)),
            "watch_favorites_only": bool(self.watch_favorites_only),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "HideoutPrefs":
        if not isinstance(raw, dict):
            return cls()
        favs = {str(x).strip() for x in (raw.get("favorites") or []) if str(x).strip()}
        man_raw = raw.get("manual_prices") or {}
        manual: dict[str, float] = {}
        if isinstance(man_raw, dict):
            for k, v in man_raw.items():
                try:
                    fv = float(v)
                    if fv >= 0:
                        manual[str(k)] = fv
                except (TypeError, ValueError):
                    continue
        try:
            e_price = max(0.0, float(raw.get("energy_price_per_1k", 0.0)))
        except (TypeError, ValueError):
            e_price = 0.0
        sell_b = str(raw.get("sell_basis") or "conservative")
        if sell_b not in {m for m, _ in SELL_BASIS_MODES}:
            sell_b = "conservative"
        buy_b = str(raw.get("buy_basis") or "order_book")
        if buy_b not in {m for m, _ in BUY_BASIS_MODES}:
            buy_b = "order_book"
        try:
            min_s = max(0, int(raw.get("min_sales_24h", 0)))
        except (TypeError, ValueError):
            min_s = 0
        try:
            w_int = max(60, int(raw.get("watch_interval_sec", 300)))
        except (TypeError, ValueError):
            w_int = 300
        return cls(
            favorites=favs,
            manual_prices=manual,
            energy_price_per_1k=e_price,
            sell_basis=sell_b,
            buy_basis=buy_b,
            use_recursive_craft=bool(raw.get("use_recursive_craft", True)),
            only_tradable=bool(raw.get("only_tradable", True)),
            only_profitable=bool(raw.get("only_profitable", False)),
            min_sales_24h=min_s,
            watch_interval_sec=w_int,
            watch_favorites_only=bool(raw.get("watch_favorites_only", False)),
        )


def load_hideout_prefs(path: Path) -> HideoutPrefs:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return HideoutPrefs.from_dict(data)
    except Exception:
        pass
    return HideoutPrefs()


def save_hideout_prefs(path: Path, prefs: HideoutPrefs) -> None:
    try:
        atomic_write_json(path, prefs.to_dict())
    except Exception:
        pass


class HideoutCatalog:
    """In-memory index of all STALCRAFT hideout crafting recipes."""

    def __init__(
        self,
        recipes: list[HideoutRecipe] | None = None,
        perks_ru: dict[str, str] | None = None,
        items_meta: dict[str, HideoutItemMeta] | None = None,
    ) -> None:
        self.recipes: list[HideoutRecipe] = list(recipes or [])
        self.perks_ru: dict[str, str] = dict(perks_ru or {})
        self.items_meta: dict[str, HideoutItemMeta] = dict(items_meta or {})
        self.by_id: dict[str, HideoutRecipe] = {r.recipe_id: r for r in self.recipes}
        self.recipes_by_result: dict[str, list[HideoutRecipe]] = {}
        for r in self.recipes:
            self.recipes_by_result.setdefault(r.result_id, []).append(r)

        cats: list[str] = []
        seen_cats: set[str] = set()
        for r in self.recipes:
            if r.category_ru and r.category_ru not in seen_cats:
                seen_cats.add(r.category_ru)
                cats.append(r.category_ru)
        self.categories_ru: list[str] = sorted(cats)

    def collect_tradable_item_ids(
        self,
        recipes: list[HideoutRecipe],
        *,
        include_subcrafts: bool = True,
    ) -> list[str]:
        """Collect unique tradable item IDs (results + ingredients, optionally recursive)."""
        seen_ids: set[str] = set()
        ordered: list[str] = []
        visited_results: set[str] = set()

        def _add_id(iid: str, tradable: bool) -> None:
            if tradable and iid and iid not in seen_ids:
                seen_ids.add(iid)
                ordered.append(iid)

        def _visit_recipe(rec: HideoutRecipe) -> None:
            _add_id(rec.result_id, rec.result_tradable)
            for ing in rec.ingredients:
                _add_id(ing.item_id, ing.tradable)
                if include_subcrafts and ing.item_id not in visited_results:
                    sub_recs = self.recipes_by_result.get(ing.item_id)
                    if sub_recs:
                        visited_results.add(ing.item_id)
                        for sr in sub_recs:
                            _visit_recipe(sr)

        for r in recipes:
            _visit_recipe(r)
        return ordered


def _load_raw_listing_fallback(listing_path: Path | None) -> dict[str, dict]:
    """Load raw listing_ru.json keyed by item_id for non-auction / personal hideout items."""
    out: dict[str, dict] = {}
    if listing_path is None or not listing_path.is_file():
        return out
    try:
        raw = json.loads(listing_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return out
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            data_path = str(entry.get("data") or "")
            if not data_path:
                continue
            iid = data_path.rsplit("/", 1)[-1].replace(".json", "").strip()
            if iid:
                out[iid] = entry
    except Exception:
        pass
    return out


def _resolve_item_meta(
    item_id: str,
    catalog: ItemCatalog,
    raw_listing: dict[str, dict],
) -> HideoutItemMeta:
    info = catalog.by_id.get(item_id)
    if info is not None:
        return HideoutItemMeta(
            item_id=item_id,
            name_ru=info.name_ru,
            name_en=info.name_en,
            category=info.category,
            color=info.color,
            icon_path=info.icon_path,
            tradable=True,
        )
    raw = raw_listing.get(item_id)
    if raw is not None:
        lines = (raw.get("name") or {}).get("lines") or {}
        name_ru = str(lines.get("ru") or lines.get("en") or item_id)
        name_en = str(lines.get("en") or "")
        status_state = str((raw.get("status") or {}).get("state") or "NONE")
        tradable = status_state not in UNTRADABLE_STATES and False  # excluded from auction catalog
        return HideoutItemMeta(
            item_id=item_id,
            name_ru=name_ru,
            name_en=name_en,
            category="misc",
            color=str(raw.get("color") or "DEFAULT"),
            icon_path=str(raw.get("icon") or ""),
            tradable=tradable,
        )
    return HideoutItemMeta(
        item_id=item_id,
        name_ru=item_id,
        tradable=False,
    )


def _download_hideout_recipes(cache_path: Path, timeout: float = 18.0) -> dict | None:
    for url in HIDEOUT_RECIPES_URLS:
        try:
            resp = requests.get(url, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("recipes"), list):
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(cache_path, data)
                    return data
        except Exception:
            continue
    return None


def parse_hideout_recipes_data(
    raw_data: dict,
    catalog: ItemCatalog,
    listing_path: Path | None = None,
) -> HideoutCatalog:
    """Parse raw hideout_recipes.json dict into a structured HideoutCatalog."""
    perks_ru: dict[str, str] = {}
    for perk in raw_data.get("perks") or []:
        if not isinstance(perk, dict):
            continue
        pid = str(perk.get("id") or "").strip()
        lines = (perk.get("name") or {}).get("lines") or {}
        if pid:
            perks_ru[pid] = str(lines.get("ru") or lines.get("en") or pid)

    raw_listing = _load_raw_listing_fallback(listing_path)
    items_meta: dict[str, HideoutItemMeta] = {}

    def _meta(iid: str) -> HideoutItemMeta:
        m = items_meta.get(iid)
        if m is None:
            m = _resolve_item_meta(iid, catalog, raw_listing)
            items_meta[iid] = m
        return m

    recipes: list[HideoutRecipe] = []
    seen_recipe_keys: dict[str, int] = {}

    for raw_rec in raw_data.get("recipes") or []:
        if not isinstance(raw_rec, dict):
            continue
        res_list = raw_rec.get("result") or []
        ing_list = raw_rec.get("ingredients") or []
        if not res_list or not ing_list:
            continue
        res0 = res_list[0]
        res_id = str(res0.get("item") or "").strip()
        try:
            res_amt = max(1, int(res0.get("amount") or 1))
        except (TypeError, ValueError):
            res_amt = 1
        if not res_id:
            continue

        bench = str(raw_rec.get("bench") or "workbench").strip()
        bench_ru = BENCH_RU.get(bench, bench)

        cat_lines = (raw_rec.get("category") or {}).get("lines") or {}
        cat_ru = str(cat_lines.get("ru") or cat_lines.get("en") or "Прочее")
        sub_lines = (raw_rec.get("subcategory") or {}).get("lines") or {}
        sub_ru = str(sub_lines.get("ru") or sub_lines.get("en") or "")

        res_meta = _meta(res_id)
        comps: list[RecipeComponent] = []
        for raw_ing in ing_list:
            if not isinstance(raw_ing, dict):
                continue
            iid = str(raw_ing.get("item") or "").strip()
            if not iid:
                continue
            try:
                amt = max(1, int(raw_ing.get("amount") or 1))
            except (TypeError, ValueError):
                amt = 1
            im = _meta(iid)
            comps.append(
                RecipeComponent(
                    item_id=iid,
                    amount=amt,
                    name_ru=im.name_ru,
                    icon_path=im.icon_path,
                    tradable=im.tradable,
                    color=im.color,
                )
            )
        if not comps:
            continue

        try:
            energy = max(0.0, float(raw_rec.get("energy") or 0.0))
        except (TypeError, ValueError):
            energy = 0.0

        reqs = raw_rec.get("requirements") or {}
        raw_perks = reqs.get("perks") or {}
        perks: dict[str, int] = {}
        perk_parts: list[str] = []
        if isinstance(raw_perks, dict):
            for pk, lvl in raw_perks.items():
                try:
                    ilvl = int(lvl)
                except (TypeError, ValueError):
                    continue
                perks[str(pk)] = ilvl
                perk_parts.append(f"{perks_ru.get(str(pk), str(pk))} ур.{ilvl}")
        perks_text = ", ".join(perk_parts) if perk_parts else "Без требований"
        feats = tuple(str(f) for f in (reqs.get("features") or []) if f)

        base_key = f"{bench}:{res_id}"
        dup_idx = seen_recipe_keys.get(base_key, 0)
        seen_recipe_keys[base_key] = dup_idx + 1
        recipe_id = base_key if dup_idx == 0 else f"{base_key}#{dup_idx + 1}"

        search_parts = [
            res_meta.name_ru.lower(),
            res_meta.name_en.lower(),
            res_id.lower(),
            cat_ru.lower(),
            sub_ru.lower(),
            bench_ru.lower(),
        ]
        for c in comps:
            search_parts.append(c.name_ru.lower())
            search_parts.append(c.item_id.lower())

        recipes.append(
            HideoutRecipe(
                recipe_id=recipe_id,
                bench=bench,
                bench_ru=bench_ru,
                category_ru=cat_ru,
                subcategory_ru=sub_ru,
                result_id=res_id,
                result_amount=res_amt,
                result_name_ru=res_meta.name_ru,
                result_icon_path=res_meta.icon_path,
                result_tradable=res_meta.tradable,
                result_color=res_meta.color,
                ingredients=tuple(comps),
                energy=energy,
                perks=perks,
                perks_text=perks_text,
                features=feats,
                search_blob=" | ".join(p for p in search_parts if p),
            )
        )

    return HideoutCatalog(recipes=recipes, perks_ru=perks_ru, items_meta=items_meta)


def load_hideout_catalog(
    data_dir: Path,
    catalog: ItemCatalog,
    *,
    force_download: bool = False,
) -> HideoutCatalog:
    """Load HideoutCatalog from data/hideout_recipes.json, bundled assets, or GitHub."""
    cache_path = data_dir / "hideout_recipes.json"
    listing_path = data_dir / "listing_ru.json"
    raw_data: dict | None = None

    if force_download:
        raw_data = _download_hideout_recipes(cache_path)

    if raw_data is None and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("recipes"), list):
                raw_data = loaded
        except Exception:
            raw_data = None

    if raw_data is None:
        bundled = resolve_local_asset_path("assets/hideout_recipes.json")
        if bundled is not None and bundled.is_file():
            try:
                loaded = json.loads(bundled.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("recipes"), list):
                    raw_data = loaded
            except Exception:
                raw_data = None

    if raw_data is None:
        raw_data = _download_hideout_recipes(cache_path)

    if raw_data is None:
        return HideoutCatalog()

    return parse_hideout_recipes_data(raw_data, catalog, listing_path=listing_path)


def build_item_snapshot(
    item_id: str,
    hist: list[dict],
    lots_list: list[dict],
    *,
    now_utc: datetime | None = None,
) -> ItemMarketSnapshot:
    """Summarize active buyout lots and recent sales history into an ItemMarketSnapshot."""
    now = now_utc or datetime.now(timezone.utc)
    cutoff_72h = now - timedelta(hours=72)

    # 1. Active buyout lots -> sorted (unit_price, amount)
    buyout_pairs: list[tuple[float, int]] = []
    active_units = 0
    from analyzer import _clean_anomalies, format_remaining_time

    for lt in lots_list or ():
        if not isinstance(lt, dict):
            continue
        end_t = lt.get("endTime", "")
        if end_t and format_remaining_time(end_t, now_utc=now) == "истёк":
            continue
        bp = lt.get("buyoutPrice") or lt.get("buyout") or 0
        try:
            bp_f = float(bp)
        except (TypeError, ValueError):
            continue
        if bp_f <= 0:
            continue
        try:
            amt = max(1, int(lt.get("amount") or 1))
        except (TypeError, ValueError):
            amt = 1
        unit_p = bp_f / amt
        buyout_pairs.append((unit_p, amt))
        active_units += amt

    buyout_pairs.sort(key=lambda pair: pair[0])
    min_buyout = buyout_pairs[0][0] if buyout_pairs else None

    # 2. Historical sales -> median unit price + 24h / 72h sales count
    sales_24h = int(compute_sales_24h(hist, now_utc=now)[0]) if hist else 0
    recent_unit_prices: list[float] = []
    all_unit_prices: list[float] = []
    sales_72h = 0

    for rec in hist or ():
        if not isinstance(rec, dict):
            continue
        try:
            price = float(rec.get("price") or 0)
            amt = max(1, int(rec.get("amount") or 1))
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        unit_p = price / amt
        all_unit_prices.append(unit_p)
        dt = _parse_iso_dt(rec.get("time"))
        if dt is not None and dt >= cutoff_72h:
            sales_72h += 1
            recent_unit_prices.append(unit_p)

    median_src = recent_unit_prices if len(recent_unit_prices) >= 3 else all_unit_prices[:40]
    if len(median_src) >= 5:
        median_src = _clean_anomalies(median_src)
    median_unit = float(statistics.median(median_src)) if median_src else None

    return ItemMarketSnapshot(
        item_id=item_id,
        min_buyout_unit=min_buyout,
        median_unit=median_unit,
        active_lots=len(buyout_pairs),
        active_units=active_units,
        sales_24h=sales_24h,
        sales_72h=sales_72h,
        buyout_lots=tuple(buyout_pairs),
        updated_at=time.time(),
    )


def compute_order_book_fill(
    buyout_lots: tuple[tuple[float, int], ...],
    qty: int,
) -> tuple[float | None, int, bool]:
    """Compute weighted average unit price to buy `qty` units from active buyout lots.

    Returns (avg_unit_price, filled_units, insufficient_stock).
    If active stock is smaller than `qty` (but > 0), extrapolates the remaining
    quantity at the last available lot price and marks insufficient_stock=True.
    """
    need = max(1, int(qty))
    if not buyout_lots:
        return None, 0, True

    remaining = need
    total_spent = 0.0
    filled = 0
    last_unit = buyout_lots[0][0]

    for unit_p, amt in buyout_lots:
        take = min(remaining, amt)
        total_spent += unit_p * take
        filled += take
        remaining -= take
        last_unit = unit_p
        if remaining <= 0:
            break

    if remaining > 0:
        total_spent += last_unit * remaining
        return total_spent / need, filled, True

    return total_spent / need, filled, False


def fetch_hideout_market_data(
    item_ids: list[str],
    api: StalzoneApiClient,
    cache: DiskCache,
    monitor: object | None,
    *,
    mode: str,
    region: str,
    stop_event: threading.Event | None = None,
    force_refresh: bool = False,
    lots_ttl_sec: float = 90.0,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, ItemMarketSnapshot]:
    """Fetch live lots + sales history for a set of hideout item IDs."""
    unique_ids: list[str] = []
    seen: set[str] = set()
    for iid in item_ids:
        if iid and iid not in seen:
            seen.add(iid)
            unique_ids.append(iid)

    snapshots: dict[str, ItemMarketSnapshot] = {}
    to_fetch: list[str] = []

    for iid in unique_ids:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        cached_lots = (
            monitor.get_cached_lots(mode, region, iid)
            if monitor is not None and hasattr(monitor, "get_cached_lots")
            else None
        )
        lots_list: list[dict] | None = None
        if not force_refresh and cached_lots is not None and (time.time() - cached_lots[0]) < lots_ttl_sec:
            lots_list = cached_lots[2]
        if hist is not None and lots_list is not None:
            snapshots[iid] = build_item_snapshot(iid, hist, lots_list)
        else:
            to_fetch.append(iid)

    total_steps = max(1, len(to_fetch))
    done_steps = 0

    def _fetch_one(iid: str) -> tuple[str, ItemMarketSnapshot]:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        if hist is None:
            if stop_event is not None and stop_event.is_set():
                return iid, ItemMarketSnapshot(item_id=iid)
            try:
                resp = api.get_history(region, iid, limit=200, stop_event=stop_event)
                prices = resp.get("prices", []) if isinstance(resp, dict) else []
                hist = [p for p in prices if isinstance(p, dict)]
                cache.set_history(iid, hist, mode=mode, region=region)
            except Exception:
                hist = cache.get_history_any_age(iid, mode=mode, region=region) or []

        lots_list: list[dict] = []
        cached_lots = (
            monitor.get_cached_lots(mode, region, iid)
            if monitor is not None and hasattr(monitor, "get_cached_lots")
            else None
        )
        if not force_refresh and cached_lots is not None and (time.time() - cached_lots[0]) < lots_ttl_sec:
            lots_list = cached_lots[2]
        else:
            if stop_event is not None and stop_event.is_set():
                return iid, build_item_snapshot(iid, hist, [])
            try:
                all_raw: list[dict] = []
                total_lots = 0
                # Up to 3 pages (600 lots) is plenty for stackable crafting materials
                for page in range(3):
                    if stop_event is not None and stop_event.is_set():
                        break
                    resp = api.get_lots(
                        region,
                        iid,
                        limit=200,
                        offset=page * 200,
                        stop_event=stop_event,
                    )
                    if not isinstance(resp, dict):
                        break
                    raw_lots = [lt for lt in (resp.get("lots") or []) if isinstance(lt, dict)]
                    total_lots = int(resp.get("total") or len(raw_lots))
                    all_raw.extend(raw_lots)
                    if len(raw_lots) < 200 or len(all_raw) >= total_lots:
                        break
                lots_list = compact_lots(all_raw)
                if monitor is not None and hasattr(monitor, "set_cached_lots"):
                    monitor.set_cached_lots(mode, region, iid, total_lots, lots_list)
            except Exception:
                lots_list = cached_lots[2] if cached_lots is not None else []

        return iid, build_item_snapshot(iid, hist, lots_list)

    if to_fetch:
        pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="hideout-auc")
        cancelled = False
        try:
            futs = [pool.submit(_fetch_one, iid) for iid in to_fetch]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    iid, snap = fut.result()
                    snapshots[iid] = snap
                except Exception:
                    pass
                done_steps += 1
                if progress_cb is not None:
                    progress_cb(done_steps, total_steps)
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)
    elif progress_cb is not None:
        progress_cb(1, 1)

    return snapshots


def _pick_auction_buy_unit(
    snap: ItemMarketSnapshot | None,
    qty: int,
    buy_basis: str,
) -> tuple[float | None, str, str, bool]:
    """Return (unit_price, source, source_label, insufficient_stock) for buying `qty` units."""
    if snap is None:
        return None, "missing", "Нет данных", True

    if buy_basis == "median":
        if snap.median_unit is not None and snap.median_unit > 0:
            return snap.median_unit, "median", "Медиана", False
        if snap.min_buyout_unit is not None and snap.min_buyout_unit > 0:
            return snap.min_buyout_unit, "auction", "Мин. лот", snap.active_units < qty
        return None, "missing", "Нет цены", True

    if buy_basis == "min_lot":
        if snap.min_buyout_unit is not None and snap.min_buyout_unit > 0:
            return snap.min_buyout_unit, "auction", "Аукцион", snap.active_units < qty
        if snap.median_unit is not None and snap.median_unit > 0:
            return snap.median_unit, "median", "Медиана", True
        return None, "missing", "Нет цены", True

    # Default: "order_book" (stack-aware weighted fill cost)
    fill_unit, _filled, insuff = compute_order_book_fill(snap.buyout_lots, qty)
    if fill_unit is not None and fill_unit > 0:
        label = "Аукцион (мало)" if insuff else "Аукцион"
        return fill_unit, "auction", label, insuff
    if snap.median_unit is not None and snap.median_unit > 0:
        return snap.median_unit, "median", "Медиана", True
    return None, "missing", "Нет цены", True


def _pick_sell_unit(
    snap: ItemMarketSnapshot | None,
    sell_basis: str,
) -> float | None:
    if snap is None:
        return None
    min_p = snap.min_buyout_unit if (snap.min_buyout_unit and snap.min_buyout_unit > 0) else None
    med_p = snap.median_unit if (snap.median_unit and snap.median_unit > 0) else None

    if sell_basis == "min_lot":
        return min_p if min_p is not None else med_p
    if sell_basis == "median":
        return med_p if med_p is not None else min_p
    # "conservative": min of active min_lot and recent median when both exist
    if min_p is not None and med_p is not None:
        return min(min_p, med_p)
    return min_p if min_p is not None else med_p


def evaluate_all_recipes(
    hideout_catalog: HideoutCatalog,
    snapshots: dict[str, ItemMarketSnapshot],
    *,
    commission_pct: float = 5.0,
    energy_price_per_1k: float = 0.0,
    sell_basis: str = "conservative",
    buy_basis: str = "order_book",
    use_recursive_craft: bool = True,
    manual_prices: dict[str, float] | None = None,
    batch: int = 1,
) -> dict[str, RecipeEvaluation]:
    """Evaluate craft profitability for every recipe in HideoutCatalog."""
    batch_n = max(1, int(batch))
    comm_mult = max(0.0, 1.0 - float(commission_pct) / 100.0)
    e_rate = max(0.0, float(energy_price_per_1k)) / 1000.0
    man = manual_prices or {}

    # Iterative fixed-point relaxation over all recipes (exact and order-independent even with cycles).
    # Maps item_id -> (best_craft_unit_cost, craft_unit_energy).
    best_craft: dict[str, tuple[float, float]] = {}
    if use_recursive_craft:
        for _pass in range(12):
            changed = False
            for sr in hideout_catalog.recipes:
                if sr.result_amount <= 0:
                    continue
                sub_cost = sr.energy * e_rate
                sub_energy = float(sr.energy)
                ok = True
                for ing in sr.ingredients:
                    if ing.item_id in man:
                        u, ue = float(man[ing.item_id]), 0.0
                    else:
                        auc_u: float | None = None
                        if ing.tradable:
                            auc_u, _src, _lbl, _ins = _pick_auction_buy_unit(
                                snapshots.get(ing.item_id),
                                ing.amount * batch_n,
                                buy_basis,
                            )
                        craft_pair = best_craft.get(ing.item_id)
                        if auc_u is not None and craft_pair is not None:
                            if craft_pair[0] < auc_u * 0.995:
                                u, ue = craft_pair
                            else:
                                u, ue = auc_u, 0.0
                        elif auc_u is not None:
                            u, ue = auc_u, 0.0
                        elif craft_pair is not None:
                            u, ue = craft_pair
                        else:
                            ok = False
                            break
                    sub_cost += u * ing.amount
                    sub_energy += ue * ing.amount
                if ok:
                    unit_c = sub_cost / sr.result_amount
                    unit_e = sub_energy / sr.result_amount
                    prev = best_craft.get(sr.result_id)
                    if prev is None or unit_c + 1e-6 < prev[0]:
                        best_craft[sr.result_id] = (unit_c, unit_e)
                        changed = True
            if not changed:
                break

    results: dict[str, RecipeEvaluation] = {}

    for rec in hideout_catalog.recipes:
        ing_evals: list[IngredientEval] = []
        ing_cost_sum = 0.0
        subcraft_energy_sum = 0.0
        missing_ing = 0
        has_non_auc = False
        used_subcraft = False

        for comp in rec.ingredients:
            req_qty = comp.amount * batch_n
            snap = snapshots.get(comp.item_id)
            active_lots = snap.active_lots if snap else 0
            active_units = snap.active_units if snap else 0
            sales_24h = snap.sales_24h if snap else 0

            if comp.item_id in man:
                unit_p = float(man[comp.item_id])
                ing_evals.append(
                    IngredientEval(
                        item_id=comp.item_id,
                        name_ru=comp.name_ru,
                        icon_path=comp.icon_path,
                        tradable=comp.tradable,
                        amount=req_qty,
                        unit_price=unit_p,
                        total_cost=unit_p * req_qty,
                        source="manual",
                        source_label="Своя цена",
                        active_lots=active_lots,
                        active_units=active_units,
                        sales_24h=sales_24h,
                    )
                )
                ing_cost_sum += unit_p * req_qty
                continue

            if not comp.tradable:
                has_non_auc = True
                craft_pair = best_craft.get(comp.item_id) if use_recursive_craft else None
                if craft_pair is not None:
                    craft_u, craft_ue = craft_pair
                    used_subcraft = True
                    ing_evals.append(
                        IngredientEval(
                            item_id=comp.item_id,
                            name_ru=comp.name_ru,
                            icon_path=comp.icon_path,
                            tradable=False,
                            amount=req_qty,
                            unit_price=craft_u,
                            total_cost=craft_u * req_qty,
                            source="craft",
                            source_label="Крафт заготовки",
                            craft_unit=craft_u,
                            active_lots=0,
                            active_units=0,
                            sales_24h=0,
                        )
                    )
                    ing_cost_sum += craft_u * req_qty
                    subcraft_energy_sum += craft_ue * req_qty
                else:
                    missing_ing += 1
                    ing_evals.append(
                        IngredientEval(
                            item_id=comp.item_id,
                            name_ru=comp.name_ru,
                            icon_path=comp.icon_path,
                            tradable=False,
                            amount=req_qty,
                            unit_price=None,
                            total_cost=None,
                            source="non_auction",
                            source_label="Не на ауке",
                            active_lots=0,
                            active_units=0,
                            sales_24h=0,
                        )
                    )
                continue

            auc_u, auc_src, auc_lbl, insuff = _pick_auction_buy_unit(snap, req_qty, buy_basis)
            craft_pair = best_craft.get(comp.item_id) if use_recursive_craft else None
            craft_u = craft_pair[0] if craft_pair is not None else None

            if craft_pair is not None and (auc_u is None or craft_pair[0] < auc_u * 0.995):
                craft_u, craft_ue = craft_pair
                used_subcraft = True
                ing_evals.append(
                    IngredientEval(
                        item_id=comp.item_id,
                        name_ru=comp.name_ru,
                        icon_path=comp.icon_path,
                        tradable=True,
                        amount=req_qty,
                        unit_price=craft_u,
                        total_cost=craft_u * req_qty,
                        source="craft",
                        source_label="Скрафтить дешевле",
                        auction_unit=auc_u,
                        craft_unit=craft_u,
                        active_lots=active_lots,
                        active_units=active_units,
                        sales_24h=sales_24h,
                        insufficient_stock=False,
                    )
                )
                ing_cost_sum += craft_u * req_qty
                subcraft_energy_sum += craft_ue * req_qty
            elif auc_u is not None:
                ing_evals.append(
                    IngredientEval(
                        item_id=comp.item_id,
                        name_ru=comp.name_ru,
                        icon_path=comp.icon_path,
                        tradable=True,
                        amount=req_qty,
                        unit_price=auc_u,
                        total_cost=auc_u * req_qty,
                        source=auc_src,
                        source_label=auc_lbl,
                        auction_unit=auc_u,
                        craft_unit=craft_u,
                        active_lots=active_lots,
                        active_units=active_units,
                        sales_24h=sales_24h,
                        insufficient_stock=insuff,
                    )
                )
                ing_cost_sum += auc_u * req_qty
            else:
                missing_ing += 1
                ing_evals.append(
                    IngredientEval(
                        item_id=comp.item_id,
                        name_ru=comp.name_ru,
                        icon_path=comp.icon_path,
                        tradable=True,
                        amount=req_qty,
                        unit_price=None,
                        total_cost=None,
                        source="missing",
                        source_label="Нет данных",
                        active_lots=active_lots,
                        active_units=active_units,
                        sales_24h=sales_24h,
                        insufficient_stock=True,
                    )
                )

        energy_cost = rec.energy * batch_n * e_rate
        ingredients_cost: float | None = ing_cost_sum if missing_ing == 0 else None
        total_cost: float | None = (ingredients_cost + energy_cost) if ingredients_cost is not None else None

        res_snap = snapshots.get(rec.result_id)
        res_min_lot = res_snap.min_buyout_unit if res_snap else None
        res_median = res_snap.median_unit if res_snap else None
        res_active_lots = res_snap.active_lots if res_snap else 0
        res_active_units = res_snap.active_units if res_snap else 0
        res_sales_24h = res_snap.sales_24h if res_snap else 0
        res_sales_72h = res_snap.sales_72h if res_snap else 0

        sell_unit_gross: float | None = None
        if rec.result_tradable:
            sell_unit_gross = _pick_sell_unit(res_snap, sell_basis)

        out_qty = rec.result_amount * batch_n
        sell_total_gross = (sell_unit_gross * out_qty) if sell_unit_gross is not None else None
        sell_total_net = (sell_total_gross * comm_mult) if sell_total_gross is not None else None

        profit: float | None = None
        roi_pct: float | None = None
        profit_per_1k_e: float | None = None

        if sell_total_net is not None and total_cost is not None:
            profit = sell_total_net - total_cost
            if total_cost > 0:
                roi_pct = (profit / total_cost) * 100.0
            total_energy = rec.energy * batch_n + subcraft_energy_sum
            if total_energy > 0:
                profit_per_1k_e = profit / (total_energy / 1000.0)

        # Verdict classification
        if not rec.result_tradable:
            verdict_key = "personal"
            verdict_label = "🔒 Персональный"
        elif profit is None:
            verdict_key = "no_data"
            verdict_label = "⏳ Нет цен"
        elif profit <= 0:
            verdict_key = "loss"
            verdict_label = "❌ В минус"
        elif res_sales_24h == 0 and res_sales_72h < 2:
            verdict_key = "low_demand"
            verdict_label = "⚠ Слабый спрос"
        elif (roi_pct is not None and roi_pct >= 15.0) and res_sales_24h >= 3:
            verdict_key = "top"
            verdict_label = "🔥 Топ крафт"
        else:
            verdict_key = "profitable"
            verdict_label = "✅ Выгодно"

        results[rec.recipe_id] = RecipeEvaluation(
            recipe=rec,
            batch=batch_n,
            ingredients=tuple(ing_evals),
            ingredients_cost=ingredients_cost,
            energy_cost=energy_cost,
            total_cost=total_cost,
            sell_unit_gross=sell_unit_gross,
            sell_total_gross=sell_total_gross,
            sell_total_net=sell_total_net,
            profit=profit,
            roi_pct=roi_pct,
            profit_per_1k_energy=profit_per_1k_e,
            result_min_lot=res_min_lot,
            result_median=res_median,
            result_active_lots=res_active_lots,
            result_active_units=res_active_units,
            result_sales_24h=res_sales_24h,
            result_sales_72h=res_sales_72h,
            missing_ingredients=missing_ing,
            has_non_auction_ingredient=has_non_auc,
            used_subcraft=used_subcraft,
            verdict_key=verdict_key,
            verdict_label=verdict_label,
        )

    return results


def format_shopping_list(ev: RecipeEvaluation) -> str:
    """Format a ready-to-use Russian shopping & craft summary for clipboard."""
    rec = ev.recipe
    out_qty = rec.result_amount * ev.batch
    lines: list[str] = [
        f"🛠 Крафт: {rec.result_name_ru} ×{out_qty} ({rec.bench_ru}, партия ×{ev.batch})",
        f"⚡ Энергия: {int(round(rec.energy * ev.batch))} ({rec.perks_text})",
        "",
        "📦 Ингредиенты:",
    ]
    for ing in ev.ingredients:
        if ing.unit_price is not None and ing.total_cost is not None:
            lines.append(
                f"• {ing.name_ru} ×{ing.amount} — {fmt_rub(ing.unit_price)} ₽/шт "
                f"= {fmt_rub(ing.total_cost)} ₽ [{ing.source_label}]"
            )
        else:
            lines.append(f"• {ing.name_ru} ×{ing.amount} — нет цены [{ing.source_label}]")

    lines.append("")
    if ev.total_cost is not None:
        lines.append(f"💸 Себестоимость: {fmt_rub(ev.total_cost)} ₽")
    if ev.sell_total_net is not None:
        lines.append(f"💰 Продажа (чист.): {fmt_rub(ev.sell_total_net)} ₽")
    if ev.profit is not None:
        sign = "+" if ev.profit >= 0 else ""
        roi_s = f" ({ev.roi_pct:+.1f}%)" if ev.roi_pct is not None else ""
        lines.append(f"📈 Прибыль: {sign}{fmt_rub(ev.profit)} ₽{roi_s}")
    return "\n".join(lines)
