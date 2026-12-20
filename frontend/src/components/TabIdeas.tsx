import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  Bookmark,
  BookmarkCheck,
  ChevronDown,
  CircleHelp,
  ExternalLink,
  FlaskConical,
  Layers,
  Lightbulb,
  Radar,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Skull,
  Sparkles,
  Swords,
  Trash2,
  TrendingUp,
  X,
} from 'lucide-react';
import {
  api,
  type FrontierData,
  type GapVerification,
  type IdeaCritique,
  type MaturityStage,
  type NoveltyCheck,
  type PriorWork,
  type ResearchGap,
  type Subproblem,
} from '../api/client';
import { BRAND } from '../theme/tokens';
import { errorMessage, relTime, truncate } from '../lib/format';
import { useApp } from '../lib/store';
import { EmptyState, ErrorState, LoadingState, ProgressBar, ScoreMeter, Spinner } from '../lib/ui';

type Section = 'gaps' | 'stress';
type GapFilter = 'active' | 'saved' | 'dismissed' | 'ruled_out';

const GAP_TYPE: Record<ResearchGap['gap_type'], { label: string; hint: string }> = {
  unexplored: { label: 'Unexplored', hint: 'A direction nobody in this literature has tried' },
  contradiction: { label: 'Contradiction', hint: 'Papers report conflicting findings that nobody has reconciled' },
  methodological: { label: 'Methodological', hint: 'A weakness shared by the methods in use' },
  evaluation: { label: 'Evaluation', hint: 'Something the standard benchmarks and metrics fail to measure' },
  scaling: { label: 'Scaling', hint: 'Unknown behaviour at larger scale or in realistic settings' },
  transfer: { label: 'Transfer', hint: 'A technique from one cluster not yet applied to another' },
};

const NOVELTY_VERDICT: Record<NoveltyCheck['verdict'], { label: string; color: string; text: string }> = {
  open: { label: 'Still open', color: BRAND.green, text: 'A live search found no paper that already does this.' },
  partially_addressed: { label: 'Partially addressed', color: BRAND.gold, text: 'Related work exists; the gap is narrower than it looks.' },
  likely_addressed: { label: 'Likely addressed', color: BRAND.coral, text: 'A live search found work that appears to cover this.' },
  unchecked: { label: 'Not checked', color: '#8FA3B0', text: 'The live novelty search has not run for this gap.' },
};

const STAGE: Record<MaturityStage, { label: string; color: string; hint: string }> = {
  emerging: { label: 'Emerging', color: BRAND.teal, hint: 'Little literature yet; the questions are still being framed' },
  growing: { label: 'Growing', color: BRAND.green, hint: 'Output is accelerating and the main problems are not settled' },
  maturing: { label: 'Maturing', color: BRAND.gold, hint: 'Substantial literature; remaining gaps are narrower' },
  saturated: { label: 'Saturated', color: '#8FA3B0', hint: 'Large, slowing literature with surveys; new work is mostly incremental' },
};

const VERIFICATION: Record<GapVerification['status'], { label: string; color: string; text: string }> = {
  verified: { label: 'Survived refutation', color: BRAND.green, text: 'A targeted prior-work hunt found no paper that already does this.' },
  refined: { label: 'Narrowed, then survived', color: BRAND.gold, text: 'Part of it was already done, so the gap was narrowed to what is still open and checked again.' },
  ruled_out: { label: 'Ruled out', color: BRAND.coral, text: 'A paper already does this.' },
  unverified: { label: 'Not verified', color: '#8FA3B0', text: 'The prior-work hunt could not run for this gap.' },
};

const CRITIQUE_VERDICT: Record<IdeaCritique['verdict'], { label: string; color: string; ink: string }> = {
  promising: { label: 'Promising', color: BRAND.green, ink: '#102A3A' },
  needs_work: { label: 'Needs work', color: BRAND.gold, ink: '#102A3A' },
  already_done: { label: 'Already done', color: BRAND.coral, ink: '#FFFFFF' },
  fatally_flawed: { label: 'Fatally flawed', color: BRAND.coral, ink: '#FFFFFF' },
};

const SEVERITY: Record<'high' | 'medium' | 'low', { label: string; color: string }> = {
  high: { label: 'High', color: BRAND.coral },
  medium: { label: 'Medium', color: BRAND.gold },
  low: { label: 'Low', color: '#8FA3B0' },
};

let shownCritiqueId: string | null = null;

