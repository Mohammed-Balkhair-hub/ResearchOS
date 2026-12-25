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
export type Tier = 'lite' | 'reader' | 'workhorse' | 'chat' | 'gaps' | 'reasoning';
export type Stance = 'supporting' | 'contrasting' | 'extending' | 'mentioning';
export type PaperRole = 'seed' | 'neighbor' | 'manual';
export type PdfStatus = 'none' | 'parsed' | 'failed' | 'unavailable';
/** 'gaps' is the frontier scan (sub-problems and their open aspects); 'recheck' runs only its checks again;
 *  'explain' only writes the gaps' titles, plain summaries and the field brief; 'ideas' proposes ideas for a gap and searches for each. */
export type JobKind = 'build' | 'update' | 'extract' | 'audit' | 'gaps' | 'recheck' | 'explain' | 'ideas' | 'merge' | 'critique' | 'study_plan' | 'study_notes' | 'study_watch';
export type JobStatus = 'running' | 'done' | 'error' | 'cancelled';

export interface TierModels {
  /** Many small calls: triage, labels, stance checks. */
  lite: string;
  /** Reads every full PDF into the matrix. The highest-volume tier, so the default is a cheap model. */
  reader: string;
  /** Curating reading plans, drafting notes, plain summaries and the field brief. */
  workhorse: string;
  /** The chat and the study tutor: one call per message. */
  chat: string;
  /** Judging what is solved and open, and checking gaps, ideas and new papers against the literature. */
  gaps: string;
  /** Splitting the field into sub-problems, proposing ideas, the stress-test review. */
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
  /** A key made at zotero.org. Masked on read, like the others. */
  zotero_api_key: string;
  /** The Zotero account the key belongs to, known once the key has been checked. */
  zotero_username: string;
  pdf_parser: 'pymupdf4llm' | 'marker';
  /** Bind to 0.0.0.0 so an iPad on the same network (or Tailscale) can connect. Needs a restart to apply. */
  lan_enabled: boolean;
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
  /** A Zotero key has been checked and its account is known. */
  zotero_connected: boolean;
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

/** One idea a paper must be about to belong to the direction, with the terms the literature uses for it. */
export interface ScopePart {
  name: string;
  terms: string[];
  /** Words taken from the papers found. They widened the search; they do not decide what belongs. */
  learned?: string[];
  required: boolean;
  /** True when the model's reading had dropped this word and the app put it back. */
  restored?: boolean;
}

/** How the direction was read before it was searched. Empty for maps made without a model, or before this existed. */
export interface Scope {
  reading?: string;
  parts?: ScopePart[];
  out_of_scope?: string[];
  ambiguity?: string;
  field_words?: string[];
  restored?: string[];
}

/** What the search then covered. */
export interface SearchCheck {
  /** Papers that name every required part in their title or abstract (OpenAlex). Null when it could not be counted. */
  matching?: number | null;
  found?: number;
  judged?: number;
  on_topic?: number;
  adjacent?: number;
  in_map?: number;
  left_out?: number;
  widened?: boolean;
  rounds?: { found: number; judged: number; on_topic: number; new_terms: string[] }[];
  /** For each part, the share of the on-topic papers that use one of its terms. */
  parts?: { name: string; required: boolean; share: number }[];
  warnings?: string[];
  at?: string;
}

export interface WorkspaceConfig {
  max_seeds: number;
  max_nodes: number;
  year_from: number | null;
  custom_columns: CustomColumn[];
  scope?: Scope;
  search_check?: SearchCheck;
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
  /** 'study_update': a newly published paper belongs in one of your studies. */
  kind: 'critique' | 'study_update' | 'high_impact' | 'retraction' | 'cluster_shift';
  title: string;
  detail: string;
  paper_id: string | null;
  study_id: string | null;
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

/** What merging some workspaces would give, before it is done. */
export interface MergePreview {
  sources: { id: string; name: string; papers: number }[];
  /** Papers in the merged workspace, and how many of the sources' papers were in more than one of them. */
  papers: number;
  duplicates: number;
  suggested_name: string;
  suggested_query: string;
  /** What stays behind in the sources. */
  not_carried: { scans: number; studies: number; ideas: number };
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
    studies: number;
  };
  /** Result of the most recent build/update. Null before the first run. */
  delta: DeltaReport | null;
  /** Studies whose daily gap check is due. The app starts one 'study_watch' job for them. */
  studies_due: number;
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
  /** 'manual': the row was created by hand, with no extraction behind it. */
  source: 'fulltext' | 'abstract' | 'manual';
  /** True once you have edited any cell; re-extraction never overwrites edited rows. */
  edited: boolean;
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

export type MaturityStage = 'emerging' | 'growing' | 'maturing' | 'saturated';

/** limitation: a paper says it about its own method · future_work: authors leave it for later ·
 *  assumption: something every paper assumes or never measures · tradeoff: branches that each fix one
 *  failure and are not reconciled · unexplored: a setting nobody attempts. */
export type OpenBasis = 'limitation' | 'future_work' | 'assumption' | 'tradeoff' | 'unexplored';

/** The result of searching for work that already solves an open point. */
export interface PointCheck {
  /** open: nothing found does it · narrowed: part was done, the point now covers the rest · unchecked: the search could not be run. */
  status: 'open' | 'narrowed' | 'unchecked';
  /** Candidate papers the check read. */
  screened: number;
  note: string;
  /** Existing work that comes closest. */
  closest: PriorWork[];
  queries?: string[];
  /** The check read too few papers, or no search result came back, to say much. */
  thin?: boolean;
}

/** How open a gap still is, read off its check. wide_open: the check found nothing that does even part of it ·
 *  close_work: still open, but papers do part of it · partly_solved: the check narrowed it to what is left ·
 *  unverified: the check read too little to say, or never ran. */
export type GapLevel = 'wide_open' | 'close_work' | 'partly_solved' | 'unverified';

export interface SubproblemPoint {
  /** The gap, stated precisely. This is the wording a study is started on. */
  point: string;
  /** Other sub-problems the same gap was read off in. It is listed once, here. */
  also_under?: string[];
  /** True when the only paper stating it is one part short of the topic: a lead from a neighbouring line of work. */
  outside?: boolean;
  /** Present on open points. */
  level?: GapLevel;
  /** A few words naming what is missing, and one or two plain sentences for a reader new to the field.
   *  Absent until the scan's last step (or the 'explain' job) has written them. */
  title?: string;
  plain?: string;
  /** The paper the point rests on; null when it rests on the whole set. */
  paper: PriorWork | null;
  // The fields below are absent on scans made before gaps were grounded and checked (0.2.1 and earlier).
  basis?: OpenBasis;
  /** The paper's own words, kept only when they were found in its text. */
  quote?: string;
  /** Where the point was read: the paper's full text, only its abstract, or the set of papers as a whole. */
  grounded?: 'fulltext' | 'abstract' | 'set';
  check?: PointCheck;
  /** Who states the point, counting only papers whose quoted words were found in their own text.
   *  corroborated: two or more papers · single: one paper · inferred: none, it is what the analysis did not find. */
  support?: 'corroborated' | 'single' | 'inferred';
  /** Scans from 0.2.1: field-level or specific to one method. Superseded by `support`. */
  scope?: 'field' | 'specific';
  /** Other papers that state the same problem, each with its own words. */
  also_in?: (PriorWork & { quote?: string })[];
  /** Set when this gap was merged from several points that stated the same bottleneck: their wordings, */
  merged_from?: string[];
  /** the labels of the other points, */
  also_basis?: OpenBasis[];
  /** and further quotes from the main paper. */
  more_quotes?: string[];
  /** A paper the model named whose text does not contain the words it quoted. */
  unverified_source?: PriorWork | null;
  /** The solved aspect closest to this point, and what the point needs that it does not deliver. */
  near_solved?: { point: string; paper: PriorWork | null; differs: string } | null;
  /** The wording before the check narrowed it. */
  original?: string;
}

/** A point that looked open until the check found the paper that already does it. */
export interface RuledOutPoint {
  point: string;
  paper: PriorWork | null;
  basis?: OpenBasis;
  solved_by: PriorWork;
  note: string;
}

/** One technical sub-problem of the field, measured from its own literature. */
export interface Subproblem {
  id: string;
  name: string;
  /** Papers found that are about this sub-problem and every part of the topic. Absent when the direction was not read into parts. */
  inside?: number;
  /** True when that number is too small to read gaps from with any confidence. */
  thin?: boolean;
  /** Gaps read off here as well, and kept once under another sub-problem. */
  listed_elsewhere?: { point: string; under: string }[];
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
  /** One plain sentence on what the sub-problem is after; written with the gaps' plain summaries. */
  about?: string;
  summary: string;
  solved: SubproblemPoint[];
  /** Open points that survived the check. */
  open: SubproblemPoint[];
  ruled_out?: RuledOutPoint[];
  /** Why checks in this scan came back weak: which paper index refused or stopped answering. Empty when none did. */
  search_trouble?: ('openalex_budget' | 'openalex_down' | 'arxiv_down')[];
  /** When the checks were last run again on their own. */
  rechecked_at?: string;
  /** How many papers the assessment saw, and for how many it had the full text. */
  evidence?: { papers: number; fulltext: number };
  key_papers: PriorWork[];
}

/** The field in one minute, written from the scan for a reader who is new to it. */
export interface FieldBrief {
  goal: string;
  approaches: string[];
  settled: string;
  active: string;
  /** Terms that appear in the gaps, each with a plain meaning. */
  terms: { term: string; meaning: string }[];
  written_at: string;
}

export interface FrontierData {
  subproblems: Subproblem[];
  updated_at: string | null;
  /** Null until the scan's last step (or the 'explain' job) has written it. */
  brief: FieldBrief | null;
}

// ───────────────────────────── Ideas on demand ─────────────────────────────

/** How an idea attacks its gap: make it disappear by posing the problem differently, drop a shared belief, carry a
 *  mechanism over, collapse a trade-off, or replace a heuristic by something derived. The last five are from ideas
 *  proposed before 0.2.3. */
export type IdeaRoute = 'dissolve' | 'invert' | 'port' | 'collapse' | 'derive' | 'transfer' | 'drop_assumption' | 'reconcile' | 'measure' | 'other';

/** What the researcher can run: ordinary compute, or only what a laptop can show (a derivation, a closed form, a small check). */
export type IdeaResources = 'full' | 'light';

/** Something an idea was made of. */
export interface IdeaSpark {
  tag: string;
  /** outside: another discipline · belief: an assumption of the field that the idea drops · tension: one paper criticising another · map: another community of this field ·
   *  solved: solved in another sub-problem · angle: a research move · results: results on the same data · paper: a key paper. */
  kind: 'outside' | 'belief' | 'tension' | 'map' | 'solved' | 'angle' | 'results' | 'notes' | 'paper';
  label: string;
  title: string | null;
  year: number | null;
  url: string;
  paper_id: string | null;
}

/** What one tough reviewer said of an idea, read next to the other candidates. */
export interface IdeaReview {
  /** False when the review could not be made: the idea is shown unreviewed. */
  reviewed: boolean;
  objection: string;
  /** What the objection is about. Only an unsound or untestable mechanism is revised; a novelty objection is kept. */
  kind?: 'soundness' | 'testability' | 'novelty' | 'significance' | '';
  /** The idea is an existing system with something added to it, not a mechanism of its own. */
  patch?: boolean;
  /** 1..5: 5 is one clear mechanism. */
  simplicity?: number | null;
  severity: 'fatal' | 'serious' | 'minor' | '';
  /** A much simpler method the reviewer thinks would do as well. */
  trivial_baseline: string;
  /** 1..5 */
  novelty: number | null;
  soundness: number | null;
  significance: number | null;
  /** The mechanism was changed once to answer the objection, and `change` says how. */
  revised: boolean;
  change: string;
  /** A serious objection that no revision answered. */
  standing: boolean;
}

/** The result of searching for work that already does a proposed idea. */
export interface IdeaCheck {
  /** novel: nothing found does it · partly_done: papers do part of it · unchecked: the search could not be judged. */
  verdict: 'novel' | 'partly_done' | 'unchecked';
  screened: number;
  note: string;
  /** partly_done: what the idea still adds over the closest paper. */
  difference: string;
  closest: PriorWork[];
  /** The search read too few papers to say much. */
  thin: boolean;
  queries: string[];
}

export interface Idea {
  id: string;
  title: string;
  /** What the idea holds to be wrong or unnecessary in the current line of work, and what it does instead. */
  insight?: string;
  pitch: string;
  route: IdeaRoute;
  borrowed_from?: string;
  /** For a borrowed mechanism: what each element of the source becomes here, and where the analogy breaks. */
  correspondence?: string;
  /** For a formal idea: the exact statement to prove or the quantity derived. */
  claim?: string;
  sparks?: IdeaSpark[];
  review?: IdeaReview | null;
  /** The gap it attacks, in the scan's precise wording, and that gap's short title. */
  gap: string;
  gap_title: string;
  mechanism: string;
  why_it_could_work: string;
  why_not_done: string;
  experiment: string;
  risk: string;
  kill: string;
  check: IdeaCheck;
  /** Set once the idea has been stress-tested. */
  critique: { id: string; verdict: IdeaCritique['verdict']; summary: string } | null;
}

/** One request for ideas: what it was made for, what survived the search and what did not. */
export interface IdeaBatch {
  id: string;
  origin: {
    kind: 'gap' | 'subproblem' | 'study';
    subproblem_id: string | null;
    subproblem_name: string;
    study_id: string | null;
    study_title: string;
    gaps: { point: string; title: string }[];
    resources?: IdeaResources;
  };
  ideas: Idea[];
  /** Candidates that were not kept, each with the reason: a paper already does it, the reviewer rejected it, or it only evaluates. */
  dropped: { title: string; pitch: string; reason?: 'done' | 'review' | 'evaluation'; done_by: PriorWork | null; note: string }[];
  /** Titles of candidates that passed but ranked below the ones shown. */
  outranked?: string[];
  /** How the gap was read before anything was proposed: its cause, what it is an instance of, the beliefs behind it,
   *  and the same problem in other disciplines. */
  analysis?: {
    root_cause: string;
    general_problem: string;
    abstract_problem: string;
    dissolve: string;
    beliefs: { belief: string; if_false: string }[];
    analogues: { field: string; problem: string; mechanism: string; why_same: string; paper: { title: string; year: number | null; url: string } | null }[];
  } | Record<string, never>;
  candidates: number;
  search_trouble?: string[];
  created_at: string;
}

/** The whole scan as one Markdown brief for another assistant. */
export interface FrontierBrief {
  markdown: string;
  approx_tokens: number;
  subproblems: number;
  gaps: number;
}

// ───────────────────────────── Studies ─────────────────────────────
//
// A study is a workspace for mastering one gap: an adaptive reading plan, a matrix of those
// papers, notes per paper plus a synthesis, a tutor chat grounded in the papers, and exports.

/** foundations: what the niche builds on · core: the main methods and the state of the art ·
 *  frontier: what the last ~18 months changed · evaluation: benchmarks, surveys, critiques ·
 *  context: adjacent work worth a skim. */
export type ReadingStage = 'foundations' | 'core' | 'frontier' | 'evaluation' | 'context';
export type ReadingDepth = 'deep' | 'read' | 'skim';
export type ReadingStatus = 'todo' | 'reading' | 'done';

export interface StudyPaper {
  paper_id: string;
  title: string;
  authors_short: string;
  year: number | null;
  venue: string;
  citation_count: number;
  url: string;
  /** Order in the plan (reading order within a stage). */
  position: number;
  stage: ReadingStage;
  depth: ReadingDepth;
  /** Why this paper is on the plan. */
  why: string;
  /** What to pay attention to while reading it. */
  look_for: string;
  /** Whether you have read it, and your Markdown notes on it. Both belong to the paper, not to this plan: they are
   *  the same in every study, in any workspace, that has it. */
  status: ReadingStatus;
  note: string;
  /** The other studies on whose plan this paper also is. */
  also_in: { study_id: string; title: string; workspace_id: string; workspace_name: string }[];
  pdf_status: PdfStatus;
  has_matrix: boolean;
  /** 'plan': chosen by the planner. 'user': added by hand. */
  added_by: 'plan' | 'user';
}

/** What a newly found paper means for the gap a study is about. */
export type WatchRelation = 'solves' | 'narrows' | 'relevant';
/** corroborated: at least two papers state it in their own words · single: one paper · inferred: no paper states it. */
export type GapSupport = 'corroborated' | 'single' | 'inferred';
/** Set only by the reader; the checks only propose. */
export type GapStatus = 'open' | 'narrowed' | 'addressed';

export interface WatchSummary {
  /** Check this gap once a day while the app is open. */
  enabled: boolean;
  /** The last check that reached a paper index. */
  last_checked: string | null;
  due: boolean;
  status: GapStatus;
  /** What the unreviewed findings would make of the gap, if the reader agrees. */
  suggested: 'narrowed' | 'addressed' | null;
  /** Findings the reader has not ruled on yet. */
  new_count: number;
}

export interface WatchItem {
  id: string;
  /** Null when the library does not hold the paper (a finding carried over from the scan by title). */
  paper_id: string | null;
  title: string;
  year: number | null;
  authors_short: string;
  venue: string;
  url: string;
  pub_date: string;
  relation: WatchRelation;
  /** One sentence: what the paper does with respect to the gap. */
  note: string;
  /** 'watch': the study's own check · 'update': Check for New Papers · 'scan': a re-check of the frontier scan. */
  source: 'watch' | 'update' | 'scan';
  state: 'new' | 'added' | 'accepted' | 'dismissed';
  found_at: string;
  in_map: boolean;
  on_plan: boolean;
}

/** What the gap rests on, from the frontier scan it was picked from. */
export interface WatchEvidence {
  support: GapSupport | null;
  basis: OpenBasis | null;
  quote: string;
  paper: PriorWork | null;
  also_in: (PriorWork & { quote?: string })[];
  near_solved: { point: string; paper: PriorWork | null; differs: string } | null;
  check: { status: string | null; screened: number; thin: boolean; note: string } | null;
  /** Set when a re-check of the scan reworded the gap after the study began. */
  narrowed_to: string;
}

export interface StudyWatch extends WatchSummary {
  last_attempt: string | null;
  last_result: {
    at: string;
    /** False when no paper index answered. */
    ok: boolean;
    /** Papers published on or after this date were looked at. */
    since: string;
    screened: number;
    /** New papers this check did not get to; the next one reads them. */
    left?: number;
    found: number;
    trouble: string[];
    summary: string;
  } | null;
  /** Why the reader marked the gap narrowed or addressed. */
  status_reason: { paper: PriorWork | null; note: string; at: string } | null;
  items: WatchItem[];
  evidence: WatchEvidence | null;
}

/** What a study covers: one gap, a whole sub-problem, or the whole field. */
export type StudyLevel = 'gap' | 'subproblem' | 'field';

export interface StudySummary {
  id: string;
  title: string;
  level: StudyLevel;
  /** What this study is about, as one statement: the gap, the sub-problem's open problems, or the field. */
  gap: string;
  subproblem_name: string;
  paper_count: number;
  done_count: number;
  /** False until the reading plan has been generated. */
  planned: boolean;
  created_at: string;
  updated_at: string;
  watch: WatchSummary;
}

export interface Study extends StudySummary {
  watch: StudyWatch;
  /** The sub-problem's measured state when the study was created; null for a free-text study. */
  subproblem: Subproblem | null;
  papers: StudyPaper[];
  /** The planner's account of why the plan has this size and what it covers. */
  plan_rationale: string;
  /** What was deliberately left out, and why. */
  not_covered: string;
  /** Search queries the planner ran. */
  queries: string[];
  /** How many candidate papers were screened to produce the plan. */
  candidates_considered: number;
  /** Your synthesis notes for the whole study (Markdown). */
  overview_note: string;
}

/** A Markdown document ready to paste into another assistant. */
export interface ContextPack {
  markdown: string;
  approx_tokens: number;
  papers: number;
}

// ───────────────────────────── Pairing (iPad and other devices) ─────────────────────────────

export interface PairedDevice {
  id: string;
  name: string;
  created_at: string;
  last_seen: string | null;
}

/** Only readable from the computer running ResearchOS. */
export interface PairingInfo {
  /** One-time code, e.g. "K7M4-PQ2X". Used once, then replaced. */
  code: string;
  expires_at: string;
  /** Addresses a device on the same network can open, best first. Empty until LAN access is active. */
  urls: string[];
  /** SVG markup of a QR code that opens the first address with the code filled in; '' when there is no address. */
  qr_svg: string;
  devices: PairedDevice[];
}

export interface CritiqueWeakness {
  issue: string;
  severity: 'high' | 'medium' | 'low';
  mitigation: string;
}

export interface IdeaCritique {
  id: string;
  idea: string;
  /** Set when the idea was one proposed for a gap. */
  title?: string;
  /** The reviewer was told what the frontier scan established next to the idea. */
  used_scan?: boolean;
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
  /** The frontier (sub-problems) changed. */
  | { type: 'gaps_updated' }
  /** A study's plan, papers or notes changed. */
  | { type: 'study_updated'; id: string }
  | { type: 'critique_done'; id: string }
  /** A request for ideas finished; `id` is the new batch. */
  | { type: 'ideas_done'; id: string }
  /** A stored idea changed (it was stress-tested). */
  | { type: 'ideas_updated' }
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
  /** study_plan / study_notes: the study to work on. study_watch: the study to check; omit to check every study that is due.
   *  ideas: propose for this study's gap, using its notes. */
  study_id?: string;
  /** ideas: the sub-problem, and optionally one of its gaps in the scan's wording (omit for its strongest gaps). */
  subproblem_id?: string;
  gap?: string;
  /** ideas: 'light' asks only for ideas whose first evidence a laptop can produce. */
  resources?: IdeaResources;
  /** critique: stress-test a stored idea instead of typed text. */
  batch_id?: string;
  idea_id?: string;
}

// ───────────────────────────── Reading room ─────────────────────────────

/** One of the three reading passes. The colour is fixed: it means the same pass on every paper. */
export interface ReaderPass {
  step: 1 | 2 | 3;
  name: string;
  color: string;
  minutes: string;
  goal: string;
  kinds: string[];
}

export type AnnotationKind = 'highlight' | 'ink' | 'note';

/** A mark on a page. Positions are fractions of the page (0 to 1 from the top left); pages count from 1. */
export interface Annotation {
  id: string;
  page: number;
  kind: AnnotationKind;
  /** 'guide' marks were placed by the three-pass guide; 'user' marks are the reader's own, made here; 'zotero' marks
   *  are the reader's own, made in Zotero, and are changed there. */
  source: 'user' | 'guide' | 'zotero';
  /** The pass a guide mark belongs to; 0 for the reader's own. */
  step: number;
  label: string;
  color: string;
  data: { rects?: number[][]; pts?: number[]; w?: number; tool?: 'pen' | 'marker'; x?: number; y?: number };
  quote: string;
  note: string;
}

export interface ReadingGuide {
  created_at: string;
  model: string;
  five: { category: string; context: string; contributions: string[]; correctness: string; clarity: string };
  checks: Record<string, string[]>;
  counts: Record<string, number>;
  asked: number;
  placed: number;
  truncated: boolean;
  focus: { study_id: string; title: string } | null;
}

export interface ReadingRecord {
  status: ReadingStatus;
  note: string;
  /** The last pass the reader finished, 0 to 3. */
  step: number;
}

export interface ReaderView {
  paper: { id: string; title: string; authors_short: string; year: number | null; venue: string; url: string; pdf_status: string; can_fetch: boolean };
  has_pdf: boolean;
  /** False for a scan: it can be read and drawn on, but not highlighted by text or marked by the guide. */
  has_text: boolean;
  pages: { w: number; h: number }[];
  reading: ReadingRecord;
  annotations: Annotation[];
  guide: ReadingGuide | null;
  guide_state: { running: boolean; error: string | null };
  passes: ReaderPass[];
  kind_labels: Record<string, string>;
  user_colors: string[];
  ink_colors: string[];
  study: { id: string; title: string; gap: string; why: string; look_for: string } | null;
}

/** [x0, y0, x1, y1, text, line] with positions as fractions of the page. */
export type PageWord = [number, number, number, number, string, number];

export interface ReaderQuestion {
  message: string;
  page: number;
  quote: string;
  study_id: string | null;
}

// ───────────────────────────── Zotero ─────────────────────────────

export interface ZoteroAccount {
  user_id: string;
  username: string;
  library: boolean;
  write: boolean;
  files: boolean;
  notes: boolean;
}

/** What the last sync of a study did. */
export interface ZoteroReport {
  created: number;
  matched: number;
  updated: number;
  notes: number;
  pdfs: number;
  pdfs_unchanged: number;
  annotations: number;
  storage_full: boolean;
  problems: string[];
  collection: string;
  synced_at: string;
  with_pdfs: boolean;
  papers: number;
}

export interface ZoteroStatus {
  connected: boolean;
  has_key: boolean;
  username: string;
  collection_url: string | null;
  last: ZoteroReport | null;
  /** PDFs a sync would send for the first time, and their size. */
  pdf_count: number;
  pdf_bytes: number;
  running: boolean;
  progress: { stage: string; done: number; total: number } | null;
  error: string | null;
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
  /** Exchange the one-time code shown on the computer (Settings → iPad access) for this device's own token. */
  pair: async (code: string, deviceName: string): Promise<void> => {
    const { token } = await post<{ token: string }>('/auth/pair', { code, device_name: deviceName });
    setToken(token);
  },
  /** Pairing code, QR and paired devices. Loopback only: a paired device cannot read or change this. */
  getPairing: () => get<PairingInfo>('/pairing'),
  /** Replace the current one-time code. */
  refreshPairingCode: () => post<PairingInfo>('/pairing/refresh'),
  /** Sign a device out for good. */
  revokeDevice: (deviceId: string) => del<PairingInfo>(`/pairing/devices/${deviceId}`),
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
  mergePreview: (ids: string[]) => get<MergePreview>(`/workspaces/merge/preview?ids=${ids.map(encodeURIComponent).join(',')}`),
  /** Makes a new workspace from the sources (which stay) and starts the job that links and clusters it. */
  mergeWorkspaces: (body: { source_ids: string[]; name: string; query: string }) => post<Workspace>('/workspaces/merge', body),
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
  /**
   * Edit a row by hand (creates it if the paper has none). Text fields take strings, the list
   * fields (datasets, metrics, baselines) take string arrays, `custom` merges by column key.
   */
  updateMatrixRow: (
    id: string,
    paperId: string,
    body: Partial<Pick<MatrixRow, 'problem' | 'method' | 'key_contribution' | 'datasets' | 'metrics' | 'baselines' | 'results' | 'limitations' | 'future_work' | 'code_url'>> & { custom?: Record<string, string> },
  ) => patch<MatrixRow>(`/workspaces/${id}/matrix/${paperId}`, body),

