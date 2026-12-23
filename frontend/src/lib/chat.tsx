/**
 * Building blocks shared by the workspace chat and the study tutor: the conversation state
 * (load, stream, stop, clear), the scrolling message list and the composer.
 */
import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';
import { ArrowUp, ChevronDown, Square } from 'lucide-react';
import { api, streamChat, type ChatMessage, type ChatScope, type ChatSource, type ChatStreamEvent } from '../api/client';
import { errorMessage, truncate } from './format';
import { Markdown } from './Markdown';
import { useApp } from './store';
import { InlineError, Spinner } from './ui';

export interface PendingAnswer {
  question: string;
  text: string;
  sources: ChatSource[];
}

export type SendOutcome = 'ok' | 'stopped' | 'failed' | 'skipped';

/** Where a conversation is kept and who answers it, when it is not the workspace's or a study's own. */
export interface ChatTransport<X = unknown> {
  /** Changes when the conversation is a different one. */
  key: string;
  load: () => Promise<ChatMessage[]>;
  clear: () => Promise<void>;
  stream: (question: string, extra: X | undefined, signal: AbortSignal) => AsyncGenerator<ChatStreamEvent>;
}

export interface SendOptions<X = unknown> {
  /** Passed to the transport with the question (for example the page and the passage pointed at). */
  extra?: X;
  /** How the question reads in the list, when that differs from what was typed. */
  shown?: string;
}

/** One conversation: the workspace-wide thread, a study's own thread when `studyId` is given, or `transport`'s. */
export function useChatThread<X = unknown>(workspaceId: string | null, studyId?: string, transport?: ChatTransport<X>) {
  const { reportError } = useApp();
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingAnswer | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const busyRef = useRef(false);
  const transportRef = useRef(transport);
  transportRef.current = transport;
  const transportKey = transport?.key ?? '';

  const load = useCallback(async () => {
    if (!workspaceId) return;
    try {
      setMessages(transportRef.current ? await transportRef.current.load() : await api.getChat(workspaceId, studyId));
      setLoadError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setLoadError(errorMessage(err));
    }
  }, [workspaceId, studyId, transportKey, reportError]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    abortRef.current?.abort();
    setMessages(null);
    setPending(null);
    setSendError(null);
    void load();
    return () => abortRef.current?.abort();
  }, [load]);

  const send = useCallback(
    async (text: string, scope: ChatScope, options?: SendOptions<X>): Promise<SendOutcome> => {
      const question = text.trim();
      if (!question || !workspaceId || busyRef.current) return 'skipped';
      busyRef.current = true;
      setSendError(null);
      const controller = new AbortController();
      abortRef.current = controller;
      const now = () => new Date().toISOString();
      setMessages((prev) => [...(prev ?? []), { id: `local-${Date.now()}`, role: 'user', content: options?.shown ?? question, sources: [], scope, created_at: now() }]);
      setPending({ question, text: '', sources: [] });

      let finished = false;
      let partial = '';
      let partialSources: ChatSource[] = [];
      const keepPartial = (suffix = '') =>
        setMessages((prev) => [
          ...(prev ?? []),
          { id: `local-a-${Date.now()}`, role: 'assistant', content: `${partial}${suffix}`, sources: partialSources, scope, created_at: now() },
        ]);
      try {
        const events = transportRef.current
          ? transportRef.current.stream(question, options?.extra, controller.signal)
          : streamChat(workspaceId, question, scope, controller.signal, studyId);
        for await (const event of events) {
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
        // The stream ended without a final frame: keep what arrived.
        if (!finished && partial) keepPartial();
        return 'ok';
      } catch (err) {
        if ((err as Error).name === 'AbortError') {
          if (partial) keepPartial('\n\n*Stopped.*');
          return 'stopped';
        }
        if ((err as { status?: number }).status === 401) {
          reportError(err);
          return 'failed';
        }
        // The question never got an answer: take it back out of the list so it can be retried.
        setMessages((prev) => (prev ?? []).filter((m, i, all) => !(i === all.length - 1 && m.role === 'user' && m.id.startsWith('local-'))));
        setSendError(errorMessage(err, 'The answer could not be generated.'));
        return 'failed';
      } finally {
        setPending(null);
        abortRef.current = null;
        busyRef.current = false;
      }
    },
    [workspaceId, studyId, reportError],
  );

  const stop = useCallback(() => abortRef.current?.abort(), []);

  const clear = useCallback(async () => {
    if (!workspaceId) return;
    try {
      if (transportRef.current) await transportRef.current.clear();
      else await api.clearChat(workspaceId, studyId);
      setMessages([]);
    } catch (err) {
      reportError(err);
    }
  }, [workspaceId, studyId, reportError]);

  return { messages, loadError, reload: load, pending, sendError, send, stop, clear };
}

