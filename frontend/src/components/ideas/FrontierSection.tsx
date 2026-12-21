import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { BookOpenCheck, ChevronDown, CircleCheck, CircleHelp, Layers, PenLine, Radar, RefreshCw, Scissors, SearchCheck, Sparkles, TriangleAlert } from 'lucide-react';
import { api, type FrontierData, type OpenBasis, type PriorWork, type RuledOutPoint, type StudySummary, type Subproblem, type SubproblemPoint } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { errorMessage, relTime, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { EmptyState, ErrorState, LoadingState, Spinner } from '../../lib/ui';
import { JobCard, PriorWorkList, STAGE, StageBadge } from './shared';

export type StartStudy = (body: { subproblem_id?: string; focus?: string }) => Promise<void>;

/**
 * The frontier: the field split into sub-problems, each measured for maturity, with what is
 * solved and what is still open. Every open aspect can become a study.
 */
export default function FrontierSection({
  studies,
  onStartStudy,
  starting,
  needsKey,
}: {
  studies: StudySummary[];
  onStartStudy: StartStudy;
  /** Key of the study being created (sub-problem id, optionally with the focus), or null. */
  starting: string | null;
  needsKey: ReactNode;
}) {
  const { currentId, workspace, settings, versions, job, startJob, cancelJob, reportError, openStudy, setSettingsOpen } = useApp();
  const [frontier, setFrontier] = useState<FrontierData | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      setFrontier(await api.getFrontier(currentId));
      setError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setError(errorMessage(err));
    }
  }, [currentId, reportError]);

  useEffect(() => {
    setFrontier(null);
    setError(null);
  }, [currentId]);

  useEffect(() => {
    void load();
  }, [load, versions.frontier]);

  const llmReady = settings?.meta.llm_ready ?? true;
  const noPapers = (workspace?.paper_count ?? 0) === 0;
  const scanning = job?.kind === 'gaps';
  const rechecking = job?.kind === 'recheck';

  if (error && !frontier) return <ErrorState title="Could not load the frontier" message={error} onRetry={() => void load()} />;
  if (!frontier) return <LoadingState label="Loading the frontier…" />;

  const scanned = frontier.subproblems.length > 0;

  return (
    <div className="space-y-4">
      {scanning && (
        <JobCard title="Scanning the frontier…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
      )}
      {rechecking && (
        <JobCard title="Re-checking gaps against the literature…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
      )}

      {!scanned ? (
        scanning ? null : !llmReady ? (
          needsKey
        ) : (
          <EmptyState
            icon={<Radar size={24} aria-hidden="true" />}
            title={noPapers ? 'Build the map before scanning the frontier' : 'The frontier has not been scanned yet'}
            action={
              !noPapers && (
                <button type="button" className="btn btn-accent" disabled={job !== null} onClick={() => void startJob('gaps')}>
                  <Sparkles size={16} aria-hidden="true" />
                  Scan the frontier
                </button>
              )
            }
          >
            {noPapers
              ? 'The scan starts from the papers in the map, so the workspace needs papers first.'
              : 'The scan splits the field into sub-problems, searches each one in depth and measures how settled it is: how much has been published and how fast that is growing. It then reads the limitations and future-work sections of the newest key papers, and searches for existing work on every gap before showing it. It finds the gaps; it does not write ideas for you. Expect several minutes.'}
          </EmptyState>
        )
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="min-w-0 flex-1 text-[13px] leading-relaxed text-ink-2">
              {frontier.subproblems.some((sp) => sp.open.some((pt) => pt.check))
                ? 'Each gap was put through a search for existing work, and the note under it says what that search read. The scan does not write ideas: pick a gap and study it.'
                : 'These gaps come from an earlier version of the scan and were not checked against the literature. Scan again to have each one verified.'}
            </p>
            {llmReady && (
              <button type="button" className="btn btn-outline" disabled={job !== null} onClick={() => void startJob('gaps')}>
                {scanning ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
                {scanning ? 'Scanning…' : 'Scan again'}
              </button>
            )}
          </div>
          {!rechecking && !scanning && (
            <CheckHealth frontier={frontier} canRun={llmReady && job === null} onRecheck={() => void startJob('recheck')} onOpenSettings={() => setSettingsOpen(true)} />
          )}
          <FrontierPanel frontier={frontier} studies={studies} onStartStudy={onStartStudy} starting={starting} onOpenStudy={openStudy} />
        </>
      )}

      <OwnTopic onStartStudy={onStartStudy} busy={starting === 'own'} />
    </div>
  );
}

