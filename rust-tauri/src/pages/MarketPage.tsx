import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Loader2, Search } from "lucide-react";
import {
  fetchMarketItem,
  fmtCompactRub,
  fmtRub,
  searchCatalog,
} from "../api";
import { ItemIcon } from "../components/ItemIcon";
import { PriceChart } from "../components/PriceChart";
import type {
  CategoryNodeDto,
  ItemInfo,
  MarketItemResponse,
  MonitorConfig,
  Timeframe,
} from "../types";

export interface MarketPageProps {
  config: MonitorConfig;
  categoryTree: CategoryNodeDto[];
  initialItemId?: string | null;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
}

/** Matches qt_market.py::MARKET_CATEGORY_TABS exactly */
const MARKET_CATEGORY_TABS: { key: string; label: string; cats: string[] | null }[] = [
  { key: "popular", label: "Популярное", cats: null },
  { key: "artefact", label: "Артефакты", cats: ["artefact"] },
  { key: "weapon", label: "Оружие", cats: ["weapon"] },
  { key: "armor", label: "Броня", cats: ["armor"] },
  {
    key: "containers_backpacks",
    label: "Контейнеры и рюкзаки",
    cats: ["containers", "backpacks"],
  },
  { key: "resources", label: "Ресурсы", cats: ["misc"] },
  { key: "consumables", label: "Расходники", cats: ["supply", "bullet", "grenade"] },
  { key: "attachments", label: "Модификации", cats: ["attachment", "device"] },
  { key: "other", label: "Прочее", cats: ["other"] },
];

const CATALOG_SORT_OPTIONS = [
  { key: "name_asc", label: "По названию (А–Я)" },
  { key: "name_desc", label: "По названию (Я–А)" },
];

const LOT_SORT_OPTIONS = [
  { key: "unit_asc", label: "Цена за единицу ↑" },
  { key: "unit_desc", label: "Цена за единицу ↓" },
  { key: "total_asc", label: "Общая цена ↑" },
  { key: "total_desc", label: "Общая цена ↓" },
  { key: "amount_desc", label: "Количество ↓" },
  { key: "quality_desc", label: "Качество ↓" },
  { key: "upgrade_desc", label: "Заточка ↓" },
];

const TIMEFRAME_OPTIONS: { id: Timeframe; label: string }[] = [
  { id: "24h", label: "24ч" },
  { id: "3d", label: "3д" },
  { id: "7d", label: "7д" },
  { id: "30d", label: "30д" },
  { id: "all", label: "Всё" },
];

function formatSaleTimeDisplay(s: {
  time_str?: string;
  time_ago?: string;
  time_iso?: string;
  ts?: number;
  time_ts?: number;
}): string {
  const localStr = s.time_str?.trim();
  const agoStr = s.time_ago?.trim();
  if (localStr && agoStr) return `${localStr} · ${agoStr}`;
  if (localStr) return localStr;
  if (agoStr) return agoStr;
  const rawMs =
    s.time_iso ? Date.parse(s.time_iso) : typeof s.ts === "number" ? s.ts * 1000 : typeof s.time_ts === "number" ? s.time_ts * 1000 : NaN;
  if (Number.isFinite(rawMs) && rawMs > 0) {
    const d = new Date(rawMs);
    const dd = String(d.getDate()).padStart(2, "0");
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mi = String(d.getMinutes()).padStart(2, "0");
    return `${dd}.${mm} ${hh}:${mi}`;
  }
  return "—";
}

const AUTO_INTERVAL_OPTIONS = [
  { value: 0, label: "Выкл" },
  { value: 15, label: "15с" },
  { value: 30, label: "30с" },
  { value: 60, label: "60с" },
];

const QUALITY_FULL_NAMES: Record<number, { name: string; color: string }> = {
  0: { name: "Обычный", color: "#e5e7eb" },
  1: { name: "Необычный", color: "#4ade80" },
  2: { name: "Особый", color: "#5b9bff" },
  3: { name: "Редкий", color: "#d273ff" },
  4: { name: "Исключительный", color: "#ff5252" },
  5: { name: "Легендарный", color: "#ffd43b" },
};

type SubTabId = "overview" | "lots" | "history" | "analytics";

/**
 * Faithful 2-screen port of qt_market.py:
 * - Screen 0: Catalog Card Grid (search bar, region/favorites/sort, category pills, responsive card grid)
 * - Screen 1: Item Detail View (back button, header card, 4 sub-tabs: Обзор / Лоты / История / Аналитика)
 */
