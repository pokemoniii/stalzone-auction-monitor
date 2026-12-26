import React, { useEffect, useMemo, useRef, useState } from "react";
import { fmtCompactRub, fmtRub } from "../api";
import type { ChartCluster, SaleRecord } from "../types";

export interface PriceChartPoint {
  ts: number;
  price: number;
  minPrice?: number;
  maxPrice?: number;
  amount: number;
  count: number;
  label?: string;
  color?: string;
}

export interface PriceChartProps {
  sales?: SaleRecord[];
  clusters?: ChartCluster[];
  height?: number;
  median?: number | null;
  p25?: number | null;
  p75?: number | null;
  emptyText?: string;
}

const QLT_COLORS: Record<number, string> = {
  0: "#e5e7eb",
  1: "#4ade80",
  2: "#5b9bff",
  3: "#d273ff",
  4: "#ff5252",
  5: "#ffd43b",
};

const PAD = { top: 18, right: 64, bottom: 28, left: 16 };

function formatTimeTick(tsSec: number, spanSec: number): string {
  const d = new Date(tsSec * 1000);
  if (spanSec <= 86400 * 1.5) {
    return d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit" });
}

function formatFullTime(tsSec: number): string {
  const d = new Date(tsSec * 1000);
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Interactive SVG scatter + line price history chart with wheel zoom,
 * hover tooltips, and median / P25 / P75 reference lines.
 */
export const PriceChart: React.FC<PriceChartProps> = ({
  sales = [],
  clusters = [],
  height = 240,
  median = null,
  p25 = null,
  p75 = null,
  emptyText = "Нет данных о продажах за выбранный период",
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [zoomRange, setZoomRange] = useState<[number, number] | null>(null);

  const width = 760;
  const plotW = width - PAD.left - PAD.right;
  const plotH = height - PAD.top - PAD.bottom;

  const allPoints = useMemo<PriceChartPoint[]>(() => {
    if (clusters.length > 0) {
      return clusters
        .map((c) => ({
          ts: c.ts,
          price: c.unit_price,
          minPrice: c.min_unit,
          maxPrice: c.max_unit,
          amount: c.total_amount,
          count: c.sales_count,
          label: c.variants_summary || undefined,
          color: QLT_COLORS[c.dominant_qlt] || "var(--blue)",
        }))
        .sort((a, b) => a.ts - b.ts);
    }
    return sales
      .map((s) => {
        const ts =
          typeof s.ts === "number"
            ? s.ts
            : s.time_iso
            ? Date.parse(s.time_iso) / 1000
            : NaN;
        if (!Number.isFinite(ts)) return null;
        const q = s.quality ?? s.tier?.[0] ?? 0;
        return {
          ts,
          price: s.unit_price,
          amount: s.amount,
          count: 1,
          label: s.variant_str || undefined,
          color: QLT_COLORS[q] || "var(--blue)",
        };
      })
      .filter((p): p is NonNullable<typeof p> => p !== null)
      .sort((a, b) => a.ts - b.ts);
  }, [sales, clusters]);

  const [fullMinT, fullMaxT] = useMemo<[number, number]>(() => {
    if (allPoints.length === 0) return [0, 1];
    const min = allPoints[0].ts;
    const max = allPoints[allPoints.length - 1].ts;
    return max > min ? [min, max] : [min - 60, max + 60];
  }, [allPoints]);

  // Reset stale zoom when dataset window changes (item switch / timeframe / tier filter).
  useEffect(() => {
    setZoomRange(null);
    setHoverIdx(null);
  }, [fullMinT, fullMaxT]);

  const [viewMinT, viewMaxT] = zoomRange ?? [fullMinT, fullMaxT];
  const visiblePoints = useMemo(
    () => allPoints.filter((p) => p.ts >= viewMinT && p.ts <= viewMaxT),
    [allPoints, viewMinT, viewMaxT]
  );

  const [minP, maxP] = useMemo<[number, number]>(() => {
    let lo = Infinity;
    let hi = -Infinity;
    const consider = (v: number | null | undefined) => {
      if (v != null && Number.isFinite(v)) {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    };
    for (const p of visiblePoints) {
      consider(p.minPrice ?? p.price);
      consider(p.maxPrice ?? p.price);
    }
    consider(p25);
    consider(p75);
    consider(median);
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return [0, 100];
    if (hi <= lo) {
      lo = Math.max(0, lo * 0.9);
      hi = hi * 1.1 + 1;
    } else {
      const pad = (hi - lo) * 0.08;
      lo = Math.max(0, lo - pad);
      hi = hi + pad;
    }
    return [lo, hi];
  }, [visiblePoints, p25, p75, median]);

  const xOf = (ts: number) =>
    PAD.left + ((ts - viewMinT) / Math.max(1e-6, viewMaxT - viewMinT)) * plotW;
  const yOf = (price: number) =>
    PAD.top + (1 - (price - minP) / Math.max(1e-6, maxP - minP)) * plotH;

  const linePath = useMemo(() => {
    if (visiblePoints.length < 2) return "";
    return visiblePoints
      .map(
        (p, i) => `${i === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yOf(p.price).toFixed(1)}`
      )
      .join(" ");
  }, [visiblePoints, viewMinT, viewMaxT, minP, maxP]);

  const wheelStateRef = useRef({ allLen: 0, viewMinT: 0, viewMaxT: 1, fullMinT: 0, fullMaxT: 1 });
  wheelStateRef.current = {
    allLen: allPoints.length,
    viewMinT,
    viewMaxT,
    fullMinT,
    fullMaxT,
  };

  // Attach non-passive wheel listener so preventDefault reliably blocks page scroll.
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const st = wheelStateRef.current;
      if (st.allLen < 2) return;
      e.preventDefault();
      const factor = e.deltaY < 0 ? 0.78 : 1.28;
      const rect = el.getBoundingClientRect();
      const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
      const curSpan = st.viewMaxT - st.viewMinT;
      const fullSpan = st.fullMaxT - st.fullMinT;
      const nextSpan = Math.min(fullSpan, Math.max(fullSpan * 0.02, curSpan * factor));
      if (nextSpan >= fullSpan * 0.999) {
        setZoomRange(null);
        return;
      }
      const anchor = st.viewMinT + curSpan * relX;
      let nextMin = anchor - nextSpan * relX;
      let nextMax = nextMin + nextSpan;
      if (nextMin < st.fullMinT) {
        nextMin = st.fullMinT;
        nextMax = nextMin + nextSpan;
      }
      if (nextMax > st.fullMaxT) {
        nextMax = st.fullMaxT;
        nextMin = nextMax - nextSpan;
      }
      setZoomRange([nextMin, nextMax]);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [allPoints.length]);

  if (allPoints.length === 0) {
    return (
      <div
        className="panel"
        style={{
          height,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: "var(--text-muted)",
          fontSize: 12.5,
        }}
      >
        {emptyText}
      </div>
    );
  }

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => minP + (maxP - minP) * t);
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map(
    (t) => viewMinT + (viewMaxT - viewMinT) * t
  );
  const hovered = hoverIdx != null ? visiblePoints[hoverIdx] : null;

  return (
    <div
      ref={wrapRef}
      style={{
        position: "relative",
        width: "100%",
        userSelect: "none",
      }}
    >
      {zoomRange && (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => setZoomRange(null)}
          style={{ position: "absolute", top: 6, right: 72, zIndex: 5 }}
        >
          Сброс зума
        </button>
      )}

      <svg
        ref={svgRef}
        viewBox={`0 0 ${width} ${height}`}
        style={{
          width: "100%",
          height,
          display: "block",
          backgroundColor: "var(--bg-input)",
          borderRadius: "var(--radius-md)",
          border: "1px solid var(--border)",
        }}
        onMouseLeave={() => setHoverIdx(null)}
      >
        {/* Horizontal grid & Y axis labels */}
        {yTicks.map((val, i) => {
          const y = yOf(val);
          return (
            <g key={i}>
              <line
                x1={PAD.left}
                x2={width - PAD.right}
                y1={y}
                y2={y}
                stroke="var(--border-subtle)"
                strokeWidth="1"
              />
              <text
                x={width - PAD.right + 6}
                y={y + 4}
                fill="var(--text-muted)"
                fontSize="10"
                fontFamily="var(--font-mono)"
              >
                {fmtCompactRub(val)}
              </text>
            </g>
          );
        })}

        {/* P25 - P75 band */}
        {p25 != null && p75 != null && (
          <rect
            x={PAD.left}
            width={plotW}
            y={Math.min(yOf(p75), yOf(p25))}
            height={Math.max(1, Math.abs(yOf(p25) - yOf(p75)))}
            fill="rgba(122, 162, 247, 0.08)"
          />
        )}

        {/* Median line */}
        {median != null && (
          <g>
            <line
              x1={PAD.left}
              x2={width - PAD.right}
              y1={yOf(median)}
              y2={yOf(median)}
              stroke="var(--copper)"
              strokeWidth="1.2"
              strokeDasharray="5 4"
            />
          </g>
        )}

        {/* Price line */}
        {linePath && (
          <path
            d={linePath}
            fill="none"
            stroke="rgba(122, 162, 247, 0.55)"
            strokeWidth="1.6"
            strokeLinejoin="round"
          />
        )}

        {/* Range whiskers & scatter dots */}
        {visiblePoints.map((p, i) => {
          const cx = xOf(p.ts);
          const cy = yOf(p.price);
          const r = p.count > 1 ? Math.min(8, 3.4 + Math.log2(p.count) * 1.1) : 3.2;
          const active = hoverIdx === i;
          return (
            <g key={`${p.ts}-${i}`}>
              {p.minPrice != null && p.maxPrice != null && p.maxPrice > p.minPrice && (
                <line
                  x1={cx}
                  x2={cx}
                  y1={yOf(p.minPrice)}
                  y2={yOf(p.maxPrice)}
                  stroke={p.color || "var(--blue)"}
                  strokeOpacity="0.4"
                  strokeWidth="1.4"
                />
              )}
              <circle
                cx={cx}
                cy={cy}
                r={active ? r + 2.2 : r}
                fill={p.color || "var(--blue)"}
                fillOpacity={active ? 1 : 0.85}
                stroke={active ? "var(--text-primary)" : "#0d1017"}
                strokeWidth={active ? 1.8 : 1}
                style={{ cursor: "crosshair" }}
                onMouseEnter={() => setHoverIdx(i)}
              />
            </g>
          );
        })}

        {/* X axis ticks */}
        {xTicks.map((ts, i) => (
          <text
            key={i}
            x={xOf(ts)}
            y={height - 8}
            textAnchor="middle"
            fill="var(--text-muted)"
            fontSize="10"
            fontFamily="var(--font-mono)"
          >
            {formatTimeTick(ts, viewMaxT - viewMinT)}
          </text>
        ))}
      </svg>

      {/* Hover Tooltip */}
      {hovered && (
        <div
          style={{
            position: "absolute",
            left: Math.min(Math.max(12, (xOf(hovered.ts) / width) * 100), 72) + "%",
            top: 8,
            pointerEvents: "none",
            padding: "7px 10px",
            borderRadius: "var(--radius-md)",
            backgroundColor: "rgba(21, 25, 35, 0.96)",
            border: "1px solid var(--border-strong)",
            boxShadow: "var(--shadow-popover)",
            fontSize: 11.5,
            zIndex: 10,
            whiteSpace: "nowrap",
          }}
        >
          <div style={{ fontWeight: 700, color: "var(--copper-soft)" }} className="mono">
            {fmtRub(hovered.price)} ₽/шт
          </div>
          <div className="muted" style={{ fontSize: 10.5 }}>
            {formatFullTime(hovered.ts)}
          </div>
          <div className="secondary" style={{ fontSize: 10.5 }}>
            Кол-во: {hovered.amount} шт · Сделок: {hovered.count}
          </div>
          {hovered.label && (
            <div className="text-blue" style={{ fontSize: 10.5 }}>
              {hovered.label}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default PriceChart;
