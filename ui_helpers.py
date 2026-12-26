"""Shared helpers, design tokens, smooth Qt animations, and intuitive UX widgets for STALZONE Auction Monitor."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import html
import math
import os
from pathlib import Path
import statistics
from typing import Callable

from analyzer import (
    MAX_UPGRADE_LEVEL,
    MIN_UPGRADE_LEVEL,
    DealResult,
    SaleRecord,
    _clean_anomalies,
    deal_matches_filters,
)
from catalog import (
    CATEGORY_RU,
    ItemInfo,
    item_matches_query,
    resolve_local_asset_path,
)


UPGRADE_LABELS = [f"+{i}" for i in range(MIN_UPGRADE_LEVEL, MAX_UPGRADE_LEVEL + 1)]
CATEGORY_RU_TO_KEY = {v: k for k, v in CATEGORY_RU.items()}
TIMEFRAME_OPTIONS: list[tuple[str, str]] = [
    ("24h", "24ч"),
    ("7d", "7д"),
    ("30d", "30д"),
    ("all", "Всё"),
]
AUTO_INTERVAL_OPTIONS: list[str] = ["15с", "30с", "60с"]
CATALOG_ROW_LIMIT = 500


def fmt_rub(val: float) -> str:
    """Format a ruble amount with space thousands separators."""
    return f"{round(val):,}".replace(",", " ")


def parse_upgrade_level(raw: str, default: int = MIN_UPGRADE_LEVEL) -> int:
    """Parse enhancement level string like '+5' or '5' and clamp to [0, 15]."""
    cleaned = raw.strip().lstrip("+")
    try:
        val = int(cleaned)
    except ValueError:
        return default
    return max(MIN_UPGRADE_LEVEL, min(MAX_UPGRADE_LEVEL, val))


def parse_interval_sec(raw: str) -> int:
    """Parse auto-refresh interval string like '30с' into clamped seconds [5, 300]."""
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        val = int(digits)
    except ValueError:
        return 30
    return max(5, min(300, val))


def parse_target_price(raw: str) -> tuple[bool, float | None]:
    """Parse optional positive target price; supports Russian comma decimals."""
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return True, None
    try:
        val = float(cleaned)
    except ValueError:
        return False, None
    if not math.isfinite(val) or val <= 0:
        return False, None
    return True, val


def filter_deals(
    deals: list[DealResult],
    *,
    query: str = "",
    category: str = "all",
    allowed_qualities: set[int] | list[int] | tuple[int, ...] | None = None,
    min_upgrade: int = MIN_UPGRADE_LEVEL,
    max_upgrade: int = MAX_UPGRADE_LEVEL,
    allowed_upgrades: set[int] | list[int] | tuple[int, ...] | None = None,
    catalog_by_id: dict[str, ItemInfo] | None = None,
) -> list[DealResult]:
    """Filter deals by category, quality, enhancement range or set, and text query."""
    q = query.strip().lower()
    allowed_set = set(allowed_qualities) if allowed_qualities is not None else None
    allowed_upg_set = set(allowed_upgrades) if allowed_upgrades is not None else None
    result: list[DealResult] = []
    for d in deals:
        item = catalog_by_id.get(d.item_id) if catalog_by_id is not None else None
        deal_cat = d.category or (item.category if item is not None else CATEGORY_RU_TO_KEY.get(d.category_ru, ""))
        if category and category != "all" and deal_cat != category:
            continue
        if not deal_matches_filters(
            d,
            allowed_qualities=allowed_set,
            min_upgrade=min_upgrade,
            max_upgrade=max_upgrade,
            allowed_upgrades=allowed_upg_set,
            item=item,
        ):
            continue
        if q:
            matched_text = (
                q in d.display_name.lower()
                or q in d.item_name.lower()
                or q in d.category_ru.lower()
                or (item is not None and item_matches_query(item, q))
            )
            if not matched_text:
                continue
        result.append(d)
    return result


def sort_deals(deals: list[DealResult], col: str, desc: bool) -> list[DealResult]:
    """Sort deals by column, using ISO end time for chronological remaining-time sorting."""
    if col == "end_time_str":
        with_iso = [d for d in deals if d.end_time_iso]
        without_iso = [d for d in deals if not d.end_time_iso]
        with_iso.sort(key=lambda d: d.end_time_iso, reverse=desc)
        return with_iso + without_iso
    if col == "sales_24h":
        known = [d for d in deals if d.sales_24h is not None]
        unknown = [d for d in deals if d.sales_24h is None]
        known.sort(
            key=lambda d: (
                d.sales_24h_tier if (d.is_tiered and d.sales_24h_tier is not None) else (d.sales_24h or 0),
                d.sales_24h or 0,
                1 if d.sales_24h_capped else 0,
                d.profit_total,
            ),
            reverse=desc,
        )
        return known + unknown
    return sorted(deals, key=lambda d: getattr(d, col), reverse=desc)


def enable_dpi_awareness() -> None:
    """Enable Windows DPI awareness and taskbar AppUserModelID."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("stalzone.auction.monitor")
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def set_low_process_priority() -> bool:
    """Lower Windows process priority to BELOW_NORMAL so active games never stutter."""
    BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentProcess()
        return bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def resolve_app_icon_path() -> Path | None:
    """Locate the application .ico file in frozen or source execution mode."""
    return resolve_local_asset_path("assets/app_icon.ico")


def compute_chart_points(
    sales: list[SaleRecord],
    hide_outliers: bool = True,
) -> tuple[list[SaleRecord], int]:
    """Return chronologically sorted sales with valid timestamps and clipped outlier count."""
    valid = [s for s in sales if s.dt_utc is not None]
    valid.sort(key=lambda s: s.dt_utc.timestamp())  # type: ignore[union-attr]
    if not hide_outliers or len(valid) < 5:
        return valid, 0
    clean = _clean_anomalies([s.unit_price for s in valid])
    if not clean:
        return valid, 0
    lo = clean[0]
    hi = clean[-1]
    kept = [s for s in valid if lo <= s.unit_price <= hi]
    if not kept:
        return valid, 0
    return kept, len(valid) - len(kept)


NICE_BUCKET_SECS: tuple[int, ...] = (
    1,
    5,
    15,
    60,
    300,
    900,
    1800,
    3600,
    10800,
    21600,
    43200,
    86400,
    172800,
    345600,
    604800,
)


@dataclass(slots=True)
class ChartCluster:
    ts: float
    t_min: float
    t_max: float
    unit_price: float
    min_unit: float
    max_unit: float
    sales_count: int
    total_amount: int
    total_price: int
    sample_record: SaleRecord
    dominant_qlt: int
    variants_summary: str


def pick_cluster_bucket_sec(view_span_sec: float, plot_width: float, target_px: float = 20.0) -> int:
    """Pick a clean epoch-aligned time bucket in seconds for the current zoom span."""
    if view_span_sec <= 0:
        return 0
    raw = view_span_sec * (target_px / max(100.0, float(plot_width)))
    if raw < 1.0:
        return 0
    chosen = NICE_BUCKET_SECS[0]
    for b in NICE_BUCKET_SECS:
        if b <= raw:
            chosen = b
        else:
            break
    return chosen


