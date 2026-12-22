import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  ChevronDown,
  CircleHelp,
  FlaskConical,
  Lightbulb,
  RefreshCw,
  Search,
  ShieldAlert,
  Skull,
  Swords,
  Trash2,
  TrendingUp,
} from 'lucide-react';
import { api, type IdeaCritique } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { errorMessage, relTime, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { ErrorState, LoadingState, ScoreMeter, Spinner } from '../../lib/ui';
import { JobCard, PriorWorkList } from './shared';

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

/** "Stress-test my idea": an adversarial review of an idea the user brings. */
export default function StressSection({ needsKey, open }: { needsKey: ReactNode; /** A report to bring into view (asked for from an idea card). */ open?: { id: string; at: number } | null }) {
  const { currentId, settings, versions, lastCritiqueId, job, startJob, cancelJob, reportError } = useApp();
  const [critiques, setCritiques] = useState<IdeaCritique[] | null>(null);
  const [critiquesError, setCritiquesError] = useState<string | null>(null);
  const [idea, setIdea] = useState('');
  const [activeCritiqueId, setActiveCritiqueId] = useState<string | null>(null);
  const ideaRef = useRef<HTMLTextAreaElement>(null);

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
    setCritiques(null);
    setIdea('');
    setActiveCritiqueId(null);
  }, [currentId]);

  useEffect(() => {
    void loadCritiques();
  }, [loadCritiques, versions.critiques]);

  // A critique just finished: show it (once, even if this section is re-opened later).
  useEffect(() => {
    if (lastCritiqueId && lastCritiqueId !== shownCritiqueId) {
      shownCritiqueId = lastCritiqueId;
      setActiveCritiqueId(lastCritiqueId);
    }
  }, [lastCritiqueId]);

  const reportRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    setActiveCritiqueId(open.id);
    window.setTimeout(() => reportRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 60);
  }, [open]);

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

  const llmReady = settings?.meta.llm_ready ?? true;
  const critiqueRunning = job?.kind === 'critique';
  const activeCritique = critiques?.find((c) => c.id === activeCritiqueId) ?? null;

  return (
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
                      fatal flaws, the questions a tough referee would ask, and the cheapest experiment that could kill it. It is also
                      told what your frontier scan found next to the idea: the gaps, what is solved and what was ruled out.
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

                <div ref={reportRef} />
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
                            <span className="line-clamp-2 text-[13px] font-medium leading-snug text-ink">{c.title || truncate(c.idea, 140)}</span>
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
        {critique.title && <h3 className="mt-3 text-[15px] font-semibold leading-snug text-ink">{critique.title}</h3>}
        <p className={`${critique.title ? 'mt-1.5' : 'mt-3'} text-[14px] leading-relaxed text-ink`}>{critique.summary}</p>
        {critique.used_scan && (
          <p className="mt-2 text-xs leading-relaxed text-ink-3">The reviewer was told what your frontier scan found next to this idea: the gaps, what is solved and what was ruled out.</p>
        )}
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
