"""Buyout calculator & chat price-list engine for STALZONE Auction Monitor.

Provides:
- Stack-aware optimal auction price estimation (filters tiny bait undercuts while
  respecting cheap wholesale stacks and historical sales median).
- Two margin modes: raw discount from auction price ("from_auction") and guaranteed
  net ROI above auction commission ("net_profit").
- Floor rounding helpers so buyers never lose margin due to rounding up.
- Persistent saved buyout lists / presets (JSON with atomic writes).
- Multi-line bulk text parser (e.g. "Аммиак 200", "Кисель искл +15").
- Chat spam message & PM deal offer formatters.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Callable
import uuid

from analyzer import (
    QUALITY_NAMES,
    DiskCache,
    _parse_iso_dt,
    _tier_key,
    atomic_write_json,
    compact_lots,
    compute_market_stats,
    compute_sales_24h,
    format_remaining_time,
)
from api_client import StalzoneApiClient
from catalog import (
    DEEP_QLT_SCAN_IDS,
    ItemCatalog,
    ItemInfo,
)
from ui_helpers import fmt_rub


STACKABLE_CATEGORIES = frozenset({"misc", "bullet", "grenade", "supply"})
UPGRADABLE_CATEGORIES = frozenset({"artefact", "armor", "weapon"})
QUALITY_CATEGORIES = frozenset({"artefact"})

DISCOUNT_MODE_FROM_AUCTION = "from_auction"
DISCOUNT_MODE_NET_PROFIT = "net_profit"

ROUNDING_MODES: list[tuple[str, str]] = [
    ("auto", "Авто (вниз)"),
    ("none", "Точно (до 1 ₽)"),
    ("100", "До 100 ₽"),
    ("500", "До 500 ₽"),
    ("1000", "До 1к ₽"),
    ("5000", "До 5к ₽"),
    ("10000", "До 10к ₽"),
]

_QLT_SHORT_CHAT: dict[int, str] = {
    0: "Обычн.",
    1: "Необычн.",
    2: "Особый",
    3: "Редк.",
    4: "Искл.",
    5: "Лег.",
}

# Keywords for parsing Russian quality tokens in bulk text input.
_QLT_PARSE_TOKENS: list[tuple[str, int]] = [
    ("легендарный", 5),
    ("легендарн", 5),
    ("легенда", 5),
    ("лег", 5),
    ("исключительный", 4),
    ("исключительн", 4),
    ("искл", 4),
    ("редкий", 3),
    ("редк", 3),
    ("особый", 2),
    ("особ", 2),
    ("необычный", 1),
    ("необычн", 1),
    ("необ", 1),
    ("обычный", 0),
    ("обычн", 0),
]


def item_supports_quality(item_id: str, category: str) -> bool:
    return category in QUALITY_CATEGORIES or item_id in DEEP_QLT_SCAN_IDS


def item_supports_upgrade(category: str) -> bool:
    return category in UPGRADABLE_CATEGORIES


def floor_round_price(price: float, rounding_mode: str = "auto") -> float:
    """Round a buyout price DOWN so the buyer never overpays due to rounding."""
    if price <= 0:
        return 0.0
    if rounding_mode == "none":
        return float(math.floor(price))

    if rounding_mode == "auto":
        if price < 1_000:
            step = 10
        elif price < 10_000:
            step = 100
        elif price < 100_000:
            step = 500
        elif price < 1_000_000:
            step = 5_000
        else:
            step = 10_000
    else:
        try:
            step = max(1, int(rounding_mode))
        except (TypeError, ValueError):
            step = 1

    if price < step:
        return float(math.floor(price))
    return float(math.floor(price / step) * step)


def format_chat_price(value: float, compact: bool = True) -> str:
    """Format a price for STALCRAFT trade chat (e.g. 850к, 1.25кк, 14.5к)."""
    v = max(0.0, float(value))
    if not compact:
        return fmt_rub(v)
    if v >= 1_000_000:
        m = v / 1_000_000.0
        if abs(m - round(m)) < 0.005:
            return f"{int(round(m))}кк"
        if abs(m * 10 - round(m * 10)) < 0.05:
            return f"{m:.1f}кк"
        return f"{m:.2f}кк"
    if v >= 1_000:
        k = v / 1_000.0
        if abs(k - round(k)) < 0.02:
            return f"{int(round(k))}к"
        return f"{k:.1f}к"
    return str(int(round(v)))


@dataclass
class BuyoutItem:
    entry_id: str
    item_id: str
    name_ru: str
    category: str
    category_ru: str
    color: str = "DEFAULT"
    amount: int = 1
    qlt: int = 0
    ptn: int = 0
    discount_override_pct: float | None = None
    manual_ref_unit: float | None = None
    # Computed runtime fields (not persisted to disk)
    is_stackable: bool = False
    min_lot_unit: float | None = None
    min_lot_amount: int = 0
    optimal_sell_unit: float | None = None
    median_sell_unit: float | None = None
    ref_source: str = ""
    stack_note: str = ""
    active_lots_count: int = 0
    active_units_total: int = 0
    sales_24h: int = 0
    sales_72h: int = 0
    effective_discount_pct: float = 15.0
    buy_unit: float | None = None
    buy_total: float | None = None
    sell_gross_total: float | None = None
    sell_net_unit: float | None = None
    sell_net_total: float | None = None
    profit_unit: float | None = None
    profit_total: float | None = None
    roi_pct: float | None = None
    warning: str = ""
    price_loading: bool = False

    def to_persist_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "item_id": self.item_id,
            "name_ru": self.name_ru,
            "category": self.category,
            "category_ru": self.category_ru,
            "color": self.color,
            "amount": max(1, int(self.amount)),
            "qlt": int(self.qlt),
            "ptn": int(self.ptn),
            "discount_override_pct": self.discount_override_pct,
            "manual_ref_unit": self.manual_ref_unit,
        }

    @classmethod
    def from_persist_dict(cls, raw: dict, catalog: ItemCatalog | None = None) -> "BuyoutItem":
        iid = str(raw.get("item_id") or "").strip()
        info = catalog.by_id.get(iid) if (catalog is not None and iid) else None
        name_ru = info.name_ru if info is not None else str(raw.get("name_ru") or iid)
        category = info.category if info is not None else str(raw.get("category") or "other")
        category_ru = info.category_ru if info is not None else str(raw.get("category_ru") or "Прочее")
        color = info.color if info is not None else str(raw.get("color") or "DEFAULT")
        try:
            amount = max(1, int(raw.get("amount") or 1))
        except (TypeError, ValueError):
            amount = 1
        try:
            qlt = max(0, min(5, int(raw.get("qlt") or 0)))
        except (TypeError, ValueError):
            qlt = 0
        try:
            ptn = max(0, min(15, int(raw.get("ptn") or 0)))
        except (TypeError, ValueError):
            ptn = 0
        disc_ov = raw.get("discount_override_pct")
        if disc_ov is not None:
            try:
                disc_ov = max(0.0, min(80.0, float(disc_ov)))
            except (TypeError, ValueError):
                disc_ov = None
        man_ref = raw.get("manual_ref_unit")
        if man_ref is not None:
            try:
                man_ref = float(man_ref)
                if man_ref <= 0:
                    man_ref = None
            except (TypeError, ValueError):
                man_ref = None
        eid = str(raw.get("entry_id") or "").strip() or uuid.uuid4().hex[:10]
        return cls(
            entry_id=eid,
            item_id=iid,
            name_ru=name_ru,
            category=category,
            category_ru=category_ru,
            color=color,
            amount=amount,
            qlt=qlt,
            ptn=ptn,
            discount_override_pct=disc_ov,
            manual_ref_unit=man_ref,
            is_stackable=(category in STACKABLE_CATEGORIES or amount > 1),
        )


@dataclass
class BuyoutList:
    list_id: str
    name: str
    discount_pct: float = 15.0
    discount_mode: str = DISCOUNT_MODE_FROM_AUCTION
    rounding_mode: str = "auto"
    chat_prefix: str = "Скупаю:"
    chat_suffix: str = "в ЛС"
    chat_compact: bool = True
    items: list[BuyoutItem] = field(default_factory=list)

    def to_persist_dict(self) -> dict:
        return {
            "list_id": self.list_id,
            "name": self.name,
            "discount_pct": float(self.discount_pct),
            "discount_mode": self.discount_mode,
            "rounding_mode": self.rounding_mode,
            "chat_prefix": self.chat_prefix,
            "chat_suffix": self.chat_suffix,
            "chat_compact": bool(self.chat_compact),
            "items": [it.to_persist_dict() for it in self.items],
        }

    @classmethod
    def from_persist_dict(cls, raw: dict, catalog: ItemCatalog | None = None) -> "BuyoutList":
        lid = str(raw.get("list_id") or "").strip() or uuid.uuid4().hex[:10]
        name = str(raw.get("name") or "Список скупки").strip() or "Список скупки"
        try:
            disc = max(0.0, min(80.0, float(raw.get("discount_pct", 15.0))))
        except (TypeError, ValueError):
            disc = 15.0
        dmode = str(raw.get("discount_mode") or DISCOUNT_MODE_FROM_AUCTION)
        if dmode not in (DISCOUNT_MODE_FROM_AUCTION, DISCOUNT_MODE_NET_PROFIT):
            dmode = DISCOUNT_MODE_FROM_AUCTION
        rmode = str(raw.get("rounding_mode") or "auto")
        valid_rmodes = {m for m, _ in ROUNDING_MODES}
        if rmode not in valid_rmodes:
            rmode = "auto"
        items_raw = raw.get("items")
        items: list[BuyoutItem] = []
        if isinstance(items_raw, list):
            for it_raw in items_raw:
                if isinstance(it_raw, dict) and it_raw.get("item_id"):
                    items.append(BuyoutItem.from_persist_dict(it_raw, catalog=catalog))
        return cls(
            list_id=lid,
            name=name,
            discount_pct=disc,
            discount_mode=dmode,
            rounding_mode=rmode,
            chat_prefix=str(raw.get("chat_prefix", "Скупаю:")),
            chat_suffix=str(raw.get("chat_suffix", "в ЛС")),
            chat_compact=bool(raw.get("chat_compact", True)),
            items=items,
        )


@dataclass(slots=True)
class BuyoutSummary:
    total_positions: int
    priced_positions: int
    unpriced_positions: int
    total_units: int
    total_buy_cost: float
    total_sell_gross: float
    total_sell_net: float
    total_commission: float
    total_profit: float
    total_roi_pct: float


@dataclass(slots=True)
class StackPriceAnalysis:
    is_stackable: bool
    min_lot_unit: float | None
    min_lot_amount: int
    optimal_sell_unit: float | None
    median_sell_unit: float | None
    ref_source: str
    stack_note: str
    active_lots_count: int
    active_units_total: int
    sales_24h: int
    sales_72h: int


def make_default_buyout_lists() -> list[BuyoutList]:
    """Create the two initial workspaces: fast trade deal calculator & persistent chat price-list."""
    return [
        BuyoutList(
            list_id="deal_default",
            name="🤝 Быстрая сделка",
            discount_pct=15.0,
            discount_mode=DISCOUNT_MODE_FROM_AUCTION,
            rounding_mode="auto",
            chat_prefix="Скупаю:",
            chat_suffix="в ЛС",
            chat_compact=True,
            items=[],
        ),
        BuyoutList(
            list_id="chat_default",
            name="📢 Прайс в чат",
            discount_pct=15.0,
            discount_mode=DISCOUNT_MODE_FROM_AUCTION,
            rounding_mode="auto",
            chat_prefix="Скупаю:",
            chat_suffix="в ЛС",
            chat_compact=True,
            items=[],
        ),
    ]


def load_buyout_lists(path: str | Path, catalog: ItemCatalog | None = None) -> list[BuyoutList]:
    p = Path(path)
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("lists"), list):
                parsed = [
                    BuyoutList.from_persist_dict(item, catalog=catalog)
                    for item in raw["lists"]
                    if isinstance(item, dict)
                ]
                if parsed:
                    return parsed
        except Exception:
            pass
    return make_default_buyout_lists()


def save_buyout_lists(path: str | Path, lists: list[BuyoutList]) -> None:
    payload = {
        "version": 1,
        "lists": [bl.to_persist_dict() for bl in lists],
    }
    atomic_write_json(Path(path), payload, indent=2)


def _lot_matches_target(
    lot: dict,
    item_id: str,
    category: str,
    qlt: int,
    ptn: int,
) -> bool:
    l_qlt, l_ptn = _tier_key(lot.get("additional"))
    if item_supports_quality(item_id, category):
        return l_qlt == qlt and l_ptn == ptn
    if item_supports_upgrade(category):
        return l_ptn == ptn
    if ptn > 0:
        return l_ptn == ptn
    return True


def analyze_auction_for_buyout(
    item_id: str,
    category: str,
    qlt: int,
    ptn: int,
    desired_amount: int,
    history_prices: list[dict],
    active_lots: list[dict],
    *,
    now_utc: datetime | None = None,
) -> StackPriceAnalysis:
    """Determine the optimal auction reference sell price per unit with stack awareness.

    Key stack-aware rules:
    1. Filter active non-expired buyout lots matching the target tier (qlt/ptn).
    2. For non-stackable gear/artefacts: use current minimum buyout on auction,
       guarded against inflated thin books via historical median (cap at 1.35× median).
    3. For stackable items (or desired_amount > 1):
       - Tiny bait undercut lots at the very front (e.g. 1-3 pcs when trading stacks)
         are skipped if they are strictly below the relevant stack size threshold AND
         represent negligible dust volume (<15% of target volume and <1/3 of book depth).
       - Large cheap wholesale stacks are NEVER skipped (protecting the buyer from
         overpaying when bulk supply is already cheap).
       - Guarded against inflated books via historical median (cap at 1.35× median).
    """
    now = now_utc or datetime.now(timezone.utc)
    qty = max(1, int(desired_amount))
    target_tier = (qlt if item_supports_quality(item_id, category) else 0, ptn if item_supports_upgrade(category) else 0)

    # 1. Historical stats & 24h/72h demand
    stats = compute_market_stats(history_prices or [], now_utc=now)
    median_sell_unit: float | None = None
    if target_tier in stats:
        median_sell_unit = float(stats[target_tier]["p50"])
    elif not item_supports_quality(item_id, category) and ptn == 0 and (0, 0) in stats:
        median_sell_unit = float(stats[(0, 0)]["p50"])
    elif not item_supports_quality(item_id, category) and ptn == 0 and stats:
        # Fallback to most populated tier when history has non-zero metadata quirks
        best_st = max(stats.values(), key=lambda s: s.get("count", 0))
        median_sell_unit = float(best_st["p50"])

    total_24h, by_tier_24h, _is_capped, _has_nz = compute_sales_24h(history_prices or [], now_utc=now)
    cutoff_72h = now - timedelta(hours=72)
    sales_72h = 0
    for rec in history_prices or []:
        if not isinstance(rec, dict):
            continue
        rec_price = rec.get("price")
        try:
            if rec_price is None or float(rec_price) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        dt = _parse_iso_dt(rec.get("time"))
        if dt is None or dt < cutoff_72h:
            continue
        r_qlt, r_ptn = _tier_key(rec.get("additional"))
        if item_supports_quality(item_id, category):
            if (r_qlt, r_ptn) == (qlt, ptn):
                sales_72h += 1
        elif item_supports_upgrade(category) or ptn > 0:
            if r_ptn == ptn:
                sales_72h += 1
        else:
            sales_72h += 1

    if item_supports_quality(item_id, category):
        sales_24h = int(by_tier_24h.get((qlt, ptn), 0))
    elif item_supports_upgrade(category) or ptn > 0:
        sales_24h = int(sum(cnt for (_q, p), cnt in by_tier_24h.items() if p == ptn))
    else:
        sales_24h = int(total_24h)

    # 2. Active buyout lots for target tier
    matched_lots: list[tuple[float, int, int]] = []  # (unit_price, amount, total_buyout)
    for lot in active_lots or []:
        if not isinstance(lot, dict):
            continue
        if format_remaining_time(lot.get("endTime", ""), now_utc=now) == "истёк":
            continue
        try:
            buyout = int(float(lot.get("buyoutPrice") or 0))
        except (TypeError, ValueError):
            continue
        if buyout <= 0:
            continue
        if not _lot_matches_target(lot, item_id, category, qlt, ptn):
            continue
        try:
            amt = max(1, int(float(lot.get("amount") or 1)))
        except (TypeError, ValueError):
            amt = 1
        matched_lots.append((buyout / amt, amt, buyout))

    matched_lots.sort(key=lambda x: (x[0], -x[1]))

    active_lots_count = len(matched_lots)
    active_units_total = sum(a for _, a, _ in matched_lots)
    max_lot_amt = max((a for _, a, _ in matched_lots), default=0)
    is_stackable = (category in STACKABLE_CATEGORIES) or (max_lot_amt > 1)

    if not matched_lots:
        if median_sell_unit is not None and median_sell_unit > 0:
            return StackPriceAnalysis(
                is_stackable=is_stackable,
                min_lot_unit=None,
                min_lot_amount=0,
                optimal_sell_unit=median_sell_unit,
                median_sell_unit=median_sell_unit,
                ref_source="история",
                stack_note="Нет активных лотов — взята медиана продаж",
                active_lots_count=0,
                active_units_total=0,
                sales_24h=sales_24h,
                sales_72h=sales_72h,
            )
        return StackPriceAnalysis(
            is_stackable=is_stackable,
            min_lot_unit=None,
            min_lot_amount=0,
            optimal_sell_unit=None,
            median_sell_unit=None,
            ref_source="нет данных",
            stack_note="Нет лотов и истории продаж",
            active_lots_count=0,
            active_units_total=0,
            sales_24h=sales_24h,
            sales_72h=sales_72h,
        )

    min_lot_unit, min_lot_amount, _ = matched_lots[0]

    # 3. Non-stackable (single item like artifact/armor/weapon)
    if not is_stackable:
        opt = min_lot_unit
        src = "мин. лот"
        note = f"Мин. выкуп на ауке ({active_lots_count} лот.)"
        if median_sell_unit is not None and median_sell_unit > 0 and opt > median_sell_unit * 1.35:
            opt = median_sell_unit
            src = "медиана"
            note = f"Мин. лот ({format_chat_price(min_lot_unit)}) сильно выше рынка → взята медиана"
        return StackPriceAnalysis(
            is_stackable=False,
            min_lot_unit=min_lot_unit,
            min_lot_amount=min_lot_amount,
            optimal_sell_unit=opt,
            median_sell_unit=median_sell_unit,
            ref_source=src,
            stack_note=note,
            active_lots_count=active_lots_count,
            active_units_total=active_units_total,
            sales_24h=sales_24h,
            sales_72h=sales_72h,
        )

    # 4. Stackable item (or buying qty > 1): smart volume-aware stack pricing
    amounts_sorted = sorted(a for _, a, _ in matched_lots)
    median_lot_amt = amounts_sorted[len(amounts_sorted) // 2]

    # Minimum stack size considered "real stack supply" (not 1-2 pcs dust undercut)
    if qty >= 10:
        min_stack_threshold = max(5, min(qty // 4, max(10, median_lot_amt), 50))
    else:
        # Price-list mode (qty == 1..9) on a stackable item that normally trades in stacks
        min_stack_threshold = min(10, median_lot_amt) if median_lot_amt >= 5 else 1

    # Max total dust volume we are willing to ignore at the front of the order book
    if qty >= 10:
        dust_cap = max(3, min(int(math.ceil(qty * 0.15)), 50))
    elif min_stack_threshold >= 5:
        dust_cap = max(3, min(min_stack_threshold, 15))
    else:
        dust_cap = 0

    chosen_idx = 0
    skipped_lots = 0
    skipped_units = 0

    if dust_cap > 0 and active_units_total >= max(dust_cap * 3, min_stack_threshold):
        for idx, (u_price, l_amt, _bo) in enumerate(matched_lots):
            # Stop skipping as soon as we hit a real stack OR exceed dust_cap
            if l_amt >= min_stack_threshold:
                chosen_idx = idx
                break
            if skipped_units + l_amt <= dust_cap and (idx + 1) < len(matched_lots):
                skipped_lots += 1
                skipped_units += l_amt
                chosen_idx = idx + 1
            else:
                chosen_idx = idx
                break

    opt_unit, opt_lot_amt, _ = matched_lots[chosen_idx]

    # If user wants a large qty and we also want to verify how deep the cheap front goes:
    # For RESELLING on auction, we must compete with the realistic stack floor (opt_unit),
    # because buyers purchase the cheapest real stacks first.
    if skipped_lots > 0 and opt_unit > min_lot_unit * 1.005:
        src = f"стаки (≥{min_stack_threshold} шт)" if min_stack_threshold > 1 else "стакан"
        note = (
            f"Отсеяно {skipped_lots} мелк. ({skipped_units} шт от {format_chat_price(min_lot_unit)}); "
            f"стак {opt_lot_amt} шт = {format_chat_price(opt_unit)} · всего {active_units_total} шт"
        )
    else:
        src = "мин. стак" if opt_lot_amt > 1 else "мин. лот"
        note = f"Мин. лот: {opt_lot_amt} шт × {format_chat_price(opt_unit)} · всего на ауке {active_units_total} шт"

    # Guard against inflated/empty order book using historical median
    if median_sell_unit is not None and median_sell_unit > 0 and opt_unit > median_sell_unit * 1.35:
        note = f"Стакан ({format_chat_price(opt_unit)}) выше рынка → взята медиана ({format_chat_price(median_sell_unit)})"
        opt_unit = median_sell_unit
        src = "медиана"

    return StackPriceAnalysis(
        is_stackable=True,
        min_lot_unit=min_lot_unit,
        min_lot_amount=min_lot_amount,
        optimal_sell_unit=opt_unit,
        median_sell_unit=median_sell_unit,
        ref_source=src,
        stack_note=note,
        active_lots_count=active_lots_count,
        active_units_total=active_units_total,
        sales_24h=sales_24h,
        sales_72h=sales_72h,
    )


def evaluate_buyout_item(
    item: BuyoutItem,
    *,
    default_discount_pct: float = 15.0,
    discount_mode: str = DISCOUNT_MODE_FROM_AUCTION,
    rounding_mode: str = "auto",
    commission_pct: float = 5.0,
) -> BuyoutItem:
    """Recalculate buyout offer price, net auction resale revenue, and expected profit."""
    comm = max(0.0, min(50.0, float(commission_pct)))
    net_factor = 1.0 - comm / 100.0
    qty = max(1, int(item.amount))
    item.amount = qty

    disc = (
        float(item.discount_override_pct)
        if item.discount_override_pct is not None
        else float(default_discount_pct)
    )
    disc = max(0.0, min(80.0, disc))
    item.effective_discount_pct = disc

    ref_unit = item.manual_ref_unit if (item.manual_ref_unit is not None and item.manual_ref_unit > 0) else item.optimal_sell_unit
    if item.manual_ref_unit is not None and item.manual_ref_unit > 0:
        item.ref_source = "вручную"

    if ref_unit is None or ref_unit <= 0:
        item.buy_unit = None
        item.buy_total = None
        item.sell_gross_total = None
        item.sell_net_unit = None
        item.sell_net_total = None
        item.profit_unit = None
        item.profit_total = None
        item.roi_pct = None
        item.warning = "Нет цены на аукционе"
        return item

    sell_net_unit = ref_unit * net_factor

    if discount_mode == DISCOUNT_MODE_NET_PROFIT:
        # Target net ROI = disc% after auction commission:
        # (sell_net_unit - buy_unit) / buy_unit = disc / 100
        raw_buy_unit = sell_net_unit / (1.0 + disc / 100.0)
    else:
        # Simple discount from auction price: ref_unit * (1 - disc / 100)
        raw_buy_unit = ref_unit * (1.0 - disc / 100.0)

    buy_unit = floor_round_price(raw_buy_unit, rounding_mode=rounding_mode)
    # Prevent rounding to 0 on very cheap items if raw_buy_unit >= 1
    if buy_unit <= 0 and raw_buy_unit >= 1.0:
        buy_unit = float(math.floor(raw_buy_unit))

    buy_total = buy_unit * qty
    sell_gross_total = ref_unit * qty
    sell_net_total = sell_net_unit * qty
    profit_unit = sell_net_unit - buy_unit
    profit_total = profit_unit * qty
    roi_pct = (profit_total / buy_total * 100.0) if buy_total > 0 else 0.0

    item.buy_unit = buy_unit
    item.buy_total = buy_total
    item.sell_gross_total = sell_gross_total
    item.sell_net_unit = sell_net_unit
    item.sell_net_total = sell_net_total
    item.profit_unit = profit_unit
    item.profit_total = profit_total
    item.roi_pct = roi_pct

    warnings: list[str] = []
    if profit_total <= 0:
        warnings.append(f"Убыток/ноль (скидка ≤ комиссии {comm:.0f}%)")
    elif roi_pct < 3.0:
        warnings.append("Маленькая маржа (<3%)")
    if item.active_lots_count == 0 and item.manual_ref_unit is None:
        warnings.append("Нет активных лотов")
    elif item.sales_24h == 0 and item.sales_72h == 0 and item.manual_ref_unit is None:
        warnings.append("Нет продаж за 72ч")
    item.warning = " · ".join(warnings)
    return item


def summarize_buyout_list(buyout_list: BuyoutList, commission_pct: float = 5.0) -> BuyoutSummary:
    total_pos = len(buyout_list.items)
    priced = 0
    unpriced = 0
    total_units = 0
    buy_cost = 0.0
    sell_gross = 0.0
    sell_net = 0.0
    profit = 0.0

    for it in buyout_list.items:
        total_units += max(1, int(it.amount))
        if it.buy_total is not None and it.sell_net_total is not None:
            priced += 1
            buy_cost += it.buy_total
            sell_gross += it.sell_gross_total or 0.0
            sell_net += it.sell_net_total
            profit += it.profit_total or 0.0
        else:
            unpriced += 1

    comm_total = max(0.0, sell_gross - sell_net)
    roi = (profit / buy_cost * 100.0) if buy_cost > 0 else 0.0
    return BuyoutSummary(
        total_positions=total_pos,
        priced_positions=priced,
        unpriced_positions=unpriced,
        total_units=total_units,
        total_buy_cost=buy_cost,
        total_sell_gross=sell_gross,
        total_sell_net=sell_net,
        total_commission=comm_total,
        total_profit=profit,
        total_roi_pct=roi,
    )


def format_buyout_variant(item: BuyoutItem) -> str:
    parts: list[str] = []
    if item_supports_quality(item.item_id, item.category):
        parts.append(_QLT_SHORT_CHAT.get(item.qlt, QUALITY_NAMES.get(item.qlt, "Обычн.")))
    if item_supports_upgrade(item.category) and item.ptn > 0:
        parts.append(f"+{item.ptn}")
    return " ".join(parts)


def format_chat_spam_message(buyout_list: BuyoutList) -> str:
    """Build a compact trade-chat spam message from priced items in the list."""
    entries: list[str] = []
    for it in buyout_list.items:
        if it.buy_unit is None or it.buy_unit <= 0:
            continue
        var = format_buyout_variant(it)
        name_part = f"{it.name_ru} [{var}]" if var else it.name_ru
        price_str = format_chat_price(it.buy_unit, compact=buyout_list.chat_compact)
        if it.is_stackable and it.amount == 1:
            entries.append(f"{name_part} — {price_str}/шт")
        elif it.amount > 1:
            tot_str = format_chat_price(it.buy_total or (it.buy_unit * it.amount), compact=buyout_list.chat_compact)
            entries.append(f"{name_part} ×{it.amount} — {price_str}/шт ({tot_str})")
        else:
            entries.append(f"{name_part} — {price_str}")

    if not entries:
        return ""

    prefix = buyout_list.chat_prefix.strip()
    suffix = buyout_list.chat_suffix.strip()
    body = " | ".join(entries)
    parts = [p for p in (prefix, body, suffix) if p]
    if prefix and len(parts) >= 2:
        # Join prefix with space, suffix with " | "
        msg = f"{prefix} {body}"
        if suffix:
            msg = f"{msg} | {suffix}"
        return msg
    return " | ".join(parts)


def format_deal_offer_message(buyout_list: BuyoutList, summary: BuyoutSummary) -> str:
    """Build a clean breakdown to send to a seller in PM (without exposing our profit)."""
    lines: list[str] = []
    for it in buyout_list.items:
        if it.buy_unit is None or it.buy_unit <= 0:
            continue
        var = format_buyout_variant(it)
        name_part = f"{it.name_ru} [{var}]" if var else it.name_ru
        if it.amount > 1:
            lines.append(
                f"• {name_part} ×{it.amount} — {fmt_rub(it.buy_unit)} ₽/шт = {fmt_rub(it.buy_total or 0)} ₽"
            )
        else:
            lines.append(f"• {name_part} — {fmt_rub(it.buy_unit)} ₽")

    if not lines:
        return ""

    lines.append("")
    lines.append(f"Итого за всё: {fmt_rub(summary.total_buy_cost)} ₽")
    return "\n".join(lines)


def parse_bulk_item_lines(
    raw_text: str,
    catalog: ItemCatalog,
) -> tuple[list[BuyoutItem], list[str]]:
    """Parse pasted multi-line (or comma/semicolon separated) text into BuyoutItems.

    Supported formats per line:
      - "Аммиак 200"
      - "Аммиак x200" / "Аммиак ×200" / "Аммиак 200 шт" / "200 Аммиак"
      - "Кисель искл +15"
      - "Осколок редкий +10 x2"
      - "БП" (uses catalog search aliases!)

    Returns (parsed_items, unmatched_lines).
    """
    parsed: list[BuyoutItem] = []
    unmatched: list[str] = []

    # Split by newlines or semicolons (keep commas only when line clearly looks like multiple items)
    raw_lines = [ln.strip() for ln in re.split(r"[\r\n;]+", raw_text) if ln.strip()]
    for line in raw_lines:
        clean = re.sub(r"^(?:[\-\*•]+\s*|\d+[\.\)]\s+)+(?=[А-Яа-яA-Za-z0-9])", "", line).strip()
        if not clean:
            continue

        working = clean
        amount = 1
        ptn = 0
        qlt = 0

        # 1. Extract upgrade level (+0..+15)
        m_ptn = re.search(r"(?:^|\s)\+(\d{1,2})(?=\s|$|,)", working)
        if m_ptn:
            val = int(m_ptn.group(1))
            if 0 <= val <= 15:
                ptn = val
                working = (working[: m_ptn.start()] + " " + working[m_ptn.end() :]).strip()

        # 2. Extract explicit quantity: x200, 200x, ×200, х200 (Cyrillic), 200 шт, 200шт
        m_qty = re.search(r"(?:^|\s)[xх×*]\s*(\d{1,6})(?=\s|$)", working, flags=re.IGNORECASE)
        if not m_qty:
            m_qty = re.search(r"(?:^|\s)(\d{1,6})\s*[xх×](?=\s|$)", working, flags=re.IGNORECASE)
        if m_qty:
            amount = max(1, int(m_qty.group(1)))
            working = (working[: m_qty.start()] + " " + working[m_qty.end() :]).strip()
        else:
            m_sht = re.search(r"(?:^|\s)(\d{1,6})\s*(?:шт\.?|штук|ед\.?)(?=\s|$)", working, flags=re.IGNORECASE)
            if m_sht:
                amount = max(1, int(m_sht.group(1)))
                working = (working[: m_sht.start()] + " " + working[m_sht.end() :]).strip()
            else:
                # Trailing standalone number (e.g. "Аммиак 200") — only if it doesn't match the full query better
                m_tail = re.search(r"\s+(\d{1,6})$", working)
                if m_tail:
                    candidate_name = working[: m_tail.start()].strip()
                    # Check if full string is an exact item name (like "АК-15" or "ПП-2000" or "Сезонный Пропуск + 20")
                    full_hits = catalog.search(working, limit=3)
                    cand_hits = catalog.search(candidate_name, limit=3) if candidate_name else []
                    exact_full = any(h.name_ru.lower() == working.lower() for h in full_hits)
                    if not exact_full and cand_hits:
                        amount = max(1, int(m_tail.group(1)))
                        working = candidate_name
                else:
                    # Leading standalone number (e.g. "200 Аммиак") — only if it doesn't match the full query better
                    m_head = re.match(r"^(\d{1,6})\s+(.+)$", working)
                    if m_head:
                        candidate_name = m_head.group(2).strip()
                        full_hits = catalog.search(working, limit=3)
                        cand_hits = catalog.search(candidate_name, limit=3) if candidate_name else []
                        exact_full = any(h.name_ru.lower() == working.lower() for h in full_hits)
                        if not exact_full and cand_hits:
                            amount = max(1, int(m_head.group(1)))
                            working = candidate_name

        # 3. Extract quality keyword (skip if full text already matches an exact item name)
        w_low = working.lower()
        exact_before_qlt = any(h.name_ru.lower() == w_low for h in catalog.search(working, limit=3))
        if not exact_before_qlt:
            for tok, q_val in _QLT_PARSE_TOKENS:
                m_q = re.search(rf"(?:^|\s|\[|\(){re.escape(tok)}\.?(?:\]|\)|\s|$)", w_low)
                if m_q:
                    stripped = (working[: m_q.start()] + " " + working[m_q.end() :]).strip()
                    if stripped and catalog.search(stripped, limit=3):
                        qlt = q_val
                        working = stripped
                        break

        working = re.sub(r"[\[\]\(\)]", " ", working)
        working = re.sub(r"\s+", " ", working).strip(" -—:,")
        if not working:
            unmatched.append(line)
            continue

        hits = catalog.search(working, limit=10)
        if not hits:
            unmatched.append(line)
            continue

        # Prefer exact match (case-insensitive), else first search hit (already ranked by catalog.search)
        chosen: ItemInfo = hits[0]
        w_norm = working.lower()
        for h in hits:
            if h.name_ru.lower() == w_norm or h.item_id.lower() == w_norm:
                chosen = h
                break

        parsed.append(
            BuyoutItem(
                entry_id=uuid.uuid4().hex[:10],
                item_id=chosen.item_id,
                name_ru=chosen.name_ru,
                category=chosen.category,
                category_ru=chosen.category_ru,
                color=chosen.color,
                amount=amount,
                qlt=qlt if item_supports_quality(chosen.item_id, chosen.category) else 0,
                ptn=ptn if item_supports_upgrade(chosen.category) else 0,
                is_stackable=(chosen.category in STACKABLE_CATEGORIES or amount > 1),
            )
        )

    return parsed, unmatched


def fetch_buyout_prices(
    buyout_list: BuyoutList,
    api: StalzoneApiClient,
    cache: DiskCache,
    monitor: object | None,
    *,
    mode: str,
    region: str,
    commission_pct: float = 5.0,
    stop_event: threading.Event | None = None,
    force_refresh: bool = False,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, tuple[list[dict], list[dict]]]:
    """Fetch live auction lots and sales history for all items in buyout_list and evaluate them.

    Returns market_data map {item_id: (history_prices, active_lots)} so caller can re-evaluate
    locally when the user tweaks quantity, discount %, rounding, or tier without extra API calls.
    """
    unique_ids: list[str] = []
    seen: set[str] = set()
    for it in buyout_list.items:
        if it.item_id and it.item_id not in seen:
            seen.add(it.item_id)
            unique_ids.append(it.item_id)

    market_data: dict[str, tuple[list[dict], list[dict]]] = {}
    to_fetch: list[str] = []

    for iid in unique_ids:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        cached_lots = (
            monitor.get_cached_lots(mode, region, iid)
            if monitor is not None and hasattr(monitor, "get_cached_lots")
            else None
        )
        lots_list: list[dict] | None = None
        if not force_refresh and cached_lots is not None and (time.time() - cached_lots[0]) < 90.0:
            lots_list = cached_lots[2]
        if hist is not None and lots_list is not None:
            market_data[iid] = (hist, lots_list)
        else:
            to_fetch.append(iid)

    total_steps = max(1, len(to_fetch))
    done_steps = 0

    def _fetch_one(iid: str) -> tuple[str, list[dict], list[dict]]:
        hist = None if force_refresh else cache.get_history(iid, mode=mode, region=region)
        if hist is None:
            if stop_event is not None and stop_event.is_set():
                return iid, [], []
            try:
                hist_limit = 200
                resp = api.get_history(region, iid, limit=hist_limit, stop_event=stop_event)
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
        if not force_refresh and cached_lots is not None and (time.time() - cached_lots[0]) < 90.0:
            lots_list = cached_lots[2]
        else:
            if stop_event is not None and stop_event.is_set():
                return iid, hist, []
            try:
                # EXBO sorts lots by total buyoutPrice asc, so stackable bulk lots and
                # higher-tier artefacts can appear on later pages.
                is_deep = iid in DEEP_QLT_SCAN_IDS
                matching_rows = [x for x in buyout_list.items if x.item_id == iid]
                is_multi_tier_or_stack = any(
                    x.category in STACKABLE_CATEGORIES
                    or x.category in QUALITY_CATEGORIES
                    or x.amount > 1
                    or x.ptn > 0
                    for x in matching_rows
                )
                max_pages = 10 if is_deep else (5 if is_multi_tier_or_stack else 2)
                all_raw: list[dict] = []
                total_lots = 0
                for page in range(max_pages):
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

        return iid, hist, lots_list

    if to_fetch:
        pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="buyout-auc")
        cancelled = False
        try:
            futs = [pool.submit(_fetch_one, iid) for iid in to_fetch]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    iid, hist, lots_list = fut.result()
                except Exception:
                    done_steps += 1
                    if progress_cb is not None:
                        progress_cb(done_steps, total_steps)
                    continue
                market_data[iid] = (hist, lots_list)
                done_steps += 1
                if progress_cb is not None:
                    progress_cb(done_steps, total_steps)
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)

    recalculate_list_with_market_data(buyout_list, market_data, commission_pct=commission_pct)
    return market_data


def recalculate_list_with_market_data(
    buyout_list: BuyoutList,
    market_data: dict[str, tuple[list[dict], list[dict]]],
    *,
    commission_pct: float = 5.0,
    now_utc: datetime | None = None,
) -> None:
    """Re-analyze all items using cached market_data (instant on qty/discount/tier edits)."""
    for it in buyout_list.items:
        if it.item_id in market_data:
            hist, lots_list = market_data[it.item_id]
            analysis = analyze_auction_for_buyout(
                it.item_id,
                it.category,
                it.qlt,
                it.ptn,
                it.amount,
                hist,
                lots_list,
                now_utc=now_utc,
            )
            it.is_stackable = analysis.is_stackable
            it.min_lot_unit = analysis.min_lot_unit
            it.min_lot_amount = analysis.min_lot_amount
            it.optimal_sell_unit = analysis.optimal_sell_unit
            it.median_sell_unit = analysis.median_sell_unit
            it.ref_source = analysis.ref_source
            it.stack_note = analysis.stack_note
            it.active_lots_count = analysis.active_lots_count
            it.active_units_total = analysis.active_units_total
            it.sales_24h = analysis.sales_24h
            it.sales_72h = analysis.sales_72h
        it.price_loading = False
        evaluate_buyout_item(
            it,
            default_discount_pct=buyout_list.discount_pct,
            discount_mode=buyout_list.discount_mode,
            rounding_mode=buyout_list.rounding_mode,
            commission_pct=commission_pct,
        )
