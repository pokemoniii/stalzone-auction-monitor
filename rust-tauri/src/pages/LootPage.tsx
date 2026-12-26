import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  ClipboardCopy,
  ClipboardPaste,
  Crop,
  Download,
  FileText,
  Image as ImageIcon,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Settings,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import {
  downloadLootIcons,
  fmtRub,
  getLootState,
  isTauriEnv,
  onLootIconProgress,
  recognizeLootImage,
  searchLootCatalog,
  setUserVendorPrice,
  valuateLootEntries,
} from "../api";
import { ItemIcon } from "../components/ItemIcon";
import type {
  LootEntry,
  LootIconProgressEvent,
  LootItemInfo,
  LootStateDto,
  LootSummary,
  MonitorConfig,
} from "../types";

export interface LootPageProps {
  config: MonitorConfig;
  onConfigChange: (config: MonitorConfig) => void;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
}

const QUALITY_LABELS: Record<
  number,
  {
    label: string;
    color: string;
    rowBg: string;
    badgeBg: string;
    badgeText: string;
    iconBg: string;
  }
> = {
  0: {
    label: "Обычный",
    color: "#cbd5e1",
    rowBg: "rgba(148, 163, 184, 0.14)",
    badgeBg: "rgba(148, 163, 184, 0.28)",
    badgeText: "#f1f5f9",
    iconBg: "rgba(148, 163, 184, 0.22)",
  },
  1: {
    label: "Необычный",
    color: "#4ade80",
    rowBg: "rgba(34, 197, 94, 0.18)",
    badgeBg: "rgba(34, 197, 94, 0.34)",
    badgeText: "#dcfce7",
    iconBg: "rgba(34, 197, 94, 0.26)",
  },
  2: {
    label: "Особый",
    color: "#60a5fa",
    rowBg: "rgba(59, 130, 246, 0.20)",
    badgeBg: "rgba(59, 130, 246, 0.36)",
    badgeText: "#dbeafe",
    iconBg: "rgba(59, 130, 246, 0.28)",
  },
  3: {
    label: "Редкий",
    color: "#c084fc",
    rowBg: "rgba(168, 85, 247, 0.22)",
    badgeBg: "rgba(168, 85, 247, 0.38)",
    badgeText: "#f3e8ff",
    iconBg: "rgba(168, 85, 247, 0.30)",
  },
  4: {
    label: "Исключительный",
    color: "#f87171",
    rowBg: "rgba(239, 68, 68, 0.22)",
    badgeBg: "rgba(239, 68, 68, 0.40)",
    badgeText: "#fee2e2",
    iconBg: "rgba(239, 68, 68, 0.32)",
  },
  5: {
    label: "Легендарный",
    color: "#facc15",
    rowBg: "rgba(234, 179, 8, 0.24)",
    badgeBg: "rgba(234, 179, 8, 0.42)",
    badgeText: "#fef9c3",
    iconBg: "rgba(234, 179, 8, 0.34)",
  },
};

const CHANNEL_META: Record<string, { label: string; pillClass: string; borderColor: string }> = {
  auction: { label: "🏛 Аукцион", pillClass: "pill-green", borderColor: "var(--green-soft)" },
  fence: { label: "🏪 Скупщик", pillClass: "pill-amber", borderColor: "var(--amber-soft)" },
  personal: { label: "🔒 Личный", pillClass: "", borderColor: "var(--text-muted)" },
  unknown: { label: "❓ Неизвестно", pillClass: "pill-red", borderColor: "var(--red-soft)" },
};

type ChannelFilter = "all" | "auction" | "fence" | "other";

