import React, { memo, useEffect, useState } from "react";
import { itemIconUrl } from "../api";

export interface ItemIconProps {
  itemId: string | null | undefined;
  alt?: string;
  size?: number;
  className?: string;
  rarityColor?: string;
  title?: string;
}

const FAILED_ICON_TTL_MS = 5 * 60 * 1000;
const failedIconIds = new Map<string, number>();

function isIconRecentlyFailed(id: string | null | undefined): boolean {
  if (!id) return false;
  const ts = failedIconIds.get(id);
  if (ts == null) return false;
  if (Date.now() - ts > FAILED_ICON_TTL_MS) {
    failedIconIds.delete(id);
    return false;
  }
  return true;
}

/**
 * Renders an item icon served by the Rust `stalzone-icon://localhost/{itemId}.png`
 * custom URI protocol, falling back cleanly to a minimal crystal/hex SVG.
 */
export const ItemIcon: React.FC<ItemIconProps> = memo(({
  itemId,
  alt = "",
  size = 32,
  className = "",
  rarityColor,
  title,
}) => {
  const [failed, setFailed] = useState(() => isIconRecentlyFailed(itemId));

  useEffect(() => {
    setFailed(isIconRecentlyFailed(itemId));
  }, [itemId]);

  const accent = rarityColor || "#74809b";

  if (!itemId || failed) {
    return (
      <div
        className={className}
        title={title || alt}
        style={{
          width: size,
          height: size,
          minWidth: size,
          minHeight: size,
          borderRadius: Math.max(5, Math.round(size * 0.18)),
          background: `radial-gradient(circle at 50% 35%, ${accent}2a, #11151f 85%)`,
          border: `1px solid ${accent}48`,
          display: "inline-flex",
          alignItems: "center",
          justifyContent: "center",
          flexShrink: 0,
        }}
      >
        <svg
          width={Math.round(size * 0.58)}
          height={Math.round(size * 0.58)}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
        >
          <polygon
            points="12,2.5 20,7.5 18.5,17 12,21.5 5.5,17 4,7.5"
            fill={`${accent}28`}
            stroke={accent}
            strokeWidth="1.6"
            strokeLinejoin="round"
          />
          <polyline
            points="4,7.5 12,11.5 20,7.5"
            stroke={`${accent}90`}
            strokeWidth="1.2"
          />
          <line
            x1="12"
            y1="11.5"
            x2="12"
            y2="21.5"
            stroke={`${accent}90`}
            strokeWidth="1.2"
          />
        </svg>
      </div>
    );
  }

  return (
    <img
      src={itemIconUrl(itemId)}
      alt={alt}
      title={title || alt}
      width={size}
      height={size}
      loading="lazy"
      decoding="async"
      onError={() => {
        if (itemId) {
          if (failedIconIds.size > 2000) failedIconIds.clear();
          failedIconIds.set(itemId, Date.now());
        }
        setFailed(true);
      }}
      className={className}
      style={{
        width: size,
        height: size,
        minWidth: size,
        minHeight: size,
        objectFit: "contain",
        display: "block",
        flexShrink: 0,
        borderRadius: Math.max(4, Math.round(size * 0.14)),
      }}
    />
  );
});

export default ItemIcon;
