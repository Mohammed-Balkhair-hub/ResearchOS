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
JobKind = Literal["build", "update", "extract", "audit", "gaps", "recheck", "critique", "study_plan", "study_notes", "study_watch", "explain", "ideas", "merge"]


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
    # Set on a merged workspace: the field word of each workspace it was made from, so that the
    # frontier scan searches inside all of its fields instead of deriving a single word for them.
    anchors: list[str] = Field(default_factory=list)
    # How the direction was read before it was searched (scope.py), and what the search then covered.
    scope: dict = Field(default_factory=dict)
    search_check: dict = Field(default_factory=dict)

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
    kind: Literal["critique", "study_update", "high_impact", "retraction", "cluster_shift"]
    title: str
    detail: str
    paper_id: str | None = None
    study_id: str | None = None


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
    source: Literal["fulltext", "abstract", "manual"] = "abstract"
    edited: bool = False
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
    parts: list[int] = Field(default_factory=list, description="Numbers of the parts of the topic the paper is really about (only when parts are listed)")

    @field_validator("score", mode="before")
    @classmethod
    def _score(cls, v: object) -> int:
        return _clamp(v, 0, 10, 0)

    @field_validator("parts", mode="before")
    @classmethod
    def _parts(cls, v: object) -> list[int]:
        """Models write this as [1, 2], "1, 2", ["Part 1"] or null."""
        if v is None:
            return []
        items = v if isinstance(v, (list, tuple)) else re.split(r"[,;\s]+", str(v))
        out: list[int] = []
        for item in items:
            found = re.search(r"\d+", str(item))
            if found and int(found.group()) not in out:
                out.append(int(found.group()))
        return out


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


class LLMOverlap(BaseModel):
    n: int = Field(description="Search result number from the prompt")
    overlap: str = Field(description="One line on how this work overlaps")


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


OpenBasis = Literal["limitation", "future_work", "assumption", "tradeoff", "unexplored"]


class LLMSupport(BaseModel):
    n: int = Field(description="Number of another listed paper")
    quote: str = Field(default="", description="The words from that paper's evidence that state or show the same problem, copied exactly, at most 30 words")


class LLMOpenPoint(LLMPoint):
    basis: OpenBasis = Field(default="unexplored", description="limitation: a paper says it about its own method or reports a failure case. future_work: authors name it as left for later. assumption: something every listed paper assumes, skips or never measures. tradeoff: separate branches each fix one failure with a different add-on and nothing reconciles them. unexplored: a setting nobody here attempts.")
    quote: str = Field(default="", description="The words from paper n's evidence that state the problem, copied exactly, at most 30 words; empty when n is 0")
    also: list[LLMSupport] = Field(default_factory=list, description="OTHER listed papers whose own text states or shows the same problem, each with its words copied exactly")
    solved_k: int = Field(default=0, description="Position (1, 2, 3 ...) in your own solved list of the solved aspect closest to this point; 0 if none is close")
    differs: str = Field(default="", description="What this open point needs that the solved aspect solved_k does not deliver: the regime, condition, scale or guarantee. One sentence.")
    check_queries: list[str] = Field(default_factory=list, description="2 keyword queries of 3-6 words that the title or abstract of a paper SOLVING this would match: the first in this sub-field's vocabulary, the second in the vocabulary of a neighbouring field that may have solved the same thing under another name")

    @field_validator("also", mode="before")
    @classmethod
    def _support_items(cls, v: object) -> list:
        out = []
        for item in v if isinstance(v, list) else []:
            if isinstance(item, dict):
                out.append(item)
            elif str(item).strip().isdigit():  # a bare paper number: support without the paper's words counts for nothing later
                out.append({"n": int(item), "quote": ""})
        return out

    @field_validator("solved_k", mode="before")
    @classmethod
    def _position(cls, v: object) -> int:
        return int(v) if str(v or "").strip().isdigit() else 0

    @field_validator("basis", mode="before")
    @classmethod
    def _known_basis(cls, v: object) -> str:
        v = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        return v if v in ("limitation", "future_work", "assumption", "tradeoff", "unexplored") else "limitation" if "fail" in v or "limit" in v else "unexplored"


