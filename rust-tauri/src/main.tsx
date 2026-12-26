import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { applyThemeToDocument, loadStoredTheme } from "./theme";
import "./index.css";

// Apply persisted color theme immediately before first paint
applyThemeToDocument(loadStoredTheme());

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <ErrorBoundary fallbackTitle="Критическая ошибка приложения">
      <App />
    </ErrorBoundary>
  </React.StrictMode>
);
