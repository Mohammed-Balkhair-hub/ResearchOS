"""Frontier scan — where a field is still open, measured and checked rather than guessed.

A broad literature map only shows what its seed search happened to surface, and an abstract mostly
says what *earlier* work could not do, which is the paper's motivation and not an open problem.
This module therefore goes deeper, one sub-problem at a time:

  1. Decompose    the map into concrete sub-problems (reasoning tier).
  2. Deep-dive    each sub-problem with its own targeted search, well beyond the map, and measure
                  its maturity from the literature itself: size, growth by year, age, surveys.
  3. Read         the newest key papers of each sub-problem in full and pull out what their authors
                  say is still open: limitations, failure cases, future work (no model involved).
  4. Assess       what is solved and what is open, oldest paper first, from those passages plus the
                  way the papers judge each other where they cite one another (gaps tier).
  5. Merge        open points that state the same bottleneck twice into one, keeping every paper,
                  quote and label of both.
  6. Verify       every open point: search for work that already does it, in this sub-field's
                  vocabulary and a neighbouring one. Solved → ruled out and kept on record with the
                  paper that did it. Partly solved → narrowed to what is left. Only the rest stay.
  7. Select       the frontier: sub-problems that are young, still accelerating and have open
                  aspects that survived. Their key papers are merged into the map.

Last, each surviving point gets a short title and a plain explanation for the reader, and the
scan as a whole a one-minute brief of the field (frontier_view.py). Both only restate what was
found; nothing above depends on them.

The scan stops there on purpose. It does not write research ideas: its output is the set of open
aspects, each of which the reader can turn into a study (see study.py) and master before deciding
what to do about it.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, timedelta

from . import config, frontier_view, graph_auditor, pdf_extractor, query_builder
from . import scope as scope_reading
from .db import Database, new_id, now_iso
from .discovery import SourceUnavailable
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import (
    LLMDuplicates, LLMPointCheck, LLMSubfieldAssessment, LLMSubproblems, PaperRecord,
)
from .synthesis_agents import _digest, _listing, _map_overview, _rank_by_similarity

MAX_SUBPROBLEMS = 8
MIN_INSIDE = 3       # papers an assessment needs before it says anything
THIN_SUBPROBLEM = 5  # fewer papers of its own than this: said so wherever the sub-problem is shown
FRONTIER_SIZE = 4
LISTED = 24  # papers per sub-problem that go to the assessment
FULLTEXT_PER_SUBPROBLEM = 10  # of those, the newest ones whose limitations are read from the PDF
MAX_OPEN = 5
THIN_CHECK = 8  # a check that read fewer candidate papers than this says little
# Words that appear in a field's name without identifying it.
_GENERIC = frozenset(
    "estimation learning model models network networks method methods approach approaches based using deep neural analysis "
    "system systems data novel new towards via study survey review benchmark recent techniques technique variants".split()
)
_SURVEY = re.compile(r"\b(survey|review|benchmark|tutorial|overview|taxonomy|state of the art)\b", re.I)

# ───────────────────────────── Maturity ─────────────────────────────


def maturity_profile(total: int, by_year: dict[int, int], surveys: int, crowded: bool = False, today: date | None = None) -> dict:
    """Quantitative reading of how settled a sub-field is, from its publication record alone.

    maturity  0..1  size, age, slowing growth and the existence of surveys all push it up
    momentum  0..1  how fast output is accelerating (recent two years vs. the two before)
    """
    today = today or date.today()
    year = today.year
    # The running year is incomplete; scale it up so December does not look like a slowdown in March.
    elapsed = max(0.25, today.timetuple().tm_yday / 365.0)
    this_year = by_year.get(year, 0) / elapsed
    recent = this_year + by_year.get(year - 1, 0)
    prior = by_year.get(year - 2, 0) + by_year.get(year - 3, 0)
    growth = recent / prior if prior else (float(recent) if recent else 0.0)
    peak = max(by_year.values(), default=0)
    active = [y for y, c in by_year.items() if c >= max(2, 0.03 * peak)]
    age = year - min(active) if active else 0

    volume = min(1.0, math.log10(total + 1) / 4.0)  # 10 → .26, 100 → .50, 1,000 → .75, 10,000 → 1
    slowing = 1.0 if growth < 1.15 else 0.5 if growth < 2.0 else 0.0
    maturity = 0.42 * volume + 0.20 * min(1.0, age / 10.0) + 0.14 * min(1.0, surveys / 3.0) + 0.18 * slowing + (0.06 if crowded else 0.0)
    momentum = max(0.0, min(1.0, math.log2(growth) / 3.0)) if growth > 1 else 0.0
    stage = "emerging" if maturity < 0.32 else "growing" if maturity < 0.5 else "maturing" if maturity < 0.68 else "saturated"
    return {
        "maturity": round(min(1.0, maturity), 3), "momentum": round(momentum, 3), "stage": stage,
        "growth": round(growth, 2) if prior else None, "age_years": age,
    }


def frontier_score(profile: dict, open_points: float, total: int) -> float:
    """Where new work has the best odds: not settled, accelerating, with identified open aspects.
    A sub-field with almost no literature is discounted: it may be a wording artefact, not a frontier."""
    openness = min(1.0, open_points / 4.0)
    score = 0.5 * (1.0 - profile["maturity"]) + 0.25 * profile["momentum"] + 0.25 * openness
    if total < 5:
        score *= 0.6
    return round(score, 3)


# ───────────────────────────── The field ─────────────────────────────


def field_anchors(ctx: RunContext) -> list[str]:
    """`anchors_of` for the run's workspace, worked out once per run."""
    if "field_anchors" not in ctx.notes:
        ctx.notes["field_anchors"] = anchors_of(ctx.db, ctx.wid)
    return ctx.notes["field_anchors"]


def anchors_of(db: Database, wid: str) -> list[str]:
    """The word that ties a paper to this workspace's field ("depth" for monocular depth estimation):
    the term of the field's name that most of the map's papers use. A sub-problem named "metric
    scale" or "domain adaptation" exists in many fields; without this word its search and its size
    are measured across all of science. One word on purpose: with two, a paper matching only the
    looser one ("monocular" person tracking) would pass as part of the field.

    A merged workspace is the exception: it covers several fields and carries the word of each
    (see merge.py), because a single word would set the other fields' papers aside as off-field."""
    ws = db.get_workspace(wid) or {}
    carried = [a for a in (ws.get("config") or {}).get("anchors") or [] if isinstance(a, str) and a.strip()]
    if carried:
        return carried[:4]
    planned = ws.get("queries") or []
    source = (planned[0] if planned else "") or ws.get("query", "")
    usable = lambda t: len(t) > 1 and t not in query_builder.STOPWORDS and t not in _GENERIC  # noqa: E731
    terms = [t for t in dict.fromkeys(query_builder.tokenize(source)) if usable(t)]
    docs = [set(query_builder.tokenize(f"{p['title']} {p['abstract'] or ''}")) for p in db.workspace_papers(wid)]
    # Where the direction was read into parts, the reading names the words of the field itself. The
    # most common word of the first query is often a method word ("generative") that every field shares,
    # and a sub-problem tied to it is still counted across all of science.
    named = [w for w in ((ws.get("config") or {}).get("scope") or {}).get("field_words") or [] if isinstance(w, str) and usable(w)]
    if named and docs:
        used = lambda t: sum(1 for d in docs if t in d or t + "s" in d) / len(docs)  # noqa: E731
        kept = sorted((w for w in named if used(w) >= 0.15), key=lambda w: -used(w))[:3]
        if kept:
            return kept
    anchors = terms[:1]
    if docs:
        share = lambda t: sum(1 for d in docs if t in d or t + "s" in d) / len(docs)  # noqa: E731
        # Only words the map's own papers use: a misspelled direction must not become the anchor.
        anchors = sorted((t for t in terms if share(t) >= 0.25), key=lambda t: -share(t))[:1]
        if not anchors:
            counts: dict[str, int] = {}
            for d in docs:
                for t in d:
                    if usable(t) and t.isalpha() and len(t) > 3:
                        counts[t] = counts.get(t, 0) + 1
            anchors = [t for t, c in sorted(counts.items(), key=lambda kv: -kv[1])[:1] if c / len(docs) >= 0.5]
    return anchors


def _from_reading(db: Database, wid: str) -> bool:
    """Whether the field's words come from a reading of the direction (and not from a merge, where each word is a different field)."""
    cfg = (db.get_workspace(wid) or {}).get("config") or {}
    return bool((cfg.get("scope") or {}).get("field_words")) and not cfg.get("anchors")


