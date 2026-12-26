import React from "react";
import { Check, Palette, RotateCcw, X } from "lucide-react";
import {
  DEFAULT_THEME,
  THEME_PRESETS,
  type StoredTheme,
  type ThemeColors,
} from "../theme";

export interface ThemeSettingsModalProps {
  open: boolean;
  theme: StoredTheme;
  onChange: (next: StoredTheme) => void;
  onClose: () => void;
}

const COLOR_FIELDS: { key: keyof ThemeColors; label: string; hint: string }[] = [
  { key: "bgApp", label: "Основной фон", hint: "Холст и задний план страниц" },
  { key: "bgSurface", label: "Панели и карточки", hint: "Фон блоков, таблиц и модалок" },
  { key: "accent", label: "Акцент", hint: "Кнопки, активные вкладки и выделения" },
  { key: "text", label: "Основной текст", hint: "Заголовки и читаемые значения" },
];

export const ThemeSettingsModal: React.FC<ThemeSettingsModalProps> = ({
  open,
  theme,
  onChange,
  onClose,
}) => {
  if (!open) return null;

  const handlePreset = (presetId: string) => {
    const preset = THEME_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    onChange({
      presetId: preset.id,
      colors: { ...preset.colors },
    });
  };

  const handleColorChange = (key: keyof ThemeColors, value: string) => {
    onChange({
      presetId: "custom",
      colors: {
        ...theme.colors,
        [key]: value,
      },
    });
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-dialog" style={{ maxWidth: 600 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div className="modal-title">
            <Palette size={16} className="text-copper" />
            <span>Тема оформления</span>
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div className="modal-body" style={{ gap: 16 }}>
          <div>
            <div className="form-label" style={{ marginBottom: 8 }}>
              Готовые пресеты
            </div>
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(160px, 1fr))",
                gap: 8,
              }}
            >
              {THEME_PRESETS.map((preset) => {
                const active = theme.presetId === preset.id;
                return (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => handlePreset(preset.id)}
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: 7,
                      padding: "9px 10px",
                      borderRadius: "var(--radius-md)",
                      border: `1.5px solid ${active ? preset.colors.accent : "var(--border)"}`,
                      backgroundColor: active ? "var(--bg-selected)" : "var(--bg-input)",
                      color: "var(--text-primary)",
                      cursor: "pointer",
                      textAlign: "left",
                      transition: "all var(--ease-fast)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <div style={{ display: "flex", gap: 4 }}>
                        {[preset.colors.bgApp, preset.colors.bgSurface, preset.colors.accent, preset.colors.text].map(
                          (c, idx) => (
                            <span
                              key={idx}
                              style={{
                                width: 14,
                                height: 14,
                                borderRadius: 4,
                                backgroundColor: c,
                                border: "1px solid rgba(255,255,255,0.22)",
                              }}
                            />
                          )
                        )}
                      </div>
                      {active && <Check size={13} style={{ color: preset.colors.accent }} />}
                    </div>
                    <div>
                      <div style={{ fontSize: 12, fontWeight: 700 }}>{preset.name}</div>
                      <div className="muted" style={{ fontSize: 10.5 }}>{preset.description}</div>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
              <span className="form-label">
                Свои цвета {theme.presetId === "custom" ? "• Пользовательская" : ""}
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => onChange(DEFAULT_THEME)}
              >
                <RotateCcw size={12} />
                Сбросить
              </button>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              {COLOR_FIELDS.map((field) => (
                <label
                  key={field.key}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    padding: "8px 10px",
                    borderRadius: "var(--radius-md)",
                    backgroundColor: "var(--bg-input)",
                    border: "1px solid var(--border)",
                    cursor: "pointer",
                  }}
                >
                  <input
                    type="color"
                    value={theme.colors[field.key]}
                    onChange={(e) => handleColorChange(field.key, e.target.value)}
                    style={{
                      width: 34,
                      height: 30,
                      padding: 0,
                      border: "none",
                      borderRadius: 6,
                      background: "transparent",
                      cursor: "pointer",
                      flexShrink: 0,
                    }}
                  />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 12, fontWeight: 600 }}>{field.label}</div>
                    <div className="muted mono" style={{ fontSize: 10.5 }}>
                      {theme.colors[field.key].toUpperCase()}
                    </div>
                  </div>
                </label>
              ))}
            </div>
          </div>

          <div
            style={{
              padding: "10px 12px",
              borderRadius: "var(--radius-md)",
              backgroundColor: theme.colors.bgApp,
              border: `1px solid ${theme.colors.accent}55`,
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div>
              <div style={{ fontSize: 12.5, fontWeight: 700, color: theme.colors.text }}>
                Предпросмотр темы
              </div>
              <div style={{ fontSize: 11, color: theme.colors.text, opacity: 0.72 }}>
                Изменения применяются сразу и сохраняются автоматически.
              </div>
            </div>
            <span
              style={{
                padding: "4px 10px",
                borderRadius: 999,
                fontSize: 11,
                fontWeight: 700,
                backgroundColor: `${theme.colors.accent}24`,
                border: `1px solid ${theme.colors.accent}88`,
                color: theme.colors.accent,
              }}
            >
              Акцент
            </span>
          </div>
        </div>

        <div className="modal-footer">
          <button type="button" className="btn btn-primary btn-sm" onClick={onClose}>
            Готово
          </button>
        </div>
      </div>
    </div>
  );
};

export default ThemeSettingsModal;