const TROUBLE: Record<string, string> = {
  openalex_budget: "OpenAlex's free daily allowance was used up",
  openalex_down: 'OpenAlex was not answering',
  arxiv_down: 'arXiv was not answering',
};

/** Says so when gaps were not really checked: the checks ran, but the paper indexes gave them little or nothing to read. */
function CheckHealth({
  frontier,
  canRun,
  onRecheck,
  onOpenSettings,
}: {
  frontier: FrontierData;
  canRun: boolean;
  onRecheck: () => void;
  onOpenSettings: () => void;
}) {
  const points = frontier.subproblems.flatMap((sp) => sp.open);
  // Scans from before 0.2.1 carry no check at all: those gaps count as unchecked too.
  const weak = points.filter((pt) => !pt.check || pt.check.thin || pt.check.status === 'unchecked');
  if (points.length === 0 || weak.length === 0) return null;
  const trouble = [...new Set(frontier.subproblems.flatMap((sp) => sp.search_trouble ?? []))];
  const most = weak.length * 2 >= points.length;
  const budget = trouble.includes('openalex_budget');
  return (
    <div
      className="flex flex-wrap items-start gap-x-3 gap-y-2 rounded-xl border p-3"
      style={most ? { borderColor: `${BRAND.accent}99`, background: `${BRAND.accent}14` } : undefined}
      role={most ? 'alert' : 'status'}
    >
      <TriangleAlert size={18} className="mt-0.5 shrink-0" style={{ color: BRAND.accentHover }} aria-hidden="true" />
      <div className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink">
        <p className="font-semibold">
          {most
            ? `${weak.length} of ${points.length} gaps were not really checked against the literature.`
            : `${weak.length} of ${points.length} gaps have a weak check.`}
        </p>
        <p className="text-ink-2">
          {trouble.length > 0
            ? `${trouble.map((t) => TROUBLE[t] ?? t).join(' and ')} during the checks, so they could only read papers the scan already had.`
            : points.some((pt) => !pt.check)
              ? 'This scan was made before gaps were checked.'
              : 'Their checks read too few papers to say much.'}{' '}
          {budget && 'A free OpenAlex API key in Settings has its own daily allowance. '}
          Re-checking runs only the checks again, in a couple of minutes, and keeps the scan.
        </p>
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        {budget && (
          <button type="button" className="btn btn-outline" onClick={onOpenSettings}>
            Open Settings
          </button>
        )}
        <button type="button" className={`btn ${most ? 'btn-accent' : 'btn-outline'}`} disabled={!canRun} onClick={onRecheck}>
          <SearchCheck size={15} aria-hidden="true" />
          Re-check {weak.length === points.length ? 'gaps' : `${weak.length} gap${weak.length === 1 ? '' : 's'}`}
        </button>
      </div>
    </div>
  );
}

function YearBars({ byYear, color }: { byYear: Record<string, number>; color: string }) {
  const years = Object.keys(byYear).sort().slice(-6);
  const max = Math.max(1, ...years.map((y) => byYear[y]));
  if (years.length === 0) return <span className="text-[11px] text-ink-3">no yearly data</span>;
  return (
    <span
      className="inline-flex h-6 items-end gap-0.5"
      role="img"
      aria-label={`Papers per year: ${years.map((y) => `${y}: ${byYear[y]}`).join(', ')}`}
      title={years.map((y) => `${y}: ${byYear[y].toLocaleString()}`).join('  ·  ')}
    >
      {years.map((y) => (
        <span key={y} className="w-1.5 rounded-sm" style={{ height: `${Math.max(8, (byYear[y] / max) * 100)}%`, background: color }} />
      ))}
    </span>
  );
}