def topic_of(ctx: RunContext) -> dict | None:
    """The reading of the workspace's direction (scope.py), when it has one with required parts.

    Without it the scan can only tie a sub-problem to the field's word. With it the scan works inside
    the topic: sub-problems are lines of work about every part, and each is sized and searched there."""
    if "topic" not in ctx.notes:
        cfg = (ctx.db.get_workspace(ctx.wid) or {}).get("config") or {}
        reading = cfg.get("scope") or {}
        # Maps built before learned words were kept apart have them among a part's terms. Take them out
        # again: they widened the search, and here the terms decide what belongs.
        later = {t for r in (cfg.get("search_check") or {}).get("rounds") or [] for t in r.get("new_terms") or []}
        for part in reading.get("parts") or []:
            if later and "learned" not in part and any(t in later for t in part.get("terms") or []):
                part["learned"] = [t for t in part["terms"] if t in later]
                part["terms"] = [t for t in part["terms"] if t not in later] or part["terms"]
        ctx.notes["topic"] = reading if scope_reading.required(reading) and not cfg.get("anchors") else None
    return ctx.notes["topic"]


def on_topic_ids(db: Database, wid: str) -> set[str]:
    """Papers of the map that were judged to be about every part of the direction. The papers they
    cite, and the papers marked adjacent, are in the map as context and are not among them."""
    return {p["id"] for p in db.workspace_papers(wid)
            if p["relevance"] is not None and p["relevance"] >= 0.5 and not (p["added_reason"] or "").startswith("adjacent")
            and (p["role"] in ("seed", "manual") or (p["added_reason"] or "").startswith(("on topic", "cites")))}


def nearest_anchors(anchors: list[str], texts: list[str]) -> list[str]:
    """`anchors` with the one these texts use most first. With one anchor nothing changes; in a merged
    workspace it decides which field's word a query is tied to when it names none."""
    if len(anchors) < 2:
        return anchors
    docs = [set(query_builder.tokenize(t)) for t in texts]
    return sorted(anchors, key=lambda a: -sum(1 for d in docs if a in d or a + "s" in d))


def _has_anchor(tokens: list[str] | set[str], anchors: list[str]) -> bool:
    return any(a in tokens or a + "s" in tokens for a in anchors)


def _anchored(query: str, anchors: list[str], limit: int = 5) -> str:
    """`query` as keywords, with the field's main word added when it names no field of its own."""
    tokens = query_builder.tokenize(query)[:limit]
    if anchors and tokens and not _has_anchor(tokens, anchors):
        tokens = tokens[:limit - 1] + [anchors[0]]
    return " ".join(tokens)


def _field_hit(rec: PaperRecord, anchors: list[str]) -> float:
    """1 when the paper's title is about the field, 0.6 when only its abstract is, 0 when neither."""
    if not anchors:
        return 1.0
    if _has_anchor(set(query_builder.tokenize(rec.title)), anchors):
        return 1.0
    return 0.6 if _has_anchor(set(query_builder.tokenize(rec.abstract or rec.tldr)), anchors) else 0.0


# ───────────────────────────── 1. Decompose ─────────────────────────────


async def decompose(ctx: RunContext) -> list[dict]:
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    anchors = field_anchors(ctx)
    topic = topic_of(ctx)
    core = on_topic_ids(db, wid) if topic else set()
    if topic and len(core) < 3:
        topic, core = None, set()  # too few judged papers to build on: fall back to the whole map
    digest, chosen = _digest(ctx, limit=60, on_topic=core if topic else None)
    if len(chosen) < 8:
        raise LLMError("The map needs at least a handful of papers before it can be decomposed. Build the map first.")
    fewest = 3 if topic else MAX_SUBPROBLEMS - 2
    inside = ""
    if topic:
        parts = "; ".join(f"({i + 1}) {p['name']}" for i, p in enumerate(scope_reading.required(topic)))
        inside = (
            f"How the direction is read: {topic.get('reading', '')}\n"
            f"A paper belongs to it only when it is about every one of: {parts}.\n"
            + (f"Not part of it: {'; '.join(topic['out_of_scope'])}.\n" if topic.get("out_of_scope") else "")
            + f"{len(core)} papers of the map were judged to be about every part and are marked ON TOPIC. The others are background: "
            "what the on-topic papers cite and build on. Most of the map is background, and background papers belong to "
            "neighbouring fields.\n\n"
        )
    result = await ctx.llm.structured(
        "reasoning", LLMSubproblems,
        f"Research direction: {ws.get('query', '')}\n\n{inside}"
        f"Clusters found in the citation graph:\n{_map_overview(db, wid, db.workspace_papers(wid)) or '(not clustered)'}\n\n"
        f"Papers in the map (numbered):\n{digest}\n\n"
        f"Break this {'topic' if topic else 'field'} into {fewest}-{MAX_SUBPROBLEMS} distinct technical sub-problems that researchers actually "
        "work on as separate lines of work (for example, for 3D Gaussian splatting: sparse-view reconstruction, "
        "compression, dynamic scenes, anti-aliasing, relighting). Rules:\n"
        "- A sub-problem is a problem, not a method family and not a venue or an application sector.\n"
        "- Make them non-overlapping and at the same level of granularity; include young lines of work even if only "
        "one or two papers in the map belong to them.\n"
        + ("- Every sub-problem is a line of work INSIDE the topic as it is read above: its papers are about every part. A "
           "neighbouring field is not a sub-problem of this topic, however many background papers the map holds from it, and "
           "neither is anything listed as not part of it. If the background papers suggest a line of work that no ON TOPIC "
           "paper belongs to, leave it out.\n"
           "- Build each sub-problem from the ON TOPIC papers and list those first in paper_ns. A background paper may be listed "
           "with it when the sub-problem's papers build directly on it.\n"
           "- Fewer sub-problems that are all inside the topic are better than the full number padded with neighbours.\n" if topic else "")
        + "- core_query must be the words such papers really use (it is matched literally against titles and "
        "abstracts), so prefer the established term over a paraphrase and do not add generic words.\n"
        + (f"- core_query and alt_queries must each contain a word that ties them to THIS field ({' or '.join(anchors)}): "
           "'metric scale' or 'domain adaptation' alone would be measured across all of science.\n" if anchors else "")
        + "- alt_queries name the same sub-problem in another community's vocabulary.",
        system="You are a senior researcher who knows how this field is organised and what its open fronts are.",
        purpose="frontier_decompose", ctx=ctx.billing, max_tokens=6000,
    )
    subs: list[dict] = []
    seen: set[str] = set()
    outside: list[str] = []
    for item in result.subproblems[:MAX_SUBPROBLEMS]:
        own = [chosen[n - 1] for n in item.paper_ns if 1 <= n <= len(chosen)]
        if topic and not any(p["id"] in core for p in own):
            outside.append(item.name.strip())  # built only from what the topic's papers cite: a neighbour
            continue
        # A query that names no field is tied to the field its own papers belong to.
        mine = nearest_anchors(anchors, [f"{p['title']} {p['abstract'] or ''}" for p in own])
        query = _anchored(item.core_query, mine)
        if not query or query in seen:
            continue
        seen.add(query)
        own.sort(key=lambda p: p["id"] not in core)
        subs.append({
            "id": new_id("s"), "name": item.name.strip(), "definition": item.definition.strip(), "core_query": query,
            "alt_queries": [_anchored(q, mine, limit=6) for q in item.alt_queries if q.strip()][:2],
            "map_paper_ids": [p["id"] for p in own],
        })
    if outside:
        ctx.log(f"Left out {len(outside)} proposed sub-problem{'s' if len(outside) != 1 else ''} with no on-topic paper, as neighbouring fields: "
                + "; ".join(outside) + ".")
    if len(subs) < 2:
        raise LLMError("The model could not split this field into sub-problems. Try again or use a stronger reasoning model.")
    return subs


# ───────────────────────────── 2. Deep-dive ─────────────────────────────


def _as_prior(ctx: RunContext, pid: str, rec: PaperRecord, in_map: set[str], overlap: str = "") -> dict:
    source = "workspace" if pid in in_map else rec.source if rec.source in ("arxiv", "openalex", "semantic_scholar") else "openalex"
    return {"title": rec.title, "url": rec.url, "year": rec.year, "source": source, "paper_id": pid if pid in in_map else None, "overlap": overlap}


