/**
 * Typed REST + WebSocket + SSE client for the ResearchOS backend.
 *
 * This file is the contract between frontend and backend: every type here mirrors a
 * Pydantic model in backend/core/schemas.py, and every function maps to one route in
 * backend/main.py.
 *
 * Connection model
 *  - Desktop / same-origin PWA: the page is served by the backend, so the base URL is ''.
 *  - iPad native wrapper (Capacitor) or a PWA pointed at another machine: the user enters
 *    the desktop's LAN URL + PIN once; both are kept in localStorage.
 */

// ───────────────────────────── Domain types ─────────────────────────────

export type Provider = 'gemini' | 'openai' | 'anthropic' | 'openrouter';
export type Tier = 'lite' | 'workhorse' | 'reasoning';
export type Stance = 'supporting' | 'contrasting' | 'extending' | 'mentioning';
export type PaperRole = 'seed' | 'neighbor' | 'manual';
export type PdfStatus = 'none' | 'parsed' | 'failed' | 'unavailable';
export type JobKind = 'build' | 'update' | 'extract' | 'audit' | 'gaps' | 'critique';
export type JobStatus = 'running' | 'done' | 'error' | 'cancelled';

export interface TierModels {
  lite: string;
  workhorse: string;
  reasoning: string;
}

export interface Settings {
  provider: Provider;
  /** Active model per tier. Any custom model ID is accepted. */
  models: TierModels;
  /** Masked on read ("••••abcd", or '' when unset). On write: omit or send the masked value to keep, '' to clear. */
  api_keys: Record<Provider, string>;
  semantic_scholar_api_key: string;
  openalex_api_key: string;
  pdf_parser: 'pymupdf4llm' | 'marker';
  /** Bind to 0.0.0.0 so an iPad on the same network (or Tailscale) can connect. Needs a restart to apply. */
  lan_enabled: boolean;
  lan_pin: string;
  /** Hard stop for a single job, in USD. 0 disables the guard. */
  run_budget_usd: number;
  /** How many of the top-ranked papers get their PDF fetched and parsed per run. */
  max_pdf_papers: number;
}

export interface ProviderPreset {
  label: string;
  models: TierModels;
  /** Where to create an API key. */
  key_url: string;
  /** Extra model IDs offered as autocomplete suggestions. */
  suggestions: string[];
  /** False when the provider's Python SDK is not installed in the backend. */
  sdk_available: boolean;
}

export interface SettingsMeta {
  presets: Record<Provider, ProviderPreset>;
  marker_available: boolean;
  data_dir: string;
  version: string;
  host: string;
  port: number;
  /** URLs an iPad can open when LAN access is on, e.g. http://192.168.1.20:8787 */
  lan_urls: string[];
  /** True when the server is currently bound to all interfaces. */
  lan_active: boolean;
  /** True when the selected provider has an API key and its SDK is installed. */
  llm_ready: boolean;
  /** True when the binding on disk differs from the running one (restart needed). */
  restart_required: boolean;
}

export interface SettingsResponse {
  settings: Settings;
  meta: SettingsMeta;
}

export interface CustomColumn {
  key: string;
  label: string;
  /** The question asked of every paper, e.g. "Which optimizer and learning rate are used?" */
  question: string;
}

export interface WorkspaceConfig {
  max_seeds: number;
  max_nodes: number;
  year_from: number | null;
  custom_columns: CustomColumn[];
}

export interface JobInfo {
  id: string;
  kind: JobKind;
  status: JobStatus;
  stage: string;
  /** 0..1 */
  progress: number;
  started_at: string;
  finished_at: string | null;
  error: string | null;
}

export interface DeltaAlert {
  severity: 'high' | 'medium' | 'info';
  kind: 'critique' | 'gap_overlap' | 'high_impact' | 'retraction' | 'cluster_shift';
  title: string;
  detail: string;
  paper_id: string | null;
  gap_id: string | null;
}

