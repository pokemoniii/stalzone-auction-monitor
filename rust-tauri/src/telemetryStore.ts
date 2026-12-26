import { useSyncExternalStore } from "react";
import type { ScanMetrics } from "./types";

export interface TelemetrySnapshot {
  metrics: ScanMetrics | null;
  rps: number;
  statusText: string;
}

let current: TelemetrySnapshot = {
  metrics: null,
  rps: 0,
  statusText: "Готов к работе",
};

const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function setTelemetryProgress(metrics: ScanMetrics | null, rps: number) {
  current = { ...current, metrics, rps };
  emit();
}

export function setTelemetryMetrics(metrics: ScanMetrics | null) {
  current = { ...current, metrics };
  emit();
}

export function setTelemetryStatus(statusText: string) {
  if (current.statusText === statusText) return;
  current = { ...current, statusText };
  emit();
}

export function subscribeTelemetry(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getTelemetrySnapshot(): TelemetrySnapshot {
  return current;
}

export function useTelemetry(): TelemetrySnapshot {
  return useSyncExternalStore(subscribeTelemetry, getTelemetrySnapshot);
}
