import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  CircleDollarSign,
  Info,
  Radar,
  Menu,
  MessagesSquare,
  Moon,
  Network,
  PanelLeftClose,
  Combine,
  PanelLeftOpen,
  Pencil,
  Plus,
  RefreshCw,
  Settings as SettingsIcon,
  SquareTerminal,
  Sun,
  TableProperties,
  Trash2,
  WifiOff,
  X,
} from 'lucide-react';
import { api, type CostBucket, type CostSummary, type DeltaAlert, type LogEvent } from './api/client';
import ConnectScreen from './components/ConnectScreen';
import MergeWorkspaces from './components/MergeWorkspaces';
import NewWorkspace from './components/NewWorkspace';
import PaperInspector from './components/PaperInspector';
import SettingsModal from './components/SettingsModal';
import TabChat from './components/TabChat';
import TabGraph from './components/TabGraph';
import TabIdeas from './components/TabIdeas';
import TabMatrix from './components/TabMatrix';
import { clamp, errorMessage, fmtCompact, fmtTime, fmtUsd, relTime, truncate } from './lib/format';
import { useApp, type TabId } from './lib/store';

// The reading room brings the PDF renderer with it, so it is fetched the first time a paper is opened.
const PaperReader = lazy(() => import('./components/reader/PaperReader'));
import {
  ErrorState,
  InlineError,
  LoadingState,
  MenuItem,
  Modal,
  Popover,
  ProgressBar,
  SlideOver,
  Spinner,
  useMediaQuery,
} from './lib/ui';

const TABS: { id: TabId; label: string; icon: typeof Network }[] = [
  { id: 'graph', label: 'Graph', icon: Network },
  { id: 'matrix', label: 'Matrix', icon: TableProperties },
  { id: 'chat', label: 'Chat', icon: MessagesSquare },
  { id: 'ideas', label: 'Frontier', icon: Radar },
];

const LS_SIDEBAR = 'ros.sidebar';
const LS_INSPECTOR = 'ros.inspector.width';

function readNumber(key: string, fallback: number): number {
  try {
    const v = Number(window.localStorage.getItem(key));
    return Number.isFinite(v) && v > 0 ? v : fallback;
  } catch {
    return fallback;
  }
}

function writeLS(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* private mode */
  }
}

