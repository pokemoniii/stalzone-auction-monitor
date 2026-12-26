"""Offline unit and Qt smoke tests for the STALCRAFT Build Calculator."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from build_catalog import (
    ArmorDef,
    ArtifactDef,
    BuffDef,
    BuildCatalog,
    ContainerDef,
    parse_build_item_json,
)
from build_engine import (
    ArtifactSlot,
    BuildConfig,
    ExtraStatBonus,
    calculate_artifact_stats,
    calculate_build_stats,
    clamp_percent_to_quality,
    compare_builds,
    fetch_build_artifact_prices,
    get_artifact_extra_stat_options,
    load_builds,
    quality_for_percent,
    save_builds,
)
from catalog import ItemCatalog
from icon_loader import ItemIconLoader
from monitor import MonitorConfig
from qt_builds import BuffPickerDialog, BuildCompareDialog, ItemPickerDialog, QtBuildCalculatorPage


def _sample_catalog(tmp: Path) -> BuildCatalog:
    cat = BuildCatalog(listing_path=tmp / "listing.json", cache_path=tmp / "build_items_cache.json")

    atom_raw = {
        "color": "DEFAULT",
        "name": {"lines": {"ru": "Атом"}},
        "status": {"state": "NON_DROP"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {"type": "numeric", "name": {"key": "core.tooltip.info.weight"}, "value": 0.1},
                    {
                        "type": "range",
                        "name": {"key": "stalker.artefact_properties.factor.health_bonus", "lines": {"ru": "Живучесть"}},
                        "min": 0.85,
                        "max": 1.0,
                        "formatted": {"value": {"ru": "[+0,85%; +1%]"}},
                    },
                    {
                        "type": "range",
                        "name": {"key": "stalker.artefact_properties.factor.radiation_accumulation", "lines": {"ru": "Радиация"}},
                        "min": -25.6,
                        "max": -21.76,
                        "formatted": {"value": {"ru": "[-25,6; -21,76]"}},
                    },
                ],
            }
        ],
    }
    shard_raw = {
        "color": "DEFAULT",
        "name": {"lines": {"ru": "Осколок"}},
        "status": {"state": "NON_DROP"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {
                        "type": "range",
                        "name": {"key": "stalker.artefact_properties.factor.health_bonus", "lines": {"ru": "Живучесть"}},
                        "min": 1.615,
                        "max": 1.9,
                        "formatted": {"value": {"ru": "[+1,62%; +1,9%]"}},
                    },
                    {
                        "type": "range",
                        "name": {"key": "stalker.artefact_properties.factor.biological_accumulation", "lines": {"ru": "Биозаражение"}},
                        "min": 42.5,
                        "max": 50.0,
                        "formatted": {"value": {"ru": "[+42,5; +50]"}},
                    },
                ],
            }
        ],
    }
    cont_raw = {
        "color": "RANK_MASTER",
        "name": {"lines": {"ru": "Контейнер «Берлога-6»"}},
        "status": {"state": "PERSONAL_ON_USE"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.stat_name.inner_protection"}, "value": 80.0},
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.stat_name.effectiveness"}, "value": 110.0},
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.info.size"}, "value": 6.0},
                ],
            }
        ],
    }
    armor_raw = {
        "color": "RANK_MASTER",
        "name": {"lines": {"ru": "Бронекостюм «Центурион»"}},
        "status": {"state": "PERSONAL_ON_USE"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {"type": "numeric", "name": {"key": "stalker.artefact_properties.factor.bullet_dmg_factor"}, "value": 200.0},
                    {"type": "numeric", "name": {"key": "stalker.artefact_properties.factor.speed_modifier"}, "value": -5.0},
                ],
            }
        ],
    }
    buff_raw = {
        "color": "RANK_VETERAN",
        "name": {"lines": {"ru": "Эпинефрин"}},
        "status": {"state": "NON_DROP"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {"type": "numeric", "name": {"key": "stalker.tooltip.medicine.info.duration"}, "value": 270.0},
                    {"type": "numeric", "name": {"key": "stalker.artefact_properties.factor.speed_modifier"}, "value": 2.0},
                    {"type": "numeric", "name": {"key": "stalker.artefact_properties.factor.heal_efficiency"}, "value": 15.0},
                ],
            }
        ],
    }

    for iid, dp, raw in (
        ("wg53", "/items/artefact/electrophysical/wg53.json", atom_raw),
        ("5rwq", "/items/artefact/electrophysical/5rwq.json", shard_raw),
        ("g35n", "/items/containers/g35n.json", cont_raw),
        ("4ql1r", "/items/armor/combat/4ql1r.json", armor_raw),
        ("vjy3n", "/items/supply/medicine/vjy3n.json", buff_raw),
    ):
        parsed = parse_build_item_json(iid, dp, f"/icons/{iid}.png", raw)
        assert parsed is not None
        cat.add_item(parsed)

    bp_raw = {
        "color": "RANK_LEGEND",
        "name": {"lines": {"ru": "Рюкзак «Хитин»"}},
        "status": {"state": "PERSONAL_ON_USE"},
        "infoBlocks": [
            {
                "type": "list",
                "elements": [
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.stat_name.inner_protection"}, "value": 60.0},
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.stat_name.effectiveness"}, "value": 115.0},
                    {"type": "numeric", "name": {"key": "stalker.tooltip.backpack.info.size"}, "value": 6.0},
                    {"type": "numeric", "name": {"key": "stalker.artefact_properties.factor.max_weight_bonus"}, "value": 47.0},
                ],
            }
        ],
    }
    bp = parse_build_item_json("yq90", "/items/backpacks/yq90.json", "/icons/yq90.png", bp_raw)
    assert bp is not None and isinstance(bp, ContainerDef) and bp.is_backpack is True
    cat.add_item(bp)

    return cat


def test_build_catalog_parsing_and_cache() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cat = _sample_catalog(tmp)
        atom = cat.get_artifact("wg53")
        assert isinstance(atom, ArtifactDef)
        assert atom.stats[0].base_100 == 1.0
        assert atom.stats[1].base_100 == -25.6

        cont = cat.get_container("g35n")
        assert isinstance(cont, ContainerDef)
        assert cont.capacity == 6 and cont.inner_protection == 80.0 and cont.effectiveness == 110.0

        arm = cat.get_armor("4ql1r")
        assert isinstance(arm, ArmorDef) and arm.stats["bullet_dmg_factor"] == 200.0

        bf = cat.get_buff("vjy3n")
        assert isinstance(bf, BuffDef) and bf.stats["heal_efficiency"] == 15.0

        cat.save_to_disk()
        cat2 = BuildCatalog(listing_path=tmp / "listing.json", cache_path=tmp / "build_items_cache.json")
        loaded = cat2.load_from_disk()
        assert loaded == 6
        assert cat2.get_artifact("5rwq") is not None
        # Tier-descending sort: Legend backpack yq90 comes before Master container g35n
        conts = cat2.list_containers()
        assert conts[0].item_id == "yq90" and conts[1].item_id == "g35n"
    print("[test_build_catalog_parsing_and_cache] OK")


def test_build_engine_math_and_comparison() -> None:
    with tempfile.TemporaryDirectory() as td:
        cat = _sample_catalog(Path(td))
        assert quality_for_percent(100.0) == 0
        assert quality_for_percent(115.0) == 1
        assert quality_for_percent(130.0) == 2
        assert quality_for_percent(135.0) == 3
        assert quality_for_percent(145.0) == 3
        assert quality_for_percent(160.0) == 4
        assert quality_for_percent(175.0) == 5
        assert clamp_percent_to_quality(150.0, 2) == 130.0

        shard = cat.get_artifact("5rwq")
        assert shard is not None
        slot = ArtifactSlot(
            item_id="5rwq",
            quality=3,
            percent=140.0,
            upgrade=10,
            extra_stats=[
                ExtraStatBonus("health_bonus", 1.0),
                ExtraStatBonus("bullet_dmg_factor", 10.0),
                ExtraStatBonus("speed_modifier", 5.0),  # locked at +10 (only 2 unlocked)
            ],
        )
        contrib = calculate_artifact_stats(slot, shard, effectiveness_pct=110.0, inner_protection_pct=80.0)
        # health_bonus = 1.9 * 1.4 * 1.2 * 1.1 + 1.0 * 1.1 = 3.5112 + 1.1 = 4.6112
        assert abs(contrib["health_bonus"] - 4.6112) < 1e-4
        # biological_accumulation = 50.0 * 1.4 * (1 - 0.8) = 14.0
        assert abs(contrib["biological_accumulation"] - 14.0) < 1e-4
        assert abs(contrib["bullet_dmg_factor"] - 11.0) < 1e-4
        assert "speed_modifier" not in contrib

        b1 = BuildConfig(
            id="b1",
            name="Build A",
            container_id="g35n",
            slots=[slot, None, None, None, None, None],
            armor_id="4ql1r",
            armor_upgrade=10,
            buff_ids=["vjy3n"],
        )
        res1 = calculate_build_stats(b1, cat)
        # armor bullet_dmg_factor = 200 * (1 + 0.022*10) = 244.0 + 11.0 = 255.0
        assert abs(res1.bullet_res - 255.0) < 1e-4
        assert abs(res1.move_speed - 97.0) < 1e-4  # 100 - 5 + 2
        assert "biological_accumulation" in res1.active_debuffs

        b2 = BuildConfig(id="b2", name="Build B", container_id="g35n", armor_id="4ql1r", armor_upgrade=0)
        res2 = calculate_build_stats(b2, cat)
        cmp = compare_builds(res2, 1_000_000, res1, 5_000_000)
        assert cmp.price_diff == 4_000_000
        ehp_row = next(r for r in cmp.rows if r.key == "_ehp")
        assert ehp_row.delta > 0 and ehp_row.is_improvement is True
    print("[test_build_engine_math_and_comparison] OK")


def test_artifact_pricing_min_buyout() -> None:
    class _FakeApi:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_lots(self, region: str, item_id: str, limit: int = 200, stop_event=None) -> dict:
            self.calls.append(item_id)
            if item_id == "5rwq":
                return {
                    "lots": [
                        {"buyoutPrice": 0, "amount": 1, "additional": {"qlt": 3, "ptn": 15}},  # bid-only ignored
                        {"buyoutPrice": 12_000_000, "amount": 1, "additional": {"qlt": 3, "ptn": 15}},
                        {"buyoutPrice": 9_500_000, "amount": 1, "additional": {"qlt": 3, "ptn": 15}},
                        {"buyoutPrice": 4_000_000, "amount": 1, "additional": {"qlt": 3, "ptn": 0}},
                    ]
                }
            return {"lots": [{"buyoutPrice": 2_000_000, "amount": 1, "additional": {"qlt": 1, "ptn": 0}}]}

    with tempfile.TemporaryDirectory() as td:
        cat = _sample_catalog(Path(td))
        api = _FakeApi()
        build = BuildConfig(
            container_id="g35n",
            slots=[
                ArtifactSlot("5rwq", quality=3, percent=135.0, upgrade=15),
                ArtifactSlot("5rwq", quality=3, percent=138.0, upgrade=15),
                ArtifactSlot("wg53", quality=2, percent=120.0, upgrade=5),
                None,
                None,
                None,
            ],
        )
        summary = fetch_build_artifact_prices(build, cat, api, "ru")  # type: ignore[arg-type]
        # Two identical 5rwq items should only trigger 1 get_lots call for 5rwq.
        assert api.calls == ["5rwq", "wg53"]
        assert summary.total_artifacts == 3
        assert summary.priced_count == 2
        # Two identical 5rwq slots must consume distinct sorted lots: 9_500_000 + 12_000_000 = 21_500_000.
        assert summary.total_buyout == 21_500_000
        assert summary.quotes[0].min_buyout == 9_500_000
        assert summary.quotes[1].min_buyout == 12_000_000
        assert summary.missing_slots == [2]
        assert summary.quotes[0].lots_count == 2
        assert summary.quotes[2].min_buyout is None
    print("[test_artifact_pricing_min_buyout] OK")


def test_builds_persistence() -> None:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "builds.json"
        b1 = BuildConfig(
            name="Скорость",
            container_id="g35n",
            slots=[ArtifactSlot("wg53", quality=2, percent=122.5, upgrade=5), None],
            armor_id="4ql1r",
            armor_upgrade=15,
            buff_ids=["vjy3n"],
        )
        save_builds(p, [b1])
        loaded = load_builds(p)
        assert len(loaded) == 1
        assert loaded[0].name == "Скорость"
        assert loaded[0].slots[0] is not None and loaded[0].slots[0].percent == 122.5
        assert loaded[0].armor_upgrade == 15
    print("[test_builds_persistence] OK")


def test_qt_builds_page_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bcat = _sample_catalog(tmp)
        icat = ItemCatalog()
        icon_loader = ItemIconLoader(icat, tmp / "icons")
        opened_market: list[tuple[str, tuple[int, int] | None]] = []

        class _DummyApi:
            def get_lots(self, *_a, **_kw):
                return {"lots": []}

        page = QtBuildCalculatorPage(
            config=MonitorConfig(),
            catalog=bcat,
            api=_DummyApi(),  # type: ignore[arg-type]
            icon_loader=icon_loader,
            data_dir=tmp,
            on_status=lambda _s: None,
            on_ensure_credentials=lambda: True,
            on_open_in_market=lambda iid, tier: opened_market.append((iid, tier)),
        )
        page.current_build.container_id = "g35n"
        page.current_build.armor_id = "4ql1r"
        page.current_build.armor_upgrade = 10
        page.current_build.slots[0] = ArtifactSlot("5rwq", quality=3, percent=140.0, upgrade=10)
        page._refresh_all()

        page._open_selected_in_market()
        assert opened_market == [("5rwq", (3, 10))]

        dlg = BuildCompareDialog(page._builds, bcat, page._prices_by_build)
        assert bool(dlg.windowFlags() & Qt.FramelessWindowHint)
        dlg.refresh()
        assert dlg._table.rowCount() >= 3
        dlg.close()

        bdlg = BuffPickerDialog(bcat, icon_loader, [])
        assert bool(bdlg.windowFlags() & Qt.FramelessWindowHint)
        assert bdlg._list.count() == 1
        bdlg._list.item(0).setCheckState(bdlg._list.item(0).checkState().Checked)
        assert bdlg.selected_buff_ids == ["vjy3n"]
        bdlg.close()

        # Verify ItemPickerDialog positive/negative stat filtering & sorting
        idlg = ItemPickerDialog("Артефакты", "artefact", bcat, icon_loader)
        assert bool(idlg.windowFlags() & Qt.FramelessWindowHint)
        assert idlg._list.count() == 2
        idx_hb = idlg._pos_cb.findData("health_bonus")
        assert idx_hb > 0
        idlg._pos_cb.setCurrentIndex(idx_hb)
        # Shard (5rwq, health 1.9) should sort before Atom (wg53, health 1.0)
        assert idlg._list.item(0).data(256) == "5rwq"
        idlg.close()

        # Verify quality preset 130 sets Special (quality=2)
        page._set_quality_preset(2, 130.0)
        assert page.current_build.slots[0].quality == 2
        assert page.current_build.slots[0].percent == 130.0

        # Verify Opal (rn1z) exact 3 predefined extra stats
        opal = parse_build_item_json(
            "rn1z",
            "/items/artefact/thermal/rn1z.json",
            "/icons/rn1z.png",
            {
                "color": "DEFAULT",
                "name": {"lines": {"ru": "Опал"}},
                "status": {"state": "NON_DROP"},
                "infoBlocks": [{"type": "list", "elements": []}],
            },
        )
        assert opal is not None and isinstance(opal, ArtifactDef)
        opal_opts = get_artifact_extra_stat_options(opal, 130.0, 15)
        assert [o.stat_key for o in opal_opts] == ["stamina_bonus", "bullet_dmg_factor", "stopping_protection"]

        # Verify per-artifact extra stat pool excludes duplicates in dropdown
        shard = bcat.get_artifact("5rwq")
        assert shard is not None
        opts = get_artifact_extra_stat_options(shard, 140.0, 10)
        assert any(o.stat_key == "health_bonus" for o in opts)
        page.current_build.slots[0].extra_stats = [ExtraStatBonus("health_bonus", 0.0)]
        page._refresh_artifact_editor()
        assert page._extra_add_cb.findData("health_bonus") == -1

        # Verify +10 does NOT auto-fill extra stats, while +15 auto-fills all 3
        page.current_build.slots[0].extra_stats = []
        page._upg_spin.setValue(10)
        assert len(page.current_build.slots[0].extra_stats) == 0
        page._upg_spin.setValue(15)
        assert len(page.current_build.slots[0].extra_stats) == 3

        page.shutdown()
        icon_loader.shutdown()
    print("[test_qt_builds_page_smoke] OK")


def test_corrupted_build_isolation_and_color_hex() -> None:
    import json
    from qt_builds import _item_color_hex

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "builds.json"
        p.write_text(
            json.dumps(
                {
                    "builds": [
                        {"id": "good1", "name": "Рабочая", "container_id": "g35n", "slots": []},
                        {"id": "bad1", "name": "Битая", "slots": "not_a_list", "armor_upgrade": "oops"},
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        loaded = load_builds(p)
        assert any(b.id == "good1" for b in loaded), f"Expected good build preserved, got {loaded}"

    for cat_key, color_key in (
        ("armor", "RANK_MASTER"),
        ("containers", "RANK_LEGEND"),
        ("artefact", "DEFAULT"),
        ("supply", "RANK_VETERAN"),
        ("unknown", None),
    ):
        hx = _item_color_hex(cat_key, color_key)
        assert isinstance(hx, str) and hx.startswith("#") and len(hx) in (4, 7)
    print("[test_corrupted_build_isolation_and_color_hex] OK")


def test_auto_fill_extra_stats_thresholds() -> None:
    from build_catalog import ArtifactDef, StatRange
    from build_engine import ArtifactSlot, ExtraStatBonus, auto_fill_extra_stats, get_artifact_extra_stat_options

    art = ArtifactDef(
        item_id="5rwq",
        name_ru="Осколок",
        color="DEFAULT",
        subcategory="thermal",
        subcategory_ru="Термические",
        icon_path="",
        weight=0.5,
        stats=[
            StatRange("health_bonus", "Живучесть", 2.5, 4.0, 3.2, True),
            StatRange("regeneration_bonus", "Регенерация здоровья", 1.5, 3.0, 2.1, True),
            StatRange("radiation_accumulation", "Радиация", 1.0, 2.0, 1.5, False),
        ],
    )
    slot = ArtifactSlot(item_id="5rwq", quality=5, percent=175.0, upgrade=0)
    assert auto_fill_extra_stats(slot, art) == 0
    assert slot.extra_stats == []

    slot.upgrade = 5
    assert auto_fill_extra_stats(slot, art) == 1
    assert len(slot.extra_stats) == 1

    slot.upgrade = 10
    assert auto_fill_extra_stats(slot, art) == 1
    assert len(slot.extra_stats) == 2

    slot.upgrade = 15
    assert auto_fill_extra_stats(slot, art) == 1
    assert len(slot.extra_stats) == 3
    expected_keys = [o.stat_key for o in get_artifact_extra_stat_options(art, 175.0, 15)]
    assert [e.stat_key for e in slot.extra_stats] == expected_keys

    # Preserves manual replacement on re-run at +15
    slot.extra_stats[1] = ExtraStatBonus(stat_key="max_weight_bonus", value=5.0)
    assert auto_fill_extra_stats(slot, art) == 0
    assert slot.extra_stats[1].stat_key == "max_weight_bonus"

    # Trims on downgrade
    slot.upgrade = 5
    assert auto_fill_extra_stats(slot, art) == 0
    assert len(slot.extra_stats) == 1
    print("[test_auto_fill_extra_stats_thresholds] OK")


if __name__ == "__main__":
    test_build_catalog_parsing_and_cache()
    test_build_engine_math_and_comparison()
    test_artifact_pricing_min_buyout()
    test_builds_persistence()
    test_qt_builds_page_smoke()
    test_corrupted_build_isolation_and_color_hex()
    test_auto_fill_extra_stats_thresholds()
    print("ALL BUILD TESTS PASSED")
