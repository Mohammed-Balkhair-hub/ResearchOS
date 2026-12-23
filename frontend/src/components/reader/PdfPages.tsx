/**
 * The pages of a PDF, drawn one under another, with the marks on top and the gestures that make them.
 *
 * Mouse and Apple Pencil use the chosen tool. Fingers scroll and pinch, unless the reader has no
 * pencil (or asked for it), in which case a finger uses the tool and the hand tool scrolls.
 * Only the pages near the screen are drawn, so a long paper stays light on a tablet.
 */
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs';
import PdfWorker from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?worker';
import type { Annotation, PageWord } from '../../api/client';
import { MARKER_WIDTH, VW, clamp, markAt, newId, rectsOf, simplify, strokePath, textOf, wordAt, type TextSelection, type Tool } from './model';

type PdfDocument = Awaited<ReturnType<typeof pdfjs.getDocument>['promise']>;

let workerStarted = false;

export async function openPdf(data: ArrayBuffer): Promise<PdfDocument> {
  if (!workerStarted) {
    pdfjs.GlobalWorkerOptions.workerPort = new PdfWorker();
    workerStarted = true;
  }
  return pdfjs.getDocument({ data, useSystemFonts: true, isEvalSupported: false }).promise;
}

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 4;
const MAX_CANVAS_PIXELS = 5_000_000; // per page; tablets cap the memory all canvases may use together

export interface PenStyle {
  color: string;
  width: number;
  marker: boolean;
}

interface Props {
  doc: PdfDocument;
  pages: { w: number; h: number }[];
  hasText: boolean;
  zoom: number;
  onZoom: (next: number) => void;
  /** The marks to show (the reader's own, and the guide's for the passes switched on). */
  marks: Annotation[];
  tool: Tool;
  highlightColor: string;
  pen: PenStyle;
  /** A finger uses the tool instead of scrolling. */
  touchDraws: boolean;
  onPencil: () => void;
  loadWords: (page: number) => Promise<PageWord[]>;
  selection: TextSelection | null;
  onSelect: (selection: TextSelection | null) => void;
  onCreate: (mark: Annotation) => void;
  onErase: (ids: string[]) => void;
  /** A mark was tapped (or nothing was, with null). x and y are screen coordinates. */
  onPick: (mark: Annotation | null, x: number, y: number) => void;
  onPageChange: (page: number) => void;
  jump: { page: number; y?: number; nonce: number } | null;
  flashId: string | null;
}