class LLMSubfieldAssessment(BaseModel):
    """State of one sub-problem, judged from its own literature."""

    summary: str = Field(description="2 sentences: where this sub-problem stands today")
    solved: list[LLMPoint] = Field(default_factory=list, description="Aspects that are convincingly handled by existing work, each with the regime in which it is solved")
    open: list[LLMOpenPoint] = Field(default_factory=list, description="Aspects that are still unsolved after the newest listed work, as specific as the evidence allows")
    crowded: bool = Field(default=False, description="True if many groups are publishing near-identical incremental variants")


class LLMSameGap(BaseModel):
    members: list[int] = Field(description="Numbers of the listed points that state the same bottleneck (two or more)")
    merged: str = Field(default="", description="One sentence stating that bottleneck once, as specific as the most specific member")


class LLMDuplicates(BaseModel):
    """Which of a sub-problem's open points are the same bottleneck stated twice."""

    groups: list[LLMSameGap] = Field(default_factory=list, description="Only groups of points that are the same bottleneck; empty if none are")


class LLMCheckFinding(BaseModel):
    n: int = Field(description="Search result number")
    relation: Literal["solves", "partial", "adjacent"] = "adjacent"
    note: str = Field(default="", description="One line: exactly what this paper does with respect to the claim")


class LLMPointCheck(BaseModel):
    """Is a claimed open problem still open, given the results of a search for work that solves it?"""

    verdict: Literal["open", "partially_addressed", "addressed"]
    solver_n: int = Field(default=0, description="Number of the result that addresses it, 0 if none")
    findings: list[LLMCheckFinding] = Field(default_factory=list, description="Only the results that solve or partly address the claim")
    residual: str = Field(default="", description="If partially_addressed: the claim rewritten as one sentence covering only what is still not done")
    note: str = Field(default="", description="One sentence explaining the verdict")
    followup_query: str = Field(default="", description="One more keyword query (3-6 words) if a solving paper could plausibly exist under vocabulary this search did not use; otherwise empty")

    @field_validator("verdict", mode="before")
    @classmethod
    def _known_verdict(cls, v: object) -> str:
        v = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        return "addressed" if v in ("addressed", "solved") else "partially_addressed" if v.startswith("partial") else "open"


class LLMPlainGap(BaseModel):
    n: int = Field(description="Number of the listed open problem")
    title: str = Field(description="What is missing, as a phrase of 3 to 8 words")
    plain: str = Field(description="One or two short sentences a newcomer to the field can follow: what works today, what does not, and when it breaks")


class LLMPlainFrontier(BaseModel):
    """A sub-problem's open problems restated for a reader who is new to the field. Adds nothing to them."""

    about: str = Field(default="", description="One sentence: what this sub-problem is trying to achieve, in everyday words")
    gaps: list[LLMPlainGap] = Field(default_factory=list, description="One entry for each listed open problem")


class LLMTerm(BaseModel):
    term: str = Field(description="A technical term or abbreviation exactly as it appears in the material")
    meaning: str = Field(description="One plain sentence saying what it means")


class LLMFieldBrief(BaseModel):
    """The field in one minute, for a researcher who is new to it. Written only from the scan."""

    goal: str = Field(description="One or two sentences: what this field is trying to achieve and why it is hard")
    approaches: list[str] = Field(default_factory=list, description="The 2 to 4 main lines of attack, one sentence each")
    settled: str = Field(default="", description="One or two sentences: what is largely solved today, and under which conditions")
    active: str = Field(default="", description="One or two sentences: where the open questions and the fastest-growing work are")
    terms: list[LLMTerm] = Field(default_factory=list, description="Up to 10 terms from the open problems that a newcomer from a neighbouring field would not know")


# ── Ideas on demand: read the gap, gather sparks, propose along five routes, search, review, revise ──

IdeaRoute = Literal["dissolve", "port", "invert", "collapse", "derive"]


class LLMBelief(BaseModel):
    belief: str = Field(description="Something every paper of this line of work assumes or does without testing it, stated as a claim that could be false")
    held_by: str = Field(default="", description="The items that show it, e.g. K1, K3")
    if_false: str = Field(default="", description="One sentence: what would become possible if it were false or dropped")


class LLMAnalogue(BaseModel):
    field: str = Field(description="Another discipline that has faced a problem with the same structure")
    problem: str = Field(description="That problem, in that discipline's own words")
    mechanism: str = Field(description="How that discipline solves it: the named method or principle, and in one sentence how it works")
    why_same: str = Field(description="What makes the two problems the same underneath, and where they differ")
    query: str = Field(default="", description="3-6 keywords in that discipline's vocabulary that its classic paper on the mechanism would match")


