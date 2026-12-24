import React, { useEffect, useRef } from "react";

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
  alpha: number;
  wobble: number;
  wobbleSpeed: number;
}

/**
 * Lightweight requestAnimationFrame canvas snowfall overlay toggled by `snow_enabled`.
 */
export const SnowfallOverlay: React.FC<SnowfallOverlayProps> = ({
  enabled,
  density = 48,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    if (!enabled) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let rafId = 0;
    let width = (canvas.width = window.innerWidth);
    let height = (canvas.height = window.innerHeight);

    const makeFlake = (randomY: boolean): Flake => ({
      x: Math.random() * width,
      y: randomY ? Math.random() * height : -10 - Math.random() * 40,
      r: 1.0 + Math.random() * 2.1,
      vy: 18 + Math.random() * 34,
      vx: -6 + Math.random() * 12,
      alpha: 0.16 + Math.random() * 0.36,
      wobble: Math.random() * Math.PI * 2,
      wobbleSpeed: 0.6 + Math.random() * 1.4,
    });

    const flakes: Flake[] = Array.from({ length: density }, () =>
      makeFlake(true)
    );

    const onResize = () => {
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    };
    window.addEventListener("resize", onResize);

    let last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - last) / 1000));
      last = now;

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
        ctx.fillStyle = `rgba(235, 241, 255, ${f.alpha.toFixed(3)})`;
        ctx.fill();
      }
      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", onResize);
      ctx.clearRect(0, 0, width, height);
    };
  }, [enabled, density]);

  if (!enabled) return null;

  return <canvas ref={canvasRef} className="snowfall-canvas" aria-hidden="true" />;
};

export default SnowfallOverlay;