async def deep_dive(ctx: RunContext, sub: dict) -> list[tuple[str, PaperRecord]]:
    """Targeted search for one sub-problem. Returns its literature pool (paper_id, record), best first,
    and fills in the size / growth statistics on `sub`."""
    src, db = ctx.sources, ctx.db
    core, alts = sub["core_query"], sub["alt_queries"]
    recent_from = (date.today() - timedelta(days=540)).isoformat()
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.02
    # Where the direction was read into parts, a sub-problem is sized inside the topic: its own words,
    # in papers that name every part. Sized inside the field alone, "borehole modelling" is all of
    # engineering geology, whatever the topic asked for.
    topic = topic_of(ctx)
    field = field_anchors(ctx) if _from_reading(db, ctx.wid) else []
    any_of = field if len(field) > 1 else None
    if topic:
        topic_groups = scope_reading.groups(topic, 10, learned=False)
        count = lambda q: src.oa_year_counts(" ".join(scope_reading.own_words(topic, q)[:4]), groups=topic_groups)  # noqa: E731
    else:
        count = (lambda q: src.oa_year_counts(q, any_of)) if any_of else src.oa_year_counts
    tasks = [count(core), src.oa_search(core, 25), src.arxiv_search(core, 20)]
    if budget_ok:
        tasks.append(src.oa_search(core, 25, from_date=recent_from))  # what the last 18 months added
    tasks += [src.arxiv_search(q, 12) for q in alts[:1]]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    total, by_year = 0, {}
    measured = isinstance(results[0], tuple)
    if measured:
        total, by_year = results[0]
    sub["stats_query"] = core
    if measured and total < 5 and budget_ok:
        # Almost nothing matches the core query literally. That says the wording is off, not that the
        # field is empty: measure with the alternative vocabulary instead before drawing conclusions.
        for alt in alts:
            try:
                alt_total, alt_years = await count(alt)
            except SourceUnavailable:
                break
            if alt_total >= 5:
                total, by_year, sub["stats_query"] = alt_total, alt_years, alt
                break
    pool: dict[str, PaperRecord] = {}
    for res in results[1:]:
        if isinstance(res, SourceUnavailable):
            ctx.log(str(res), "warn")
        elif isinstance(res, list):
            for rec in res:
                pid = db.upsert_paper(rec)
                stored = db.get_paper(pid)
                pool[pid] = db.to_record(stored) if stored else rec
    for pid in sub["map_paper_ids"]:
        stored = db.get_paper(pid)
        if stored:
            pool.setdefault(pid, db.to_record(stored))

    items = list(pool.items())
    lexical = query_builder.lexical_relevance([core, *alts], [rec for _, rec in items])
    this_year = date.today().year
    anchors = field_anchors(ctx)
    own = set(sub["map_paper_ids"])
    scored = sorted(
        zip(items, lexical),
        key=lambda pair: (pair[1] + 0.12 * max(0.0, 1 - (this_year - (pair[0][1].year or this_year - 6)) / 6) + 0.05 * min(1.0, math.log1p(pair[0][1].citation_count) / 8))
        * (0.55 + 0.45 * _field_hit(pair[0][1], anchors)),
        reverse=True,
    )
    ranked = [item for item, score in scored if score >= 0.2] or [item for item, _ in scored]
    inside_topic = 0
    if topic:
        # Inside the topic: judged on topic in the map, or naming every part. A paper one part short is
        # kept only while the sub-problem has too few papers to read anything from.
        core, need = on_topic_ids(db, ctx.wid), len(scope_reading.required(topic))
        named = {pid: scope_reading.parts_named(topic, f"{rec.title} {rec.abstract or rec.tldr}") for pid, rec in ranked}
        inside = [item for item in ranked if item[0] in core or named[item[0]] == need]
        near = [item for item in ranked if item not in inside and named[item[0]] >= need - 1 and need > 1]
        # A sub-problem is read from its own papers. A paper one part short is a neighbour's paper, and a
        # gap read from it is the neighbour's gap, so it is used only to reach the three papers an
        # assessment needs, and a gap that rests on it alone is kept as a lead (see `_demote_outside`).
        kept = inside if len(inside) >= MIN_INSIDE else inside + near[: MIN_INSIDE - len(inside)]
        if kept:
            sub["off_field"] = len(ranked) - len(kept)
            ranked, inside_topic = kept, len(inside)
            sub["inside"] = len(inside)
            sub["thin"] = len(inside) < THIN_SUBPROBLEM
            ctx.notes.setdefault("inside_titles", {})[sub.get("id")] = {query_builder_title(rec.title) for _, rec in inside}
    else:
        # A keyword search for the sub-problem also returns its namesakes in other fields. They do not belong here.
        in_field = [item for item in ranked if item[0] in own or _field_hit(item[1], anchors) > 0]
        if len(in_field) >= 6:
            sub["off_field"] = len(ranked) - len(in_field)
            ranked = in_field
    # A count this small next to a sizeable search pool is a failed measurement, not a tiny field.
    reliable = measured and (total >= 5 or len(ranked) < 8)
    if topic and measured:
        # Counted inside the topic, a small number is the answer. It is at least the papers found there.
        total, reliable = max(total, inside_topic), True
    sub["total_papers"] = total if reliable else None
    sub["by_year"] = {str(y): c for y, c in sorted(by_year.items()) if this_year - 9 <= y <= this_year} if reliable else {}
    sub["surveys"] = sum(1 for _, rec in ranked[:40] if _SURVEY.search(rec.title))
    sub["pool_size"] = len(ranked)
    return ranked


# ───────────────────────────── 3. Read what the authors say is still open ─────────────────────────────


def _listed(pool: list[tuple[str, PaperRecord]]) -> list[tuple[str, PaperRecord]]:
    """The papers one assessment sees, oldest first so that later work can be read as answering earlier work."""
    return sorted(pool[:LISTED], key=lambda item: item[1].year or 0)


def fulltext_targets(ctx: RunContext, pools: dict[str, list[tuple[str, PaperRecord]]]) -> list[str]:
    """Papers to fetch so that each sub-problem's newest key papers can be read in full."""
    targets: list[str] = []
    for pool in pools.values():
        have = 0
        for pid, rec in sorted(pool[:LISTED], key=lambda item: -(item[1].year or 0)):
            if have >= FULLTEXT_PER_SUBPROBLEM:
                break
            paper = ctx.db.get_paper(pid) or {}
            if paper.get("pdf_status") == "parsed":
                have += 1
            elif paper.get("pdf_status") == "none" and (paper.get("arxiv_id") or paper.get("pdf_url")):
                have += 1
                targets.append(pid)
    return list(dict.fromkeys(targets))


def _evidence(ctx: RunContext, listed: list[tuple[str, PaperRecord]], rows: dict[str, dict]) -> tuple[str, list[dict]]:
    """The numbered evidence block for one sub-problem, and per paper what it was built from."""
    blocks: list[str] = []
    meta: list[dict] = []
    for i, (pid, rec) in enumerate(listed):
        paper = ctx.db.get_paper(pid) or {}
        passages = ""
        if paper.get("pdf_status") == "parsed":
            passages = pdf_extractor.open_problem_passages(pdf_extractor.read_markdown(pid))
        row = rows.get(pid) or {}
        stated = ""
        if row.get("source") in ("fulltext", "manual"):
            stated = " ".join(f"{label}: {row[key].strip()}" for label, key in (("Limitations", "limitations"), ("Future work", "future_work")) if (row.get(key) or "").strip())[:600]
        abstract = (rec.abstract or rec.tldr or "No abstract available.").strip()
        fulltext = "\n".join(x for x in (passages, stated) if x)
        head = f"[{i + 1}] {rec.title} ({rec.year or 'n.d.'}) — {'full text read' if fulltext else 'abstract only'}"
        if fulltext:
            blocks.append(f"{head}\n  What it does (abstract): {abstract[:700]}\n  What its authors say it leaves open (from the end of the paper):\n  {fulltext}")
        else:
            blocks.append(f"{head}\n  Abstract: {abstract[:1100]}")
        meta.append({"fulltext": fulltext, "abstract": abstract})
    return "\n\n".join(blocks), meta


def _citation_notes(ctx: RunContext, listed: list[tuple[str, PaperRecord]], limit: int = 8) -> str:
    """How the listed papers judge each other, from the sentences in which one cites another."""
    number = {pid: i + 1 for i, (pid, _) in enumerate(listed)}
    lines = []
    edges = [e for e in ctx.db.edges(ctx.wid) if e["src"] in number and e["dst"] in number
             and e["stance"] in ("contrasting", "extending") and (e["confidence"] or 0) >= 0.5 and e["contexts"]]
    for e in sorted(edges, key=lambda e: (e["stance"] != "contrasting", -(e["confidence"] or 0)))[:limit]:
        verb = "criticises" if e["stance"] == "contrasting" else "builds on"
        sentence = re.sub(r"\s+", " ", e["contexts"][0])[:280]
        lines.append(f"- [{number[e['src']]}] {verb} [{number[e['dst']]}]: “{sentence}”")
    return "\n".join(lines)