class LLMGapAnalysis(BaseModel):
    """A gap read for its cause and its structure before anything is proposed for it."""

    root_cause: str = Field(description="Why the gap exists: what in the way current methods represent or compute things makes them fail here. A mechanism of failure, not the gap restated.")
    general_problem: str = Field(description="The broader problem, still in this field, of which this gap is one instance")
    abstract_problem: str = Field(description="The same problem with no term of this field: what must be estimated, kept consistent or decided, from what, under which constraint")
    dissolve: str = Field(description="A change of formulation or representation under which the gap would not arise at all, as a question worth asking")
    beliefs: list[LLMBelief] = Field(default_factory=list, description="3 to 5 shared assumptions of this line of work, the most load-bearing first")
    analogues: list[LLMAnalogue] = Field(default_factory=list, description="3 to 5 analogues, each from a different discipline, the closest in structure first")


class LLMIdea(BaseModel):
    title: str = Field(description="5 to 10 words that name the mechanism, not the goal")
    insight: str = Field(default="", description="One sentence: what this line of work believes, assumes or does that the idea says is wrong or unnecessary, and what it does instead")
    pitch: str = Field(description="One sentence: what is done, and what it buys that the closest existing work cannot")
    gap_n: int = Field(default=1, description="Number of the target gap (G1, G2 ...) this idea attacks")
    mechanism: str = Field(description="3 to 5 sentences: exactly what is built or changed, concrete enough to start implementing; name the inputs, the objective or rule, and what is new in it")
    correspondence: str = Field(default="", description="When a mechanism is borrowed: what each element of the source mechanism becomes here, and where the analogy breaks. Otherwise empty.")
    claim: str = Field(default="", description="When the idea is formal: the exact statement to prove or the quantity derived, with its assumptions. Otherwise empty.")
    why_it_could_work: str = Field(description="The evidence that makes this plausible, naming the items it rests on ([K2], [B1], [X1], a quote). Mark anything that is not in the material with “not in the material:”.")
    why_not_done: str = Field(description="One or two sentences: what has kept the closest existing work from doing this")
    experiment: str = Field(description="The smallest test of it: the data, the strongest baseline by name, the metric, and the result that would count as success")
    risk: str = Field(description="The most likely way it fails")
    kill: str = Field(description="The outcome that would show the idea is wrong")
    rests_on: list[str] = Field(default_factory=list, description="Tags of the items the idea actually uses, e.g. B2, X1, K2, T1, A3")
    queries: list[str] = Field(default_factory=list, description="2 keyword queries of 3-6 words that the title or abstract of a paper ALREADY DOING this would match: the first in this field's vocabulary, the second in another community's")

    @field_validator("gap_n", mode="before")
    @classmethod
    def _gap_number(cls, v: object) -> int:
        digits = re.sub(r"\D", "", str(v or ""))
        return int(digits) if digits else 1

    @field_validator("rests_on", mode="before")
    @classmethod
    def _tags(cls, v: object) -> list[str]:
        items = v if isinstance(v, list) else re.split(r"[,;\s]+", str(v or ""))
        return [t for t in (re.sub(r"[^A-Za-z0-9]", "", str(item)).upper() for item in items) if t]


class LLMIdeas(BaseModel):
    ideas: list[LLMIdea] = Field(default_factory=list, description="At most two. None is a valid answer when this route does not fit the gap.")


class LLMIdeaFinding(BaseModel):
    n: int = Field(description="Search result number")
    relation: Literal["same", "partial", "adjacent"] = "adjacent"
    note: str = Field(default="", description="One line: exactly what this paper does with respect to the idea")


class LLMIdeaCheck(BaseModel):
    """Has a proposed idea already been done, given the results of a search for work that does it?"""

    verdict: Literal["novel", "partly_done", "done"]
    solver_n: int = Field(default=0, description="Number of the result that already does it, 0 if none")
    findings: list[LLMIdeaFinding] = Field(default_factory=list, description="Only the results that do the idea or part of it")
    difference: str = Field(default="", description="If partly_done: one sentence on what the idea still adds over the closest result")
    note: str = Field(default="", description="One sentence explaining the verdict")

    @field_validator("verdict", mode="before")
    @classmethod
    def _known_verdict(cls, v: object) -> str:
        v = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        return "done" if v in ("done", "already_done", "same") else "partly_done" if v.startswith("part") else "novel"


