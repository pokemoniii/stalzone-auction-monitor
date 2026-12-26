import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchHideoutPrices,
  fmtRub,
  getHideoutState,
  isTauriEnv,
  onHideoutProgress,
  recalcHideout,
  reloadHideoutRecipes,
  saveHideoutPrefs,
  stopHideoutScan,
} from "../api";
import { ItemIcon } from "../components/ItemIcon";
import type {
  HideoutPrefs,
  HideoutRecipe,
  HideoutRecipeEvaluation,
  HideoutStateDto,
  MonitorConfig,
} from "../types";

export interface HideoutPageProps {
  config: MonitorConfig;
  onOpenMarketItem: (itemId: string) => void;
  onShowToast: (msg: string) => void;
}

const BENCH_TABS: { key: string; label: string; icon: string }[] = [
  { key: "all", label: "Все станки", icon: "" },
  { key: "workbench", label: "Верстак", icon: "🔧" },
  { key: "laboratory_table", label: "Лаборатория", icon: "🧪" },
  { key: "kitchen_table", label: "Кухня", icon: "🍳" },
];

const BENCH_ICON_MAP: Record<string, string> = {
  workbench: "🔧",
  laboratory_table: "🧪",
  kitchen_table: "🍳",
};

const DEFAULT_PREFS: HideoutPrefs = {
  favorites: [],
  manual_prices: {},
  energy_price_per_1k: 0,
  sell_basis: "conservative",
  buy_basis: "order_book",
  use_recursive_craft: true,
  only_tradable: true,
  only_profitable: false,
  min_sales_24h: 0,
  watch_interval_sec: 300,
  watch_favorites_only: false,
};

type SortKey =
  | "fav"
  | "name"
  | "cat"
  | "cost"
  | "sell"
  | "profit"
  | "roi"
  | "energy"
  | "sales24"
  | "verdict";

const VERDICT_RANK: Record<string, number> = {
  top: 5,
  profitable: 4,
  low_demand: 3,
  loss: 2,
  personal: 1,
  no_data: 0,
};

const VERDICT_COLOR: Record<string, string> = {
  top: "#fbbf24",
  profitable: "#4ade80",
  low_demand: "#f59e0b",
  loss: "#f87171",
  personal: "#a78bfa",
  no_data: "#94a3b8",
};

function formatShoppingText(rec: HideoutRecipe, ev: HideoutRecipeEvaluation): string {
  const outQty = rec.result_amount * ev.batch;
  const lines: string[] = [
    `🛠 Крафт: ${rec.result_name_ru} ×${outQty} (${rec.bench_ru}, партия ×${ev.batch})`,
    `⚡ Энергия: ${Math.round(rec.energy * ev.batch)} (${rec.perks_text})`,
    "",
    "📦 Ингредиенты:",
  ];
  for (const ing of ev.ingredients) {
    if (ing.unit_price != null && ing.total_cost != null) {
      lines.push(
        `• ${ing.name_ru} ×${ing.amount} — ${fmtRub(ing.unit_price)} ₽/шт = ${fmtRub(ing.total_cost)} ₽ [${ing.source_label}]`
      );
    } else {
      lines.push(`• ${ing.name_ru} ×${ing.amount} — нет цены [${ing.source_label}]`);
    }
  }
  lines.push("");
  if (ev.total_cost != null) lines.push(`💸 Себестоимость: ${fmtRub(ev.total_cost)} ₽`);
  if (ev.sell_total_net != null) lines.push(`💰 Продажа (чист.): ${fmtRub(ev.sell_total_net)} ₽`);
  if (ev.profit != null) {
    const sign = ev.profit >= 0 ? "+" : "";
    const roi = ev.roi_pct != null ? ` (${ev.roi_pct >= 0 ? "+" : ""}${ev.roi_pct.toFixed(1)}%)` : "";
    lines.push(`📈 Прибыль: ${sign}${fmtRub(ev.profit)} ₽${roi}`);
  }
  return lines.join("\n");
}

