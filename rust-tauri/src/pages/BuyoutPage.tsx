import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  ClipboardList,
  Copy,
  CopyPlus,
  Edit3,
  Handshake,
  Info,
  Megaphone,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import {
  fetchBuyoutPrices,
  fmtRub,
  getBuyoutLists,
  isTauriEnv,
  parseBuyoutBulkText,
  recalcBuyoutList,
  saveBuyoutLists,
  searchCatalog,
} from "../api";
import { ItemIcon } from "../components/ItemIcon";
import type {
  BuyoutCalcResponse,
  BuyoutItem,
  BuyoutList,
  BuyoutSummary,
  ItemInfo,
  MonitorConfig,
} from "../types";

export interface BuyoutPageProps {
  config: MonitorConfig;
  drawerOpen: boolean;
  onDrawerOpenChange: (open: boolean) => void;
}

const QUALITY_LABELS: { value: number; label: string; short: string; color: string }[] = [
  { value: 0, label: "Обычный", short: "Обычн.", color: "var(--rarity-default)" },
  { value: 1, label: "Необычный", short: "Необ.", color: "var(--rarity-newbie)" },
  { value: 2, label: "Особый", short: "Особый", color: "var(--rarity-stalker)" },
  { value: 3, label: "Редкий", short: "Редк.", color: "var(--rarity-veteran)" },
  { value: 4, label: "Исключительный", short: "Искл.", color: "var(--rarity-master)" },
  { value: 5, label: "Легендарный", short: "Лег.", color: "var(--rarity-legend)" },
];

const ROUNDING_OPTIONS: { value: string; label: string }[] = [
  { value: "auto", label: "Авто (вниз)" },
  { value: "none", label: "Точно (до 1 ₽)" },
  { value: "100", label: "До 100 ₽" },
  { value: "500", label: "До 500 ₽" },
  { value: "1000", label: "До 1к ₽" },
  { value: "5000", label: "До 5к ₽" },
  { value: "10000", label: "До 10к ₽" },
];

const DISCOUNT_PRESETS = [10, 15, 20, 25];

function makeId(prefix = "list"): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}_${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
}

function createDefaultList(name = "Основная скупка"): BuyoutList {
  return {
    id: makeId("buyout"),
    name,
    margin_mode: "from_auction",
    default_discount_pct: 15,
    rounding_mode: "auto",
    chat_prefix: "Скупаю:",
    chat_suffix: "в ЛС",
    compact_chat: false,
    items: [],
    updated_at: new Date().toISOString(),
  };
}

function emptySummary(): BuyoutSummary {
  return {
    total_items: 0,
    total_qty: 0,
    total_buyout: 0,
    total_market_value: 0,
    total_sell_net: 0,
    total_net_profit: 0,
    avg_margin_pct: 0,
  };
}

function safeNum(val: unknown, fallback = 0): number {
  const n = typeof val === "number" ? val : Number(val);
  return Number.isFinite(n) ? n : fallback;
}

function safeFixed(val: unknown, digits = 1): string {
  const n = safeNum(val, 0);
  return n.toFixed(digits);
}

function normalizeBuyoutItem(raw: unknown): BuyoutItem {
  const obj = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const itemId =
    typeof obj.item_id === "string"
      ? obj.item_id
      : typeof obj.id === "string"
        ? obj.id
        : "";
  const name =
    typeof obj.name === "string" && obj.name
      ? obj.name
      : typeof obj.name_ru === "string" && obj.name_ru
        ? obj.name_ru
        : itemId || "Предмет";
  const qty = Math.max(1, Math.round(safeNum(obj.quantity ?? obj.amount, 1)));
  return {
    ...(obj as BuyoutItem),
    id:
      typeof obj.id === "string" && obj.id
        ? obj.id
        : typeof obj.entry_id === "string" && obj.entry_id
          ? obj.entry_id
          : makeId("item"),
    item_id: itemId,
    name,
    display_name:
      typeof obj.display_name === "string" && obj.display_name
        ? obj.display_name
        : name,
    quantity: qty,
    quality:
      obj.quality === null || obj.quality === undefined
        ? typeof obj.qlt === "number"
          ? obj.qlt
          : null
        : safeNum(obj.quality, 0),
    upgrade_level:
      obj.upgrade_level === null || obj.upgrade_level === undefined
        ? typeof obj.ptn === "number"
          ? obj.ptn
          : null
        : safeNum(obj.upgrade_level, 0),
    manual_ref_unit:
      typeof obj.manual_ref_unit === "number" && Number.isFinite(obj.manual_ref_unit)
        ? obj.manual_ref_unit
        : null,
    discount_override_pct:
      typeof obj.discount_override_pct === "number" && Number.isFinite(obj.discount_override_pct)
        ? obj.discount_override_pct
        : null,
  };
}

function normalizeBuyoutList(raw: unknown): BuyoutList {
  if (!raw || typeof raw !== "object") return createDefaultList();
  const obj = raw as Record<string, unknown>;
  const id =
    typeof obj.id === "string" && obj.id
      ? obj.id
      : typeof obj.list_id === "string" && obj.list_id
        ? obj.list_id
        : makeId("buyout");
  const itemsRaw = Array.isArray(obj.items) ? obj.items : [];
  return {
    ...(obj as Partial<BuyoutList>),
    id,
    name: typeof obj.name === "string" && obj.name ? obj.name : "Список скупки",
    margin_mode:
      typeof obj.margin_mode === "string" && obj.margin_mode
        ? obj.margin_mode
        : typeof obj.discount_mode === "string" && obj.discount_mode
          ? obj.discount_mode
          : "from_auction",
    default_discount_pct: safeNum(obj.default_discount_pct ?? obj.discount_pct, 15),
    rounding_mode:
      typeof obj.rounding_mode === "string" && obj.rounding_mode
        ? obj.rounding_mode
        : "auto",
    chat_prefix:
      typeof obj.chat_prefix === "string" ? obj.chat_prefix : "Скупаю:",
    chat_suffix:
      typeof obj.chat_suffix === "string" ? obj.chat_suffix : "в ЛС",
    compact_chat: Boolean(obj.compact_chat ?? obj.chat_compact ?? false),
    items: itemsRaw.map(normalizeBuyoutItem),
    updated_at:
      typeof obj.updated_at === "string" ? obj.updated_at : new Date().toISOString(),
  };
}