export interface DeltaReport {
  run_id: string;
  kind: JobKind;
  finished_at: string;
  new_papers: { id: string; title: string; year: number | null; reason: string }[];
  new_edges: number;
  alerts: DeltaAlert[];
  cost_usd: number;
  llm_calls: number;
  cached_calls: number;
  dismissed: boolean;
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  query: string;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  paper_count: number;
  new_count: number;
  total_cost_usd: number;
  active_job: JobInfo | null;
}

export interface Workspace extends WorkspaceSummary {
  description: string;
  config: WorkspaceConfig;
  /** Search queries the discovery agent expanded the direction into. */
  queries: string[];
  stats: {
    edges: number;
    clusters: number;
    pdfs_parsed: number;
    matrix_rows: number;
    audited_edges: number;
    gaps: number;
  };
  /** Result of the most recent build/update. Null before the first run. */
  delta: DeltaReport | null;
}

export interface StanceCounts {
  supporting: number;
  contrasting: number;
  extending: number;
  mentioning: number;
}

export interface GraphNode {
  id: string;
  title: string;
  /** Short author list for labels ("Vaswani et al."). */
  authors_short: string;
  year: number | null;
  venue: string;
  citation_count: number;
  /** Citations per year over the last two years. */
  velocity: number;
  /** 0..1 LLM-judged relevance to the workspace direction, null when not triaged. */
  relevance: number | null;
  /** 0..1, normalised within the workspace. */
  pagerank: number;
  cluster: number | null;
  role: PaperRole;
  /** Added by the most recent incremental update. */
  is_new: boolean;
  starred: boolean;
  has_fulltext: boolean;
  has_matrix: boolean;
  is_retracted: boolean;
  /** How the rest of the graph cites this paper. */
  stance: StanceCounts;
}

/** Directed: `source` cites `target`. */
export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  stance: Stance | null;
  confidence: number | null;
  is_new: boolean;
}

export interface Cluster {
  id: number;
  label: string;
  summary: string;
  size: number;
  /** Index into CLUSTER_COLORS (theme/tokens.ts). Stable across incremental updates. */
  color_index: number;
  top_paper_ids: string[];
}

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
  clusters: Cluster[];
  updated_at: string | null;
}

export interface CitationAudit {
  citing_id: string;
  cited_id: string;
  citing_title: string;
  cited_title: string;
  stance: Stance;
  /** 0..1 */
  confidence: number;
  /** Verbatim citation sentence(s) the verdict is grounded in. */
  evidence: string;
  rationale: string;
  /** Where the evidence came from. */
  source: 'semantic_scholar' | 'fulltext' | 'abstract';
}

export interface MatrixRow {
  paper_id: string;
  title: string;
  authors_short: string;
  year: number | null;
  cluster: number | null;
  /** 'fulltext' when extracted from the parsed PDF, 'abstract' when only the abstract was available. */
  source: 'fulltext' | 'abstract';
  problem: string;
  method: string;
  key_contribution: string;
  datasets: string[];
  metrics: string[];
  baselines: string[];
  results: string;
  limitations: string;
  future_work: string;
  code_url: string;
  /** Answers to the workspace's custom columns, keyed by CustomColumn.key. */
  custom: Record<string, string>;
  model: string;
  extracted_at: string;
}

export interface MatrixData {
  rows: MatrixRow[];
  custom_columns: CustomColumn[];
  clusters: Cluster[];
  /** Papers in the workspace that have no row yet. */
  missing: number;
}

export interface PaperDetail extends GraphNode {
  authors: string[];
  abstract: string;
  tldr: string;
  doi: string;
  arxiv_id: string;
  url: string;
  pdf_url: string;
  fields: string[];
  note: string;
  pdf_status: PdfStatus;
  matrix: MatrixRow | null;
  /** Papers in the workspace that cite this one, with stance verdicts where audited. */
  cited_by: CitationAudit[];
  /** Papers in the workspace this one cites. */
  cites: CitationAudit[];
  /** Unaudited neighbours, so the inspector can still list them. */
  neighbors: { id: string; title: string; year: number | null; direction: 'cites' | 'cited_by' }[];
}

