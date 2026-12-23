import { useState, type FormEvent } from 'react';
import { BookCopy, BookOpen, CheckCircle2, Circle, CircleDot, FileText, GraduationCap, ListChecks, NotebookPen, Plus, RefreshCw, Sparkles, TableProperties, Trash2 } from 'lucide-react';
import type { ReadingDepth, ReadingStage, ReadingStatus, Study, StudyLevel, StudyPaper } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { fmtCompact } from '../../lib/format';
import { useApp } from '../../lib/store';
import { EmptyState, Spinner } from '../../lib/ui';
import { JobCard } from '../ideas/shared';

const STAGES: { id: ReadingStage; title: string; hint: string }[] = [
  { id: 'foundations', title: 'Foundations', hint: 'What this niche builds on' },
  { id: 'core', title: 'Core methods and state of the art', hint: 'The main approaches and the best current results' },
  { id: 'frontier', title: 'Recent advances', hint: 'What the last year or so changed' },
  { id: 'evaluation', title: 'Benchmarks, surveys and critiques', hint: 'How the work is measured, and where it is questioned' },
  { id: 'context', title: 'Context', hint: 'Adjacent work worth a skim' },
];

/** The same five stages mean something wider when the study is of the whole field. */
const FIELD_STAGES: Partial<Record<ReadingStage, { title: string; hint: string }>> = {
  foundations: { title: 'The papers that changed the field', hint: 'Each introduced an idea the rest is built on, in the order the ideas arrived' },
  core: { title: 'The main lines of work today', hint: 'The papers that best stand for each important sub-problem' },
  frontier: { title: 'Open fronts and trends', hint: 'Where the field is open and what is moving fastest' },
  evaluation: { title: 'Surveys and benchmarks', hint: 'The overview' },
};

const PLAN_INTRO: Record<StudyLevel, string> = {
  gap: 'ResearchOS searches this gap in depth, screens the candidates and keeps only the papers you need to master it: foundations, the state of the art, recent advances and the critiques. The size follows the gap, usually between ten and twenty-five papers and never more than thirty.',
  subproblem:
    'ResearchOS searches this sub-problem in depth and keeps the papers that changed its direction, the ones that define its open gaps, and the fastest-moving recent lines, rather than every method. Never more than thirty papers.',
  field:
    'This plan tells the story of the whole field: the papers that changed it, the main lines of work today, and where it is open and moving. It is made from what the papers in your map build on and from the frontier scan’s sub-problems and gaps, so scan the frontier first for the best plan. Usually twelve to twenty-two papers.',
};

const DEPTH: Record<ReadingDepth, { label: string; cls: string; hint: string }> = {
  deep: { label: 'Deep read', cls: 'bg-accent/20 text-ink', hint: 'Read closely, including method and experiments' },
  read: { label: 'Read', cls: 'bg-teal/15 text-ink', hint: 'Read normally' },
  skim: { label: 'Skim', cls: 'bg-surface-alt text-ink-2', hint: 'Abstract, figures and conclusion are enough' },
};

const NEXT_STATUS: Record<ReadingStatus, ReadingStatus> = { todo: 'reading', reading: 'done', done: 'todo' };
const STATUS_LABEL: Record<ReadingStatus, string> = { todo: 'To read', reading: 'Reading', done: 'Done' };

