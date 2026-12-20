import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, Loader2, RefreshCw, X } from 'lucide-react';
import type { Stance, StanceCounts } from '../api/client';
import { STANCE_COLORS, STANCE_LABELS } from '../theme/tokens';

// ───────────────────────────── Hooks ─────────────────────────────

export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia(query).matches : false,
  );
  useEffect(() => {
    const mql = window.matchMedia(query);
    const onChange = () => setMatches(mql.matches);
    onChange();
    // Safari < 14 only has addListener.
    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', onChange);
      return () => mql.removeEventListener('change', onChange);
    }
    mql.addListener(onChange);
    return () => mql.removeListener(onChange);
  }, [query]);
  return matches;
}

// Overlays can nest (a popover inside a modal inside a slide-over). Escape must close only
// the top-most one, so handlers register on a stack served by a single key listener.
const escapeStack: { current: () => void }[] = [];
let escapeListening = false;
function ensureEscapeListener(): void {
  if (escapeListening) return;
  escapeListening = true;
  window.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || escapeStack.length === 0) return;
    e.preventDefault();
    escapeStack[escapeStack.length - 1].current();
  });
}

/** Calls `onEscape` when Escape is pressed while `active` and this is the top-most overlay. */
export function useEscape(active: boolean, onEscape: () => void): void {
  const ref = useRef(onEscape);
  ref.current = onEscape;
  useEffect(() => {
    if (!active) return;
    ensureEscapeListener();
    escapeStack.push(ref);
    return () => {
      const i = escapeStack.lastIndexOf(ref);
      if (i !== -1) escapeStack.splice(i, 1);
    };
  }, [active]);
}

export function useOutsideClick(ref: RefObject<HTMLElement | null>, active: boolean, onOutside: () => void): void {
  const cb = useRef(onOutside);
  cb.current = onOutside;
  useEffect(() => {
    if (!active) return;
    const onDown = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) cb.current();
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [active, ref]);
}

/** Returns a stable function that runs `fn` after `delay` ms of quiet, plus `flush`/`cancel`. Flushes on unmount. */
export function useDebounced<A extends unknown[]>(fn: (...args: A) => void, delay: number) {
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const timer = useRef<number | undefined>(undefined);
  const pending = useRef<A | null>(null);

  const cancel = useCallback(() => {
    if (timer.current !== undefined) window.clearTimeout(timer.current);
    timer.current = undefined;
    pending.current = null;
  }, []);

  const flush = useCallback(() => {
    if (timer.current !== undefined) window.clearTimeout(timer.current);
    timer.current = undefined;
    const args = pending.current;
    pending.current = null;
    if (args) fnRef.current(...args);
  }, []);

  const run = useCallback(
    (...args: A) => {
      pending.current = args;
      if (timer.current !== undefined) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(flush, delay);
    },
    [delay, flush],
  );

  // Run anything still pending when the owner unmounts, so a debounced save is never lost.
  useEffect(() => flush, [flush]);
  return { run, flush, cancel };
}

/** Moves focus into a container on mount and restores it on unmount; keeps Tab inside. */
function useFocusTrap(ref: RefObject<HTMLElement | null>, active: boolean): void {
  useEffect(() => {
    if (!active) return;
    const previous = document.activeElement as HTMLElement | null;
    const node = ref.current;
    const focusables = (): HTMLElement[] =>
      node
        ? Array.from(
            node.querySelectorAll<HTMLElement>(
              'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
            ),
          ).filter((el) => el.offsetParent !== null)
        : [];
    const auto = node?.querySelector<HTMLElement>('[data-autofocus]');
    (auto ?? node)?.focus({ preventScroll: true });

    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Tab' || !node) return;
      const items = focusables();
      if (items.length === 0) {
        e.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const current = document.activeElement;
      if (e.shiftKey && (current === first || current === node)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && current === last) {
        e.preventDefault();
        first.focus();
      }
    };
    node?.addEventListener('keydown', onKey);
    return () => {
      node?.removeEventListener('keydown', onKey);
      previous?.focus?.({ preventScroll: true });
    };
  }, [active, ref]);
}

// ───────────────────────────── Primitives ─────────────────────────────

export function Spinner({ size = 16, className = '' }: { size?: number; className?: string }) {
  return <Loader2 size={size} className={`animate-spin ${className}`} aria-hidden="true" />;
}

