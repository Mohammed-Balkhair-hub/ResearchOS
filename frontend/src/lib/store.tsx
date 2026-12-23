/**
 * Application state: connection, settings, workspaces, the open workspace's graph, the
 * running job, the live log and UI chrome (theme, tab, inspector selection, toasts).
 *
 * Deliberately plain React context + hooks. Server data lives here once and tabs react to
 * `versions` counters that the WebSocket bumps, so nothing polls.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ApiError,
  api,
  connectWorkspace,
  getServerUrl,
  isDetachedClient,
  setToken,
  type GraphData,
  type JobInfo,
  type JobKind,
  type JobOptions,
  type LogEvent,
  type ServerEvent,
  type SettingsResponse,
  type Workspace,
  type WorkspaceSummary,
} from '../api/client';
import type { ThemeMode } from '../theme/tokens';
import { errorMessage } from './format';

export type TabId = 'graph' | 'matrix' | 'chat' | 'ideas';
export type ToastKind = 'info' | 'success' | 'warn' | 'error';

export interface Toast {
  id: number;
  kind: ToastKind;
  message: string;
}

export type Connection =
  | { state: 'checking' }
  | { state: 'ready' }
  /** `auth`: this device has to be paired. `unreachable`: no server answered at the configured URL. */
  | { state: 'connect'; reason: 'auth' | 'unreachable' };

interface Versions {
  matrix: number;
  /** The frontier (sub-problems and their open aspects) changed. */
  frontier: number;
  critiques: number;
  /** Any study's plan, papers or notes changed. */
  studies: number;
  /** Proposed ideas were added, removed or stress-tested. */
  ideas: number;
}

interface AppContextValue {
  theme: ThemeMode;
  toggleTheme: () => void;

  conn: Connection;
  recheck: () => Promise<void>;

  settings: SettingsResponse | null;
  setSettings: (next: SettingsResponse) => void;
  reloadSettings: () => Promise<void>;

  workspaces: WorkspaceSummary[];
  workspacesLoaded: boolean;
  reloadWorkspaces: () => Promise<void>;
  currentId: string | null;
  selectWorkspace: (id: string | null) => void;
  workspace: Workspace | null;
  workspaceError: string | null;
  reloadWorkspace: () => Promise<void>;
  setWorkspace: (ws: Workspace) => void;

  graph: GraphData | null;
  graphError: string | null;
  reloadGraph: () => Promise<void>;

  job: JobInfo | null;
  startJob: (kind: JobKind, options?: JobOptions) => Promise<boolean>;
  cancelJob: () => Promise<void>;

  logs: LogEvent[];
  socketConnected: boolean;
  costUsd: number;
  versions: Versions;
  /** Id of the critique that just finished, so the Frontier tab can open it. */
  lastCritiqueId: string | null;
  /** The batch of ideas that finished most recently in this session. */
  lastIdeasId: string | null;
  /** Bumped per study by `study_updated`, so an open study refetches only when it is the one that changed. */
  studyVersions: Record<string, number>;

  tab: TabId;
  setTab: (tab: TabId) => void;
  selectedPaperId: string | null;
  openPaper: (id: string | null) => void;
  /** The reading room: a paper's PDF with marks, a guide and a tutor. `studyId` when opened from a study. */
  reader: { paperId: string; studyId: string | null } | null;
  openReader: (paperId: string, studyId?: string | null) => void;
  closeReader: () => void;
  /** The study shown in the Frontier tab; null shows the section list. */
  openStudyId: string | null;
  openStudy: (id: string | null) => void;

  settingsOpen: boolean;
  setSettingsOpen: (open: boolean) => void;
  logOpen: boolean;
  setLogOpen: (open: boolean) => void;

  toasts: Toast[];
  toast: (kind: ToastKind, message: string) => void;
  dismissToast: (id: number) => void;
  /** Toasts the error (and drops to the Connect screen on 401). Returns the message. */
  reportError: (err: unknown, context?: string) => string;
}

const AppContext = createContext<AppContextValue | null>(null);

const LS_THEME = 'ros.theme';
const LS_WORKSPACE = 'ros.workspace';
const LS_TAB = 'ros.tab';
const MAX_LOGS = 600;

function readLS(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeLS(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    /* private mode */
  }
}