function normalizeBuyoutSummary(raw: unknown): BuyoutSummary {
  if (!raw || typeof raw !== "object") return emptySummary();
  const obj = raw as Record<string, unknown>;
  return {
    total_items: safeNum(obj.total_items ?? obj.total_positions, 0),
    total_qty: safeNum(obj.total_qty ?? obj.total_units, 0),
    total_buyout: safeNum(obj.total_buyout ?? obj.total_buy_cost, 0),
    total_market_value: safeNum(obj.total_market_value ?? obj.total_sell_gross, 0),
    total_sell_net: safeNum(obj.total_sell_net ?? obj.total_market_value ?? obj.total_sell_gross, 0),
    total_net_profit: safeNum(obj.total_net_profit ?? obj.total_profit, 0),
    avg_margin_pct: safeNum(obj.avg_margin_pct ?? obj.total_roi_pct, 0),
  };
}

function qualityColor(q?: number | null): string {
  const found = QUALITY_LABELS.find((x) => x.value === (q ?? 0));
  return found ? found.color : "var(--text-secondary)";
}

export const BuyoutPage: React.FC<BuyoutPageProps> = ({ config }) => {
  const [lists, setLists] = useState<BuyoutList[]>([]);
  const [activeListId, setActiveListId] = useState<string>("");
  const [calcResult, setCalcResult] = useState<BuyoutCalcResponse | null>(null);
  const [loadingLists, setLoadingLists] = useState<boolean>(true);
  const [fetchingPrices, setFetchingPrices] = useState<boolean>(false);
  const [showGuide, setShowGuide] = useState<boolean>(true);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedField, setCopiedField] = useState<"chat" | "pm" | null>(null);

  // Rename dialog
  const [renameOpen, setRenameOpen] = useState<boolean>(false);
  const [renameDraft, setRenameDraft] = useState<string>("");

  // Quick-add bar state (mirrors qt_buyout.py)
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [searchResults, setSearchResults] = useState<ItemInfo[]>([]);
  const [searchOpen, setSearchOpen] = useState<boolean>(false);
  const [searching, setSearching] = useState<boolean>(false);
  const [selectedItem, setSelectedItem] = useState<ItemInfo | null>(null);
  const [addQty, setAddQty] = useState<number>(1);
  const [addQlt, setAddQlt] = useState<number>(0);
  const [addPtn, setAddPtn] = useState<number>(0);
  const searchBoxRef = useRef<HTMLDivElement | null>(null);

  // Modals: Bulk Paste & Catalog Picker
  const [bulkOpen, setBulkOpen] = useState<boolean>(false);
  const [bulkText, setBulkText] = useState<string>("");
  const [parsingBulk, setParsingBulk] = useState<boolean>(false);

  const [catalogOpen, setCatalogOpen] = useState<boolean>(false);
  const [catalogQuery, setCatalogQuery] = useState<string>("");
  const [catalogResults, setCatalogResults] = useState<ItemInfo[]>([]);
  const [catalogLoading, setCatalogLoading] = useState<boolean>(false);

  // Manual auction ref override modal
  const [manualRefIdx, setManualRefIdx] = useState<number | null>(null);
  const [manualRefDraft, setManualRefDraft] = useState<string>("");

  const saveTimerRef = useRef<number | null>(null);
  const recalcTimerRef = useRef<number | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  const showNotice = useCallback((msg: string, isError = false) => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    if (isError) {
      setErrorMsg(msg);
      setStatusMsg(null);
    } else {
      setStatusMsg(msg);
      setErrorMsg(null);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setStatusMsg(null);
      setErrorMsg(null);
    }, 3200);
  }, []);

  const activeList = useMemo(
    () => lists.find((l) => l.id === activeListId) ?? lists[0] ?? null,
    [lists, activeListId]
  );

  // Load saved buyout lists on mount
  useEffect(() => {
    let cancelled = false;
    setLoadingLists(true);
    if (!isTauriEnv()) {
      const fallback = createDefaultList();
      setLists([fallback]);
      setActiveListId(fallback.id);
      setLoadingLists(false);
      return;
    }
    getBuyoutLists()
      .then((loaded) => {
        if (cancelled) return;
        const normalized =
          Array.isArray(loaded) && loaded.length > 0
            ? loaded.map(normalizeBuyoutList)
            : [createDefaultList()];
        setLists(normalized);
        setActiveListId(normalized[0].id);
      })
      .catch((err) => {
        if (cancelled) return;
        const fallback = createDefaultList();
        setLists([fallback]);
        setActiveListId(fallback.id);
        showNotice(`Не удалось загрузить списки: ${String(err)}`, true);
      })
      .finally(() => {
        if (!cancelled) setLoadingLists(false);
      });
    return () => {
      cancelled = true;
    };
  }, [showNotice]);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (searchBoxRef.current && !searchBoxRef.current.contains(e.target as Node)) {
        setSearchOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  useEffect(() => {
    return () => {
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      if (recalcTimerRef.current) window.clearTimeout(recalcTimerRef.current);
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    };
  }, []);

  const persistLists = useCallback(
    (nextLists: BuyoutList[], immediate = false) => {
      if (!isTauriEnv()) return;
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      const run = () => {
        saveBuyoutLists(nextLists).catch((err) => {
          showNotice(`Ошибка сохранения: ${String(err)}`, true);
        });
      };
      if (immediate) run();
      else saveTimerRef.current = window.setTimeout(run, 420);
    },
    [showNotice]
  );

  const runRecalc = useCallback(
    (targetList: BuyoutList, immediate = false) => {
      if (!isTauriEnv()) return;
      if (recalcTimerRef.current) window.clearTimeout(recalcTimerRef.current);
      const exec = () => {
        recalcBuyoutList(targetList, config.commission_pct)
          .then((res) => {
            if (!res || typeof res !== "object") return;
            setCalcResult({
              list: normalizeBuyoutList(res.list),
              summary: normalizeBuyoutSummary(res.summary),
              chat_spam: typeof res.chat_spam === "string" ? res.chat_spam : "",
              pm_offer: typeof res.pm_offer === "string" ? res.pm_offer : "",
            });
          })
          .catch(() => {});
      };
      if (immediate) exec();
      else recalcTimerRef.current = window.setTimeout(exec, 160);
    },
    [config.commission_pct]
  );

  useEffect(() => {
    if (!activeList) {
      setCalcResult(null);
      return;
    }
    runRecalc(activeList, true);
  }, [activeList?.id, config.commission_pct]); // eslint-disable-line react-hooks/exhaustive-deps

  const updateActiveList = useCallback(
    (updater: (prev: BuyoutList) => BuyoutList, recalcImmediate = false) => {
      if (!activeList) return;
      const updated = {
        ...updater(activeList),
        updated_at: new Date().toISOString(),
      };
      const nextLists = lists.map((l) => (l.id === activeList.id ? updated : l));
      setLists(nextLists);
      persistLists(nextLists);
      runRecalc(updated, recalcImmediate);
    },
    [activeList, lists, persistLists, runRecalc]
  );

  // Debounced quick-add search
  useEffect(() => {
    const q = searchQuery.trim();
    if (!q || (selectedItem && selectedItem.name_ru === q)) {
      setSearchResults([]);
      setSearching(false);
      return;
    }
    let cancelled = false;
    setSearching(true);
    const t = window.setTimeout(() => {
      searchCatalog(q, 16)
        .then((res) => {
          if (!cancelled) {
            setSearchResults(Array.isArray(res) ? res : []);
            setSearchOpen(true);
          }
        })
        .catch(() => {
          if (!cancelled) setSearchResults([]);
        })
        .finally(() => {
          if (!cancelled) setSearching(false);
        });
    }, 150);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [searchQuery, selectedItem]);

  // Debounced catalog modal search
  useEffect(() => {
    if (!catalogOpen) return;
    let cancelled = false;
    setCatalogLoading(true);
    const t = window.setTimeout(() => {
      searchCatalog(catalogQuery.trim() || "а", 40)
        .then((res) => {
          if (!cancelled) setCatalogResults(Array.isArray(res) ? res : []);
        })
        .catch(() => {
          if (!cancelled) setCatalogResults([]);
        })
        .finally(() => {
          if (!cancelled) setCatalogLoading(false);
        });
    }, 150);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [catalogOpen, catalogQuery]);

  // List CRUD
  const handleCreateList = () => {
    const newList = createDefaultList(`Список #${lists.length + 1}`);
    const next = [...lists, newList];
    setLists(next);
    setActiveListId(newList.id);
    persistLists(next, true);
    showNotice(`Создан список «${newList.name}»`);
  };

  const handleDuplicateList = () => {
    if (!activeList) return;
    const copy: BuyoutList = {
      ...activeList,
      id: makeId("buyout"),
      name: `${activeList.name} (копия)`,
      items: activeList.items.map((it) => ({ ...it, id: makeId("item") })),
      updated_at: new Date().toISOString(),
    };
    const next = [...lists, copy];
    setLists(next);
    setActiveListId(copy.id);
    persistLists(next, true);
    showNotice(`Дублирован список «${copy.name}»`);
  };

  const handleDeleteList = () => {
    if (!activeList) return;
    if (lists.length <= 1) {
      const reset = { ...createDefaultList("Основная скупка"), id: activeList.id };
      setLists([reset]);
      persistLists([reset], true);
      showNotice("Список очищен");
      return;
    }
    const next = lists.filter((l) => l.id !== activeList.id);
    setLists(next);
    setActiveListId(next[0].id);
    persistLists(next, true);
    showNotice(`Удалён список «${activeList.name}»`);
  };

  const handleClearList = () => {
    if (!activeList || activeList.items.length === 0) return;
    updateActiveList((prev) => ({ ...prev, items: [] }), true);
    showNotice("Все позиции удалены из списка");
  };

  const commitRename = () => {
    const trimmed = renameDraft.trim();
    if (!activeList || !trimmed) {
      setRenameOpen(false);
      return;
    }
    const next = lists.map((l) =>
      l.id === activeList.id ? { ...l, name: trimmed, updated_at: new Date().toISOString() } : l
    );
    setLists(next);
    persistLists(next, true);
    setRenameOpen(false);
  };

  // Add item helper
  const addItemToList = (item: ItemInfo, qty = 1, qlt?: number | null, ptn?: number | null) => {
    if (!activeList) return;
    const isArt = Boolean(item.is_artefact);
    const isGear = Boolean(item.is_gear);
    const newItem: BuyoutItem = {
      id: makeId("item"),
      item_id: item.id,
      name: item.name_ru,
      display_name: item.name_ru,
      category: item.category || "",
      category_ru: item.category_ru || "",
      color: item.color || "DEFAULT",
      quantity: Math.max(1, Math.round(qty)),
      quality: isArt ? (qlt ?? 0) : null,
      upgrade_level: isArt || isGear ? (ptn ?? 0) : null,
      manual_ref_unit: null,
      discount_override_pct: null,
    };
    updateActiveList((prev) => ({ ...prev, items: [...prev.items, newItem] }), true);
    showNotice(`Добавлен: ${item.name_ru}`);
  };

  const handleQuickAdd = async () => {
    if (selectedItem) {
      addItemToList(selectedItem, addQty, addQlt, addPtn);
      setSelectedItem(null);
      setSearchQuery("");
      setAddQty(1);
      setAddQlt(0);
      setAddPtn(0);
      return;
    }
    const q = searchQuery.trim();
    if (!q || !activeList) return;
    // Try bulk parser for inline syntax like "Аммиак 200" or "Кисель искл +15"
    try {
      const parsed = await parseBuyoutBulkText(q);
      if (Array.isArray(parsed) && parsed.length > 0) {
        const normalized = parsed.map((it) => ({
          ...it,
          id: it.id || makeId("item"),
          quantity: Math.max(1, Math.round(it.quantity || addQty || 1)),
        }));
        updateActiveList((prev) => ({ ...prev, items: [...prev.items, ...normalized] }), true);
        setSearchQuery("");
        setSearchOpen(false);
        showNotice(`Добавлено позиций: ${normalized.length}`);
        return;
      }
    } catch {
      // fall through
    }
    if (searchResults.length > 0) {
      addItemToList(searchResults[0], addQty, addQlt, addPtn);
      setSearchQuery("");
      setSearchOpen(false);
    } else {
      showNotice("Предмет не найден", true);
    }
  };

  const handleParseBulk = async () => {
    const text = bulkText.trim();
    if (!text || !activeList) return;
    setParsingBulk(true);
    try {
      const parsed = await parseBuyoutBulkText(text);
      if (!Array.isArray(parsed) || parsed.length === 0) {
        showNotice("Не удалось распознать ни одного предмета", true);
        return;
      }
      const normalized = parsed.map((it) => ({
        ...it,
        id: it.id || makeId("item"),
        quantity: Math.max(1, Math.round(it.quantity || 1)),
      }));
      updateActiveList((prev) => ({ ...prev, items: [...prev.items, ...normalized] }), true);
      setBulkText("");
      setBulkOpen(false);
      showNotice(`Добавлено позиций: ${normalized.length}`);
    } catch (err) {
      showNotice(`Ошибка разбора текста: ${String(err)}`, true);
    } finally {
      setParsingBulk(false);
    }
  };

  const handleFetchPrices = async (forceRefresh = true) => {
    if (!activeList || activeList.items.length === 0) {
      showNotice("Добавьте хотя бы один предмет для оценки", true);
      return;
    }
    const targetListId = activeList.id;
    setFetchingPrices(true);
    try {
      const res = await fetchBuyoutPrices(activeList, config.commission_pct, forceRefresh);
      const normalizedList = res?.list ? normalizeBuyoutList(res.list) : activeList;
      setCalcResult({
        list: normalizedList,
        summary: normalizeBuyoutSummary(res?.summary),
        chat_spam: typeof res?.chat_spam === "string" ? res.chat_spam : "",
        pm_offer: typeof res?.pm_offer === "string" ? res.pm_offer : "",
      });
      if (res?.list) {
        setLists((prev) => {
          const nextLists = prev.map((l) => (l.id === targetListId ? normalizedList : l));
          persistLists(nextLists, true);
          return nextLists;
        });
      }
      showNotice("Цены аукциона обновлены");
    } catch (err) {
      showNotice(`Ошибка обновления цен: ${String(err)}`, true);
    } finally {
      setFetchingPrices(false);
    }
  };

  const updateItemAt = (index: number, patch: Partial<BuyoutItem>) => {
    updateActiveList((prev) => ({
      ...prev,
      items: prev.items.map((it, i) => (i === index ? { ...it, ...patch } : it)),
    }));
  };

  const removeItemAt = (index: number) => {
    updateActiveList(
      (prev) => ({ ...prev, items: prev.items.filter((_, i) => i !== index) }),
      true
    );
  };

  const handleCopy = async (text: string, field: "chat" | "pm") => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(field);
      showNotice(field === "chat" ? "Текст для чата скопирован" : "Оффер в ЛС скопирован");
      window.setTimeout(() => setCopiedField(null), 1600);
    } catch {
      showNotice("Не удалось скопировать в буфер обмена", true);
    }
  };

  const displayedItems =
    calcResult?.list?.id === activeList?.id && calcResult?.list?.items
      ? calcResult.list.items
      : activeList?.items ?? [];

  const summary = useMemo(
    () =>
      calcResult?.list?.id === activeList?.id && calcResult?.summary
        ? normalizeBuyoutSummary(calcResult.summary)
        : emptySummary(),
    [calcResult, activeList?.id]
  );

  const chatSpam = calcResult?.list?.id === activeList?.id ? calcResult.chat_spam : "";

  const pmOffer = calcResult?.list?.id === activeList?.id ? calcResult.pm_offer : "";
  const chatLen = chatSpam.length;
  const canQlt = selectedItem ? Boolean(selectedItem.is_artefact) : false;
  const canPtn = selectedItem ? Boolean(selectedItem.is_artefact || selectedItem.is_gear) : false;

  return (
    <div
      style={{
        flex: 1,
        minHeight: 0,
        overflowY: "auto",
        padding: "10px 14px 12px",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      {/* 1. Top List-Tabs Bar (mirrors qt_buyout.py top_bar) */}
      <div
        className="panel"
        style={{
          padding: "7px 12px",
          display: "flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          {loadingLists ? (
            <span className="muted" style={{ fontSize: 12 }}>Загрузка...</span>
          ) : (
            lists.map((list) => {
              const isActive = list.id === activeList?.id;
              return (
                <button
                  key={list.id}
                  type="button"
                  className={`btn btn-sm ${isActive ? "btn-primary" : ""}`}
                  style={{
                    borderRadius: 8,
                    padding: "5px 11px",
                    fontWeight: isActive ? 700 : 600,
                  }}
                  onClick={() => setActiveListId(list.id)}
                >
                  {list.name}
                  <span className="muted" style={{ fontSize: 10.5, marginLeft: 4 }}>
                    {Array.isArray(list.items) ? list.items.length : 0}
                  </span>
                </button>
              );
            })
          )}
        </div>

        <div style={{ width: 1, height: 22, backgroundColor: "var(--border)" }} />

        <button type="button" className="btn btn-sm" onClick={handleCreateList}>
          <Plus size={13} />
          Список
        </button>
        <button
          type="button"
          className="btn btn-icon btn-sm"
          title="Переименовать текущий список скупки"
          onClick={() => {
            if (!activeList) return;
            setRenameDraft(activeList.name);
            setRenameOpen(true);
          }}
        >
          <Edit3 size={13} />
        </button>
        <button
          type="button"
          className="btn btn-icon btn-sm"
          title="Сделать копию текущего списка"
          onClick={handleDuplicateList}
        >
          <CopyPlus size={13} />
        </button>
        <button
          type="button"
          className="btn btn-icon btn-sm"
          style={{ color: "var(--red-soft)" }}
          title="Удалить текущий список"
          onClick={handleDeleteList}
        >
          <Trash2 size={13} />
        </button>

        <div style={{ flex: 1 }} />

        <span
          className="pill"
          style={{
            backgroundColor: "var(--bg-input)",
            fontWeight: 700,
            padding: "4px 10px",
          }}
        >
          {String(config.region).toUpperCase()} · ком. {config.commission_pct}%
        </span>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          style={{ padding: "5px 12px" }}
          disabled={fetchingPrices || !activeList || activeList.items.length === 0}
          onClick={() => handleFetchPrices(true)}
        >
          <RefreshCw size={13} />
          {fetchingPrices ? "Загрузка..." : "Обновить цены"}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          disabled={!activeList || activeList.items.length === 0}
          onClick={handleClearList}
        >
          Очистить
        </button>
      </div>

      {/* 1.5. Dismissible Quick-Start Guide Banner */}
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
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Info size={14} className="text-blue" style={{ flexShrink: 0 }} />
            <span>
              <strong style={{ color: "var(--blue-soft)" }}>Как быстро посчитать скупку: </strong>
              1. Выберите скидку (-15% / -20%) → 2. Добавьте предметы поиском или кнопкой «Списком» → 3. Скопируйте готовый оффер в ЛС или текст для торгового чата.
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

      {/* 2. Pricing Settings Bar (mirrors qt_buyout.py cfg_bar) */}
      <div
        className="panel"
        style={{
          padding: "8px 14px",
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 18,
        }}
      >
        {/* СКИДКА */}
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="form-label" style={{ fontSize: 10.5, letterSpacing: "0.06em" }}>
            СКИДКА
          </span>
          <div className="segmented">
            {DISCOUNT_PRESETS.map((p) => (
              <button
                key={p}
                type="button"
                className={`segmented-btn ${
                  Math.abs((activeList?.default_discount_pct ?? 0) - p) < 0.01 ? "active" : ""
                }`}
                style={{ minWidth: 46 }}
                onClick={() =>
                  updateActiveList((prev) => ({ ...prev, default_discount_pct: p }), true)
                }
              >
                -{p}%
              </button>
            ))}
          </div>
          <input
            type="number"
            className="input input-sm tabular"
            style={{ width: 72 }}
            min={0}
            max={80}
            step={1}
            value={activeList?.default_discount_pct ?? 15}
            onChange={(e) => {
              const val = Math.max(0, Math.min(80, parseFloat(e.target.value) || 0));
              updateActiveList((prev) => ({ ...prev, default_discount_pct: val }));
            }}
          />
          <span className="muted" style={{ fontSize: 11.5 }}>%</span>
        </div>

        {/* КАК СЧИТАТЬ */}
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="form-label" style={{ fontSize: 10.5, letterSpacing: "0.06em" }}>
            КАК СЧИТАТЬ
          </span>
          <select
            className="select select-sm"
            style={{ width: 252 }}
            value={activeList?.margin_mode ?? "from_auction"}
            onChange={(e) =>
              updateActiveList((prev) => ({ ...prev, margin_mode: e.target.value }), true)
            }
          >
            <option value="from_auction">От цены аука (-X%)</option>
            <option value="net_profit">Чистый плюс (+X% сверх комиссии)</option>
          </select>
        </div>

        {/* ОКРУГЛЕНИЕ */}
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="form-label" style={{ fontSize: 10.5, letterSpacing: "0.06em" }}>
            ОКРУГЛЕНИЕ
          </span>
          <select
            className="select select-sm"
            style={{ width: 148 }}
            value={activeList?.rounding_mode ?? "auto"}
            onChange={(e) =>
              updateActiveList((prev) => ({ ...prev, rounding_mode: e.target.value }), true)
            }
          >
            {ROUNDING_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 3. Quick Add Item Bar (mirrors qt_buyout.py add_frame) */}
      <div
        ref={searchBoxRef}
        className="panel"
        style={{
          padding: "8px 12px",
          display: "flex",
          alignItems: "center",
          gap: 8,
          position: "relative",
          flexWrap: "wrap",
        }}
      >
        <div style={{ flex: 1, minWidth: 240, position: "relative" }}>
          <Search
            size={14}
            style={{
              position: "absolute",
              left: 10,
              top: "50%",
              transform: "translateY(-50%)",
              color: "var(--text-muted)",
              pointerEvents: "none",
            }}
          />
          <input
            className="input"
            style={{ paddingLeft: 32, paddingRight: searchQuery ? 28 : 10, height: 34 }}
            placeholder="Введите предмет (Аммиак, Кисель, Протоартефакт, БП...) и нажмите Enter"
            value={searchQuery}
            onFocus={() => searchResults.length > 0 && setSearchOpen(true)}
            onChange={(e) => {
              setSearchQuery(e.target.value);
              setSelectedItem(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleQuickAdd();
              }
            }}
          />
          {searchQuery && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ position: "absolute", right: 4, top: 4, padding: 3 }}
              onClick={() => {
                setSearchQuery("");
                setSelectedItem(null);
                setSearchResults([]);
                setSearchOpen(false);
              }}
            >
              <X size={13} />
            </button>
          )}

          {searchOpen && (searchResults.length > 0 || searching) && (
            <div
              style={{
                position: "absolute",
                top: "calc(100% + 4px)",
                left: 0,
                right: 0,
                maxHeight: 280,
                overflowY: "auto",
                backgroundColor: "var(--bg-surface-alt)",
                border: "1px solid var(--border-strong)",
                borderRadius: "var(--radius-md)",
                boxShadow: "var(--shadow-popover)",
                zIndex: 40,
              }}
            >
              {searching ? (
                <div className="muted" style={{ padding: 10, fontSize: 12 }}>Поиск...</div>
              ) : (
                searchResults.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      setSelectedItem(item);
                      setSearchQuery(item.name_ru);
                      setSearchOpen(false);
                    }}
                    style={{
                      width: "100%",
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                      padding: "7px 10px",
                      border: "none",
                      borderBottom: "1px solid var(--border-subtle)",
                      background: "transparent",
                      color: "var(--text-primary)",
                      cursor: "pointer",
                      textAlign: "left",
                      fontSize: 12,
                    }}
                  >
                    <ItemIcon itemId={item.id} alt={item.name_ru} size={24} />
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontWeight: 600 }}>{item.name_ru}</div>
                      <div className="muted" style={{ fontSize: 10.5 }}>{item.category_ru}</div>
                    </div>
                  </button>
                ))
              )}
            </div>
          )}
        </div>

        <button
          type="button"
          className="btn"
          style={{ height: 34 }}
          onClick={() => {
            setCatalogQuery("");
            setCatalogOpen(true);
          }}
        >
          Каталог
        </button>

        <span className="form-label" style={{ whiteSpace: "nowrap" }}>Шт:</span>
        <input
          type="number"
          className="input input-sm tabular"
          style={{ width: 78, height: 34 }}
          min={1}
          max={999999}
          value={addQty}
          onChange={(e) => setAddQty(Math.max(1, parseInt(e.target.value, 10) || 1))}
        />

        <select
          className="select select-sm"
          style={{ width: 118, height: 34 }}
          disabled={!canQlt}
          value={addQlt}
          onChange={(e) => setAddQlt(Number(e.target.value))}
          title="Редкость (для артефактов)"
        >
          {QUALITY_LABELS.map((q) => (
            <option key={q.value} value={q.value}>{q.label}</option>
          ))}
        </select>

        <select
          className="select select-sm"
          style={{ width: 66, height: 34 }}
          disabled={!canPtn}
          value={addPtn}
          onChange={(e) => setAddPtn(Number(e.target.value))}
          title="Заточка +0…+15"
        >
          {Array.from({ length: 16 }, (_, lvl) => (
            <option key={lvl} value={lvl}>+{lvl}</option>
          ))}
        </select>

        <button
          type="button"
          className="btn btn-success"
          style={{ height: 34 }}
          onClick={handleQuickAdd}
        >
          <Plus size={14} />
          Добавить
        </button>

        <button
          type="button"
          className="btn"
          style={{ height: 34 }}
          onClick={() => setBulkOpen(true)}
        >
          <ClipboardList size={14} />
          Списком
        </button>
      </div>

      {/* 4. Main Content Area: Empty State <-> 10-Column Buyout Table */}
      <div
        className="panel"
        style={{
          flex: 1,
          minHeight: 200,
          overflow: "hidden",
          display: "flex",
          flexDirection: "column",
        }}
      >
        {displayedItems.length === 0 ? (
          <div className="page-stub" style={{ padding: 28 }}>
            <div className="page-stub-card" style={{ maxWidth: 520 }}>
              <Handshake size={28} className="text-copper" />
              <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
                Список скупки пока пуст
              </div>
              <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.5 }}>
                Введите название предмета в строке поиска выше или вставьте сразу список от продавца.
                Программа найдёт реальную цену на аукционе с учётом стаков, вычтет скидку и покажет чистую прибыль.
              </div>
              <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    setCatalogQuery("");
                    setCatalogOpen(true);
                  }}
                >
                  <Search size={13} />
                  Выбрать из каталога
                </button>
                <button type="button" className="btn" onClick={() => setBulkOpen(true)}>
                  <ClipboardList size={13} />
                  Вставить списком
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div style={{ overflow: "auto", flex: 1 }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th style={{ minWidth: 210 }}>ПРЕДМЕТ</th>
                  <th style={{ width: 150, textAlign: "center" }}>ТИР</th>
                  <th style={{ width: 82, textAlign: "center" }}>КОЛ-ВО</th>
                  <th className="num" style={{ width: 122 }}>АУКЦИОН / ШТ</th>
                  <th style={{ width: 92, textAlign: "center" }}>СКИДКА</th>
                  <th className="num" style={{ width: 114 }}>СКУПКА / ШТ</th>
                  <th className="num" style={{ width: 118 }}>ИТОГО СКУП.</th>
                  <th className="num" style={{ width: 132 }}>ЧИСТЫЙ ПЛЮС</th>
                  <th style={{ width: 96, textAlign: "center" }}>РЫНОК / 24Ч</th>
                  <th style={{ width: 82, textAlign: "center" }}>ДЕЙСТВИЯ</th>
                </tr>
              </thead>
              <tbody>
                {displayedItems.map((it, idx) => {
                  const rawItem = activeList?.items[idx] ?? it;
                  const refPrice = it.ref_unit ?? it.market_unit ?? null;
                  const profit = it.profit_total ?? null;
                  const profitPct = it.profit_pct ?? null;
                  return (
                    <tr key={it.id || `${it.item_id}_${idx}`}>
                      <td>
                        <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
                          <ItemIcon
                            itemId={it.item_id}
                            alt={it.name}
                            size={30}
                            rarityColor={
                              rawItem.quality != null ? qualityColor(rawItem.quality) : undefined
                            }
                          />
                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 600 }}>{it.display_name || it.name}</div>
                            {rawItem.manual_ref_unit != null && (
                              <div className="text-amber" style={{ fontSize: 10.5 }}>
                                Ручн. цена аукциона
                              </div>
                            )}
                          </div>
                        </div>
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 4, justifyContent: "center" }}>
                          <select
                            className="select select-sm"
                            style={{ width: 84 }}
                            value={rawItem.quality ?? ""}
                            onChange={(e) =>
                              updateItemAt(idx, {
                                quality: e.target.value === "" ? null : Number(e.target.value),
                              })
                            }
                          >
                            <option value="">—</option>
                            {QUALITY_LABELS.map((q) => (
                              <option key={q.value} value={q.value}>{q.short}</option>
                            ))}
                          </select>
                          <select
                            className="select select-sm"
                            style={{ width: 54 }}
                            value={rawItem.upgrade_level ?? ""}
                            onChange={(e) =>
                              updateItemAt(idx, {
                                upgrade_level:
                                  e.target.value === "" ? null : Number(e.target.value),
                              })
                            }
                          >
                            <option value="">—</option>
                            {Array.from({ length: 16 }, (_, lvl) => (
                              <option key={lvl} value={lvl}>+{lvl}</option>
                            ))}
                          </select>
                        </div>
                      </td>
                      <td style={{ textAlign: "center" }}>
                        <input
                          type="number"
                          className="input input-sm tabular"
                          style={{ width: 68, textAlign: "center" }}
                          min={1}
                          value={rawItem.quantity}
                          onChange={(e) =>
                            updateItemAt(idx, {
                              quantity: Math.max(1, parseInt(e.target.value, 10) || 1),
                            })
                          }
                        />
                      </td>
                      <td
                        className="num mono"
                        style={{ color: "var(--text-secondary)", cursor: "pointer" }}
                        title="Двойной клик — задать цену аукциона вручную"
                        onDoubleClick={() => {
                          setManualRefIdx(idx);
                          setManualRefDraft(
                            rawItem.manual_ref_unit != null ? String(rawItem.manual_ref_unit) : ""
                          );
                        }}
                      >
                        {refPrice != null ? `${fmtRub(refPrice)} ₽` : "—"}
                      </td>
                      <td style={{ textAlign: "center" }}>
                        <input
                          type="number"
                          className="input input-sm tabular"
                          style={{ width: 68, textAlign: "center" }}
                          placeholder={`-${activeList?.default_discount_pct ?? 15}%`}
                          min={0}
                          max={95}
                          step={0.5}
                          value={rawItem.discount_override_pct ?? ""}
                          onChange={(e) =>
                            updateItemAt(idx, {
                              discount_override_pct:
                                e.target.value === ""
                                  ? null
                                  : Math.max(0, Math.min(95, Number(e.target.value))),
                            })
                          }
                        />
                      </td>
                      <td className="num mono" style={{ fontWeight: 700, color: "#2dd4bf" }}>
                        {it.buyout_unit != null ? `${fmtRub(it.buyout_unit)} ₽` : "—"}
                      </td>
                      <td className="num mono" style={{ fontWeight: 700 }}>
                        {it.buyout_total != null ? `${fmtRub(it.buyout_total)} ₽` : "—"}
                      </td>
                      <td className="num mono">
                        {profit != null ? (
                          <span
                            style={{
                              color: profit >= 0 ? "var(--green-soft)" : "var(--red-soft)",
                              fontWeight: 700,
                            }}
                          >
                            {profit >= 0 ? "+" : ""}
                            {fmtRub(profit)} ₽
                            {profitPct != null && Number.isFinite(Number(profitPct)) && (
                              <span style={{ fontSize: 10.5, marginLeft: 4, opacity: 0.85 }}>
                                ({safeFixed(profitPct, 1)}%)
                              </span>
                            )}
                          </span>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td style={{ textAlign: "center", fontSize: 11.5 }} className="tabular muted">
                        {it.sales_24h != null ? `${it.sales_24h} шт` : "—"}
                      </td>
                      <td style={{ textAlign: "center" }}>
                        <div style={{ display: "inline-flex", gap: 2 }}>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            style={{ padding: "3px 5px" }}
                            title="Задать цену аука вручную"
                            onClick={() => {
                              setManualRefIdx(idx);
                              setManualRefDraft(
                                rawItem.manual_ref_unit != null
                                  ? String(rawItem.manual_ref_unit)
                                  : ""
                              );
                            }}
                          >
                            <Edit3 size={12} />
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            style={{ padding: "3px 5px", color: "var(--red-soft)" }}
                            title="Удалить строку"
                            onClick={() => removeItemAt(idx)}
                          >
                            <X size={13} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 5. Bottom Dual Dashboard Cards (mirrors qt_buyout.py Deal Summary + Chat Generator) */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 1.1fr) minmax(0, 1fr)",
          gap: 12,
        }}
      >
        {/* Left Card: Итог сделки */}
        <div className="panel" style={{ padding: "12px 14px", display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span style={{ fontSize: 13.5, fontWeight: 800, display: "flex", alignItems: "center", gap: 7 }}>
              <Handshake size={15} className="text-copper" />
              Итог сделки
            </span>
            <span className="pill" style={{ backgroundColor: "var(--bg-input)" }}>
              Позиций: {summary.total_items} · Шт: {summary.total_qty}
            </span>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 8 }}>
            <div
              style={{
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border)",
                borderRadius: 10,
                padding: "8px 10px",
              }}
            >
              <div style={{ fontSize: 9.5, fontWeight: 800, color: "var(--text-secondary)", letterSpacing: "0.05em" }}>
                ОТДАТЬ ПРОДАВЦУ
              </div>
              <div className="mono" style={{ fontSize: 16, fontWeight: 800, color: "#2dd4bf", marginTop: 3 }}>
                {fmtRub(summary.total_buyout)} ₽
              </div>
            </div>

            <div
              style={{
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border)",
                borderRadius: 10,
                padding: "8px 10px",
              }}
            >
              <div style={{ fontSize: 9.5, fontWeight: 800, color: "var(--text-secondary)", letterSpacing: "0.05em" }}>
                АУКЦИОН (ЧИСТЫМИ)
              </div>
              <div className="mono" style={{ fontSize: 15, fontWeight: 800, color: "var(--text-primary)", marginTop: 3 }}>
                {fmtRub(summary.total_sell_net ?? summary.total_market_value)} ₽
              </div>
            </div>

            <div
              style={{
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border)",
                borderRadius: 10,
                padding: "8px 10px",
              }}
            >
              <div style={{ fontSize: 9.5, fontWeight: 800, color: "var(--text-secondary)", letterSpacing: "0.05em" }}>
                ЧИСТАЯ ПРИБЫЛЬ
              </div>
              <div
                className="mono"
                style={{
                  fontSize: 16,
                  fontWeight: 800,
                  color: summary.total_net_profit >= 0 ? "var(--green-soft)" : "var(--red-soft)",
                  marginTop: 3,
                }}
              >
                {summary.total_net_profit >= 0 ? "+" : ""}
                {fmtRub(summary.total_net_profit)} ₽
              </div>
              <div className="form-hint">ROI: {safeFixed(summary.avg_margin_pct, 1)}%</div>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
            <span className="muted" style={{ fontSize: 11.5 }}>
              {displayedItems.length === 0
                ? "Добавьте предметы выше — цены подтянутся после обновления."
                : `Формула: ${activeList?.margin_mode === "net_profit" ? "чистый плюс" : "от цены аука"} · ком. ${config.commission_pct}%`}
            </span>
            <button
              type="button"
              className="btn btn-success btn-sm"
              disabled={!pmOffer}
              onClick={() => handleCopy(pmOffer, "pm")}
            >
              {copiedField === "pm" ? <Check size={13} /> : <Copy size={13} />}
              {copiedField === "pm" ? "Скопировано" : "Копировать оффер"}
            </button>
          </div>
        </div>

        {/* Right Card: Текст для торгового чата */}
        <div className="panel" style={{ padding: "12px 14px", display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span style={{ fontSize: 13.5, fontWeight: 800, display: "flex", alignItems: "center", gap: 7 }}>
              <Megaphone size={15} className="text-amber" />
              Текст для торгового чата
            </span>
            <span
              className="pill"
              style={{
                backgroundColor: "var(--bg-input)",
                color: chatLen > 220 ? "var(--red-soft)" : "var(--text-secondary)",
              }}
            >
              {chatLen} симв.
            </span>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className="form-label">Начало:</span>
            <input
              className="input input-sm"
              style={{ width: 96 }}
              placeholder="Скупаю:"
              value={activeList?.chat_prefix ?? ""}
              onChange={(e) =>
                updateActiveList((prev) => ({ ...prev, chat_prefix: e.target.value }))
              }
            />
            <span className="form-label">Конец:</span>
            <input
              className="input input-sm"
              style={{ width: 78 }}
              placeholder="в ЛС"
              value={activeList?.chat_suffix ?? ""}
              onChange={(e) =>
                updateActiveList((prev) => ({ ...prev, chat_suffix: e.target.value }))
              }
            />
            <label
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                fontSize: 11.5,
                color: "var(--text-secondary)",
                cursor: "pointer",
              }}
            >
              <input
                type="checkbox"
                checked={Boolean(activeList?.compact_chat)}
                onChange={(e) =>
                  updateActiveList((prev) => ({ ...prev, compact_chat: e.target.checked }), true)
                }
              />
              Компактно (850к)
            </label>
          </div>

          <div style={{ display: "flex", gap: 8, alignItems: "stretch" }}>
            <textarea
              className="textarea mono"
              rows={2}
              readOnly
              value={chatSpam}
              placeholder="Добавьте предметы и обновите цены..."
              style={{ flex: 1, resize: "none" }}
            />
            <button
              type="button"
              className="btn btn-primary"
              disabled={!chatSpam}
              onClick={() => handleCopy(chatSpam, "chat")}
            >
              {copiedField === "chat" ? <Check size={14} /> : <Copy size={14} />}
              {copiedField === "chat" ? "ОК" : "Копировать"}
            </button>
          </div>
        </div>
      </div>

      {/* Bulk Paste Modal */}
      {bulkOpen && (
        <div className="modal-backdrop" onClick={() => setBulkOpen(false)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <ClipboardList size={15} className="text-copper" />
                <span>Вставить список предметов</span>
              </div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setBulkOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <div className="form-hint">
                По одному предмету на строку: например «Аммиак 200», «200 Аммиак», «Кисель искл +15».
              </div>
              <textarea
                className="textarea mono"
                rows={8}
                autoFocus
                placeholder={"Аммиак 200\n200 Аммиак\nКисель искл +15"}
                value={bulkText}
                onChange={(e) => setBulkText(e.target.value)}
              />
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setBulkOpen(false)}>Отмена</button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={parsingBulk || !bulkText.trim()}
                onClick={handleParseBulk}
              >
                {parsingBulk ? "Разбор..." : "Распознать и добавить"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Catalog Picker Modal */}
      {catalogOpen && (
        <div className="modal-backdrop" onClick={() => setCatalogOpen(false)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">
                <Search size={15} className="text-copper" />
                <span>Выбрать предмет из каталога</span>
              </div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setCatalogOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <input
                className="input"
                autoFocus
                placeholder="Поиск по названию..."
                value={catalogQuery}
                onChange={(e) => setCatalogQuery(e.target.value)}
              />
              <div style={{ maxHeight: 340, overflowY: "auto", display: "flex", flexDirection: "column", gap: 4 }}>
                {catalogLoading ? (
                  <div className="muted" style={{ padding: 14, textAlign: "center", fontSize: 12 }}>
                    Загрузка...
                  </div>
                ) : catalogResults.length === 0 ? (
                  <div className="muted" style={{ padding: 14, textAlign: "center", fontSize: 12 }}>
                    Ничего не найдено.
                  </div>
                ) : (
                  catalogResults.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => {
                        addItemToList(item, 1, 0, 0);
                        setCatalogOpen(false);
                      }}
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
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontWeight: 600, fontSize: 12.5 }}>{item.name_ru}</div>
                        <div className="muted" style={{ fontSize: 10.5 }}>{item.category_ru}</div>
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

      {/* Rename List Modal */}
      {renameOpen && (
        <div className="modal-backdrop" onClick={() => setRenameOpen(false)}>
          <div className="modal-dialog" style={{ maxWidth: 400 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">Переименовать список</div>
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

      {/* Manual Auction Ref Price Modal */}
      {manualRefIdx !== null && (
        <div className="modal-backdrop" onClick={() => setManualRefIdx(null)}>
          <div className="modal-dialog" style={{ maxWidth: 380 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">Ручная цена аукциона / шт</div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setManualRefIdx(null)}>
                <X size={15} />
              </button>
            </div>
            <div className="modal-body">
              <div className="form-hint">Оставьте пустым, чтобы использовать автоматическую цену рынка.</div>
              <input
                type="number"
                className="input tabular"
                autoFocus
                min={0}
                placeholder="Авто"
                value={manualRefDraft}
                onChange={(e) => setManualRefDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    const val = manualRefDraft.trim();
                    updateItemAt(manualRefIdx, {
                      manual_ref_unit: val === "" ? null : Math.max(0, Number(val)),
                    });
                    setManualRefIdx(null);
                  }
                }}
              />
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => {
                  updateItemAt(manualRefIdx, { manual_ref_unit: null });
                  setManualRefIdx(null);
                }}
              >
                Сбросить (Авто)
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  const val = manualRefDraft.trim();
                  updateItemAt(manualRefIdx, {
                    manual_ref_unit: val === "" ? null : Math.max(0, Number(val)),
                  });
                  setManualRefIdx(null);
                }}
              >
                Применить
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Toast */}
      {(statusMsg || errorMsg) && (
        <div
          className="toast-banner"
          style={{
            borderColor: errorMsg ? "var(--red-border)" : "var(--green-border)",
          }}
        >
          <span
            style={{
              width: 7,
              height: 7,
              borderRadius: "50%",
              backgroundColor: errorMsg ? "var(--red)" : "var(--green)",
            }}
          />
          <span>{errorMsg || statusMsg}</span>
        </div>
      )}
    </div>
  );
};

export default BuyoutPage;