/** Scrolling list that follows the newest text while streaming, unless the reader scrolled up. */
export function ChatMessages({
  messages,
  pending,
  empty,
  renderActions,
  onPage,
  compact = false,
  waiting = 'Searching the papers…',
}: {
  messages: ChatMessage[];
  pending: PendingAnswer | null;
  /** Shown instead of the list when there is nothing yet. */
  empty: ReactNode;
  /** Extra controls under an assistant answer (for example "Save to notes"). */
  renderActions?: (message: ChatMessage) => ReactNode;
  /** Page references in answers become buttons that call this. */
  onPage?: (page: number) => void;
  /** For a narrow column: less padding around the messages. */
  compact?: boolean;
  waiting?: string;
}) {
  const { openPaper } = useApp();
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    const el = listRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [messages, pending]);

  // A new question always brings the view back to the bottom.
  useEffect(() => {
    if (pending) stick.current = true;
  }, [pending?.question]); // eslint-disable-line react-hooks/exhaustive-deps

  const onScroll = () => {
    const el = listRef.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  return (
    <div ref={listRef} onScroll={onScroll} className="scroll-y min-h-0 flex-1">
      {messages.length === 0 && !pending ? (
        empty
      ) : (
        <div className={compact ? 'space-y-3 p-3' : 'page-x mx-auto w-full max-w-[1760px] space-y-5 py-5'}>
          {messages.map((m) => (
            <MessageBubble key={m.id} message={m} onOpenPaper={openPaper} onPage={onPage} wide={compact} actions={m.role === 'assistant' ? renderActions?.(m) : undefined} />
          ))}
          {pending && (
            <div className="flex flex-col items-start gap-2" aria-live="polite">
              <div className={`card w-full ${compact ? 'p-3' : 'p-4'}`}>
                {pending.text ? (
                  <Markdown sources={onPage && !pending.sources.length ? undefined : pending.sources} onOpenPaper={openPaper} onPage={onPage}>
                    {pending.text}
                  </Markdown>
                ) : (
                  <div className="flex items-center gap-2 text-sm text-ink-2">
                    <Spinner size={15} className="text-accent" />
                    {pending.sources.length > 0 ? `Reading ${pending.sources.length} passages…` : waiting}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function MessageBubble({
  message,
  onOpenPaper,
  onPage,
  wide = false,
  actions,
}: {
  message: ChatMessage;
  onOpenPaper: (id: string) => void;
  onPage?: (page: number) => void;
  /** Let the reader's own messages use nearly the full width (narrow columns). */
  wide?: boolean;
  actions?: ReactNode;
}) {
  const [sourcesOpen, setSourcesOpen] = useState(false);
  if (message.role === 'user') {
    // A question about a passage carries the passage in front of it, as quoted lines.
    const lines = message.content.split('\n');
    const quoted: string[] = [];
    while (lines.length && lines[0].startsWith('>')) quoted.push(lines.shift()!.replace(/^>\s?/, ''));
    const passage = quoted.filter((l) => l.trim()).join(' ').trim();
    const where = passage.match(/\s*\((p\. \d+)\)$/);
    return (
      <div className="flex justify-end">
        <div className={`${wide ? 'max-w-[92%]' : 'max-w-[75%]'} whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand px-4 py-2.5 text-[14px] leading-relaxed text-white dark:bg-brand-hover`}>
          {passage && (
            <span className="mb-1.5 block border-l-2 border-white/60 pl-2 text-[13px] italic leading-snug text-white/85">
              {truncate(where ? passage.slice(0, where.index) : passage, 260)}
              {where && <span className="not-italic"> · {where[1]}</span>}
            </span>
          )}
          {(passage ? lines.join('\n').trim() : message.content)}
        </div>
      </div>
    );
  }
  // Only list sources the answer actually cites, in citation order.
  const cited = message.sources.filter((s) => new RegExp(`\\[[^\\]]*\\b${s.n}\\b[^\\]]*\\]`).test(message.content));
  const sources = cited.length > 0 ? cited : message.sources;
  return (
    <div className={`card ${wide ? 'p-3' : 'p-4'}`}>
      <Markdown sources={onPage && !message.sources.length ? undefined : message.sources} onOpenPaper={onOpenPaper} onPage={onPage}>
        {message.content}
      </Markdown>
      {(sources.length > 0 || actions) && (
        <div className="mt-3 border-t border-line pt-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            {sources.length > 0 && (
              <button
                type="button"
                className="tap-row flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink"
                onClick={() => setSourcesOpen((v) => !v)}
                aria-expanded={sourcesOpen}
              >
                <ChevronDown size={14} className={`transition-transform ${sourcesOpen ? '' : '-rotate-90'}`} aria-hidden="true" />
                {sources.length} source{sources.length === 1 ? '' : 's'}
              </button>
            )}
            {actions && <div className="ml-auto flex items-center gap-1">{actions}</div>}
          </div>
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

/** Auto-growing question box with send / stop, and a row for scope chips above it. */
export function ChatComposer({
  inputId,
  value,
  onChange,
  onSend,
  onStop,
  busy,
  disabled = false,
  placeholder,
  toolbar,
  error,
  compact = false,
}: {
  /** For a narrow column: less padding around the box. */
  compact?: boolean;
  inputId: string;
  value: string;
  onChange: (next: string) => void;
  onSend: (text: string) => void;
  onStop: () => void;
  busy: boolean;
  disabled?: boolean;
  placeholder: string;
  toolbar?: ReactNode;
  error?: string | null;
}) {
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [value]);

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    onSend(value);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter sends with a hardware keyboard; on touch keyboards Enter inserts a newline.
    const coarse = window.matchMedia?.('(pointer: coarse)').matches;
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && !coarse) {
      e.preventDefault();
      onSend(value);
    }
  };

  return (
    <div className="shrink-0 border-t border-line bg-surface" style={{ paddingBottom: 'var(--sab)' }}>
      <form onSubmit={onSubmit} className={compact ? 'w-full p-2.5' : 'page-x mx-auto w-full max-w-[1760px] py-2.5'}>
        {error && (
          <div className="mb-2">
            <InlineError message={error} />
          </div>
        )}
        {toolbar && <div className="mb-2 flex flex-wrap items-center gap-1.5">{toolbar}</div>}
        <div className="flex items-end gap-2">
          <label htmlFor={inputId} className="sr-only">
            Ask a question about the papers
          </label>
          <textarea
            id={inputId}
            ref={inputRef}
            rows={1}
            className="field min-h-[44px] flex-1 resize-none !py-2.5"
            placeholder={placeholder}
            value={value}
            disabled={disabled}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={onKeyDown}
            onFocus={() => {
              // Let the on-screen keyboard finish opening, then keep the composer visible.
              window.setTimeout(() => inputRef.current?.scrollIntoView({ block: 'nearest' }), 300);
            }}
            enterKeyHint="send"
          />
          {busy ? (
            <button type="button" className="btn btn-outline !min-h-[44px] !min-w-[44px] !px-0" onClick={onStop} aria-label="Stop generating">
              <Square size={15} className="fill-current" aria-hidden="true" />
            </button>
          ) : (
            <button type="submit" className="btn btn-accent !min-h-[44px] !min-w-[44px] !px-0" disabled={!value.trim() || disabled} aria-label="Send question">
              <ArrowUp size={18} aria-hidden="true" />
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