def _closest_solved(point: str, solved: list[dict], threshold: float = 0.5) -> dict | None:
    """A solved aspect worded so much like an open point that the two could be read as contradicting each other."""
    words = {t for t in query_builder.tokenize(point) if t not in query_builder.STOPWORDS and len(t) > 2}
    best, best_score = None, threshold
    for item in solved:
        other = {t for t in query_builder.tokenize(item["point"]) if t not in query_builder.STOPWORDS and len(t) > 2}
        score = len(words & other) / max(1, min(len(words), len(other)))
        if score >= best_score:
            best, best_score = item, score
    return best


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _quote_found(quote: str, text: str) -> bool:
    """True when the quoted words really occur in the evidence (exactly, or nearly so after line-break damage)."""
    q, t = _norm(quote), _norm(text)
    if len(q) < 12 or not t:
        return False
    if q in t:
        return True
    words = q.split()
    grams = [" ".join(words[i:i + 4]) for i in range(max(1, len(words) - 3))]
    return sum(g in t for g in grams) / len(grams) >= 0.7


# ───────────────────────────── 4. Assess ─────────────────────────────


async def assess(ctx: RunContext, sub: dict, pool: list[tuple[str, PaperRecord]]) -> None:
    """What is solved and what is open in one sub-problem, judged from its own literature."""
    in_map = {p["id"] for p in ctx.db.workspace_papers(ctx.wid, include_hidden=True)}
    listed = _listed(pool)
    sub["summary"], sub["solved"], sub["open"], sub["ruled_out"], crowded = "", [], [], [], False
    sub["evidence"] = {"papers": len(listed), "fulltext": 0}
    if len(listed) >= 3:
        evidence, meta = _evidence(ctx, listed, ctx.db.matrix_rows(ctx.wid))
        sub["evidence"]["fulltext"] = sum(1 for m in meta if m["fulltext"])
        by_year = ", ".join(f"{y}: {c}" for y, c in sub["by_year"].items()) or "unknown"
        notes = _citation_notes(ctx, listed)
        ws = ctx.db.get_workspace(ctx.wid) or {}
        field = ((ws.get("queries") or [""])[0] or ws.get("query", "")).strip()
        try:
            result = await ctx.llm.structured(
                "gaps", LLMSubfieldAssessment,
                f"Field: {field}\nSub-problem of that field: {sub['name']}\nDefinition: {sub['definition']}\n"
                f"Papers whose title or abstract match “{sub['core_query']}”: {sub['total_papers'] if sub['total_papers'] is not None else 'unknown'} "
                f"(per year — {by_year}).\n\n"
                "Its most relevant papers, numbered, OLDEST FIRST. Where a paper is marked “full text read”, the passages are "
                "its authors' own words from the end of the paper (limitations, failure cases, future work). Where it is "
                f"marked “abstract only”, the abstract is all you have.\n\n{evidence}\n\n"
                + (f"How these papers judge each other, from the sentences in which one cites another:\n{notes}\n\n" if notes else "")
                + "Assess the state of this sub-problem from this evidence only.\n"
                "- solved: aspects where the listed work reports convincing results; name the aspect, not the paper, and say in which "
                "regime it is solved (offline or streaming, which data, which scale), so that it cannot be read as covering more.\n"
                f"- open: at most {MAX_OPEN} aspects that are still open AFTER the newest listed work. What counts, strongest first:\n"
                "    limitation — a paper says it about ITS OWN method, or reports a failure case of its own method;\n"
                "    future_work — authors name it as left for later;\n"
                "    assumption — something every listed paper assumes, skips or never measures;\n"
                "    tradeoff — separate branches each fix one failure with a different add-on and nothing reconciles them;\n"
                "    unexplored — a setting or condition nobody here attempts.\n"
                "  Rules for open points:\n"
                "  · An abstract that says earlier methods fail at something is stating its MOTIVATION: that paper goes on to "
                "address it. Never list it as open; if anything it belongs under solved.\n"
                "  · A limitation stated by an older paper is open only if no later listed paper addresses it. If one does, it is solved.\n"
                "  · Prefer points backed by full text over points backed by an abstract.\n"
                "  · Be specific (a condition, a scale, a data regime, a guarantee), never generic ('more evaluation').\n"
                "  · List each bottleneck ONCE. If it shows up from two angles (a paper's future-work remark and a trade-off, or two "
                "papers saying it differently), write one point, pick the basis that fits best and put the other papers under also.\n"
                "  · A point must be about this sub-problem within the field. Skip what only concerns another field. A paper that "
                "applies the field's methods to one narrow domain (one medical procedure, one device) speaks for that domain only.\n"
                "  · n is the paper whose own text states the point, and quote copies those words exactly.\n"
                "  · also: OTHER listed papers whose own text states or shows the same problem, each with its words copied exactly. "
                "Do not list a paper because its topic is similar: without its words it does not count.\n"
                "  · If no paper's text states the point and you list it because none of the listed papers does it, set n to 0, leave "
                "quote empty, use basis assumption, tradeoff or unexplored, and word it as an absence ('No listed paper ...'). "
                "Never word such a point as a limitation that someone reported.\n"
                "  · solved_k and differs: for each open point, find the closest aspect in your own solved list and say what the open "
                "point needs that it does not deliver. If you cannot name a difference, the point is not open: leave it out.\n"
                "  · check_queries are what you would type to find a paper that has ALREADY solved the point.\n"
                "- crowded: true if many of these papers are near-identical incremental variants.\n"
                "Cite the supporting paper number for each solved point where one exists.",
                system="You are a meticulous area chair summarising the state of a sub-field. Report what the evidence shows, not what is fashionable, "
                       "and never mistake a paper's motivation for an open problem.",
                purpose="frontier_assess", ctx=ctx.billing, max_tokens=5000,
            )
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Could not assess “{sub['name']}”: {exc}", "warn")
            result = None
        if result is not None:
            def ref(n: int) -> dict | None:
                return _as_prior(ctx, *listed[n - 1], in_map) if 1 <= n <= len(listed) else None

            sub["summary"] = result.summary.strip()
            solved_at: dict[int, dict] = {}  # position in the model's own list → the stored solved point
            for k, p in enumerate(result.solved, start=1):
                if p.point.strip() and len(sub["solved"]) < 6:
                    solved_at[k] = {"point": p.point.strip(), "paper": ref(p.n), "source_id": listed[p.n - 1][0] if 1 <= p.n <= len(listed) else None}
                    sub["solved"].append(solved_at[k])

            def stated(n: int, quote: str) -> tuple[str, str] | None:
                """(the quote, where it was read) when paper n's own text really contains those words."""
                quote = re.sub(r"\s+", " ", quote).strip().strip("\"“”")
                if not quote or not 1 <= n <= len(listed):
                    return None
                if _quote_found(quote, meta[n - 1]["fulltext"]):
                    return quote[:320], "fulltext"
                return (quote[:320], "abstract") if _quote_found(quote, meta[n - 1]["abstract"]) else None

            for p in result.open:
                if not p.point.strip() or len(sub["open"]) >= MAX_OPEN:
                    continue
                # Who says so? Only papers whose own words were found in their text count.
                voices: list[tuple[int, str, str]] = []
                for n, quote in [(p.n, p.quote), *((a.n, a.quote) for a in p.also)]:
                    found = stated(n, quote)
                    if found and all(n != v[0] for v in voices) and len(voices) < 4:
                        voices.append((n, *found))
                basis = p.basis
                if voices:
                    n, quote, grounded = voices[0]
                    support = "corroborated" if len(voices) > 1 else "single"
                else:  # nobody states it: the model did not find it in the papers it read
                    n, quote, grounded, support = 0, "", "set", "inferred"
                    basis = basis if basis in ("assumption", "tradeoff", "unexplored") else "unexplored"
                near = solved_at.get(p.solved_k) or _closest_solved(p.point, sub["solved"])
                pointed_at = ref(p.n) if not voices and 1 <= p.n <= len(listed) else None
                sub["open"].append({
                    "point": p.point.strip(), "paper": ref(n), "basis": basis, "quote": quote, "grounded": grounded,
                    "support": support, "scope": "specific" if support == "single" else "field",
                    "also_in": [{**ref(m), "quote": q} for m, q, _ in voices[1:]],
                    # The model named a paper, but the words it quoted are not in that paper's text.
                    "unverified_source": pointed_at,
                    "near_solved": {"point": near["point"], "paper": near["paper"],
                                    "differs": p.differs.strip() if near is solved_at.get(p.solved_k) else ""} if near else None,
                    "queries": [" ".join(query_builder.tokenize(q)[:7]) for q in p.check_queries if q.strip()][:2],
                    "source_id": listed[n - 1][0] if voices else None,
                    "check": {"status": "unchecked", "screened": 0, "note": "", "closest": [], "thin": False},
                })
            # Strongest evidence first: said by several papers, said by one, said by none.
            sub["open"].sort(key=lambda pt: _SUPPORT_ORDER.index(pt["support"]))
            crowded = result.crowded
    sub["crowded"] = crowded
    sub["pool_ids"] = [pid for pid, _ in pool[:40]]  # lets the checks be run again later without repeating the scan
    sub["key_papers"] = [_as_prior(ctx, pid, rec, in_map) for pid, rec in pool[:6]]
    sub["is_frontier"] = False