export const MarketPage: React.FC<MarketPageProps> = ({
  config,
  categoryTree,
  initialItemId,
}) => {
  // Screen 0 vs Screen 1
  const [selectedItemId, setSelectedItemId] = useState<string | null>(
    initialItemId ?? null
  );
  const [selectedItem, setSelectedItem] = useState<ItemInfo | null>(null);
  const [subTab, setSubTab] = useState<SubTabId>("overview");

  // Catalog controls
  const [searchQuery, setSearchQuery] = useState("");
  const [activeCatTab, setActiveCatTab] = useState("popular");
  const [onlyFavorites, setOnlyFavorites] = useState(false);
  const [catalogSort, setCatalogSort] = useState("name_asc");
  const [catalogItems, setCatalogItems] = useState<ItemInfo[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [guideDismissed, setGuideDismissed] = useState(false);

  // Item Detail controls
  const [qualityFilter, setQualityFilter] = useState<string>("all");
  const [selectedTierKey, setSelectedTierKey] = useState<string>("all");
  const [timeframe, setTimeframe] = useState<Timeframe>("3d");
  const historyTfTouchedRef = useRef(false);
  const [hideOutliers, setHideOutliers] = useState(true);
  const [clusterEnabled, setClusterEnabled] = useState(true);
  const [autoRefreshSec, setAutoRefreshSec] = useState(0);
  const [lotSort, setLotSort] = useState("unit_asc");
  const [buyoutOnly, setBuyoutOnly] = useState(false);

  // Market data
  const [loading, setLoading] = useState(false);
  const [deepLoading, setDeepLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<MarketItemResponse | null>(null);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);
  const [copiedName, setCopiedName] = useState(false);

  const chartWrapRef = useRef<HTMLDivElement | null>(null);
  const loadReqIdRef = useRef(0);

  // Flatten complete categoryTree so empty-search browse covers all 2,400+ items (not only first 200).
  const allTreeItems = useMemo<ItemInfo[]>(() => {
    if (!categoryTree || categoryTree.length === 0) return [];
    const seen = new Set<string>();
    const out: ItemInfo[] = [];
    for (const cat of categoryTree) {
      for (const sub of cat.subcategories || []) {
        for (const it of sub.items || []) {
          if (!seen.has(it.id)) {
            seen.add(it.id);
            out.push({
              ...it,
              category: it.category || cat.key,
              category_ru: it.category_ru || cat.name_ru,
            });
          }
        }
      }
    }
    return out;
  }, [categoryTree]);

  // Sync initialItemId from Monitor page link
  useEffect(() => {
    if (!initialItemId) return;
    let cancelled = false;
    setSelectedItemId(initialItemId);
    setSubTab("overview");
    setSelectedTierKey("all");
    setQualityFilter("all");
    const localHit = allTreeItems.find((i) => i.id === initialItemId);
    if (localHit) {
      setSelectedItem(localHit);
      return;
    }
    searchCatalog(initialItemId, 10)
      .then((items) => {
        if (cancelled) return;
        const exact = items.find((i) => i.id === initialItemId);
        setSelectedItem(
          exact || {
            id: initialItemId,
            name_ru: initialItemId,
            category: "",
            category_ru: "",
          }
        );
      })
      .catch(() => {
        if (cancelled) return;
        setSelectedItem({
          id: initialItemId,
          name_ru: initialItemId,
          category: "",
          category_ru: "",
        });
      });
    return () => {
      cancelled = true;
    };
  }, [initialItemId, allTreeItems]);

  // Debounced catalog search (only call IPC when searchQuery is non-empty or tree is empty)
  useEffect(() => {
    const q = searchQuery.trim();
    if (!q && allTreeItems.length > 0) {
      setCatalogLoading(false);
      return;
    }
    let cancelled = false;
    const t = window.setTimeout(() => {
      setCatalogLoading(true);
      searchCatalog(q, 200)
        .then((items) => {
          if (!cancelled) setCatalogItems(items);
        })
        .catch(() => {
          if (!cancelled) setCatalogItems([]);
        })
        .finally(() => {
          if (!cancelled) setCatalogLoading(false);
        });
    }, 150);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [searchQuery, allTreeItems.length]);

  // Filtered & sorted catalog card list
  const displayedCards = useMemo(() => {
    const tab = MARKET_CATEGORY_TABS.find((t) => t.key === activeCatTab);
    const allowedCats = tab?.cats ? new Set(tab.cats) : null;
    const wl = config.watchlist || {};
    const q = searchQuery.trim();
    const source = !q && allTreeItems.length > 0 ? allTreeItems : catalogItems;

    let list = source.filter((it) => {
      if (allowedCats && !allowedCats.has(it.category)) return false;
      if (onlyFavorites && !(it.id in wl)) return false;
      return true;
    });

    if (catalogSort === "name_desc") {
      list = [...list].sort((a, b) => b.name_ru.localeCompare(a.name_ru, "ru"));
    } else if (!q) {
      list = [...list].sort((a, b) => a.name_ru.localeCompare(b.name_ru, "ru"));
    }
    return list.slice(0, 240);
  }, [allTreeItems, catalogItems, activeCatTab, onlyFavorites, config.watchlist, catalogSort, searchQuery]);

  // Load market snapshot (guarded against stale out-of-order responses)
  const loadMarket = useCallback(
    async (opts?: { forceHistory?: boolean; deep?: boolean }) => {
      if (!selectedItemId) return;
      const reqId = ++loadReqIdRef.current;
      if (opts?.deep) setDeepLoading(true);
      else setLoading(true);
      setError(null);
      try {
        const plotWidth = chartWrapRef.current?.clientWidth || 820;
        const res = await fetchMarketItem({
          itemId: selectedItemId,
          forceHistory: opts?.forceHistory ?? false,
          deep: opts?.deep ?? false,
          timeframe,
          hideOutliers,
          cluster: clusterEnabled,
          plotWidth,
        });
        if (reqId !== loadReqIdRef.current) return;
        setData(res);
        setLastUpdated(
          new Date().toLocaleTimeString("ru-RU", {
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
          })
        );
      } catch (err) {
        if (reqId !== loadReqIdRef.current) return;
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (reqId === loadReqIdRef.current) {
          setLoading(false);
          setDeepLoading(false);
        }
      }
    },
    [selectedItemId, timeframe, hideOutliers, clusterEnabled]
  );

  useEffect(() => {
    if (selectedItemId) {
      loadMarket();
    }
  }, [selectedItemId, timeframe, hideOutliers, clusterEnabled, loadMarket]);

  useEffect(() => {
    if (!selectedItemId || autoRefreshSec <= 0) return;
    const id = window.setInterval(() => loadMarket({ forceHistory: false }), autoRefreshSec * 1000);
    return () => window.clearInterval(id);
  }, [selectedItemId, autoRefreshSec, loadMarket]);

  // Esc returns to catalog grid
  useEffect(() => {
    if (!selectedItemId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSelectedItemId(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedItemId]);

  const openItem = (item: ItemInfo) => {
    setSelectedItem(item);
    setSelectedItemId(item.id);
    setSubTab("overview");
    setSelectedTierKey("all");
    setQualityFilter("all");
  };

  const handleCopyName = () => {
    const name = selectedItem?.name_ru || selectedItemId || "";
    if (!name) return;
    navigator.clipboard?.writeText(name).catch(() => {});
    setCopiedName(true);
    window.setTimeout(() => setCopiedName(false), 1500);
  };

  // Filtered lots & sales respecting item quality selector & clicked tier row
  const filteredLots = useMemo(() => {
    let entries = data?.order_book || [];
    if (buyoutOnly) entries = entries.filter((e) => !e.is_bid_only);
    if (qualityFilter !== "all") {
      const qNum = Number(qualityFilter);
      entries = entries.filter((e) => (e.tier?.[0] ?? e.quality ?? 0) === qNum);
    }
    if (selectedTierKey !== "all") {
      entries = entries.filter((e) => {
        const key = `${e.tier?.[0] ?? e.quality ?? 0}:${e.tier?.[1] ?? e.upgrade_level ?? 0}`;
        return key === selectedTierKey;
      });
    }
    const sorted = [...entries];
    sorted.sort((a, b) => {
      if (lotSort === "unit_desc") return b.unit_price - a.unit_price;
      if (lotSort === "total_asc") return a.price - b.price;
      if (lotSort === "total_desc") return b.price - a.price;
      if (lotSort === "amount_desc") return b.amount - a.amount;
      if (lotSort === "quality_desc") return (b.quality ?? 0) - (a.quality ?? 0);
      if (lotSort === "upgrade_desc") return (b.upgrade_level ?? 0) - (a.upgrade_level ?? 0);
      return a.unit_price - b.unit_price;
    });
    return sorted;
  }, [data, buyoutOnly, qualityFilter, selectedTierKey, lotSort]);

  const filteredSales = useMemo(() => {
    let sales = data?.analytics?.sales || [];
    if (qualityFilter !== "all") {
      const qNum = Number(qualityFilter);
      sales = sales.filter((s) => (s.tier?.[0] ?? s.quality ?? 0) === qNum);
    }
    if (selectedTierKey !== "all") {
      sales = sales.filter((s) => `${s.tier[0]}:${s.tier[1]}` === selectedTierKey);
    }
    return sales;
  }, [data, qualityFilter, selectedTierKey]);

  const summary = data?.analytics?.summary;
  const obSummary = data?.summary;
  const rarityHex =
    (selectedItem?.color && selectedItem.color.startsWith("#")
      ? selectedItem.color
      : undefined) || "var(--blue-soft)";

  const favCount = Object.keys(config.watchlist || {}).length;

  // ===========================================================================
  // SCREEN 0: Catalog Card Grid (qt_market.py SCREEN 0)
  // ===========================================================================
  if (!selectedItemId) {
    return (
      <div
        style={{
          flex: 1,
          minHeight: 0,
          overflowY: "auto",
          padding: "10px 14px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 10,
        }}
      >
        {!guideDismissed && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              padding: "9px 14px",
              borderRadius: 12,
              backgroundColor: "rgba(122, 162, 247, 0.08)",
              border: "1px solid rgba(157, 187, 250, 0.24)",
              fontSize: 12,
              color: "var(--text-secondary)",
            }}
          >
            <div>
              <strong style={{ color: "var(--text-primary)", marginRight: 6 }}>
                Как пользоваться рынком:
              </strong>
              Найдите предмет по названию или сокращению (например «Аммиак», «Кисель» или «БП»)
              и нажмите на карточку, чтобы увидеть реальные лоты, историю продаж и график цены.
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setGuideDismissed(true)}
            >
              ×
            </button>
          </div>
        )}

        {/* Top Card: Search bar + Region/Favorites/Sort + Category pills */}
        <div
          className="panel"
          style={{
            padding: "12px 14px",
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          {/* Search Row */}
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <div style={{ position: "relative", flex: 1 }}>
              <Search
                size={15}
                style={{
                  position: "absolute",
                  left: 11,
                  top: "50%",
                  transform: "translateY(-50%)",
                  color: "var(--text-muted)",
                  pointerEvents: "none",
                }}
              />
              <input
                type="text"
                className="input"
                style={{ paddingLeft: 34, fontSize: 13, height: 38 }}
                placeholder="Поиск предмета (например: Аммиак, Кисель, БП, ID)..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>
            <button
              type="button"
              className="btn"
              style={{ width: 38, height: 38, padding: 0, fontSize: 16 }}
              onClick={() => setSearchQuery("")}
              title="Очистить строку поиска"
            >
              ×
            </button>
          </div>

          {/* Controls Row: Region | spacer | Favorites | Sort */}
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <span className="form-label">Регион рынка</span>
            <span className="pill pill-copper mono">{(config.region || "ru").toUpperCase()}</span>

            <div style={{ flex: 1 }} />

            <button
              type="button"
              className={`btn btn-sm ${onlyFavorites ? "btn-primary" : ""}`}
              onClick={() => setOnlyFavorites((v) => !v)}
            >
              {onlyFavorites ? `♥ Избранное (${favCount})` : `♡ Избранное (${favCount})`}
            </button>

            <span className="form-label">Сортировка</span>
            <select
              className="select select-sm"
              style={{ width: 185 }}
              value={catalogSort}
              onChange={(e) => setCatalogSort(e.target.value)}
            >
              {CATALOG_SORT_OPTIONS.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>

          {/* Category Pills Flow Bar */}
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {MARKET_CATEGORY_TABS.map((tab) => {
              const active = activeCatTab === tab.key;
              return (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => setActiveCatTab(tab.key)}
                  style={{
                    padding: "6px 12px",
                    borderRadius: 9,
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: "pointer",
                    border: active
                      ? "1px solid rgba(96, 165, 250, 0.55)"
                      : "1px solid transparent",
                    backgroundColor: active
                      ? "rgba(59, 130, 246, 0.20)"
                      : "transparent",
                    color: active ? "#f8fafc" : "var(--text-secondary)",
                    transition: "all var(--ease-fast)",
                  }}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Count Bar */}
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            padding: "0 4px",
            fontSize: 12,
          }}
        >
          <span style={{ color: "var(--text-secondary)", fontWeight: 600 }}>
            {catalogLoading ? "Поиск..." : `Найдено: ${displayedCards.length}`}
          </span>
          <span className="muted" style={{ fontSize: 11 }}>
            Клик по карточке → лоты, продажи и график цены
          </span>
        </div>

        {/* Card Grid */}
        {catalogLoading ? (
          <div style={{ padding: 48, textAlign: "center", color: "var(--text-muted)" }}>
            <Loader2 size={18} style={{ marginRight: 8 }} />
            Загрузка каталога...
          </div>
        ) : displayedCards.length === 0 ? (
          <div className="page-stub">
            <div className="page-stub-card">
              <div style={{ fontSize: 28 }}>🔎</div>
              <div style={{ fontWeight: 700, fontSize: 14, color: "var(--text-primary)" }}>
                Ничего не найдено
              </div>
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                По вашему запросу нет подходящих предметов. Попробуйте очистить поиск или выбрать категорию «Популярное».
              </div>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => {
                  setSearchQuery("");
                  setActiveCatTab("popular");
                  setOnlyFavorites(false);
                }}
              >
                Сбросить фильтры каталога
              </button>
            </div>
          </div>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(195px, 1fr))",
              gap: 10,
            }}
          >
            {displayedCards.map((item) => {
              const accent =
                (item.color && item.color.startsWith("#") ? item.color : undefined) ||
                "var(--border-strong)";
              const inWl = item.id in (config.watchlist || {});
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => openItem(item)}
                  className="card"
                  style={{
                    padding: "14px 12px 12px",
                    display: "flex",
                    flexDirection: "column",
                    alignItems: "center",
                    gap: 8,
                    textAlign: "center",
                    cursor: "pointer",
                    position: "relative",
                    borderColor: inWl ? "rgba(224,108,117,0.45)" : undefined,
                  }}
                >
                  {inWl && (
                    <span
                      style={{
                        position: "absolute",
                        top: 8,
                        left: 10,
                        fontSize: 12,
                        color: "var(--red-soft)",
                      }}
                    >
                      ♥
                    </span>
                  )}
                  <div
                    style={{
                      width: 68,
                      height: 68,
                      borderRadius: 12,
                      backgroundColor: "var(--bg-input)",
                      border: `1px solid ${accent}44`,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                    }}
                  >
                    <ItemIcon itemId={item.id} size={50} rarityColor={accent} />
                  </div>
                  <div style={{ width: "100%" }}>
                    <div
                      style={{
                        fontWeight: 700,
                        fontSize: 12.5,
                        color: "var(--text-primary)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                      title={item.name_ru}
                    >
                      {item.name_ru}
                    </div>
                    <div
                      className="muted"
                      style={{ fontSize: 10.5, marginTop: 2 }}
                    >
                      {item.subcategory_ru || item.category_ru}
                    </div>
                  </div>
                  <span className="pill mono" style={{ fontSize: 9.5, padding: "1px 6px" }}>
                    {item.id}
                  </span>
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  // ===========================================================================
  // SCREEN 1: Item Detail View (qt_market.py SCREEN 1)
  // ===========================================================================
  return (
    <div
      style={{
        flex: 1,
        minHeight: 0,
        overflowY: "auto",
        padding: "10px 14px 14px",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      {/* 1. Header Card */}
      <div
        className="panel"
        style={{
          padding: "12px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setSelectedItemId(null)}
            title="Вернуться к каталогу предметов (Esc)"
          >
            ← Каталог
          </button>

          <div
            style={{
              width: 50,
              height: 50,
              borderRadius: 10,
              backgroundColor: "var(--bg-input)",
              border: `1px solid ${rarityHex}66`,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              flexShrink: 0,
            }}
          >
            <ItemIcon itemId={selectedItemId} size={38} rarityColor={rarityHex} />
          </div>

          <div style={{ flex: 1, minWidth: 160 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span className={`status-dot ${loading ? "running" : "idle"}`} />
              <span
                style={{
                  fontSize: 10,
                  fontWeight: 700,
                  color: "var(--text-muted)",
                  letterSpacing: "0.08em",
                }}
              >
                ОБЗОР ПРЕДМЕТА НА РЫНКЕ
              </span>
            </div>
            <h2 style={{ margin: "1px 0", fontSize: 18, fontWeight: 700 }}>
              {selectedItem?.name_ru || selectedItemId}
            </h2>
            <div className="muted" style={{ fontSize: 11 }}>
              {selectedItem?.category_ru || "Предмет"} · <span className="mono">{selectedItemId}</span>
              {lastUpdated ? ` · Обновлено: ${lastUpdated}` : ""}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <button type="button" className="btn btn-sm" onClick={handleCopyName}>
              {copiedName ? "✓ Скопировано" : "📋 Копировать"}
            </button>

            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => loadMarket({ forceHistory: true })}
              disabled={loading || deepLoading}
            >
              ↻ Обновить
            </button>

            <button
              type="button"
              className="btn btn-sm"
              onClick={() => loadMarket({ forceHistory: true, deep: true })}
              disabled={loading || deepLoading}
              title="Догрузить более старую историю продаж"
            >
              {deepLoading ? "Загрузка..." : "⏬ Глубже"}
            </button>

            <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              <span className="muted" style={{ fontSize: 11 }}>Авто:</span>
              <select
                className="select select-sm"
                style={{ width: 68 }}
                value={autoRefreshSec}
                onChange={(e) => setAutoRefreshSec(Number(e.target.value))}
              >
                {AUTO_INTERVAL_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </div>
      </div>

      {/* 1.5. Quality Selector Row (shown when tiers exist or item is artefact) */}
      {(selectedItem?.category === "artefact" || (data?.analytics?.tiers?.length ?? 0) > 1) && (
        <div
          className="panel"
          style={{
            padding: "8px 14px",
            display: "flex",
            alignItems: "center",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <span style={{ fontSize: 12, fontWeight: 700 }}>Качество:</span>
          <select
            className="select select-sm"
            style={{ width: 200 }}
            value={qualityFilter}
            onChange={(e) => {
              setQualityFilter(e.target.value);
              setSelectedTierKey("all");
            }}
          >
            <option value="all">Любое качество</option>
            {[0, 1, 2, 3, 4, 5].map((q) => (
              <option key={q} value={String(q)}>
                {QUALITY_FULL_NAMES[q].name}
              </option>
            ))}
          </select>
          <span className="muted" style={{ fontSize: 11 }}>
            Применяется сразу ко всем вкладкам: Обзор, Лоты, История и Аналитика
          </span>
        </div>
      )}

      {error && (
        <div className="pill pill-red" style={{ borderRadius: 8, padding: "8px 12px", whiteSpace: "normal" }}>
          {error}
        </div>
      )}

      {/* 2. Sub-tabs Bar (Обзор / Лоты / История / Аналитика) */}
      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        {(
          [
            { id: "overview", label: "⊞ Обзор" },
            { id: "lots", label: `☰ Лоты (${filteredLots.length})` },
            { id: "history", label: `↺ История (${filteredSales.length})` },
            { id: "analytics", label: "📊 Аналитика" },
          ] as { id: SubTabId; label: string }[]
        ).map((t) => {
          const active = subTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => {
                setSubTab(t.id);
                if (t.id === "history" && !historyTfTouchedRef.current && timeframe !== "3d") {
                  setTimeframe("3d");
                }
              }}
              style={{
                padding: "7px 15px",
                borderRadius: 9,
                fontSize: 12,
                fontWeight: 700,
                cursor: "pointer",
                border: active
                  ? "1px solid rgba(96, 165, 250, 0.62)"
                  : "1px solid transparent",
                backgroundColor: active ? "#202229" : "transparent",
                color: active ? "#ffffff" : "var(--text-secondary)",
                transition: "all var(--ease-fast)",
              }}
            >
              {t.label}
            </button>
          );
        })}

        <div style={{ flex: 1 }} />
        {selectedTierKey !== "all" && (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => setSelectedTierKey("all")}
          >
            Тир: {selectedTierKey} ×
          </button>
        )}
      </div>

      {/* 3. Sub-tab Content */}
      {subTab === "overview" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {/* 4 KPI Cards (exact qt_market.py colors & titles) */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
              gap: 10,
            }}
          >
            <div className="card" style={{ padding: "10px 14px", borderLeft: "3px solid var(--green)" }}>
              <div className="secondary" style={{ fontSize: 11, fontWeight: 600 }}>Мин. выкуп</div>
              <div className="mono text-green" style={{ fontSize: 17, fontWeight: 700, marginTop: 2 }}>
                {fmtRub(obSummary?.min_unit)} ₽
              </div>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                Спред: {obSummary?.spread_pct != null ? `${obSummary.spread_pct.toFixed(1)}%` : "—"}
              </div>
            </div>

            <div className="card" style={{ padding: "10px 14px", borderLeft: "3px solid var(--blue)" }}>
              <div className="secondary" style={{ fontSize: 11, fontWeight: 600 }}>Медиана рынка</div>
              <div className="mono" style={{ fontSize: 17, fontWeight: 700, marginTop: 2 }}>
                {fmtRub(summary?.median)} ₽
              </div>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                P25–P75: {fmtCompactRub(summary?.p25)} – {fmtCompactRub(summary?.p75)} ₽
              </div>
            </div>

            <div className="card" style={{ padding: "10px 14px", borderLeft: "3px solid var(--purple)" }}>
              <div className="secondary" style={{ fontSize: 11, fontWeight: 600 }}>Диапазон цен</div>
              <div className="mono" style={{ fontSize: 17, fontWeight: 700, marginTop: 2 }}>
                {fmtCompactRub(summary?.min)} – {fmtCompactRub(summary?.max)} ₽
              </div>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                Волатильность: {summary?.volatility_pct != null ? `${summary.volatility_pct.toFixed(1)}%` : "—"}
              </div>
            </div>

            <div className="card" style={{ padding: "10px 14px", borderLeft: "3px solid var(--amber)" }}>
              <div className="secondary" style={{ fontSize: 11, fontWeight: 600 }}>Продаж за 24ч</div>
              <div className="mono text-amber" style={{ fontSize: 17, fontWeight: 700, marginTop: 2 }}>
                {summary?.sales_24h ?? 0}
              </div>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                За 72ч: {summary?.sales_72h ?? 0} · Всего: {summary?.sales_count ?? 0}
              </div>
            </div>
          </div>

          {/* Preview Row: Top-5 Active Lots & Last-5 Sales */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
              gap: 10,
            }}
          >
            <div className="panel" style={{ padding: "10px 14px", display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 13 }}>Топ-5 активных лотов</div>
                  <div className="muted" style={{ fontSize: 11 }}>Самые выгодные предложения прямо сейчас</div>
                </div>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSubTab("lots")}>
                  Все лоты →
                </button>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Цена/шт</th>
                    <th className="num">Шт</th>
                    <th>Качество</th>
                    <th className="num">До конца</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredLots.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted" style={{ textAlign: "center", padding: 14 }}>
                        Нет активных лотов
                      </td>
                    </tr>
                  ) : (
                    filteredLots.slice(0, 5).map((lot, i) => (
                      <tr key={i}>
                        <td className={`mono ${lot.is_bid_only ? "text-amber" : "text-green"}`}>
                          {fmtRub(lot.unit_price)} ₽
                        </td>
                        <td className="num mono">{lot.amount}</td>
                        <td className="secondary" style={{ fontSize: 11 }}>
                          {lot.variant_str || QUALITY_FULL_NAMES[lot.quality ?? 0]?.name || "Обычный"}
                        </td>
                        <td className="num muted" style={{ fontSize: 11 }}>
                          {lot.end_time_str || "—"}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <div className="panel" style={{ padding: "10px 14px", display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 13 }}>Последние 5 продаж</div>
                  <div className="muted" style={{ fontSize: 11 }}>Свежие завершённые сделки на аукционе</div>
                </div>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSubTab("history")}>
                  Вся история →
                </button>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Когда</th>
                    <th className="num">Цена/шт</th>
                    <th className="num">Шт</th>
                    <th>Вариант</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredSales.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted" style={{ textAlign: "center", padding: 14 }}>
                        Нет записей о продажах
                      </td>
                    </tr>
                  ) : (
                    filteredSales.slice(0, 5).map((s, i) => (
                      <tr key={i}>
                        <td className="muted" style={{ fontSize: 11 }}>
                          {formatSaleTimeDisplay(s)}
                        </td>
                        <td className="num mono">{fmtRub(s.unit_price)} ₽</td>
                        <td className="num mono">{s.amount}</td>
                        <td className="secondary" style={{ fontSize: 11 }}>
                          {s.variant_str || "—"}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Tiers Summary Card */}
          <div className="panel" style={{ padding: "10px 14px", display: "flex", flexDirection: "column", gap: 6 }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 13 }}>Сводка по тирам и вариантам</div>
              <div className="muted" style={{ fontSize: 11 }}>
                Нажмите на любую строку, чтобы отфильтровать лоты, историю и график
              </div>
            </div>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Тир</th>
                  <th className="num">Всего</th>
                  <th className="num">Медиана</th>
                  <th className="num">P25–P75</th>
                  <th className="num">Мин–Макс</th>
                  <th className="num">24ч</th>
                  <th className="num">72ч</th>
                </tr>
              </thead>
              <tbody>
                {(data?.analytics?.tiers || []).length === 0 ? (
                  <tr>
                    <td colSpan={7} className="muted" style={{ textAlign: "center", padding: 14 }}>
                      Нет данных по тирам
                    </td>
                  </tr>
                ) : (
                  (data?.analytics?.tiers || []).map((row) => {
                    const key = `${row.tier[0]}:${row.tier[1]}`;
                    const active = selectedTierKey === key;
                    const qColor = QUALITY_FULL_NAMES[row.tier[0]]?.color || "#e5e7eb";
                    return (
                      <tr
                        key={key}
                        className={active ? "selected" : ""}
                        style={{ cursor: "pointer" }}
                        onClick={() => setSelectedTierKey(active ? "all" : key)}
                      >
                        <td style={{ color: qColor, fontWeight: 600 }}>{row.label}</td>
                        <td className="num mono">{row.count}</td>
                        <td className="num mono text-copper">{fmtRub(row.median)} ₽</td>
                        <td className="num mono secondary">
                          {fmtCompactRub(row.p25)} – {fmtCompactRub(row.p75)}
                        </td>
                        <td className="num mono muted">
                          {fmtCompactRub(row.min)} – {fmtCompactRub(row.max)}
                        </td>
                        <td className="num mono">{row.sales_24h}</td>
                        <td className="num mono">{row.sales_72h}</td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {subTab === "lots" && (
        <div className="panel" style={{ padding: "14px 16px", display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
            <div>
              <div style={{ fontSize: 15, fontWeight: 700 }}>Все активные лоты</div>
              <div className="secondary" style={{ fontSize: 12 }}>
                Показано: {filteredLots.length} · Всего в стакане: {data?.order_book?.length ?? 0}
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={buyoutOnly}
                  onChange={(e) => setBuyoutOnly(e.target.checked)}
                />
                <span>Только с выкупом</span>
              </label>
              <select
                className="select select-sm"
                style={{ width: 195 }}
                value={lotSort}
                onChange={(e) => setLotSort(e.target.value)}
              >
                {LOT_SORT_OPTIONS.map((o) => (
                  <option key={o.key} value={o.key}>
                    {o.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div style={{ maxHeight: 500, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Цена за единицу</th>
                  <th className="num">Количество</th>
                  <th className="num">Общая стоимость</th>
                  <th>Качество</th>
                  <th className="num">Заточка</th>
                  <th className="num">Завершение</th>
                </tr>
              </thead>
              <tbody>
                {filteredLots.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="muted" style={{ textAlign: "center", padding: 24 }}>
                      Активных лотов не найдено
                    </td>
                  </tr>
                ) : (
                  filteredLots.map((lot, idx) => (
                    <tr
                      key={idx}
                      style={{
                        background: lot.depth_ratio
                          ? `linear-gradient(90deg, rgba(122,162,247,0.12) ${Math.min(100, lot.depth_ratio * 100)}%, transparent ${Math.min(100, lot.depth_ratio * 100)}%)`
                          : undefined,
                      }}
                    >
                      <td className="mono">
                        <span className={lot.is_bid_only ? "text-amber" : "text-green"} style={{ fontWeight: 700 }}>
                          {fmtRub(lot.unit_price)} ₽
                        </span>
                        {lot.is_bid_only && (
                          <span className="pill pill-amber" style={{ marginLeft: 6, padding: "0 5px", fontSize: 9.5 }}>
                            ставка
                          </span>
                        )}
                      </td>
                      <td className="num mono">{lot.amount}</td>
                      <td className="num mono secondary">{fmtRub(lot.price)} ₽</td>
                      <td style={{ color: QUALITY_FULL_NAMES[lot.quality ?? 0]?.color || "var(--text-secondary)" }}>
                        {QUALITY_FULL_NAMES[lot.quality ?? 0]?.name || "Обычный"}
                      </td>
                      <td className="num mono">
                        {(lot.upgrade_level ?? 0) > 0 ? `+${lot.upgrade_level}` : "—"}
                      </td>
                      <td className="num muted" style={{ fontSize: 11 }}>
                        {lot.end_time_str || "—"}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {subTab === "history" && (
        <div className="panel" style={{ padding: "14px 16px", display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
            <div>
              <div style={{ fontSize: 15, fontWeight: 700 }}>История продаж</div>
              <div className="secondary" style={{ fontSize: 12 }}>
                Реальные завершённые продажи ({filteredSales.length} записей)
              </div>
            </div>
            <div className="segmented">
              {TIMEFRAME_OPTIONS.map((tf) => (
                <button
                  key={tf.id}
                  type="button"
                  className={`segmented-btn${timeframe === tf.id ? " active" : ""}`}
                  onClick={() => {
                    historyTfTouchedRef.current = true;
                    setTimeframe(tf.id);
                  }}
                >
                  {tf.label}
                </button>
              ))}
            </div>
          </div>

          <div style={{ maxHeight: 500, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Время продажи</th>
                  <th>Вариант</th>
                  <th className="num">Количество</th>
                  <th className="num">Общая стоимость</th>
                  <th className="num">Цена за единицу</th>
                </tr>
              </thead>
              <tbody>
                {filteredSales.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="muted" style={{ textAlign: "center", padding: 24 }}>
                      Нет записей о продажах за выбранный период
                    </td>
                  </tr>
                ) : (
                  filteredSales.slice(0, 300).map((s, idx) => (
                    <tr key={idx}>
                      <td className="muted" style={{ fontSize: 11.5 }}>
                        {formatSaleTimeDisplay(s)}
                      </td>
                      <td className="secondary" style={{ fontSize: 11.5 }}>
                        {s.variant_str || "—"}
                      </td>
                      <td className="num mono">{s.amount}</td>
                      <td className="num mono secondary">{fmtRub(s.price)} ₽</td>
                      <td className="num mono text-copper" style={{ fontWeight: 700 }}>
                        {fmtRub(s.unit_price)} ₽
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {subTab === "analytics" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div
            className="panel"
            style={{
              padding: "9px 12px",
              display: "flex",
              alignItems: "center",
              gap: 14,
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span className="secondary" style={{ fontSize: 12, fontWeight: 600 }}>Период:</span>
              <div className="segmented">
                {TIMEFRAME_OPTIONS.map((tf) => (
                  <button
                    key={tf.id}
                    type="button"
                    className={`segmented-btn${timeframe === tf.id ? " active" : ""}`}
                    onClick={() => {
                    historyTfTouchedRef.current = true;
                    setTimeframe(tf.id);
                  }}
                  >
                    {tf.label}
                  </button>
                ))}
              </div>
            </div>

            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={hideOutliers}
                onChange={(e) => setHideOutliers(e.target.checked)}
              />
              <span>Скрыть выбросы</span>
            </label>

            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={clusterEnabled}
                onChange={(e) => setClusterEnabled(e.target.checked)}
              />
              <span>Кластеры</span>
            </label>
          </div>

          <div ref={chartWrapRef} className="panel" style={{ padding: 14 }}>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                marginBottom: 8,
              }}
            >
              <span style={{ fontWeight: 700, fontSize: 13 }}>
                Интерактивный график цен (колесо мыши — зум)
              </span>
              <span className="muted mono" style={{ fontSize: 11 }}>
                Продаж: {filteredSales.length}
                {summary?.outliers_hidden ? ` · Скрыто выбросов: ${summary.outliers_hidden}` : ""}
              </span>
            </div>
            <PriceChart
              sales={selectedTierKey === "all" && qualityFilter === "all" ? data?.analytics?.sales || [] : filteredSales}
              clusters={selectedTierKey === "all" && qualityFilter === "all" && clusterEnabled ? data?.clusters || [] : []}
              height={320}
              median={summary?.median}
              p25={summary?.p25}
              p75={summary?.p75}
            />
          </div>
        </div>
      )}
    </div>
  );
};

export default MarketPage;
