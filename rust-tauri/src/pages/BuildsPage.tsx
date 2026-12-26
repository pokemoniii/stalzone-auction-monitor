import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Coins,
  CopyPlus,
  Database,
  Edit3,
  GitCompare,
  Info,
  Plus,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  calculateBuild,
  fetchBuildPrices,
  fmtRub,
  getBuildsState,
  onBuildsCatalogProgress,
  saveBuilds,
  searchBuildItems,
  syncBuildCatalog,
} from "../api";
import { ItemIcon } from "../components/ItemIcon";
import type {
  ArtifactSlot,
  BuildCalcResponse,
  BuildConfig,
  BuildPricesResponse,
  BuildsCatalogProgressEvent,
  BuildStatsResult,
  ExtraStatBonus,
  MonitorConfig,
} from "../types";

export interface BuildsPageProps {
  config: MonitorConfig;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
}

interface BuildSearchItem {
  id: string;
  name_ru: string;
  subtitle?: string;
  color?: string;
}

const QUALITY_META: {
  value: number;
  label: string;
  short: string;
  color: string;
  minPct: number;
  maxPct: number;
  btnBg: string;
  btnBorder: string;
}[] = [
  { value: 0, label: "Обычный", short: "Обычн.", color: "#9ca3af", minPct: 85, maxPct: 100, btnBg: "#374151", btnBorder: "#6b7280" },
  { value: 1, label: "Необычный", short: "Необ.", color: "#4ade80", minPct: 100, maxPct: 115, btnBg: "#166534", btnBorder: "#22c55e" },
  { value: 2, label: "Особый", short: "Особый", color: "#5b9bff", minPct: 115, maxPct: 130, btnBg: "#1e3a8a", btnBorder: "#5b9bff" },
  { value: 3, label: "Редкий", short: "Редк.", color: "#c084fc", minPct: 130, maxPct: 145, btnBg: "#6b21a8", btnBorder: "#a855f7" },
  { value: 4, label: "Исключительный", short: "Искл.", color: "#f87171", minPct: 145, maxPct: 160, btnBg: "#991b1b", btnBorder: "#ef4444" },
  { value: 5, label: "Легендарный", short: "Лег.", color: "#facc15", minPct: 160, maxPct: 175, btnBg: "#854d0e", btnBorder: "#eab308" },
];

const EXTRA_STAT_OPTIONS: { key: string; label: string; unit: string }[] = [
  { key: "health_bonus", label: "Живучесть", unit: "%" },
  { key: "bullet_dmg_factor", label: "Пулестойкость", unit: "" },
  { key: "regeneration_bonus", label: "Регенерация здоровья", unit: "%" },
  { key: "heal_efficiency", label: "Эффективность лечения", unit: "%" },
  { key: "stopping_protection", label: "Стойкость", unit: "%" },
  { key: "speed_modifier", label: "Скорость передвижения", unit: "%" },
  { key: "sprint_speed_modifier", label: "Скорость бега", unit: "%" },
  { key: "stamina_bonus", label: "Выносливость", unit: "%" },
  { key: "stamina_regeneration_bonus", label: "Восст. выносливости", unit: "%" },
  { key: "max_weight_bonus", label: "Переносимый вес", unit: " кг" },
  { key: "bleeding_protection", label: "Защита от кровотечения", unit: "%" },
  { key: "bleeding_accumulation", label: "Кровотечение", unit: "" },
  { key: "tear_dmg_factor", label: "Защита от разрыва", unit: "" },
  { key: "explosion_dmg_factor", label: "Защита от взрыва", unit: "" },
  { key: "electra_dmg_factor", label: "Электрозащита", unit: "" },
  { key: "radiation_protection", label: "Защита от радиации", unit: "" },
  { key: "biological_protection", label: "Защита от биозаражения", unit: "" },
  { key: "thermal_protection", label: "Защита от температуры", unit: "" },
  { key: "psycho_protection", label: "Защита от пси-излучения", unit: "" },
  { key: "radiation_accumulation", label: "Радиация", unit: "" },
  { key: "biological_accumulation", label: "Биозаражение", unit: "" },
  { key: "thermal_accumulation", label: "Температура", unit: "" },
  { key: "psycho_accumulation", label: "Пси-излучение", unit: "" },
];

const STAT_LABELS: Record<string, { label: string; unit: string; higherBetter: boolean }> = {
  ehp: { label: "Приведённое ХП (EHP)", unit: "", higherBetter: true },
  vitality_pct: { label: "Живучесть", unit: "%", higherBetter: true },
  bullet_res: { label: "Пулестойкость", unit: "", higherBetter: true },
  heal_per_sec: { label: "Лечение / сек", unit: "/с", higherBetter: true },
  stopping_protection: { label: "Стойкость", unit: "%", higherBetter: true },
  move_speed: { label: "Скорость", unit: "%", higherBetter: true },
  total_weight: { label: "Вес", unit: " кг", higherBetter: false },
  health_bonus: { label: "Живучесть", unit: "%", higherBetter: true },
  bullet_dmg_factor: { label: "Пулестойкость", unit: "", higherBetter: true },
  regeneration_bonus: { label: "Регенерация здоровья", unit: "%", higherBetter: true },
  heal_efficiency: { label: "Эффективность лечения", unit: "%", higherBetter: true },
  periodic_healing: { label: "Период. лечение", unit: "%", higherBetter: true },
  bleeding_protection: { label: "Защита от кровотечения", unit: "%", higherBetter: true },
  tear_dmg_factor: { label: "Защита от разрыва", unit: "", higherBetter: true },
  explosion_dmg_factor: { label: "Защита от взрыва", unit: "", higherBetter: true },
  speed_modifier: { label: "Скорость передвижения", unit: "%", higherBetter: true },
  sprint_speed_modifier: { label: "Скорость бега", unit: "%", higherBetter: true },
  stamina_bonus: { label: "Выносливость", unit: "%", higherBetter: true },
  stamina_regeneration_bonus: { label: "Восст. выносливости", unit: "%", higherBetter: true },
  max_weight_bonus: { label: "Переносимый вес", unit: " кг", higherBetter: true },
  radiation_protection: { label: "Защита от радиации", unit: "", higherBetter: true },
  biological_protection: { label: "Защита от биозаражения", unit: "", higherBetter: true },
  thermal_protection: { label: "Защита от температуры", unit: "", higherBetter: true },
  psycho_protection: { label: "Защита от пси-излучения", unit: "", higherBetter: true },
  electra_dmg_factor: { label: "Электрозащита", unit: "", higherBetter: true },
  burn_dmg_factor: { label: "Защита от огня", unit: "", higherBetter: true },
  chemical_burn_dmg_factor: { label: "Химзащита", unit: "", higherBetter: true },
  radiation_accumulation: { label: "Радиация", unit: "", higherBetter: false },
  biological_accumulation: { label: "Биозаражение", unit: "", higherBetter: false },
  thermal_accumulation: { label: "Температура", unit: "", higherBetter: false },
  psycho_accumulation: { label: "Пси-излучение", unit: "", higherBetter: false },
  bleeding_accumulation: { label: "Кровотечение", unit: "", higherBetter: false },
  frost_accumulation: { label: "Холод", unit: "", higherBetter: false },
};

const INFECTION_META: { key: string; label: string; color: string; maxVal: number }[] = [
  { key: "radiation_accumulation", label: "Радиация", color: "#4ade80", maxVal: 5 },
  { key: "biological_accumulation", label: "Биозаражение", color: "#a3e635", maxVal: 5 },
  { key: "psycho_accumulation", label: "Пси-излучение", color: "#b392f0", maxVal: 5 },
  { key: "thermal_accumulation", label: "Температура", color: "#f97316", maxVal: 5 },
  { key: "frost_accumulation", label: "Холод", color: "#60a5fa", maxVal: 5 },
  { key: "bleeding_accumulation", label: "Кровотечение", color: "#f87171", maxVal: 5 },
];

