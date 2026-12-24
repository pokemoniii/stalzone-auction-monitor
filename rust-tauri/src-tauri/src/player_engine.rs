//! EXBO player profile parsing, Russian stat localization, formatting, and history persistence.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::Path;

use chrono::{DateTime, Local, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::models::{atomic_write_json, parse_iso_dt, AppError};

pub const REGIONS: &[&str] = &["ru", "eu", "na", "sea"];
pub const MAX_RECENT_PLAYERS: usize = 10;

pub const STAT_CATEGORY_ORDER: &[&str] = &["hidden", "pvp", "pve", "survival", "economy", "modes"];

pub fn stat_category_label(cat: &str) -> &'static str {
    match cat {
        "hidden" => "🔍 Скрытая и расчётная статистика",
        "pvp" => "⚔ PvP и бой",
        "pve" => "☣ PvE и активность",
        "survival" => "🏃 Выживание и исследование",
        "economy" => "💰 Экономика и Убежище",
        "modes" => "🏆 Режимы и операции",
        _ => "🏃 Выживание и исследование",
    }
}

pub fn stat_category_short(cat: &str) -> &'static str {
    match cat {
        "hidden" => "🔍 Скрытая",
        "pvp" => "⚔ PvP",
        "pve" => "☣ PvE",
        "survival" => "🏃 Выживание",
        "economy" => "💰 Экономика",
        "modes" => "🏆 Режимы",
        _ => "🏃 Выживание",
    }
}

pub const ALLIANCE_META: &[(&str, &str, &str)] = &[
    ("stalker", "Сталкеры", "#38bdf8"),
    ("stalkers", "Сталкеры", "#38bdf8"),
    ("bandit", "Бандиты", "#f97316"),
    ("bandits", "Бандиты", "#f97316"),
    ("duty", "Долг", "#ef4444"),
    ("frontier", "Рубеж", "#ef4444"),
    ("freedom", "Свобода", "#22c55e"),
    ("rise", "Заря", "#22c55e"),
    ("mercenaries", "Наёмники", "#3b82f6"),
    ("mercenary", "Наёмники", "#3b82f6"),
    ("mercs", "Наёмники", "#3b82f6"),
    ("covenant", "Завет", "#a855f7"),
    ("loners", "Одиночки", "#38bdf8"),
];

pub const CLAN_RANK_RU: &[(&str, &str)] = &[
    ("RECRUIT", "Рекрут"),
    ("COMMONER", "Рядовой"),
    ("SOLDIER", "Боец"),
    ("FIGHTER", "Боец"),
    ("SERGEANT", "Сержант"),
    ("OFFICER", "Офицер"),
    ("COLONEL", "Полковник"),
    ("LEADER", "Лидер"),
];

pub const IGNORED_STAT_IDS: &[&str] = &["arcade-match-hist", "pres-match-hist"];
pub const IGNORED_STAT_TYPES: &[&str] = &["SLIDING_MATCH_HISTORY"];

