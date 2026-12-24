import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

export interface RichTooltipProps {
  title?: string;
  body?: string;
  hint?: string;
  content?: React.ReactNode;
  placement?: "top" | "bottom" | "right" | "left";
  delayMs?: number;
  maxWidth?: number;
  disabled?: boolean;
  children: React.ReactElement;
}

export const RichTooltip: React.FC<RichTooltipProps> = ({
  title,
  body,
  hint,
  content,
  placement = "top",
  delayMs = 240,
  maxWidth = 300,
  disabled = false,
  children,
}) => {
  const [visible, setVisible] = useState(false);
  const [coords, setCoords] = useState<{ top: number; left: number; ready: boolean }>({
    top: -9999,
    left: -9999,
    ready: false,
  });
  const anchorRef = useRef<HTMLSpanElement | null>(null);
  const tipRef = useRef<HTMLDivElement | null>(null);
  const timerRef = useRef<number | null>(null);

  const hasContent = Boolean(content || title || body || hint);

  const hide = useCallback(() => {
    if (timerRef.current != null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    setVisible(false);
    setCoords((c) => (c.ready ? { ...c, ready: false } : c));
  }, []);

  const show = useCallback(() => {
    if (disabled || !hasContent) return;
    if (timerRef.current != null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      setVisible(true);
    }, delayMs);
  }, [disabled, hasContent, delayMs]);

  useEffect(() => {
    return () => {
      if (timerRef.current != null) window.clearTimeout(timerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!visible) return;
    const anchor = anchorRef.current;
    const tip = tipRef.current;
    if (!anchor || !tip) return;

    const aRect = anchor.getBoundingClientRect();
    const tRect = tip.getBoundingClientRect();
    const gap = 8;
    const pad = 10;
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let top = 0;
    let left = 0;

    if (placement === "right") {
      left = aRect.right + gap;
      top = aRect.top + (aRect.height - tRect.height) / 2;
      if (left + tRect.width > vw - pad) {
        left = aRect.left - tRect.width - gap;
      }
    } else if (placement === "left") {
      left = aRect.left - tRect.width - gap;
      top = aRect.top + (aRect.height - tRect.height) / 2;
      if (left < pad) {
        left = aRect.right + gap;
      }
    } else if (placement === "bottom") {
      top = aRect.bottom + gap;
      left = aRect.left + (aRect.width - tRect.width) / 2;
      if (top + tRect.height > vh - pad) {
        top = aRect.top - tRect.height - gap;
      }
    } else {
      top = aRect.top - tRect.height - gap;
      left = aRect.left + (aRect.width - tRect.width) / 2;
      if (top < pad) {
        top = aRect.bottom + gap;
      }
    }

    left = Math.max(pad, Math.min(vw - tRect.width - pad, left));
    top = Math.max(pad, Math.min(vh - tRect.height - pad, top));

    setCoords({ top, left, ready: true });
  }, [visible, placement, title, body, hint, content]);

  if (!hasContent) {
    return children;
  }

  return (
    <>
      <span
        ref={anchorRef}
        className="rich-tooltip-anchor"
        onMouseEnter={show}
        onMouseLeave={hide}
        onMouseDown={hide}
        onFocus={show}
        onBlur={hide}
      >
        {children}
      </span>
      {visible &&
        createPortal(
          <div
            ref={tipRef}
            className="rich-tooltip"
            role="tooltip"
            style={{
              top: coords.top,
              left: coords.left,
              maxWidth,
              opacity: coords.ready ? 1 : 0,
            }}
          >
            {content ? (
              content
            ) : (
              <>
                {title && <div className="rich-tooltip-title">{title}</div>}
                {body && <div className="rich-tooltip-body">{body}</div>}
                {hint && <div className="rich-tooltip-hint">{hint}</div>}
              </>
            )}
          </div>,
          document.body
        )}
    </>
  );
};

export default RichTooltip;
