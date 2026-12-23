/**
 * Geometry and small helpers for the reading room. Every position is a fraction of the page
 * (0 to 1 from the top left), so a mark sits in the same place at any zoom.
 */
import type { Annotation, PageWord } from '../../api/client';

export type Tool = 'hand' | 'select' | 'highlight' | 'pen' | 'eraser' | 'note';

/** Width of the drawing space every page's overlay uses; its height follows the page's shape. */
export const VW = 1000;

/** Pen widths as a fraction of the page width. */
export const PEN_WIDTHS = [0.0018, 0.0034, 0.0065];
export const MARKER_WIDTH = 0.02;

export interface TextSelection {
  page: number;
  rects: number[][];
  quote: string;
  /** Where on screen the selection ended, to place its menu. */
  x: number;
  y: number;
}

export function newId(): string {
  const bytes = new Uint8Array(9);
  crypto.getRandomValues(bytes);
  return `a${Array.from(bytes, (b) => b.toString(36).padStart(2, '0')).join('').slice(0, 14)}`;
}

/** The word under a point, or the nearest one on the nearest line. -1 when the page has no words. */
export function wordAt(words: PageWord[], x: number, y: number): number {
  let best = -1;
  let bestScore = Infinity;
  for (let i = 0; i < words.length; i += 1) {
    const w = words[i];
    const dx = x < w[0] ? w[0] - x : x > w[2] ? x - w[2] : 0;
    const dy = y < w[1] ? w[1] - y : y > w[3] ? y - w[3] : 0;
    if (dx === 0 && dy === 0) return i;
    const score = dx + dy * 5; // being on the right line matters more than being near horizontally
    if (score < bestScore) {
      bestScore = score;
      best = i;
    }
  }
  return best;
}

/** One box per line of text between two words (inclusive), as [x, y, width, height]. */
export function rectsOf(words: PageWord[], from: number, to: number): number[][] {
  const a = Math.min(from, to);
  const b = Math.max(from, to);
  const rects: number[][] = [];
  let line: number | null = null;
  for (let i = a; i <= b; i += 1) {
    const w = words[i];
    if (!w) continue;
    const last = rects[rects.length - 1];
    if (last && w[5] === line) {
      const right = Math.max(last[0] + last[2], w[2]);
      const bottom = Math.max(last[1] + last[3], w[3]);
      last[0] = Math.min(last[0], w[0]);
      last[1] = Math.min(last[1], w[1]);
      last[2] = right - last[0];
      last[3] = bottom - last[1];
    } else {
      rects.push([w[0], w[1], w[2] - w[0], w[3] - w[1]]);
      line = w[5];
    }
  }
  return rects.map((r) => r.map((v) => Math.round(v * 10000) / 10000));
}

export function textOf(words: PageWord[], from: number, to: number): string {
  const a = Math.min(from, to);
  const b = Math.max(from, to);
  const out: string[] = [];
  for (let i = a; i <= b; i += 1) {
    const text = words[i]?.[4] ?? '';
    // A word broken by a line end comes back as "repre-" + "sentation".
    if (out.length && /[a-z]-$/.test(out[out.length - 1]) && words[i - 1] && words[i][5] !== words[i - 1][5] && /^[a-z]/.test(text)) {
      out[out.length - 1] = out[out.length - 1].slice(0, -1) + text;
    } else out.push(text);
  }
  return out.join(' ');
}

/** A smooth SVG path through a stroke's points, in the overlay's drawing space. */
export function strokePath(pts: number[], vh: number): string {
  const n = pts.length / 2;
  if (n < 1) return '';
  const X = (i: number) => (pts[i * 2] * VW).toFixed(1);
  const Y = (i: number) => (pts[i * 2 + 1] * vh).toFixed(1);
  if (n === 1) return `M${X(0)} ${Y(0)}l0.1 0`;
  let d = `M${X(0)} ${Y(0)}`;
  for (let i = 1; i < n - 1; i += 1) {
    const mx = ((pts[i * 2] + pts[i * 2 + 2]) / 2) * VW;
    const my = ((pts[i * 2 + 1] + pts[i * 2 + 3]) / 2) * vh;
    d += `Q${X(i)} ${Y(i)} ${mx.toFixed(1)} ${my.toFixed(1)}`;
  }
  return `${d}L${X(n - 1)} ${Y(n - 1)}`;
}

/** Drop points that add nothing, so a slow stroke is not thousands of numbers. `aspect` is height/width. */
export function simplify(pts: number[], aspect: number, tolerance = 0.0006): number[] {
  if (pts.length <= 4) return pts.map((v) => Math.round(v * 10000) / 10000);
  const out = [pts[0], pts[1]];
  for (let i = 2; i < pts.length - 2; i += 2) {
    const dx = pts[i] - out[out.length - 2];
    const dy = (pts[i + 1] - out[out.length - 1]) * aspect;
    if (dx * dx + dy * dy >= tolerance * tolerance) out.push(pts[i], pts[i + 1]);
  }
  out.push(pts[pts.length - 2], pts[pts.length - 1]);
  return out.map((v) => Math.round(v * 10000) / 10000);
}

function segmentDistance(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const vx = bx - ax;
  const vy = by - ay;
  const len = vx * vx + vy * vy;
  const t = len === 0 ? 0 : Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / len));
  return Math.hypot(px - (ax + t * vx), py - (ay + t * vy));
}

/** Whether a point touches a mark. Distances are in page widths; `aspect` is height/width. */
export function hits(a: Annotation, x: number, y: number, aspect: number, reach = 0.008): boolean {
  if (a.kind === 'highlight') {
    return (a.data.rects ?? []).some((r) => x >= r[0] - 0.002 && x <= r[0] + r[2] + 0.002 && y >= r[1] - 0.002 && y <= r[1] + r[3] + 0.002);
  }
  if (a.kind === 'note') {
    return Math.hypot(x - (a.data.x ?? 0), (y - (a.data.y ?? 0)) * aspect) < 0.022;
  }
  const pts = a.data.pts ?? [];
  const within = reach + (a.data.w ?? 0) / 2;
  if (pts.length === 2) return Math.hypot(x - pts[0], (y - pts[1]) * aspect) < within;
  for (let i = 0; i + 3 < pts.length; i += 2) {
    if (segmentDistance(x, y * aspect, pts[i], pts[i + 1] * aspect, pts[i + 2], pts[i + 3] * aspect) < within) return true;
  }
  return false;
}

/** The topmost mark under a point: notes first, then pen strokes, then highlights. */
export function markAt(marks: Annotation[], x: number, y: number, aspect: number): Annotation | null {
  const order = { note: 0, ink: 1, highlight: 2 } as const;
  const found = marks.filter((a) => hits(a, x, y, aspect));
  found.sort((a, b) => order[a.kind] - order[b.kind]);
  return found[0] ?? null;
}

export function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

const COLOR_NAMES: Record<string, string> = {
  '#3B9BF5': 'blue', '#9B6DF2': 'purple', '#FF8A1F': 'orange', '#1F2933': 'black', '#E03131': 'red', '#1C7ED6': 'blue', '#2F9E44': 'green',
};

/** A colour's name for screen readers and tooltips. */
export function colorName(hex: string): string {
  return COLOR_NAMES[hex.toUpperCase()] ?? hex;
}