function makeId(prefix = "build"): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}_${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
}

const ARTIFACT_AUTO_EXTRA_STATS: Record<string, [string, string, string]> = {
  rn1z: ["stamina_bonus", "bullet_dmg_factor", "stopping_protection"],
  wg53: ["bleeding_accumulation", "stamina_regeneration_bonus", "health_bonus"],
  zjzn: ["regeneration_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"],
  g34p: ["tear_dmg_factor", "explosion_dmg_factor", "bleeding_accumulation"],
  y5yw: ["health_bonus", "max_weight_bonus", "heal_efficiency"],
  kqgy: ["health_bonus", "speed_modifier", "stamina_regeneration_bonus"],
  kqr0: ["speed_modifier", "regeneration_bonus", "stopping_protection"],
  y5k0: ["speed_modifier", "sprint_speed_modifier", "electra_dmg_factor"],
  "5rwq": ["health_bonus", "regeneration_bonus", "heal_efficiency"],
  y5w3: ["bullet_dmg_factor", "explosion_dmg_factor", "stopping_protection"],
  "4lml": ["health_bonus", "speed_modifier", "sprint_speed_modifier"],
  w4jo: ["health_bonus", "stamina_regeneration_bonus", "bullet_dmg_factor"],
};

const DEFAULT_AUTO_EXTRA_STATS: [string, string, string] = [
  "health_bonus",
  "bullet_dmg_factor",
  "speed_modifier",
];

function extraStatDefaultValue(key: string): number {
  switch (key) {
    case "health_bonus": return 0.9;
    case "bullet_dmg_factor": return 5.0;
    case "regeneration_bonus": return 1.5;
    case "heal_efficiency": return 5.0;
    case "stopping_protection": return 2.5;
    case "speed_modifier": return 1.2;
    case "sprint_speed_modifier": return 1.2;
    case "stamina_bonus": return 6.0;
    case "stamina_regeneration_bonus": return 2.5;
    case "max_weight_bonus": return 8.0;
    case "bleeding_protection": return 15.0;
    case "bleeding_accumulation": return -20.0;
    case "tear_dmg_factor": return 5.0;
    case "explosion_dmg_factor": return 5.0;
    case "electra_dmg_factor": return 8.0;
    default: return 1.0;
  }
}

function unlockedExtraSlotsForUpgrade(upgrade: number): number {
  if (upgrade >= 15) return 3;
  if (upgrade >= 10) return 2;
  if (upgrade >= 5) return 1;
  return 0;
}

function autoPopulateExtraStatsForUpgrade(
  slot: ArtifactSlot,
  nextUpgrade: number
): ExtraStatBonus[] {
  const targetCount = unlockedExtraSlotsForUpgrade(nextUpgrade);
  const current = Array.isArray(slot.extra_stats) ? [...slot.extra_stats] : [];
  if (current.length >= targetCount) return current;

  const preferred =
    (slot.item_id && ARTIFACT_AUTO_EXTRA_STATS[slot.item_id.toLowerCase()]) ||
    DEFAULT_AUTO_EXTRA_STATS;
  const used = new Set(current.map((e) => e.stat_key));
  const pool = [...preferred, ...EXTRA_STAT_OPTIONS.map((o) => o.key)];

  for (const key of pool) {
    if (current.length >= targetCount) break;
    if (used.has(key)) continue;
    used.add(key);
    current.push({ stat_key: key, value: extraStatDefaultValue(key) });
  }
  return current;
}

function emptySlot(): ArtifactSlot {
  return { item_id: null, name: undefined, quality: 0, percent: 100, upgrade: 0, extra_stats: [] };
}

function createDefaultBuild(name = "Новая сборка"): BuildConfig {
  return {
    id: makeId("build"),
    name,
    container_id: null,
    container_name: undefined,
    armor_id: null,
    armor_name: undefined,
    armor_upgrade: 0,
    artifacts: [emptySlot(), emptySlot(), emptySlot(), emptySlot(), emptySlot(), emptySlot()],
    buff_ids: [],
    notes: "",
    updated_at: new Date().toISOString(),
  };
}

function fmtNum(val: number | null | undefined, digits = 2, signed = false): string {
  if (val == null || !Number.isFinite(val)) return "—";
  const rounded = Math.abs(val) < 1e-4 ? 0 : val;
  const fixed = rounded.toFixed(digits).replace(/\.?0+$/, "");
  if (signed && rounded > 0) return `+${fixed}`;
  return fixed;
}

function qualityForPct(pct: number): number {
  if (pct <= 100) return 0;
  if (pct <= 115) return 1;
  if (pct <= 130) return 2;
  if (pct <= 145) return 3;
  if (pct <= 160) return 4;
  return 5;
}

function normalizeSearchItems(raw: unknown): BuildSearchItem[] {
  const arr = Array.isArray(raw)
    ? raw
    : raw && typeof raw === "object" && Array.isArray((raw as { items?: unknown[] }).items)
      ? (raw as { items: unknown[] }).items
      : [];
  const out: BuildSearchItem[] = [];
  for (const entry of arr) {
    if (!entry || typeof entry !== "object") continue;
    const obj = entry as Record<string, unknown>;
    const id = typeof obj.id === "string" ? obj.id : typeof obj.item_id === "string" ? obj.item_id : "";
    const name =
      typeof obj.name_ru === "string"
        ? obj.name_ru
        : typeof obj.name === "string"
          ? obj.name
          : id;
    if (!id) continue;
    const subtitle =
      typeof obj.category_ru === "string"
        ? obj.category_ru
        : typeof obj.rank === "string"
          ? obj.rank
          : undefined;
    const color = typeof obj.color === "string" ? obj.color : undefined;
    out.push({ id, name_ru: name, subtitle, color });
  }
  return out;
}

type PickerTarget =
  | { kind: "container" }
  | { kind: "armor" }
  | { kind: "buff" }
  | { kind: "artifact"; slotIndex: number };

