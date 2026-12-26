import React, { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  Plus,
  RotateCcw,
  Search,
  Star,
  Trash2,
  X,
} from "lucide-react";
import { clearDeadCache, fmtRub, searchCatalog } from "../api";
import type { CategoryNodeDto, ItemInfo, MonitorConfig } from "../types";
import { ItemIcon } from "./ItemIcon";
import { RichTooltip } from "./RichTooltip";

const RARITY_COLOR_MAP: Record<string, string> = {
  DEFAULT: "#e5e7eb",
  RANK_NEWBIE: "#4ade80",
  RANK_STALKER: "#5b9bff",
  RANK_VETERAN: "#d273ff",
  RANK_MASTER: "#ff5252",
  RANK_LEGEND: "#ffd43b",
};

function getItemRarityColor(it: ItemInfo): string {
  const key = (it.color || it.rarity || it.rank || "").toUpperCase();
  if (key.startsWith("#")) return key;
  return RARITY_COLOR_MAP[key] || "#d6dce8";
}

interface TriCheckboxProps {
  checked: boolean;
  indeterminate?: boolean;
  onChange: () => void;
}

const TriCheckbox: React.FC<TriCheckboxProps> = ({
  checked,
  indeterminate = false,
  onChange,
}) => {
  const ref = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (ref.current) {
      ref.current.indeterminate = indeterminate;
    }
  }, [indeterminate]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      onChange={onChange}
      style={{ cursor: "pointer", accentColor: "var(--copper)", flexShrink: 0 }}
    />
  );
};

export interface CategoryDrawerProps {
  config: MonitorConfig;
  onConfigChange: (config: MonitorConfig) => void;
  categoryTree: CategoryNodeDto[];
  onClose: () => void;
  onInspectItemId?: (itemId: string, itemName: string) => void;
  onShowToast?: (msg: string) => void;
}

