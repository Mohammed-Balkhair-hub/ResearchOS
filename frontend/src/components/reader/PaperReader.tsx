/**
 * The reading room: a paper's PDF with the three-pass guide's marks and the reader's own on it,
 * tools to highlight, write and annotate, and a tutor, the guide and the notes beside the page.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ArrowLeft, Check, Copy, Download, Ellipsis, Eraser, FileUp, GraduationCap, Hand, Highlighter, ListChecks, MessageCircleQuestion,
  NotebookPen, PenLine, Pointer, Redo2, Sparkles, StickyNote, TextCursor, Trash2, Undo2, ZoomIn, ZoomOut,
} from 'lucide-react';
import { api, type Annotation, type ChatMessage, type PageWord, type ReaderView, type ReadingRecord } from '../../api/client';
import { copyText, errorMessage, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { EmptyState, ErrorState, LoadingState, MenuItem, Popover, Spinner, useMediaQuery } from '../../lib/ui';
import NoteEditor from '../study/NoteEditor';
import GuidePanel from './GuidePanel';
import PdfPages, { MAX_ZOOM, MIN_ZOOM, openPdf, type PenStyle } from './PdfPages';
import ReaderChat, { type AskRequest, type Passage } from './ReaderChat';
import { PEN_WIDTHS, clamp, colorName, newId, type TextSelection, type Tool } from './model';

type Panel = 'guide' | 'chat' | 'notes';
type PdfDocument = Awaited<ReturnType<typeof openPdf>>;
interface Step {
  undo: () => void;
  redo: () => void;
}

const LS_ZOOM = 'ros.reader.zoom';
const LS_PENCIL = 'ros.reader.pencil';
const TOOLS: { id: Tool; label: string; key: string; icon: ReactNode; needsText?: boolean }[] = [
  { id: 'hand', label: 'Move and tap marks', key: 'V', icon: <Hand size={18} aria-hidden="true" /> },
  { id: 'select', label: 'Select text to ask about, copy or highlight', key: 'S', icon: <TextCursor size={18} aria-hidden="true" />, needsText: true },
  { id: 'highlight', label: 'Highlight text', key: 'H', icon: <Highlighter size={18} aria-hidden="true" />, needsText: true },
  { id: 'pen', label: 'Write and draw', key: 'P', icon: <PenLine size={18} aria-hidden="true" /> },
  { id: 'eraser', label: 'Erase pen strokes', key: 'E', icon: <Eraser size={18} aria-hidden="true" /> },
  { id: 'note', label: 'Put a note on the page', key: 'N', icon: <StickyNote size={18} aria-hidden="true" /> },
];

function readLS(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
function writeLS(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* private mode */
  }
}