class LLMIdeaReview(BaseModel):
    n: int = Field(description="Number of the candidate idea")
    constructive: bool = Field(default=True, description="True only if the idea changes how something is computed, learned or proven. A benchmark, an evaluation protocol, an audit or a demonstration that existing methods fail is not constructive.")
    patch: bool = Field(default=False, description="True if the idea is essentially a system named in the gap or its closest work with a component, rule or test added to it. False if its core mechanism would still make sense had those systems never existed.")
    objection_kind: Literal["soundness", "testability", "novelty", "significance"] = Field(default="soundness", description="soundness: the mechanism would not work as described. testability: it cannot be tested as proposed. novelty: existing work already does it or nearly. significance: it would not matter much if it worked.")
    objection: str = Field(default="", description="The single strongest reason it would be rejected or fail, specific to this mechanism")
    severity: Literal["fatal", "serious", "minor"] = Field(default="serious", description="fatal: the mechanism cannot work, or is what the closest work already does, and only a different idea fixes it. serious: sinks it as proposed, but a change to the mechanism could answer it. minor: a reviewer would raise it and accept an answer.")
    trivial_baseline: str = Field(default="", description="A much simpler method that would plausibly bring the same benefit; empty if there is none")
    fix: str = Field(default="", description="For a serious objection or a trivial baseline: the change to the mechanism that would answer it")
    novelty: int = Field(default=3, description="1-5: how different the mechanism is from the closest work shown")
    soundness: int = Field(default=3, description="1-5: how likely it is to work as described")
    significance: int = Field(default=3, description="1-5: how much it would matter if it works")
    simplicity: int = Field(default=3, description="1-5: 5 is one clear mechanism that can be said in a sentence; 1 is many interacting parts")

    @field_validator("objection_kind", mode="before")
    @classmethod
    def _known_kind(cls, v: object) -> str:
        v = str(v or "").strip().lower()
        return next((name for name in ("soundness", "testability", "novelty", "significance") if v.startswith(name[:5])), "soundness")

    @field_validator("novelty", "soundness", "significance", "simplicity", mode="before")
    @classmethod
    def _one_to_five(cls, v: object) -> int:
        return _clamp(v, 1, 5, 3)

    @field_validator("severity", mode="before")
    @classmethod
    def _known_severity(cls, v: object) -> str:
        v = str(v or "").strip().lower()
        return next((name for name in ("fatal", "serious", "minor") if v.startswith(name)), "serious")


class LLMIdeaPanel(BaseModel):
    """One reviewer's reading of all candidate ideas side by side."""

    reviews: list[LLMIdeaReview] = Field(default_factory=list, description="One for each candidate")
    ranking: list[int] = Field(default_factory=list, description="Every candidate number, best first")


class LLMIdeaRevision(BaseModel):
    repaired: bool = Field(description="False if the objection cannot be answered without turning this into a different or weaker idea")
    change: str = Field(default="", description="One sentence: what was changed or removed in the mechanism and why that answers the objection")
    idea: LLMIdea | None = Field(default=None, description="The whole idea after the change; null when not repaired")


# ── Studies: reading plan ──

ReadingStage = Literal["foundations", "core", "frontier", "evaluation", "context"]
ReadingDepth = Literal["deep", "read", "skim"]


class LLMPlanItem(BaseModel):
    n: int = Field(description="Number of the candidate paper")
    stage: ReadingStage = Field(description="foundations: what the niche builds on. core: the main methods and the state of the art. frontier: what the last 18 months changed. evaluation: benchmarks, surveys, critiques and negative results. context: adjacent work worth a skim.")
    depth: ReadingDepth = Field(default="read", description="deep: study closely, it defines the niche. read: read properly. skim: read abstract, figures and conclusions.")
    why: str = Field(description="One sentence: what the reader gets from this paper that no other paper on the plan gives")
    look_for: str = Field(default="", description="One sentence: what to pay attention to while reading it, with respect to the gap")


class LLMReadingPlan(BaseModel):
    """A reading plan for mastering one research niche."""

    items: list[LLMPlanItem] = Field(description="The papers to read, in reading order within each stage")
    rationale: str = Field(description="2-3 sentences: why the plan has this many papers and what it covers")
    not_covered: str = Field(default="", description="What was deliberately left out and why, or what the candidate list was missing")


