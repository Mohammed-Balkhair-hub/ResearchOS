import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ClipboardCopy, Lightbulb, Radar, RefreshCw, Swords, Trash2 } from 'lucide-react';
import { api, type Idea, type IdeaBatch, type IdeaCritique, type IdeaRoute, type IdeaSpark, type JobOptions, type PriorWork } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { copyText, relTime, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { ErrorState, LoadingState, Spinner } from '../../lib/ui';
import { AskIdeas, JobCard } from './shared';

const ROUTE: Record<IdeaRoute, string> = {
  dissolve: 'Poses the problem differently',
  invert: 'Drops a shared belief',
  port: 'Carries a mechanism over',
  collapse: 'Collapses a trade-off',
  derive: 'Replaces a heuristic by a derivation',
  // Ideas proposed before the routes were split:
  transfer: 'Borrows a mechanism',
  drop_assumption: 'Drops a shared assumption',
  reconcile: 'Reconciles a trade-off',
  measure: 'Makes the gap measurable',
  other: '',
};

/** The sparks worth a chip: the ones that make an idea non-obvious. The key papers it builds on are listed under Details. */
const SPARK_CHIP: Partial<Record<IdeaSpark['kind'], (s: IdeaSpark) => string>> = {
  outside: (s) => s.label,
  belief: () => 'Drops a belief of the field',
  tension: () => 'From a disagreement',
  map: () => 'From another community',
  solved: (s) => s.label,
  angle: () => 'Research move',
  results: () => 'From compared results',
};

const VERDICT: Record<IdeaCritique['verdict'], { label: string; color: string; ink: string }> = {
  promising: { label: 'Promising', color: BRAND.green, ink: '#102A3A' },
  needs_work: { label: 'Needs work', color: BRAND.gold, ink: '#102A3A' },
  already_done: { label: 'Already done', color: BRAND.coral, ink: '#FFFFFF' },
  fatally_flawed: { label: 'Fatally flawed', color: BRAND.coral, ink: '#FFFFFF' },
};

type Novelty = 'clear' | 'close' | 'weak';

const NOVELTY: Record<Novelty, { label: string; color: string; hint: string }> = {
  clear: { label: 'No close work found', color: BRAND.green, hint: 'A search for papers that already do this found none that does even part of it.' },
  close: { label: 'Others are close', color: BRAND.accent, hint: 'The search found papers that do part of this. Read them before you start.' },
  weak: { label: 'Weak search', color: '#8FA3B0', hint: 'The search read too few papers to say whether this has been done. Search for it yourself.' },
};

function noveltyOf(idea: Idea): Novelty {
  if (idea.check.thin || idea.check.verdict === 'unchecked') return 'weak';
  return idea.check.verdict === 'partly_done' ? 'close' : 'clear';
}

function NoveltyChip({ idea }: { idea: Idea }) {
  const kind = noveltyOf(idea);
  const n = NOVELTY[kind];
  const hollow = kind === 'weak';
  return (
    <span
      className="badge shrink-0"
      style={{ background: hollow ? 'transparent' : `${n.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${n.color}${hollow ? 'B3' : '80'}` }}
      title={n.hint}
    >
      <span className="h-2 w-2 rounded-full" style={hollow ? { boxShadow: `inset 0 0 0 1.5px ${n.color}` } : { background: n.color }} aria-hidden="true" />
      {n.label}
    </span>
  );
}

function ideaAsMarkdown(idea: Idea): string {
  const closest = idea.check.closest.map((p) => `- ${p.title}${p.year ? ` (${p.year})` : ''}${p.overlap ? `: ${p.overlap}` : ''}`);
  return [
    `# ${idea.title}`,
    '',
    ...(idea.insight ? [`**Insight:** ${idea.insight}`, ''] : []),
    idea.pitch,
    '',
    `**The gap it addresses:** ${idea.gap}`,
    '',
    `**Mechanism:** ${idea.mechanism}`,
    '',
    `**Why it could work:** ${idea.why_it_could_work}`,
    '',
    `**Why it has not been done:** ${idea.why_not_done}`,
    '',
    `**First experiment:** ${idea.experiment}`,
    '',
    `**Main risk:** ${idea.risk}`,
    '',
    `**What would kill it:** ${idea.kill}`,
    '',
    `**Search for existing work:** ${idea.check.screened} papers read. ${idea.check.note}`,
    ...(idea.check.difference ? ['', `**What it adds over the closest work:** ${idea.check.difference}`] : []),
    ...(closest.length ? ['', '**Closest existing work:**', ...closest] : []),
    ...(idea.correspondence ? ['', `**Correspondence:** ${idea.correspondence}`] : []),
    ...(idea.claim ? ['', `**Claim:** ${idea.claim}`] : []),
    ...(idea.review?.objection
      ? ['', `**Reviewer's strongest objection (${idea.review.severity}):** ${idea.review.objection}`, ...(idea.review.revised ? [`**What was changed to answer it:** ${idea.review.change}`] : [])]
      : []),
    ...((idea.sparks ?? []).length ? ['', '**What it was made of:**', ...(idea.sparks ?? []).map((sp) => `- ${sp.label}: ${sp.title ?? ''}`)] : []),
    '',
  ].join('\n');
}

/**
 * Ideas proposed on demand for a gap, a sub-problem or a study. Each one was searched for in the
 * literature before it is shown; the ones a paper already does are listed apart, with that paper.
 */
export default function IdeasSection({
  batches,
  error,
  onRetry,
  onChanged,
  onAsk,
  onOpenReport,
  onGoToFrontier,
  focusId,
  visible,
}: {
  batches: IdeaBatch[] | null;
  error: string | null;
  onRetry: () => void;
  /** A batch or an idea was removed. */
  onChanged: () => void;
  /** Ask for ideas again for the same gap, sub-problem or study. */
  onAsk: (options: JobOptions) => void;
  onOpenReport: (critiqueId: string) => void;
  onGoToFrontier: () => void;
  /** The batch that just arrived: scrolled into view, once, when the section is on screen. */
  focusId: string | null;
  visible: boolean;
}) {
  const { currentId, job, cancelJob, startJob, reportError, toast } = useApp();
  const running = job?.kind === 'ideas';
  const focusRef = useRef<HTMLElement | null>(null);

  const shownRef = useRef<string | null>(null);

  useEffect(() => {
    if (!visible || !focusId || shownRef.current === focusId || !focusRef.current) return;
    shownRef.current = focusId;
    focusRef.current.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }, [focusId, batches, visible]);

  const remove = async (batch: IdeaBatch, idea?: Idea) => {
    if (!currentId) return;
    if (!window.confirm(idea ? 'Delete this idea?' : 'Delete these ideas?')) return;
    try {
      await api.deleteIdeas(currentId, batch.id, idea?.id);
      onChanged();
    } catch (err) {
      reportError(err);
    }
  };

  const copy = async (idea: Idea) => {
    if (await copyText(ideaAsMarkdown(idea))) toast('success', 'Idea copied.');
    else toast('warn', 'Copying is blocked here.');
  };

  const again = (batch: IdeaBatch): JobOptions =>
    batch.origin.kind === 'study' && batch.origin.study_id
      ? { study_id: batch.origin.study_id }
      : { subproblem_id: batch.origin.subproblem_id ?? undefined, gap: batch.origin.kind === 'gap' ? batch.origin.gaps[0]?.point : undefined };
  const rejected = (batch: IdeaBatch) => batch.dropped.filter((d) => d.reason && d.reason !== 'done').length;

  if (error && !batches) return <ErrorState title="Could not load the ideas" message={error} onRetry={onRetry} className="!min-h-[160px]" />;
  if (!batches) return <LoadingState label="Loading ideas…" className="!min-h-[160px]" />;

  return (
    <div className="space-y-4">
      {running && <JobCard title="Proposing ideas, searching for each and reviewing them…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />}

      {batches.length === 0 && !running && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-line p-3">
          <Lightbulb size={18} className="shrink-0 text-ink-2" aria-hidden="true" />
          <p className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink-2">
            <span className="font-semibold text-ink">Ideas are proposed when you ask for them.</span> Use <span className="font-medium text-ink">Ideas</span> on a gap in
            the Frontier section, or inside a study, where your notes are used too. Four routes are tried, each idea is searched for in the literature and read by a
            tough reviewer, and the ones a paper already does are dropped.
          </p>
          <button type="button" className="btn btn-outline shrink-0" onClick={onGoToFrontier}>
            <Radar size={15} aria-hidden="true" />
            Go to the frontier
          </button>
        </div>
      )}

      {batches.map((batch) => {
        const first = batch.origin.gaps[0];
        const heading =
          batch.origin.kind === 'study'
            ? batch.origin.study_title
            : batch.origin.kind === 'subproblem'
              ? batch.origin.subproblem_name
              : first?.title || truncate(first?.point ?? 'A gap', 110);
        const about =
          batch.origin.kind === 'study' ? 'From your study, using your notes' : batch.origin.kind === 'subproblem' ? 'For this sub-problem’s strongest gaps' : batch.origin.subproblem_name;
        return (
          <section key={batch.id} ref={batch.id === focusId ? focusRef : undefined} className="card overflow-hidden" aria-label={`Ideas for ${heading}`}>
            <header className="flex flex-wrap items-start gap-x-3 gap-y-2 px-3 py-2.5">
              <div className="flex min-w-[14rem] flex-1 items-start gap-2">
                <Lightbulb size={16} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
                <div className="min-w-0">
                  <h2 className="text-sm font-semibold leading-snug text-ink">{heading}</h2>
                  <p className="text-xs leading-relaxed text-ink-2">
                    {about}
                    {batch.origin.resources === 'light' && ' · no GPU needed'}
                    {` · ${batch.candidates} proposed, ${batch.ideas.length} kept`}
                    {batch.dropped.length - rejected(batch) > 0 && `, ${batch.dropped.length - rejected(batch)} already done`}
                    {rejected(batch) > 0 && `, ${rejected(batch)} rejected in review`}
                    {` · ${relTime(batch.created_at)}`}
                  </p>
                </div>
              </div>
              <div className="flex shrink-0 gap-1.5">
                <AskIdeas
                  className="btn btn-ghost"
                  disabled={job !== null}
                  title={job ? 'Another job is running.' : 'Propose more ideas for this. The earlier ones are kept and the new ones go somewhere else.'}
                  onAsk={(resources) => onAsk({ ...again(batch), resources })}
                >
                  <RefreshCw size={15} aria-hidden="true" />
                  <span className="hidden sm:inline">Propose more</span>
                </AskIdeas>
                <button type="button" className="icon-btn" onClick={() => void remove(batch)} aria-label="Delete these ideas" title="Delete these ideas">
                  <Trash2 size={16} aria-hidden="true" />
                </button>
              </div>
            </header>
            <div className="space-y-2 border-t border-line p-3">
              {batch.analysis?.root_cause && (
                <Fold label="How the gap was read before proposing">
                  <dl className="space-y-2 text-[13px] leading-relaxed">
                    <Part label="Why the gap exists">{batch.analysis.root_cause}</Part>
                    <Part label="The wider problem it is an instance of">{batch.analysis.general_problem}</Part>
                    <Part label="The same problem in neutral words">{batch.analysis.abstract_problem}</Part>
                    <Part label="What would make it disappear">{batch.analysis.dissolve}</Part>
                    {batch.analysis.beliefs.length > 0 && (
                      <Part label="Beliefs the field shares">
                        <ul className="list-disc space-y-0.5 pl-4">
                          {batch.analysis.beliefs.map((b, i) => (
                            <li key={i}>
                              {b.belief}
                              {b.if_false && <span className="text-ink-2"> If false: {b.if_false}</span>}
                            </li>
                          ))}
                        </ul>
                      </Part>
                    )}
                    {batch.analysis.analogues.length > 0 && (
                      <Part label="The same problem in other disciplines">
                        <ul className="list-disc space-y-1 pl-4">
                          {batch.analysis.analogues.map((a, i) => (
                            <li key={i}>
                              <span className="font-medium">{a.field}:</span> {a.problem} <span className="text-ink-2">Solved there by: {a.mechanism}</span>
                              {a.paper &&
                                (a.paper.url ? (
                                  <a href={a.paper.url} target="_blank" rel="noopener noreferrer" className="block text-xs text-link hover:underline">
                                    {truncate(a.paper.title, 100)}
                                    {a.paper.year ? ` (${a.paper.year})` : ''}
                                  </a>
                                ) : (
                                  <span className="block text-xs text-ink-3">{truncate(a.paper.title, 100)}</span>
                                ))}
                            </li>
                          ))}
                        </ul>
                      </Part>
                    )}
                  </dl>
                </Fold>
              )}
              {batch.ideas.length === 0 ? (
                <p className="text-[13px] leading-relaxed text-ink-2">
                  No idea proposed here survived the search and the review. That is worth knowing: see why below, then ask again or study the gap first.
                </p>
              ) : (
                <ul className="space-y-2">
                  {batch.ideas.map((idea) => (
                    <IdeaCard
                      key={idea.id}
                      idea={idea}
                      showGap={batch.origin.gaps.length > 1}
                      light={batch.origin.resources === 'light'}
                      canRun={job === null}
                      testing={job?.kind === 'critique'}
                      onStress={() => void startJob('critique', { batch_id: batch.id, idea_id: idea.id })}
                      onOpenReport={onOpenReport}
                      onCopy={() => void copy(idea)}
                      onDelete={() => void remove(batch, idea)}
                    />
                  ))}
                </ul>
              )}
              {batch.dropped.length > 0 && (
                <Fold label="Dropped, and why" count={batch.dropped.length}>
                  <ul className="space-y-2">
                    {batch.dropped.map((d, i) => (
                      <li key={i} className="text-xs leading-relaxed text-ink-2">
                        <span className="text-[13px] text-ink-2 line-through decoration-ink-3">{d.title}</span>
                        {d.done_by ? (
                          <span className="mt-0.5 flex gap-1.5">
                            <span className="shrink-0 text-ink-3">Already done by</span>
                            <span className="min-w-0">
                              <PaperRef paper={d.done_by} />
                              {(d.done_by.overlap || d.note) && <span className="block">{d.done_by.overlap || d.note}</span>}
                            </span>
                          </span>
                        ) : (
                          <span className="mt-0.5 block">
                            <span className="text-ink-3">{d.reason === 'evaluation' ? 'It evaluates instead of proposing a method: ' : 'Rejected in review: '}</span>
                            {d.note}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                </Fold>
              )}
              {(batch.outranked?.length ?? 0) > 0 && (
                <p className="text-xs leading-relaxed text-ink-3" title={batch.outranked?.join('\n')}>
                  {batch.outranked?.length} more passed the search and the review but ranked below these.
                </p>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function PaperRef({ paper }: { paper: PriorWork }) {
  const { openPaper } = useApp();
  const label = `${truncate(paper.title, 90)}${paper.year ? ` (${paper.year})` : ''}`;
  if (paper.paper_id) {
    return (
      <button type="button" className="text-left text-link hover:underline" onClick={() => openPaper(paper.paper_id)}>
        {label}
      </button>
    );
  }
  if (paper.url) {
    return (
      <a href={paper.url} target="_blank" rel="noopener noreferrer" className="text-link hover:underline">
        {label}
      </a>
    );
  }
  return <span>{label}</span>;
}

function Fold({ label, count, children }: { label: string; count?: number; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div>
      <button
        type="button"
        className="tap-row flex items-center gap-1.5 text-[13px] font-medium text-ink-2 hover:text-ink"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={id}
      >
        <ChevronDown size={14} className={`shrink-0 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        {label}
        {count !== undefined && <span className="font-normal text-ink-3">{count}</span>}
      </button>
      {open && (
        <div id={id} className="mt-2 pl-5">
          {children}
        </div>
      )}
    </div>
  );
}

function Part({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="section-title mb-0.5">{label}</dt>
      <dd className="text-[13px] leading-relaxed text-ink">{children}</dd>
    </div>
  );
}

/** One idea: how the search for it went, its title and pitch, and the rest on request. */
function IdeaCard({
  idea,
  showGap,
  light,
  canRun,
  testing,
  onStress,
  onOpenReport,
  onCopy,
  onDelete,
}: {
  idea: Idea;
  /** The batch covers several gaps: say which one this idea attacks. */
  showGap: boolean;
  /** Asked for without a GPU: the first test is a check a laptop can run. */
  light: boolean;
  canRun: boolean;
  testing: boolean;
  onStress: () => void;
  onOpenReport: (critiqueId: string) => void;
  onCopy: () => void;
  onDelete: () => void;
}) {
  const [details, setDetails] = useState(false);
  const id = useId();
  const kind = noveltyOf(idea);
  const facts = [
    ROUTE[idea.route],
    `${idea.check.screened} paper${idea.check.screened === 1 ? '' : 's'} searched`,
    kind === 'close' ? `${idea.check.closest.length || 'some'} come${idea.check.closest.length === 1 ? 's' : ''} close` : kind === 'clear' ? 'none come close' : 'too few to say',
  ].filter(Boolean);
  const verdict = idea.critique ? (VERDICT[idea.critique.verdict] ?? VERDICT.needs_work) : null;
  const sparks = idea.sparks ?? [];
  const chips = sparks.filter((sp) => SPARK_CHIP[sp.kind]);
  const review = idea.review ?? null;
  const scores =
    review && review.novelty !== null
      ? `novelty ${review.novelty}/5 · soundness ${review.soundness}/5 · significance ${review.significance}/5${review.simplicity ? ` · simplicity ${review.simplicity}/5` : ''}`
      : '';
  return (
    <li className="rounded-lg border border-line p-3">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <div className="min-w-[14rem] flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <NoveltyChip idea={idea} />
            <h3 className="text-sm font-semibold leading-snug text-ink">{idea.title}</h3>
          </div>
          {idea.insight && <p className="mt-1 text-[13px] font-medium leading-relaxed text-ink">{idea.insight}</p>}
          <p className="mt-1 text-[13px] leading-relaxed text-ink-2">{idea.pitch}</p>
          <p className="mt-1 text-xs text-ink-3">{facts.join(' · ')}</p>
          {(chips.length > 0 || review) && (
            <p className="mt-1.5 flex flex-wrap gap-1.5" aria-label="Where this idea came from and how it fared in review">
              {chips.map((sp) => (
                <span key={sp.tag} className="badge bg-surface-alt text-ink-2" title={sp.title ?? undefined}>
                  {SPARK_CHIP[sp.kind]?.(sp)}
                </span>
              ))}
              {review?.revised && (
                <span className="badge bg-surface-alt text-ink" title={`The reviewer objected: ${review.objection}\nWhat changed: ${review.change}`}>
                  Revised after review
                </span>
              )}
              {review?.patch && (
                <span className="badge bg-surface-alt text-ink-2" title="The reviewer read this as an existing system with something added, not a mechanism of its own.">
                  Extends an existing system
                </span>
              )}
              {review?.standing && (
                <span className="badge" style={{ background: `${BRAND.accent}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${BRAND.accent}80` }} title={review.objection}>
                  Objection stands
                </span>
              )}
              {review && !review.reviewed && <span className="badge bg-surface-alt text-ink-3">Not reviewed</span>}
            </p>
          )}
          {showGap && (
            <p className="mt-1 text-xs text-ink-3" title={idea.gap}>
              For the gap: <span className="text-ink-2">{idea.gap_title || truncate(idea.gap, 100)}</span>
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          <button type="button" className="btn btn-ghost" onClick={() => setDetails((v) => !v)} aria-expanded={details} aria-controls={id}>
            <ChevronDown size={15} className={`transition-transform ${details ? 'rotate-180' : ''}`} aria-hidden="true" />
            Details
          </button>
          {idea.critique ? (
            <button type="button" className="btn btn-outline" onClick={() => idea.critique && onOpenReport(idea.critique.id)}>
              <Swords size={15} aria-hidden="true" />
              Open the report
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-outline"
              disabled={!canRun}
              title={canRun ? 'A hostile reviewer searches for prior work and attacks the idea. It is told what the scan found next to it.' : 'Another job is running.'}
              onClick={onStress}
            >
              {testing ? <Spinner size={15} /> : <Swords size={15} aria-hidden="true" />}
              Stress-test
            </button>
          )}
        </div>
      </div>

      {idea.critique && verdict && (
        <p className="mt-2 flex flex-wrap items-start gap-x-2 gap-y-1 text-xs leading-relaxed text-ink-2">
          <span className="badge shrink-0" style={{ background: verdict.color, color: verdict.ink }}>
            Stress test: {verdict.label}
          </span>
          <span className="min-w-[12rem] flex-1">{truncate(idea.critique.summary, 260)}</span>
        </p>
      )}

      {details && (
        <div id={id} className="mt-3 border-t border-line pt-3">
          <dl className="grid gap-x-6 gap-y-3 lg:grid-cols-2">
            <Part label="Mechanism">{idea.mechanism}</Part>
            {idea.correspondence && <Part label="What maps to what">{idea.correspondence}</Part>}
            {idea.claim && <Part label="The claim">{idea.claim}</Part>}
            <Part label="Why it could work">{idea.why_it_could_work}</Part>
            <Part label="Why it has not been done">{idea.why_not_done}</Part>
            <Part label={light ? 'First check, on a laptop' : 'First experiment'}>{idea.experiment}</Part>
            <Part label="Main risk">{idea.risk}</Part>
            <Part label="What would kill it">{idea.kill}</Part>
          </dl>
          {review && review.reviewed && review.objection && (
            <div className="mt-3 rounded-lg border border-line p-2.5 text-xs leading-relaxed text-ink-2">
              <p>
                <span className="font-semibold text-ink">
                  {review.revised
                    ? 'The reviewer objected, and the core of the mechanism was changed once: '
                    : review.standing
                      ? review.kind === 'novelty'
                        ? 'A serious objection about novelty, left as it is rather than patched over: '
                        : 'A serious objection that is not answered: '
                      : 'The reviewer’s strongest objection: '}
                </span>
                {review.objection}
              </p>
              {review.trivial_baseline && (
                <p className="mt-1">
                  <span className="text-ink-3">A simpler method that might do as well: </span>
                  {review.trivial_baseline}
                </p>
              )}
              {review.revised && (
                <p className="mt-1">
                  <span className="text-ink-3">What was changed: </span>
                  {review.change}
                </p>
              )}
              {scores && <p className="mt-1 text-ink-3">The reviewer’s scores{review.revised ? ', before the change' : ''}: {scores}</p>}
            </div>
          )}
          {sparks.length > 0 && (
            <div className="mt-3 text-xs leading-relaxed text-ink-2">
              <p className="section-title mb-1">What it was made of</p>
              <ul className="space-y-0.5">
                {sparks.map((sp) => (
                  <li key={sp.tag} className="flex gap-1.5">
                    <span className="shrink-0 text-ink-3">{sp.label}:</span>
                    <span className="min-w-0">
                      {sp.paper_id || sp.url ? (
                        <PaperRef paper={{ title: sp.title ?? '', url: sp.url, year: sp.year, source: 'openalex', paper_id: sp.paper_id, overlap: '' }} />
                      ) : (
                        sp.title
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="mt-3 space-y-1.5 text-xs leading-relaxed text-ink-2">
            {!showGap && (
              <p>
                <span className="text-ink-3">The gap, precisely: </span>
                {idea.gap}
              </p>
            )}
            <p>
              <span className="font-semibold text-ink">
                {kind === 'weak'
                  ? idea.check.verdict === 'unchecked'
                    ? 'The search for existing work could not be judged.'
                    : `Only ${idea.check.screened} papers could be read for this.`
                  : `Searched ${idea.check.screened} papers for work that already does this.`}
              </span>{' '}
              {idea.check.note}
            </p>
            {idea.check.difference && (
              <p>
                <span className="text-ink-3">What it adds over the closest work: </span>
                {idea.check.difference}
              </p>
            )}
            {idea.check.closest.length > 0 && (
              <ul className="space-y-0.5">
                {idea.check.closest.map((c, i) => (
                  <li key={i} className="flex gap-1.5">
                    <span className="shrink-0 text-ink-3">Closest:</span>
                    <span className="min-w-0">
                      <PaperRef paper={c} />
                      {c.overlap && <span className="block">{c.overlap}</span>}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="mt-3 flex flex-wrap gap-1.5">
            <button type="button" className="btn btn-ghost" onClick={onCopy}>
              <ClipboardCopy size={15} aria-hidden="true" />
              Copy
            </button>
            <button type="button" className="btn btn-ghost" onClick={onDelete}>
              <Trash2 size={15} aria-hidden="true" />
              Delete
            </button>
          </div>
        </div>
      )}
    </li>
  );
}
