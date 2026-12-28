import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  BarChart3,
  BookOpen,
  Clock,
  Copy,
  FolderTree,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  SlidersHorizontal,
  Square,
  Star,
  Trash2,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import {
  clearMonitorDeals,
  fmtCompactRub,
  fmtRub,
  getDealOrderBook,
  pickCustomSoundFile,
  readAudioDataUrl,
} from "../api";
import { CategoryDrawer } from "../components/CategoryDrawer";
import { ItemIcon } from "../components/ItemIcon";
import { RichTooltip } from "../components/RichTooltip";
import type {
  CategoryNodeDto,
  DealResult,
  MonitorConfig,
  OrderBookResponse,
  ScanMetrics,
} from "../types";

export interface MonitorPageProps {
  config: MonitorConfig;
  onConfigChange: (config: MonitorConfig) => void;
  categoryTree: CategoryNodeDto[];
  deals: DealResult[];
  metrics: ScanMetrics | null;
  isRunning: boolean;
  onStart: () => void;
  onStop: () => void;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
  onOpenMarketItem?: (itemId: string) => void;
  onShowToast?: (msg: string) => void;
}

type SortKey =
  | "newest"
  | "profit_total"
  | "profit_pct"
  | "reliability_score"
  | "end_time_str"
  | "sales_24h";

const QUALITY_META: { id: number; short: string; name: string; color: string }[] = [
  { id: 0, short: "Обыч", name: "Обычный", color: "#e5e7eb" },
  { id: 1, short: "Необ", name: "Необычный", color: "#4ade80" },
  { id: 2, short: "Особ", name: "Особый", color: "#5b9bff" },
  { id: 3, short: "Редк", name: "Редкий", color: "#d273ff" },
  { id: 4, short: "Искл", name: "Исключительный", color: "#ff5252" },
  { id: 5, short: "Лег", name: "Легендарный", color: "#ffd43b" },
];

const QUALITY_BY_ID = Object.fromEntries(QUALITY_META.map((q) => [q.id, q]));

function getReliabilityMeta(score: number, label?: string) {
  const s = Math.max(0, Math.min(100, Math.round(score)));
  if (s >= 70) {
    return { text: `${s} ${label || "Смело"}`, cls: "pill-green" };
  }
  if (s >= 40) {
    return { text: `${s} ${label || "Осторожно"}`, cls: "pill-amber" };
  }
  return { text: `${s} ${label || "Риск"}`, cls: "pill-red" };
}

let _sharedAudioCtx: AudioContext | null = null;

function getSharedAudioCtx(): AudioContext | null {
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;
    if (!_sharedAudioCtx || _sharedAudioCtx.state === "closed") {
      _sharedAudioCtx = new AudioCtx();
    }
    if (_sharedAudioCtx.state === "suspended") {
      _sharedAudioCtx.resume().catch(() => {});
    }
    return _sharedAudioCtx;
  } catch {
    return null;
  }
}

type DealSoundTier = 1 | 2 | 3;

function dealSoundTier(deal: DealResult): DealSoundTier {
  const profit = Number(deal.profit_total ?? 0);
  const pct = Number(deal.profit_pct ?? 0);
  const qlt = Number(deal.quality ?? 0);
  if (deal.is_watchlist || profit >= 500_000 || pct >= 35 || qlt >= 4) {
    return 3;
  }
  if (profit >= 150_000 || pct >= 20 || qlt >= 2) {
    return 2;
  }
  return 1;
}

export const SOUND_PRESETS: { id: string; label: string }[] = [
  { id: "kawaii", label: "Кавай (Аниме-синт)" },
  { id: "crystal", label: "Кристалл (Хорд)" },
  { id: "arcade", label: "Аркада (8-bit)" },
  { id: "sonar", label: "Сонар (Тактический)" },
  { id: "bell", label: "Колокол (Глубокий)" },
  { id: "custom", label: "Свой файл (.wav / .mp3)" },
];

type SynthNote = {
  f0: number;
  f1?: number;
  delay: number;
  dur: number;
  gain: number;
  type: OscillatorType;
};

const _customAudioCache = new Map<string, string>();
let _activeCustomAudio: HTMLAudioElement | null = null;

async function playCustomAudioFile(path: string): Promise<boolean> {
  if (!path || !path.trim()) return false;
  try {
    let dataUrl = _customAudioCache.get(path);
    if (!dataUrl) {
      dataUrl = await readAudioDataUrl(path);
      _customAudioCache.set(path, dataUrl);
    }
    if (_activeCustomAudio) {
      _activeCustomAudio.pause();
      _activeCustomAudio.currentTime = 0;
    }
    const audio = new Audio(dataUrl);
    audio.volume = 0.85;
    _activeCustomAudio = audio;
    await audio.play();
    return true;
  } catch {
    return false;
  }
}