export default function PaperReader({ paperId, studyId, onClose }: { paperId: string; studyId: string | null; onClose: () => void }) {
  const { currentId: wid, reportError, toast, settings } = useApp();
  const wide = useMediaQuery('(min-width: 900px)');
  const [view, setView] = useState<ReaderView | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [doc, setDoc] = useState<PdfDocument | null>(null);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const [fetching, setFetching] = useState(false);
  const [marks, setMarks] = useState<Annotation[]>([]);
  const [reading, setReading] = useState<ReadingRecord>({ status: 'todo', note: '', step: 0 });

  const [tool, setTool] = useState<Tool>(() => (window.matchMedia?.('(pointer: coarse)').matches ? 'hand' : 'select'));
  const [highlightColor, setHighlightColor] = useState('');
  const [inkColor, setInkColor] = useState('');
  const [inkWidth, setInkWidth] = useState(1);
  const [marker, setMarker] = useState(false);
  const [pencilSeen, setPencilSeen] = useState(() => readLS(LS_PENCIL) === '1');
  const [fingerDraws, setFingerDraws] = useState(false);
  const [zoom, setZoomState] = useState(() => clamp(Number(readLS(LS_ZOOM)) || 1, MIN_ZOOM, MAX_ZOOM));
  const [page, setPage] = useState(1);
  const [jump, setJump] = useState<{ page: number; y?: number; nonce: number } | null>(null);
  const [flashId, setFlashId] = useState<string | null>(null);
  const [selection, setSelection] = useState<TextSelection | null>(null);
  const [picked, setPicked] = useState<{ id: string; x: number; y: number } | null>(null);
  const [pass, setPass] = useState(1);
  const [showAll, setShowAll] = useState(false);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [attached, setAttached] = useState<Passage | null>(null);
  const [request, setRequest] = useState<AskRequest | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuBtn = useRef<HTMLButtonElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [, bump] = useState(0);
  const history = useRef<{ done: Step[]; undone: Step[] }>({ done: [], undone: [] });
  const marksRef = useRef(marks);
  marksRef.current = marks;
  const llmReady = settings?.meta.llm_ready ?? true;

  // The side panel opens by itself where there is room for it.
  useEffect(() => setPanel((p) => p ?? (wide ? 'guide' : null)), [wide]);

  const accept = useCallback((next: ReaderView) => {
    setView(next);
    setMarks(next.annotations);
    setReading(next.reading);
    setHighlightColor((c) => c || next.user_colors[0]);
    setInkColor((c) => c || next.ink_colors[0]);
  }, []);

  const load = useCallback(async () => {
    if (!wid) return;
    try {
      const next = await api.getReader(wid, paperId, studyId);
      accept(next);
      setPass(clamp(next.reading.step + 1, 1, 3));
      setLoadError(null);
    } catch (err) {
      setLoadError(errorMessage(err));
    }
  }, [wid, paperId, studyId, accept]);

  useEffect(() => {
    void load();
  }, [load]);

  // The PDF itself.
  const hasPdf = view?.has_pdf ?? false;
  useEffect(() => {
    if (!wid || !hasPdf) return;
    const controller = new AbortController();
    let opened: PdfDocument | null = null;
    let cancelled = false;
    setPdfError(null);
    api
      .getPdf(wid, paperId, controller.signal)
      .then(openPdf)
      .then((d) => {
        opened = d;
        if (cancelled) void d.destroy();
        else setDoc(d);
      })
      .catch((err) => {
        if (!cancelled && (err as Error).name !== 'AbortError') setPdfError(errorMessage(err, 'This PDF could not be opened.'));
      });
    return () => {
      cancelled = true;
      controller.abort();
      setDoc(null);
      void opened?.destroy();
    };
  }, [wid, paperId, hasPdf]);

  // What was annotated in Zotero since last time. The paper is readable meanwhile; a failure here is
  // not worth interrupting the reader for, and the last marks brought from Zotero stay on the page.
  const zoteroConnected = settings?.meta.zotero_connected ?? false;
  useEffect(() => {
    if (!wid || !zoteroConnected || !hasPdf) return;
    let cancelled = false;
    api
      .pullZotero(wid, paperId)
      .then((res) => {
        if (!cancelled && res.linked) setMarks((prev) => [...prev.filter((m) => m.source !== 'zotero'), ...res.annotations]);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [wid, paperId, zoteroConnected, hasPdf]);

  // While the guide is being written, look for it. The reader's own marks are left as they are on screen.
  const guideRunning = view?.guide_state.running ?? false;
  useEffect(() => {
    if (!wid || !guideRunning) return;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.getReader(wid, paperId, studyId);
        setView(next);
        if (!next.guide_state.running) {
          setMarks((prev) => [...prev.filter((m) => m.source !== 'guide'), ...next.annotations.filter((m) => m.source === 'guide')]);
          if (next.guide && !next.guide_state.error) {
            setPass(1);
            setShowAll(false);
            toast('success', `Marked ${next.guide.placed} passages for three passes.`);
          }
        }
      } catch {
        /* the next tick tries again */
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [wid, paperId, studyId, guideRunning, toast]);

  const failed = useCallback(
    (err: unknown) => {
      reportError(err);
      void load();
    },
    [reportError, load],
  );

  // ── marks ──────────────────────────────────────────────────────────────

  const record = (step: Step) => {
    history.current.done.push(step);
    history.current.undone = [];
    bump((n) => n + 1);
  };

  const addMarks = useCallback(
    (items: Annotation[]) => {
      if (!wid || !items.length) return;
      setMarks((prev) => [...prev.filter((m) => !items.some((i) => i.id === m.id)), ...items]);
      api.addAnnotations(wid, paperId, items).catch(failed);
    },
    [wid, paperId, failed],
  );

  const dropMarks = useCallback(
    (ids: string[]) => {
      if (!wid || !ids.length) return;
      setMarks((prev) => prev.filter((m) => !ids.includes(m.id)));
      setPicked((p) => (p && ids.includes(p.id) ? null : p));
      api.deleteAnnotations(wid, paperId, ids).catch(failed);
    },
    [wid, paperId, failed],
  );

  const create = useCallback(
    (mark: Annotation) => {
      addMarks([mark]);
      if (mark.kind !== 'note') record({ undo: () => dropMarks([mark.id]), redo: () => addMarks([mark]) });
    },
    [addMarks, dropMarks],
  );

  const remove = useCallback(
    (ids: string[]) => {
      const gone = marksRef.current.filter((m) => ids.includes(m.id));
      dropMarks(ids);
      // What the guide placed comes back with "Mark again", not with undo: its marks are not the reader's.
      if (gone.length && gone.every((m) => m.source === 'user')) record({ undo: () => addMarks(gone), redo: () => dropMarks(ids) });
    },
    [addMarks, dropMarks],
  );

  const change = useCallback(
    (id: string, changes: { color?: string; note?: string }) => {
      if (!wid) return;
      setMarks((prev) => prev.map((m) => (m.id === id ? { ...m, ...changes } : m)));
      api.patchAnnotation(wid, paperId, id, changes).catch(failed);
    },
    [wid, paperId, failed],
  );

  const undo = useCallback(() => {
    const step = history.current.done.pop();
    if (!step) return;
    step.undo();
    history.current.undone.push(step);
    bump((n) => n + 1);
  }, []);
  const redo = useCallback(() => {
    const step = history.current.undone.pop();
    if (!step) return;
    step.redo();
    history.current.done.push(step);
    bump((n) => n + 1);
  }, []);

  // ── page, zoom, tools ──────────────────────────────────────────────────

  const setZoom = useCallback((next: number) => {
    const z = clamp(Math.round(next * 100) / 100, MIN_ZOOM, MAX_ZOOM);
    setZoomState(z);
    writeLS(LS_ZOOM, String(z));
  }, []);

  const goTo = useCallback(
    (target: number, y?: number) => {
      const count = view?.pages.length ?? 1;
      setJump({ page: clamp(Math.round(target) || 1, 1, count), y, nonce: Date.now() });
    },
    [view?.pages.length],
  );

  const showMark = useCallback(
    (mark: Annotation) => {
      if (mark.source === 'guide' && mark.step) setPass(mark.step);
      const top = mark.kind === 'highlight' ? mark.data.rects?.[0]?.[1] : mark.data.y;
      goTo(mark.page, top ?? 0);
      setFlashId(mark.id);
      window.setTimeout(() => setFlashId((id) => (id === mark.id ? null : id)), 1900);
      if (!wide) setPanel(null);
    },
    [goTo, wide],
  );

  const onPencil = useCallback(() => {
    setPencilSeen((seen) => {
      if (!seen) writeLS(LS_PENCIL, '1');
      return true;
    });
  }, []);

  const words = useRef(new Map<number, Promise<PageWord[]>>());
  useEffect(() => words.current.clear(), [paperId]);
  const loadWords = useCallback(
    (n: number) => {
      const cached = words.current.get(n);
      if (cached) return cached;
      const loading = wid ? api.getPageWords(wid, paperId, n) : Promise.resolve([]);
      words.current.set(n, loading);
      loading.catch(() => words.current.delete(n));
      return loading;
    },
    [wid, paperId],
  );

  const onPick = useCallback((mark: Annotation | null, x: number, y: number) => setPicked(mark ? { id: mark.id, x, y } : null), []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement | null)?.closest('input, textarea, select, [contenteditable="true"]');
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z' && !typing) {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }
      if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'Escape') {
        setSelection(null);
        setPicked(null);
        return;
      }
      const match = TOOLS.find((t) => t.key.toLowerCase() === e.key.toLowerCase());
      if (match && (!match.needsText || view?.has_text)) setTool(match.id);
      else if (e.key === '+' || e.key === '=') setZoom(zoom * 1.15);
      else if (e.key === '-') setZoom(zoom / 1.15);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [undo, redo, zoom, setZoom, view?.has_text]);

  // ── asking, the guide, the record ──────────────────────────────────────

  const attach = useCallback((passage: Passage) => {
    setAttached(passage);
    setPanel('chat');
    setSelection(null);
    setPicked(null);
  }, []);

  const startGuide = useCallback(async () => {
    if (!wid) return;
    try {
      const state = await api.startGuide(wid, paperId, studyId);
      setView((v) => (v ? { ...v, guide_state: { ...state, error: null } } : v));
    } catch (err) {
      reportError(err);
    }
  }, [wid, paperId, studyId, reportError]);

  const removeGuide = useCallback(async () => {
    if (!wid) return;
    try {
      const next = await api.removeGuide(wid, paperId, studyId);
      setView(next);
      setMarks((prev) => prev.filter((m) => m.source !== 'guide'));
    } catch (err) {
      reportError(err);
    }
  }, [wid, paperId, studyId, reportError]);

  const saveReading = useCallback(
    async (changes: Partial<ReadingRecord>) => {
      if (!wid) return;
      setReading((r) => ({ ...r, ...changes }));
      try {
        setReading(await api.patchReading(wid, paperId, changes));
      } catch (err) {
        failed(err);
        throw err;
      }
    },
    [wid, paperId, failed],
  );

  const finishPass = useCallback(
    (step: number) => {
      if (reading.step >= step) return;
      void saveReading({ step, status: step === 3 ? 'done' : reading.status === 'done' ? 'done' : 'reading' }).catch(() => undefined);
      if (step < 3) setPass(step + 1);
      else toast('success', 'All three passes done. The paper is marked as read.');
    },
    [reading.step, reading.status, saveReading, toast],
  );

  const appendNote = useCallback(
    async (block: string) => {
      const current = reading.note.trimEnd();
      await saveReading({ note: current ? `${current}\n\n${block}` : block });
    },
    [reading.note, saveReading],
  );

  const getPdf = async () => {
    if (!wid) return;
    setFetching(true);
    try {
      accept(await api.fetchPdf(wid, paperId, studyId));
    } catch (err) {
      reportError(err);
    } finally {
      setFetching(false);
    }
  };

  const attachPdf = async (file: File | undefined) => {
    if (!wid || !file) return;
    setFetching(true);
    try {
      await api.uploadPdf(wid, paperId, file);
    } catch (err) {
      reportError(err); // a scan is refused for its text, but the file is kept and can be read
    } finally {
      setFetching(false);
      void load();
    }
  };

  const shown = useMemo(() => marks.filter((m) => m.source !== 'guide' || showAll || m.step === pass), [marks, showAll, pass]);
  const pen = useMemo<PenStyle>(() => ({ color: inkColor, width: PEN_WIDTHS[inkWidth], marker }), [inkColor, inkWidth, marker]);
  const pickedMark = picked ? (marks.find((m) => m.id === picked.id) ?? null) : null;

  if (loadError && !view) {
    return (
      <Shell onClose={onClose} title="Paper">
        <ErrorState title="Could not open this paper" message={loadError} onRetry={() => void load()} />
      </Shell>
    );
  }
  if (!view || !wid) {
    return (
      <Shell onClose={onClose} title="Paper">
        <LoadingState label="Opening the paper…" />
      </Shell>
    );
  }

  const count = view.pages.length;
  const meta = [view.paper.authors_short, view.paper.year, view.paper.venue].filter(Boolean).join(' · ');
  const palette = tool === 'pen' ? view.ink_colors : view.user_colors;
  const activeColor = tool === 'pen' ? inkColor : highlightColor;
  const panelBtn = (id: Panel, label: string, icon: ReactNode) => (
    <button
      type="button"
      className={`btn !px-2.5 ${panel === id ? 'btn-primary' : 'btn-ghost'}`}
      aria-pressed={panel === id}
      onClick={() => setPanel((p) => (p === id ? null : id))}
      title={label}
    >
      {icon}
      <span className={wide ? '' : 'sr-only'}>{label}</span>
    </button>
  );

  return (
    <Shell
      onClose={onClose}
      title={view.paper.title}
      meta={meta}
      actions={
        <>
          {panelBtn('guide', 'Guide', <ListChecks size={17} aria-hidden="true" />)}
          {panelBtn('chat', 'Tutor', <MessageCircleQuestion size={17} aria-hidden="true" />)}
          {panelBtn('notes', 'Notes', <NotebookPen size={17} aria-hidden="true" />)}
          <button ref={menuBtn} type="button" className="icon-btn" aria-label="More" aria-expanded={menuOpen} onClick={() => setMenuOpen((v) => !v)}>
            <Ellipsis size={18} aria-hidden="true" />
          </button>
          <Popover open={menuOpen} onClose={() => setMenuOpen(false)} anchor={menuBtn} align="end" width={270} label="More">
            <div className="py-1">
              <MenuItem
                icon={<Check size={15} aria-hidden="true" />}
                onClick={() => {
                  setMenuOpen(false);
                  void saveReading({ status: reading.status === 'done' ? 'reading' : 'done' }).catch(() => undefined);
                }}
              >
                {reading.status === 'done' ? 'Mark as not finished' : 'Mark as read'}
              </MenuItem>
              <MenuItem icon={<Download size={15} aria-hidden="true" />} href={api.annotatedPdfUrl(wid, paperId)} onClick={() => setMenuOpen(false)} disabled={!hasPdf}>
                Download the PDF with my marks
              </MenuItem>
              <MenuItem
                icon={<FileUp size={15} aria-hidden="true" />}
                onClick={() => {
                  setMenuOpen(false);
                  fileInput.current?.click();
                }}
              >
                {hasPdf ? 'Replace the PDF with a file' : 'Attach a PDF file'}
              </MenuItem>
            </div>
          </Popover>
          <input ref={fileInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => void attachPdf(e.target.files?.[0])} />
        </>
      }
    >
      {hasPdf && (
        <div className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-line bg-surface px-2 py-1" role="toolbar" aria-label="Reading tools">
          {TOOLS.map((t) => {
            const off = t.needsText && !view.has_text;
            return (
              <button
                key={t.id}
                type="button"
                className={`icon-btn !min-h-[40px] !min-w-[40px] ${tool === t.id ? '!bg-brand !text-white dark:!bg-brand-hover' : ''}`}
                aria-pressed={tool === t.id}
                aria-label={t.label}
                title={off ? 'This PDF is a scan: it has no text to select.' : `${t.label} (${t.key})`}
                disabled={off}
                onClick={() => {
                  setTool(t.id);
                  setSelection(null);
                }}
              >
                {t.icon}
              </button>
            );
          })}
          <span className="mx-1 h-6 w-px shrink-0 bg-line" aria-hidden="true" />
          {tool !== 'hand' && tool !== 'eraser' && (
            <span className="flex shrink-0 items-center gap-1" role="group" aria-label="Colour">
              {palette.map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`h-7 w-7 shrink-0 rounded-full border-2 ${activeColor === c ? 'border-ink' : 'border-transparent'}`}
                  style={{ background: c, boxShadow: 'inset 0 0 0 1px rgba(0,0,0,0.15)' }}
                  aria-label={`Colour: ${colorName(c)}`}
                  title={colorName(c)}
                  aria-pressed={activeColor === c}
                  onClick={() => (tool === 'pen' ? setInkColor(c) : setHighlightColor(c))}
                />
              ))}
            </span>
          )}
          {tool === 'pen' && (
            <span className="ml-1 flex shrink-0 items-center gap-0.5" role="group" aria-label="Pen">
              {PEN_WIDTHS.map((_, i) => (
                <button
                  key={i}
                  type="button"
                  className={`icon-btn icon-btn-sm ${!marker && inkWidth === i ? '!bg-surface-alt !text-ink' : ''}`}
                  aria-label={['Fine pen', 'Medium pen', 'Thick pen'][i]}
                  aria-pressed={!marker && inkWidth === i}
                  onClick={() => {
                    setInkWidth(i);
                    setMarker(false);
                  }}
                >
                  <span className="rounded-full bg-current" style={{ width: 4 + i * 4, height: 4 + i * 4 }} aria-hidden="true" />
                </button>
              ))}
              <button
                type="button"
                className={`icon-btn icon-btn-sm ${marker ? '!bg-surface-alt !text-ink' : ''}`}
                aria-label="Freehand marker"
                title="Freehand marker: a wide see-through stroke, for figures and equations"
                aria-pressed={marker}
                onClick={() => setMarker((v) => !v)}
              >
                <span className="h-3 w-5 rounded-sm opacity-50" style={{ background: inkColor }} aria-hidden="true" />
              </button>
            </span>
          )}
          {pencilSeen && tool !== 'hand' && (
            <button
              type="button"
              className={`btn !min-h-[32px] shrink-0 !px-2 text-xs ${fingerDraws ? 'btn-outline' : 'btn-ghost'}`}
              aria-pressed={fingerDraws}
              title="With an Apple Pencil, your finger scrolls and the pencil writes. Turn this on to use the tool with a finger too."
              onClick={() => setFingerDraws((v) => !v)}
            >
              <Pointer size={14} aria-hidden="true" />
              Finger {fingerDraws ? 'draws' : 'scrolls'}
            </button>
          )}
          <span className="ml-auto flex shrink-0 items-center gap-0.5">
            <button type="button" className="icon-btn" aria-label="Undo" title="Undo (⌘Z)" disabled={!history.current.done.length} onClick={undo}>
              <Undo2 size={17} aria-hidden="true" />
            </button>
            <button type="button" className="icon-btn" aria-label="Redo" title="Redo (⇧⌘Z)" disabled={!history.current.undone.length} onClick={redo}>
              <Redo2 size={17} aria-hidden="true" />
            </button>
            <span className="mx-1 h-6 w-px bg-line" aria-hidden="true" />
            <button type="button" className="icon-btn" aria-label="Zoom out" disabled={zoom <= MIN_ZOOM} onClick={() => setZoom(zoom / 1.2)}>
              <ZoomOut size={17} aria-hidden="true" />
            </button>
            <button type="button" className="btn btn-ghost !min-h-[32px] !px-1.5 text-xs tabular-nums" title="Fit the page to the width" onClick={() => setZoom(1)}>
              {Math.round(zoom * 100)}%
            </button>
            <button type="button" className="icon-btn" aria-label="Zoom in" disabled={zoom >= MAX_ZOOM} onClick={() => setZoom(zoom * 1.2)}>
              <ZoomIn size={17} aria-hidden="true" />
            </button>
            <label className="ml-1 flex items-center gap-1 text-xs text-ink-2">
              <span className="sr-only">Page</span>
              <input
                key={page}
                className="field !h-8 !min-h-0 w-12 !px-1 text-center text-xs tabular-nums"
                inputMode="numeric"
                defaultValue={page}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') goTo(Number((e.target as HTMLInputElement).value));
                }}
                onBlur={(e) => Number(e.target.value) !== page && goTo(Number(e.target.value))}
              />
              <span className="whitespace-nowrap">of {count}</span>
            </label>
          </span>
        </div>
      )}

      {hasPdf && (
        <div className="flex shrink-0 items-center gap-1.5 overflow-x-auto border-b border-line bg-surface px-2 py-1 text-xs" aria-label="Reading pass">
          {view.guide ? (
            <>
              <span className="shrink-0 font-semibold text-ink-2">Show</span>
              {view.passes.map((p) => {
                const on = !showAll && pass === p.step;
                return (
                  <button
                    key={p.step}
                    type="button"
                    className={`chip shrink-0 ${on ? 'chip-on' : ''}`}
                    aria-pressed={on}
                    onClick={() => {
                      setPass(p.step);
                      setShowAll(false);
                    }}
                  >
                    <span className="h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} aria-hidden="true" />
                    {p.step} {p.name}
                    {reading.step >= p.step && <Check size={12} aria-label="finished" />}
                  </button>
                );
              })}
              <button type="button" className={`chip shrink-0 ${showAll ? 'chip-on' : ''}`} aria-pressed={showAll} onClick={() => setShowAll((v) => !v)}>
                All passes
              </button>
              <span className="ml-auto hidden shrink-0 text-ink-3 lg:inline">
                {marks.some((m) => m.source === 'zotero') ? 'Other colours are yours, made here or in Zotero.' : 'Blue, purple and orange are yours.'}
              </span>
            </>
          ) : view.guide_state.running ? (
            <span className="flex items-center gap-2 py-1 text-ink-2">
              <Spinner size={14} className="text-accent" />
              Choosing the passages for three passes. About a minute.
            </span>
          ) : (
            <>
              <span className="flex shrink-0 items-center gap-1" aria-hidden="true">
                {view.passes.map((p) => (
                  <span key={p.step} className="h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} />
                ))}
              </span>
              <span className="min-w-0 truncate text-ink-2">Read in three passes: skim, understand, question.</span>
              <button type="button" className="btn btn-outline ml-auto !min-h-[30px] shrink-0 !px-2.5 text-xs" onClick={() => (view.has_text && llmReady ? void startGuide() : setPanel('guide'))}>
                <Sparkles size={14} aria-hidden="true" />
                Mark it for me
              </button>
            </>
          )}
        </div>
      )}

      <div className={`flex min-h-0 flex-1 ${wide ? 'flex-row' : 'flex-col'}`}>
        <div className="relative min-h-0 min-w-0 flex-1">
          {!hasPdf ? (
            <EmptyState
              icon={<FileUp size={24} aria-hidden="true" />}
              title="No PDF for this paper yet"
              action={
                <>
                  {view.paper.can_fetch && (
                    <button type="button" className="btn btn-accent" disabled={fetching} onClick={() => void getPdf()}>
                      {fetching ? <Spinner size={15} /> : <Download size={15} aria-hidden="true" />}
                      Get the PDF
                    </button>
                  )}
                  <button type="button" className="btn btn-outline" disabled={fetching} onClick={() => fileInput.current?.click()}>
                    <FileUp size={15} aria-hidden="true" />
                    Attach a file
                  </button>
                </>
              }
            >
              {view.paper.can_fetch
                ? 'An open copy may be available. If it is behind a paywall, download it with your own access and attach the file.'
                : 'No open copy is known. If you have the file, attach it. The tutor can still answer from the abstract.'}
            </EmptyState>
          ) : pdfError ? (
            <ErrorState title="This PDF could not be opened" message={pdfError} onRetry={() => void load()} />
          ) : !doc ? (
            <LoadingState label="Opening the PDF…" />
          ) : (
            <PdfPages
              doc={doc}
              pages={view.pages}
              hasText={view.has_text}
              zoom={zoom}
              onZoom={setZoom}
              marks={shown}
              tool={tool}
              highlightColor={highlightColor}
              pen={pen}
              touchDraws={!pencilSeen || fingerDraws}
              onPencil={onPencil}
              loadWords={loadWords}
              selection={selection}
              onSelect={setSelection}
              onCreate={create}
              onErase={remove}
              onPick={onPick}
              onPageChange={setPage}
              jump={jump}
              flashId={flashId}
            />
          )}
        </div>

        {panel && (
          <aside
            className={`min-h-0 shrink-0 bg-canvas ${wide ? 'w-[400px] max-w-[42vw] border-l border-line' : 'h-[54%] border-t border-line'}`}
            aria-label={panel === 'guide' ? 'Reading guide' : panel === 'chat' ? 'Tutor' : 'Notes'}
          >
            <div className="h-full" hidden={panel !== 'guide'}>
              <GuidePanel
                view={view}
                marks={marks}
                reading={reading}
                llmReady={llmReady}
                pass={pass}
                onPass={(step) => {
                  setPass(step);
                  setShowAll(false);
                }}
                onStart={() => void startGuide()}
                onRemove={() => void removeGuide()}
                onJump={showMark}
                onFinish={finishPass}
                onQuiz={(step, questions) => {
                  setPanel('chat');
                  setRequest({
                    text: `I have finished pass ${step} of this paper. Check my understanding: ask me these one at a time and tell me what I got wrong.\n${questions.map((q) => `- ${q}`).join('\n')}`,
                    passage: null,
                    nonce: Date.now(),
                  });
                }}
              />
            </div>
            <div className="h-full" hidden={panel !== 'chat'}>
              <ReaderChat
                paperId={paperId}
                studyId={studyId}
                page={page}
                attached={attached}
                onDetach={() => setAttached(null)}
                request={request}
                onPage={(n) => goTo(n)}
                onSaveToNotes={(m: ChatMessage) => appendNote(`**From the tutor**\n\n${m.content.trim()}`)}
              />
            </div>
            <div className="scroll-y h-full space-y-3 p-4" hidden={panel !== 'notes'}>
              <NoteEditor
                id={`reader-note-${paperId}`}
                label="Your notes on this paper"
                value={reading.note}
                onSave={(text) => saveReading({ note: text })}
                placeholder="What it claims, what you take from it, what to check. Markdown works. These notes go with the paper into every study that has it."
                minHeight={220}
              />
              <button
                type="button"
                className="btn btn-outline"
                onClick={async () => {
                  try {
                    const { markdown } = await api.getReaderMarks(wid, paperId);
                    if (!markdown) toast('info', 'You have no highlights or page notes on this paper yet.');
                    else await appendNote(`**My highlights**\n\n${markdown}`);
                  } catch (err) {
                    reportError(err);
                  }
                }}
              >
                <Highlighter size={15} aria-hidden="true" />
                Add my highlights to these notes
              </button>
            </div>
          </aside>
        )}
      </div>

      {selection && (
        <Floating x={selection.x} y={selection.y} onClose={() => setSelection(null)} label="Selected text">
          <div className="flex items-center gap-1 p-1.5">
            <button type="button" className="btn btn-primary !min-h-[36px]" onClick={() => attach({ quote: selection.quote, page: selection.page })}>
              <GraduationCap size={15} aria-hidden="true" />
              Ask
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Copy"
              onClick={() => {
                void copyText(selection.quote);
                setSelection(null);
              }}
            >
              <Copy size={16} aria-hidden="true" />
            </button>
            <span className="mx-0.5 h-6 w-px bg-line" aria-hidden="true" />
            {view.user_colors.map((c) => (
              <button
                key={c}
                type="button"
                className="h-8 w-8 rounded-full"
                style={{ background: c, boxShadow: 'inset 0 0 0 1px rgba(0,0,0,0.15)' }}
                aria-label={`Highlight in ${colorName(c)}`}
                title={`Highlight in ${colorName(c)}`}
                onClick={() => {
                  create({ id: newId(), page: selection.page, kind: 'highlight', source: 'user', step: 0, label: '', color: c, quote: selection.quote, note: '', data: { rects: selection.rects } });
                  setHighlightColor(c);
                  setSelection(null);
                }}
              />
            ))}
          </div>
        </Floating>
      )}

      {picked && pickedMark && (
        <Floating x={picked.x} y={picked.y} onClose={() => setPicked(null)} label="Mark">
          <MarkCard
            key={pickedMark.id}
            mark={pickedMark}
            view={view}
            onChange={(changes) => change(pickedMark.id, changes)}
            onRemove={() => remove([pickedMark.id])}
            onDiscard={() => dropMarks([pickedMark.id])}
            onAsk={() => attach({ quote: pickedMark.quote, page: pickedMark.page })}
            onClose={() => setPicked(null)}
          />
        </Floating>
      )}
    </Shell>
  );
}

