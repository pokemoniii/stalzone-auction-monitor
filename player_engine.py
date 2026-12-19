"""Pure-Python parsing, official EXBO Russian stat localization, formatting, and history persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from analyzer import atomic_write_json


REGIONS: tuple[str, ...] = ("ru", "eu", "na", "sea")
MAX_RECENT_PLAYERS = 10

STAT_CATEGORY_ORDER: tuple[str, ...] = ("hidden", "pvp", "pve", "survival", "economy", "modes")
STAT_CATEGORY_LABELS: dict[str, str] = {
    "hidden": "🔍 Скрытая и расчётная статистика",
    "pvp": "⚔ PvP и бой",
    "pve": "☣ PvE и активность",
    "survival": "🏃 Выживание и исследование",
    "economy": "💰 Экономика и Убежище",
    "modes": "🏆 Режимы и операции",
}
STAT_CATEGORY_SHORT: dict[str, str] = {
    "hidden": "🔍 Скрытая",
    "pvp": "⚔ PvP",
    "pve": "☣ PvE",
    "survival": "🏃 Выживание",
    "economy": "💰 Экономика",
    "modes": "🏆 Режимы",
}

# (Russian display name, hex badge color)
ALLIANCE_META: dict[str, tuple[str, str]] = {
    "stalker": ("Сталкеры", "#38bdf8"),
    "stalkers": ("Сталкеры", "#38bdf8"),
    "bandit": ("Бандиты", "#f97316"),
    "bandits": ("Бандиты", "#f97316"),
    "duty": ("Долг", "#ef4444"),
    "frontier": ("Рубеж", "#ef4444"),
    "freedom": ("Свобода", "#22c55e"),
    "rise": ("Заря", "#22c55e"),
    "mercenaries": ("Наёмники", "#3b82f6"),
    "mercenary": ("Наёмники", "#3b82f6"),
    "mercs": ("Наёмники", "#3b82f6"),
    "covenant": ("Завет", "#a855f7"),
    "loners": ("Одиночки", "#38bdf8"),
}

CLAN_RANK_RU: dict[str, str] = {
    "RECRUIT": "Рекрут",
    "COMMONER": "Рядовой",
    "SOLDIER": "Боец",
    "FIGHTER": "Боец",
    "SERGEANT": "Сержант",
    "OFFICER": "Офицер",
    "COLONEL": "Полковник",
    "LEADER": "Лидер",
}

# Internal non-scalar stat IDs / types that should not be rendered as raw text
IGNORED_STAT_IDS: frozenset[str] = frozenset({"arcade-match-hist", "pres-match-hist"})
IGNORED_STAT_TYPES: frozenset[str] = frozenset({"SLIDING_MATCH_HISTORY"})

# Complete official EXBO-Studio/stalcraft-database ru/stats.json mapping (+ legacy aliases).
# key -> (Russian label, category, unit_hint)
# unit_hint: "" | "duration_ms" | "percent" | "distance_m" | "date" | "currency" | "decimal"
KNOWN_STATS: dict[str, tuple[str, str, str]] = {
    # ── PvP и бой ────────────────────────────────────────────────────────────
    "kil": ("Убито игроков", "pvp", ""),
    "ast": ("Помощь в убийстве", "pvp", ""),
    "dea": ("Смертей", "pvp", ""),
    "max-kil-ser": ("Максимальная серия убийств", "pvp", ""),
    "kni-kil": ("Зарезано игроков", "pvp", ""),
    "exp-kil": ("Взорвано игроков", "pvp", ""),
    "bul-dea": ("Смертей от пуль", "pvp", ""),
    "col-dea": ("Смертей от холодного оружия", "pvp", ""),
    "exp-dea": ("Смертей от взрывов", "pvp", ""),
    "dam-dea-pla": ("Нанесено урона игрокам", "pvp", ""),
    "dam-rec-pla": ("Получено урона от игроков", "pvp", ""),
    "dam-dea-all": ("Нанесено урона всего", "pvp", ""),
    "dam-rec-all": ("Получено урона всего", "pvp", ""),
    "dam-exp": ("Урон игрокам взрывами", "pvp", ""),
    "sho-fir": ("Выстрелов произведено", "pvp", ""),
    "sho-hit": ("Количество попаданий", "pvp", ""),
    "sho-hea": ("Попаданий в голову", "pvp", ""),
    "sho-bod": ("Попаданий в тело", "pvp", ""),
    "sho-lim": ("Попаданий в конечности", "pvp", ""),
    "gre-thr": ("Гранат брошено", "pvp", ""),
    "bas-cap-amo": ("Захвачено баз", "hidden", ""),
    "bas-cap-tim": ("Время захвата баз", "hidden", "duration_ms"),
    "bas-def-amo": ("Защищено баз", "hidden", ""),
    "bas-def-tim": ("Время защиты баз", "hidden", "duration_ms"),
    # Legacy / wrapper aliases
    "kil-pla": ("Убито игроков", "pvp", ""),
    "pla-kil": ("Убито игроков", "pvp", ""),
    "kills": ("Убито игроков", "pvp", ""),
    "deaths": ("Смертей", "pvp", ""),
    "acc": ("Точность", "pvp", "percent"),
    "accuracy": ("Точность", "pvp", "percent"),
    # ── PvE и активность ─────────────────────────────────────────────────────
    "mut-kil": ("Убито мутантов", "pve", ""),
    "npc-kil": ("Убито NPC", "pve", ""),
    "mut-pse-kil": ("Убито диких гончих", "pve", ""),
    "mut-dog-kil": ("Убито шавок", "pve", ""),
    "mut-flsh-kil": ("Убито хрюш", "pve", ""),
    "mut-psi-kil": ("Убито пси-гончих", "pve", ""),
    "mut-boar-kil": ("Убито кабанов", "pve", ""),
    "mut-krv-kil": ("Убито упырей", "pve", ""),
    "mut-elp-kil": ("Убито шнырей", "pve", ""),
    "mut-gig-kil": ("Убито буреломов", "pve", ""),
    "mut-tush-kil": ("Убито крыс", "pve", ""),
    "mut-chi-kill": ("Убито бестий", "pve", ""),
    "art-col": ("Артефактов собрано", "pve", ""),
    "sgn-fnd": ("Обнаружено сигналов", "pve", ""),
    "scn-cnt": ("Сканирований проведено", "pve", ""),
    "mining-count": ("Тайников выкопано", "pve", ""),
    "air-drops-fnd": ("Обнаружено сброшенных контейнеров", "pve", ""),
    "air-drops-hckd": ("Взломано сброшенных контейнеров", "pve", ""),
    "dun-pas": ("Данжей пройдено", "pve", ""),
    "que-fin": ("Заданий завершено", "pve", ""),
    "dai-que-fin": ("Ежедневных заданий завершено", "pve", ""),
    # Legacy aliases
    "kil-mut": ("Убито мутантов", "pve", ""),
    # ── Выживание и исследование ─────────────────────────────────────────────
    "pla-tim": ("Времени в игре", "survival", "duration_ms"),
    "par-tim": ("Времени в отряде", "survival", "duration_ms"),
    "reg-tim": ("Пришёл в Зону", "survival", "date"),
    "dis-on-foo": ("Преодолено пешком", "survival", "distance_m"),
    "dis-cra": ("Преодолено ползком", "survival", "distance_m"),
    "dis-sne": ("Преодолено крадучись", "survival", "distance_m"),
    "dis-air": ("Преодолено в полёте (падении)", "survival", "distance_m"),
    "tpacks-distance": ("Преодолено с торговым рюкзаком", "survival", "distance_m"),
    "ano-dea": ("Смертей от аномалий", "survival", ""),
    "fun-ano-dea": ("Смертей от «Омута»", "survival", ""),
    "car-ano-dea": ("Смертей от «Волчка»", "survival", ""),
    "kis-ano-dea": ("Смертей от «Холодца»", "survival", ""),
    "tra-ano-dea": ("Смертей от «Батута»", "survival", ""),
    "lig-ano-dea": ("Смертей от «Зажигалки»", "survival", ""),
    "ste-ano-dea": ("Смертей от «Чайника»", "survival", ""),
    "ele-ano-dea": ("Смертей от «Разряда»", "survival", ""),
    "cir-ano-dea": ("Смертей от «Пекла»", "survival", ""),
    "rad-dea": ("Смертей от заражения", "survival", ""),
    "ble-to-dea": ("Смертей от кровопотери", "survival", ""),
    "fal-dea": ("Смертей от падения", "survival", ""),
    "suf-dea": ("Смертей от удушья", "survival", ""),
    "suicides": ("Самоубийств", "survival", ""),
    "med-sup-use": ("Медикаментов использовано", "survival", ""),
    "foo-eat": ("Пищи съедено", "survival", ""),
    "scr-thr": ("Болтов брошено", "survival", ""),
    "blizzard-won": ("Пережито аномальных буранов", "survival", ""),
    "ach-gai": ("Достижений получено", "survival", ""),
    "ach-points": ("Очки достижений", "hidden", ""),
    "gui-ent": ("Вступлений в группировки", "survival", ""),
    "unit-ent": ("Вступлений в подразделения", "survival", ""),
    "joined-guild": ("Вступил в подразделение", "hidden", "date"),
    "cha-mes-sen": ("Сообщений в чат отправлено", "survival", ""),
    "raffle-tickets-ny22": ("Найдено билетов участника (НГ-22)", "survival", ""),
    # Legacy aliases
    "play-time": ("Времени в игре", "survival", "duration_ms"),
    "play_time": ("Времени в игре", "survival", "duration_ms"),
    "dis-wal": ("Преодолено пешком", "survival", "distance_m"),
    # ── Экономика и Убежище ──────────────────────────────────────────────────
    "max-mon-amo": ("Макс. денег на счету", "economy", "currency"),
    "mon-gai-tra": ("Заработано от продажи торговцам", "economy", "currency"),
    "mon-gai-que": ("Заработано с квестов", "economy", "currency"),
    "mon-gai-dro": ("Найдено денег", "economy", "currency"),
    "ite-bou-tra": ("Куплено вещей у торговцев", "economy", ""),
    "ite-sol-tra": ("Продано вещей торговцам", "economy", ""),
    "tra": ("Успешных обменов", "economy", ""),
    "ite-cra": ("Изготовлено предметов", "economy", ""),
    "equ-upg": ("Апгрейдов снаряжения", "economy", ""),
    "suc-equ-upg": ("Успешных апгрейдов снаряжения", "economy", ""),
    "wea-fix": ("Отремонтировано оружия", "economy", ""),
    "arm-fix": ("Отремонтировано брони", "economy", ""),
    "back-fix": ("Отремонтировано рюкзаков", "economy", ""),
    "tpacks-delivered": ("Доставлено посылок", "economy", ""),
    "tpacks-inter": ("Перехвачено посылок", "economy", ""),
    "tpacks-craft": ("Изготовлено посылок", "economy", ""),
    "tpacks-money": ("Заработано на доставке посылок", "economy", "currency"),
    "tpacks-money-w": ("Потрачено на посылки", "economy", "currency"),
    "hid-wrk-crft": ("Создано на верстаке (Убежище)", "economy", ""),
    "hid-lab-crft": ("Создано на лаб. столе (Убежище)", "economy", ""),
    "hid-ktch-crft": ("Создано на кух. столе (Убежище)", "economy", ""),
    "hid-enrg": ("Сожжено энергии в Убежище", "economy", ""),
    "hid-plc": ("Поставлено объектов в Убежище", "economy", ""),
    "hid-mat-mon": ("Потрачено ресурсов в Убежище", "economy", "currency"),
    # Legacy aliases
    "mon-ear": ("Заработано денег", "economy", "currency"),
    "mon-spe": ("Потрачено денег", "economy", "currency"),
    # ── Режимы и операции ────────────────────────────────────────────────────
    "completed-ops": ("Операций пройдено", "modes", ""),
    "big-cleanup-completed-ops": ("Операций «Большая уборка» пройдено", "modes", ""),
    "focus-completed-ops": ("Операций «Фокусировка» пройдено", "modes", ""),
    "sea-alienation-completed-ops": ("Операций «Море отчуждения» пройдено", "modes", ""),
    "sea-anienation-completed-ops": ("Операций «Море отчуждения» пройдено", "modes", ""),
    "kills-ops": ("Противников убито в Операциях", "modes", ""),
    "big-cleanup-max-key-ops": ("Макс. допуск «Большая уборка»", "modes", ""),
    "focus-max-key-ops": ("Макс. допуск «Фокусировка»", "modes", ""),
    "sea-alienation-max-key-ops": ("Макс. допуск «Море отчуждения»", "modes", ""),
    "min-time-ops": ("Мин. время прохождения Операции", "hidden", "duration_ms"),
    "big-cleanup-min-time-ops": ("Мин. время «Большая уборка»", "hidden", "duration_ms"),
    "focus-min-time-ops": ("Мин. время «Фокусировка»", "hidden", "duration_ms"),
    "sea-alienation-min-time-ops": ("Мин. время «Море отчуждения»", "hidden", "duration_ms"),
    "sea-anienation-min-time-ops": ("Мин. время «Море отчуждения»", "hidden", "duration_ms"),
    "avg-time-ops": ("Среднее время прохождения Операции", "hidden", "duration_ms"),
    "total-time-ops": ("Всего времени в Операциях", "hidden", "duration_ms"),
    "deaths-ops": ("Смертей в Операциях", "modes", ""),
    "scout-powerful-shot-damage-ops": ("Урон «Мощным выстрелом» (Операции)", "modes", ""),
    "scout-powerful-shot-max-damage-ops": ("Макс. урон «Мощным выстрелом»", "modes", ""),
    "support-healed-ops": ("Исцелено «Лечебными патронами»", "modes", ""),
    "support-grenades-used-ops": ("Использований «Лечебного состава»", "modes", ""),
    "tank-damage-delayed-ops": ("Урона отложено «Отложенным уроном»", "modes", ""),
    "tank-ultimate-max-damage-ops": ("Макс. урон «Тремором»", "modes", ""),
    "incident-part": ("Операций с группой Костелевского", "modes", ""),
    "incident-win": ("Успешных операций с гр. Костелевского", "modes", ""),
    "part-bf": ("Игр в «Противостоянии»", "modes", ""),
    "won-bf": ("Побед в «Противостоянии»", "modes", ""),
    "lost-bf": ("Поражений в «Противостоянии»", "modes", ""),
    "kills-bf": ("Убийств в «Противостоянии»", "modes", ""),
    "deaths-bf": ("Смертей в «Противостоянии»", "modes", ""),
    "gg-won": ("Побед в «Гонке Вооружений»", "modes", ""),
    "fights-part": ("Участий в поединках", "modes", ""),
    "won-fights-equal": ("Побед в поединках (равные условия)", "modes", ""),
    "won-fights-personal": ("Побед в поединках (личное снаряж.)", "modes", ""),
    "earned-on-arenas": ("Выиграно на ставках", "modes", "currency"),
    "br-count": ("Сыграно королевских битв", "modes", ""),
    "br-won": ("Побед в королевской битве", "modes", ""),
    "br-kills": ("Убийств в королевской битве", "modes", ""),
    "br-tasks": ("Выполнено задач в королевской битве", "modes", ""),
    "ravent-count": ("Матчей в Арене Ворона", "modes", ""),
    "ravent-won": ("Побед в Арене Ворона", "modes", ""),
    "pres-plays": ("Игр в рейтинге Колизея", "modes", ""),
    "pres-wins": ("Побед в рейтинге Колизея", "modes", ""),
    "pres-kills": ("Убийств в рейтинге Колизея", "modes", ""),
    "pres-deaths": ("Смертей в рейтинге Колизея", "modes", ""),
    "pres-captures": ("Захвачено Разломов (Колизей)", "modes", ""),
    "pres-bat-plc": ("Внесено Батарей в Установки (Колизей)", "modes", ""),
    "pres-recharged": ("Заряжено Установок (Колизей)", "modes", ""),
    "pres-plr-spot": ("Обнаружено противников (Колизей)", "modes", ""),
    "pres-cmbt-pts": ("Боевых очков (Колизей)", "modes", ""),
    "pres-sup-pts": ("Очков поддержки (Колизей)", "modes", ""),
    "pres-ctrl-pts": ("Очков объектов (Колизей)", "modes", ""),
    "pres-revives": ("Возрождено игроков (Колизей)", "modes", ""),
    "rudolf-dmg": ("Суммарный урон по Рудольфу", "modes", ""),
    "rudolf-won": ("Победы над Рудольфом", "modes", ""),
    "rudolf-deaths": ("Смерти на арене Рудольфа", "modes", ""),
    "rudolf-streak": ("Победы над Рудольфом подряд", "modes", ""),
}

# Preferred display order inside categories (most important stats appear first)
STAT_PRIORITY: dict[str, int] = {k: idx for idx, k in enumerate(KNOWN_STATS.keys())}

PLAYTIME_STAT_IDS: frozenset[str] = frozenset({"pla-tim", "play-time", "play_time", "time-played"})
KILLS_STAT_IDS: frozenset[str] = frozenset({"kil", "kil-pla", "pla-kil", "kills", "player-kills"})
DEATHS_STAT_IDS: frozenset[str] = frozenset({"dea", "deaths"})
ASSISTS_STAT_IDS: frozenset[str] = frozenset({"ast", "assists"})
MUTANTS_STAT_IDS: frozenset[str] = frozenset({"mut-kil", "kil-mut", "mutant-kills"})
ARTEFACTS_STAT_IDS: frozenset[str] = frozenset({"art-col", "art-fou", "artefacts-found"})
SHOTS_FIRED_IDS: frozenset[str] = frozenset({"sho-fir", "sht-fir", "shots-fired"})
SHOTS_HIT_IDS: frozenset[str] = frozenset({"sho-hit", "sht-hit", "shots-hit"})
SHOTS_HEAD_IDS: frozenset[str] = frozenset({"sho-hea", "kil-hea", "headshots"})
MAX_MONEY_IDS: frozenset[str] = frozenset({"max-mon-amo"})
REG_TIME_IDS: frozenset[str] = frozenset({"reg-tim", "reg-dat", "registration-date"})


@dataclass
class StatEntry:
    stat_id: str
    label_ru: str
    category: str
    stat_type: str
    raw_value: Any
    formatted_value: str
    is_zero: bool = False


@dataclass
class ClanInfo:
    clan_id: str = ""
    name: str = ""
    tag: str = ""
    level: int | None = None
    level_points: int | None = None
    registration_time: str = ""
    alliance: str = ""
    description: str = ""
    leader: str = ""
    member_count: int | None = None


@dataclass
class ClanMembership:
    clan_id: str = ""
    name: str = ""
    tag: str = ""
    rank: str = ""
    rank_ru: str = ""
    join_time: str = ""
    info: ClanInfo | None = None


@dataclass
class PlayerProfile:
    username: str
    region: str
    uuid: str = ""
    alliance: str = ""
    alliance_ru: str = "Без группировки"
    alliance_color: str = "#94a3b8"
    status: str = ""
    last_login: str = ""
    playtime_ms: int | None = None
    registration_time: str = ""
    displayed_achievements: list[str] = field(default_factory=list)
    clan: ClanMembership | None = None
    stats: list[StatEntry] = field(default_factory=list)
    is_private: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def has_stats(self) -> bool:
        return bool(self.stats)

    def stats_by_category(self, *, hide_zeros: bool = False) -> dict[str, list[StatEntry]]:
        grouped: dict[str, list[StatEntry]] = {cat: [] for cat in STAT_CATEGORY_ORDER}
        for s in self.stats:
            if hide_zeros and s.is_zero:
                continue
            cat = s.category if s.category in grouped else "survival"
            grouped[cat].append(s)
        for cat in grouped:
            grouped[cat].sort(key=lambda e: (STAT_PRIORITY.get(e.stat_id.lower(), 9999), e.label_ru))
        return grouped

    def find_numeric_stat(self, ids: frozenset[str]) -> float | None:
        for s in self.stats:
            if s.stat_id.lower() in ids:
                if isinstance(s.raw_value, (int, float)) and not isinstance(s.raw_value, bool):
                    return float(s.raw_value)
        return None

    @property
    def kills(self) -> int | None:
        v = self.find_numeric_stat(KILLS_STAT_IDS)
        return int(v) if v is not None else None

    @property
    def deaths(self) -> int | None:
        v = self.find_numeric_stat(DEATHS_STAT_IDS)
        return int(v) if v is not None else None

    @property
    def kd_ratio(self) -> float | None:
        k = self.find_numeric_stat(KILLS_STAT_IDS)
        d = self.find_numeric_stat(DEATHS_STAT_IDS)
        if k is None or d is None:
            return None
        if d <= 0:
            return k
        return k / d

    @property
    def accuracy_pct(self) -> float | None:
        fired = self.find_numeric_stat(SHOTS_FIRED_IDS)
        hit = self.find_numeric_stat(SHOTS_HIT_IDS)
        if fired is None or hit is None or fired <= 0:
            return None
        return min(100.0, (hit / fired) * 100.0)

    @property
    def headshot_pct(self) -> float | None:
        hit = self.find_numeric_stat(SHOTS_HIT_IDS)
        head = self.find_numeric_stat(SHOTS_HEAD_IDS)
        if hit is None or head is None or hit <= 0:
            return None
        return min(100.0, (head / hit) * 100.0)

    @property
    def mutants_killed(self) -> int | None:
        v = self.find_numeric_stat(MUTANTS_STAT_IDS)
        return int(v) if v is not None else None

    @property
    def artefacts_collected(self) -> int | None:
        v = self.find_numeric_stat(ARTEFACTS_STAT_IDS)
        return int(v) if v is not None else None

    @property
    def max_money(self) -> int | None:
        v = self.find_numeric_stat(MAX_MONEY_IDS)
        return int(v) if v is not None else None


@dataclass
class RecentPlayerEntry:
    name: str
    region: str
    alliance_ru: str = ""
    clan_tag: str = ""
    pinned: bool = False
    searched_at: str = ""


def resolve_alliance(raw_alliance: Any) -> tuple[str, str, str]:
    """Return (raw_key, Russian label, hex color) for an alliance/faction field."""
    key = ""
    if isinstance(raw_alliance, dict):
        key = str(raw_alliance.get("id") or raw_alliance.get("name") or "").strip()
    elif raw_alliance is not None:
        key = str(raw_alliance).strip()
    low = key.lower()
    if not low or low in ("none", "null"):
        return "", "Без группировки", "#94a3b8"
    if low in ALLIANCE_META:
        lbl, color = ALLIANCE_META[low]
        return low, lbl, color
    return low, key, "#94a3b8"


def resolve_clan_rank(raw_rank: Any) -> tuple[str, str]:
    """Return (raw_rank, Russian rank label)."""
    raw = str(raw_rank or "").strip()
    if not raw:
        return "", "Участник"
    return raw, CLAN_RANK_RU.get(raw.upper(), raw)


def parse_iso_datetime(iso_str: str) -> datetime | None:
    s = (iso_str or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def format_iso_date(iso_str: str, include_time: bool = True) -> str:
    """Format an ISO-8601 timestamp into readable local date/time."""
    dt = parse_iso_datetime(iso_str)
    if dt is None:
        return iso_str.strip() if iso_str else "—"
    local_dt = dt.astimezone()
    return local_dt.strftime("%d.%m.%Y %H:%M") if include_time else local_dt.strftime("%d.%m.%Y")


def format_duration_ms(ms: int | float | None, *, show_days: bool = True) -> str:
    """Format milliseconds into a readable Russian duration string."""
    if ms is None:
        return "—"
    try:
        total_sec = int(max(0.0, float(ms)) // 1000)
    except (TypeError, ValueError):
        return "—"
    if total_sec < 60:
        return f"{total_sec} сек"
    total_min = total_sec // 60
    rem_sec = total_sec % 60
    if total_min < 60:
        return f"{total_min} мин {rem_sec} сек" if rem_sec else f"{total_min} мин"
    total_hours = total_min // 60
    rem_min = total_min % 60
    if not show_days or total_hours < 24:
        hours_str = f"{total_hours:,}".replace(",", " ")
        return f"{hours_str} ч {rem_min} мин" if rem_min else f"{hours_str} ч"
    days = total_hours // 24
    rem_hours = total_hours % 24
    hours_str = f"{total_hours:,}".replace(",", " ")
    return f"{hours_str} ч ({days} дн. {rem_hours} ч)"


def format_number(val: int | float) -> str:
    """Format integer or decimal with space thousands separators."""
    if isinstance(val, bool):
        return "Да" if val else "Нет"
    if isinstance(val, int) or (isinstance(val, float) and val.is_integer()):
        return f"{int(val):,}".replace(",", " ")
    # Large decimals (like total damage 1254300.42) look cleaner rounded to integer
    if abs(float(val)) >= 1000.0:
        return f"{int(round(float(val))):,}".replace(",", " ")
    txt = f"{float(val):,.2f}".replace(",", " ")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt


def format_distance_m(meters: int | float) -> str:
    """Format distance in meters as m or km."""
    try:
        m = float(meters)
    except (TypeError, ValueError):
        return str(meters)
    if abs(m) >= 1000.0:
        km = m / 1000.0
        return f"{format_number(round(km, 1))} км"
    return f"{format_number(int(round(m)))} м"


def infer_stat_category(stat_id: str) -> str:
    low = stat_id.strip().lower()
    if low in KNOWN_STATS:
        return KNOWN_STATS[low][1]
    if any(tok in low for tok in ("min-time", "max-time", "best-time", "avg-time", "fastest", "bas-cap", "bas-def")):
        return "hidden"
    if any(tok in low for tok in ("kil", "sho-", "dam-", "pvp", "kdr", "acc", "gre-", "bas-")):
        return "pvp"
    if any(tok in low for tok in ("mut", "npc", "dun-", "que-", "sgn-", "scn-", "art-", "air-drop", "mining")):
        return "pve"
    if any(tok in low for tok in ("mon-", "ite-", "hid-", "tpack", "equ-upg", "-fix", "tra")):
        return "economy"
    if any(tok in low for tok in ("-ops", "-bf", "pres-", "br-", "ravent", "rudolf", "fights", "arena", "incident")):
        return "modes"
    return "survival"


_OPS_NAME_RU: dict[str, str] = {
    "big-cleanup": "«Большая уборка»",
    "focus": "«Фокусировка»",
    "sea-alienation": "«Море отчуждения»",
    "sea-anienation": "«Море отчуждения»",
}


def _translate_unknown_stat_id(stat_id: str, stat_type: str = "") -> tuple[str, str]:
    """Best-effort Russian translation for undocumented / newly-added EXBO API stat IDs."""
    low = stat_id.strip().lower()
    cat = infer_stat_category(low)

    # Operations-specific dynamic stats (e.g. big-cleanup-min-time-ops, focus-best-time-ops)
    if "ops" in low:
        op_title = ""
        for op_key, op_ru in _OPS_NAME_RU.items():
            if op_key in low:
                op_title = f" {op_ru}"
                break
        if "min-time" in low or "fastest" in low or "best-time" in low:
            return f"Мин. время Операции{op_title}", "hidden"
        if "avg-time" in low:
            return f"Среднее время Операции{op_title}", "hidden"
        if "max-time" in low:
            return f"Макс. время Операции{op_title}", "hidden"
        if "time" in low or stat_type.upper() == "DURATION":
            return f"Время в Операции{op_title}", "hidden"
        if "max-key" in low:
            return f"Макс. допуск Операции{op_title}", "modes"
        if "completed" in low or "won" in low:
            return f"Пройдено Операций{op_title}", "modes"
        if "kill" in low:
            return f"Убийств в Операции{op_title}", "modes"
        if "death" in low:
            return f"Смертей в Операции{op_title}", "modes"
        if "damage" in low or "dmg" in low:
            return f"Урон в Операции{op_title}", "modes"

    if "min-time" in low or "fastest" in low or "best-time" in low:
        return f"Мин. время ({stat_id})", "hidden"
    if "avg-time" in low:
        return f"Среднее время ({stat_id})", "hidden"
    return f"Показатель ({stat_id})", cat


def format_stat_value(stat_id: str, stat_type: str, raw_value: Any) -> str:
    """Format a single API stat value according to its type and known unit hint."""
    if raw_value is None:
        return "—"
    low_id = stat_id.strip().lower()
    unit_hint = KNOWN_STATS[low_id][2] if low_id in KNOWN_STATS else ""
    t_upper = (stat_type or "").strip().upper()

    if t_upper == "DURATION" or unit_hint == "duration_ms":
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            return format_duration_ms(raw_value)
        return str(raw_value)

    if t_upper == "DATE" or unit_hint == "date":
        return format_iso_date(str(raw_value), include_time=False)

    if unit_hint == "percent":
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            val = float(raw_value)
            if 0.0 < val <= 1.0:
                val *= 100.0
            return f"{format_number(round(val, 2))}%"
        return str(raw_value)

    if unit_hint == "distance_m":
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            return format_distance_m(raw_value)
        return str(raw_value)

    if unit_hint == "currency":
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            return f"{format_number(raw_value)} ₽"
        return str(raw_value)

    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        return format_number(raw_value)

    return str(raw_value)


def _is_zero_value(raw_value: Any) -> bool:
    if raw_value is None:
        return True
    if isinstance(raw_value, bool):
        return False
    if isinstance(raw_value, (int, float)):
        return abs(float(raw_value)) < 1e-9
    if isinstance(raw_value, str):
        return raw_value.strip() in ("", "0", "0.0")
    return False


def parse_clan_info(payload: dict[str, Any], clan_id: str = "") -> ClanInfo:
    """Parse GET /{region}/clan/{clan-id}/info (or embedded clan.info) payload."""
    if not isinstance(payload, dict):
        return ClanInfo(clan_id=clan_id)
    cid = str(payload.get("id") or clan_id or "").strip()
    level = payload.get("level")
    level_points = payload.get("levelPoints")
    member_count = payload.get("memberCount")
    return ClanInfo(
        clan_id=cid,
        name=str(payload.get("name") or "").strip(),
        tag=str(payload.get("tag") or "").strip(),
        level=int(level) if isinstance(level, (int, float)) and not isinstance(level, bool) else None,
        level_points=(
            int(level_points)
            if isinstance(level_points, (int, float)) and not isinstance(level_points, bool)
            else None
        ),
        registration_time=str(payload.get("registrationTime") or "").strip(),
        alliance=str(payload.get("alliance") or "").strip(),
        description=str(payload.get("description") or "").strip(),
        leader=str(payload.get("leader") or "").strip(),
        member_count=(
            int(member_count)
            if isinstance(member_count, (int, float)) and not isinstance(member_count, bool)
            else None
        ),
    )


def _parse_clan_membership(raw_clan: Any) -> ClanMembership | None:
    if not isinstance(raw_clan, dict) or not raw_clan:
        return None
    info_block = raw_clan.get("info") if isinstance(raw_clan.get("info"), dict) else raw_clan
    member_block = raw_clan.get("member") if isinstance(raw_clan.get("member"), dict) else raw_clan

    clan_id = str(info_block.get("id") or raw_clan.get("id") or "").strip()
    name = str(info_block.get("name") or raw_clan.get("name") or "").strip()
    tag = str(info_block.get("tag") or raw_clan.get("tag") or "").strip()
    raw_rank = member_block.get("rank") or member_block.get("memberRole") or raw_clan.get("rank") or ""
    rank, rank_ru = resolve_clan_rank(raw_rank)
    join_time = str(member_block.get("joinTime") or raw_clan.get("joinTime") or "").strip()

    if not any((clan_id, name, tag)):
        return None

    info_obj: ClanInfo | None = None
    if any(k in info_block for k in ("leader", "level", "levelPoints", "memberCount", "registrationTime", "description")):
        info_obj = parse_clan_info(info_block, clan_id=clan_id)

    return ClanMembership(
        clan_id=clan_id,
        name=name,
        tag=tag,
        rank=rank,
        rank_ru=rank_ru,
        join_time=join_time,
        info=info_obj,
    )


def _summarize_match_history(stat_id: str, raw_val: Any) -> StatEntry | None:
    """Summarize SLIDING_MATCH_HISTORY blob into a clean human-readable hidden stat."""
    if not raw_val:
        return None
    low = stat_id.lower()
    label = (
        "История матчей Колизея (последние)"
        if "pres" in low
        else ("История матчей Аркады (последние)" if "arcade" in low else f"История матчей ({stat_id})")
    )
    items: list[Any] = []
    if isinstance(raw_val, list):
        items = raw_val
    elif isinstance(raw_val, dict):
        for k in ("matches", "history", "items", "results", "entries"):
            if isinstance(raw_val.get(k), list):
                items = raw_val[k]
                break
    if not items:
        return None
    total = len(items)
    wins = 0
    for m in items:
        if isinstance(m, dict):
            if m.get("win") is True or m.get("won") is True or str(m.get("result", "")).upper() in ("WIN", "VICTORY"):
                wins += 1
        elif isinstance(m, bool) and m:
            wins += 1
    if wins > 0:
        wr = (wins / total) * 100.0
        txt = f"{total} матчей (побед: {wins}, {wr:.0f}%)"
    else:
        txt = f"{total} матчей"
    return StatEntry(
        stat_id=stat_id,
        label_ru=label,
        category="hidden",
        stat_type="SUMMARY",
        raw_value=total,
        formatted_value=txt,
        is_zero=False,
    )


def _parse_stats_list(raw_stats: Any) -> list[StatEntry]:
    entries: list[StatEntry] = []
    if isinstance(raw_stats, list):
        items = raw_stats
    elif isinstance(raw_stats, dict):
        items = [{"id": k, "type": "", "value": v} for k, v in raw_stats.items()]
    else:
        return entries

    for item in items:
        if not isinstance(item, dict):
            continue
        stat_id = str(item.get("id") or "").strip()
        if not stat_id:
            continue
        low_id = stat_id.lower()
        stat_type = str(item.get("type") or "").strip().upper()
        raw_val = item.get("value")
        if low_id in IGNORED_STAT_IDS or stat_type in IGNORED_STAT_TYPES:
            summary = _summarize_match_history(stat_id, raw_val)
            if summary is not None:
                entries.append(summary)
            continue
        # Skip unknown non-scalar complex blobs
        if isinstance(raw_val, (dict, list)):
            continue
        if low_id in KNOWN_STATS:
            label_ru, cat, _ = KNOWN_STATS[low_id]
        else:
            label_ru, cat = _translate_unknown_stat_id(stat_id, stat_type)
        formatted = format_stat_value(stat_id, stat_type, raw_val)
        entries.append(
            StatEntry(
                stat_id=stat_id,
                label_ru=label_ru,
                category=cat,
                stat_type=stat_type,
                raw_value=raw_val,
                formatted_value=formatted,
                is_zero=_is_zero_value(raw_val),
            )
        )
    return entries


def _build_computed_hidden_stats(stats: list[StatEntry]) -> list[StatEntry]:
    """Derive analytical stats not shown in the in-game menu from raw API counters."""
    nums: dict[str, float] = {}
    for s in stats:
        if isinstance(s.raw_value, (int, float)) and not isinstance(s.raw_value, bool):
            nums[s.stat_id.lower()] = float(s.raw_value)

    def _get(*keys: str) -> float | None:
        for k in keys:
            if k in nums:
                return nums[k]
        return None

    computed: list[StatEntry] = []

    def _add(cid: str, label: str, val: float, fmt: str) -> None:
        computed.append(
            StatEntry(
                stat_id=cid,
                label_ru=label,
                category="hidden",
                stat_type="COMPUTED",
                raw_value=val,
                formatted_value=fmt,
                is_zero=abs(val) < 1e-9,
            )
        )

    kills = _get("kil", "kil-pla", "pla-kil", "kills", "player-kills")
    deaths = _get("dea", "deaths")
    assists = _get("ast", "assists")
    if kills is not None and deaths is not None and assists is not None and (kills + deaths + assists) > 0:
        kda = (kills + assists) / deaths if deaths > 0 else (kills + assists)
        _add("calc-kda", "KDA (убийства + помощь / смерти)", kda, f"{kda:.2f}")

    fired = _get("sho-fir", "sht-fir")
    hit = _get("sho-hit", "sht-hit")
    head = _get("sho-hea")
    body = _get("sho-bod")
    limbs = _get("sho-lim")
    if fired is not None and hit is not None and fired > 0:
        acc = min(100.0, (hit / fired) * 100.0)
        _add("calc-acc", "Точность стрельбы", acc, f"{acc:.1f}%")
    if hit is not None and hit > 0:
        if head is not None and head > 0:
            hs = min(100.0, (head / hit) * 100.0)
            _add("calc-hs", "Доля попаданий в голову", hs, f"{hs:.1f}%")
        if body is not None and body > 0:
            bs = min(100.0, (body / hit) * 100.0)
            _add("calc-bod", "Доля попаданий в тело", bs, f"{bs:.1f}%")
        if limbs is not None and limbs > 0:
            ls = min(100.0, (limbs / hit) * 100.0)
            _add("calc-lim", "Доля попаданий в конечности", ls, f"{ls:.1f}%")

    dmg_dealt = _get("dam-dea-pla")
    dmg_rec = _get("dam-rec-pla")
    if dmg_dealt is not None and kills is not None and kills > 0:
        d_per_k = dmg_dealt / kills
        _add("calc-dmg-kill", "Средний урон за убийство игрока", d_per_k, format_number(round(d_per_k)))
    if dmg_dealt is not None and dmg_rec is not None and dmg_rec > 0:
        dmg_ratio = dmg_dealt / dmg_rec
        _add("calc-dmg-ratio", "Соотношение урона (нанес. / получ.)", dmg_ratio, f"{dmg_ratio:.2f}")

    upg_all = _get("equ-upg")
    upg_ok = _get("suc-equ-upg")
    if upg_all is not None and upg_ok is not None and upg_all > 0:
        upg_rate = min(100.0, (upg_ok / upg_all) * 100.0)
        _add("calc-upg-rate", "Успешность заточки снаряжения", upg_rate, f"{upg_rate:.1f}%")

    pt_ms = _get("pla-tim", "play-time", "play_time")
    par_ms = _get("par-tim")
    if pt_ms is not None and pt_ms > 0:
        hours = pt_ms / 3_600_000.0
        if par_ms is not None and par_ms > 0:
            sq_pct = min(100.0, (par_ms / pt_ms) * 100.0)
            _add("calc-party-pct", "Доля времени в отряде", sq_pct, f"{sq_pct:.1f}%")
        if hours >= 1.0:
            if kills is not None and kills > 0:
                kph = kills / hours
                _add("calc-kph", "Убийств игроков в час", kph, f"{kph:.2f}")
            muts = _get("mut-kil", "kil-mut")
            if muts is not None and muts > 0:
                mph = muts / hours
                _add("calc-mph", "Убито мутантов в час", mph, f"{mph:.1f}")

    bf_w, bf_l = _get("won-bf"), _get("lost-bf")
    if bf_w is not None and bf_l is not None and (bf_w + bf_l) > 0:
        bf_wr = (bf_w / (bf_w + bf_l)) * 100.0
        _add("calc-bf-wr", "Винрейт в «Противостоянии»", bf_wr, f"{bf_wr:.1f}%")
    bf_k, bf_d = _get("kills-bf"), _get("deaths-bf")
    if bf_k is not None and bf_d is not None and (bf_k + bf_d) > 0:
        bf_kd = bf_k / bf_d if bf_d > 0 else bf_k
        _add("calc-bf-kd", "K/D в «Противостоянии»", bf_kd, f"{bf_kd:.2f}")

    pr_p, pr_w = _get("pres-plays"), _get("pres-wins")
    if pr_p is not None and pr_w is not None and pr_p > 0:
        pr_wr = min(100.0, (pr_w / pr_p) * 100.0)
        _add("calc-pres-wr", "Винрейт в рейтинге Колизея", pr_wr, f"{pr_wr:.1f}%")
    pr_k, pr_d = _get("pres-kills"), _get("pres-deaths")
    if pr_k is not None and pr_d is not None and (pr_k + pr_d) > 0:
        pr_kd = pr_k / pr_d if pr_d > 0 else pr_k
        _add("calc-pres-kd", "K/D в рейтинге Колизея", pr_kd, f"{pr_kd:.2f}")

    tp_del, tp_mon = _get("tpacks-delivered"), _get("tpacks-money")
    if tp_del is not None and tp_mon is not None and tp_del > 0:
        avg_tp = tp_mon / tp_del
        _add("calc-tpack-avg", "Средний доход за посылку", avg_tp, f"{format_number(round(avg_tp))} ₽")

    return computed


def parse_player_profile(
    payload: dict[str, Any],
    *,
    region: str = "ru",
    fallback_name: str = "",
) -> PlayerProfile:
    """Parse GET /{region}/character/by-name/{character}/profile JSON response."""
    if not isinstance(payload, dict):
        payload = {}

    username = str(payload.get("username") or payload.get("name") or fallback_name or "").strip()
    uid = str(payload.get("uuid") or "").strip()
    alliance_raw, alliance_ru, alliance_color = resolve_alliance(
        payload.get("alliance") if payload.get("alliance") is not None else payload.get("faction")
    )
    status = str(payload.get("status") or "").strip()
    last_login = str(payload.get("lastLogin") or payload.get("last_login") or "").strip()

    raw_ach = payload.get("displayedAchievements")
    achievements = [str(a) for a in raw_ach if a] if isinstance(raw_ach, list) else []

    clan = _parse_clan_membership(payload.get("clan"))

    raw_stats = payload.get("stats")
    if raw_stats is None:
        raw_stats = payload.get("statistics")
    stats = _parse_stats_list(raw_stats)
    if stats:
        stats.extend(_build_computed_hidden_stats(stats))

    playtime_ms: int | None = None
    reg_time = ""
    for s in stats:
        low_id = s.stat_id.lower()
        if playtime_ms is None and low_id in PLAYTIME_STAT_IDS:
            if isinstance(s.raw_value, (int, float)) and not isinstance(s.raw_value, bool):
                playtime_ms = int(s.raw_value)
        if not reg_time and low_id in REG_TIME_IDS and s.raw_value:
            reg_time = str(s.raw_value)

    explicit_private = bool(
        payload.get("isPrivate")
        or payload.get("private")
        or payload.get("hidden")
        or status.lower() in ("private", "hidden")
    )
    is_private = explicit_private or (not stats and not last_login and playtime_ms is None and not clan)

    return PlayerProfile(
        username=username,
        region=region.strip().lower() or "ru",
        uuid=uid,
        alliance=alliance_raw,
        alliance_ru=alliance_ru,
        alliance_color=alliance_color,
        status=status,
        last_login=last_login,
        playtime_ms=playtime_ms,
        registration_time=reg_time,
        displayed_achievements=achievements,
        clan=clan,
        stats=stats,
        is_private=is_private,
        raw=payload,
    )


def extract_profile_bio(status: str) -> str:
    """Return custom player bio/status text (excluding online/offline/private flags)."""
    s = (status or "").strip()
    if not s or s.lower() in ("online", "offline", "private", "hidden"):
        return ""
    return s


def format_status_display(status: str, last_login: str) -> tuple[str, str]:
    """Return short (online/last_login text, color_hex) — never mixes long bio text into the header."""
    s = (status or "").strip()
    low = s.lower()
    if low == "online":
        return "● В сети", "#4ade80"
    if last_login:
        formatted = format_iso_date(last_login, include_time=True)
        return f"Последний вход: {formatted}", "#94a3b8"
    if low == "offline":
        return "Не в сети", "#7c879e"
    return "Не в сети", "#7c879e"


def load_recent_players(path: Path) -> list[RecentPlayerEntry]:
    """Load recent player searches / bookmarks from JSON file."""
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    out: list[RecentPlayerEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        reg = str(item.get("region") or "ru").strip().lower()
        if reg not in REGIONS:
            reg = "ru"
        out.append(
            RecentPlayerEntry(
                name=name,
                region=reg,
                alliance_ru=str(item.get("alliance_ru") or "").strip(),
                clan_tag=str(item.get("clan_tag") or "").strip(),
                pinned=bool(item.get("pinned", False)),
                searched_at=str(item.get("searched_at") or "").strip(),
            )
        )
    return out


def save_recent_players(path: Path, entries: list[RecentPlayerEntry]) -> None:
    """Persist recent player searches / bookmarks to JSON file."""
    payload = [asdict(e) for e in entries]
    atomic_write_json(path, payload, indent=2)


def record_recent_player(
    entries: list[RecentPlayerEntry],
    *,
    name: str,
    region: str,
    alliance_ru: str = "",
    clan_tag: str = "",
    max_recent: int = MAX_RECENT_PLAYERS,
) -> list[RecentPlayerEntry]:
    """Insert or bump a player search entry, preserving pinned bookmarks and capping unpinned history."""
    clean_name = name.strip()
    clean_reg = region.strip().lower() or "ru"
    if not clean_name:
        return list(entries)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    key = (clean_name.lower(), clean_reg)
    was_pinned = False
    remaining: list[RecentPlayerEntry] = []
    for e in entries:
        if (e.name.lower(), e.region.lower()) == key:
            was_pinned = was_pinned or e.pinned
            continue
        remaining.append(e)

    new_entry = RecentPlayerEntry(
        name=clean_name,
        region=clean_reg,
        alliance_ru=alliance_ru,
        clan_tag=clan_tag,
        pinned=was_pinned,
        searched_at=now_iso,
    )

    pinned = [e for e in remaining if e.pinned]
    unpinned = [e for e in remaining if not e.pinned]
    if new_entry.pinned:
        pinned.insert(0, new_entry)
    else:
        unpinned.insert(0, new_entry)
    unpinned = unpinned[: max(1, max_recent)]
    return pinned + unpinned


def toggle_pin_player(entries: list[RecentPlayerEntry], name: str, region: str) -> list[RecentPlayerEntry]:
    """Toggle bookmark pin status for a saved player entry."""
    key = (name.strip().lower(), region.strip().lower())
    updated: list[RecentPlayerEntry] = []
    for e in entries:
        if (e.name.lower(), e.region.lower()) == key:
            updated.append(
                RecentPlayerEntry(
                    name=e.name,
                    region=e.region,
                    alliance_ru=e.alliance_ru,
                    clan_tag=e.clan_tag,
                    pinned=not e.pinned,
                    searched_at=e.searched_at,
                )
            )
        else:
            updated.append(e)
    pinned = [e for e in updated if e.pinned]
    unpinned = [e for e in updated if not e.pinned]
    return pinned + unpinned


# ── Clan Tenure, Activity Summary, Roster & Local Clan History ───────────────


@dataclass
class ClanMemberRecord:
    name: str
    rank: str = ""
    rank_ru: str = "Участник"
    join_time: str = ""


@dataclass
class ClanHistoryEvent:
    observed_at: str
    clan_id: str = ""
    clan_tag: str = ""
    clan_name: str = ""
    rank_ru: str = ""
    alliance_ru: str = ""
    join_time: str = ""
    event_type: str = "snapshot"  # snapshot | joined | changed | rank_changed | left


def format_elapsed_since(iso_str: str, *, now_utc: datetime | None = None) -> str:
    """Format elapsed duration since an ISO-8601 date in Russian (e.g. '1 г. 3 мес. (456 дн.)')."""
    dt = parse_iso_datetime(iso_str)
    if dt is None:
        return "—"
    now = now_utc or datetime.now(timezone.utc)
    delta = now - dt.astimezone(timezone.utc)
    days = max(0, delta.days)
    if days == 0:
        return "сегодня"
    if days < 30:
        return f"{days} дн."
    years, rem_days = divmod(days, 365)
    months = rem_days // 30
    parts: list[str] = []
    if years > 0:
        parts.append(f"{years} г.")
    if months > 0:
        parts.append(f"{months} мес.")
    if not parts:
        return f"{days} дн."
    return f"{' '.join(parts)} ({days} дн.)"


def parse_clan_members(payload: Any) -> list[ClanMemberRecord]:
    """Parse GET /{region}/clan/{clan-id}/members response into sorted member records."""
    if isinstance(payload, dict):
        raw_list = payload.get("members") or payload.get("items") or []
    elif isinstance(payload, list):
        raw_list = payload
    else:
        raw_list = []

    rank_order = {
        "LEADER": 0,
        "COLONEL": 1,
        "OFFICER": 2,
        "SERGEANT": 3,
        "SOLDIER": 4,
        "FIGHTER": 4,
        "COMMONER": 5,
        "RECRUIT": 6,
    }

    records: list[ClanMemberRecord] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("username") or "").strip()
        if not name:
            continue
        raw_rank, rank_ru = resolve_clan_rank(item.get("rank") or item.get("memberRole"))
        join_time = str(item.get("joinTime") or item.get("join_time") or "").strip()
        records.append(ClanMemberRecord(name=name, rank=raw_rank, rank_ru=rank_ru, join_time=join_time))

    records.sort(key=lambda r: (rank_order.get(r.rank.upper(), 99), r.name.lower()))
    return records


def build_clan_activity_summary(profile: PlayerProfile) -> list[tuple[str, str]]:
    """Extract all clan/faction/base-warfare stats from a player's profile."""
    by_id = {s.stat_id.lower(): s for s in profile.stats}
    rows: list[tuple[str, str]] = []

    def _add_stat(sid: str, label: str) -> None:
        st = by_id.get(sid)
        if st is not None:
            rows.append((label, st.formatted_value))

    _add_stat("unit-ent", "Вступлений в подразделения (кланы)")
    _add_stat("gui-ent", "Вступлений в группировки")
    _add_stat("joined-guild", "Дата вступления в подразделение")
    _add_stat("bas-cap-amo", "Захвачено баз")
    _add_stat("bas-cap-tim", "Время захвата баз")
    _add_stat("bas-def-amo", "Защищено баз")
    _add_stat("bas-def-tim", "Время защиты баз")
    return rows