/// Complete official EXBO-Studio/stalcraft-database ru/stats.json mapping (+ legacy aliases).
/// (key, label_ru, category, unit_hint)
/// unit_hint: "" | "duration_ms" | "percent" | "distance_m" | "date" | "currency" | "decimal"
pub const KNOWN_STATS: &[(&str, &str, &str, &str)] = &[
    // ── PvP и бой ────────────────────────────────────────────────────────────
    ("kil", "Убито игроков", "pvp", ""),
    ("ast", "Помощь в убийстве", "pvp", ""),
    ("dea", "Смертей", "pvp", ""),
    ("max-kil-ser", "Максимальная серия убийств", "pvp", ""),
    ("kni-kil", "Зарезано игроков", "pvp", ""),
    ("exp-kil", "Взорвано игроков", "pvp", ""),
    ("bul-dea", "Смертей от пуль", "pvp", ""),
    ("col-dea", "Смертей от холодного оружия", "pvp", ""),
    ("exp-dea", "Смертей от взрывов", "pvp", ""),
    ("dam-dea-pla", "Нанесено урона игрокам", "pvp", ""),
    ("dam-rec-pla", "Получено урона от игроков", "pvp", ""),
    ("dam-dea-all", "Нанесено урона всего", "pvp", ""),
    ("dam-rec-all", "Получено урона всего", "pvp", ""),
    ("dam-exp", "Урон игрокам взрывами", "pvp", ""),
    ("sho-fir", "Выстрелов произведено", "pvp", ""),
    ("sho-hit", "Количество попаданий", "pvp", ""),
    ("sho-hea", "Попаданий в голову", "pvp", ""),
    ("sho-bod", "Попаданий в тело", "pvp", ""),
    ("sho-lim", "Попаданий в конечности", "pvp", ""),
    ("gre-thr", "Гранат брошено", "pvp", ""),
    ("bas-cap-amo", "Захвачено баз", "hidden", ""),
    ("bas-cap-tim", "Время захвата баз", "hidden", "duration_ms"),
    ("bas-def-amo", "Защищено баз", "hidden", ""),
    ("bas-def-tim", "Время защиты баз", "hidden", "duration_ms"),
    // Legacy / wrapper aliases
    ("kil-pla", "Убито игроков", "pvp", ""),
    ("pla-kil", "Убито игроков", "pvp", ""),
    ("kills", "Убито игроков", "pvp", ""),
    ("deaths", "Смертей", "pvp", ""),
    ("acc", "Точность", "pvp", "percent"),
    ("accuracy", "Точность", "pvp", "percent"),
    // ── PvE и активность ─────────────────────────────────────────────────────
    ("mut-kil", "Убито мутантов", "pve", ""),
    ("npc-kil", "Убито NPC", "pve", ""),
    ("mut-pse-kil", "Убито диких гончих", "pve", ""),
    ("mut-dog-kil", "Убито шавок", "pve", ""),
    ("mut-flsh-kil", "Убито хрюш", "pve", ""),
    ("mut-psi-kil", "Убито пси-гончих", "pve", ""),
    ("mut-boar-kil", "Убито кабанов", "pve", ""),
    ("mut-krv-kil", "Убито упырей", "pve", ""),
    ("mut-elp-kil", "Убито шнырей", "pve", ""),
    ("mut-gig-kil", "Убито буреломов", "pve", ""),
    ("mut-tush-kil", "Убито крыс", "pve", ""),
    ("mut-chi-kill", "Убито бестий", "pve", ""),
    ("art-col", "Артефактов собрано", "pve", ""),
    ("sgn-fnd", "Обнаружено сигналов", "pve", ""),
    ("scn-cnt", "Сканирований проведено", "pve", ""),
    ("mining-count", "Тайников выкопано", "pve", ""),
    ("air-drops-fnd", "Обнаружено сброшенных контейнеров", "pve", ""),
    ("air-drops-hckd", "Взломано сброшенных контейнеров", "pve", ""),
    ("dun-pas", "Данжей пройдено", "pve", ""),
    ("que-fin", "Заданий завершено", "pve", ""),
    ("dai-que-fin", "Ежедневных заданий завершено", "pve", ""),
    // Legacy aliases
    ("kil-mut", "Убито мутантов", "pve", ""),
    // ── Выживание и исследование ─────────────────────────────────────────────
    ("pla-tim", "Времени в игре", "survival", "duration_ms"),
    ("par-tim", "Времени в отряде", "survival", "duration_ms"),
    ("reg-tim", "Пришёл в Зону", "survival", "date"),
    ("dis-on-foo", "Преодолено пешком", "survival", "distance_m"),
    ("dis-cra", "Преодолено ползком", "survival", "distance_m"),
    ("dis-sne", "Преодолено крадучись", "survival", "distance_m"),
    ("dis-air", "Преодолено в полёте (падении)", "survival", "distance_m"),
    ("tpacks-distance", "Преодолено с торговым рюкзаком", "survival", "distance_m"),
    ("ano-dea", "Смертей от аномалий", "survival", ""),
    ("fun-ano-dea", "Смертей от «Омута»", "survival", ""),
    ("car-ano-dea", "Смертей от «Волчка»", "survival", ""),
    ("kis-ano-dea", "Смертей от «Холодца»", "survival", ""),
    ("tra-ano-dea", "Смертей от «Батута»", "survival", ""),
    ("lig-ano-dea", "Смертей от «Зажигалки»", "survival", ""),
    ("ste-ano-dea", "Смертей от «Чайника»", "survival", ""),
    ("ele-ano-dea", "Смертей от «Разряда»", "survival", ""),
    ("cir-ano-dea", "Смертей от «Пекла»", "survival", ""),
    ("rad-dea", "Смертей от заражения", "survival", ""),
    ("ble-to-dea", "Смертей от кровопотери", "survival", ""),
    ("fal-dea", "Смертей от падения", "survival", ""),
    ("suf-dea", "Смертей от удушья", "survival", ""),
    ("suicides", "Самоубийств", "survival", ""),
    ("med-sup-use", "Медикаментов использовано", "survival", ""),
    ("foo-eat", "Пищи съедено", "survival", ""),
    ("scr-thr", "Болтов брошено", "survival", ""),
    ("blizzard-won", "Пережито аномальных буранов", "survival", ""),
    ("ach-gai", "Достижений получено", "survival", ""),
    ("ach-points", "Очки достижений", "hidden", ""),
    ("gui-ent", "Вступлений в группировки", "survival", ""),
    ("unit-ent", "Вступлений в подразделения", "survival", ""),
    ("joined-guild", "Вступил в подразделение", "hidden", "date"),
    ("cha-mes-sen", "Сообщений в чат отправлено", "survival", ""),
    ("raffle-tickets-ny22", "Найдено билетов участника (НГ-22)", "survival", ""),
    // Legacy aliases
    ("play-time", "Времени в игре", "survival", "duration_ms"),
    ("play_time", "Времени в игре", "survival", "duration_ms"),
    ("dis-wal", "Преодолено пешком", "survival", "distance_m"),
    // ── Экономика и Убежище ──────────────────────────────────────────────────
    ("max-mon-amo", "Макс. денег на счету", "economy", "currency"),
    ("mon-gai-tra", "Заработано от продажи торговцам", "economy", "currency"),
    ("mon-gai-que", "Заработано с квестов", "economy", "currency"),
    ("mon-gai-dro", "Найдено денег", "economy", "currency"),
    ("ite-bou-tra", "Куплено вещей у торговцев", "economy", ""),
    ("ite-sol-tra", "Продано вещей торговцам", "economy", ""),
    ("tra", "Успешных обменов", "economy", ""),
    ("ite-cra", "Изготовлено предметов", "economy", ""),
    ("equ-upg", "Апгрейдов снаряжения", "economy", ""),
    ("suc-equ-upg", "Успешных апгрейдов снаряжения", "economy", ""),
    ("wea-fix", "Отремонтировано оружия", "economy", ""),
    ("arm-fix", "Отремонтировано брони", "economy", ""),
    ("back-fix", "Отремонтировано рюкзаков", "economy", ""),
    ("tpacks-delivered", "Доставлено посылок", "economy", ""),
    ("tpacks-inter", "Перехвачено посылок", "economy", ""),
    ("tpacks-craft", "Изготовлено посылок", "economy", ""),
    ("tpacks-money", "Заработано на доставке посылок", "economy", "currency"),
    ("tpacks-money-w", "Потрачено на посылки", "economy", "currency"),
    ("hid-wrk-crft", "Создано на верстаке (Убежище)", "economy", ""),
    ("hid-lab-crft", "Создано на лаб. столе (Убежище)", "economy", ""),
    ("hid-ktch-crft", "Создано на кух. столе (Убежище)", "economy", ""),
    ("hid-enrg", "Сожжено энергии в Убежище", "economy", ""),
    ("hid-plc", "Поставлено объектов в Убежище", "economy", ""),
    ("hid-mat-mon", "Потрачено ресурсов в Убежище", "economy", "currency"),
    // Legacy aliases
    ("mon-ear", "Заработано денег", "economy", "currency"),
    ("mon-spe", "Потрачено денег", "economy", "currency"),
    // ── Режимы и операции ────────────────────────────────────────────────────
    ("completed-ops", "Операций пройдено", "modes", ""),
    ("big-cleanup-completed-ops", "Операций «Большая уборка» пройдено", "modes", ""),
    ("focus-completed-ops", "Операций «Фокусировка» пройдено", "modes", ""),
    ("sea-alienation-completed-ops", "Операций «Море отчуждения» пройдено", "modes", ""),
    ("sea-anienation-completed-ops", "Операций «Море отчуждения» пройдено", "modes", ""),
    ("kills-ops", "Противников убито в Операциях", "modes", ""),
    ("big-cleanup-max-key-ops", "Макс. допуск «Большая уборка»", "modes", ""),
    ("focus-max-key-ops", "Макс. допуск «Фокусировка»", "modes", ""),
    ("sea-alienation-max-key-ops", "Макс. допуск «Море отчуждения»", "modes", ""),
    ("min-time-ops", "Мин. время прохождения Операции", "hidden", "duration_ms"),
    ("big-cleanup-min-time-ops", "Мин. время «Большая уборка»", "hidden", "duration_ms"),
    ("focus-min-time-ops", "Мин. время «Фокусировка»", "hidden", "duration_ms"),
    ("sea-alienation-min-time-ops", "Мин. время «Море отчуждения»", "hidden", "duration_ms"),
    ("sea-anienation-min-time-ops", "Мин. время «Море отчуждения»", "hidden", "duration_ms"),
    ("avg-time-ops", "Среднее время прохождения Операции", "hidden", "duration_ms"),
    ("total-time-ops", "Всего времени в Операциях", "hidden", "duration_ms"),
    ("deaths-ops", "Смертей в Операциях", "modes", ""),
    ("scout-powerful-shot-damage-ops", "Урон «Мощным выстрелом» (Операции)", "modes", ""),
    ("scout-powerful-shot-max-damage-ops", "Макс. урон «Мощным выстрелом»", "modes", ""),
    ("support-healed-ops", "Исцелено «Лечебными патронами»", "modes", ""),
    ("support-grenades-used-ops", "Использований «Лечебного состава»", "modes", ""),
    ("tank-damage-delayed-ops", "Урона отложено «Отложенным уроном»", "modes", ""),
    ("tank-ultimate-max-damage-ops", "Макс. урон «Тремором»", "modes", ""),
    ("incident-part", "Операций с группой Костелевского", "modes", ""),
    ("incident-win", "Успешных операций с гр. Костелевского", "modes", ""),
    ("part-bf", "Игр в «Противостоянии»", "modes", ""),
    ("won-bf", "Побед в «Противостоянии»", "modes", ""),
    ("lost-bf", "Поражений в «Противостоянии»", "modes", ""),
    ("kills-bf", "Убийств в «Противостоянии»", "modes", ""),
    ("deaths-bf", "Смертей в «Противостоянии»", "modes", ""),
    ("gg-won", "Побед в «Гонке Вооружений»", "modes", ""),
    ("fights-part", "Участий в поединках", "modes", ""),
    ("won-fights-equal", "Побед в поединках (равные условия)", "modes", ""),
    ("won-fights-personal", "Побед в поединках (личное снаряж.)", "modes", ""),
    ("earned-on-arenas", "Выиграно на ставках", "modes", "currency"),
    ("br-count", "Сыграно королевских битв", "modes", ""),
    ("br-won", "Побед в королевской битве", "modes", ""),
    ("br-kills", "Убийств в королевской битве", "modes", ""),
    ("br-tasks", "Выполнено задач в королевской битве", "modes", ""),
    ("ravent-count", "Матчей в Арене Ворона", "modes", ""),
    ("ravent-won", "Побед в Арене Ворона", "modes", ""),
    ("pres-plays", "Игр в рейтинге Колизея", "modes", ""),
    ("pres-wins", "Побед в рейтинге Колизея", "modes", ""),
    ("pres-kills", "Убийств в рейтинге Колизея", "modes", ""),
    ("pres-deaths", "Смертей в рейтинге Колизея", "modes", ""),
    ("pres-captures", "Захвачено Разломов (Колизей)", "modes", ""),
    ("pres-bat-plc", "Внесено Батарей в Установки (Колизей)", "modes", ""),
    ("pres-recharged", "Заряжено Установок (Колизей)", "modes", ""),
    ("pres-plr-spot", "Обнаружено противников (Колизей)", "modes", ""),
    ("pres-cmbt-pts", "Боевых очков (Колизей)", "modes", ""),
    ("pres-sup-pts", "Очков поддержки (Колизей)", "modes", ""),
    ("pres-ctrl-pts", "Очков объектов (Колизей)", "modes", ""),
    ("pres-revives", "Возрождено игроков (Колизей)", "modes", ""),
    ("rudolf-dmg", "Суммарный урон по Рудольфу", "modes", ""),
    ("rudolf-won", "Победы над Рудольфом", "modes", ""),
    ("rudolf-deaths", "Смерти на арене Рудольфа", "modes", ""),
    ("rudolf-streak", "Победы над Рудольфом подряд", "modes", ""),
];