export function LoadingState({ label = 'Loading…', className = '' }: { label?: string; className?: string }) {
  return (
    <div role="status" className={`flex h-full min-h-[160px] flex-col items-center justify-center gap-3 text-ink-2 ${className}`}>
      <Spinner size={22} className="text-brand dark:text-link" />
      <span className="text-sm">{label}</span>
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  children,
  action,
  className = '',
}: {
  icon?: ReactNode;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div className={`flex h-full min-h-[200px] flex-col items-center justify-center px-6 py-10 text-center ${className}`}>
      {icon && (
        <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-surface-alt text-brand dark:text-link">
          {icon}
        </div>
      )}
      <h3 className="text-base font-semibold text-ink">{title}</h3>
      {children && <div className="mt-1.5 max-w-md text-sm leading-relaxed text-ink-2">{children}</div>}
      {action && <div className="mt-5 flex flex-wrap items-center justify-center gap-2">{action}</div>}
    </div>
  );
}

export function ErrorState({
  title = 'Could not load this view',
  message,
  onRetry,
  className = '',
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div role="alert" className={`flex h-full min-h-[200px] flex-col items-center justify-center px-6 py-10 text-center ${className}`}>
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-coral/10 text-coral">
        <AlertTriangle size={22} aria-hidden="true" />
      </div>
      <h3 className="text-base font-semibold text-ink">{title}</h3>
      <p className="mt-1.5 max-w-md text-sm text-ink-2">{message}</p>
      {onRetry && (
        <button type="button" className="btn btn-outline mt-5" onClick={onRetry}>
          <RefreshCw size={15} aria-hidden="true" />
          Try again
        </button>
      )}
    </div>
  );
}

export function InlineError({ message }: { message: string }) {
  return (
    <p role="alert" className="flex items-start gap-1.5 text-xs font-medium text-coral">
      <AlertTriangle size={14} className="mt-px shrink-0" aria-hidden="true" />
      <span>{message}</span>
    </p>
  );
}

