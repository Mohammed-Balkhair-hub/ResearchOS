/**
 * Deep Marine & Vibrant Energy palette.
 *
 * Surfaces are applied through CSS custom properties (see index.css) so every Tailwind
 * utility follows the theme. Canvas-drawn UI (the Cytoscape graph) cannot read CSS
 * variables per element, so it reads the same values from `THEMES[mode]` here.
 */

export type ThemeMode = 'light' | 'dark';

export const BRAND = {
  primary: '#194F6B', // Deep Marine Blue
  primaryHover: '#22688C',
  accent: '#F09021', // Vibrant Energy Orange — primary CTAs
  accentHover: '#D97D14',
  teal: '#00A6A6', // Cluster 1, "new paper" glow
  green: '#6DBE45', // Cluster 2, Supported
  gold: '#FDB913', // Cluster 3, Mixed / Extending
  coral: '#E05252', // Critiqued / Refuted, Delta Impact Alert
} as const;

export interface ThemeTokens {
  bgPrimary: string;
  bgSurface: string;
  bgSurfaceAlt: string;
  bgSidebar: string;
  sidebarText: string;
  sidebarMuted: string;
  sidebarActiveBorder: string;
  textPrimary: string;
  textSecondary: string;
  textMuted: string;
  border: string;
  /** Link / interactive text that must stay readable on the surface colour. */
  link: string;
  /** Graph canvas */
  graphBg: string;
  graphEdge: string;
  graphEdgeFaded: string;
  graphLabel: string;
  graphLabelOutline: string;
  graphNodeBorder: string;
  graphUnclustered: string;
}

export const THEMES: Record<ThemeMode, ThemeTokens> = {
  light: {
    bgPrimary: '#F7F9FB',
    bgSurface: '#FFFFFF',
    bgSurfaceAlt: '#EEF3F7',
    bgSidebar: '#194F6B',
    sidebarText: '#FFFFFF',
    sidebarMuted: '#B4CCD9',
    sidebarActiveBorder: '#F09021',
    textPrimary: '#102A3A',
    textSecondary: '#4A6575',
    textMuted: '#7C93A1',
    border: '#DCE4EC',
    link: '#194F6B',
    graphBg: '#F7F9FB',
    graphEdge: '#A9BBC8',
    graphEdgeFaded: '#E3EAF0',
    graphLabel: '#102A3A',
    graphLabelOutline: '#F7F9FB',
    graphNodeBorder: '#FFFFFF',
    graphUnclustered: '#8FA3B0',
  },
  dark: {
    bgPrimary: '#0B161E',
    bgSurface: '#11222E',
    bgSurfaceAlt: '#172C3A',
    bgSidebar: '#081118',
    sidebarText: '#EDF3F7',
    sidebarMuted: '#7E99AA',
    sidebarActiveBorder: '#194F6B',
    textPrimary: '#EDF3F7',
    textSecondary: '#96B0C0',
    textMuted: '#6C8798',
    border: '#1E384A',
    link: '#5FB4DA',
    graphBg: '#0B161E',
    graphEdge: '#35566B',
    graphEdgeFaded: '#182C3A',
    graphLabel: '#EDF3F7',
    graphLabelOutline: '#0B161E',
    graphNodeBorder: '#0B161E',
    graphUnclustered: '#5F7A8A',
  },
};

/**
 * Cluster colours, indexed by `Cluster.color_index` (wraps around). The first three are the
 * brand cluster colours; the rest extend the set with hues that stay distinguishable from
 * them and from the orange CTA / coral alert colours in both themes.
 */
export const CLUSTER_COLORS = [
  '#00A6A6', // teal
  '#6DBE45', // green
  '#FDB913', // gold
  '#4F8FE0', // azure
  '#A77BD6', // violet
  '#E57FB0', // rose
  '#3FBF9A', // mint
  '#C7A26B', // sand
  '#7C8CF0', // periwinkle
  '#9FB3C0', // slate
] as const;

export function clusterColor(colorIndex: number | null | undefined, mode: ThemeMode): string {
  if (colorIndex === null || colorIndex === undefined || colorIndex < 0) return THEMES[mode].graphUnclustered;
  return CLUSTER_COLORS[colorIndex % CLUSTER_COLORS.length];
}

export const STANCE_COLORS = {
  supporting: BRAND.green,
  contrasting: BRAND.coral,
  extending: BRAND.gold,
  mentioning: '#8FA3B0',
} as const;

export const STANCE_LABELS = {
  supporting: 'Supported',
  contrasting: 'Critiqued',
  extending: 'Extending',
  mentioning: 'Mentioned',
} as const;