export default function TabIdeas() {
  const { currentId, workspace, settings, versions, lastCritiqueId, focusGapId, openGap, job, startJob, cancelJob, reportError, setSettingsOpen } =
    useApp();
  const [section, setSection] = useState<Section>('gaps');
  const [gaps, setGaps] = useState<ResearchGap[] | null>(null);
  const [critiques, setCritiques] = useState<IdeaCritique[] | null>(null);
  const [gapsError, setGapsError] = useState<string | null>(null);
  const [critiquesError, setCritiquesError] = useState<string | null>(null);
  const [idea, setIdea] = useState('');
  const [activeCritiqueId, setActiveCritiqueId] = useState<string | null>(null);
  const [gapFilter, setGapFilter] = useState<GapFilter>('active');
  const [frontier, setFrontier] = useState<FrontierData | null>(null);
  const ideaRef = useRef<HTMLTextAreaElement>(null);

  const loadGaps = useCallback(async () => {
    if (!currentId) return;
    try {
      setGaps(await api.getGaps(currentId));
      setGapsError(null);
      // The frontier view is supporting context; a failure there must not hide the gaps.
      api.getFrontier(currentId).then(setFrontier, () => undefined);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setGapsError(errorMessage(err));
    }
  }, [currentId, reportError]);

  const loadCritiques = useCallback(async () => {
    if (!currentId) return;
    try {
      setCritiques(await api.getCritiques(currentId));
      setCritiquesError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setCritiquesError(errorMessage(err));
    }
  }, [currentId, reportError]);

  useEffect(() => {
    setGaps(null);
    setFrontier(null);
    setCritiques(null);
    setIdea('');
    setActiveCritiqueId(null);
    setGapFilter('active');
  }, [currentId]);

  useEffect(() => {
    void loadGaps();
  }, [loadGaps, versions.gaps]);
  useEffect(() => {
    void loadCritiques();
  }, [loadCritiques, versions.critiques]);

  // A critique just finished: show it (once, even if this tab is re-opened later).
  useEffect(() => {
    if (lastCritiqueId && lastCritiqueId !== shownCritiqueId) {
      shownCritiqueId = lastCritiqueId;
      setActiveCritiqueId(lastCritiqueId);
      setSection('stress');
    }
  }, [lastCritiqueId]);

  // Opened from a Delta Impact Alert: reveal that gap whatever its status.
  useEffect(() => {
    if (!focusGapId || !gaps) return;
    const gap = gaps.find((g) => g.id === focusGapId);
    if (!gap) return;
    setSection('gaps');
    setGapFilter(gap.status === 'new' ? 'active' : gap.status);
    const timer = window.setTimeout(() => {
      document.getElementById(`gap-${focusGapId}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }, 80);
    return () => window.clearTimeout(timer);
  }, [focusGapId, gaps]);

  const setGapStatus = async (gap: ResearchGap, status: 'new' | 'saved' | 'dismissed') => {
    if (!currentId) return;
    const previous = gaps;
    setGaps((list) => (list ? list.map((g) => (g.id === gap.id ? { ...g, status } : g)) : list));
    try {
      await api.updateGap(currentId, gap.id, status);
    } catch (err) {
      setGaps(previous);
      reportError(err);
    }
  };

  const stressTest = (gap: ResearchGap) => {
    const text = [gap.title, gap.claim || gap.description, gap.proposed_approach && `Approach: ${gap.proposed_approach}`].filter(Boolean).join('\n\n');
    setIdea(text);
    setSection('stress');
    setActiveCritiqueId(null);
    window.setTimeout(() => ideaRef.current?.focus(), 60);
  };

  const submitIdea = async (e: FormEvent) => {
    e.preventDefault();
    const text = idea.trim();
    if (text.length < 20) return;
    setActiveCritiqueId(null);
    await startJob('critique', { idea: text });
  };

  const removeCritique = async (id: string) => {
    if (!currentId) return;
    if (!window.confirm('Delete this stress test?')) return;
    try {
      await api.deleteCritique(currentId, id);
      setCritiques((list) => (list ? list.filter((c) => c.id !== id) : list));
      if (activeCritiqueId === id) setActiveCritiqueId(null);
    } catch (err) {
      reportError(err);
    }
  };

  const counts = useMemo(() => {
    const list = gaps ?? [];
    return {
      active: list.filter((g) => g.status === 'new').length,
      saved: list.filter((g) => g.status === 'saved').length,
      dismissed: list.filter((g) => g.status === 'dismissed').length,
      ruled_out: list.filter((g) => g.status === 'ruled_out').length,
    };
  }, [gaps]);

  const shownGaps = useMemo(() => {
    const list = gaps ?? [];
    const wanted = gapFilter === 'active' ? 'new' : gapFilter;
    return list
      .filter((g) => g.status === wanted)
      .sort((a, b) => (b.rank_score ?? 0) - (a.rank_score ?? 0) || b.novelty + b.impact + b.feasibility - (a.novelty + a.impact + a.feasibility));
  }, [gaps, gapFilter]);

  if (!currentId) return null;

  const llmReady = settings?.meta.llm_ready ?? true;
  const noPapers = (workspace?.paper_count ?? 0) === 0;
  const gapsRunning = job?.kind === 'gaps';
  const critiqueRunning = job?.kind === 'critique';
  const activeCritique = critiques?.find((c) => c.id === activeCritiqueId) ?? null;

  const needsKey = (
    <EmptyState
      icon={<Lightbulb size={24} aria-hidden="true" />}
      title="Ideas need an LLM API key"
      action={
        <button type="button" className="btn btn-primary" onClick={() => setSettingsOpen(true)}>
          Open Settings
        </button>
      }
    >
      The frontier scan and the adversarial critic use the reasoning tier of your chosen provider.
    </EmptyState>
  );

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      {/* Section switch */}
      <div className="shrink-0 border-b border-line bg-surface px-3 py-2">
        <div className="mx-auto flex w-full max-w-5xl flex-wrap items-center gap-2">
          <div className="grid grid-cols-2 gap-1 rounded-lg bg-surface-alt p-1" role="tablist" aria-label="Ideas sections">
            <button
              type="button"
              role="tab"
              aria-selected={section === 'gaps'}
              className={`btn ${section === 'gaps' ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
              onClick={() => setSection('gaps')}
            >
              <Radar size={15} aria-hidden="true" />
              Research gaps
              {counts.active > 0 && <span className="badge bg-surface-alt text-ink-2">{counts.active}</span>}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={section === 'stress'}
              className={`btn ${section === 'stress' ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
              onClick={() => setSection('stress')}
            >
              <Swords size={15} aria-hidden="true" />
              Stress-test my idea
            </button>
          </div>
          {section === 'gaps' && !noPapers && llmReady && (
            <button type="button" className="btn btn-accent ml-auto" disabled={job !== null} onClick={() => void startJob('gaps')}>
              {gapsRunning ? <Spinner size={15} /> : (gaps?.length ?? 0) > 0 ? <RefreshCw size={15} aria-hidden="true" /> : <Sparkles size={15} aria-hidden="true" />}
              {gapsRunning ? 'Scanning…' : (gaps?.length ?? 0) > 0 ? 'Scan again' : 'Scan the frontier'}
            </button>
          )}
        </div>
      </div>

      <div className="scroll-y min-h-0 flex-1" style={{ paddingBottom: 'var(--sab)' }}>
        <div className="mx-auto w-full max-w-5xl px-3 py-4 sm:px-4">
          {section === 'gaps' ? (
            gapsError && !gaps ? (
              <ErrorState title="Could not load research gaps" message={gapsError} onRetry={() => void loadGaps()} />
            ) : !gaps ? (
              <LoadingState label="Loading research gaps…" />
            ) : gaps.length === 0 ? (
              gapsRunning ? (
                <>
                  <JobCard title="Scanning the frontier…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
                  {frontier && frontier.subproblems.length > 0 && <div className="mt-4"><FrontierPanel frontier={frontier} /></div>}
                </>
              ) : !llmReady ? (
                needsKey
              ) : (
                <EmptyState
                  icon={<Radar size={24} aria-hidden="true" />}
                  title={noPapers ? 'Build the map before looking for gaps' : 'No research gaps yet'}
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
                    : 'The scan splits the field into sub-problems, searches each one in depth, and measures how settled it is. Gaps are proposed only where the field is still young, and each one must survive an attempt to find the paper that already solved it. Expect a few minutes.'}
                </EmptyState>
              )
            ) : (
              <>
                {gapsRunning && (
                  <div className="mb-4">
                    <JobCard title="Scanning the frontier…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
                  </div>
                )}
                {frontier && frontier.subproblems.length > 0 && (
                  <div className="mb-4">
                    <FrontierPanel frontier={frontier} />
                  </div>
                )}
                <div className="mb-3 flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      ['active', 'To review', counts.active],
                      ['saved', 'Saved', counts.saved],
                      ['dismissed', 'Dismissed', counts.dismissed],
                      ['ruled_out', 'Ruled out', counts.ruled_out],
                    ] as [GapFilter, string, number][]
                  ).map(([id, label, n]) => (
                    <button key={id} type="button" className={`chip ${gapFilter === id ? 'chip-on' : ''}`} aria-pressed={gapFilter === id} onClick={() => setGapFilter(id)}>
                      {label}
                      <span className={gapFilter === id ? 'text-white/70' : 'text-ink-3'}>{n}</span>
                    </button>
                  ))}
                </div>
                {shownGaps.length === 0 ? (
                  <p className="rounded-xl border border-dashed border-line px-4 py-10 text-center text-sm text-ink-2">
                    {gapFilter === 'active'
                      ? 'Every gap has been reviewed. Scan again after the next literature update.'
                      : gapFilter === 'saved'
                        ? 'Gaps you save are kept here and re-checked whenever new papers arrive.'
                        : gapFilter === 'ruled_out'
                          ? 'No candidate was refuted in the last scan.'
                          : 'Nothing dismissed.'}
                  </p>
                ) : (
                  <div className="grid gap-3 lg:grid-cols-2">
                    {gapFilter === 'ruled_out' && (
                      <p className="text-[13px] leading-relaxed text-ink-2 lg:col-span-2">
                        Candidates the scan proposed and then refuted itself: each was already done by the paper shown. They are kept so you
                        can see what was considered, and why it is not a gap.
                      </p>
                    )}
                    {shownGaps.map((g) => (
                      <GapCard
                        key={g.id}
                        gap={g}
                        focused={g.id === focusGapId}
                        onStatus={(st) => void setGapStatus(g, st)}
                        onStressTest={() => stressTest(g)}
                        onClearFocus={() => openGap(null)}
                      />
                    ))}
                  </div>
                )}
              </>
            )
          ) : (
            <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_17rem]">
              <div className="min-w-0 space-y-4">
                {!llmReady ? (
                  needsKey
                ) : (
                  <form onSubmit={submitIdea} className="card p-4">
                    <label htmlFor="idea-input" className="flex items-center gap-2 text-sm font-semibold text-ink">
                      <Swords size={16} aria-hidden="true" />
                      Describe your idea
                    </label>
                    <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
                      An adversarial reviewer searches arXiv and the citation indexes for prior work, then attacks the idea: novelty,
                      fatal flaws, the questions a tough referee would ask, and the cheapest experiment that could kill it.
                    </p>
                    <textarea
                      id="idea-input"
                      ref={ideaRef}
                      className="field mt-3 min-h-[132px] resize-y"
                      placeholder="State the hypothesis, the method you would use and what result would count as success. The more specific, the sharper the critique."
                      value={idea}
                      maxLength={6000}
                      onChange={(e) => setIdea(e.target.value)}
                    />
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs text-ink-3">
                        {idea.trim().length < 20 ? 'Write at least a couple of sentences.' : `${idea.trim().length} characters`}
                      </span>
                      <button type="submit" className="btn btn-accent" disabled={job !== null || idea.trim().length < 20}>
                        {critiqueRunning ? <Spinner size={15} /> : <Swords size={15} aria-hidden="true" />}
                        {critiqueRunning ? 'Stress-testing…' : 'Stress-test this idea'}
                      </button>
                    </div>
                  </form>
                )}

                {critiqueRunning && (
                  <JobCard title="The critic is at work…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />
                )}

                {activeCritique ? (
                  <CritiqueReport critique={activeCritique} onDelete={() => void removeCritique(activeCritique.id)} onReuse={() => setIdea(activeCritique.idea)} />
                ) : (
                  !critiqueRunning &&
                  llmReady &&
                  critiques &&
                  critiques.length > 0 && (
                    <p className="rounded-xl border border-dashed border-line px-4 py-8 text-center text-sm text-ink-2">
                      Pick a past stress test to read its report.
                    </p>
                  )
                )}
              </div>

              <aside aria-label="Past stress tests" className="min-w-0">
                <h3 className="section-title mb-2">Past stress tests</h3>
                {critiquesError && !critiques ? (
                  <ErrorState message={critiquesError} onRetry={() => void loadCritiques()} className="!min-h-[120px]" />
                ) : !critiques ? (
                  <LoadingState className="!min-h-[120px]" />
                ) : critiques.length === 0 ? (
                  <p className="text-[13px] text-ink-3">Reports are kept here so you can compare versions of an idea.</p>
                ) : (
                  <ul className="space-y-1.5">
                    {critiques.map((c) => {
                      const v = CRITIQUE_VERDICT[c.verdict];
                      const on = c.id === activeCritiqueId;
                      return (
                        <li key={c.id}>
                          <button
                            type="button"
                            aria-pressed={on}
                            onClick={() => setActiveCritiqueId(on ? null : c.id)}
                            className={`tap-row w-full rounded-lg border p-2.5 text-left ${
                              on ? 'border-brand-hover bg-surface shadow-card' : 'border-line bg-surface hover:bg-surface-alt'
                            }`}
                          >
                            <span className="line-clamp-2 text-[13px] font-medium leading-snug text-ink">{truncate(c.idea, 140)}</span>
                            <span className="mt-1.5 flex items-center gap-2">
                              <span className="badge" style={{ background: v.color, color: v.ink }}>
                                {v.label}
                              </span>
                              <span className="text-[11px] text-ink-3">{relTime(c.created_at)}</span>
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </aside>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function JobCard({ title, stage, progress, onCancel }: { title: string; stage: string; progress: number; onCancel: () => void }) {
  return (
    <div className="card p-4" role="status">
      <div className="flex items-center gap-3">
        <Spinner size={18} className="text-accent" />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold text-ink">{title}</div>
          <div className="truncate text-[13px] text-ink-2">{stage || 'Starting'}</div>
        </div>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          <X size={15} aria-hidden="true" />
          Cancel
        </button>
      </div>
      <ProgressBar value={progress} indeterminate={progress <= 0} className="mt-3" />
    </div>
  );
}

function PriorWorkList({ items }: { items: PriorWork[] }) {
  const { openPaper } = useApp();
  const SOURCE: Record<PriorWork['source'], string> = {
    arxiv: 'arXiv',
    openalex: 'OpenAlex',
    semantic_scholar: 'Semantic Scholar',
    workspace: 'In this workspace',
  };
  return (
    <ul className="space-y-2">
      {items.map((p, i) => (
        <li key={`${p.url}-${i}`} className="rounded-lg border border-line p-2.5">
          <div className="flex items-start gap-2">
            <div className="min-w-0 flex-1">
              {p.paper_id ? (
                <button type="button" className="text-left text-[13px] font-medium leading-snug text-link hover:underline" onClick={() => openPaper(p.paper_id)}>
                  {p.title}
                </button>
              ) : p.url ? (
                <a href={p.url} target="_blank" rel="noopener noreferrer" className="text-[13px] font-medium leading-snug text-link hover:underline">
                  {p.title}
                  <ExternalLink size={12} className="ml-1 inline -translate-y-px" aria-hidden="true" />
                </a>
              ) : (
                <span className="text-[13px] font-medium leading-snug text-ink">{p.title}</span>
              )}
              <div className="mt-0.5 text-[11px] text-ink-3">{[SOURCE[p.source], p.year].filter(Boolean).join(' · ')}</div>
            </div>
          </div>
          {p.overlap && <p className="mt-1.5 text-xs leading-relaxed text-ink-2">{p.overlap}</p>}
        </li>
      ))}
    </ul>
  );
}

function GapCard({
  gap,
  focused,
  onStatus,
  onStressTest,
  onClearFocus,
}: {
  gap: ResearchGap;
  focused: boolean;
  onStatus: (status: 'new' | 'saved' | 'dismissed') => void;
  onStressTest: () => void;
  onClearFocus: () => void;
}) {
  const { openPaper } = useApp();
  const [open, setOpen] = useState(focused);
  useEffect(() => {
    if (focused) setOpen(true);
  }, [focused]);
  const type = GAP_TYPE[gap.gap_type] ?? { label: gap.gap_type, hint: '' };
  const novelty = NOVELTY_VERDICT[gap.novelty_check.verdict] ?? NOVELTY_VERDICT.unchecked;
  const check = gap.verification ?? null;
  // Gaps from a frontier scan carry a verification record; older ones only have the light novelty check.
  const verdict = check ? VERIFICATION[check.status] ?? VERIFICATION.unverified : novelty;
  const ruledOut = gap.status === 'ruled_out';
  const stage = gap.subproblem ? STAGE[gap.subproblem.stage] : null;
  const otherPrior = gap.novelty_check.prior_work.filter((p) => p.title !== check?.solved_by?.title);

  return (
    <article
      id={`gap-${gap.id}`}
      className={`card flex flex-col p-4 ${focused ? 'ring-2 ring-accent' : ''}`}
      onPointerDown={focused ? onClearFocus : undefined}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="badge bg-brand text-white dark:bg-brand-hover" title={type.hint}>
          {type.label}
        </span>
        <span
          className="badge"
          style={{ background: `${verdict.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${verdict.color}80` }}
          title={verdict.text}
        >
          <span className="h-2 w-2 rounded-full" style={{ background: verdict.color }} aria-hidden="true" />
          {verdict.label}
        </span>
        {gap.subproblem && stage && (
          <span className="badge bg-surface-alt text-ink-2" title={`Sub-problem (${stage.label.toLowerCase()}): ${stage.hint}`}>
            <span className="h-2 w-2 rounded-full" style={{ background: stage.color }} aria-hidden="true" />
            {gap.subproblem.name}
          </span>
        )}
      </div>
      <h3 className="mt-2 text-[15px] font-semibold leading-snug text-ink">{gap.title}</h3>
      <p className="mt-1.5 text-[13px] leading-relaxed text-ink-2">{gap.claim || gap.description}</p>
      {check && check.status !== 'unverified' && (
        <p className="mt-2 flex items-start gap-1.5 text-xs leading-relaxed text-ink-2">
          {ruledOut ? (
            <ShieldAlert size={14} className="mt-px shrink-0" style={{ color: BRAND.coral }} aria-hidden="true" />
          ) : (
            <ShieldCheck size={14} className="mt-px shrink-0" style={{ color: verdict.color }} aria-hidden="true" />
          )}
          <span>
            {ruledOut && check.solved_by ? (
              <>
                Already done by <span className="font-medium text-ink">{check.solved_by.title}</span>
                {check.solved_by.year ? ` (${check.solved_by.year})` : ''}.
              </>
            ) : (
              <>
                {verdict.text} {check.screened} paper{check.screened === 1 ? '' : 's'} read across {check.searches} search
                {check.searches === 1 ? '' : 'es'}.
              </>
            )}
          </span>
        </p>
      )}

      <div className="mt-3 grid grid-cols-3 gap-3">
        <ScoreMeter label="Novelty" value={gap.novelty} color={BRAND.teal} />
        <ScoreMeter label="Feasibility" value={gap.feasibility} color={BRAND.green} />
        <ScoreMeter label="Impact" value={gap.impact} color={BRAND.gold} />
      </div>

      <button
        type="button"
        className="tap-row mt-3 flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <ChevronDown size={14} className={`transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
        {open ? 'Hide details' : check ? 'Evidence, approach and how it was verified' : 'Evidence, approach and novelty check'}
      </button>

      {open && (
        <div className="mt-2 space-y-3 border-t border-line pt-3">
          {gap.why_now && <Detail icon={<TrendingUp size={13} aria-hidden="true" />} label="Why now" text={gap.why_now} />}
          {gap.proposed_approach && <Detail icon={<Lightbulb size={13} aria-hidden="true" />} label="Proposed approach" text={gap.proposed_approach} />}
          {gap.first_experiment && <Detail icon={<FlaskConical size={13} aria-hidden="true" />} label="First experiment" text={gap.first_experiment} />}

          {gap.evidence.length > 0 && (
            <div>
              <div className="section-title mb-1.5">Evidence</div>
              <ul className="space-y-1.5">
                {gap.evidence.map((e, i) => (
                  <li key={`${e.paper_id}-${i}`} className="text-[13px] leading-snug">
                    <button type="button" className="text-left font-medium text-link hover:underline" onClick={() => openPaper(e.paper_id)}>
                      {e.title}
                    </button>
                    {e.note && <span className="block text-xs leading-relaxed text-ink-2">{e.note}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {check ? (
            <div>
              <div className="section-title mb-1.5 flex items-center gap-1.5">
                <Search size={12} aria-hidden="true" />
                How it was verified
                {gap.novelty_check.checked_at && <span className="font-medium normal-case tracking-normal">· {relTime(gap.novelty_check.checked_at)}</span>}
              </div>
              {gap.original_claim && gap.original_claim !== gap.claim && (
                <p className="mb-2 rounded-lg bg-surface-alt px-2.5 py-2 text-xs leading-relaxed text-ink-2">
                  <span className="font-semibold text-ink">First stated as:</span> {gap.original_claim}
                </p>
              )}
              <ol className="space-y-2">
                {check.rounds.map((r, i) => (
                  <li key={i} className="rounded-lg border border-line p-2.5">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
                      <span className="font-semibold text-ink">Round {i + 1}</span>
                      <span className="text-ink-3">{r.screened} papers read</span>
                      <span
                        className="badge"
                        style={{
                          background: `${r.verdict === 'solved' ? BRAND.coral : r.verdict === 'partially_solved' ? BRAND.gold : BRAND.green}26`,
                          color: 'rgb(var(--c-ink))',
                        }}
                      >
                        {r.verdict === 'solved' ? 'Refuted' : r.verdict === 'partially_solved' ? 'Partly done' : 'Not refuted'}
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {r.queries.map((q) => (
                        <code key={q} className="rounded bg-surface-alt px-1.5 py-0.5 text-[11px] text-ink-2">
                          {q}
                        </code>
                      ))}
                    </div>
                    {r.note && <p className="mt-1.5 text-xs leading-relaxed text-ink-2">{r.note}</p>}
                  </li>
                ))}
              </ol>
              {check.solved_by && (
                <div className="mt-2">
                  <div className="section-title mb-1.5">Already done by</div>
                  <PriorWorkList items={[check.solved_by]} />
                </div>
              )}
              {otherPrior.length > 0 && (
                <div className="mt-2">
                  <div className="section-title mb-1.5">{ruledOut ? 'Other close work' : 'Closest prior work, and what it leaves open'}</div>
                  <PriorWorkList items={otherPrior} />
                </div>
              )}
            </div>
          ) : (
            <div>
              <div className="section-title mb-1.5 flex items-center gap-1.5">
                <Search size={12} aria-hidden="true" />
                Live novelty check
                {gap.novelty_check.checked_at && <span className="font-medium normal-case tracking-normal">· {relTime(gap.novelty_check.checked_at)}</span>}
              </div>
              <p className="text-[13px] leading-relaxed text-ink-2">{gap.novelty_check.rationale || novelty.text}</p>
              {gap.novelty_check.prior_work.length > 0 && (
                <div className="mt-2">
                  <PriorWorkList items={gap.novelty_check.prior_work} />
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {!ruledOut && (
      <div className="mt-auto flex flex-wrap items-center gap-2 pt-4">
        <button type="button" className="btn btn-outline" onClick={onStressTest}>
          <Swords size={15} aria-hidden="true" />
          Stress-test this
        </button>
        <div className="ml-auto flex items-center gap-1">
          {gap.status === 'saved' ? (
            <button type="button" className="btn btn-ghost" onClick={() => onStatus('new')} aria-pressed="true">
              <BookmarkCheck size={15} className="text-accent" aria-hidden="true" />
              Saved
            </button>
          ) : (
            <button type="button" className="btn btn-ghost" onClick={() => onStatus('saved')}>
              <Bookmark size={15} aria-hidden="true" />
              Save
            </button>
          )}
          {gap.status === 'dismissed' ? (
            <button type="button" className="btn btn-ghost" onClick={() => onStatus('new')}>
              Restore
            </button>
          ) : (
            <button type="button" className="btn btn-ghost" onClick={() => onStatus('dismissed')}>
              <X size={15} aria-hidden="true" />
              Dismiss
            </button>
          )}
        </div>
      </div>
      )}
    </article>
  );
}

// ───────────────────────────── Frontier panel ─────────────────────────────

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

function SubproblemRow({ sub }: { sub: Subproblem }) {
  const [open, setOpen] = useState(false);
  const stage = STAGE[sub.stage] ?? STAGE.maturing;
  const size = sub.total_papers === null ? 'size unknown' : `${sub.total_papers.toLocaleString()} paper${sub.total_papers === 1 ? '' : 's'}`;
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
            {` · ${sub.open.length} open aspect${sub.open.length === 1 ? '' : 's'}`}
          </span>
        </span>
        <span className="hidden shrink-0 sm:block">
          <YearBars byYear={sub.by_year} color={stage.color} />
        </span>
        <span
          className="badge shrink-0"
          style={{ background: `${stage.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${stage.color}80` }}
          title={stage.hint}
        >
          <span className="h-2 w-2 rounded-full" style={{ background: stage.color }} aria-hidden="true" />
          {stage.label}
        </span>
      </button>
      {open && (
        <div className="space-y-3 px-3 pb-3 pl-9">
          <p className="text-[13px] leading-relaxed text-ink-2">{sub.definition}</p>
          {sub.summary && <p className="text-[13px] leading-relaxed text-ink">{sub.summary}</p>}
          <p className="text-xs text-ink-3">
            Measured from papers matching <code className="rounded bg-surface-alt px-1 py-0.5 text-ink-2">{sub.core_query}</code>
            {sub.surveys > 0 && ` · ${sub.surveys} survey or benchmark paper${sub.surveys === 1 ? '' : 's'} among the top results`}
            {sub.crowded && ' · many near-identical variants'}
          </p>
          <div className="grid gap-3 md:grid-cols-2">
            <PointList title="Still open" color={BRAND.accent} points={sub.open} empty="No open aspect was identified." />
            <PointList title="Already solved" color={BRAND.green} points={sub.solved} empty="Nothing was identified as convincingly solved." />
          </div>
          {sub.key_papers.length > 0 && (
            <div>
              <div className="section-title mb-1.5">Key papers</div>
              <PriorWorkList items={sub.key_papers.slice(0, 4)} />
            </div>
          )}
        </div>
      )}
    </li>
  );
}

function PointList({ title, color, points, empty }: { title: string; color: string; points: Subproblem['open']; empty: string }) {
  const { openPaper } = useApp();
  return (
    <div>
      <div className="section-title mb-1.5 flex items-center gap-1.5">
        <span className="h-2 w-2 rounded-full" style={{ background: color }} aria-hidden="true" />
        {title}
      </div>
      {points.length === 0 ? (
        <p className="text-xs text-ink-3">{empty}</p>
      ) : (
        <ul className="space-y-1.5">
          {points.map((pt, i) => (
            <li key={i} className="text-[13px] leading-snug text-ink">
              {pt.point}
              {pt.paper &&
                (pt.paper.paper_id ? (
                  <button type="button" className="mt-0.5 block text-left text-xs text-link hover:underline" onClick={() => openPaper(pt.paper?.paper_id ?? null)}>
                    {truncate(pt.paper.title, 90)}
                  </button>
                ) : pt.paper.url ? (
                  <a href={pt.paper.url} target="_blank" rel="noopener noreferrer" className="mt-0.5 block text-xs text-link hover:underline">
                    {truncate(pt.paper.title, 90)}
                  </a>
                ) : (
                  <span className="mt-0.5 block text-xs text-ink-3">{truncate(pt.paper.title, 90)}</span>
                ))}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function FrontierPanel({ frontier }: { frontier: FrontierData }) {
  const [open, setOpen] = useState(true);
  const frontierCount = frontier.subproblems.filter((sp) => sp.is_frontier).length;
  return (
    <section className="card overflow-hidden" aria-label="Field frontier">
      <button
        type="button"
        className="tap-row flex w-full items-center gap-2 px-3 py-2.5 text-left hover:bg-surface-alt"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <Layers size={16} className="shrink-0 text-ink-2" aria-hidden="true" />
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold text-ink">Where the field is still open</span>
          <span className="block text-xs text-ink-2">
            {frontier.subproblems.length} sub-problems measured, {frontierCount} on the frontier
            {frontier.updated_at ? ` · scanned ${relTime(frontier.updated_at)}` : ''}. Gaps are proposed only inside frontier sub-problems.
          </span>
        </span>
        <ChevronDown size={15} className={`shrink-0 text-ink-3 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
      </button>
      {open && (
        <ul className="border-t border-line">
          {frontier.subproblems.map((sp) => (
            <SubproblemRow key={sp.id} sub={sp} />
          ))}
        </ul>
      )}
    </section>
  );
}

function Detail({ icon, label, text }: { icon: ReactNode; label: string; text: string }) {
  return (
    <div>
      <div className="section-title mb-0.5 flex items-center gap-1.5">
        {icon}
        {label}
      </div>
      <p className="text-[13px] leading-relaxed text-ink">{text}</p>
    </div>
  );
}

function CritiqueReport({ critique, onDelete, onReuse }: { critique: IdeaCritique; onDelete: () => void; onReuse: () => void }) {
  const v = CRITIQUE_VERDICT[critique.verdict] ?? CRITIQUE_VERDICT.needs_work;
  const [ideaOpen, setIdeaOpen] = useState(false);
  return (
    <article className="card overflow-hidden" aria-label="Stress test report">
      <header className="border-b border-line p-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="badge !px-2 !py-1 text-xs" style={{ background: v.color, color: v.ink }}>
            {v.label}
          </span>
          <span className="text-xs text-ink-3">Reviewed {relTime(critique.created_at)}</span>
          <div className="ml-auto flex items-center gap-1">
            <button type="button" className="btn btn-ghost" onClick={onReuse}>
              <RefreshCw size={15} aria-hidden="true" />
              Revise idea
            </button>
            <button type="button" className="icon-btn" onClick={onDelete} aria-label="Delete this stress test">
              <Trash2 size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <p className="mt-3 text-[14px] leading-relaxed text-ink">{critique.summary}</p>
        <div className="mt-4 grid grid-cols-3 gap-4">
          <ScoreMeter label="Novelty" value={critique.novelty} max={10} color={BRAND.teal} />
          <ScoreMeter label="Feasibility" value={critique.feasibility} max={10} color={BRAND.green} />
          <ScoreMeter label="Impact" value={critique.impact} max={10} color={BRAND.gold} />
        </div>
        <button
          type="button"
          className="tap-row mt-3 flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink"
          onClick={() => setIdeaOpen((o) => !o)}
          aria-expanded={ideaOpen}
        >
          <ChevronDown size={14} className={`transition-transform ${ideaOpen ? '' : '-rotate-90'}`} aria-hidden="true" />
          The idea as submitted
        </button>
        {ideaOpen && <p className="mt-2 whitespace-pre-wrap rounded-lg bg-surface-alt p-3 text-[13px] leading-relaxed text-ink-2">{critique.idea}</p>}
      </header>

      <div className="space-y-5 p-4">
        {critique.fatal_flaws.length > 0 && (
          <section className="rounded-lg border border-coral/50 bg-coral/10 p-3">
            <h4 className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Skull size={15} className="text-coral" aria-hidden="true" />
              Fatal flaws
            </h4>
            <ul className="mt-2 list-disc space-y-1.5 pl-5 text-[13px] leading-relaxed text-ink">
              {critique.fatal_flaws.map((f, i) => (
                <li key={i}>{f}</li>
              ))}
            </ul>
          </section>
        )}

        {critique.closest_prior_work.length > 0 && (
          <section>
            <h4 className="section-title mb-2 flex items-center gap-1.5">
              <Search size={12} aria-hidden="true" />
              Closest prior work
            </h4>
            <PriorWorkList items={critique.closest_prior_work} />
          </section>
        )}

        {critique.weaknesses.length > 0 && (
          <section>
            <h4 className="section-title mb-2 flex items-center gap-1.5">
              <ShieldAlert size={12} aria-hidden="true" />
              Weaknesses
            </h4>
            <ul className="space-y-2">
              {[...critique.weaknesses]
                .sort((a, b) => ['high', 'medium', 'low'].indexOf(a.severity) - ['high', 'medium', 'low'].indexOf(b.severity))
                .map((w, i) => {
                  const s = SEVERITY[w.severity] ?? SEVERITY.medium;
                  return (
                    <li key={i} className="rounded-lg border border-line p-3">
                      <div className="flex items-start gap-2">
                        <span
                          className="badge mt-px shrink-0"
                          style={{ background: `${s.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${s.color}80` }}
                        >
                          <span className="h-2 w-2 rounded-full" style={{ background: s.color }} aria-hidden="true" />
                          {s.label}
                        </span>
                        <p className="text-[13px] font-medium leading-relaxed text-ink">{w.issue}</p>
                      </div>
                      {w.mitigation && (
                        <p className="mt-1.5 text-[13px] leading-relaxed text-ink-2">
                          <span className="font-semibold text-ink">Mitigation: </span>
                          {w.mitigation}
                        </p>
                      )}
                    </li>
                  );
                })}
            </ul>
          </section>
        )}

        {critique.kill_experiment && (
          <section className="rounded-lg border border-accent/60 bg-accent/10 p-3">
            <h4 className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <FlaskConical size={15} className="text-accent" aria-hidden="true" />
              Kill experiment
            </h4>
            <p className="mt-1 text-xs text-ink-2">The cheapest test that could falsify the idea. Run this first.</p>
            <p className="mt-2 text-[13px] leading-relaxed text-ink">{critique.kill_experiment}</p>
          </section>
        )}

        <BulletSection icon={<CircleHelp size={12} aria-hidden="true" />} title="Questions a reviewer will ask" items={critique.reviewer_questions} ordered />
        <BulletSection icon={<TrendingUp size={12} aria-hidden="true" />} title="Moves that would strengthen it" items={critique.strengthening_moves} />
        <BulletSection icon={<Lightbulb size={12} aria-hidden="true" />} title="Pivots worth considering" items={critique.pivots} />

        {critique.queries_used.length > 0 && (
          <section>
            <h4 className="section-title mb-2">Live searches run</h4>
            <div className="flex flex-wrap gap-1.5">
              {critique.queries_used.map((q, i) => (
                <span key={i} className="badge bg-surface-alt font-mono font-medium text-ink-2">
                  {q}
                </span>
              ))}
            </div>
          </section>
        )}
      </div>
    </article>
  );
}

function BulletSection({ icon, title, items, ordered = false }: { icon: ReactNode; title: string; items: string[]; ordered?: boolean }) {
  if (items.length === 0) return null;
  const List = ordered ? 'ol' : 'ul';
  return (
    <section>
      <h4 className="section-title mb-2 flex items-center gap-1.5">
        {icon}
        {title}
      </h4>
      <List className={`space-y-1.5 pl-5 text-[13px] leading-relaxed text-ink ${ordered ? 'list-decimal' : 'list-disc'}`}>
        {items.map((item, i) => (
          <li key={i}>{item}</li>
        ))}
      </List>
    </section>
  );
}
