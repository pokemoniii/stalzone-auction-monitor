import React, { memo, useEffect, useRef } from "react";

export interface SnowfallOverlayProps {
  enabled: boolean;
  density?: number;
}

interface Flake {
  x: number;
  y: number;
  r: number;
  vy: number;
  vx: number;
  fillStyle: string;
  wobble: number;
  wobbleSpeed: number;
}

/**
 * Lightweight requestAnimationFrame canvas snowfall overlay toggled by `snow_enabled`.
 * Pauses when window/tab is hidden or reduced-motion is preferred, and caps at ~30 FPS.
 */
export const SnowfallOverlay: React.FC<SnowfallOverlayProps> = memo(({
  enabled,
  density = 48,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    if (!enabled) return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let rafId = 0;
    let width = window.innerWidth;
    let height = window.innerHeight;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);

    const resize = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();

    const makeFlake = (randomY: boolean): Flake => {
      const alpha = 0.16 + Math.random() * 0.36;
      return {
        x: Math.random() * width,
        y: randomY ? Math.random() * height : -10 - Math.random() * 40,
        r: 1.0 + Math.random() * 2.1,
        vy: 18 + Math.random() * 34,
        vx: -6 + Math.random() * 12,
        fillStyle: `rgba(235, 241, 255, ${alpha.toFixed(3)})`,
        wobble: Math.random() * Math.PI * 2,
        wobbleSpeed: 0.6 + Math.random() * 1.4,
      };
    };

    const flakes: Flake[] = Array.from({ length: density }, () => makeFlake(true));

    let lastDraw = performance.now();
    const FRAME_MS = 33; // ~30 FPS cap

    const tick = (now: number) => {
      if (document.hidden) {
        rafId = 0;
        return;
      }
      const elapsed = now - lastDraw;
      if (elapsed >= FRAME_MS) {
        const dt = Math.min(0.08, Math.max(0.001, elapsed / 1000));
        lastDraw = now;

        ctx.clearRect(0, 0, width, height);
        for (let i = 0; i < flakes.length; i++) {
          const f = flakes[i];
          f.wobble += f.wobbleSpeed * dt;
          f.y += f.vy * dt;
          f.x += (f.vx + Math.sin(f.wobble) * 14) * dt;

          if (f.y > height + 8) {
            flakes[i] = makeFlake(false);
            continue;
          }
          if (f.x < -10) f.x = width + 10;
          if (f.x > width + 10) f.x = -10;

          ctx.beginPath();
          ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
          ctx.fillStyle = f.fillStyle;
          ctx.fill();
        }
      }
      rafId = requestAnimationFrame(tick);
    };

    const onVisibility = () => {
      if (document.hidden) {
        if (rafId) {
          cancelAnimationFrame(rafId);
          rafId = 0;
        }
      } else if (!rafId) {
        lastDraw = performance.now();
        rafId = requestAnimationFrame(tick);
      }
    };

    window.addEventListener("resize", resize);
    document.addEventListener("visibilitychange", onVisibility);
    if (!document.hidden) {
      rafId = requestAnimationFrame(tick);
    }

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      document.removeEventListener("visibilitychange", onVisibility);
      ctx.clearRect(0, 0, width, height);
    };
  }, [enabled, density]);

  if (!enabled) return null;

  return <canvas ref={canvasRef} className="snowfall-canvas" aria-hidden="true" />;
});

export default SnowfallOverlay;