export default function PdfPages(props: Props) {
  const { doc, pages, zoom, onZoom, marks, tool, jump, onPageChange } = props;
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  const [avail, setAvail] = useState(0);
  const [settledZoom, setSettledZoom] = useState(zoom);
  const pageEls = useRef<(HTMLDivElement | null)[]>([]);
  const live = useRef({ zoom, tool, onZoom });
  live.current = { zoom, tool, onZoom };
  /** The screen point a zoom keeps still, relative to the scroller. */
  const anchor = useRef<{ x: number; y: number } | null>(null);
  const lastZoom = useRef(zoom);

  useEffect(() => {
    if (!scroller) return;
    const observer = new ResizeObserver(() => setAvail(scroller.clientWidth));
    observer.observe(scroller);
    setAvail(scroller.clientWidth);
    return () => observer.disconnect();
  }, [scroller]);

  // Pages are redrawn sharply once a zoom gesture has stopped; meanwhile the old drawing is stretched.
  useEffect(() => {
    const timer = window.setTimeout(() => setSettledZoom(zoom), 180);
    return () => window.clearTimeout(timer);
  }, [zoom]);

  useLayoutEffect(() => {
    if (!scroller || lastZoom.current === zoom) return;
    const ratio = zoom / lastZoom.current;
    lastZoom.current = zoom;
    const at = anchor.current ?? { x: scroller.clientWidth / 2, y: scroller.clientHeight / 2 };
    scroller.scrollLeft = (scroller.scrollLeft + at.x) * ratio - at.x;
    scroller.scrollTop = (scroller.scrollTop + at.y) * ratio - at.y;
  }, [zoom, scroller]);

  // Ctrl/⌘ + wheel (a trackpad pinch) and a two-finger pinch zoom the pages, not the whole app.
  useEffect(() => {
    if (!scroller) return;
    const zoomTo = (next: number, clientX: number, clientY: number) => {
      const box = scroller.getBoundingClientRect();
      anchor.current = { x: clientX - box.left, y: clientY - box.top };
      live.current.onZoom(clamp(next, MIN_ZOOM, MAX_ZOOM));
    };
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      zoomTo(live.current.zoom * Math.exp(-e.deltaY * 0.01), e.clientX, e.clientY);
    };
    const isPencil = (t: Touch) => (t as Touch & { touchType?: string }).touchType === 'stylus';
    let pinch: { distance: number; zoom: number } | null = null;
    const spread = (e: TouchEvent) => Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
    const onTouchStart = (e: TouchEvent) => {
      // The pencil writes: it must never scroll the page while a tool is chosen.
      if (live.current.tool !== 'hand' && Array.from(e.changedTouches).some(isPencil)) e.preventDefault();
      if (e.touches.length === 2 && !Array.from(e.touches).some(isPencil)) pinch = { distance: spread(e), zoom: live.current.zoom };
    };
    const onTouchMove = (e: TouchEvent) => {
      if (live.current.tool !== 'hand' && Array.from(e.changedTouches).some(isPencil)) e.preventDefault();
      if (pinch && e.touches.length === 2) {
        e.preventDefault();
        const next = pinch.zoom * (spread(e) / Math.max(1, pinch.distance));
        zoomTo(next, (e.touches[0].clientX + e.touches[1].clientX) / 2, (e.touches[0].clientY + e.touches[1].clientY) / 2);
      }
    };
    const onTouchEnd = (e: TouchEvent) => {
      if (e.touches.length < 2) pinch = null;
    };
    scroller.addEventListener('wheel', onWheel, { passive: false });
    scroller.addEventListener('touchstart', onTouchStart, { passive: false });
    scroller.addEventListener('touchmove', onTouchMove, { passive: false });
    scroller.addEventListener('touchend', onTouchEnd);
    scroller.addEventListener('touchcancel', onTouchEnd);
    return () => {
      scroller.removeEventListener('wheel', onWheel);
      scroller.removeEventListener('touchstart', onTouchStart);
      scroller.removeEventListener('touchmove', onTouchMove);
      scroller.removeEventListener('touchend', onTouchEnd);
      scroller.removeEventListener('touchcancel', onTouchEnd);
    };
  }, [scroller]);

  // Which page is in front of the reader.
  const reported = useRef(0);
  const onScroll = useCallback(() => {
    if (!scroller) return;
    const line = scroller.scrollTop + scroller.clientHeight * 0.35;
    let current = 1;
    pageEls.current.forEach((el, i) => {
      if (el && el.offsetTop <= line) current = i + 1;
    });
    if (current !== reported.current) {
      reported.current = current;
      onPageChange(current);
    }
  }, [scroller, onPageChange]);

  useEffect(() => {
    if (!jump || !scroller) return;
    const el = pageEls.current[jump.page - 1];
    if (!el) return;
    anchor.current = null;
    scroller.scrollTo({ top: Math.max(0, el.offsetTop + (jump.y ?? 0) * el.offsetHeight - (jump.y === undefined ? 8 : scroller.clientHeight * 0.3)), behavior: 'smooth' });
  }, [jump, scroller]);

  const byPage = useMemo(() => {
    const map = new Map<number, Annotation[]>();
    for (const m of marks) {
      const list = map.get(m.page);
      if (list) list.push(m);
      else map.set(m.page, [m]);
    }
    return map;
  }, [marks]);

  const widest = Math.max(1, ...pages.map((p) => p.w));
  const base = clamp(avail - 24, 240, 980);
  const none = useRef<Annotation[]>([]).current;

  return (
    <div
      ref={setScroller}
      onScroll={onScroll}
      className="reader-pages h-full min-h-0 overflow-auto bg-surface-alt"
      style={{ WebkitOverflowScrolling: 'touch', overscrollBehavior: 'contain' }}
    >
      <div className="mx-auto flex w-max min-w-full flex-col items-center gap-3 px-3 py-3">
        {avail > 0 &&
          pages.map((size, i) => (
            <PageView
              key={i}
              {...props}
              index={i}
              size={size}
              width={Math.round(base * zoom * (size.w / widest))}
              drawWidth={Math.round(base * settledZoom * (size.w / widest))}
              marks={byPage.get(i + 1) ?? none}
              selection={props.selection?.page === i + 1 ? props.selection : null}
              root={scroller}
              holder={(el) => {
                pageEls.current[i] = el;
              }}
              doc={doc}
            />
          ))}
      </div>
    </div>
  );
}

