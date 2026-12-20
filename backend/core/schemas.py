"""Pydantic v2 schemas.

Three groups:
  1. PaperRecord — the normalised paper every source (OpenAlex, Semantic Scholar, arXiv) maps into.
  2. API models  — mirror frontend/src/api/client.ts one to one.
  3. LLM schemas — what each model call must return. Kept flat and permissive (defaults
     everywhere, small enums) so every provider can satisfy them; validation failures are fed
     back to the model for one corrective retry (see llm_client.structured).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Stance = Literal["supporting", "contrasting", "extending", "mentioning"]
JobKind = Literal["build", "update", "extract", "audit", "gaps", "critique"]


# ───────────────────────────── Paper record ─────────────────────────────

_ARXIV_RE = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?", re.I)
_OLD_ARXIV_RE = re.compile(r"([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)


def clean_doi(value: str | None) -> str:
    if not value:
        return ""
    doi = value.strip().lower()
    doi = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", doi)
    doi = re.sub(r"^doi:\s*", "", doi)
    return doi if doi.startswith("10.") else ""


def clean_arxiv_id(value: str | None) -> str:
    """Accepts bare IDs, arXiv URLs and arXiv DOIs; returns the version-less ID."""
    if not value:
        return ""
    text = value.strip()
    text = re.sub(r"^(https?://)?(www\.)?arxiv\.org/(abs|pdf)/", "", text, flags=re.I)
    text = re.sub(r"^10\.48550/arxiv\.", "", text, flags=re.I)
    text = re.sub(r"^arxiv:\s*", "", text, flags=re.I)
    text = re.sub(r"\.pdf$", "", text, flags=re.I)
    m = _ARXIV_RE.fullmatch(text) or _OLD_ARXIV_RE.fullmatch(text)
    return m.group(1) if m else ""


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


class PaperRecord(BaseModel):
    title: str
    abstract: str = ""
    tldr: str = ""
    year: int | None = None
    pub_date: str = ""  # ISO date when known
    venue: str = ""
    authors: list[str] = Field(default_factory=list)
    doi: str = ""
    arxiv_id: str = ""
    openalex_id: str = ""  # "W123…"
    s2_id: str = ""
    url: str = ""
    pdf_url: str = ""
    citation_count: int = 0
    counts_by_year: dict[int, int] = Field(default_factory=dict)
    fields: list[str] = Field(default_factory=list)
    is_retracted: bool = False
    refs: list[str] = Field(default_factory=list)  # OpenAlex IDs this paper cites
    source: str = ""  # which API produced the record

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, v: object) -> str:
        return re.sub(r"\s+", " ", str(v or "")).strip()

    def aliases(self) -> list[str]:
        """Every identifier that should resolve to this paper, strongest first."""
        out: list[str] = []
        if self.doi:
            out.append(f"doi:{self.doi}")
            if self.doi.startswith("10.48550/arxiv.") and not self.arxiv_id:
                out.append(f"arxiv:{self.doi.removeprefix('10.48550/arxiv.')}")
        if self.arxiv_id:
            out.append(f"arxiv:{self.arxiv_id}")
            out.append(f"doi:10.48550/arxiv.{self.arxiv_id}")
        if self.openalex_id:
            out.append(f"oa:{self.openalex_id}")
        if self.s2_id:
            out.append(f"s2:{self.s2_id}")
        norm = normalize_title(self.title)
        # Short titles ("Introduction", "Editorial") collide across papers; only long ones identify.
        if len(norm) >= 25:
            out.append(f"t:{norm}")
        return list(dict.fromkeys(out))

    def velocity(self, today: date | None = None) -> float:
        """Citations per year over roughly the last two years, so young papers are not penalised."""
        today = today or date.today()
        if self.counts_by_year:
            recent = sum(c for y, c in self.counts_by_year.items() if y >= today.year - 1)
            # The current year is partial; weight the window by how much of it has elapsed.
            span = 1.0 + max(0.25, today.timetuple().tm_yday / 365.0)
            return round(recent / span, 2)
        if self.year:
            age = max(0.5, today.year - self.year + today.timetuple().tm_yday / 365.0)
            return round(self.citation_count / age, 2)
        return 0.0

    def authors_short(self) -> str:
        if not self.authors:
            return ""
        last = self.authors[0].split()[-1] if self.authors[0].split() else self.authors[0]
        if len(self.authors) == 1:
            return last
        if len(self.authors) == 2:
            second = self.authors[1].split()[-1] if self.authors[1].split() else self.authors[1]
            return f"{last} & {second}"
        return f"{last} et al."


# ───────────────────────────── API models ─────────────────────────────


class CustomColumn(BaseModel):
    key: str
    label: str
    question: str


class WorkspaceConfig(BaseModel):
    max_seeds: int = 25
    max_nodes: int = 120
    year_from: int | None = None
    custom_columns: list[CustomColumn] = Field(default_factory=list)

    @field_validator("max_seeds")
    @classmethod
    def _seeds(cls, v: int) -> int:
        return max(5, min(60, v))

    @field_validator("max_nodes")
    @classmethod
    def _nodes(cls, v: int) -> int:
        return max(20, min(400, v))


class JobInfo(BaseModel):
    id: str
    kind: JobKind
    status: Literal["running", "done", "error", "cancelled"] = "running"
    stage: str = ""
    progress: float = 0.0
    started_at: str
    finished_at: str | None = None
    error: str | None = None


class DeltaAlert(BaseModel):
    severity: Literal["high", "medium", "info"]
    kind: Literal["critique", "gap_overlap", "high_impact", "retraction", "cluster_shift"]
    title: str
    detail: str
    paper_id: str | None = None
    gap_id: str | None = None


class DeltaPaper(BaseModel):
    id: str
    title: str
    year: int | None = None
    reason: str = ""


class DeltaReport(BaseModel):
    run_id: str
    kind: JobKind
    finished_at: str
    new_papers: list[DeltaPaper] = Field(default_factory=list)
    new_edges: int = 0
    alerts: list[DeltaAlert] = Field(default_factory=list)
    cost_usd: float = 0.0
    llm_calls: int = 0
    cached_calls: int = 0
    dismissed: bool = False


class StanceCounts(BaseModel):
    supporting: int = 0
    contrasting: int = 0
    extending: int = 0
    mentioning: int = 0


class CitationAudit(BaseModel):
    citing_id: str
    cited_id: str
    citing_title: str
    cited_title: str
    stance: Stance
    confidence: float
    evidence: str = ""
    rationale: str = ""
    source: Literal["semantic_scholar", "fulltext", "abstract"] = "fulltext"


class MatrixRow(BaseModel):
    paper_id: str
    title: str
    authors_short: str = ""
    year: int | None = None
    cluster: int | None = None
    source: Literal["fulltext", "abstract"] = "abstract"
    problem: str = ""
    method: str = ""
    key_contribution: str = ""
    datasets: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    baselines: list[str] = Field(default_factory=list)
    results: str = ""
    limitations: str = ""
    future_work: str = ""
    code_url: str = ""
    custom: dict[str, str] = Field(default_factory=dict)
    model: str = ""
    extracted_at: str = ""


class ChatScope(BaseModel):
    paper_ids: list[str] = Field(default_factory=list)
    cluster_ids: list[int] = Field(default_factory=list)


class ChatSource(BaseModel):
    n: int
    paper_id: str
    title: str
    authors_short: str = ""
    year: int | None = None
    section: str = ""
    snippet: str = ""


class PriorWork(BaseModel):
    title: str
    url: str = ""
    year: int | None = None
    source: Literal["arxiv", "openalex", "semantic_scholar", "workspace"] = "arxiv"
    paper_id: str | None = None
    overlap: str = ""


class NoveltyCheck(BaseModel):
    verdict: Literal["open", "partially_addressed", "likely_addressed", "unchecked"] = "unchecked"
    rationale: str = ""
    prior_work: list[PriorWork] = Field(default_factory=list)
    checked_at: str | None = None


class GapEvidence(BaseModel):
    paper_id: str
    title: str
    note: str = ""


GapType = Literal["unexplored", "contradiction", "methodological", "evaluation", "scaling", "transfer"]


class ResearchGap(BaseModel):
    id: str
    title: str
    description: str
    gap_type: GapType = "unexplored"
    evidence: list[GapEvidence] = Field(default_factory=list)
    why_now: str = ""
    proposed_approach: str = ""
    first_experiment: str = ""
    novelty: int = 3
    feasibility: int = 3
    impact: int = 3
    novelty_check: NoveltyCheck = Field(default_factory=NoveltyCheck)
    status: Literal["new", "saved", "dismissed", "ruled_out"] = "new"
    created_at: str = ""
    # Frontier scan (absent on gaps produced before it existed)
    claim: str = ""
    subproblem: dict | None = None
    verification: dict | None = None
    rank_score: float = 0.0


class CritiqueWeakness(BaseModel):
    issue: str
    severity: Literal["high", "medium", "low"] = "medium"
    mitigation: str = ""


class IdeaCritique(BaseModel):
    id: str
    idea: str
    verdict: Literal["promising", "needs_work", "already_done", "fatally_flawed"] = "needs_work"
    summary: str = ""
    novelty: int = 5
    feasibility: int = 5
    impact: int = 5
    closest_prior_work: list[PriorWork] = Field(default_factory=list)
    fatal_flaws: list[str] = Field(default_factory=list)
    weaknesses: list[CritiqueWeakness] = Field(default_factory=list)
    reviewer_questions: list[str] = Field(default_factory=list)
    strengthening_moves: list[str] = Field(default_factory=list)
    kill_experiment: str = ""
    pivots: list[str] = Field(default_factory=list)
    queries_used: list[str] = Field(default_factory=list)
    created_at: str = ""


# ───────────────────────────── LLM output schemas ─────────────────────────────


def _clamp(v: object, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(v)))))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


class LLMQueryPlan(BaseModel):
    """Search strategy for a research direction."""

    queries: list[str] = Field(description="4-6 short keyword queries (3-7 words) covering the direction from different angles")
    scope_note: str = Field(default="", description="One sentence: what is in scope and what is not")


class LLMTriageItem(BaseModel):
    n: int = Field(description="The paper number from the prompt")
    score: int = Field(description="Relevance 0-10 to the research direction")
    reason: str = Field(default="", description="At most 12 words")

    @field_validator("score", mode="before")
    @classmethod
    def _score(cls, v: object) -> int:
        return _clamp(v, 0, 10, 0)


class LLMTriage(BaseModel):
    items: list[LLMTriageItem]


class LLMClusterLabel(BaseModel):
    id: int
    label: str = Field(description="2-5 word theme name, Title Case, no trailing punctuation")
    summary: str = Field(default="", description="One sentence on what unites these papers")


class LLMClusterLabels(BaseModel):
    clusters: list[LLMClusterLabel]


class LLMStanceItem(BaseModel):
    n: int = Field(description="The citation number from the prompt")
    stance: Stance
    confidence: float = Field(description="0-1")
    rationale: str = Field(default="", description="At most 20 words")

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v: object) -> float:
        try:
            x = float(v)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.5
        return max(0.0, min(1.0, x / 100.0 if x > 1 else x))


class LLMStanceBatch(BaseModel):
    items: list[LLMStanceItem]


class LLMMatrix(BaseModel):
    """Structured comparison row extracted from one paper."""

    problem: str = Field(default="", description="The problem addressed, one sentence")
    method: str = Field(default="", description="The approach, 1-2 sentences, concrete (architecture, objective, data)")
    key_contribution: str = Field(default="", description="What is new relative to prior work, one sentence")
    datasets: list[str] = Field(default_factory=list, description="Dataset / benchmark names actually used")
    metrics: list[str] = Field(default_factory=list, description="Evaluation metrics reported")
    baselines: list[str] = Field(default_factory=list, description="Methods compared against")
    results: str = Field(default="", description="Headline quantitative results with numbers, 1-2 sentences")
    limitations: str = Field(default="", description="Limitations stated by the authors or evident from the setup")
    future_work: str = Field(default="", description="Open directions the authors name")
    code_url: str = Field(default="", description="Code / data URL if given, else empty")


class LLMCustomAnswer(BaseModel):
    key: str
    answer: str = Field(description="Short factual answer; 'Not reported' if the paper does not say")


class LLMCustomAnswers(BaseModel):
    answers: list[LLMCustomAnswer]


class LLMGapEvidence(BaseModel):
    n: int = Field(description="Paper number from the prompt")
    note: str = Field(default="", description="What in this paper points to the gap")


class LLMGap(BaseModel):
    title: str = Field(description="Specific, at most 12 words")
    description: str = Field(description="2-3 sentences: what is missing and why current work does not cover it")
    gap_type: GapType = "unexplored"
    evidence: list[LLMGapEvidence] = Field(default_factory=list)
    why_now: str = ""
    proposed_approach: str = ""
    first_experiment: str = Field(default="", description="A concrete experiment runnable in about two weeks")
    novelty: int = 3
    feasibility: int = 3
    impact: int = 3

    @field_validator("novelty", "feasibility", "impact", mode="before")
    @classmethod
    def _one_to_five(cls, v: object) -> int:
        return _clamp(v, 1, 5, 3)


class LLMGapList(BaseModel):
    gaps: list[LLMGap]


class LLMOverlap(BaseModel):
    n: int = Field(description="Search result number from the prompt")
    overlap: str = Field(description="One line on how this work overlaps")


class LLMNovelty(BaseModel):
    verdict: Literal["open", "partially_addressed", "likely_addressed"]
    rationale: str = ""
    overlaps: list[LLMOverlap] = Field(default_factory=list)


class LLMQueries(BaseModel):
    queries: list[str] = Field(description="3-5 search queries that would surface prior work doing the same thing")


class LLMCritique(BaseModel):
    """Adversarial review of a research idea."""

    verdict: Literal["promising", "needs_work", "already_done", "fatally_flawed"]
    summary: str = Field(description="3-4 sentence verdict a senior reviewer would write")
    novelty: int = 5
    feasibility: int = 5
    impact: int = 5
    closest_prior_work: list[LLMOverlap] = Field(default_factory=list)
    fatal_flaws: list[str] = Field(default_factory=list)
    weaknesses: list[CritiqueWeakness] = Field(default_factory=list)
    reviewer_questions: list[str] = Field(default_factory=list)
    strengthening_moves: list[str] = Field(default_factory=list)
    kill_experiment: str = Field(default="", description="The cheapest experiment that could falsify the idea")
    pivots: list[str] = Field(default_factory=list)

    @field_validator("novelty", "feasibility", "impact", mode="before")
    @classmethod
    def _one_to_ten(cls, v: object) -> int:
        return _clamp(v, 1, 10, 5)


# ── Frontier scan: decompose → assess → claim → verify ──


class LLMSubproblem(BaseModel):
    name: str = Field(description="The sub-problem's usual name in the literature, 2-5 words, Title Case")
    definition: str = Field(description="One sentence: the specific technical problem, concrete enough that two researchers would agree whether a paper belongs to it")
    core_query: str = Field(description="2-4 lowercase keywords, correctly spelled, that papers on this sub-problem use in their title or abstract; every word must be essential")
    alt_queries: list[str] = Field(default_factory=list, description="2 alternative keyword queries using different vocabulary for the same sub-problem")
    paper_ns: list[int] = Field(default_factory=list, description="Numbers of the listed papers that belong to this sub-problem")


class LLMSubproblems(BaseModel):
    subproblems: list[LLMSubproblem]


class LLMPoint(BaseModel):
    point: str = Field(description="One specific sentence")
    n: int = Field(default=0, description="Number of the listed paper that best supports it, 0 if none")


class LLMSubfieldAssessment(BaseModel):
    """State of one sub-problem, judged from its own literature."""

    summary: str = Field(description="2 sentences: where this sub-problem stands today")
    solved: list[LLMPoint] = Field(default_factory=list, description="Aspects that are convincingly handled by existing work")
    open: list[LLMPoint] = Field(default_factory=list, description="Aspects that remain unsolved or only weakly addressed, as specific as the evidence allows")
    crowded: bool = Field(default=False, description="True if many groups are publishing near-identical incremental variants")


class LLMClaim(BaseModel):
    title: str = Field(description="Specific, at most 12 words")
    claim: str = Field(description="A precise, falsifiable statement of what has NOT been done, e.g. 'No published method does X under condition Y'. A single paper doing exactly this would refute it.")
    why_it_matters: str = ""
    gap_type: GapType = "unexplored"
    evidence: list[LLMGapEvidence] = Field(default_factory=list)
    proposed_approach: str = ""
    first_experiment: str = Field(default="", description="A concrete experiment runnable in about two weeks")
    kill_queries: list[str] = Field(default_factory=list, description="3 keyword queries (3-6 words) that would find a paper refuting the claim, each in a different vocabulary: how a paper that already did this would title itself")
    novelty: int = 3
    feasibility: int = 3
    impact: int = 3

    @field_validator("novelty", "feasibility", "impact", mode="before")
    @classmethod
    def _one_to_five(cls, v: object) -> int:
        return _clamp(v, 1, 5, 3)


class LLMClaims(BaseModel):
    claims: list[LLMClaim]


class LLMFinding(BaseModel):
    n: int = Field(description="Search result number")
    relation: Literal["solves", "partial", "adjacent"] = "adjacent"
    note: str = Field(default="", description="One line: exactly what this work does relative to the claim")


class LLMVerification(BaseModel):
    """Verdict of an attempt to refute a claimed research gap."""

    verdict: Literal["solved", "partially_solved", "open"]
    solver_n: int = Field(default=0, description="Number of the result that solves it, 0 unless verdict is 'solved'")
    findings: list[LLMFinding] = Field(default_factory=list, description="Only results that solve or partially address the claim")
    note: str = Field(default="", description="2 sentences justifying the verdict")
    residual_claim: str = Field(default="", description="If partially solved: the claim rewritten to cover only what is still not done. Empty otherwise.")
    followup_queries: list[str] = Field(default_factory=list, description="Up to 2 further keyword queries that could still find a refuting paper this search missed; empty if the search was exhaustive")


class LLMGapImpactItem(BaseModel):
    gap_n: int
    paper_n: int
    relation: Literal["addresses", "partially", "none"]
    note: str = ""


class LLMGapImpact(BaseModel):
    items: list[LLMGapImpactItem] = Field(default_factory=list)
