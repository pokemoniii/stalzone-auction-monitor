import React from "react";
import type { ApiMode } from "../types";
import { RichTooltip } from "./RichTooltip";

export interface HeaderKpi {
  label: string;
  value: string;
  tone?: "default" | "copper" | "green" | "amber" | "blue" | "red";
  title?: string;
}

export interface HeaderBarProps {
  title: string;
  subtitle?: string;
  mode: ApiMode | string;
  region?: string;
  isRunning?: boolean;
  showMonitorToggle?: boolean;
  onToggleMonitor?: () => void;
  kpis?: HeaderKpi[];
  onOpenApiSettings: () => void;
  onOpenScanParams?: () => void;
  drawerOpen?: boolean;
  showDrawerToggle?: boolean;
  onToggleDrawer?: () => void;
  drawerTitle?: string;
}

const TONE_COLOR: Record<NonNullable<HeaderKpi["tone"]>, string> = {
  default: "var(--text-primary)",
  copper: "var(--copper-soft)",
  green: "var(--green-soft)",
  amber: "var(--amber-soft)",
  blue: "var(--blue-soft)",
  red: "var(--red-soft)",
};

export const HeaderBar: React.FC<HeaderBarProps> = ({
  title,
  subtitle = "STALZONE · поиск выгодных лотов в реальном времени",
  mode,
  region,
  isRunning = false,
  showMonitorToggle = false,
  onToggleMonitor,
  kpis = [],
  onOpenApiSettings,
  onOpenScanParams,
  drawerOpen = false,
  showDrawerToggle = true,
  onToggleDrawer,
  drawerTitle = "📂 Категории",
}) => {
  const isProd = mode === "prod";

  return (
    <header
      className="header-bar"
      style={{
        height: 48,
        background: "transparent",
        borderBottom: "none",
        padding: "0 4px 0 6px",
      }}
    >
      <div className="header-left" style={{ gap: 10 }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 1, minWidth: 0 }}>
          <h1
            className="header-title"
            style={{ fontSize: 15, fontWeight: 800, letterSpacing: "0.015em", margin: 0, lineHeight: 1.15 }}
          >
            {title}
          </h1>
          <span
            style={{
              fontSize: 11,
              color: "var(--text-muted)",
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            {subtitle}
          </span>
        </div>
      </div>

      <div className="header-right" style={{ gap: 6 }}>
        {kpis.length > 0 && (
          <div className="header-kpis" style={{ gap: 6, marginRight: 2 }}>
            {kpis.map((kpi) => (
              <RichTooltip
                key={kpi.label}
                placement="bottom"
                title={kpi.label}
                body={kpi.title || `${kpi.label}: ${kpi.value}`}
              >
                <div className="kpi-pill">
                  <span className="kpi-pill-label">{kpi.label}</span>
                  <span
                    className="kpi-pill-value"
                    style={{ color: TONE_COLOR[kpi.tone || "default"] }}
                  >
                    {kpi.value}
                  </span>
                </div>
              </RichTooltip>
            ))}
          </div>
        )}

        {showDrawerToggle && onToggleDrawer && (
          <RichTooltip
            placement="bottom"
            title="Категории сканирования и Избранное"
            body="Откройте боковую панель, чтобы выбрать категории, подкатегории или конкретные предметы и настроить приоритетное Избранное."
            hint="Чем меньше лишних предметов выбрано — тем быстрее идёт цикл сканирования."
          >
            <button
              type="button"
              className={`btn btn-sm ${drawerOpen ? "btn-primary" : ""}`}
              onClick={onToggleDrawer}
              aria-pressed={drawerOpen}
            >
              {drawerTitle}
            </button>
          </RichTooltip>
        )}

        {onOpenScanParams && (
          <RichTooltip
            placement="bottom"
            title="Настройки сканера"
            body="Комиссия аукциона, минимальный доход %, скорость запросов и пауза между циклами."
          >
            <button
              type="button"
              className="btn btn-sm"
              onClick={onOpenScanParams}
            >
              ⚙ Настройки
            </button>
          </RichTooltip>
        )}

        <RichTooltip
          placement="bottom"
          title={`Ключи EXBO API (${isProd ? "PROD" : "DEMO"}${region ? ` · ${region.toUpperCase()}` : ""})`}
          body={
            isProd
              ? "Активен боевой режим PROD — используются реальные данные аукциона STALCRAFT:X."
              : "Активен режим DEMO (без ключей). Укажите ключи EXBO API для реального рынка."
          }
        >
          <button
            type="button"
            className="btn btn-sm"
            onClick={onOpenApiSettings}
          >
            🔑 API
            <span
              className={`mode-badge ${isProd ? "prod" : "demo"}`}
              style={{ padding: "1px 5px", fontSize: 9.5, marginLeft: 2 }}
            >
              {isProd ? "PROD" : "DEMO"}
            </span>
          </button>
        </RichTooltip>

        {showMonitorToggle && onToggleMonitor && (
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              padding: "3px 4px 3px 9px",
              backgroundColor: "var(--bg-surface)",
              border: "1px solid var(--border)",
              borderRadius: 11,
            }}
          >
            <RichTooltip
              placement="bottom"
              title="Статус сканера"
              body={
                isRunning
                  ? "Сканер активно проверяет аукцион по выбранным категориям."
                  : "Сканер на паузе. Нажмите «Запустить скан» для старта."
              }
            >
              <span className={`status-dot ${isRunning ? "running" : "idle"}`} />
            </RichTooltip>
            <RichTooltip
              placement="bottom"
              title={isRunning ? "Остановить сканирование" : "Запустить сканирование"}
              body={
                isRunning
                  ? "Приостановить фоновую проверку лотов аукциона."
                  : "Начать поиск выгодных лотов по выбранным категориям и фильтрам."
              }
            >
              <button
                type="button"
                className={`btn btn-sm ${isRunning ? "btn-danger" : "btn-success"}`}
                onClick={onToggleMonitor}
                style={{ borderRadius: 8, padding: "4px 10px" }}
              >
                {isRunning ? "■ Стоп скан" : "▶ Запустить скан"}
              </button>
            </RichTooltip>
          </div>
        )}
      </div>
    </header>
  );
};

export default HeaderBar;
