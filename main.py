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


def main() -> None:
    parser = argparse.ArgumentParser(description="STALZONE Auction Monitor")
    parser.add_argument("--smoke-test", action="store_true", help="Render GUI briefly with sample data and exit")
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
        sample_deals = [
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
            )
        ]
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