export interface ChatScope {
  /** Empty arrays mean "the whole workspace". */
  paper_ids: string[];
  cluster_ids: number[];
}

export interface ChatSource {
  /** Citation number used in the answer text as [n]. */
  n: number;
  paper_id: string;
  title: string;
  authors_short: string;
  year: number | null;
  section: string;
  snippet: string;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  /** Markdown with KaTeX ($...$ / $$...$$) and [n] citations. */
  content: string;
  sources: ChatSource[];
  scope: ChatScope | null;
  created_at: string;
}

export type ChatStreamEvent =
  | { type: 'sources'; sources: ChatSource[] }
  | { type: 'delta'; text: string }
  | { type: 'done'; message: ChatMessage }
  | { type: 'error'; message: string };

export interface PriorWork {
  title: string;
  url: string;
  year: number | null;
  source: 'arxiv' | 'openalex' | 'semantic_scholar' | 'workspace';
  /** Set when the paper is already in this workspace. */
  paper_id: string | null;
  /** One line on how it overlaps with the idea. */
  overlap: string;
}

export interface NoveltyCheck {
  verdict: 'open' | 'partially_addressed' | 'likely_addressed' | 'unchecked';
  rationale: string;
  prior_work: PriorWork[];
  checked_at: string | null;
}

export interface ResearchGap {
  id: string;
  title: string;
  description: string;
  gap_type: 'unexplored' | 'contradiction' | 'methodological' | 'evaluation' | 'scaling' | 'transfer';
  evidence: { paper_id: string; title: string; note: string }[];
  why_now: string;
  proposed_approach: string;
  first_experiment: string;
  /** 1..5 */
  novelty: number;
  feasibility: number;
  impact: number;
  novelty_check: NoveltyCheck;
  /** 'ruled_out': proposed by the frontier scan, then refuted by a paper that already does it. */
  status: 'new' | 'saved' | 'dismissed' | 'ruled_out';
  created_at: string;
  /** The falsifiable statement of absence the gap rests on (after any narrowing). */
  claim?: string;
  /** The claim as first proposed, when verification narrowed it. */
  original_claim?: string;
  subproblem?: { id: string; name: string; stage: MaturityStage } | null;
  verification?: GapVerification | null;
  rank_score?: number;
}

export type MaturityStage = 'emerging' | 'growing' | 'maturing' | 'saturated';

export interface VerificationRound {
  /** Prior-work queries run in this round. */
  queries: string[];
  /** Papers the judge read in this round. */
  screened: number;
  verdict: 'solved' | 'partially_solved' | 'open';
  note: string;
}

/** The record of the attempt to refute a gap before it was shown. */
export interface GapVerification {
  /** verified: nothing refuted it. refined: partly solved, so narrowed and re-checked. ruled_out: already done. */
  status: 'verified' | 'refined' | 'ruled_out' | 'unverified';
  searches: number;
  screened: number;
  rounds: VerificationRound[];
  solved_by: PriorWork | null;
}

export interface SubproblemPoint {
  point: string;
  paper: PriorWork | null;
}

/** One technical sub-problem of the field, measured from its own literature. */
export interface Subproblem {
  id: string;
  name: string;
  definition: string;
  core_query: string;
  stage: MaturityStage;
  /** 0..1 */
  maturity: number;
  /** 0..1: how fast output is accelerating. */
  momentum: number;
  /** 0..1: where new work has the best odds. The list is sorted by it. */
  frontier_score: number;
  /** Gaps are only proposed inside frontier sub-problems. */
  is_frontier: boolean;
  /** Papers whose title or abstract match core_query; null when the count was unavailable. */
  total_papers: number | null;
  /** Publication year → papers. */
  by_year: Record<string, number>;
  /** Output of the last two years relative to the two before; null when there is no earlier output. */
  growth: number | null;
  surveys: number;
  crowded: boolean;
  summary: string;
  solved: SubproblemPoint[];
  open: SubproblemPoint[];
  key_papers: PriorWork[];
}

export interface FrontierData {
  subproblems: Subproblem[];
  updated_at: string | null;
}

