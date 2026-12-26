"""Unit & offscreen Qt smoke tests for Hideout Craft Profit Monitor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from catalog import ItemCatalog, ItemInfo
from hideout_engine import (
    HideoutCatalog,
    HideoutPrefs,
    ItemMarketSnapshot,
    build_item_snapshot,
    compute_order_book_fill,
    evaluate_all_recipes,
    format_shopping_list,
    load_hideout_catalog,
    load_hideout_prefs,
    parse_hideout_recipes_data,
    save_hideout_prefs,
)


def _sample_catalog() -> ItemCatalog:
    items = [
        ItemInfo("ing_a", "Порох", "Gunpowder", "misc", "Ресурсы", "DEFAULT", "NONE"),
        ItemInfo("ing_b", "Гильза", "Casing", "misc", "Ресурсы", "DEFAULT", "NONE"),
        ItemInfo("mid_x", "Заготовка", "Blank", "misc", "Ресурсы", "DEFAULT", "NONE"),
        ItemInfo("res_1", "Сумка патронов", "Ammo Bag", "bullet", "Патроны", "DEFAULT", "NONE"),
    ]
    return ItemCatalog(items=items)


def _sample_raw_recipes() -> dict:
    return {
        "perks": [
            {"id": "ammunition", "name": {"lines": {"ru": "Боеприпасы"}}},
        ],
        "recipes": [
            {
                "bench": "workbench",
                "category": {"lines": {"ru": "Материалы"}},
                "subcategory": {"lines": {"ru": "Заготовки"}},
                "result": [{"item": "mid_x", "amount": 2}],
                "ingredients": [{"item": "ing_a", "amount": 10}],
                "energy": 500.0,
                "requirements": {"perks": {"ammunition": 1}, "features": ["workbench"]},
            },
            {
                "bench": "workbench",
                "category": {"lines": {"ru": "Боеприпасы"}},
                "subcategory": {"lines": {"ru": "9 мм"}},
                "result": [{"item": "res_1", "amount": 1}],
                "ingredients": [
                    {"item": "mid_x", "amount": 2},
                    {"item": "ing_b", "amount": 5},
                ],
                "energy": 1000.0,
                "requirements": {"perks": {"ammunition": 3}, "features": ["workbench"]},
            },
        ],
    }


def test_order_book_fill_exact_and_insufficient():
    lots = ((100.0, 10), (150.0, 10), (200.0, 20))
    avg, filled, insuff = compute_order_book_fill(lots, 15)
    assert not insuff
    assert filled == 15
    assert abs(avg - ((10 * 100 + 5 * 150) / 15)) < 1e-6

    avg2, filled2, insuff2 = compute_order_book_fill(lots, 50)
    assert insuff2
    assert filled2 == 40
    # 10*100 + 10*150 + 20*200 + 10*200 = 8500 / 50 = 170
    assert abs(avg2 - 170.0) < 1e-6


def test_build_item_snapshot():
    now = datetime.now(timezone.utc)
    hist = [
        {"price": 1000, "amount": 10, "time": (now - timedelta(hours=2)).isoformat()},
        {"price": 1200, "amount": 10, "time": (now - timedelta(hours=5)).isoformat()},
        {"price": 1100, "amount": 10, "time": (now - timedelta(hours=10)).isoformat()},
    ]
    lots = [
        {"buyoutPrice": 2500, "amount": 20},  # 125/unit
        {"buyoutPrice": 1000, "amount": 10},  # 100/unit
    ]
    snap = build_item_snapshot("ing_a", hist, lots, now_utc=now)
    assert snap.min_buyout_unit == 100.0
    assert snap.median_unit == 110.0
    assert snap.active_lots == 2
    assert snap.active_units == 30
    assert snap.sales_24h == 3


def test_evaluate_direct_vs_recursive_and_energy():
    cat = _sample_catalog()
    hc = parse_hideout_recipes_data(_sample_raw_recipes(), cat)

    # ing_a = 100/unit -> crafting 2x mid_x costs 10*100 = 1000 (500/unit)
    # Buying mid_x on auction costs 900/unit (more expensive than crafting!)
    # ing_b = 200/unit -> 5x = 1000
    # res_1 sells for 4000 gross -> with 5% commission = 3800 net
    snaps = {
        "ing_a": ItemMarketSnapshot("ing_a", 100.0, 100.0, 5, 100, 10, 20, ((100.0, 100),)),
        "ing_b": ItemMarketSnapshot("ing_b", 200.0, 200.0, 5, 100, 10, 20, ((200.0, 100),)),
        "mid_x": ItemMarketSnapshot("mid_x", 900.0, 900.0, 5, 50, 5, 10, ((900.0, 50),)),
        "res_1": ItemMarketSnapshot("res_1", 4000.0, 4200.0, 4, 4, 8, 20, ((4000.0, 4),)),
    }

    # Direct mode: 2*900 + 5*200 = 2800 cost; net sell = 3800; profit = +1000
    evals_direct = evaluate_all_recipes(
        hc, snaps, commission_pct=5.0, energy_price_per_1k=0.0, use_recursive_craft=False
    )
    ev_d = evals_direct["workbench:res_1"]
    assert not ev_d.used_subcraft
    assert abs(ev_d.total_cost - 2800.0) < 1e-6
    assert abs(ev_d.sell_total_net - 3800.0) < 1e-6
    assert abs(ev_d.profit - 1000.0) < 1e-6
    assert ev_d.verdict_key == "top"

    # Recursive mode: 2*500 (crafted mid_x) + 5*200 = 2000 cost; profit = +1800
    evals_rec = evaluate_all_recipes(
        hc, snaps, commission_pct=5.0, energy_price_per_1k=0.0, use_recursive_craft=True
    )
    ev_r = evals_rec["workbench:res_1"]
    assert ev_r.used_subcraft
    assert abs(ev_r.total_cost - 2000.0) < 1e-6
    assert abs(ev_r.profit - 1800.0) < 1e-6
    # Total energy includes subcraft (1000 top + 500 for crafting 2x mid_x = 1500 -> 1800 / 1.5 = 1200)
    assert abs(ev_r.profit_per_1k_energy - 1200.0) < 1e-6

    # Energy cost 200 RUB per 1000 energy:
    # mid_x subcraft = (10*100 + 500*0.2)/2 = 550/unit -> 2*550 + 1000 + 200 = 2300
    evals_e = evaluate_all_recipes(
        hc, snaps, commission_pct=5.0, energy_price_per_1k=200.0, use_recursive_craft=True
    )
    ev_e = evals_e["workbench:res_1"]
    assert abs(ev_e.total_cost - 2300.0) < 1e-6
    assert abs(ev_e.profit - 1500.0) < 1e-6

    # Shopping list formatting
    txt = format_shopping_list(ev_r)
    assert "Сумка патронов" in txt
    assert "Заготовка" in txt
    assert "Скрафтить дешевле" in txt


def test_bundled_hideout_recipes_load():
    root = Path(__file__).resolve().parent
    cat = ItemCatalog.load(root / "data" / "listing_ru.json")
    hc = load_hideout_catalog(root / "data", cat)
    assert isinstance(hc, HideoutCatalog)
    assert len(hc.recipes) >= 300
    assert "Боеприпасы" in hc.categories_ru
    assert "Медицина" in hc.categories_ru


def test_prefs_roundtrip(tmp_path: Path):
    p = tmp_path / "hideout_prefs.json"
    prefs = HideoutPrefs(
        favorites={"workbench:okp24"},
        manual_prices={"ing_a": 0.0, "ing_b": 150.0},
        energy_price_per_1k=500.0,
        sell_basis="min_lot",
        buy_basis="median",
        use_recursive_craft=False,
        only_profitable=True,
        min_sales_24h=3,
        watch_interval_sec=120,
    )
    save_hideout_prefs(p, prefs)
    loaded = load_hideout_prefs(p)
    assert loaded.favorites == {"workbench:okp24"}
    assert loaded.manual_prices == {"ing_a": 0.0, "ing_b": 150.0}
    assert loaded.energy_price_per_1k == 500.0
    assert loaded.sell_basis == "min_lot"
    assert loaded.buy_basis == "median"
    assert loaded.use_recursive_craft is False
    assert loaded.only_profitable is True
    assert loaded.min_sales_24h == 3
    assert loaded.watch_interval_sec == 120


def test_qt_hideout_page_offscreen_smoke(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from analyzer import DiskCache
    from api_client import StalzoneApiClient
    from icon_loader import ItemIconLoader
    from monitor import MonitorConfig
    from qt_hideout import QtHideoutCraftPage

    app = QApplication.instance() or QApplication([])
    cat = _sample_catalog()
    # Write a minimal hideout_recipes.json into tmp_path
    import json
    (tmp_path / "hideout_recipes.json").write_text(
        json.dumps(_sample_raw_recipes(), ensure_ascii=False), encoding="utf-8"
    )
    cfg = MonitorConfig()
    api = StalzoneApiClient()
    cache = DiskCache(tmp_path / "hist.json", tmp_path / "dead.json")
    icon_loader = ItemIconLoader(cat, tmp_path / "icons")

    page = QtHideoutCraftPage(
        config=cfg,
        catalog=cat,
        api=api,
        cache=cache,
        monitor=None,
        icon_loader=icon_loader,
        data_dir=tmp_path,
        on_status=lambda _s: None,
        on_ensure_credentials=lambda: True,
        on_open_in_market=lambda _iid: None,
    )
    assert page._table.rowCount() == 2
    page.shutdown()
    icon_loader.shutdown()
    app.processEvents()