def cluster_chart_points(
    points: list[SaleRecord],
    *,
    t_min: float,
    t_max: float,
    plot_width: float,
    enabled: bool = True,
    is_artefact: bool = False,
    price_tol_pct: float = 0.035,
) -> list[ChartCluster]:
    """Group similar-price sales in the same time bucket into annotated ChartCluster points."""
    visible: list[tuple[float, SaleRecord]] = []
    for rec in points:
        if rec.dt_utc is None:
            continue
        ts = rec.dt_utc.timestamp()
        if t_min <= ts <= t_max:
            visible.append((ts, rec))

    if not visible:
        return []

    bucket_sec = pick_cluster_bucket_sec(t_max - t_min, plot_width) if (enabled and t_max > t_min) else 0
    if bucket_sec == 0:
        out: list[ChartCluster] = []
        for ts, rec in visible:
            out.append(
                ChartCluster(
                    ts=ts,
                    t_min=ts,
                    t_max=ts,
                    unit_price=rec.unit_price,
                    min_unit=rec.unit_price,
                    max_unit=rec.unit_price,
                    sales_count=1,
                    total_amount=rec.amount,
                    total_price=rec.price,
                    sample_record=rec,
                    dominant_qlt=rec.tier[0],
                    variants_summary=rec.variant_str,
                )
            )
        out.sort(key=lambda c: (c.ts, c.unit_price))
        return out

    buckets: dict[tuple[int, int], list[tuple[float, SaleRecord]]] = {}
    for ts, rec in visible:
        b_idx = int(ts // bucket_sec)
        q_key = rec.tier[0] if is_artefact else 0
        buckets.setdefault((b_idx, q_key), []).append((ts, rec))

    clusters: list[ChartCluster] = []
    max_ratio = 1.0 + max(0.0, price_tol_pct) * 2.0

    for (_b_idx, q_key), items in buckets.items():
        items.sort(key=lambda pair: pair[1].unit_price)
        groups: list[list[tuple[float, SaleRecord]]] = []
        cur_group: list[tuple[float, SaleRecord]] = [items[0]]
        anchor_price = items[0][1].unit_price

        for pair in items[1:]:
            if pair[1].unit_price <= anchor_price * max_ratio:
                cur_group.append(pair)
            else:
                groups.append(cur_group)
                cur_group = [pair]
                anchor_price = pair[1].unit_price
        groups.append(cur_group)

        for grp in groups:
            grp_ts = [p[0] for p in grp]
            grp_recs = [p[1] for p in grp]
            grp_units = [r.unit_price for r in grp_recs]
            med_u = float(statistics.median(grp_units))
            mean_ts = sum(grp_ts) / len(grp_ts)
            unique_vars = list(dict.fromkeys(r.variant_str for r in grp_recs if r.variant_str))
            if len(unique_vars) <= 2:
                var_sum = ", ".join(unique_vars)
            else:
                var_sum = f"{unique_vars[0]} (+{len(unique_vars) - 1})"
            clusters.append(
                ChartCluster(
                    ts=mean_ts,
                    t_min=min(grp_ts),
                    t_max=max(grp_ts),
                    unit_price=med_u,
                    min_unit=min(grp_units),
                    max_unit=max(grp_units),
                    sales_count=len(grp_recs),
                    total_amount=sum(r.amount for r in grp_recs),
                    total_price=sum(r.price for r in grp_recs),
                    sample_record=grp_recs[len(grp_recs) // 2],
                    dominant_qlt=q_key if is_artefact else grp_recs[0].tier[0],
                    variants_summary=var_sum,
                )
            )

    clusters.sort(key=lambda c: (c.ts, c.unit_price))
    return clusters


def compute_zoom_window(
    data_min: float,
    data_max: float,
    view_min: float,
    view_max: float,
    *,
    zoom_factor: float,
    anchor_frac: float = 0.5,
) -> tuple[float | None, float | None]:
    """Compute a clamped X-axis zoom window around anchor_frac, returning (None, None) at 100%."""
    full_span = data_max - data_min
    if full_span <= 0:
        return None, None
    cur_span = max(1.0, view_max - view_min)
    min_span = min(full_span, max(10.0, full_span * 0.0005))
    new_span = max(min_span, min(full_span, cur_span * zoom_factor))
    if new_span >= full_span * 0.995:
        return None, None

    af = max(0.0, min(1.0, anchor_frac))
    anchor_ts = view_min + af * cur_span
    new_min = anchor_ts - af * new_span
    new_max = new_min + new_span

    if new_min < data_min:
        new_min = data_min
        new_max = data_min + new_span
    if new_max > data_max:
        new_max = data_max
        new_min = max(data_min, data_max - new_span)
    return new_min, new_max


def compute_pan_window(
    data_min: float,
    data_max: float,
    start_min: float,
    start_max: float,
    *,
    delta_px: float,
    plot_width: float,
) -> tuple[float, float]:
    """Compute a clamped X-axis pan window from horizontal pixel delta."""
    span = start_max - start_min
    if span <= 0 or data_max <= data_min:
        return data_min, data_max
    shift = -(delta_px / max(1.0, float(plot_width))) * span
    new_min = start_min + shift
    new_max = start_max + shift
    if new_min < data_min:
        new_min = data_min
        new_max = data_min + span
    if new_max > data_max:
        new_max = data_max
        new_min = max(data_min, data_max - span)
    return new_min, new_max



# =============================================================================
# Shared Visual Design Tokens, QSS Theme, Smooth Animations & Intuitive UX Kit
# =============================================================================

UI_COLORS: dict[str, str] = {
    # Surfaces (Twilight Slate & Velvet Charcoal — floating canvas architecture)
    "bg_app": "#151923",
    "bg_rail": "#0d1017",
    "bg_surface": "#1b202d",
    "bg_surface_alt": "#222838",
    "bg_card": "#1d2331",
    "bg_card_hover": "#242b3c",
    "bg_input": "#11151f",
    "bg_hover": "#283044",
    "bg_selected": "#263047",
    # Borders (whisper-soft architectural hairlines)
    "border": "#2c3448",
    "border_subtle": "#222838",
    "border_strong": "#3e4964",
    # Typography (soft pearl + silver-slate — crisp, zero glare)
    "text_primary": "#f1f3f8",
    "text_secondary": "#a5b0c7",
    "text_muted": "#74809b",
    "text_disabled": "#4c566e",
    # Signature Brand Accent (Warm Apricot-Gold — refined, inviting, original)
    "copper": "#e5a96b",
    "copper_soft": "#f3c591",
    "copper_bg": "rgba(229, 169, 107, 0.14)",
    "copper_border": "rgba(243, 197, 145, 0.42)",
    # Semantic accents (harmonized twilight mineral tones)
    "green": "#56c596",
    "green_soft": "#78dba9",
    "green_bg": "rgba(86, 197, 150, 0.14)",
    "green_border": "rgba(120, 219, 169, 0.38)",
    "amber": "#e8b86d",
    "amber_soft": "#f5cf8e",
    "amber_bg": "rgba(232, 184, 109, 0.14)",
    "amber_border": "rgba(245, 207, 142, 0.38)",
    "blue": "#7aa2f7",
    "blue_soft": "#9dbbfa",
    "blue_bg": "rgba(122, 162, 247, 0.13)",
    "blue_border": "rgba(157, 187, 250, 0.36)",
    "red": "#e06c75",
    "red_soft": "#f09098",
    "red_bg": "rgba(224, 108, 117, 0.14)",
    "red_border": "rgba(240, 144, 152, 0.40)",
    "purple": "#b392f0",
    "purple_soft": "#cbb3f7",
    "purple_bg": "rgba(179, 146, 240, 0.14)",
    "purple_border": "rgba(203, 179, 247, 0.38)",
}

UI_ANIM_MS: dict[str, int] = {
    "fast": 130,
    "normal": 180,
    "toast": 200,
    "progress": 160,
}


THEME_PRESETS: dict[str, dict[str, str]] = {
    "twilight": {
        "label": "Сумерки (по умолчанию)",
        "bg_app": "#151923",
        "bg_rail": "#0d1017",
        "bg_surface": "#1b202d",
        "bg_surface_alt": "#222838",
        "bg_card": "#1d2331",
        "bg_card_hover": "#242b3c",
        "bg_input": "#11151f",
        "bg_hover": "#283044",
        "bg_selected": "#263047",
        "border": "#2c3448",
        "border_subtle": "#222838",
        "border_strong": "#3e4964",
        "text_primary": "#f1f3f8",
        "text_secondary": "#a5b0c7",
        "text_muted": "#74809b",
        "copper": "#e5a96b",
        "copper_soft": "#f3c591",
    },
    "obsidian": {
        "label": "Обсидиан",
        "bg_app": "#101216",
        "bg_rail": "#090a0d",
        "bg_surface": "#171a20",
        "bg_surface_alt": "#1f232b",
        "bg_card": "#1a1d24",
        "bg_card_hover": "#22262f",
        "bg_input": "#0d0f13",
        "bg_hover": "#262b36",
        "bg_selected": "#2a303d",
        "border": "#2d323e",
        "border_subtle": "#20242d",
        "border_strong": "#424a5c",
        "text_primary": "#f4f6fa",
        "text_secondary": "#a9b1c2",
        "text_muted": "#737b8c",
        "copper": "#60a5fa",
        "copper_soft": "#93c5fd",
    },
    "zone_amber": {
        "label": "Зона / Янтарь",
        "bg_app": "#171411",
        "bg_rail": "#0f0d0a",
        "bg_surface": "#201b16",
        "bg_surface_alt": "#29221c",
        "bg_card": "#231e18",
        "bg_card_hover": "#2c261f",
        "bg_input": "#13100d",
        "bg_hover": "#342c24",
        "bg_selected": "#3b3126",
        "border": "#3c3228",
        "border_subtle": "#2a231c",
        "border_strong": "#574838",
        "text_primary": "#f7efe6",
        "text_secondary": "#c3b29e",
        "text_muted": "#8e7f6d",
        "copper": "#f59e0b",
        "copper_soft": "#fbbf24",
    },
    "emerald": {
        "label": "Изумруд",
        "bg_app": "#101916",
        "bg_rail": "#090f0d",
        "bg_surface": "#16221e",
        "bg_surface_alt": "#1d2d28",
        "bg_card": "#192622",
        "bg_card_hover": "#21312c",
        "bg_input": "#0c1411",
        "bg_hover": "#243831",
        "bg_selected": "#233c34",
        "border": "#283f37",
        "border_subtle": "#1d2f29",
        "border_strong": "#3a5b50",
        "text_primary": "#ecf8f3",
        "text_secondary": "#9ec2b5",
        "text_muted": "#6c8f82",
        "copper": "#34d399",
        "copper_soft": "#6ee7b7",
    },
    "cobalt": {
        "label": "Кобальт",
        "bg_app": "#0f172a",
        "bg_rail": "#090e1a",
        "bg_surface": "#162038",
        "bg_surface_alt": "#1d2b49",
        "bg_card": "#18233d",
        "bg_card_hover": "#202e4e",
        "bg_input": "#0b1120",
        "bg_hover": "#24355a",
        "bg_selected": "#283b66",
        "border": "#2b3d63",
        "border_subtle": "#1e2c4a",
        "border_strong": "#3e5587",
        "text_primary": "#eef4ff",
        "text_secondary": "#a3b8dc",
        "text_muted": "#6e84ab",
        "copper": "#38bdf8",
        "copper_soft": "#7dd3fc",
    },
    "crimson": {
        "label": "Багрянец",
        "bg_app": "#1a1216",
        "bg_rail": "#110b0e",
        "bg_surface": "#24191f",
        "bg_surface_alt": "#2f2028",
        "bg_card": "#271b21",
        "bg_card_hover": "#32222a",
        "bg_input": "#150e12",
        "bg_hover": "#3a2731",
        "bg_selected": "#422a36",
        "border": "#422b37",
        "border_subtle": "#2e1f27",
        "border_strong": "#5e3e4f",
        "text_primary": "#faf0f4",
        "text_secondary": "#c9abb9",
        "text_muted": "#917583",
        "copper": "#fb7185",
        "copper_soft": "#fda4af",
    },
}


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int] = (229, 169, 107)) -> tuple[int, int, int]:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return fallback
    try:
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return fallback


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def _shift_hex(hex_color: str, delta: float) -> str:
    """Shift hex brightness toward white (delta > 0) or black (delta < 0)."""
    r, g, b = _hex_to_rgb(hex_color, (27, 32, 45))
    if delta >= 0:
        r = round(r + (255 - r) * delta)
        g = round(g + (255 - g) * delta)
        b = round(b + (255 - b) * delta)
    else:
        f = max(0.0, 1.0 + delta)
        r = round(r * f)
        g = round(g * f)
        b = round(b * f)
    return _rgb_to_hex(r, g, b)