export default function ReadingPlan({
  study,
  onBuild,
  onStatus,
  onExplain,
  onNotes,
  onRemove,
  onAdd,
}: {
  study: Study;
  onBuild: () => void;
  onStatus: (paper: StudyPaper, status: ReadingStatus) => void;
  onExplain: (paper: StudyPaper) => void;
  onNotes: (paper: StudyPaper) => void;
  onRemove: (paper: StudyPaper) => void;
  onAdd: (identifier: string) => Promise<boolean>;
}) {
  const { job, cancelJob, settings, setSettingsOpen } = useApp();
  const planning = job?.kind === 'study_plan';
  const llmReady = settings?.meta.llm_ready ?? true;
  const papers = [...study.papers].sort((a, b) => a.position - b.position);

  if (!study.planned && papers.length === 0) {
    return (
      <div className="space-y-4">
        {planning && <JobCard title="Building the reading plan…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />}
        {!planning && (
          <EmptyState
            icon={<ListChecks size={24} aria-hidden="true" />}
            title="No reading plan yet"
            action={
              <>
                <button type="button" className="btn btn-accent" disabled={job !== null} onClick={onBuild}>
                  <Sparkles size={16} aria-hidden="true" />
                  Build the reading plan
                </button>
                {!llmReady && (
                  <button type="button" className="btn btn-outline" onClick={() => setSettingsOpen(true)}>
                    Add an API key
                  </button>
                )}
              </>
            }
          >
            {PLAN_INTRO[study.level] ?? PLAN_INTRO.gap} It then fetches and reads them so the matrix and the tutor are ready. Expect a few
            minutes.{job && !planning ? ' Another job is running; start this when it has finished.' : ''}
          </EmptyState>
        )}
        <AddPaper onAdd={onAdd} />
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {planning && <JobCard title="Building the reading plan…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />}

      <section className="rounded-xl border border-line bg-surface-alt/50 p-3.5" aria-label="About this plan">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-[14rem] flex-1 space-y-1.5">
            <p className="text-[13px] font-semibold text-ink">
              {papers.length} paper{papers.length === 1 ? '' : 's'}
              {study.candidates_considered > 0 && `, chosen from ${study.candidates_considered} screened`}
            </p>
            {study.plan_rationale && <p className="text-[13px] leading-relaxed text-ink-2">{study.plan_rationale}</p>}
            {study.not_covered && (
              <p className="text-[13px] leading-relaxed text-ink-2">
                <span className="font-semibold text-ink">Left out: </span>
                {study.not_covered}
              </p>
            )}
            {study.queries.length > 0 && (
              <p className="flex flex-wrap items-center gap-1 text-xs text-ink-3">
                Searched:
                {study.queries.map((q) => (
                  <code key={q} className="rounded bg-surface px-1.5 py-0.5 text-[11px] text-ink-2">
                    {q}
                  </code>
                ))}
              </p>
            )}
          </div>
          <button
            type="button"
            className="btn btn-outline shrink-0"
            disabled={job !== null}
            onClick={() => {
              if (window.confirm('Rebuild the reading plan? The gap is searched again and the selection may change.')) onBuild();
            }}
          >
            {planning ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
            Rebuild
          </button>
        </div>
      </section>

      {STAGES.map((base) => {
        const stage = { ...base, ...(study.level === 'field' ? FIELD_STAGES[base.id] : undefined) };
        const list = papers.filter((p) => p.stage === stage.id);
        if (list.length === 0) return null;
        const done = list.filter((p) => p.status === 'done').length;
        return (
          <section key={stage.id} aria-label={stage.title}>
            <header className="mb-2 flex flex-wrap items-baseline gap-x-2">
              <h3 className="text-sm font-semibold text-ink">{stage.title}</h3>
              <span className="text-xs text-ink-3">
                {stage.hint} · {done}/{list.length} read
              </span>
            </header>
            <ol className="space-y-2">
              {list.map((p) => (
                <PlanRow key={p.paper_id} paper={p} studyId={study.id} onStatus={onStatus} onExplain={onExplain} onNotes={onNotes} onRemove={onRemove} />
              ))}
            </ol>
          </section>
        );
      })}

      <AddPaper onAdd={onAdd} />
    </div>
  );
}

function PlanRow({
  paper,
  studyId,
  onStatus,
  onExplain,
  onNotes,
  onRemove,
}: {
  paper: StudyPaper;
  studyId: string;
  onStatus: (paper: StudyPaper, status: ReadingStatus) => void;
  onExplain: (paper: StudyPaper) => void;
  onNotes: (paper: StudyPaper) => void;
  onRemove: (paper: StudyPaper) => void;
}) {
  const { openPaper, openReader } = useApp();
  const depth = DEPTH[paper.depth] ?? DEPTH.read;
  const next = NEXT_STATUS[paper.status];
  const StatusIcon = paper.status === 'done' ? CheckCircle2 : paper.status === 'reading' ? CircleDot : Circle;
  const meta = [paper.authors_short, paper.year, paper.venue, paper.citation_count > 0 ? `${fmtCompact(paper.citation_count)} citations` : ''].filter(Boolean).join(' · ');

  return (
    <li className={`card flex gap-3 p-3 ${paper.status === 'done' ? 'opacity-80' : ''}`}>
      <button
        type="button"
        className="icon-btn mt-0.5 shrink-0"
        style={{ color: paper.status === 'done' ? BRAND.green : paper.status === 'reading' ? BRAND.accent : undefined }}
        aria-label={`${STATUS_LABEL[paper.status]}. Mark “${paper.title}” as ${STATUS_LABEL[next].toLowerCase()}.`}
        title={`${STATUS_LABEL[paper.status]} · tap for ${STATUS_LABEL[next].toLowerCase()}`}
        onClick={() => onStatus(paper, next)}
      >
        <StatusIcon size={20} aria-hidden="true" />
      </button>
      <div className="min-w-0 flex-1">
        <button
          type="button"
          className={`text-left text-[14px] font-semibold leading-snug text-link hover:underline ${paper.status === 'done' ? 'line-through decoration-ink-3/60' : ''}`}
          onClick={() => openPaper(paper.paper_id)}
        >
          {paper.title}
        </button>
        {meta && <div className="mt-0.5 text-xs text-ink-2">{meta}</div>}
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          <span className={`badge ${depth.cls}`} title={depth.hint}>
            {depth.label}
          </span>
          {paper.pdf_status === 'parsed' ? (
            <span className="badge bg-teal/15 text-ink" title="The full text is parsed: the tutor and the matrix can use it">
              <FileText size={11} aria-hidden="true" />
              Full text
            </span>
          ) : (
            <span className="badge bg-gold/20 text-ink" title="No full text yet: open the paper to attach a PDF you have access to">
              <FileText size={11} aria-hidden="true" />
              Abstract only
            </span>
          )}
          {paper.has_matrix && (
            <span className="badge bg-surface-alt text-ink-2">
              <TableProperties size={11} aria-hidden="true" />
              In matrix
            </span>
          )}
          {paper.also_in.length > 0 && (
            <span
              className="badge bg-surface-alt text-ink-2"
              title={`Also on the plan of:\n${paper.also_in.map((s) => `${s.title} (${s.workspace_name})`).join('\n')}\n\nWhether you have read it, and your notes on it, are shared with ${paper.also_in.length === 1 ? 'that study' : 'those studies'}.`}
            >
              <BookCopy size={11} aria-hidden="true" />
              Also in {paper.also_in.length} other {paper.also_in.length === 1 ? 'study' : 'studies'}
            </span>
          )}
          {paper.note.trim() && (
            <span className="badge bg-surface-alt text-ink-2">
              <NotebookPen size={11} aria-hidden="true" />
              Notes
            </span>
          )}
          {paper.added_by === 'user' && <span className="badge bg-surface-alt text-ink-2">Added by you</span>}
        </div>
        {paper.why && (
          <p className="mt-2 text-[13px] leading-relaxed text-ink">
            <span className="font-semibold">Why: </span>
            {paper.why}
          </p>
        )}
        {paper.look_for && (
          <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
            <span className="font-semibold text-ink">Look for: </span>
            {paper.look_for}
          </p>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-1">
          <button type="button" className="btn btn-primary" onClick={() => openReader(paper.paper_id, studyId)} title="Open the PDF with the three-pass guide, a tutor beside the page, and tools to highlight and write">
            <BookOpen size={15} aria-hidden="true" />
            Study
          </button>
          <button type="button" className="btn btn-outline" onClick={() => onExplain(paper)}>
            <GraduationCap size={15} aria-hidden="true" />
            Explain
          </button>
          <button type="button" className="btn btn-ghost" onClick={() => onNotes(paper)}>
            <NotebookPen size={15} aria-hidden="true" />
            Notes
          </button>
          <button
            type="button"
            className="icon-btn ml-auto"
            aria-label={`Remove “${paper.title}” from the plan`}
            title="Remove from the plan"
            onClick={() => {
              if (window.confirm(`Remove “${paper.title}” from this reading plan?${paper.note.trim() ? ' Its notes in this study are removed too.' : ''}`)) onRemove(paper);
            }}
          >
            <Trash2 size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
    </li>
  );
}

function AddPaper({ onAdd }: { onAdd: (identifier: string) => Promise<boolean> }) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const identifier = value.trim();
    if (!identifier || busy) return;
    setBusy(true);
    try {
      if (await onAdd(identifier)) setValue('');
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="rounded-xl border border-dashed border-line p-3">
      <label htmlFor="study-add-paper" className="field-label">
        Add a paper to this plan
      </label>
      <div className="flex flex-wrap gap-2">
        <input
          id="study-add-paper"
          className="field min-w-[14rem] flex-1"
          placeholder="DOI, arXiv ID or link, or the exact title"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
        <button type="submit" className="btn btn-outline" disabled={busy || !value.trim()}>
          {busy ? <Spinner size={15} /> : <Plus size={15} aria-hidden="true" />}
          Add
        </button>
      </div>
    </form>
  );
}