  // Chat
  /** Each study has its own conversation; omit studyId for the workspace-wide one. */
  getChat: (id: string, studyId?: string) => get<ChatMessage[]>(`/workspaces/${id}/chat${studyId ? `?study_id=${studyId}` : ''}`),
  clearChat: (id: string, studyId?: string) => del<void>(`/workspaces/${id}/chat${studyId ? `?study_id=${studyId}` : ''}`),

  // Frontier
  /** Sub-problems of the field with maturity estimates and open aspects, from the last frontier scan. */
  getFrontier: (id: string) => get<FrontierData>(`/workspaces/${id}/frontier`),
  listIdeas: (id: string) => get<IdeaBatch[]>(`/workspaces/${id}/ideas`),
  /** Removes one idea, or the whole batch when no idea is named. */
  deleteIdeas: (id: string, batchId: string, ideaId?: string) =>
    del<void>(`/workspaces/${id}/ideas/${batchId}${ideaId ? `?idea=${encodeURIComponent(ideaId)}` : ''}`),
  /** 'compact' keeps the gaps, their levels and who states them; 'full' adds the papers' own words, the closest work and key papers. */
  getFrontierBrief: (id: string, detail: 'compact' | 'full' = 'full') => get<FrontierBrief>(`/workspaces/${id}/frontier/brief?detail=${detail}`),