def _is_valid_hex_color(val: object) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip().lstrip("#")
    if len(s) not in (3, 6):
        return False
    try:
        int(s, 16)
        return True
    except ValueError:
        return False


def apply_theme_colors(preset_key: str = "twilight", custom: dict[str, str] | None = None) -> dict[str, str]:
    """Mutate UI_COLORS in place from a curated preset plus optional custom overrides."""
    base = THEME_PRESETS.get(preset_key) or THEME_PRESETS["twilight"]
    for k, v in base.items():
        if k != "label":
            UI_COLORS[k] = v

    overrides = custom or {}
    bg_app = overrides.get("bg_app", "")
    if _is_valid_hex_color(bg_app):
        UI_COLORS["bg_app"] = bg_app
        UI_COLORS["bg_rail"] = _shift_hex(bg_app, -0.35)
        UI_COLORS["bg_input"] = _shift_hex(bg_app, -0.22)

    bg_surface = overrides.get("bg_surface", "")
    if _is_valid_hex_color(bg_surface):
        UI_COLORS["bg_surface"] = bg_surface
        UI_COLORS["bg_card"] = _shift_hex(bg_surface, 0.03)
        UI_COLORS["bg_card_hover"] = _shift_hex(bg_surface, 0.09)
        UI_COLORS["bg_surface_alt"] = _shift_hex(bg_surface, 0.07)
        UI_COLORS["bg_hover"] = _shift_hex(bg_surface, 0.13)
        UI_COLORS["bg_selected"] = _shift_hex(bg_surface, 0.16)
        UI_COLORS["border"] = _shift_hex(bg_surface, 0.16)
        UI_COLORS["border_subtle"] = _shift_hex(bg_surface, 0.08)
        UI_COLORS["border_strong"] = _shift_hex(bg_surface, 0.28)

    accent = overrides.get("accent", "")
    if _is_valid_hex_color(accent):
        UI_COLORS["copper"] = accent
        UI_COLORS["copper_soft"] = _shift_hex(accent, 0.28)

    text_primary = overrides.get("text_primary", "")
    if _is_valid_hex_color(text_primary):
        UI_COLORS["text_primary"] = text_primary
        UI_COLORS["text_secondary"] = _shift_hex(text_primary, -0.28)
        UI_COLORS["text_muted"] = _shift_hex(text_primary, -0.48)

    cr, cg, cb = _hex_to_rgb(UI_COLORS["copper"])
    sr, sg, sb = _hex_to_rgb(UI_COLORS["copper_soft"])
    UI_COLORS["copper_bg"] = f"rgba({cr}, {cg}, {cb}, 0.15)"
    UI_COLORS["copper_border"] = f"rgba({sr}, {sg}, {sb}, 0.44)"
    return UI_COLORS


def make_pill_style(
    color_hex: str,
    *,
    bg_alpha: float = 0.16,
    border_alpha: float = 0.40,
    radius: int = 10,
    padding: str = "2px 9px",
    font_size: int = 11,
) -> str:
    """Return a clean QSS pill style string tinted with color_hex."""
    h = color_hex.lstrip("#")
    if len(h) == 6:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    else:
        r, g, b = 148, 163, 184
    bg_a = max(0.0, min(1.0, bg_alpha))
    bd_a = max(0.0, min(1.0, border_alpha))
    return (
        f"background-color: rgba({r}, {g}, {b}, {bg_a:.2f});"
        f"border: 1px solid rgba({r}, {g}, {b}, {bd_a:.2f});"
        f"border-radius: {radius}px;"
        f"color: {color_hex};"
        f"padding: {padding};"
        f"font-size: {font_size}px;"
        f"font-weight: 600;"
    )


def format_rich_tooltip(title: str, body: str, hint: str = "") -> str:
    """Format a clean, plain-Russian rich HTML tooltip for any Qt widget."""
    t_esc = html.escape(title)
    b_esc = html.escape(body).replace("\n", "<br/>")
    parts = [
        "<div style='min-width:190px; max-width:340px; line-height:1.4;'>",
        f"<div style='font-weight:700; color:{UI_COLORS['text_primary']}; margin-bottom:4px;'>{t_esc}</div>",
        f"<div style='color:{UI_COLORS['text_secondary']};'>{b_esc}</div>",
    ]
    if hint:
        h_esc = html.escape(hint).replace("\n", "<br/>")
        parts.append(f"<div style='color:{UI_COLORS['copper_soft']}; margin-top:5px; font-size:11px;'>✦ {h_esc}</div>")
    parts.append("</div>")
    return "".join(parts)


def reliability_badge_info(score: int, label: str = "") -> tuple[str, str, str]:
    """Return (short_badge_text, hex_color, beginner_explanation_ru) for a reliability score."""
    sc = max(0, min(100, int(score)))
    if sc >= 70:
        lbl = label or "Смело"
        return (
            f"{sc} {lbl}",
            UI_COLORS["green_soft"],
            "Высокая надёжность: предмет активно покупают, цена подтверждена продажами.",
        )
    if sc >= 40:
        lbl = label or "Осторожно"
        return (
            f"{sc} {lbl}",
            UI_COLORS["amber_soft"],
            "Средняя надёжность: перед покупкой откройте стакан и проверьте историю продаж.",
        )
    lbl = label or "Риск"
    return (
        f"{sc} {lbl}",
        UI_COLORS["red_soft"],
        "Низкая надёжность: редкие продажи или мало данных. Высокий риск долгой перепродажи.",
    )