function getPresetNotes(preset: string, tier: DealSoundTier): SynthNote[] {
  if (preset === "kawaii") {
    if (tier === 1) {
      return [
        { f0: 784, f1: 987.77, delay: 0.0, dur: 0.14, gain: 0.085, type: "sine" },
        { f0: 1568, f1: 1975.5, delay: 0.0, dur: 0.12, gain: 0.03, type: "triangle" },
        { f0: 1046.5, f1: 1174.66, delay: 0.1, dur: 0.24, gain: 0.09, type: "sine" },
        { f0: 2093, f1: 2349.32, delay: 0.1, dur: 0.18, gain: 0.032, type: "sine" },
      ];
    }
    if (tier === 2) {
      return [
        { f0: 784, f1: 880, delay: 0.0, dur: 0.12, gain: 0.08, type: "sine" },
        { f0: 987.77, f1: 1174.66, delay: 0.08, dur: 0.16, gain: 0.085, type: "triangle" },
        { f0: 1318.5, f1: 1567.98, delay: 0.16, dur: 0.28, gain: 0.095, type: "sine" },
        { f0: 2637, f1: 3135.96, delay: 0.16, dur: 0.22, gain: 0.035, type: "sine" },
      ];
    }
    return [
      { f0: 784, f1: 880, delay: 0.0, dur: 0.11, gain: 0.075, type: "sine" },
      { f0: 987.77, f1: 1046.5, delay: 0.065, dur: 0.13, gain: 0.08, type: "triangle" },
      { f0: 1174.66, f1: 1318.5, delay: 0.13, dur: 0.15, gain: 0.085, type: "triangle" },
      { f0: 1567.98, f1: 1760, delay: 0.195, dur: 0.22, gain: 0.09, type: "sine" },
      { f0: 2093, f1: 2093, delay: 0.26, dur: 0.36, gain: 0.088, type: "sine" },
      { f0: 3135.96, f1: 3135.96, delay: 0.26, dur: 0.28, gain: 0.035, type: "sine" },
    ];
  }

  if (preset === "arcade") {
    if (tier === 1) {
      return [
        { f0: 987.77, delay: 0.0, dur: 0.08, gain: 0.055, type: "square" },
        { f0: 1318.51, delay: 0.08, dur: 0.22, gain: 0.06, type: "square" },
      ];
    }
    if (tier === 2) {
      return [
        { f0: 659.25, delay: 0.0, dur: 0.07, gain: 0.05, type: "square" },
        { f0: 783.99, delay: 0.07, dur: 0.07, gain: 0.055, type: "square" },
        { f0: 1318.51, delay: 0.14, dur: 0.09, gain: 0.058, type: "square" },
        { f0: 1046.5, delay: 0.22, dur: 0.08, gain: 0.055, type: "square" },
        { f0: 1567.98, delay: 0.29, dur: 0.24, gain: 0.06, type: "square" },
      ];
    }
    return [
      { f0: 523.25, delay: 0.0, dur: 0.06, gain: 0.05, type: "square" },
      { f0: 659.25, delay: 0.055, dur: 0.06, gain: 0.05, type: "square" },
      { f0: 783.99, delay: 0.11, dur: 0.06, gain: 0.055, type: "square" },
      { f0: 1046.5, delay: 0.165, dur: 0.07, gain: 0.058, type: "square" },
      { f0: 1318.51, delay: 0.22, dur: 0.08, gain: 0.058, type: "square" },
      { f0: 1567.98, delay: 0.28, dur: 0.1, gain: 0.06, type: "square" },
      { f0: 2093.0, delay: 0.35, dur: 0.28, gain: 0.062, type: "square" },
    ];
  }

  if (preset === "sonar") {
    if (tier === 1) {
      return [
        { f0: 880, f1: 875, delay: 0.0, dur: 0.36, gain: 0.085, type: "sine" },
        { f0: 1760, f1: 1750, delay: 0.0, dur: 0.14, gain: 0.025, type: "sine" },
      ];
    }
    if (tier === 2) {
      return [
        { f0: 880, f1: 875, delay: 0.0, dur: 0.2, gain: 0.08, type: "sine" },
        { f0: 1174.66, f1: 1170, delay: 0.14, dur: 0.34, gain: 0.09, type: "sine" },
        { f0: 2349.32, f1: 2340, delay: 0.14, dur: 0.16, gain: 0.025, type: "sine" },
      ];
    }
    return [
      { f0: 660, delay: 0.0, dur: 0.12, gain: 0.075, type: "sine" },
      { f0: 880, delay: 0.11, dur: 0.12, gain: 0.08, type: "sine" },
      { f0: 1320, f1: 1315, delay: 0.22, dur: 0.42, gain: 0.095, type: "sine" },
      { f0: 2640, f1: 2630, delay: 0.22, dur: 0.22, gain: 0.03, type: "sine" },
    ];
  }

  if (preset === "bell") {
    const bellHit = (base: number, delay: number, dur: number, gain: number): SynthNote[] => [
      { f0: base, delay, dur, gain, type: "sine" },
      { f0: base * 2.0, delay, dur: dur * 0.72, gain: gain * 0.45, type: "sine" },
      { f0: base * 2.756, delay, dur: dur * 0.45, gain: gain * 0.25, type: "sine" },
      { f0: base * 4.07, delay, dur: dur * 0.28, gain: gain * 0.14, type: "sine" },
    ];
    if (tier === 1) return bellHit(587.33, 0.0, 0.45, 0.085);
    if (tier === 2) return [...bellHit(587.33, 0.0, 0.36, 0.075), ...bellHit(880, 0.16, 0.48, 0.085)];
    return [
      ...bellHit(587.33, 0.0, 0.32, 0.07),
      ...bellHit(739.99, 0.13, 0.34, 0.075),
      ...bellHit(1174.66, 0.26, 0.56, 0.09),
    ];
  }

  // "crystal" (default fallback)
  if (tier === 3) {
    return [
      { f0: 523.25, delay: 0.0, dur: 0.34, gain: 0.075, type: "triangle" },
      { f0: 659.25, delay: 0.07, dur: 0.36, gain: 0.075, type: "triangle" },
      { f0: 783.99, delay: 0.14, dur: 0.38, gain: 0.08, type: "triangle" },
      { f0: 987.77, delay: 0.21, dur: 0.42, gain: 0.075, type: "sine" },
      { f0: 1174.66, delay: 0.28, dur: 0.52, gain: 0.085, type: "sine" },
      { f0: 2349.32, delay: 0.28, dur: 0.34, gain: 0.03, type: "sine" },
    ];
  }
  if (tier === 2) {
    return [
      { f0: 523.25, delay: 0.0, dur: 0.28, gain: 0.07, type: "triangle" },
      { f0: 659.25, delay: 0.08, dur: 0.32, gain: 0.075, type: "triangle" },
      { f0: 783.99, delay: 0.16, dur: 0.42, gain: 0.08, type: "sine" },
      { f0: 1567.98, delay: 0.16, dur: 0.28, gain: 0.03, type: "sine" },
    ];
  }
  return [
    { f0: 523.25, delay: 0.0, dur: 0.24, gain: 0.06, type: "triangle" },
    { f0: 659.25, delay: 0.09, dur: 0.32, gain: 0.065, type: "sine" },
    { f0: 1318.51, delay: 0.09, dur: 0.2, gain: 0.024, type: "sine" },
  ];
}

function playDealChime(
  tier: DealSoundTier = 1,
  preset: string = "kawaii",
  customPath: string = ""
) {
  if (preset === "custom" && customPath) {
    void playCustomAudioFile(customPath).then((ok) => {
      if (!ok) playDealChime(tier, "kawaii", "");
    });
    return;
  }
  const ctx = getSharedAudioCtx();
  if (!ctx) return;
  try {
    const now = ctx.currentTime;
    const notes = getPresetNotes(preset, tier);
    for (const n of notes) {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = n.type;
      osc.frequency.setValueAtTime(n.f0, now + n.delay);
      if (n.f1 != null && n.f1 !== n.f0) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(20, n.f1), now + n.delay + n.dur);
      }
      g.gain.setValueAtTime(0.0001, now + n.delay);
      g.gain.linearRampToValueAtTime(n.gain, now + n.delay + 0.012);
      g.gain.exponentialRampToValueAtTime(0.0001, now + n.delay + n.dur);
      osc.connect(g);
      g.connect(ctx.destination);
      osc.start(now + n.delay);
      osc.stop(now + n.delay + n.dur + 0.02);
    }
  } catch {
    // Ignore audio context errors when autoplay is blocked
  }
}

const ALL_UPGRADES = Array.from({ length: 16 }, (_, i) => i);

function formatUpgradesSummary(allowed: number[] | null | undefined): string {
  if (!allowed || allowed.length === 0 || allowed.length === 16) return "Все (+0…+15)";
  const sorted = [...allowed].sort((a, b) => a - b);
  if (sorted.length <= 4) return sorted.map((u) => `+${u}`).join(", ");
  return `${sorted.length} ур. (+${sorted[0]}…+${sorted[sorted.length - 1]})`;
}

