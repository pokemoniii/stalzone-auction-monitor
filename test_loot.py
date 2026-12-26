"""Offline unit & integration tests for STALZONE Loot Calculator (3rd tab)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from analyzer import DiskCache
from api_client import StalzoneApiClient
from catalog import ItemCatalog
from loot_catalog import (
    LootCatalog,
    VendorPriceCache,
    parse_full_listing_entries,
    parse_item_json_metadata,
    parse_stalzone_wiki_other_html,
)
from loot_recognizer import (
    LootIconIndex,
    detect_cell_quantity,
    detect_cell_rarity,
    detect_inventory_grid,
    recognize_screenshot_local,
)
from loot_valuator import (
    SELL_AUCTION,
    SELL_FENCE,
    SELL_PERSONAL,
    LootEntry,
    compute_auction_unit_price,
    evaluate_loot_entry,
    fetch_entries_prices,
    format_loot_report,
    summarize_loot,
)
from monitor import MonitorConfig
from qt_gui import QtMonitorWindow


def test_loot_catalog_and_vendor_cache() -> None:
    raw = [
        {
            "data": "/items/misc/1rl4r.json",
            "icon": "/icons/misc/1rl4r.png",
            "name": {"lines": {"ru": "Хвост сильной шавки", "en": "Strong Mutt's Tail"}},
            "color": "DEFAULT",
            "status": {"state": "NONE"},
        },
        {
            "data": "/items/misc/40vn.json",
            "icon": "/icons/misc/40vn.png",
            "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
            "color": "DEFAULT",
            "status": {"state": "NON_DROP"},
        },
        {
            "data": "/items/other/pers99.json",
            "icon": "/icons/other/pers99.png",
            "name": {"lines": {"ru": "Личный жетон", "en": "Personal Token"}},
            "color": "RANK_STALKER",
            "status": {"state": "PERSONAL_ON_GET"},
        },
        {
            "data": "/items/artefact/electrophysical/5rwq.json",
            "icon": "/icons/artefact/electrophysical/5rwq.png",
            "name": {"lines": {"ru": "Осколок", "en": "Shard"}},
            "color": "DEFAULT",
            "status": {"state": "NON_DROP"},
        },
    ]
    items = parse_full_listing_entries(raw, excluded_ids={"1rl4r"})
    assert len(items) == 4
    cat = LootCatalog(items)
    assert cat.by_id["1rl4r"].is_auctionable is False
    assert cat.by_id["40vn"].is_auctionable is True
    assert cat.by_id["pers99"].is_personal is True
    assert cat.by_id["pers99"].is_auctionable is False

    hits = cat.search("шавки")
    assert len(hits) == 1 and hits[0].item_id == "1rl4r"

    matched, score = cat.match_by_name("осколок")
    assert matched is not None and matched.item_id == "5rwq" and score == 1.0

    fuzzy, f_score = cat.match_by_name("Хвост шавки")
    assert fuzzy is not None and fuzzy.item_id == "1rl4r" and f_score > 0.6

    sample_json = {
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {
                        "type": "numeric",
                        "name": {"key": "core.tooltip.info.weight", "lines": {"ru": "Вес"}},
                        "value": 0.3,
                    },
                    {
                        "type": "numeric",
                        "name": {"key": "core.tooltip.info.base_price", "lines": {"ru": "Базовая цена продажи"}},
                        "value": 590.0,
                    },
                ],
            }
        ]
    }
    bp, wt = parse_item_json_metadata(sample_json)
    assert bp == 590.0 and wt == 0.3

    with tempfile.TemporaryDirectory() as tmp:
        vc_path = Path(tmp) / "vendor_cache.json"
        vc = VendorPriceCache(vc_path)
        vc.set("1rl4r", 590.0, 0.3)
        vc.save()
        vc2 = VendorPriceCache(vc_path)
        assert vc2.get("1rl4r") == (590.0, 0.3)
    print("[loot_catalog & vendor_cache] OK")


def test_loot_valuator_and_report() -> None:
    # 1. Auction clearly beats fence
    e1 = LootEntry(
        entry_id="1",
        item_id="5rwq",
        name_ru="Осколок",
        category="artefact",
        category_ru="Артефакты",
        color="DEFAULT",
        amount=1,
        qlt=3,
        is_auctionable=True,
        vendor_unit=22800.0,
        weight_unit=0.2,
        auction_gross_unit=500000.0,
        sales_24h=12,
        sales_72h=35,
    )
    evaluate_loot_entry(e1, commission_pct=5.0)
    assert e1.sell_channel == SELL_AUCTION
    assert abs(e1.auction_net_unit - 475000.0) < 1e-3
    assert abs(e1.best_total - 475000.0) < 1e-3

    # 2. Fence >= auction net after commission
    e2 = LootEntry(
        entry_id="2",
        item_id="40vn",
        name_ru="Аммиак",
        category="misc",
        category_ru="Ресурсы и крафт",
        color="DEFAULT",
        amount=10,
        is_auctionable=True,
        vendor_unit=428.0,
        weight_unit=0.1,
        auction_gross_unit=440.0,  # net = 418 < 428
        sales_24h=20,
        sales_72h=60,
    )
    evaluate_loot_entry(e2, commission_pct=5.0)
    assert e2.sell_channel == SELL_FENCE
    assert abs(e2.best_total - 4280.0) < 1e-3

    # 3. Non-auctionable item with vendor price -> Fence
    e3 = LootEntry(
        entry_id="3",
        item_id="1rl4r",
        name_ru="Хвост сильной шавки",
        category="misc",
        category_ru="Ресурсы и крафт",
        color="DEFAULT",
        amount=5,
        is_auctionable=False,
        vendor_unit=590.0,
        weight_unit=0.3,
    )
    evaluate_loot_entry(e3, commission_pct=5.0)
    assert e3.sell_channel == SELL_FENCE
    assert abs(e3.best_total - 2950.0) < 1e-3

    # 4. Personal item without vendor price -> Personal
    e4 = LootEntry(
        entry_id="4",
        item_id="pers99",
        name_ru="Личный жетон",
        category="other",
        category_ru="Прочее",
        color="RANK_STALKER",
        amount=1,
        is_auctionable=False,
        is_personal=True,
    )
    evaluate_loot_entry(e4, commission_pct=5.0)
    assert e4.sell_channel == SELL_PERSONAL
    assert e4.best_total == 0.0

    summary = summarize_loot([e1, e2, e3, e4], commission_pct=5.0)
    assert summary.auction_count == 1
    assert summary.fence_count == 2
    assert summary.other_count == 1
    assert abs(summary.total_value - (475000.0 + 4280.0 + 2950.0)) < 1e-3
    assert abs(summary.total_weight - (0.2 + 1.0 + 1.5)) < 1e-6

    report = format_loot_report([e1, e2, e3, e4], summary, commission_pct=5.0)
    assert "Осколок" in report and "На аукцион" in report and "Скупщику" in report
    print("[loot_valuator & report] OK")


def test_compute_auction_and_fetch_entries_prices() -> None:
    now_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    cat = LootCatalog(
        parse_full_listing_entries(
            [
                {
                    "data": "/items/misc/vn3n7.json",
                    "icon": "/icons/misc/vn3n7.png",
                    "name": {"lines": {"ru": "Прототипы «Шепота»", "en": "Whisper Prototypes"}},
                    "color": "DEFAULT",
                    "status": {"state": "NONE"},
                }
            ]
        )
    )

    class _StubApi:
        def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            return {
                "prices": [
                    {"amount": 1, "price": 120000, "time": now_iso},
                    {"amount": 2, "price": 244000, "time": now_iso},
                    {"amount": 1, "price": 125000, "time": now_iso},
                    {"amount": 1, "price": 122000, "time": now_iso},
                ]
            }

        def get_lots(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            return {
                "total": 1,
                "lots": [
                    {
                        "amount": 1,
                        "buyoutPrice": 118000,
                        "endTime": (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat(),
                    }
                ],
            }

    gross, src, s24, s72 = compute_auction_unit_price(
        "vn3n7",
        "misc",
        0,
        0,
        _StubApi().get_history("ru", "vn3n7")["prices"],
        _StubApi().get_lots("ru", "vn3n7")["lots"],
        commission_pct=5.0,
    )
    assert gross == 118000.0 and src == "рынок/лоты"
    assert s24 == 4 and s72 == 4

    # History-only (no active lots) and overpriced lot must both use history median p50
    hist_only_p, hist_only_src, _, _ = compute_auction_unit_price(
        "vn3n7", "misc", 0, 0, _StubApi().get_history("ru", "vn3n7")["prices"], [], commission_pct=5.0
    )
    assert hist_only_p == 122000.0 and hist_only_src == "рынок"

    over_p, over_src, _, _ = compute_auction_unit_price(
        "vn3n7",
        "misc",
        0,
        0,
        _StubApi().get_history("ru", "vn3n7")["prices"],
        [{"amount": 1, "buyoutPrice": 500000}],
        commission_pct=5.0,
    )
    assert over_p == 122000.0 and over_src == "рынок"

    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        vc = VendorPriceCache(td / "vc.json")
        vc.set("vn3n7", 25000.0, 0.3)
        cache = DiskCache(td / "h.json", td / "d.json")
        entry = LootEntry(
            entry_id="e1",
            item_id="vn3n7",
            name_ru="Прототипы «Шепота»",
            category="misc",
            category_ru="Ресурсы и крафт",
            color="DEFAULT",
            amount=2,
            is_auctionable=True,
        )
        unrec = LootEntry(
            entry_id="u1",
            item_id="",
            name_ru="Не в базе EXBO",
            category="other",
            category_ru="Нет в базе",
            color="DEFAULT",
            amount=5,
            is_auctionable=False,
            is_unrecognized=True,
        )
        for force in (False, True):
            res = fetch_entries_prices(
                [entry, unrec],
                cat,
                vc,
                _StubApi(),  # type: ignore[arg-type]
                cache,
                None,
                mode="prod",
                region="ru",
                commission_pct=5.0,
                force_refresh=force,
            )
            assert res[0].sell_channel == SELL_AUCTION
            assert abs(res[0].best_total - (118000.0 * 0.95 * 2)) < 1e-3
            assert res[1].best_total == 0.0

        # Verify MonitorConfig auto-migration from v1 (0.50) -> v2 (0.68)
        cfg_path = td / "config.json"
        cfg_path.write_text(json.dumps({"loot_min_confidence": 0.5}), encoding="utf-8")
        migrated = MonitorConfig.load(cfg_path, credentials_path=td / "creds.json")
        assert migrated.loot_index_version == 2
        assert abs(migrated.loot_min_confidence - 0.68) < 1e-6

    print("[fetch_entries_prices & config migration] OK")


def _paste_icon(
    cell: np.ndarray,
    png_path: Path,
    bg_bgr: tuple[int, int, int] = (29, 27, 25),
    rarity_bar_bgr: tuple[int, int, int] | None = None,
) -> np.ndarray:
    out = np.full_like(cell, bg_bgr, dtype=np.uint8)
    raw = cv2.imread(str(png_path), cv2.IMREAD_UNCHANGED)
    assert raw is not None
    ch, cw = cell.shape[:2]
    pad = 4
    resized = cv2.resize(raw, (cw - 2 * pad, ch - 2 * pad), interpolation=cv2.INTER_AREA)
    if resized.shape[2] == 4:
        alpha = resized[:, :, 3:4].astype(np.float32) / 255.0
        fg = resized[:, :, :3].astype(np.float32)
        bg = out[pad : ch - pad, pad : cw - pad].astype(np.float32)
        out[pad : ch - pad, pad : cw - pad] = np.clip(fg * alpha + bg * (1.0 - alpha), 0, 255).astype(np.uint8)
    else:
        out[pad : ch - pad, pad : cw - pad] = resized[:, :, :3]
    if rarity_bar_bgr is not None:
        cv2.rectangle(out, (2, ch - 4), (cw - 3, ch - 2), rarity_bar_bgr, -1)
    # Draw dark grid border
    cv2.rectangle(out, (0, 0), (cw - 1, ch - 1), (36, 40, 50), 1)
    return out


def test_opencv_synthetic_inventory_recognition() -> None:
    base_dir = Path(__file__).resolve().parent
    icons_dir = base_dir / "data" / "icons"
    listing_path = base_dir / "data" / "listing_ru.json"
    if not icons_dir.is_dir() or not listing_path.is_file():
        print("[opencv recognition] SKIPPED (no data/icons or listing_ru.json)")
        return

    loot_cat = LootCatalog.load(listing_path)
    # Pick 3 real icons present on disk
    candidates = [p for p in sorted(icons_dir.glob("*.png")) if p.stem in loot_cat.by_id][:6]
    assert len(candidates) >= 3

    with tempfile.TemporaryDirectory() as tmp:
        idx = LootIconIndex.build_or_load(icons_dir, Path(tmp) / "idx.npz", loot_cat, force_rebuild=True)
        assert idx.size >= 3

        # Build a 4x3 synthetic 64x64 STALCRAFT inventory grid
        cell = 64
        cols, rows = 4, 3
        canvas = np.full((rows * cell, cols * cell, 3), (18, 21, 28), dtype=np.uint8)
        for r in range(rows):
            for c in range(cols):
                cv2.rectangle(canvas, (c * cell, r * cell), ((c + 1) * cell - 1, (r + 1) * cell - 1), (38, 42, 52), 1)

        # Slot (0,0): icon 0 with red rarity bar & stack 12x in top-right
        p0 = candidates[0]
        c0 = _paste_icon(np.zeros((cell, cell, 3), dtype=np.uint8), p0, rarity_bar_bgr=(40, 40, 220))
        cv2.putText(c0, "12x", (34, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (245, 245, 245), 1, cv2.LINE_AA)
        canvas[0:cell, 0:cell] = c0

        # Slot (2,1): icon 1 with green rarity bar & stack 45x in top-right
        p1 = candidates[1]
        c1 = _paste_icon(np.zeros((cell, cell, 3), dtype=np.uint8), p1, rarity_bar_bgr=(45, 200, 45))
        cv2.putText(c1, "45x", (34, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (245, 245, 245), 1, cv2.LINE_AA)
        canvas[cell : 2 * cell, 2 * cell : 3 * cell] = c1

        # Slot (1,2): icon 2 with neutral background
        p2 = candidates[2]
        c2 = _paste_icon(np.zeros((cell, cell, 3), dtype=np.uint8), p2)
        canvas[2 * cell : 3 * cell, cell : 2 * cell] = c2

        rects, meta = detect_inventory_grid(canvas)
        assert abs(meta["pitch"] - cell) <= 2
        assert len(rects) == 3

        slots, _ = recognize_screenshot_local(canvas, idx, loot_cat, min_confidence=0.45)
        matched_ids = {s.item_id for s in slots}
        tied_top_ids = {
            cid
            for s in slots
            for cid, sc in s.candidates
            if sc >= s.confidence - 1e-3
        } | matched_ids
        assert p0.stem in tied_top_ids
        assert p1.stem in tied_top_ids
        assert p2.stem in tied_top_ids

        # Direct rarity & stack quantity checks (both bottom-right fallback and top-right Nx)
        assert detect_cell_rarity(c0, None) == 4  # Red
        assert detect_cell_rarity(c1, None) == 1  # Green
        q12, _ = detect_cell_quantity(c0)
        q45, _ = detect_cell_quantity(c1)
        assert q12 == 12, f"Expected 12, got {q12}"
        assert q45 == 45, f"Expected 45, got {q45}"

        c_tr = _paste_icon(np.zeros((96, 96, 3), dtype=np.uint8), p2, (29, 27, 25))
        cv2.putText(c_tr, "24x", (60, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (240, 240, 240), 1, cv2.LINE_AA)
        q24, _ = detect_cell_quantity(c_tr)
        assert q24 == 24, f"Expected 24 from top-right, got {q24}"
    print("[opencv recognition] OK")


def test_wiki_loot_and_user_fence_prices() -> None:
    sample_html = (
        '<script>self.__next_f.push([1,"prefix[{\\"exbo_id\\":\\"FTTRhnGd\\",'
        '\\"category\\":\\"other/trash\\",\\"color\\":\\"DEFAULT\\",'
        '\\"name\\":{\\"key\\":\\"item.filler.valuable_14.name\\",\\"lines\\":{\\"ru\\":\\"Данные «Шепота»\\",\\"en\\":\\"Whisper Data\\"}}},'
        '{\\"exbo_id\\":\\"skin1234\\",\\"category\\":\\"other/skins\\",\\"color\\":\\"DEFAULT\\",'
        '\\"name\\":{\\"key\\":\\"item.camo.test\\",\\"lines\\":{\\"ru\\":\\"Краска Тест\\",\\"en\\":\\"Paint\\"}}}]suffix"])</script>'
    )
    parsed = parse_stalzone_wiki_other_html(sample_html)
    assert len(parsed) == 2 and parsed[0]["exbo_id"] == "FTTRhnGd"

    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        vc = VendorPriceCache(td / "vc.json")
        # Built-in verified fence prices work out of the box (including custom_bezoar)
        assert vc.get("custom_bezoar") == (80.0, 0.019)
        assert vc.get("kF5w8dfj") == (20000.0, 0.2)
        vc.set("FTTRhnGd", None, 0.2)
        vc.save()
        # Fallback to KNOWN_FENCE_PRICES when record has None base_price
        assert vc.get("FTTRhnGd") == (15000.0, 0.2)
        # User price always overrides built-in fallback
        vc.set_user_price("FTTRhnGd", 4500.0)
        vc2 = VendorPriceCache(td / "vc.json")
        assert vc2.get("FTTRhnGd") == (4500.0, 0.2)

    trash_entry = LootEntry(
        entry_id="t1",
        item_id="FTTRhnGd",
        name_ru="Данные «Шепота»",
        category="trash",
        category_ru="Хлам (Скупщик)",
        color="DEFAULT",
        amount=7,
        is_auctionable=False,
        vendor_unit=4500.0,
    )
    evaluate_loot_entry(trash_entry, commission_pct=5.0)
    assert trash_entry.sell_channel == SELL_FENCE
    assert abs(trash_entry.best_total - 31500.0) < 1e-3
    print("[wiki_loot & user_fence_prices] OK")


def test_real_screenshot_regression() -> None:
    app = QApplication.instance() or QApplication([])
    _ = app
    base_dir = Path(__file__).resolve().parent
    env_shot = os.environ.get("STALZONE_TEST_SCREENSHOT", "").strip()
    shot_path = Path(env_shot) if env_shot else (base_dir / "test_fixtures" / "sample_inventory.jpg")
    listing_path = base_dir / "data" / "listing_ru.json"
    wiki_path = base_dir / "data" / "stalzone_wiki_loot.json"
    if not shot_path.is_file() or not listing_path.is_file():
        print("[real screenshot regression] SKIPPED")
        return

    loot_cat = LootCatalog.load(listing_path, wiki_cache_path=wiki_path)
    img = cv2.imread(str(shot_path))
    assert img is not None
    rects, meta = detect_inventory_grid(img)
    assert abs(meta["pitch_x"] - 99.0) <= 2.0, meta
    assert abs(meta["pitch_y"] - 101.0) <= 2.0, meta
    spans = meta["spans"]
    assert spans.count((2, 2)) == 2, f"Expected 2 merged 2x2 items, got {spans}"
    assert (1, 2) in spans, f"Expected 1x2 merged item, got {spans}"
    assert len(rects) == 21, f"Expected 21 occupied slots, got {len(rects)}"

    icons_dir = base_dir / "data" / "icons"
    with tempfile.TemporaryDirectory() as tmp:
        idx = LootIconIndex.build_or_load(icons_dir, Path(tmp) / "idx_v2.npz", loot_cat, force_rebuild=True)
        slots, _ = recognize_screenshot_local(img, idx, loot_cat, min_confidence=0.68)
        assert len(slots) == 21
        matched = {s.item_id: s for s in slots if not s.is_unrecognized}
        expected_db = {"rrrz", "g0gp", "z7pn", "w732", "npp9", "vn3n7", "55olq", "pjqvd", "dry5g"}
        if all((icons_dir / f"{iid}.png").is_file() for iid in expected_db):
            missing = expected_db - set(matched.keys())
            assert not missing, f"Missed EXBO DB items: {missing}"
        if wiki_path.is_file():
            expected_wiki = {
                "FTTRhnGd", "kF5w8dfj", "iQt2o7wz", "rGXyBfEO",
                "custom_bezoar", "EjU0RVUv", "PGuLMxZD", "mQa1w5wX",
                "h8DbEcAu", "9W18dq9t",
            }
            if all((icons_dir / f"{iid}.png").is_file() for iid in expected_wiki):
                missing_w = expected_wiki - set(matched.keys())
                assert not missing_w, f"Missed wiki/custom trash items: {missing_w}"
                assert len(matched) == 21, f"Expected 21/21 recognized, got {len(matched)}"
                expected_qty = {
                    "FTTRhnGd": 7,
                    "kF5w8dfj": 5,
                    "iQt2o7wz": 34,
                    "rGXyBfEO": 11,
                    "custom_bezoar": 20,
                    "EjU0RVUv": 3,
                    "mQa1w5wX": 4,
                    "h8DbEcAu": 3,
                }
                for iid, exp_q in expected_qty.items():
                    assert matched[iid].amount == exp_q, f"{iid}: expected qty {exp_q}, got {matched[iid].amount}"
    print("[real screenshot regression] OK")


def test_qt_loot_tab_smoke() -> None:
    app = QApplication.instance() or QApplication([])
    base_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cfg = MonitorConfig(mode="demo", region="ru")
        cfg_path = tmp_dir / "config.json"
        cred_path = tmp_dir / "credentials.json"
        cfg.save(cfg_path, credentials_path=cred_path)

        # Verify secret key is stored in credentials.json, never config.json
        cfg.loot_vision_api_key = "secret-test-key"
        cfg.save(cfg_path, credentials_path=cred_path)
        raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "loot_vision_api_key" not in raw_cfg
        raw_cred = json.loads(cred_path.read_text(encoding="utf-8"))
        assert raw_cred["loot_vision_api_key"] == "secret-test-key"

        listing_path = base_dir / "data" / "listing_ru.json"
        cat = ItemCatalog.load(listing_path) if listing_path.is_file() else ItemCatalog([])
        cache = DiskCache(tmp_dir / "history.json", tmp_dir / "dead.json")
        api = StalzoneApiClient(mode="demo")

        win = QtMonitorWindow(
            cfg,
            cfg_path,
            cat,
            api,
            cache,
            check_updates_on_start=False,
            credentials_path=cred_path,
        )
        win.switch_page("loot")
        assert win._active_page == "loot"
        assert win._tab_loot.isChecked()

        entry = win.loot_page.add_manual_entry("40vn", amount=3)
        if entry is not None:
            from ui_helpers import fmt_rub

            entry.vendor_unit = 428.0
            entry.auction_gross_unit = 1500.0
            entry.sales_24h = 10
            entry.sales_72h = 30
            entry.price_loading = False
            evaluate_loot_entry(entry, commission_pct=5.0)
            win.loot_page._render_table_and_summary()
            assert fmt_rub(4275) in win.loot_page._kpi_auc_val.text()
            win.loot_page._copy_report()
            assert "Аммиак" in app.clipboard().text()

        win._shutdown_before_exit()
        win.close()
    print("[qt_loot_tab smoke] OK")


def test_audit_regressions_loot_and_vision() -> None:
    from loot_catalog import BUILTIN_CUSTOM_LOOT
    from loot_recognizer import recognize_screenshot_vision

    # 1. Local asset custom_bezoar copies into fresh icons_dir without network
    with tempfile.TemporaryDirectory() as tmp:
        icons_dir = Path(tmp) / "icons"
        cat = LootCatalog(list(BUILTIN_CUSTOM_LOOT))
        dl, tot = LootIconIndex.download_missing_icons(cat, icons_dir, categories=("trash",))
        assert tot == 1 and dl == 1
        assert (icons_dir / "custom_bezoar.png").is_file()

    # 2. Vision API uses header auth (no key in URL params) and handles empty candidates safely
    cat2 = LootCatalog(
        parse_full_listing_entries(
            [
                {
                    "data": "/items/misc/40vn.json",
                    "icon": "/icons/misc/40vn.png",
                    "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
                    "color": "DEFAULT",
                    "status": {"state": "NON_DROP"},
                }
            ]
        )
    )
    captured_kwargs: dict = {}

    class _MockResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self) -> dict:
            return self._payload

    def _fake_post_ok(_url, **kwargs):
        captured_kwargs.update(kwargs)
        return _MockResp(
            200,
            {"candidates": [{"content": {"parts": [{"text": '[{"name": "Аммиак", "quantity": 4}]'}]}}]},
        )

    with patch("loot_recognizer.requests.post", side_effect=_fake_post_ok):
        slots = recognize_screenshot_vision(b"PNG", cat2, provider="gemini", api_key="secret-123")
        assert len(slots) == 1 and slots[0].item_id == "40vn" and slots[0].amount == 4
        assert "params" not in captured_kwargs
        assert captured_kwargs["headers"]["x-goog-api-key"] == "secret-123"

    def _fake_post_empty(_url, **_kwargs):
        return _MockResp(200, {"candidates": []})

    with patch("loot_recognizer.requests.post", side_effect=_fake_post_empty):
        try:
            recognize_screenshot_vision(b"PNG", cat2, provider="gemini", api_key="secret-123")
            raise AssertionError("Expected RuntimeError on empty candidates")
        except RuntimeError as exc:
            assert "пустой ответ" in str(exc)

    print("[audit regressions loot & vision] OK")


def test_unicode_bundle_and_recognition_robustness() -> None:
    import shutil

    base_dir = Path(__file__).resolve().parent
    icons_dir = base_dir / "data" / "icons"
    listing_path = base_dir / "data" / "listing_ru.json"
    wiki_path = base_dir / "data" / "stalzone_wiki_loot.json"
    bundled_npz = base_dir / "assets" / "loot_bundle" / "loot_icon_index.npz"
    if not icons_dir.is_dir() or not listing_path.is_file() or not bundled_npz.is_file():
        print("[unicode bundle & robustness] SKIPPED")
        return

    loot_cat = LootCatalog.load(listing_path, wiki_cache_path=wiki_path)
    sample_pngs = [p for p in sorted(icons_dir.glob("*.png")) if p.stem in loot_cat.by_id][:4]
    assert len(sample_pngs) >= 2

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Cyrillic/Unicode path for build_or_load (PNGs + .npz)
        cyr_dir = Path(tmp) / "тест_кириллица" / "иконки"
        cyr_dir.mkdir(parents=True, exist_ok=True)
        for sp in sample_pngs:
            shutil.copyfile(sp, cyr_dir / sp.name)
        cyr_idx_path = Path(tmp) / "тест_кириллица" / "индекс_v3.npz"
        idx_cyr = LootIconIndex.build_or_load(cyr_dir, cyr_idx_path, loot_cat, force_rebuild=True)
        assert idx_cyr.size == len(sample_pngs)
        assert cyr_idx_path.is_file()
        idx_cyr_reload = LootIconIndex.build_or_load(
            cyr_dir,
            cyr_idx_path,
            loot_cat,
            bundled_index_path=Path(tmp) / "no_bundle.npz",
        )
        assert idx_cyr_reload.size == len(sample_pngs)

        # 2. Fresh empty icons_dir loads bundled v3 .npz index with 0 PNGs on disk
        empty_icons = Path(tmp) / "fresh_empty_icons"
        empty_icons.mkdir(parents=True, exist_ok=True)
        fresh_idx = LootIconIndex.build_or_load(
            empty_icons,
            Path(tmp) / "fresh_cache.npz",
            loot_cat,
            bundled_index_path=bundled_npz,
        )
        assert fresh_idx.size >= 1500

    # 3. Artefact matching over bright colored rarity glow backgrounds + shifted gamma
    art_items = [
        it for it in loot_cat.items
        if it.category == "artefact" and (icons_dir / f"{it.item_id}.png").is_file()
    ][:5]
    if art_items:
        idx_full = LootIconIndex.build_or_load(icons_dir, bundled_npz, loot_cat)
        glow_colors = [
            (40, 190, 40),   # green
            (200, 120, 30),  # blue
            (180, 50, 170),  # purple
            (45, 45, 210),   # red
            (35, 185, 220),  # gold
        ]
        for it, glow_bgr in zip(art_items, glow_colors):
            cell = np.zeros((72, 72, 3), dtype=np.uint8)
            patch = _paste_icon(cell, icons_dir / f"{it.item_id}.png", bg_bgr=glow_bgr, rarity_bar_bgr=glow_bgr)
            # Also shift brightness (+18) to simulate Reshade/gamma differences
            patch_gamma = np.clip(patch.astype(np.int16) + 18, 0, 255).astype(np.uint8)
            matches = idx_full.match_patch(patch_gamma, top_k=5)
            assert matches and matches[0][0] == it.item_id, f"Expected {it.item_id}, got {matches[:3]}"

    # 4. Adaptive dark-gap grid detection with elevated gamma (border gray ~32)
    cell_sz = 64
    cols, rows = 3, 2
    grid_img = np.full((rows * cell_sz, cols * cell_sz, 3), (42, 44, 48), dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            cv2.rectangle(
                grid_img,
                (c * cell_sz, r * cell_sz),
                ((c + 1) * cell_sz - 1, (r + 1) * cell_sz - 1),
                (32, 32, 32),
                2,
            )
    grid_img[0:cell_sz, 0:cell_sz] = _paste_icon(
        np.zeros((cell_sz, cell_sz, 3), dtype=np.uint8), sample_pngs[0], bg_bgr=(44, 44, 46)
    )
    grid_img[cell_sz : 2 * cell_sz, 2 * cell_sz : 3 * cell_sz] = _paste_icon(
        np.zeros((cell_sz, cell_sz, 3), dtype=np.uint8), sample_pngs[1], bg_bgr=(44, 44, 46)
    )
    rects, meta = detect_inventory_grid(grid_img)
    assert abs(meta["pitch"] - cell_sz) <= 3, meta
    assert len(rects) == 2, f"Expected 2 occupied cells, got {len(rects)}"

    # 5. Quantity OCR does not hallucinate counts on bright top-right icon pixels without 'x'
    fake_cell = np.full((80, 80, 3), (29, 27, 25), dtype=np.uint8)
    cv2.rectangle(fake_cell, (54, 6), (62, 22), (245, 245, 245), -1)
    cv2.rectangle(fake_cell, (66, 6), (74, 22), (245, 245, 245), -1)
    q_fake, _ = detect_cell_quantity(fake_cell)
    assert q_fake == 1, f"Expected 1 (no false count), got {q_fake}"

    print("[unicode bundle & robustness] OK")


def test_buyout_table_prices() -> None:
    from loot_catalog import (
        BUYOUT_TABLE_PRICES,
        BUYOUT_TABLE_QLT_PRICES,
        get_buyout_table_price,
    )

    assert len(BUYOUT_TABLE_PRICES) == 81
    assert "dm6l2" in BUYOUT_TABLE_QLT_PRICES
    assert [get_buyout_table_price("dm6l2", q) for q in range(1, 6)] == [
        1100.0,
        2000.0,
        5000.0,
        10000.0,
        20000.0,
    ]
    assert get_buyout_table_price("40vn") == 10000.0
    assert get_buyout_table_price("rjvwy") == 700000.0
    assert get_buyout_table_price("gnpr5") == 140000.0
    assert get_buyout_table_price("z3ozm") == 3990.0
    assert get_buyout_table_price("17k6") == 5000.0

    now_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    cat = LootCatalog(
        parse_full_listing_entries(
            [
                {
                    "data": "/items/misc/40vn.json",
                    "icon": "/icons/misc/40vn.png",
                    "name": {"lines": {"ru": "Аммиак", "en": "Ammonia"}},
                    "color": "DEFAULT",
                    "status": {"state": "NONE"},
                },
                {
                    "data": "/items/artefact/other/dm6l2.json",
                    "icon": "/icons/artefact/other/dm6l2.png",
                    "name": {"lines": {"ru": "Протоартефакт", "en": "Protoartifact"}},
                    "color": "DEFAULT",
                    "status": {"state": "NONE"},
                },
            ]
        )
    )

    class _StubApi:
        def get_history(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            if item_id == "40vn":
                return {
                    "prices": [
                        {"amount": 1, "price": 15000, "time": now_iso},
                        {"amount": 1, "price": 15000, "time": now_iso},
                        {"amount": 1, "price": 15000, "time": now_iso},
                    ]
                }
            return {"prices": []}

        def get_lots(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            return {"total": 0, "lots": []}

    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        vc = VendorPriceCache(td / "vc.json")
        cache = DiskCache(td / "h.json", td / "d.json")

        e_amm = LootEntry(
            entry_id="a1",
            item_id="40vn",
            name_ru="Аммиак",
            category="misc",
            category_ru="Ресурсы и крафт",
            color="DEFAULT",
            amount=2,
            is_auctionable=True,
        )
        e_proto = LootEntry(
            entry_id="p1",
            item_id="dm6l2",
            name_ru="Протоартефакт",
            category="artefact",
            category_ru="Артефакты",
            color="DEFAULT",
            amount=1,
            qlt=4,
            is_auctionable=True,
        )

        # In demo mode: uses buyout table prices cleanly without fake Demo API auction prices
        res_demo = fetch_entries_prices(
            [e_amm, e_proto],
            cat,
            vc,
            _StubApi(),  # type: ignore[arg-type]
            cache,
            None,
            mode="demo",
            region="ru",
            commission_pct=5.0,
        )
        assert res_demo[0].sell_channel == SELL_FENCE and res_demo[0].best_unit == 10000.0
        assert res_demo[1].sell_channel == SELL_FENCE and res_demo[1].best_unit == 10000.0

        # In prod mode: compares auction net (15000 * 0.95 = 14250) vs buyout table (10000) -> auction wins
        e_amm_prod = LootEntry(
            entry_id="a2",
            item_id="40vn",
            name_ru="Аммиак",
            category="misc",
            category_ru="Ресурсы и крафт",
            color="DEFAULT",
            amount=2,
            is_auctionable=True,
        )
        res_prod = fetch_entries_prices(
            [e_amm_prod],
            cat,
            vc,
            _StubApi(),  # type: ignore[arg-type]
            cache,
            None,
            mode="prod",
            region="ru",
            commission_pct=5.0,
            force_refresh=True,
        )
        assert res_prod[0].sell_channel == SELL_AUCTION
        assert abs(res_prod[0].best_unit - 14250.0) < 1e-3

        # User price override takes precedence over buyout table
        vc.set_user_price("40vn", 7777.0)
        e_amm_user = LootEntry(
            entry_id="a3",
            item_id="40vn",
            name_ru="Аммиак",
            category="misc",
            category_ru="Ресурсы и крафт",
            color="DEFAULT",
            amount=1,
            is_auctionable=True,
        )
        res_user = fetch_entries_prices(
            [e_amm_user],
            cat,
            vc,
            _StubApi(),  # type: ignore[arg-type]
            cache,
            None,
            mode="demo",
            region="ru",
            commission_pct=5.0,
        )
        assert res_user[0].vendor_unit == 7777.0
        assert res_user[0].best_unit == 7777.0

    print("[buyout table prices] OK")


def test_multires_8x7_grid_no_harmonic_merging() -> None:
    base_dir = Path(__file__).resolve().parent
    icons_dir = base_dir / "data" / "icons"
    if not icons_dir.is_dir():
        print("[multires 8x7 grid] SKIPPED")
        return
    icons = sorted(icons_dir.glob("*.png"))[:56]
    assert len(icons) >= 10
    for cell in (48, 56, 64, 72, 84, 96):
        cols, rows = 8, 7
        canvas = np.full((rows * cell, cols * cell, 3), (18, 21, 28), dtype=np.uint8)
        for r in range(rows):
            for c in range(cols):
                p = icons[(r * cols + c) % len(icons)]
                patch = _paste_icon(np.zeros((cell, cell, 3), dtype=np.uint8), p, bg_bgr=(29, 27, 25))
                cv2.rectangle(patch, (0, 0), (cell - 1, cell - 1), (12, 12, 14), 2)
                canvas[r * cell : (r + 1) * cell, c * cell : (c + 1) * cell] = patch
        rects, meta = detect_inventory_grid(canvas)
        assert abs(meta["pitch_x"] - cell) <= 2.5, f"cell={cell}, meta={meta}"
        assert abs(meta["pitch_y"] - cell) <= 2.5, f"cell={cell}, meta={meta}"
        assert meta["occupied"] == 56, f"cell={cell}, occupied={meta['occupied']}, spans={meta['spans'][:8]}"
    print("[multires 8x7 grid] OK")


def test_upgraded_non_artefact_sales_24h_fallback() -> None:
    now_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    # History only has +0 sales, querying +10 upgraded weapon must return sales_24h == 0 (not total_24h)
    hist_plus0 = [{"amount": 1, "price": 500000, "time": now_iso, "additional": {"ptn": 0}} for _ in range(6)]
    lots_plus10 = [{"amount": 1, "buyoutPrice": 600000, "additional": {"ptn": 10}}]
    _gross, _src, s24, _s72 = compute_auction_unit_price(
        "w1",
        "weapon",
        0,
        10,
        hist_plus0,
        lots_plus10,
        commission_pct=5.0,
    )
    assert s24 == 0, f"Expected 0 sales_24h for unseen +10 upgrade tier, got {s24}"
    print("[upgraded non-artefact sales_24h fallback] OK")


def test_artifact_quality_contrast_and_feature_cache() -> None:
    from qt_loot import _artifact_combo_qss, _artifact_quality_style

    seen_borders: set[str] = set()
    for qlt in range(6):
        st = _artifact_quality_style(qlt)
        assert int(st["row_alpha"]) >= 40, f"Low contrast row alpha for qlt={qlt}"
        assert int(st["badge_alpha"]) >= 68, f"Low contrast badge alpha for qlt={qlt}"
        bd = str(st["border"])
        assert bd.startswith("#") and bd not in seen_borders
        seen_borders.add(bd)
        qss = _artifact_combo_qss(qlt)
        assert "border: 2px solid" in qss and bd in qss

    # Verify LootIconIndex lazy template feature caching
    from loot_recognizer import HAS_CV2, LootIconIndex
    if not HAS_CV2:
        return
    import numpy as np

    raw = np.full((1, 48, 48, 3), 80, dtype=np.uint8)
    raw[0, 12:36, 12:36, 2] = 200
    masks = np.ones((1, 48, 48), dtype=np.uint8)
    idx = LootIconIndex(
        item_ids=["art_test"],
        comp_vecs=np.zeros((1, 48 * 48 * 3), dtype=np.float32),
        grad_vecs=np.zeros((1, 48 * 48), dtype=np.float32),
        raw_comps=raw,
        masks=masks,
    )
    f1 = idx._get_template_features(0)
    f2 = idx._get_template_features(0)
    assert f1 is f2, "Expected cached template feature tuple"
    print("[artifact quality contrast & feature cache] OK")


if __name__ == "__main__":
    test_loot_catalog_and_vendor_cache()
    test_loot_valuator_and_report()
    test_compute_auction_and_fetch_entries_prices()
    test_wiki_loot_and_user_fence_prices()
    test_opencv_synthetic_inventory_recognition()
    test_real_screenshot_regression()
    test_qt_loot_tab_smoke()
    test_audit_regressions_loot_and_vision()
    test_unicode_bundle_and_recognition_robustness()
    test_buyout_table_prices()
    test_multires_8x7_grid_no_harmonic_merging()
    test_upgraded_non_artefact_sales_24h_fallback()
    test_artifact_quality_contrast_and_feature_cache()
    print("ALL LOOT TESTS PASSED")
