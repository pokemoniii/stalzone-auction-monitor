"""Offline unit and Qt smoke tests for Buyout Calculator & Chat Price-List (💰 Скупка)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile

from PySide6.QtWidgets import QApplication

from analyzer import DiskCache
from api_client import StalzoneApiClient
from buyout_engine import (
    DISCOUNT_MODE_FROM_AUCTION,
    DISCOUNT_MODE_NET_PROFIT,
    BuyoutItem,
    BuyoutList,
    analyze_auction_for_buyout,
    evaluate_buyout_item,
    fetch_buyout_prices,
    floor_round_price,
    format_chat_price,
    format_chat_spam_message,
    format_deal_offer_message,
    load_buyout_lists,
    parse_bulk_item_lines,
    save_buyout_lists,
    summarize_buyout_list,
)
from catalog import ItemCatalog, ItemInfo
from icon_loader import ItemIconLoader
from monitor import MonitorConfig
from qt_buyout import BulkPasteDialog, QtBuyoutCalculatorPage


def _make_catalog() -> ItemCatalog:
    return ItemCatalog(
        [
            ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
            ItemInfo("zyv9", "Кисель", "Jelly", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
            ItemInfo("dm6l2", "Протоартефакт", "Protoartefact", "misc", "Ресурсы и крафт", "DEFAULT", "NONE"),
            ItemInfo("arm1", "Центурион", "Centurion", "armor", "Костюмы", "RANK_MASTER", "NONE"),
            ItemInfo(
                "g49mp",
                "Сезонный Пропуск",
                "Season Pass",
                "other",
                "Прочее",
                "RANK_MASTER",
                "NONE",
                subcategory="season_pass",
                search_aliases=("бп", "боевой пропуск", "battle pass"),
            ),
        ]
    )


def _future_iso(hours: int = 12) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _past_iso(hours: int = 2) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_floor_rounding_and_chat_price() -> None:
    assert floor_round_price(14_890, "auto") == 14_500.0
    assert floor_round_price(854_999, "auto") == 850_000.0
    assert floor_round_price(1_239_000, "auto") == 1_230_000.0
    assert floor_round_price(14_890, "1000") == 14_000.0
    assert floor_round_price(14_890, "none") == 14_890.0

    assert format_chat_price(850_000, True) == "850к"
    assert format_chat_price(14_500, True) == "14.5к"
    assert format_chat_price(1_250_000, True) == "1.25кк"
    assert format_chat_price(2_000_000, True) == "2кк"
    assert format_chat_price(850, True) == "850"
    assert format_chat_price(850_000, False) == "850 000"


def test_stack_aware_skips_dust_but_keeps_wholesale() -> None:
    now = datetime.now(timezone.utc)
    end = _future_iso(10)
    hist = [{"amount": 50, "price": 50 * 14_000, "time": _past_iso(3), "additional": {}} for _ in range(8)]

    # Case 1: 1-unit dust bait at 8,000 followed by real stacks at 13,500 and 14,000
    lots_dust = [
        {"amount": 1, "buyoutPrice": 8_000, "endTime": end, "additional": {}},
        {"amount": 2, "buyoutPrice": 17_000, "endTime": end, "additional": {}},
        {"amount": 50, "buyoutPrice": 50 * 13_500, "endTime": end, "additional": {}},
        {"amount": 100, "buyoutPrice": 100 * 14_000, "endTime": end, "additional": {}},
    ]
    res = analyze_auction_for_buyout("40vn", "misc", 0, 0, 100, hist, lots_dust, now_utc=now)
    assert res.is_stackable is True
    assert res.min_lot_unit == 8_000.0
    assert res.optimal_sell_unit == 13_500.0, f"Expected 13500 after dust skip, got {res.optimal_sell_unit}"
    assert "Отсеяно" in res.stack_note

    # Case 2: Large wholesale stack is the cheapest — must NOT be skipped!
    lots_wholesale = [
        {"amount": 200, "buyoutPrice": 200 * 11_000, "endTime": end, "additional": {}},
        {"amount": 50, "buyoutPrice": 50 * 13_500, "endTime": end, "additional": {}},
    ]
    res2 = analyze_auction_for_buyout("40vn", "misc", 0, 0, 100, hist, lots_wholesale, now_utc=now)
    assert res2.optimal_sell_unit == 11_000.0

    # Case 3: Inflated thin order book capped by historical median
    lots_inflated = [
        {"amount": 50, "buyoutPrice": 50 * 30_000, "endTime": end, "additional": {}},
    ]
    res3 = analyze_auction_for_buyout("40vn", "misc", 0, 0, 50, hist, lots_inflated, now_utc=now)
    assert res3.optimal_sell_unit == 14_000.0
    assert res3.ref_source == "медиана"

    # Case 4: Empty order book falls back to historical median
    res4 = analyze_auction_for_buyout("40vn", "misc", 0, 0, 50, hist, [], now_utc=now)
    assert res4.optimal_sell_unit == 14_000.0
    assert res4.ref_source == "история"


def test_artefact_and_protoartefact_tier_filtering() -> None:
    now = datetime.now(timezone.utc)
    end = _future_iso(10)
    lots = [
        {"amount": 1, "buyoutPrice": 120_000, "endTime": end, "additional": {"qlt": 1, "ptn": 0}},
        {"amount": 1, "buyoutPrice": 900_000, "endTime": end, "additional": {"qlt": 4, "ptn": 0}},
        {"amount": 1, "buyoutPrice": 1_600_000, "endTime": end, "additional": {"qlt": 4, "ptn": 15}},
    ]
    res_q4_p15 = analyze_auction_for_buyout("zyv9", "artefact", 4, 15, 1, [], lots, now_utc=now)
    assert res_q4_p15.optimal_sell_unit == 1_600_000.0
    assert res_q4_p15.is_stackable is False

    # Protoartefact (dm6l2) supports BOTH quality and stackability
    proto_lots = [
        {"amount": 10, "buyoutPrice": 10 * 5_000, "endTime": end, "additional": {"qlt": 0}},
        {"amount": 1, "buyoutPrice": 25_000, "endTime": end, "additional": {"qlt": 3}},
        {"amount": 20, "buyoutPrice": 20 * 50_000, "endTime": end, "additional": {"qlt": 3}},
        {"amount": 20, "buyoutPrice": 20 * 52_000, "endTime": end, "additional": {"qlt": 3}},
    ]
    res_proto = analyze_auction_for_buyout("dm6l2", "misc", 3, 0, 20, [], proto_lots, now_utc=now)
    assert res_proto.is_stackable is True
    assert res_proto.optimal_sell_unit == 50_000.0


def test_discount_modes_commission_and_overrides() -> None:
    item = BuyoutItem(
        entry_id="e1",
        item_id="zyv9",
        name_ru="Кисель",
        category="artefact",
        category_ru="Артефакты",
        amount=1,
        qlt=4,
        ptn=15,
        optimal_sell_unit=1_000_000.0,
        active_lots_count=5,
        sales_24h=10,
    )

    # Mode 1: -15% from auction price (1_000_000 -> 850_000), net resale = 950_000, profit = +100_000
    evaluate_buyout_item(
        item,
        default_discount_pct=15.0,
        discount_mode=DISCOUNT_MODE_FROM_AUCTION,
        rounding_mode="none",
        commission_pct=5.0,
    )
    assert item.buy_unit == 850_000.0
    assert item.sell_net_total == 950_000.0
    assert item.profit_total == 100_000.0
    assert item.warning == ""

    # Discount <= commission triggers loss warning
    evaluate_buyout_item(
        item,
        default_discount_pct=4.0,
        discount_mode=DISCOUNT_MODE_FROM_AUCTION,
        rounding_mode="none",
        commission_pct=5.0,
    )
    assert item.profit_total is not None and item.profit_total < 0
    assert "Убыток" in item.warning

    # Mode 2: Guaranteed +15% net ROI after 5% commission
    evaluate_buyout_item(
        item,
        default_discount_pct=15.0,
        discount_mode=DISCOUNT_MODE_NET_PROFIT,
        rounding_mode="none",
        commission_pct=5.0,
    )
    assert item.roi_pct is not None and item.roi_pct >= 15.0

    # Per-item discount override takes precedence over global
    item.discount_override_pct = 25.0
    evaluate_buyout_item(
        item,
        default_discount_pct=10.0,
        discount_mode=DISCOUNT_MODE_FROM_AUCTION,
        rounding_mode="none",
        commission_pct=5.0,
    )
    assert item.effective_discount_pct == 25.0
    assert item.buy_unit == 750_000.0


def test_bulk_text_parser() -> None:
    cat = _make_catalog()
    raw = """
    Аммиак 200
    Кисель искл +15
    Протоартефакт редк x25
    БП
    НесуществующийПредмет12345
    """
    parsed, unmatched = parse_bulk_item_lines(raw, cat)
    assert len(parsed) == 4, f"Expected 4 parsed items, got {len(parsed)}"
    assert len(unmatched) == 1

    assert parsed[0].item_id == "40vn" and parsed[0].amount == 200
    assert parsed[1].item_id == "zyv9" and parsed[1].qlt == 4 and parsed[1].ptn == 15
    assert parsed[2].item_id == "dm6l2" and parsed[2].qlt == 3 and parsed[2].amount == 25
    assert parsed[3].item_id == "g49mp" and parsed[3].amount == 1


def test_chat_and_offer_formatters_and_persistence() -> None:
    cat = _make_catalog()
    bl = BuyoutList(
        list_id="l1",
        name="Тест прайс",
        discount_pct=15.0,
        rounding_mode="1000",
        items=[
            BuyoutItem(
                entry_id="a1",
                item_id="40vn",
                name_ru="Аммиак",
                category="misc",
                category_ru="Ресурсы и крафт",
                amount=100,
                is_stackable=True,
                optimal_sell_unit=14_000.0,
                active_lots_count=10,
                sales_24h=30,
            ),
            BuyoutItem(
                entry_id="a2",
                item_id="zyv9",
                name_ru="Кисель",
                category="artefact",
                category_ru="Артефакты",
                amount=1,
                qlt=4,
                ptn=15,
                optimal_sell_unit=1_000_000.0,
                active_lots_count=4,
                sales_24h=6,
            ),
        ],
    )
    for it in bl.items:
        evaluate_buyout_item(it, default_discount_pct=bl.discount_pct, rounding_mode=bl.rounding_mode, commission_pct=5.0)

    summary = summarize_buyout_list(bl, commission_pct=5.0)
    assert summary.priced_positions == 2
    assert summary.total_units == 101
    assert summary.total_profit > 0

    chat = format_chat_spam_message(bl)
    assert chat.startswith("Скупаю:")
    assert "Аммиак ×100" in chat
    assert "Кисель [Искл. +15] — 850к" in chat
    assert chat.endswith("| в ЛС")

    offer = format_deal_offer_message(bl, summary)
    assert "Итого за всё:" in offer
    assert "прибыль" not in offer.lower()
    assert "roi" not in offer.lower()

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "buyout_lists.json"
        save_buyout_lists(p, [bl])
        loaded = load_buyout_lists(p, catalog=cat)
        assert len(loaded) == 1
        assert loaded[0].name == "Тест прайс"
        assert len(loaded[0].items) == 2
        assert loaded[0].items[0].amount == 100
        assert loaded[0].items[1].qlt == 4 and loaded[0].items[1].ptn == 15


def test_fetch_buyout_prices_with_mock_api() -> None:
    class _FakeApi(StalzoneApiClient):
        def __init__(self) -> None:
            super().__init__(mode="demo")
            self.lot_calls = 0

        def get_lots(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            self.lot_calls += 1
            if offset > 0:
                return {"total": 2, "lots": []}
            return {
                "total": 2,
                "lots": [
                    {"amount": 1, "buyoutPrice": 9_000, "endTime": _future_iso(10), "additional": {}},
                    {"amount": 50, "buyoutPrice": 50 * 14_000, "endTime": _future_iso(10), "additional": {}},
                ],
            }

        def get_history(self, region: str, item_id: str, limit: int = 200, offset: int = 0, stop_event=None) -> dict:
            return {
                "prices": [{"amount": 50, "price": 50 * 14_000, "time": _past_iso(2), "additional": {}} for _ in range(5)]
            }

    with tempfile.TemporaryDirectory() as td:
        cache = DiskCache(Path(td) / "hist.json", Path(td) / "dead.json")
        api = _FakeApi()
        bl = BuyoutList(
            list_id="test",
            name="Mock",
            discount_pct=15.0,
            rounding_mode="100",
            items=[BuyoutItem("e1", "40vn", "Аммиак", "misc", "Ресурсы и крафт", amount=50, is_stackable=True)],
        )
        mdata = fetch_buyout_prices(bl, api, cache, None, mode="demo", region="ru", commission_pct=5.0, force_refresh=True)
        assert "40vn" in mdata
        assert bl.items[0].optimal_sell_unit == 14_000.0
        assert bl.items[0].buy_unit == 11_900.0
        assert bl.items[0].buy_total == 11_900.0 * 50
        assert api.lot_calls >= 1


def test_qt_buyout_page_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    cat = _make_catalog()

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg = MonitorConfig()
        cache = DiskCache(td_path / "hist.json", td_path / "dead.json")
        api = StalzoneApiClient(mode="demo")
        loader = ItemIconLoader(cat, td_path / "icons")
        opened_market: list[tuple[str, tuple[int, int] | None]] = []

        page = QtBuyoutCalculatorPage(
            config=cfg,
            catalog=cat,
            api=api,
            cache=cache,
            monitor=None,
            icon_loader=loader,
            data_dir=td_path,
            on_status=lambda _s: None,
            on_ensure_credentials=lambda: True,
            on_open_in_market=lambda iid, tier: opened_market.append((iid, tier)),
        )

        # Pre-seed market cache so adding items does not hit network
        page._market_data["40vn"] = (
            [{"amount": 50, "price": 50 * 14_000, "time": _past_iso(2), "additional": {}} for _ in range(5)],
            [
                {"amount": 1, "buyoutPrice": 8_000, "endTime": _future_iso(10), "additional": {}},
                {"amount": 50, "buyoutPrice": 50 * 14_000, "endTime": _future_iso(10), "additional": {}},
            ],
        )

        parsed, _ = parse_bulk_item_lines("Аммиак 100", cat)
        page._add_items_and_fetch(parsed)
        assert page._table.rowCount() == 1
        assert "Аммиак ×100" in page._chat_preview.text()

        # In-place discount change preserves table row widgets
        qty_widget_before = page._table.cellWidget(0, 2)
        page._set_discount_preset(20.0)
        assert page._table.cellWidget(0, 2) is qty_widget_before
        assert page.current_list.discount_pct == 20.0

        # Open in market callback works
        page._open_row_in_market(page.current_list.items[0].entry_id)
        assert opened_market == [("40vn", None)]

        # Bulk paste dialog smoke test
        dlg = BulkPasteDialog(cat)
        dlg._text.setPlainText("Аммиак 50\nКисель искл +15")
        assert len(dlg.parsed_items) == 2
        dlg.close()

        page.shutdown()
        loader.shutdown()
        api.close()
        app.processEvents()


def test_qt_main_window_buyout_tab_integration() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from qt_gui import QtMonitorWindow

    app = QApplication.instance() or QApplication([])
    cat = _make_catalog()
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg = MonitorConfig()
        cache = DiskCache(td_path / "hist.json", td_path / "dead.json")
        api = StalzoneApiClient(mode="demo")
        win = QtMonitorWindow(
            cfg,
            td_path / "config.json",
            cat,
            api,
            cache,
            credentials_path=td_path / "creds.json",
            check_updates_on_start=False,
        )
        assert hasattr(win, "buyout_page")
        win.switch_page("buyout")
        assert win._active_page == "buyout"
        assert win._tab_buyout.isChecked()
        assert win._pages.currentWidget() is win.buyout_page
        win.switch_page("builds")
        assert win._active_page == "builds"
        win.close()
        app.processEvents()


def test_bulk_text_parser_leading_quantity() -> None:
    cat = _make_catalog()
    parsed, unmatched = parse_bulk_item_lines("200 Аммиак\n1. Аммиак 50\n2) Кисель искл +15", cat)
    assert not unmatched
    assert len(parsed) == 3
    assert parsed[0].item_id == "40vn" and parsed[0].amount == 200
    assert parsed[1].item_id == "40vn" and parsed[1].amount == 50
    assert parsed[2].item_id == "zyv9" and parsed[2].qlt == 4 and parsed[2].ptn == 15


def main() -> None:
    tests = [
        test_floor_rounding_and_chat_price,
        test_stack_aware_skips_dust_but_keeps_wholesale,
        test_artefact_and_protoartefact_tier_filtering,
        test_discount_modes_commission_and_overrides,
        test_bulk_text_parser,
        test_bulk_text_parser_leading_quantity,
        test_chat_and_offer_formatters_and_persistence,
        test_fetch_buyout_prices_with_mock_api,
        test_qt_buyout_page_smoke,
        test_qt_main_window_buyout_tab_integration,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"ALL {len(tests)} BUYOUT TESTS PASSED")


if __name__ == "__main__":
    main()
