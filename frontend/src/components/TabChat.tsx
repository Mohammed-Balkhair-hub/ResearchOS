import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { ArrowUp, BookMarked, Check, ChevronDown, Layers, MessagesSquare, Search, Square, Trash2, X } from 'lucide-react';
import { api, streamChat, type ChatMessage, type ChatScope, type ChatSource } from '../api/client';
import { clusterColor } from '../theme/tokens';
import { errorMessage, truncate } from '../lib/format';
import { Markdown } from '../lib/Markdown';
import { useApp } from '../lib/store';
import { EmptyState, ErrorState, InlineError, LoadingState, Popover, Spinner } from '../lib/ui';

const STARTERS = [
  'What are the main approaches in this literature, and how do they differ?',
  'Where do these papers disagree with each other?',
  'Which datasets and metrics are standard here, and what are their known weaknesses?',
  'What limitations do the authors themselves admit most often?',
];

const EMPTY_SCOPE: ChatScope = { paper_ids: [], cluster_ids: [] };

interface Pending {
  question: string;
  text: string;
  sources: ChatSource[];
}

export default function TabChat() {
  const { currentId, workspace, graph, settings, theme, openPaper, reportError, setSettingsOpen } = useApp();
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [scope, setScope] = useState<ChatScope>(EMPTY_SCOPE);
  const [pending, setPending] = useState<Pending | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const [scopeOpen, setScopeOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const scopeBtn = useRef<HTMLButtonElement>(null);
  const stickToBottom = useRef(true);

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      setMessages(await api.getChat(currentId));
      setLoadError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setLoadError(errorMessage(err));
    }
  }, [currentId, reportError]);

  useEffect(() => {
    abortRef.current?.abort();
    setMessages(null);
    setPending(null);
    setSendError(null);
    setScope(EMPTY_SCOPE);
    setInput('');
    stickToBottom.current = true;
    void load();
    return () => abortRef.current?.abort();
  }, [load]);

  // Keep the newest text in view while streaming, unless the reader scrolled up.
  useEffect(() => {
    const el = listRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [messages, pending]);

  const onScroll = () => {
    const el = listRef.current;
    if (!el) return;
    stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  // Auto-grow the composer up to a few lines.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [input]);

  const send = async (text: string) => {
    const question = text.trim();
    if (!question || !currentId || pending) return;
    setSendError(null);
    setInput('');
    stickToBottom.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    const userMessage: ChatMessage = {
      id: `local-${Date.now()}`,
      role: 'user',
      content: question,
      sources: [],
      scope,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...(prev ?? []), userMessage]);
    setPending({ question, text: '', sources: [] });

    let finished = false;
    let partial = '';
    let partialSources: ChatSource[] = [];
    try {
      for await (const event of streamChat(currentId, question, scope, controller.signal)) {
        if (event.type === 'sources') {
          partialSources = event.sources;
          setPending((p) => (p ? { ...p, sources: event.sources } : p));
        } else if (event.type === 'delta') {
          partial += event.text;
          setPending((p) => (p ? { ...p, text: p.text + event.text } : p));
        } else if (event.type === 'done') {
          finished = true;
          setMessages((prev) => [...(prev ?? []), event.message]);
        } else if (event.type === 'error') {
          throw new Error(event.message);
        }
      }
      if (!finished && partial) {
        // The stream ended without a final frame; keep what arrived.
        setMessages((prev) => [
          ...(prev ?? []),
          { id: `local-a-${Date.now()}`, role: 'assistant', content: partial, sources: partialSources, scope, created_at: new Date().toISOString() },
        ]);
      }
    } catch (err) {
      if ((err as Error).name === 'AbortError') {
        if (partial) {
          setMessages((prev) => [
            ...(prev ?? []),
            {
              id: `local-a-${Date.now()}`,
              role: 'assistant',
              content: `${partial}\n\n*Stopped.*`,
              sources: partialSources,
              scope,
              created_at: new Date().toISOString(),
            },
          ]);
        }
      } else if ((err as { status?: number }).status === 401) {
        reportError(err);
      } else {
        setSendError(errorMessage(err, 'The answer could not be generated.'));
        setInput((cur) => cur || question);
      }
    } finally {
      setPending(null);
      abortRef.current = null;
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void send(input);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter sends with a hardware keyboard; on touch keyboards Enter inserts a newline.
    const coarse = window.matchMedia?.('(pointer: coarse)').matches;
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && !coarse) {
      e.preventDefault();
      void send(input);
    }
  };

  const clear = async () => {
    if (!currentId || !messages?.length) return;
    if (!window.confirm('Clear this conversation? The papers and notes are not affected.')) return;
    try {
      await api.clearChat(currentId);
      setMessages([]);
    } catch (err) {
      reportError(err);
    }
  };

  const scopeLabel = useMemo(() => {
    const p = scope.paper_ids.length;
    const c = scope.cluster_ids.length;
    if (p === 0 && c === 0) return 'Whole workspace';
    const parts: string[] = [];
    if (c > 0) parts.push(`${c} cluster${c === 1 ? '' : 's'}`);
    if (p > 0) parts.push(`${p} paper${p === 1 ? '' : 's'}`);
    return parts.join(' + ');
  }, [scope]);

  if (!currentId) return null;
  if (loadError && !messages) return <ErrorState title="Could not load the conversation" message={loadError} onRetry={() => void load()} />;
  if (!messages) return <LoadingState label="Loading conversation…" />;

  const llmReady = settings?.meta.llm_ready ?? true;
  const noPapers = (workspace?.paper_count ?? 0) === 0;
  const fulltextCount = graph?.nodes.filter((n) => n.has_fulltext).length ?? 0;
  const empty = messages.length === 0 && !pending;

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <div ref={listRef} onScroll={onScroll} className="scroll-y min-h-0 flex-1">
        {empty ? (
          <EmptyState
            icon={<MessagesSquare size={24} aria-hidden="true" />}
            title={noPapers ? 'Build the map before asking questions' : 'Ask the literature'}
            className="!min-h-full"
            action={
              !noPapers && llmReady ? (
                <div className="grid w-full max-w-2xl gap-2 sm:grid-cols-2">
                  {STARTERS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      className="card tap-row p-3 text-left text-[13px] leading-snug text-ink hover:border-brand-hover"
                      onClick={() => void send(s)}
                    >
                      {s}
                    </button>
                  ))}
                </div>
              ) : !llmReady ? (
                <button type="button" className="btn btn-primary" onClick={() => setSettingsOpen(true)}>
                  Open Settings
                </button>
              ) : undefined
            }
          >
            {noPapers
              ? 'Chat answers are grounded in the papers of this workspace, so it needs a literature map first.'
              : !llmReady
                ? 'Chat needs an LLM API key. Add one in Settings, then come back.'
                : `Answers are grounded in the ${fulltextCount > 0 ? `${fulltextCount} parsed full texts and the ` : ''}abstracts in this workspace, with a numbered citation for every claim.`}
          </EmptyState>
        ) : (
          <div className="mx-auto w-full max-w-3xl space-y-5 px-4 py-5">
            {messages.map((m) => (
              <MessageBubble key={m.id} message={m} onOpenPaper={openPaper} />
            ))}
            {pending && (
              <div className="flex flex-col items-start gap-2" aria-live="polite">
                <div className="card w-full p-4">
                  {pending.text ? (
                    <Markdown sources={pending.sources} onOpenPaper={openPaper}>
                      {pending.text}
                    </Markdown>
                  ) : (
                    <div className="flex items-center gap-2 text-sm text-ink-2">
                      <Spinner size={15} className="text-accent" />
                      {pending.sources.length > 0 ? `Reading ${pending.sources.length} passages…` : 'Searching the workspace…'}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Composer */}
      <div className="shrink-0 border-t border-line bg-surface" style={{ paddingBottom: 'var(--sab)' }}>
        <form onSubmit={onSubmit} className="mx-auto w-full max-w-3xl px-3 py-2.5">
          {sendError && (
            <div className="mb-2">
              <InlineError message={sendError} />
            </div>
          )}
          <div className="mb-2 flex flex-wrap items-center gap-1.5">
            <button
              ref={scopeBtn}
              type="button"
              className={`chip ${scope.paper_ids.length + scope.cluster_ids.length > 0 ? 'chip-on' : ''}`}
              onClick={() => setScopeOpen((v) => !v)}
              aria-expanded={scopeOpen}
              aria-haspopup="dialog"
            >
              <BookMarked size={13} aria-hidden="true" />
              Sources: {scopeLabel}
              <ChevronDown size={13} aria-hidden="true" />
            </button>
            {scope.paper_ids.length + scope.cluster_ids.length > 0 && (
              <button type="button" className="chip" onClick={() => setScope(EMPTY_SCOPE)}>
                <X size={13} aria-hidden="true" />
                Reset
              </button>
            )}
            {messages.length > 0 && (
              <button type="button" className="chip ml-auto" onClick={() => void clear()} disabled={pending !== null}>
                <Trash2 size={13} aria-hidden="true" />
                Clear chat
              </button>
            )}
          </div>
          <div className="flex items-end gap-2">
            <label htmlFor="chat-input" className="sr-only">
              Ask a question about the papers
            </label>
            <textarea
              id="chat-input"
              ref={inputRef}
              rows={1}
              className="field min-h-[44px] flex-1 resize-none !py-2.5"
              placeholder={noPapers ? 'Build the literature map first…' : 'Ask a question about these papers…'}
              value={input}
              disabled={noPapers || !llmReady}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              onFocus={() => {
                // Let the on-screen keyboard finish opening, then keep the composer visible.
                window.setTimeout(() => inputRef.current?.scrollIntoView({ block: 'nearest' }), 300);
              }}
              enterKeyHint="send"
            />
            {pending ? (
              <button
                type="button"
                className="btn btn-outline !min-h-[44px] !min-w-[44px] !px-0"
                onClick={() => abortRef.current?.abort()}
                aria-label="Stop generating"
              >
                <Square size={15} className="fill-current" aria-hidden="true" />
              </button>
            ) : (
              <button
                type="submit"
                className="btn btn-accent !min-h-[44px] !min-w-[44px] !px-0"
                disabled={!input.trim() || noPapers || !llmReady}
                aria-label="Send question"
              >
                <ArrowUp size={18} aria-hidden="true" />
              </button>
            )}
          </div>
        </form>
      </div>

      <Popover open={scopeOpen} onClose={() => setScopeOpen(false)} anchor={scopeBtn} width={380} label="Choose sources">
        <ScopePicker scope={scope} onChange={setScope} theme={theme} />
      </Popover>
    </div>
  );
}

function MessageBubble({ message, onOpenPaper }: { message: ChatMessage; onOpenPaper: (id: string) => void }) {
  const [sourcesOpen, setSourcesOpen] = useState(false);
  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand px-4 py-2.5 text-[14px] leading-relaxed text-white dark:bg-brand-hover">
          {message.content}
        </div>
      </div>
    );
  }
  // Only list sources the answer actually cites, in citation order.
  const cited = message.sources.filter((s) => new RegExp(`\\[[^\\]]*\\b${s.n}\\b[^\\]]*\\]`).test(message.content));
  const sources = cited.length > 0 ? cited : message.sources;
  return (
    <div className="card p-4">
      <Markdown sources={message.sources} onOpenPaper={onOpenPaper}>
        {message.content}
      </Markdown>
      {sources.length > 0 && (
        <div className="mt-3 border-t border-line pt-2">
          <button
            type="button"
            className="tap-row flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink"
            onClick={() => setSourcesOpen((v) => !v)}
            aria-expanded={sourcesOpen}
          >
            <ChevronDown size={14} className={`transition-transform ${sourcesOpen ? '' : '-rotate-90'}`} aria-hidden="true" />
            {sources.length} source{sources.length === 1 ? '' : 's'}
          </button>
          {sourcesOpen && (
            <ol className="mt-1.5 space-y-1.5">
              {sources.map((s) => (
                <li key={`${s.n}-${s.paper_id}`}>
                  <button
                    type="button"
                    className="tap-row flex w-full items-start gap-2 rounded-lg p-1.5 text-left hover:bg-surface-alt"
                    onClick={() => onOpenPaper(s.paper_id)}
                  >
                    <span className="mt-0.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-md bg-brand px-1 text-[11px] font-bold text-white dark:bg-brand-hover">
                      {s.n}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-[13px] font-medium leading-snug text-ink">{s.title}</span>
                      <span className="block text-xs text-ink-2">{[s.authors_short, s.year, s.section].filter(Boolean).join(' · ')}</span>
                      {s.snippet && <span className="mt-0.5 block text-xs leading-relaxed text-ink-3">{truncate(s.snippet, 220)}</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </div>
  );
}

function ScopePicker({ scope, onChange, theme }: { scope: ChatScope; onChange: (s: ChatScope) => void; theme: 'light' | 'dark' }) {
  const { graph } = useApp();
  const [query, setQuery] = useState('');
  const clusters = graph?.clusters ?? [];
  const papers = useMemo(() => {
    const q = query.trim().toLowerCase();
    const all = [...(graph?.nodes ?? [])].sort((a, b) => Number(b.has_fulltext) - Number(a.has_fulltext) || b.pagerank - a.pagerank);
    const filtered = q ? all.filter((n) => `${n.title} ${n.authors_short}`.toLowerCase().includes(q)) : all;
    // Selected papers stay visible at the top so they can always be unticked.
    const selected = filtered.filter((n) => scope.paper_ids.includes(n.id));
    const rest = filtered.filter((n) => !scope.paper_ids.includes(n.id));
    return [...selected, ...rest].slice(0, 60);
  }, [graph, query, scope.paper_ids]);

  const toggleCluster = (id: number) =>
    onChange({
      ...scope,
      cluster_ids: scope.cluster_ids.includes(id) ? scope.cluster_ids.filter((c) => c !== id) : [...scope.cluster_ids, id],
    });
  const togglePaper = (id: string) =>
    onChange({
      ...scope,
      paper_ids: scope.paper_ids.includes(id) ? scope.paper_ids.filter((p) => p !== id) : [...scope.paper_ids, id],
    });
  const whole = scope.paper_ids.length === 0 && scope.cluster_ids.length === 0;

  return (
    <div className="flex max-h-[min(70vh,34rem)] flex-col">
      <div className="shrink-0 space-y-3 p-3">
        <button
          type="button"
          className={`tap-row flex w-full items-center gap-2.5 rounded-lg border px-3 py-2 text-left text-[13px] font-medium ${
            whole ? 'border-brand bg-brand/10 text-ink' : 'border-line text-ink-2 hover:bg-surface-alt'
          }`}
          aria-pressed={whole}
          onClick={() => onChange(EMPTY_SCOPE)}
        >
          {whole ? <Check size={15} className="text-brand dark:text-link" aria-hidden="true" /> : <span className="w-[15px]" />}
          Whole workspace
          <span className="ml-auto text-xs text-ink-3">{graph?.nodes.length ?? 0} papers</span>
        </button>

        {clusters.length > 0 && (
          <div>
            <div className="section-title mb-1.5 flex items-center gap-1.5">
              <Layers size={12} aria-hidden="true" />
              Clusters
            </div>
            <div className="flex flex-wrap gap-1.5">
              {clusters.map((c) => {
                const on = scope.cluster_ids.includes(c.id);
                return (
                  <button key={c.id} type="button" className={`chip ${on ? 'chip-on' : ''}`} aria-pressed={on} onClick={() => toggleCluster(c.id)}>
                    <span className="h-2.5 w-2.5 rounded-full" style={{ background: clusterColor(c.color_index, theme) }} aria-hidden="true" />
                    {truncate(c.label, 28)}
                    <span className={on ? 'text-white/70' : 'text-ink-3'}>{c.size}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <div>
          <div className="section-title mb-1.5">Specific papers</div>
          <div className="relative">
            <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
            <input
              type="search"
              className="field !pl-9"
              placeholder="Search papers…"
              aria-label="Search papers to add as sources"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
        </div>
      </div>
      <ul className="scroll-y min-h-0 flex-1 border-t border-line px-1.5 py-1.5">
        {papers.length === 0 ? (
          <li className="px-2 py-3 text-center text-xs text-ink-3">No papers match “{query}”.</li>
        ) : (
          papers.map((n) => {
            const on = scope.paper_ids.includes(n.id);
            return (
              <li key={n.id}>
                <label className="tap-row flex cursor-pointer items-start gap-2.5 rounded-md px-2 py-1.5 hover:bg-surface-alt">
                  <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[#F09021]" checked={on} onChange={() => togglePaper(n.id)} />
                  <span className="min-w-0 flex-1">
                    <span className="block text-[13px] leading-snug text-ink">{truncate(n.title, 110)}</span>
                    <span className="block text-xs text-ink-3">
                      {[n.authors_short, n.year, n.has_fulltext ? 'full text' : 'abstract only'].filter(Boolean).join(' · ')}
                    </span>
                  </span>
                </label>
              </li>
            );
          })
        )}
      </ul>
    </div>
  );
}
