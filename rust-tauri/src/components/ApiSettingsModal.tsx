import React, { useEffect, useState } from "react";
import { CheckCircle2, Loader2, ShieldCheck, X, XCircle } from "lucide-react";
import { saveConfig, testApiConnection } from "../api";
import type { MonitorConfig, Region, SpeedPreset } from "../types";

export interface ApiSettingsModalProps {
  open: boolean;
  config: MonitorConfig;
  onClose: () => void;
  onSaved: (config: MonitorConfig) => void;
}

const REGIONS: { value: Region; label: string }[] = [
  { value: "ru", label: "RU — Россия" },
  { value: "eu", label: "EU — Европа" },
  { value: "na", label: "NA — Северная Америка" },
  { value: "sea", label: "SEA — Азия" },
];

const SPEEDS: { value: SpeedPreset; label: string; desc: string }[] = [
  {
    value: "careful",
    label: "Бережный",
    desc: "12 потоков · 2.8–4.0 req/s (минимум 429)",
  },
  {
    value: "fast",
    label: "Быстрый",
    desc: "22 потока · 5.5–6.45 req/s (баланс)",
  },
  {
    value: "auto_max",
    label: "Авто-макс",
    desc: "28 потоков · до 6.66 req/s (адаптивный лимит)",
  },
];

export const ApiSettingsModal: React.FC<ApiSettingsModalProps> = ({
  open,
  config,
  onClose,
  onSaved,
}) => {
  const [draft, setDraft] = useState<MonitorConfig>(config);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);

  const wasOpenRef = React.useRef(false);
  useEffect(() => {
    if (open && !wasOpenRef.current) {
      setDraft({ ...config });
      setTestResult(null);
    }
    wasOpenRef.current = open;
  }, [open, config]);

  if (!open) return null;

  const isProd = draft.mode === "prod";

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await testApiConnection({
        mode: draft.mode,
        region: draft.region,
        client_id: draft.client_id || "",
        client_secret: draft.client_secret || "",
        bearer_token: draft.bearer_token || "",
      });
      setTestResult(res);
    } catch (err) {
      setTestResult({
        ok: false,
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const saved = await saveConfig(draft);
      onSaved(saved);
      onClose();
    } catch (err) {
      setTestResult({
        ok: false,
        message: `Ошибка сохранения: ${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Настройки API"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-dialog">
        <div className="modal-header">
          <div className="modal-title">
            <ShieldCheck size={17} className="text-copper" />
            <span>Настройки API и подключения</span>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={onClose}
            aria-label="Закрыть"
          >
            <X size={16} />
          </button>
        </div>

        <div className="modal-body">
          <div className="form-field">
            <span className="form-label">Режим API</span>
            <div className="segmented" style={{ alignSelf: "flex-start" }}>
              <button
                type="button"
                className={`segmented-btn${!isProd ? " active" : ""}`}
                onClick={() => setDraft((d) => ({ ...d, mode: "demo" }))}
              >
                DEMO (dapi.stalzone.com)
              </button>
              <button
                type="button"
                className={`segmented-btn${isProd ? " active" : ""}`}
                onClick={() => setDraft((d) => ({ ...d, mode: "prod" }))}
              >
                PROD (eapi.stalzone.net)
              </button>
            </div>
            <span className="form-hint">
              {isProd
                ? "Боевой API требует OAuth2 Client ID/Secret или ручной Bearer токен."
                : "Демо-режим использует встроенный публичный JWT токен и не требует авторизации."}
            </span>
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: 12,
            }}
          >
            <label className="form-field">
              <span className="form-label">Регион</span>
              <select
                className="select"
                value={draft.region}
                onChange={(e) =>
                  setDraft((d) => ({ ...d, region: e.target.value }))
                }
              >
                {REGIONS.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="form-field">
              <span className="form-label">Скорость сканирования</span>
              <select
                className="select"
                value={draft.speed}
                onChange={(e) =>
                  setDraft((d) => ({ ...d, speed: e.target.value }))
                }
              >
                {SPEEDS.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <span className="form-hint" style={{ marginTop: -8 }}>
            {SPEEDS.find((s) => s.value === draft.speed)?.desc}
          </span>

          {isProd && (
            <div
              className="panel"
              style={{
                padding: 12,
                display: "flex",
                flexDirection: "column",
                gap: 10,
                backgroundColor: "var(--bg-app)",
              }}
            >
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: 10,
                }}
              >
                <label className="form-field">
                  <span className="form-label">Client ID</span>
                  <input
                    type="text"
                    className="input mono"
                    placeholder="EXBO Client ID"
                    value={draft.client_id}
                    onChange={(e) =>
                      setDraft((d) => ({ ...d, client_id: e.target.value }))
                    }
                  />
                </label>

                <label className="form-field">
                  <span className="form-label">Client Secret</span>
                  <input
                    type="password"
                    className="input mono"
                    placeholder="EXBO Client Secret"
                    value={draft.client_secret}
                    onChange={(e) =>
                      setDraft((d) => ({ ...d, client_secret: e.target.value }))
                    }
                  />
                </label>
              </div>

              <label className="form-field">
                <span className="form-label">
                  Bearer Token (необязательно, переопределяет OAuth2)
                </span>
                <input
                  type="password"
                  className="input mono"
                  placeholder="eyJ..."
                  value={draft.bearer_token}
                  onChange={(e) =>
                    setDraft((d) => ({ ...d, bearer_token: e.target.value }))
                  }
                />
              </label>

              <span className="form-hint">
                Секреты сохраняются отдельно в{" "}
                <code className="mono">
                  %LOCALAPPDATA%\StalzoneAuctionMonitor\credentials.json
                </code>{" "}
                и не попадают в <code className="mono">data/config.json</code>.
              </span>
            </div>
          )}

          {testResult && (
            <div
              className={`pill ${testResult.ok ? "pill-green" : "pill-red"}`}
              style={{
                borderRadius: "var(--radius-md)",
                padding: "9px 12px",
                whiteSpace: "normal",
                alignItems: "flex-start",
              }}
            >
              {testResult.ok ? (
                <CheckCircle2 size={15} style={{ flexShrink: 0, marginTop: 1 }} />
              ) : (
                <XCircle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
              )}
              <span>{testResult.message}</span>
            </div>
          )}
        </div>

        <div className="modal-footer" style={{ justifyContent: "space-between" }}>
          <button
            type="button"
            className="btn"
            onClick={handleTest}
            disabled={testing || saving}
          >
            {testing && <Loader2 size={14} className="spin" />}
            <span>{testing ? "Проверка..." : "Проверить соединение"}</span>
          </button>

          <div style={{ display: "flex", gap: 8 }}>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={onClose}
              disabled={saving}
            >
              Отмена
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleSave}
              disabled={saving}
            >
              {saving ? "Сохранение..." : "Сохранить"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default ApiSettingsModal;