def _player_history_key(region: str, username: str) -> str:
    return f"{region.strip().lower() or 'ru'}:{username.strip().lower()}"


def _load_all_clan_histories(path: Path) -> dict[str, list[dict[str, Any]]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _parse_clan_history_events(raw_events: Any) -> list[ClanHistoryEvent]:
    out: list[ClanHistoryEvent] = []
    if not isinstance(raw_events, list):
        return out
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        out.append(
            ClanHistoryEvent(
                observed_at=str(item.get("observed_at") or ""),
                clan_id=str(item.get("clan_id") or ""),
                clan_tag=str(item.get("clan_tag") or ""),
                clan_name=str(item.get("clan_name") or ""),
                rank_ru=str(item.get("rank_ru") or ""),
                alliance_ru=str(item.get("alliance_ru") or ""),
                join_time=str(item.get("join_time") or ""),
                event_type=str(item.get("event_type") or "snapshot"),
            )
        )
    return out


def load_player_clan_history(path: Path, region: str, username: str) -> list[ClanHistoryEvent]:
    """Load locally tracked clan history events for a specific player (newest first)."""
    all_hist = _load_all_clan_histories(path)
    return _parse_clan_history_events(all_hist.get(_player_history_key(region, username), []))


def record_player_clan_snapshot(path: Path, profile: PlayerProfile) -> list[ClanHistoryEvent]:
    """Record a player's current clan state if it changed since the last observation."""
    if not profile.username:
        return []
    all_hist = _load_all_clan_histories(path)
    key = _player_history_key(profile.region, profile.username)
    existing = _parse_clan_history_events(all_hist.get(key, []))

    cur_cid = profile.clan.clan_id if profile.clan else ""
    cur_tag = profile.clan.tag if profile.clan else ""
    cur_name = profile.clan.name if profile.clan else ""
    cur_rank = profile.clan.rank_ru if profile.clan else ""
    cur_join = profile.clan.join_time if profile.clan else ""
    cur_ally = profile.alliance_ru

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if existing:
        last = existing[0]
        same_clan = (last.clan_id == cur_cid) and (last.clan_tag == cur_tag) and (last.clan_name == cur_name)
        same_rank = last.rank_ru == cur_rank
        same_ally = last.alliance_ru == cur_ally
        if same_clan and same_rank and same_ally:
            return existing
        if not cur_cid and not cur_name and (last.clan_id or last.clan_name):
            ev_type = "left"
        elif cur_cid and not (last.clan_id or last.clan_name):
            ev_type = "joined"
        elif not same_clan:
            ev_type = "changed"
        else:
            ev_type = "rank_changed"
    else:
        ev_type = "joined" if (cur_cid or cur_name) else "snapshot"

    new_ev = ClanHistoryEvent(
        observed_at=now_iso,
        clan_id=cur_cid,
        clan_tag=cur_tag,
        clan_name=cur_name,
        rank_ru=cur_rank,
        alliance_ru=cur_ally,
        join_time=cur_join,
        event_type=ev_type,
    )
    updated = [new_ev] + existing[:29]
    all_hist[key] = [asdict(e) for e in updated]
    atomic_write_json(path, all_hist, indent=2)
    return updated