# ───────────────────────────── Merge points that say the same thing ─────────────────────────────

_SUPPORT_ORDER = ("corroborated", "single", "inferred")


def query_builder_title(title: str) -> str:
    return " ".join(query_builder.tokenize(title))


def _demote_outside(ctx: RunContext, sub: dict) -> int:
    """In a sub-problem padded with a neighbour's papers, a gap that only those papers state is the
    neighbour's gap. It stays, as a lead stated by one paper, and says where it came from."""
    inside = (ctx.notes.get("inside_titles") or {}).get(sub.get("id"))
    if inside is None:
        return 0
    moved = 0
    for pt in sub["open"]:
        stating = [query_builder_title(t) for t, _ in _stating(pt)]
        if stating and not any(t in inside for t in stating):
            pt["support"], pt["scope"], pt["outside"] = "single", "specific", True
            moved += 1
    if moved:
        sub["open"].sort(key=lambda pt: (_SUPPORT_ORDER.index(pt["support"]), bool(pt.get("outside"))))  # the sub-problem's own leads first
    return moved


async def merge_across(ctx: RunContext, subs: list[dict]) -> int:
    """Fold a bottleneck that several sub-problems list into one gap, kept where it is best supported.

    One paper often belongs to two lines of work, and its limitation is then read off in both. Listed
    twice it looks like two gaps and is checked twice. It is kept once, with every paper and quote of
    its copies, and says which other sub-problems it applies to. Returns how many copies went away."""
    flat = [(si, pi) for si, sub in enumerate(subs) for pi in range(len(sub["open"]))]
    points = [subs[si]["open"][pi] for si, pi in flat]
    pairs = [(i, j) for i, j in duplicate_candidates(points) if flat[i][0] != flat[j][0]]
    if not pairs:
        return 0
    worth = sorted({i for pair in pairs for i in pair})
    number = {i: n for n, i in enumerate(worth, start=1)}
    lines = []
    for i in worth:
        pt = points[i]
        said = "; ".join(f"“{q}” ({t[:70]})" if q else t[:70] for t, q in _stating(pt)) or "no paper states it"
        lines.append(f"[{number[i]}] under “{subs[flat[i][0]]['name']}”: {pt['point']}\n    evidence: {said}")
    try:
        result = await ctx.llm.structured(
            "gaps", LLMDuplicates,
            "These open points were drawn from different sub-problems of one research topic. A paper can belong to two "
            "sub-problems, and its limitation is then listed under both.\n\n" + "\n".join(lines)
            + "\n\nPairs worth a look: " + ", ".join(f"{number[i]} & {number[j]}" for i, j in pairs) + ".\n\n"
            "Two points are the same only if solving one would solve the other. The same kind of weakness in two different "
            "settings (no field validation of method A, no field validation of method B) is NOT the same. Group only points "
            "that are the same and give one sentence that states the bottleneck once; leave every other point out. Return no "
            "groups if none are the same.",
            system="You are a careful editor removing repetition from a research summary. Merging two different problems loses one of them, so merge only when sure.",
            purpose="frontier_merge_across", ctx=ctx.billing, max_tokens=1800,
        )
    except BudgetExceeded:
        raise
    except LLMError as exc:
        ctx.log(f"Could not look for gaps repeated across sub-problems: {exc}", "warn")
        return 0
    by_number = {n: i for i, n in number.items()}
    taken: set[int] = set()
    gone = 0
    for group in result.groups:
        members = [by_number[n] for n in dict.fromkeys(group.members) if n in by_number and by_number[n] not in taken]
        if len({flat[i][0] for i in members}) < 2:
            continue
        taken.update(members)
        # Home: the sub-problem whose copy is best supported, then the one with more papers of its own.
        home = min(members, key=lambda i: (_SUPPORT_ORDER.index(points[i]["support"]), -(subs[flat[i][0]].get("inside") or subs[flat[i][0]].get("pool_size") or 0)))
        merged = _merge([points[i] for i in members], group.merged)
        merged.pop("outside", None)
        others = [subs[flat[i][0]] for i in members if flat[i][0] != flat[home][0]]
        merged["also_under"] = list(dict.fromkeys(o["name"] for o in others))
        home_sub = subs[flat[home][0]]
        for i in members:
            sub = subs[flat[i][0]]
            sub["open"] = [pt for pt in sub["open"] if pt is not points[i]]
            if sub is not home_sub:
                sub.setdefault("listed_elsewhere", []).append({"point": merged["point"], "under": home_sub["name"]})
                gone += 1
        gone += sum(1 for i in members if subs[flat[i][0]] is home_sub) - 1
        home_sub["open"].append(merged)
        home_sub["open"].sort(key=lambda pt: _SUPPORT_ORDER.index(pt["support"]))
    return gone


def _content_words(text: str) -> set[str]:
    return {t for t in query_builder.tokenize(text) if t not in query_builder.STOPWORDS and len(t) > 2}


def _stating(pt: dict) -> list[tuple[str, str]]:
    """(paper title, quote) for every paper that states the point, its main paper first."""
    out = [(pt["paper"]["title"], pt.get("quote", ""))] if pt.get("paper") else []
    return out + [(a["title"], a.get("quote", "")) for a in pt.get("also_in") or []]


def duplicate_candidates(points: list[dict]) -> list[tuple[int, int]]:
    """Pairs that could be one bottleneck stated twice: they rest on a common paper, or share most
    of their wording. Sharing a paper is not enough to merge (one paper can have two different
    limitations), so these are only the pairs worth asking about."""
    pairs = []
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            a, b = points[i], points[j]
            papers = {t for t, _ in _stating(a)} & {t for t, _ in _stating(b)}
            wa, wb = _content_words(a["point"]), _content_words(b["point"])
            if papers or len(wa & wb) / max(1, min(len(wa), len(wb))) >= 0.5:
                pairs.append((i, j))
    return pairs


def _merge(members: list[dict], wording: str) -> dict:
    """One point from several that state the same bottleneck. Nothing is lost: every paper, every
    quote and every label of the members is kept on the merged point."""
    members = sorted(members, key=lambda pt: _SUPPORT_ORDER.index(pt["support"]))
    base = dict(members[0])
    quotes: dict[str, list[str]] = {}   # paper title → its quotes, in order of first mention
    refs: dict[str, dict] = {}
    for pt in members:
        if pt.get("paper"):
            refs.setdefault(pt["paper"]["title"], pt["paper"])
        for a in pt.get("also_in") or []:
            refs.setdefault(a["title"], {k: v for k, v in a.items() if k != "quote"})
        for title, quote in _stating(pt):
            kept = quotes.setdefault(title, [])
            if quote and quote not in kept:
                kept.append(quote)
    main = base["paper"]["title"] if base.get("paper") else None
    if main:
        base["quote"] = (quotes[main] or [""])[0]
        base["more_quotes"] = quotes[main][1:3]
    base["also_in"] = [{**refs[t], "quote": (quotes[t] or [""])[0]} for t in quotes if t != main][:3]
    base["support"] = "corroborated" if len(quotes) > 1 else "single" if quotes else "inferred"
    base["scope"] = "specific" if base["support"] == "single" else "field"
    base["point"] = wording.strip() or base["point"]
    base["also_basis"] = [b for b in dict.fromkeys(pt["basis"] for pt in members) if b != base["basis"]]
    base["merged_from"] = [pt["point"] for pt in members]
    # One query from each angle: the angles are what made the same bottleneck look like two.
    firsts = [pt["queries"][0] for pt in members if pt.get("queries")]
    base["queries"] = list(dict.fromkeys(firsts + [q for pt in members for q in pt.get("queries") or []]))[:2]
    base["near_solved"] = next((pt["near_solved"] for pt in members if pt.get("near_solved")), None)
    return base


