import React, { Suspense, lazy, memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fmtCompactRub,
  getCategoryTree,
  getInitialState,
  getMonitorSnapshot,
  isTauriEnv,
  onMonitorCatalogUpdated,
  onMonitorDeals,
  onMonitorError,
  onMonitorProgress,
  onMonitorStatus,
  onMonitorStopped,
  saveConfig,
  startMonitor,
  stopMonitor,
} from "./api";
import { ApiSettingsModal } from "./components/ApiSettingsModal";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { HeaderBar, type HeaderKpi } from "./components/HeaderBar";
import { NAV_TABS, NavRail } from "./components/NavRail";
import { SnowfallOverlay } from "./components/SnowfallOverlay";
import { ThemeSettingsModal } from "./components/ThemeSettingsModal";
import { UpdaterModal } from "./components/UpdaterModal";
import {
  setTelemetryMetrics,
  setTelemetryProgress,
  setTelemetryStatus,
  useTelemetry,
} from "./telemetryStore";
import {
  applyThemeToDocument,
  loadStoredTheme,
  normalizeTheme,
  saveStoredTheme,
  type StoredTheme,
} from "./theme";
import { MonitorPage } from "./pages/MonitorPage";
import type {
  CategoryNodeDto,
  DealResult,
  MonitorConfig,
  TabId,
} from "./types";

const MarketPage = lazy(() =>
  import("./pages/MarketPage").then((m) => ({ default: m.MarketPage }))
);
const LootPage = lazy(() =>
  import("./pages/LootPage").then((m) => ({ default: m.LootPage }))
);
const BuildsPage = lazy(() =>
  import("./pages/BuildsPage").then((m) => ({ default: m.BuildsPage }))
);
const BuyoutPage = lazy(() =>
  import("./pages/BuyoutPage").then((m) => ({ default: m.BuyoutPage }))
);
const PlayerPage = lazy(() =>
  import("./pages/PlayerPage").then((m) => ({ default: m.PlayerPage }))
);
const HideoutPage = lazy(() =>
  import("./pages/HideoutPage").then((m) => ({ default: m.HideoutPage }))
);

const DEFAULT_CONFIG: MonitorConfig = {
  mode: "demo",
  region: "ru",
  speed: "auto_max",
  commission_pct: 5.0,
  min_profit_pct: 8.0,
  min_profit_total: 0.0,
  cycle_delay_sec: 1,
  sound_enabled: true,
  sound_preset: "kawaii",
  sound_custom_path: "",
  show_common_artefacts: true,
  allowed_qualities: [0, 1, 2, 3, 4, 5],
  min_upgrade_level: 0,
  max_upgrade_level: 15,
  allowed_upgrades: null,
  selected_categories: ["artefact", "misc"],
  category_selected_items: {},
  watchlist: {},
  client_id: "",
  client_secret: "",
  bearer_token: "",
  min_reliability: 0,
  snow_enabled: true,
  loot_engine: "local",
  loot_min_confidence: 0.68,
  loot_index_version: 2,
  loot_vision_provider: "gemini",
  loot_vision_model: "gemini-2.5-flash",
  loot_vision_base_url: "",
  loot_vision_api_key: "",
};