function Shell({ title, meta, actions, onClose, children }: { title: string; meta?: string; actions?: ReactNode; onClose: () => void; children: ReactNode }) {
  return (
    <div className="fixed inset-0 z-[45] flex flex-col bg-canvas" style={{ paddingTop: 'var(--sat)', paddingBottom: 'var(--sab)' }} role="dialog" aria-label={`Reading: ${title}`}>
      <header className="flex shrink-0 items-center gap-1.5 border-b border-line bg-surface px-2 py-1.5">
        <button type="button" className="btn btn-ghost !px-2" onClick={onClose}>
          <ArrowLeft size={17} aria-hidden="true" />
          <span className="hidden sm:inline">Back</span>
        </button>
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[14px] font-semibold leading-tight text-ink">{title}</h2>
          {meta && <p className="truncate text-xs text-ink-2">{meta}</p>}
        </div>
        {actions}
      </header>
      {children}
    </div>
  );
}

/** A small card placed beside a point on screen, kept inside the window. Closes on a tap elsewhere. */
function Floating({ x, y, onClose, label, children }: { x: number; y: number; onClose: () => void; label: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [place, setPlace] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const w = el.offsetWidth;
    const h = el.offsetHeight;
    const top = y + 16 + h > window.innerHeight - 8 ? Math.max(8, y - h - 16) : y + 16;
    setPlace({ left: clamp(x - w / 2, 8, Math.max(8, window.innerWidth - w - 8)), top });
  }, [x, y, children]);

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose();
    };
    // Registered after the tap that opened the card has finished.
    const timer = window.setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('pointerdown', onDown, true);
    };
  }, [onClose]);

  return (
    <div
      ref={ref}
      role="dialog"
      aria-label={label}
      className="fixed z-[55] max-w-[calc(100vw-16px)] rounded-xl border border-line bg-surface shadow-pop"
      style={{ left: place?.left ?? 0, top: place?.top ?? 0, opacity: place ? 1 : 0, pointerEvents: place ? undefined : 'none' }}
    >
      {children}
    </div>
  );
}