export default function App() {
  const app = useApp();
  const { conn, workspaces, workspacesLoaded, currentId, workspace, workspaceError, reloadWorkspace, tab, selectedPaperId, openPaper, logOpen } = app;
  const desktop = useMediaQuery('(min-width: 1024px)');
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return window.localStorage.getItem(LS_SIDEBAR) === 'rail';
    } catch {
      return false;
    }
  });
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [composing, setComposing] = useState(false);
  const [costOpen, setCostOpen] = useState(false);
  const [mergeOpen, setMergeOpen] = useState(false);
  const [inspectorWidth, setInspectorWidth] = useState(() => clamp(readNumber(LS_INSPECTOR, 420), 340, 680));
  // Tabs mount on first visit and then stay mounted, so a chat answer keeps streaming and
  // the graph keeps its viewport while you look at another tab.
  const [visited, setVisited] = useState<Set<TabId>>(() => new Set([tab]));

  useEffect(() => {
    setVisited((prev) => (prev.has(tab) ? prev : new Set(prev).add(tab)));
  }, [tab]);
  useEffect(() => {
    setVisited(new Set([tab]));
    setComposing(false);
    // Reset mounted tabs when the workspace changes so no stale data survives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentId]);
  useEffect(() => {
    if (desktop) setDrawerOpen(false);
  }, [desktop]);

  const toggleCollapsed = () =>
    setCollapsed((c) => {
      writeLS(LS_SIDEBAR, c ? 'full' : 'rail');
      return !c;
    });

  if (conn.state === 'checking') {
    return (
      <div className="app-shell bg-canvas">
        <LoadingState label="Starting ResearchOS…" />
      </div>
    );
  }
  if (conn.state === 'connect') return <ConnectScreen reason={conn.reason} />;

  const showComposer = workspacesLoaded && (workspaces.length === 0 || composing);
  const inspectorVisible = selectedPaperId !== null && !showComposer;

  const sidebar = (
    <Sidebar
      rail={desktop && collapsed}
      onToggleRail={desktop ? toggleCollapsed : undefined}
      onNavigate={() => setDrawerOpen(false)}
      onNew={() => {
        setComposing(true);
        setDrawerOpen(false);
      }}
      onMerge={() => {
        setMergeOpen(true);
        setDrawerOpen(false);
      }}
      onPickWorkspace={() => {
        setComposing(false);
        setDrawerOpen(false);
      }}
      onOpenCosts={() => {
        setCostOpen(true);
        setDrawerOpen(false);
      }}
    />
  );

  return (
    <div className="app-shell flex w-full overflow-hidden bg-canvas text-ink">
      {desktop && sidebar}
      {!desktop && (
        <SlideOver open={drawerOpen} onClose={() => setDrawerOpen(false)} side="left" label="Navigation" width={288}>
          {sidebar}
        </SlideOver>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {!showComposer && <TopBar showMenu={!desktop} onMenu={() => setDrawerOpen(true)} />}
        {showComposer && !desktop && (
          <div className="flex shrink-0 items-center border-b border-line bg-surface px-2 py-1.5" style={{ paddingTop: 'max(0.375rem, var(--sat))' }}>
            <button type="button" className="icon-btn" onClick={() => setDrawerOpen(true)} aria-label="Open navigation">
              <Menu size={20} aria-hidden="true" />
            </button>
          </div>
        )}
        {!showComposer && <Notices />}

        <div className="flex min-h-0 flex-1">
          <main className="relative min-w-0 flex-1" aria-label={showComposer ? 'New workspace' : TABS.find((t) => t.id === tab)?.label}>
            {!workspacesLoaded ? (
              <LoadingState label="Loading workspaces…" />
            ) : showComposer ? (
              <NewWorkspace onCancel={workspaces.length > 0 ? () => setComposing(false) : undefined} onCreated={() => setComposing(false)} />
            ) : workspaceError && !workspace ? (
              <ErrorState title="Could not open this workspace" message={workspaceError} onRetry={() => void reloadWorkspace()} />
            ) : !workspace ? (
              <LoadingState label="Opening workspace…" />
            ) : (
              <>
                {visited.has('graph') && (
                  <div className="absolute inset-0" hidden={tab !== 'graph'}>
                    <TabGraph />
                  </div>
                )}
                {visited.has('matrix') && (
                  <div className="absolute inset-0" hidden={tab !== 'matrix'}>
                    <TabMatrix />
                  </div>
                )}
                {visited.has('chat') && (
                  <div className="absolute inset-0" hidden={tab !== 'chat'}>
                    <TabChat />
                  </div>
                )}
                {visited.has('ideas') && (
                  <div className="absolute inset-0" hidden={tab !== 'ideas'}>
                    <TabIdeas />
                  </div>
                )}
              </>
            )}
          </main>

          {desktop && inspectorVisible && selectedPaperId && (
            <ResizablePane
              width={inspectorWidth}
              onResize={(w) => setInspectorWidth(clamp(w, 340, 680))}
              onCommit={(w) => writeLS(LS_INSPECTOR, String(Math.round(clamp(w, 340, 680))))}
            >
              <PaperInspector paperId={selectedPaperId} onClose={() => openPaper(null)} />
            </ResizablePane>
          )}
        </div>

        {logOpen && !showComposer && <LogDrawer />}
      </div>

      {!desktop && (
        <SlideOver open={inspectorVisible} onClose={() => openPaper(null)} label="Paper inspector" width={460}>
          {selectedPaperId && <PaperInspector paperId={selectedPaperId} onClose={() => openPaper(null)} />}
        </SlideOver>
      )}

      {app.reader && currentId && (
        <Suspense fallback={null}>
          <PaperReader key={app.reader.paperId} paperId={app.reader.paperId} studyId={app.reader.studyId} onClose={app.closeReader} />
        </Suspense>
      )}

      <SettingsModal />
      <CostModal open={costOpen} onClose={() => setCostOpen(false)} />
      <MergeWorkspaces open={mergeOpen} onClose={() => setMergeOpen(false)} />
      <Toasts />
    </div>
  );
}

// ───────────────────────────── Sidebar ─────────────────────────────

function Sidebar({
  rail,
  onToggleRail,
  onNavigate,
  onNew,
  onMerge,
  onPickWorkspace,
  onOpenCosts,
}: {
  rail: boolean;
  onToggleRail?: () => void;
  onNavigate: () => void;
  onNew: () => void;
  onMerge: () => void;
  onPickWorkspace: () => void;
  onOpenCosts: () => void;
}) {
  const { workspaces, currentId, selectWorkspace, tab, setTab, costUsd, setSettingsOpen, job } = useApp();
  return (
    <nav
      aria-label="Primary"
      className={`flex h-full shrink-0 flex-col bg-sidebar text-sidebar-text transition-[width] duration-200 ${rail ? 'w-[68px]' : 'w-[264px] max-w-full'}`}
      style={{ paddingTop: 'var(--sat)', paddingBottom: 'var(--sab)', paddingLeft: 'var(--sal)' }}
    >
      <div className={`flex h-14 shrink-0 items-center ${rail ? 'justify-center' : 'justify-between pl-4 pr-2'}`}>
        {!rail && (
          <div className="flex min-w-0 items-center gap-2.5">
            <img src={`${import.meta.env.BASE_URL}icon.svg`} alt="" className="h-8 w-8 rounded-lg ring-1 ring-white/20" />
            <span className="truncate text-[15px] font-semibold tracking-tight">ResearchOS</span>
          </div>
        )}
        {onToggleRail && (
          <button
            type="button"
            onClick={onToggleRail}
            className="inline-flex h-11 w-11 items-center justify-center rounded-lg text-sidebar-muted hover:bg-white/10 hover:text-sidebar-text focus-visible:outline-accent"
            aria-label={rail ? 'Expand sidebar' : 'Collapse sidebar'}
            aria-expanded={!rail}
          >
            {rail ? <PanelLeftOpen size={19} aria-hidden="true" /> : <PanelLeftClose size={19} aria-hidden="true" />}
          </button>
        )}
      </div>

      <div className={rail ? 'px-2.5' : 'px-3'}>
        <ul className="space-y-0.5">
          {TABS.map((t) => {
            const Icon = t.icon;
            const on = tab === t.id;
            return (
              <li key={t.id}>
                <button
                  type="button"
                  className={`nav-item ${on ? 'nav-item-active' : ''} ${rail ? 'justify-center !px-0' : ''}`}
                  aria-current={on ? 'page' : undefined}
                  title={rail ? t.label : undefined}
                  aria-label={rail ? t.label : undefined}
                  onClick={() => {
                    setTab(t.id);
                    onPickWorkspace();
                    onNavigate();
                  }}
                >
                  <Icon size={18} className={on ? 'text-accent' : ''} aria-hidden="true" />
                  {!rail && t.label}
                </button>
              </li>
            );
          })}
        </ul>
      </div>

      <div className={`mt-5 flex min-h-0 flex-1 flex-col ${rail ? 'px-2.5' : 'px-3'}`}>
        {!rail && <div className="mb-1.5 px-3 text-[11px] font-bold uppercase tracking-wider text-sidebar-muted">Workspaces</div>}
        <ul className="scroll-y -mr-1 min-h-0 flex-1 space-y-0.5 pr-1">
          {workspaces.map((w) => {
            const on = w.id === currentId;
            const running = on ? job !== null : w.active_job?.status === 'running';
            return (
              <li key={w.id}>
                <button
                  type="button"
                  className={`nav-item ${on ? 'nav-item-active' : ''} ${rail ? 'justify-center !px-0' : ''}`}
                  aria-current={on ? 'true' : undefined}
                  title={rail ? w.name : w.query}
                  aria-label={rail ? w.name : undefined}
                  onClick={() => {
                    selectWorkspace(w.id);
                    onPickWorkspace();
                  }}
                >
                  {rail ? (
                    <span className={`flex h-7 w-7 items-center justify-center rounded-md text-xs font-bold ${on ? 'bg-accent text-accent-ink' : 'bg-white/10'}`}>
                      {(w.name.trim()[0] ?? 'W').toUpperCase()}
                    </span>
                  ) : (
                    <>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate">{w.name}</span>
                        <span className="block text-[11px] font-normal text-sidebar-muted">
                          {w.paper_count} papers · {relTime(w.last_run_at)}
                        </span>
                      </span>
                      {running ? (
                        <Spinner size={14} className="text-accent" />
                      ) : (
                        w.new_count > 0 && (
                          <span className="badge bg-teal text-white" title={`${w.new_count} new papers`}>
                            +{w.new_count}
                          </span>
                        )
                      )}
                    </>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
        <button
          type="button"
          className={`nav-item mt-1 shrink-0 border-dashed !border-white/25 ${rail ? 'justify-center !px-0' : ''}`}
          onClick={onNew}
          title={rail ? 'New workspace' : undefined}
          aria-label={rail ? 'New workspace' : undefined}
        >
          <Plus size={18} aria-hidden="true" />
          {!rail && 'New workspace'}
        </button>
        {workspaces.length > 1 && (
          <button
            type="button"
            className={`nav-item mt-0.5 shrink-0 ${rail ? 'justify-center !px-0' : ''}`}
            onClick={onMerge}
            title={rail ? 'Merge workspaces' : 'Make one new workspace from several. The ones you merge are kept.'}
            aria-label={rail ? 'Merge workspaces' : undefined}
          >
            <Combine size={18} aria-hidden="true" />
            {!rail && 'Merge workspaces'}
          </button>
        )}
      </div>

      <div className={`mt-3 shrink-0 space-y-0.5 border-t border-white/10 py-2 ${rail ? 'px-2.5' : 'px-3'}`}>
        <button
          type="button"
          className={`nav-item ${rail ? 'justify-center !px-0' : ''}`}
          onClick={onOpenCosts}
          title={rail ? `Spend ${fmtUsd(costUsd)}` : 'LLM spend in this workspace'}
          aria-label={`LLM spend in this workspace: ${fmtUsd(costUsd)}. Open the cost breakdown.`}
        >
          <CircleDollarSign size={18} aria-hidden="true" />
          {!rail && (
            <>
              <span className="flex-1">Spend</span>
              <span className="font-semibold tabular-nums text-sidebar-text">{fmtUsd(costUsd)}</span>
            </>
          )}
        </button>
        <button
          type="button"
          className={`nav-item ${rail ? 'justify-center !px-0' : ''}`}
          onClick={() => {
            setSettingsOpen(true);
            onNavigate();
          }}
          title={rail ? 'Settings' : undefined}
          aria-label={rail ? 'Settings' : undefined}
        >
          <SettingsIcon size={18} aria-hidden="true" />
          {!rail && 'Settings'}
        </button>
      </div>
    </nav>
  );
}

// ───────────────────────────── Top bar ─────────────────────────────

function TopBar({ showMenu, onMenu }: { showMenu: boolean; onMenu: () => void }) {
  const {
    workspace,
    currentId,
    job,
    startJob,
    cancelJob,
    theme,
    toggleTheme,
    logOpen,
    setLogOpen,
    socketConnected,
    tab,
    setTab,
    reloadWorkspaces,
    selectWorkspace,
    setWorkspace,
    reportError,
    toast,
  } = useApp();
  const [menuOpen, setMenuOpen] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const titleBtn = useRef<HTMLButtonElement>(null);
  const compact = useMediaQuery('(max-width: 639px)');

  // Only flag the connection after it has been down for a moment (avoids flicker on load).
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    if (socketConnected || !currentId) {
      setOffline(false);
      return;
    }
    const timer = window.setTimeout(() => setOffline(true), 2500);
    return () => window.clearTimeout(timer);
  }, [socketConnected, currentId]);

  const hasPapers = (workspace?.paper_count ?? 0) > 0;
  const running = job !== null;

  const remove = async () => {
    setMenuOpen(false);
    if (!workspace) return;
    if (!window.confirm(`Delete “${workspace.name}”? Its graph, matrix, notes and chat history are removed. Downloaded PDFs shared with other workspaces are kept.`)) return;
    try {
      await api.deleteWorkspace(workspace.id);
      toast('info', 'Workspace deleted.');
      selectWorkspace(null);
      await reloadWorkspaces();
    } catch (err) {
      reportError(err);
    }
  };

  return (
    <header className="shrink-0 border-b border-line bg-surface" style={{ paddingTop: 'var(--sat)', paddingRight: 'var(--sar)' }}>
      <div className="flex min-h-[56px] items-center gap-2 px-2 sm:px-3">
        {showMenu && (
          <button type="button" className="icon-btn" onClick={onMenu} aria-label="Open navigation">
            <Menu size={20} aria-hidden="true" />
          </button>
        )}

        <button
          ref={titleBtn}
          type="button"
          className="tap-row flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-2 py-1 text-left hover:bg-surface-alt sm:flex-initial sm:max-w-[42%]"
          onClick={() => setMenuOpen((v) => !v)}
          aria-expanded={menuOpen}
          aria-haspopup="menu"
          disabled={!workspace}
        >
          <span className="min-w-0">
            <span className="block truncate text-[15px] font-semibold leading-tight text-ink">{workspace?.name ?? 'Workspace'}</span>
            <span className="block truncate text-xs text-ink-2">{workspace ? truncate(workspace.query, 120) : ' '}</span>
          </span>
          <ChevronDown size={15} className="shrink-0 text-ink-3" aria-hidden="true" />
        </button>

        <div className="hidden min-w-0 flex-1 sm:block" />

        {offline && (
          <span className="badge bg-gold/20 text-ink" role="status" title="Live updates are paused. Reconnecting…">
            <WifiOff size={12} aria-hidden="true" />
            <span className="hidden md:inline">Reconnecting</span>
          </span>
        )}

        {job && (
          <div className="flex shrink-0 items-center gap-2 rounded-lg border border-line bg-surface-alt/60 py-1 pl-2.5 pr-1 md:w-52" role="status" aria-live="polite" title={job.stage}>
            <Spinner size={14} className="shrink-0 text-accent" />
            <div className="hidden min-w-0 flex-1 md:block">
              <div className="truncate text-xs font-medium text-ink">{job.stage || 'Working…'}</div>
              <ProgressBar value={job.progress} indeterminate={job.progress <= 0} className="mt-1 !h-1" />
            </div>
            <span className="text-xs font-semibold tabular-nums text-ink-2">{Math.round(job.progress * 100)}%</span>
            <button type="button" className="icon-btn icon-btn-sm" onClick={() => void cancelJob()} aria-label="Cancel the running job" title="Cancel">
              <X size={15} aria-hidden="true" />
            </button>
          </div>
        )}

        <button
          type="button"
          className="btn btn-accent shrink-0"
          disabled={running || !workspace}
          onClick={() => void startJob(hasPapers ? 'update' : 'build')}
          title={
            hasPapers
              ? `Merge newly published papers into this map. Last checked ${relTime(workspace?.last_run_at)}.`
              : 'Search the literature and build the citation graph'
          }
        >
          {hasPapers ? <RefreshCw size={16} aria-hidden="true" /> : <Network size={16} aria-hidden="true" />}
          {hasPapers ? (compact ? 'Update' : 'Check for New Papers') : 'Build map'}
        </button>

        <button
          type="button"
          className={`icon-btn ${logOpen ? 'bg-surface-alt text-ink' : ''}`}
          onClick={() => setLogOpen(!logOpen)}
          aria-pressed={logOpen}
          aria-label={logOpen ? 'Hide the live log' : 'Show the live log'}
          title="Live log"
        >
          <SquareTerminal size={18} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
          title={theme === 'dark' ? 'Light mode' : 'Dark mode'}
        >
          {theme === 'dark' ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
        </button>
      </div>

      {/* Tab strip when the sidebar is not on screen */}
      {showMenu && (
        <div className="grid grid-cols-4 border-t border-line" role="tablist" aria-label="Workspace views">
          {TABS.map((t) => {
            const Icon = t.icon;
            const on = tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={on}
                onClick={() => setTab(t.id)}
                className={`flex min-h-[44px] items-center justify-center gap-1.5 border-b-2 text-[13px] font-semibold ${
                  on ? 'border-accent text-ink' : 'border-transparent text-ink-2 hover:text-ink'
                }`}
              >
                <Icon size={16} aria-hidden="true" />
                {t.label}
              </button>
            );
          })}
        </div>
      )}

      <Popover open={menuOpen} onClose={() => setMenuOpen(false)} anchor={titleBtn} width={300} label="Workspace">
        {workspace && (
          <div>
            <div className="border-b border-line p-3">
              <p className="text-[13px] leading-relaxed text-ink">{workspace.query}</p>
              <dl className="mt-2.5 grid grid-cols-3 gap-2 text-center">
                <MiniStat label="Papers" value={fmtCompact(workspace.paper_count)} />
                <MiniStat label="Links" value={fmtCompact(workspace.stats.edges)} />
                <MiniStat label="Full texts" value={fmtCompact(workspace.stats.pdfs_parsed)} />
              </dl>
              {workspace.queries.length > 0 && (
                <div className="mt-2.5">
                  <div className="section-title mb-1">Searches run</div>
                  <div className="flex flex-wrap gap-1">
                    {workspace.queries.slice(0, 8).map((q) => (
                      <span key={q} className="badge bg-surface-alt font-medium text-ink-2">
                        {truncate(q, 44)}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <div className="py-1.5" role="menu">
              <MenuItem
                icon={<Pencil size={16} aria-hidden="true" />}
                onClick={() => {
                  setMenuOpen(false);
                  setRenameOpen(true);
                }}
              >
                Rename
              </MenuItem>
              <MenuItem
                icon={<RefreshCw size={16} aria-hidden="true" />}
                disabled={running || !hasPapers}
                onClick={() => {
                  setMenuOpen(false);
                  void startJob('audit');
                }}
              >
                Re-run citation audit
              </MenuItem>
              <MenuItem icon={<Trash2 size={16} className="text-coral" aria-hidden="true" />} onClick={() => void remove()}>
                <span className="text-coral">Delete workspace</span>
              </MenuItem>
            </div>
          </div>
        )}
      </Popover>

      {workspace && (
        <RenameModal
          open={renameOpen}
          onClose={() => setRenameOpen(false)}
          name={workspace.name}
          onSave={async (name) => {
            const updated = await api.updateWorkspace(workspace.id, { name });
            setWorkspace(updated);
          }}
        />
      )}
    </header>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-surface-alt px-2 py-1.5">
      <dd className="text-sm font-semibold tabular-nums text-ink">{value}</dd>
      <dt className="text-[10.5px] font-semibold uppercase tracking-wide text-ink-3">{label}</dt>
    </div>
  );
}

function RenameModal({ open, onClose, name, onSave }: { open: boolean; onClose: () => void; name: string; onSave: (name: string) => Promise<void> }) {
  const [value, setValue] = useState(name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setValue(name);
      setError(null);
    }
  }, [open, name]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next = value.trim();
    if (!next) return;
    setBusy(true);
    try {
      await onSave(next);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} onClose={onClose} title="Rename workspace" width={440}>
      <form onSubmit={submit} className="space-y-4 p-5">
        <div>
          <label htmlFor="ws-name" className="field-label">
            Name
          </label>
          <input id="ws-name" className="field" value={value} maxLength={80} onChange={(e) => setValue(e.target.value)} data-autofocus />
        </div>
        {error && <InlineError message={error} />}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy || !value.trim() || value.trim() === name}>
            {busy && <Spinner size={15} />}
            Rename
          </button>
        </div>
      </form>
    </Modal>
  );
}

// ───────────────────────────── Notices: LLM key hint + Delta Impact Alert ─────────────────────────────

const SEVERITY_ORDER: Record<DeltaAlert['severity'], number> = { high: 0, medium: 1, info: 2 };

function Notices() {
  const { settings, workspace, setSettingsOpen, setWorkspace, openPaper, openStudy, setTab, reportError } = useApp();
  const [keyHintHidden, setKeyHintHidden] = useState(() => {
    try {
      return window.sessionStorage.getItem('ros.keyhint') === '1';
    } catch {
      return false;
    }
  });
  const [expanded, setExpanded] = useState(false);
  const [dismissing, setDismissing] = useState(false);

  const delta = workspace?.delta ?? null;
  const showDelta = delta !== null && !delta.dismissed && (delta.alerts.length > 0 || (delta.kind === 'update' && delta.new_papers.length > 0));
  const alerts = useMemo(() => [...(delta?.alerts ?? [])].sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]), [delta]);
  const serious = alerts.some((a) => a.severity !== 'info');

  useEffect(() => setExpanded(false), [delta?.run_id]);

  const dismiss = async () => {
    if (!workspace) return;
    setDismissing(true);
    try {
      setWorkspace(await api.dismissDelta(workspace.id));
    } catch (err) {
      reportError(err);
    } finally {
      setDismissing(false);
    }
  };

  const openAlert = (a: DeltaAlert) => {
    if (a.study_id) openStudy(a.study_id);
    else if (a.paper_id) {
      setTab('graph');
      openPaper(a.paper_id);
    }
  };

  const llmReady = settings?.meta.llm_ready ?? true;

  return (
    <>
      {!llmReady && !keyHintHidden && (
        <div className="flex shrink-0 items-center gap-2 border-b border-line bg-surface-alt px-3 py-1.5 text-[13px] text-ink-2" role="status">
          <Info size={15} className="shrink-0 text-brand dark:text-link" aria-hidden="true" />
          <p className="min-w-0 flex-1 leading-snug">
            Mapping works without a key.{' '}
            <button type="button" className="font-semibold text-link underline decoration-link/40 underline-offset-2" onClick={() => setSettingsOpen(true)}>
              Add one in Settings
            </button>{' '}
            for triage, the matrix, chat and the frontier scan.
          </p>
          <button
            type="button"
            className="icon-btn icon-btn-sm"
            aria-label="Hide this notice"
            onClick={() => {
              setKeyHintHidden(true);
              try {
                window.sessionStorage.setItem('ros.keyhint', '1');
              } catch {
                /* ignore */
              }
            }}
          >
            <X size={15} aria-hidden="true" />
          </button>
        </div>
      )}

      {showDelta && delta && (
        <section
          className={`shrink-0 border-b ${serious ? 'border-coral/60 bg-coral/[0.12]' : 'border-teal/50 bg-teal/10'}`}
          aria-label="Delta Impact Alert"
          role={serious ? 'alert' : 'status'}
        >
          <div className="flex items-center gap-2 px-3 py-1.5">
            <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-md ${serious ? 'bg-coral text-white' : 'bg-teal text-white'}`}>
              {serious ? <AlertTriangle size={15} aria-hidden="true" /> : <Info size={15} aria-hidden="true" />}
            </span>
            <div className="min-w-0 flex-1 text-[13px] leading-snug text-ink">
              <span className="font-semibold">{serious ? 'Delta Impact Alert' : 'Update merged'}</span>
              <span className="text-ink-2">
                {' · '}
                {delta.new_papers.length} new paper{delta.new_papers.length === 1 ? '' : 's'}, {delta.new_edges} new link{delta.new_edges === 1 ? '' : 's'}
                {alerts.length > 0 && !expanded && ` · ${truncate(alerts[0].title, 90)}`}
              </span>
            </div>
            <span className="hidden text-xs tabular-nums text-ink-2 sm:inline" title={`${delta.llm_calls} LLM calls, ${delta.cached_calls} served from cache`}>
              {fmtUsd(delta.cost_usd)}
            </span>
            <button
              type="button"
              className="btn btn-ghost !px-2"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={expanded}
            >
              {expanded ? <ChevronUp size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
              <span className="hidden sm:inline">{expanded ? 'Hide' : 'Details'}</span>
            </button>
            <button type="button" className="icon-btn" onClick={() => void dismiss()} disabled={dismissing} aria-label="Dismiss this alert">
              {dismissing ? <Spinner size={15} /> : <X size={16} aria-hidden="true" />}
            </button>
          </div>

          {expanded && (
            <div className="scroll-y max-h-[40vh] space-y-3 border-t border-line/60 px-3 py-2.5">
              {alerts.length > 0 && (
                <ul className="space-y-1.5">
                  {alerts.map((a, i) => {
                    const clickable = Boolean(a.study_id || a.paper_id);
                    const tone = a.severity === 'high' ? 'bg-coral text-white' : a.severity === 'medium' ? 'bg-gold text-accent-ink' : 'bg-surface-alt text-ink-2';
                    const body = (
                      <>
                        <span className={`badge mt-px shrink-0 uppercase ${tone}`}>{a.severity}</span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-[13px] font-semibold leading-snug text-ink">{a.title}</span>
                          <span className="block text-[13px] leading-relaxed text-ink-2">{a.detail}</span>
                        </span>
                      </>
                    );
                    return (
                      <li key={`${a.kind}-${i}`}>
                        {clickable ? (
                          <button
                            type="button"
                            className="tap-row flex w-full items-start gap-2 rounded-lg bg-surface/70 p-2 text-left hover:bg-surface"
                            onClick={() => openAlert(a)}
                          >
                            {body}
                          </button>
                        ) : (
                          <div className="flex items-start gap-2 rounded-lg bg-surface/70 p-2">{body}</div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
              {delta.new_papers.length > 0 && (
                <div>
                  <div className="section-title mb-1 !text-ink-2">New papers</div>
                  <ul className="space-y-0.5">
                    {delta.new_papers.slice(0, 12).map((p) => (
                      <li key={p.id}>
                        <button
                          type="button"
                          className="tap-row flex w-full items-baseline gap-2 rounded-md px-2 py-1 text-left text-[13px] hover:bg-surface/70"
                          onClick={() => {
                            setTab('graph');
                            openPaper(p.id);
                          }}
                        >
                          <span className="min-w-0 flex-1 font-medium text-link">{p.title}</span>
                          <span className="shrink-0 text-xs text-ink-2">{[p.year, p.reason].filter(Boolean).join(' · ')}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  {delta.new_papers.length > 12 && (
                    <p className="px-2 pt-1 text-xs text-ink-2">and {delta.new_papers.length - 12} more. Use View, New only in the graph to see them all.</p>
                  )}
                </div>
              )}
            </div>
          )}
        </section>
      )}
    </>
  );
}

// ───────────────────────────── Resizable inspector pane ─────────────────────────────

function ResizablePane({
  width,
  onResize,
  onCommit,
  children,
}: {
  width: number;
  onResize: (width: number) => void;
  onCommit: (width: number) => void;
  children: ReactNode;
}) {
  const dragging = useRef(false);
  const latest = useRef(width);
  latest.current = width;

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    dragging.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.style.userSelect = 'none';
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    onResize(window.innerWidth - e.clientX);
  };
  const stop = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    dragging.current = false;
    e.currentTarget.releasePointerCapture(e.pointerId);
    document.body.style.userSelect = '';
    onCommit(latest.current);
  };

  return (
    <div className="relative flex h-full shrink-0" style={{ width }}>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the paper inspector"
        aria-valuenow={Math.round(width)}
        aria-valuemin={340}
        aria-valuemax={680}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={stop}
        onPointerCancel={stop}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault();
            const next = width + (e.key === 'ArrowLeft' ? 24 : -24);
            onResize(next);
            onCommit(next);
          }
        }}
        className="group absolute inset-y-0 -left-1.5 z-20 flex w-3 cursor-col-resize touch-none justify-center"
      >
        <span className="h-full w-px bg-transparent transition-colors group-hover:bg-accent group-focus-visible:bg-accent group-active:bg-accent" />
      </div>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

// ───────────────────────────── Live log drawer ─────────────────────────────

const LEVEL_DOT: Record<LogEvent['level'], string> = {
  info: 'bg-ink-3',
  success: 'bg-green',
  warn: 'bg-gold',
  error: 'bg-coral',
};

function LogDrawer() {
  const { logs, setLogOpen, job, socketConnected } = useApp();
  const [tall, setTall] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    const el = listRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [logs, tall]);

  return (
    <section
      className="flex shrink-0 flex-col border-t border-line bg-surface"
      style={{ height: tall ? 'min(60vh, 34rem)' : '13.5rem', paddingBottom: 'var(--sab)' }}
      aria-label="Live log"
    >
      <header className="flex shrink-0 items-center gap-2 border-b border-line px-3 py-1">
        <SquareTerminal size={15} className="text-ink-2" aria-hidden="true" />
        <h2 className="text-xs font-semibold text-ink">Live log</h2>
        <span className="text-xs text-ink-3">
          {job ? `${job.kind} · ${job.stage || 'running'}` : socketConnected ? 'idle' : 'offline'}
        </span>
        <div className="ml-auto flex items-center">
          <button
            type="button"
            className="icon-btn icon-btn-sm"
            onClick={() => setTall((v) => !v)}
            aria-label={tall ? 'Shrink the log' : 'Enlarge the log'}
            aria-pressed={tall}
          >
            {tall ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronUp size={16} aria-hidden="true" />}
          </button>
          <button type="button" className="icon-btn icon-btn-sm" onClick={() => setLogOpen(false)} aria-label="Close the live log">
            <X size={16} aria-hidden="true" />
          </button>
        </div>
      </header>
      <div
        ref={listRef}
        className="scroll-y min-h-0 flex-1 px-3 py-1.5 font-mono text-xs leading-5"
        role="log"
        aria-live="off"
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        }}
      >
        {logs.length === 0 ? (
          <p className="py-4 text-center font-sans text-[13px] text-ink-3">
            Nothing yet. Progress from discovery, graph building, extraction and audits streams here while a job runs.
          </p>
        ) : (
          logs.map((l, i) => (
            <div key={`${l.ts}-${i}`} className="flex items-start gap-2">
              <span className="shrink-0 tabular-nums text-ink-3">{fmtTime(l.ts)}</span>
              <span className={`mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full ${LEVEL_DOT[l.level] ?? LEVEL_DOT.info}`} aria-hidden="true" />
              {l.stage && <span className="hidden shrink-0 text-ink-2 sm:inline">[{l.stage}]</span>}
              <span className={`min-w-0 flex-1 break-words ${l.level === 'error' ? 'text-coral' : l.level === 'warn' ? 'text-ink' : 'text-ink'}`}>
                <span className="sr-only">{l.level}: </span>
                {l.message}
              </span>
            </div>
          ))
        )}
      </div>
    </section>
  );
}

// ───────────────────────────── Cost breakdown ─────────────────────────────

function CostModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { currentId, workspace } = useApp();
  const [data, setData] = useState<CostSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!currentId) return;
    setError(null);
    try {
      setData(await api.getCosts(currentId));
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [currentId]);

  useEffect(() => {
    if (open) {
      setData(null);
      void load();
    }
  }, [open, load]);

  return (
    <Modal open={open} onClose={onClose} title={`LLM spend${workspace ? ` · ${truncate(workspace.name, 40)}` : ''}`} width={720}>
      {!currentId ? (
        <p className="p-6 text-sm text-ink-2">Open a workspace to see what it has cost.</p>
      ) : error && !data ? (
        <ErrorState title="Could not load costs" message={error} onRetry={() => void load()} />
      ) : !data ? (
        <LoadingState label="Adding it up…" />
      ) : (
        <div className="space-y-5 p-5">
          <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <BigStat label="Total spend" value={fmtUsd(data.total_usd)} />
            <BigStat label="LLM calls" value={fmtCompact(data.calls)} />
            <BigStat label="From cache" value={fmtCompact(data.cached_calls)} hint="Repeated work answered from the local cache, at no cost" />
            <BigStat label="Tokens" value={`${fmtCompact(data.input_tokens)} in / ${fmtCompact(data.output_tokens)} out`} small />
          </dl>
          {data.calls === 0 ? (
            <p className="text-sm text-ink-2">No LLM calls yet. Every call is logged here with its exact token counts and estimated cost.</p>
          ) : (
            <>
              <BucketTable title="By tier" rows={data.by_tier} />
              <BucketTable title="By task" rows={data.by_purpose} />
              <BucketTable title="By model" rows={data.by_model} mono />
              {data.recent.length > 0 && (
                <section>
                  <h3 className="section-title mb-2">Recent calls</h3>
                  <div className="scroll-x rounded-lg border border-line">
                    <table className="w-full min-w-[34rem] text-left text-xs">
                      <thead className="bg-surface-alt text-ink-2">
                        <tr>
                          <th className="px-2.5 py-1.5 font-semibold">Time</th>
                          <th className="px-2.5 py-1.5 font-semibold">Task</th>
                          <th className="px-2.5 py-1.5 font-semibold">Model</th>
                          <th className="px-2.5 py-1.5 text-right font-semibold">Tokens</th>
                          <th className="px-2.5 py-1.5 text-right font-semibold">Cost</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.recent.slice(0, 40).map((r, i) => (
                          <tr key={`${r.ts}-${i}`} className="border-t border-line">
                            <td className="whitespace-nowrap px-2.5 py-1.5 tabular-nums text-ink-2">{fmtTime(r.ts)}</td>
                            <td className="px-2.5 py-1.5 text-ink">{r.purpose}</td>
                            <td className="px-2.5 py-1.5 font-mono text-ink-2">{r.model}</td>
                            <td className="whitespace-nowrap px-2.5 py-1.5 text-right tabular-nums text-ink-2">
                              {fmtCompact(r.input_tokens)} / {fmtCompact(r.output_tokens)}
                            </td>
                            <td className="whitespace-nowrap px-2.5 py-1.5 text-right tabular-nums text-ink">{r.cached ? 'cached' : fmtUsd(r.cost_usd)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </>
          )}
          <p className="text-xs leading-relaxed text-ink-3">
            Costs are estimates from each provider’s published per-token prices. Models without a known price are counted as $0.
          </p>
        </div>
      )}
    </Modal>
  );
}

function BigStat({ label, value, hint, small = false }: { label: string; value: string; hint?: string; small?: boolean }) {
  return (
    <div className="rounded-xl border border-line bg-surface-alt/50 p-3" title={hint}>
      <dd className={`font-semibold tabular-nums text-ink ${small ? 'text-[13px] leading-6' : 'text-lg'}`}>{value}</dd>
      <dt className="text-[11px] font-semibold uppercase tracking-wide text-ink-3">{label}</dt>
    </div>
  );
}

function BucketTable({ title, rows, mono = false }: { title: string; rows: CostBucket[]; mono?: boolean }) {
  if (rows.length === 0) return null;
  const max = Math.max(1e-9, ...rows.map((r) => r.cost_usd));
  return (
    <section>
      <h3 className="section-title mb-2">{title}</h3>
      <ul className="space-y-1.5">
        {[...rows]
          .sort((a, b) => b.cost_usd - a.cost_usd)
          .map((r) => (
            <li key={r.key} className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-3 text-[13px]">
              <span className={`truncate text-ink ${mono ? 'font-mono text-xs' : ''}`} title={r.key}>
                {r.key}
              </span>
              <span className="h-2 overflow-hidden rounded-full bg-line" aria-hidden="true">
                <span className="block h-full rounded-full bg-teal" style={{ width: `${Math.max(2, (r.cost_usd / max) * 100)}%` }} />
              </span>
              <span className="whitespace-nowrap text-right tabular-nums text-ink-2">
                <span className="font-semibold text-ink">{fmtUsd(r.cost_usd)}</span> · {r.calls} call{r.calls === 1 ? '' : 's'}
                {r.cached_calls > 0 && `, ${r.cached_calls} cached`}
              </span>
            </li>
          ))}
      </ul>
    </section>
  );
}

// ───────────────────────────── Toasts ─────────────────────────────

function Toasts() {
  const { toasts, dismissToast } = useApp();
  if (toasts.length === 0) return null;
  const tone = { info: 'bg-brand-hover', success: 'bg-green', warn: 'bg-gold', error: 'bg-coral' } as const;
  return (
    <div
      className="pointer-events-none fixed inset-x-0 z-[70] flex flex-col items-center gap-2 px-3"
      style={{ bottom: 'calc(1rem + var(--sab))' }}
      aria-live="polite"
    >
      {toasts.map((t) => (
        <div
          key={t.id}
          role={t.kind === 'error' ? 'alert' : 'status'}
          className="pointer-events-auto flex w-full max-w-md animate-slide-up items-start gap-2.5 overflow-hidden rounded-xl border border-line bg-surface py-2 pl-0 pr-1 shadow-pop"
        >
          <span className={`w-1 self-stretch rounded-r ${tone[t.kind]}`} aria-hidden="true" />
          <p className="min-w-0 flex-1 py-1 text-[13px] leading-snug text-ink">{t.message}</p>
          <button type="button" className="icon-btn icon-btn-sm" onClick={() => dismissToast(t.id)} aria-label="Dismiss notification">
            <X size={15} aria-hidden="true" />
          </button>
        </div>
      ))}
    </div>
  );
}