  // Studies
  listStudies: (id: string) => get<StudySummary[]>(`/workspaces/${id}/studies`),
  /**
   * Start a study. From the frontier: pass the sub-problem and, to focus on one open aspect, its
   * text as `focus`. Free-form: pass only `focus`. Then start a 'study_plan' job for it.
   */
  createStudy: (id: string, body: { subproblem_id?: string; focus?: string; title?: string; level?: 'field' }) =>
    post<Study>(`/workspaces/${id}/studies`, body),
  getStudy: (id: string, studyId: string) => get<Study>(`/workspaces/${id}/studies/${studyId}`),
  updateStudy: (id: string, studyId: string, body: { title?: string; overview_note?: string }) =>
    patch<Study>(`/workspaces/${id}/studies/${studyId}`, body),
  deleteStudy: (id: string, studyId: string) => del<void>(`/workspaces/${id}/studies/${studyId}`),
  /** Turn the daily gap check on or off, or put a gap marked narrowed/addressed back to open. */
  updateStudyWatch: (id: string, studyId: string, body: { enabled?: boolean; reopen?: boolean }) =>
    patch<Study>(`/workspaces/${id}/studies/${studyId}/watch`, body),
  /** The reader's decision on one finding. 'accept' means it changes the gap (to `status`, or to what the finding claimed). */
  actOnWatchItem: (
    id: string,
    studyId: string,
    itemId: string,
    body: { action: 'add' | 'dismiss' | 'restore' | 'accept'; status?: 'narrowed' | 'addressed' },
  ) => post<Study>(`/workspaces/${id}/studies/${studyId}/watch/items/${itemId}`, body),
  updateStudyPaper: (
    id: string,
    studyId: string,
    paperId: string,
    body: { status?: ReadingStatus; note?: string; stage?: ReadingStage; depth?: ReadingDepth },
  ) => patch<StudyPaper>(`/workspaces/${id}/studies/${studyId}/papers/${paperId}`, body),
  /** Add a paper to the plan by DOI, arXiv ID/URL, exact title, or the ID of a paper already in the workspace. */
  addStudyPaper: (id: string, studyId: string, identifier: string) =>
    post<Study>(`/workspaces/${id}/studies/${studyId}/papers`, { identifier }),
  removeStudyPaper: (id: string, studyId: string, paperId: string) =>
    del<Study>(`/workspaces/${id}/studies/${studyId}/papers/${paperId}`),
  /**
   * Everything known about the gap as one Markdown brief for another assistant: the gap, the
   * sub-problem's state, the reading list, per-paper facts and your notes.
   * 'compact' keeps it short (titles, roles, key facts); 'full' includes abstracts and all notes.
   */
  getStudyContext: (id: string, studyId: string, detail: 'compact' | 'full' = 'full') =>
    get<ContextPack>(`/workspaces/${id}/studies/${studyId}/context?detail=${detail}`),
  /** File download: 'notebook' (the organised study notes as Markdown) or 'bibtex'. */
  studyExportUrl: (id: string, studyId: string, format: 'notebook' | 'bibtex'): string => {
    const token = getToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : '';
    return `${getServerUrl()}/api/workspaces/${id}/studies/${studyId}/export/${format}${q}`;
  },
  // Reading room
  getReader: (id: string, paperId: string, studyId?: string | null) =>
    get<ReaderView>(`/workspaces/${id}/papers/${paperId}/reader${studyId ? `?study_id=${studyId}` : ''}`),
  /** The PDF itself. Fetched with the auth header, so it also works from a paired device. */
  getPdf: async (id: string, paperId: string, signal?: AbortSignal): Promise<ArrayBuffer> => {
    let res: Response;
    try {
      res = await fetch(`${getServerUrl()}/api/workspaces/${id}/papers/${paperId}/pdf`, { headers: headers(false), signal });
    } catch (err) {
      if ((err as Error).name === 'AbortError') throw err;
      throw new ApiError(0, 'Cannot reach the ResearchOS server.');
    }
    if (!res.ok) throw await parseError(res);
    return res.arrayBuffer();
  },
  fetchPdf: (id: string, paperId: string, studyId?: string | null) =>
    post<ReaderView>(`/workspaces/${id}/papers/${paperId}/pdf/fetch${studyId ? `?study_id=${studyId}` : ''}`),
  getPageWords: (id: string, paperId: string, page: number) => get<PageWord[]>(`/workspaces/${id}/papers/${paperId}/reader/words?page=${page}`),
  addAnnotations: (id: string, paperId: string, items: Annotation[]) =>
    post<Annotation[]>(`/workspaces/${id}/papers/${paperId}/reader/annotations`, { items }),
  patchAnnotation: (id: string, paperId: string, annotationId: string, changes: { color?: string; note?: string }) =>
    patch<Annotation>(`/workspaces/${id}/papers/${paperId}/reader/annotations/${annotationId}`, changes),
  deleteAnnotations: (id: string, paperId: string, ids: string[]) =>
    post<void>(`/workspaces/${id}/papers/${paperId}/reader/annotations/delete`, { ids }),
  startGuide: (id: string, paperId: string, studyId?: string | null) =>
    post<ReaderView['guide_state']>(`/workspaces/${id}/papers/${paperId}/reader/guide`, { study_id: studyId ?? null }),
  removeGuide: (id: string, paperId: string, studyId?: string | null) =>
    del<ReaderView>(`/workspaces/${id}/papers/${paperId}/reader/guide${studyId ? `?study_id=${studyId}` : ''}`),
  patchReading: (id: string, paperId: string, changes: Partial<ReadingRecord>) =>
    patch<ReadingRecord>(`/workspaces/${id}/papers/${paperId}/reader/progress`, changes),
  /** The reader's own highlights and notes as Markdown. */
  getReaderMarks: (id: string, paperId: string) => get<{ markdown: string }>(`/workspaces/${id}/papers/${paperId}/reader/marks`),
  annotatedPdfUrl: (id: string, paperId: string): string => {
    const token = getToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : '';
    return `${getServerUrl()}/api/workspaces/${id}/papers/${paperId}/reader/export${q}`;
  },
  getReaderChat: (id: string, paperId: string) => get<ChatMessage[]>(`/workspaces/${id}/papers/${paperId}/reader/chat`),
  clearReaderChat: (id: string, paperId: string) => del<void>(`/workspaces/${id}/papers/${paperId}/reader/chat`),