export const HideoutPage: React.FC<HideoutPageProps> = ({
  config,
  onOpenMarketItem,
  onShowToast,
}) => {
  const [state, setState] = useState<HideoutStateDto | null>(null);
  const [prefs, setPrefs] = useState<HideoutPrefs>(DEFAULT_PREFS);
  const [bench, setBench] = useState<string>("all");
  const [category, setCategory] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [onlyFav, setOnlyFav] = useState<boolean>(false);
  const [batch, setBatch] = useState<number>(1);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [sortKey, setSortKey] = useState<SortKey>("profit");
  const [sortAsc, setSortAsc] = useState<boolean>(false);

  const [scanning, setScanning] = useState<boolean>(false);
  const [scanProg, setScanProg] = useState<{ done: number; total: number } | null>(null);
  const [reloadingDb, setReloadingDb] = useState<boolean>(false);
  const [watching, setWatching] = useState<boolean>(false);

  const scanningRef = useRef(false);
  scanningRef.current = scanning;

  // Initial load
  useEffect(() => {
    if (!isTauriEnv()) return;
    let mounted = true;
    getHideoutState(1)
      .then((dto) => {
        if (!mounted) return;
        setState(dto);
        setPrefs(dto.prefs);
      })
      .catch((err) => onShowToast(`Ошибка загрузки убежища: ${err}`));

    let unlisten: (() => void) | null = null;
    onHideoutProgress((p) => {
      if (mounted) setScanProg(p);
    })
      .then((fn) => {
        if (!mounted) fn();
        else unlisten = fn;
      })
      .catch(() => {});

    return () => {
      mounted = false;
      if (unlisten) unlisten();
    };
  }, [onShowToast]);

  // Re-evaluate when commission changes in main config
  useEffect(() => {
    if (!isTauriEnv() || !state) return;
    recalcHideout(batch)
      .then((dto) => setState(dto))
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config.commission_pct, config.region, config.mode]);

  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;
  const prefsSaveTimerRef = useRef<number | null>(null);
  const prefsSaveSeqRef = useRef(0);

  useEffect(() => {
    return () => {
      if (prefsSaveTimerRef.current) window.clearTimeout(prefsSaveTimerRef.current);
    };
  }, []);

  const updatePrefs = useCallback(
    (patch: Partial<HideoutPrefs>, nextBatch?: number) => {
      const merged: HideoutPrefs = { ...prefsRef.current, ...patch };
      prefsRef.current = merged;
      setPrefs(merged);
      if (isTauriEnv()) {
        const targetBatch = nextBatch ?? batch;
        if (prefsSaveTimerRef.current) window.clearTimeout(prefsSaveTimerRef.current);
        const seq = ++prefsSaveSeqRef.current;
        prefsSaveTimerRef.current = window.setTimeout(() => {
          prefsSaveTimerRef.current = null;
          saveHideoutPrefs(merged, targetBatch)
            .then((dto) => {
              if (seq === prefsSaveSeqRef.current) setState(dto);
            })
            .catch(() => {});
        }, 200);
      }
    },
    [batch]
  );

  const handleBatchChange = useCallback((val: number) => {
    const b = Math.max(1, Math.min(100, Math.round(val || 1)));
    setBatch(b);
    if (isTauriEnv()) {
      const seq = ++prefsSaveSeqRef.current;
      recalcHideout(b)
        .then((dto) => {
          if (seq === prefsSaveSeqRef.current) setState(dto);
        })
        .catch(() => {});
    }
  }, []);

  const favSet = useMemo(() => new Set(prefs.favorites), [prefs.favorites]);
  const recipes = state?.recipes ?? [];
  const evals = state?.evaluations ?? {};
  const categories = state?.categories_ru ?? [];

  const toggleFavorite = useCallback(
    (rid: string) => {
      const next = new Set(prefs.favorites);
      if (next.has(rid)) next.delete(rid);
      else next.add(rid);
      updatePrefs({ favorites: Array.from(next) });
    },
    [prefs.favorites, updatePrefs]
  );

  // Filtered recipes (for table display)
  const filteredRecipes = useMemo(() => {
    const q = query.trim().toLowerCase();
    return recipes.filter((r) => {
      if (bench !== "all" && r.bench !== bench) return false;
      if (category && r.category_ru !== category) return false;
      if (prefs.only_tradable && !r.result_tradable) return false;
      if (onlyFav && !favSet.has(r.recipe_id)) return false;
      if (q) {
        const inName = r.result_name_ru.toLowerCase().includes(q) || r.result_id.toLowerCase().includes(q);
        const inCat = r.category_ru.toLowerCase().includes(q) || r.bench_ru.toLowerCase().includes(q);
        const inIng = r.ingredients.some((i) => i.name_ru.toLowerCase().includes(q));
        if (!inName && !inCat && !inIng) return false;
      }
      const ev = evals[r.recipe_id];
      if (prefs.only_profitable && (!ev || ev.profit == null || ev.profit <= 0)) return false;
      if (prefs.min_sales_24h > 0 && (!ev || ev.result_sales_24h < prefs.min_sales_24h)) return false;
      return true;
    });
  }, [recipes, bench, category, prefs.only_tradable, prefs.only_profitable, prefs.min_sales_24h, onlyFav, favSet, query, evals]);

  // Recipes to scan (ignores profit/sales filter so you can scan before prices exist)
  const scanTargetIds = useMemo(() => {
    const q = query.trim().toLowerCase();
    return recipes
      .filter((r) => {
        if (bench !== "all" && r.bench !== bench) return false;
        if (category && r.category_ru !== category) return false;
        if (prefs.only_tradable && !r.result_tradable) return false;
        if (onlyFav && !favSet.has(r.recipe_id)) return false;
        if (q) {
          const inName = r.result_name_ru.toLowerCase().includes(q) || r.result_id.toLowerCase().includes(q);
          const inIng = r.ingredients.some((i) => i.name_ru.toLowerCase().includes(q));
          if (!inName && !inIng) return false;
        }
        return true;
      })
      .map((r) => r.recipe_id);
  }, [recipes, bench, category, prefs.only_tradable, onlyFav, favSet, query]);

  const sortedRecipes = useMemo(() => {
    const arr = [...filteredRecipes];
    const dir = sortAsc ? 1 : -1;
    const num = (v: number | null | undefined) => (v == null ? -1e15 : v);
    arr.sort((a, b) => {
      const ea = evals[a.recipe_id];
      const eb = evals[b.recipe_id];
      switch (sortKey) {
        case "fav":
          return ((favSet.has(a.recipe_id) ? 1 : 0) - (favSet.has(b.recipe_id) ? 1 : 0)) * dir;
        case "name":
          return a.result_name_ru.localeCompare(b.result_name_ru, "ru") * dir;
        case "cat":
          return a.category_ru.localeCompare(b.category_ru, "ru") * dir;
        case "cost":
          return (num(ea?.total_cost) - num(eb?.total_cost)) * dir;
        case "sell":
          return (num(ea?.sell_total_net) - num(eb?.sell_total_net)) * dir;
        case "profit":
          return (num(ea?.profit) - num(eb?.profit)) * dir;
        case "roi":
          return (num(ea?.roi_pct) - num(eb?.roi_pct)) * dir;
        case "energy":
          return (num(ea?.profit_per_1k_energy) - num(eb?.profit_per_1k_energy)) * dir;
        case "sales24":
          return ((ea?.result_sales_24h ?? -1) - (eb?.result_sales_24h ?? -1)) * dir;
        case "verdict":
          return ((VERDICT_RANK[ea?.verdict_key ?? "no_data"] ?? 0) - (VERDICT_RANK[eb?.verdict_key ?? "no_data"] ?? 0)) * dir;
        default:
          return 0;
      }
    });
    return arr;
  }, [filteredRecipes, evals, sortKey, sortAsc, favSet]);

  const kpis = useMemo(() => {
    let profitCnt = 0;
    let bestProfit: number | null = null;
    let bestRoi: number | null = null;
    let bestEnergy: number | null = null;
    for (const r of filteredRecipes) {
      const ev = evals[r.recipe_id];
      if (!ev || ev.profit == null || ev.profit <= 0) continue;
      profitCnt++;
      if (bestProfit == null || ev.profit > bestProfit) bestProfit = ev.profit;
      if (ev.roi_pct != null && (bestRoi == null || ev.roi_pct > bestRoi)) bestRoi = ev.roi_pct;
      if (ev.profit_per_1k_energy != null && (bestEnergy == null || ev.profit_per_1k_energy > bestEnergy)) {
        bestEnergy = ev.profit_per_1k_energy;
      }
    }
    return { profitCnt, bestProfit, bestRoi, bestEnergy };
  }, [filteredRecipes, evals]);

  const runScan = useCallback(
    async (idsOverride?: string[], forceRefresh = true) => {
      if (!isTauriEnv() || scanningRef.current) return;
      const target = idsOverride ?? scanTargetIds;
      if (target.length === 0) {
        onShowToast("Нет рецептов под текущие фильтры");
        return;
      }
      setScanning(true);
      setScanProg({ done: 0, total: target.length });
      try {
        const dto = await fetchHideoutPrices(target, {
          forceRefresh,
          useRecursiveCraft: prefs.use_recursive_craft,
          batch,
        });
        setState(dto);
      } catch (err) {
        onShowToast(`Ошибка сканирования убежища: ${err}`);
      } finally {
        setScanning(false);
        setScanProg(null);
      }
    },
    [scanTargetIds, prefs.use_recursive_craft, batch, onShowToast]
  );

  const handleStopScan = useCallback(async () => {
    if (!isTauriEnv()) return;
    await stopHideoutScan().catch(() => {});
  }, []);

  const runScanRef = useRef(runScan);
  runScanRef.current = runScan;

  // Auto-watch interval (does not reset when user types in search or changes filters)
  useEffect(() => {
    if (!watching) return;
    const ms = Math.max(60, prefs.watch_interval_sec) * 1000;
    const id = window.setInterval(() => {
      if (!scanningRef.current) {
        void runScanRef.current(undefined, true);
      }
    }, ms);
    return () => window.clearInterval(id);
  }, [watching, prefs.watch_interval_sec]);

  const handleReloadRecipes = useCallback(async () => {
    if (!isTauriEnv() || reloadingDb) return;
    setReloadingDb(true);
    try {
      const dto = await reloadHideoutRecipes(batch);
      setState(dto);
      onShowToast(`Обновлено ${dto.recipes.length} рецептов убежища`);
    } catch (err) {
      onShowToast(`Ошибка обновления рецептов: ${err}`);
    } finally {
      setReloadingDb(false);
    }
  }, [reloadingDb, batch, onShowToast]);

  const handleSortClick = (k: SortKey) => {
    if (sortKey === k) setSortAsc((v) => !v);
    else {
      setSortKey(k);
      setSortAsc(k === "name" || k === "cat");
    }
  };

  const selectedRecipe = useMemo(
    () => recipes.find((r) => r.recipe_id === selectedId) ?? null,
    [recipes, selectedId]
  );
  const selectedEval = selectedRecipe ? evals[selectedRecipe.recipe_id] ?? null : null;

  const handleSetManualPrice = (itemId: string, itemName: string) => {
    const cur = prefs.manual_prices[itemId];
    const input = window.prompt(
      `Своя цена за 1 шт для «${itemName}» (₽; 0 = уже есть в схроне; пусто = сбросить):`,
      cur != null ? String(cur) : ""
    );
    if (input === null) return;
    const trimmed = input.trim().replace(/\s+/g, "").replace(",", ".");
    const nextMap = { ...prefs.manual_prices };
    if (!trimmed) {
      delete nextMap[itemId];
    } else {
      const val = Number(trimmed);
      if (!Number.isFinite(val) || val < 0) return;
      nextMap[itemId] = val;
    }
    updatePrefs({ manual_prices: nextMap });
  };

  const handleCopyShopping = () => {
    if (!selectedRecipe || !selectedEval) return;
    const text = formatShoppingText(selectedRecipe, selectedEval);
    navigator.clipboard.writeText(text).then(
      () => onShowToast("Список покупок скопирован в буфер обмена"),
      () => onShowToast("Не удалось скопировать в буфер обмена")
    );
  };

  const lastScanText = useMemo(() => {
    const ts = state?.last_scan_ts ?? 0;
    if (scanning && scanProg) {
      return `Сканирование: ${scanProg.done} / ${scanProg.total} предм...`;
    }
    if (!ts) return "Нажмите «Сканировать цены» для расчёта выгоды";
    const d = new Date(ts * 1000);
    return `Обновлено в ${d.toLocaleTimeString("ru-RU")} · ${state?.cached_items_count ?? 0} предм. в кэше`;
  }, [state, scanning, scanProg]);

  const sortArrow = (k: SortKey) => (sortKey === k ? (sortAsc ? " ▲" : " ▼") : "");

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, height: "100%", padding: "10px 14px 8px", overflow: "hidden" }}>
      {/* Top Action Bar */}
      <div
        className="card"
        style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 10px", flexWrap: "wrap" }}
      >
        <div style={{ display: "flex", gap: 4 }}>
          {BENCH_TABS.map((b) => (
            <button
              key={b.key}
              type="button"
              className={`btn ${bench === b.key ? "btn-primary" : "btn-ghost"}`}
              style={{ padding: "5px 10px", fontSize: 12 }}
              onClick={() => setBench(b.key)}
            >
              {b.icon ? `${b.icon} ` : ""}
              {b.label}
            </button>
          ))}
        </div>

        <select
          className="input"
          style={{ width: 175, height: 30, fontSize: 12 }}
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        >
          <option value="">Все категории</option>
          {categories.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>

        <div style={{ flex: 1 }} />

        <button
          type="button"
          className={`btn ${watching ? "btn-success" : "btn-ghost"}`}
          style={{ padding: "5px 10px", fontSize: 12 }}
          onClick={() => {
            const next = !watching;
            setWatching(next);
            if (next && !scanning) void runScan(undefined, false);
          }}
          title="Периодически обновлять цены ингредиентов и крафтов"
        >
          {watching ? "🟢 Слежу" : "👁 Следить"}
        </button>

        <select
          className="input"
          style={{ width: 82, height: 30, fontSize: 12 }}
          value={prefs.watch_interval_sec}
          onChange={(e) => updatePrefs({ watch_interval_sec: Number(e.target.value) })}
        >
          <option value={120}>2 мин</option>
          <option value={300}>5 мин</option>
          <option value={600}>10 мин</option>
        </select>

        <button
          type="button"
          className={`btn ${scanning ? "btn-danger" : "btn-primary"}`}
          style={{ padding: "6px 14px", fontSize: 12, fontWeight: 700 }}
          onClick={() => (scanning ? void handleStopScan() : void runScan(undefined, true))}
        >
          {scanning ? "⏹ Стоп" : "🔄 Сканировать цены"}
        </button>

        <button
          type="button"
          className="btn btn-ghost"
          style={{ padding: "5px 9px", fontSize: 12 }}
          disabled={reloadingDb}
          onClick={() => void handleReloadRecipes()}
          title="Обновить базу рецептов hideout_recipes.json с GitHub"
        >
          {reloadingDb ? "…" : "↻"}
        </button>
      </div>

      {/* Filter & Pricing Controls */}
      <div
        className="card"
        style={{ display: "flex", alignItems: "center", gap: 10, padding: "7px 10px", flexWrap: "wrap", fontSize: 12 }}
      >
        <input
          className="input"
          style={{ width: 220, height: 28, fontSize: 12 }}
          placeholder="🔍 Поиск крафта или ингредиента..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />

        <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
          <input
            type="checkbox"
            checked={prefs.only_profitable}
            onChange={(e) => updatePrefs({ only_profitable: e.target.checked })}
          />
          Только в плюс
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
          <input
            type="checkbox"
            checked={prefs.only_tradable}
            onChange={(e) => updatePrefs({ only_tradable: e.target.checked })}
          />
          Только продаваемые
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
          <input type="checkbox" checked={onlyFav} onChange={(e) => setOnlyFav(e.target.checked)} />
          ★ Избранные
        </label>

        <label
          style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}
          title="Если заготовку выгоднее скрафтить самому, чем купить на ауке — считать по себестоимости крафта"
        >
          <input
            type="checkbox"
            checked={prefs.use_recursive_craft}
            onChange={(e) => updatePrefs({ use_recursive_craft: e.target.checked })}
          />
          Крафт заготовок
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span style={{ color: "var(--text-secondary)" }}>Продажа:</span>
          <select
            className="input"
            style={{ height: 28, fontSize: 12 }}
            value={prefs.sell_basis}
            onChange={(e) => updatePrefs({ sell_basis: e.target.value })}
          >
            <option value="conservative">Консервативно (мин.)</option>
            <option value="min_lot">По мин. лоту</option>
            <option value="median">По медиане продаж</option>
          </select>
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span style={{ color: "var(--text-secondary)" }}>Закупка:</span>
          <select
            className="input"
            style={{ height: 28, fontSize: 12 }}
            value={prefs.buy_basis}
            onChange={(e) => updatePrefs({ buy_basis: e.target.value })}
          >
            <option value="order_book">По стакану (выкуп)</option>
            <option value="min_lot">По мин. лоту</option>
            <option value="median">По медиане продаж</option>
          </select>
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span style={{ color: "var(--text-secondary)" }}>Мин. 24ч:</span>
          <input
            type="number"
            min={0}
            max={500}
            className="input"
            style={{ width: 56, height: 28, fontSize: 12 }}
            value={prefs.min_sales_24h}
            onChange={(e) => updatePrefs({ min_sales_24h: Math.max(0, Number(e.target.value) || 0) })}
          />
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span style={{ color: "var(--text-secondary)" }}>1к⚡ ₽:</span>
          <input
            type="number"
            min={0}
            step={100}
            className="input"
            style={{ width: 76, height: 28, fontSize: 12 }}
            value={prefs.energy_price_per_1k}
            onChange={(e) => updatePrefs({ energy_price_per_1k: Math.max(0, Number(e.target.value) || 0) })}
          />
        </label>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span style={{ color: "var(--text-secondary)" }}>Партия ×:</span>
          <input
            type="number"
            min={1}
            max={100}
            className="input"
            style={{ width: 54, height: 28, fontSize: 12 }}
            value={batch}
            onChange={(e) => handleBatchChange(Number(e.target.value))}
          />
        </label>
      </div>

      {/* KPI Strip */}
      <div
        className="card"
        style={{ display: "flex", alignItems: "center", gap: 14, padding: "6px 12px", fontSize: 12, flexWrap: "wrap" }}
      >
        <span>
          Рецептов: <b>{filteredRecipes.length}</b> / {recipes.length}
        </span>
        <span>
          В плюсе: <b style={{ color: "#4ade80" }}>{kpis.profitCnt}</b>
        </span>
        <span>
          Макс. прибыль:{" "}
          <b style={{ color: "#4ade80" }}>
            {kpis.bestProfit != null ? `+${fmtRub(kpis.bestProfit)} ₽` : "—"}
          </b>
        </span>
        <span>
          Макс. ROI:{" "}
          <b style={{ color: "#f59e0b" }}>
            {kpis.bestRoi != null ? `+${kpis.bestRoi.toFixed(1)}%` : "—"}
          </b>
        </span>
        <span>
          Топ ₽/1к⚡:{" "}
          <b style={{ color: "#60a5fa" }}>
            {kpis.bestEnergy != null ? `+${fmtRub(kpis.bestEnergy)} ₽` : "—"}
          </b>
        </span>
        <div style={{ flex: 1 }} />
        <span style={{ color: "var(--text-muted)", fontSize: 11 }}>{lastScanText}</span>
      </div>

      {/* Main Split: Left Recipes Table + Right Detail Inspector */}
      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.45fr) minmax(360px, 1fr)", gap: 10, flex: 1, minHeight: 0 }}>
        {/* Recipes Table */}
        <div className="card" style={{ overflow: "auto", padding: 0 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
            <thead style={{ position: "sticky", top: 0, background: "var(--bg-surface-alt, #181c26)", zIndex: 2 }}>
              <tr style={{ borderBottom: "1px solid var(--border)" }}>
                <th style={{ width: 32, padding: "7px 6px", cursor: "pointer" }} onClick={() => handleSortClick("fav")}>
                  ★{sortArrow("fav")}
                </th>
                <th style={{ textAlign: "left", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("name")}>
                  Крафт{sortArrow("name")}
                </th>
                <th style={{ textAlign: "left", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("cat")}>
                  Категория{sortArrow("cat")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("cost")}>
                  Себест.{sortArrow("cost")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("sell")}>
                  Продажа{sortArrow("sell")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("profit")}>
                  Прибыль{sortArrow("profit")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("roi")}>
                  ROI %{sortArrow("roi")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("energy")}>
                  ₽/1к⚡{sortArrow("energy")}
                </th>
                <th style={{ textAlign: "right", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("sales24")}>
                  24ч{sortArrow("sales24")}
                </th>
                <th style={{ textAlign: "left", padding: "7px 8px", cursor: "pointer" }} onClick={() => handleSortClick("verdict")}>
                  Вердикт{sortArrow("verdict")}
                </th>
              </tr>
            </thead>
            <tbody>
              {sortedRecipes.map((rec) => {
                const ev = evals[rec.recipe_id];
                const isSel = rec.recipe_id === selectedId;
                const isFav = favSet.has(rec.recipe_id);
                const outQty = rec.result_amount * (ev?.batch ?? batch);
                const prof = ev?.profit;
                return (
                  <tr
                    key={rec.recipe_id}
                    onClick={() => setSelectedId(rec.recipe_id)}
                    style={{
                      cursor: "pointer",
                      borderBottom: "1px solid var(--border-subtle, rgba(255,255,255,0.05))",
                      background: isSel ? "rgba(217, 119, 6, 0.2)" : undefined,
                    }}
                  >
                    <td
                      style={{ textAlign: "center", padding: "5px 4px", color: isFav ? "#fbbf24" : "#64748b", fontSize: 14 }}
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleFavorite(rec.recipe_id);
                      }}
                    >
                      {isFav ? "★" : "☆"}
                    </td>
                    <td style={{ padding: "5px 8px" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                        <ItemIcon itemId={rec.result_id} alt={rec.result_name_ru} size={22} />
                        <span style={{ fontWeight: 600 }}>
                          {rec.result_name_ru}
                          {outQty > 1 ? ` ×${outQty}` : ""}
                        </span>
                      </div>
                    </td>
                    <td style={{ padding: "5px 8px", color: "var(--text-secondary)", whiteSpace: "nowrap" }}>
                      {BENCH_ICON_MAP[rec.bench] ?? ""} {rec.category_ru}
                    </td>
                    <td className="mono" style={{ textAlign: "right", padding: "5px 8px", whiteSpace: "nowrap" }}>
                      {ev?.total_cost != null ? `${fmtRub(ev.total_cost)} ₽` : "—"}
                    </td>
                    <td className="mono" style={{ textAlign: "right", padding: "5px 8px", whiteSpace: "nowrap" }}>
                      {ev?.sell_total_net != null ? `${fmtRub(ev.sell_total_net)} ₽` : "—"}
                    </td>
                    <td
                      className="mono"
                      style={{
                        textAlign: "right",
                        padding: "5px 8px",
                        fontWeight: 700,
                        whiteSpace: "nowrap",
                        color: prof == null ? "var(--text-muted)" : prof > 0 ? "#4ade80" : "#f87171",
                      }}
                    >
                      {prof != null ? `${prof > 0 ? "+" : ""}${fmtRub(prof)} ₽` : "—"}
                    </td>
                    <td
                      className="mono"
                      style={{
                        textAlign: "right",
                        padding: "5px 8px",
                        whiteSpace: "nowrap",
                        color: ev?.roi_pct == null ? "var(--text-muted)" : ev.roi_pct > 0 ? "#4ade80" : "#f87171",
                      }}
                    >
                      {ev?.roi_pct != null ? `${ev.roi_pct >= 0 ? "+" : ""}${ev.roi_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td
                      className="mono"
                      style={{
                        textAlign: "right",
                        padding: "5px 8px",
                        whiteSpace: "nowrap",
                        color: ev?.profit_per_1k_energy == null ? "var(--text-muted)" : ev.profit_per_1k_energy > 0 ? "#60a5fa" : "#f87171",
                      }}
                    >
                      {ev?.profit_per_1k_energy != null ? `${fmtRub(ev.profit_per_1k_energy)} ₽` : "—"}
                    </td>
                    <td className="mono" style={{ textAlign: "right", padding: "5px 8px" }}>
                      {ev && (ev.result_min_lot != null || ev.result_median != null || ev.result_sales_24h > 0)
                        ? ev.result_sales_24h
                        : "—"}
                    </td>
                    <td
                      style={{
                        padding: "5px 8px",
                        whiteSpace: "nowrap",
                        fontWeight: 600,
                        color: VERDICT_COLOR[ev?.verdict_key ?? "no_data"] ?? "#94a3b8",
                      }}
                    >
                      {ev?.verdict_label ?? "⏳ Нет цен"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* Right Detail Inspector */}
        <div className="card" style={{ display: "flex", flexDirection: "column", gap: 8, padding: 12, overflow: "auto" }}>
          {!selectedRecipe || !selectedEval ? (
            <div style={{ color: "var(--text-muted)", margin: "auto", textAlign: "center", fontSize: 13 }}>
              Выберите рецепт слева, чтобы увидеть раскладку ингредиентов, наличие на аукционе и чистую прибыль.
            </div>
          ) : (
            <>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <ItemIcon itemId={selectedRecipe.result_id} alt={selectedRecipe.result_name_ru} size={36} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 14, fontWeight: 800 }}>
                    {selectedRecipe.result_name_ru}
                    {selectedRecipe.result_amount * selectedEval.batch > 1
                      ? ` ×${selectedRecipe.result_amount * selectedEval.batch}`
                      : ""}
                  </div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {BENCH_ICON_MAP[selectedRecipe.bench] ?? ""} {selectedRecipe.bench_ru} ·{" "}
                    {selectedRecipe.category_ru} · {selectedRecipe.perks_text} · ⚡
                    {Math.round(selectedRecipe.energy * selectedEval.batch)}
                  </div>
                </div>
              </div>

              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ fontSize: 12, padding: "4px 10px" }}
                  disabled={scanning}
                  onClick={() => void runScan([selectedRecipe.recipe_id], true)}
                >
                  🔄 Обновить рецепт
                </button>
                {selectedRecipe.result_tradable && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ fontSize: 12, padding: "4px 10px" }}
                    onClick={() => onOpenMarketItem(selectedRecipe.result_id)}
                  >
                    📈 На рынок
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ fontSize: 12, padding: "4px 10px" }}
                  onClick={handleCopyShopping}
                >
                  📋 Закупки
                </button>
              </div>

              {/* 2x2 Summary Cards */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <div style={{ padding: "7px 9px", borderRadius: 8, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                  <div style={{ fontSize: 10, color: "var(--text-muted)" }}>Себестоимость</div>
                  <div className="mono" style={{ fontSize: 13, fontWeight: 700 }}>
                    {selectedEval.total_cost != null
                      ? `${fmtRub(selectedEval.total_cost)} ₽`
                      : `Нет цен (${selectedEval.missing_ingredients} ингр.)`}
                  </div>
                </div>
                <div style={{ padding: "7px 9px", borderRadius: 8, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                  <div style={{ fontSize: 10, color: "var(--text-muted)" }}>Выручка (чист.)</div>
                  <div className="mono" style={{ fontSize: 13, fontWeight: 700 }}>
                    {selectedEval.sell_total_net != null
                      ? `${fmtRub(selectedEval.sell_total_net)} ₽`
                      : selectedRecipe.result_tradable
                        ? "Нет данных"
                        : "Не на ауке"}
                  </div>
                </div>
                <div style={{ padding: "7px 9px", borderRadius: 8, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                  <div style={{ fontSize: 10, color: "var(--text-muted)" }}>Прибыль / ROI</div>
                  <div
                    className="mono"
                    style={{
                      fontSize: 13,
                      fontWeight: 800,
                      color:
                        selectedEval.profit == null
                          ? "var(--text-muted)"
                          : selectedEval.profit > 0
                            ? "#4ade80"
                            : "#f87171",
                    }}
                  >
                    {selectedEval.profit != null
                      ? `${selectedEval.profit > 0 ? "+" : ""}${fmtRub(selectedEval.profit)} ₽ (${
                          selectedEval.roi_pct != null ? `${selectedEval.roi_pct >= 0 ? "+" : ""}${selectedEval.roi_pct.toFixed(1)}%` : "—"
                        })`
                      : "—"}
                  </div>
                </div>
                <div style={{ padding: "7px 9px", borderRadius: 8, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                  <div style={{ fontSize: 10, color: "var(--text-muted)" }}>Рынок результата</div>
                  <div className="mono" style={{ fontSize: 11 }}>
                    {selectedEval.result_min_lot != null ? `Мин: ${fmtRub(selectedEval.result_min_lot)} ₽ · ` : ""}
                    {selectedEval.result_median != null ? `Мед: ${fmtRub(selectedEval.result_median)} ₽` : ""}
                    <div>
                      Лотов: {selectedEval.result_active_lots} · 24ч: {selectedEval.result_sales_24h}
                    </div>
                  </div>
                </div>
              </div>

              <div style={{ fontSize: 11, fontWeight: 700, color: "var(--text-secondary)" }}>
                Ингредиенты (клик по цене — задать свою, клик по названию — открыть на рынке)
              </div>

              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-secondary)", fontSize: 11 }}>
                    <th style={{ textAlign: "left", padding: "5px 4px" }}>Ингредиент</th>
                    <th style={{ textAlign: "right", padding: "5px 4px" }}>Кол-во</th>
                    <th style={{ textAlign: "right", padding: "5px 4px" }}>Цена/шт</th>
                    <th style={{ textAlign: "right", padding: "5px 4px" }}>Сумма</th>
                    <th style={{ textAlign: "left", padding: "5px 4px" }}>Источник</th>
                    <th style={{ textAlign: "right", padding: "5px 4px" }}>На ауке</th>
                  </tr>
                </thead>
                <tbody>
                  {selectedEval.ingredients.map((ing) => (
                    <tr
                      key={ing.item_id}
                      style={{ borderBottom: "1px solid var(--border-subtle, rgba(255,255,255,0.05))" }}
                    >
                      <td style={{ padding: "5px 4px" }}>
                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: 6,
                            cursor: ing.tradable ? "pointer" : "default",
                          }}
                          onClick={() => ing.tradable && onOpenMarketItem(ing.item_id)}
                          title={ing.tradable ? "Открыть на вкладке «Рынок»" : undefined}
                        >
                          <ItemIcon itemId={ing.item_id} alt={ing.name_ru} size={18} />
                          <span>{ing.name_ru}</span>
                        </div>
                      </td>
                      <td className="mono" style={{ textAlign: "right", padding: "5px 4px" }}>
                        ×{ing.amount}
                      </td>
                      <td
                        className="mono"
                        style={{
                          textAlign: "right",
                          padding: "5px 4px",
                          cursor: "pointer",
                          textDecoration: "underline dotted",
                          color: ing.source === "manual" ? "#60a5fa" : undefined,
                        }}
                        title="Нажмите, чтобы задать свою цену (0 = уже есть в схроне)"
                        onClick={() => handleSetManualPrice(ing.item_id, ing.name_ru)}
                      >
                        {ing.unit_price != null ? `${fmtRub(ing.unit_price)} ₽` : "задать"}
                      </td>
                      <td className="mono" style={{ textAlign: "right", padding: "5px 4px" }}>
                        {ing.total_cost != null ? `${fmtRub(ing.total_cost)} ₽` : "—"}
                      </td>
                      <td
                        style={{
                          padding: "5px 4px",
                          fontSize: 11,
                          color:
                            ing.source === "craft"
                              ? "#34d399"
                              : ing.source === "manual"
                                ? "#60a5fa"
                                : ing.source === "missing" || ing.source === "non_auction"
                                  ? "#f87171"
                                  : "var(--text-secondary)",
                        }}
                        title={
                          ing.source === "craft" && ing.auction_unit != null && ing.craft_unit != null
                            ? `Крафт: ${fmtRub(ing.craft_unit)} ₽ vs Аук: ${fmtRub(ing.auction_unit)} ₽`
                            : undefined
                        }
                      >
                        {ing.source_label}
                      </td>
                      <td
                        className="mono"
                        style={{
                          textAlign: "right",
                          padding: "5px 4px",
                          color: ing.tradable && ing.insufficient_stock ? "#f59e0b" : "var(--text-secondary)",
                        }}
                      >
                        {ing.tradable ? `${ing.active_units} шт` : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              {(selectedEval.used_subcraft || selectedEval.has_non_auction_ingredient) && (
                <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  {selectedEval.used_subcraft && "💡 В расчёте учтён крафт более дешёвых заготовок. "}
                  {selectedEval.has_non_auction_ingredient &&
                    "🔒 Есть неторгуемый ингредиент — кликните по его цене, чтобы задать свою (например, 0 ₽)."}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
