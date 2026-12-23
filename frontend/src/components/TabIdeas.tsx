import { useCallback, useEffect, useState } from 'react';
import { BookOpenCheck, Globe2, Lightbulb, Radar, Swords } from 'lucide-react';
import { api, type IdeaBatch, type JobOptions, type StudySummary } from '../api/client';
import { errorMessage, relTime } from '../lib/format';
import { useApp } from '../lib/store';
import { EmptyState, ErrorState, LoadingState, ProgressBar } from '../lib/ui';
import FrontierSection, { type StartStudy } from './ideas/FrontierSection';
import IdeasSection from './ideas/IdeasSection';
import StressSection from './ideas/StressSection';
import StudyView from './StudyView';

type Section = 'frontier' | 'studies' | 'ideas';

/**
 * The Frontier tab: find where the field is open (Frontier), master a gap you chose (Studies),
 * and get ideas for a gap, or have one of your own attacked (Ideas).
 */
export default function TabIdeas() {
  const { currentId, versions, lastCritiqueId, lastIdeasId, openStudyId, openStudy, job, startJob, reportError, setSettingsOpen, toast } = useApp();
  const [ideas, setIdeas] = useState<IdeaBatch[] | null>(null);
  const [ideasError, setIdeasError] = useState<string | null>(null);
  const [report, setReport] = useState<{ id: string; at: number } | null>(null);
  const [section, setSection] = useState<Section>('frontier');
  const [studies, setStudies] = useState<StudySummary[] | null>(null);
  const [studiesError, setStudiesError] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);

  const loadStudies = useCallback(async () => {
    if (!currentId) return;
    try {
      setStudies(await api.listStudies(currentId));
      setStudiesError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setStudiesError(errorMessage(err));
    }
  }, [currentId, reportError]);

  const loadIdeas = useCallback(async () => {
    if (!currentId) return;
    try {
      setIdeas(await api.listIdeas(currentId));
      setIdeasError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setIdeasError(errorMessage(err));
    }
  }, [currentId, reportError]);

  useEffect(() => {
    setStudies(null);
    setIdeas(null);
    setSection('frontier');
  }, [currentId]);

  useEffect(() => {
    void loadIdeas();
  }, [loadIdeas, versions.ideas]);

  // Ideas just arrived: show them.
  useEffect(() => {
    if (lastIdeasId) setSection('ideas');
  }, [lastIdeasId]);

  useEffect(() => {
    void loadStudies();
  }, [loadStudies, versions.studies]);

  // A stress test just finished: bring its report into view.
  useEffect(() => {
    if (lastCritiqueId) setSection('ideas');
  }, [lastCritiqueId]);

  const startStudy: StartStudy = async (body) => {
    if (!currentId || starting) return;
    setStarting(body.level === 'field' ? 'field' : body.subproblem_id ? (body.focus ? `${body.subproblem_id}:${body.focus}` : body.subproblem_id) : 'own');
    try {
      const study = await api.createStudy(currentId, body);
      void loadStudies();
      setSection('studies');
      openStudy(study.id);
      if (job) toast('info', 'Study created. Build its reading plan when the running job has finished.');
      else await startJob('study_plan', { study_id: study.id });
    } catch (err) {
      reportError(err, 'The study could not be created');
    } finally {
      setStarting(null);
    }
  };

  /** Ask for ideas on a gap, a sub-problem or a study. They arrive in the Ideas section. */
  const askIdeas = async (options: JobOptions) => {
    if (await startJob('ideas', options)) {
      if (openStudyId) toast('info', 'Proposing ideas for this gap. They will be under Frontier, Ideas.');
      else setSection('ideas');
    }
  };

  if (!currentId) return null;

  if (openStudyId) {
    const mine = (ideas ?? []).filter((b) => b.origin.study_id === openStudyId).reduce((n, b) => n + b.ideas.length, 0);
    return (
      <StudyView
        key={openStudyId}
        studyId={openStudyId}
        ideaCount={mine}
        onShowIdeas={() => {
          openStudy(null);
          setSection('ideas');
        }}
        onAskIdeas={(resources) => void askIdeas({ study_id: openStudyId, resources })}
        onBack={() => {
          openStudy(null);
          setSection('studies');
          void loadStudies();
        }}
      />
    );
  }

  const needsKey = (
    <EmptyState
      icon={<Lightbulb size={24} aria-hidden="true" />}
      title="This needs an LLM API key"
      action={
        <button type="button" className="btn btn-primary" onClick={() => setSettingsOpen(true)}>
          Open Settings
        </button>
      }
    >
      The frontier scan, reading plans and the adversarial critic use the models of your chosen provider.
    </EmptyState>
  );

  const fresh = (studies ?? []).reduce((n, st) => n + st.watch.new_count, 0);
  const tabs: { id: Section; label: string; short: string; icon: typeof Radar; count?: number; fresh?: number }[] = [
    { id: 'frontier', label: 'Frontier', short: 'Frontier', icon: Radar },
    { id: 'studies', label: 'Studies', short: 'Studies', icon: BookOpenCheck, count: studies?.length, fresh },
    { id: 'ideas', label: 'Ideas', short: 'Ideas', icon: Lightbulb, count: (ideas ?? []).reduce((n, b) => n + b.ideas.length, 0) || undefined },
  ];

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <div className="shrink-0 border-b border-line bg-surface py-2">
        <div className="page-x mx-auto w-full max-w-[1760px]">
          <div className="grid max-w-xl grid-cols-3 gap-1 rounded-lg bg-surface-alt p-1" role="tablist" aria-label="Frontier sections">
            {tabs.map((t) => {
              const Icon = t.icon;
              const on = section === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={on}
                  aria-label={t.label}
                  className={`btn min-w-0 !px-2 ${on ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
                  onClick={() => setSection(t.id)}
                >
                  <Icon size={15} className="shrink-0" aria-hidden="true" />
                  <span className="truncate sm:hidden">{t.short}</span>
                  <span className="hidden truncate sm:inline">{t.label}</span>
                  {t.count ? <span className={`badge bg-surface-alt text-ink-2 ${t.fresh ? 'hidden sm:inline-flex' : ''}`}>{t.count}</span> : null}
                  {t.fresh ? (
                    <span className="badge shrink-0 bg-accent text-accent-ink" title="New papers for the gaps you are studying" aria-label={`${t.fresh} new`}>
                      {t.fresh}
                      <span className="hidden sm:inline">new</span>
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      <div className="scroll-y min-h-0 flex-1" style={{ paddingBottom: 'var(--sab)' }}>
        <div className="page-x mx-auto w-full max-w-[1760px] py-4">
          {section === 'frontier' && (
            <FrontierSection
              studies={studies ?? []}
              ideas={ideas ?? []}
              onStartStudy={startStudy}
              onAskIdeas={(options) => void askIdeas(options)}
              onShowIdeas={() => setSection('ideas')}
              starting={starting}
              needsKey={needsKey}
            />
          )}

          {section === 'studies' &&
            (studiesError && !studies ? (
              <ErrorState title="Could not load your studies" message={studiesError} onRetry={() => void loadStudies()} />
            ) : !studies ? (
              <LoadingState label="Loading studies…" />
            ) : studies.length === 0 ? (
              <EmptyState
                icon={<BookOpenCheck size={24} aria-hidden="true" />}
                title="No studies yet"
                action={
                  <>
                    <button type="button" className="btn btn-accent" onClick={() => setSection('frontier')}>
                      <Radar size={16} aria-hidden="true" />
                      Go to the frontier
                    </button>
                    <button type="button" className="btn btn-outline" disabled={starting !== null} onClick={() => void startStudy({ level: 'field' })}>
                      <Globe2 size={16} aria-hidden="true" />
                      Study the whole field
                    </button>
                  </>
                }
              >
                A study is where you master one gap, a whole sub-problem, or the whole field: a reading plan sized to it, a matrix of
                those papers, a tutor that explains them, and your notes in one place. Start a gap or a sub-problem from the Frontier
                section, or study the whole field from here.
              </EmptyState>
            ) : (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                  <p className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink-2">
                    A study can cover one gap, a whole sub-problem, or the whole field. Start the first two from the Frontier section.
                  </p>
                  {!studies.some((st) => st.level === 'field') && (
                    <button type="button" className="btn btn-outline shrink-0" disabled={starting !== null} onClick={() => void startStudy({ level: 'field' })}>
                      <Globe2 size={15} aria-hidden="true" />
                      Study the whole field
                    </button>
                  )}
                </div>
                <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                  {studies.map((st) => (
                    <li key={st.id}>
                      <StudyCard study={st} onOpen={() => openStudy(st.id)} />
                    </li>
                  ))}
                </ul>
              </div>
            ))}

          {/* Kept mounted so a report that arrives while another section is open is not missed. */}
          <div hidden={section !== 'ideas'} className="space-y-6">
            <IdeasSection
              batches={ideas}
              error={ideasError}
              onRetry={() => void loadIdeas()}
              onChanged={() => void loadIdeas()}
              onAsk={(options) => void askIdeas(options)}
              onOpenReport={(id) => setReport({ id, at: Date.now() })}
              onGoToFrontier={() => setSection('frontier')}
              focusId={lastIdeasId}
              visible={section === 'ideas'}
            />
            <section aria-label="Stress-test an idea of your own">
              <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-ink">
                <Swords size={16} className="text-ink-2" aria-hidden="true" />
                Stress-test an idea of your own
              </h2>
              <StressSection needsKey={needsKey} open={report} />
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}

function StudyCard({ study, onOpen }: { study: StudySummary; onOpen: () => void }) {
  const progress = study.paper_count > 0 ? study.done_count / study.paper_count : 0;
  return (
    <button type="button" className="card tap-row flex h-full w-full flex-col p-4 text-left hover:border-brand-hover" onClick={onOpen}>
      <span className="text-[15px] font-semibold leading-snug text-ink">{study.title}</span>
      {study.gap && study.gap !== study.title && <span className="mt-1.5 line-clamp-3 text-[13px] leading-relaxed text-ink-2">{study.gap}</span>}
      <span className="mt-2 flex flex-wrap items-center gap-1.5">
        <span className="badge bg-surface-alt text-ink">{study.level === 'field' ? 'Whole field' : study.level === 'subproblem' ? 'Sub-problem' : 'Gap'}</span>
        {study.subproblem_name && study.level !== 'subproblem' && <span className="badge bg-surface-alt text-ink-2">{study.subproblem_name}</span>}
        {!study.planned && <span className="badge bg-gold/20 text-ink">No reading plan yet</span>}
        {study.watch.status !== 'open' && <span className="badge bg-surface-alt text-ink">{study.watch.status === 'narrowed' ? 'Gap narrowed' : 'Gap addressed'}</span>}
        {study.watch.suggested && (
          <span className="badge bg-accent/25 text-ink">{study.watch.suggested === 'addressed' ? 'May be addressed' : 'May be narrower'} · review</span>
        )}
        {study.watch.new_count > 0 && <span className="badge bg-accent text-accent-ink">{study.watch.new_count} new</span>}
      </span>
      <span className="mt-auto block w-full pt-3">
        {study.planned ? (
          <>
            <span className="flex items-center justify-between gap-2 text-xs text-ink-2">
              <span>
                {study.done_count} of {study.paper_count} read
              </span>
              <span className="text-ink-3">updated {relTime(study.updated_at)}</span>
            </span>
            <ProgressBar value={progress} className="mt-1.5 !h-1.5" />
          </>
        ) : (
          <span className="text-xs text-ink-3">created {relTime(study.created_at)}</span>
        )}
      </span>
    </button>
  );
}