/** What a tapped mark says, and what can be done with it. */
function MarkCard({
  mark,
  view,
  onChange,
  onRemove,
  onDiscard,
  onAsk,
  onClose,
}: {
  mark: Annotation;
  view: ReaderView;
  onChange: (changes: { color?: string; note?: string }) => void;
  onRemove: () => void;
  /** Take an empty page note away without it counting as something to undo. */
  onDiscard: () => void;
  onAsk: () => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState(mark.note);
  const latest = useRef({ draft, saved: mark.note, onChange, onDiscard, kind: mark.kind, mine: mark.source === 'user', removed: false });
  latest.current = { ...latest.current, draft, saved: mark.note, onChange, onDiscard, kind: mark.kind, mine: mark.source === 'user' };
  // The note is kept when the card closes, however it closes. A page note left empty is taken away.
  useEffect(
    () => () => {
      const now = latest.current;
      if (now.removed || !now.mine) return; // only a mark made here can be changed here
      if (now.kind === 'note' && !now.draft.trim()) now.onDiscard();
      else if (now.draft !== now.saved) now.onChange({ note: now.draft });
    },
    [],
  );
  const removeIt = () => {
    latest.current.removed = true;
    onRemove();
  };
  // A new page note is for writing in: the cursor goes there, wherever it was.
  const noteBox = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (mark.kind === 'note' && !mark.note) noteBox.current?.focus({ preventScroll: true });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const guide = mark.source === 'guide';
  const fromZotero = mark.source === 'zotero';
  const passInfo = view.passes.find((p) => p.step === mark.step);
  const colors = mark.kind === 'ink' ? view.ink_colors : view.user_colors;

  return (
    <div className="w-[300px] max-w-full space-y-2.5 p-3">
      {guide ? (
        <>
          <div className="flex items-center gap-2 text-xs font-semibold text-ink">
            <span className="h-3 w-3 rounded-sm" style={{ background: mark.color }} aria-hidden="true" />
            Pass {mark.step}
            {passInfo ? `: ${passInfo.name}` : ''} · {view.kind_labels[mark.label] ?? mark.label}
          </div>
          {mark.note && <p className="text-[13px] leading-relaxed text-ink">{mark.note}</p>}
          <p className="text-xs italic leading-snug text-ink-2">“{truncate(mark.quote, 200)}”</p>
        </>
      ) : fromZotero ? (
        <>
          <div className="flex items-center gap-2 text-xs font-semibold text-ink">
            <span className="h-3 w-3 rounded-sm" style={{ background: mark.color }} aria-hidden="true" />
            Made in Zotero
          </div>
          {mark.note && <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink">{mark.note}</p>}
          {mark.quote && <p className="text-xs italic leading-snug text-ink-2">“{truncate(mark.quote, 200)}”</p>}
          <p className="text-xs leading-snug text-ink-3">Change or remove it in Zotero. It follows at the next sync.</p>
        </>
      ) : (
        <>
          <div className="flex items-center gap-1.5">
            {colors.map((c) => (
              <button
                key={c}
                type="button"
                className={`h-7 w-7 rounded-full border-2 ${mark.color === c ? 'border-ink' : 'border-transparent'}`}
                style={{ background: c, boxShadow: 'inset 0 0 0 1px rgba(0,0,0,0.15)' }}
                aria-label={`Colour: ${colorName(c)}`}
                  title={colorName(c)}
                aria-pressed={mark.color === c}
                onClick={() => onChange({ color: c })}
              />
            ))}
          </div>
          {mark.kind === 'highlight' && mark.quote && <p className="text-xs italic leading-snug text-ink-2">“{truncate(mark.quote, 160)}”</p>}
          {mark.kind !== 'ink' && (
            <textarea
              className="field min-h-[76px] w-full resize-y !py-2 text-[13px]"
              placeholder={mark.kind === 'note' ? 'Write your note…' : 'Add a note to this highlight…'}
              value={draft}
              ref={noteBox}
              onChange={(e) => setDraft(e.target.value)}
              aria-label="Note"
            />
          )}
        </>
      )}
      <div className="flex items-center gap-1.5">
        {mark.kind === 'highlight' && mark.quote && (
          <button type="button" className="btn btn-primary !min-h-[34px]" onClick={onAsk}>
            <GraduationCap size={15} aria-hidden="true" />
            Ask about this
          </button>
        )}
        {mark.kind === 'highlight' && mark.quote && (
          <button type="button" className="icon-btn" aria-label="Copy the passage" onClick={() => void copyText(mark.quote)}>
            <Copy size={16} aria-hidden="true" />
          </button>
        )}
        {mark.kind === 'note' && !fromZotero && (
          <button type="button" className="btn btn-outline !min-h-[34px]" onClick={onClose}>
            Done
          </button>
        )}
        {fromZotero ? (
          <button type="button" className="btn btn-outline ml-auto !min-h-[34px]" onClick={onClose}>
            Close
          </button>
        ) : (
          <button type="button" className="btn btn-ghost ml-auto !min-h-[34px] !px-2 text-xs" onClick={removeIt}>
            <Trash2 size={14} aria-hidden="true" />
            {guide ? 'Dismiss' : 'Delete'}
          </button>
        )}
      </div>
    </div>
  );
}
