import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Bookmark,
  BookmarkCheck,
  Check,
  Clock,
  Copy,
  Crosshair,
  History,
  Loader2,
  Lock,
  RefreshCw,
  Search,
  Shield,
  Skull,
  Target,
  Trash2,
  Trophy,
  User,
  Users,
  X,
} from "lucide-react";
import {
  fetchPlayerProfile,
  getRecentPlayers,
  isTauriEnv,
  removeRecentPlayer,
  togglePlayerBookmark,
} from "../api";
import type {
  ClanMember,
  MonitorConfig,
  PlayerProfile,
  RecentPlayerEntry,
  Region,
  StatEntry,
} from "../types";

export interface PlayerPageProps {
  config: MonitorConfig;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
}

const REGIONS: { value: Region; label: string }[] = [
  { value: "ru", label: "RU" },
  { value: "eu", label: "EU" },
  { value: "na", label: "NA" },
  { value: "sea", label: "SEA" },
];

type SubTabKey = "overview" | "clan" | "stats";

type StatCategoryKey = "all" | "hidden" | "pvp" | "pve" | "survival" | "economy" | "modes";

const STAT_TABS: { key: StatCategoryKey; label: string; accent: string }[] = [
  { key: "all", label: "Все", accent: "var(--copper-soft)" },
  { key: "hidden", label: "Скрытые", accent: "var(--amber-soft)" },
  { key: "pvp", label: "PvP", accent: "var(--red-soft)" },
  { key: "pve", label: "PvE", accent: "var(--green-soft)" },
  { key: "survival", label: "Выживание", accent: "var(--blue-soft)" },
  { key: "economy", label: "Экономика", accent: "var(--amber-soft)" },
  { key: "modes", label: "Режимы", accent: "var(--purple-soft)" },
];

const CATEGORY_LABEL_MAP: Record<string, string> = {
  hidden: "Скрытые",
  pvp: "PvP",
  pve: "PvE",
  survival: "Выживание",
  economy: "Экономика",
  modes: "Режимы",
};

const CATEGORY_PILL_CLASS: Record<string, string> = {
  hidden: "pill-amber",
  pvp: "pill-red",
  pve: "pill-green",
  survival: "pill-blue",
  economy: "pill-amber",
  modes: "pill-purple",
};

type MemberSortKey = "name" | "rank" | "join_time";
type SortDir = "asc" | "desc";

function isZeroStat(entry: StatEntry): boolean {
  if (entry.value === null || entry.value === undefined) return true;
  if (typeof entry.value === "number") return entry.value === 0;
  const cleaned = String(entry.value).trim();
  if (!cleaned || cleaned === "0" || cleaned === "0.0" || cleaned === "0%" || cleaned === "—") {
    return true;
  }
  const num = Number(cleaned.replace(/\s+/g, "").replace(",", "."));
  return Number.isFinite(num) && num === 0;
}

function pickOverview(
  overview: Record<string, string | number | null> | undefined,
  keys: string[],
  fallback = "—"
): string {
  if (!overview) return fallback;
  for (const k of keys) {
    const v = overview[k];
    if (v !== null && v !== undefined && String(v).trim() !== "") {
      return String(v);
    }
  }
  return fallback;
}