pub const PLAYTIME_STAT_IDS: &[&str] = &["pla-tim", "play-time", "play_time", "time-played"];
pub const KILLS_STAT_IDS: &[&str] = &["kil", "kil-pla", "pla-kil", "kills", "player-kills"];
pub const DEATHS_STAT_IDS: &[&str] = &["dea", "deaths"];
pub const MUTANTS_STAT_IDS: &[&str] = &["mut-kil", "kil-mut", "mutant-kills"];
pub const ARTEFACTS_STAT_IDS: &[&str] = &["art-col", "art-fou", "artefacts-found"];
pub const SHOTS_FIRED_IDS: &[&str] = &["sho-fir", "sht-fir", "shots-fired"];
pub const SHOTS_HIT_IDS: &[&str] = &["sho-hit", "sht-hit", "shots-hit"];
pub const SHOTS_HEAD_IDS: &[&str] = &["sho-hea", "kil-hea", "headshots"];
pub const MAX_MONEY_IDS: &[&str] = &["max-mon-amo"];
pub const REG_TIME_IDS: &[&str] = &["reg-tim", "reg-dat", "registration-date"];

fn lookup_known_stat(id_lower: &str) -> Option<(&'static str, &'static str, &'static str)> {
    KNOWN_STATS
        .iter()
        .find(|(k, _, _, _)| *k == id_lower)
        .map(|(_, l, c, u)| (*l, *c, *u))
}

