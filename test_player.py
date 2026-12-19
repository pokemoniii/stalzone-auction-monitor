"""Offline unit and Qt smoke tests for Player Profile & Clan Viewer (👤 Игрок)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile

from PySide6.QtWidgets import QApplication

from api_client import (
    ApiAuthError,
    ApiError,
    ApiNotFoundError,
    ApiPrivateProfileError,
    ApiRateLimitError,
    StalzoneApiClient,
)
from monitor import MonitorConfig
from player_engine import (
    KNOWN_STATS,
    build_clan_activity_summary,
    extract_profile_bio,
    format_distance_m,
    format_duration_ms,
    format_elapsed_since,
    format_number,
    format_stat_value,
    format_status_display,
    infer_stat_category,
    load_recent_players,
    parse_clan_info,
    parse_clan_members,
    parse_player_profile,
    record_player_clan_snapshot,
    record_recent_player,
    resolve_alliance,
    save_recent_players,
    toggle_pin_player,
)
from qt_player import QtPlayerViewerPage


class _FakeResp:
    def __init__(self, status_code: int, payload=None, text: str = "", headers: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, get_responses: list[_FakeResp]) -> None:
        self._get_responses = list(get_responses)
        self.requested_urls: list[str] = []

    def get(self, url: str, headers=None, params=None, timeout=None):
        self.requested_urls.append(url)
        if not self._get_responses:
            return _FakeResp(500, text="no more fake responses")
        return self._get_responses.pop(0)

    def close(self) -> None:
        pass


def test_parse_player_profile_official_exbo_stats_and_clan() -> None:
    payload = {
        "username": "Сталкер_77",
        "uuid": "11111111-2222-3333-4444-555555555555",
        "status": "online",
        "alliance": "covenant",
        "lastLogin": "2026-12-10T18:30:00Z",
        "displayedAchievements": ["ach_1", "ach_2"],
        "clan": {
            "info": {
                "id": "clan-uuid-42",
                "name": "Тёмный Завет",
                "tag": "TZ",
                "level": 6,
                "levelPoints": 45200,
                "registrationTime": "2023-04-12T10:00:00Z",
                "alliance": "covenant",
                "description": "Клан для рейдов и КВ",
                "leader": "Вожак",
                "memberCount": 28,
            },
            "member": {
                "name": "Сталкер_77",
                "rank": "OFFICER",
                "joinTime": "2024-02-01T12:00:00Z",
            },
        },
        "stats": [
            {"id": "pla-tim", "type": "DURATION", "value": (50 * 24 + 5) * 3600 * 1000},
            {"id": "reg-tim", "type": "DATE", "value": "2021-06-15T10:00:00Z"},
            {"id": "kil", "type": "INTEGER", "value": 1500},
            {"id": "dea", "type": "INTEGER", "value": 750},
            {"id": "ast", "type": "INTEGER", "value": 320},
            {"id": "sho-fir", "type": "INTEGER", "value": 10000},
            {"id": "sho-hit", "type": "INTEGER", "value": 3500},
            {"id": "sho-hea", "type": "INTEGER", "value": 700},
            {"id": "mut-kil", "type": "INTEGER", "value": 12400},
            {"id": "art-col", "type": "INTEGER", "value": 420},
            {"id": "dis-on-foo", "type": "DECIMAL", "value": 42500.0},
            {"id": "max-mon-amo", "type": "INTEGER", "value": 2500000},
            {"id": "rudolf-won", "type": "INTEGER", "value": 0},
            # Hidden stats (category NONE / min-time ops / match history summary)
            {"id": "ach-points", "type": "INTEGER", "value": 4200},
            {"id": "big-cleanup-min-time-ops", "type": "DURATION", "value": 754000},
            {"id": "arcade-match-hist", "type": "SLIDING_MATCH_HISTORY", "value": [{"win": True}, {"win": False}]},
            {"id": "pres-match-hist", "type": "SLIDING_MATCH_HISTORY", "value": {}},
        ],
    }

    prof = parse_player_profile(payload, region="RU")
    assert prof.username == "Сталкер_77"
    assert prof.region == "ru"
    assert prof.uuid == "11111111-2222-3333-4444-555555555555"
    assert prof.alliance_ru == "Завет"
    assert prof.is_private is False
    assert prof.has_stats is True
    assert prof.playtime_ms == (50 * 24 + 5) * 3600 * 1000
    assert prof.registration_time == "2021-06-15T10:00:00Z"
    assert prof.kills == 1500
    assert prof.deaths == 750
    assert prof.kd_ratio == 2.0
    assert round(prof.accuracy_pct or 0, 1) == 35.0
    assert round(prof.headshot_pct or 0, 1) == 20.0
    assert prof.mutants_killed == 12400
    assert prof.artefacts_collected == 420
    assert prof.max_money == 2500000

    # Empty match history is omitted; non-empty is summarized cleanly (never raw dict/list)
    stat_ids = {s.stat_id for s in prof.stats}
    assert "pres-match-hist" not in stat_ids
    assert "arcade-match-hist" in stat_ids

    by_id = {s.stat_id: s for s in prof.stats}
    assert by_id["kil"].label_ru == "Убито игроков"
    assert by_id["kil"].formatted_value == "1 500"
    assert by_id["sho-hea"].label_ru == "Попаданий в голову"
    assert by_id["dis-on-foo"].label_ru == "Преодолено пешком"
    assert by_id["dis-on-foo"].formatted_value == "42.5 км"
    assert by_id["max-mon-amo"].formatted_value == "2 500 000 ₽"
    assert by_id["rudolf-won"].is_zero is True
    assert by_id["big-cleanup-min-time-ops"].category == "hidden"
    assert by_id["big-cleanup-min-time-ops"].formatted_value == "12 мин 34 сек"
    assert by_id["ach-points"].category == "hidden"
    assert "2 матчей" in by_id["arcade-match-hist"].formatted_value
    assert "calc-kda" in by_id and by_id["calc-kda"].category == "hidden"
    assert "calc-acc" in by_id and by_id["calc-acc"].formatted_value == "35.0%"
    assert "calc-hs" in by_id and by_id["calc-hs"].formatted_value == "20.0%"

    # hide_zeros skips zero-value stats
    grouped_no_zero = prof.stats_by_category(hide_zeros=True)
    assert len(grouped_no_zero["modes"]) == 0
    grouped_all = prof.stats_by_category(hide_zeros=False)
    assert len(grouped_all["modes"]) == 1

    # Verify all official RU stat labels are non-empty Russian strings
    assert len(KNOWN_STATS) >= 150
    for k, (lbl, _cat, _unit) in KNOWN_STATS.items():
        assert lbl.strip(), f"Empty label for {k}"


def test_parse_private_or_empty_profile() -> None:
    empty_prof = parse_player_profile({"username": "HiddenGuy", "uuid": "abc", "stats": []}, region="eu")
    assert empty_prof.is_private is True
    assert empty_prof.has_stats is False
    assert empty_prof.kd_ratio is None

    explicit_priv = parse_player_profile(
        {"username": "Secret", "isPrivate": True, "lastLogin": "2026-01-01T00:00:00Z"},
        region="na",
    )
    assert explicit_priv.is_private is True


def test_formatting_and_categorization_helpers() -> None:
    assert format_duration_ms(None) == "—"
    assert format_duration_ms(45_000) == "45 сек"
    assert format_duration_ms(15 * 60 * 1000) == "15 мин"
    assert format_duration_ms(3 * 3600 * 1000 + 20 * 60 * 1000) == "3 ч 20 мин"
    assert format_duration_ms(50 * 3600 * 1000) == "50 ч (2 дн. 2 ч)"

    assert format_number(1234567) == "1 234 567"
    assert format_number(12.50) == "12.5"
    assert format_distance_m(850) == "850 м"
    assert format_distance_m(12500) == "12.5 км"

    assert format_stat_value("acc", "DECIMAL", 41.25) == "41.25%"
    assert format_stat_value("acc", "DECIMAL", 0.4125) == "41.25%"
    assert format_stat_value("reg-tim", "DATE", "2022-05-01T12:00:00Z") != "—"

    assert infer_stat_category("kil") == "pvp"
    assert infer_stat_category("mut-chi-kill") == "pve"
    assert infer_stat_category("dis-on-foo") == "survival"
    assert infer_stat_category("hid-wrk-crft") == "economy"
    assert infer_stat_category("completed-ops") == "modes"

    assert resolve_alliance("mercenaries")[1] == "Наёмники"
    assert resolve_alliance({"id": "freedom"})[1] == "Свобода"
    assert resolve_alliance(None)[1] == "Без группировки"

    st_txt, st_col = format_status_display("online", "")
    assert "В сети" in st_txt and st_col == "#4ade80"

    clan_info = parse_clan_info(
        {"name": "Alpha", "tag": "ALP", "level": 3, "levelPoints": 900, "leader": "Boss", "memberCount": 15},
        clan_id="c1",
    )
    assert clan_info.clan_id == "c1"
    assert clan_info.leader == "Boss"
    assert clan_info.member_count == 15


def test_recent_players_history_and_bookmarks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        hist_path = Path(tmp) / "player_history.json"
        entries = load_recent_players(hist_path)
        assert entries == []

        for i in range(12):
            entries = record_recent_player(entries, name=f"Player{i}", region="ru", max_recent=10)
        assert len(entries) == 10
        assert entries[0].name == "Player11"

        entries = toggle_pin_player(entries, "Player2", "ru")
        assert entries[0].name == "Player2" and entries[0].pinned is True

        for i in range(12, 20):
            entries = record_recent_player(entries, name=f"Player{i}", region="ru", max_recent=10)
        pinned = [e for e in entries if e.pinned]
        unpinned = [e for e in entries if not e.pinned]
        assert len(pinned) == 1 and pinned[0].name == "Player2"
        assert len(unpinned) == 10

        save_recent_players(hist_path, entries)
        loaded = load_recent_players(hist_path)
        assert len(loaded) == len(entries)
        assert loaded[0].name == "Player2" and loaded[0].pinned is True


def test_api_client_player_profile_and_clan_errors() -> None:
    client = StalzoneApiClient(mode="prod", bearer_token="test-tok", speed="careful")
    sess = _FakeSession(
        [
            _FakeResp(200, {"username": "Игрок Тест", "uuid": "u1", "stats": []}),
            _FakeResp(200, {"name": "Clan1", "tag": "C1", "leader": "Boss", "level": 4, "memberCount": 10}),
        ]
    )
    client.session = sess  # type: ignore[assignment]

    prof_data = client.get_character_profile("ru", "Игрок Тест")
    assert prof_data["username"] == "Игрок Тест"
    assert "/ru/character/by-name/%D0%98%D0%B3%D1%80%D0%BE%D0%BA%20%D0%A2%D0%B5%D1%81%D1%82/profile" in sess.requested_urls[0]

    clan_data = client.get_clan_info("ru", "clan-1")
    assert clan_data["leader"] == "Boss"
    assert sess.requested_urls[1].endswith("/ru/clan/clan-1/info")

    client.session = _FakeSession([_FakeResp(404)])  # type: ignore[assignment]
    try:
        client.get_character_profile("eu", "Ghost")
        raise AssertionError("Expected ApiNotFoundError")
    except ApiNotFoundError as exc:
        assert "Ghost" in str(exc)

    client.session = _FakeSession([_FakeResp(403, text='{"error": "Profile is private"}')])  # type: ignore[assignment]
    try:
        client.get_character_profile("ru", "HiddenOne")
        raise AssertionError("Expected ApiPrivateProfileError")
    except ApiPrivateProfileError:
        pass

    demo_client = StalzoneApiClient(mode="demo", speed="careful")
    demo_client.session = _FakeSession([_FakeResp(403, text="Forbidden")])  # type: ignore[assignment]
    try:
        demo_client.get_character_profile("ru", "Anyone")
        raise AssertionError("Expected ApiAuthError")
    except ApiAuthError as exc:
        assert "Demo" in str(exc)

    client.session = _FakeSession(
        [
            _FakeResp(429, headers={"Retry-After": "0.01"}),
            _FakeResp(429, headers={"Retry-After": "0.01"}),
            _FakeResp(429, headers={"Retry-After": "0.01"}),
        ]
    )  # type: ignore[assignment]
    try:
        client.get_character_profile("ru", "Spam")
        raise AssertionError("Expected ApiRateLimitError")
    except ApiRateLimitError:
        pass

    try:
        client.get_character_profile("ru", "   ")
        raise AssertionError("Expected ApiError")
    except ApiError:
        pass


def test_qt_player_viewer_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    with tempfile.TemporaryDirectory() as tmp:
        cfg = MonitorConfig(mode="prod", region="eu")
        api = StalzoneApiClient(mode="prod", bearer_token="tok", speed="careful")
        page = QtPlayerViewerPage(config=cfg, api=api, data_dir=Path(tmp))

        assert page._region_cb.currentData() == "eu"
        assert page._stack.currentIndex() == 0

        prof = parse_player_profile(
            {
                "username": "TestHero",
                "uuid": "uuid-999",
                "status": "online",
                "alliance": "stalker",
                "clan": {
                    "info": {"id": "c-99", "name": "Loners", "tag": "LNR", "leader": "Chief", "level": 5, "memberCount": 20},
                    "member": {"rank": "SOLDIER", "joinTime": "2025-01-10T00:00:00Z"},
                },
                "stats": [
                    {"id": "pla-tim", "type": "DURATION", "value": 72 * 3600 * 1000},
                    {"id": "kil", "type": "INTEGER", "value": 300},
                    {"id": "dea", "type": "INTEGER", "value": 150},
                    {"id": "sho-fir", "type": "INTEGER", "value": 1000},
                    {"id": "sho-hit", "type": "INTEGER", "value": 400},
                    {"id": "sho-hea", "type": "INTEGER", "value": 100},
                    {"id": "mut-kil", "type": "INTEGER", "value": 500},
                    {"id": "rudolf-won", "type": "INTEGER", "value": 0},
                ],
            },
            region="eu",
        )
        page._request_seq = 1
        page._on_profile_loaded(1, prof)

        assert page._stack.currentIndex() == 3
        assert page._name_lbl.text() == "TestHero"
        assert page._kpi_kd.val_lbl.text() == "2.00"
        assert page._kpi_accuracy.val_lbl.text() == "40.0%"
        assert page._clan_card.isHidden() is False
        # Zero stat 'rudolf-won' is hidden by default; computed hidden stats are added
        hidden_before = page._visible_stat_count
        page._hide_zeros_chk.setChecked(False)
        assert page._visible_stat_count == hidden_before + 1

        # Filter stats by category PvP -> kil, dea, sho-fir, sho-hit, sho-hea = 5
        page._set_stat_category("pvp")
        assert page._visible_stat_count == 5

        # Filter stats by hidden category -> has computed stats (acc, hs, kph, mph)
        page._set_stat_category("hidden")
        assert page._visible_stat_count >= 2

        # Switch to Clan & History sub-tab and verify leader, activity, history, and roster
        page._switch_subtab(1)
        assert page._sub_stack.currentIndex() == 1
        assert "Chief" in page._clan_leader_btn.text()
        assert len(page._current_clan_history) == 1

        # Render clan members roster
        members = parse_clan_members(
            [
                {"name": "Chief", "rank": "LEADER", "joinTime": "2023-01-01T00:00:00Z"},
                {"name": "TestHero", "rank": "SOLDIER", "joinTime": "2025-01-10T00:00:00Z"},
            ]
        )
        page._members_request_seq = 1
        page._on_members_loaded(1, members)
        assert page._roster_table.rowCount() == 2
        assert page._roster_table.item(0, 0).text() == "Chief"

        # Toggle pin
        page._toggle_current_pin()
        assert page._pin_btn.isChecked() is True

        # Huge bio must collapse cleanly and NOT stretch window width
        huge_bio = "Очень длинное описание профиля игрока в STALCRAFT! " * 30
        assert extract_profile_bio("online") == ""
        assert extract_profile_bio(huge_bio) == huge_bio.strip()
        long_prof = parse_player_profile(
            {
                "username": "LongBioHero",
                "uuid": "uuid-long",
                "status": huge_bio,
                "lastLogin": "2026-12-10T18:30:00Z",
                "stats": [{"id": "kil", "type": "INTEGER", "value": 10}],
            },
            region="ru",
        )
        page._request_seq = 10
        page._on_profile_loaded(10, long_prof)
        assert page._bio_box.isHidden() is False
        assert page._bio_box.toggle_btn.isHidden() is False
        assert len(page._bio_box.text_lbl.text()) < len(huge_bio)
        assert page.minimumSizeHint().width() < 1200

        # Render private profile
        priv_prof = parse_player_profile({"username": "PrivateGuy", "stats": []}, region="ru")
        page._request_seq = 2
        page._on_profile_loaded(2, priv_prof)
        assert page._private_banner.isHidden() is False
        assert page._visible_stat_count == 0

        # Error state
        page._request_seq = 3
        page._on_profile_failed(3, "not_found", "Игрок не найден")
        assert page._stack.currentIndex() == 2

        page.shutdown()
        app.processEvents()


def test_clan_history_tracking_tenure_and_members() -> None:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    assert "1 г." in format_elapsed_since("2025-06-01T00:00:00Z", now_utc=now)
    assert format_elapsed_since("2026-12-16T01:00:00Z", now_utc=now) == "сегодня"

    with tempfile.TemporaryDirectory() as tmp:
        hist_path = Path(tmp) / "player_clan_history.json"
        p1 = parse_player_profile(
            {
                "username": "Nomad",
                "alliance": "stalker",
                "clan": {"info": {"id": "c1", "name": "FirstClan", "tag": "F1"}, "member": {"rank": "SOLDIER"}},
                "stats": [
                    {"id": "unit-ent", "type": "INTEGER", "value": 4},
                    {"id": "gui-ent", "type": "INTEGER", "value": 2},
                    {"id": "bas-cap-amo", "type": "INTEGER", "value": 15},
                ],
            },
            region="ru",
        )
        act = dict(build_clan_activity_summary(p1))
        assert act["Вступлений в подразделения (кланы)"] == "4"
        assert act["Захвачено баз"] == "15"

        h1 = record_player_clan_snapshot(hist_path, p1)
        assert len(h1) == 1 and h1[0].event_type == "joined"

        # Same state -> no duplicate snapshot
        h1_dup = record_player_clan_snapshot(hist_path, p1)
        assert len(h1_dup) == 1

        # Rank promotion -> rank_changed
        p2 = parse_player_profile(
            {
                "username": "Nomad",
                "alliance": "stalker",
                "clan": {"info": {"id": "c1", "name": "FirstClan", "tag": "F1"}, "member": {"rank": "OFFICER"}},
            },
            region="ru",
        )
        h2 = record_player_clan_snapshot(hist_path, p2)
        assert len(h2) == 2 and h2[0].event_type == "rank_changed"

        # Clan switch -> changed
        p3 = parse_player_profile(
            {
                "username": "Nomad",
                "alliance": "stalker",
                "clan": {"info": {"id": "c2", "name": "SecondClan", "tag": "S2"}, "member": {"rank": "RECRUIT"}},
            },
            region="ru",
        )
        h3 = record_player_clan_snapshot(hist_path, p3)
        assert len(h3) == 3 and h3[0].event_type == "changed" and h3[0].clan_tag == "S2"

        # Left clan -> left
        p4 = parse_player_profile({"username": "Nomad", "alliance": "stalker"}, region="ru")
        h4 = record_player_clan_snapshot(hist_path, p4)
        assert len(h4) == 4 and h4[0].event_type == "left"


def test_player_zero_division_safety() -> None:
    prof = parse_player_profile(
        {
            "username": "ZeroHero",
            "uuid": "u-zero",
            "stats": [
                {"id": "pla-tim", "type": "DURATION", "value": 0},
                {"id": "kil", "type": "INTEGER", "value": 10},
                {"id": "dea", "type": "INTEGER", "value": 0},
                {"id": "sho-fir", "type": "INTEGER", "value": 0},
                {"id": "sho-hit", "type": "INTEGER", "value": 0},
                {"id": "sho-hea", "type": "INTEGER", "value": 0},
            ],
        },
        region="ru",
    )
    assert prof.kd_ratio is None or prof.kd_ratio == 10.0
    assert prof.accuracy_pct is None
    assert prof.headshot_pct is None