export function ProgressBar({ value, indeterminate = false, className = '' }: { value: number; indeterminate?: boolean; className?: string }) {
  const pct = Math.round(Math.min(1, Math.max(0, value)) * 100);
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={indeterminate ? undefined : pct}
      className={`relative h-1.5 overflow-hidden rounded-full bg-line ${className}`}
    >
      {indeterminate ? (
        <div className="absolute inset-y-0 left-0 w-2/5 animate-indeterminate rounded-full bg-accent" />
      ) : (
        <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${pct}%` }} />
      )}
    </div>
  );
}

/** A labelled 1..max score rendered as segments. */
export function ScoreMeter({ label, value, max = 5, color }: { label: string; value: number; max?: number; color?: string }) {
  const v = Math.min(max, Math.max(0, Math.round(value)));
  return (
    <div className="min-w-0" role="img" aria-label={`${label}: ${v} out of ${max}`}>
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-3">{label}</span>
        <span className="text-xs font-semibold tabular-nums text-ink">
          {v}
          <span className="text-ink-3">/{max}</span>
        </span>
      </div>
      <div className="flex gap-0.5">
        {Array.from({ length: max }, (_, i) => (
          <span
            key={i}
            className="h-1.5 flex-1 rounded-full"
            style={{ background: i < v ? (color ?? '#00A6A6') : 'rgb(var(--c-line))' }}
          />
        ))}
      </div>
    </div>
  );
}

export function StanceBadge({ stance, confidence }: { stance: Stance; confidence?: number | null }) {
  const color = STANCE_COLORS[stance];
  return (
    <span
      className="badge"
      style={{ background: `${color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${color}80` }}
      title={confidence != null ? `Confidence ${Math.round(confidence * 100)}%` : undefined}
    >
      <span className="h-2 w-2 rounded-full" style={{ background: color }} aria-hidden="true" />
      {STANCE_LABELS[stance]}
      {confidence != null && <span className="font-medium text-ink-2">{Math.round(confidence * 100)}%</span>}
    </span>
  );
}

/** Compact "how is this paper cited" summary: only non-zero stances are shown. */
export function StanceSummary({ counts, showMentions = false }: { counts: StanceCounts; showMentions?: boolean }) {
  const order: Stance[] = ['supporting', 'extending', 'contrasting', 'mentioning'];
  const items = order.filter((s) => counts[s] > 0 && (showMentions || s !== 'mentioning'));
  if (items.length === 0) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      {items.map((s) => (
        <span
          key={s}
          className="badge"
          style={{ background: `${STANCE_COLORS[s]}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${STANCE_COLORS[s]}80` }}
        >
          <span className="h-2 w-2 rounded-full" style={{ background: STANCE_COLORS[s] }} aria-hidden="true" />
          {counts[s]} {STANCE_LABELS[s].toLowerCase()}
        </span>
      ))}
    </span>
  );
}

export function Switch({
  checked,
  onChange,
  label,
  disabled = false,
  id,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  disabled?: boolean;
  id?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="relative inline-flex h-11 w-14 shrink-0 items-center justify-center disabled:cursor-not-allowed disabled:opacity-50"
    >
      <span className={`h-6 w-11 rounded-full transition-colors ${checked ? 'bg-accent' : 'bg-line'}`} />
      <span
        className={`absolute h-5 w-5 rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-2.5' : '-translate-x-2.5'}`}
      />
    </button>
  );
}

// ───────────────────────────── Overlays ─────────────────────────────

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  width = 720,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEscape(open, onClose);
  useFocusTrap(ref, open);
  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4">
      <div className="absolute inset-0 animate-fade-in bg-[#081118]/60" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className="relative flex max-h-[94vh] w-full animate-slide-up flex-col overflow-hidden rounded-t-2xl border border-line bg-surface shadow-pop outline-none sm:rounded-2xl"
        style={{ maxWidth: width, maxHeight: 'min(94dvh, 900px)', paddingBottom: 'var(--sab)' }}
      >
        <header className="flex shrink-0 items-center justify-between gap-3 border-b border-line px-5 py-3">
          <h2 className="text-base font-semibold text-ink">{title}</h2>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close">
            <X size={18} aria-hidden="true" />
          </button>
        </header>
        <div className="scroll-y min-h-0 flex-1">{children}</div>
        {footer && <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-line px-5 py-3">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}

/** Full-height panel sliding in from an edge (paper inspector / navigation on narrow screens). */
export function SlideOver({
  open,
  onClose,
  side = 'right',
  label,
  children,
  width = 440,
}: {
  open: boolean;
  onClose: () => void;
  side?: 'left' | 'right';
  label: string;
  children: ReactNode;
  width?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEscape(open, onClose);
  useFocusTrap(ref, open);
  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-40">
      <div className="absolute inset-0 animate-fade-in bg-[#081118]/50" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        className={`absolute inset-y-0 flex max-w-[92vw] flex-col outline-none shadow-pop ${
          side === 'right' ? 'right-0 animate-slide-in-right' : 'left-0 animate-slide-in-left'
        }`}
        style={{ width }}
      >
        {children}
      </div>
    </div>,
    document.body,
  );
}

/**
 * Dropdown / popover anchored to a trigger. Rendered in a portal with fixed positioning and
 * clamped to the viewport so it is never clipped by scroll containers.
 */
export function Popover({
  open,
  onClose,
  anchor,
  children,
  align = 'start',
  width = 260,
  label,
}: {
  open: boolean;
  onClose: () => void;
  anchor: RefObject<HTMLElement | null>;
  children: ReactNode;
  align?: 'start' | 'end';
  width?: number;
  label: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [style, setStyle] = useState<CSSProperties>({ visibility: 'hidden', top: 0, left: 0 });
  useEscape(open, onClose);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (ref.current?.contains(t) || anchor.current?.contains(t)) return;
      onClose();
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [open, onClose, anchor]);

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const a = anchor.current?.getBoundingClientRect();
      const el = ref.current;
      if (!a || !el) return;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const w = Math.min(width, vw - 16);
      const h = el.offsetHeight;
      let left = align === 'end' ? a.right - w : a.left;
      left = Math.min(Math.max(8, left), vw - w - 8);
      let top = a.bottom + 6;
      if (top + h > vh - 8) top = Math.max(8, a.top - h - 6);
      setStyle({ top, left, width: w, maxHeight: vh - 16, visibility: 'visible' });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, anchor, align, width, children]);

  if (!open) return null;
  return createPortal(
    <div
      ref={ref}
      role="dialog"
      aria-label={label}
      className="scroll-y fixed z-[60] animate-fade-in rounded-xl border border-line bg-surface shadow-pop"
      style={style}
    >
      {children}
    </div>,
    document.body,
  );
}

export function MenuItem({
  icon,
  children,
  onClick,
  href,
  disabled,
}: {
  icon?: ReactNode;
  children: ReactNode;
  onClick?: () => void;
  href?: string;
  disabled?: boolean;
}) {
  const cls =
    'tap-row flex w-full items-center gap-2.5 px-3 py-2 text-left text-[13px] font-medium text-ink hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-50';
  if (href) {
    return (
      <a className={cls} href={href} target="_blank" rel="noopener noreferrer" onClick={onClick}>
        {icon && <span className="text-ink-2">{icon}</span>}
        {children}
      </a>
    );
  }
  return (
    <button type="button" className={cls} onClick={onClick} disabled={disabled}>
      {icon && <span className="text-ink-2">{icon}</span>}
      {children}
    </button>
  );
}
