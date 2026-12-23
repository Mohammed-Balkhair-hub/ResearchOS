import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, GraduationCap, Lightbulb, ListChecks, NotebookPen, Pencil, Radar, TableProperties } from 'lucide-react';
import { ApiError, api, type ChatMessage, type IdeaResources, type ReadingStatus, type Study, type StudyPaper, type WatchItem } from '../api/client';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { ErrorState, LoadingState, ProgressBar } from '../lib/ui';
import { AskIdeas, StageBadge } from './ideas/shared';
import ReadingPlan from './study/ReadingPlan';
import { ContextButton, StudyMenu } from './study/StudyActions';
import StudyChat, { type ExplainRequest } from './study/StudyChat';
import StudyNotes from './study/StudyNotes';
import StudyUpdates, { GapStatusLine, type ItemAction } from './study/StudyUpdates';
import TabMatrix from './TabMatrix';

type SubTab = 'plan' | 'updates' | 'matrix' | 'notes' | 'chat';

const SUBTABS: { id: SubTab; label: string; short?: string; icon: typeof ListChecks }[] = [
  { id: 'plan', label: 'Reading plan', short: 'Plan', icon: ListChecks },
  { id: 'updates', label: 'Updates', icon: Radar },
  { id: 'matrix', label: 'Matrix', icon: TableProperties },
  { id: 'notes', label: 'Notes', icon: NotebookPen },
  { id: 'chat', label: 'Chat', icon: GraduationCap },
];

/** Turns an answer from the tutor into a note block, with the cited sources spelled out. */
function noteBlock(message: ChatMessage): string {
  const cited = message.sources.filter((s) => new RegExp(`\\[[^\\]]*\\b${s.n}\\b[^\\]]*\\]`).test(message.content));
  const stamp = new Date().toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  const refs = cited.length > 0 ? `\n\nSources: ${cited.map((s) => `[${s.n}] ${s.title}${s.year ? ` (${s.year})` : ''}`).join('; ')}` : '';
  return `### From the tutor · ${stamp}\n\n${message.content.trim()}${refs}\n`;
}

function appendBlock(current: string, block: string): string {
  return current.trim() ? `${current.trimEnd()}\n\n${block}` : block;
}

/**
 * One study: mastering a single gap. A reading plan, the matrix of its papers, notes, a tutor,
 * and exports that take the whole context elsewhere.
 */