function initialTheme(): ThemeMode {
  const attr = document.documentElement.getAttribute('data-theme');
  if (attr === 'light' || attr === 'dark') return attr;
  return readLS(LS_THEME) === 'dark' ? 'dark' : 'light'; // light unless the reader chose dark
}

const JOB_LABEL: Record<JobKind, string> = {
  build: 'Literature map built',
  update: 'Update finished',
  extract: 'Matrix extraction finished',
  audit: 'Citation audit finished',
  gaps: 'Frontier scan finished',
  recheck: 'Gaps re-checked',
  explain: 'Plain summaries and the field brief are written',
  ideas: 'Ideas ready',
  merge: 'Merged map ready',
  critique: 'Stress test finished',
  study_plan: 'Reading plan ready',
  study_notes: 'Notes drafted',
  study_watch: 'Checked for new work on your gap',
};

export function AppProvider({ children }: { children: ReactNode }) {
  // ── Theme ──
  const [theme, setTheme] = useState<ThemeMode>(initialTheme);
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#081118' : '#194F6B');
  }, [theme]);
  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next: ThemeMode = prev === 'dark' ? 'light' : 'dark';
      writeLS(LS_THEME, next);
      return next;
    });
  }, []);

  // ── Toasts ──
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastSeq = useRef(0);
  const dismissToast = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const toast = useCallback(
    (kind: ToastKind, message: string) => {
      const id = ++toastSeq.current;
      setToasts((t) => [...t.slice(-3), { id, kind, message }]);
      window.setTimeout(() => dismissToast(id), kind === 'error' ? 8000 : 4500);
    },
    [dismissToast],
  );

  // ── Connection ──
  const [conn, setConn] = useState<Connection>({ state: 'checking' });
  const recheck = useCallback(async () => {
    try {
      const health = await api.health();
      if (health.auth_required && !health.authed) setConn({ state: 'connect', reason: 'auth' });
      else setConn({ state: 'ready' });
    } catch {
      setConn({ state: 'connect', reason: 'unreachable' });
    }
  }, []);
  useEffect(() => {
    void recheck();
  }, [recheck]);

  const reportError = useCallback(
    (err: unknown, context?: string): string => {
      if (err instanceof Error && err.name === 'AbortError') return '';
      if (err instanceof ApiError && err.status === 401) {
        setToken('');
        setConn({ state: 'connect', reason: 'auth' });
        return 'This device is no longer paired. Pair it again with a code from the computer.';
      }
      if (err instanceof ApiError && err.status === 0 && (isDetachedClient() || getServerUrl())) {
        setConn({ state: 'connect', reason: 'unreachable' });
      }
      const message = errorMessage(err);
      toast('error', context ? `${context}: ${message}` : message);
      return message;
    },
    [toast],
  );

  // ── Settings ──
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const reloadSettings = useCallback(async () => {
    try {
      setSettings(await api.getSettings());
    } catch (err) {
      reportError(err, 'Settings');
    }
  }, [reportError]);

  // ── Workspaces ──
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [workspacesLoaded, setWorkspacesLoaded] = useState(false);
  const [currentId, setCurrentId] = useState<string | null>(() => readLS(LS_WORKSPACE));
  const currentIdRef = useRef(currentId);
  currentIdRef.current = currentId;

  const [workspace, setWorkspaceState] = useState<Workspace | null>(null);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [graph, setGraph] = useState<GraphData | null>(null);
  const [graphError, setGraphError] = useState<string | null>(null);
  const [job, setJob] = useState<JobInfo | null>(null);
  const [logs, setLogs] = useState<LogEvent[]>([]);
  const [socketConnected, setSocketConnected] = useState(false);
  const [costUsd, setCostUsd] = useState(0);
  const [versions, setVersions] = useState<Versions>({ matrix: 0, frontier: 0, critiques: 0, studies: 0, ideas: 0 });
  const [studyVersions, setStudyVersions] = useState<Record<string, number>>({});
  const [lastCritiqueId, setLastCritiqueId] = useState<string | null>(null);
  const [lastIdeasId, setLastIdeasId] = useState<string | null>(null);

  const [tab, setTabState] = useState<TabId>(() => {
    const saved = readLS(LS_TAB);
    return saved === 'matrix' || saved === 'chat' || saved === 'ideas' ? saved : 'graph';
  });
  const setTab = useCallback((next: TabId) => {
    setTabState(next);
    writeLS(LS_TAB, next);
  }, []);
  const [selectedPaperId, setSelectedPaperId] = useState<string | null>(null);
  const [openStudyId, setOpenStudyId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [logOpen, setLogOpen] = useState(false);

  const reloadWorkspaces = useCallback(async () => {
    try {
      const list = await api.listWorkspaces();
      setWorkspaces(list);
      setWorkspacesLoaded(true);
      setCurrentId((prev) => {
        if (prev && list.some((w) => w.id === prev)) return prev;
        const next = list[0]?.id ?? null;
        writeLS(LS_WORKSPACE, next);
        return next;
      });
    } catch (err) {
      setWorkspacesLoaded(true);
      reportError(err, 'Workspaces');
    }
  }, [reportError]);

  const selectWorkspace = useCallback((id: string | null) => {
    writeLS(LS_WORKSPACE, id);
    setCurrentId(id);
  }, []);

  const applyWorkspace = useCallback((ws: Workspace) => {
    if (ws.id !== currentIdRef.current) return;
    setWorkspaceState(ws);
    setWorkspaceError(null);
    setJob(ws.active_job && ws.active_job.status === 'running' ? ws.active_job : null);
    setCostUsd(ws.total_cost_usd);
    setWorkspaces((list) => list.map((w) => (w.id === ws.id ? { ...w, ...summaryOf(ws) } : w)));
  }, []);

  const reloadWorkspace = useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) return;
    try {
      applyWorkspace(await api.getWorkspace(id));
    } catch (err) {
      if (id !== currentIdRef.current) return;
      if (err instanceof ApiError && err.status === 404) {
        // Deleted elsewhere (another device): fall back to whatever still exists.
        writeLS(LS_WORKSPACE, null);
        setCurrentId(null);
        void reloadWorkspaces();
        return;
      }
      if (err instanceof ApiError && err.status === 401) {
        reportError(err);
        return;
      }
      setWorkspaceError(errorMessage(err));
    }
  }, [applyWorkspace, reloadWorkspaces, reportError]);

  const reloadGraph = useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) return;
    try {
      const data = await api.getGraph(id);
      if (id !== currentIdRef.current) return;
      setGraph(data);
      setGraphError(null);
    } catch (err) {
      if (id !== currentIdRef.current) return;
      if (err instanceof ApiError && err.status === 401) reportError(err);
      else setGraphError(errorMessage(err));
    }
  }, [reportError]);

  const loadBacklog = useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) return;
    try {
      const events = await api.getEvents(id, 300);
      if (id === currentIdRef.current) setLogs(events.slice(-MAX_LOGS));
    } catch {
      /* the log is a convenience; the live stream still works */
    }
  }, []);

  // Boot once the connection is ready.
  useEffect(() => {
    if (conn.state !== 'ready') return;
    void reloadSettings();
    void reloadWorkspaces();
  }, [conn.state, reloadSettings, reloadWorkspaces]);

  // Debounce graph refreshes: a build emits many graph_updated events in a row.
  const graphTimer = useRef<number | undefined>(undefined);
  const scheduleGraphReload = useCallback(() => {
    if (graphTimer.current !== undefined) window.clearTimeout(graphTimer.current);
    graphTimer.current = window.setTimeout(() => {
      graphTimer.current = undefined;
      void reloadGraph();
    }, 350);
  }, [reloadGraph]);

  const autoWatchJob = useRef<string | null>(null);

  const handleEvent = useCallback(
    (wsId: string, event: ServerEvent) => {
      if (wsId !== currentIdRef.current) return;
      switch (event.type) {
        case 'log':
          setLogs((prev) => (prev.length >= MAX_LOGS ? [...prev.slice(-MAX_LOGS + 1), event] : [...prev, event]));
          break;
        case 'progress':
          setJob(event.job.status === 'running' ? event.job : null);
          break;
        case 'job_done': {
          setJob(null);
          const { job: done } = event;
          // The daily check starts by itself: it reports in the study, not with a toast the reader did not ask for.
          const quiet = done.id === autoWatchJob.current;
          if (quiet) autoWatchJob.current = null;
          else if (done.status === 'done') toast('success', JOB_LABEL[done.kind]);
          else if (done.status === 'cancelled') toast('info', 'Job cancelled.');
          else toast('error', done.error ? `Job failed: ${done.error}` : 'The job failed. See the log for details.');
          if (done.kind === 'gaps' || done.kind === 'recheck') setVersions((v) => ({ ...v, frontier: v.frontier + 1, studies: v.studies + 1 }));
          if (done.kind === 'explain') setVersions((v) => ({ ...v, frontier: v.frontier + 1 }));
          if (done.kind === 'ideas') setVersions((v) => ({ ...v, ideas: v.ideas + 1 }));
          if (done.kind === 'study_watch' || done.kind === 'update') setVersions((v) => ({ ...v, studies: v.studies + 1 }));
          if (done.kind === 'critique') setVersions((v) => ({ ...v, critiques: v.critiques + 1 }));
          if (done.kind === 'study_plan' || done.kind === 'study_notes') setVersions((v) => ({ ...v, studies: v.studies + 1 }));
          if (done.kind === 'build' || done.kind === 'update' || done.kind === 'extract' || done.kind === 'study_plan') {
            setVersions((v) => ({ ...v, matrix: v.matrix + 1 }));
          }
          void reloadWorkspace();
          void reloadWorkspaces();
          scheduleGraphReload();
          break;
        }
        case 'graph_updated':
          scheduleGraphReload();
          break;
        case 'matrix_updated':
          setVersions((v) => ({ ...v, matrix: v.matrix + 1 }));
          break;
        case 'gaps_updated':
          setVersions((v) => ({ ...v, frontier: v.frontier + 1 }));
          break;
        case 'study_updated':
          setVersions((v) => ({ ...v, studies: v.studies + 1 }));
          setStudyVersions((m) => ({ ...m, [event.id]: (m[event.id] ?? 0) + 1 }));
          break;
        case 'critique_done':
          setLastCritiqueId(event.id);
          setVersions((v) => ({ ...v, critiques: v.critiques + 1 }));
          break;
        case 'ideas_done':
          setLastIdeasId(event.id);
          setVersions((v) => ({ ...v, ideas: v.ideas + 1 }));
          break;
        case 'ideas_updated':
          setVersions((v) => ({ ...v, ideas: v.ideas + 1 }));
          break;
        case 'cost':
          setCostUsd(event.total_usd);
          break;
      }
    },
    [reloadWorkspace, reloadWorkspaces, scheduleGraphReload, toast],
  );
  const handleEventRef = useRef(handleEvent);
  handleEventRef.current = handleEvent;

  // Open workspace → load it and subscribe to its event stream.
  useEffect(() => {
    setWorkspaceState(null);
    setWorkspaceError(null);
    setGraph(null);
    setGraphError(null);
    setJob(null);
    setLogs([]);
    setCostUsd(0);
    setSelectedPaperId(null);
    setOpenStudyId(null);
    setStudyVersions({});
    setLastCritiqueId(null);
    setSocketConnected(false);
    if (conn.state !== 'ready' || !currentId) return;

    void reloadWorkspace();
    void reloadGraph();
    void loadBacklog();

    let everConnected = false;
    const socket = connectWorkspace(
      currentId,
      (event) => handleEventRef.current(currentId, event),
      (connected) => {
        setSocketConnected(connected);
        if (connected && everConnected) {
          // Events may have been missed while disconnected: resync.
          void reloadWorkspace();
          void reloadGraph();
          void loadBacklog();
        }
        if (connected) everConnected = true;
      },
    );
    return () => socket.close();
  }, [conn.state, currentId, reloadWorkspace, reloadGraph, loadBacklog]);

  const startJob = useCallback(
    async (kind: JobKind, options: JobOptions = {}): Promise<boolean> => {
      const id = currentIdRef.current;
      if (!id) return false;
      try {
        const started = await api.startJob(id, kind, options);
        if (id === currentIdRef.current) setJob(started.status === 'running' ? started : null);
        return true;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          toast('warn', 'A job is already running in this workspace. Wait for it to finish or cancel it first.');
          void reloadWorkspace();
          return false;
        }
        reportError(err);
        return false;
      }
    },
    [reloadWorkspace, reportError, toast],
  );

  // Studies with a daily check: run the ones that are due, once, a few seconds after the workspace
  // is idle. The server decides what "due" means (a day since the last check, an hour since a failed
  // try); this only asks. It re-asks every half hour so an app left open still checks each day.
  const lastAutoWatch = useRef<Record<string, number>>({});
  const studiesDue = workspace?.studies_due ?? 0;
  useEffect(() => {
    const id = currentId;
    if (!id || conn.state !== 'ready' || job !== null || studiesDue === 0 || workspace?.id !== id) return;
    if (Date.now() - (lastAutoWatch.current[id] ?? 0) < 10 * 60_000) return;
    const timer = window.setTimeout(() => {
      if (id !== currentIdRef.current) return;
      lastAutoWatch.current[id] = Date.now();
      api
        .startJob(id, 'study_watch', {})
        .then((started) => {
          autoWatchJob.current = started.id;
          if (id === currentIdRef.current) setJob(started.status === 'running' ? started : null);
        })
        .catch(() => undefined); // another device got there first, or the server is busy: try again later
    }, 6000);
    return () => window.clearTimeout(timer);
  }, [currentId, conn.state, job, studiesDue, workspace?.id]);
  useEffect(() => {
    if (conn.state !== 'ready' || !currentId) return;
    const timer = window.setInterval(() => void reloadWorkspace(), 30 * 60_000);
    return () => window.clearInterval(timer);
  }, [conn.state, currentId, reloadWorkspace]);

  const cancelJob = useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) return;
    try {
      await api.cancelJob(id);
      toast('info', 'Cancelling… the current step will stop shortly.');
    } catch (err) {
      reportError(err);
    }
  }, [reportError, toast]);

  const openPaper = useCallback((id: string | null) => setSelectedPaperId(id), []);
  const [reader, setReader] = useState<{ paperId: string; studyId: string | null } | null>(null);
  const openReader = useCallback((paperId: string, studyId: string | null = null) => setReader({ paperId, studyId }), []);
  const closeReader = useCallback(() => setReader(null), []);
  // A paper is read inside one workspace: leaving the workspace closes it.
  useEffect(() => setReader(null), [currentId]);
  const openStudy = useCallback(
    (id: string | null) => {
      setOpenStudyId(id);
      if (id) setTab('ideas');
    },
    [setTab],
  );

  const value = useMemo<AppContextValue>(
    () => ({
      theme,
      toggleTheme,
      conn,
      recheck,
      settings,
      setSettings,
      reloadSettings,
      workspaces,
      workspacesLoaded,
      reloadWorkspaces,
      currentId,
      selectWorkspace,
      workspace,
      workspaceError,
      reloadWorkspace,
      setWorkspace: applyWorkspace,
      graph,
      graphError,
      reloadGraph,
      job,
      startJob,
      cancelJob,
      logs,
      socketConnected,
      costUsd,
      versions,
      lastCritiqueId,
      lastIdeasId,
      studyVersions,
      tab,
      setTab,
      selectedPaperId,
      openPaper,
      reader,
      openReader,
      closeReader,
      openStudyId,
      openStudy,
      settingsOpen,
      setSettingsOpen,
      logOpen,
      setLogOpen,
      toasts,
      toast,
      dismissToast,
      reportError,
    }),
    [
      theme,
      toggleTheme,
      conn,
      recheck,
      settings,
      reloadSettings,
      workspaces,
      workspacesLoaded,
      reloadWorkspaces,
      currentId,
      selectWorkspace,
      workspace,
      workspaceError,
      reloadWorkspace,
      applyWorkspace,
      graph,
      graphError,
      reloadGraph,
      job,
      startJob,
      cancelJob,
      logs,
      socketConnected,
      costUsd,
      versions,
      lastCritiqueId,
      lastIdeasId,
      studyVersions,
      tab,
      setTab,
      selectedPaperId,
      openPaper,
      reader,
      openReader,
      closeReader,
      openStudyId,
      openStudy,
      settingsOpen,
      logOpen,
      toasts,
      toast,
      dismissToast,
      reportError,
    ],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

function summaryOf(ws: Workspace): WorkspaceSummary {
  return {
    id: ws.id,
    name: ws.name,
    query: ws.query,
    created_at: ws.created_at,
    updated_at: ws.updated_at,
    last_run_at: ws.last_run_at,
    paper_count: ws.paper_count,
    new_count: ws.new_count,
    total_cost_usd: ws.total_cost_usd,
    active_job: ws.active_job,
  };
}

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used inside <AppProvider>');
  return ctx;
}
