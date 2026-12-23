import { useEffect, useRef, useState } from 'react';
import { ChevronDown, NotebookPen, Sparkles } from 'lucide-react';
import type { Study, StudyPaper } from '../../api/client';
import { useApp } from '../../lib/store';
import { EmptyState, Spinner } from '../../lib/ui';
import NoteEditor from './NoteEditor';

/**
 * Every note of the study in one place: the synthesis for the whole gap, then one note per
 * paper in reading order.
 */
export default function StudyNotes({
  study,
  focusPaperId,
  onFocusHandled,
  onSaveOverview,
  onSavePaperNote,
  onDraft,
}: {
  study: Study;
  /** Paper whose note should be opened and scrolled to (from "Notes" in the reading plan). */
  focusPaperId: string | null;
  onFocusHandled: () => void;
  onSaveOverview: (text: string) => Promise<void>;
  onSavePaperNote: (paperId: string, text: string) => Promise<void>;
  onDraft: (paperIds: string[]) => void;
}) {
  const { job, settings } = useApp();
  const papers = [...study.papers].sort((a, b) => a.position - b.position);
  const [open, setOpen] = useState<Set<string>>(() => new Set(papers.filter((p) => p.note.trim()).map((p) => p.paper_id)));
  const drafting = job?.kind === 'study_notes';
  const llmReady = settings?.meta.llm_ready ?? true;
  const without = papers.filter((p) => !p.note.trim());

  useEffect(() => {
    if (!focusPaperId) return;
    setOpen((prev) => new Set(prev).add(focusPaperId));
    const timer = window.setTimeout(() => {
      document.getElementById(`note-${focusPaperId}`)?.scrollIntoView({ block: 'start', behavior: 'smooth' });
      onFocusHandled();
    }, 80);
    return () => window.clearTimeout(timer);
  }, [focusPaperId, onFocusHandled]);

  // A draft that arrives for a collapsed note opens it, so the new text is seen.
  const seen = useRef(new Map(papers.map((p) => [p.paper_id, p.note])));
  useEffect(() => {
    const changed = study.papers.filter((p) => p.note.trim() && !(seen.current.get(p.paper_id) ?? '').trim()).map((p) => p.paper_id);
    seen.current = new Map(study.papers.map((p) => [p.paper_id, p.note]));
    if (changed.length > 0) setOpen((prev) => new Set([...prev, ...changed]));
  }, [study.papers]);

  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-5">
      <section className="card p-4" aria-label="Synthesis">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <NotebookPen size={16} aria-hidden="true" />
          Synthesis
        </h3>
        <p className="mb-3 mt-1 text-[13px] leading-relaxed text-ink-2">
          Your own picture of this gap: what is established, what is contested, what nobody has done, and what you would try. Answers
          you save from the tutor can be added here.
        </p>
        <NoteEditor
          id="note-synthesis"
          label="Synthesis notes"
          value={study.overview_note}
          onSave={onSaveOverview}
          placeholder={'## What is established\n\n## What is contested\n\n## What is missing\n\n## What I would try'}
          minHeight={220}
        />
      </section>

      {papers.length === 0 ? (
        <EmptyState icon={<NotebookPen size={22} aria-hidden="true" />} title="No papers to take notes on yet">
          Build the reading plan first. Each paper on it gets its own note here.
        </EmptyState>
      ) : (
        <section aria-label="Notes per paper">
          <header className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-ink">Notes per paper</h3>
            <span className="text-xs text-ink-3">
              {papers.length - without.length} of {papers.length} have notes
            </span>
            {without.length > 0 && (
              <button
                type="button"
                className="btn btn-outline ml-auto"
                disabled={job !== null || !llmReady}
                title={!llmReady ? 'Drafting needs an LLM API key' : 'Writes a first draft for every paper that has no notes yet. Papers with notes are left alone.'}
                onClick={() => onDraft(without.map((p) => p.paper_id))}
              >
                {drafting ? <Spinner size={15} /> : <Sparkles size={15} aria-hidden="true" />}
                {drafting ? 'Drafting…' : `Draft notes with AI (${without.length})`}
              </button>
            )}
          </header>
          <ul className="space-y-2">
            {papers.map((p) => (
              <PaperNote
                key={p.paper_id}
                paper={p}
                open={open.has(p.paper_id)}
                onToggle={() => toggle(p.paper_id)}
                onSave={(text) => onSavePaperNote(p.paper_id, text)}
                onDraft={() => onDraft([p.paper_id])}
                canDraft={job === null && llmReady}
              />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function PaperNote({
  paper,
  open,
  onToggle,
  onSave,
  onDraft,
  canDraft,
}: {
  paper: StudyPaper;
  open: boolean;
  onToggle: () => void;
  onSave: (text: string) => Promise<void>;
  onDraft: () => void;
  canDraft: boolean;
}) {
  const { openPaper } = useApp();
  const has = paper.note.trim().length > 0;
  return (
    <li id={`note-${paper.paper_id}`} className="card scroll-mt-3 overflow-hidden">
      <button type="button" className="tap-row flex w-full items-center gap-2.5 px-3 py-2.5 text-left hover:bg-surface-alt" onClick={onToggle} aria-expanded={open}>
        <ChevronDown size={14} className={`shrink-0 text-ink-3 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-semibold text-ink">{paper.title}</span>
          <span className="block text-xs text-ink-2">{[paper.authors_short, paper.year].filter(Boolean).join(' · ')}</span>
        </span>
        <span className={`badge shrink-0 ${has ? 'bg-teal/15 text-ink' : 'bg-surface-alt text-ink-3'}`}>{has ? 'Notes' : 'Empty'}</span>
      </button>
      {/* Kept mounted once opened so unsaved text survives collapsing. */}
      <div hidden={!open} className="border-t border-line p-3">
        {open || has ? (
          <>
            <NoteEditor
              id={`note-editor-${paper.paper_id}`}
              label={`Notes on ${paper.title}`}
              value={paper.note}
              onSave={onSave}
              placeholder="What it claims, how it gets there, what you doubt, and how it bears on the gap."
            />
            {paper.also_in.length > 0 && (
              <p className="mt-1.5 text-xs leading-relaxed text-ink-3">
                These notes belong to the paper, so they are the same in {paper.also_in.map((s) => `“${s.title}”`).join(', ')}.
              </p>
            )}
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn btn-ghost"
                disabled={!canDraft}
                title="Writes a draft from the paper. If this note already has text, the draft is added below it."
                onClick={onDraft}
              >
                <Sparkles size={15} aria-hidden="true" />
                Draft with AI
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => openPaper(paper.paper_id)}>
                Open paper
              </button>
            </div>
          </>
        ) : null}
      </div>
    </li>
  );
}
