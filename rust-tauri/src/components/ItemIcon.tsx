import React, { useEffect, useState } from "react";
import { itemIconUrl } from "../api";

export interface ItemIconProps {
  itemId: string | null | undefined;
  alt?: string;
  size?: number;
  className?: string;
  rarityColor?: string;
  title?: string;
}

/**
 * Renders an item icon served by the Rust `stalzone-icon://localhost/{itemId}.png`
 * custom URI protocol, falling back cleanly to a minimal crystal/hex SVG.
 */
export const ItemIcon: React.FC<ItemIconProps> = ({
  itemId,
  alt = "",
  size = 32,
  className = "",
  rarityColor,
  title,
}) => {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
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
      onError={() => setFailed(true)}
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
};

export default ItemIcon;