function formatEta(sec: number | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return "—";
  if (sec < 60) return `${Math.round(sec)}с`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}м ${s}с`;
}

const HeaderWithTelemetry = memo<{
  activeTab: TabId;
  title: string;
  subtitle: string;
  mode: string;
  region: string;
  isRunning: boolean;
  deals: DealResult[];
  drawerOpen: boolean;
  onToggleMonitor: () => void;
  onOpenApiSettings: () => void;
  onToggleDrawer: () => void;
}>(({
  activeTab,
  title,
  subtitle,
  mode,
  region,
  isRunning,
  deals,
  drawerOpen,
  onToggleMonitor,
  onOpenApiSettings,
  onToggleDrawer,
}) => {
  const { metrics, rps } = useTelemetry();

  const headerKpis = useMemo<HeaderKpi[]>(() => {
    if (activeTab !== "monitor") return [];
    const bestProfit = deals.reduce(
      (max, d) => (d.profit_total > max ? d.profit_total : max),
      0
    );
    const items: HeaderKpi[] = [
      {
        label: "Сделок",
        value: String(deals.length),
        tone: deals.length > 0 ? "copper" : "default",
        title: "Общее количество выгодных лотов, найденных сканером в текущем цикле.",
      },
      {
        label: "Макс.",
        value: bestProfit > 0 ? `+${fmtCompactRub(bestProfit)} ₽` : "—",
        tone: bestProfit > 0 ? "green" : "default",
        title: "Максимальная чистая прибыль среди всех найденных лотов (с учётом комиссии).",
      },
      {
        label: "Темп",
        value: isRunning ? `${rps.toFixed(1)}/с` : "пауза",
        tone: isRunning ? "blue" : "default",
        title:
          metrics && metrics.total > 0
            ? `Скорость запросов к API. Проверено: ${metrics.scanned} из ${metrics.total}`
            : "Скорость запросов к EXBO API в секунду.",
      },
    ];
    if (metrics && metrics.total > 0 && isRunning) {
      items.push({
        label: "ETA",
        value: formatEta(metrics.eta_sec),
        tone: "default",
        title: "Примерное оставшееся время до завершения текущего цикла сканирования.",
      });
    }
    return items;
  }, [activeTab, deals, metrics, rps, isRunning]);

  const showDrawerToggle =
    activeTab === "monitor" || activeTab === "loot" || activeTab === "player";
  const drawerTitle =
    activeTab === "loot"
      ? "📋 Отчёт"
      : activeTab === "player"
        ? "⭐ Закладки"
        : "📂 Категории";

  return (
    <HeaderBar
      title={title}
      subtitle={subtitle}
      mode={mode}
      region={region}
      isRunning={isRunning}
      showMonitorToggle={true}
      onToggleMonitor={onToggleMonitor}
      kpis={headerKpis}
      onOpenApiSettings={onOpenApiSettings}
      drawerOpen={drawerOpen}
      showDrawerToggle={showDrawerToggle}
      onToggleDrawer={onToggleDrawer}
      drawerTitle={drawerTitle}
    />
  );
});

const StatusFooter = memo<{ catalogTotal: number; version: string }>(
  ({ catalogTotal, version }) => {
    const { statusText } = useTelemetry();
    return (
      <footer className="status-footer">
        <span>{statusText}</span>
        <span className="mono">
          {catalogTotal > 0 ? `Каталог: ${catalogTotal} • ` : ""}v{version}
        </span>
      </footer>
    );
  }
);

const MonitorPageWithTelemetry = memo<{
  config: MonitorConfig;
  onConfigChange: (next: MonitorConfig) => void;
  categoryTree: CategoryNodeDto[];
  deals: DealResult[];
  isRunning: boolean;
  onStart: () => void;
  onStop: () => void;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
  onOpenMarketItem: (itemId: string) => void;
  onShowToast: (msg: string) => void;
}>((props) => {
  const { metrics } = useTelemetry();
  return <MonitorPage {...props} metrics={metrics} />;
});

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("monitor");
  const [config, setConfig] = useState<MonitorConfig>(DEFAULT_CONFIG);
  const [version, setVersion] = useState("2.5.2");
  const [categoryTree, setCategoryTree] = useState<CategoryNodeDto[]>([]);
  const [catalogTotal, setCatalogTotal] = useState<number>(0);

  const [deals, setDeals] = useState<DealResult[]>([]);
  const [isRunning, setIsRunning] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [apiModalOpen, setApiModalOpen] = useState(false);
  const [themeModalOpen, setThemeModalOpen] = useState(false);
  const [theme, setTheme] = useState<StoredTheme>(() => loadStoredTheme());
  const [updaterOpen, setUpdaterOpen] = useState(false);
  const [hasUpdate, setHasUpdate] = useState(false);
  const [marketItemId, setMarketItemId] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const toastTimerRef = useRef<number | null>(null);
  const saveConfigTimerRef = useRef<number | null>(null);
  const configRef = useRef<MonitorConfig>(config);
  configRef.current = config;

  useEffect(() => {
    applyThemeToDocument(theme);
    saveStoredTheme(theme);
  }, [theme]);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
      if (saveConfigTimerRef.current) window.clearTimeout(saveConfigTimerRef.current);
    };
  }, []);

  const showToast = useCallback((msg: string) => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    setToast(msg);
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 3400);
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.ctrlKey || e.altKey || e.metaKey) return;
      const idx = Number(e.key) - 1;
      if (idx >= 0 && idx < NAV_TABS.length) {
        e.preventDefault();
        setActiveTab(NAV_TABS[idx].id);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (!isTauriEnv()) {
      setTelemetryStatus("Режим предпросмотра UI (без Tauri backend)");
      return;
    }

    let cancelled = false;
    let catRefreshTimer: number | null = null;
    let catRefreshSeq = 0;

    getInitialState()
      .then((state) => {
        if (cancelled) return;
        setConfig(state.config);
        if (state.config && typeof state.config === "object" && state.config.ui_theme) {
          const loadedTheme = normalizeTheme(state.config.ui_theme);
          setTheme(loadedTheme);
        }
        setVersion(state.version || "2.5.2");
        setCategoryTree(state.category_tree || []);
        setCatalogTotal(state.catalog_summary?.total_items || 0);
        setIsRunning(Boolean(state.is_running));
        return getMonitorSnapshot();
      })
      .then((snap) => {
        if (cancelled || !snap) return;
        setDeals(snap.deals || []);
        setTelemetryMetrics(snap.metrics || null);
        setIsRunning(Boolean(snap.is_running));
      })
      .catch((err) => {
        if (!cancelled) {
          setTelemetryStatus(`Ошибка инициализации: ${err instanceof Error ? err.message : String(err)}`);
        }
      });

    const unlisteners: (() => void)[] = [];

    const bind = async () => {
      const fns = await Promise.all([
        onMonitorDeals((e) => {
          setDeals(e.deals || []);
          if (e.new_count > 0) {
            setTelemetryStatus(`Найдено новых сделок: ${e.new_count}`);
          }
        }),
        onMonitorProgress((e) => {
          setTelemetryProgress(e.metrics || null, e.rps || 0);
          setIsRunning((prev) => (prev ? prev : true));
        }),
        onMonitorStatus((e) => {
          if (e.message) setTelemetryStatus(e.message);
        }),
        onMonitorError((e) => {
          if (e.message) {
            setTelemetryStatus(`Ошибка: ${e.message}`);
            showToast(`Ошибка: ${e.message}`);
          }
        }),
        onMonitorStopped(() => {
          setIsRunning(false);
          setTelemetryStatus("Сканирование остановлено");
        }),
        onMonitorCatalogUpdated(() => {
          // Coalesce burst 404 catalog exclusions into at most 1 IPC fetch per second.
          if (catRefreshTimer) window.clearTimeout(catRefreshTimer);
          catRefreshTimer = window.setTimeout(() => {
            catRefreshTimer = null;
            const seq = ++catRefreshSeq;
            getCategoryTree()
              .then((tree) => {
                if (!cancelled && seq === catRefreshSeq) {
                  setCategoryTree(tree);
                }
              })
              .catch(() => {});
          }, 1000);
        }),
      ]);
      if (cancelled) {
        fns.forEach((u) => u());
      } else {
        unlisteners.push(...fns);
      }
    };

    bind().catch(() => {});

    return () => {
      cancelled = true;
      if (catRefreshTimer) window.clearTimeout(catRefreshTimer);
      unlisteners.forEach((u) => u());
    };
  }, [showToast]);

  const handleConfigChange = useCallback((next: MonitorConfig) => {
    setConfig(next);
    if (isTauriEnv()) {
      if (saveConfigTimerRef.current) window.clearTimeout(saveConfigTimerRef.current);
      saveConfigTimerRef.current = window.setTimeout(() => {
        saveConfigTimerRef.current = null;
        saveConfig(next).catch((err) => {
          setTelemetryStatus(`Не удалось сохранить настройки: ${String(err)}`);
        });
      }, 300);
    }
  }, []);

  const handleToggleSnow = useCallback(() => {
    const cur = configRef.current;
    handleConfigChange({ ...cur, snow_enabled: !cur.snow_enabled });
  }, [handleConfigChange]);

  const handleThemeChange = useCallback(
    (nextTheme: StoredTheme) => {
      const normalized = normalizeTheme(nextTheme);
      setTheme(normalized);
      handleConfigChange({ ...configRef.current, ui_theme: normalized });
    },
    [handleConfigChange]
  );

  const handleStart = useCallback(async () => {
    try {
      await startMonitor();
      setIsRunning(true);
      setTelemetryStatus("Сканирование запущено");
    } catch (err) {
      showToast(`Ошибка запуска: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, [showToast]);

  const handleStop = useCallback(async () => {
    try {
      await stopMonitor();
      setIsRunning(false);
      setTelemetryStatus("Остановка сканера...");
    } catch (err) {
      showToast(`Ошибка остановки: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, [showToast]);

  const handleToggleMonitor = useCallback(() => {
    if (isRunning) void handleStop();
    else void handleStart();
  }, [isRunning, handleStart, handleStop]);

  const handleOpenApiSettings = useCallback(() => setApiModalOpen(true), []);
  const handleOpenTheme = useCallback(() => setThemeModalOpen(true), []);
  const handleOpenUpdater = useCallback(() => setUpdaterOpen(true), []);
  const handleToggleDrawer = useCallback(() => setDrawerOpen((v) => !v), []);

  const handleOpenMarketItem = useCallback((itemId: string) => {
    setMarketItemId(itemId);
    setActiveTab("market");
  }, []);

  const activeTabDef = NAV_TABS.find((t) => t.id === activeTab) || NAV_TABS[0];

  return (
    <div className="app-layout">
      <SnowfallOverlay enabled={Boolean(config.snow_enabled)} />

      <NavRail
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        snowEnabled={Boolean(config.snow_enabled)}
        onToggleSnow={handleToggleSnow}
        onOpenTheme={handleOpenTheme}
        onOpenUpdater={handleOpenUpdater}
        hasUpdate={hasUpdate}
        version={version}
      />

      <div className="app-main-frame" style={{ padding: "6px 10px 10px 0", gap: 6 }}>
        <HeaderWithTelemetry
          activeTab={activeTab}
          title={activeTabDef.label}
          subtitle={activeTabDef.subtitle}
          mode={config.mode}
          region={config.region}
          isRunning={isRunning}
          deals={deals}
          drawerOpen={drawerOpen}
          onToggleMonitor={handleToggleMonitor}
          onOpenApiSettings={handleOpenApiSettings}
          onToggleDrawer={handleToggleDrawer}
        />

        <div className="app-canvas">
          <main className="app-page-container">
            <ErrorBoundary
              resetKey={activeTab}
              fallbackTitle={`Ошибка на вкладке «${activeTabDef.label}»`}
            >
              <Suspense
                fallback={
                  <div className="muted" style={{ padding: 24, fontSize: 13 }}>
                    Загрузка вкладки...
                  </div>
                }
              >
                {activeTab === "monitor" && (
                  <MonitorPageWithTelemetry
                    config={config}
                    onConfigChange={handleConfigChange}
                    categoryTree={categoryTree}
                    deals={deals}
                    isRunning={isRunning}
                    onStart={handleStart}
                    onStop={handleStop}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                    onOpenMarketItem={handleOpenMarketItem}
                    onShowToast={showToast}
                  />
                )}
                {activeTab === "market" && (
                  <MarketPage
                    config={config}
                    categoryTree={categoryTree}
                    initialItemId={marketItemId}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                  />
                )}
                {activeTab === "loot" && (
                  <LootPage
                    config={config}
                    onConfigChange={handleConfigChange}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                  />
                )}
                {activeTab === "builds" && (
                  <BuildsPage
                    config={config}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                  />
                )}
                {activeTab === "buyout" && (
                  <BuyoutPage
                    config={config}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                  />
                )}
                {activeTab === "player" && (
                  <PlayerPage
                    config={config}
                    drawerOpen={drawerOpen}
                    onDrawerOpenChange={setDrawerOpen}
                  />
                )}
                {activeTab === "hideout" && (
                  <HideoutPage
                    config={config}
                    onOpenMarketItem={handleOpenMarketItem}
                    onShowToast={showToast}
                  />
                )}
              </Suspense>
            </ErrorBoundary>
          </main>

          <StatusFooter catalogTotal={catalogTotal} version={version} />
        </div>
      </div>

      <ApiSettingsModal
        open={apiModalOpen}
        config={config}
        onClose={() => setApiModalOpen(false)}
        onSaved={(saved) => {
          setConfig(saved);
          showToast("Настройки API сохранены");
        }}
      />

      <UpdaterModal
        open={updaterOpen}
        currentVersion={version}
        onClose={() => setUpdaterOpen(false)}
        onUpdateFound={setHasUpdate}
      />

      <ThemeSettingsModal
        open={themeModalOpen}
        theme={theme}
        onChange={handleThemeChange}
        onClose={() => setThemeModalOpen(false)}
      />

      {toast && <div className="toast-banner">{toast}</div>}
    </div>
  );
}

export default App;