export const CategoryDrawer: React.FC<CategoryDrawerProps> = ({
  config,
  onConfigChange,
  categoryTree,
  onClose,
  onInspectItemId,
  onShowToast,
}) => {
  const [tab, setTab] = useState<"categories" | "watchlist">("categories");
  const [catSearch, setCatSearch] = useState("");
  const [expandedCats, setExpandedCats] = useState<Record<string, boolean>>({});
  const [expandedSubs, setExpandedSubs] = useState<Record<string, boolean>>({});
  const [clearingDead, setClearingDead] = useState(false);

  // Watchlist search state
  const [wlQuery, setWlQuery] = useState("");
  const [wlResults, setWlResults] = useState<ItemInfo[]>([]);
  const [wlSelectedId, setWlSelectedId] = useState<string | null>(null);
  const [wlNewTarget, setWlNewTarget] = useState("");
  const [watchTargetDrafts, setWatchTargetDrafts] = useState<Record<string, string>>({});

  // Build lookup map of item_id -> ItemInfo from categoryTree
  const itemById = useMemo(() => {
    const map = new Map<string, ItemInfo>();
    for (const cat of categoryTree) {
      for (const sub of cat.subcategories || []) {
        for (const it of sub.items || []) {
          map.set(it.id, it);
        }
      }
    }
    return map;
  }, [categoryTree]);

  // All item IDs per category
  const allIdsByCat = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const cat of categoryTree) {
      const ids: string[] = [];
      for (const sub of cat.subcategories || []) {
        for (const it of sub.items || []) {
          ids.push(it.id);
        }
      }
      map.set(cat.key, ids);
    }
    return map;
  }, [categoryTree]);

  // Selected item IDs set per category (mirroring qt_gui.py logic)
  const selectedIdsByCat = useMemo(() => {
    const selectedCats = new Set(config.selected_categories || []);
    const overrides = config.category_selected_items || {};
    const map = new Map<string, Set<string>>();
    for (const cat of categoryTree) {
      const allIds = allIdsByCat.get(cat.key) || [];
      if (!selectedCats.has(cat.key)) {
        map.set(cat.key, new Set());
      } else if (cat.key in overrides && Array.isArray(overrides[cat.key])) {
        const allow = new Set(overrides[cat.key]);
        map.set(cat.key, new Set(allIds.filter((id) => allow.has(id))));
      } else {
        map.set(cat.key, new Set(allIds));
      }
    }
    return map;
  }, [categoryTree, allIdsByCat, config.selected_categories, config.category_selected_items]);

  // Helper to commit updated selectedIds for a category into config
  const commitCategorySelection = (catKey: string, nextCheckedIds: Set<string>) => {
    const allIds = allIdsByCat.get(catKey) || [];
    const nextCats = new Set(config.selected_categories || []);
    const nextOverrides: Record<string, string[]> = {
      ...(config.category_selected_items || {}),
    };

    if (nextCheckedIds.size === 0) {
      nextCats.delete(catKey);
      delete nextOverrides[catKey];
    } else if (allIds.length > 0 && nextCheckedIds.size >= allIds.length) {
      nextCats.add(catKey);
      delete nextOverrides[catKey];
    } else {
      nextCats.add(catKey);
      nextOverrides[catKey] = Array.from(nextCheckedIds);
    }

    onConfigChange({
      ...config,
      selected_categories: Array.from(nextCats),
      category_selected_items: nextOverrides,
    });
  };

  const toggleCategory = (catKey: string) => {
    const allIds = allIdsByCat.get(catKey) || [];
    const cur = selectedIdsByCat.get(catKey) || new Set();
    if (allIds.length === 0) {
      const nextCats = new Set(config.selected_categories || []);
      if (nextCats.has(catKey)) nextCats.delete(catKey);
      else nextCats.add(catKey);
      onConfigChange({ ...config, selected_categories: Array.from(nextCats) });
      return;
    }
    const wantAll = cur.size < allIds.length;
    commitCategorySelection(catKey, wantAll ? new Set(allIds) : new Set());
  };

  const toggleSubcategory = (catKey: string, subItems: ItemInfo[]) => {
    const cur = new Set(selectedIdsByCat.get(catKey) || []);
    const subIds = subItems.map((it) => it.id);
    const checkedCount = subIds.filter((id) => cur.has(id)).length;
    const wantAll = checkedCount < subIds.length;
    for (const id of subIds) {
      if (wantAll) cur.add(id);
      else cur.delete(id);
    }
    commitCategorySelection(catKey, cur);
  };

  const toggleItem = (catKey: string, itemId: string) => {
    const cur = new Set(selectedIdsByCat.get(catKey) || []);
    if (cur.has(itemId)) cur.delete(itemId);
    else cur.add(itemId);
    commitCategorySelection(catKey, cur);
  };

  const selectAllCategories = (selectAll: boolean) => {
    onConfigChange({
      ...config,
      selected_categories: selectAll ? categoryTree.map((c) => c.key) : [],
      category_selected_items: {},
    });
  };

  const handleClearDead = async () => {
    setClearingDead(true);
    try {
      const cleared = await clearDeadCache();
      onShowToast?.(
        cleared > 0
          ? `Кэш пустых предметов очищен (${cleared} шт.)`
          : "Кэш пустых предметов уже пуст"
      );
    } catch (err) {
      onShowToast?.(`Ошибка очистки кэша: ${String(err)}`);
    } finally {
      setClearingDead(false);
    }
  };

  // Summary counts
  const summary = useMemo(() => {
    let totalItems = 0;
    let selectedItems = 0;
    let activeCats = 0;
    for (const cat of categoryTree) {
      const allIds = allIdsByCat.get(cat.key) || [];
      const sel = selectedIdsByCat.get(cat.key) || new Set();
      totalItems += allIds.length;
      selectedItems += sel.size;
      if (sel.size > 0 || (allIds.length === 0 && (config.selected_categories || []).includes(cat.key))) {
        activeCats += 1;
      }
    }
    return { totalItems, selectedItems, activeCats };
  }, [categoryTree, allIdsByCat, selectedIdsByCat, config.selected_categories]);

  const deferredCatSearch = useDeferredValue(catSearch);

  // Filter tree by search query across category, subcategory, and item names/IDs
  const filteredTree = useMemo(() => {
    const q = deferredCatSearch.trim().toLowerCase();
    if (!q) return categoryTree;

    const out: CategoryNodeDto[] = [];
    for (const cat of categoryTree) {
      const catMatches =
        cat.name_ru.toLowerCase().includes(q) || cat.key.toLowerCase().includes(q);
      if (catMatches) {
        out.push(cat);
        continue;
      }
      const matchedSubs = [];
      for (const sub of cat.subcategories || []) {
        const subMatches =
          sub.name_ru.toLowerCase().includes(q) || sub.key.toLowerCase().includes(q);
        if (subMatches) {
          matchedSubs.push(sub);
          continue;
        }
        const matchedItems = (sub.items || []).filter(
          (it) =>
            it.name_ru.toLowerCase().includes(q) ||
            (it.name_en && it.name_en.toLowerCase().includes(q)) ||
            it.id.toLowerCase().includes(q)
        );
        if (matchedItems.length > 0) {
          matchedSubs.push({ ...sub, count: matchedItems.length, items: matchedItems });
        }
      }
      if (matchedSubs.length > 0) {
        out.push({
          ...cat,
          subcategories: matchedSubs,
        });
      }
    }
    return out;
  }, [categoryTree, deferredCatSearch]);

  // Watchlist live catalog search
  useEffect(() => {
    const q = wlQuery.trim();
    if (!q) {
      setWlResults([]);
      return;
    }
    let cancelled = false;
    const t = window.setTimeout(() => {
      searchCatalog(q, 25)
        .then((res) => {
          if (!cancelled) setWlResults(res || []);
        })
        .catch(() => {
          // Fallback to local filter on itemById
          if (cancelled) return;
          const ql = q.toLowerCase();
          const local: ItemInfo[] = [];
          for (const it of itemById.values()) {
            if (it.name_ru.toLowerCase().includes(ql) || it.id.toLowerCase().includes(ql)) {
              local.push(it);
              if (local.length >= 25) break;
            }
          }
          setWlResults(local);
        });
    }, 150);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [wlQuery, itemById]);

  const watchlistEntries = useMemo(
    () => Object.entries(config.watchlist || {}),
    [config.watchlist]
  );

  const handleAddToWatchlist = (itemId?: string) => {
    const id = itemId || wlSelectedId || wlResults[0]?.id;
    if (!id) return;
    const cleaned = wlNewTarget.replace(/\s+/g, "").replace(",", ".");
    const num = cleaned ? Number(cleaned) : null;
    const target = num != null && Number.isFinite(num) && num > 0 ? num : null;
    onConfigChange({
      ...config,
      watchlist: { ...(config.watchlist || {}), [id]: target },
    });
    setWlNewTarget("");
    setWatchTargetDrafts((prev) => {
      if (!(id in prev)) return prev;
      const copy = { ...prev };
      delete copy[id];
      return copy;
    });
    const name = itemById.get(id)?.name_ru || id;
    onShowToast?.(`Добавлено в избранное: ${name}`);
  };

  const removeFromWatchlist = (itemId: string) => {
    const next = { ...(config.watchlist || {}) };
    delete next[itemId];
    setWatchTargetDrafts((prev) => {
      if (!(itemId in prev)) return prev;
      const copy = { ...prev };
      delete copy[itemId];
      return copy;
    });
    onConfigChange({ ...config, watchlist: next });
  };

  const updateWatchTarget = (itemId: string, raw: string) => {
    setWatchTargetDrafts((prev) => ({ ...prev, [itemId]: raw }));
    const cleaned = raw.replace(/\s+/g, "").replace(",", ".");
    if (!cleaned) {
      onConfigChange({
        ...config,
        watchlist: { ...(config.watchlist || {}), [itemId]: null },
      });
      return;
    }
    const val = Number(cleaned);
    if (Number.isFinite(val) && val > 0) {
      onConfigChange({
        ...config,
        watchlist: { ...(config.watchlist || {}), [itemId]: val },
      });
    }
  };

  // Only auto-expand matching branches when the filtered result set is small enough not to flood the DOM.
  const filteredItemCount = useMemo(() => {
    let n = 0;
    for (const c of filteredTree) {
      for (const s of c.subcategories || []) n += s.items?.length || 0;
    }
    return n;
  }, [filteredTree]);
  const isSearching = deferredCatSearch.trim().length >= 2 && filteredItemCount <= 160;

  return (
    <aside className="drawer" style={{ width: 360, flexShrink: 0 }}>
      <div className="drawer-header">
        <div className="segmented">
          <button
            type="button"
            className={`segmented-btn${tab === "categories" ? " active" : ""}`}
            onClick={() => setTab("categories")}
          >
            📂 Категории
          </button>
          <button
            type="button"
            className={`segmented-btn${tab === "watchlist" ? " active" : ""}`}
            onClick={() => setTab("watchlist")}
          >
            ★ Избранное ({watchlistEntries.length})
          </button>
        </div>
        <RichTooltip placement="left" title="Закрыть панель">
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-icon"
            onClick={onClose}
          >
            <X size={15} />
          </button>
        </RichTooltip>
      </div>

      {tab === "categories" ? (
        <div
          className="drawer-body"
          style={{ display: "flex", flexDirection: "column", gap: 8, padding: 10 }}
        >
          <div style={{ fontSize: 11, color: "var(--text-secondary)", lineHeight: 1.4 }}>
            Отметьте категории, подкатегории или конкретные предметы для сканирования.
          </div>

          {/* Action buttons matching qt_gui.py */}
          <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
            <RichTooltip
              placement="bottom"
              title="Выбрать все категории"
              body="Включить все категории и все предметы каталога для сканирования."
            >
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => selectAllCategories(true)}
              >
                Все
              </button>
            </RichTooltip>

            <RichTooltip
              placement="bottom"
              title="Снять выделение"
              body="Снять отметки со всех категорий, чтобы выбрать только нужные вручную."
            >
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => selectAllCategories(false)}
              >
                Снять
              </button>
            </RichTooltip>

            <div style={{ flex: 1 }} />

            <RichTooltip
              placement="bottom"
              title="Сбросить кэш пустых предметов"
              body="Сканер временно пропускает предметы без лотов для ускорения. Нажмите, чтобы проверить их снова."
            >
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleClearDead}
                disabled={clearingDead}
              >
                <RotateCcw size={12} />
                <span>Сброс пустых</span>
              </button>
            </RichTooltip>
          </div>

          {/* Search input */}
          <div style={{ position: "relative" }}>
            <Search
              size={13}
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
              style={{ paddingLeft: 28, paddingRight: catSearch ? 26 : 8 }}
              placeholder="Поиск категории или предмета..."
              value={catSearch}
              onChange={(e) => setCatSearch(e.target.value)}
            />
            {catSearch && (
              <button
                type="button"
                className="btn btn-ghost btn-sm btn-icon"
                onClick={() => setCatSearch("")}
                style={{
                  position: "absolute",
                  right: 3,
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

          {/* 3-level Category Tree */}
          <div
            style={{
              flex: 1,
              minHeight: 0,
              overflowY: "auto",
              backgroundColor: "var(--bg-input)",
              border: "1px solid var(--border-subtle)",
              borderRadius: 8,
              padding: 4,
              display: "flex",
              flexDirection: "column",
              gap: 2,
            }}
          >
            {filteredTree.length === 0 ? (
              <div className="muted" style={{ fontSize: 12, padding: 14, textAlign: "center" }}>
                {categoryTree.length === 0
                  ? "Категории каталога ещё не загружены."
                  : "По запросу ничего не найдено."}
              </div>
            ) : (
              filteredTree.map((cat) => {
                const allIds = allIdsByCat.get(cat.key) || [];
                const selSet = selectedIdsByCat.get(cat.key) || new Set();
                const allChecked =
                  allIds.length > 0
                    ? selSet.size === allIds.length
                    : (config.selected_categories || []).includes(cat.key);
                const partial = allIds.length > 0 && selSet.size > 0 && selSet.size < allIds.length;
                const expanded = isSearching || Boolean(expandedCats[cat.key]);

                const subs = cat.subcategories || [];
                const isFlat = subs.length === 1 && (subs[0].key === "" || subs[0].name_ru === "Прочее");
                const hasChildren = subs.some((s) => (s.items?.length || 0) > 0) || subs.length > 0;

                return (
                  <div key={cat.key}>
                    {/* Level 1: Category */}
                    <div className="cat-tree-row">
                      {hasChildren ? (
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm btn-icon"
                          style={{ width: 18, height: 18, padding: 0, flexShrink: 0 }}
                          onClick={() =>
                            setExpandedCats((p) => ({ ...p, [cat.key]: !p[cat.key] }))
                          }
                        >
                          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        </button>
                      ) : (
                        <span style={{ width: 18, flexShrink: 0 }} />
                      )}

                      <TriCheckbox
                        checked={allChecked}
                        indeterminate={partial}
                        onChange={() => toggleCategory(cat.key)}
                      />

                      <span
                        onClick={() =>
                          hasChildren &&
                          setExpandedCats((p) => ({ ...p, [cat.key]: !p[cat.key] }))
                        }
                        style={{
                          flex: 1,
                          fontSize: 12,
                          fontWeight: allChecked || partial ? 700 : 500,
                          color:
                            allChecked || partial
                              ? "var(--text-primary)"
                              : "var(--text-secondary)",
                          cursor: hasChildren ? "pointer" : "default",
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                      >
                        {cat.name_ru}
                      </span>

                      <span
                        className={`cat-count-badge ${
                          partial ? "partial" : allChecked ? "active" : ""
                        }`}
                      >
                        {partial ? `${selSet.size}/${allIds.length}` : allIds.length || cat.count}
                      </span>
                    </div>

                    {/* Level 2 / Flat Items */}
                    {expanded && isFlat && (subs[0]?.items || []).length > 0 && (
                      <div>
                        {(subs[0].items || []).map((it) => {
                          const itemChecked = selSet.has(it.id);
                          const color = getItemRarityColor(it);
                          return (
                            <RichTooltip
                              key={it.id}
                              placement="left"
                              delayMs={350}
                              title={it.name_ru}
                              body={`Категория: ${cat.name_ru}\nID: ${it.id}`}
                              hint="Нажмите, чтобы включить или исключить предмет из сканирования"
                            >
                              <div
                                className="cat-tree-row cat-tree-item-flat"
                                onClick={() => toggleItem(cat.key, it.id)}
                                style={{ cursor: "pointer", width: "100%" }}
                              >
                                <input
                                  type="checkbox"
                                  checked={itemChecked}
                                  onChange={() => {}}
                                  style={{
                                    pointerEvents: "none",
                                    accentColor: "var(--copper)",
                                    flexShrink: 0,
                                  }}
                                />
                                <ItemIcon itemId={it.id} size={18} rarityColor={color} />
                                <span
                                  style={{
                                    flex: 1,
                                    fontSize: 11.5,
                                    color: itemChecked ? color : "var(--text-muted)",
                                    whiteSpace: "nowrap",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                  }}
                                >
                                  {it.name_ru}
                                </span>
                              </div>
                            </RichTooltip>
                          );
                        })}
                      </div>
                    )}

                    {expanded && !isFlat && subs.length > 0 && (
                      <div>
                        {subs.map((sub) => {
                          const subItems = sub.items || [];
                          const subIdKey = `${cat.key}::${sub.key}`;
                          const subCheckedCount = subItems.filter((it) => selSet.has(it.id)).length;
                          const subAll = subItems.length > 0 && subCheckedCount === subItems.length;
                          const subPartial =
                            subItems.length > 0 &&
                            subCheckedCount > 0 &&
                            subCheckedCount < subItems.length;
                          const subExpanded = isSearching || Boolean(expandedSubs[subIdKey]);

                          return (
                            <div key={subIdKey}>
                              <div className="cat-tree-row cat-tree-sub">
                                {subItems.length > 0 ? (
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-sm btn-icon"
                                    style={{ width: 16, height: 16, padding: 0, flexShrink: 0 }}
                                    onClick={() =>
                                      setExpandedSubs((p) => ({
                                        ...p,
                                        [subIdKey]: !p[subIdKey],
                                      }))
                                    }
                                  >
                                    {subExpanded ? (
                                      <ChevronDown size={12} />
                                    ) : (
                                      <ChevronRight size={12} />
                                    )}
                                  </button>
                                ) : (
                                  <span style={{ width: 16, flexShrink: 0 }} />
                                )}

                                <TriCheckbox
                                  checked={subAll}
                                  indeterminate={subPartial}
                                  onChange={() => toggleSubcategory(cat.key, subItems)}
                                />

                                <span
                                  onClick={() =>
                                    subItems.length > 0 &&
                                    setExpandedSubs((p) => ({
                                      ...p,
                                      [subIdKey]: !p[subIdKey],
                                    }))
                                  }
                                  style={{
                                    flex: 1,
                                    fontSize: 11.5,
                                    fontWeight: 600,
                                    color:
                                      subAll || subPartial
                                        ? "var(--text-secondary)"
                                        : "var(--text-muted)",
                                    cursor: subItems.length > 0 ? "pointer" : "default",
                                    whiteSpace: "nowrap",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                  }}
                                >
                                  {sub.name_ru}
                                </span>

                                <span
                                  className={`cat-count-badge ${
                                    subPartial ? "partial" : subAll ? "active" : ""
                                  }`}
                                >
                                  {subPartial
                                    ? `${subCheckedCount}/${subItems.length}`
                                    : subItems.length || sub.count}
                                </span>
                              </div>

                              {/* Level 3: Individual Items */}
                              {subExpanded && subItems.length > 0 && (
                                <div>
                                  {subItems.map((it) => {
                                    const itemChecked = selSet.has(it.id);
                                    const color = getItemRarityColor(it);
                                    return (
                                      <RichTooltip
                                        key={it.id}
                                        placement="left"
                                        delayMs={350}
                                        title={it.name_ru}
                                        body={`${cat.name_ru} → ${sub.name_ru}\nID: ${it.id}`}
                                        hint="Нажмите, чтобы включить или исключить предмет из сканирования"
                                      >
                                        <div
                                          className="cat-tree-row cat-tree-item"
                                          onClick={() => toggleItem(cat.key, it.id)}
                                          style={{ cursor: "pointer", width: "100%" }}
                                        >
                                          <input
                                            type="checkbox"
                                            checked={itemChecked}
                                            onChange={() => {}}
                                            style={{
                                              pointerEvents: "none",
                                              accentColor: "var(--copper)",
                                              flexShrink: 0,
                                            }}
                                          />
                                          <ItemIcon itemId={it.id} size={18} rarityColor={color} />
                                          <span
                                            style={{
                                              flex: 1,
                                              fontSize: 11.5,
                                              color: itemChecked ? color : "var(--text-muted)",
                                              whiteSpace: "nowrap",
                                              overflow: "hidden",
                                              textOverflow: "ellipsis",
                                            }}
                                          >
                                            {it.name_ru}
                                          </span>
                                        </div>
                                      </RichTooltip>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>

          {/* Summary footer matching qt_gui.py */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              fontSize: 11,
              color: "var(--text-secondary)",
              padding: "2px 2px 0",
            }}
          >
            <span>
              Выбрано:{" "}
              <strong className="mono text-copper">{summary.selectedItems}</strong> /{" "}
              <span className="mono">{summary.totalItems}</span> шт. ({summary.activeCats} кат.)
            </span>
            {(Object.keys(expandedCats).some((k) => expandedCats[k]) ||
              Object.keys(expandedSubs).some((k) => expandedSubs[k])) && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ padding: "1px 6px", fontSize: 10.5 }}
                onClick={() => {
                  setExpandedCats({});
                  setExpandedSubs({});
                }}
              >
                Свернуть
              </button>
            )}
          </div>
        </div>
      ) : (
        /* Watchlist Tab matching qt_gui.py */
        <div
          className="drawer-body"
          style={{ display: "flex", flexDirection: "column", gap: 8, padding: 10 }}
        >
          <div style={{ fontSize: 11, color: "var(--text-secondary)", lineHeight: 1.4 }}>
            Предметы из «Избранного» проверяются в первую очередь. Можно указать целевую цену покупки.
          </div>

          {/* Add to Watchlist Search */}
          <div style={{ position: "relative" }}>
            <Search
              size={13}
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
              style={{ paddingLeft: 28, paddingRight: wlQuery ? 26 : 8 }}
              placeholder="Найти предмет по названию или ID..."
              value={wlQuery}
              onChange={(e) => setWlQuery(e.target.value)}
            />
            {wlQuery && (
              <button
                type="button"
                className="btn btn-ghost btn-sm btn-icon"
                onClick={() => {
                  setWlQuery("");
                  setWlResults([]);
                  setWlSelectedId(null);
                }}
                style={{
                  position: "absolute",
                  right: 3,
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

          {wlResults.length > 0 && (
            <div
              style={{
                maxHeight: 150,
                overflowY: "auto",
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border-subtle)",
                borderRadius: 8,
                padding: 3,
                display: "flex",
                flexDirection: "column",
                gap: 2,
              }}
            >
              {wlResults.map((it) => {
                const selected = wlSelectedId === it.id;
                const color = getItemRarityColor(it);
                return (
                  <div
                    key={it.id}
                    className="cat-tree-row"
                    onClick={() => setWlSelectedId(it.id)}
                    onDoubleClick={() => handleAddToWatchlist(it.id)}
                    style={{
                      cursor: "pointer",
                      backgroundColor: selected ? "var(--bg-selected)" : undefined,
                    }}
                  >
                    <ItemIcon itemId={it.id} size={18} rarityColor={color} />
                    <span
                      style={{
                        flex: 1,
                        fontSize: 11.5,
                        color,
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                      }}
                    >
                      {it.name_ru}
                    </span>
                    <span className="muted mono" style={{ fontSize: 10 }}>
                      {it.category_ru}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          <div style={{ display: "flex", gap: 6 }}>
            <RichTooltip
              placement="bottom"
              title="Целевая цена покупки"
              body="Если оставить пустым — сканер сам определит рыночную цену. Если ввести число — сообщит о лотах дешевле этой цены."
            >
              <input
                type="text"
                className="input input-sm mono"
                style={{ flex: 1 }}
                placeholder="Цель ₽/шт (необяз.)"
                value={wlNewTarget}
                onChange={(e) => setWlNewTarget(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleAddToWatchlist();
                }}
              />
            </RichTooltip>
            <RichTooltip
              placement="bottom"
              title="Добавить в Избранное"
              body="Добавить выбранный предмет из поиска выше в приоритетный список."
            >
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => handleAddToWatchlist()}
                disabled={!wlSelectedId && wlResults.length === 0}
              >
                <Plus size={13} />
                <span>Добавить</span>
              </button>
            </RichTooltip>
          </div>

          <div
            style={{
              fontSize: 11,
              fontWeight: 700,
              color: "var(--text-secondary)",
              marginTop: 2,
              display: "flex",
              alignItems: "center",
              gap: 5,
            }}
          >
            <Star size={12} className="text-amber" fill="currentColor" />
            <span>Отслеживаемые в приоритете ({watchlistEntries.length}):</span>
          </div>

          <div
            style={{
              flex: 1,
              minHeight: 0,
              overflowY: "auto",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            {watchlistEntries.length === 0 ? (
              <div className="muted" style={{ fontSize: 12, padding: 12, textAlign: "center" }}>
                Список пуст. Найдите предмет выше или нажмите ★ на карточке сделки.
              </div>
            ) : (
              watchlistEntries.map(([itemId, targetPrice]) => {
                const info = itemById.get(itemId);
                const title = info?.name_ru || itemId;
                const color = info ? getItemRarityColor(info) : "var(--text-primary)";
                return (
                  <div
                    key={itemId}
                    className="panel"
                    style={{
                      padding: "8px 10px",
                      backgroundColor: "var(--bg-app)",
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                    }}
                  >
                    <ItemIcon itemId={itemId} size={28} rarityColor={color} />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div
                        style={{
                          fontSize: 12,
                          fontWeight: 600,
                          color,
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                        title={`${title} (${itemId})`}
                      >
                        {title}
                      </div>
                      <input
                        type="text"
                        className="input input-sm mono"
                        style={{ marginTop: 4, padding: "3px 6px" }}
                        placeholder="Цель ₽/шт (авто)"
                        value={
                          watchTargetDrafts[itemId] ??
                          (targetPrice != null ? fmtRub(targetPrice).replace(/\s+/g, "") : "")
                        }
                        onChange={(e) => updateWatchTarget(itemId, e.target.value)}
                      />
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                      {onInspectItemId && (
                        <RichTooltip placement="left" title="Открыть в разделе Рынок">
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm btn-icon"
                            onClick={() => onInspectItemId(itemId, title)}
                          >
                            <BookOpen size={13} />
                          </button>
                        </RichTooltip>
                      )}
                      <RichTooltip placement="left" title="Удалить из избранного">
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm btn-icon"
                          onClick={() => removeFromWatchlist(itemId)}
                        >
                          <Trash2 size={13} className="text-red" />
                        </button>
                      </RichTooltip>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </aside>
  );
};

export default CategoryDrawer;
