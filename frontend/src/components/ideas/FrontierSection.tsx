import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  BookOpenCheck,
  Check,
  ChevronDown,
  CircleCheck,
  CircleHelp,
  ClipboardCopy,
  Download,
  Globe2,
  Layers,
  Lightbulb,
  PackageOpen,
  PenLine,
  Radar,
  RefreshCw,
  Scissors,
  SearchCheck,
  Sparkles,
  TriangleAlert,
  Type,
} from 'lucide-react';
import {
  api,
  type FieldBrief,
  type FrontierBrief,
  type FrontierData,
  type IdeaBatch,
  type JobOptions,
  type GapLevel,
  type IdeaResources,
  type OpenBasis,
  type PriorWork,
  type RuledOutPoint,
  type StudySummary,
  type Subproblem,
  type SubproblemPoint,
} from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { copyText, errorMessage, fmtCompact, relTime, saveTextFile, slugify, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { EmptyState, ErrorState, InlineError, LoadingState, Popover, Spinner } from '../../lib/ui';
import { AskIdeas, JobCard, PriorWorkList, STAGE, StageBadge } from './shared';

export type StartStudy = (body: { subproblem_id?: string; focus?: string; title?: string; level?: 'field' }) => Promise<void>;

/**
 * The frontier: the field split into sub-problems, each measured for maturity, with what is
 * solved and what is still open. Every open aspect can become a study.
 *
 * A gap is shown as three things: a short title, a plain explanation and how open it still is.
 * The evidence behind it (who states it, the nearest solved work, what the check read) is one
 * click away under Details, and nothing of it is dropped.
 */
export default function FrontierSection({
  studies,
  ideas,
  onStartStudy,
  onAskIdeas,
  onShowIdeas,
  starting,
  needsKey,
}: {
  studies: StudySummary[];
  /** Ideas already proposed, to show on the gap they were made for. */
  ideas: IdeaBatch[];
  onStartStudy: StartStudy;
  /** Propose ideas for a gap or for a sub-problem's strongest gaps. */
  onAskIdeas: (options: JobOptions) => void;
  onShowIdeas: () => void;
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
  const explaining = job?.kind === 'explain';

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
      {explaining && (
        <JobCard title="Writing each gap in plain words…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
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
              : 'The scan splits the field into sub-problems, searches each one in depth and measures how settled it is: how much has been published and how fast that is growing. It then reads the limitations and future-work sections of the newest key papers, and searches for existing work on every gap before showing it. It finds the gaps. Ideas are proposed only when you ask for them on a gap. Expect several minutes.'}
          </EmptyState>
        )
      ) : (
        <>
          {!rechecking && !scanning && (
            <CheckHealth frontier={frontier} canRun={llmReady && job === null} onRecheck={() => void startJob('recheck')} onOpenSettings={() => setSettingsOpen(true)} />
          )}
          {!rechecking && !scanning && !explaining && llmReady && (
            <PlainWords frontier={frontier} canRun={job === null} onWrite={() => void startJob('explain')} />
          )}
          <FrontierPanel
            frontier={frontier}
            studies={studies}
            ideas={ideas}
            onStartStudy={onStartStudy}
            onAskIdeas={onAskIdeas}
            onShowIdeas={onShowIdeas}
            starting={starting}
            onOpenStudy={openStudy}
            actions={
              <>
                <FrontierExport frontier={frontier} />
                {llmReady && (
                  <button type="button" className="btn btn-outline" disabled={job !== null} onClick={() => void startJob('gaps')}>
                    {scanning ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
                    {scanning ? 'Scanning…' : 'Scan again'}
                  </button>
                )}
              </>
            }
          />
        </>
      )}

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
        <OwnTopic onStartStudy={onStartStudy} busy={starting === 'own'} />
        {!noPapers && (
          <button
            type="button"
            className="tap-row flex items-center gap-2 text-[13px] font-medium text-ink-2 hover:text-ink"
            disabled={starting !== null}
            title="A reading plan for the whole field: the papers that changed it, its main lines of work, and where it is open and moving."
            onClick={() => void onStartStudy({ level: 'field' })}
          >
            {starting === 'field' ? <Spinner size={15} /> : <Globe2 size={15} aria-hidden="true" />}
            Study the whole field
          </button>
        )}
      </div>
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

/** Scans stored before gaps had titles: offer to add them, without touching the scan. */
function PlainWords({ frontier, canRun, onWrite }: { frontier: FrontierData; canRun: boolean; onWrite: () => void }) {
  const points = frontier.subproblems.flatMap((sp) => sp.open);
  const bare = points.filter((pt) => !pt.title).length;
  if (bare === 0 && frontier.brief) return null;
  if (bare === 0) {
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-line p-3" role="status">
        <Type size={18} className="shrink-0 text-ink-2" aria-hidden="true" />
        <p className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink-2">
          <span className="font-semibold text-ink">This scan has no field brief yet.</span> Add a one-minute introduction to the field and plain definitions of
          the terms its gaps use. The scan and its checks stay as they are.
        </p>
        <button type="button" className="btn btn-outline shrink-0" disabled={!canRun} title={canRun ? undefined : 'Another job is running. Try again when it has finished.'} onClick={onWrite}>
          <Type size={15} aria-hidden="true" />
          Write the field brief
        </button>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-line p-3" role="status">
      <Type size={18} className="shrink-0 text-ink-2" aria-hidden="true" />
      <p className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink-2">
        <span className="font-semibold text-ink">
          {bare === points.length ? 'These gaps are shown in their precise wording.' : `${bare} gap${bare === 1 ? ' is' : 's are'} shown in the precise wording only.`}
        </span>{' '}
        Add a short title and a plain explanation to each{frontier.brief ? '' : ', and a one-minute brief of the field'}. This only rewrites what is shown: the
        scan and its checks stay as they are.
      </p>
      <button type="button" className="btn btn-outline shrink-0" disabled={!canRun} title={canRun ? undefined : 'Another job is running. Try again when it has finished.'} onClick={onWrite}>
        <Type size={15} aria-hidden="true" />
        Write plain summaries
      </button>
    </div>
  );
}

const LEVEL: Record<GapLevel, { label: string; color: string; hint: string }> = {
  wide_open: { label: 'Wide open', color: BRAND.green, hint: 'The check read enough papers and found none that does even part of this.' },
  close_work: { label: 'Open, others are close', color: BRAND.accent, hint: 'Still open, but the check found papers that do part of it. Read those before building on this gap.' },
  partly_solved: { label: 'Partly solved', color: '#8FA3B0', hint: 'The check found part of it done. The gap now covers only what is left.' },
  unverified: { label: 'Not verified', color: '#8FA3B0', hint: 'The check read too few papers to say. Search for it yourself before relying on it.' },
};
const LEVELS: GapLevel[] = ['wide_open', 'close_work', 'partly_solved', 'unverified'];

function LevelChip({ level }: { level: GapLevel }) {
  const l = LEVEL[level];
  const hollow = level === 'unverified';
  return (
    <span
      className="badge shrink-0"
      style={{ background: hollow ? 'transparent' : `${l.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${l.color}${hollow ? 'B3' : '80'}` }}
      title={l.hint}
    >
      <span className="h-2 w-2 rounded-full" style={hollow ? { boxShadow: `inset 0 0 0 1.5px ${l.color}` } : { background: l.color }} aria-hidden="true" />
      {l.label}
    </span>
  );
}

/** The terms the field brief defines, for the texts that use them. */
const Terms = createContext<{ pattern: RegExp; meaning: Map<string, string> } | null>(null);

function termsOf(brief: FieldBrief | null): { pattern: RegExp; meaning: Map<string, string> } | null {
  const terms = (brief?.terms ?? []).filter((t) => t.term.trim().length > 1);
  if (terms.length === 0) return null;
  const escaped = [...terms].sort((a, b) => b.term.length - a.term.length).map((t) => t.term.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  try {
    return {
      pattern: new RegExp(`(?<![\\p{L}\\p{N}])(${escaped.join('|')})(?![\\p{L}\\p{N}])`, 'giu'),
      meaning: new Map(terms.map((t) => [t.term.trim().toLowerCase(), t.meaning])),
    };
  } catch {
    return null; // an older browser without lookbehind: the glossary list still shows the terms
  }
}

/** Text with each defined term marked on its first use; the definition shows on hover and to screen readers. */
function Glossed({ text }: { text: string }) {
  const terms = useContext(Terms);
  if (!terms || !text) return <>{text}</>;
  const parts = text.split(terms.pattern);
  if (parts.length === 1) return <>{text}</>;
  const seen = new Set<string>();
  return (
    <>
      {parts.map((part, i) => {
        const meaning = i % 2 === 1 ? terms.meaning.get(part.toLowerCase()) : undefined;
        if (!meaning || seen.has(part.toLowerCase())) return part;
        seen.add(part.toLowerCase());
        return (
          <abbr key={i} title={meaning} className="cursor-help underline decoration-ink-3 decoration-dotted underline-offset-[3px]">
            {part}
          </abbr>
        );
      })}
    </>
  );
}

const LS_BRIEF = 'ros.fieldBriefOpen';

/** The field in one minute: what it is after, how it is attacked, what is settled, where the activity is. */
function FieldBriefCard({ brief }: { brief: FieldBrief }) {
  const [open, setOpen] = useState(() => {
    try {
      return window.localStorage.getItem(LS_BRIEF) !== '0';
    } catch {
      return true;
    }
  });
  const id = useId();
  const toggle = () => {
    setOpen((v) => {
      try {
        window.localStorage.setItem(LS_BRIEF, v ? '0' : '1');
      } catch {
        /* private mode: the choice just does not persist */
      }
      return !v;
    });
  };
  return (
    <div className="border-t border-line px-3 py-2.5">
      <button type="button" className="tap-row flex items-center gap-1.5 text-[13px] font-semibold text-ink hover:text-ink" onClick={toggle} aria-expanded={open} aria-controls={id}>
        <ChevronDown size={14} className={`shrink-0 text-ink-3 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        The field in one minute
      </button>
      {open && (
        <div id={id} className="mt-2 space-y-3 pl-5">
          <p className="text-[13px] leading-relaxed text-ink">{brief.goal}</p>
          <div className="grid gap-x-6 gap-y-3 lg:grid-cols-2">
            {brief.approaches.length > 0 && (
              <div>
                <h3 className="section-title mb-1">Main approaches</h3>
                <ul className="list-disc space-y-1 pl-4 text-[13px] leading-relaxed text-ink-2">
                  {brief.approaches.map((a, i) => (
                    <li key={i}>{a}</li>
                  ))}
                </ul>
              </div>
            )}
            <div className="space-y-3">
              {brief.settled && (
                <div>
                  <h3 className="section-title mb-1">Largely settled</h3>
                  <p className="text-[13px] leading-relaxed text-ink-2">{brief.settled}</p>
                </div>
              )}
              {brief.active && (
                <div>
                  <h3 className="section-title mb-1">Where the activity is</h3>
                  <p className="text-[13px] leading-relaxed text-ink-2">{brief.active}</p>
                </div>
              )}
            </div>
          </div>
          {brief.terms.length > 0 && (
            <Fold label="Terms used in the gaps" count={brief.terms.length}>
              <dl className="grid gap-x-6 gap-y-1.5 text-[13px] leading-relaxed sm:grid-cols-2">
                {brief.terms.map((t) => (
                  <div key={t.term}>
                    <dt className="inline font-semibold text-ink">{t.term}: </dt>
                    <dd className="inline text-ink-2">{t.meaning}</dd>
                  </div>
                ))}
              </dl>
            </Fold>
          )}
          <p className="text-xs leading-relaxed text-ink-3">Written by a model from this scan alone. It introduces the field; the gaps below are what was checked.</p>
        </div>
      )}
    </div>
  );
}

/** "Copy the frontier for another assistant": the whole scan as one Markdown brief. */
function FrontierExport({ frontier }: { frontier: FrontierData }) {
  const { currentId, workspace, toast } = useApp();
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<'compact' | 'full'>('full');
  const [pack, setPack] = useState<FrontierBrief | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open || !currentId) return;
    let cancelled = false;
    setPack(null);
    setError(null);
    setCopied(false);
    api
      .getFrontierBrief(currentId, detail)
      .then((p) => {
        if (!cancelled) setPack(p);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err, 'The brief could not be assembled.'));
      });
    return () => {
      cancelled = true;
    };
  }, [open, detail, currentId, frontier]);

  const copy = async () => {
    if (!pack) return;
    if (await copyText(pack.markdown)) {
      setCopied(true);
      toast('success', 'Frontier copied. Paste it into your assistant.');
      window.setTimeout(() => setCopied(false), 2000);
    } else {
      toast('warn', 'Copying is blocked here. Use “Download .md” instead.');
    }
  };

  return (
    <>
      <button ref={btn} type="button" className="btn btn-outline" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="dialog">
        <PackageOpen size={15} aria-hidden="true" />
        Export
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn} align="end" width={360} label="Export the frontier">
        <div className="space-y-3 p-3.5">
          <div>
            <h3 className="text-sm font-semibold text-ink">Take the frontier to another assistant</h3>
            <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
              One Markdown brief with every sub-problem, what is solved in it, each gap with its level and evidence, and what the check ruled out.
            </p>
          </div>
          <div className="grid grid-cols-2 gap-1 rounded-lg bg-surface-alt p-1" role="group" aria-label="How much to include">
            {(
              [
                ['compact', 'Compact', 'Gaps, levels, who states them'],
                ['full', 'Full', 'Adds quotes and closest work'],
              ] as ['compact' | 'full', string, string][]
            ).map(([id, label, hint]) => (
              <button
                key={id}
                type="button"
                aria-pressed={detail === id}
                title={hint}
                className={`btn flex-col !items-start !gap-0 !py-1.5 text-left ${detail === id ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
                onClick={() => setDetail(id)}
              >
                <span className="text-[13px] font-semibold">{label}</span>
                <span className="text-[11px] font-normal text-ink-3">{hint}</span>
              </button>
            ))}
          </div>
          {error ? (
            <InlineError message={error} />
          ) : !pack ? (
            <div className="flex items-center gap-2 text-[13px] text-ink-2" role="status">
              <Spinner size={14} /> Assembling…
            </div>
          ) : (
            <p className="text-xs text-ink-2" aria-live="polite">
              {pack.subproblems} sub-problem{pack.subproblems === 1 ? '' : 's'} · {pack.gaps} gap{pack.gaps === 1 ? '' : 's'} · about {fmtCompact(pack.approx_tokens)} tokens
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn btn-primary flex-1" disabled={!pack} onClick={() => void copy()}>
              {copied ? <Check size={15} aria-hidden="true" /> : <ClipboardCopy size={15} aria-hidden="true" />}
              {copied ? 'Copied' : 'Copy to clipboard'}
            </button>
            <button
              type="button"
              className="btn btn-outline"
              disabled={!pack}
              onClick={() => pack && void saveTextFile(`${slugify(workspace?.name ?? 'workspace')}-frontier.md`, 'text/markdown', pack.markdown)}
            >
              <Download size={15} aria-hidden="true" />
              Download .md
            </button>
          </div>
        </div>
      </Popover>
    </>
  );
}

/** A section that stays folded until asked for: the evidence is kept, not shown by default. */
function Fold({ label, count, initiallyOpen = false, children }: { label: string; count?: number; initiallyOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(initiallyOpen);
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
  actions,
  ideas,
  onAskIdeas,
  onShowIdeas,
}: {
  frontier: FrontierData;
  studies: StudySummary[];
  ideas: IdeaBatch[];
  onAskIdeas: (options: JobOptions) => void;
  onShowIdeas: () => void;
  onStartStudy: StartStudy;
  starting: string | null;
  onOpenStudy: (id: string) => void;
  /** Export and Scan again. */
  actions: ReactNode;
}) {
  const [legend, setLegend] = useState(false);
  const terms = useMemo(() => termsOf(frontier.brief), [frontier.brief]);
  const frontierCount = frontier.subproblems.filter((sp) => sp.is_frontier).length;
  const openCount = frontier.subproblems.reduce((n, sp) => n + sp.open.filter((pt) => supportOf(pt) === 'corroborated').length, 0);
  return (
    <Terms.Provider value={terms}>
    <section className="card overflow-hidden" aria-label="Field frontier">
      <header className="flex flex-wrap items-start gap-x-3 gap-y-2 px-3 py-2.5">
        <div className="flex min-w-[14rem] flex-1 items-start gap-2">
          <Layers size={16} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-ink">Where the field is still open</h2>
            <p className="text-xs leading-relaxed text-ink-2">
              {frontier.subproblems.length} sub-problems, {frontierCount} on the frontier, {openCount} open gap{openCount === 1 ? '' : 's'}
              {frontier.updated_at ? ` · scanned ${relTime(frontier.updated_at)}` : ''}
              {' · '}
              <button type="button" className="text-link hover:underline" onClick={() => setLegend((v) => !v)} aria-expanded={legend}>
                {legend ? 'Hide the levels' : 'What the levels mean'}
              </button>
            </p>
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap gap-2">{actions}</div>
      </header>
      {legend && (
        <dl className="grid gap-x-4 gap-y-2 border-t border-line px-3 py-2.5 sm:grid-cols-2">
          {LEVELS.map((level) => (
            <div key={level} className="flex items-start gap-2">
              <dt className="shrink-0">
                <LevelChip level={level} />
              </dt>
              <dd className="text-xs leading-relaxed text-ink-2">{LEVEL[level].hint}</dd>
            </div>
          ))}
          <p className="text-xs leading-relaxed text-ink-3 sm:col-span-2">
            The level is read off the search each gap was put through. “Open” means not found in that search, not proof that nobody has done it.
          </p>
        </dl>
      )}
      {frontier.brief && <FieldBriefCard brief={frontier.brief} />}
      <ul className="border-t border-line">
        {frontier.subproblems.map((sp, i) => (
          <SubproblemRow
            key={sp.id}
            sub={sp}
            initiallyOpen={i === 0}
            studies={studies}
            ideas={ideas}
            onStartStudy={onStartStudy}
            onAskIdeas={onAskIdeas}
            onShowIdeas={onShowIdeas}
            starting={starting}
            onOpenStudy={onOpenStudy}
          />
        ))}
      </ul>
    </section>
    </Terms.Provider>
  );
}

function SubproblemRow({
  sub,
  initiallyOpen,
  studies,
  ideas,
  onStartStudy,
  onAskIdeas,
  onShowIdeas,
  starting,
  onOpenStudy,
}: {
  sub: Subproblem;
  initiallyOpen: boolean;
  studies: StudySummary[];
  ideas: IdeaBatch[];
  onAskIdeas: (options: JobOptions) => void;
  onShowIdeas: () => void;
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
  const leads = sub.open.filter((pt) => supportOf(pt) !== 'corroborated');
  // Ideas made for a gap stay with it when a re-check rewords the gap.
  const ideasFor = (pt: SubproblemPoint) => ideas.reduce((n, b) => n + b.ideas.filter((idea) => wordings(pt).includes(idea.gap)).length, 0);
  const gapItem = (pt: SubproblemPoint, i: number) => {
    const key = `${sub.id}:${pt.point}`;
    const proposed = ideasFor(pt);
    return (
      <GapRow
        key={`${i}:${pt.point}`}
        point={pt}
        study={studyFor(pt)}
        ideaCount={proposed}
        onShowIdeas={onShowIdeas}
        onAskIdeas={(resources) => onAskIdeas({ subproblem_id: sub.id, gap: pt.point, resources })}
        busy={busy}
        starting={starting === key}
        waiting={job !== null}
        onStudy={() => void onStartStudy({ subproblem_id: sub.id, focus: pt.point, title: pt.title })}
        onOpenStudy={onOpenStudy}
        onOpenPaper={openPaper}
      />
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
            {`${shared.length} open gap${shared.length === 1 ? '' : 's'}`}
            {leads.length > 0 && ` · ${leads.length} weaker lead${leads.length === 1 ? '' : 's'}`}
            {` · ${size}`}
            {sub.growth !== null && ` · ×${sub.growth >= 10 ? Math.round(sub.growth) : sub.growth.toFixed(1)} in two years`}
            {sub.thin && ' · thin evidence'}
          </span>
        </span>
        <span className="hidden shrink-0 sm:block">
          <YearBars byYear={sub.by_year} color={stage.color} />
        </span>
        <StageBadge stage={sub.stage} />
      </button>

      {open && (
        <div className="space-y-3 px-3 pb-4 pl-9">
          <div className="space-y-1.5">
            <p className="text-[13px] leading-relaxed text-ink-2">
              <Glossed text={sub.about || sub.definition} />
            </p>
            {sub.thin && (
              <p className="rounded-lg border border-accent/40 bg-accent/10 px-2.5 py-1.5 text-xs leading-relaxed text-ink">
                Thin evidence: only {sub.inside ?? 0} paper{(sub.inside ?? 0) === 1 ? '' : 's'} found {(sub.inside ?? 0) === 1 ? 'is' : 'are'} about this
                sub-problem and every part of your topic. Read its gaps as leads.
              </p>
            )}
            {(sub.listed_elsewhere?.length ?? 0) > 0 && (
              <p className="text-xs leading-relaxed text-ink-3">
                {sub.listed_elsewhere!.length} gap{sub.listed_elsewhere!.length === 1 ? ' was' : 's were'} read off here too and{' '}
                {sub.listed_elsewhere!.length === 1 ? 'is' : 'are'} listed once, under {[...new Set(sub.listed_elsewhere!.map((x) => x.under))].join(', ')}.
              </p>
            )}
            {sub.summary && (
              <p className="text-[13px] leading-relaxed text-ink">
                <Glossed text={sub.summary} />
              </p>
            )}
          </div>

          {shared.length > 0 ? (
            <ul className="space-y-2" aria-label="Open gaps">
              {shared.map(gapItem)}
            </ul>
          ) : (
            <p className="text-xs text-ink-3">
              {leads.length > 0 ? 'No gap here is stated by more than one paper. See the weaker leads.' : 'No open aspect was identified in this sub-problem.'}
            </p>
          )}

          <div className="space-y-2">
            {leads.length > 0 && (
              <Fold label="Weaker leads" count={leads.length} initiallyOpen={shared.length === 0}>
                <p className="mb-2 text-xs leading-relaxed text-ink-3">
                  Stated by one paper, or by none. A lead to look into, not yet a gap of the field: other approaches may not share it, and not finding
                  something in {sub.evidence?.papers ?? 'a few'} papers is not proof that nobody has done it.
                </p>
                <ul className="space-y-2">{leads.map(gapItem)}</ul>
              </Fold>
            )}
            {sub.solved.length > 0 && (
              <Fold label="Already solved" count={sub.solved.length}>
                <ul className="space-y-1.5">
                  {sub.solved.map((pt, i) => (
                    <li key={i} className="text-[13px] leading-snug text-ink">
                      {pt.point}
                      <PointSource point={pt} onOpenPaper={openPaper} />
                    </li>
                  ))}
                </ul>
              </Fold>
            )}
            {(sub.ruled_out?.length ?? 0) > 0 && (
              <Fold label="Ruled out by the check" count={sub.ruled_out?.length}>
                <RuledOut items={sub.ruled_out ?? []} onOpenPaper={openPaper} />
              </Fold>
            )}
            {sub.key_papers.length > 0 && (
              <Fold label="Key papers" count={Math.min(4, sub.key_papers.length)}>
                <PriorWorkList items={sub.key_papers.slice(0, 4)} />
              </Fold>
            )}
            <Fold label="How this was measured">
              <div className="space-y-1 text-xs leading-relaxed text-ink-2">
                {sub.about && <p>{sub.definition}</p>}
                <p>
                  Size and growth are counted from papers matching <code className="rounded bg-surface-alt px-1 py-0.5 text-ink-2">{sub.core_query}</code>
                  {sub.surveys > 0 && ` · ${sub.surveys} survey or benchmark paper${sub.surveys === 1 ? '' : 's'} among the top results`}
                  {sub.crowded && ' · many near-identical variants'}
                  {sub.evidence && ` · gaps judged from ${sub.evidence.papers} papers, ${sub.evidence.fulltext} read in full`}
                </p>
              </div>
            </Fold>
          </div>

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
            {sub.open.length > 0 && (
              <AskIdeas
                disabled={job !== null}
                title={job ? 'Another job is running.' : 'Propose ideas for the strongest gaps of this sub-problem. Each is searched for and reviewed before it is shown.'}
                onAsk={(resources) => onAskIdeas({ subproblem_id: sub.id, resources })}
              >
                <Lightbulb size={15} aria-hidden="true" />
                Propose ideas
              </AskIdeas>
            )}
            <span className="text-xs text-ink-3">Both cover the whole sub-problem rather than one gap.</span>
          </div>
        </div>
      )}
    </li>
  );
}

/** What the gap rests on and what the check found, in a few words. The full trail is under Details. */
function gapFacts(pt: SubproblemPoint): string {
  const support = supportOf(pt);
  const facts = [support === 'corroborated' ? `${1 + (pt.also_in?.length ?? 0)} papers state it` : support === 'single' ? '1 paper states it' : 'No paper states it'];
  const check = pt.check;
  if (!check || check.status === 'unchecked') {
    facts.push('not checked against the literature');
  } else {
    facts.push(`${check.screened} paper${check.screened === 1 ? '' : 's'} searched`);
    const near = check.closest.length;
    if (check.status === 'narrowed') facts.push('narrowed by the check');
    else if (near > 0) facts.push(`${near} come${near === 1 ? 's' : ''} close`);
    else if (!check.thin) facts.push('none come close');
    if (check.thin) facts.push('weak check');
  }
  if (pt.also_under?.length) facts.push(`also applies to ${pt.also_under.join(', ')}`);
  if (pt.outside) facts.push('its paper is one part short of the topic');
  return facts.join(' · ');
}

/** One gap: how open it is, a title, plain words, and the two things to do with it. */
function GapRow({
  point,
  study,
  ideaCount,
  onShowIdeas,
  onAskIdeas,
  busy,
  starting,
  waiting,
  onStudy,
  onOpenStudy,
  onOpenPaper,
}: {
  point: SubproblemPoint;
  study: StudySummary | undefined;
  /** Ideas already proposed for this gap. */
  ideaCount: number;
  onShowIdeas: () => void;
  /** Propose ideas for this gap, for what the reader can run. */
  onAskIdeas: (resources: IdeaResources) => void;
  busy: boolean;
  starting: boolean;
  waiting: boolean;
  onStudy: () => void;
  onOpenStudy: (id: string) => void;
  onOpenPaper: (id: string | null) => void;
}) {
  const [details, setDetails] = useState(false);
  const id = useId();
  const strong = supportOf(point) === 'corroborated';
  return (
    <li className="rounded-lg border border-line p-3">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <div className="min-w-[14rem] flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <LevelChip level={point.level ?? 'unverified'} />
            {point.title && <h3 className="text-sm font-semibold leading-snug text-ink">{point.title}</h3>}
          </div>
          <p className={`mt-1 text-[13px] ${point.title ? 'leading-relaxed text-ink-2' : 'leading-snug text-ink'}`}>
            <Glossed text={(point.title ? point.plain : point.point) ?? ''} />
          </p>
          <p className="mt-1 text-xs text-ink-3">{gapFacts(point)}</p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          <button type="button" className="btn btn-ghost" onClick={() => setDetails((v) => !v)} aria-expanded={details} aria-controls={id}>
            <ChevronDown size={15} className={`transition-transform ${details ? 'rotate-180' : ''}`} aria-hidden="true" />
            Details
          </button>
          {ideaCount > 0 ? (
            <button type="button" className="btn btn-ghost" title="See the ideas proposed for this gap." onClick={onShowIdeas}>
              <Lightbulb size={15} aria-hidden="true" />
              {`Ideas · ${ideaCount}`}
            </button>
          ) : (
            <AskIdeas
              className="btn btn-ghost"
              disabled={waiting}
              title={waiting ? 'Another job is running.' : 'Propose ideas for this gap from its evidence. Each is searched for and reviewed before it is shown.'}
              onAsk={onAskIdeas}
            >
              <Lightbulb size={15} aria-hidden="true" />
              Ideas
            </AskIdeas>
          )}
          {study ? (
            <button type="button" className="btn btn-outline" onClick={() => onOpenStudy(study.id)}>
              <BookOpenCheck size={15} aria-hidden="true" />
              Open study
            </button>
          ) : (
            <button
              type="button"
              className={`btn ${strong ? 'btn-accent' : 'btn-outline'}`}
              disabled={busy}
              title={waiting ? 'The study is created now; its reading plan starts when the running job finishes.' : undefined}
              onClick={onStudy}
            >
              {starting ? <Spinner size={15} /> : <BookOpenCheck size={15} aria-hidden="true" />}
              Study this gap
            </button>
          )}
        </div>
      </div>
      {details && (
        <div id={id} className="mt-3 border-t border-line pt-3">
          {point.title && (
            <p className="text-[13px] leading-snug text-ink">
              <span className="section-title mb-0.5 block">The gap, precisely</span>
              <Glossed text={point.point} />
            </p>
          )}
          <PointEvidence point={point} onOpenPaper={onOpenPaper} />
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
  return (
    <ul className="space-y-2">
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
