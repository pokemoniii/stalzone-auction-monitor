import React, { useCallback, useEffect, useMemo, useState } from "react";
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
  applyThemeToDocument,
  loadStoredTheme,
  normalizeTheme,
  saveStoredTheme,
  type StoredTheme,
} from "./theme";
import { BuildsPage } from "./pages/BuildsPage";
import { BuyoutPage } from "./pages/BuyoutPage";
import { HideoutPage } from "./pages/HideoutPage";
import { LootPage } from "./pages/LootPage";
import { MarketPage } from "./pages/MarketPage";
import { MonitorPage } from "./pages/MonitorPage";
import { PlayerPage } from "./pages/PlayerPage";
import type {
  CategoryNodeDto,
  DealResult,
  MonitorConfig,
  ScanMetrics,
  TabId,
} from "./types";

const DEFAULT_CONFIG: MonitorConfig = {
  mode: "demo",
  region: "ru",
  speed: "auto_max",
  commission_pct: 5.0,
  min_profit_pct: 8.0,
  min_profit_total: 0.0,
  cycle_delay_sec: 1,
  sound_enabled: true,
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

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("monitor");
  const [config, setConfig] = useState<MonitorConfig>(DEFAULT_CONFIG);
  const [version, setVersion] = useState("2.4.1");
  const [categoryTree, setCategoryTree] = useState<CategoryNodeDto[]>([]);
  const [catalogTotal, setCatalogTotal] = useState<number>(0);

  const [deals, setDeals] = useState<DealResult[]>([]);
  const [metrics, setMetrics] = useState<ScanMetrics | null>(null);
  const [isRunning, setIsRunning] = useState(false);
  const [rps, setRps] = useState(0);
  const [statusText, setStatusText] = useState("Готов к работе");

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [apiModalOpen, setApiModalOpen] = useState(false);
  const [themeModalOpen, setThemeModalOpen] = useState(false);
  const [theme, setTheme] = useState<StoredTheme>(() => loadStoredTheme());
  const [updaterOpen, setUpdaterOpen] = useState(false);
  const [hasUpdate, setHasUpdate] = useState(false);
  const [marketItemId, setMarketItemId] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  useEffect(() => {
    applyThemeToDocument(theme);
    saveStoredTheme(theme);
  }, [theme]);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => {
      setToast((cur) => (cur === msg ? null : cur));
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
      setStatusText("Режим предпросмотра UI (без Tauri backend)");
      return;
    }

    let cancelled = false;

    getInitialState()
      .then((state) => {
        if (cancelled) return;
        setConfig(state.config);
        if (state.config && typeof state.config === "object" && state.config.ui_theme) {
          const loadedTheme = normalizeTheme(state.config.ui_theme);
          setTheme(loadedTheme);
        }
        setVersion(state.version || "2.4.1");
        setCategoryTree(state.category_tree || []);
        setCatalogTotal(state.catalog_summary?.total_items || 0);
        setIsRunning(Boolean(state.is_running));
        return getMonitorSnapshot();
      })
      .then((snap) => {
        if (cancelled || !snap) return;
        setDeals(snap.deals || []);
        setMetrics(snap.metrics || null);
        setIsRunning(Boolean(snap.is_running));
      })
      .catch((err) => {
        if (!cancelled) {
          setStatusText(`Ошибка инициализации: ${err instanceof Error ? err.message : String(err)}`);
        }
      });

    const unlisteners: (() => void)[] = [];

    const bind = async () => {
      const fns = await Promise.all([
        onMonitorDeals((e) => {
          setDeals(e.deals || []);
          if (e.new_count > 0) {
            setStatusText(`Найдено новых сделок: ${e.new_count}`);
          }
        }),
        onMonitorProgress((e) => {
          setMetrics(e.metrics || null);
          setRps(e.rps || 0);
          setIsRunning(true);
        }),
        onMonitorStatus((e) => {
          if (e.message) setStatusText(e.message);
        }),
        onMonitorError((e) => {
          if (e.message) {
            setStatusText(`Ошибка: ${e.message}`);
            showToast(`Ошибка: ${e.message}`);
          }
        }),
        onMonitorStopped(() => {
          setIsRunning(false);
          setStatusText("Сканирование остановлено");
        }),
        onMonitorCatalogUpdated(() => {
          getCategoryTree()
            .then(setCategoryTree)
            .catch(() => {});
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
      unlisteners.forEach((u) => u());
    };
  }, [showToast]);

  const handleConfigChange = useCallback((next: MonitorConfig) => {
    setConfig(next);
    if (isTauriEnv()) {
      saveConfig(next).catch((err) => {
        setStatusText(`Не удалось сохранить настройки: ${String(err)}`);
      });
    }
  }, []);

  const handleToggleSnow = useCallback(() => {
    handleConfigChange({ ...config, snow_enabled: !config.snow_enabled });
  }, [config, handleConfigChange]);

  const handleThemeChange = useCallback(
    (nextTheme: StoredTheme) => {
      const normalized = normalizeTheme(nextTheme);
      setTheme(normalized);
      applyThemeToDocument(normalized);
      saveStoredTheme(normalized);
      handleConfigChange({ ...config, ui_theme: normalized });
    },
    [config, handleConfigChange]
  );

  const handleStart = useCallback(async () => {
    try {
      await startMonitor();
      setIsRunning(true);
      setStatusText("Сканирование запущено");
    } catch (err) {
      showToast(`Ошибка запуска: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, [showToast]);

  const handleStop = useCallback(async () => {
    try {
      await stopMonitor();
      setIsRunning(false);
      setStatusText("Остановка сканера...");
    } catch (err) {
      showToast(`Ошибка остановки: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, [showToast]);

  const handleOpenMarketItem = useCallback((itemId: string) => {
    setMarketItemId(itemId);
    setActiveTab("market");
  }, []);

  const activeTabDef = NAV_TABS.find((t) => t.id === activeTab) || NAV_TABS[0];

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

  return (
    <div className="app-layout">
      <SnowfallOverlay enabled={Boolean(config.snow_enabled)} />

      <NavRail
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        snowEnabled={Boolean(config.snow_enabled)}
        onToggleSnow={handleToggleSnow}
        onOpenTheme={() => setThemeModalOpen(true)}
        onOpenUpdater={() => setUpdaterOpen(true)}
        hasUpdate={hasUpdate}
        version={version}
      />

      <div className="app-main-frame" style={{ padding: "6px 10px 10px 0", gap: 6 }}>
        <HeaderBar
          title={activeTabDef.label}
          subtitle={activeTabDef.subtitle}
          mode={config.mode}
          region={config.region}
          isRunning={isRunning}
          showMonitorToggle={true}
          onToggleMonitor={isRunning ? handleStop : handleStart}
          kpis={headerKpis}
          onOpenApiSettings={() => setApiModalOpen(true)}
          drawerOpen={drawerOpen}
          showDrawerToggle={activeTab === "monitor"}
          onToggleDrawer={() => setDrawerOpen((v) => !v)}
          drawerTitle="📂 Категории"
        />

        <div className="app-canvas">
          <main className="app-page-container">
            <ErrorBoundary
              resetKey={activeTab}
              fallbackTitle={`Ошибка на вкладке «${activeTabDef.label}»`}
            >
              {activeTab === "monitor" && (
                <MonitorPage
                  config={config}
                  onConfigChange={handleConfigChange}
                  categoryTree={categoryTree}
                  deals={deals}
                  metrics={metrics}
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
            </ErrorBoundary>
          </main>

          <footer className="status-footer">
            <span>{statusText}</span>
            <span className="mono">
              {catalogTotal > 0 ? `Каталог: ${catalogTotal} • ` : ""}v{version}
            </span>
          </footer>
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
