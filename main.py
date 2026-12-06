"""Entry point for STALZONE Auction Monitor."""

import argparse
from pathlib import Path
import sys
import tkinter as tk

from analyzer import DealResult, DiskCache
from api_client import StalzoneApiClient
from catalog import ItemCatalog, ItemInfo
from gui import MonitorApp, enable_dpi_awareness
from monitor import MonitorConfig
from updater import cleanup_stale_update_files, is_frozen_exe


BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
LISTING_PATH = DATA_DIR / "listing_ru.json"
HISTORY_CACHE_PATH = DATA_DIR / "history_cache.json"
DEAD_CACHE_PATH = DATA_DIR / "dead_cache.json"


def _load_or_fallback_catalog(excluded_ids: set[str] | None = None) -> ItemCatalog:
    try:
        return ItemCatalog.load(LISTING_PATH, excluded_ids=excluded_ids)
    except Exception:
        # Offline fallback for smoke-testing without network
        return ItemCatalog(
            [
                ItemInfo("40vn", "Аммиак", "Ammonia", "misc", "Ресурсы и крафт", "DEFAULT", "NON_DROP"),
                ItemInfo("y1q9", "Осколок", "Shard", "artefact", "Артефакты", "RANK_MASTER", "NONE"),
            ],
            excluded_ids=excluded_ids,
        )


def _build_smoke_sample_deals(catalog: ItemCatalog) -> list[DealResult]:
    specs = [
        ("zyv9", "Кисель", "Кисель [Искл.]", "artefact", "Артефакты", (4, 0), 95000, 111427, 10856, 11.4, 20.2, 77, 11, 72, "Смело", "11ч 47м"),
        ("4l1r", "Протоцибуля", "Протоцибуля [Искл., +15]", "artefact", "Артефакты", (4, 15), 1299999, 1601874, 221782, 17.1, 21.2, 18, 8, 83, "Смело", "1д 23ч"),
        ("1k96", "Трещотка", "Трещотка [Особый]", "artefact", "Артефакты", (2, 0), 10000, 10625, 94, 0.9, 13.0, 36, 12, 67, "Осторожно", "1д 23ч"),
        ("lj0j", "Катушка", "Катушка [Редк.]", "artefact", "Артефакты", (3, 0), 12190000, 12870000, 36500, 0.3, 12.0, 4, 8, 47, "Осторожно", "1д 23ч"),
        ("49zn", "Нервяк", "Нервяк [Особый, +7]", "artefact", "Артефакты", (2, 7), 270000, 316478, 30654, 11.4, 22.9, 1, 4, 44, "Осторожно", "11ч 45м"),
    ]
    deals: list[DealResult] = []
    for item_id, name, disp, cat_k, cat_ru, tier, bo, mkt, prof, roi, disc, s72, ob_c, rel_s, rel_l, end_s in specs:
        if item_id in catalog.by_id:
            deals.append(
                DealResult(
                    lot_key=f"{item_id}|1|{bo}||",
                    item_id=item_id,
                    item_name=name,
                    display_name=disp,
                    category_ru=cat_ru,
                    amount=1,
                    buyout_price=bo,
                    unit_buyout=float(bo),
                    market_unit=float(mkt),
                    market_source="рынок",
                    profit_unit=float(prof),
                    profit_total=float(prof),
                    profit_pct=roi,
                    end_time_str=end_s,
                    is_watchlist=False,
                    category=cat_k,
                    sales_24h=s72,
                    sales_24h_tier=s72,
                    tier=tier,
                    sales_72h=s72,
                    order_book_count=ob_c,
                    reliability_score=rel_s,
                    reliability_label=rel_l,
                    discount_pct=disc,
                )
            )
    if not deals:
        deals.append(
            DealResult(
                lot_key="40vn|50|650000||",
                item_id="40vn",
                item_name="Аммиак",
                display_name="Аммиак",
                category_ru="Ресурсы и крафт",
                amount=50,
                buyout_price=650000,
                unit_buyout=13000.0,
                market_unit=15500.0,
                market_source="рынок",
                profit_unit=1725.0,
                profit_total=86250.0,
                profit_pct=13.27,
                end_time_str="11ч 40м",
                is_watchlist=True,
                sales_24h=42,
                sales_24h_tier=42,
                category="misc",
                sales_72h=77,
                order_book_count=11,
                reliability_score=72,
                reliability_label="Смело",
                discount_pct=16.1,
            )
        )
    return deals


def main() -> None:
    if is_frozen_exe():
        try:
            cleanup_stale_update_files()
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="STALZONE Auction Monitor")
    parser.add_argument("--smoke-test", action="store_true", help="Render GUI briefly with sample data and exit")
    parser.add_argument("--legacy-ui", action="store_true", help="Use legacy Tkinter GUI instead of PySide6 UI")
    args = parser.parse_args()

    enable_dpi_awareness()
    config = MonitorConfig.load(CONFIG_PATH)
    cache = DiskCache(HISTORY_CACHE_PATH, DEAD_CACHE_PATH)
    catalog = _load_or_fallback_catalog(excluded_ids=cache.get_excluded_ids(region=config.region))
    api = StalzoneApiClient(
        mode=config.mode,
        client_id=config.client_id,
        client_secret=config.client_secret,
        bearer_token=config.bearer_token,
        speed=config.speed,
    )

    if not args.legacy_ui:
        try:
            from qt_gui import launch_qt_app

            sample = _build_smoke_sample_deals(catalog) if args.smoke_test else None
            launch_qt_app(
                config,
                CONFIG_PATH,
                catalog,
                api,
                cache,
                check_updates_on_start=not args.smoke_test,
                smoke_test=args.smoke_test,
                sample_deals=sample,
            )
            if args.smoke_test:
                print("SMOKE TEST PASSED")
            return
        except ImportError:
            pass

    root = tk.Tk()
    app = MonitorApp(
        root,
        config,
        CONFIG_PATH,
        catalog,
        api,
        cache,
        check_updates_on_start=not args.smoke_test,
    )

    if args.smoke_test:
        sample_deals = _build_smoke_sample_deals(catalog)
        app.monitor.set_cached_lots(
            config.mode,
            config.region,
            "40vn",
            4,
            [
                {"amount": 50, "buyoutPrice": 650000},
                {"amount": 20, "buyoutPrice": 300000},
                {"amount": 10, "buyoutPrice": 160000},
                {"amount": 1, "buyoutPrice": 0},
            ],
        )
        app.populate_deals(sample_deals)
        if app.tree.exists("0"):
            app.tree.selection_set("0")
            app._on_select_deal()
        if not cache.get_history_any_age("40vn", mode=config.mode, region=config.region):
            from datetime import datetime, timedelta, timezone
            now_utc = datetime.now(timezone.utc)
            cache.set_history(
                "40vn",
                [
                    {"amount": 10, "price": 150000, "time": (now_utc - timedelta(hours=3)).isoformat()},
                    {"amount": 5, "price": 78000, "time": (now_utc - timedelta(hours=2)).isoformat()},
                    {"amount": 10, "price": 155000, "time": (now_utc - timedelta(hours=1)).isoformat()},
                ],
                mode=config.mode,
                region=config.region,
            )
        app.open_item_in_market("40vn")
        root.update_idletasks()
        app.switch_page("monitor")
        root.after(400, root.quit)
        root.mainloop()
        app.market_page.shutdown()
        root.destroy()
        print("SMOKE TEST PASSED")
        return

    root.mainloop()


if __name__ == "__main__":
    main()
