import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  Download,
  Loader2,
  RefreshCw,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";
import {
  checkUpdates,
  downloadAndApplyUpdate,
  getLocalChangelog,
  onUpdaterProgress,
} from "../api";
import type { UpdateCheckResult } from "../types";

export interface UpdaterModalProps {
  open: boolean;
  currentVersion: string;
  onClose: () => void;
  onUpdateFound?: (hasUpdate: boolean) => void;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 Б";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} КБ`;
  return `${Math.round(bytes)} Б`;
}

export const UpdaterModal: React.FC<UpdaterModalProps> = ({
  open,
  currentVersion,
  onClose,
  onUpdateFound,
}) => {
  const [checking, setChecking] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [result, setResult] = useState<UpdateCheckResult | null>(null);
  const [localChangelog, setLocalChangelog] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<{ downloaded: number; total: number } | null>(null);

  const mountedRef = React.useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const runCheck = async () => {
    setChecking(true);
    setError(null);
    try {
      const res = await checkUpdates();
      if (!mountedRef.current) return;
      setResult(res);
      onUpdateFound?.(Boolean(res.has_update));
      if (res.error) setError(res.error);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (mountedRef.current) setChecking(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    getLocalChangelog()
      .then((text) => {
        if (!cancelled) setLocalChangelog(text);
      })
      .catch(() => {});
    runCheck();

    let unlisten: (() => void) | null = null;
    onUpdaterProgress((p) => {
      if (!cancelled) setProgress(p);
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
  }, [open]);

  if (!open) return null;

  const pct =
    progress && progress.total > 0
      ? Math.min(100, Math.round((progress.downloaded / progress.total) * 100))
      : 0;

  const latestAsset = result?.latest?.assets?.find(
    (a) => a.name === "STALZONE-Auction-Monitor.exe"
  ) ?? result?.latest?.assets?.[0];
  const resolvedVersion = result?.latest_version || result?.latest?.version || null;
  const resolvedName = result?.release_name || result?.latest?.name || "";
  const resolvedAssetUrl = result?.asset_url || latestAsset?.download_url || null;
  const resolvedAssetSize = result?.asset_size ?? latestAsset?.size ?? null;

  const handleInstall = async () => {
    if (!resolvedAssetUrl) return;
    setDownloading(true);
    setError(null);
    setProgress({ downloaded: 0, total: resolvedAssetSize || 0 });
    try {
      await downloadAndApplyUpdate(resolvedAssetUrl, resolvedAssetSize);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setDownloading(false);
    }
  };

  const changelogText =
    result?.changelog ||
    (result?.releases?.length
      ? result.releases
          .map((r) => `## ${r.name || r.tag_name}\n${r.body || ""}`.trim())
          .join("\n\n")
      : "") ||
    localChangelog ||
    "Нет данных о списке изменений.";

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Обновления"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !downloading) onClose();
      }}
    >
      <div className="modal-dialog modal-lg">
        <div className="modal-header">
          <div className="modal-title">
            <Sparkles size={17} className="text-copper" />
            <span>Обновления и история изменений</span>
            <span className="pill pill-copper mono">v{currentVersion}</span>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={onClose}
            disabled={downloading}
            aria-label="Закрыть"
          >
            <X size={16} />
          </button>
        </div>

        <div className="modal-body">
          <div
            className="panel"
            style={{
              padding: "12px 14px",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              backgroundColor: "var(--bg-app)",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              {checking ? (
                <Loader2 size={18} className="text-blue" />
              ) : result?.has_update ? (
                <Download size={18} className="text-green" />
              ) : error ? (
                <XCircle size={18} className="text-red" />
              ) : (
                <CheckCircle2 size={18} className="text-green" />
              )}
              <div>
                <div style={{ fontWeight: 700, fontSize: 13 }}>
                  {checking
                    ? "Проверка релизов на GitHub..."
                    : result?.has_update
                    ? `Доступна новая версия: v${resolvedVersion || "?"}`
                    : error
                    ? "Не удалось проверить обновления"
                    : "У вас установлена актуальная версия"}
                </div>
                <div className="form-hint">
                  {resolvedName ||
                    "Репозиторий: pokemoniii/stalzone-auction-monitor"}
                </div>
              </div>
            </div>

            <button
              type="button"
              className="btn btn-sm"
              onClick={runCheck}
              disabled={checking || downloading}
            >
              <RefreshCw size={13} />
              <span>Проверить</span>
            </button>
          </div>

          {error && (
            <div
              className="pill pill-red"
              style={{ borderRadius: "var(--radius-md)", padding: "8px 12px", whiteSpace: "normal" }}
            >
              {error}
            </div>
          )}

          {downloading && progress && (
            <div className="form-field">
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  fontSize: 11.5,
                }}
              >
                <span className="secondary">Загрузка обновления...</span>
                <span className="mono">
                  {formatBytes(progress.downloaded)}
                  {progress.total > 0 ? ` / ${formatBytes(progress.total)} (${pct}%)` : ""}
                </span>
              </div>
              <div className="progress-track">
                <div className="progress-fill" style={{ width: `${pct}%` }} />
              </div>
            </div>
          )}

          <div className="form-field">
            <span className="form-label">Список изменений</span>
            <pre
              style={{
                margin: 0,
                padding: 12,
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border)",
                color: "var(--text-secondary)",
                fontFamily: "var(--font-sans)",
                fontSize: 12,
                lineHeight: 1.5,
                whiteSpace: "pre-wrap",
                maxHeight: 280,
                overflowY: "auto",
              }}
            >
              {changelogText}
            </pre>
          </div>
        </div>

        <div className="modal-footer">
          <button
            type="button"
            className="btn btn-ghost"
            onClick={onClose}
            disabled={downloading}
          >
            Закрыть
          </button>

          {result?.has_update && resolvedAssetUrl && (
            <button
              type="button"
              className="btn btn-success"
              onClick={handleInstall}
              disabled={downloading}
            >
              <Download size={14} />
              <span>
                {downloading
                  ? "Установка..."
                  : `Скачать и установить${resolvedAssetSize ? ` (${formatBytes(resolvedAssetSize)})` : ""}`}
              </span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
};

export default UpdaterModal;