function FrontierPanel({
  frontier,
  studies,
  onStartStudy,
  starting,
  onOpenStudy,
}: {
  frontier: FrontierData;
  studies: StudySummary[];
  onStartStudy: StartStudy;
  starting: string | null;
  onOpenStudy: (id: string) => void;
}) {
  const frontierCount = frontier.subproblems.filter((sp) => sp.is_frontier).length;
  const openCount = frontier.subproblems.reduce((n, sp) => n + sp.open.filter((pt) => supportOf(pt) === 'corroborated').length, 0);
  return (
    <section className="card overflow-hidden" aria-label="Field frontier">
      <header className="flex items-start gap-2 px-3 py-2.5">
        <Layers size={16} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-semibold text-ink">Where the field is still open</h2>
          <p className="text-xs leading-relaxed text-ink-2">
            {frontier.subproblems.length} sub-problems measured, {frontierCount} on the frontier, {openCount} open gap{openCount === 1 ? '' : 's'}
            {frontier.updated_at ? ` · scanned ${relTime(frontier.updated_at)}` : ''}. Open a sub-problem, pick a gap, and study it.
          </p>
        </div>
      </header>
      <ul className="border-t border-line">
        {frontier.subproblems.map((sp, i) => (
          <SubproblemRow key={sp.id} sub={sp} initiallyOpen={i === 0} studies={studies} onStartStudy={onStartStudy} starting={starting} onOpenStudy={onOpenStudy} />
        ))}
      </ul>
    </section>
  );
}