function formatDateRu(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatShortDateRu(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
}

function classifyError(raw: unknown): { kind: "not_found" | "private" | "other"; message: string } {
  const msg = raw instanceof Error ? raw.message : String(raw);
  const low = msg.toLowerCase();
  if (low.includes("404") || low.includes("not found") || low.includes("не найден")) {
    return { kind: "not_found", message: msg || "Игрок не найден в выбранном регионе." };
  }
  if (low.includes("private") || low.includes("приват") || low.includes("скрыт") || low.includes("403")) {
    return { kind: "private", message: msg || "Профиль игрока скрыт настройками приватности." };
  }
  return { kind: "other", message: msg || "Не удалось загрузить профиль игрока." };
}

function memberRankWeight(member: ClanMember): number {
  const r = (member.rank || member.rank_ru || "").toUpperCase();
  if (r.includes("LEADER") || r.includes("ЛИДЕР") || r.includes("ГЛАВА")) return 100;
  if (r.includes("COLONEL") || r.includes("ЗАМ") || r.includes("ПОЛКОВНИК")) return 80;
  if (r.includes("OFFICER") || r.includes("ОФИЦЕР")) return 60;
  if (r.includes("SERGEANT") || r.includes("СЕРЖАНТ")) return 40;
  if (r.includes("SOLDIER") || r.includes("БОЕЦ")) return 20;
  return 10;
}

export const PlayerPage: React.FC<PlayerPageProps> = ({
  config,
  drawerOpen,
  onDrawerOpenChange,
}) => {
  const initialRegion = (
    ["ru", "eu", "na", "sea"].includes(String(config.region).toLowerCase())
      ? String(config.region).toLowerCase()
      : "ru"
  ) as Region;

  const [region, setRegion] = useState<Region>(initialRegion);
  const [nickname, setNickname] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorState, setErrorState] = useState<{
    kind: "not_found" | "private" | "other";
    message: string;
  } | null>(null);

  const [profile, setProfile] = useState<PlayerProfile | null>(null);
  const [recentPlayers, setRecentPlayers] = useState<RecentPlayerEntry[]>([]);
  const [subTab, setSubTab] = useState<SubTabKey>("overview");
  const [copiedUuid, setCopiedUuid] = useState(false);

  // Stats filters
  const [activeStatTab, setActiveStatTab] = useState<StatCategoryKey>("all");
  const [statSearch, setStatSearch] = useState("");
  const [hideZeroStats, setHideZeroStats] = useState(true);

  // Clan member filters/sort
  const [memberSearch, setMemberSearch] = useState("");
  const [memberSortKey, setMemberSortKey] = useState<MemberSortKey>("rank");
  const [memberSortDir, setMemberSortDir] = useState<SortDir>("desc");

  const loadRecent = useCallback(async () => {
    if (!isTauriEnv()) return;
    try {
      const list = await getRecentPlayers();
      setRecentPlayers(Array.isArray(list) ? list : []);
    } catch {
      // ignore initial load failure
    }
  }, []);

  useEffect(() => {
    loadRecent();
  }, [loadRecent]);

  const searchReqIdRef = useRef(0);

  const handleSearch = useCallback(
    async (overrideRegion?: string, overrideNick?: string) => {
      const targetRegion = (overrideRegion ?? region).toLowerCase() as Region;
      const targetNick = (overrideNick ?? nickname).trim();
      if (!targetNick) return;

      const reqId = ++searchReqIdRef.current;
      setRegion(targetRegion);
      setNickname(targetNick);
      setErrorState(null);
      setLoading(true);

      try {
        const result = await fetchPlayerProfile(targetRegion, targetNick);
        if (reqId !== searchReqIdRef.current) return;
        setProfile(result);
        setMemberSearch("");
        await loadRecent();
      } catch (err) {
        if (reqId !== searchReqIdRef.current) return;
        setErrorState(classifyError(err));
      } finally {
        if (reqId === searchReqIdRef.current) setLoading(false);
      }
    },
    [region, nickname, loadRecent]
  );

  const handleToggleBookmark = useCallback(
    async (targetRegion: string, targetNick: string, e?: React.MouseEvent) => {
      e?.stopPropagation();
      try {
        const updated = await togglePlayerBookmark(targetRegion, targetNick);
        setRecentPlayers(Array.isArray(updated) ? updated : []);
      } catch {
        // ignore
      }
    },
    []
  );

  const handleRemoveRecent = useCallback(
    async (targetRegion: string, targetNick: string, e?: React.MouseEvent) => {
      e?.stopPropagation();
      try {
        const updated = await removeRecentPlayer(targetRegion, targetNick);
        setRecentPlayers(Array.isArray(updated) ? updated : []);
      } catch {
        // ignore
      }
    },
    []
  );

  const handleClearUnpinned = useCallback(async () => {
    const unpinned = recentPlayers.filter((r) => !r.bookmarked);
    for (const r of unpinned) {
      try {
        await removeRecentPlayer(r.region, r.name);
      } catch {
        // ignore
      }
    }
    await loadRecent();
  }, [recentPlayers, loadRecent]);

  const handleCopyUuid = useCallback(async () => {
    if (!profile?.uuid) return;
    try {
      await navigator.clipboard.writeText(profile.uuid);
      setCopiedUuid(true);
      window.setTimeout(() => setCopiedUuid(false), 1800);
    } catch {
      // ignore
    }
  }, [profile]);

  const isCurrentBookmarked = useMemo(() => {
    if (!profile) return false;
    const pReg = profile.region.toLowerCase();
    const pName = profile.name.toLowerCase();
    return recentPlayers.some(
      (r) => r.region.toLowerCase() === pReg && r.name.toLowerCase() === pName && r.bookmarked
    );
  }, [profile, recentPlayers]);

  const sortedRecent = useMemo(() => {
    const bookmarked = recentPlayers.filter((r) => r.bookmarked);
    const others = recentPlayers.filter((r) => !r.bookmarked);
    return [...bookmarked, ...others];
  }, [recentPlayers]);

  const statCounts = useMemo(() => {
    const counts: Record<string, number> = { all: 0 };
    if (!profile?.stats) return counts;
    for (const st of profile.stats) {
      if (hideZeroStats && isZeroStat(st)) continue;
      counts.all += 1;
      counts[st.category] = (counts[st.category] || 0) + 1;
    }
    return counts;
  }, [profile, hideZeroStats]);

  const filteredStats = useMemo(() => {
    if (!profile?.stats) return [];
    const q = statSearch.trim().toLowerCase();
    return profile.stats.filter((st) => {
      if (activeStatTab !== "all" && st.category !== activeStatTab) return false;
      if (hideZeroStats && isZeroStat(st)) return false;
      if (q) {
        return (
          st.name_ru.toLowerCase().includes(q) ||
          st.id.toLowerCase().includes(q) ||
          (st.formatted || "").toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [profile, activeStatTab, hideZeroStats, statSearch]);

  const filteredMembers = useMemo(() => {
    const list = profile?.clan_members ?? [];
    const q = memberSearch.trim().toLowerCase();
    const filtered = q
      ? list.filter(
          (m) =>
            m.name.toLowerCase().includes(q) ||
            (m.rank_ru || "").toLowerCase().includes(q) ||
            (m.rank || "").toLowerCase().includes(q)
        )
      : list;

    const sorted = [...filtered];
    sorted.sort((a, b) => {
      let cmp = 0;
      if (memberSortKey === "name") {
        cmp = a.name.localeCompare(b.name, "ru");
      } else if (memberSortKey === "rank") {
        cmp = memberRankWeight(a) - memberRankWeight(b);
        if (cmp === 0) cmp = a.name.localeCompare(b.name, "ru");
      } else if (memberSortKey === "join_time") {
        const ta = a.join_time ? Date.parse(a.join_time) : 0;
        const tb = b.join_time ? Date.parse(b.join_time) : 0;
        cmp = (Number.isFinite(ta) ? ta : 0) - (Number.isFinite(tb) ? tb : 0);
      }
      return memberSortDir === "asc" ? cmp : -cmp;
    });
    return sorted;
  }, [profile, memberSearch, memberSortKey, memberSortDir]);

  const toggleMemberSort = (key: MemberSortKey) => {
    if (memberSortKey === key) {
      setMemberSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setMemberSortKey(key);
      setMemberSortDir(key === "name" ? "asc" : "desc");
    }
  };

  // KPIs derived from profile.overview
  const kpiKd = pickOverview(profile?.overview, ["kd", "k_d", "kill_death_ratio", "K/D"]);
  const kpiPlaytime = pickOverview(profile?.overview, ["playtime", "play_time", "time_played"]);
  const kpiAccuracy = pickOverview(profile?.overview, ["accuracy", "acc"]);
  const kpiHeadshots = pickOverview(profile?.overview, [
    "headshots",
    "headshot_pct",
    "headshots_pct",
    "hs",
  ]);
  const kpiKills = pickOverview(profile?.overview, ["kills", "pvp_kills"]);
  const kpiDeaths = pickOverview(profile?.overview, ["deaths", "pvp_deaths"]);

  const allianceColor = profile?.alliance_color || "#7aa2f7";
  const isDemo = String(config.mode).toLowerCase() !== "prod";

  return (
    <div style={{ display: "flex", flex: 1, minHeight: 0, overflow: "hidden" }}>
      <div
        style={{
          flex: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          overflow: "hidden",
        }}
      >
        {/* 1. Top Search & Controls Bar (mirrors qt_player.py filterBar) */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSearch();
          }}
          style={{
            padding: "9px 14px",
            display: "flex",
            alignItems: "center",
            gap: 10,
            flexWrap: "wrap",
            backgroundColor: "var(--bg-surface)",
            borderBottom: "1px solid var(--border-subtle)",
            flexShrink: 0,
          }}
        >
          <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span
              className="muted"
              style={{ fontSize: 10, fontWeight: 700, letterSpacing: "0.6px" }}
            >
              РЕГИОН
            </span>
            <select
              className="select select-sm"
              value={region}
              onChange={(e) => setRegion(e.target.value as Region)}
              style={{ width: 76, fontWeight: 700 }}
              aria-label="Регион сервера"
            >
              {REGIONS.map((r) => (
                <option key={r.value} value={r.value}>
                  {r.label}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flex: 1, minWidth: 220, maxWidth: 400 }}>
            <span
              className="muted"
              style={{ fontSize: 10, fontWeight: 700, letterSpacing: "0.6px" }}
            >
              ИГРОК
            </span>
            <div style={{ position: "relative", flex: 1 }}>
              <input
                className="input input-sm"
                type="text"
                value={nickname}
                onChange={(e) => setNickname(e.target.value)}
                placeholder="Введите ник игрока и нажмите Enter..."
                style={{ paddingRight: nickname ? 26 : 8 }}
              />
              {nickname && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setNickname("")}
                  title="Очистить"
                  style={{
                    position: "absolute",
                    right: 2,
                    top: "50%",
                    transform: "translateY(-50%)",
                    padding: 2,
                  }}
                >
                  <X size={12} />
                </button>
              )}
            </div>
          </div>

          <button
            type="submit"
            className="btn btn-primary btn-sm"
            disabled={loading || !nickname.trim()}
            style={{ minWidth: 120 }}
          >
            {loading ? <Loader2 size={13} className="spin" /> : <Search size={13} />}
            {loading ? "Поиск..." : "Найти игрока"}
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => profile && handleSearch(profile.region, profile.name)}
            disabled={!profile || loading}
            title="Повторно загрузить свежие данные текущего профиля"
          >
            <RefreshCw size={13} />
            Обновить
          </button>

          <button
            type="button"
            className={`btn btn-sm ${isCurrentBookmarked ? "btn-primary" : ""}`}
            onClick={() => profile && handleToggleBookmark(profile.region, profile.name)}
            disabled={!profile}
            title="Закрепить игрока в быстрых закладках сверху"
          >
            {isCurrentBookmarked ? <BookmarkCheck size={13} /> : <Bookmark size={13} />}
            {isCurrentBookmarked ? "В закладках" : "В закладки"}
          </button>

          <span className={`mode-badge ${isDemo ? "demo" : "prod"}`} style={{ marginLeft: "auto" }}>
            {isDemo ? "DEMO API" : "PROD API"}
          </span>
        </form>

        {/* 2. Recent Searches & Bookmarks Strip (mirrors qt_player.py _recent_bar) */}
        <div
          style={{
            padding: "6px 14px",
            display: "flex",
            alignItems: "center",
            gap: 8,
            backgroundColor: "var(--bg-app)",
            borderBottom: "1px solid var(--border-subtle)",
            flexShrink: 0,
            flexWrap: "wrap",
          }}
        >
          <span
            className="muted"
            style={{ fontSize: 10, fontWeight: 700, letterSpacing: "0.6px" }}
          >
            НЕДАВНИЕ:
          </span>

          <div style={{ display: "flex", alignItems: "center", gap: 6, flex: 1, flexWrap: "wrap" }}>
            {sortedRecent.length === 0 ? (
              <span className="muted" style={{ fontSize: 11 }}>
                История поиска пуста
              </span>
            ) : (
              sortedRecent.slice(0, 12).map((item) => (
                <div
                  key={`${item.region}:${item.name}`}
                  className={`pill ${item.bookmarked ? "pill-copper" : ""}`}
                  style={{ cursor: "pointer", padding: "2px 6px 2px 8px", gap: 5 }}
                  onClick={() => handleSearch(item.region, item.name)}
                  title={`${item.name} (${item.region.toUpperCase()})${
                    item.alliance_ru ? ` • ${item.alliance_ru}` : ""
                  }`}
                >
                  {item.bookmarked && <BookmarkCheck size={11} />}
                  <span style={{ fontSize: 10, opacity: 0.72, fontWeight: 700 }}>
                    {item.region.toUpperCase()}
                  </span>
                  <span>{item.name}</span>
                  {item.clan_tag && (
                    <span className="muted" style={{ fontSize: 10 }}>
                      [{item.clan_tag}]
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={(e) => handleRemoveRecent(item.region, item.name, e)}
                    title="Удалить из истории"
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "inherit",
                      opacity: 0.55,
                      cursor: "pointer",
                      padding: 0,
                      display: "inline-flex",
                    }}
                  >
                    <X size={11} />
                  </button>
                </div>
              ))
            )}
          </div>

          {recentPlayers.some((r) => !r.bookmarked) && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={handleClearUnpinned}
              title="Удалить незакреплённые поиски (закладки сохранятся)"
            >
              Очистить
            </button>
          )}
        </div>

        {/* 3. Main Content Stack (Empty / Loading / Error / Profile) */}
        <div
          style={{
            flex: 1,
            minHeight: 0,
            overflow: "auto",
            padding: "12px 16px",
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          {/* Loading State */}
          {loading && !profile && (
            <div className="page-stub" style={{ flex: 1 }}>
              <div className="page-stub-card" style={{ maxWidth: 460 }}>
                <Loader2 size={24} className="text-amber spin" />
                <div style={{ fontWeight: 700, fontSize: 14, color: "var(--amber-soft)" }}>
                  Загрузка профиля «{nickname}» ({region.toUpperCase()})...
                </div>
                <div className="progress-track" style={{ width: "100%" }}>
                  <div className="progress-fill" style={{ width: "60%" }} />
                </div>
                <div className="muted" style={{ fontSize: 11.5 }}>
                  Запрашиваем данные персонажа из официального EXBO API...
                </div>
              </div>
            </div>
          )}

          {/* Error State */}
          {errorState && (
            <div
              className="panel"
              style={{
                padding: "14px 16px",
                display: "flex",
                alignItems: "center",
                gap: 12,
                borderColor:
                  errorState.kind === "private" ? "var(--amber-border)" : "var(--red-border)",
                backgroundColor:
                  errorState.kind === "private" ? "var(--amber-bg)" : "var(--red-bg)",
                color: errorState.kind === "private" ? "var(--amber-soft)" : "var(--red-soft)",
              }}
            >
              {errorState.kind === "private" ? <Lock size={18} /> : <AlertCircle size={18} />}
              <div style={{ flex: 1, fontSize: 12.5 }}>
                <strong>
                  {errorState.kind === "not_found"
                    ? "Игрок не найден: "
                    : errorState.kind === "private"
                    ? "Приватный профиль: "
                    : "Не удалось загрузить профиль: "}
                </strong>
                <span>{errorState.message}</span>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => handleSearch()}
              >
                <RefreshCw size={12} />
                Попробовать снова
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setErrorState(null)}
              >
                <X size={13} />
              </button>
            </div>
          )}

          {/* Empty State */}
          {!profile && !loading && !errorState && (
            <div className="page-stub" style={{ flex: 1 }}>
              <div className="page-stub-card" style={{ maxWidth: 560 }}>
                <User size={30} className="text-blue" />
                <h2 style={{ margin: 0, fontSize: 16, color: "var(--text-primary)" }}>
                  Поиск профиля игрока STALCRAFT
                </h2>
                <p style={{ margin: 0, fontSize: 12.5, lineHeight: 1.5 }}>
                  Выберите регион (<span className="mono">RU / EU / NA / SEA</span>), введите точный
                  никнейм в поле сверху и нажмите Enter. Вы увидите сводку K/D и активности, клан,
                  локальную историю смен клана и всю подробную статистику.
                </p>
              </div>
            </div>
          )}

          {/* Loaded Profile Container (Pinned Hero Header + 3 Sub-Tabs matching qt_player.py) */}
          {profile && (
            <>
              {/* 3a. Hero Profile Header */}
              <div
                className="card"
                style={{
                  padding: "12px 16px",
                  borderLeft: `4px solid ${allianceColor}`,
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                  flexShrink: 0,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  {profile.clan && (
                    <button
                      type="button"
                      className="pill pill-amber"
                      onClick={() => setSubTab("clan")}
                      title="Нажмите, чтобы перейти на вкладку «Клан и история»"
                      style={{ cursor: "pointer", fontSize: 12, fontWeight: 800 }}
                    >
                      [{profile.clan.tag}]
                    </button>
                  )}

                  <h1 style={{ margin: 0, fontSize: 20, fontWeight: 800 }}>
                    {profile.name}
                  </h1>

                  <span className="pill mono" style={{ fontSize: 10.5 }}>
                    {profile.region.toUpperCase()}
                  </span>

                  {(profile.alliance_ru || profile.alliance) && (
                    <span
                      className="pill"
                      style={{
                        backgroundColor: `${allianceColor}20`,
                        borderColor: `${allianceColor}66`,
                        color: allianceColor,
                      }}
                    >
                      <Shield size={11} />
                      {profile.alliance_ru || profile.alliance}
                    </span>
                  )}

                  {profile.is_private && (
                    <span className="pill pill-amber">
                      <Lock size={11} />
                      Приватный
                    </span>
                  )}

                  {profile.status && (
                    <span
                      className="secondary"
                      style={{ marginLeft: "auto", fontSize: 12, fontWeight: 700 }}
                    >
                      {profile.status}
                    </span>
                  )}
                </div>

                <div
                  className="muted"
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    fontSize: 11,
                    flexWrap: "wrap",
                  }}
                >
                  {profile.last_login && (
                    <span>Последний вход: {formatDateRu(profile.last_login)} •</span>
                  )}
                  {profile.uuid && (
                    <>
                      <span style={{ fontWeight: 700 }}>UUID:</span>
                      <span className="mono">{profile.uuid}</span>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={handleCopyUuid}
                        style={{ padding: "2px 6px", fontSize: 11 }}
                      >
                        {copiedUuid ? <Check size={11} className="text-green" /> : <Copy size={11} />}
                        {copiedUuid ? "Скопировано" : "Копировать"}
                      </button>
                    </>
                  )}
                </div>
              </div>

              {/* 3b. Segmented Sub-Tab Strip (mirrors qt_player.py: Обзор / Клан и история / Все показатели) */}
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={`segmented-btn ${subTab === "overview" ? "active" : ""}`}
                    onClick={() => setSubTab("overview")}
                  >
                    📊 Обзор
                  </button>
                  <button
                    type="button"
                    className={`segmented-btn ${subTab === "clan" ? "active" : ""}`}
                    onClick={() => setSubTab("clan")}
                  >
                    🏰 Клан и история
                  </button>
                  <button
                    type="button"
                    className={`segmented-btn ${subTab === "stats" ? "active" : ""}`}
                    onClick={() => setSubTab("stats")}
                  >
                    📈 Все показатели ({statCounts.all || 0})
                  </button>
                </div>
              </div>

              {/* 3c. Sub-Tab Content */}
              {subTab === "overview" && (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {profile.is_private && (
                    <div
                      className="panel"
                      style={{
                        padding: "10px 14px",
                        borderColor: "var(--amber-border)",
                        backgroundColor: "var(--amber-bg)",
                        color: "var(--amber-soft)",
                        fontSize: 12,
                      }}
                    >
                      🔒 Владелец скрыл подробную статистику настройками приватности.
                    </div>
                  )}

                  {/* KPI Cards */}
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
                      gap: 10,
                    }}
                  >
                    <KpiCard
                      icon={<Skull size={15} className="text-red" />}
                      label="K/D"
                      value={kpiKd}
                      hint={
                        kpiKills !== "—" || kpiDeaths !== "—"
                          ? `${kpiKills} / ${kpiDeaths}`
                          : undefined
                      }
                    />
                    <KpiCard
                      icon={<Clock size={15} className="text-blue" />}
                      label="Время в игре"
                      value={kpiPlaytime}
                    />
                    <KpiCard
                      icon={<Target size={15} className="text-green" />}
                      label="Точность"
                      value={kpiAccuracy}
                    />
                    <KpiCard
                      icon={<Crosshair size={15} className="text-amber" />}
                      label="Хэдшоты"
                      value={kpiHeadshots}
                    />
                    <KpiCard
                      icon={<Trophy size={15} className="text-purple" />}
                      label="Достижений"
                      value={
                        profile.displayed_achievements?.length
                          ? String(profile.displayed_achievements.length)
                          : "—"
                      }
                    />
                  </div>

                  {/* Quick Clan Jump Bar (mirrors qt_player.py _ov_clan_lbl + jump buttons) */}
                  <div
                    className="panel"
                    style={{
                      padding: "12px 16px",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 12,
                      flexWrap: "wrap",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                      <Users size={15} className="text-copper" />
                      {profile.clan ? (
                        <span>
                          Клан: <strong>[{profile.clan.tag}] {profile.clan.name}</strong>
                          {profile.clan.level != null ? ` · Ур. ${profile.clan.level}` : ""}
                        </span>
                      ) : (
                        <span className="muted">Игрок сейчас не состоит в клане</span>
                      )}
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setSubTab("clan")}
                      >
                        🏰 Клан и история →
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setSubTab("stats")}
                      >
                        📈 Все показатели →
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {subTab === "clan" && (
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "minmax(0, 1.5fr) minmax(260px, 1fr)",
                    gap: 12,
                  }}
                >
                  {/* Clan Panel */}
                  <div className="panel" style={{ display: "flex", flexDirection: "column" }}>
                    <div
                      style={{
                        padding: "12px 14px",
                        borderBottom: "1px solid var(--border-subtle)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 10,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <Users size={15} className="text-copper" />
                        <span style={{ fontWeight: 700, fontSize: 13.5 }}>
                          {profile.clan
                            ? `[${profile.clan.tag}] ${profile.clan.name}`
                            : "Игрок сейчас не состоит в клане"}
                        </span>
                      </div>
                      {profile.clan?.level != null && (
                        <span className="pill pill-copper">Ур. {profile.clan.level}</span>
                      )}
                    </div>

                    {!profile.clan ? (
                      <div className="muted" style={{ padding: 20, fontSize: 12.5 }}>
                        Игрок сейчас не состоит в клане.
                      </div>
                    ) : (
                      <>
                        <div
                          style={{
                            padding: "12px 14px",
                            display: "grid",
                            gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))",
                            gap: 10,
                            borderBottom: "1px solid var(--border-subtle)",
                          }}
                        >
                          <MiniStat
                            label="Лидер"
                            value={profile.clan.leader || "—"}
                          />
                          <MiniStat
                            label="Альянс"
                            value={profile.clan.alliance_ru || profile.clan.alliance || "—"}
                            color={profile.clan.alliance_color}
                          />
                          <MiniStat
                            label="Участников"
                            value={
                              profile.clan.member_count != null
                                ? String(profile.clan.member_count)
                                : String(profile.clan_members.length)
                            }
                          />
                          <MiniStat
                            label="Создан"
                            value={formatShortDateRu(profile.clan.registration_time)}
                          />
                        </div>

                        {profile.clan.description && (
                          <div
                            className="secondary"
                            style={{
                              padding: "8px 14px",
                              fontSize: 12,
                              borderBottom: "1px solid var(--border-subtle)",
                            }}
                          >
                            {profile.clan.description}
                          </div>
                        )}

                        <div
                          style={{
                            padding: "8px 14px",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            gap: 8,
                            borderBottom: "1px solid var(--border-subtle)",
                          }}
                        >
                          <span className="muted" style={{ fontSize: 11.5, fontWeight: 700 }}>
                            👥 СОСТАВ КЛАНА ({filteredMembers.length})
                          </span>
                          <div style={{ position: "relative", width: 200 }}>
                            <Search
                              size={12}
                              className="muted"
                              style={{
                                position: "absolute",
                                left: 8,
                                top: "50%",
                                transform: "translateY(-50%)",
                              }}
                            />
                            <input
                              className="input input-sm"
                              value={memberSearch}
                              onChange={(e) => setMemberSearch(e.target.value)}
                              placeholder="Поиск участника..."
                              style={{ paddingLeft: 26 }}
                            />
                          </div>
                        </div>

                        <div style={{ maxHeight: 340, overflow: "auto" }}>
                          <table className="data-table">
                            <thead>
                              <tr>
                                <th
                                  style={{ cursor: "pointer" }}
                                  onClick={() => toggleMemberSort("name")}
                                >
                                  Игрок{" "}
                                  {memberSortKey === "name"
                                    ? memberSortDir === "asc"
                                      ? "▲"
                                      : "▼"
                                    : ""}
                                </th>
                                <th
                                  style={{ cursor: "pointer" }}
                                  onClick={() => toggleMemberSort("rank")}
                                >
                                  Ранг{" "}
                                  {memberSortKey === "rank"
                                    ? memberSortDir === "asc"
                                      ? "▲"
                                      : "▼"
                                    : ""}
                                </th>
                                <th
                                  className="num"
                                  style={{ cursor: "pointer" }}
                                  onClick={() => toggleMemberSort("join_time")}
                                >
                                  Вступил{" "}
                                  {memberSortKey === "join_time"
                                    ? memberSortDir === "asc"
                                      ? "▲"
                                      : "▼"
                                    : ""}
                                </th>
                              </tr>
                            </thead>
                            <tbody>
                              {filteredMembers.length === 0 ? (
                                <tr>
                                  <td colSpan={3} className="muted" style={{ textAlign: "center" }}>
                                    Список участников пуст или скрыт.
                                  </td>
                                </tr>
                              ) : (
                                filteredMembers.map((m) => (
                                  <tr
                                    key={m.name}
                                    style={{ cursor: "pointer" }}
                                    onClick={() => handleSearch(profile.region, m.name)}
                                    title={`Открыть профиль ${m.name}`}
                                  >
                                    <td style={{ fontWeight: 500 }}>{m.name}</td>
                                    <td>
                                      <span className="pill">{m.rank_ru || m.rank || "Участник"}</span>
                                    </td>
                                    <td className="num muted" style={{ fontSize: 11.5 }}>
                                      {formatShortDateRu(m.join_time)}
                                    </td>
                                  </tr>
                                ))
                              )}
                            </tbody>
                          </table>
                        </div>
                      </>
                    )}
                  </div>

                  {/* Clan Tenure History Timeline */}
                  <div className="panel" style={{ display: "flex", flexDirection: "column" }}>
                    <div
                      style={{
                        padding: "12px 14px",
                        borderBottom: "1px solid var(--border-subtle)",
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                      }}
                    >
                      <History size={15} className="text-blue" />
                      <span style={{ fontWeight: 700, fontSize: 13.5 }}>История кланов игрока</span>
                    </div>

                    <div style={{ padding: 14, overflow: "auto", maxHeight: 460 }}>
                      {!profile.clan_history || profile.clan_history.length === 0 ? (
                        <div className="muted" style={{ fontSize: 12.5 }}>
                          Пока нет записей в истории. Она обновляется при каждой проверке профиля.
                        </div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 0 }}>
                          {profile.clan_history.map((h, idx) => {
                            const isCurrent = !h.left_at;
                            return (
                              <div
                                key={`${h.clan_id || h.clan_name}-${idx}`}
                                style={{
                                  display: "flex",
                                  gap: 12,
                                  position: "relative",
                                  paddingBottom: idx === profile.clan_history.length - 1 ? 0 : 14,
                                }}
                              >
                                <div
                                  style={{
                                    display: "flex",
                                    flexDirection: "column",
                                    alignItems: "center",
                                    flexShrink: 0,
                                  }}
                                >
                                  <div
                                    style={{
                                      width: 10,
                                      height: 10,
                                      borderRadius: "50%",
                                      marginTop: 4,
                                      backgroundColor: isCurrent
                                        ? "var(--green)"
                                        : "var(--border-strong)",
                                      boxShadow: isCurrent ? "0 0 8px var(--green)" : undefined,
                                    }}
                                  />
                                  {idx < profile.clan_history.length - 1 && (
                                    <div
                                      style={{
                                        width: 1,
                                        flex: 1,
                                        backgroundColor: "var(--border)",
                                        marginTop: 4,
                                      }}
                                    />
                                  )}
                                </div>

                                <div style={{ flex: 1, minWidth: 0 }}>
                                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                    <span style={{ fontWeight: 600, fontSize: 12.5 }}>
                                      {h.clan_tag ? `[${h.clan_tag}] ` : ""}
                                      {h.clan_name}
                                    </span>
                                    {isCurrent && (
                                      <span
                                        className="pill pill-green"
                                        style={{ fontSize: 9.5, padding: "1px 6px" }}
                                      >
                                        Текущий
                                      </span>
                                    )}
                                  </div>
                                  <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                                    {formatShortDateRu(h.first_seen)} —{" "}
                                    {h.left_at
                                      ? formatShortDateRu(h.left_at)
                                      : `н.в. (проверено ${formatShortDateRu(h.last_seen)})`}
                                  </div>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {subTab === "stats" && (
                <div className="panel" style={{ display: "flex", flexDirection: "column" }}>
                  <div
                    style={{
                      padding: "10px 14px",
                      borderBottom: "1px solid var(--border-subtle)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 10,
                      flexWrap: "wrap",
                    }}
                  >
                    <div className="segmented" style={{ flexWrap: "wrap" }}>
                      {STAT_TABS.map((tab) => {
                        const count = statCounts[tab.key] || 0;
                        const active = activeStatTab === tab.key;
                        return (
                          <button
                            key={tab.key}
                            type="button"
                            className={`segmented-btn ${active ? "active" : ""}`}
                            onClick={() => setActiveStatTab(tab.key)}
                            style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
                          >
                            <span style={{ color: active ? tab.accent : undefined }}>{tab.label}</span>
                            <span className="tabular" style={{ fontSize: 10, opacity: 0.7 }}>
                              {count}
                            </span>
                          </button>
                        );
                      })}
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className={`btn btn-sm ${hideZeroStats ? "btn-primary" : ""}`}
                        onClick={() => setHideZeroStats((v) => !v)}
                      >
                        👁 Скрыть нулевые
                      </button>

                      <div style={{ position: "relative", width: 200 }}>
                        <Search
                          size={13}
                          className="muted"
                          style={{
                            position: "absolute",
                            left: 9,
                            top: "50%",
                            transform: "translateY(-50%)",
                            pointerEvents: "none",
                          }}
                        />
                        <input
                          className="input input-sm"
                          value={statSearch}
                          onChange={(e) => setStatSearch(e.target.value)}
                          placeholder="Поиск показателя..."
                          style={{ paddingLeft: 28 }}
                        />
                      </div>
                    </div>
                  </div>

                  <div style={{ maxHeight: 460, overflow: "auto" }}>
                    {filteredStats.length === 0 ? (
                      <div
                        className="muted"
                        style={{
                          padding: 24,
                          textAlign: "center",
                          fontSize: 12.5,
                          display: "flex",
                          flexDirection: "column",
                          alignItems: "center",
                          gap: 8,
                        }}
                      >
                        <span>По выбранному фильтру показателей не найдено.</span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            setActiveStatTab("all");
                            setStatSearch("");
                            setHideZeroStats(false);
                          }}
                        >
                          Сбросить фильтры
                        </button>
                      </div>
                    ) : (
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Показатель</th>
                            <th style={{ width: 120 }}>Категория</th>
                            <th className="num" style={{ width: 180 }}>
                              Значение
                            </th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredStats.map((st) => (
                            <tr key={st.id}>
                              <td>
                                <div style={{ fontWeight: 500 }}>{st.name_ru}</div>
                                <div className="muted mono" style={{ fontSize: 10 }}>
                                  {st.id}
                                </div>
                              </td>
                              <td>
                                <span className={`pill ${CATEGORY_PILL_CLASS[st.category] || ""}`}>
                                  {CATEGORY_LABEL_MAP[st.category] || st.category}
                                </span>
                              </td>
                              <td className="num mono" style={{ fontWeight: 600 }}>
                                {st.formatted}
                                {st.unit ? (
                                  <span className="muted" style={{ marginLeft: 4, fontSize: 10.5 }}>
                                    {st.unit}
                                  </span>
                                ) : null}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Collapsible Drawer: Full Recent & Bookmarks Sidebar */}
      {drawerOpen && (
        <aside className="drawer" style={{ width: 290, flexShrink: 0 }}>
          <div className="drawer-header">
            <div style={{ display: "flex", alignItems: "center", gap: 7, fontWeight: 700, fontSize: 13 }}>
              <Bookmark size={14} className="text-copper" />
              Закладки и история
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => onDrawerOpenChange(false)}
              title="Закрыть панель"
            >
              <X size={14} />
            </button>
          </div>
          <div className="drawer-body" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {sortedRecent.length === 0 ? (
              <div className="muted" style={{ fontSize: 12, textAlign: "center", padding: 16 }}>
                Список пуст. Найдите игрока, чтобы добавить его в историю.
              </div>
            ) : (
              sortedRecent.map((item) => (
                <div
                  key={`${item.region}:${item.name}`}
                  className="card"
                  onClick={() => handleSearch(item.region, item.name)}
                  style={{
                    padding: "8px 10px",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    cursor: "pointer",
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <span className="pill mono" style={{ fontSize: 9.5, padding: "1px 5px" }}>
                        {item.region.toUpperCase()}
                      </span>
                      <span
                        style={{
                          fontWeight: 600,
                          fontSize: 12.5,
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {item.name}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 10.5, marginTop: 2 }}>
                      {item.clan_tag ? `[${item.clan_tag}] ` : ""}
                      {item.alliance_ru || item.alliance || "—"}
                    </div>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 2 }}>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={(e) => handleToggleBookmark(item.region, item.name, e)}
                      title={item.bookmarked ? "Убрать из закладок" : "В закладки"}
                      style={{ padding: 4 }}
                    >
                      {item.bookmarked ? (
                        <BookmarkCheck size={13} className="text-copper" />
                      ) : (
                        <Bookmark size={13} />
                      )}
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={(e) => handleRemoveRecent(item.region, item.name, e)}
                      title="Удалить"
                      style={{ padding: 4 }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </aside>
      )}
    </div>
  );
};

const KpiCard: React.FC<{
  icon: React.ReactNode;
  label: string;
  value: string;
  hint?: string;
}> = ({ icon, label, value, hint }) => (
  <div
    className="card"
    style={{
      padding: "11px 13px",
      display: "flex",
      flexDirection: "column",
      gap: 4,
    }}
  >
    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
      {icon}
      <span className="muted" style={{ fontSize: 10.5, fontWeight: 700, textTransform: "uppercase" }}>
        {label}
      </span>
    </div>
    <div className="tabular" style={{ fontSize: 19, fontWeight: 700 }}>
      {value}
    </div>
    {hint && (
      <div className="muted tabular" style={{ fontSize: 10.5 }}>
        {hint}
      </div>
    )}
  </div>
);

const MiniStat: React.FC<{ label: string; value: string; color?: string }> = ({
  label,
  value,
  color,
}) => (
  <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
    <span className="muted" style={{ fontSize: 10.5, fontWeight: 600 }}>
      {label}
    </span>
    <span style={{ fontSize: 12.5, fontWeight: 600, color: color || "var(--text-primary)" }}>
      {value}
    </span>
  </div>
);

export default PlayerPage;