export interface CritiqueWeakness {
  issue: string;
  severity: 'high' | 'medium' | 'low';
  mitigation: string;
}

export interface IdeaCritique {
  id: string;
  idea: string;
  verdict: 'promising' | 'needs_work' | 'already_done' | 'fatally_flawed';
  summary: string;
  /** 1..10 */
  novelty: number;
  feasibility: number;
  impact: number;
  closest_prior_work: PriorWork[];
  fatal_flaws: string[];
  weaknesses: CritiqueWeakness[];
  reviewer_questions: string[];
  strengthening_moves: string[];
  /** The cheapest experiment that could falsify the idea. */
  kill_experiment: string;
  pivots: string[];
  /** Live search queries the novelty loop ran. */
  queries_used: string[];
  created_at: string;
}

export interface CostBucket {
  key: string;
  calls: number;
  cached_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface CostSummary {
  total_usd: number;
  calls: number;
  cached_calls: number;
  input_tokens: number;
  output_tokens: number;
  by_tier: CostBucket[];
  by_purpose: CostBucket[];
  by_model: CostBucket[];
  recent: {
    ts: string;
    model: string;
    tier: Tier;
    purpose: string;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
    cached: boolean;
  }[];
}

export interface LogEvent {
  type: 'log';
  ts: string;
  level: 'info' | 'warn' | 'error' | 'success';
  stage: string;
  message: string;
}

/** Everything the per-workspace WebSocket can push. */
export type ServerEvent =
  | LogEvent
  | { type: 'progress'; job: JobInfo }
  | { type: 'job_done'; job: JobInfo; delta: DeltaReport | null }
  | { type: 'graph_updated' }
  | { type: 'matrix_updated' }
  | { type: 'gaps_updated' }
  | { type: 'critique_done'; id: string }
  | { type: 'cost'; total_usd: number };

export interface Health {
  ok: boolean;
  version: string;
  /** True when this client must present a token (remote device, LAN mode). */
  auth_required: boolean;
  authed: boolean;
}

export interface JobOptions {
  /** critique: the idea to stress-test. */
  idea?: string;
  /** extract: restrict to these papers (default: every paper missing a row). */
  paper_ids?: string[];
  /** build/update: skip PDF download + matrix extraction to save cost. */
  skip_extract?: boolean;
  /** build/update: skip the stance audit. */
  skip_audit?: boolean;
}

// ───────────────────────────── Connection ─────────────────────────────

const LS_SERVER = 'ros.server';
const LS_TOKEN = 'ros.token';

function ls(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** '' means same-origin. Never ends with a slash. */
export function getServerUrl(): string {
  return (ls()?.getItem(LS_SERVER) ?? '').replace(/\/+$/, '');
}

export function setServerUrl(url: string): void {
  const clean = url.trim().replace(/\/+$/, '');
  if (clean) ls()?.setItem(LS_SERVER, clean);
  else ls()?.removeItem(LS_SERVER);
}

export function getToken(): string {
  return ls()?.getItem(LS_TOKEN) ?? '';
}

export function setToken(token: string): void {
  if (token) ls()?.setItem(LS_TOKEN, token);
  else ls()?.removeItem(LS_TOKEN);
}

/** True when the page was not served by the backend itself (Capacitor wrapper, file://, another host). */
export function isDetachedClient(): boolean {
  const proto = window.location.protocol;
  return proto === 'capacitor:' || proto === 'file:' || proto === 'ionic:';
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function headers(json = true): HeadersInit {
  const h: Record<string, string> = {};
  if (json) h['Content-Type'] = 'application/json';
  const token = getToken();
  if (token) h['Authorization'] = `Bearer ${token}`;
  return h;
}

async function parseError(res: Response): Promise<ApiError> {
  let message = `${res.status} ${res.statusText}`;
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') message = body.detail;
    else if (Array.isArray(body?.detail) && body.detail[0]?.msg) message = body.detail[0].msg;
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(res.status, message);
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${getServerUrl()}/api${path}`, {
      method,
      headers: headers(body !== undefined),
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (err) {
    if ((err as Error).name === 'AbortError') throw err;
    throw new ApiError(0, 'Cannot reach the ResearchOS server.');
  }
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const get = <T>(path: string, signal?: AbortSignal) => request<T>('GET', path, undefined, signal);
const post = <T>(path: string, body: unknown = {}) => request<T>('POST', path, body);
const put = <T>(path: string, body: unknown) => request<T>('PUT', path, body);
const patch = <T>(path: string, body: unknown) => request<T>('PATCH', path, body);
const del = <T>(path: string) => request<T>('DELETE', path);

// ───────────────────────────── Endpoints ─────────────────────────────

export const api = {
  // System
  health: (signal?: AbortSignal) => get<Health>('/health', signal),
  /** Exchange the PIN shown in the desktop app's Settings for a session token. */
  login: async (pin: string): Promise<void> => {
    const { token } = await post<{ token: string }>('/auth/pin', { pin });
    setToken(token);
  },
  /** Re-binds the server (applies the LAN toggle). The connection drops for a second or two. */
  restart: () => post<{ ok: boolean }>('/system/restart'),

  // Settings
  getSettings: () => get<SettingsResponse>('/settings'),
  saveSettings: (partial: Partial<Settings>) => put<SettingsResponse>('/settings', partial),
  /** Sends a one-token prompt through the given tier to verify key + model ID. */
  testLLM: (tier: Tier = 'lite') =>
    post<{ ok: boolean; model: string; latency_ms: number; message: string }>('/settings/test', { tier }),

  // Workspaces
  listWorkspaces: () => get<WorkspaceSummary[]>('/workspaces'),
  createWorkspace: (body: { query: string; name?: string; description?: string; config?: Partial<WorkspaceConfig> }) =>
    post<Workspace>('/workspaces', body),
  getWorkspace: (id: string) => get<Workspace>(`/workspaces/${id}`),
  updateWorkspace: (id: string, body: { name?: string; description?: string; config?: Partial<WorkspaceConfig> }) =>
    patch<Workspace>(`/workspaces/${id}`, body),
  deleteWorkspace: (id: string) => del<void>(`/workspaces/${id}`),
  dismissDelta: (id: string) => post<Workspace>(`/workspaces/${id}/delta/dismiss`),

  // Jobs (one at a time per workspace; progress arrives over the WebSocket)
  startJob: (id: string, kind: JobKind, options: JobOptions = {}) =>
    post<JobInfo>(`/workspaces/${id}/jobs`, { kind, options }),
  cancelJob: (id: string) => post<{ ok: boolean }>(`/workspaces/${id}/jobs/cancel`),
  /** Recent log lines, for (re)hydrating the log drawer. */
  getEvents: (id: string, limit = 300) => get<LogEvent[]>(`/workspaces/${id}/events?limit=${limit}`),

  // Graph & papers
  getGraph: (id: string) => get<GraphData>(`/workspaces/${id}/graph`),
  getPaper: (id: string, paperId: string) => get<PaperDetail>(`/workspaces/${id}/papers/${paperId}`),
  updatePaper: (id: string, paperId: string, body: { note?: string; starred?: boolean; hidden?: boolean }) =>
    patch<PaperDetail>(`/workspaces/${id}/papers/${paperId}`, body),
  /** Add a paper by DOI, arXiv ID/URL, OpenAlex ID or exact title. */
  addPaper: (id: string, identifier: string) => post<PaperDetail>(`/workspaces/${id}/papers`, { identifier }),
  /** Attach a PDF you have access to (for paywalled papers); it is parsed and indexed immediately. */
  uploadPdf: async (id: string, paperId: string, file: File): Promise<PaperDetail> => {
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${getServerUrl()}/api/workspaces/${id}/papers/${paperId}/pdf`, {
      method: 'POST',
      headers: headers(false),
      body: form,
    });
    if (!res.ok) throw await parseError(res);
    return (await res.json()) as PaperDetail;
  },

  // Matrix
  getMatrix: (id: string) => get<MatrixData>(`/workspaces/${id}/matrix`),
  setCustomColumns: (id: string, columns: CustomColumn[]) =>
    put<MatrixData>(`/workspaces/${id}/matrix/columns`, { columns }),

  // Chat
  getChat: (id: string) => get<ChatMessage[]>(`/workspaces/${id}/chat`),
  clearChat: (id: string) => del<void>(`/workspaces/${id}/chat`),

  // Ideas
  getGaps: (id: string) => get<ResearchGap[]>(`/workspaces/${id}/gaps`),
  /** Sub-problems of the field with maturity estimates, from the last frontier scan. */
  getFrontier: (id: string) => get<FrontierData>(`/workspaces/${id}/frontier`),
  updateGap: (id: string, gapId: string, status: 'new' | 'saved' | 'dismissed') =>
    patch<ResearchGap>(`/workspaces/${id}/gaps/${gapId}`, { status }),
  getCritiques: (id: string) => get<IdeaCritique[]>(`/workspaces/${id}/critiques`),
  deleteCritique: (id: string, critiqueId: string) => del<void>(`/workspaces/${id}/critiques/${critiqueId}`),

  // Costs
  getCosts: (id: string) => get<CostSummary>(`/workspaces/${id}/costs`),

  /** URL for a file download: graphml | bibtex | json. Opened in a new tab / share sheet. */
  exportUrl: (id: string, format: 'graphml' | 'bibtex' | 'json'): string => {
    const token = getToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : '';
    return `${getServerUrl()}/api/workspaces/${id}/export/${format}${q}`;
  },
};

// ───────────────────────────── Chat streaming (SSE over fetch) ─────────────────────────────

/**
 * POSTs a chat turn and yields events as the answer streams in. Uses fetch + ReadableStream
 * rather than EventSource so it can POST a body and send the auth header (works in WKWebView).
 */
export async function* streamChat(
  workspaceId: string,
  message: string,
  scope: ChatScope,
  signal?: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  const res = await fetch(`${getServerUrl()}/api/workspaces/${workspaceId}/chat`, {
    method: 'POST',
    headers: headers(true),
    body: JSON.stringify({ message, scope }),
    signal,
  });
  if (!res.ok) throw await parseError(res);
  if (!res.body) throw new ApiError(0, 'Streaming is not supported by this browser.');

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep: number;
    while ((sep = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const data = frame
        .split('\n')
        .filter((l) => l.startsWith('data:'))
        .map((l) => l.slice(5).trimStart())
        .join('\n');
      if (data) yield JSON.parse(data) as ChatStreamEvent;
    }
  }
}

// ───────────────────────────── WebSocket (job progress + live log) ─────────────────────────────

export interface WorkspaceSocket {
  close(): void;
}

/**
 * Subscribes to a workspace's event stream and reconnects with backoff until closed.
 * `onStatus` reports connectivity so the UI can show a "reconnecting" hint.
 */
export function connectWorkspace(
  workspaceId: string,
  onEvent: (event: ServerEvent) => void,
  onStatus?: (connected: boolean) => void,
): WorkspaceSocket {
  let ws: WebSocket | null = null;
  let closed = false;
  let attempt = 0;
  let timer: number | undefined;

  const url = (): string => {
    const base = getServerUrl() || window.location.origin;
    const wsBase = base.replace(/^http/i, 'ws');
    const token = getToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : '';
    return `${wsBase}/ws/workspaces/${workspaceId}${q}`;
  };

  const open = () => {
    if (closed) return;
    ws = new WebSocket(url());
    ws.onopen = () => {
      attempt = 0;
      onStatus?.(true);
    };
    ws.onmessage = (msg) => {
      try {
        onEvent(JSON.parse(msg.data as string) as ServerEvent);
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = () => {
      onStatus?.(false);
      if (closed) return;
      attempt += 1;
      timer = window.setTimeout(open, Math.min(8000, 400 * 2 ** attempt));
    };
    ws.onerror = () => ws?.close();
  };

  open();
  return {
    close() {
      closed = true;
      if (timer !== undefined) window.clearTimeout(timer);
      ws?.close();
    },
  };
}
