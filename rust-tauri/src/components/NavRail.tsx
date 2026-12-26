import React from "react";
import type { TabId } from "../types";
import { RichTooltip } from "./RichTooltip";

export interface NavTabDef {
  id: TabId;
  emoji: string;
  label: string;
  shortLabel: string;
  subtitle: string;
  tooltip: string;
  shortcut: string;
}

export const NAV_TABS: NavTabDef[] = [
  {
    id: "monitor",
    emoji: "⚡",
    label: "Сканер аукциона",
    shortLabel: "Сканер",
    subtitle: "STALZONE · поиск выгодных лотов в реальном времени",
    tooltip: "Сканер выгодных лотов (Ctrl+1)",
    shortcut: "Ctrl+1",
  },
  {
    id: "market",
    emoji: "📈",
    label: "Рынок и история цен",
    shortLabel: "Рынок",
    subtitle: "Каталог предметов, активные лоты, история продаж и графики",
    tooltip: "Рынок и история цен (Ctrl+2)",
    shortcut: "Ctrl+2",
  },
  {
    id: "loot",
    emoji: "🎒",
    label: "Калькулятор лута",
    shortLabel: "Лут",
    subtitle: "Распознавание скриншота и сравнение аукцион / скупщик",
    tooltip: "Оценка лута (Ctrl+3)",
    shortcut: "Ctrl+3",
  },
  {
    id: "builds",
    emoji: "🧪",
    label: "Калькулятор сборок",
    shortLabel: "Сборки",
    subtitle: "Артефакты, контейнеры, броня, EHP и стоимость сборки",
    tooltip: "Калькулятор сборок (Ctrl+4)",
    shortcut: "Ctrl+4",
  },
  {
    id: "buyout",
    emoji: "💰",
    label: "Калькулятор скупки",
    shortLabel: "Скупка",
    subtitle: "Оптовые прайс-листы и генерация сообщений для торгового чата",
    tooltip: "Калькулятор скупки (Ctrl+5)",
    shortcut: "Ctrl+5",
  },
  {
    id: "player",
    emoji: "👤",
    label: "Профиль игрока и клана",
    shortLabel: "Игрок",
    subtitle: "Поиск персонажа, статистика, достижения и состав клана",
    tooltip: "Профиль игрока и клана (Ctrl+6)",
    shortcut: "Ctrl+6",
  },
  {
    id: "hideout",
    emoji: "🛠",
    label: "Крафт в убежище",
    shortLabel: "Убежище",
    subtitle: "Мониторинг цен ингредиентов и готового крафта · прибыль и ROI",
    tooltip: "Крафт в убежище (Ctrl+7)",
    shortcut: "Ctrl+7",
  },
];

export interface NavRailProps {
  activeTab: TabId;
  onSelectTab: (tab: TabId) => void;
  snowEnabled: boolean;
  onToggleSnow: () => void;
  onOpenTheme?: () => void;
  onOpenUpdater: () => void;
  hasUpdate?: boolean;
  version?: string;
}

export const NavRail: React.FC<NavRailProps> = ({
  activeTab,
  onSelectTab,
  snowEnabled,
  onToggleSnow,
  onOpenTheme,
  onOpenUpdater,
  hasUpdate = false,
  version,
}) => {
  const shortVer = version ? version.split(".").slice(0, 2).join(".") : "2.4";

  return (
    <aside className="nav-rail" aria-label="Навигация">
      <RichTooltip
        placement="right"
        title={`STALZONE Auction Monitor ${version ? `v${version}` : ""}`}
        body="Мониторинг аукциона STALCRAFT:X, анализ рынка, оценка лута и калькулятор сборок."
      >
        <div
          className="nav-rail-brand"
          style={{ fontSize: 17, fontWeight: 800, width: 40, height: 40 }}
        >
          ✦
        </div>
      </RichTooltip>

      <nav className="nav-rail-tabs">
        {NAV_TABS.map((tab) => {
          const active = tab.id === activeTab;
          return (
            <RichTooltip
              key={tab.id}
              placement="right"
              title={`${tab.emoji} ${tab.label}`}
              body={tab.subtitle}
              hint={`Горячая клавиша: ${tab.shortcut}`}
            >
              <button
                type="button"
                className={`nav-rail-btn${active ? " active" : ""}`}
                onClick={() => onSelectTab(tab.id)}
                aria-current={active ? "page" : undefined}
                style={{ width: 60, height: 52, padding: "4px 2px", gap: 2 }}
              >
                <span style={{ fontSize: 16, lineHeight: 1.1 }}>{tab.emoji}</span>
                <span className="nav-rail-label">{tab.shortLabel}</span>
              </button>
            </RichTooltip>
          );
        })}
      </nav>

      <div className="nav-rail-footer">
        {onOpenTheme && (
          <RichTooltip
            placement="right"
            title="Тема оформления"
            body="Выберите готовый цветовой пресет или настройте свои цвета фона, панелей, акцента и текста."
          >
            <button
              type="button"
              className="nav-util-btn"
              onClick={onOpenTheme}
              style={{ width: 44, height: 32, fontSize: 14 }}
              aria-label="Тема оформления"
            >
              🎨
            </button>
          </RichTooltip>
        )}

        <RichTooltip
          placement="right"
          title={snowEnabled ? "Выключить снегопад" : "Включить снегопад"}
          body="Декоративный падающий снег поверх интерфейса."
        >
          <button
            type="button"
            className={`nav-util-btn${snowEnabled ? " active" : ""}`}
            onClick={onToggleSnow}
            aria-pressed={snowEnabled}
            style={{ width: 44, height: 32, fontSize: 14 }}
          >
            ❄
          </button>
        </RichTooltip>

        <RichTooltip
          placement="right"
          title={hasUpdate ? "Доступно обновление!" : `Версия v${version || "2.4.1"}`}
          body={
            hasUpdate
              ? "Нажмите, чтобы посмотреть список изменений и обновить приложение."
              : "Нажмите, чтобы проверить свежие релизы и историю изменений на GitHub."
          }
        >
          <button
            type="button"
            className="nav-util-btn"
            onClick={onOpenUpdater}
            style={{ width: 54, height: 28, fontSize: 11, fontWeight: 700 }}
          >
            v{shortVer}
            {hasUpdate && <span className="nav-update-dot" aria-label="Есть обновление" />}
          </button>
        </RichTooltip>
      </div>
    </aside>
  );
};

export default NavRail;
