export interface ThemeColors {
  bgApp: string;
  bgSurface: string;
  accent: string;
  text: string;
}

export interface ThemePreset {
  id: string;
  name: string;
  description: string;
  colors: ThemeColors;
}

export interface StoredTheme {
  presetId: string;
  colors: ThemeColors;
}

export const THEME_STORAGE_KEY = "stalzone_theme_v1";

export const THEME_PRESETS: ThemePreset[] = [
  {
    id: "twilight",
    name: "Twilight Slate",
    description: "Фирменная тёплая палитра",
    colors: {
      bgApp: "#151923",
      bgSurface: "#1b202d",
      accent: "#e5a96b",
      text: "#f1f3f8",
    },
  },
  {
    id: "cyber",
    name: "Cyber Emerald",
    description: "Глубокий тёмный и неон-изумруд",
    colors: {
      bgApp: "#0d1412",
      bgSurface: "#13201b",
      accent: "#34d399",
      text: "#ecfdf5",
    },
  },
  {
    id: "ocean",
    name: "Deep Ocean",
    description: "Холодный синий терминал",
    colors: {
      bgApp: "#0e1522",
      bgSurface: "#152033",
      accent: "#60a5fa",
      text: "#f0f7ff",
    },
  },
  {
    id: "crimson",
    name: "Crimson Zone",
    description: "Контрастный угольно-алый",
    colors: {
      bgApp: "#161013",
      bgSurface: "#22181d",
      accent: "#f87171",
      text: "#fef2f2",
    },
  },
  {
    id: "violet",
    name: "Amethyst",
    description: "Тёмный аметист и лаванда",
    colors: {
      bgApp: "#14111d",
      bgSurface: "#1f1a2d",
      accent: "#c084fc",
      text: "#faf5ff",
    },
  },
  {
    id: "amber",
    name: "Amber Gold",
    description: "Тёплый графит и янтарь",
    colors: {
      bgApp: "#17130f",
      bgSurface: "#231d17",
      accent: "#fbbf24",
      text: "#fffbeb",
    },
  },
  {
    id: "graphite",
    name: "Pure Graphite",
    description: "Строгий монохром",
    colors: {
      bgApp: "#111113",
      bgSurface: "#1b1b1f",
      accent: "#cbd5e1",
      text: "#fafafa",
    },
  },
];

export const DEFAULT_THEME: StoredTheme = {
  presetId: "twilight",
  colors: { ...THEME_PRESETS[0].colors },
};

function clampByte(n: number): number {
  return Math.max(0, Math.min(255, Math.round(n)));
}

function isValidHex(hex: string): boolean {
  return /^#[0-9a-fA-F]{6}$/.test(hex.trim());
}

function parseHex(hex: string): [number, number, number] {
  const clean = isValidHex(hex) ? hex.trim().slice(1) : "151923";
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function toHex(r: number, g: number, b: number): string {
  const h = (v: number) => clampByte(v).toString(16).padStart(2, "0");
  return `#${h(r)}${h(g)}${h(b)}`;
}

function mixHex(a: string, b: string, ratioB: number): string {
  const [ar, ag, ab] = parseHex(a);
  const [br, bg, bb] = parseHex(b);
  const t = Math.max(0, Math.min(1, ratioB));
  return toHex(ar + (br - ar) * t, ag + (bg - ag) * t, ab + (bb - ab) * t);
}

function hexRgba(hex: string, alpha: number): string {
  const [r, g, b] = parseHex(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export function normalizeTheme(raw: unknown): StoredTheme {
  if (!raw || typeof raw !== "object") return DEFAULT_THEME;
  const obj = raw as Record<string, unknown>;
  const colorsRaw =
    obj.colors && typeof obj.colors === "object"
      ? (obj.colors as Record<string, unknown>)
      : obj;

  const fallback = THEME_PRESETS[0].colors;
  const bgApp =
    typeof colorsRaw.bgApp === "string" && isValidHex(colorsRaw.bgApp)
      ? colorsRaw.bgApp.toLowerCase()
      : fallback.bgApp;
  const bgSurface =
    typeof colorsRaw.bgSurface === "string" && isValidHex(colorsRaw.bgSurface)
      ? colorsRaw.bgSurface.toLowerCase()
      : fallback.bgSurface;
  const accent =
    typeof colorsRaw.accent === "string" && isValidHex(colorsRaw.accent)
      ? colorsRaw.accent.toLowerCase()
      : fallback.accent;
  const text =
    typeof colorsRaw.text === "string" && isValidHex(colorsRaw.text)
      ? colorsRaw.text.toLowerCase()
      : fallback.text;

  const presetId = typeof obj.presetId === "string" ? obj.presetId : "custom";
  return {
    presetId,
    colors: { bgApp, bgSurface, accent, text },
  };
}

export function loadStoredTheme(configTheme?: unknown): StoredTheme {
  if (typeof window !== "undefined") {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved) {
        return normalizeTheme(JSON.parse(saved));
      }
    } catch {
      // ignore storage errors
    }
  }
  if (configTheme) {
    return normalizeTheme(configTheme);
  }
  return DEFAULT_THEME;
}

export function saveStoredTheme(theme: StoredTheme): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify(theme));
  } catch {
    // ignore storage errors
  }
}

export function applyThemeToDocument(theme: StoredTheme): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  const { bgApp, bgSurface, accent, text } = normalizeTheme(theme).colors;

  const bgRail = mixHex(bgApp, "#000000", 0.34);
  const bgInput = mixHex(bgApp, "#000000", 0.22);
  const bgSurfaceAlt = mixHex(bgSurface, text, 0.06);
  const bgCard = mixHex(bgApp, bgSurface, 0.7);
  const bgCardHover = mixHex(bgCard, text, 0.06);
  const bgHover = mixHex(bgSurface, text, 0.09);
  const bgSelected = mixHex(bgSurface, accent, 0.16);

  const borderSubtle = mixHex(bgSurface, text, 0.06);
  const border = mixHex(bgSurface, text, 0.13);
  const borderStrong = mixHex(bgSurface, text, 0.24);

  const textSecondary = mixHex(text, bgApp, 0.34);
  const textMuted = mixHex(text, bgApp, 0.54);
  const textDisabled = mixHex(text, bgApp, 0.68);

  const accentSoft = mixHex(accent, "#ffffff", 0.28);

  const vars: Record<string, string> = {
    "--bg-app": bgApp,
    "--bg-rail": bgRail,
    "--bg-surface": bgSurface,
    "--bg-surface-alt": bgSurfaceAlt,
    "--bg-card": bgCard,
    "--bg-card-hover": bgCardHover,
    "--bg-input": bgInput,
    "--bg-hover": bgHover,
    "--bg-selected": bgSelected,
    "--border": border,
    "--border-subtle": borderSubtle,
    "--border-strong": borderStrong,
    "--text-primary": text,
    "--text-secondary": textSecondary,
    "--text-muted": textMuted,
    "--text-disabled": textDisabled,
    "--copper": accent,
    "--copper-soft": accentSoft,
    "--copper-bg": hexRgba(accent, 0.15),
    "--copper-border": hexRgba(accentSoft, 0.44),
  };

  for (const [k, v] of Object.entries(vars)) {
    root.style.setProperty(k, v);
  }
}
