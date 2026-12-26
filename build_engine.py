"""Build calculation engine, comparison, persistence, and live artifact pricing."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import uuid

from analyzer import _tier_key, atomic_write_json, format_remaining_time
from api_client import StalzoneApiClient
from build_catalog import ArtifactDef, BuildCatalog


ARMOR_UPGRADE_FACTOR = 0.022


QUALITY_PERCENT_RANGES: dict[int, tuple[float, float]] = {
    0: (85.0, 100.0),
    1: (100.0, 115.0),
    2: (115.0, 130.0),
    3: (130.0, 145.0),
    4: (145.0, 160.0),
    5: (160.0, 175.0),
}

NATURAL_WITHDRAWAL: dict[str, float] = {
    "radiation_accumulation": 0.5,
    "biological_accumulation": 0.5,
    "thermal_accumulation": 0.5,
    "psycho_accumulation": 1.5,
    "bleeding_accumulation": 0.0,
    "frost_accumulation": 0.0,
}


@dataclass(frozen=True, slots=True)
class StatMeta:
    key: str
    name_ru: str
    unit: str
    group: str  # survivability | mobility | infections | protections | other
    is_debuff: bool = False
    higher_is_better: bool = True


STAT_META: dict[str, StatMeta] = {
    # Survivability
    "health_bonus": StatMeta("health_bonus", "Живучесть", "%", "survivability"),
    "bullet_dmg_factor": StatMeta("bullet_dmg_factor", "Пулестойкость", "", "survivability"),
    "regeneration_bonus": StatMeta("regeneration_bonus", "Регенерация здоровья", "%", "survivability"),
    "heal_efficiency": StatMeta("heal_efficiency", "Эффективность лечения", "%", "survivability"),
    "periodic_healing": StatMeta("periodic_healing", "Периодическое лечение", "%", "survivability"),
    "artefakt_heal": StatMeta("artefakt_heal", "Периодическое лечение", "%", "survivability"),
    "stopping_protection": StatMeta("stopping_protection", "Стойкость", "%", "protections"),
    "bleeding_protection": StatMeta("bleeding_protection", "Защита от кровотечения", "%", "protections"),
    "fall_protection": StatMeta("fall_protection", "Защита от падения", "%", "protections", higher_is_better=False),
    "tear_dmg_factor": StatMeta("tear_dmg_factor", "Защита от разрыва", "", "protections"),
    "explosion_dmg_factor": StatMeta("explosion_dmg_factor", "Защита от взрыва", "", "protections"),
    # Mobility
    "speed_modifier": StatMeta("speed_modifier", "Скорость передвижения", "%", "mobility"),
    "sprint_speed_modifier": StatMeta("sprint_speed_modifier", "Скорость бега", "%", "mobility"),
    "stamina_bonus": StatMeta("stamina_bonus", "Выносливость", "%", "mobility"),
    "stamina_regeneration_bonus": StatMeta("stamina_regeneration_bonus", "Восст. выносливости", "%", "mobility"),
    "max_weight_bonus": StatMeta("max_weight_bonus", "Переносимый вес", " кг", "mobility"),
    # Infections / Debuffs (accumulation)
    "radiation_accumulation": StatMeta("radiation_accumulation", "Радиация", "", "infections", is_debuff=True, higher_is_better=False),
    "biological_accumulation": StatMeta("biological_accumulation", "Биозаражение", "", "infections", is_debuff=True, higher_is_better=False),
    "thermal_accumulation": StatMeta("thermal_accumulation", "Температура", "", "infections", is_debuff=True, higher_is_better=False),
    "psycho_accumulation": StatMeta("psycho_accumulation", "Пси-излучение", "", "infections", is_debuff=True, higher_is_better=False),
    "bleeding_accumulation": StatMeta("bleeding_accumulation", "Кровотечение", "", "infections", is_debuff=True, higher_is_better=False),
    "frost_accumulation": StatMeta("frost_accumulation", "Холод", "", "infections", is_debuff=True, higher_is_better=False),
    "combustion_accumulation": StatMeta("combustion_accumulation", "Горение", "", "infections", is_debuff=True, higher_is_better=False),
    "toxic_accumulation": StatMeta("toxic_accumulation", "Отравление", "", "infections", is_debuff=True, higher_is_better=False),
    # Protections
    "radiation_protection": StatMeta("radiation_protection", "Защита от радиации", "", "protections"),
    "biological_protection": StatMeta("biological_protection", "Защита от биозаражения", "", "protections"),
    "thermal_protection": StatMeta("thermal_protection", "Защита от температуры", "", "protections"),
    "psycho_protection": StatMeta("psycho_protection", "Защита от пси-излучения", "", "protections"),
    "frost_protection": StatMeta("frost_protection", "Защита от холода", "", "protections"),
    "electra_dmg_factor": StatMeta("electra_dmg_factor", "Электрозащита", "", "protections"),
    "burn_dmg_factor": StatMeta("burn_dmg_factor", "Защита от огня", "", "protections"),
    "chemical_burn_dmg_factor": StatMeta("chemical_burn_dmg_factor", "Химзащита", "", "protections"),
    # Reactions / Other
    "reaction_to_chemical_burn": StatMeta("reaction_to_chemical_burn", "Реакция на хим. ожог", "%", "other"),
    "reaction_to_burn": StatMeta("reaction_to_burn", "Реакция на ожог", "%", "other"),
    "reaction_to_electra": StatMeta("reaction_to_electra", "Реакция на электру", "%", "other"),
    "reaction_to_electroshock": StatMeta("reaction_to_electroshock", "Реакция на электру", "%", "other"),
    "reaction_to_tear": StatMeta("reaction_to_tear", "Реакция на разрыв", "%", "other"),
    "recoil_modifier": StatMeta("recoil_modifier", "Стабилизация / отдача", "%", "other", higher_is_better=False),
    "recoil_bonus": StatMeta("recoil_bonus", "Отдача", "%", "other", higher_is_better=False),
    "wiggle_bonus": StatMeta("wiggle_bonus", "Покачивание", "%", "other", higher_is_better=False),
    "toxicity": StatMeta("toxicity", "Отравление", "", "other", is_debuff=True, higher_is_better=False),
}

EXTRA_STAT_POOL: list[str] = [
    "health_bonus",
    "bullet_dmg_factor",
    "regeneration_bonus",
    "heal_efficiency",
    "stopping_protection",
    "speed_modifier",
    "stamina_bonus",
    "stamina_regeneration_bonus",
    "max_weight_bonus",
    "bleeding_protection",
    "radiation_protection",
    "biological_protection",
    "thermal_protection",
    "psycho_protection",
    "radiation_accumulation",
    "biological_accumulation",
    "thermal_accumulation",
    "psycho_accumulation",
]

ARMOR_UPGRADE_SCALE_KEYS = frozenset({
    "bullet_dmg_factor",
    "tear_dmg_factor",
    "explosion_dmg_factor",
})


def get_stat_meta(key: str, fallback_name: str = "") -> StatMeta:
    meta = STAT_META.get(key)
    if meta is not None:
        return meta
    return StatMeta(key=key, name_ru=fallback_name or key, unit="", group="other")


def quality_for_percent(pct: float) -> int:
    if pct <= 100.0:
        return 0
    if pct <= 115.0:
        return 1
    if pct <= 130.0:
        return 2
    if pct <= 145.0:
        return 3
    if pct <= 160.0:
        return 4
    return 5


def clamp_percent_to_quality(pct: float, qlt: int) -> float:
    lo, hi = QUALITY_PERCENT_RANGES.get(qlt, (85.0, 100.0))
    return max(lo, min(hi, float(pct)))


@dataclass(slots=True)
class ExtraStatBonus:
    stat_key: str
    value: float

    def to_dict(self) -> dict:
        return {"stat_key": self.stat_key, "value": self.value}

    @classmethod
    def from_dict(cls, data: dict) -> "ExtraStatBonus":
        try:
            val = float(data.get("value", 0.0))
        except (TypeError, ValueError):
            val = 0.0
        return cls(
            stat_key=str(data.get("stat_key", "health_bonus") or "health_bonus"),
            value=val,
        )


@dataclass(slots=True)
class ArtifactSlot:
    item_id: str
    quality: int = 0
    percent: float = 100.0
    upgrade: int = 0
    extra_stats: list[ExtraStatBonus] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "quality": int(self.quality),
            "percent": float(self.percent),
            "upgrade": int(self.upgrade),
            "extra_stats": [e.to_dict() for e in self.extra_stats],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ArtifactSlot":
        try:
            qlt = max(0, min(5, int(data.get("quality", 0))))
        except (TypeError, ValueError):
            qlt = 0
        try:
            pct = float(data.get("percent", 100.0))
            if pct <= 0 or pct > 300.0:
                pct = 100.0
        except (TypeError, ValueError):
            pct = 100.0
        try:
            upg = max(0, min(15, int(data.get("upgrade", 0))))
        except (TypeError, ValueError):
            upg = 0
        extras: list[ExtraStatBonus] = []
        raw_extras = data.get("extra_stats")
        if isinstance(raw_extras, list):
            for e in raw_extras:
                if isinstance(e, dict):
                    try:
                        extras.append(ExtraStatBonus.from_dict(e))
                    except Exception:
                        continue
        return cls(
            item_id=str(data["item_id"]),
            quality=qlt,
            percent=pct,
            upgrade=upg,
            extra_stats=extras,
        )


@dataclass(slots=True)
class BuildConfig:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    name: str = "Сборка 1"
    container_id: str | None = None
    slots: list[ArtifactSlot | None] = field(default_factory=lambda: [None] * 6)
    armor_id: str | None = None
    armor_upgrade: int = 0
    buff_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "container_id": self.container_id,
            "slots": [s.to_dict() if s is not None else None for s in self.slots],
            "armor_id": self.armor_id,
            "armor_upgrade": int(self.armor_upgrade),
            "buff_ids": list(self.buff_ids),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "BuildConfig":
        raw_slots = data.get("slots") if isinstance(data.get("slots"), list) else []
        slots: list[ArtifactSlot | None] = []
        for s in raw_slots:
            if isinstance(s, dict) and s.get("item_id"):
                try:
                    slots.append(ArtifactSlot.from_dict(s))
                except Exception:
                    slots.append(None)
            else:
                slots.append(None)
        if not slots:
            slots = [None] * 6
        try:
            armor_upg = max(0, min(15, int(data.get("armor_upgrade", 0))))
        except (TypeError, ValueError):
            armor_upg = 0
        raw_buffs = data.get("buff_ids") if isinstance(data.get("buff_ids"), list) else []
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            name=str(data.get("name") or "Сборка"),
            container_id=data.get("container_id") or None,
            slots=slots,
            armor_id=data.get("armor_id") or None,
            armor_upgrade=armor_upg,
            buff_ids=[str(b) for b in raw_buffs if b],
        )


@dataclass(slots=True)
class BuildStatsResult:
    stats: dict[str, float]
    ehp: float
    vitality_pct: float
    bullet_res: float
    heal_per_sec: float
    stopping_protection: float
    move_speed: float
    active_debuffs: list[str]
    total_weight: float
    stat_names_ru: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExtraStatOption:
    stat_key: str
    name_ru: str
    unit: str
    value: float
    is_beneficial: bool = True


ARTIFACT_EXTRA_STATS: dict[str, tuple[str, str, str]] = {
    "rn1z": ("stamina_bonus", "bullet_dmg_factor", "stopping_protection"),  # Опал
    "wg53": ("bleeding_accumulation", "stamina_regeneration_bonus", "health_bonus"),  # Атом
    "zjzn": ("regeneration_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"),  # Полено
    "g34p": ("tear_dmg_factor", "explosion_dmg_factor", "bleeding_accumulation"),  # Юла
    "y5yw": ("health_bonus", "max_weight_bonus", "heal_efficiency"),  # Гантель
    "kqgy": ("health_bonus", "speed_modifier", "stamina_regeneration_bonus"),  # Браслет
    "kqr0": ("speed_modifier", "regeneration_bonus", "stopping_protection"),  # Гелий
    "y5k0": ("speed_modifier", "sprint_speed_modifier", "electra_dmg_factor"),  # Вихрь
    "5rwq": ("health_bonus", "regeneration_bonus", "heal_efficiency"),  # Осколок
    "y5w3": ("bullet_dmg_factor", "explosion_dmg_factor", "stopping_protection"),  # Призма
    "4lml": ("health_bonus", "speed_modifier", "sprint_speed_modifier"),  # Змеиный глаз
    "w4jo": ("health_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"),  # Черная дыра
}

_EXTRA_STAT_DEFAULT_BASE: dict[str, float] = {
    "health_bonus": 0.9,
    "bullet_dmg_factor": 5.0,
    "regeneration_bonus": 1.5,
    "heal_efficiency": 5.0,
    "stopping_protection": 2.5,
    "speed_modifier": 1.2,
    "sprint_speed_modifier": 1.2,
    "stamina_bonus": 6.0,
    "stamina_regeneration_bonus": 2.5,
    "max_weight_bonus": 8.0,
    "bleeding_protection": 15.0,
    "bleeding_accumulation": -20.0,
    "tear_dmg_factor": 5.0,
    "explosion_dmg_factor": 5.0,
    "electra_dmg_factor": 8.0,
}

_SUBCATEGORY_EXTRA_DEFAULTS: dict[str, list[tuple[str, float]]] = {
    "electrophysical": [
        ("bleeding_accumulation", -20.0),
        ("stamina_bonus", 3.0),
        ("speed_modifier", 1.2),
    ],
    "biochemical": [
        ("regeneration_bonus", 1.5),
        ("heal_efficiency", 5.0),
        ("bleeding_accumulation", -20.0),
    ],
    "thermal": [
        ("regeneration_bonus", 1.5),
        ("health_bonus", 1.0),
        ("bleeding_protection", 15.0),
    ],
    "gravity": [
        ("bullet_dmg_factor", 5.0),
        ("max_weight_bonus", 8.0),
        ("stopping_protection", 3.0),
    ],
    "other_arts": [
        ("regeneration_bonus", 1.8),
        ("health_bonus", 1.0),
        ("bleeding_accumulation", -20.0),
    ],
}


def get_artifact_extra_stat_options(
    art_def: ArtifactDef,
    percent: float,
    upgrade: int,
) -> list[ExtraStatOption]:
    """Return the exact 3 predefined +5/+10/+15 extra stat options for this artifact."""
    pct_scale = float(percent) / 100.0
    upg_scale = 1.0 + 0.02 * max(0, min(15, int(upgrade)))
    art_stat_map = {st.key: st for st in art_def.stats}

    predefined = ARTIFACT_EXTRA_STATS.get(art_def.item_id)
    if predefined is not None:
        options: list[ExtraStatOption] = []
        for sk in predefined:
            meta = get_stat_meta(sk)
            st = art_stat_map.get(sk)
            if st is not None and ((meta.higher_is_better and st.base_100 > 0) or (meta.is_debuff and st.base_100 < 0)):
                val = st.base_100 * pct_scale * upg_scale * 0.40
            else:
                base_v = _EXTRA_STAT_DEFAULT_BASE.get(sk, 1.0)
                val = base_v * pct_scale * upg_scale
            options.append(ExtraStatOption(sk, meta.name_ru, meta.unit, val, True))
        return options

    options = []
    seen: set[str] = set()
    for st in art_def.stats:
        meta = get_stat_meta(st.key, st.name_ru)
        is_beneficial = (meta.higher_is_better and st.base_100 > 0) or (meta.is_debuff and st.base_100 < 0)
        if not is_beneficial or st.key in seen:
            continue
        seen.add(st.key)
        val = st.base_100 * pct_scale * upg_scale * 0.40
        options.append(ExtraStatOption(st.key, meta.name_ru, meta.unit, val, True))
        if len(options) >= 3:
            return options

    fallback_list = _SUBCATEGORY_EXTRA_DEFAULTS.get(
        art_def.subcategory,
        _SUBCATEGORY_EXTRA_DEFAULTS["other_arts"],
    )
    for sk, base_v in fallback_list:
        if sk in seen:
            continue
        seen.add(sk)
        meta = get_stat_meta(sk)
        val = base_v * pct_scale * upg_scale
        options.append(ExtraStatOption(sk, meta.name_ru, meta.unit, val, True))
        if len(options) >= 3:
            break

    return options


def auto_fill_extra_stats(
    slot: ArtifactSlot,
    art_def: ArtifactDef | None,
) -> int:
    """Populate unlocked bonus stat slots (+5/+10/+15) with artifact defaults without duplicating keys.

    Trims any extra stats beyond the currently unlocked count (slot.upgrade // 5).
    Returns the number of bonus stats newly added.
    """
    max_ext = max(0, min(3, int(slot.upgrade) // 5))
    if len(slot.extra_stats) > max_ext:
        slot.extra_stats = slot.extra_stats[:max_ext]
    if max_ext == 0 or art_def is None or len(slot.extra_stats) >= max_ext:
        return 0
    existing = {e.stat_key for e in slot.extra_stats if e.stat_key}
    added = 0
    for opt in get_artifact_extra_stat_options(art_def, slot.percent, slot.upgrade):
        if len(slot.extra_stats) >= max_ext:
            break
        if opt.stat_key not in existing:
            slot.extra_stats.append(ExtraStatBonus(stat_key=opt.stat_key, value=0.0))
            existing.add(opt.stat_key)
            added += 1
    return added


def artifact_positive_stat_keys(catalog: BuildCatalog) -> list[tuple[str, str]]:
    """Return sorted (stat_key, name_ru) of beneficial stats appearing on artifacts."""
    found: dict[str, str] = {}
    for art in catalog.list_artifacts():
        for st in art.stats:
            meta = get_stat_meta(st.key, st.name_ru)
            if (meta.higher_is_better and st.base_100 > 0) or (meta.is_debuff and st.base_100 < 0):
                found.setdefault(st.key, meta.name_ru)
    return sorted(found.items(), key=lambda kv: kv[1].lower())


def artifact_negative_stat_keys(catalog: BuildCatalog) -> list[tuple[str, str]]:
    """Return sorted (stat_key, name_ru) of harmful/debuff stats appearing on artifacts."""
    found: dict[str, str] = {}
    for art in catalog.list_artifacts():
        for st in art.stats:
            meta = get_stat_meta(st.key, st.name_ru)
            if (meta.is_debuff and st.base_100 > 0) or (meta.higher_is_better and st.base_100 < 0):
                found.setdefault(st.key, meta.name_ru)
    return sorted(found.items(), key=lambda kv: kv[1].lower())


def calculate_artifact_stats(
    slot: ArtifactSlot,
    art_def: ArtifactDef,
    effectiveness_pct: float = 100.0,
    inner_protection_pct: float = 0.0,
) -> dict[str, float]:
    """Calculate single artifact's effective stat contribution inside a container."""
    out: dict[str, float] = {}
    pct_scale = slot.percent / 100.0
    upg_scale = 1.0 + 0.02 * max(0, min(15, slot.upgrade))
    eff_scale = effectiveness_pct / 100.0
    prot_scale = max(0.0, 1.0 - inner_protection_pct / 100.0)

    for st in art_def.stats:
        meta = get_stat_meta(st.key, st.name_ru)
        base = st.base_100
        if meta.is_debuff:
            if base > 0:
                # Harmful infection emission: mitigated by inner protection, not amplified by upgrades.
                val = base * pct_scale * prot_scale
            else:
                # Counter-infection withdrawal (negative accumulation): scales with upgrade & effectiveness.
                val = base * pct_scale * upg_scale * eff_scale
        elif not meta.higher_is_better and base > 0:
            val = base * pct_scale
        elif meta.higher_is_better and base < 0:
            # Harmful penalty on a positive stat (e.g. -speed_modifier).
            val = base * pct_scale
        else:
            val = base * pct_scale * upg_scale * eff_scale
        out[st.key] = out.get(st.key, 0.0) + val

    max_extras = max(0, min(3, slot.upgrade // 5))
    auto_map = {
        opt.stat_key: opt.value
        for opt in get_artifact_extra_stat_options(art_def, slot.percent, slot.upgrade)
    }
    used_extras: set[str] = set()
    for extra in slot.extra_stats[:max_extras]:
        if not extra.stat_key or extra.stat_key in used_extras:
            continue
        used_extras.add(extra.stat_key)
        val = extra.value if abs(extra.value) > 1e-6 else auto_map.get(extra.stat_key, 0.0)
        if abs(val) < 1e-6:
            continue
        out[extra.stat_key] = out.get(extra.stat_key, 0.0) + val * eff_scale

    return out


def calculate_build_stats(build: BuildConfig, catalog: BuildCatalog) -> BuildStatsResult:
    """Aggregate container, artifact slots, armor, and buffs into final build stats."""
    totals: dict[str, float] = {}
    names_ru: dict[str, str] = {}
    total_weight = 0.0

    cont = catalog.get_container(build.container_id)
    effectiveness = cont.effectiveness if cont is not None else 100.0
    inner_prot = cont.inner_protection if cont is not None else 0.0
    if cont is not None:
        total_weight += cont.weight
        for k, v in cont.bonus_stats.items():
            totals[k] = totals.get(k, 0.0) + v

    capacity = cont.capacity if cont is not None else len(build.slots)
    for slot in build.slots[:capacity]:
        if slot is None:
            continue
        art_def = catalog.get_artifact(slot.item_id)
        if art_def is None:
            continue
        total_weight += art_def.weight
        for st in art_def.stats:
            names_ru.setdefault(st.key, st.name_ru)
        contrib = calculate_artifact_stats(
            slot,
            art_def,
            effectiveness_pct=effectiveness,
            inner_protection_pct=inner_prot,
        )
        for k, v in contrib.items():
            totals[k] = totals.get(k, 0.0) + v

    armor = catalog.get_armor(build.armor_id)
    if armor is not None:
        total_weight += armor.weight
        armor_scale = 1.0 + ARMOR_UPGRADE_FACTOR * max(0, min(15, build.armor_upgrade))
        for k, v in armor.stats.items():
            eff_v = v * armor_scale if k in ARMOR_UPGRADE_SCALE_KEYS else v
            totals[k] = totals.get(k, 0.0) + eff_v

    seen_buffs: set[str] = set()
    for buff_id in build.buff_ids:
        if not buff_id or buff_id in seen_buffs:
            continue
        seen_buffs.add(buff_id)
        buff = catalog.get_buff(buff_id)
        if buff is None:
            continue
        for k, v in buff.stats.items():
            totals[k] = totals.get(k, 0.0) + v

    vitality_pct = totals.get("health_bonus", 0.0)
    bullet_res = totals.get("bullet_dmg_factor", 0.0)
    ehp = (100.0 + vitality_pct) * (1.0 + bullet_res / 100.0)
    heal_per_sec = 0.5 + totals.get("regeneration_bonus", 0.0)
    stopping_prot = totals.get("stopping_protection", 0.0)
    move_speed = 100.0 + totals.get("speed_modifier", 0.0)

    active_debuffs: list[str] = []
    for k, withdrawal in NATURAL_WITHDRAWAL.items():
        val = totals.get(k, 0.0)
        if val > withdrawal + 1e-6:
            active_debuffs.append(k)

    return BuildStatsResult(
        stats=totals,
        ehp=ehp,
        vitality_pct=vitality_pct,
        bullet_res=bullet_res,
        heal_per_sec=heal_per_sec,
        stopping_protection=stopping_prot,
        move_speed=move_speed,
        active_debuffs=active_debuffs,
        total_weight=total_weight,
        stat_names_ru=names_ru,
    )


@dataclass(slots=True)
class StatDiffRow:
    key: str
    name_ru: str
    unit: str
    val_a: float
    val_b: float
    delta: float
    is_improvement: bool | None


@dataclass(slots=True)
class BuildCompareResult:
    rows: list[StatDiffRow]
    price_a: int | None
    price_b: int | None
    price_diff: int | None


def compare_builds(
    stats_a: BuildStatsResult,
    price_a: int | None,
    stats_b: BuildStatsResult,
    price_b: int | None,
) -> BuildCompareResult:
    rows: list[StatDiffRow] = []

    def _add_headline(key: str, name_ru: str, unit: str, va: float, vb: float, higher_better: bool = True) -> None:
        delta = vb - va
        imp = None if abs(delta) < 1e-6 else ((delta > 0) if higher_better else (delta < 0))
        rows.append(StatDiffRow(key, name_ru, unit, va, vb, delta, imp))

    _add_headline("_ehp", "Приведённое здоровье (EHP)", "", stats_a.ehp, stats_b.ehp, True)
    _add_headline("_heal_sec", "Лечение в секунду", "%", stats_a.heal_per_sec, stats_b.heal_per_sec, True)
    _add_headline("_move_speed", "Скорость передвижения", "%", stats_a.move_speed, stats_b.move_speed, True)

    all_keys = sorted(
        set(stats_a.stats) | set(stats_b.stats),
        key=lambda k: (get_stat_meta(k).group, get_stat_meta(k).name_ru),
    )
    for k in all_keys:
        va = stats_a.stats.get(k, 0.0)
        vb = stats_b.stats.get(k, 0.0)
        if abs(va) < 1e-6 and abs(vb) < 1e-6:
            continue
        meta = get_stat_meta(k, stats_a.stat_names_ru.get(k) or stats_b.stat_names_ru.get(k) or k)
        delta = vb - va
        imp = None if abs(delta) < 1e-6 else ((delta > 0) if meta.higher_is_better else (delta < 0))
        rows.append(StatDiffRow(k, meta.name_ru, meta.unit, va, vb, delta, imp))

    price_diff = (price_b - price_a) if (price_a is not None and price_b is not None) else None
    return BuildCompareResult(rows=rows, price_a=price_a, price_b=price_b, price_diff=price_diff)


@dataclass(slots=True)
class ArtifactPriceQuote:
    slot_index: int
    item_id: str
    tier: tuple[int, int]
    min_buyout: int | None
    lots_count: int
    fallback_any_upgrade_min: int | None
    fetched_at: str


@dataclass(slots=True)
class BuildPriceSummary:
    total_buyout: int
    priced_count: int
    total_artifacts: int
    missing_slots: list[int]
    quotes: dict[int, ArtifactPriceQuote]
    fetched_at: str


def fetch_build_artifact_prices(
    build: BuildConfig,
    catalog: BuildCatalog,
    api: StalzoneApiClient,
    region: str,
    stop_event: threading.Event | None = None,
) -> BuildPriceSummary:
    """Fetch minimum current auction buyout price for each artifact in the build's container."""
    cont = catalog.get_container(build.container_id)
    capacity = cont.capacity if cont is not None else len(build.slots)
    active_slots: list[tuple[int, ArtifactSlot]] = []
    for idx, slot in enumerate(build.slots[:capacity]):
        if slot is not None and slot.item_id:
            active_slots.append((idx, slot))

    unique_ids = list(dict.fromkeys(slot.item_id for _idx, slot in active_slots))
    lots_by_item: dict[str, list[dict]] = {}

    def _fetch_item_lots(item_id: str) -> tuple[str, list[dict]]:
        all_lots: list[dict] = []
        max_pages = 5
        for page in range(max_pages):
            if stop_event is not None and stop_event.is_set():
                break
            try:
                if page == 0:
                    resp = api.get_lots(region, item_id, limit=200, stop_event=stop_event)
                else:
                    resp = api.get_lots(region, item_id, limit=200, offset=page * 200, stop_event=stop_event)
            except Exception:
                break
            if not isinstance(resp, dict):
                break
            page_lots = [lt for lt in (resp.get("lots") or []) if isinstance(lt, dict)]
            all_lots.extend(page_lots)
            try:
                total = int(resp.get("total") or len(all_lots))
            except (TypeError, ValueError):
                total = len(all_lots)
            if len(page_lots) < 200 or len(all_lots) >= total:
                break
        return item_id, all_lots

    if unique_ids:
        pool = ThreadPoolExecutor(max_workers=min(6, len(unique_ids)), thread_name_prefix="build-auc")
        cancelled = False
        try:
            futs = [pool.submit(_fetch_item_lots, iid) for iid in unique_ids]
            for fut in as_completed(futs):
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                try:
                    iid, l_data = fut.result()
                    lots_by_item[iid] = l_data
                except Exception:
                    continue
        finally:
            pool.shutdown(wait=not cancelled, cancel_futures=cancelled)

    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    quotes: dict[int, ArtifactPriceQuote] = {}
    total_buyout = 0
    priced_count = 0
    missing_slots: list[int] = []
    consumed_by_tier: dict[tuple[str, int, int], int] = {}

    for idx, slot in active_slots:
        target_tier = (int(slot.quality), int(slot.upgrade))
        raw_lots = lots_by_item.get(slot.item_id, [])
        exact_prices: list[int] = []
        same_qlt_prices: list[int] = []

        for lot in raw_lots:
            if not isinstance(lot, dict):
                continue
            if format_remaining_time(lot.get("endTime", ""), now_utc=now_utc) == "истёк":
                continue
            try:
                buyout = int(float(lot.get("buyoutPrice") or 0))
            except (TypeError, ValueError):
                continue
            if buyout <= 0:
                continue
            try:
                amount = max(1, int(float(lot.get("amount") or 1)))
            except (TypeError, ValueError):
                amount = 1
            unit_price = buyout // amount
            tier = _tier_key(lot.get("additional"))
            if tier == target_tier:
                exact_prices.append(unit_price)
            if tier[0] == target_tier[0]:
                same_qlt_prices.append(unit_price)

        exact_prices.sort()
        same_qlt_prices.sort()
        tier_use_key = (slot.item_id, target_tier[0], target_tier[1])
        occ = consumed_by_tier.get(tier_use_key, 0)
        consumed_by_tier[tier_use_key] = occ + 1

        min_buyout = exact_prices[occ] if occ < len(exact_prices) else None
        fallback_min = (
            (same_qlt_prices[occ] if occ < len(same_qlt_prices) else same_qlt_prices[0])
            if (min_buyout is None and same_qlt_prices)
            else None
        )

        if min_buyout is not None:
            total_buyout += min_buyout
            priced_count += 1
        else:
            missing_slots.append(idx)

        quotes[idx] = ArtifactPriceQuote(
            slot_index=idx,
            item_id=slot.item_id,
            tier=target_tier,
            min_buyout=min_buyout,
            lots_count=len(exact_prices),
            fallback_any_upgrade_min=fallback_min,
            fetched_at=now_iso,
        )

    return BuildPriceSummary(
        total_buyout=total_buyout,
        priced_count=priced_count,
        total_artifacts=len(active_slots),
        missing_slots=missing_slots,
        quotes=quotes,
        fetched_at=now_iso,
    )


def load_builds(path: Path) -> list[BuildConfig]:
    if not path.exists():
        return [BuildConfig(name="Сборка 1")]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw_builds = payload.get("builds") if isinstance(payload, dict) else payload
        if not isinstance(raw_builds, list) or not raw_builds:
            return [BuildConfig(name="Сборка 1")]
        parsed: list[BuildConfig] = []
        for b in raw_builds:
            if not isinstance(b, dict):
                continue
            try:
                parsed.append(BuildConfig.from_dict(b))
            except Exception:
                continue
        return parsed if parsed else [BuildConfig(name="Сборка 1")]
    except Exception:
        return [BuildConfig(name="Сборка 1")]


def save_builds(path: Path, builds: list[BuildConfig]) -> None:
    payload = {
        "version": 1,
        "builds": [b.to_dict() for b in builds],
    }
    atomic_write_json(path, payload, indent=2)
