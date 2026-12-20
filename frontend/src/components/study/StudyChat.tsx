import { useEffect, useMemo, useRef, useState } from 'react';
import { BookMarked, Check, ChevronDown, GraduationCap, NotebookPen, Trash2 } from 'lucide-react';
import type { ChatMessage, ChatScope, Study } from '../../api/client';
import { truncate } from '../../lib/format';
import { ChatComposer, ChatMessages, useChatThread } from '../../lib/chat';
import { useApp } from '../../lib/store';
import { EmptyState, ErrorState, LoadingState, MenuItem, Popover } from '../../lib/ui';

export const EXPLAIN_PROMPT =
  'Explain this paper to me: the problem, the key idea, how it works, the evidence, its limits, and how it bears on the gap.';

const STARTERS = [
  'Explain the state of the art for this gap and how the main methods differ',
  'Which papers disagree, and about what?',
  'Quiz me on what I have read so far',
];

export interface ExplainRequest {
  paperId: string;
  /** Changes on every request so the same paper can be asked about twice. */
  nonce: number;
}

/** A tutor grounded in the study's papers, with its own conversation. */
export default function StudyChat({
  study,
  request,
  onSaveToNotes,
}: {
  study: Study;
  request: ExplainRequest | null;
  /** `target` is 'synthesis' or a paper id. */
  onSaveToNotes: (target: string, message: ChatMessage) => Promise<void>;
}) {
  const { currentId, settings, setSettingsOpen } = useApp();
  const { messages, loadError, reload, pending, sendError, send, stop, clear } = useChatThread(currentId, study.id);
  const [input, setInput] = useState('');
  const [paperId, setPaperId] = useState<string | null>(null);
  const [scopeOpen, setScopeOpen] = useState(false);
  const scopeBtn = useRef<HTMLButtonElement>(null);
  const papers = useMemo(() => [...study.papers].sort((a, b) => a.position - b.position), [study.papers]);
  const selected = papers.find((p) => p.paper_id === paperId) ?? null;

  const scopeFor = (id: string | null): ChatScope => ({ paper_ids: id ? [id] : papers.map((p) => p.paper_id), cluster_ids: [] });

  const ask = async (text: string, forPaper: string | null = paperId) => {
    const question = text.trim();
    if (!question || pending) return;
    setInput('');
    const outcome = await send(question, scopeFor(forPaper));
    if (outcome === 'failed') setInput((cur) => cur || question);
  };

  // "Explain" in the reading plan: scope to that paper and ask.
  const handled = useRef(0);
  const loaded = messages !== null;
  useEffect(() => {
    if (!request || !loaded || request.nonce === handled.current) return;
    handled.current = request.nonce;
    setPaperId(request.paperId);
    void ask(EXPLAIN_PROMPT, request.paperId);
  }, [request, loaded]); // eslint-disable-line react-hooks/exhaustive-deps

  if (loadError && !messages) return <ErrorState title="Could not load the conversation" message={loadError} onRetry={() => void reload()} />;
  if (!messages) return <LoadingState label="Loading conversation…" />;

  const llmReady = settings?.meta.llm_ready ?? true;
  const noPapers = papers.length === 0;
  const fulltext = papers.filter((p) => p.pdf_status === 'parsed').length;

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <ChatMessages
        messages={messages}
        pending={pending}
        renderActions={(m) => <SaveToNotes message={m} study={study} onSave={onSaveToNotes} />}
        empty={
          <EmptyState
            icon={<GraduationCap size={24} aria-hidden="true" />}
            title={noPapers ? 'Build the reading plan first' : 'Study with a tutor'}
            className="!min-h-full"
            action={
              !noPapers && llmReady ? (
                <div className="grid w-full max-w-2xl gap-2 sm:grid-cols-3">
                  {STARTERS.map((q) => (
                    <button key={q} type="button" className="card tap-row p-3 text-left text-[13px] leading-snug text-ink hover:border-brand-hover" onClick={() => void ask(q)}>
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
              ? 'The tutor answers from the papers on the reading plan, so the plan has to exist first.'
              : !llmReady
                ? 'The tutor needs an LLM API key. Add one in Settings, then come back.'
                : `Ask it to explain a paper, compare methods or test your understanding. Answers come from the ${papers.length} papers of this study (${fulltext} with full text) and cite the passage for every claim. Save any answer into your notes.`}
          </EmptyState>
        }
      />

      <ChatComposer
        inputId={`study-chat-${study.id}`}
        value={input}
        onChange={setInput}
        onSend={(text) => void ask(text)}
        onStop={stop}
        busy={pending !== null}
        disabled={noPapers || !llmReady}
        placeholder={selected ? `Ask about “${truncate(selected.title, 50)}”…` : 'Ask the tutor about these papers…'}
        error={sendError}
        toolbar={
          <>
            <button
              ref={scopeBtn}
              type="button"
              className={`chip ${selected ? 'chip-on' : ''}`}
              onClick={() => setScopeOpen((v) => !v)}
              aria-expanded={scopeOpen}
              aria-haspopup="dialog"
            >
              <BookMarked size={13} aria-hidden="true" />
              {selected ? truncate(selected.title, 42) : 'All papers in this study'}
              <ChevronDown size={13} aria-hidden="true" />
            </button>
            {selected && (
              <button type="button" className="chip" onClick={() => void ask(EXPLAIN_PROMPT)} disabled={pending !== null}>
                <GraduationCap size={13} aria-hidden="true" />
                Explain this paper
              </button>
            )}
            {messages.length > 0 && (
              <button
                type="button"
                className="chip ml-auto"
                disabled={pending !== null}
                onClick={() => {
                  if (window.confirm('Clear this conversation? Your notes and the papers are not affected.')) void clear();
                }}
              >
                <Trash2 size={13} aria-hidden="true" />
                Clear chat
              </button>
            )}
          </>
        }
      />

      <Popover open={scopeOpen} onClose={() => setScopeOpen(false)} anchor={scopeBtn} width={380} label="Choose what the tutor reads">
        <ul className="max-h-[min(60vh,28rem)] space-y-0.5 overflow-y-auto p-1.5" role="listbox" aria-label="Papers">
          <ScopeOption
            label="All papers in this study"
            detail={`${papers.length} papers`}
            on={!selected}
            onPick={() => {
              setPaperId(null);
              setScopeOpen(false);
            }}
          />
          {papers.map((p) => (
            <ScopeOption
              key={p.paper_id}
              label={p.title}
              detail={[p.authors_short, p.year, p.pdf_status === 'parsed' ? 'full text' : 'abstract only'].filter(Boolean).join(' · ')}
              on={paperId === p.paper_id}
              onPick={() => {
                setPaperId(p.paper_id);
                setScopeOpen(false);
              }}
            />
          ))}
        </ul>
      </Popover>
    </div>
  );
}

function ScopeOption({ label, detail, on, onPick }: { label: string; detail: string; on: boolean; onPick: () => void }) {
  return (
    <li role="option" aria-selected={on}>
      <button type="button" className={`tap-row flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left hover:bg-surface-alt ${on ? 'bg-surface-alt' : ''}`} onClick={onPick}>
        <span className="mt-0.5 w-4 shrink-0">{on && <Check size={15} className="text-accent" aria-hidden="true" />}</span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] leading-snug text-ink">{truncate(label, 110)}</span>
          <span className="block text-xs text-ink-3">{detail}</span>
        </span>
      </button>
    </li>
  );
}

function SaveToNotes({ message, study, onSave }: { message: ChatMessage; study: Study; onSave: (target: string, message: ChatMessage) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  // An answer about one paper most likely belongs in that paper's note: list it first.
  const about = message.scope?.paper_ids.length === 1 ? message.scope.paper_ids[0] : null;
  const papers = useMemo(() => {
    const sorted = [...study.papers].sort((a, b) => a.position - b.position);
    return about ? [...sorted.filter((p) => p.paper_id === about), ...sorted.filter((p) => p.paper_id !== about)] : sorted;
  }, [study.papers, about]);

  const save = async (target: string) => {
    setOpen(false);
    setBusy(true);
    try {
      await onSave(target, message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button ref={btn} type="button" className="btn btn-ghost text-xs" disabled={busy} onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="menu">
        <NotebookPen size={14} aria-hidden="true" />
        Save to notes
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn} align="end" width={340} label="Save this answer to a note">
        <div className="max-h-[min(60vh,26rem)] overflow-y-auto py-1.5" role="menu">
          <MenuItem icon={<NotebookPen size={15} aria-hidden="true" />} onClick={() => void save('synthesis')}>
            Synthesis <span className="font-normal text-ink-3">· notes on the whole gap</span>
          </MenuItem>
          {papers.length > 0 && <div className="section-title px-3 pb-1 pt-2">A paper's note</div>}
          {papers.map((p) => (
            <MenuItem key={p.paper_id} onClick={() => void save(p.paper_id)}>
              <span className="min-w-0 flex-1 truncate">{p.title}</span>
            </MenuItem>
          ))}
        </div>
      </Popover>
    </>
  );
}
