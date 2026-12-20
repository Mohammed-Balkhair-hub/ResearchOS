import { useEffect, useRef, useState } from 'react';
import { Check, CircleAlert, Eye, Pencil } from 'lucide-react';
import { Markdown } from '../../lib/Markdown';
import { useDebounced, Spinner } from '../../lib/ui';

type SaveState = 'idle' | 'saving' | 'saved' | 'error';

/**
 * A Markdown note with debounced autosave and a preview.
 *
 * `value` is what the server holds. Text can also arrive from elsewhere while the note is open
 * (an AI draft, an answer saved from the tutor). That never replaces what the user is typing:
 * when the editor has unsaved changes the new text is offered as "insert" instead.
 */
export default function NoteEditor({
  id,
  label,
  value,
  onSave,
  placeholder,
  minHeight = 160,
}: {
  id: string;
  label: string;
  value: string;
  onSave: (text: string) => Promise<void>;
  placeholder: string;
  minHeight?: number;
}) {
  const [draft, setDraft] = useState(value);
  const [state, setState] = useState<SaveState>('idle');
  const [preview, setPreview] = useState(false);
  const [incoming, setIncoming] = useState<string | null>(null);
  const server = useRef(value); // the last text known to be stored
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const saving = useRef(false);
  const dirty = draft !== server.current;

  const save = async (text: string) => {
    if (text === server.current) return;
    setState('saving');
    saving.current = true;
    try {
      await onSave(text);
      server.current = text;
      setState(draftRef.current === text ? 'saved' : 'idle');
    } catch {
      // Nothing was stored: the text stays in the editor, marked unsaved, with a retry.
      setState('error');
    } finally {
      saving.current = false;
    }
  };
  const debounced = useDebounced((text: string) => void save(text), 900);

  // The stored text changed underneath us.
  useEffect(() => {
    if (value === server.current) return;
    if (value === draftRef.current) {
      // Our own text coming back. While a save is still in flight it is only optimistic, so it
      // does not count as stored yet (a failed save must leave the editor dirty).
      if (!saving.current) server.current = value;
      return;
    }
    if (draftRef.current === server.current) {
      server.current = value;
      setDraft(value);
      return;
    }
    setIncoming(value);
  }, [value]);

  const insertIncoming = () => {
    if (incoming === null) return;
    // Usually the new text is the old note plus an addition: insert only the addition.
    const addition = incoming.startsWith(server.current) ? incoming.slice(server.current.length).trim() : incoming.trim();
    const next = draft.trim() ? `${draft.trimEnd()}\n\n${addition}\n` : `${addition}\n`;
    server.current = incoming;
    setIncoming(null);
    setDraft(next);
    debounced.run(next);
  };

  return (
    <div>
      {incoming !== null && (
        <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-teal/50 bg-teal/10 px-3 py-2 text-[13px] text-ink" role="status">
          <span className="min-w-0 flex-1">New text is ready for this note. Your unsaved changes were kept.</span>
          <button type="button" className="btn btn-primary" onClick={insertIncoming}>
            Insert
          </button>
          <button type="button" className="btn btn-ghost" onClick={() => setIncoming(null)}>
            Dismiss
          </button>
        </div>
      )}
      <div className="mb-1.5 flex items-center gap-2">
        <div className="inline-flex rounded-lg bg-surface-alt p-0.5" role="group" aria-label={`${label}: write or preview`}>
          <button type="button" className={`btn !min-h-[34px] !px-2.5 text-xs ${!preview ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`} aria-pressed={!preview} onClick={() => setPreview(false)}>
            <Pencil size={13} aria-hidden="true" />
            Write
          </button>
          <button type="button" className={`btn !min-h-[34px] !px-2.5 text-xs ${preview ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`} aria-pressed={preview} onClick={() => setPreview(true)}>
            <Eye size={13} aria-hidden="true" />
            Preview
          </button>
        </div>
        <span className="ml-auto flex items-center gap-1 text-xs text-ink-3" aria-live="polite">
          {state === 'saving' ? (
            <>
              <Spinner size={12} /> Saving…
            </>
          ) : state === 'error' ? (
            <span className="flex items-center gap-1 text-coral">
              <CircleAlert size={12} aria-hidden="true" /> Not saved
              <button type="button" className="underline" onClick={() => void save(draft)}>
                Retry
              </button>
            </span>
          ) : dirty ? (
            'Unsaved changes'
          ) : state === 'saved' ? (
            <>
              <Check size={12} aria-hidden="true" /> Saved
            </>
          ) : null}
        </span>
      </div>
      {preview ? (
        <div className="rounded-lg border border-line bg-surface p-3" style={{ minHeight }}>
          {draft.trim() ? <Markdown>{draft}</Markdown> : <p className="text-[13px] text-ink-3">Nothing written yet.</p>}
        </div>
      ) : (
        <textarea
          id={id}
          aria-label={label}
          className="field resize-y font-mono text-[13px] leading-relaxed"
          style={{ minHeight }}
          placeholder={placeholder}
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
            setState('idle');
            debounced.run(e.target.value);
          }}
          onBlur={() => debounced.flush()}
        />
      )}
    </div>
  );
}
