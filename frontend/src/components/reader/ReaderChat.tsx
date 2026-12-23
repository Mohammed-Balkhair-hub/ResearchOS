import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, GraduationCap, NotebookPen, Quote, Trash2, X } from 'lucide-react';
import { api, streamReaderChat, type ChatMessage } from '../../api/client';
import { truncate } from '../../lib/format';
import { ChatComposer, ChatMessages, useChatThread, type ChatTransport } from '../../lib/chat';
import { useApp } from '../../lib/store';
import { EmptyState, ErrorState, LoadingState } from '../../lib/ui';

export interface Passage {
  quote: string;
  page: number;
}

export interface AskRequest {
  text: string;
  passage: Passage | null;
  /** Changes on every request so the same question can be asked twice. */
  nonce: number;
}

interface Extra {
  page: number;
  quote: string;
}

const ABOUT_PASSAGE = ['Explain this in plain words', 'What does this depend on?', 'What does this assume?'];

/** The tutor beside the page: it knows the page in view and the passage the reader points at. */
export default function ReaderChat({
  paperId,
  studyId,
  page,
  attached,
  onDetach,
  request,
  onPage,
  onSaveToNotes,
}: {
  paperId: string;
  studyId: string | null;
  page: number;
  /** A passage the next question is about. */
  attached: Passage | null;
  onDetach: () => void;
  request: AskRequest | null;
  onPage: (page: number) => void;
  onSaveToNotes: (message: ChatMessage) => Promise<void>;
}) {
  const { currentId, settings, setSettingsOpen } = useApp();
  const transport = useMemo<ChatTransport<Extra> | undefined>(() => {
    if (!currentId) return undefined;
    return {
      key: `paper:${paperId}`,
      load: () => api.getReaderChat(currentId, paperId),
      clear: () => api.clearReaderChat(currentId, paperId),
      stream: (question, extra, signal) =>
        streamReaderChat(currentId, paperId, { message: question, page: extra?.page ?? 1, quote: extra?.quote ?? '', study_id: studyId }, signal),
    };
  }, [currentId, paperId, studyId]);
  const { messages, loadError, reload, pending, sendError, send, stop, clear } = useChatThread<Extra>(currentId, undefined, transport);
  const [input, setInput] = useState('');
  const pageRef = useRef(page);
  pageRef.current = page;

  const ask = async (text: string, passage: Passage | null = attached) => {
    const question = text.trim();
    if (!question || pending) return;
    setInput('');
    const at = passage?.page ?? pageRef.current;
    const quote = passage?.quote ?? '';
    onDetach();
    const outcome = await send(question, { paper_ids: [paperId], cluster_ids: [] }, {
      extra: { page: at, quote },
      shown: quote ? `> ${quote}\n>\n> (p. ${at})\n\n${question}` : question,
    });
    if (outcome === 'failed') setInput((cur) => cur || question);
  };

  const handled = useRef(0);
  const loaded = messages !== null;
  useEffect(() => {
    if (!request || !loaded || request.nonce === handled.current) return;
    handled.current = request.nonce;
    void ask(request.text, request.passage);
  }, [request, loaded]); // eslint-disable-line react-hooks/exhaustive-deps

  // A passage was just attached: put the cursor in the box so the question can be typed at once.
  useEffect(() => {
    if (attached) document.getElementById('reader-chat-input')?.focus({ preventScroll: true });
  }, [attached]);

  if (loadError && !messages) return <ErrorState title="Could not load the conversation" message={loadError} onRetry={() => void reload()} />;
  if (!messages) return <LoadingState label="Loading conversation…" />;
  const llmReady = settings?.meta.llm_ready ?? true;
  const starters = [`Explain page ${page} to me`, 'What is the key idea of this paper?', 'Quiz me on what I have read so far'];

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <ChatMessages
        messages={messages}
        pending={pending}
        onPage={onPage}
        compact
        waiting="Reading the paper…"
        renderActions={(m) => <SaveButton message={m} onSave={onSaveToNotes} />}
        empty={
          <EmptyState icon={<GraduationCap size={24} aria-hidden="true" />} title="Ask while you read">
            The tutor has the paper open at the page you are on. Select a passage and choose Ask, or type a question. Page numbers in its answers
            take you there.
            {llmReady ? (
              <span className="mt-4 flex flex-col items-stretch gap-1.5">
                {starters.map((s) => (
                  <button key={s} type="button" className="chip justify-center" onClick={() => void ask(s, null)}>
                    {s}
                  </button>
                ))}
              </span>
            ) : (
              <span className="mt-4 block">
                <button type="button" className="btn btn-outline" onClick={() => setSettingsOpen(true)}>
                  Add an API key in Settings
                </button>
              </span>
            )}
          </EmptyState>
        }
      />
      <ChatComposer
        inputId="reader-chat-input"
        value={input}
        onChange={setInput}
        onSend={(text) => void ask(text)}
        onStop={stop}
        busy={pending !== null}
        disabled={!llmReady}
        compact
        placeholder={attached ? 'Ask about this passage…' : `Ask about the paper (you are on page ${page})…`}
        error={sendError}
        toolbar={
          <>
            {attached && (
              <span className="flex w-full items-start gap-2 rounded-lg border border-line bg-surface-alt p-2 text-xs leading-snug text-ink">
                <Quote size={13} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
                <span className="min-w-0 flex-1 italic">
                  {truncate(attached.quote, 180)} <span className="not-italic text-ink-2">· p. {attached.page}</span>
                </span>
                <button type="button" className="icon-btn icon-btn-sm -m-1.5 shrink-0" onClick={onDetach} aria-label="Ask without this passage">
                  <X size={14} aria-hidden="true" />
                </button>
              </span>
            )}
            {attached &&
              llmReady &&
              !pending &&
              ABOUT_PASSAGE.map((q) => (
                <button key={q} type="button" className="chip" onClick={() => void ask(q)}>
                  {q}
                </button>
              ))}
            {messages.length > 0 && !attached && (
              <button
                type="button"
                className="chip ml-auto"
                disabled={pending !== null}
                onClick={() => {
                  if (window.confirm('Clear this conversation about the paper?')) void clear();
                }}
              >
                <Trash2 size={13} aria-hidden="true" />
                Clear
              </button>
            )}
          </>
        }
      />
    </div>
  );
}

function SaveButton({ message, onSave }: { message: ChatMessage; onSave: (message: ChatMessage) => Promise<void> }) {
  const [state, setState] = useState<'idle' | 'saving' | 'saved'>('idle');
  return (
    <button
      type="button"
      className="btn btn-ghost !min-h-[30px] !px-2 text-xs"
      disabled={state !== 'idle'}
      onClick={async () => {
        setState('saving');
        try {
          await onSave(message);
          setState('saved');
        } catch {
          setState('idle');
        }
      }}
    >
      {state === 'saved' ? <Check size={14} aria-hidden="true" /> : <NotebookPen size={14} aria-hidden="true" />}
      {state === 'saved' ? 'In your notes' : 'Save to notes'}
    </button>
  );
}
