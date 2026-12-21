"""Module 1 — hybrid literature discovery.

Three open sources, each with a distinct job:

  OpenAlex          the backbone: search, citation counts by year (→ velocity), reference lists
                    and "who cites X" queries. Filter calls cost a tenth of a search call, so the
                    citation graph is built almost entirely from filters.
  arXiv             the freshest preprints, which the indexes lag behind by days to weeks.
  Semantic Scholar  optional enrichment: extra search recall and citation *sentences* for the
                    stance audit. Anonymous access is heavily rate-limited, so it sits behind a
                    circuit breaker and the pipeline never depends on it.

Results are fused with reciprocal-rank fusion, pre-ranked by fusion score + citation velocity,
then (when an LLM is configured) triaged against the research direction by the lite tier.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

import httpx

from . import config, query_builder
from .llm_client import LLMError
from .runtime import RunContext
from .schemas import LLMQueryPlan, LLMTriage, PaperRecord, clean_arxiv_id, clean_doi

OPENALEX = "https://api.openalex.org"
S2 = "https://api.semanticscholar.org/graph/v1"
ARXIV = "https://export.arxiv.org/api/query"

OA_SELECT = (
    "id,doi,title,display_name,publication_year,publication_date,type,cited_by_count,counts_by_year,ids,"
    "primary_location,best_oa_location,open_access,authorships,abstract_inverted_index,referenced_works,"
    "primary_topic,is_retracted"
)
S2_FIELDS = "paperId,externalIds,title,abstract,year,publicationDate,venue,authors,citationCount,openAccessPdf,tldr"
_SKIP_TYPES = {"paratext", "erratum", "retraction", "editorial", "letter", "peer-review", "grant", "dataset", "libguides", "supplementary-materials"}
_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_QUERY_STOP = frozenset("a an and the of for in on to with by from via using towards toward is are as at into how what why".split())


class SourceUnavailable(Exception):
    """A source cannot be used for the rest of this run (budget exhausted, hard rate limit)."""


# ───────────────────────────── Source clients ─────────────────────────────


class Sources:
    """Rate-limited clients for OpenAlex, Semantic Scholar and arXiv."""

    def __init__(self, log: Callable[[str, str], None] | None = None) -> None:
        self._log = log or (lambda message, level: None)
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(40.0, connect=10.0),
            headers={"User-Agent": f"ResearchOS/{config.VERSION} (local literature-mapping app)"},
            follow_redirects=True,
        )
        self._oa_sem = asyncio.Semaphore(4)
        self._s2_lock = asyncio.Lock()
        self._arxiv_lock = asyncio.Lock()
        self._s2_last = 0.0
        self._arxiv_last = 0.0
        self._arxiv_failures = 0
        self._s2_failures = 0
        self.s2_disabled = False
        self.oa_disabled = False
        self.oa_remaining_usd: float | None = None
        self.oa_calls = 0

    async def aclose(self) -> None:
        await self.http.aclose()

    # ── OpenAlex ──────────────────────────────────────────────────────────

    async def _oa(self, params: dict) -> dict:
        if self.oa_disabled:
            raise SourceUnavailable("OpenAlex is unavailable for this run.")
        key = config.load_settings().openalex_api_key
        if key:
            params = {**params, "api_key": key}
        last = ""
        async with self._oa_sem:
            for attempt in range(4):
                try:
                    res = await self.http.get(f"{OPENALEX}/works", params=params)
                except httpx.TransportError as exc:
                    last = f"network error ({type(exc).__name__})"
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                self.oa_calls += 1
                remaining = res.headers.get("x-ratelimit-remaining-usd")
                if remaining is not None:
                    try:
                        self.oa_remaining_usd = float(remaining)
                    except ValueError:
                        pass
                if res.status_code == 200:
                    return res.json()
                last = f"HTTP {res.status_code}: {res.text[:160]}"
                if res.status_code == 429:
                    if self.oa_remaining_usd is not None and self.oa_remaining_usd <= 0:
                        self.oa_disabled = True
                        raise SourceUnavailable(
                            "OpenAlex's free daily budget for this network is used up. Add a free OpenAlex API key in "
                            "Settings (its own $1/day) or try again tomorrow."
                        )
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                if res.status_code >= 500:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                break
        raise SourceUnavailable(f"OpenAlex request failed ({last})")

    @staticmethod
    def _oa_record(work: dict) -> PaperRecord | None:
        title = work.get("title") or work.get("display_name")
        if not title or (work.get("type") or "") in _SKIP_TYPES:
            return None
        ids = work.get("ids") or {}
        doi = clean_doi(work.get("doi") or ids.get("doi"))
        primary = work.get("primary_location") or {}
        best = work.get("best_oa_location") or {}
        arxiv_id = clean_arxiv_id(ids.get("arxiv")) or clean_arxiv_id(doi if doi.startswith("10.48550/arxiv.") else "")
        if not arxiv_id:
            for loc in (primary, best):
                landing = loc.get("landing_page_url") or ""
                if "arxiv.org/abs/" in landing:
                    arxiv_id = clean_arxiv_id(landing)
                    break
        inverted = work.get("abstract_inverted_index") or {}
        abstract = ""
        if inverted:
            positions = sorted((pos, word) for word, plist in inverted.items() for pos in plist)
            abstract = " ".join(word for _, word in positions)
        pdf_url = best.get("pdf_url") or ""
        if not pdf_url and arxiv_id:
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
        if not pdf_url:
            oa_url = (work.get("open_access") or {}).get("oa_url") or ""
            pdf_url = oa_url if oa_url.lower().endswith(".pdf") else ""
        topic = work.get("primary_topic") or {}
        fields = [x for x in ((topic.get("subfield") or {}).get("display_name"), topic.get("display_name")) if x]
        return PaperRecord(
            title=title,
            abstract=abstract,
            year=work.get("publication_year"),
            pub_date=work.get("publication_date") or "",
            venue=((primary.get("source") or {}).get("display_name") or ""),
            authors=[a["author"]["display_name"] for a in (work.get("authorships") or [])[:40] if (a.get("author") or {}).get("display_name")],
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=(work.get("id") or "").rsplit("/", 1)[-1],
            url=(f"https://doi.org/{doi}" if doi else primary.get("landing_page_url") or work.get("id") or ""),
            pdf_url=pdf_url,
            citation_count=work.get("cited_by_count") or 0,
            counts_by_year={c["year"]: c["cited_by_count"] for c in (work.get("counts_by_year") or []) if c.get("year")},
            fields=fields,
            is_retracted=bool(work.get("is_retracted")),
            refs=[r.rsplit("/", 1)[-1] for r in (work.get("referenced_works") or [])],
            source="openalex",
        )

    def _oa_records(self, payload: dict) -> list[PaperRecord]:
        return [r for r in (self._oa_record(w) for w in payload.get("results", [])) if r]

    async def oa_search(self, query: str, per_page: int = 25, from_date: str | None = None, year_from: int | None = None,
                        any_term: bool = False) -> list[PaperRecord]:
        """Relevance search. OpenAlex requires every word to match; `any_term` ORs the words instead,
        which tolerates misspellings and over-specified queries (relevance ranking still favours
        works matching the rarer words)."""
        if any_term:
            words = list(dict.fromkeys(query_builder.tokenize(query)))[:10]
            query = " OR ".join(words) if len(words) > 1 else query
        filters = []
        if from_date:
            filters.append(f"from_publication_date:{from_date}")
        elif year_from:
            filters.append(f"from_publication_date:{year_from}-01-01")
        params = {"search": query, "per-page": per_page, "select": OA_SELECT}
        if filters:
            params["filter"] = ",".join(filters)
        return self._oa_records(await self._oa(params))

    async def oa_year_counts(self, query: str) -> tuple[int, dict[int, int]]:
        """Size of the literature whose title or abstract contains every word of `query`, and how it
        is spread over publication years. One call; this is the raw material for maturity estimates."""
        words = " ".join(w for w in query_builder.tokenize(query) if w not in _QUERY_STOP)
        if not words:
            return 0, {}
        payload = await self._oa({"filter": f"title_and_abstract.search:{words}", "group_by": "publication_year"})
        by_year: dict[int, int] = {}
        for group in payload.get("group_by") or []:
            try:
                by_year[int(group["key"])] = int(group["count"])
            except (KeyError, TypeError, ValueError):
                continue
        return int((payload.get("meta") or {}).get("count") or sum(by_year.values())), by_year

    async def oa_fetch(self, openalex_ids: list[str]) -> list[PaperRecord]:
        """Batch-fetch works by OpenAlex ID (50 per call)."""
        ids = list(dict.fromkeys(i for i in openalex_ids if i))
        chunks = [ids[i : i + 50] for i in range(0, len(ids), 50)]
        results = await asyncio.gather(
            *(self._oa({"filter": "openalex:" + "|".join(c), "per-page": 50, "select": OA_SELECT}) for c in chunks),
            return_exceptions=True,
        )
        out: list[PaperRecord] = []
        for res in results:
            if isinstance(res, SourceUnavailable):
                raise res
            if isinstance(res, dict):
                out.extend(self._oa_records(res))
        return out

    async def oa_by_doi(self, dois: list[str]) -> list[PaperRecord]:
        dois = list(dict.fromkeys(d for d in dois if d))
        out: list[PaperRecord] = []
        for i in range(0, len(dois), 40):
            payload = await self._oa({"filter": "doi:" + "|".join(dois[i : i + 40]), "per-page": 50, "select": OA_SELECT})
            out.extend(self._oa_records(payload))
        return out

    async def oa_citers(self, openalex_ids: list[str], sort: str, limit: int = 200, from_date: str | None = None) -> list[PaperRecord]:
        """Works citing ANY of the given works. Which ones each result cites is read from its `refs`."""
        ids = list(dict.fromkeys(i for i in openalex_ids if i))
        out: list[PaperRecord] = []
        for i in range(0, len(ids), 50):
            flt = "cites:" + "|".join(ids[i : i + 50])
            if from_date:
                flt += f",from_publication_date:{from_date}"
            payload = await self._oa({"filter": flt, "per-page": min(200, limit), "sort": sort, "select": OA_SELECT})
            out.extend(self._oa_records(payload))
        return out

    # ── Semantic Scholar (optional) ───────────────────────────────────────

    async def _s2(self, path: str, params: dict) -> dict | None:
        if self.s2_disabled:
            return None
        key = config.load_settings().semantic_scholar_api_key
        headers = {"x-api-key": key} if key else {}
        tries = 5 if key else 2
        async with self._s2_lock:  # the API allows about one request per second
            for attempt in range(tries):
                wait = 1.1 - (time.monotonic() - self._s2_last)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._s2_last = time.monotonic()
                try:
                    res = await self.http.get(f"{S2}{path}", params=params, headers=headers)
                except httpx.TransportError:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                if res.status_code == 200:
                    self._s2_failures = 0
                    return res.json()
                if res.status_code in (400, 404):
                    return None
                if res.status_code in (401, 403):
                    self.s2_disabled = True
                    self._log("Semantic Scholar rejected the API key; continuing without it.", "warn")
                    return None
                await asyncio.sleep(min(12.0, 1.5 * 2**attempt))
            self._s2_failures += 1
            if self._s2_failures >= 2 and not self.s2_disabled:
                self.s2_disabled = True
                self._log(
                    "Semantic Scholar is rate-limiting " + ("this key" if key else "anonymous requests")
                    + "; continuing with OpenAlex + arXiv."
                    + ("" if key else " A free S2 API key in Settings enables it (extra recall, citation sentences)."),
                    "warn",
                )
        return None

    @staticmethod
    def _s2_record(p: dict) -> PaperRecord | None:
        if not p or not p.get("title"):
            return None
        ext = p.get("externalIds") or {}
        arxiv_id = clean_arxiv_id(ext.get("ArXiv"))
        pdf = (p.get("openAccessPdf") or {}).get("url") or (f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else "")
        return PaperRecord(
            title=p["title"],
            abstract=p.get("abstract") or "",
            tldr=((p.get("tldr") or {}).get("text") or ""),
            year=p.get("year"),
            pub_date=p.get("publicationDate") or "",
            venue=p.get("venue") or "",
            authors=[a["name"] for a in (p.get("authors") or [])[:40] if a.get("name")],
            doi=clean_doi(ext.get("DOI")),
            arxiv_id=arxiv_id,
            s2_id=p.get("paperId") or "",
            url=f"https://www.semanticscholar.org/paper/{p.get('paperId')}" if p.get("paperId") else "",
            pdf_url=pdf,
            citation_count=p.get("citationCount") or 0,
            source="semantic_scholar",
        )

    async def s2_search(self, query: str, limit: int = 25, year_from: int | None = None, from_date: str | None = None) -> list[PaperRecord]:
        params: dict = {"query": query, "limit": limit, "fields": S2_FIELDS}
        if from_date:
            params["publicationDateOrYear"] = f"{from_date}:"
        elif year_from:
            params["year"] = f"{year_from}-"
        payload = await self._s2("/paper/search", params)
        return [r for r in (self._s2_record(p) for p in (payload or {}).get("data") or []) if r]

    async def s2_citation_contexts(self, paper: dict, limit: int = 300) -> list[dict]:
        """Citing papers of `paper` together with the sentences in which they cite it."""
        ref = (
            f"DOI:{paper['doi']}" if paper.get("doi") and not paper["doi"].startswith("10.48550/")
            else f"ARXIV:{paper['arxiv_id']}" if paper.get("arxiv_id")
            else f"DOI:{paper['doi']}" if paper.get("doi")
            else paper.get("s2_id") or ""
        )
        if not ref:
            return []
        payload = await self._s2(
            f"/paper/{ref}/citations",
            {"fields": "contexts,intents,isInfluential,citingPaper.paperId,citingPaper.externalIds,citingPaper.title", "limit": min(limit, 1000)},
        )
        out = []
        for item in (payload or {}).get("data") or []:
            contexts = [c.strip() for c in (item.get("contexts") or []) if c and len(c.strip()) > 30]
            citing = self._s2_record(item.get("citingPaper") or {})
            if citing and contexts:
                out.append({"citing": citing, "contexts": contexts[:4], "intents": item.get("intents") or []})
        return out

    # ── arXiv ─────────────────────────────────────────────────────────────

    async def _arxiv_query(self, search_query: str, max_results: int, newest_first: bool) -> ET.Element | None:
        params = {
            "search_query": search_query,
            "start": 0,
            "max_results": max_results,
            "sortBy": "submittedDate" if newest_first else "relevance",
            "sortOrder": "descending",
        }
        async with self._arxiv_lock:  # arXiv asks for one request every three seconds
            # Requests queue behind this lock. When arXiv stops answering, each one would wait out its
            # own timeout in turn; after three failures in a row, skip it for two minutes instead.
            if self._arxiv_failures >= 3 and time.monotonic() - self._arxiv_last < 120:
                return None
            wait = 3.1 - (time.monotonic() - self._arxiv_last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._arxiv_last = time.monotonic()
            try:
                res = await self.http.get(ARXIV, params=params, timeout=20.0)
                res.raise_for_status()
                root = ET.fromstring(res.text)
            except (httpx.HTTPError, ET.ParseError) as exc:
                self._arxiv_failures += 1
                if self._arxiv_failures == 3:
                    self._log(f"arXiv is not answering ({type(exc).__name__}); pausing arXiv searches for two minutes.", "warn")
                return None
            self._arxiv_failures = 0
            return root

    async def arxiv_search(self, query: str, max_results: int = 25, newest_first: bool = False, any_term: bool = False) -> list[PaperRecord]:
        """Every word must match by default. If that finds nothing (a misspelling, one word too many),
        the search is repeated matching any word, ranked by relevance. `any_term` starts there."""
        words = [w for w in query_builder.tokenize(query) if w not in _QUERY_STOP][:8]
        if not words:
            return []
        root = None
        if not any_term:
            root = await self._arxiv_query(" AND ".join(f"all:{w}" for w in words), max_results, newest_first)
        if (root is None or root.find("a:entry", _ATOM) is None) and (any_term or len(words) > 1):
            # Newest-first ordering would be meaningless for an any-word match, so rank by relevance.
            root = await self._arxiv_query(" OR ".join(f"all:{w}" for w in words), max_results, False)
        if root is None:
            return []
        out: list[PaperRecord] = []
        for entry in root.findall("a:entry", _ATOM):
            arxiv_id = clean_arxiv_id((entry.findtext("a:id", "", _ATOM) or "").strip())
            title = entry.findtext("a:title", "", _ATOM)
            if not arxiv_id or not title:
                continue
            published = (entry.findtext("a:published", "", _ATOM) or "")[:10]
            category = entry.find("arxiv:primary_category", _ATOM)
            out.append(
                PaperRecord(
                    title=title,
                    abstract=re.sub(r"\s+", " ", entry.findtext("a:summary", "", _ATOM) or "").strip(),
                    year=int(published[:4]) if published[:4].isdigit() else None,
                    pub_date=published,
                    venue="arXiv",
                    authors=[a.findtext("a:name", "", _ATOM) for a in entry.findall("a:author", _ATOM)][:40],
                    doi=clean_doi(entry.findtext("arxiv:doi", "", _ATOM)),
                    arxiv_id=arxiv_id,
                    url=f"https://arxiv.org/abs/{arxiv_id}",
                    pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
                    fields=[category.get("term")] if category is not None and category.get("term") else [],
                    source="arxiv",
                )
            )
        return out

    # ── Identifier resolution (manual "add paper") ────────────────────────

    async def resolve(self, identifier: str) -> PaperRecord | None:
        text = identifier.strip()
        if not text:
            return None
        if m := re.search(r"\bW\d{6,}\b", text):
            found = await self.oa_fetch([m.group(0)])
            return found[0] if found else None
        arxiv_id = clean_arxiv_id(text) or (clean_arxiv_id(m.group(0)) if (m := re.search(r"arxiv\.org/(?:abs|pdf)/[^\s?#]+", text, re.I)) else "")
        doi = clean_doi(text) or (clean_doi(m.group(0)) if (m := re.search(r"10\.\d{4,9}/[^\s\"<>]+", text)) else "")
        if arxiv_id and not doi:
            doi = f"10.48550/arxiv.{arxiv_id}"
        if doi:
            try:
                found = await self.oa_by_doi([doi])
                if found:
                    return found[0]
            except SourceUnavailable:
                pass
        if arxiv_id:
            root_params = {"id_list": arxiv_id, "max_results": 1}
            try:
                res = await self.http.get(ARXIV, params=root_params)
                entry = ET.fromstring(res.text).find("a:entry", _ATOM)
                if entry is not None and entry.findtext("a:title", "", _ATOM):
                    published = (entry.findtext("a:published", "", _ATOM) or "")[:10]
                    return PaperRecord(
                        title=entry.findtext("a:title", "", _ATOM),
                        abstract=re.sub(r"\s+", " ", entry.findtext("a:summary", "", _ATOM) or "").strip(),
                        year=int(published[:4]) if published[:4].isdigit() else None,
                        pub_date=published, venue="arXiv",
                        authors=[a.findtext("a:name", "", _ATOM) for a in entry.findall("a:author", _ATOM)][:40],
                        arxiv_id=arxiv_id, url=f"https://arxiv.org/abs/{arxiv_id}", pdf_url=f"https://arxiv.org/pdf/{arxiv_id}", source="arxiv",
                    )
            except (httpx.HTTPError, ET.ParseError):
                pass
            return None
        if doi:
            return None
        # Fall back to a title search and accept only a near-exact match.
        from .schemas import normalize_title

        hits = await self.oa_search(text, per_page=5)
        want = normalize_title(text)
        for hit in hits:
            have = normalize_title(hit.title)
            if have == want or (len(want) > 20 and (want in have or have in want)):
                return hit
        return None


# ───────────────────────────── Discovery pipeline ─────────────────────────────


@dataclass
class Candidate:
    paper_id: str
    record: PaperRecord
    rrf: float = 0.0
    sources: set[str] = field(default_factory=set)
    relevance: float | None = None
    reason: str = ""
    score: float = 0.0
    lexical: float = 0.0


def _norm(values: list[float]) -> list[float]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    return [0.5] * len(values) if hi - lo < 1e-9 else [(v - lo) / (hi - lo) for v in values]


async def interpret_direction(ctx: RunContext, direction: str) -> query_builder.Interpretation:
    """Key-free reading of a direction written in plain language: drop request wording, fix
    misspellings against the literature's own vocabulary, and pick complementary phrases.

    The vocabulary comes from one any-word search (arXiv first, which is free; OpenAlex when arXiv
    has little on the subject), so it works for typos that would make a strict search return nothing.
    """
    terms, _ = query_builder.keywords(direction)
    probe = " ".join(terms)
    first_pass: list[PaperRecord] = []
    try:
        first_pass = await ctx.sources.arxiv_search(probe, 40, any_term=True)
        if len(first_pass) < 8:
            first_pass += await ctx.sources.oa_search(probe, 40, any_term=True)
    except SourceUnavailable as exc:
        ctx.log(str(exc), "warn")
    return query_builder.interpret(direction, first_pass)


async def plan_queries(ctx: RunContext, direction: str, description: str = "") -> list[str]:
    """Expand a research direction into complementary search queries.

    With an LLM: the lite tier writes them (and fixes typos while doing so). Without one, or if that
    call fails: the key-free interpreter above. Either way the raw sentence is never sent to the
    search engines as-is, because they match every word literally.
    """
    base = re.sub(r"\s+", " ", direction).strip()
    if ctx.llm.ready():
        try:
            plan = await ctx.llm.structured(
                "lite", LLMQueryPlan,
                "A researcher wants a literature map for this direction:\n"
                f"<direction>{base}</direction>\n"
                + (f"<notes>{description.strip()}</notes>\n" if description.strip() else "")
                + "\nWrite 4-6 short keyword search queries (3-7 words each, no boolean operators, no quotes) for scholarly "
                "search engines that match every query word literally. Use only subject terms with correct spelling: fix "
                "typos, expand or keep well-known acronyms, and leave out request wording such as 'recent', 'all "
                "techniques', 'variants' or 'trade-offs'. The first query states the core topic as plainly as possible. "
                "The others cover the main method families, common synonyms or older names for the same idea, and "
                "evaluation or benchmark angles; make them complementary rather than paraphrases.",
                system="You are an expert research librarian.",
                purpose="query_planning", ctx=ctx.billing, max_tokens=1500,
            )
            queries = list(dict.fromkeys(re.sub(r"\s+", " ", q).strip() for q in plan.queries if q.strip()))
            if queries:
                return queries[:6]
        except LLMError as exc:
            ctx.log(f"Query expansion by the model failed ({exc}); using the built-in interpreter instead.", "warn")
    reading = await interpret_direction(ctx, base)
    ctx.notes["interpretation"] = reading
    ctx.log(reading.describe())
    queries = [reading.query]
    if reading.unsupported and reading.relaxed_query != reading.query:
        queries.append(reading.relaxed_query)
    queries += reading.phrases
    return list(dict.fromkeys(q for q in queries if q))[:5]


async def _triage(ctx: RunContext, direction: str, candidates: list[Candidate]) -> None:
    """Score candidates 0-10 against the direction in parallel batches (lite tier, cached per batch)."""
    if not candidates or not ctx.llm.ready():
        return
    batches = [candidates[i : i + 12] for i in range(0, len(candidates), 12)]

    async def run(batch: list[Candidate]) -> None:
        listing = "\n\n".join(
            f"[{i + 1}] {c.record.title} ({c.record.year or 'n.d.'})\n{(c.record.abstract or c.record.tldr or 'No abstract available.')[:900]}"
            for i, c in enumerate(batch)
        )
        try:
            result = await ctx.llm.structured(
                "lite", LLMTriage,
                f"Research direction:\n<direction>{direction}</direction>\n\n"
                "Score every paper below for how useful it is to someone mapping this direction:\n"
                "9-10 squarely about it; 6-8 closely related method, problem or key background; 3-5 tangential; 0-2 unrelated.\n"
                "Judge the content, not the fame. Return one item per paper number.\n\n" + listing,
                system="You screen papers for a literature map. Be discriminating: most keyword matches are only tangential.",
                purpose="abstract_triage", ctx=ctx.billing, max_tokens=3000,
            )
        except LLMError as exc:
            ctx.log(f"Triage batch failed, keeping heuristic ranking for it: {exc}", "warn")
            return
        for item in result.items:
            if 1 <= item.n <= len(batch):
                batch[item.n - 1].relevance = item.score / 10.0
                batch[item.n - 1].reason = item.reason

    await asyncio.gather(*(run(b) for b in batches))


async def discover(ctx: RunContext, direction: str, queries: list[str], *, year_from: int | None, limit: int,
                   since: str | None = None, known: set[str] | None = None) -> list[Candidate]:
    """Search all sources, fuse, enrich, triage and rank. Returns candidates best-first.

    `since` (ISO date) switches to incremental mode: only papers published after it are searched,
    and `known` paper IDs are skipped before any LLM call is made.
    """
    src = ctx.sources
    known = known or set()
    tasks: list[tuple[str, asyncio.Future]] = []
    oa_queries = queries[:4]
    for q in oa_queries:
        tasks.append((f"openalex:{q}", asyncio.ensure_future(src.oa_search(q, 25, from_date=since, year_from=year_from))))
    for q in queries[:3]:
        tasks.append((f"arxiv:{q}", asyncio.ensure_future(src.arxiv_search(q, 25 if since else 20, newest_first=bool(since)))))
    for q in queries[:2]:
        tasks.append((f"s2:{q}", asyncio.ensure_future(src.s2_search(q, 25, year_from=year_from, from_date=since))))
    results = await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)

    pool: dict[str, Candidate] = {}
    per_source: dict[str, int] = {}
    for (name, _), res in zip(tasks, results):
        source = name.split(":", 1)[0]
        if isinstance(res, SourceUnavailable):
            ctx.log(str(res), "warn")
            continue
        if isinstance(res, Exception):
            ctx.log(f"{source} search failed: {type(res).__name__}: {res}", "warn")
            continue
        per_source[source] = per_source.get(source, 0) + len(res)
        for rank, rec in enumerate(res):
            if since and rec.pub_date and rec.pub_date < since:
                continue
            if year_from and rec.year and rec.year < year_from:
                continue
            pid = ctx.db.upsert_paper(rec)
            cand = pool.get(pid)
            if cand is None:
                cand = pool[pid] = Candidate(pid, rec)
            cand.rrf += 1.0 / (60 + rank)
            cand.sources.add(source)
    ctx.log(
        "Search results — " + ", ".join(f"{k}: {v}" for k, v in sorted(per_source.items())) + f" → {len(pool)} unique papers"
        if per_source else "No source returned results.",
        "info" if pool else "warn",
    )

    # Too little came back for a real map: the queries were too strict for the engines (a misspelling
    # the planner missed, an unusual phrasing, a very narrow topic). Search again matching any word;
    # relevance ranking still puts the works that match the rare subject terms first.
    if not since and len(pool) < max(8, limit // 2) and queries:
        terms = " ".join(query_builder.keywords(direction)[0]) or queries[0]
        broad = list(dict.fromkeys([queries[0], terms]))
        ctx.log(f"Only {len(pool)} papers matched every search word, so widening to papers matching most of: {' · '.join(broad)}", "warn")
        recovery = await asyncio.gather(
            *(src.oa_search(q, 40, year_from=year_from, any_term=True) for q in broad),
            *(src.arxiv_search(q, 40, any_term=True) for q in broad),
            return_exceptions=True,
        )
        for res in recovery:
            if isinstance(res, SourceUnavailable):
                ctx.log(str(res), "warn")
            elif isinstance(res, list):
                for rank, rec in enumerate(res):
                    if year_from and rec.year and rec.year < year_from:
                        continue
                    pid = ctx.db.upsert_paper(rec)
                    cand = pool.get(pid)
                    if cand is None:
                        cand = pool[pid] = Candidate(pid, rec)
                    cand.rrf += 1.0 / (60 + rank)
                    cand.sources.add(rec.source or "recovery")
        ctx.log(f"Widened search → {len(pool)} unique papers.", "info" if pool else "warn")
    if src.oa_remaining_usd is not None and not config.load_settings().openalex_api_key and src.oa_remaining_usd < 0.02:
        ctx.log(f"OpenAlex free budget is nearly used up (${src.oa_remaining_usd:.3f} left today). A free key in Settings raises it to $1/day.", "warn")

    # Papers found only through arXiv / S2 lack citation data and reference lists: resolve them in OpenAlex.
    unresolved = [c for c in pool.values() if not (ctx.db.get_paper(c.paper_id) or {}).get("openalex_id")]
    dois = [c.record.doi or (f"10.48550/arxiv.{c.record.arxiv_id}" if c.record.arxiv_id else "") for c in unresolved]
    if any(dois):
        try:
            for rec in await src.oa_by_doi([d for d in dois if d]):
                ctx.db.upsert_paper(rec)
        except SourceUnavailable as exc:
            ctx.log(str(exc), "warn")

    candidates: list[Candidate] = []
    for cand in pool.values():
        if cand.paper_id in known:
            continue
        stored = ctx.db.get_paper(cand.paper_id)
        if stored is None:  # merged into another record during resolution
            continue
        cand.record = ctx.db.to_record(stored)
        candidates.append(cand)
    if not candidates:
        return []

    # Pre-rank: how well the paper matches the subject vocabulary, agreement between searches,
    # momentum, and standing. Topical match leads so that famous but off-topic work cannot outrank it.
    lex = query_builder.lexical_relevance(queries, [c.record for c in candidates])
    rrf = _norm([c.rrf for c in candidates])
    vel = _norm([math.log1p(c.record.velocity()) for c in candidates])
    cit = _norm([math.log1p(c.record.citation_count) for c in candidates])
    for c, x, r, v, k in zip(candidates, lex, rrf, vel, cit):
        c.lexical = x
        c.score = 0.40 * x + 0.30 * r + 0.18 * v + 0.12 * k
    if not since:
        # Without a model to judge relevance, do not seed the map with papers that barely mention the subject.
        on_topic = [c for c in candidates if c.lexical >= 0.34]
        if len(on_topic) >= max(5, limit // 2):
            candidates = on_topic
    candidates.sort(key=lambda c: c.score, reverse=True)

    shortlist = candidates[: min(len(candidates), max(limit * 3, 36), 84)]
    if ctx.llm.ready():
        ctx.log(f"Triaging {len(shortlist)} abstracts against the research direction…")
        await _triage(ctx, direction, shortlist)
        triaged = [c for c in shortlist if c.relevance is not None]
        ctx.db.mark_seen(ctx.wid, [(c.paper_id, c.relevance) for c in triaged])
        if triaged:
            vel = _norm([math.log1p(c.record.velocity()) for c in triaged])
            rrf = _norm([c.rrf for c in triaged])
            for c, v, r in zip(triaged, vel, rrf):
                c.score = 0.62 * (c.relevance or 0.0) + 0.23 * v + 0.15 * r
            floor = 0.5 if since else 0.4
            kept = [c for c in triaged if (c.relevance or 0.0) >= floor]
            kept.sort(key=lambda c: c.score, reverse=True)
            ctx.log(f"{len(kept)} of {len(triaged)} papers judged relevant (score ≥ {int(floor * 10)}/10).")
            return kept[:limit]
    return shortlist[:limit]


def incremental_since(last_run_at: str | None) -> str:
    """Start of the search window for an update: the last run minus an indexing-lag overlap."""
    try:
        last = datetime.strptime((last_run_at or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        last = date.today() - timedelta(days=90)
    return (last - timedelta(days=45)).isoformat()