def build_shared_qss() -> str:
    """Build the Floating Command Deck (Twilight Slate & Apricot-Gold) stylesheet."""
    c = UI_COLORS
    return f"""
QMainWindow, QDialog {{
    background-color: {c["bg_rail"]};
    color: {c["text_primary"]};
    font-family: 'Segoe UI Variable', 'Segoe UI', 'Inter', sans-serif;
    font-size: 12px;
}}
QWidget {{
    color: {c["text_primary"]};
    font-family: 'Segoe UI Variable', 'Segoe UI', 'Inter', sans-serif;
}}
QFrame#dockRail {{
    background-color: {c["bg_rail"]};
    border: none;
}}
QFrame#commandHeader {{
    background-color: transparent;
    border: none;
}}
QFrame#workspaceCanvas {{
    background-color: {c["bg_app"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 14px;
}}
QFrame#filterDeck {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#deckDivider {{
    background-color: {c["border_subtle"]};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#scanPillBox {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 11px;
}}
QFrame#sidebarNav {{
    background-color: {c["bg_rail"]};
    border-right: 1px solid {c["border_subtle"]};
}}
QFrame#sidebarScanBox {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#sidebarDivider {{
    background-color: {c["border_subtle"]};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#navbar {{
    background-color: {c["bg_surface"]};
    border-bottom: 1px solid {c["border_subtle"]};
}}
QFrame#filterBar {{
    background-color: {c["bg_surface"]};
    border-bottom: 1px solid {c["border_subtle"]};
}}
QFrame#presetBar {{
    background-color: {c["bg_surface"]};
    border-bottom: 1px solid {c["border_subtle"]};
}}
QFrame#panelFrame {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#cardFrame {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
}}
QFrame#segWrap {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
}}
QFrame#statusFooter {{
    background-color: transparent;
    border-top: 1px solid {c["border_subtle"]};
    border-bottom-left-radius: 14px;
    border-bottom-right-radius: 14px;
}}
QFrame#infoBanner {{
    background-color: rgba(122, 162, 247, 0.08);
    border: 1px solid rgba(157, 187, 250, 0.24);
    border-radius: 12px;
}}
QFrame#infoBanner[kind="tip"] {{
    background-color: rgba(86, 197, 150, 0.08);
    border: 1px solid rgba(120, 219, 169, 0.26);
}}
QFrame#infoBanner[kind="warning"] {{
    background-color: rgba(229, 169, 107, 0.10);
    border: 1px solid rgba(243, 197, 145, 0.32);
}}
QFrame#emptyCard {{
    background-color: {c["bg_surface"]};
    border: 1px dashed {c["border_strong"]};
    border-radius: 14px;
}}
QFrame#metricPill {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
}}
QPushButton {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
    color: {c["text_primary"]};
    padding: 6px 13px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
}}
QPushButton:pressed {{
    background-color: {c["bg_surface"]};
}}
QPushButton:disabled {{
    color: {c["text_disabled"]};
    border-color: {c["border_subtle"]};
    background-color: {c["bg_input"]};
}}
QPushButton:checked {{
    background-color: {c["copper_bg"]};
    border: 1px solid {c["copper_border"]};
    color: #fff3e4;
}}
QPushButton#dockTab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 12px;
    color: {c["text_muted"]};
    padding: 6px 2px;
    font-size: 10px;
    font-weight: 600;
    text-align: center;
}}
QPushButton#dockTab:hover {{
    color: {c["text_primary"]};
    background-color: #181c28;
    border-color: {c["border_subtle"]};
}}
QPushButton#dockTab:checked {{
    background-color: rgba(229, 169, 107, 0.15);
    border: 1px solid rgba(243, 197, 145, 0.42);
    color: #fff3e4;
    font-weight: 700;
}}
QPushButton#navTab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    color: {c["text_secondary"]};
    padding: 9px 12px;
    font-size: 12px;
    font-weight: 600;
    text-align: left;
}}
QPushButton#navTab:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface"]};
    border-color: {c["border_subtle"]};
}}
QPushButton#navTab:checked {{
    background-color: {c["copper_bg"]};
    border: 1px solid {c["copper_border"]};
    color: #fff3e4;
    font-weight: 700;
}}
QPushButton#headerUtilBtn {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
    color: {c["text_secondary"]};
    padding: 6px 11px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#headerUtilBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
    color: {c["text_primary"]};
}}
QPushButton#headerUtilBtn:checked {{
    background-color: {c["copper_bg"]};
    border: 1px solid {c["copper_border"]};
    color: #fff3e4;
}}
QPushButton#sideUtilBtn {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 9px;
    color: {c["text_secondary"]};
    padding: 6px 8px;
    font-size: 11px;
    font-weight: 600;
    text-align: center;
}}
QPushButton#sideUtilBtn:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
    color: {c["text_primary"]};
}}
QPushButton#sideUtilBtn:checked {{
    background-color: {c["copper_bg"]};
    border: 1px solid {c["copper_border"]};
    color: #fff3e4;
}}
QPushButton#scanBtn {{
    border-radius: 9px;
    padding: 7px 15px;
    background-color: {c["green"]};
    border: 1px solid {c["green_soft"]};
    color: #091c14;
    font-weight: 800;
    font-size: 12px;
    letter-spacing: 0.2px;
}}
QPushButton#scanBtn:hover {{
    background-color: #6bd3a5;
    border-color: #9be8c3;
}}
QPushButton#scanBtn:pressed {{
    background-color: #42ad80;
}}
QPushButton#scanBtn[running="true"] {{
    background-color: rgba(224, 108, 117, 0.22);
    border: 1px solid rgba(240, 144, 152, 0.65);
    color: #ffd8dc;
}}
QPushButton#scanBtn[running="true"]:hover {{
    background-color: rgba(224, 108, 117, 0.34);
    border-color: #f7aeb5;
}}
QPushButton#segBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {c["text_secondary"]};
    padding: 4px 10px;
    font-weight: 700;
    font-size: 11px;
}}
QPushButton#segBtn:hover {{
    color: {c["text_primary"]};
    background-color: rgba(241, 243, 248, 0.06);
}}
QPushButton#segBtn:checked {{
    background-color: {c["copper"]};
    border: 1px solid {c["copper_soft"]};
    color: #19120a;
}}
QPushButton#segBtn:checked:hover {{
    background-color: {c["copper_soft"]};
    border: 1px solid #fae0be;
    color: #19120a;
}}
QPushButton#pillBtn {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
    color: {c["text_secondary"]};
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#pillBtn:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_hover"]};
    border-color: {c["border_strong"]};
}}
QPushButton#pillBtn:checked {{
    background-color: {c["copper_bg"]};
    border: 1px solid {c["copper_border"]};
    color: #fff3e4;
}}
QPushButton#primaryBtn {{
    background-color: {c["copper"]};
    border: 1px solid {c["copper_soft"]};
    color: #19120a;
    border-radius: 9px;
    padding: 6px 15px;
    font-weight: 700;
}}
QPushButton#primaryBtn:hover {{
    background-color: {c["copper_soft"]};
}}
QPushButton#accentBtn {{
    background-color: rgba(86, 197, 150, 0.16);
    border: 1px solid rgba(120, 219, 169, 0.48);
    color: #c6f3dc;
}}
QPushButton#accentBtn:hover {{
    background-color: rgba(86, 197, 150, 0.28);
    border-color: {c["green_soft"]};
}}
QPushButton#dangerBtn {{
    background-color: rgba(224, 108, 117, 0.16);
    border: 1px solid rgba(240, 144, 152, 0.48);
    color: #ffd8dc;
}}
QPushButton#dangerBtn:hover {{
    background-color: rgba(224, 108, 117, 0.28);
}}
QPushButton#ghostBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {c["text_secondary"]};
    padding: 4px 8px;
}}
QPushButton#ghostBtn:hover {{
    background-color: {c["bg_surface_alt"]};
    color: {c["text_primary"]};
}}
QPushButton#collapsibleHeader {{
    background-color: {c["bg_surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
    color: {c["text_primary"]};
    text-align: left;
    padding: 8px 13px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#collapsibleHeader:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["copper_border"]};
}}
QLineEdit, QComboBox {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 9px;
    color: {c["text_primary"]};
    padding: 6px 11px;
    min-height: 20px;
}}
QLineEdit:hover, QComboBox:hover {{
    border-color: {c["border_strong"]};
}}
QLineEdit:focus, QComboBox:focus {{
    border-color: {c["blue"]};
    background-color: #151a26;
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 10px;
    color: {c["text_primary"]};
    selection-background-color: {c["bg_selected"]};
    padding: 4px;
}}
QScrollArea {{
    background-color: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}
QScrollArea#catScroll {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}
QTreeWidget#catTree {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
    color: {c["text_primary"]};
    outline: none;
    padding: 6px;
}}
QTreeWidget#catTree::item {{
    padding: 5px 6px;
    border-radius: 6px;
}}
QTreeWidget#catTree::item:hover {{
    background-color: {c["bg_surface_alt"]};
}}
QTreeWidget#catTree::item:selected {{
    background-color: {c["bg_selected"]};
    color: {c["text_primary"]};
}}
QTreeView::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 4px;
}}
QTreeView::indicator:unchecked {{
    background-color: #1b202d;
    border: 1px solid #495572;
}}
QTreeView::indicator:unchecked:hover {{
    background-color: #262e42;
    border: 1px solid {c["copper_soft"]};
}}
QTreeView::indicator:checked {{
    background-color: {c["copper"]};
    border: 1px solid {c["copper_soft"]};
}}
QTreeView::indicator:indeterminate {{
    background-color: #9f7543;
    border: 1px solid {c["copper_soft"]};
}}
QCheckBox {{
    color: {c["text_primary"]};
    spacing: 8px;
    padding: 4px 6px;
    border-radius: 7px;
    background-color: transparent;
}}
QCheckBox:hover {{
    background-color: {c["bg_surface_alt"]};
}}
QCheckBox:disabled {{
    color: {c["text_disabled"]};
}}
QSplitter::handle {{
    background-color: {c["border_subtle"]};
}}
QSplitter::handle:horizontal {{
    width: 4px;
}}
QSplitter::handle:vertical {{
    height: 4px;
}}
QSplitter::handle:hover {{
    background-color: {c["copper"]};
}}
QToolTip {{
    background-color: #1c2231;
    color: {c["text_primary"]};
    border: 1px solid {c["copper_border"]};
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 12px;
}}
QMessageBox {{
    background-color: {c["bg_app"]};
    color: {c["text_primary"]};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 4px 1px 4px 1px;
}}
QScrollBar::handle:vertical {{
    background: #313a50;
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: {c["copper"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 1px 4px 1px 4px;
}}
QScrollBar::handle:horizontal {{
    background: #313a50;
    border-radius: 4px;
    min-width: 30px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {c["copper"]};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
QTableView, QTableWidget, QListWidget {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
    color: {c["text_primary"]};
    gridline-color: {c["border_subtle"]};
    selection-background-color: {c["bg_selected"]};
    alternate-background-color: #161b26;
}}
QHeaderView::section {{
    background-color: {c["bg_surface_alt"]};
    color: {c["copper_soft"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    padding: 8px 10px;
    font-weight: 700;
    font-size: 11px;
}}
QTabWidget::pane {{
    border: 1px solid {c["border"]};
    background-color: {c["bg_surface"]};
    border-radius: 12px;
}}
QTabBar::tab {{
    background-color: {c["bg_input"]};
    color: {c["text_secondary"]};
    padding: 7px 15px;
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
    margin-right: 4px;
    font-weight: 600;
}}
QTabBar::tab:hover {{
    color: {c["text_primary"]};
    background-color: {c["bg_surface_alt"]};
}}
QTabBar::tab:selected {{
    background-color: {c["bg_surface"]};
    color: {c["text_primary"]};
    border-bottom: 2px solid {c["copper"]};
}}
QProgressBar {{
    background-color: {c["border_subtle"]};
    border: none;
    border-radius: 2px;
    height: 3px;
}}
QProgressBar::chunk {{
    background-color: {c["copper"]};
    border-radius: 2px;
}}
QMenu {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 12px;
    color: {c["text_primary"]};
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 14px;
    border-radius: 7px;
}}
QMenu::item:selected {{
    background-color: {c["bg_hover"]};
}}
"""