export const BuildsPage: React.FC<BuildsPageProps> = () => {
  const [builds, setBuilds] = useState<BuildConfig[]>([]);
  const [activeBuildId, setActiveBuildId] = useState<string>("");
  const [selectedSlotIdx, setSelectedSlotIdx] = useState<number>(0);
  const [catalogReady, setCatalogReady] = useState<boolean>(false);
  const [catalogCounts, setCatalogCounts] = useState<Record<string, number>>({});
  const [syncing, setSyncing] = useState<boolean>(false);
  const [syncProgress, setSyncProgress] = useState<BuildsCatalogProgressEvent | null>(null);
  const [calcResponse, setCalcResponse] = useState<BuildCalcResponse | null>(null);
  const [pricesResponse, setPricesResponse] = useState<BuildPricesResponse | null>(null);
  const [fetchingPrices, setFetchingPrices] = useState<boolean>(false);
  const [buffNames, setBuffNames] = useState<Record<string, string>>({});
  const [showGuide, setShowGuide] = useState<boolean>(true);

  // Rename dialog
  const [renameOpen, setRenameOpen] = useState<boolean>(false);
  const [renameDraft, setRenameDraft] = useState<string>("");

  // Compare modal (mirrors qt_builds.py BuildCompareDialog)
  const [compareOpen, setCompareOpen] = useState<boolean>(false);
  const [compareBuildId, setCompareBuildId] = useState<string>("");
  const [compareCalc, setCompareCalc] = useState<BuildCalcResponse | null>(null);

  // Picker modal
  const [pickerTarget, setPickerTarget] = useState<PickerTarget | null>(null);
  const [pickerQuery, setPickerQuery] = useState<string>("");
  const [pickerResults, setPickerResults] = useState<BuildSearchItem[]>([]);
  const [pickerLoading, setPickerLoading] = useState<boolean>(false);

  // Extra stat quick-add dropdown
  const [extraStatPick, setExtraStatPick] = useState<string>("");

  // Toast
  const [toast, setToast] = useState<{ text: string; isError: boolean } | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const calcTimerRef = useRef<number | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  const showNotice = useCallback((text: string, isError = false) => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    setToast({ text, isError });
    toastTimerRef.current = window.setTimeout(() => setToast(null), 3200);
  }, []);

  const activeBuild = useMemo(
    () => builds.find((b) => b.id === activeBuildId) ?? builds[0] ?? null,
    [builds, activeBuildId]
  );

  const compareBuild = useMemo(
    () => (compareBuildId ? builds.find((b) => b.id === compareBuildId) ?? null : null),
    [builds, compareBuildId]
  );

  const selectedSlot = activeBuild?.artifacts[selectedSlotIdx] ?? null;
  const selectedQMeta =
    QUALITY_META.find((q) => q.value === (selectedSlot?.quality ?? 0)) ?? QUALITY_META[0];

  // Load initial state
  useEffect(() => {
    let cancelled = false;
    getBuildsState()
      .then((state) => {
        if (cancelled) return;
        setCatalogReady(Boolean(state.catalog_ready));
        setCatalogCounts(state.counts ?? {});
        const loaded =
          Array.isArray(state.builds) && state.builds.length > 0
            ? state.builds
            : [createDefaultBuild("Основная сборка")];
        setBuilds(loaded);
        setActiveBuildId(loaded[0].id);
      })
      .catch((err) => {
        if (cancelled) return;
        const fallback = createDefaultBuild("Основная сборка");
        setBuilds([fallback]);
        setActiveBuildId(fallback.id);
        showNotice(`Не удалось загрузить сборки: ${String(err)}`, true);
      });
    return () => {
      cancelled = true;
    };
  }, [showNotice]);

  useEffect(() => {
    let cancelled = false;
    let unlisten: (() => void) | null = null;
    onBuildsCatalogProgress((payload) => {
      if (!cancelled) setSyncProgress(payload);
    })
      .then((fn) => {
        if (cancelled) fn();
        else unlisten = fn;
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      if (unlisten) unlisten();
    };
  }, []);

  useEffect(() => {
    return () => {
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      if (calcTimerRef.current) window.clearTimeout(calcTimerRef.current);
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    };
  }, []);

  const persistBuilds = useCallback(
    (next: BuildConfig[], immediate = false) => {
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      const exec = () => {
        saveBuilds(next).catch((err) => {
          showNotice(`Ошибка сохранения сборок: ${String(err)}`, true);
        });
      };
      if (immediate) exec();
      else saveTimerRef.current = window.setTimeout(exec, 420);
    },
    [showNotice]
  );

  const calcReqIdRef = useRef(0);
  const priceReqIdRef = useRef(0);
  const activeBuildIdRef = useRef(activeBuildId);
  activeBuildIdRef.current = activeBuildId;

  const runCalc = useCallback((b: BuildConfig | null, immediate = false) => {
    if (!b) {
      setCalcResponse(null);
      return;
    }
    if (calcTimerRef.current) window.clearTimeout(calcTimerRef.current);
    const reqId = ++calcReqIdRef.current;
    const exec = () => {
      calculateBuild(b, null)
        .then((res) => {
          if (reqId === calcReqIdRef.current) setCalcResponse(res);
        })
        .catch(() => {});
    };
    if (immediate) exec();
    else calcTimerRef.current = window.setTimeout(exec, 130);
  }, []);

  useEffect(() => {
    runCalc(activeBuild, true);
    setPricesResponse(null);
    if (activeBuild && selectedSlotIdx >= activeBuild.artifacts.length) {
      setSelectedSlotIdx(0);
    }
  }, [activeBuild?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Compare calculation when dialog open
  useEffect(() => {
    if (!compareOpen || !activeBuild || !compareBuild) {
      setCompareCalc(null);
      return;
    }
    let cancelled = false;
    calculateBuild(activeBuild, compareBuild)
      .then((res) => {
        if (!cancelled) setCompareCalc(res);
      })
      .catch(() => {
        if (!cancelled) setCompareCalc(null);
      });
    return () => {
      cancelled = true;
    };
  }, [compareOpen, activeBuild, compareBuild]);

  const updateActiveBuild = useCallback(
    (updater: (prev: BuildConfig) => BuildConfig, immediateCalc = false) => {
      if (!activeBuild) return;
      const updated = {
        ...updater(activeBuild),
        updated_at: new Date().toISOString(),
      };
      const next = builds.map((b) => (b.id === activeBuild.id ? updated : b));
      setBuilds(next);
      persistBuilds(next);
      runCalc(updated, immediateCalc);
    },
    [activeBuild, builds, persistBuilds, runCalc]
  );

  // Sync catalog
  const handleSyncCatalog = async () => {
    setSyncing(true);
    setSyncProgress({ done: 0, total: 100 });
    try {
      const state = await syncBuildCatalog(true);
      setCatalogReady(Boolean(state.catalog_ready));
      setCatalogCounts(state.counts ?? {});
      showNotice("Каталог сборок синхронизирован");
    } catch (err) {
      showNotice(`Ошибка синхронизации каталога: ${String(err)}`, true);
    } finally {
      setSyncing(false);
      setSyncProgress(null);
    }
  };

  // Fetch prices (guarded against switching builds mid-fetch)
  const handleFetchPrices = async () => {
    if (!activeBuild) return;
    const targetBuildId = activeBuild.id;
    const reqId = ++priceReqIdRef.current;
    setFetchingPrices(true);
    try {
      const res = await fetchBuildPrices(activeBuild);
      if (reqId !== priceReqIdRef.current || activeBuildIdRef.current !== targetBuildId) {
        return;
      }
      setPricesResponse(res);
      showNotice("Стоимость сборки обновлена");
    } catch (err) {
      if (reqId === priceReqIdRef.current) {
        showNotice(`Ошибка оценки стоимости: ${String(err)}`, true);
      }
    } finally {
      if (reqId === priceReqIdRef.current) setFetchingPrices(false);
    }
  };

  // Build CRUD
  const handleCreateBuild = () => {
    if (builds.length >= 20) {
      showNotice("Достигнут лимит (20 сборок)", true);
      return;
    }
    const nextBuild = createDefaultBuild(`Сборка #${builds.length + 1}`);
    const next = [...builds, nextBuild];
    setBuilds(next);
    setActiveBuildId(nextBuild.id);
    setSelectedSlotIdx(0);
    persistBuilds(next, true);
    showNotice(`Создана сборка «${nextBuild.name}»`);
  };

  const handleDuplicateBuild = () => {
    if (!activeBuild) return;
    const copy: BuildConfig = {
      ...activeBuild,
      id: makeId("build"),
      name: `${activeBuild.name} (копия)`,
      artifacts: activeBuild.artifacts.map((s) => ({
        ...s,
        extra_stats: s.extra_stats.map((es) => ({ ...es })),
      })),
      buff_ids: [...activeBuild.buff_ids],
      updated_at: new Date().toISOString(),
    };
    const next = [...builds, copy];
    setBuilds(next);
    setActiveBuildId(copy.id);
    persistBuilds(next, true);
    showNotice(`Создана копия «${copy.name}»`);
  };

  const handleDeleteBuild = () => {
    if (!activeBuild) return;
    if (builds.length <= 1) {
      const reset = { ...createDefaultBuild("Основная сборка"), id: activeBuild.id };
      setBuilds([reset]);
      persistBuilds([reset], true);
      showNotice("Сборка очищена");
      return;
    }
    const next = builds.filter((b) => b.id !== activeBuild.id);
    setBuilds(next);
    setActiveBuildId(next[0].id);
    if (compareBuildId === activeBuild.id) setCompareBuildId("");
    persistBuilds(next, true);
    showNotice(`Удалена сборка «${activeBuild.name}»`);
  };

  const handleClearBuild = () => {
    if (!activeBuild) return;
    updateActiveBuild(
      (prev) => ({
        ...prev,
        container_id: null,
        container_name: undefined,
        armor_id: null,
        armor_name: undefined,
        armor_upgrade: 0,
        artifacts: prev.artifacts.map(() => emptySlot()),
        buff_ids: [],
      }),
      true
    );
    showNotice("Сборка очищена");
  };

  const commitRename = () => {
    const trimmed = renameDraft.trim();
    if (!activeBuild || !trimmed) {
      setRenameOpen(false);
      return;
    }
    const next = builds.map((b) =>
      b.id === activeBuild.id ? { ...b, name: trimmed, updated_at: new Date().toISOString() } : b
    );
    setBuilds(next);
    persistBuilds(next, true);
    setRenameOpen(false);
  };

  // Search inside item picker modal
  useEffect(() => {
    if (!pickerTarget) return;
    let cancelled = false;
    setPickerLoading(true);
    const t = window.setTimeout(() => {
      searchBuildItems(pickerTarget.kind, pickerQuery.trim())
        .then((res) => {
          if (!cancelled) setPickerResults(normalizeSearchItems(res));
        })
        .catch(() => {
          if (!cancelled) setPickerResults([]);
        })
        .finally(() => {
          if (!cancelled) setPickerLoading(false);
        });
    }, 140);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [pickerTarget, pickerQuery]);

  const handleSelectPickedItem = (item: BuildSearchItem) => {
    if (!pickerTarget) return;
    if (pickerTarget.kind === "container") {
      updateActiveBuild(
        (prev) => ({ ...prev, container_id: item.id, container_name: item.name_ru }),
        true
      );
    } else if (pickerTarget.kind === "armor") {
      updateActiveBuild(
        (prev) => ({ ...prev, armor_id: item.id, armor_name: item.name_ru }),
        true
      );
    } else if (pickerTarget.kind === "buff") {
      setBuffNames((prev) => ({ ...prev, [item.id]: item.name_ru }));
      updateActiveBuild(
        (prev) =>
          prev.buff_ids.includes(item.id)
            ? prev
            : { ...prev, buff_ids: [...prev.buff_ids, item.id] },
        true
      );
    } else if (pickerTarget.kind === "artifact") {
      const idx = pickerTarget.slotIndex;
      updateActiveBuild((prev) => {
        const artifacts = prev.artifacts.map((slot, i) => {
          if (i !== idx) return slot;
          const nextSlot: ArtifactSlot = { ...slot, item_id: item.id, name: item.name_ru };
          return {
            ...nextSlot,
            extra_stats: autoPopulateExtraStatsForUpgrade(nextSlot, nextSlot.upgrade),
          };
        });
        return { ...prev, artifacts };
      }, true);
      setSelectedSlotIdx(idx);
    }
    setPickerTarget(null);
    setPickerQuery("");
  };

  // Slot mutations
  const updateArtifactSlot = (idx: number, patch: Partial<ArtifactSlot>) => {
    updateActiveBuild((prev) => ({
      ...prev,
      artifacts: prev.artifacts.map((slot, i) => {
        if (i !== idx) return slot;
        const merged: ArtifactSlot = { ...slot, ...patch };
        if (typeof patch.upgrade === "number" && patch.extra_stats === undefined) {
          if (patch.upgrade > slot.upgrade) {
            merged.extra_stats = autoPopulateExtraStatsForUpgrade(merged, patch.upgrade);
          } else if (patch.upgrade < slot.upgrade) {
            const maxSlots = unlockedExtraSlotsForUpgrade(patch.upgrade);
            if (merged.extra_stats.length > maxSlots) {
              merged.extra_stats = merged.extra_stats.slice(0, maxSlots);
            }
          }
        }
        return merged;
      }),
    }));
  };

  const clearArtifactSlot = (idx: number) => {
    updateActiveBuild(
      (prev) => ({
        ...prev,
        artifacts: prev.artifacts.map((slot, i) => (i === idx ? emptySlot() : slot)),
      }),
      true
    );
  };

  const addExtraStat = (slotIdx: number, statKey: string) => {
    const slot = activeBuild?.artifacts[slotIdx];
    if (!slot || !statKey || slot.extra_stats.length >= 3) return;
    const bonus: ExtraStatBonus = { stat_key: statKey, value: 0 };
    updateArtifactSlot(slotIdx, { extra_stats: [...slot.extra_stats, bonus] });
    setExtraStatPick("");
  };

  const updateExtraStat = (slotIdx: number, esIdx: number, patch: Partial<ExtraStatBonus>) => {
    const slot = activeBuild?.artifacts[slotIdx];
    if (!slot) return;
    updateArtifactSlot(slotIdx, {
      extra_stats: slot.extra_stats.map((es, i) => (i === esIdx ? { ...es, ...patch } : es)),
    });
  };

  const removeExtraStat = (slotIdx: number, esIdx: number) => {
    const slot = activeBuild?.artifacts[slotIdx];
    if (!slot) return;
    updateArtifactSlot(slotIdx, {
      extra_stats: slot.extra_stats.filter((_, i) => i !== esIdx),
    });
  };

  const stats: BuildStatsResult | null = calcResponse?.stats ?? null;

  const slotPriceMap = useMemo(() => {
    const m = new Map<number, { min_buyout: number | null; lots_count: number; name?: string }>();
    if (pricesResponse?.slots) {
      for (const s of pricesResponse.slots) {
        m.set(s.slot_index, {
          min_buyout: s.min_buyout,
          lots_count: s.lots_count,
          name: s.name,
        });
      }
    }
    return m;
  }, [pricesResponse]);

  const activeDebuffTotal = useMemo(() => {
    if (!stats?.active_debuffs) return 0;
    return Object.values(stats.active_debuffs).reduce((acc, v) => acc + (v > 0.05 ? v : 0), 0);
  }, [stats]);

  const totalCatalogItems = Object.values(catalogCounts).reduce((a, b) => a + b, 0);
  const syncPct =
    syncProgress && syncProgress.total > 0
      ? Math.min(100, Math.round((syncProgress.done / syncProgress.total) * 100))
      : 0;

  const pickerTitle = pickerTarget
    ? pickerTarget.kind === "container"
      ? "Выбрать контейнер / рюкзак"
      : pickerTarget.kind === "armor"
        ? "Выбрать бронекостюм"
        : pickerTarget.kind === "buff"
          ? "Выбрать усиление"
          : `Выбрать артефакт (Ячейка #${pickerTarget.slotIndex + 1})`
    : "";

  const openCompare = () => {
    const other = builds.find((b) => b.id !== activeBuild?.id);
    if (!compareBuildId && other) setCompareBuildId(other.id);
    setCompareOpen(true);
  };

  return (
    <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      {/* 1. Top Build Management Bar (mirrors qt_builds.py top_bar) */}
      <div
        style={{
          padding: "8px 14px",
          backgroundColor: "var(--bg-surface)",
          borderBottom: "1px solid var(--border-subtle)",
          display: "flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
          flexShrink: 0,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          {builds.map((b) => {
            const isActive = b.id === activeBuild?.id;
            return (
              <button
                key={b.id}
                type="button"
                className={`btn btn-sm ${isActive ? "btn-primary" : ""}`}
                style={{ borderRadius: 8, padding: "5px 11px", fontWeight: isActive ? 700 : 600 }}
                onClick={() => setActiveBuildId(b.id)}
              >
                {b.name}
              </button>
            );
          })}
        </div>

        <button type="button" className="btn btn-sm" onClick={handleCreateBuild}>
          <Plus size={13} />
          Новая
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={handleDuplicateBuild}>
          <CopyPlus size={13} />
          Копия
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          title="Переименовать текущую сборку"
          onClick={() => {
            if (!activeBuild) return;
            setRenameDraft(activeBuild.name);
            setRenameOpen(true);
          }}
        >
          <Edit3 size={13} />
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          style={{ color: "var(--red-soft)" }}
          title="Удалить текущую сборку"
          onClick={handleDeleteBuild}
        >
          <X size={14} />
        </button>

        <div style={{ flex: 1 }} />
        <div style={{ width: 1, height: 22, backgroundColor: "var(--border)" }} />

        <button
          type="button"
          className="btn btn-sm"
          disabled={syncing}
          onClick={handleSyncCatalog}
          title={catalogReady ? `В каталоге: ${totalCatalogItems} предм.` : "Загрузить каталог сборок"}
        >
          <Database size={12} />
          {syncing
            ? `Каталог ${syncPct}%`
            : catalogReady
              ? `Каталог (${totalCatalogItems})`
              : "Синхр. каталог"}
        </button>

        <span className="pill pill-amber tabular" style={{ padding: "4px 10px", fontSize: 12 }}>
          Цена сборки: {pricesResponse ? `${fmtRub(pricesResponse.total_cost)} ₽` : "—"}
        </span>

        <button
          type="button"
          className="btn btn-primary btn-sm"
          style={{ padding: "5px 12px" }}
          disabled={fetchingPrices || !activeBuild}
          onClick={handleFetchPrices}
        >
          <Coins size={13} />
          {fetchingPrices ? "Загрузка..." : "Обновить цены"}
        </button>

        <button type="button" className="btn btn-sm" onClick={openCompare}>
          <GitCompare size={13} />
          Сравнить
        </button>

        <button type="button" className="btn btn-ghost btn-sm" onClick={handleClearBuild}>
          <Trash2 size={13} />
          Очистить
        </button>
      </div>

      {/* Main Body */}
      <div
        style={{
          flex: 1,
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          padding: "10px 14px 12px",
          gap: 10,
          overflow: "hidden",
        }}
      >
        {/* Beginner-friendly dismissible step banner */}
        {showGuide && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
              padding: "7px 12px",
              borderRadius: "var(--radius-md)",
              backgroundColor: "var(--blue-bg)",
              border: "1px solid var(--blue-border)",
              fontSize: 12,
              color: "var(--text-secondary)",
              flexShrink: 0,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Info size={14} className="text-blue" style={{ flexShrink: 0 }} />
              <span>
                <strong style={{ color: "var(--blue-soft)" }}>Конструктор сборок STALCRAFT: </strong>
                1) Слева выберите контейнер и броню → 2) Нажмите на ячейку, чтобы добавить артефакт → 3) Настройте заточку/качество по центру и нажмите «Обновить цены».
              </span>
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ padding: 2 }}
              onClick={() => setShowGuide(false)}
            >
              <X size={13} />
            </button>
          </div>
        )}

        {/* 3-Column Splitter Layout (mirrors qt_builds.py 3:4:3) */}
        <div
          style={{
            flex: 1,
            minHeight: 0,
            display: "grid",
            gridTemplateColumns: "minmax(255px, 3fr) minmax(320px, 4fr) minmax(265px, 3fr)",
            gap: 12,
            overflow: "hidden",
          }}
        >
          {/* LEFT COLUMN: Ячейки контейнера + Контейнер + Бронекостюм */}
          <div style={{ overflowY: "auto", display: "flex", flexDirection: "column", gap: 10, paddingRight: 2 }}>
            {/* Container Slots Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700 }}>Ячейки контейнера</div>
                <div className="form-hint">Нажмите на ячейку, чтобы добавить или настроить артефакт</div>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {activeBuild?.artifacts.map((slot, idx) => {
                  const isSel = idx === selectedSlotIdx;
                  const qMeta = QUALITY_META.find((q) => q.value === slot.quality) ?? QUALITY_META[0];
                  const price = slotPriceMap.get(idx);
                  return (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => setSelectedSlotIdx(idx)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 9,
                        padding: "7px 9px",
                        borderRadius: "var(--radius-md)",
                        border: `1px solid ${isSel ? "var(--copper-border)" : slot.item_id ? `${qMeta.color}55` : "var(--border)"}`,
                        backgroundColor: isSel ? "var(--copper-bg)" : "var(--bg-input)",
                        color: "var(--text-primary)",
                        cursor: "pointer",
                        textAlign: "left",
                        transition: "all var(--ease-fast)",
                      }}
                    >
                      <ItemIcon
                        itemId={slot.item_id}
                        size={34}
                        rarityColor={slot.item_id ? qMeta.color : undefined}
                      />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div
                          style={{
                            fontSize: 12.5,
                            fontWeight: 700,
                            color: slot.item_id ? qMeta.color : "var(--text-muted)",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {slot.name || slot.item_id || `Ячейка #${idx + 1} — пусто`}
                        </div>
                        <div className="muted" style={{ fontSize: 10.5, marginTop: 1 }}>
                          {slot.item_id
                            ? `${qMeta.short} · ${(Number.isFinite(slot.percent) ? slot.percent : 100).toFixed(0)}% · +${slot.upgrade}${
                                price?.min_buyout != null ? ` · ${fmtRub(price.min_buyout)} ₽` : ""
                              }`
                            : "Нажмите, чтобы выбрать артефакт"}
                        </div>
                      </div>
                      {slot.item_id && (
                        <span
                          role="button"
                          title="Очистить ячейку"
                          onClick={(e) => {
                            e.stopPropagation();
                            clearArtifactSlot(idx);
                          }}
                          style={{ padding: 4, color: "var(--text-muted)" }}
                        >
                          <X size={13} />
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Container Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ fontSize: 13.5, fontWeight: 700 }}>Контейнер / рюкзак</div>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <ItemIcon itemId={activeBuild?.container_id} size={46} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div
                    style={{
                      fontSize: 12.5,
                      fontWeight: 700,
                      color: activeBuild?.container_id ? "var(--amber-soft)" : "var(--text-primary)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {activeBuild?.container_name || activeBuild?.container_id || "Контейнер не выбран"}
                  </div>
                  <div className="form-hint" style={{ marginTop: 2 }}>
                    По умолчанию: 6 ячеек, 100% эфф.
                  </div>
                  <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ flex: 1 }}
                      onClick={() => {
                        setPickerQuery("");
                        setPickerTarget({ kind: "container" });
                      }}
                    >
                      Выбрать контейнер / рюкзак
                    </button>
                    {activeBuild?.container_id && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon btn-sm"
                        onClick={() =>
                          updateActiveBuild(
                            (prev) => ({ ...prev, container_id: null, container_name: undefined }),
                            true
                          )
                        }
                      >
                        <X size={13} />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>

            {/* Armor Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ fontSize: 13.5, fontWeight: 700 }}>Бронекостюм</div>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <ItemIcon itemId={activeBuild?.armor_id} size={46} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div
                    style={{
                      fontSize: 12.5,
                      fontWeight: 700,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {activeBuild?.armor_name || activeBuild?.armor_id || "Броня не выбрана"}
                  </div>
                  <div className="form-hint" style={{ marginTop: 2 }}>
                    Для расчёта EHP и скорости
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 6 }}>
                    <span className="form-hint">Заточка:</span>
                    <select
                      className="select select-sm"
                      style={{ width: 62 }}
                      value={activeBuild?.armor_upgrade ?? 0}
                      onChange={(e) =>
                        updateActiveBuild(
                          (prev) => ({ ...prev, armor_upgrade: Number(e.target.value) }),
                          true
                        )
                      }
                    >
                      {Array.from({ length: 16 }, (_, lvl) => (
                        <option key={lvl} value={lvl}>+{lvl}</option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ flex: 1 }}
                      onClick={() => {
                        setPickerQuery("");
                        setPickerTarget({ kind: "armor" });
                      }}
                    >
                      Выбрать
                    </button>
                    {activeBuild?.armor_id && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon btn-sm"
                        onClick={() =>
                          updateActiveBuild(
                            (prev) => ({ ...prev, armor_id: null, armor_name: undefined }),
                            true
                          )
                        }
                      >
                        <X size={13} />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* MIDDLE COLUMN: Настройка артефакта + Усиления */}
          <div style={{ overflowY: "auto", display: "flex", flexDirection: "column", gap: 10, paddingRight: 2 }}>
            {/* Artifact Properties Editor Card */}
            <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 12 }}>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700 }}>
                  Настройка артефакта (Ячейка #{selectedSlotIdx + 1})
                </div>
                <div className="form-hint">
                  Заточка, процент качества, редкость и доп. свойства выбранной ячейки
                </div>
              </div>

              {!selectedSlot?.item_id ? (
                <div
                  style={{
                    padding: "26px 18px",
                    borderRadius: "var(--radius-lg)",
                    border: "1px dashed var(--border-strong)",
                    backgroundColor: "var(--bg-input)",
                    display: "flex",
                    flexDirection: "column",
                    alignItems: "center",
                    textAlign: "center",
                    gap: 8,
                  }}
                >
                  <Sparkles size={26} className="text-copper" />
                  <div style={{ fontWeight: 700, fontSize: 14 }}>Ячейка пока пуста</div>
                  <div className="muted" style={{ fontSize: 12, maxWidth: 280 }}>
                    Нажмите кнопку ниже, чтобы вставить артефакт в выбранную ячейку, или кликните по любой ячейке слева.
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ marginTop: 4 }}
                    onClick={() => {
                      setPickerQuery("");
                      setPickerTarget({ kind: "artifact", slotIndex: selectedSlotIdx });
                    }}
                  >
                    <Plus size={14} />
                    Выбрать артефакт
                  </button>
                </div>
              ) : (
                <>
                  {/* Header row */}
                  <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    <ItemIcon
                      itemId={selectedSlot.item_id}
                      size={46}
                      rarityColor={selectedQMeta.color}
                    />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 14, fontWeight: 700, color: selectedQMeta.color }}>
                        {selectedSlot.name || selectedSlot.item_id}
                      </div>
                      <div style={{ fontSize: 11.5, color: "var(--amber-soft)", fontWeight: 600 }}>
                        Цена на аукционе:{" "}
                        {slotPriceMap.get(selectedSlotIdx)?.min_buyout != null
                          ? `${fmtRub(slotPriceMap.get(selectedSlotIdx)?.min_buyout)} ₽`
                          : "—"}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setPickerQuery("");
                        setPickerTarget({ kind: "artifact", slotIndex: selectedSlotIdx });
                      }}
                    >
                      Сменить
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-icon btn-sm"
                      title="Очистить ячейку"
                      onClick={() => clearArtifactSlot(selectedSlotIdx)}
                    >
                      <X size={14} />
                    </button>
                  </div>

                  {/* Уровень заточки + presets 0, 5, 10, 15 */}
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <span className="form-label">Уровень заточки</span>
                      <select
                        className="select select-sm"
                        style={{ width: 74 }}
                        value={selectedSlot.upgrade}
                        onChange={(e) =>
                          updateArtifactSlot(selectedSlotIdx, { upgrade: Number(e.target.value) })
                        }
                      >
                        {Array.from({ length: 16 }, (_, lvl) => (
                          <option key={lvl} value={lvl}>+{lvl}</option>
                        ))}
                      </select>
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6 }}>
                      {[0, 5, 10, 15].map((lv) => (
                        <button
                          key={lv}
                          type="button"
                          className={`btn btn-sm ${selectedSlot.upgrade === lv ? "btn-primary" : ""}`}
                          onClick={() => updateArtifactSlot(selectedSlotIdx, { upgrade: lv })}
                        >
                          +{lv}
                        </button>
                      ))}
                    </div>
                  </div>

                  {/* Качество (процент) + colored presets 100..175 */}
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <span className="form-label">Качество (процент)</span>
                      <input
                        type="number"
                        className="input input-sm tabular"
                        style={{ width: 82, textAlign: "right" }}
                        min={85}
                        max={175}
                        step={0.5}
                        value={selectedSlot.percent}
                        onChange={(e) => {
                          const p = Math.max(85, Math.min(175, Number(e.target.value) || 100));
                          updateArtifactSlot(selectedSlotIdx, {
                            percent: p,
                            quality: qualityForPct(p),
                          });
                        }}
                      />
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 5 }}>
                      {QUALITY_META.map((q) => (
                        <button
                          key={q.value}
                          type="button"
                          onClick={() =>
                            updateArtifactSlot(selectedSlotIdx, {
                              quality: q.value,
                              percent: q.maxPct,
                            })
                          }
                          style={{
                            padding: "5px 0",
                            borderRadius: 6,
                            backgroundColor: q.btnBg,
                            border: `1.5px solid ${
                              selectedSlot.percent === q.maxPct ? "#ffffff" : q.btnBorder
                            }`,
                            color: "#fff",
                            fontSize: 11,
                            fontWeight: 700,
                            cursor: "pointer",
                          }}
                          title={`${q.label} (${q.minPct}%–${q.maxPct}%)`}
                        >
                          {q.maxPct}%
                        </button>
                      ))}
                    </div>
                  </div>

                  {/* Редкость (colored square buttons) */}
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <span className="form-label">Редкость</span>
                      <span style={{ fontWeight: 700, fontSize: 12, color: selectedQMeta.color }}>
                        {selectedQMeta.label}
                      </span>
                    </div>
                    <div style={{ display: "flex", gap: 7 }}>
                      {QUALITY_META.map((q) => (
                        <button
                          key={q.value}
                          type="button"
                          onClick={() => {
                            const clamped = Math.max(
                              q.minPct,
                              Math.min(q.maxPct, selectedSlot.percent)
                            );
                            updateArtifactSlot(selectedSlotIdx, {
                              quality: q.value,
                              percent: clamped,
                            });
                          }}
                          title={`${q.label} (${q.minPct}%–${q.maxPct}%)`}
                          style={{
                            width: 28,
                            height: 28,
                            borderRadius: 7,
                            backgroundColor: q.color,
                            border:
                              selectedSlot.quality === q.value
                                ? "2px solid #ffffff"
                                : "2px solid var(--border)",
                            cursor: "pointer",
                          }}
                        />
                      ))}
                    </div>
                  </div>

                  {/* Дополнительные свойства (+5 / +10 / +15) */}
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <div style={{ fontSize: 12, fontWeight: 700 }}>
                        Дополнительные свойства ({selectedSlot.extra_stats.length}/3)
                      </div>
                      {selectedSlot.extra_stats.length < unlockedExtraSlotsForUpgrade(selectedSlot.upgrade) && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            updateArtifactSlot(selectedSlotIdx, {
                              extra_stats: autoPopulateExtraStatsForUpgrade(
                                selectedSlot,
                                selectedSlot.upgrade
                              ),
                            })
                          }
                        >
                          Заполнить авто
                        </button>
                      )}
                    </div>
                    <div className="form-hint">
                      Автоматически заполняются на +5, +10 и +15 — можно менять вручную
                    </div>

                    {selectedSlot.extra_stats.map((es, esIdx) => (
                      <div key={esIdx} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                        <select
                          className="select select-sm"
                          style={{ flex: 1 }}
                          value={es.stat_key}
                          onChange={(e) =>
                            updateExtraStat(selectedSlotIdx, esIdx, { stat_key: e.target.value })
                          }
                        >
                          {EXTRA_STAT_OPTIONS.map((opt) => (
                            <option key={opt.key} value={opt.key}>{opt.label}</option>
                          ))}
                        </select>
                        <input
                          type="number"
                          className="input input-sm tabular"
                          style={{ width: 72 }}
                          step={0.1}
                          value={es.value}
                          onChange={(e) =>
                            updateExtraStat(selectedSlotIdx, esIdx, {
                              value: Number(e.target.value) || 0,
                            })
                          }
                        />
                        <button
                          type="button"
                          className="btn btn-ghost btn-icon btn-sm"
                          style={{ color: "var(--red-soft)" }}
                          onClick={() => removeExtraStat(selectedSlotIdx, esIdx)}
                        >
                          <X size={12} />
                        </button>
                      </div>
                    ))}

                    {selectedSlot.extra_stats.length < 3 && (
                      <div style={{ display: "flex", gap: 6 }}>
                        <select
                          className="select select-sm"
                          style={{ flex: 1 }}
                          value={extraStatPick}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (val) addExtraStat(selectedSlotIdx, val);
                          }}
                        >
                          <option value="">+ Добавить доп. свойство...</option>
                          {EXTRA_STAT_OPTIONS.map((opt) => (
                            <option key={opt.key} value={opt.key}>{opt.label}</option>
                          ))}
                        </select>
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>

            {/* Buffs / Consumables Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <div>
                  <div style={{ fontSize: 13.5, fontWeight: 700 }}>Усиления</div>
                  <div className="form-hint">Временные бонусы от еды, напитков и медицины</div>
                </div>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => {
                      setPickerQuery("");
                      setPickerTarget({ kind: "buff" });
                    }}
                  >
                    + Выбрать
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={!activeBuild || activeBuild.buff_ids.length === 0}
                    onClick={() => updateActiveBuild((prev) => ({ ...prev, buff_ids: [] }), true)}
                  >
                    Сбросить
                  </button>
                </div>
              </div>

              {!activeBuild || activeBuild.buff_ids.length === 0 ? (
                <div className="muted" style={{ fontSize: 12 }}>
                  Нет активных усилений — нажмите «+ Выбрать», чтобы добавить баффы
                </div>
              ) : (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {activeBuild.buff_ids.map((id) => (
                    <span key={id} className="pill pill-amber" style={{ gap: 5 }}>
                      <ItemIcon itemId={id} size={16} />
                      <span>{buffNames[id] || id}</span>
                      <button
                        type="button"
                        onClick={() =>
                          updateActiveBuild(
                            (prev) => ({ ...prev, buff_ids: prev.buff_ids.filter((x) => x !== id) }),
                            true
                          )
                        }
                        style={{
                          border: "none",
                          background: "transparent",
                          color: "inherit",
                          cursor: "pointer",
                          padding: 0,
                          display: "inline-flex",
                        }}
                      >
                        <X size={11} />
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* RIGHT COLUMN: Стоимость сборки + Итог сборки */}
          <div style={{ overflowY: "auto", display: "flex", flexDirection: "column", gap: 10 }}>
            {/* Price Summary Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700 }}>Стоимость сборки</div>
                <div className="form-hint">Расчёт по минимальному выкупу артефактов на аукционе</div>
              </div>
              <div className="tabular" style={{ fontSize: 22, fontWeight: 800, color: "var(--amber-soft)" }}>
                {pricesResponse ? `${fmtRub(pricesResponse.total_cost)} ₽` : "—"}
              </div>
              {!pricesResponse ? (
                <div className="muted" style={{ fontSize: 11.5 }}>
                  Нажмите «Обновить цены», чтобы узнать актуальную стоимость артефактов.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  {pricesResponse.slots.map((s) => (
                    <div
                      key={s.slot_index}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        fontSize: 11.5,
                        padding: "3px 6px",
                        borderRadius: 5,
                        backgroundColor: "var(--bg-input)",
                      }}
                    >
                      <span className="secondary" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        #{s.slot_index + 1} {s.name || s.item_id || "Пусто"}
                      </span>
                      <span className="tabular" style={{ fontWeight: 700, color: s.min_buyout != null ? "var(--copper-soft)" : "var(--text-muted)" }}>
                        {s.min_buyout != null ? `${fmtRub(s.min_buyout)} ₽` : "—"}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Result Stats Card */}
            <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 10, flex: 1 }}>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700 }}>Итог сборки</div>
                <div className="form-hint">Все бонусы от контейнера, брони, артефактов и усилений</div>
              </div>

              {/* 3 Mini KPI Strip (mirrors qt_builds.py) */}
              <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 6 }}>
                <div
                  style={{
                    backgroundColor: "var(--bg-input)",
                    border: "1px solid var(--border)",
                    borderRadius: 8,
                    padding: "7px 9px",
                  }}
                >
                  <div style={{ fontSize: 9, fontWeight: 700, color: "var(--text-muted)" }}>ПРИВЕД. ХП</div>
                  <div className="tabular" style={{ fontSize: 14.5, fontWeight: 800, color: "var(--amber-soft)", marginTop: 2 }}>
                    {stats ? fmtNum(stats.ehp, 1) : "—"}
                  </div>
                </div>
                <div
                  style={{
                    backgroundColor: "var(--bg-input)",
                    border: "1px solid var(--border)",
                    borderRadius: 8,
                    padding: "7px 9px",
                  }}
                >
                  <div style={{ fontSize: 9, fontWeight: 700, color: "var(--text-muted)" }}>СКОРОСТЬ</div>
                  <div className="tabular" style={{ fontSize: 14.5, fontWeight: 800, color: "var(--green-soft)", marginTop: 2 }}>
                    {stats ? `${fmtNum(stats.move_speed, 1)}%` : "—"}
                  </div>
                </div>
                <div
                  style={{
                    backgroundColor: "var(--bg-input)",
                    border: "1px solid var(--border)",
                    borderRadius: 8,
                    padding: "7px 9px",
                  }}
                >
                  <div style={{ fontSize: 9, fontWeight: 700, color: "var(--text-muted)" }}>ЗАРАЖЕНИЯ</div>
                  <div
                    className="tabular"
                    style={{
                      fontSize: 13.5,
                      fontWeight: 800,
                      color: activeDebuffTotal > 0 ? "var(--red-soft)" : "var(--green-soft)",
                      marginTop: 2,
                    }}
                  >
                    {activeDebuffTotal > 0 ? `+${fmtNum(activeDebuffTotal, 2)}` : "ОК"}
                  </div>
                </div>
              </div>

              {/* Primary combat stats */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 5, fontSize: 11.5 }}>
                <div style={{ display: "flex", justifyContent: "space-between", padding: "4px 7px", borderRadius: 5, backgroundColor: "var(--bg-input)" }}>
                  <span className="secondary">Живучесть</span>
                  <span className="tabular" style={{ fontWeight: 700 }}>{stats ? `${fmtNum(stats.vitality_pct, 2)}%` : "—"}</span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", padding: "4px 7px", borderRadius: 5, backgroundColor: "var(--bg-input)" }}>
                  <span className="secondary">Пулестойкость</span>
                  <span className="tabular" style={{ fontWeight: 700 }}>{stats ? fmtNum(stats.bullet_res, 1) : "—"}</span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", padding: "4px 7px", borderRadius: 5, backgroundColor: "var(--bg-input)" }}>
                  <span className="secondary">Лечение/с</span>
                  <span className="tabular" style={{ fontWeight: 700 }}>{stats ? fmtNum(stats.heal_per_sec, 2) : "—"}</span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", padding: "4px 7px", borderRadius: 5, backgroundColor: "var(--bg-input)" }}>
                  <span className="secondary">Стойкость</span>
                  <span className="tabular" style={{ fontWeight: 700 }}>{stats ? `${fmtNum(stats.stopping_protection, 1)}%` : "—"}</span>
                </div>
              </div>

              {/* Infections Bars */}
              <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                {INFECTION_META.map((inf) => {
                  const val = stats?.active_debuffs?.[inf.key] ?? 0;
                  const pct = Math.min(100, Math.max(0, (Math.abs(val) / inf.maxVal) * 100));
                  const isDanger = val > 0.05;
                  return (
                    <div key={inf.key} style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
                        <span style={{ color: isDanger ? inf.color : "var(--text-muted)" }}>{inf.label}</span>
                        <span className="tabular" style={{ color: isDanger ? "var(--red-soft)" : "var(--text-muted)", fontWeight: 600 }}>
                          {fmtNum(val, 2, true)}
                        </span>
                      </div>
                      <div className="progress-track" style={{ height: 5 }}>
                        <div
                          className="progress-fill"
                          style={{ width: `${pct}%`, background: isDanger ? inf.color : "var(--border-strong)" }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* All aggregated stats */}
              {stats?.stats && Object.entries(stats.stats).some(([, v]) => Math.abs(v) > 1e-4) && (
                <div style={{ display: "flex", flexDirection: "column", gap: 4, borderTop: "1px solid var(--border-subtle)", paddingTop: 8 }}>
                  {Object.entries(stats.stats)
                    .filter(([, val]) => Math.abs(val) > 1e-4)
                    .map(([key, val]) => {
                      const meta = STAT_LABELS[key] ?? { label: key, unit: "", higherBetter: true };
                      return (
                        <div
                          key={key}
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            fontSize: 11.5,
                            padding: "2px 4px",
                          }}
                        >
                          <span className="secondary">{meta.label}</span>
                          <span className="tabular" style={{ fontWeight: 600 }}>
                            {fmtNum(val, 2, true)}{meta.unit}
                          </span>
                        </div>
                      );
                    })}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Compare Builds Modal (mirrors qt_builds.py BuildCompareDialog) */}
      {compareOpen && (
        <div className="modal-backdrop" onClick={() => setCompareOpen(false)}>
          <div className="modal-dialog modal-lg" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <GitCompare size={16} className="text-blue" />
                <span>Сравнение сборок</span>
              </div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setCompareOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                <div className="form-field">
                  <span className="form-label">Сборка A (текущая)</span>
                  <div className="input" style={{ fontWeight: 700 }}>{activeBuild?.name ?? "—"}</div>
                </div>
                <div className="form-field">
                  <span className="form-label">Сборка B (для сравнения)</span>
                  <select
                    className="select"
                    value={compareBuildId}
                    onChange={(e) => setCompareBuildId(e.target.value)}
                  >
                    <option value="">— Выберите сборку —</option>
                    {builds
                      .filter((b) => b.id !== activeBuild?.id)
                      .map((b) => (
                        <option key={b.id} value={b.id}>{b.name}</option>
                      ))}
                  </select>
                </div>
              </div>

              {!compareBuild || !compareCalc ? (
                <div className="muted" style={{ textAlign: "center", padding: 20, fontSize: 12.5 }}>
                  Выберите вторую сборку выше, чтобы увидеть разницу характеристик.
                </div>
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Характеристика</th>
                      <th className="num">{activeBuild?.name}</th>
                      <th className="num">{compareBuild.name}</th>
                      <th className="num">Разница (A − B)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(["ehp", "vitality_pct", "bullet_res", "heal_per_sec", "stopping_protection", "move_speed", "total_weight"] as const).map((k) => {
                      const meta = STAT_LABELS[k];
                      const aVal = (compareCalc.stats as Record<string, unknown>)[k] as number | undefined;
                      const bVal = (compareCalc.compare_stats as Record<string, unknown> | null)?.[k] as number | undefined;
                      const d = compareCalc.diffs?.[k] ?? (aVal != null && bVal != null ? aVal - bVal : 0);
                      const isGood = meta.higherBetter ? d > 0 : d < 0;
                      return (
                        <tr key={k}>
                          <td style={{ fontWeight: 600 }}>{meta.label}</td>
                          <td className="num mono">{aVal != null ? `${fmtNum(aVal, 2)}${meta.unit}` : "—"}</td>
                          <td className="num mono">{bVal != null ? `${fmtNum(bVal, 2)}${meta.unit}` : "—"}</td>
                          <td
                            className="num mono"
                            style={{
                              fontWeight: 700,
                              color:
                                Math.abs(d) < 1e-3
                                  ? "var(--text-muted)"
                                  : isGood
                                    ? "var(--green-soft)"
                                    : "var(--red-soft)",
                            }}
                          >
                            {Math.abs(d) < 1e-3 ? "0" : `${d > 0 ? "+" : ""}${fmtNum(d, 2)}${meta.unit}`}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Item Picker Modal */}
      {pickerTarget && (
        <div className="modal-backdrop" onClick={() => setPickerTarget(null)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <Search size={15} className="text-copper" />
                <span>{pickerTitle}</span>
              </div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPickerTarget(null)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <input
                className="input"
                autoFocus
                placeholder="Поиск по названию..."
                value={pickerQuery}
                onChange={(e) => setPickerQuery(e.target.value)}
              />
              <div style={{ maxHeight: 340, overflowY: "auto", display: "flex", flexDirection: "column", gap: 4 }}>
                {pickerLoading ? (
                  <div className="muted" style={{ padding: 14, textAlign: "center", fontSize: 12 }}>
                    Загрузка...
                  </div>
                ) : pickerResults.length === 0 ? (
                  <div className="muted" style={{ padding: 14, textAlign: "center", fontSize: 12 }}>
                    {catalogReady
                      ? "Ничего не найдено."
                      : "Каталог сборок ещё не загружен. Нажмите «Синхр. каталог» в верхней панели."}
                  </div>
                ) : (
                  pickerResults.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => handleSelectPickedItem(item)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 10,
                        padding: "7px 10px",
                        borderRadius: "var(--radius-md)",
                        border: "1px solid var(--border-subtle)",
                        backgroundColor: "var(--bg-card)",
                        color: "var(--text-primary)",
                        cursor: "pointer",
                        textAlign: "left",
                      }}
                    >
                      <ItemIcon itemId={item.id} alt={item.name_ru} size={28} />
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div style={{ fontWeight: 600, fontSize: 12.5 }}>{item.name_ru}</div>
                        {item.subtitle && (
                          <div className="muted" style={{ fontSize: 10.5 }}>{item.subtitle}</div>
                        )}
                      </div>
                      <Plus size={14} className="text-copper" />
                    </button>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Rename Build Modal */}
      {renameOpen && (
        <div className="modal-backdrop" onClick={() => setRenameOpen(false)}>
          <div className="modal-dialog" style={{ maxWidth: 400 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">Переименовать сборку</div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRenameOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <input
                className="input"
                autoFocus
                value={renameDraft}
                onChange={(e) => setRenameDraft(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && commitRename()}
              />
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setRenameOpen(false)}>Отмена</button>
              <button type="button" className="btn btn-primary" onClick={commitRename}>Сохранить</button>
            </div>
          </div>
        </div>
      )}

      {/* Toast */}
      {toast && (
        <div
          className="toast-banner"
          style={{
            borderColor: toast.isError ? "var(--red-border)" : "var(--green-border)",
          }}
        >
          <span
            style={{
              width: 7,
              height: 7,
              borderRadius: "50%",
              backgroundColor: toast.isError ? "var(--red)" : "var(--green)",
            }}
          />
          <span>{toast.text}</span>
        </div>
      )}
    </div>
  );
};

export default BuildsPage;