function SubproblemRow({
  sub,
  initiallyOpen,
  studies,
  onStartStudy,
  starting,
  onOpenStudy,
}: {
  sub: Subproblem;
  initiallyOpen: boolean;
  studies: StudySummary[];
  onStartStudy: StartStudy;
  starting: string | null;
  onOpenStudy: (id: string) => void;
}) {
  const { openPaper, job } = useApp();
  const [open, setOpen] = useState(initiallyOpen);
  const stage = STAGE[sub.stage] ?? STAGE.maturing;
  const size = sub.total_papers === null ? 'size unknown' : `${sub.total_papers.toLocaleString()} paper${sub.total_papers === 1 ? '' : 's'}`;
  const mine = studies.filter((st) => st.subproblem_name === sub.name);
  // A re-check can narrow a gap's wording; a study started on the earlier wording is still that gap's study.
  const wordings = (pt: SubproblemPoint) => [pt.point, pt.original].filter(Boolean);
  const studyFor = (pt: SubproblemPoint | null) =>
    mine.find((st) => (pt === null ? st.gap !== '' && !sub.open.some((o) => wordings(o).includes(st.gap)) : wordings(pt).includes(st.gap)));
  const wholeStudy = studyFor(null);
  const busy = starting !== null;
  const shared = sub.open.filter((pt) => supportOf(pt) === 'corroborated');
  const specific = sub.open.filter((pt) => supportOf(pt) === 'single');
  const inferred = sub.open.filter((pt) => supportOf(pt) === 'inferred');
  const graded = sub.open.some((pt) => pt.support);
  const gapItem = (pt: SubproblemPoint, i: number) => {
    const existing = studyFor(pt);
    const key = `${sub.id}:${pt.point}`;
    return (
      <li key={i} className="flex flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border border-line p-2.5">
        <div className="min-w-[12rem] flex-1">
          <p className="text-[13px] leading-snug text-ink">{pt.point}</p>
          <PointEvidence point={pt} onOpenPaper={openPaper} />
        </div>
        {existing ? (
          <button type="button" className="btn btn-outline shrink-0" onClick={() => onOpenStudy(existing.id)}>
            <BookOpenCheck size={15} aria-hidden="true" />
            Open study
          </button>
        ) : (
          <button
            type="button"
            className={`btn shrink-0 ${supportOf(pt) === 'corroborated' ? 'btn-accent' : 'btn-outline'}`}
            disabled={busy}
            title={job ? 'The study is created now; its reading plan starts when the running job finishes.' : undefined}
            onClick={() => void onStartStudy({ subproblem_id: sub.id, focus: pt.point })}
          >
            {starting === key ? <Spinner size={15} /> : <BookOpenCheck size={15} aria-hidden="true" />}
            Study this gap
          </button>
        )}
      </li>
    );
  };

  return (
    <li className="border-t border-line first:border-t-0">
      <button
        type="button"
        className="tap-row flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-surface-alt"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <ChevronDown size={14} className={`shrink-0 text-ink-3 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="text-sm font-semibold text-ink">{sub.name}</span>
            {sub.is_frontier && (
              <span className="badge" style={{ background: `${BRAND.accent}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${BRAND.accent}80` }}>
                Frontier
              </span>
            )}
          </span>
          <span className="mt-0.5 block text-xs text-ink-2">
            {size}
            {sub.growth !== null && ` · ×${sub.growth >= 10 ? Math.round(sub.growth) : sub.growth.toFixed(1)} in two years`}
            {` · ${shared.length} open gap${shared.length === 1 ? '' : 's'}`}
            {specific.length > 0 && ` · ${specific.length} from one paper`}
            {inferred.length > 0 && ` · ${inferred.length} inferred`}
          </span>
        </span>
        <span className="hidden shrink-0 sm:block">
          <YearBars byYear={sub.by_year} color={stage.color} />
        </span>
        <StageBadge stage={sub.stage} />
      </button>

      {open && (
        <div className="space-y-4 px-3 pb-4 pl-9">
          <div className="space-y-1.5">
            <p className="text-[13px] leading-relaxed text-ink-2">{sub.definition}</p>
            {sub.summary && <p className="text-[13px] leading-relaxed text-ink">{sub.summary}</p>}
            <p className="text-xs text-ink-3">
              Measured from papers matching <code className="rounded bg-surface-alt px-1 py-0.5 text-ink-2">{sub.core_query}</code>
              {sub.surveys > 0 && ` · ${sub.surveys} survey or benchmark paper${sub.surveys === 1 ? '' : 's'} among the top results`}
              {sub.crowded && ' · many near-identical variants'}
              {sub.evidence && ` · judged from ${sub.evidence.papers} papers, ${sub.evidence.fulltext} read in full`}
            </p>
          </div>

          <div>
            <div className="section-title mb-1.5 flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-full" style={{ background: BRAND.accent }} aria-hidden="true" />
              Open gaps
            </div>
            {graded && shared.length > 0 && (
              <p className="mb-1.5 text-xs leading-relaxed text-ink-3">Stated by two or more papers, each in its own words.</p>
            )}
            {shared.length === 0 ? (
              <p className="text-xs text-ink-3">
                {sub.open.length > 0 ? 'No gap here is stated by more than one paper. See the weaker leads below.' : 'No open aspect was identified in this sub-problem.'}
              </p>
            ) : (
              <ul className="space-y-2">{shared.map(gapItem)}</ul>
            )}
          </div>

          {specific.length > 0 && (
            <div>
              <div className="section-title mb-1 flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-ink-3" aria-hidden="true" />
                Stated by one paper
              </div>
              <p className="mb-1.5 text-xs leading-relaxed text-ink-3">
                One paper says this, often about its own method or application. Other approaches may not share it, so it is a lead, not yet a gap of the field.
              </p>
              <ul className="space-y-2">{specific.map(gapItem)}</ul>
            </div>
          )}

          {inferred.length > 0 && (
            <div>
              <div className="section-title mb-1 flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full border border-ink-3" aria-hidden="true" />
                Inferred: no paper states these
              </div>
              <p className="mb-1.5 text-xs leading-relaxed text-ink-3">
                The analysis did not find these in the {sub.evidence?.papers ?? 'few'} papers it read for this sub-problem. Not finding something in a sample is
                not proof that nobody has done it.
              </p>
              <ul className="space-y-2">{inferred.map(gapItem)}</ul>
            </div>
          )}

          <div>
            <div className="section-title mb-1.5 flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-full" style={{ background: BRAND.green }} aria-hidden="true" />
              Already solved
            </div>
            {sub.solved.length === 0 ? (
              <p className="text-xs text-ink-3">Nothing was identified as convincingly solved.</p>
            ) : (
              <ul className="space-y-1.5">
                {sub.solved.map((pt, i) => (
                  <li key={i} className="text-[13px] leading-snug text-ink">
                    {pt.point}
                    <PointSource point={pt} onOpenPaper={openPaper} />
                  </li>
                ))}
              </ul>
            )}
          </div>

          {(sub.ruled_out?.length ?? 0) > 0 && <RuledOut items={sub.ruled_out ?? []} onOpenPaper={openPaper} />}

          {sub.key_papers.length > 0 && (
            <div>
              <div className="section-title mb-1.5">Key papers</div>
              <PriorWorkList items={sub.key_papers.slice(0, 4)} />
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
            {wholeStudy ? (
              <button type="button" className="btn btn-outline" onClick={() => onOpenStudy(wholeStudy.id)}>
                <BookOpenCheck size={15} aria-hidden="true" />
                Open the study of this sub-problem
              </button>
            ) : (
              <button type="button" className="btn btn-outline" disabled={busy} onClick={() => void onStartStudy({ subproblem_id: sub.id })}>
                {starting === sub.id ? <Spinner size={15} /> : <BookOpenCheck size={15} aria-hidden="true" />}
                Study this sub-problem
              </button>
            )}
            <span className="text-xs text-ink-3">Covers the whole sub-problem rather than one gap.</span>
          </div>
        </div>
      )}
    </li>
  );
}

function PointSource({ point, onOpenPaper }: { point: SubproblemPoint; onOpenPaper: (id: string | null) => void }) {
  const paper = point.paper;
  if (!paper) return null;
  if (paper.paper_id) {
    return (
      <button type="button" className="mt-0.5 block text-left text-xs text-link hover:underline" onClick={() => onOpenPaper(paper.paper_id)}>
        {truncate(paper.title, 90)}
      </button>
    );
  }
  if (paper.url) {
    return (
      <a href={paper.url} target="_blank" rel="noopener noreferrer" className="mt-0.5 block text-xs text-link hover:underline">
        {truncate(paper.title, 90)}
      </a>
    );
  }
  return <span className="mt-0.5 block text-xs text-ink-3">{truncate(paper.title, 90)}</span>;
}

/** Scans from 0.2.1 graded gaps as field-level or specific to one method; map that onto today's evidence classes. */
function supportOf(pt: SubproblemPoint): 'corroborated' | 'single' | 'inferred' {
  return pt.support ?? (pt.scope === 'specific' ? 'single' : 'corroborated');
}

const BASIS: Record<OpenBasis, string> = {
  limitation: 'Stated limitation',
  future_work: 'Left as future work',
  assumption: 'Shared assumption',
  tradeoff: 'Unreconciled trade-off',
  unexplored: 'Not attempted',
};

function PaperLink({ paper, onOpenPaper, max = 90 }: { paper: PriorWork; onOpenPaper: (id: string | null) => void; max?: number }) {
  const label = `${truncate(paper.title, max)}${paper.year ? ` (${paper.year})` : ''}`;
  if (paper.paper_id) {
    return (
      <button type="button" className="text-left text-link hover:underline" onClick={() => onOpenPaper(paper.paper_id)}>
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

/** What an open gap rests on (which paper, in whose words) and what the search for a solution found. */
function PointEvidence({ point, onOpenPaper }: { point: SubproblemPoint; onOpenPaper: (id: string | null) => void }) {
  const check = point.check;
  if (!check) return <PointSource point={point} onOpenPaper={onOpenPaper} />;
  const where =
    point.grounded === 'fulltext' ? 'read in the paper' : point.grounded === 'abstract' ? 'from the abstract only' : 'not stated by any paper read';
  const near = point.near_solved;
  return (
    <div className="mt-1.5 space-y-1.5 text-xs leading-relaxed text-ink-2">
      <p>
        <span className="font-semibold text-ink">
          {[point.basis, ...(point.also_basis ?? [])].filter(Boolean).map((b) => BASIS[b as OpenBasis]).join(' · ') || 'Open point'}
        </span>
        {` · ${where}`}
        {point.paper && (
          <>
            {' · '}
            <PaperLink paper={point.paper} onOpenPaper={onOpenPaper} max={70} />
          </>
        )}
      </p>
      {[point.quote, ...(point.more_quotes ?? [])].filter(Boolean).map((q, i) => (
        <blockquote key={i} className="border-l-2 border-line pl-2 italic text-ink-2">
          “{q}”
        </blockquote>
      ))}
      {(point.merged_from?.length ?? 0) > 1 && (
        <p className="text-ink-3" title={point.merged_from?.join('\n\n')}>
          Merged from {point.merged_from?.length} points that stated this same bottleneck.
        </p>
      )}
      {(point.also_in ?? []).map((p, i) => (
        <div key={i}>
          <span className="text-ink-3">Also stated by </span>
          <PaperLink paper={p} onOpenPaper={onOpenPaper} max={70} />
          {p.quote && <blockquote className="mt-1 border-l-2 border-line pl-2 italic text-ink-2">“{p.quote}”</blockquote>}
        </div>
      ))}
      {point.unverified_source && (
        <p className="text-ink-3">
          The analysis pointed to <PaperLink paper={point.unverified_source} onOpenPaper={onOpenPaper} max={60} />, but the words it quoted are not in
          that paper's text.
        </p>
      )}
      {near && (
        <p>
          <span className="text-ink-3">Nearest solved: </span>
          {near.point}
          <span className="block">
            <span className="text-ink-3">What is still missing: </span>
            {near.differs || <span style={{ color: BRAND.accentHover }}>not stated. Read this gap against that solved item before relying on it.</span>}
          </span>
        </p>
      )}
      <p className="flex items-start gap-1.5">
        {check.thin ? (
          <CircleHelp size={14} className="mt-0.5 shrink-0" style={{ color: BRAND.accent }} aria-hidden="true" />
        ) : check.status === 'open' ? (
          <CircleCheck size={14} className="mt-0.5 shrink-0" style={{ color: BRAND.green }} aria-hidden="true" />
        ) : check.status === 'narrowed' ? (
          <Scissors size={14} className="mt-0.5 shrink-0" style={{ color: BRAND.accent }} aria-hidden="true" />
        ) : (
          <CircleHelp size={14} className="mt-0.5 shrink-0 text-ink-3" aria-hidden="true" />
        )}
        <span>
          <span className="font-semibold text-ink">
            {check.status === 'open'
              ? `Still open after a search of ${check.screened} papers.`
              : check.status === 'narrowed'
                ? `Narrowed after a search of ${check.screened} papers.`
                : 'Not checked against the literature.'}
          </span>{' '}
          {check.note}
          {check.status === 'narrowed' && point.original && <span className="mt-0.5 block text-ink-3">Before the check: {point.original}</span>}
          {check.thin && (
            <span className="mt-0.5 block font-medium" style={{ color: BRAND.accentHover }}>
              Weak check: few papers could be read for this one. Search for it yourself before relying on it.
            </span>
          )}
        </span>
      </p>
      {check.closest.length > 0 && (
        <ul className="space-y-0.5 pl-5">
          {check.closest.map((c, i) => (
            <li key={i} className="flex gap-1.5">
              <span className="shrink-0 text-ink-3">Closest:</span>
              <span className="min-w-0">
                <PaperLink paper={c} onOpenPaper={onOpenPaper} max={70} />
                {c.overlap && <span className="block text-ink-2">{c.overlap}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Points the check removed: they looked open, and a paper already does them. Kept so the reader can see why. */
function RuledOut({ items, onOpenPaper }: { items: RuledOutPoint[]; onOpenPaper: (id: string | null) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" className="section-title flex items-center gap-1.5 hover:text-ink" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <ChevronDown size={13} className={`transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        Ruled out by the check ({items.length})
      </button>
      {open && (
        <ul className="mt-1.5 space-y-2">
          {items.map((pt, i) => (
            <li key={i} className="text-xs leading-relaxed text-ink-2">
              <span className="text-[13px] text-ink-2 line-through decoration-ink-3">{pt.point}</span>
              <span className="mt-0.5 flex gap-1.5">
                <span className="shrink-0 text-ink-3">Already done by</span>
                <span className="min-w-0">
                  <PaperLink paper={pt.solved_by} onOpenPaper={onOpenPaper} />
                  {(pt.solved_by.overlap || pt.note) && <span className="block">{pt.solved_by.overlap || pt.note}</span>}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** A study does not have to come from the scan: any topic or question can be studied. */
function OwnTopic({ onStartStudy, busy }: { onStartStudy: StartStudy; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const [focus, setFocus] = useState('');
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const text = focus.trim();
    if (text.length < 12) return;
    await onStartStudy({ focus: text });
    setFocus('');
    setOpen(false);
  };
  if (!open) {
    return (
      <button type="button" className="tap-row flex items-center gap-2 text-[13px] font-medium text-ink-2 hover:text-ink" onClick={() => setOpen(true)}>
        <PenLine size={15} aria-hidden="true" />
        Study your own topic instead
      </button>
    );
  }
  return (
    <form onSubmit={submit} className="card p-4">
      <label htmlFor="own-topic" className="flex items-center gap-2 text-sm font-semibold text-ink">
        <PenLine size={16} aria-hidden="true" />
        Study your own topic
      </label>
      <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
        Describe the gap or niche you want to master. You get a reading plan for it, exactly as for a gap from the scan.
      </p>
      <textarea
        id="own-topic"
        className="field mt-3 min-h-[84px] resize-y"
        placeholder="For example: reconstructing dynamic scenes from a single moving camera with Gaussian splatting"
        maxLength={600}
        value={focus}
        onChange={(e) => setFocus(e.target.value)}
        autoFocus
      />
      <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
        <button type="button" className="btn btn-ghost" onClick={() => setOpen(false)}>
          Cancel
        </button>
        <button type="submit" className="btn btn-accent" disabled={busy || focus.trim().length < 12}>
          {busy ? <Spinner size={15} /> : <BookOpenCheck size={15} aria-hidden="true" />}
          Start the study
        </button>
      </div>
    </form>
  );
}
