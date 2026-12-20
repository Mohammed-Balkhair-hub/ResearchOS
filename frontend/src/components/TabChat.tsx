import { useEffect, useMemo, useRef, useState } from 'react';
import { BookMarked, Check, ChevronDown, Layers, MessagesSquare, Search, Trash2, X } from 'lucide-react';
import type { ChatScope } from '../api/client';
import { clusterColor } from '../theme/tokens';
import { truncate } from '../lib/format';
import { ChatComposer, ChatMessages, useChatThread } from '../lib/chat';
import { useApp } from '../lib/store';
import { EmptyState, ErrorState, LoadingState, Popover } from '../lib/ui';

const STARTERS = [
  'What are the main approaches in this literature, and how do they differ?',
  'Where do these papers disagree with each other?',
  'Which datasets and metrics are standard here, and what are their known weaknesses?',
  'What limitations do the authors themselves admit most often?',
];

const EMPTY_SCOPE: ChatScope = { paper_ids: [], cluster_ids: [] };

export default function TabChat() {
  const { currentId, workspace, graph, settings, theme, setSettingsOpen } = useApp();
  const { messages, loadError, reload, pending, sendError, send, stop, clear } = useChatThread(currentId);
  const [input, setInput] = useState('');
  const [scope, setScope] = useState<ChatScope>(EMPTY_SCOPE);
  const [scopeOpen, setScopeOpen] = useState(false);
  const scopeBtn = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    setScope(EMPTY_SCOPE);
    setInput('');
  }, [currentId]);

  const ask = async (text: string) => {
    const question = text.trim();
    if (!question || pending) return;
    setInput('');
    const outcome = await send(question, scope);
    // Nothing was answered: hand the question back so it can be retried.
    if (outcome === 'failed') setInput((cur) => cur || question);
  };

  const clearAll = async () => {
    if (!messages?.length) return;
    if (!window.confirm('Clear this conversation? The papers and notes are not affected.')) return;
    await clear();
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
  if (loadError && !messages) return <ErrorState title="Could not load the conversation" message={loadError} onRetry={() => void reload()} />;
  if (!messages) return <LoadingState label="Loading conversation…" />;

  const llmReady = settings?.meta.llm_ready ?? true;
  const noPapers = (workspace?.paper_count ?? 0) === 0;
  const fulltextCount = graph?.nodes.filter((n) => n.has_fulltext).length ?? 0;
  const scoped = scope.paper_ids.length + scope.cluster_ids.length > 0;

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <ChatMessages
        messages={messages}
        pending={pending}
        empty={
          <EmptyState
            icon={<MessagesSquare size={24} aria-hidden="true" />}
            title={noPapers ? 'Build the map before asking questions' : 'Ask the literature'}
            className="!min-h-full"
            action={
              !noPapers && llmReady ? (
                <div className="grid w-full max-w-2xl gap-2 sm:grid-cols-2">
                  {STARTERS.map((q) => (
                    <button
                      key={q}
                      type="button"
                      className="card tap-row p-3 text-left text-[13px] leading-snug text-ink hover:border-brand-hover"
                      onClick={() => void ask(q)}
                    >
                      {q}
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
        }
      />

      <ChatComposer
        inputId="chat-input"
        value={input}
        onChange={setInput}
        onSend={(text) => void ask(text)}
        onStop={stop}
        busy={pending !== null}
        disabled={noPapers || !llmReady}
        placeholder={noPapers ? 'Build the literature map first…' : 'Ask a question about these papers…'}
        error={sendError}
        toolbar={
          <>
            <button
              ref={scopeBtn}
              type="button"
              className={`chip ${scoped ? 'chip-on' : ''}`}
              onClick={() => setScopeOpen((v) => !v)}
              aria-expanded={scopeOpen}
              aria-haspopup="dialog"
            >
              <BookMarked size={13} aria-hidden="true" />
              Sources: {scopeLabel}
              <ChevronDown size={13} aria-hidden="true" />
            </button>
            {scoped && (
              <button type="button" className="chip" onClick={() => setScope(EMPTY_SCOPE)}>
                <X size={13} aria-hidden="true" />
                Reset
              </button>
            )}
            {messages.length > 0 && (
              <button type="button" className="chip ml-auto" onClick={() => void clearAll()} disabled={pending !== null}>
                <Trash2 size={13} aria-hidden="true" />
                Clear chat
              </button>
            )}
          </>
        }
      />

      <Popover open={scopeOpen} onClose={() => setScopeOpen(false)} anchor={scopeBtn} width={380} label="Choose sources">
        <ScopePicker scope={scope} onChange={setScope} theme={theme} />
      </Popover>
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