export default function StudyView({
  studyId,
  onBack,
  ideaCount = 0,
  onShowIdeas,
  onAskIdeas,
}: {
  studyId: string;
  onBack: () => void;
  /** Ideas already proposed for this study. */
  ideaCount?: number;
  onShowIdeas?: () => void;
  /** Propose ideas for this gap, for what the reader can run. */
  onAskIdeas?: (resources: IdeaResources) => void;
}) {
  const { currentId, studyVersions, versions, job, startJob, reportError, toast } = useApp();
  const [study, setStudy] = useState<Study | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<SubTab>('plan');
  const [visited, setVisited] = useState<Set<SubTab>>(() => new Set<SubTab>(['plan']));
  const [explain, setExplain] = useState<ExplainRequest | null>(null);
  const [notesFocus, setNotesFocus] = useState<string | null>(null);
  const studyRef = useRef<Study | null>(null);
  studyRef.current = study;
  // The parent re-renders on every live event; keep `load` stable so that does not refetch.
  const onBackRef = useRef(onBack);
  onBackRef.current = onBack;

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      setStudy(await api.getStudy(currentId, studyId));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) reportError(err);
      else if (err instanceof ApiError && err.status === 404) {
        toast('info', 'That study no longer exists.');
        onBackRef.current();
      } else setError(errorMessage(err));
    }
  }, [currentId, studyId, reportError, toast]);

  // Refetch when the server says this study changed, and when any study job ends.
  const version = studyVersions[studyId] ?? 0;
  useEffect(() => {
    void load();
  }, [load, version, versions.studies, versions.matrix]);

  const go = (next: SubTab) => {
    setTab(next);
    setVisited((prev) => (prev.has(next) ? prev : new Set(prev).add(next)));
  };

  /** Optimistic change to one paper of the plan; rolled back if the server refuses. */
  const patchPaper = useCallback(
    async (paperId: string, body: { status?: ReadingStatus; note?: string }): Promise<void> => {
      if (!currentId) return;
      const before = studyRef.current;
      setStudy((st) => (st ? { ...st, papers: st.papers.map((p) => (p.paper_id === paperId ? { ...p, ...body } : p)) } : st));
      try {
        const saved = await api.updateStudyPaper(currentId, studyId, paperId, body);
        setStudy((st) => (st ? { ...st, papers: st.papers.map((p) => (p.paper_id === paperId ? { ...p, ...saved } : p)) } : st));
      } catch (err) {
        // Only undo our own field, so edits made meanwhile are not thrown away.
        const old = before?.papers.find((p) => p.paper_id === paperId);
        if (old) {
          const undo: Partial<StudyPaper> = {};
          if (body.status !== undefined) undo.status = old.status;
          if (body.note !== undefined) undo.note = old.note;
          setStudy((st) => (st ? { ...st, papers: st.papers.map((p) => (p.paper_id === paperId ? { ...p, ...undo } : p)) } : st));
        }
        reportError(err);
        throw err;
      }
    },
    [currentId, studyId, reportError],
  );

  const patchStudy = useCallback(
    async (body: { title?: string; overview_note?: string }): Promise<void> => {
      if (!currentId) return;
      const before = studyRef.current;
      setStudy((st) => (st ? { ...st, ...body } : st));
      try {
        const saved = await api.updateStudy(currentId, studyId, body);
        setStudy((st) => (st ? { ...st, title: saved.title, overview_note: saved.overview_note, updated_at: saved.updated_at } : st));
      } catch (err) {
        if (before) setStudy((st) => (st ? { ...st, title: before.title, overview_note: before.overview_note } : st));
        reportError(err);
        throw err;
      }
    },
    [currentId, studyId, reportError],
  );

  const buildPlan = () => void startJob('study_plan', { study_id: studyId });

  const addPaper = async (identifier: string): Promise<boolean> => {
    if (!currentId) return false;
    try {
      setStudy(await api.addStudyPaper(currentId, studyId, identifier));
      toast('success', 'Paper added to the plan.');
      return true;
    } catch (err) {
      reportError(err, 'The paper could not be added');
      return false;
    }
  };

  const removePaper = async (paper: StudyPaper) => {
    if (!currentId) return;
    const before = studyRef.current;
    setStudy((st) => (st ? { ...st, papers: st.papers.filter((p) => p.paper_id !== paper.paper_id) } : st));
    try {
      setStudy(await api.removeStudyPaper(currentId, studyId, paper.paper_id));
    } catch (err) {
      setStudy(before);
      reportError(err);
    }
  };

  const checkNow = () => void startJob('study_watch', { study_id: studyId });

  const setDaily = async (enabled: boolean) => {
    if (!currentId) return;
    const before = studyRef.current;
    setStudy((st) => (st ? { ...st, watch: { ...st.watch, enabled } } : st));
    try {
      setStudy(await api.updateStudyWatch(currentId, studyId, { enabled }));
    } catch (err) {
      setStudy(before);
      reportError(err);
    }
  };

  const reopenGap = async () => {
    if (!currentId) return;
    try {
      setStudy(await api.updateStudyWatch(currentId, studyId, { reopen: true }));
      toast('info', 'The gap is back to open.');
    } catch (err) {
      reportError(err);
    }
  };

  /** The reader's decision on one finding. Only 'accept' changes the gap's status. */
  const actOnItem = async (item: WatchItem, action: ItemAction, status?: 'narrowed' | 'addressed'): Promise<void> => {
    if (!currentId) return;
    try {
      setStudy(await api.actOnWatchItem(currentId, studyId, item.id, { action, status }));
      if (action === 'add') toast('success', 'Added to the reading plan under Recent advances.');
      if (action === 'accept') toast('success', `Gap marked ${status ?? 'changed'}. The paper is on the reading plan.`);
    } catch (err) {
      reportError(err, 'That could not be saved');
    }
  };

  const saveToNotes = async (target: string, message: ChatMessage) => {
    const st = studyRef.current;
    if (!st) return;
    const block = noteBlock(message);
    try {
      if (target === 'synthesis') {
        await patchStudy({ overview_note: appendBlock(st.overview_note, block) });
        toast('success', 'Saved to the synthesis notes.');
      } else {
        const paper = st.papers.find((p) => p.paper_id === target);
        if (!paper) return;
        await patchPaper(target, { note: appendBlock(paper.note, block) });
        toast('success', `Saved to the notes on “${paper.title.length > 48 ? `${paper.title.slice(0, 47)}…` : paper.title}”.`);
      }
    } catch {
      /* already reported */
    }
  };

  const remove = async () => {
    if (!currentId || !study) return;
    if (!window.confirm(`Delete the study “${study.title}”? Its reading plan, notes and tutor conversation are removed. The papers stay in the workspace.`)) return;
    try {
      await api.deleteStudy(currentId, studyId);
      toast('info', 'Study deleted.');
      onBack();
    } catch (err) {
      reportError(err);
    }
  };

  const matrixScope = useMemo(
    () => (study ? { label: study.title, papers: study.papers.map((p) => ({ paper_id: p.paper_id, title: p.title })) } : null),
    // Rebuild only when the set of papers changes, not on every note keystroke.
    [study?.title, study?.papers.map((p) => p.paper_id).join('|')], // eslint-disable-line react-hooks/exhaustive-deps
  );

  if (error && !study) {
    return (
      <div className="h-full bg-canvas">
        <BackLink onBack={onBack} />
        <ErrorState title="Could not load this study" message={error} onRetry={() => void load()} />
      </div>
    );
  }
  if (!study || !matrixScope) {
    return (
      <div className="h-full bg-canvas">
        <BackLink onBack={onBack} />
        <LoadingState label="Loading the study…" />
      </div>
    );
  }

  const done = study.papers.filter((p) => p.status === 'done').length;
  const total = study.papers.length;
  const busyNotes = job?.kind === 'study_notes';

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      {/* One compact row (title, state, actions), the gap on a single line, then the tabs:
          the header stays out of the way so the plan, notes and chat get the screen. */}
      <header className="shrink-0 border-b border-line bg-surface">
        <div className={`${WIDE} flex flex-wrap items-center gap-x-3 gap-y-1 pt-1.5`}>
          <button type="button" className="icon-btn icon-btn-sm -ml-1.5 shrink-0" onClick={onBack} aria-label="Back to all studies" title="All studies">
            <ArrowLeft size={16} aria-hidden="true" />
          </button>
          <div className="flex min-w-0 flex-1 basis-48 flex-wrap items-center gap-x-2.5 gap-y-1">
            <StudyTitle title={study.title} onSave={(title) => patchStudy({ title })} />
            {study.subproblem_name && study.subproblem_name !== study.title && (
              <span className="badge bg-surface-alt text-ink-2">{study.subproblem_name}</span>
            )}
            {study.subproblem && <StageBadge stage={study.subproblem.stage} />}
            {total > 0 && (
              <span className="flex items-center gap-2 whitespace-nowrap text-xs text-ink-2">
                <ProgressBar value={done / total} className="!h-1.5 w-20" />
                {done} of {total} read
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            {study.level === 'field' ? null : ideaCount > 0 && onShowIdeas ? (
              <button type="button" className="btn btn-outline" title="See the ideas proposed for this gap." onClick={onShowIdeas}>
                <Lightbulb size={16} aria-hidden="true" />
                <span className="hidden sm:inline">{`Ideas · ${ideaCount}`}</span>
                <span className="sm:hidden">{ideaCount}</span>
              </button>
            ) : (
              onAskIdeas && (
                <AskIdeas
                  disabled={job !== null}
                  title={
                    job
                      ? 'Another job is running.'
                      : 'Propose ideas for this gap from its evidence, the reading plan and your notes. Each is searched for and reviewed before it is shown.'
                  }
                  onAsk={onAskIdeas}
                >
                  <Lightbulb size={16} aria-hidden="true" />
                  <span className="hidden sm:inline">Propose ideas</span>
                  <span className="sm:hidden">Ideas</span>
                </AskIdeas>
              )
            )}
            <ContextButton study={study} />
            <StudyMenu study={study} onDelete={() => void remove()} />
          </div>
        </div>
        {study.gap && study.gap !== study.title && (
          <div className={WIDE}>
            <GapStatement text={study.gap} label={study.level === 'field' ? 'Field' : study.level === 'subproblem' ? 'Sub-problem' : 'Gap'} />
          </div>
        )}
        {/* A gap can be watched for work that closes it; a whole field cannot be "closed". */}
        {study.level !== 'field' && (
          <div className={WIDE}>
            <GapStatusLine study={study} onOpen={() => go('updates')} onCheck={checkNow} />
          </div>
        )}
        <div className={WIDE}>
          <div className="-mx-1.5 flex sm:-mx-4 sm:gap-1" role="tablist" aria-label="Study views">
            {SUBTABS.map((t) => {
              const Icon = t.icon;
              const on = tab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={on}
                  onClick={() => go(t.id)}
                  aria-label={t.label}
                  className={`tap-row flex min-h-[40px] min-w-0 flex-auto items-center justify-center gap-1.5 border-b-2 px-1.5 text-[13px] font-semibold sm:flex-none sm:px-4 ${
                    on ? 'border-accent text-ink' : 'border-transparent text-ink-2 hover:text-ink'
                  }`}
                >
                  {/* Five tabs on a phone: the words are worth more than the icons there. */}
                  <Icon size={15} className="hidden shrink-0 sm:block" aria-hidden="true" />
                  <span className="truncate sm:hidden">{t.short ?? t.label}</span>
                  <span className="hidden truncate sm:inline">{t.label}</span>
                  {t.id === 'updates' && study.watch.new_count > 0 && (
                    <span className="badge shrink-0 bg-accent text-accent-ink" aria-label={`${study.watch.new_count} new`}>
                      {study.watch.new_count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </header>

      <div className="relative min-h-0 flex-1">
        <div className="scroll-y absolute inset-0" hidden={tab !== 'plan'} style={{ paddingBottom: 'var(--sab)' }}>
          <div className={`${WIDE} py-4`}>
            <ReadingPlan
              study={study}
              onBuild={buildPlan}
              onStatus={(paper, status) => void patchPaper(paper.paper_id, { status }).catch(() => undefined)}
              onExplain={(paper) => {
                setExplain({ paperId: paper.paper_id, nonce: Date.now() });
                go('chat');
              }}
              onNotes={(paper) => {
                setNotesFocus(paper.paper_id);
                go('notes');
              }}
              onRemove={(paper) => void removePaper(paper)}
              onAdd={addPaper}
            />
          </div>
        </div>

        {visited.has('updates') && (
          <div className="scroll-y absolute inset-0" hidden={tab !== 'updates'} style={{ paddingBottom: 'var(--sab)' }}>
            <div className={`${WIDE} py-4`}>
              <StudyUpdates study={study} onCheck={checkNow} onDaily={(enabled) => void setDaily(enabled)} onReopen={() => void reopenGap()} onAct={actOnItem} />
            </div>
          </div>
        )}

        {visited.has('matrix') && (
          <div className="absolute inset-0" hidden={tab !== 'matrix'}>
            <TabMatrix scope={matrixScope} />
          </div>
        )}

        {visited.has('notes') && (
          <div className="scroll-y absolute inset-0" hidden={tab !== 'notes'} style={{ paddingBottom: 'var(--sab)' }}>
            <div className={`${WIDE} py-4`}>
              <StudyNotes
                study={study}
                focusPaperId={tab === 'notes' ? notesFocus : null}
                onFocusHandled={() => setNotesFocus(null)}
                onSaveOverview={(text) => patchStudy({ overview_note: text })}
                onSavePaperNote={(paperId, text) => patchPaper(paperId, { note: text })}
                onDraft={(paperIds) => {
                  if (busyNotes) return;
                  void startJob('study_notes', { study_id: studyId, paper_ids: paperIds });
                }}
              />
            </div>
          </div>
        )}

        {visited.has('chat') && (
          <div className="absolute inset-0" hidden={tab !== 'chat'}>
            <StudyChat study={study} request={explain} onSaveToNotes={saveToNotes} />
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * The gap on one line; click to read all of it. A study built from a whole sub-problem has a long
 * statement, and shown in full it pushed the reading plan, notes and chat below the fold.
 */
function GapStatement({ text, label }: { text: string; label: string }) {
  const [open, setOpen] = useState(false);
  return (
    <button
      type="button"
      className={`block w-full pb-0.5 pt-1 text-left text-xs leading-relaxed text-ink-2 hover:text-ink ${open ? '' : 'truncate'}`}
      onClick={() => setOpen((v) => !v)}
      aria-expanded={open}
      title={open ? 'Collapse the gap statement' : 'Show the full gap statement'}
    >
      <span className="font-semibold text-ink">{label}:</span> {text}
    </button>
  );
}

/** Study content uses the window's width (up to a generous cap) instead of a narrow centred column. */
const WIDE = 'page-x mx-auto w-full max-w-[1760px]';

function BackLink({ onBack, inline = false }: { onBack: () => void; inline?: boolean }) {
  return (
    <button
      type="button"
      className={`tap-row inline-flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink ${inline ? '' : 'm-3'}`}
      onClick={onBack}
    >
      <ArrowLeft size={14} aria-hidden="true" />
      All studies
    </button>
  );
}

function StudyTitle({ title, onSave }: { title: string; onSave: (title: string) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title);
  useEffect(() => {
    if (!editing) setDraft(title);
  }, [title, editing]);

  const commit = () => {
    const next = draft.trim();
    setEditing(false);
    if (next && next !== title) void onSave(next).catch(() => undefined);
  };

  if (editing) {
    return (
      <input
        autoFocus
        className="field min-w-[16rem] flex-1 text-base font-semibold"
        aria-label="Study title"
        maxLength={160}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit();
          if (e.key === 'Escape') {
            e.stopPropagation();
            setEditing(false);
          }
        }}
      />
    );
  }
  return (
    <h2 className="flex min-w-0 max-w-full items-center gap-1 text-base font-semibold leading-snug text-ink">
      <span className="min-w-0 truncate" title={title}>{title}</span>
      <button type="button" className="icon-btn icon-btn-sm shrink-0" aria-label="Rename this study" title="Rename" onClick={() => setEditing(true)}>
        <Pencil size={13} aria-hidden="true" />
      </button>
    </h2>
  );
}