interface PageProps extends Omit<Props, 'pages' | 'zoom' | 'onZoom' | 'jump' | 'onPageChange'> {
  index: number;
  size: { w: number; h: number };
  width: number;
  drawWidth: number;
  root: HTMLDivElement | null;
  holder: (el: HTMLDivElement | null) => void;
}

type Gesture =
  | { kind: 'ink'; pointer: number; pts: number[] }
  | { kind: 'erase'; pointer: number; gone: Set<string> }
  | { kind: 'text'; pointer: number; start: number; last: number };

const CURSOR: Record<Tool, string> = { hand: 'default', select: 'text', highlight: 'text', pen: 'crosshair', eraser: 'cell', note: 'copy' };

function sameList<T>(a: T[], b: T[]): boolean {
  return a === b || (a.length === b.length && a.every((v, i) => v === b[i]));
}

const PageView = memo(
  function PageView({
    doc, index, size, width, drawWidth, hasText, marks, tool, highlightColor, pen, touchDraws, onPencil, loadWords, selection, onSelect,
    onCreate, onErase, onPick, flashId, root, holder,
  }: PageProps) {
    const page = index + 1;
    const aspect = size.h / size.w;
    const vh = VW * aspect;
    const box = useRef<HTMLDivElement | null>(null);
    const canvas = useRef<HTMLCanvasElement>(null);
    const livePath = useRef<SVGPathElement>(null);
    const [near, setNear] = useState(false);
    const [words, setWords] = useState<PageWord[] | null>(null);
    const [liveRects, setLiveRects] = useState<number[][] | null>(null);
    const [gone, setGone] = useState<Set<string>>(() => new Set());
    const gesture = useRef<Gesture | null>(null);
    const down = useRef({ x: 0, y: 0, moved: false });

    useEffect(() => {
      const el = box.current;
      if (!el || !root) return;
      const observer = new IntersectionObserver((entries) => setNear(entries[entries.length - 1].isIntersecting), { root, rootMargin: '900px 0px' });
      observer.observe(el);
      return () => observer.disconnect();
    }, [root]);

    useEffect(() => {
      const target = canvas.current;
      if (!near) {
        if (target) target.width = target.height = 0; // gives the memory back
        return;
      }
      let cancelled = false;
      let task: { cancel: () => void; promise: Promise<unknown> } | null = null;
      void (async () => {
        try {
          const pdfPage = await doc.getPage(page);
          if (cancelled) return;
          let scale = (drawWidth * Math.min(window.devicePixelRatio || 1, 3)) / size.w;
          const pixels = size.w * size.h * scale * scale;
          if (pixels > MAX_CANVAS_PIXELS) scale *= Math.sqrt(MAX_CANVAS_PIXELS / pixels);
          const viewport = pdfPage.getViewport({ scale });
          const draft = document.createElement('canvas');
          draft.width = Math.floor(viewport.width);
          draft.height = Math.floor(viewport.height);
          task = pdfPage.render({ canvasContext: draft.getContext('2d', { alpha: false })!, viewport });
          await task.promise;
          if (cancelled || !canvas.current) return;
          canvas.current.width = draft.width;
          canvas.current.height = draft.height;
          canvas.current.getContext('2d')!.drawImage(draft, 0, 0);
          draft.width = draft.height = 0;
        } catch (err) {
          if ((err as Error)?.name !== 'RenderingCancelledException' && !cancelled) console.warn('Could not draw page', page, err);
        }
      })();
      return () => {
        cancelled = true;
        task?.cancel();
      };
    }, [near, doc, page, drawWidth, size.w, size.h]);

    useEffect(() => {
      if (!near || !hasText || words) return;
      let cancelled = false;
      loadWords(page).then(
        (loaded) => !cancelled && setWords(loaded),
        () => undefined,
      );
      return () => {
        cancelled = true;
      };
    }, [near, hasText, words, loadWords, page]);

    // Strokes the eraser passed over disappear at once; forget them when the list catches up.
    useEffect(() => setGone((prev) => (prev.size ? new Set() : prev)), [marks]);

    const at = (e: { clientX: number; clientY: number }): [number, number] => {
      const r = box.current!.getBoundingClientRect();
      return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
    };

    const uses = (e: ReactPointerEvent): boolean => {
      if (e.pointerType === 'pen') {
        onPencil();
        return tool !== 'hand';
      }
      if (e.pointerType === 'touch') return tool !== 'hand' && touchDraws;
      return tool !== 'hand' && e.button === 0;
    };

    const eraseAt = (g: Extract<Gesture, { kind: 'erase' }>, x: number, y: number) => {
      let changed = false;
      for (const m of marks) {
        if (m.kind !== 'ink' || m.source !== 'user' || g.gone.has(m.id)) continue;
        if (markAt([m], x, y, aspect)) {
          g.gone.add(m.id);
          changed = true;
        }
      }
      if (changed) setGone(new Set(g.gone));
    };

    const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
      down.current = { x: e.clientX, y: e.clientY, moved: false };
      if (!uses(e) || tool === 'note' || gesture.current) return;
      const [x, y] = at(e);
      if (tool === 'pen') gesture.current = { kind: 'ink', pointer: e.pointerId, pts: [x, y] };
      else if (tool === 'eraser') {
        gesture.current = { kind: 'erase', pointer: e.pointerId, gone: new Set() };
        eraseAt(gesture.current, x, y);
      } else {
        if (!words?.length) return;
        const i = wordAt(words, x, y);
        if (i < 0) return;
        gesture.current = { kind: 'text', pointer: e.pointerId, start: i, last: i };
        onSelect(null);
      }
      e.preventDefault();
      try {
        e.currentTarget.setPointerCapture(e.pointerId);
      } catch {
        /* the pointer is already gone: the stroke simply ends where it left the page */
      }
      if (tool === 'pen') livePath.current?.setAttribute('d', strokePath([x, y], vh));
    };

    const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
      if (!down.current.moved && Math.hypot(e.clientX - down.current.x, e.clientY - down.current.y) > 5) down.current.moved = true;
      const g = gesture.current;
      if (!g || g.pointer !== e.pointerId) return;
      const native = e.nativeEvent;
      const samples = native.getCoalescedEvents?.() ?? [];
      for (const s of samples.length ? samples : [native]) {
        const [x, y] = at(s);
        if (g.kind === 'ink') g.pts.push(x, y);
        else if (g.kind === 'erase') eraseAt(g, x, y);
        else if (words) {
          const i = wordAt(words, x, y);
          if (i >= 0 && i !== g.last) {
            g.last = i;
            setLiveRects(rectsOf(words, g.start, i));
          }
        }
      }
      if (g.kind === 'ink') livePath.current?.setAttribute('d', strokePath(g.pts, vh));
    };

    const finish = (e: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) => {
      const g = gesture.current;
      if (!g || g.pointer !== e.pointerId) return;
      gesture.current = null;
      if (g.kind === 'ink') {
        if (!cancelled) {
          onCreate({
            id: newId(), page, kind: 'ink', source: 'user', step: 0, label: '', color: pen.color, quote: '', note: '',
            data: { pts: simplify(g.pts, aspect), w: pen.marker ? MARKER_WIDTH : pen.width, tool: pen.marker ? 'marker' : 'pen' },
          });
        }
        livePath.current?.setAttribute('d', '');
      } else if (g.kind === 'erase') {
        if (g.gone.size) onErase([...g.gone]);
      } else {
        setLiveRects(null);
        if (cancelled || !words || (g.start === g.last && !down.current.moved)) return;
        const rects = rectsOf(words, g.start, g.last);
        const quote = textOf(words, g.start, g.last);
        if (tool === 'highlight') {
          onCreate({ id: newId(), page, kind: 'highlight', source: 'user', step: 0, label: '', color: highlightColor, quote, note: '', data: { rects } });
        } else onSelect({ page, rects, quote, x: e.clientX, y: e.clientY });
      }
    };

    const onClick = (e: React.MouseEvent<HTMLDivElement>) => {
      if (down.current.moved || tool === 'pen' || tool === 'eraser') return;
      const [x, y] = at(e);
      const hit = markAt(marks.filter((m) => !gone.has(m.id)), x, y, aspect);
      if (hit) onPick(hit, e.clientX, e.clientY);
      else if (tool === 'note') {
        const note: Annotation = { id: newId(), page, kind: 'note', source: 'user', step: 0, label: '', color: highlightColor, quote: '', note: '', data: { x, y } };
        onCreate(note);
        onPick(note, e.clientX, e.clientY);
      } else {
        onPick(null, e.clientX, e.clientY);
        if (selection) onSelect(null);
      }
    };

    const shown = gone.size ? marks.filter((m) => !gone.has(m.id)) : marks;
    const fingerUsesTool = tool !== 'hand' && touchDraws;

    return (
      <div
        ref={(el) => {
          box.current = el;
          holder(el);
        }}
        data-page={page}
        className="relative shrink-0 select-none bg-white shadow-md"
        style={{ width, height: Math.round(width * aspect), touchAction: fingerUsesTool ? 'none' : 'pan-x pan-y', cursor: CURSOR[tool], WebkitTouchCallout: 'none' }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={(e) => finish(e, false)}
        onPointerCancel={(e) => finish(e, true)}
        onClick={onClick}
        onContextMenu={(e) => e.preventDefault()}
      >
        {/* The page number waits underneath; the drawn page covers it. */}
        <div className="absolute inset-0 flex items-center justify-center text-sm text-neutral-400">Page {page}</div>
        <canvas ref={canvas} className="absolute inset-0 h-full w-full" aria-label={`Page ${page}`} />
        <svg viewBox={`0 0 ${VW} ${vh}`} preserveAspectRatio="none" className="pointer-events-none absolute inset-0 h-full w-full" aria-hidden="true">
          <g style={{ mixBlendMode: 'multiply' }}>
            {shown.map((m) =>
              m.kind === 'highlight' ? (
                <g key={m.id} fill={m.color} fillOpacity={0.4}>
                  {(m.data.rects ?? []).map((r, i) => (
                    <rect key={i} x={r[0] * VW - 1} y={r[1] * vh - 1.5} width={r[2] * VW + 2} height={r[3] * vh + 3} rx={2} />
                  ))}
                </g>
              ) : m.kind === 'ink' && m.data.tool === 'marker' ? (
                <path key={m.id} d={strokePath(m.data.pts ?? [], vh)} fill="none" stroke={m.color} strokeOpacity={0.4} strokeWidth={(m.data.w ?? MARKER_WIDTH) * VW} strokeLinecap="round" strokeLinejoin="round" />
              ) : null,
            )}
            {(liveRects ?? selection?.rects)?.map((r, i) => (
              <rect key={`s${i}`} x={r[0] * VW - 1} y={r[1] * vh - 1.5} width={r[2] * VW + 2} height={r[3] * vh + 3} fill={tool === 'highlight' ? highlightColor : '#4C8DF6'} fillOpacity={0.35} />
            ))}
          </g>
          {shown.map((m) => {
            if (m.kind === 'highlight' && m.source === 'guide' && m.data.rects?.length) {
              // A bar in the margin says this mark is the guide's, and which pass it belongs to.
              const rects = m.data.rects;
              const left = Math.min(...rects.map((r) => r[0])) * VW - 7;
              const top = rects[0][1] * vh - 1.5;
              const bottom = (rects[rects.length - 1][1] + rects[rects.length - 1][3]) * vh + 1.5;
              return <rect key={m.id} x={left} y={top} width={3} height={Math.max(4, bottom - top)} rx={1.5} fill={m.color} />;
            }
            if (m.kind === 'ink' && m.data.tool !== 'marker') {
              return <path key={m.id} d={strokePath(m.data.pts ?? [], vh)} fill="none" stroke={m.color} strokeWidth={(m.data.w ?? 0.003) * VW} strokeLinecap="round" strokeLinejoin="round" />;
            }
            if (m.kind === 'note') {
              return (
                <g key={m.id} transform={`translate(${(m.data.x ?? 0) * VW} ${(m.data.y ?? 0) * vh})`}>
                  <path d="M-13 -13h26v19h-13l-7 7v-7h-6z" fill={m.color} stroke="rgba(0,0,0,0.35)" strokeWidth={1} strokeLinejoin="round" />
                  <path d="M-7 -7h14M-7 -1h9" stroke="rgba(0,0,0,0.55)" strokeWidth={1.6} strokeLinecap="round" />
                </g>
              );
            }
            return null;
          })}
          {shown.map((m) => {
            if (m.id !== flashId) return null;
            const rects = m.kind === 'highlight' ? (m.data.rects ?? []) : m.kind === 'note' ? [[(m.data.x ?? 0) - 0.02, (m.data.y ?? 0) - 0.02 / aspect, 0.04, 0.04 / aspect]] : [];
            if (!rects.length) return null;
            const x0 = Math.min(...rects.map((r) => r[0])) * VW - 6;
            const y0 = Math.min(...rects.map((r) => r[1])) * vh - 6;
            const x1 = Math.max(...rects.map((r) => r[0] + r[2])) * VW + 6;
            const y1 = Math.max(...rects.map((r) => r[1] + r[3])) * vh + 6;
            return <rect key={`f${m.id}`} className="reader-flash" x={x0} y={y0} width={x1 - x0} height={y1 - y0} rx={5} fill="none" stroke={m.color} strokeWidth={3} />;
          })}
          <path ref={livePath} fill="none" stroke={pen.color} strokeOpacity={pen.marker ? 0.4 : 1} strokeWidth={(pen.marker ? MARKER_WIDTH : pen.width) * VW} strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </div>
    );
  },
  (a, b) =>
    a.doc === b.doc && a.width === b.width && a.drawWidth === b.drawWidth && a.tool === b.tool && a.highlightColor === b.highlightColor &&
    a.pen === b.pen && a.touchDraws === b.touchDraws && a.selection === b.selection && a.flashId === b.flashId && a.root === b.root &&
    a.hasText === b.hasText && a.loadWords === b.loadWords && a.onCreate === b.onCreate && a.onErase === b.onErase && a.onPick === b.onPick &&
    a.onSelect === b.onSelect && a.onPencil === b.onPencil && sameList(a.marks, b.marks),
);