async def merge_duplicates(ctx: RunContext, sub: dict) -> int:
    """Fold open points that state the same bottleneck into one, before they are checked. Returns how many points went away."""
    points = sub["open"]
    pairs = duplicate_candidates(points)
    if not pairs:
        return 0
    lines = []
    for i, pt in enumerate(points, start=1):
        said = "; ".join(f"“{q}” ({t[:70]})" if q else t[:70] for t, q in _stating(pt)) or "no paper states it"
        lines.append(f"[{i}] ({pt['basis'].replace('_', ' ')}) {pt['point']}\n    evidence: {said}")
    try:
        result = await ctx.llm.structured(
            "gaps", LLMDuplicates,
            f"Sub-problem: {sub['name']}\n\nThese open points were drawn from its papers. The same bottleneck may be listed twice, "
            "seen from two angles (once as a paper's future work and once as a trade-off, for example).\n\n"
            + "\n".join(lines)
            + "\n\nPairs worth a look: " + ", ".join(f"{i + 1} & {j + 1}" for i, j in pairs) + ".\n\n"
            "Two points are the same only if solving one would solve the other. Two different limitations of the same paper are "
            "NOT the same, and neither are a problem and one of its special cases. Group only points that are the same and "
            "give one sentence that states the bottleneck once; leave every other point out. Return no groups if none are the same.",
            system="You are a careful editor removing repetition from a research summary. Merging two different problems loses one of them, so merge only when sure.",
            purpose="frontier_merge", ctx=ctx.billing, max_tokens=1500,
        )
    except BudgetExceeded:
        raise
    except LLMError as exc:
        ctx.log(f"Could not look for repeated gaps in “{sub['name']}”: {exc}", "warn")
        return 0
    worth = {i for pair in pairs for i in pair}
    taken: set[int] = set()
    merged: dict[int, dict] = {}  # position of a group's first member → the merged point
    for group in result.groups:
        members = [n - 1 for n in dict.fromkeys(group.members) if 1 <= n <= len(points) and n - 1 in worth and n - 1 not in taken]
        if len(members) < 2:
            continue
        taken.update(members)
        merged[min(members)] = _merge([points[i] for i in members], group.merged)
    if not merged:
        return 0
    sub["open"] = [merged.get(i, pt) for i, pt in enumerate(points) if i in merged or i not in taken]
    sub["open"].sort(key=lambda pt: _SUPPORT_ORDER.index(pt["support"]))
    return len(points) - len(sub["open"])


def score(sub: dict, pool: list[tuple[str, PaperRecord]]) -> None:
    """Maturity and frontier score, from the publication record and the open points that survived the check."""
    if sub["total_papers"] is None:
        # No reliable size: estimate from the papers the deep-dive actually found.
        found_years: dict[int, int] = {}
        for _, rec in pool:
            if rec.year:
                found_years[rec.year] = found_years.get(rec.year, 0) + 1
        profile = maturity_profile(len(pool), found_years, sub["surveys"], sub["crowded"])
    else:
        profile = maturity_profile(sub["total_papers"], {int(y): c for y, c in sub["by_year"].items()}, sub["surveys"], sub["crowded"])
    sub.update(profile)
    # A gap several papers state says more about where the field is open than one paper's remark or an inference.
    openness = sum(1.0 if pt.get("support") == "corroborated" else 0.5 for pt in sub["open"])
    sub["frontier_score"] = frontier_score(profile, openness, sub["total_papers"] if sub["total_papers"] is not None else len(pool))
    if sub["total_papers"] is None:
        sub["frontier_score"] = round(sub["frontier_score"] * 0.85, 3)  # an estimate deserves less confidence than a measurement
    if sub.get("thin"):
        sub["frontier_score"] = round(sub["frontier_score"] * 0.7, 3)  # two papers do not make a front


# ───────────────────────────── 5. Verify ─────────────────────────────

_VERIFY_SYSTEM = (
    "You are checking whether a claimed open problem is really still open. Your job is to refute the claim if the evidence allows. "
    "Be literal about what each abstract says it does: a paper 'solves' the claim only if it does the specific thing "
    "claimed to be missing, under the stated conditions; work on the same topic that does not do that is 'adjacent'. "
    "Do not be charitable to the claim, and do not refute it with a paper that merely sounds related."
)
_BASIS_TEXT = {
    "limitation": "stated as a limitation of its own method by", "future_work": "named as future work by",
    "assumption": "an assumption shared by the papers of this sub-field", "tradeoff": "an unreconciled trade-off between branches of this sub-field",
    "unexplored": "a setting no paper in this sub-field was seen to attempt",
}


async def _search_solvers(ctx: RunContext, queries: list[str], since_year: int | None, *, arxiv: bool) -> dict[str, PaperRecord]:
    """Candidates that might already do the thing.

    A solver rarely uses every word of the query, and both indexes match words literally, so arXiv
    is asked for any-word matches ranked by relevance (one request: it allows one every three
    seconds). OpenAlex gets the first query restricted to work published since the paper that stated
    the problem, which is where a fix would be, and the second query, the neighbouring field's
    wording, without a date. Too few results never count as "still open": the search is widened."""
    src = ctx.sources
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.03
    budget_ok = budget_ok and not getattr(src, "oa_disabled", False)
    trouble: set[str] = ctx.notes.setdefault("search_trouble", set())
    if not budget_ok:
        trouble.add("openalex_budget")
    tasks = []
    if arxiv or not budget_ok:
        tasks.append(src.arxiv_search(queries[0], 12, any_term=True))
    if budget_ok:
        tasks.append(src.oa_search(queries[0], 12, from_date=f"{since_year}-01-01" if since_year else None))
        tasks += [src.oa_search(q, 12) for q in queries[1:2]]
    found: dict[str, PaperRecord] = {}

    def take(results: list) -> None:
        for res in results:
            if isinstance(res, SourceUnavailable):
                trouble.add("openalex_budget" if "budget" in str(res).lower() else "openalex_down")
                if not ctx.notes.get("verify_source_warned"):
                    ctx.notes["verify_source_warned"] = True
                    ctx.log(f"A paper index stopped answering during the checks, so some are thinner than they should be: {res}", "warn")
            elif isinstance(res, list):
                for rec in res:
                    pid = ctx.db.upsert_paper(rec)
                    if pid not in found or len(rec.abstract) > len(found[pid].abstract):
                        found[pid] = rec

    take(await asyncio.gather(*tasks, return_exceptions=True))
    if len(found) < 10:
        widened = [src.oa_search(q, 15, any_term=True) for q in queries[:2]] if budget_ok else [src.arxiv_search(q, 12, any_term=True) for q in queries[1:2]]
        take(await asyncio.gather(*widened, return_exceptions=True))
    if getattr(src, "_arxiv_failures", 0) >= 3:
        trouble.add("arxiv_down")
    return found