class LLMStudyImpactItem(BaseModel):
    study_n: int
    paper_n: int
    relevant: bool = False
    note: str = ""


class LLMStudyImpact(BaseModel):
    items: list[LLMStudyImpactItem] = Field(default_factory=list)


WatchRelation = Literal["solves", "narrows", "relevant", "unrelated"]


class LLMWatchItem(BaseModel):
    n: int = Field(description="Number of the paper in the list")
    relation: WatchRelation = "unrelated"
    note: str = Field(default="", description="One sentence: exactly what this paper does with respect to the gap, and for 'narrows' what is still not done")

    @field_validator("relation", mode="before")
    @classmethod
    def _known_relation(cls, v: object) -> str:
        v = str(v or "").strip().lower()
        if v.startswith(("solve", "address", "close")):
            return "solves"
        if v.startswith(("narrow", "partial")):
            return "narrows"
        return "relevant" if v.startswith("relevan") else "unrelated"


class LLMWatch(BaseModel):
    """What newly published papers mean for one gap a researcher is working on."""

    items: list[LLMWatchItem] = Field(default_factory=list, description="Only the papers that are not unrelated")
    summary: str = Field(default="", description="One sentence: what changed for this gap, or that nothing did")


# ───────────────────────────── Reading room ─────────────────────────────

# What a mark points at. Each kind belongs to exactly one reading pass (core.reader.KIND_STEP).
MarkKind = Literal["problem", "claim", "result", "conclusion", "method", "definition", "setup", "evidence", "figure",
                   "assumption", "limitation", "weak_point", "open_question"]
_MARK_ALIASES = {
    "contribution": "claim", "contributions": "claim", "claims": "claim", "results": "result", "headline": "result",
    "conclusions": "conclusion", "methods": "method", "approach": "method", "definitions": "definition", "term": "definition",
    "experiment": "setup", "experiments": "setup", "experimental_setup": "setup", "baseline": "setup", "dataset": "setup",
    "table": "figure", "caption": "figure", "assumptions": "assumption", "limitations": "limitation", "weakness": "weak_point",
    "weak_evidence": "weak_point", "weak": "weak_point", "future_work": "open_question", "open": "open_question",
    "question": "open_question",
}


class LLMMark(BaseModel):
    kind: MarkKind = Field(description="What this passage is, from the list given for its pass")
    page: int = Field(description="The page number in the header above the passage")
    quote: str = Field(description="The passage, copied exactly from the page text: 8 to 35 words from one paragraph")
    note: str = Field(default="", description="One short sentence for the reader: why it matters, or what to ask of it")

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, v: object) -> str:
        v = re.sub(r"[^a-z]+", "_", str(v or "").strip().lower()).strip("_")
        return _MARK_ALIASES.get(v, v)


class LLMReadingGuide(BaseModel):
    """A paper prepared for three reading passes: what to look at on each, and what to be able to answer."""

    category: str = Field(description="What kind of paper this is (a new method, a measurement study, a survey, ...), in one sentence")
    context: str = Field(description="Which line of work it belongs to and what it builds on, in one or two sentences")
    contributions: list[str] = Field(default_factory=list, description="Its main contributions, 2 to 4, each one short sentence")
    correctness: str = Field(description="Whether its assumptions and evidence look sound at first sight, in one or two sentences")
    clarity: str = Field(description="How well it is written and what will be hard to follow, in one sentence")
    marks: list[LLMMark] = Field(description="The passages to highlight, for all three passes")
    check_1: list[str] = Field(default_factory=list, description="2 or 3 questions the reader should be able to answer after the first pass")
    check_2: list[str] = Field(default_factory=list, description="2 or 3 questions for after the second pass")
    check_3: list[str] = Field(default_factory=list, description="2 or 3 questions for after the third pass")

    @field_validator("marks", mode="before")
    @classmethod
    def _usable_marks(cls, v: object) -> object:
        """One mark of a kind that does not exist should cost that mark, not the whole guide."""
        if not isinstance(v, list):
            return v
        known = set(MarkKind.__args__)
        return [m for m in v if not isinstance(m, dict) or LLMMark._known_kind(m.get("kind")) in known]
