import React from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

export interface ErrorBoundaryProps {
  children: React.ReactNode;
  fallbackTitle?: string;
  resetKey?: string | number;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
  info: string | null;
  showDetails: boolean;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = {
      hasError: false,
      error: null,
      info: null,
      showDetails: false,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo): void {
    console.error("[ErrorBoundary] Caught render error:", error, errorInfo);
    this.setState({
      error,
      info: errorInfo.componentStack || null,
    });
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, error: null, info: null, showDetails: false });
    }
  }

  handleReset = (): void => {
    this.setState({ hasError: false, error: null, info: null, showDetails: false });
  };

  render(): React.ReactNode {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const msg = this.state.error?.message || "Неизвестная ошибка интерфейса";
    const stack = this.state.error?.stack || "";

    return (
      <div
        className="page-stub"
        style={{
          padding: 32,
          backgroundColor: "var(--bg-app)",
          color: "var(--text-primary)",
          minHeight: 260,
        }}
      >
        <div
          className="page-stub-card"
          style={{
            maxWidth: 560,
            borderColor: "var(--red-border)",
            backgroundColor: "var(--bg-surface)",
            textAlign: "left",
            alignItems: "stretch",
            gap: 12,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <AlertTriangle size={22} className="text-red" style={{ flexShrink: 0 }} />
            <div>
              <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
                {this.props.fallbackTitle || "Произошла ошибка на этой вкладке"}
              </div>
              <div className="muted" style={{ fontSize: 11.5 }}>
                Остальная часть приложения продолжает работать. Вы можете переключить вкладку или повторить загрузку.
              </div>
            </div>
          </div>

          <div
            className="mono"
            style={{
              padding: "9px 12px",
              borderRadius: "var(--radius-md)",
              backgroundColor: "var(--red-bg)",
              border: "1px solid var(--red-border)",
              color: "var(--red-soft)",
              fontSize: 12,
              wordBreak: "break-word",
            }}
          >
            {msg}
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="btn btn-primary btn-sm" onClick={this.handleReset}>
              <RotateCcw size={13} />
              Попробовать снова
            </button>
            {(stack || this.state.info) && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => this.setState((s) => ({ ...s, showDetails: !s.showDetails }))}
              >
                {this.state.showDetails ? "Скрыть детали" : "Показать детали"}
              </button>
            )}
          </div>

          {this.state.showDetails && (stack || this.state.info) && (
            <pre
              className="mono"
              style={{
                margin: 0,
                padding: 10,
                maxHeight: 200,
                overflow: "auto",
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--bg-input)",
                border: "1px solid var(--border)",
                color: "var(--text-secondary)",
                fontSize: 10.5,
                whiteSpace: "pre-wrap",
              }}
            >
              {[stack, this.state.info].filter(Boolean).join("\n\n")}
            </pre>
          )}
        </div>
      </div>
    );
  }
}

export default ErrorBoundary;