async def verify_point(ctx: RunContext, sub: dict, pt: dict, pool: list[tuple[str, PaperRecord]]) -> dict | None:
    """Look for work that already solves `pt`. Updates its check in place (and narrows its wording when
    part of it is done). Returns the solving paper when the point turns out not to be open."""
    workspace = ctx.db.workspace_papers(ctx.wid, include_hidden=True)
    in_map = {p["id"] for p in workspace}
    source_id = pt.get("source_id")
    source_title = (pt.get("paper") or {}).get("title")
    since = (pt.get("paper") or {}).get("year")
    queries = [q for q in pt.get("queries") or [] if q] or [" ".join(query_builder.tokenize(pt["point"])[:6])]
    origin = _BASIS_TEXT.get(pt.get("basis", ""), "reported for this sub-field")
    if pt.get("paper"):
        origin += f" “{pt['paper']['title']}” ({pt['paper'].get('year') or 'n.d.'})" if pt["basis"] in ("limitation", "future_work") else ""
    screened: dict[str, PaperRecord] = {}
    closest: dict[str, dict] = {}
    check = pt["check"]
    check["queries"] = list(queries)
    solved_by = None
    pool_records = dict(pool)
    # Papers behind the solved aspects that read most like this point (paper id → the aspect it is credited with).
    words = set(query_builder.tokenize(pt["point"])) - query_builder.STOPWORDS
    near = (pt.get("near_solved") or {}).get("point")
    ranked_solved = sorted((item for item in sub["solved"] if item.get("source_id")),
                           key=lambda item: (item["point"] != near, -len(words & set(query_builder.tokenize(item["point"])))))
    claimed: dict[str, str] = {}
    for item in ranked_solved:
        if len(claimed) < 3:
            claimed.setdefault(item["source_id"], item["point"])
    external = 0  # candidates that came from a search, as opposed to papers the scan already had
    specific = pt.get("scope") == "specific"
    for round_no in (1, 2):
        found = await _search_solvers(ctx, queries, since, arxiv=round_no == 1)
        found = {pid: rec for pid, rec in found.items() if pid != source_id and rec.title != source_title}  # a paper never refutes its own limitation
        external += sum(1 for pid in found if pid not in screened)
        if round_no == 1:
            # The sub-problem's own literature and the map are where a solver is most likely to be
            # hiding, and they cost nothing to read. They also keep a check alive when an index is down.
            local = _rank_by_similarity(pt["point"], pool, 8) + _rank_by_similarity(pt["point"], [(p["id"], Database.to_record(p)) for p in workspace if not p["hidden"]], 6)
            for pid, rec in local:
                if pid != source_id and rec.title != source_title:
                    found.setdefault(pid, rec)
        fresh = [(pid, rec) for pid, rec in found.items() if pid not in screened and pid != source_id]
        # The scan's own "already solved" list is the first thing an open point must survive.
        first = [(pid, pool_records[pid]) for pid in claimed if pid in pool_records and pid not in screened and pid != source_id] if round_no == 1 else []
        rest = [item for item in fresh if item[0] not in {pid for pid, _ in first}]
        listed = first + _rank_by_similarity(f"{pt['point']} {' '.join(queries)}", rest, 14 - len(first))
        solved_note = "".join(f"- result {i + 1} is credited with: {claimed[pid]}\n" for i, (pid, _) in enumerate(first))
        if not listed:
            if round_no == 1:
                check.update(status="unchecked", note="The search returned nothing to check this against.")
            break
        for pid, rec in listed:
            screened[pid] = rec
        result = await ctx.llm.structured(
            "gaps", LLMPointCheck,
            f"Claimed open problem in the sub-field “{sub['name']}”:\n<claim>{pt['point']}</claim>\nWhere the claim comes from: {origin}.\n\n"
            f"Results of a search for work that already does this (numbered):\n{_listing(listed, 620)}\n\n"
            + (f"The same analysis lists these aspects of the sub-field as ALREADY SOLVED. Check the claim against them first:\n{solved_note}"
               "If one of them covers the claim, the verdict is 'addressed'. If it covers the claim only in another regime (offline but "
               "not streaming, one dataset but not another), list it in findings as 'partial' and say in its note exactly which regime "
               "is solved and which is not.\n\n" if solved_note else "")
            + "Decide:\n"
            "- 'addressed' if a result does what the claim says is not done (give its number in solver_n);\n"
            "- 'partially_addressed' if results cover part of it; then rewrite the claim in residual so that it covers only "
            "what is still not done, keeping it specific;\n"
            "- 'open' if nothing here does it.\n"
            + ("This claim is a limitation of one method. If another approach in the results reaches the same goal without that "
               "limitation, the verdict is 'addressed': the field already has a way around it.\n" if specific else "")
            + "List in findings only the results that solve or partly address the claim, with one line on exactly what they do. "
            "If a solving paper could plausibly exist under vocabulary this search did not use (another community's name for "
            "the same thing), give one followup_query; otherwise leave it empty.",
            system=_VERIFY_SYSTEM, purpose="frontier_verify", ctx=ctx.billing, max_tokens=2500,
        )
        for f in result.findings:
            if 1 <= f.n <= len(listed) and f.relation in ("solves", "partial"):
                pid, rec = listed[f.n - 1]
                closest[pid] = _as_prior(ctx, pid, rec, in_map, f.note.strip())
        check.update(status="open", screened=len(screened), note=result.note.strip())
        if result.verdict == "addressed":
            n = result.solver_n if 1 <= result.solver_n <= len(listed) else next((f.n for f in result.findings if f.relation == "solves" and 1 <= f.n <= len(listed)), 0)
            if n:
                pid, rec = listed[n - 1]
                solved_by = closest.get(pid) or _as_prior(ctx, pid, rec, in_map, result.note.strip())
                break
            # "Addressed" without a paper to point at is not evidence: the point stays, and we keep looking.
        elif result.verdict == "partially_addressed" and len(result.residual.strip()) > 30:
            pt["original"] = pt.get("original") or pt["point"]
            pt["point"] = result.residual.strip()
            check["status"] = "narrowed"
        followup = " ".join(query_builder.tokenize(result.followup_query)[:7])
        if round_no == 2 or not followup or followup in queries:
            break
        queries = [followup]
        check["queries"].append(followup)
    check["closest"] = sorted(closest.values(), key=lambda p: p["overlap"] == "")[:3]
    # What separates the point from the solved aspect next to it, in the checker's words when the assessment gave none.
    if pt.get("near_solved") and not pt["near_solved"]["differs"]:
        credited = next((pid for pid, aspect in claimed.items() if aspect == pt["near_solved"]["point"]), None)
        pt["near_solved"]["differs"] = (closest.get(credited) or {}).get("overlap", "")
    # "Nothing found" means little when little was read, or when no search result came back at all.
    check["thin"] = check["status"] != "unchecked" and not solved_by and (len(screened) < THIN_CHECK or external == 0)
    return solved_by


async def verify(ctx: RunContext, subs: list[dict], pools: dict[str, list[tuple[str, PaperRecord]]],
                 selected=lambda pt: True, progress: tuple[float, float] = (0.55, 0.88)) -> dict:
    """Check the selected open points of every sub-problem; move the ones that are already solved to `ruled_out`."""
    stats = {"checked": 0, "narrowed": 0, "ruled_out": 0, "unchecked": 0, "thin": 0, "points": 0}
    gate = asyncio.Semaphore(6)
    out_of_budget = False
    todo = [(s, pt) for s in subs for pt in s["open"] if selected(pt)]
    done = 0
    ctx.notes["search_trouble"] = set()

    async def one(sub: dict, pt: dict) -> None:
        nonlocal out_of_budget, done
        async with gate:
            solved_by = None
            if not out_of_budget:
                try:
                    solved_by = await verify_point(ctx, sub, pt, pools[sub["id"]])
                except BudgetExceeded:
                    out_of_budget = True
                    pt["check"].update(status="unchecked", note="Not checked: the run reached its spending limit.")
                except (LLMError, SourceUnavailable) as exc:
                    pt["check"].update(status="unchecked", note=f"The check failed: {str(exc)[:140]}")
            else:
                pt["check"].update(status="unchecked", note="Not checked: the run reached its spending limit.")
            pt["solved_by"] = solved_by
            pt["checked_now"] = True
            done += 1
            ctx.progress("Checking each open point against the literature", progress[0] + (progress[1] - progress[0]) * done / len(todo))

    await asyncio.gather(*(one(s, pt) for s, pt in todo))
    stats["points"] = len(todo)
    for s in subs:
        kept = []
        for pt in s["open"]:
            solved_by = pt.pop("solved_by", None)
            if not pt.pop("checked_now", False):
                kept.append(pt)
                continue
            if pt.get("near_solved") and solved_by and solved_by["title"] == (pt["near_solved"]["paper"] or {}).get("title"):
                pt["check"]["note"] = pt["check"]["note"] or f"Already listed as solved: {pt['near_solved']['point']}"
            if solved_by:
                s["ruled_out"].append({"point": pt.get("original") or pt["point"], "paper": pt["paper"], "basis": pt["basis"],
                                       "solved_by": solved_by, "note": pt["check"]["note"]})
                stats["ruled_out"] += 1
                continue
            kept.append(pt)
            status = pt["check"]["status"]
            stats["unchecked" if status == "unchecked" else "checked"] += 1
            stats["narrowed"] += status == "narrowed"
            stats["thin"] += bool(pt["check"].get("thin"))
        s["open"] = kept
    # Why checks came back thin, if they did: the screen says so instead of leaving it in the log.
    for s in subs:
        s["search_trouble"] = sorted(ctx.notes["search_trouble"]) if stats["thin"] or stats["unchecked"] else []
    if out_of_budget:
        ctx.log("The run reached its spending limit before every open point was checked; the unchecked ones are marked.", "warn")
    return stats


def _weak(pt: dict) -> bool:
    check = pt.get("check") or {}
    return bool(check.get("thin")) or check.get("status") in (None, "unchecked")