pub fn stat_priority(id_lower: &str) -> usize {
    KNOWN_STATS
        .iter()
        .position(|(k, _, _, _)| *k == id_lower)
        .unwrap_or(9999)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StatEntry {
    pub stat_id: String,
    pub label_ru: String,
    pub category: String,
    pub stat_type: String,
    pub raw_value: Value,
    pub formatted_value: String,
    #[serde(default)]
    pub is_zero: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ClanInfo {
    #[serde(default)]
    pub clan_id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub tag: String,
    #[serde(default)]
    pub level: Option<i64>,
    #[serde(default)]
    pub level_points: Option<i64>,
    #[serde(default)]
    pub registration_time: String,
    #[serde(default)]
    pub alliance: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub leader: String,
    #[serde(default)]
    pub member_count: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ClanMembership {
    #[serde(default)]
    pub clan_id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub tag: String,
    #[serde(default)]
    pub rank: String,
    #[serde(default)]
    pub rank_ru: String,
    #[serde(default)]
    pub join_time: String,
    #[serde(default)]
    pub info: Option<ClanInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ClanMemberRecord {
    pub name: String,
    #[serde(default)]
    pub rank: String,
    #[serde(default = "default_member_rank")]
    pub rank_ru: String,
    #[serde(default)]
    pub join_time: String,
}

fn default_member_rank() -> String {
    "Участник".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClanHistoryEvent {
    pub observed_at: String,
    #[serde(default)]
    pub clan_id: String,
    #[serde(default)]
    pub clan_tag: String,
    #[serde(default)]
    pub clan_name: String,
    #[serde(default)]
    pub rank_ru: String,
    #[serde(default)]
    pub alliance_ru: String,
    #[serde(default)]
    pub join_time: String,
    #[serde(default = "default_event_type")]
    pub event_type: String,
}

fn default_event_type() -> String {
    "snapshot".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlayerProfile {
    pub username: String,
    pub region: String,
    #[serde(default)]
    pub uuid: String,
    #[serde(default)]
    pub alliance: String,
    #[serde(default = "default_no_alliance")]
    pub alliance_ru: String,
    #[serde(default = "default_alliance_color")]
    pub alliance_color: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub last_login: String,
    #[serde(default)]
    pub playtime_ms: Option<i64>,
    #[serde(default)]
    pub registration_time: String,
    #[serde(default)]
    pub displayed_achievements: Vec<String>,
    #[serde(default)]
    pub clan: Option<ClanMembership>,
    #[serde(default)]
    pub stats: Vec<StatEntry>,
    #[serde(default)]
    pub is_private: bool,
}

fn default_no_alliance() -> String {
    "Без группировки".to_string()
}

fn default_alliance_color() -> String {
    "#94a3b8".to_string()
}

impl PlayerProfile {
    pub fn has_stats(&self) -> bool {
        !self.stats.is_empty()
    }

    pub fn stats_by_category(&self, hide_zeros: bool) -> BTreeMap<String, Vec<StatEntry>> {
        let mut grouped: BTreeMap<String, Vec<StatEntry>> = BTreeMap::new();
        for &cat in STAT_CATEGORY_ORDER {
            grouped.insert(cat.to_string(), Vec::new());
        }
        for s in &self.stats {
            if hide_zeros && s.is_zero {
                continue;
            }
            let cat = if grouped.contains_key(&s.category) {
                s.category.as_str()
            } else {
                "survival"
            };
            grouped.entry(cat.to_string()).or_default().push(s.clone());
        }
        for list in grouped.values_mut() {
            list.sort_by(|a, b| {
                stat_priority(&a.stat_id.to_lowercase())
                    .cmp(&stat_priority(&b.stat_id.to_lowercase()))
                    .then_with(|| a.label_ru.cmp(&b.label_ru))
            });
        }
        grouped
    }

    pub fn find_numeric_stat(&self, ids: &[&str]) -> Option<f64> {
        for s in &self.stats {
            let low = s.stat_id.to_lowercase();
            if ids.contains(&low.as_str()) {
                if let Some(n) = s.raw_value.as_f64() {
                    return Some(n);
                }
            }
        }
        None
    }

    pub fn kills(&self) -> Option<i64> {
        self.find_numeric_stat(KILLS_STAT_IDS).map(|v| v as i64)
    }

    pub fn deaths(&self) -> Option<i64> {
        self.find_numeric_stat(DEATHS_STAT_IDS).map(|v| v as i64)
    }

    pub fn kd_ratio(&self) -> Option<f64> {
        let k = self.find_numeric_stat(KILLS_STAT_IDS)?;
        let d = self.find_numeric_stat(DEATHS_STAT_IDS)?;
        if d <= 0.0 {
            Some(k)
        } else {
            Some(k / d)
        }
    }

    pub fn accuracy_pct(&self) -> Option<f64> {
        let fired = self.find_numeric_stat(SHOTS_FIRED_IDS)?;
        let hit = self.find_numeric_stat(SHOTS_HIT_IDS)?;
        if fired <= 0.0 {
            return None;
        }
        Some(((hit / fired) * 100.0).min(100.0))
    }

    pub fn headshot_pct(&self) -> Option<f64> {
        let hit = self.find_numeric_stat(SHOTS_HIT_IDS)?;
        let head = self.find_numeric_stat(SHOTS_HEAD_IDS)?;
        if hit <= 0.0 {
            return None;
        }
        Some(((head / hit) * 100.0).min(100.0))
    }

    pub fn mutants_killed(&self) -> Option<i64> {
        self.find_numeric_stat(MUTANTS_STAT_IDS).map(|v| v as i64)
    }

    pub fn artefacts_collected(&self) -> Option<i64> {
        self.find_numeric_stat(ARTEFACTS_STAT_IDS).map(|v| v as i64)
    }

    pub fn max_money(&self) -> Option<i64> {
        self.find_numeric_stat(MAX_MONEY_IDS).map(|v| v as i64)
    }

    /// Build KPI overview map for the frontend PlayerPage.
    pub fn overview_map(&self) -> BTreeMap<String, Value> {
        let mut map = BTreeMap::new();
        map.insert("kills".to_string(), serde_json::json!(self.kills()));
        map.insert("deaths".to_string(), serde_json::json!(self.deaths()));
        map.insert("kd".to_string(), serde_json::json!(self.kd_ratio()));
        map.insert("accuracy_pct".to_string(), serde_json::json!(self.accuracy_pct()));
        map.insert("headshot_pct".to_string(), serde_json::json!(self.headshot_pct()));
        map.insert("playtime_ms".to_string(), serde_json::json!(self.playtime_ms));
        map.insert(
            "playtime_formatted".to_string(),
            serde_json::json!(format_duration_ms(self.playtime_ms.map(|v| v as f64), true)),
        );
        map.insert("mutants_killed".to_string(), serde_json::json!(self.mutants_killed()));
        map.insert(
            "artefacts_collected".to_string(),
            serde_json::json!(self.artefacts_collected()),
        );
        map.insert("max_money".to_string(), serde_json::json!(self.max_money()));
        map.insert(
            "registration_time".to_string(),
            serde_json::json!(self.registration_time),
        );
        map
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RecentPlayerEntry {
    pub name: String,
    pub region: String,
    #[serde(default)]
    pub alliance_ru: String,
    #[serde(default)]
    pub clan_tag: String,
    #[serde(default, alias = "bookmarked")]
    pub pinned: bool,
    #[serde(default, alias = "last_checked")]
    pub searched_at: String,
}

pub fn resolve_alliance(raw_alliance: Option<&Value>) -> (String, String, String) {
    let key = match raw_alliance {
        Some(Value::Object(map)) => map
            .get("id")
            .or_else(|| map.get("name"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Null) | None => String::new(),
        Some(other) => other.to_string().trim().to_string(),
    };
    let low = key.to_lowercase();
    if low.is_empty() || low == "none" || low == "null" {
        return (
            String::new(),
            "Без группировки".to_string(),
            "#94a3b8".to_string(),
        );
    }
    if let Some(&(_, lbl, color)) = ALLIANCE_META.iter().find(|&&(k, _, _)| k == low) {
        return (low, lbl.to_string(), color.to_string());
    }
    (low, key, "#94a3b8".to_string())
}

pub fn resolve_clan_rank(raw_rank: &str) -> (String, String) {
    let raw = raw_rank.trim();
    if raw.is_empty() {
        return (String::new(), "Участник".to_string());
    }
    let up = raw.to_uppercase();
    let ru = CLAN_RANK_RU
        .iter()
        .find(|&&(k, _)| k == up)
        .map(|&(_, v)| v)
        .unwrap_or(raw);
    (raw.to_string(), ru.to_string())
}

pub fn format_iso_date(iso_str: &str, include_time: bool) -> String {
    let Some(dt) = parse_iso_dt(iso_str) else {
        let s = iso_str.trim();
        return if s.is_empty() {
            "—".to_string()
        } else {
            s.to_string()
        };
    };
    let local_dt = dt.with_timezone(&Local);
    if include_time {
        local_dt.format("%d.%m.%Y %H:%M").to_string()
    } else {
        local_dt.format("%d.%m.%Y").to_string()
    }
}

fn format_int_spaced(val: i64) -> String {
    let neg = val < 0;
    let digits = val.unsigned_abs().to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3 + 1);
    if neg {
        out.push('-');
    }
    let len = digits.len();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (len - i) % 3 == 0 {
            out.push(' ');
        }
        out.push(ch);
    }
    out
}

pub fn format_duration_ms(ms: Option<f64>, show_days: bool) -> String {
    let Some(ms_val) = ms else {
        return "—".to_string();
    };
    if !ms_val.is_finite() {
        return "—".to_string();
    }
    let total_sec = (ms_val.max(0.0) / 1000.0).floor() as i64;
    if total_sec < 60 {
        return format!("{total_sec} сек");
    }
    let total_min = total_sec / 60;
    let rem_sec = total_sec % 60;
    if total_min < 60 {
        return if rem_sec > 0 {
            format!("{total_min} мин {rem_sec} сек")
        } else {
            format!("{total_min} мин")
        };
    }
    let total_hours = total_min / 60;
    let rem_min = total_min % 60;
    let hours_str = format_int_spaced(total_hours);
    if !show_days || total_hours < 24 {
        return if rem_min > 0 {
            format!("{hours_str} ч {rem_min} мин")
        } else {
            format!("{hours_str} ч")
        };
    }
    let days = total_hours / 24;
    let rem_hours = total_hours % 24;
    format!("{hours_str} ч ({days} дн. {rem_hours} ч)")
}

pub fn format_number(val: f64) -> String {
    if !val.is_finite() {
        return "0".to_string();
    }
    if val.fract().abs() < 1e-9 {
        return format_int_spaced(val as i64);
    }
    if val.abs() >= 1000.0 {
        return format_int_spaced(val.round() as i64);
    }
    let raw = format!("{val:.2}");
    raw.trim_end_matches('0').trim_end_matches('.').to_string()
}

pub fn format_distance_m(meters: f64) -> String {
    if !meters.is_finite() {
        return "0 м".to_string();
    }
    if meters.abs() >= 1000.0 {
        let km = (meters / 1000.0 * 10.0).round() / 10.0;
        format!("{} км", format_number(km))
    } else {
        format!("{} м", format_int_spaced(meters.round() as i64))
    }
}

pub fn format_elapsed_since(iso_str: &str, now_utc: Option<DateTime<Utc>>) -> String {
    let Some(dt) = parse_iso_dt(iso_str) else {
        return "—".to_string();
    };
    let now = now_utc.unwrap_or_else(Utc::now);
    let days = (now - dt).num_days().max(0);
    if days == 0 {
        return "сегодня".to_string();
    }
    if days < 30 {
        return format!("{days} дн.");
    }
    let years = days / 365;
    let rem_days = days % 365;
    let months = rem_days / 30;
    let mut parts = Vec::new();
    if years > 0 {
        parts.push(format!("{years} г."));
    }
    if months > 0 {
        parts.push(format!("{months} мес."));
    }
    if parts.is_empty() {
        format!("{days} дн.")
    } else {
        format!("{} ({days} дн.)", parts.join(" "))
    }
}

pub fn infer_stat_category(stat_id: &str) -> &'static str {
    let low = stat_id.trim().to_lowercase();
    if let Some((_, cat, _)) = lookup_known_stat(&low) {
        return cat;
    }
    if [
        "min-time", "max-time", "best-time", "avg-time", "fastest", "bas-cap", "bas-def",
    ]
    .iter()
    .any(|t| low.contains(t))
    {
        return "hidden";
    }
    if ["kil", "sho-", "dam-", "pvp", "kdr", "acc", "gre-", "bas-"]
        .iter()
        .any(|t| low.contains(t))
    {
        return "pvp";
    }
    if [
        "mut", "npc", "dun-", "que-", "sgn-", "scn-", "art-", "air-drop", "mining",
    ]
    .iter()
    .any(|t| low.contains(t))
    {
        return "pve";
    }
    if ["mon-", "ite-", "hid-", "tpack", "equ-upg", "-fix", "tra"]
        .iter()
        .any(|t| low.contains(t))
    {
        return "economy";
    }
    if [
        "-ops", "-bf", "pres-", "br-", "ravent", "rudolf", "fights", "arena", "incident",
    ]
    .iter()
    .any(|t| low.contains(t))
    {
        return "modes";
    }
    "survival"
}

fn translate_unknown_stat_id(stat_id: &str, stat_type: &str) -> (String, &'static str) {
    let low = stat_id.trim().to_lowercase();
    let cat = infer_stat_category(&low);

    if low.contains("ops") {
        let op_title = if low.contains("big-cleanup") {
            " «Большая уборка»"
        } else if low.contains("focus") {
            " «Фокусировка»"
        } else if low.contains("sea-alienation") || low.contains("sea-anienation") {
            " «Море отчуждения»"
        } else {
            ""
        };
        if low.contains("min-time") || low.contains("fastest") || low.contains("best-time") {
            return (format!("Мин. время Операции{op_title}"), "hidden");
        }
        if low.contains("avg-time") {
            return (format!("Среднее время Операции{op_title}"), "hidden");
        }
        if low.contains("max-time") {
            return (format!("Макс. время Операции{op_title}"), "hidden");
        }
        if low.contains("time") || stat_type.eq_ignore_ascii_case("DURATION") {
            return (format!("Время в Операции{op_title}"), "hidden");
        }
        if low.contains("max-key") {
            return (format!("Макс. допуск Операции{op_title}"), "modes");
        }
        if low.contains("completed") || low.contains("won") {
            return (format!("Пройдено Операций{op_title}"), "modes");
        }
        if low.contains("kill") {
            return (format!("Убийств в Операции{op_title}"), "modes");
        }
        if low.contains("death") {
            return (format!("Смертей в Операции{op_title}"), "modes");
        }
        if low.contains("damage") || low.contains("dmg") {
            return (format!("Урон в Операции{op_title}"), "modes");
        }
    }

    if low.contains("min-time") || low.contains("fastest") || low.contains("best-time") {
        return (format!("Мин. время ({stat_id})"), "hidden");
    }
    if low.contains("avg-time") {
        return (format!("Среднее время ({stat_id})"), "hidden");
    }
    (format!("Показатель ({stat_id})"), cat)
}

pub fn format_stat_value(stat_id: &str, stat_type: &str, raw_value: &Value) -> String {
    if raw_value.is_null() {
        return "—".to_string();
    }
    let low_id = stat_id.trim().to_lowercase();
    let unit_hint = lookup_known_stat(&low_id).map(|(_, _, u)| u).unwrap_or("");
    let t_upper = stat_type.trim().to_uppercase();

    if t_upper == "DURATION" || unit_hint == "duration_ms" {
        if let Some(n) = raw_value.as_f64() {
            return format_duration_ms(Some(n), true);
        }
        return value_to_plain_string(raw_value);
    }

    if t_upper == "DATE" || unit_hint == "date" {
        return format_iso_date(&value_to_plain_string(raw_value), false);
    }

    if unit_hint == "percent" {
        if let Some(mut v) = raw_value.as_f64() {
            if v > 0.0 && v <= 1.0 {
                v *= 100.0;
            }
            return format!("{}%", format_number((v * 100.0).round() / 100.0));
        }
        return value_to_plain_string(raw_value);
    }

    if unit_hint == "distance_m" {
        if let Some(n) = raw_value.as_f64() {
            return format_distance_m(n);
        }
        return value_to_plain_string(raw_value);
    }

    if unit_hint == "currency" {
        if let Some(n) = raw_value.as_f64() {
            return format!("{} ₽", format_number(n));
        }
        return value_to_plain_string(raw_value);
    }

    if let Some(b) = raw_value.as_bool() {
        return if b { "Да" } else { "Нет" }.to_string();
    }
    if let Some(n) = raw_value.as_f64() {
        return format_number(n);
    }
    value_to_plain_string(raw_value)
}

fn value_to_plain_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

fn is_zero_value(raw_value: &Value) -> bool {
    match raw_value {
        Value::Null => true,
        Value::Bool(_) => false,
        Value::Number(n) => n.as_f64().map(|f| f.abs() < 1e-9).unwrap_or(true),
        Value::String(s) => matches!(s.trim(), "" | "0" | "0.0"),
        _ => false,
    }
}

pub fn parse_clan_info(payload: &Value, clan_id: &str) -> ClanInfo {
    let Some(obj) = payload.as_object() else {
        return ClanInfo {
            clan_id: clan_id.to_string(),
            ..Default::default()
        };
    };
    let cid = obj
        .get("id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(clan_id)
        .trim()
        .to_string();
    ClanInfo {
        clan_id: cid,
        name: obj
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        tag: obj
            .get("tag")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        level: obj.get("level").and_then(Value::as_i64),
        level_points: obj.get("levelPoints").and_then(Value::as_i64),
        registration_time: obj
            .get("registrationTime")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        alliance: obj
            .get("alliance")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        description: obj
            .get("description")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        leader: obj
            .get("leader")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string(),
        member_count: obj.get("memberCount").and_then(Value::as_i64),
    }
}

fn parse_clan_membership(raw_clan: Option<&Value>) -> Option<ClanMembership> {
    let obj = raw_clan?.as_object()?;
    if obj.is_empty() {
        return None;
    }
    let info_val = obj.get("info").filter(|v| v.is_object()).unwrap_or(raw_clan?);
    let info_block = info_val.as_object()?;
    let member_block = obj
        .get("member")
        .and_then(Value::as_object)
        .unwrap_or(obj);

    let clan_id = info_block
        .get("id")
        .or_else(|| obj.get("id"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let name = info_block
        .get("name")
        .or_else(|| obj.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let tag = info_block
        .get("tag")
        .or_else(|| obj.get("tag"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let raw_rank = member_block
        .get("rank")
        .or_else(|| member_block.get("memberRole"))
        .or_else(|| obj.get("rank"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let (rank, rank_ru) = resolve_clan_rank(raw_rank);
    let join_time = member_block
        .get("joinTime")
        .or_else(|| obj.get("joinTime"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();

    if clan_id.is_empty() && name.is_empty() && tag.is_empty() {
        return None;
    }

    let has_info_fields = [
        "leader",
        "level",
        "levelPoints",
        "memberCount",
        "registrationTime",
        "description",
    ]
    .iter()
    .any(|k| info_block.contains_key(*k));

    let info = if has_info_fields {
        Some(parse_clan_info(info_val, &clan_id))
    } else {
        None
    };

    Some(ClanMembership {
        clan_id,
        name,
        tag,
        rank,
        rank_ru,
        join_time,
        info,
    })
}

fn summarize_match_history(stat_id: &str, raw_val: &Value) -> Option<StatEntry> {
    let low = stat_id.to_lowercase();
    let label = if low.contains("pres") {
        "История матчей Колизея (последние)".to_string()
    } else if low.contains("arcade") {
        "История матчей Аркады (последние)".to_string()
    } else {
        format!("История матчей ({stat_id})")
    };

    let items: Option<&Vec<Value>> = match raw_val {
        Value::Array(arr) => Some(arr),
        Value::Object(map) => ["matches", "history", "items", "results", "entries"]
            .iter()
            .find_map(|k| map.get(*k).and_then(Value::as_array)),
        _ => None,
    };
    let arr = items?;
    if arr.is_empty() {
        return None;
    }
    let total = arr.len();
    let mut wins = 0_usize;
    for m in arr {
        if let Some(mo) = m.as_object() {
            let won = mo.get("win").and_then(Value::as_bool).unwrap_or(false)
                || mo.get("won").and_then(Value::as_bool).unwrap_or(false)
                || matches!(
                    mo.get("result")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_uppercase()
                        .as_str(),
                    "WIN" | "VICTORY"
                );
            if won {
                wins += 1;
            }
        } else if m.as_bool() == Some(true) {
            wins += 1;
        }
    }
    let txt = if wins > 0 {
        let wr = (wins as f64 / total as f64) * 100.0;
        format!("{total} матчей (побед: {wins}, {wr:.0}%)")
    } else {
        format!("{total} матчей")
    };
    Some(StatEntry {
        stat_id: stat_id.to_string(),
        label_ru: label,
        category: "hidden".to_string(),
        stat_type: "SUMMARY".to_string(),
        raw_value: Value::from(total as u64),
        formatted_value: txt,
        is_zero: false,
    })
}

fn parse_stats_list(raw_stats: Option<&Value>) -> Vec<StatEntry> {
    let mut entries = Vec::new();
    let mut items: Vec<(String, String, Value)> = Vec::new();

    match raw_stats {
        Some(Value::Array(arr)) => {
            for item in arr {
                let Some(obj) = item.as_object() else {
                    continue;
                };
                let sid = obj
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if sid.is_empty() {
                    continue;
                }
                let stype = obj
                    .get("type")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_uppercase();
                let val = obj.get("value").cloned().unwrap_or(Value::Null);
                items.push((sid, stype, val));
            }
        }
        Some(Value::Object(map)) => {
            for (k, v) in map {
                items.push((k.clone(), String::new(), v.clone()));
            }
        }
        _ => return entries,
    }

    for (stat_id, stat_type, raw_val) in items {
        let low_id = stat_id.to_lowercase();
        if IGNORED_STAT_IDS.contains(&low_id.as_str())
            || IGNORED_STAT_TYPES.contains(&stat_type.as_str())
        {
            if let Some(summary) = summarize_match_history(&stat_id, &raw_val) {
                entries.push(summary);
            }
            continue;
        }
        if raw_val.is_object() || raw_val.is_array() {
            continue;
        }
        let (label_ru, cat) = if let Some((l, c, _)) = lookup_known_stat(&low_id) {
            (l.to_string(), c)
        } else {
            translate_unknown_stat_id(&stat_id, &stat_type)
        };
        let formatted = format_stat_value(&stat_id, &stat_type, &raw_val);
        let zero = is_zero_value(&raw_val);
        entries.push(StatEntry {
            stat_id,
            label_ru,
            category: cat.to_string(),
            stat_type,
            raw_value: raw_val,
            formatted_value: formatted,
            is_zero: zero,
        });
    }
    entries
}

fn build_computed_hidden_stats(stats: &[StatEntry]) -> Vec<StatEntry> {
    let mut nums: HashMap<String, f64> = HashMap::new();
    for s in stats {
        if let Some(n) = s.raw_value.as_f64() {
            if n.is_finite() {
                nums.insert(s.stat_id.to_lowercase(), n);
            }
        }
    }
    let get = |keys: &[&str]| -> Option<f64> {
        keys.iter().find_map(|k| nums.get(*k).copied())
    };

    let mut computed = Vec::new();
    let mut add = |cid: &str, label: &str, val: f64, fmt: String| {
        computed.push(StatEntry {
            stat_id: cid.to_string(),
            label_ru: label.to_string(),
            category: "hidden".to_string(),
            stat_type: "COMPUTED".to_string(),
            raw_value: Value::from(val),
            formatted_value: fmt,
            is_zero: val.abs() < 1e-9,
        });
    };

    let kills = get(KILLS_STAT_IDS);
    let deaths = get(DEATHS_STAT_IDS);
    let assists = get(&["ast", "assists"]);
    if let (Some(k), Some(d), Some(a)) = (kills, deaths, assists) {
        if k + d + a > 0.0 {
            let kda = if d > 0.0 { (k + a) / d } else { k + a };
            add("calc-kda", "KDA (убийства + помощь / смерти)", kda, format!("{kda:.2}"));
        }
    }

    let fired = get(&["sho-fir", "sht-fir"]);
    let hit = get(&["sho-hit", "sht-hit"]);
    let head = get(&["sho-hea"]);
    let body = get(&["sho-bod"]);
    let limbs = get(&["sho-lim"]);
    if let (Some(f), Some(h)) = (fired, hit) {
        if f > 0.0 {
            let acc = ((h / f) * 100.0).min(100.0);
            add("calc-acc", "Точность стрельбы", acc, format!("{acc:.1}%"));
        }
    }
    if let Some(h) = hit {
        if h > 0.0 {
            if let Some(hd) = head {
                if hd > 0.0 {
                    let hs = ((hd / h) * 100.0).min(100.0);
                    add("calc-hs", "Доля попаданий в голову", hs, format!("{hs:.1}%"));
                }
            }
            if let Some(bd) = body {
                if bd > 0.0 {
                    let bs = ((bd / h) * 100.0).min(100.0);
                    add("calc-bod", "Доля попаданий в тело", bs, format!("{bs:.1}%"));
                }
            }
            if let Some(lm) = limbs {
                if lm > 0.0 {
                    let ls = ((lm / h) * 100.0).min(100.0);
                    add("calc-lim", "Доля попаданий в конечности", ls, format!("{ls:.1}%"));
                }
            }
        }
    }

    let dmg_dealt = get(&["dam-dea-pla"]);
    let dmg_rec = get(&["dam-rec-pla"]);
    if let (Some(dd), Some(k)) = (dmg_dealt, kills) {
        if k > 0.0 {
            let dpk = dd / k;
            add("calc-dmg-kill", "Средний урон за убийство игрока", dpk, format_number(dpk.round()));
        }
    }
    if let (Some(dd), Some(dr)) = (dmg_dealt, dmg_rec) {
        if dr > 0.0 {
            let ratio = dd / dr;
            add("calc-dmg-ratio", "Соотношение урона (нанес. / получ.)", ratio, format!("{ratio:.2}"));
        }
    }

    if let (Some(all), Some(ok)) = (get(&["equ-upg"]), get(&["suc-equ-upg"])) {
        if all > 0.0 {
            let rate = ((ok / all) * 100.0).min(100.0);
            add("calc-upg-rate", "Успешность заточки снаряжения", rate, format!("{rate:.1}%"));
        }
    }

    let pt_ms = get(&["pla-tim", "play-time", "play_time"]);
    let par_ms = get(&["par-tim"]);
    if let Some(pt) = pt_ms {
        if pt > 0.0 {
            let hours = pt / 3_600_000.0;
            if let Some(par) = par_ms {
                if par > 0.0 {
                    let pct = ((par / pt) * 100.0).min(100.0);
                    add("calc-party-pct", "Доля времени в отряде", pct, format!("{pct:.1}%"));
                }
            }
            if hours >= 1.0 {
                if let Some(k) = kills {
                    if k > 0.0 {
                        let kph = k / hours;
                        add("calc-kph", "Убийств игроков в час", kph, format!("{kph:.2}"));
                    }
                }
                if let Some(m) = get(&["mut-kil", "kil-mut"]) {
                    if m > 0.0 {
                        let mph = m / hours;
                        add("calc-mph", "Убито мутантов в час", mph, format!("{mph:.1}"));
                    }
                }
            }
        }
    }

    if let (Some(w), Some(l)) = (get(&["won-bf"]), get(&["lost-bf"])) {
        if w + l > 0.0 {
            let wr = (w / (w + l)) * 100.0;
            add("calc-bf-wr", "Винрейт в «Противостоянии»", wr, format!("{wr:.1}%"));
        }
    }
    if let (Some(k), Some(d)) = (get(&["kills-bf"]), get(&["deaths-bf"])) {
        if k + d > 0.0 {
            let kd = if d > 0.0 { k / d } else { k };
            add("calc-bf-kd", "K/D в «Противостоянии»", kd, format!("{kd:.2}"));
        }
    }
    if let (Some(p), Some(w)) = (get(&["pres-plays"]), get(&["pres-wins"])) {
        if p > 0.0 {
            let wr = ((w / p) * 100.0).min(100.0);
            add("calc-pres-wr", "Винрейт в рейтинге Колизея", wr, format!("{wr:.1}%"));
        }
    }
    if let (Some(k), Some(d)) = (get(&["pres-kills"]), get(&["pres-deaths"])) {
        if k + d > 0.0 {
            let kd = if d > 0.0 { k / d } else { k };
            add("calc-pres-kd", "K/D в рейтинге Колизея", kd, format!("{kd:.2}"));
        }
    }
    if let (Some(del), Some(mon)) = (get(&["tpacks-delivered"]), get(&["tpacks-money"])) {
        if del > 0.0 {
            let avg = mon / del;
            add("calc-tpack-avg", "Средний доход за посылку", avg, format!("{} ₽", format_number(avg.round())));
        }
    }

    computed
}

/// Parse `GET /{region}/character/by-name/{character}/profile` JSON response.
pub fn parse_player_profile(payload: &Value, region: &str, fallback_name: &str) -> PlayerProfile {
    let empty_map = serde_json::Map::new();
    let obj = payload.as_object().unwrap_or(&empty_map);

    let username = obj
        .get("username")
        .or_else(|| obj.get("name"))
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .unwrap_or(fallback_name)
        .trim()
        .to_string();
    let uuid = obj
        .get("uuid")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let (alliance, alliance_ru, alliance_color) =
        resolve_alliance(obj.get("alliance").or_else(|| obj.get("faction")));
    let status = obj
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let last_login = obj
        .get("lastLogin")
        .or_else(|| obj.get("last_login"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let displayed_achievements = obj
        .get("displayedAchievements")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned)
                .collect()
        })
        .unwrap_or_default();

    let clan = parse_clan_membership(obj.get("clan"));
    let raw_stats = obj.get("stats").or_else(|| obj.get("statistics"));
    let mut stats = parse_stats_list(raw_stats);
    if !stats.is_empty() {
        let computed = build_computed_hidden_stats(&stats);
        stats.extend(computed);
    }

    let mut playtime_ms: Option<i64> = None;
    let mut reg_time = String::new();
    for s in &stats {
        let low = s.stat_id.to_lowercase();
        if playtime_ms.is_none() && PLAYTIME_STAT_IDS.contains(&low.as_str()) {
            playtime_ms = s.raw_value.as_f64().map(|f| f as i64);
        }
        if reg_time.is_empty() && REG_TIME_IDS.contains(&low.as_str()) && !s.raw_value.is_null() {
            reg_time = value_to_plain_string(&s.raw_value);
        }
    }

    let explicit_private = obj.get("isPrivate").and_then(Value::as_bool).unwrap_or(false)
        || obj.get("private").and_then(Value::as_bool).unwrap_or(false)
        || obj.get("hidden").and_then(Value::as_bool).unwrap_or(false)
        || matches!(status.to_lowercase().as_str(), "private" | "hidden");
    let is_private = explicit_private
        || (stats.is_empty() && last_login.is_empty() && playtime_ms.is_none() && clan.is_none());

    let clean_region = {
        let r = region.trim().to_lowercase();
        if r.is_empty() { "ru".to_string() } else { r }
    };

    PlayerProfile {
        username,
        region: clean_region,
        uuid,
        alliance,
        alliance_ru,
        alliance_color,
        status,
        last_login,
        playtime_ms,
        registration_time: reg_time,
        displayed_achievements,
        clan,
        stats,
        is_private,
    }
}

pub fn extract_profile_bio(status: &str) -> String {
    let s = status.trim();
    if s.is_empty()
        || matches!(
            s.to_lowercase().as_str(),
            "online" | "offline" | "private" | "hidden"
        )
    {
        String::new()
    } else {
        s.to_string()
    }
}

pub fn format_status_display(status: &str, last_login: &str) -> (String, &'static str) {
    let low = status.trim().to_lowercase();
    if low == "online" {
        return ("● В сети".to_string(), "#4ade80");
    }
    if !last_login.trim().is_empty() {
        let formatted = format_iso_date(last_login, true);
        return (format!("Последний вход: {formatted}"), "#94a3b8");
    }
    ("Не в сети".to_string(), "#7c879e")
}

pub fn parse_clan_members(payload: &Value) -> Vec<ClanMemberRecord> {
    let raw_list = match payload {
        Value::Object(map) => map
            .get("members")
            .or_else(|| map.get("items"))
            .and_then(Value::as_array),
        Value::Array(arr) => Some(arr),
        _ => None,
    };
    let Some(arr) = raw_list else {
        return Vec::new();
    };
    let rank_order = |r: &str| -> usize {
        match r.to_uppercase().as_str() {
            "LEADER" => 0,
            "COLONEL" => 1,
            "OFFICER" => 2,
            "SERGEANT" => 3,
            "SOLDIER" | "FIGHTER" => 4,
            "COMMONER" => 5,
            "RECRUIT" => 6,
            _ => 99,
        }
    };

    let mut records = Vec::new();
    for item in arr {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let name = obj
            .get("name")
            .or_else(|| obj.get("username"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if name.is_empty() {
            continue;
        }
        let raw_rank = obj
            .get("rank")
            .or_else(|| obj.get("memberRole"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let (rank, rank_ru) = resolve_clan_rank(raw_rank);
        let join_time = obj
            .get("joinTime")
            .or_else(|| obj.get("join_time"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        records.push(ClanMemberRecord {
            name,
            rank,
            rank_ru,
            join_time,
        });
    }
    records.sort_by(|a, b| {
        rank_order(&a.rank)
            .cmp(&rank_order(&b.rank))
            .then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase()))
    });
    records
}

pub fn build_clan_activity_summary(profile: &PlayerProfile) -> Vec<(String, String)> {
    let by_id: HashMap<String, &StatEntry> = profile
        .stats
        .iter()
        .map(|s| (s.stat_id.to_lowercase(), s))
        .collect();
    let specs = [
        ("unit-ent", "Вступлений в подразделения (кланы)"),
        ("gui-ent", "Вступлений в группировки"),
        ("joined-guild", "Дата вступления в подразделение"),
        ("bas-cap-amo", "Захвачено баз"),
        ("bas-cap-tim", "Время захвата баз"),
        ("bas-def-amo", "Защищено баз"),
        ("bas-def-tim", "Время защиты баз"),
    ];
    specs
        .iter()
        .filter_map(|&(sid, label)| {
            by_id
                .get(sid)
                .map(|st| (label.to_string(), st.formatted_value.clone()))
        })
        .collect()
}

pub fn load_recent_players(path: &Path) -> Vec<RecentPlayerEntry> {
    if !path.is_file() {
        return Vec::new();
    }
    let Ok(raw_text) = fs::read_to_string(path) else {
        return Vec::new();
    };
    let Ok(raw) = serde_json::from_str::<Vec<Value>>(&raw_text) else {
        return Vec::new();
    };
    raw.into_iter()
        .filter_map(|v| {
            let mut entry: RecentPlayerEntry = serde_json::from_value(v).ok()?;
            entry.name = entry.name.trim().to_string();
            if entry.name.is_empty() {
                return None;
            }
            let reg = entry.region.trim().to_lowercase();
            entry.region = if REGIONS.contains(&reg.as_str()) {
                reg
            } else {
                "ru".to_string()
            };
            Some(entry)
        })
        .collect()
}

pub fn save_recent_players(path: &Path, entries: &[RecentPlayerEntry]) -> Result<(), AppError> {
    atomic_write_json(path, entries, true)
}

pub fn record_recent_player(
    entries: &[RecentPlayerEntry],
    name: &str,
    region: &str,
    alliance_ru: &str,
    clan_tag: &str,
    max_recent: usize,
) -> Vec<RecentPlayerEntry> {
    let clean_name = name.trim();
    if clean_name.is_empty() {
        return entries.to_vec();
    }
    let clean_reg = {
        let r = region.trim().to_lowercase();
        if r.is_empty() { "ru".to_string() } else { r }
    };
    let key = (clean_name.to_lowercase(), clean_reg.clone());
    let mut was_pinned = false;
    let mut pinned = Vec::new();
    let mut unpinned = Vec::new();

    for e in entries {
        if (e.name.to_lowercase(), e.region.to_lowercase()) == key {
            was_pinned |= e.pinned;
            continue;
        }
        if e.pinned {
            pinned.push(e.clone());
        } else {
            unpinned.push(e.clone());
        }
    }

    let new_entry = RecentPlayerEntry {
        name: clean_name.to_string(),
        region: clean_reg,
        alliance_ru: alliance_ru.to_string(),
        clan_tag: clan_tag.to_string(),
        pinned: was_pinned,
        searched_at: Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
    };

    if new_entry.pinned {
        pinned.insert(0, new_entry);
    } else {
        unpinned.insert(0, new_entry);
    }
    unpinned.truncate(max_recent.max(1));
    pinned.extend(unpinned);
    pinned
}

pub fn toggle_pin_player(
    entries: &[RecentPlayerEntry],
    name: &str,
    region: &str,
) -> Vec<RecentPlayerEntry> {
    let key = (name.trim().to_lowercase(), region.trim().to_lowercase());
    let mut pinned = Vec::new();
    let mut unpinned = Vec::new();
    for e in entries {
        let mut copy = e.clone();
        if (e.name.to_lowercase(), e.region.to_lowercase()) == key {
            copy.pinned = !copy.pinned;
        }
        if copy.pinned {
            pinned.push(copy);
        } else {
            unpinned.push(copy);
        }
    }
    pinned.extend(unpinned);
    pinned
}

pub fn remove_recent_player(
    entries: &[RecentPlayerEntry],
    name: &str,
    region: &str,
) -> Vec<RecentPlayerEntry> {
    let key = (name.trim().to_lowercase(), region.trim().to_lowercase());
    entries
        .iter()
        .filter(|e| (e.name.to_lowercase(), e.region.to_lowercase()) != key)
        .cloned()
        .collect()
}

fn player_history_key(region: &str, username: &str) -> String {
    let reg = {
        let r = region.trim().to_lowercase();
        if r.is_empty() { "ru".to_string() } else { r }
    };
    format!("{reg}:{}", username.trim().to_lowercase())
}

fn load_all_clan_histories(path: &Path) -> BTreeMap<String, Vec<ClanHistoryEvent>> {
    if !path.is_file() {
        return BTreeMap::new();
    }
    let Ok(raw_text) = fs::read_to_string(path) else {
        return BTreeMap::new();
    };
    serde_json::from_str::<BTreeMap<String, Vec<ClanHistoryEvent>>>(&raw_text).unwrap_or_default()
}

pub fn load_player_clan_history(
    path: &Path,
    region: &str,
    username: &str,
) -> Vec<ClanHistoryEvent> {
    let all = load_all_clan_histories(path);
    all.get(&player_history_key(region, username))
        .cloned()
        .unwrap_or_default()
}

pub fn record_player_clan_snapshot(
    path: &Path,
    profile: &PlayerProfile,
) -> Result<Vec<ClanHistoryEvent>, AppError> {
    if profile.username.is_empty() {
        return Ok(Vec::new());
    }
    let mut all_hist = load_all_clan_histories(path);
    let key = player_history_key(&profile.region, &profile.username);
    let existing = all_hist.get(&key).cloned().unwrap_or_default();

    let (cur_cid, cur_tag, cur_name, cur_rank, cur_join) = match &profile.clan {
        Some(c) => (
            c.clan_id.clone(),
            c.tag.clone(),
            c.name.clone(),
            c.rank_ru.clone(),
            c.join_time.clone(),
        ),
        None => (
            String::new(),
            String::new(),
            String::new(),
            String::new(),
            String::new(),
        ),
    };
    let cur_ally = profile.alliance_ru.clone();

    let event_type = if let Some(last) = existing.first() {
        let same_clan = last.clan_id == cur_cid
            && last.clan_tag == cur_tag
            && last.clan_name == cur_name;
        let same_rank = last.rank_ru == cur_rank;
        let same_ally = last.alliance_ru == cur_ally;
        if same_clan && same_rank && same_ally {
            return Ok(existing);
        }
        if cur_cid.is_empty()
            && cur_name.is_empty()
            && (!last.clan_id.is_empty() || !last.clan_name.is_empty())
        {
            "left"
        } else if !cur_cid.is_empty() && last.clan_id.is_empty() && last.clan_name.is_empty() {
            "joined"
        } else if !same_clan {
            "changed"
        } else {
            "rank_changed"
        }
    } else if !cur_cid.is_empty() || !cur_name.is_empty() {
        "joined"
    } else {
        "snapshot"
    };

    let new_ev = ClanHistoryEvent {
        observed_at: Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
        clan_id: cur_cid,
        clan_tag: cur_tag,
        clan_name: cur_name,
        rank_ru: cur_rank,
        alliance_ru: cur_ally,
        join_time: cur_join,
        event_type: event_type.to_string(),
    };

    let mut updated = Vec::with_capacity(existing.len().min(29) + 1);
    updated.push(new_ev);
    updated.extend(existing.into_iter().take(29));
    all_hist.insert(key, updated.clone());
    atomic_write_json(path, &all_hist, true)?;
    Ok(updated)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_exbo_stats_localization_and_zero_division_safety() {
        let payload = serde_json::json!({
            "username": "StalkerOne",
            "alliance": "duty",
            "status": "online",
            "lastLogin": "2026-06-01T10:00:00Z",
            "stats": [
                { "id": "kil", "type": "INTEGER", "value": 120 },
                { "id": "dea", "type": "INTEGER", "value": 0 },
                { "id": "ast", "type": "INTEGER", "value": 30 },
                { "id": "sho-fir", "type": "INTEGER", "value": 0 },
                { "id": "sho-hit", "type": "INTEGER", "value": 0 },
                { "id": "pla-tim", "type": "DURATION", "value": 7_200_000 },
                { "id": "max-mon-amo", "type": "INTEGER", "value": 2_500_000 },
                { "id": "dis-on-foo", "type": "DECIMAL", "value": 12500.0 },
                {
                    "id": "pres-match-hist",
                    "type": "SLIDING_MATCH_HISTORY",
                    "value": [
                        { "win": true },
                        { "result": "VICTORY" },
                        { "win": false }
                    ]
                }
            ]
        });

        let profile = parse_player_profile(&payload, "RU", "");
        assert!(!profile.is_private);
        assert_eq!(profile.alliance_ru, "Долг");
        assert_eq!(profile.kills(), Some(120));
        assert_eq!(profile.deaths(), Some(0));
        // 0 deaths -> K/D returns kills safely without NaN/Inf
        assert_eq!(profile.kd_ratio(), Some(120.0));
        // 0 shots fired -> accuracy None
        assert_eq!(profile.accuracy_pct(), None);
        assert_eq!(profile.playtime_ms, Some(7_200_000));

        let kda = profile.stats.iter().find(|s| s.stat_id == "calc-kda").unwrap();
        assert_eq!(kda.formatted_value, "150.00");
        let hist = profile
            .stats
            .iter()
            .find(|s| s.stat_id == "pres-match-hist")
            .unwrap();
        assert!(hist.formatted_value.contains("побед: 2"));
        let money = profile
            .stats
            .iter()
            .find(|s| s.stat_id == "max-mon-amo")
            .unwrap();
        assert_eq!(money.formatted_value, "2 500 000 ₽");
    }

    #[test]
    fn test_private_and_empty_profile() {
        let empty = parse_player_profile(&serde_json::json!({}), "eu", "Ghost");
        assert!(empty.is_private);
        assert_eq!(empty.username, "Ghost");
        assert_eq!(empty.region, "eu");
        assert_eq!(empty.alliance_ru, "Без группировки");

        let explicit = parse_player_profile(
            &serde_json::json!({
                "username": "Hidden",
                "isPrivate": true,
                "stats": [{ "id": "kil", "type": "INTEGER", "value": 5 }]
            }),
            "ru",
            "",
        );
        assert!(explicit.is_private);
    }

    #[test]
    fn test_clan_tenure_history_tracking() {
        let dir = std::env::temp_dir().join(format!(
            "stalzone_clan_hist_test_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("player_clan_history.json");

        let mut profile = parse_player_profile(
            &serde_json::json!({
                "username": "Hero",
                "alliance": "freedom",
                "clan": { "id": "c1", "name": "Alpha", "tag": "ALP", "rank": "RECRUIT" }
            }),
            "ru",
            "",
        );
        let h1 = record_player_clan_snapshot(&path, &profile).unwrap();
        assert_eq!(h1.len(), 1);
        assert_eq!(h1[0].event_type, "joined");
        assert_eq!(h1[0].rank_ru, "Рекрут");

        // Same snapshot -> no duplicate event
        let h2 = record_player_clan_snapshot(&path, &profile).unwrap();
        assert_eq!(h2.len(), 1);

        // Rank change
        profile.clan.as_mut().unwrap().rank_ru = "Офицер".to_string();
        let h3 = record_player_clan_snapshot(&path, &profile).unwrap();
        assert_eq!(h3.len(), 2);
        assert_eq!(h3[0].event_type, "rank_changed");

        // Left clan
        profile.clan = None;
        let h4 = record_player_clan_snapshot(&path, &profile).unwrap();
        assert_eq!(h4.len(), 3);
        assert_eq!(h4[0].event_type, "left");

        let loaded = load_player_clan_history(&path, "ru", "hero");
        assert_eq!(loaded.len(), 3);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_recent_players_cap_and_bookmarks() {
        let mut entries: Vec<RecentPlayerEntry> = Vec::new();
        for i in 0..14 {
            entries = record_recent_player(
                &entries,
                &format!("Player{i}"),
                "ru",
                "Сталкеры",
                "",
                MAX_RECENT_PLAYERS,
            );
        }
        assert_eq!(entries.len(), MAX_RECENT_PLAYERS);
        assert_eq!(entries[0].name, "Player13");

        // Pin Player10 and add another -> pinned stays first and does not get evicted
        entries = toggle_pin_player(&entries, "Player10", "ru");
        assert!(entries[0].pinned);
        assert_eq!(entries[0].name, "Player10");

        for i in 20..25 {
            entries = record_recent_player(
                &entries,
                &format!("New{i}"),
                "eu",
                "Бандиты",
                "BND",
                MAX_RECENT_PLAYERS,
            );
        }
        assert_eq!(entries[0].name, "Player10");
        assert!(entries[0].pinned);
        assert_eq!(entries.iter().filter(|e| !e.pinned).count(), MAX_RECENT_PLAYERS);
    }
}