  // Zotero
  /** Asks Zotero whose key is saved in Settings and what it may do. */
  checkZotero: () => post<ZoteroAccount>('/zotero/check'),
  getStudyZotero: (id: string, studyId: string) => get<ZoteroStatus>(`/workspaces/${id}/studies/${studyId}/zotero`),
  syncStudyZotero: (id: string, studyId: string, withPdfs: boolean) =>
    post<ZoteroStatus>(`/workspaces/${id}/studies/${studyId}/zotero`, { with_pdfs: withPdfs }),
  /** Brings one paper's Zotero annotations up to date. */
  pullZotero: (id: string, paperId: string) => post<{ linked: boolean; annotations: Annotation[] }>(`/workspaces/${id}/papers/${paperId}/zotero/pull`),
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
async function* readEvents(res: Response): AsyncGenerator<ChatStreamEvent> {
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

export async function* streamChat(
  workspaceId: string,
  message: string,
  scope: ChatScope,
  signal?: AbortSignal,
  /** Chat inside a study: grounded in its papers, with a tutor's manner, kept in the study's own thread. */
  studyId?: string,
): AsyncGenerator<ChatStreamEvent> {
  const res = await fetch(`${getServerUrl()}/api/workspaces/${workspaceId}/chat`, {
    method: 'POST',
    headers: headers(true),
    body: JSON.stringify({ message, scope, study_id: studyId ?? null }),
    signal,
  });
  yield* readEvents(res);
}

/** A question to the tutor beside an open paper: it knows the page in view and the passage pointed at. */
export async function* streamReaderChat(workspaceId: string, paperId: string, question: ReaderQuestion, signal?: AbortSignal): AsyncGenerator<ChatStreamEvent> {
  const res = await fetch(`${getServerUrl()}/api/workspaces/${workspaceId}/papers/${paperId}/reader/chat`, {
    method: 'POST',
    headers: headers(true),
    body: JSON.stringify(question),
    signal,
  });
  yield* readEvents(res);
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