function makeUid(): string {
  return `loot_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error("Ошибка чтения файла"));
    reader.readAsDataURL(file);
  });
}

function stripDataUrlPrefix(dataUrl: string): string {
  const idx = dataUrl.indexOf(",");
  return idx >= 0 ? dataUrl.slice(idx + 1) : dataUrl;
}

function buildFallbackReport(entries: LootEntry[], summary: LootSummary): string {
  const lines: string[] = [
    "=== Отчёт по луту (STALZONE) ===",
    `Позиций: ${summary.total_entries} (шт: ${summary.total_items})`,
    `Итого (оптимально): ${fmtRub(summary.grand_total)} ₽`,
    `Аукцион (чистыми): ${fmtRub(summary.auction_total)} ₽`,
    `Скупщик: ${fmtRub(summary.fence_total)} ₽`,
    "",
  ];
  for (const e of entries) {
    const ch = CHANNEL_META[e.sell_channel || "unknown"]?.label || "Неизвестно";
    lines.push(
      `• ${e.name} ×${e.quantity} — ${ch} — ${fmtRub(
        e.chosen_total ?? (e.chosen_unit ?? 0) * e.quantity
      )} ₽`
    );
  }
  return lines.join("\n");
}

function computeLocalSummary(entries: LootEntry[]): LootSummary {
  let totalItems = 0;
  let recognizedCount = 0;
  let auctionTotal = 0;
  let fenceTotal = 0;
  let grandTotal = 0;

  for (const e of entries) {
    const qty = Math.max(0, e.quantity || 0);
    totalItems += qty;
    if (e.item_id) recognizedCount += 1;
    const aucUnit = e.auction_net_unit ?? e.auction_unit ?? 0;
    const venUnit = e.vendor_unit ?? 0;
    auctionTotal += aucUnit * qty;
    fenceTotal += venUnit * qty;
    const chosen =
      e.chosen_total != null
        ? e.chosen_total
        : (e.chosen_unit != null ? e.chosen_unit : Math.max(aucUnit, venUnit)) * qty;
    grandTotal += chosen;
  }

  return {
    total_entries: entries.length,
    total_items: totalItems,
    recognized_count: recognizedCount,
    auction_total: auctionTotal,
    fence_total: fenceTotal,
    grand_total: grandTotal,
    total_weight: 0,
  };
}

export const LootPage: React.FC<LootPageProps> = ({
  config,
  onConfigChange,
  drawerOpen,
  onDrawerOpenChange,
}) => {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);

  // Image & ROI state
  const [imageDataUrl, setImageDataUrl] = useState<string | null>(null);
  const [imageSize, setImageSize] = useState<{ w: number; h: number } | null>(null);
  const [roi, setRoi] = useState<[number, number, number, number] | null>(null);
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);
  const [dragCurrent, setDragCurrent] = useState<{ x: number; y: number } | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);
  const [showOverlay, setShowOverlay] = useState(true);
  const [showGuide, setShowGuide] = useState(true);

  // Recognition & icon pack state
  const [lootState, setLootState] = useState<LootStateDto | null>(null);
  const [iconProgress, setIconProgress] = useState<LootIconProgressEvent | null>(null);
  const [downloadingIcons, setDownloadingIcons] = useState(false);
  const [recognizing, setRecognizing] = useState(false);
  const [valuating, setValuating] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedReport, setCopiedReport] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  // Filter state (mirrors qt_loot.py)
  const [channelFilter, setChannelFilter] = useState<ChannelFilter>("all");
  const [showUnrec, setShowUnrec] = useState(true);

  // Loot entries & summary
  const [entries, setEntries] = useState<LootEntry[]>([]);
  const [summary, setSummary] = useState<LootSummary | null>(null);
  const [reportText, setReportText] = useState("");
  const [selectedUid, setSelectedUid] = useState<string | null>(null);

  // Inline vendor price editing
  const [editingVendorUid, setEditingVendorUid] = useState<string | null>(null);
  const [editingVendorVal, setEditingVendorVal] = useState("");

  // Add/Replace item modal state
  const [pickerMode, setPickerMode] = useState<"add" | "replace" | null>(null);
  const [replaceUid, setReplaceUid] = useState<string | null>(null);
  const [pickerQuery, setPickerQuery] = useState("");
  const [pickerResults, setPickerResults] = useState<LootItemInfo[]>([]);
  const [pickerLoading, setPickerLoading] = useState(false);

  const engine = (config.loot_engine === "vision" ? "vision" : "local") as "local" | "vision";
  const minConfidence =
    typeof config.loot_min_confidence === "number" ? config.loot_min_confidence : 0.68;

  const refreshLootState = useCallback(async () => {
    if (!isTauriEnv()) return;
    try {
      const st = await getLootState();
      setLootState(st);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    refreshLootState();
    if (!isTauriEnv()) return;

    let cancelled = false;
    let unlisten: (() => void) | null = null;
    onLootIconProgress((payload) => {
      if (cancelled) return;
      setIconProgress(payload);
      if (payload.total > 0 && payload.done >= payload.total) {
        setDownloadingIcons(false);
        refreshLootState();
      }
    })
      .then((fn) => {
        if (cancelled) fn();
        else unlisten = fn;
      })
      .catch(() => {});

    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, [refreshLootState]);

  const loadImageFile = useCallback(async (file: File) => {
    if (!file.type.startsWith("image/")) {
      setErrorMsg("Пожалуйста, выберите файл изображения (PNG, JPG, BMP, WebP).");
      return;
    }
    setErrorMsg(null);
    try {
      const url = await fileToDataUrl(file);
      setImageDataUrl(url);
      setRoi(null);
      setImageSize(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const handlePasteFromClipboard = useCallback(async () => {
    try {
      if (navigator.clipboard?.read) {
        const items = await navigator.clipboard.read();
        for (const item of items) {
          const imgType = item.types.find((t) => t.startsWith("image/"));
          if (imgType) {
            const blob = await item.getType(imgType);
            await loadImageFile(new File([blob], "clipboard.png", { type: imgType }));
            return;
          }
        }
      }
      setErrorMsg("В буфере обмена нет изображения. Сделайте скриншот (Win+Shift+S) и нажмите Ctrl+V.");
    } catch {
      setErrorMsg("Нажмите Ctrl+V для вставки скриншота из буфера обмена.");
    }
  }, [loadImageFile]);

  // Global Ctrl+V clipboard paste listener for images
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      for (let i = 0; i < items.length; i += 1) {
        const item = items[i];
        if (item.type.startsWith("image/")) {
          const blob = item.getAsFile();
          if (blob) {
            e.preventDefault();
            loadImageFile(blob);
            return;
          }
        }
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [loadImageFile]);

  // Search catalog for picker modal
  useEffect(() => {
    if (!pickerMode) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      if (!isTauriEnv()) {
        setPickerResults([]);
        return;
      }
      setPickerLoading(true);
      try {
        const res = await searchLootCatalog(pickerQuery.trim(), 40);
        if (!cancelled) setPickerResults(Array.isArray(res) ? res : []);
      } catch {
        if (!cancelled) setPickerResults([]);
      } finally {
        if (!cancelled) setPickerLoading(false);
      }
    }, 180);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [pickerMode, pickerQuery]);

  const handleDownloadIcons = async () => {
    setErrorMsg(null);
    setDownloadingIcons(true);
    setIconProgress({ done: 0, total: 0, downloaded: 0, stage: "Загрузка иконок..." });
    try {
      await downloadLootIcons(true);
      await refreshLootState();
    } catch (err) {
      setErrorMsg(`Ошибка загрузки иконок: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setDownloadingIcons(false);
    }
  };

  const runValuation = useCallback(async (nextEntries: LootEntry[], forceRefresh = false) => {
    if (nextEntries.length === 0) {
      setSummary(null);
      setReportText("");
      return;
    }
    if (!isTauriEnv()) {
      const localSum = computeLocalSummary(nextEntries);
      setSummary(localSum);
      setReportText(buildFallbackReport(nextEntries, localSum));
      return;
    }
    setValuating(true);
    setErrorMsg(null);
    try {
      const res = await valuateLootEntries(nextEntries, forceRefresh);
      const withUids = (res.entries || nextEntries).map((e, idx) => ({
        ...e,
        uid: e.uid || nextEntries[idx]?.uid || makeUid(),
      }));
      setEntries(withUids);
      setSummary(res.summary || computeLocalSummary(withUids));
      setReportText(res.report || buildFallbackReport(withUids, res.summary));
    } catch (err) {
      setErrorMsg(`Ошибка оценки цен: ${err instanceof Error ? err.message : String(err)}`);
      const localSum = computeLocalSummary(nextEntries);
      setSummary(localSum);
    } finally {
      setValuating(false);
    }
  }, []);

  const handleRecognize = async () => {
    if (!imageDataUrl) {
      setErrorMsg("Сначала загрузите, перетащите или вставьте (Ctrl+V) скриншот.");
      return;
    }
    setErrorMsg(null);
    setRecognizing(true);
    try {
      const b64 = stripDataUrlPrefix(imageDataUrl);
      const res = await recognizeLootImage(b64, roi, engine === "vision");
      const detected = (res.entries || []).map((e) => ({
        ...e,
        uid: e.uid || makeUid(),
      }));
      setEntries(detected);
      if (detected.length > 0) {
        await runValuation(detected, false);
      } else {
        setSummary(null);
        setReportText("");
        setErrorMsg(
          "На скриншоте не удалось распознать предметы. Попробуйте обвести область рюкзака (ROI) или снизить порог уверенности."
        );
      }
    } catch (err) {
      setErrorMsg(`Ошибка распознавания: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setRecognizing(false);
    }
  };

  // ROI mouse handlers
  const getRelativePoint = (e: React.MouseEvent): { x: number; y: number } | null => {
    const el = overlayRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const y = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
    return { x, y };
  };

  const handleOverlayMouseDown = (e: React.MouseEvent) => {
    if (e.button !== 0 || !imageDataUrl) return;
    const pt = getRelativePoint(e);
    if (!pt) return;
    setDragStart(pt);
    setDragCurrent(pt);
  };

  const handleOverlayMouseMove = (e: React.MouseEvent) => {
    if (!dragStart) return;
    const pt = getRelativePoint(e);
    if (pt) setDragCurrent(pt);
  };

  const handleOverlayMouseUp = () => {
    if (!dragStart || !dragCurrent || !overlayRef.current || !imgRef.current) {
      setDragStart(null);
      setDragCurrent(null);
      return;
    }
    const rect = overlayRef.current.getBoundingClientRect();
    const natW = imgRef.current.naturalWidth;
    const natH = imgRef.current.naturalHeight;

    const x = Math.min(dragStart.x, dragCurrent.x);
    const y = Math.min(dragStart.y, dragCurrent.y);
    const w = Math.abs(dragCurrent.x - dragStart.x);
    const h = Math.abs(dragCurrent.y - dragStart.y);

    if (w >= 12 && h >= 12 && rect.width > 0 && rect.height > 0 && natW > 0 && natH > 0) {
      const sx = natW / rect.width;
      const sy = natH / rect.height;
      setRoi([Math.round(x * sx), Math.round(y * sy), Math.round(w * sx), Math.round(h * sy)]);
    }
    setDragStart(null);
    setDragCurrent(null);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) loadImageFile(file);
  };

  const handlePickItem = async (item: LootItemInfo) => {
    let next: LootEntry[];
    if (pickerMode === "replace" && replaceUid) {
      next = entries.map((e) =>
        e.uid === replaceUid
          ? {
              ...e,
              item_id: item.id,
              name: item.name_ru,
              vendor_unit: item.vendor_price ?? e.vendor_unit,
              confidence: 1,
              source: "manual",
            }
          : e
      );
    } else {
      const newEntry: LootEntry = {
        uid: makeUid(),
        item_id: item.id,
        name: item.name_ru,
        quantity: 1,
        quality: 0,
        upgrade_level: 0,
        confidence: 1,
        vendor_unit: item.vendor_price ?? null,
        source: "manual",
      };
      next = [...entries, newEntry];
    }
    setEntries(next);
    setPickerMode(null);
    setReplaceUid(null);
    setPickerQuery("");
    await runValuation(next, false);
  };

  const handleQuantityChange = (uid: string, qty: number) => {
    const safeQty = Math.max(1, Math.min(9999, Math.round(qty || 1)));
    const next = entries.map((e) => {
      if (e.uid !== uid) return e;
      const unit =
        e.chosen_unit != null
          ? e.chosen_unit
          : Math.max(e.auction_net_unit ?? e.auction_unit ?? 0, e.vendor_unit ?? 0);
      return {
        ...e,
        quantity: safeQty,
        chosen_total: unit > 0 ? unit * safeQty : null,
      };
    });
    setEntries(next);
    setSummary(computeLocalSummary(next));
  };

  const handleRemoveEntry = (uid: string) => {
    const next = entries.filter((e) => e.uid !== uid);
    setEntries(next);
    if (next.length === 0) {
      setSummary(null);
      setReportText("");
    } else {
      setSummary(computeLocalSummary(next));
    }
    if (selectedUid === uid) setSelectedUid(null);
  };

  const handleSaveVendorPrice = async (entry: LootEntry) => {
    const trimmed = editingVendorVal.trim();
    const parsed = trimmed === "" ? null : Number(trimmed.replace(/\s+/g, "").replace(",", "."));
    const price =
      parsed != null && Number.isFinite(parsed) && parsed >= 0 ? Math.round(parsed) : null;

    setEditingVendorUid(null);
    if (entry.item_id && isTauriEnv()) {
      try {
        await setUserVendorPrice(entry.item_id, price);
      } catch (err) {
        setErrorMsg(
          `Не удалось сохранить цену скупщика: ${err instanceof Error ? err.message : String(err)}`
        );
      }
    }
    const next = entries.map((e) => (e.uid === entry.uid ? { ...e, vendor_unit: price } : e));
    setEntries(next);
    await runValuation(next, false);
  };

  const handleCopyReport = async () => {
    const effectiveSummary = summary || computeLocalSummary(entries);
    const text = reportText || buildFallbackReport(entries, effectiveSummary);
    try {
      await navigator.clipboard.writeText(text);
      setCopiedReport(true);
      window.setTimeout(() => setCopiedReport(false), 2000);
    } catch {
      setErrorMsg("Не удалось скопировать отчёт в буфер обмена.");
    }
  };

  const handleClearAll = () => {
    setImageDataUrl(null);
    setImageSize(null);
    setRoi(null);
    setEntries([]);
    setSummary(null);
    setReportText("");
    setSelectedUid(null);
    setErrorMsg(null);
  };

  const filteredEntries = useMemo(() => {
    return entries.filter((e) => {
      if (!showUnrec && !e.item_id) return false;
      const ch = e.sell_channel || "unknown";
      if (channelFilter === "auction") return ch === "auction";
      if (channelFilter === "fence") return ch === "fence";
      if (channelFilter === "other") return ch !== "auction" && ch !== "fence";
      return true;
    });
  }, [entries, channelFilter, showUnrec]);

  const effectiveSummary = useMemo(
    () => summary || (entries.length > 0 ? computeLocalSummary(entries) : null),
    [summary, entries]
  );

  const auctionGain = effectiveSummary
    ? effectiveSummary.auction_total - effectiveSummary.fence_total
    : 0;

  const auctionCount = useMemo(
    () => entries.filter((e) => e.sell_channel === "auction").length,
    [entries]
  );
  const fenceCount = useMemo(
    () => entries.filter((e) => e.sell_channel === "fence").length,
    [entries]
  );
  const otherCount = useMemo(
    () => entries.filter((e) => e.sell_channel !== "auction" && e.sell_channel !== "fence").length,
    [entries]
  );

  const progressPct =
    iconProgress && iconProgress.total > 0
      ? Math.min(100, Math.round((iconProgress.done / iconProgress.total) * 100))
      : 0;

  const draftRect =
    dragStart && dragCurrent
      ? {
          left: Math.min(dragStart.x, dragCurrent.x),
          top: Math.min(dragStart.y, dragCurrent.y),
          width: Math.abs(dragCurrent.x - dragStart.x),
          height: Math.abs(dragCurrent.y - dragStart.y),
        }
      : null;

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
        {/* 1. Top Toolbar (mirrors qt_loot.py filterBar) */}
        <div
          style={{
            padding: "9px 12px",
            backgroundColor: "var(--bg-surface)",
            borderBottom: "1px solid var(--border-subtle)",
            display: "flex",
            alignItems: "center",
            gap: 8,
            flexWrap: "wrap",
            flexShrink: 0,
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept="image/*"
            style={{ display: "none" }}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) loadImageFile(f);
              e.target.value = "";
            }}
          />

          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={handlePasteFromClipboard}
            title="Вставить скриншот рюкзака из буфера обмена (Ctrl+V)"
          >
            <ClipboardPaste size={13} />
            Вставить скрин (Ctrl+V)
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => fileInputRef.current?.click()}
            title="Выбрать сохранённый скриншот с диска"
          >
            <Upload size={13} />
            Открыть файл
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={handleRecognize}
            disabled={!imageDataUrl || recognizing}
            title="Распознать предметы на загруженном скриншоте"
          >
            {recognizing ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
            {recognizing ? "Распознаю..." : "Пересчитать"}
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setPickerMode("add");
              setReplaceUid(null);
              setPickerQuery("");
            }}
            title="Добавить любой предмет из каталога без скриншота"
          >
            <Plus size={13} />
            Добавить вручную
          </button>

          {roi && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setRoi(null)}
              title="Убрать выделенную рамку и распознать весь скриншот"
            >
              <Crop size={13} />
              Сбросить область
            </button>
          )}

          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={handleClearAll}
            disabled={!imageDataUrl && entries.length === 0}
            title="Убрать скриншот и очистить список предметов"
          >
            <Trash2 size={13} />
            Очистить
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={handleDownloadIcons}
            disabled={downloadingIcons}
            title="Докачать и пересобрать базу иконок для локального распознавания"
            style={{ marginLeft: "auto" }}
          >
            {downloadingIcons ? <Loader2 size={13} className="spin" /> : <Download size={13} />}
            {downloadingIcons && iconProgress
              ? `${iconProgress.done}/${iconProgress.total || "?"}`
              : lootState
              ? `База: ${lootState.indexed_icons}/${lootState.total_open_world_icons}`
              : "Иконки"}
          </button>

          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setSettingsOpen(true)}
            title="Настройки распознавания (движок и порог)"
          >
            <Settings size={13} />
            Настройки
          </button>

          <span className="pill pill-blue" style={{ fontSize: 10.5 }}>
            {engine === "vision"
              ? `AI Vision · ${config.loot_vision_model || "gemini"}`
              : `Локально · порог ${Math.round(minConfidence * 100)}%`}
          </span>
        </div>

        {/* Icon Download Progress Bar */}
        {downloadingIcons && iconProgress && (
          <div
            style={{
              padding: "6px 14px",
              borderBottom: "1px solid var(--border-subtle)",
              backgroundColor: "var(--bg-surface-alt)",
              display: "flex",
              alignItems: "center",
              gap: 10,
              fontSize: 11,
              flexShrink: 0,
            }}
          >
            <span className="secondary">{iconProgress.stage || "Загрузка иконок..."}</span>
            <div className="progress-track" style={{ flex: 1 }}>
              <div className="progress-fill" style={{ width: `${progressPct}%` }} />
            </div>
            <span className="mono">{progressPct}%</span>
          </div>
        )}

        {/* 2. Body */}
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
          {/* Dismissible beginner guide banner (mirrors qt_loot.py InfoBanner) */}
          {showGuide && (
            <div
              className="panel"
              style={{
                padding: "8px 12px",
                display: "flex",
                alignItems: "center",
                gap: 10,
                backgroundColor: "var(--blue-bg)",
                borderColor: "var(--blue-border)",
                color: "var(--blue-soft)",
                fontSize: 11.5,
                flexShrink: 0,
              }}
            >
              <span style={{ fontWeight: 700, whiteSpace: "nowrap" }}>
                Как оценить лут за 5 секунд:
              </span>
              <span style={{ flex: 1, color: "var(--text-secondary)" }}>
                Сделайте скриншот рюкзака (Win+Shift+S), нажмите Ctrl+V или перетащите картинку
                слева — программа распознает лут и покажет, что выгоднее продать на Аукционе, а что
                сдать Скупщику.
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setShowGuide(false)}
                style={{ padding: 2 }}
              >
                <X size={13} />
              </button>
            </div>
          )}

          {/* Error Banner */}
          {errorMsg && (
            <div
              style={{
                padding: "8px 12px",
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--red-bg)",
                border: "1px solid var(--red-border)",
                color: "var(--red-soft)",
                fontSize: 12,
                display: "flex",
                alignItems: "center",
                gap: 8,
                flexShrink: 0,
              }}
            >
              <AlertCircle size={14} />
              <span style={{ flex: 1 }}>{errorMsg}</span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setErrorMsg(null)}
              >
                <X size={13} />
              </button>
            </div>
          )}

          {/* Main Horizontal Split (Left: Canvas Card, Right: KPIs + Filters + Table + Summary Banner) */}
          <div
            style={{
              flex: 1,
              minHeight: 0,
              display: "grid",
              gridTemplateColumns: "minmax(320px, 0.92fr) minmax(440px, 1.38fr)",
              gap: 12,
              overflow: "hidden",
            }}
          >
            {/* LEFT: Screenshot Canvas Card */}
            <section
              className="card"
              style={{
                display: "flex",
                flexDirection: "column",
                minHeight: 0,
                padding: "10px 12px",
                gap: 8,
                overflow: "hidden",
              }}
            >
              <div>
                <div style={{ fontWeight: 700, fontSize: 13 }}>Скриншот инвентаря</div>
                <div className="muted" style={{ fontSize: 10.5 }}>
                  Клик по ячейке выделяет строку в таблице • Протяните мышкой рамку, чтобы вырезать рюкзак
                </div>
              </div>

              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragOver(true);
                }}
                onDragLeave={() => setIsDragOver(false)}
                onDrop={handleDrop}
                style={{
                  flex: 1,
                  minHeight: 220,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  padding: 8,
                  borderRadius: "var(--radius-md)",
                  backgroundColor: isDragOver ? "var(--copper-bg)" : "var(--bg-input)",
                  border: isDragOver ? "2px dashed var(--copper)" : "1px solid var(--border-subtle)",
                  overflow: "auto",
                  position: "relative",
                }}
              >
                {!imageDataUrl ? (
                  <div
                    onClick={() => fileInputRef.current?.click()}
                    style={{
                      maxWidth: 320,
                      textAlign: "center",
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "center",
                      gap: 8,
                      padding: 24,
                      borderRadius: "var(--radius-lg)",
                      border: "1px dashed var(--border-strong)",
                      backgroundColor: "var(--bg-surface)",
                      cursor: "pointer",
                    }}
                  >
                    <ImageIcon size={28} className="text-copper" />
                    <div style={{ fontWeight: 700, fontSize: 13 }}>Загрузите скриншот лута</div>
                    <div className="muted" style={{ fontSize: 11.5, lineHeight: 1.4 }}>
                      Перетащите файл сюда, нажмите <strong>«Открыть файл»</strong> или вставьте{" "}
                      <span className="mono">Ctrl+V</span>.
                    </div>
                  </div>
                ) : (
                  <div
                    style={{
                      position: "relative",
                      display: "inline-block",
                      maxWidth: "100%",
                      userSelect: "none",
                    }}
                  >
                    <img
                      ref={imgRef}
                      src={imageDataUrl}
                      alt="Скриншот инвентаря"
                      draggable={false}
                      onLoad={(e) => {
                        const img = e.currentTarget;
                        setImageSize({ w: img.naturalWidth, h: img.naturalHeight });
                      }}
                      style={{
                        display: "block",
                        maxWidth: "100%",
                        maxHeight: "calc(100vh - 280px)",
                        borderRadius: 5,
                      }}
                    />

                    <div
                      ref={overlayRef}
                      onMouseDown={handleOverlayMouseDown}
                      onMouseMove={handleOverlayMouseMove}
                      onMouseUp={handleOverlayMouseUp}
                      onMouseLeave={handleOverlayMouseUp}
                      style={{
                        position: "absolute",
                        inset: 0,
                        cursor: "crosshair",
                        borderRadius: 5,
                        overflow: "hidden",
                      }}
                    >
                      {roi && imageSize && imageSize.w > 0 && imageSize.h > 0 && (
                        <div
                          style={{
                            position: "absolute",
                            left: `${(roi[0] / imageSize.w) * 100}%`,
                            top: `${(roi[1] / imageSize.h) * 100}%`,
                            width: `${(roi[2] / imageSize.w) * 100}%`,
                            height: `${(roi[3] / imageSize.h) * 100}%`,
                            border: "2px dashed var(--copper)",
                            backgroundColor: "rgba(229, 169, 107, 0.12)",
                            pointerEvents: "none",
                          }}
                        />
                      )}

                      {draftRect && (
                        <div
                          style={{
                            position: "absolute",
                            left: draftRect.left,
                            top: draftRect.top,
                            width: draftRect.width,
                            height: draftRect.height,
                            border: "2px solid var(--copper-soft)",
                            backgroundColor: "rgba(243, 197, 145, 0.18)",
                            pointerEvents: "none",
                          }}
                        />
                      )}

                      {showOverlay &&
                        imageSize &&
                        imageSize.w > 0 &&
                        imageSize.h > 0 &&
                        entries.map((entry) => {
                          if (!entry.bbox) return null;
                          const [bx, by, bw, bh] = entry.bbox;
                          const isSel = entry.uid === selectedUid;
                          const chMeta =
                            CHANNEL_META[entry.sell_channel || "unknown"] || CHANNEL_META.unknown;
                          return (
                            <div
                              key={entry.uid}
                              onMouseDown={(e) => {
                                e.stopPropagation();
                                setSelectedUid(entry.uid || null);
                              }}
                              title={`${entry.name} ×${entry.quantity}`}
                              style={{
                                position: "absolute",
                                left: `${(bx / imageSize.w) * 100}%`,
                                top: `${(by / imageSize.h) * 100}%`,
                                width: `${(bw / imageSize.w) * 100}%`,
                                height: `${(bh / imageSize.h) * 100}%`,
                                border: `${isSel ? 2.5 : 1.5}px solid ${chMeta.borderColor}`,
                                backgroundColor: isSel
                                  ? "rgba(229, 169, 107, 0.18)"
                                  : "transparent",
                                boxSizing: "border-box",
                                cursor: "pointer",
                              }}
                            />
                          );
                        })}
                    </div>
                  </div>
                )}
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  fontSize: 11,
                }}
              >
                <label
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    cursor: "pointer",
                    whiteSpace: "nowrap",
                    color: "var(--text-secondary)",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={showOverlay}
                    onChange={(e) => setShowOverlay(e.target.checked)}
                  />
                  Подсветка ячеек
                </label>
                <span className="muted" style={{ fontSize: 10.5 }}>
                  {roi
                    ? `Область: ${roi[2]}×${roi[3]} px`
                    : "Если на скрине весь экран — просто обведите мышкой область рюкзака"}
                </span>
              </div>
            </section>

            {/* RIGHT: 4 KPI Cards, Channel Filter Pills, Table, Summary Banner (mirrors qt_loot.py) */}
            <section
              style={{
                display: "flex",
                flexDirection: "column",
                minHeight: 0,
                gap: 10,
                overflow: "hidden",
              }}
            >
              {/* 4 KPI Cards matching qt_loot.py */}
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(4, minmax(0, 1fr))",
                  gap: 8,
                  flexShrink: 0,
                }}
              >
                <LootKpi
                  label="ИТОГО ЛУТ"
                  value={effectiveSummary ? `${fmtRub(effectiveSummary.grand_total)} ₽` : "0 ₽"}
                  sub={
                    effectiveSummary
                      ? `${effectiveSummary.total_entries} поз. · ${effectiveSummary.total_items} шт`
                      : "—"
                  }
                  tone="blue"
                />
                <LootKpi
                  label="🏛 НА АУКЦИОН"
                  value={effectiveSummary ? `${fmtRub(effectiveSummary.auction_total)} ₽` : "0 ₽"}
                  sub={`${auctionCount} поз. (чистыми)`}
                  tone="green"
                />
                <LootKpi
                  label="🏪 СКУПЩИКУ (NPC)"
                  value={effectiveSummary ? `${fmtRub(effectiveSummary.fence_total)} ₽` : "0 ₽"}
                  sub={`${fenceCount} поз. (без комиссии)`}
                  tone="amber"
                />
                <LootKpi
                  label="⚖ ВЕС / ПРОЧЕЕ"
                  value={
                    effectiveSummary?.total_weight != null &&
                    Number.isFinite(effectiveSummary.total_weight)
                      ? `${effectiveSummary.total_weight.toFixed(1)} кг`
                      : "0.0 кг"
                  }
                  sub={`Прочее/личное: ${otherCount} поз.`}
                  tone="default"
                />
              </div>

              {/* Filter + Actions row matching qt_loot.py */}
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  flexWrap: "wrap",
                  flexShrink: 0,
                }}
              >
                {(
                  [
                    { key: "all", label: "Все" },
                    { key: "auction", label: "🏛 Аукцион" },
                    { key: "fence", label: "🏪 Скупщик" },
                    { key: "other", label: "🔒 Прочее" },
                  ] as const
                ).map((f) => (
                  <button
                    key={f.key}
                    type="button"
                    className={`btn btn-sm ${channelFilter === f.key ? "btn-primary" : ""}`}
                    onClick={() => setChannelFilter(f.key)}
                  >
                    {f.label}
                  </button>
                ))}

                <label
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    fontSize: 11.5,
                    color: "var(--text-secondary)",
                    cursor: "pointer",
                    marginLeft: 4,
                  }}
                >
                  <input
                    type="checkbox"
                    checked={showUnrec}
                    onChange={(e) => setShowUnrec(e.target.checked)}
                  />
                  Нераспознанные
                </label>

                <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => runValuation(entries, true)}
                    disabled={entries.length === 0 || valuating}
                  >
                    {valuating ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
                    Обновить цены
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={handleCopyReport}
                    disabled={entries.length === 0}
                  >
                    {copiedReport ? (
                      <Check size={13} className="text-green" />
                    ) : (
                      <ClipboardCopy size={13} />
                    )}
                    {copiedReport ? "Скопировано" : "Копировать отчёт"}
                  </button>
                </div>
              </div>

              {/* Busy bar */}
              {(recognizing || valuating) && (
                <div className="progress-track" style={{ height: 4, flexShrink: 0 }}>
                  <div className="progress-fill" style={{ width: "65%" }} />
                </div>
              )}

              {/* Table or Empty State Card */}
              <div
                className="panel"
                style={{ flex: 1, minHeight: 0, overflow: "auto", display: "flex", flexDirection: "column" }}
              >
                {filteredEntries.length === 0 ? (
                  <div className="page-stub" style={{ flex: 1, padding: 28 }}>
                    <div className="page-stub-card" style={{ maxWidth: 420 }}>
                      <div style={{ fontSize: 28 }}>🎒</div>
                      <div style={{ fontWeight: 700, fontSize: 14, color: "var(--text-primary)" }}>
                        Список лута пока пуст
                      </div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        Вставьте скриншот рюкзака из буфера (Ctrl+V), перетащите файл слева или
                        добавьте предметы вручную.
                      </div>
                      <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={handlePasteFromClipboard}
                        >
                          📋 Вставить скрин (Ctrl+V)
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            setPickerMode("add");
                            setReplaceUid(null);
                            setPickerQuery("");
                          }}
                        >
                          ➕ Добавить вручную
                        </button>
                      </div>
                    </div>
                  </div>
                ) : (
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Предмет</th>
                        <th style={{ width: 96 }}>Вариант</th>
                        <th style={{ width: 68 }}>Кол-во</th>
                        <th className="num" style={{ width: 96 }}>
                          Аукцион (чист.)
                        </th>
                        <th className="num" style={{ width: 96 }}>
                          Скупщик
                        </th>
                        <th style={{ width: 112 }}>Куда продать</th>
                        <th className="num" style={{ width: 100 }}>
                          Итого ₽
                        </th>
                        <th style={{ width: 58 }} />
                      </tr>
                    </thead>
                    <tbody>
                      {filteredEntries.map((entry) => {
                        const uid = entry.uid || "";
                        const isSel = uid === selectedUid;
                        const qMeta = QUALITY_LABELS[entry.quality || 0] || QUALITY_LABELS[0];
                        const chMeta =
                          CHANNEL_META[entry.sell_channel || "unknown"] || CHANNEL_META.unknown;
                        const aucNet = entry.auction_net_unit ?? entry.auction_unit ?? null;
                        const rowTotal =
                          entry.chosen_total != null
                            ? entry.chosen_total
                            : (entry.chosen_unit ??
                                Math.max(aucNet ?? 0, entry.vendor_unit ?? 0)) * entry.quantity;

                        return (
                          <tr
                            key={uid}
                            className={isSel ? "selected" : ""}
                            onClick={() => setSelectedUid(uid)}
                            style={{
                              backgroundColor: isSel ? undefined : qMeta.rowBg,
                              boxShadow: `inset 4px 0 0 ${qMeta.color}`,
                            }}
                          >
                            <td>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <div
                                  style={{
                                    padding: 2,
                                    borderRadius: 7,
                                    backgroundColor: qMeta.iconBg,
                                    border: `1.5px solid ${qMeta.color}`,
                                    display: "inline-flex",
                                    alignItems: "center",
                                    justifyContent: "center",
                                    flexShrink: 0,
                                  }}
                                >
                                  <ItemIcon
                                    itemId={entry.item_id}
                                    alt={entry.name}
                                    size={28}
                                    rarityColor={qMeta.color}
                                  />
                                </div>
                                <div style={{ minWidth: 0 }}>
                                  <div style={{ fontWeight: 700, fontSize: 12 }}>
                                    {entry.name}
                                  </div>
                                  {entry.confidence != null && (
                                    <div className="muted mono" style={{ fontSize: 10 }}>
                                      {Math.round(entry.confidence * 100)}%
                                    </div>
                                  )}
                                </div>
                              </div>
                            </td>

                            <td>
                              <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
                                <span
                                  style={{
                                    fontSize: 10.5,
                                    fontWeight: 700,
                                    padding: "2px 7px",
                                    borderRadius: 999,
                                    backgroundColor: qMeta.badgeBg,
                                    border: `1px solid ${qMeta.color}`,
                                    color: qMeta.badgeText,
                                    whiteSpace: "nowrap",
                                  }}
                                >
                                  {qMeta.label}
                                </span>
                                {entry.upgrade_level ? (
                                  <span
                                    className="pill pill-copper"
                                    style={{ fontSize: 9.5, padding: "0 4px" }}
                                  >
                                    +{entry.upgrade_level}
                                  </span>
                                ) : null}
                              </div>
                            </td>

                            <td onClick={(e) => e.stopPropagation()}>
                              <input
                                type="number"
                                className="input input-sm tabular"
                                min={1}
                                max={9999}
                                value={entry.quantity}
                                onChange={(e) =>
                                  handleQuantityChange(uid, Number(e.target.value))
                                }
                                style={{ width: 58, padding: "3px 5px", textAlign: "center" }}
                              />
                            </td>

                            <td className="num mono" style={{ fontSize: 11.5 }}>
                              {aucNet != null ? `${fmtRub(aucNet)} ₽` : "—"}
                            </td>

                            <td className="num" onClick={(e) => e.stopPropagation()}>
                              {editingVendorUid === uid ? (
                                <input
                                  type="text"
                                  className="input input-sm mono"
                                  autoFocus
                                  value={editingVendorVal}
                                  onChange={(e) => setEditingVendorVal(e.target.value)}
                                  onBlur={() => handleSaveVendorPrice(entry)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") handleSaveVendorPrice(entry);
                                    if (e.key === "Escape") setEditingVendorUid(null);
                                  }}
                                  style={{ width: 80, textAlign: "right", padding: "3px 6px" }}
                                />
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setEditingVendorUid(uid);
                                    setEditingVendorVal(
                                      entry.vendor_unit != null ? String(entry.vendor_unit) : ""
                                    );
                                  }}
                                  title="Нажмите, чтобы вписать цену скупщика вручную"
                                  className="mono"
                                  style={{
                                    background: "transparent",
                                    border: "none",
                                    color:
                                      entry.vendor_unit != null
                                        ? "var(--amber-soft)"
                                        : "var(--text-muted)",
                                    cursor: "pointer",
                                    fontSize: 11.5,
                                    padding: "2px 4px",
                                  }}
                                >
                                  {entry.vendor_unit != null
                                    ? `${fmtRub(entry.vendor_unit)} ₽`
                                    : "Вписать"}
                                </button>
                              )}
                            </td>

                            <td>
                              <span className={`pill ${chMeta.pillClass}`} style={{ fontSize: 10 }}>
                                {chMeta.label}
                              </span>
                            </td>

                            <td className="num mono" style={{ fontWeight: 700, fontSize: 12 }}>
                              {rowTotal > 0 ? `${fmtRub(rowTotal)} ₽` : "—"}
                            </td>

                            <td onClick={(e) => e.stopPropagation()}>
                              <div style={{ display: "inline-flex", gap: 2 }}>
                                <button
                                  type="button"
                                  className="btn btn-ghost btn-sm"
                                  onClick={() => {
                                    setPickerMode("replace");
                                    setReplaceUid(uid);
                                    setPickerQuery("");
                                  }}
                                  title="Заменить предмет"
                                  style={{ padding: 3 }}
                                >
                                  ✎
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-ghost btn-sm"
                                  onClick={() => handleRemoveEntry(uid)}
                                  title="Удалить строку"
                                  style={{ padding: 3 }}
                                >
                                  ✕
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>

              {/* Recommendation Summary Banner (mirrors qt_loot.py _summary_banner) */}
              <div
                className="panel"
                style={{
                  padding: "9px 14px",
                  fontSize: 12,
                  color: "var(--text-secondary)",
                  flexShrink: 0,
                }}
              >
                {!effectiveSummary ? (
                  "Загрузите скриншот или добавьте предметы вручную для расчёта стоимости."
                ) : (
                  <>
                    Итого: <strong className="text-copper">{fmtRub(effectiveSummary.grand_total)} ₽</strong>
                    {"  •  "}
                    Аукцион: <strong className="text-green">{fmtRub(effectiveSummary.auction_total)} ₽</strong>
                    {"  •  "}
                    Скупщик: <strong className="text-amber">{fmtRub(effectiveSummary.fence_total)} ₽</strong>
                    {auctionGain !== 0 && (
                      <>
                        {"  •  "}
                        Выгода аукциона:{" "}
                        <strong className={auctionGain > 0 ? "text-green" : "text-red"}>
                          {auctionGain > 0 ? "+" : ""}
                          {fmtRub(auctionGain)} ₽
                        </strong>
                      </>
                    )}
                  </>
                )}
              </div>
            </section>
          </div>
        </div>
      </div>

      {/* Collapsible Drawer: Text Report Preview */}
      {drawerOpen && (
        <aside className="drawer" style={{ width: 300, flexShrink: 0 }}>
          <div className="drawer-header">
            <div style={{ display: "flex", alignItems: "center", gap: 7, fontWeight: 700, fontSize: 13 }}>
              <FileText size={14} className="text-copper" />
              Текстовый отчёт
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => onDrawerOpenChange(false)}
            >
              <X size={14} />
            </button>
          </div>
          <div className="drawer-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <textarea
              className="textarea mono"
              readOnly
              value={
                reportText ||
                (effectiveSummary
                  ? buildFallbackReport(entries, effectiveSummary)
                  : "Отчёт появится после распознавания или добавления предметов.")
              }
              style={{ flex: 1, minHeight: 240, fontSize: 11.5, resize: "none" }}
            />
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleCopyReport}
              disabled={entries.length === 0}
            >
              <ClipboardCopy size={13} />
              {copiedReport ? "Скопировано!" : "Копировать отчёт"}
            </button>
          </div>
        </aside>
      )}

      {/* Recognition Settings Modal (mirrors qt_loot.py settings dialog) */}
      {settingsOpen && (
        <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <Settings size={15} className="text-copper" />
                Настройки распознавания лута
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setSettingsOpen(false)}
              >
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <div className="form-field">
                <label className="form-label">Способ распознавания:</label>
                <div className="segmented">
                  <button
                    type="button"
                    className={`segmented-btn ${engine === "local" ? "active" : ""}`}
                    onClick={() => onConfigChange({ ...config, loot_engine: "local" })}
                  >
                    Локальный (Rust)
                  </button>
                  <button
                    type="button"
                    className={`segmented-btn ${engine === "vision" ? "active" : ""}`}
                    onClick={() => onConfigChange({ ...config, loot_engine: "vision" })}
                  >
                    AI Vision API
                  </button>
                </div>
              </div>

              <div className="form-field">
                <label className="form-label">
                  Точность совпадения: <strong className="mono">{Math.round(minConfidence * 100)}%</strong>
                </label>
                <input
                  type="range"
                  min={0.3}
                  max={0.95}
                  step={0.01}
                  value={minConfidence}
                  onChange={(e) =>
                    onConfigChange({
                      ...config,
                      loot_min_confidence: Number(e.target.value),
                    })
                  }
                />
              </div>

              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={handleDownloadIcons}
                  disabled={downloadingIcons}
                >
                  <Download size={13} />
                  Пересобрать индекс иконок
                </button>
              </div>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => setSettingsOpen(false)}
              >
                Готово
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Searchable Add/Replace Item Modal */}
      {pickerMode && (
        <div className="modal-backdrop" onClick={() => setPickerMode(null)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <Search size={15} className="text-copper" />
                {pickerMode === "replace" ? "Заменить предмет" : "Добавить предмет"}
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setPickerMode(null)}
              >
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <div style={{ position: "relative" }}>
                <Search
                  size={14}
                  className="muted"
                  style={{
                    position: "absolute",
                    left: 10,
                    top: "50%",
                    transform: "translateY(-50%)",
                    pointerEvents: "none",
                  }}
                />
                <input
                  className="input"
                  autoFocus
                  value={pickerQuery}
                  onChange={(e) => setPickerQuery(e.target.value)}
                  placeholder="Введите название предмета (например: Копыто, Осколок, Аммиак)..."
                  style={{ paddingLeft: 32 }}
                />
              </div>

              <div
                style={{
                  maxHeight: 340,
                  overflow: "auto",
                  display: "flex",
                  flexDirection: "column",
                  gap: 4,
                }}
              >
                {pickerLoading ? (
                  <div className="muted" style={{ padding: 20, textAlign: "center", fontSize: 12 }}>
                    <Loader2 size={15} className="spin" style={{ verticalAlign: "-3px", marginRight: 6 }} />
                    Поиск по каталогу...
                  </div>
                ) : pickerResults.length === 0 ? (
                  <div className="muted" style={{ padding: 20, textAlign: "center", fontSize: 12 }}>
                    {isTauriEnv()
                      ? "Ничего не найдено. Попробуйте другой запрос."
                      : "Каталог доступен при запуске через Tauri."}
                  </div>
                ) : (
                  pickerResults.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className="card"
                      onClick={() => handlePickItem(item)}
                      style={{
                        padding: "7px 10px",
                        display: "flex",
                        alignItems: "center",
                        gap: 10,
                        textAlign: "left",
                        cursor: "pointer",
                        width: "100%",
                      }}
                    >
                      <ItemIcon itemId={item.id} alt={item.name_ru} size={28} />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontWeight: 600, fontSize: 12.5 }}>{item.name_ru}</div>
                        <div className="muted" style={{ fontSize: 10.5 }}>
                          {item.category_ru || item.category || "Предмет"}
                          {item.is_personal ? " • Персональный" : ""}
                        </div>
                      </div>
                      {item.vendor_price != null && (
                        <span className="mono text-amber" style={{ fontSize: 11.5 }}>
                          {fmtRub(item.vendor_price)} ₽
                        </span>
                      )}
                    </button>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

const LootKpi: React.FC<{
  label: string;
  value: string;
  sub: string;
  tone?: "default" | "blue" | "green" | "amber";
}> = ({ label, value, sub, tone = "default" }) => {
  const color =
    tone === "blue"
      ? "var(--blue-soft)"
      : tone === "green"
      ? "var(--green-soft)"
      : tone === "amber"
      ? "var(--amber-soft)"
      : "var(--text-primary)";

  return (
    <div
      className="card"
      style={{
        padding: "8px 10px",
        display: "flex",
        flexDirection: "column",
        gap: 2,
      }}
    >
      <div className="muted" style={{ fontSize: 10, fontWeight: 700, letterSpacing: "0.03em" }}>
        {label}
      </div>
      <div className="tabular" style={{ fontSize: 15, fontWeight: 700, color }}>
        {value}
      </div>
      <div className="muted" style={{ fontSize: 10 }}>
        {sub}
      </div>
    </div>
  );
};

export default LootPage;