export const MonitorPage: React.FC<MonitorPageProps> = ({
  config,
  onConfigChange,
  categoryTree,
  deals,
  metrics,
  isRunning,
  onStart,
  onStop,
  drawerOpen,
  onDrawerOpenChange,
  onOpenMarketItem,
  onShowToast,
}) => {
  // Filters & sorting
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedCategory, setSelectedCategory] = useState("all");
  const [sortBy, setSortBy] = useState<SortKey>("newest");
  const [sortDesc, setSortDesc] = useState(true);
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const [paramsOpen, setParamsOpen] = useState(false);
  const [upgradesOpen, setUpgradesOpen] = useState(false);
  const [activePreset, setActivePreset] = useState<string>("all");
  const testChimeTierRef = useRef<DealSoundTier>(1);

  const applyPreset = (preset: "reliable" | "all" | "big" | "arts") => {
    setActivePreset(preset);
    if (preset === "reliable") {
      setSelectedCategory("all");
      onConfigChange({
        ...config,
        min_reliability: 70,
        min_profit_total: 50000,
        min_upgrade_level: 0,
        max_upgrade_level: 15,
      });
    } else if (preset === "big") {
      setSelectedCategory("all");
      onConfigChange({
        ...config,
        min_reliability: 50,
        min_profit_total: 200000,
        min_upgrade_level: 0,
        max_upgrade_level: 15,
      });
    } else if (preset === "arts") {
      setSelectedCategory("artefact");
      onConfigChange({
        ...config,
        min_reliability: 40,
        min_profit_total: 0,
      });
    } else {
      setSelectedCategory("all");
      setSearchQuery("");
      setWatchlistOnly(false);
      onConfigChange({
        ...config,
        min_reliability: 0,
        min_profit_total: 0,
        min_upgrade_level: 0,
        max_upgrade_level: 15,
        allowed_upgrades: null,
        allowed_qualities: [0, 1, 2, 3, 4, 5],
        show_common_artefacts: true,
      });
    }
  };

  // Order book drawer state
  const [activeDeal, setActiveDeal] = useState<DealResult | null>(null);
  const [orderBookTab, setOrderBookTab] = useState<"book" | "history">("book");
  const [orderBookLoading, setOrderBookLoading] = useState(false);
  const [orderBookError, setOrderBookError] = useState<string | null>(null);
  const [orderBookData, setOrderBookData] = useState<OrderBookResponse | null>(null);

  // Close order book or params popover on Escape
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (upgradesOpen) setUpgradesOpen(false);
        else if (paramsOpen) setParamsOpen(false);
        else if (activeDeal) setActiveDeal(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [upgradesOpen, paramsOpen, activeDeal]);

  // Sound notification on newly appearing deal lot_keys (tiered by deal quality/profit)
  const seenLotKeysRef = useRef<Set<string>>(new Set());
  const initializedRef = useRef(false);

  useEffect(() => {
    if (!initializedRef.current) {
      seenLotKeysRef.current = new Set(deals.map((d) => d.lot_key));
      initializedRef.current = true;
      return;
    }
    if (deals.length === 0) {
      seenLotKeysRef.current.clear();
      return;
    }
    let bestTier: DealSoundTier | 0 = 0;
    for (const d of deals) {
      if (!seenLotKeysRef.current.has(d.lot_key)) {
        seenLotKeysRef.current.add(d.lot_key);
        const t = dealSoundTier(d);
        if (t > bestTier) bestTier = t;
      }
    }
    if (bestTier > 0 && config.sound_enabled) {
      playDealChime(
        bestTier as DealSoundTier,
        config.sound_preset || "kawaii",
        config.sound_custom_path || ""
      );
    }
  }, [deals, config.sound_enabled, config.sound_preset, config.sound_custom_path]);

  // Fetch order book when selecting a deal (guarded against out-of-order responses)
  const obReqIdRef = useRef(0);
  const handleInspectOrderBook = async (deal: DealResult, allowToggle = false) => {
    if (allowToggle && activeDeal?.lot_key === deal.lot_key) {
      setActiveDeal(null);
      return;
    }
    const reqId = ++obReqIdRef.current;
    setActiveDeal(deal);
    setOrderBookTab("book");
    setOrderBookLoading(true);
    setOrderBookError(null);
    setOrderBookData(null);
    try {
      const res = await getDealOrderBook(deal.item_id, deal.tier);
      if (reqId !== obReqIdRef.current) return;
      setOrderBookData(res);
    } catch (err) {
      if (reqId !== obReqIdRef.current) return;
      setOrderBookError(err instanceof Error ? err.message : String(err));
    } finally {
      if (reqId === obReqIdRef.current) setOrderBookLoading(false);
    }
  };

  // Toggle quality chip
  const toggleQuality = (qId: number) => {
    const cur = new Set(config.allowed_qualities ?? [0, 1, 2, 3, 4, 5]);
    if (cur.has(qId)) {
      if (cur.size === 1) return; // keep at least 1 selected
      cur.delete(qId);
    } else {
      cur.add(qId);
    }
    const next = Array.from(cur).sort((a, b) => a - b);
    onConfigChange({
      ...config,
      allowed_qualities: next,
      show_common_artefacts: next.includes(0),
    });
  };

  // Toggle watchlist star
  const toggleWatchlist = (itemId: string) => {
    const next = { ...(config.watchlist || {}) };
    if (itemId in next) {
      delete next[itemId];
    } else {
      next[itemId] = null;
    }
    onConfigChange({ ...config, watchlist: next });
  };

  // Copy item name to clipboard
  const copyDealName = (name: string) => {
    navigator.clipboard?.writeText(name).catch(() => {});
    onShowToast?.(`Скопировано: ${name}`);
  };

  // Reset all feed filters
  const resetFilters = () => {
    setActivePreset("all");
    setSelectedCategory("all");
    setSearchQuery("");
    setWatchlistOnly(false);
    setSortBy("newest");
    setSortDesc(true);
    onConfigChange({
      ...config,
      min_reliability: 0,
      min_profit_total: 0,
      min_upgrade_level: 0,
      max_upgrade_level: 15,
      allowed_upgrades: null,
      allowed_qualities: [0, 1, 2, 3, 4, 5],
      show_common_artefacts: true,
    });
  };

  const applyAllowedUpgrades = (levels: number[] | null) => {
    const clean =
      levels && levels.length > 0 && levels.length < 16
        ? Array.from(new Set(levels.filter((u) => u >= 0 && u <= 15))).sort((a, b) => a - b)
        : null;
    onConfigChange({
      ...config,
      allowed_upgrades: clean,
      min_upgrade_level: clean ? clean[0] : 0,
      max_upgrade_level: clean ? clean[clean.length - 1] : 15,
    });
  };

  const toggleUpgradeLevel = (lvl: number) => {
    const cur = new Set(
      config.allowed_upgrades && config.allowed_upgrades.length > 0
        ? config.allowed_upgrades
        : ALL_UPGRADES
    );
    if (cur.has(lvl)) {
      if (cur.size === 1) return; // keep at least 1 selected
      cur.delete(lvl);
    } else {
      cur.add(lvl);
    }
    applyAllowedUpgrades(Array.from(cur));
  };

  const handleClearDeals = async () => {
    try {
      await clearMonitorDeals();
      seenLotKeysRef.current.clear();
      onShowToast?.("Список сделок очищен");
    } catch (err) {
      onShowToast?.(`Ошибка очистки: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleTestSound = () => {
    const tier = testChimeTierRef.current;
    playDealChime(tier, config.sound_preset || "kawaii", config.sound_custom_path || "");
    const label = tier === 1 ? "обычная сделка" : tier === 2 ? "хорошая сделка" : "топ / избранное";
    onShowToast?.(`Тест звука (${tier}/3): ${label}`);
    testChimeTierRef.current = (tier === 3 ? 1 : tier + 1) as DealSoundTier;
  };

  const handlePickCustomSound = async () => {
    try {
      const picked = await pickCustomSoundFile();
      if (picked) {
        onConfigChange({
          ...config,
          sound_preset: "custom",
          sound_custom_path: picked,
        });
        playDealChime(2, "custom", picked);
        onShowToast?.("Свой звук выбран");
      }
    } catch (err) {
      onShowToast?.(err instanceof Error ? err.message : "Не удалось выбрать файл");
    }
  };

  const allowedUpgradesSet = useMemo(() => {
    if (!config.allowed_upgrades || config.allowed_upgrades.length === 0) return null;
    return new Set(config.allowed_upgrades);
  }, [config.allowed_upgrades]);

  const allowedQualitiesSet = useMemo(
    () => new Set(config.allowed_qualities ?? [0, 1, 2, 3, 4, 5]),
    [config.allowed_qualities]
  );

  const filteredDeals = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const minUpg = config.min_upgrade_level ?? 0;
    const maxUpg = config.max_upgrade_level ?? 15;
    const minRel = config.min_reliability ?? 0;
    const minProfitTotal = config.min_profit_total ?? 0;
    const wl = config.watchlist || {};

    const out = deals.filter((d) => {
      if (selectedCategory !== "all" && d.category !== selectedCategory) return false;
      if (watchlistOnly && !(d.item_id in wl) && !d.is_watchlist) return false;
      if (!allowedQualitiesSet.has(d.quality)) return false;
      const upg = d.upgrade_level ?? 0;
      if (allowedUpgradesSet) {
        if (!allowedUpgradesSet.has(upg)) return false;
      } else if (upg < minUpg || upg > maxUpg) {
        return false;
      }
      if (d.reliability_score < minRel) return false;
      if (minProfitTotal > 0 && d.profit_total < minProfitTotal) return false;
      if (q) {
        const hay = `${d.display_name} ${d.item_name} ${d.category_ru} ${d.item_id}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    out.sort((a, b) => {
      if (sortBy === "newest") {
        const firstSeen = (d: DealResult) =>
          typeof d.first_seen_ts === "number" && Number.isFinite(d.first_seen_ts)
            ? d.first_seen_ts
            : 0;
        const recency = (d: DealResult) => {
          const fs = firstSeen(d);
          if (!d.start_time_iso) return fs;
          const parsed = Date.parse(d.start_time_iso);
          return Number.isFinite(parsed) ? parsed / 1000 : fs;
        };
        const dir = sortDesc ? -1 : 1;
        const fsDiff = firstSeen(a) - firstSeen(b);
        if (fsDiff !== 0) return fsDiff * dir;
        const recDiff = recency(a) - recency(b);
        if (recDiff !== 0) return recDiff * dir;
        return (Number(a.profit_total ?? 0) - Number(b.profit_total ?? 0)) * dir;
      }
      if (sortBy === "end_time_str") {
        const ae = a.end_time_iso || "";
        const be = b.end_time_iso || "";
        if (!ae && !be) return 0;
        if (!ae) return 1;
        if (!be) return -1;
        return sortDesc ? be.localeCompare(ae) : ae.localeCompare(be);
      }
      if (sortBy === "sales_24h") {
        const av = a.sales_24h ?? -1;
        const bv = b.sales_24h ?? -1;
        return sortDesc ? bv - av : av - bv;
      }
      const av = Number(a[sortBy] ?? 0);
      const bv = Number(b[sortBy] ?? 0);
      return sortDesc ? bv - av : av - bv;
    });

    return out;
  }, [
    deals,
    searchQuery,
    selectedCategory,
    watchlistOnly,
    allowedQualitiesSet,
    allowedUpgradesSet,
    config.min_upgrade_level,
    config.max_upgrade_level,
    config.min_reliability,
    config.min_profit_total,
    config.watchlist,
    sortBy,
    sortDesc,
  ]);

  const scanPct =
    metrics && metrics.total > 0
      ? Math.min(100, Math.round((metrics.scanned / metrics.total) * 100))
      : 0;

  const selectedItemsSummary = useMemo(() => {
    const selCats = new Set(config.selected_categories || []);
    const overrides = config.category_selected_items || {};
    let items = 0;
    for (const cat of categoryTree) {
      if (!selCats.has(cat.key)) continue;
      if (cat.key in overrides && Array.isArray(overrides[cat.key])) {
        items += overrides[cat.key].length;
      } else {
        items += cat.count || 0;
      }
    }
    return { cats: selCats.size, items };
  }, [categoryTree, config.selected_categories, config.category_selected_items]);

  const showConfigDrawer = drawerOpen;
  const showOrderBookDrawer = activeDeal !== null;

  return (
    <div style={{ display: "flex", flex: 1, minHeight: 0, overflow: "hidden" }}>
      {/* Main Feed Column */}
      <div
        style={{
          flex: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          overflow: "hidden",
        }}
      >
        {/* Top Filter Toolbar */}
        <div
          style={{
            padding: "10px 14px",
            backgroundColor: "var(--bg-surface)",
            borderBottom: "1px solid var(--border-subtle)",
            display: "flex",
            flexDirection: "column",
            gap: 8,
            position: "relative",
          }}
        >
          {/* Row 0: Quick Presets matching qt_gui.py PresetPillBar */}
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            {(
              [
                {
                  id: "reliable",
                  label: "🛡 Надёжные",
                  title: "Пресет: Надёжные сделки",
                  body: "Показывает только проверенные лоты с надёжностью ≥ 70 и прибылью от 50 000 ₽.",
                  hint: "Подходит для безопасной перепродажи без риска.",
                },
                {
                  id: "all",
                  label: "⚡ Все сделки",
                  title: "Пресет: Все сделки",
                  body: "Снимает ограничения по прибыли, надёжности, качеству и уровню заточки.",
                },
                {
                  id: "big",
                  label: "💎 Крупный профит",
                  title: "Пресет: Крупный профит",
                  body: "Отбирает лоты с чистой прибылью от 200 000 ₽ и надёжностью ≥ 50.",
                },
                {
                  id: "arts",
                  label: "🔥 Артефакты",
                  title: "Пресет: Артефакты",
                  body: "Показывает только артефакты с надёжностью ≥ 40.",
                },
              ] as const
            ).map((p) => (
              <RichTooltip
                key={p.id}
                placement="bottom"
                title={p.title}
                body={p.body}
                hint={"hint" in p ? p.hint : undefined}
              >
                <button
                  type="button"
                  className={`btn btn-sm ${activePreset === p.id ? "btn-primary" : ""}`}
                  onClick={() => applyPreset(p.id)}
                  style={{ borderRadius: 999 }}
                >
                  {p.label}
                </button>
              </RichTooltip>
            ))}

            <div style={{ flex: 1 }} />

            {/* Region selector matching qt_gui.py */}
            <RichTooltip
              placement="bottom"
              title="Регион аукциона"
              body="Сервер STALCRAFT:X, с которого запрашиваются лоты и история продаж."
              hint="После смены региона изменения применятся в следующем запросе."
            >
              <div className="segmented" style={{ padding: 2 }}>
                {(["ru", "eu", "na", "sea"] as const).map((reg) => (
                  <button
                    key={reg}
                    type="button"
                    className={`segmented-btn${(config.region || "ru").toLowerCase() === reg ? " active" : ""}`}
                    style={{ padding: "2px 7px", fontSize: 10.5 }}
                    onClick={() => onConfigChange({ ...config, region: reg })}
                  >
                    {reg.toUpperCase()}
                  </button>
                ))}
              </div>
            </RichTooltip>
          </div>

          {/* Row 1: Search, Category, Sort, Reset, Watchlist, Params, Categories Drawer */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <RichTooltip
              placement="bottom"
              title="Быстрый поиск по ленте"
              body="Отфильтровать найденные сделки по названию предмета, категории или ID."
            >
              <div style={{ position: "relative", width: 220 }}>
                <Search
                  size={14}
                  style={{
                    position: "absolute",
                    left: 9,
                    top: "50%",
                    transform: "translateY(-50%)",
                    color: "var(--text-muted)",
                    pointerEvents: "none",
                  }}
                />
                <input
                  type="text"
                  className="input input-sm"
                  style={{ paddingLeft: 29, paddingRight: searchQuery ? 24 : 8 }}
                  placeholder="Поиск по названию или ID..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
                {searchQuery && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm btn-icon"
                    onClick={() => setSearchQuery("")}
                    style={{
                      position: "absolute",
                      right: 2,
                      top: "50%",
                      transform: "translateY(-50%)",
                      width: 20,
                      height: 20,
                      padding: 0,
                    }}
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Фильтр по категории"
              body="Показать найденные сделки только из выбранной категории (не влияет на само сканирование)."
            >
              <select
                className="select select-sm"
                style={{ width: 148 }}
                value={selectedCategory}
                onChange={(e) => setSelectedCategory(e.target.value)}
              >
                <option value="all">Все категории</option>
                {categoryTree.map((cat) => (
                  <option key={cat.key} value={cat.key}>
                    {cat.name_ru} ({cat.count})
                  </option>
                ))}
              </select>
            </RichTooltip>

            <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <RichTooltip
                placement="bottom"
                title="Сортировка ленты"
                body="Выберите, какие выгодные лоты показывать в самом верху списка."
              >
                <select
                  className="select select-sm"
                  style={{ width: 145 }}
                  value={sortBy}
                  onChange={(e) => setSortBy(e.target.value as SortKey)}
                >
                  <option value="newest">Свежие</option>
                  <option value="profit_total">Профит (₽)</option>
                  <option value="profit_pct">Профит (%)</option>
                  <option value="reliability_score">Надёжность</option>
                  <option value="sales_24h">Продажи 24ч</option>
                  <option value="end_time_str">Осталось времени</option>
                </select>
              </RichTooltip>
              <RichTooltip
                placement="bottom"
                title="Направление сортировки"
                body={sortDesc ? "Сейчас: сначала наибольшие (по убыванию)." : "Сейчас: сначала наименьшие (по возрастанию)."}
              >
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setSortDesc((v) => !v)}
                >
                  {sortDesc ? "↓" : "↑"}
                </button>
              </RichTooltip>
            </div>

            <RichTooltip
              placement="bottom"
              title="Сбросить фильтры"
              body="Вернуть отображение всех найденных лотов без ограничений по прибыли, качеству, заточке и поиску."
            >
              <button
                type="button"
                className="btn btn-sm btn-icon"
                onClick={resetFilters}
              >
                <RotateCcw size={13} />
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Только Избранное"
              body="Показать в ленте только предметы, отмеченные звездой ★ в вашем приоритетном списке."
            >
              <button
                type="button"
                className={`btn btn-sm ${watchlistOnly ? "btn-primary" : ""}`}
                onClick={() => setWatchlistOnly((v) => !v)}
              >
                <Star size={13} fill={watchlistOnly ? "currentColor" : "none"} />
                <span>Избранное</span>
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Параметры сканирования"
              body="Режим API, скорость запросов, комиссия аукциона, минимальный доход % / ₽ и пауза цикла."
            >
              <button
                type="button"
                className={`btn btn-sm ${paramsOpen ? "btn-primary" : ""}`}
                onClick={() => setParamsOpen((v) => !v)}
              >
                <SlidersHorizontal size={13} />
                <span>Параметры</span>
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Категории сканирования и Избранное"
              body="Гибкий выбор категорий, подкатегорий и конкретных предметов для проверки сканером."
              hint={`Сейчас выбрано: ${selectedItemsSummary.items} шт. в ${selectedItemsSummary.cats} категориях.`}
            >
              <button
                type="button"
                className={`btn btn-sm ${drawerOpen ? "btn-primary" : ""}`}
                onClick={() => onDrawerOpenChange(!drawerOpen)}
              >
                <FolderTree size={13} />
                <span>
                  Категории ({selectedItemsSummary.cats}
                  {selectedItemsSummary.items > 0 ? ` · ${selectedItemsSummary.items}` : ""})
                </span>
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Очистить список сделок"
              body="Удалить все накопленные сделки из текущей ленты. Новые лоты появятся при следующем цикле сканирования."
            >
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={deals.length === 0}
                onClick={handleClearDeals}
                style={{ color: deals.length > 0 ? "var(--red-soft)" : undefined }}
              >
                <Trash2 size={13} />
                <span>Очистить</span>
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title={config.sound_enabled ? "Звук уведомлений включён" : "Звук уведомлений выключен"}
              body="Многоуровневый звуковой сигнал: чем выгоднее или реже найденный лот, тем богаче аккорд."
            >
              <button
                type="button"
                className="btn btn-sm btn-icon"
                onClick={() =>
                  onConfigChange({ ...config, sound_enabled: !config.sound_enabled })
                }
              >
                {config.sound_enabled ? (
                  <Volume2 size={14} className="text-copper" />
                ) : (
                  <VolumeX size={14} className="muted" />
                )}
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Проверить звук"
              body="Проиграть тестовый сигнал (по очереди: обычная → хорошая → топ-сделка)."
            >
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                onClick={handleTestSound}
                style={{ padding: "3px 7px", fontSize: 11 }}
              >
                ♪ Тест
              </button>
            </RichTooltip>
          </div>

          {/* Row 2: Quality Chips, Min Profit, Upgrade Range, Reliability Slider */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
              <RichTooltip
                placement="bottom"
                title="Фильтр качества (редкости)"
                body="Включайте или отключайте уровни качества артефактов и снаряжения. Минимум один уровень остаётся активным."
              >
                <span className="form-label" style={{ marginRight: 2, cursor: "help" }}>
                  Качество:
                </span>
              </RichTooltip>
              {QUALITY_META.map((q) => {
                const active = allowedQualitiesSet.has(q.id);
                return (
                  <RichTooltip
                    key={q.id}
                    placement="bottom"
                    title={q.name}
                    body={
                      active
                        ? `Лоты качества «${q.name}» показываются. Нажмите, чтобы скрыть.`
                        : `Лоты качества «${q.name}» скрыты. Нажмите, чтобы показать.`
                    }
                  >
                    <button
                      type="button"
                      onClick={() => toggleQuality(q.id)}
                      style={{
                        padding: "2px 8px",
                        borderRadius: 999,
                        fontSize: 10.5,
                        fontWeight: 600,
                        cursor: "pointer",
                        border: `1px solid ${active ? `${q.color}88` : "var(--border)"}`,
                        backgroundColor: active ? `${q.color}1e` : "transparent",
                        color: active ? q.color : "var(--text-muted)",
                        transition: "all var(--ease-fast)",
                      }}
                    >
                      {q.short}
                    </button>
                  </RichTooltip>
                );
              })}
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <RichTooltip
                placement="bottom"
                title="Минимальная прибыль (₽)"
                body="Скрывать лоты с чистой прибылью ниже указанной суммы в рублях."
              >
                <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <span className="form-label" style={{ cursor: "help" }}>Прибыль ≥</span>
                  <input
                    type="number"
                    className="input input-sm mono"
                    style={{ width: 84 }}
                    min={0}
                    step={10000}
                    placeholder="0 ₽"
                    value={config.min_profit_total || ""}
                    onChange={(e) =>
                      onConfigChange({
                        ...config,
                        min_profit_total: Math.max(0, Number(e.target.value) || 0),
                      })
                    }
                  />
                </div>
              </RichTooltip>

              <div style={{ position: "relative" }}>
                <RichTooltip
                  placement="bottom"
                  title="Выбор уровней заточки"
                  body="Можно выбрать конкретные уровни заточки, например только +0 и +15."
                >
                  <button
                    type="button"
                    className={`btn btn-sm ${allowedUpgradesSet ? "btn-primary" : ""}`}
                    onClick={() => setUpgradesOpen((v) => !v)}
                  >
                    <span>Заточка: {formatUpgradesSummary(config.allowed_upgrades)}</span>
                  </button>
                </RichTooltip>

                {upgradesOpen && (
                  <div
                    className="panel"
                    style={{
                      position: "absolute",
                      top: "calc(100% + 6px)",
                      right: 0,
                      zIndex: 35,
                      width: 286,
                      padding: 12,
                      boxShadow: "var(--shadow-popover)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 10,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <span style={{ fontSize: 12, fontWeight: 700 }}>Уровни заточки</span>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        style={{ padding: 2 }}
                        onClick={() => setUpgradesOpen(false)}
                      >
                        <X size={13} />
                      </button>
                    </div>

                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                      {[
                        { label: "Все", levels: null },
                        { label: "+0", levels: [0] },
                        { label: "+5", levels: [5] },
                        { label: "+10", levels: [10] },
                        { label: "+15", levels: [15] },
                        { label: "+0 и +15", levels: [0, 15] },
                      ].map((p) => (
                        <button
                          key={p.label}
                          type="button"
                          className="btn btn-sm"
                          style={{ padding: "2px 7px", fontSize: 10.5 }}
                          onClick={() => applyAllowedUpgrades(p.levels)}
                        >
                          {p.label}
                        </button>
                      ))}
                    </div>

                    <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 5 }}>
                      {ALL_UPGRADES.map((lvl) => {
                        const active = !allowedUpgradesSet || allowedUpgradesSet.has(lvl);
                        return (
                          <button
                            key={lvl}
                            type="button"
                            className={`btn btn-sm mono ${active ? "btn-primary" : ""}`}
                            style={{ padding: "4px 0", fontSize: 11 }}
                            onClick={() => toggleUpgradeLevel(lvl)}
                          >
                            +{lvl}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              <RichTooltip
                placement="bottom"
                title="Минимальная надёжность сделки"
                body="Оценка достоверности рыночной цены от 0 до 100 на основе истории продаж и ликвидности."
                hint="70+ Смело (зелёный) · 40–69 Осторожно (жёлтый) · <40 Риск (красный)"
              >
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <span className="form-label" style={{ cursor: "help" }}>
                    Надёжн. ≥{" "}
                    <span className="mono text-copper">{config.min_reliability ?? 0}</span>
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={90}
                    step={5}
                    value={config.min_reliability ?? 0}
                    onChange={(e) =>
                      onConfigChange({
                        ...config,
                        min_reliability: Number(e.target.value),
                      })
                    }
                    style={{ width: 88, accentColor: "var(--copper)" }}
                  />
                </div>
              </RichTooltip>
            </div>
          </div>

          {/* Scan Parameters Popover */}
          {paramsOpen && (
            <div
              className="panel"
              style={{
                position: "absolute",
                top: "calc(100% - 2px)",
                right: 14,
                zIndex: 30,
                width: 360,
                padding: 14,
                boxShadow: "var(--shadow-popover)",
                display: "flex",
                flexDirection: "column",
                gap: 10,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                }}
              >
                <span style={{ fontWeight: 700, fontSize: 13 }}>
                  Параметры сканирования
                </span>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-icon"
                  onClick={() => setParamsOpen(false)}
                >
                  <X size={14} />
                </button>
              </div>

              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: 10,
                }}
              >
                <RichTooltip
                  placement="left"
                  title="Режим EXBO API"
                  body="DEMO работает без ключей на тестовых данных. PROD требует ключи EXBO API (кнопка «🔑 API»)."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Режим API</span>
                    <select
                      className="select select-sm"
                      value={config.mode || "demo"}
                      onChange={(e) =>
                        onConfigChange({ ...config, mode: e.target.value })
                      }
                    >
                      <option value="demo">DEMO (тест)</option>
                      <option value="prod">PROD (боевой)</option>
                    </select>
                  </label>
                </RichTooltip>

                <RichTooltip
                  placement="left"
                  title="Скорость сканирования"
                  body="Как быстро отправлять запросы к EXBO API. «Авто-макс» сам подстраивается под лимиты сервера."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Скорость</span>
                    <select
                      className="select select-sm"
                      value={config.speed || "auto_max"}
                      onChange={(e) =>
                        onConfigChange({ ...config, speed: e.target.value })
                      }
                    >
                      <option value="careful">Осторожный</option>
                      <option value="fast">Быстрый</option>
                      <option value="auto_max">Авто-макс</option>
                    </select>
                  </label>
                </RichTooltip>

                <RichTooltip
                  placement="left"
                  title="Минимальный профит (%)"
                  body="Минимальный процент чистой доходности после комиссии, чтобы лот попал в ленту."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Мин. профит (%)</span>
                    <input
                      type="number"
                      className="input input-sm mono"
                      min={0}
                      max={1000}
                      step={0.5}
                      value={config.min_profit_pct}
                      onChange={(e) =>
                        onConfigChange({
                          ...config,
                          min_profit_pct: Math.max(0, Number(e.target.value) || 0),
                        })
                      }
                    />
                  </label>
                </RichTooltip>

                <RichTooltip
                  placement="left"
                  title="Минимальный профит (₽)"
                  body="Минимальная чистая прибыль в рублях на лот после вычета комиссии аукциона."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Мин. профит (₽)</span>
                    <input
                      type="number"
                      className="input input-sm mono"
                      min={0}
                      step={1000}
                      value={config.min_profit_total}
                      onChange={(e) =>
                        onConfigChange({
                          ...config,
                          min_profit_total: Math.max(0, Number(e.target.value) || 0),
                        })
                      }
                    />
                  </label>
                </RichTooltip>

                <RichTooltip
                  placement="left"
                  title="Комиссия аукциона"
                  body="Процент комиссии при перепродаже на аукционе STALCRAFT:X (обычно 5%)."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Комиссия (%)</span>
                    <input
                      type="number"
                      className="input input-sm mono"
                      min={0}
                      max={50}
                      step={0.5}
                      value={config.commission_pct}
                      onChange={(e) =>
                        onConfigChange({
                          ...config,
                          commission_pct: Math.max(
                            0,
                            Math.min(50, Number(e.target.value) || 0)
                          ),
                        })
                      }
                    />
                  </label>
                </RichTooltip>

                <RichTooltip
                  placement="left"
                  title="Пауза между циклами"
                  body="Сколько секунд ждать после полного прохода по выбранным категориям перед следующим циклом."
                >
                  <label className="form-field" style={{ width: "100%" }}>
                    <span className="form-label">Пауза цикла (сек)</span>
                    <input
                      type="number"
                      className="input input-sm mono"
                      min={1}
                      max={3600}
                      value={config.cycle_delay_sec}
                      onChange={(e) =>
                        onConfigChange({
                          ...config,
                          cycle_delay_sec: Math.max(
                            1,
                            Math.min(3600, Math.round(Number(e.target.value) || 1))
                          ),
                        })
                      }
                    />
                  </label>
                </RichTooltip>
              </div>

              <label
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 12,
                  cursor: "pointer",
                }}
              >
                <input
                  type="checkbox"
                  checked={Boolean(config.sound_enabled)}
                  onChange={(e) =>
                    onConfigChange({ ...config, sound_enabled: e.target.checked })
                  }
                />
                <span>Звуковое уведомление о новых сделках</span>
              </label>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <span className="muted" style={{ fontSize: 11 }}>
                  Звук уведомления
                </span>
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <select
                    className="select"
                    style={{ flex: 1, fontSize: 12 }}
                    value={config.sound_preset || "kawaii"}
                    onChange={(e) => {
                      const nextPreset = e.target.value;
                      onConfigChange({ ...config, sound_preset: nextPreset });
                      if (nextPreset !== "custom") {
                        playDealChime(2, nextPreset, "");
                      }
                    }}
                  >
                    {SOUND_PRESETS.map((sp) => (
                      <option key={sp.id} value={sp.id}>
                        {sp.label}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={handleTestSound}
                    title="Прослушать выбранный звук (перебирает 3 уровня)"
                  >
                    ▶
                  </button>
                </div>
                {(config.sound_preset || "kawaii") === "custom" && (
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span
                      className="muted"
                      style={{
                        flex: 1,
                        fontSize: 11,
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                      title={config.sound_custom_path || ""}
                    >
                      {config.sound_custom_path
                        ? config.sound_custom_path.split(/[\\/]/).pop()
                        : "Файл не выбран"}
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={handlePickCustomSound}
                    >
                      Выбрать...
                    </button>
                  </div>
                )}
              </div>

              <label
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 12,
                  cursor: "pointer",
                }}
              >
                <input
                  type="checkbox"
                  checked={watchlistOnly}
                  onChange={(e) => setWatchlistOnly(e.target.checked)}
                />
                <span>Показывать только избранное</span>
              </label>
            </div>
          )}
        </div>

        {/* Scan Progress Strip */}
        {(isRunning || (metrics && metrics.total > 0)) && (
          <div
            style={{
              padding: "6px 14px",
              backgroundColor: "var(--bg-rail)",
              borderBottom: "1px solid var(--border-subtle)",
              display: "flex",
              alignItems: "center",
              gap: 12,
              fontSize: 11,
            }}
          >
            <div style={{ flex: 1, minWidth: 120 }}>
              <div className="progress-track" style={{ height: 5 }}>
                <div className="progress-fill" style={{ width: `${scanPct}%` }} />
              </div>
            </div>
            <span className="mono secondary">
              {metrics?.scanned ?? 0} / {metrics?.total ?? 0} ({scanPct}%)
            </span>
            <span className="muted">
              Цикл #{metrics?.cycle_num ?? 1}
            </span>
            <span className="muted">
              Кэш: {(metrics?.cache_hit_pct ?? 0).toFixed(0)}%
            </span>
            <span className="muted">
              Пропущено: {(metrics?.skipped_dead ?? 0) + (metrics?.skipped_cold ?? 0) + (metrics?.skipped_cheap ?? 0)}
            </span>
            <span className="pill pill-copper" style={{ padding: "1px 7px", fontSize: 10.5 }}>
              Показано: {filteredDeals.length}
            </span>
          </div>
        )}

        {/* Deals List */}
        <div
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: "auto",
            padding: 12,
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          {filteredDeals.length === 0 ? (
            <div className="page-stub" style={{ padding: 40 }}>
              <div className="page-stub-card">
                <Search size={28} className="muted" />
                <div style={{ fontWeight: 700, fontSize: 14, color: "var(--text-primary)" }}>
                  {deals.length === 0
                    ? isRunning
                      ? "Сканирование аукциона..."
                      : "Сделок пока нет"
                    : "По текущим фильтрам сделок нет"}
                </div>
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {deals.length === 0
                    ? isRunning
                      ? "Проверяем лоты и историю продаж, подходящие предложения появятся здесь автоматически."
                      : "Нажмите «Старт», чтобы запустить мониторинг выгодных лотов."
                    : "Попробуйте ослабить фильтры качества, заточки, надёжности или поиска."}
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6, flexWrap: "wrap", justifyContent: "center" }}>
                  {deals.length === 0 ? (
                    <>
                      <button
                        type="button"
                        className={`btn btn-sm ${isRunning ? "btn-danger" : "btn-success"}`}
                        onClick={isRunning ? onStop : onStart}
                      >
                        {isRunning ? <Square size={12} /> : <Play size={12} />}
                        <span>{isRunning ? "Остановить" : "Запустить сканер"}</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => onDrawerOpenChange(true)}
                      >
                        <FolderTree size={12} />
                        <span>Выбрать категории</span>
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={resetFilters}
                    >
                      <RotateCcw size={12} />
                      <span>Сбросить фильтры</span>
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : (
            filteredDeals.map((deal) => {
              const qMeta = QUALITY_BY_ID[deal.quality] || QUALITY_META[0];
              const borderColor = deal.rarity_hex || qMeta.color;
              const rel = getReliabilityMeta(
                deal.reliability_score,
                deal.reliability_label
              );
              const isWatched =
                deal.item_id in (config.watchlist || {}) || Boolean(deal.is_watchlist);
              const isSelected = activeDeal?.lot_key === deal.lot_key;

              return (
                <article
                  key={deal.lot_key}
                  className="card"
                  onClick={() => handleInspectOrderBook(deal, true)}
                  onDoubleClick={(e) => {
                    e.stopPropagation();
                    copyDealName(deal.item_name || deal.display_name);
                  }}
                  title="Клик — открыть мини-сводку (стакан и история) · Двойной клик — скопировать название"
                  style={{
                    padding: "10px 12px",
                    borderLeft: `3px solid ${borderColor}`,
                    backgroundColor: isSelected
                      ? "var(--bg-selected)"
                      : undefined,
                    display: "grid",
                    gridTemplateColumns: "auto minmax(180px, 1.4fr) auto auto auto",
                    alignItems: "center",
                    gap: 12,
                    cursor: "pointer",
                  }}
                >
                  {/* Icon */}
                  <div style={{ position: "relative" }}>
                    <ItemIcon
                      itemId={deal.item_id}
                      alt={deal.display_name}
                      size={44}
                      rarityColor={borderColor}
                    />
                    {deal.amount > 1 && (
                      <span
                        className="mono"
                        style={{
                          position: "absolute",
                          right: -3,
                          bottom: -3,
                          backgroundColor: "var(--bg-rail)",
                          border: "1px solid var(--border-strong)",
                          borderRadius: 5,
                          padding: "0 4px",
                          fontSize: 9.5,
                          fontWeight: 700,
                          color: "var(--text-primary)",
                        }}
                      >
                        ×{deal.amount}
                      </span>
                    )}
                  </div>

                  {/* Title & Tags */}
                  <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 3 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span
                        style={{
                          fontWeight: 700,
                          fontSize: 13.5,
                          color: borderColor,
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                      >
                        {deal.display_name || deal.item_name}
                      </span>
                      {deal.upgrade_level > 0 && (
                        <span className="pill pill-copper" style={{ padding: "0 6px", fontSize: 10 }}>
                          +{deal.upgrade_level}
                        </span>
                      )}
                      {deal.roll_pct != null && (
                        <span className="pill pill-blue" style={{ padding: "0 6px", fontSize: 10 }}>
                          {Math.round(deal.roll_pct)}%
                        </span>
                      )}
                      {isWatched && (
                        <Star
                          size={12}
                          className="text-amber"
                          fill="currentColor"
                        />
                      )}
                    </div>

                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        fontSize: 11,
                        color: "var(--text-muted)",
                        flexWrap: "wrap",
                      }}
                    >
                      <span>{deal.category_ru}</span>
                      <span>·</span>
                      <span className="mono">
                        24ч:{" "}
                        <strong className="secondary">
                          {deal.sales_24h != null
                            ? `${deal.sales_24h}${deal.sales_24h_capped ? "+" : ""}`
                            : "—"}
                        </strong>
                      </span>
                      {deal.end_time_str && (
                        <>
                          <span>·</span>
                          <span style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
                            <Clock size={11} />
                            {deal.end_time_str}
                          </span>
                        </>
                      )}
                    </div>

                    {deal.reason && (
                      <div
                        style={{
                          fontSize: 11,
                          color: "var(--text-secondary)",
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                        title={deal.reason}
                      >
                        {deal.reason}
                      </div>
                    )}
                  </div>

                  {/* Prices */}
                  <div style={{ textAlign: "right", minWidth: 118 }}>
                    <div className="mono" style={{ fontWeight: 700, fontSize: 13 }}>
                      {fmtRub(deal.buyout_price)} ₽
                    </div>
                    <div className="mono muted" style={{ fontSize: 10.5 }}>
                      рынок: {fmtCompactRub(deal.ref_unit_price * deal.amount)} ₽
                    </div>
                    {deal.amount > 1 && (
                      <div className="mono muted" style={{ fontSize: 10 }}>
                        {fmtRub(deal.unit_price)} ₽/шт
                      </div>
                    )}
                  </div>

                  {/* Profit & Reliability */}
                  <RichTooltip
                    placement="left"
                    maxWidth={320}
                    content={
                      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <div className="rich-tooltip-title">
                          {deal.display_name || deal.item_name}
                        </div>
                        <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: "2px 12px", fontSize: 11 }}>
                          <span className="muted">Цена выкупа:</span>
                          <span className="mono">{fmtRub(deal.buyout_price)} ₽</span>
                          <span className="muted">Рыночная оценка:</span>
                          <span className="mono">{fmtRub(deal.ref_unit_price * deal.amount)} ₽</span>
                          <span className="muted">После комиссии ({deal.commission_pct ?? config.commission_pct}%):</span>
                          <span className="mono">
                            {fmtRub(
                              deal.net_sell_total ??
                                deal.ref_unit_price *
                                  deal.amount *
                                  (1 - (deal.commission_pct ?? config.commission_pct) / 100)
                            )}{" "}
                            ₽
                          </span>
                          <span className="muted">Чистая прибыль:</span>
                          <span className="mono text-green" style={{ fontWeight: 700 }}>
                            +{fmtRub(deal.profit_total)} ₽ (+{(Number.isFinite(deal.profit_pct) ? deal.profit_pct : 0).toFixed(1)}%)
                          </span>
                          <span className="muted">Надёжность:</span>
                          <span className="mono">{rel.text}</span>
                          {deal.sales_24h != null && (
                            <>
                              <span className="muted">Продажи за 24ч:</span>
                              <span className="mono">
                                {deal.sales_24h}
                                {deal.sales_24h_capped ? "+" : ""} шт.
                              </span>
                            </>
                          )}
                        </div>
                        {deal.reason && (
                          <div className="rich-tooltip-hint">{deal.reason}</div>
                        )}
                      </div>
                    }
                  >
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        alignItems: "flex-end",
                        gap: 4,
                        minWidth: 116,
                        cursor: "help",
                      }}
                    >
                      <div className="mono text-green" style={{ fontWeight: 700, fontSize: 13.5 }}>
                        +{fmtRub(deal.profit_total)} ₽
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                        <span className="pill pill-green" style={{ padding: "1px 6px", fontSize: 10 }}>
                          +{(Number.isFinite(deal.profit_pct) ? deal.profit_pct : 0).toFixed(1)}%
                        </span>
                        <span className={`pill ${rel.cls}`} style={{ padding: "1px 6px", fontSize: 10 }}>
                          {rel.text}
                        </span>
                      </div>
                    </div>
                  </RichTooltip>

                  {/* Actions */}
                  <div
                    style={{ display: "flex", alignItems: "center", gap: 4 }}
                    onClick={(e) => e.stopPropagation()}
                    onDoubleClick={(e) => e.stopPropagation()}
                  >
                    <RichTooltip
                      placement="top"
                      title="Скопировать название"
                      body="Скопировать название предмета в буфер обмена для быстрого поиска на аукционе в игре."
                    >
                      <button
                        type="button"
                        className="btn btn-sm btn-icon btn-ghost"
                        onClick={() => copyDealName(deal.item_name || deal.display_name)}
                      >
                        <Copy size={13} />
                      </button>
                    </RichTooltip>

                    <RichTooltip
                      placement="top"
                      title={isWatched ? "Убрать из избранного" : "Добавить в избранное"}
                      body="Предметы из избранного проверяются сканером в первую очередь."
                    >
                      <button
                        type="button"
                        className={`btn btn-sm btn-icon ${isWatched ? "btn-primary" : "btn-ghost"}`}
                        onClick={() => toggleWatchlist(deal.item_id)}
                      >
                        <Star size={14} fill={isWatched ? "currentColor" : "none"} />
                      </button>
                    </RichTooltip>

                    {onOpenMarketItem && (
                      <RichTooltip
                        placement="top"
                        title="Открыть в разделе «Рынок»"
                        body="Перейти к полному графику цен и глубокой аналитике предмета."
                      >
                        <button
                          type="button"
                          className="btn btn-sm btn-icon"
                          onClick={() => onOpenMarketItem(deal.item_id)}
                        >
                          <BarChart3 size={14} />
                        </button>
                      </RichTooltip>
                    )}
                  </div>
                </article>
              );
            })
          )}
        </div>
      </div>

      {/* Right Slide-Over Drawer: Order Book & Sales History */}
      {showOrderBookDrawer && activeDeal && (
        <aside className="drawer" style={{ width: 380, flexShrink: 0 }}>
          <div className="drawer-header">
            <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
              <ItemIcon
                itemId={activeDeal.item_id}
                size={28}
                rarityColor={activeDeal.rarity_hex}
              />
              <div style={{ minWidth: 0 }}>
                <div
                  style={{
                    fontWeight: 700,
                    fontSize: 12.5,
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  {activeDeal.display_name}
                </div>
                <div className="muted" style={{ fontSize: 10.5 }}>
                  Тир: ({activeDeal.tier[0]}, +{activeDeal.tier[1]})
                </div>
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <RichTooltip placement="bottom" title="Скопировать название">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-icon"
                  onClick={() => copyDealName(activeDeal.item_name || activeDeal.display_name)}
                >
                  <Copy size={13} />
                </button>
              </RichTooltip>
              <RichTooltip placement="bottom" title="Обновить стакан" body="Загрузить свежий список лотов прямо сейчас.">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-icon"
                  onClick={() => handleInspectOrderBook(activeDeal)}
                >
                  <RefreshCw size={13} />
                </button>
              </RichTooltip>
              <RichTooltip placement="bottom" title="Закрыть стакан (Esc)">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-icon"
                  onClick={() => setActiveDeal(null)}
                >
                  <X size={15} />
                </button>
              </RichTooltip>
            </div>
          </div>

          <div
            style={{
              padding: "8px 14px",
              borderBottom: "1px solid var(--border-subtle)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
            }}
          >
            <div className="segmented">
              <button
                type="button"
                className={`segmented-btn${orderBookTab === "book" ? " active" : ""}`}
                onClick={() => setOrderBookTab("book")}
              >
                Стакан ({orderBookData?.entries.length ?? 0})
              </button>
              <button
                type="button"
                className={`segmented-btn${orderBookTab === "history" ? " active" : ""}`}
                onClick={() => setOrderBookTab("history")}
              >
                История ({orderBookData?.history.length ?? 0})
              </button>
            </div>
            {onOpenMarketItem && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => onOpenMarketItem(activeDeal.item_id)}
              >
                <BarChart3 size={12} />
                <span>Рынок</span>
              </button>
            )}
          </div>

          <div className="drawer-body" style={{ padding: 0 }}>
            {orderBookLoading ? (
              <div
                style={{
                  padding: 32,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: 8,
                  color: "var(--text-muted)",
                }}
              >
                <Loader2 size={16} />
                <span>Загрузка стакана...</span>
              </div>
            ) : orderBookError ? (
              <div style={{ padding: 14 }}>
                <div className="pill pill-red" style={{ whiteSpace: "normal", borderRadius: 8 }}>
                  {orderBookError}
                </div>
              </div>
            ) : orderBookTab === "book" ? (
              <div>
                {orderBookData?.summary && (
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "1fr 1fr",
                      gap: 6,
                      padding: 10,
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div className="panel" style={{ padding: "6px 9px", backgroundColor: "var(--bg-app)" }}>
                      <div className="muted" style={{ fontSize: 10 }}>Мин. цена/шт</div>
                      <div className="mono text-copper" style={{ fontWeight: 700, fontSize: 12 }}>
                        {fmtRub(orderBookData.summary.min_unit)} ₽
                      </div>
                    </div>
                    <div className="panel" style={{ padding: "6px 9px", backgroundColor: "var(--bg-app)" }}>
                      <div className="muted" style={{ fontSize: 10 }}>Спред к 2-му</div>
                      <div className="mono" style={{ fontWeight: 700, fontSize: 12 }}>
                        {orderBookData.summary.spread_pct != null
                          ? `${orderBookData.summary.spread_pct.toFixed(1)}%`
                          : "—"}
                      </div>
                    </div>
                  </div>
                )}

                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Цена/шт</th>
                      <th className="num">Кол-во</th>
                      <th className="num">Итого</th>
                      <th className="num">Время</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(orderBookData?.entries || []).map((entry, idx) => (
                      <tr
                        key={idx}
                        style={{
                          background: entry.depth_ratio
                            ? `linear-gradient(90deg, rgba(122,162,247,0.12) ${Math.min(100, entry.depth_ratio * 100)}%, transparent ${Math.min(100, entry.depth_ratio * 100)}%)`
                            : undefined,
                        }}
                      >
                        <td className="mono">
                          <span className={entry.is_bid_only ? "text-amber" : entry.is_deal ? "text-green" : ""}>
                            {fmtRub(entry.unit_price)}
                          </span>
                          {entry.is_bid_only && (
                            <span className="pill pill-amber" style={{ marginLeft: 4, padding: "0 4px", fontSize: 9 }}>
                              ставка
                            </span>
                          )}
                        </td>
                        <td className="num mono">{entry.amount}</td>
                        <td className="num mono secondary">
                          {fmtCompactRub(entry.price)}
                        </td>
                        <td className="num muted" style={{ fontSize: 10.5 }}>
                          {entry.end_time_str || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Цена/шт</th>
                    <th className="num">Кол-во</th>
                    <th className="num">Когда</th>
                  </tr>
                </thead>
                <tbody>
                  {(orderBookData?.history || []).map((sale, idx) => (
                    <tr key={idx}>
                      <td className="mono">{fmtRub(sale.unit_price)} ₽</td>
                      <td className="num mono">{sale.amount}</td>
                      <td className="num muted" style={{ fontSize: 10.5 }}>
                        {sale.time_str && sale.time_ago
                          ? `${sale.time_str} · ${sale.time_ago}`
                          : sale.time_ago || sale.time_str || "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </aside>
      )}

      {/* Right Slide-Over Drawer: 3-Level Categories & Watchlist */}
      {showConfigDrawer && (
        <CategoryDrawer
          config={config}
          onConfigChange={onConfigChange}
          categoryTree={categoryTree}
          onClose={() => onDrawerOpenChange(false)}
          onInspectItemId={
            onOpenMarketItem ? (itemId) => onOpenMarketItem(itemId) : undefined
          }
          onShowToast={onShowToast}
        />
      )}
    </div>
  );
};

export default MonitorPage;