# --- Lazy-safe Qt imports for shared animations & UX widgets ---
try:
    from PySide6.QtCore import (
        QEasingCurve,
        QEvent,
        QPoint,
        QPointF,
        QPropertyAnimation,
        Qt,
        QTimer,
        Signal,
    )
    from PySide6.QtGui import QColor, QFont, QPainter, QPalette
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsOpacityEffect,
        QHBoxLayout,
        QLabel,
        QProgressBar,
        QPushButton,
        QSizePolicy,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )

    _QT_AVAILABLE = True
except ImportError:  # pragma: no cover
    _QT_AVAILABLE = False


if _QT_AVAILABLE:

    _FONT_CACHE: dict[tuple[str, int, int], QFont] = {}

    def get_cached_font(family: str, size: int, weight: int | None = None) -> QFont:
        """Return a cached QFont instance to avoid per-frame allocations in paint()/delegates."""
        w_val = int(QFont.Normal if weight is None else weight)
        key = (family, int(size), w_val)
        f = _FONT_CACHE.get(key)
        if f is None:
            f = QFont(family, int(size), w_val)
            _FONT_CACHE[key] = f
        return f

    def apply_dark_palette(app: QApplication, *, force: bool = False) -> None:
        """Apply the cohesive dark Fusion palette so Windows light theme never bleeds through."""
        if not force and app.property("_sz_dark_applied"):
            return
        app.setProperty("_sz_dark_applied", True)
        app.setStyle("Fusion")
        c = UI_COLORS
        pal = QPalette()
        pal.setColor(QPalette.Window, QColor(c["bg_app"]))
        pal.setColor(QPalette.WindowText, QColor(c["text_primary"]))
        pal.setColor(QPalette.Base, QColor(c["bg_input"]))
        pal.setColor(QPalette.AlternateBase, QColor(c["bg_surface_alt"]))
        pal.setColor(QPalette.ToolTipBase, QColor(c["bg_surface"]))
        pal.setColor(QPalette.ToolTipText, QColor(c["text_primary"]))
        pal.setColor(QPalette.Text, QColor(c["text_primary"]))
        pal.setColor(QPalette.Button, QColor(c["bg_surface_alt"]))
        pal.setColor(QPalette.ButtonText, QColor(c["text_primary"]))
        pal.setColor(QPalette.BrightText, QColor("#ffffff"))
        pal.setColor(QPalette.Link, QColor(c["copper_soft"]))
        pal.setColor(QPalette.Highlight, QColor(c["copper"]))
        pal.setColor(QPalette.HighlightedText, QColor(c["bg_app"]))
        pal.setColor(QPalette.PlaceholderText, QColor(c["text_muted"]))
        pal.setColor(QPalette.Disabled, QPalette.Text, QColor(c["text_disabled"]))
        pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["text_disabled"]))
        app.setPalette(pal)

    def apply_app_theme(
        app: QApplication | None,
        preset_key: str = "twilight",
        custom: dict[str, str] | None = None,
    ) -> str:
        """Update UI_COLORS, rebuild shared QSS, and apply live to the QApplication."""
        apply_theme_colors(preset_key, custom)
        qss = build_shared_qss()
        if app is not None:
            apply_dark_palette(app, force=True)
            app.setStyleSheet(qss)
        return qss

    def open_theme_dialog(
        parent: QWidget,
        preset_key: str,
        custom: dict[str, str],
        on_change: Callable[[str, dict[str, str]], None],
    ) -> None:
        """Open a live-preview theme customization dialog with curated presets and color pickers."""
        from PySide6.QtWidgets import QColorDialog, QDialog, QGridLayout

        dlg = QDialog(parent)
        dlg.setWindowTitle("Тема оформления")
        dlg.resize(480, 400)

        working_preset = preset_key if preset_key in THEME_PRESETS else "twilight"
        working_custom = dict(custom or {})

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        hdr = QLabel("Цветовая тема интерфейса")
        hdr.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {UI_COLORS['text_primary']};")
        lay.addWidget(hdr)

        sub = QLabel("Выберите готовую палитру или настройте цвета вручную — изменения применяются сразу.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']};")
        lay.addWidget(sub)

        presets_lbl = QLabel("Готовые темы:")
        presets_lbl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {UI_COLORS['text_secondary']};")
        lay.addWidget(presets_lbl)

        preset_grid = QGridLayout()
        preset_grid.setSpacing(8)
        preset_btns: dict[str, QPushButton] = {}

        def _sync_preset_checks() -> None:
            for k, b in preset_btns.items():
                b.setChecked(k == working_preset and not working_custom)

        def _apply_live() -> None:
            app = QApplication.instance()
            apply_app_theme(app if isinstance(app, QApplication) else None, working_preset, working_custom)
            on_change(working_preset, dict(working_custom))
            _sync_preset_checks()
            _refresh_swatch_buttons()

        for idx, (pk, pdata) in enumerate(THEME_PRESETS.items()):
            btn = QPushButton(f"● {pdata['label']}")
            btn.setObjectName("pillBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            accent_hex = pdata["copper"]
            bg_hex = pdata["bg_surface"]
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {bg_hex}; border: 1px solid {pdata['border_strong']}; "
                f"border-radius: 9px; color: {pdata['text_primary']}; padding: 8px 10px; font-weight: 700; text-align: left; }}"
                f"QPushButton:checked {{ border: 2px solid {accent_hex}; color: {accent_hex}; }}"
                f"QPushButton:hover {{ border-color: {accent_hex}; }}"
            )
            btn.clicked.connect(lambda _c=False, k=pk: _select_preset(k))
            preset_grid.addWidget(btn, idx // 2, idx % 2)
            preset_btns[pk] = btn

        def _select_preset(pk: str) -> None:
            nonlocal working_preset, working_custom
            working_preset = pk
            working_custom = {}
            _apply_live()

        lay.addLayout(preset_grid)

        custom_lbl = QLabel("Свои цвета:")
        custom_lbl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {UI_COLORS['text_secondary']};")
        lay.addWidget(custom_lbl)

        custom_grid = QGridLayout()
        custom_grid.setSpacing(8)
        swatch_btns: dict[str, QPushButton] = {}
        fields = (
            ("bg_app", "Фон приложения", "bg_app"),
            ("bg_surface", "Карточки и панели", "bg_surface"),
            ("accent", "Акцент", "copper"),
            ("text_primary", "Основной текст", "text_primary"),
        )

        def _refresh_swatch_buttons() -> None:
            for key, _lbl, ui_key in fields:
                btn = swatch_btns[key]
                col_hex = working_custom.get(key) or UI_COLORS[ui_key]
                r, g, b = _hex_to_rgb(col_hex)
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                fg = "#0d1017" if lum > 145 else "#f8fafc"
                btn.setText(col_hex.upper())
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {col_hex}; color: {fg}; "
                    f"border: 1px solid {UI_COLORS['border_strong']}; border-radius: 7px; "
                    "padding: 6px 10px; font-weight: 700; font-family: monospace; }}"
                )

        def _pick_color(field_key: str, ui_key: str) -> None:
            cur_hex = working_custom.get(field_key) or UI_COLORS[ui_key]
            picked = QColorDialog.getColor(QColor(cur_hex), dlg, "Выберите цвет")
            if picked.isValid():
                working_custom[field_key] = picked.name()
                _apply_live()

        for idx, (fkey, label, ui_key) in enumerate(fields):
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            rl.addWidget(QLabel(label), 1)
            sw = QPushButton()
            sw.setFixedWidth(96)
            sw.setCursor(Qt.PointingHandCursor)
            sw.clicked.connect(lambda _c=False, fk=fkey, uk=ui_key: _pick_color(fk, uk))
            swatch_btns[fkey] = sw
            rl.addWidget(sw)
            custom_grid.addWidget(row_w, idx // 2, idx % 2)

        lay.addLayout(custom_grid)
        lay.addStretch(1)

        btn_row = QHBoxLayout()
        reset_btn = QPushButton("↺ Сбросить")
        reset_btn.setCursor(Qt.PointingHandCursor)
        reset_btn.clicked.connect(lambda: _select_preset("twilight"))
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        ok_btn = QPushButton("Готово")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)

        _sync_preset_checks()
        _refresh_swatch_buttons()
        dlg.exec()

    def _animations_disabled_for(widget: QWidget | None) -> bool:
        """Return True when animations should skip straight to the end state (offscreen or hidden)."""
        if widget is None:
            return True
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return True
        try:
            win = widget.window()
            if win is not None and not win.isVisible():
                return True
        except RuntimeError:
            return True
        return False

    def _has_ancestor_graphics_effect(widget: QWidget) -> bool:
        """Avoid nested QGraphicsOpacityEffect paint glitches in Qt."""
        cur = widget.parentWidget()
        while cur is not None:
            if cur.graphicsEffect() is not None:
                return True
            cur = cur.parentWidget()
        return False

    def fade_in_widget(
        widget: QWidget | None,
        *,
        duration_ms: int = UI_ANIM_MS["fast"],
        start_opacity: float = 0.0,
        cleanup: bool = True,
    ) -> QPropertyAnimation | None:
        """Safely fade in a widget with OutCubic easing and clean up its QGraphicsOpacityEffect."""
        if widget is None or _animations_disabled_for(widget) or not widget.isVisible():
            return None
        if _has_ancestor_graphics_effect(widget):
            return None

        prev = getattr(widget, "_sz_fade_anim", None)
        if prev is not None:
            try:
                prev.stop()
            except RuntimeError:
                pass

        eff = QGraphicsOpacityEffect(widget)
        clamped_start = max(0.0, min(0.99, float(start_opacity)))
        eff.setOpacity(clamped_start)
        widget.setGraphicsEffect(eff)

        anim = QPropertyAnimation(eff, b"opacity", widget)
        anim.setDuration(max(60, int(duration_ms)))
        anim.setStartValue(clamped_start)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _on_done() -> None:
            try:
                if cleanup and widget.graphicsEffect() is eff:
                    widget.setGraphicsEffect(None)
                if getattr(widget, "_sz_fade_anim", None) is anim:
                    widget._sz_fade_anim = None  # type: ignore[attr-defined]
            except RuntimeError:
                pass

        anim.finished.connect(_on_done)
        widget._sz_fade_anim = anim  # type: ignore[attr-defined]
        anim.start(QPropertyAnimation.DeleteWhenStopped)
        return anim

    def animate_height_reveal(
        widget: QWidget,
        show: bool,
        *,
        target_height: int | None = None,
        duration_ms: int = UI_ANIM_MS["normal"],
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        """Smoothly expand or collapse a widget by animating maximumHeight (no opacity glitches)."""
        prev = getattr(widget, "_sz_height_anim", None)
        if prev is not None:
            try:
                prev.stop()
            except RuntimeError:
                pass
            widget._sz_height_anim = None  # type: ignore[attr-defined]

        if _animations_disabled_for(widget):
            if show:
                widget.setMaximumHeight(16777215)
                widget.setVisible(True)
            else:
                widget.setVisible(False)
                widget.setMaximumHeight(16777215)
            if on_finished is not None:
                on_finished()
            return

        if show:
            widget.setMaximumHeight(16777215)
            widget.setVisible(True)
            hint_h = target_height if target_height is not None else max(1, widget.sizeHint().height())
            widget.setMaximumHeight(0)
            anim = QPropertyAnimation(widget, b"maximumHeight", widget)
            anim.setDuration(max(80, int(duration_ms)))
            anim.setStartValue(0)
            anim.setEndValue(hint_h)
            anim.setEasingCurve(QEasingCurve.OutCubic)

            def _after_open() -> None:
                try:
                    widget.setMaximumHeight(16777215)
                    widget._sz_height_anim = None  # type: ignore[attr-defined]
                except RuntimeError:
                    pass
                if on_finished is not None:
                    on_finished()

            anim.finished.connect(_after_open)
            widget._sz_height_anim = anim  # type: ignore[attr-defined]
            anim.start(QPropertyAnimation.DeleteWhenStopped)
        else:
            start_h = max(0, widget.height())
            if start_h <= 1:
                widget.setVisible(False)
                if on_finished is not None:
                    on_finished()
                return
            anim = QPropertyAnimation(widget, b"maximumHeight", widget)
            anim.setDuration(max(80, int(duration_ms)))
            anim.setStartValue(start_h)
            anim.setEndValue(0)
            anim.setEasingCurve(QEasingCurve.OutCubic)

            def _after_close() -> None:
                try:
                    widget.setVisible(False)
                    widget.setMaximumHeight(16777215)
                    widget._sz_height_anim = None  # type: ignore[attr-defined]
                except RuntimeError:
                    pass
                if on_finished is not None:
                    on_finished()

            anim.finished.connect(_after_close)
            widget._sz_height_anim = anim  # type: ignore[attr-defined]
            anim.start(QPropertyAnimation.DeleteWhenStopped)

    class AnimatedStackedWidget(QStackedWidget):
        """Drop-in QStackedWidget with a fast, silky-soft fade settle on page switches."""

        def __init__(
            self,
            parent: QWidget | None = None,
            *,
            duration_ms: int = 150,
            start_opacity: float = 0.86,
        ) -> None:
            super().__init__(parent)
            self._duration_ms = max(60, int(duration_ms))
            self._start_opacity = max(0.0, min(0.98, float(start_opacity)))
            self._transition_enabled = True

        def set_transition_enabled(self, enabled: bool) -> None:
            self._transition_enabled = bool(enabled)

        def setCurrentIndex(self, index: int) -> None:  # noqa: N802
            prev = self.currentIndex()
            super().setCurrentIndex(index)
            if self._transition_enabled and index != prev:
                fade_in_widget(
                    self.currentWidget(),
                    duration_ms=self._duration_ms,
                    start_opacity=self._start_opacity,
                    cleanup=True,
                )

        def setCurrentWidget(self, widget: QWidget) -> None:  # noqa: N802
            idx = self.indexOf(widget)
            if idx >= 0:
                self.setCurrentIndex(idx)
            else:
                super().setCurrentWidget(widget)

    class AnimatedProgressBar(QProgressBar):
        """QProgressBar with smooth 160ms OutCubic value interpolation."""

        def __init__(self, parent: QWidget | None = None, *, duration_ms: int = UI_ANIM_MS["progress"]) -> None:
            super().__init__(parent)
            self._anim_duration = max(60, int(duration_ms))
            self._val_anim: QPropertyAnimation | None = None

        def set_value_smooth(self, value: int) -> None:
            clamped = max(self.minimum(), min(self.maximum(), int(value)))
            if _animations_disabled_for(self) or abs(clamped - self.value()) <= 1:
                self.setValue(clamped)
                return
            if self._val_anim is not None:
                try:
                    self._val_anim.stop()
                except RuntimeError:
                    pass
            anim = QPropertyAnimation(self, b"value", self)
            anim.setDuration(self._anim_duration)
            anim.setStartValue(self.value())
            anim.setEndValue(clamped)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            self._val_anim = anim
            anim.start(QPropertyAnimation.DeleteWhenStopped)

    class StatusPulseDot(QWidget):
        """Lightweight animated status dot (idle / running / paused / error) using QPainter."""

        def __init__(self, parent: QWidget | None = None, *, size: int = 12) -> None:
            super().__init__(parent)
            self._size = max(8, int(size))
            self.setFixedSize(self._size + 6, self._size + 6)
            self._state = "idle"
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.CoarseTimer)
            self._timer.setInterval(120)
            self._timer.timeout.connect(self._tick)

        def set_state(self, state: str) -> None:
            """Set state to 'idle', 'running', 'paused', or 'error'."""
            if state not in ("idle", "running", "paused", "error"):
                state = "idle"
            if self._state == state:
                return
            self._state = state
            self._phase = 0.0
            should_pulse = state in ("running", "paused") and not _animations_disabled_for(self)
            if should_pulse and self.isVisible():
                if not self._timer.isActive():
                    self._timer.start()
            else:
                self._timer.stop()
            self.update()

        def state(self) -> str:
            return self._state

        def showEvent(self, event) -> None:  # noqa: N802
            super().showEvent(event)
            if self._state in ("running", "paused") and not _animations_disabled_for(self):
                if not self._timer.isActive():
                    self._timer.start()

        def hideEvent(self, event) -> None:  # noqa: N802
            super().hideEvent(event)
            self._timer.stop()

        def _tick(self) -> None:
            if not self.isVisible() or self._state not in ("running", "paused"):
                self._timer.stop()
                return
            win = self.window()
            if win is not None and win.isMinimized():
                return
            self._phase = (self._phase + 0.14) % (2.0 * math.pi)
            self.update()

        def paintEvent(self, _event) -> None:  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            cx = self.width() / 2.0
            cy = self.height() / 2.0
            core_r = self._size * 0.34

            if self._state == "running":
                base = QColor(UI_COLORS["green_soft"])
            elif self._state == "paused":
                base = QColor(UI_COLORS["amber_soft"])
            elif self._state == "error":
                base = QColor(UI_COLORS["red_soft"])
            else:
                base = QColor(UI_COLORS["text_muted"])

            if self._state in ("running", "paused"):
                pulse = 0.5 + 0.5 * math.sin(self._phase)
                halo = QColor(base)
                halo.setAlpha(int(35 + 70 * pulse))
                p.setBrush(halo)
                halo_r = core_r + 2.2 + 2.0 * pulse
                p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

            p.setBrush(base)
            p.drawEllipse(QPointF(cx, cy), core_r, core_r)
            p.end()

    class CollapsibleSection(QWidget):
        """Progressive-disclosure container with smooth OutCubic expand/collapse animation."""

        toggled = Signal(bool)

        def __init__(
            self,
            title: str,
            *,
            subtitle: str = "",
            expanded: bool = False,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self._title = title
            self._subtitle = subtitle
            self._badge = ""
            self._expanded = bool(expanded)

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(6)

            self._header_btn = QPushButton()
            self._header_btn.setObjectName("collapsibleHeader")
            self._header_btn.setCursor(Qt.PointingHandCursor)
            self._header_btn.clicked.connect(self.toggle)
            outer.addWidget(self._header_btn)

            self._body = QFrame()
            self._body.setObjectName("panelFrame")
            self.content_layout = QVBoxLayout(self._body)
            self.content_layout.setContentsMargins(12, 10, 12, 10)
            self.content_layout.setSpacing(8)
            outer.addWidget(self._body)

            self._body.setVisible(self._expanded)
            self._refresh_header_text()

        def _refresh_header_text(self) -> None:
            arrow = "▾" if self._expanded else "▸"
            parts = [f"{arrow}  {self._title}"]
            if self._badge:
                parts.append(f"[{self._badge}]")
            if self._subtitle:
                parts.append(f"— {self._subtitle}")
            self._header_btn.setText("  ".join(parts))

        def set_badge(self, badge: str) -> None:
            self._badge = badge
            self._refresh_header_text()

        def is_expanded(self) -> bool:
            return self._expanded

        def toggle(self) -> None:
            self.set_expanded(not self._expanded, animate=True)

        def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
            want = bool(expanded)
            if want == self._expanded and self._body.isVisible() == want:
                return
            self._expanded = want
            self._refresh_header_text()
            if animate:
                animate_height_reveal(self._body, want, duration_ms=UI_ANIM_MS["normal"])
            else:
                self._body.setMaximumHeight(16777215)
                self._body.setVisible(want)
            self.toggled.emit(want)

    class SectionHeader(QWidget):
        """Clean section heading with plain-Russian title, optional subtitle, and right action slot."""

        def __init__(
            self,
            title: str,
            subtitle: str = "",
            *,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self.setObjectName("sectionHeader")
            self.setStyleSheet("QWidget#sectionHeader { background: transparent; }")
            row = QHBoxLayout(self)
            row.setContentsMargins(0, 2, 0, 2)
            row.setSpacing(10)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(2)

            self._title_lbl = QLabel(title)
            self._title_lbl.setStyleSheet(
                f"font-size: 13px; font-weight: 700; color: {UI_COLORS['text_primary']};"
            )
            text_col.addWidget(self._title_lbl)

            self._sub_lbl = QLabel(subtitle)
            self._sub_lbl.setWordWrap(True)
            self._sub_lbl.setStyleSheet(f"font-size: 11px; color: {UI_COLORS['text_secondary']};")
            self._sub_lbl.setVisible(bool(subtitle))
            text_col.addWidget(self._sub_lbl)

            row.addLayout(text_col, 1)
            self._actions_lay = QHBoxLayout()
            self._actions_lay.setContentsMargins(0, 0, 0, 0)
            self._actions_lay.setSpacing(6)
            row.addLayout(self._actions_lay)

        def set_title(self, title: str) -> None:
            self._title_lbl.setText(title)

        def set_subtitle(self, subtitle: str) -> None:
            self._sub_lbl.setText(subtitle)
            self._sub_lbl.setVisible(bool(subtitle))

        def add_action(self, widget: QWidget) -> None:
            self._actions_lay.addWidget(widget)

    class InfoBanner(QFrame):
        """Dismissible, plain-Russian inline guidance banner with smooth hide animation."""

        dismissed = Signal()

        def __init__(
            self,
            text: str,
            *,
            kind: str = "info",
            title: str = "",
            dismissible: bool = True,
            action_text: str = "",
            on_action: Callable[[], None] | None = None,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self.setObjectName("infoBanner")
            self.setProperty("kind", kind)

            lay = QHBoxLayout(self)
            lay.setContentsMargins(12, 8, 10, 8)
            lay.setSpacing(10)

            icon_map = {"info": "💡", "tip": "✨", "warning": "⚠️"}
            self._icon_lbl = QLabel(icon_map.get(kind, "💡"))
            self._icon_lbl.setStyleSheet("font-size: 14px; background: transparent;")
            self._icon_lbl.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
            lay.addWidget(self._icon_lbl, 0, Qt.AlignTop)

            text_box = QVBoxLayout()
            text_box.setContentsMargins(0, 0, 0, 0)
            text_box.setSpacing(2)

            self._title_lbl = QLabel(title)
            self._title_lbl.setStyleSheet(
                f"font-size: 12px; font-weight: 700; color: {UI_COLORS['text_primary']}; background: transparent;"
            )
            self._title_lbl.setVisible(bool(title))
            text_box.addWidget(self._title_lbl)

            self._text_lbl = QLabel(text)
            self._text_lbl.setWordWrap(True)
            self._text_lbl.setStyleSheet(
                f"font-size: 12px; color: {UI_COLORS['text_secondary']}; background: transparent;"
            )
            text_box.addWidget(self._text_lbl)
            lay.addLayout(text_box, 1)

            if action_text:
                self._action_btn = QPushButton(action_text)
                self._action_btn.setObjectName("pillBtn")
                self._action_btn.setCursor(Qt.PointingHandCursor)
                if on_action is not None:
                    self._action_btn.clicked.connect(on_action)
                lay.addWidget(self._action_btn, 0, Qt.AlignVCenter)
            else:
                self._action_btn = None

            if dismissible:
                close_btn = QPushButton("✕")
                close_btn.setObjectName("ghostBtn")
                close_btn.setFixedSize(24, 24)
                close_btn.setCursor(Qt.PointingHandCursor)
                close_btn.setToolTip("Скрыть подсказку")
                close_btn.clicked.connect(lambda: self.dismiss(animate=True))
                lay.addWidget(close_btn, 0, Qt.AlignTop)

        def set_text(self, text: str) -> None:
            self._text_lbl.setText(text)

        def dismiss(self, *, animate: bool = True) -> None:
            if animate:
                animate_height_reveal(self, False, duration_ms=160, on_finished=self.dismissed.emit)
            else:
                self.setVisible(False)
                self.dismissed.emit()

    class EmptyStateCard(QFrame):
        """Friendly centered empty-state card guiding the user on what to do next."""

        def __init__(
            self,
            icon_text: str,
            title: str,
            description: str,
            *,
            action_text: str = "",
            on_action: Callable[[], None] | None = None,
            secondary_text: str = "",
            on_secondary: Callable[[], None] | None = None,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self.setObjectName("emptyCard")
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

            lay = QVBoxLayout(self)
            lay.setContentsMargins(36, 30, 36, 30)
            lay.setSpacing(10)

            self._icon_lbl = QLabel(icon_text)
            self._icon_lbl.setAlignment(Qt.AlignCenter)
            self._icon_lbl.setFixedSize(52, 52)
            self._icon_lbl.setStyleSheet(
                f"font-size: 24px; background-color: {UI_COLORS['bg_surface_alt']};"
                f"border: 1px solid {UI_COLORS['border_strong']}; border-radius: 26px;"
            )
            lay.addWidget(self._icon_lbl, 0, Qt.AlignHCenter)

            self._title_lbl = QLabel(title)
            self._title_lbl.setAlignment(Qt.AlignCenter)
            self._title_lbl.setWordWrap(True)
            self._title_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            self._title_lbl.setStyleSheet(
                f"font-size: 15px; font-weight: 700; color: {UI_COLORS['text_primary']}; background: transparent;"
            )
            lay.addWidget(self._title_lbl)

            self._desc_lbl = QLabel(description)
            self._desc_lbl.setAlignment(Qt.AlignCenter)
            self._desc_lbl.setWordWrap(True)
            self._desc_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            self._desc_lbl.setStyleSheet(
                f"font-size: 12px; color: {UI_COLORS['text_secondary']}; background: transparent; padding: 0 24px;"
            )
            lay.addWidget(self._desc_lbl)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(10)
            btn_row.setAlignment(Qt.AlignCenter)

            self._primary_btn = QPushButton(action_text)
            self._primary_btn.setObjectName("accentBtn")
            self._primary_btn.setCursor(Qt.PointingHandCursor)
            self._primary_btn.setVisible(bool(action_text))
            if on_action is not None:
                self._primary_btn.clicked.connect(on_action)
            btn_row.addWidget(self._primary_btn)

            self._secondary_btn = QPushButton(secondary_text)
            self._secondary_btn.setCursor(Qt.PointingHandCursor)
            self._secondary_btn.setVisible(bool(secondary_text))
            if on_secondary is not None:
                self._secondary_btn.clicked.connect(on_secondary)
            btn_row.addWidget(self._secondary_btn)

            lay.addSpacing(6)
            lay.addLayout(btn_row)

        def set_content(
            self,
            *,
            icon_text: str | None = None,
            title: str | None = None,
            description: str | None = None,
            action_text: str | None = None,
            secondary_text: str | None = None,
        ) -> None:
            if icon_text is not None:
                self._icon_lbl.setText(icon_text)
            if title is not None:
                self._title_lbl.setText(title)
            if description is not None:
                self._desc_lbl.setText(description)
            if action_text is not None:
                self._primary_btn.setText(action_text)
                self._primary_btn.setVisible(bool(action_text))
            if secondary_text is not None:
                self._secondary_btn.setText(secondary_text)
                self._secondary_btn.setVisible(bool(secondary_text))

    class PresetPillBar(QWidget):
        """Row of quick-preset pill buttons with tooltips and single-active highlight."""

        preset_selected = Signal(str)

        def __init__(
            self,
            presets: list[tuple[str, str, str]],
            *,
            label: str = "",
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self.setObjectName("presetPillBar")
            self.setStyleSheet("QWidget#presetPillBar { background: transparent; }")
            self._buttons: dict[str, QPushButton] = {}
            lay = QHBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)

            if label:
                lbl = QLabel(label)
                lbl.setStyleSheet(
                    f"font-size: 11px; font-weight: 700; color: {UI_COLORS['text_muted']}; background: transparent;"
                )
                lay.addWidget(lbl)

            for key, text, tip in presets:
                btn = QPushButton(text)
                btn.setObjectName("pillBtn")
                btn.setCheckable(True)
                btn.setCursor(Qt.PointingHandCursor)
                if tip:
                    btn.setToolTip(tip)
                btn.clicked.connect(lambda _c=False, k=key: self._on_clicked(k))
                lay.addWidget(btn)
                self._buttons[key] = btn

        def _on_clicked(self, key: str) -> None:
            self.set_active(key)
            self.preset_selected.emit(key)

        def set_active(self, key: str | None) -> None:
            for k, btn in self._buttons.items():
                btn.setChecked(key is not None and k == key)

        def buttons(self) -> dict[str, QPushButton]:
            return self._buttons

    class MetricPill(QFrame):
        """Compact metric chip showing a plain label + bold tabular value."""

        def __init__(
            self,
            label: str,
            value: str = "—",
            *,
            accent: str = "",
            tooltip: str = "",
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self.setObjectName("metricPill")
            if tooltip:
                self.setToolTip(tooltip)

            lay = QHBoxLayout(self)
            lay.setContentsMargins(9, 4, 9, 4)
            lay.setSpacing(6)

            self._lbl = QLabel(label)
            self._lbl.setStyleSheet(
                f"font-size: 11px; color: {UI_COLORS['text_secondary']}; background: transparent;"
            )
            lay.addWidget(self._lbl)

            self._val = QLabel(value)
            val_col = accent or UI_COLORS["text_primary"]
            self._cur_accent = val_col
            self._val.setStyleSheet(
                f"font-family: Consolas, 'Segoe UI'; font-size: 12px; font-weight: 700;"
                f"color: {val_col}; background: transparent;"
            )
            lay.addWidget(self._val)

        def set_value(self, value: str, *, accent: str | None = None) -> None:
            if self._val.text() != value:
                self._val.setText(value)
            if accent is not None and accent != self._cur_accent:
                self._cur_accent = accent
                self._val.setStyleSheet(
                    f"font-family: Consolas, 'Segoe UI'; font-size: 12px; font-weight: 700;"
                    f"color: {accent}; background: transparent;"
                )

    class ToastOverlay(QFrame):
        """Floating slide+fade toast notification overlay anchored inside a parent window."""

        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.setVisible(False)
            self._pos_anim: QPropertyAnimation | None = None
            self._fade_anim: QPropertyAnimation | None = None
            self._eff: QGraphicsOpacityEffect | None = None
            self._last_kind: str | None = None

            lay = QHBoxLayout(self)
            lay.setContentsMargins(14, 9, 14, 9)
            lay.setSpacing(8)

            self._icon = QLabel("✓")
            self._icon.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
            lay.addWidget(self._icon)

            self._text = QLabel("")
            self._text.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {UI_COLORS['text_primary']}; background: transparent;"
            )
            lay.addWidget(self._text)

            self._hide_timer = QTimer(self)
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self._fade_out)

            if parent is not None:
                parent.installEventFilter(self)

        def eventFilter(self, watched, event) -> bool:  # noqa: N802
            if watched is self.parentWidget() and event.type() == QEvent.Resize and self.isVisible():
                self._reposition()
            return super().eventFilter(watched, event)

        def _reposition(self) -> QPoint:
            parent = self.parentWidget()
            if parent is None:
                return QPoint(0, 0)
            self.adjustSize()
            x = max(16, parent.width() - self.width() - 20)
            y = max(16, parent.height() - self.height() - 48)
            pt = QPoint(x, y)
            self.move(pt)
            return pt

        def _stop_anims(self) -> None:
            for attr in ("_pos_anim", "_fade_anim"):
                anim = getattr(self, attr, None)
                if anim is not None:
                    try:
                        anim.stop()
                    except RuntimeError:
                        pass
                    setattr(self, attr, None)

        def show_message(self, text: str, *, kind: str = "info", duration_ms: int = 2400) -> None:
            palette = {
                "success": ("✓", UI_COLORS["green_soft"], "#14261f", "rgba(130, 209, 168, 0.45)"),
                "warning": ("⚠", UI_COLORS["copper_soft"], "#252116", "rgba(232, 203, 146, 0.48)"),
                "error": ("✕", UI_COLORS["red_soft"], "#28191a", "rgba(234, 146, 146, 0.50)"),
                "info": ("ℹ", UI_COLORS["blue_soft"], "#152326", "rgba(142, 197, 210, 0.44)"),
            }
            ico, fg, bg, bd = palette.get(kind, palette["info"])
            if kind != self._last_kind:
                self._last_kind = kind
                self.setStyleSheet(
                    f"QFrame {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 10px; }}"
                )
                self._icon.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {fg}; background: transparent;")
            self._icon.setText(ico)
            self._text.setText(text)

            self._hide_timer.stop()
            self._stop_anims()
            target_pt = self._reposition()
            self.raise_()
            self.setVisible(True)

            if _animations_disabled_for(self):
                self.setGraphicsEffect(None)
                self._hide_timer.start(max(400, int(duration_ms)))
                return

            eff = QGraphicsOpacityEffect(self)
            eff.setOpacity(0.0)
            self.setGraphicsEffect(eff)
            self._eff = eff

            start_pt = QPoint(target_pt.x(), target_pt.y() + 14)
            self.move(start_pt)

            p_anim = QPropertyAnimation(self, b"pos", self)
            p_anim.setDuration(UI_ANIM_MS["toast"])
            p_anim.setStartValue(start_pt)
            p_anim.setEndValue(target_pt)
            p_anim.setEasingCurve(QEasingCurve.OutQuart)
            self._pos_anim = p_anim

            f_anim = QPropertyAnimation(eff, b"opacity", self)
            f_anim.setDuration(UI_ANIM_MS["toast"])
            f_anim.setStartValue(0.0)
            f_anim.setEndValue(1.0)
            f_anim.setEasingCurve(QEasingCurve.OutCubic)
            self._fade_anim = f_anim

            p_anim.start(QPropertyAnimation.DeleteWhenStopped)
            f_anim.start(QPropertyAnimation.DeleteWhenStopped)
            self._hide_timer.start(max(600, int(duration_ms)))

        def _fade_out(self) -> None:
            if not self.isVisible():
                return
            if _animations_disabled_for(self):
                self.setVisible(False)
                self.setGraphicsEffect(None)
                return
            self._stop_anims()
            eff = self._eff if self.graphicsEffect() is self._eff else QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(eff)
            self._eff = eff

            f_anim = QPropertyAnimation(eff, b"opacity", self)
            f_anim.setDuration(180)
            f_anim.setStartValue(eff.opacity())
            f_anim.setEndValue(0.0)
            f_anim.setEasingCurve(QEasingCurve.OutCubic)

            def _done() -> None:
                try:
                    self.setVisible(False)
                    self.setGraphicsEffect(None)
                except RuntimeError:
                    pass

            f_anim.finished.connect(_done)
            self._fade_anim = f_anim
            f_anim.start(QPropertyAnimation.DeleteWhenStopped)

    def show_toast(parent: QWidget | None, text: str, *, kind: str = "info", duration_ms: int = 2400) -> None:
        """Show a smooth floating toast notification anchored inside the top-level window of parent."""
        if parent is None:
            return
        win = parent.window() or parent
        overlay = getattr(win, "_sz_toast_overlay", None)
        if overlay is None:
            overlay = ToastOverlay(win)
            win._sz_toast_overlay = overlay  # type: ignore[attr-defined]
        overlay.show_message(text, kind=kind, duration_ms=duration_ms)