def _rehydrate(ctx: RunContext, sub: dict) -> list[tuple[str, PaperRecord]]:
    """The sub-problem's literature pool as records, and the ids the checks need, for a scan that is
    already stored. Scans made before pools were stored are rebuilt from the papers they name."""
    db = ctx.db

    def by_title(ref: dict | None) -> str | None:
        paper = db.paper_by_title(ref["title"]) if ref and ref.get("title") else None
        return paper["id"] if paper else None

    ids = list(sub.get("pool_ids") or [])
    for item in sub.get("solved") or []:
        item["source_id"] = item.get("source_id") or by_title(item.get("paper"))
    for pt in sub.get("open") or []:
        pt["source_id"] = pt.get("source_id") or by_title(pt.get("paper"))
    if not ids:
        named = [*(sub.get("key_papers") or []), *(item.get("paper") for item in sub.get("solved") or []),
                 *(pt.get("paper") for pt in sub.get("open") or [])]
        ids = [pid for pid in dict.fromkeys(by_title(ref) for ref in named) if pid]
    pool = []
    for pid in ids:
        paper = db.get_paper(pid)
        if paper:
            pool.append((pid, Database.to_record(paper)))
    return pool


async def recheck(ctx: RunContext, everything: bool = False) -> dict:
    """Run the checks again on a stored scan: by default only on the open points whose check was
    weak or never ran (a paper index was down, the run hit its budget, the scan predates the checks)."""
    db, wid = ctx.db, ctx.wid
    subs = db.subproblems(wid)
    if not subs:
        raise LLMError("There is no scan to re-check. Scan the frontier first.")
    selected = (lambda pt: True) if everything or not any(_weak(pt) for s in subs for pt in s["open"]) else _weak
    pools = {s["id"]: _rehydrate(ctx, s) for s in subs}
    for s in subs:
        s.setdefault("ruled_out", [])
        for pt in s["open"]:
            if selected(pt):
                pt.setdefault("basis", "unexplored")
                pt["check"] = {"status": "unchecked", "screened": 0, "note": "", "closest": [], "thin": False}
    stats = await verify(ctx, subs, pools, selected, progress=(0.04, 0.9))
    ctx.progress("Writing each gap in plain words", 0.93)
    await frontier_view.explain_all(ctx, subs)  # only where a check changed a gap's wording, or none was written yet
    for s in subs:
        s["rechecked_at"] = now_iso()
        db.save_subproblem(wid, s)
    ctx.emit({"type": "gaps_updated"})
    return stats


# ───────────────────────────── Orchestration ─────────────────────────────


async def run(ctx: RunContext) -> dict:
    db, wid = ctx.db, ctx.wid
    stats = {"subproblems": 0, "frontier": 0, "open_aspects": 0, "ruled_out": 0, "narrowed": 0, "unchecked": 0, "fulltext": 0}

    ctx.progress("Splitting the field into sub-problems", 0.04)
    subs = await decompose(ctx)
    stats["subproblems"] = len(subs)
    ctx.log(f"{len(subs)} sub-problems: " + " · ".join(s["name"] for s in subs))

    ctx.progress("Deep-diving each sub-problem", 0.12)
    pools: dict[str, list[tuple[str, PaperRecord]]] = {}

    async def dive(sub: dict) -> None:
        pools[sub["id"]] = await deep_dive(ctx, sub)

    await asyncio.gather(*(dive(s) for s in subs))

    # An abstract says what earlier work lacked; what is open after a paper is said at its end. Read it.
    off_field = sum(s.get("off_field", 0) for s in subs)
    if off_field:
        anchors = " / ".join(field_anchors(ctx))
        ctx.log(f"Set aside {off_field} search results that share a sub-problem's keywords but are not about "
                + ("every part of the topic." if topic_of(ctx) else f"this field ({anchors})."))
    if config.load_settings().max_pdf_papers > 0:
        requested = parsed = 0
        for attempt in (1, 2):  # a paper whose PDF could not be had is replaced by the next newest one
            targets = fulltext_targets(ctx, pools)
            if not targets:
                break
            ctx.progress(f"Reading the limitations of {requested + len(targets)} recent key papers", 0.24 + 0.08 * attempt)
            fetched = await pdf_extractor.ingest_pdfs(ctx, targets)
            requested, parsed = requested + fetched["requested"], parsed + fetched["parsed"]
            if fetched["parsed"] == fetched["requested"]:
                break
        if requested:
            ctx.log(f"Full text for the gap analysis: {parsed} of {requested} recent key papers fetched and read.", "success" if parsed else "warn")

    ctx.progress("Assessing what is solved and what is open", 0.42)
    await asyncio.gather(*(assess(ctx, s, pools[s["id"]]) for s in subs))
    stats["fulltext"] = sum(s["evidence"]["fulltext"] for s in subs)
    folded = sum(await asyncio.gather(*(merge_duplicates(ctx, s) for s in subs)))
    if folded:
        ctx.log(f"Merged {folded} open point{'s' if folded != 1 else ''} that stated the same bottleneck as another one.")
    shared = await merge_across(ctx, subs)
    if shared:
        ctx.log(f"{shared} open point{'s were' if shared != 1 else ' was'} listed under more than one sub-problem; each is now kept once, where it is best supported.")
    outside = sum(_demote_outside(ctx, s) for s in subs)
    if outside:
        ctx.log(f"{outside} open point{'s rest' if outside != 1 else ' rests'} only on a paper that is one part short of the topic; kept as a lead, not as a gap of the field.")
    thin = [s["name"] for s in subs if s.get("thin")]
    if thin:
        ctx.log("Thin evidence: " + "; ".join(f"{s['name']} ({s.get('inside', 0)} paper{'s' if s.get('inside', 0) != 1 else ''} of its own)" for s in subs if s.get("thin"))
                + ". Their gaps are read from very few papers.", "warn")
    proposed = sum(len(s["open"]) for s in subs)

    ctx.progress("Checking each open point against the literature", 0.55)
    checked = await verify(ctx, subs, pools)
    stats.update(ruled_out=checked["ruled_out"], narrowed=checked["narrowed"], unchecked=checked["unchecked"])
    ctx.log(f"Checked {proposed} candidate open points: {checked['ruled_out']} already solved and ruled out, "
            f"{checked['narrowed']} narrowed to what is left, {checked['checked'] - checked['narrowed']} still open as stated"
            + (f", {checked['unchecked']} could not be checked" if checked["unchecked"] else "") + "."
            + (f" {checked['thin']} of the checks read fewer than {THIN_CHECK} papers or got no search results and are marked as weak." if checked["thin"] else ""),
            "warn" if checked["thin"] or checked["unchecked"] else "info")

    for s in subs:
        score(s, pools[s["id"]])
    subs.sort(key=lambda s: s["frontier_score"], reverse=True)
    workable = [s for s in subs if s["open"] and s["pool_size"] >= 3]
    eligible = [s for s in workable if s["stage"] != "saturated"]
    if not eligible and workable:
        ctx.log("Every sub-problem looks saturated; proposing only in the least settled one. Expect narrow gaps.", "warn")
        eligible = workable[:1]
    frontier = eligible[:FRONTIER_SIZE]
    for s in frontier:
        s["is_frontier"] = True
    stats["frontier"] = len(frontier)
    ctx.progress("Writing each gap in plain words", 0.86)
    await frontier_view.explain_all(ctx, subs)
    db.replace_subproblems(wid, subs)
    db.save_frontier_brief(wid, await frontier_view.field_brief(ctx, subs))  # None when it could not be written: an old one must not stay
    ctx.emit({"type": "gaps_updated"})
    for s in subs:
        size = f"{s['total_papers']:,} papers" if s["total_papers"] is not None else f"size not measurable, {s['pool_size']} papers found"
        growth = f", ×{s['growth']} in two years" if s.get("growth") else ""
        ruled = f", {len(s['ruled_out'])} ruled out" if s["ruled_out"] else ""
        kinds = [sum(1 for pt in s["open"] if pt["support"] == k) for k in ("corroborated", "single", "inferred")]
        ctx.log(f"{'▲ frontier' if s['is_frontier'] else '  settled '} {s['name']}: {s['stage']} ({size}{growth}), "
                f"{kinds[0]} gaps stated by several papers, {kinds[1]} by one, {kinds[2]} inferred{ruled}")
    if not frontier:
        raise LLMError("No sub-problem kept an open aspect after the check. Extract more matrix rows or widen the map, then scan again.")

    # Grow the map where it matters: the frontier's key papers join the citation graph.
    ctx.progress("Extending the map into the frontier", 0.9)
    added = 0
    for s in frontier:
        for pid, _ in pools[s["id"]][:5]:
            if db.add_to_workspace(wid, pid, "neighbor", ctx.run_id, True, f"frontier: {s['name']}"):
                added += 1
    if added:
        links = graph_auditor.rebuild_edges(ctx, mark_new=True)
        await graph_auditor.compute_structure(ctx, incremental=True)
        ctx.log(f"Added {added} frontier papers to the map ({links} new citation links).")
        ctx.emit({"type": "graph_updated"})

    stats["open_aspects"] = sum(len(s["open"]) for s in subs)
    return stats
