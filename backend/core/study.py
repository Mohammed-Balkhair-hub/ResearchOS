"""Studies — mastering a gap, a sub-problem or a whole field before deciding what to do about it.

A study is made at one of three levels: one open gap the frontier scan found (or a topic typed by
hand), a whole sub-problem, or the whole field. Whatever the level, it gives the reader four things:

  Reading plan   a targeted search of that niche (queries, recent work, shared references, new
                 citers), screened against the gap, then curated into a staged plan. The size is
                 whatever the niche needs: there is no target count, only a ceiling of 30.
  Matrix         the plan's papers read into the comparison matrix (cheap reader tier).
  Notes          per-paper notes and a synthesis, which the reader writes, the tutor chat feeds,
                 and `draft_notes` can start from the paper's full text.
  Hand-off       `context_pack` assembles everything known about the gap into one Markdown brief
                 for another assistant; `notebook_markdown` exports the organised notes.

A plan for the whole field is built differently from the other two (see `_field_plan`): not by
searching a niche, but from the papers the map's own papers build on, the scan's sub-problems and
gaps, and the fastest-rising recent work.

Whether a paper has been read, and what was noted on it, is the reader's record of the paper and
not of one plan (db.reading): a paper that comes onto a plan already read in another study, in any
workspace, arrives marked as read with its notes.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from datetime import date, timedelta

from . import config, discovery, graph_auditor, pdf_extractor, query_builder, watch
from .db import Database
from .discovery import Candidate, SourceUnavailable
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import DeltaAlert, LLMQueries, LLMReadingPlan, LLMStudyImpact, PaperRecord

MAX_PLAN = 30
STAGES = ("foundations", "core", "frontier", "evaluation", "context")
STAGE_TITLES = {
    "foundations": "Foundations",
    "core": "Core methods and state of the art",
    "frontier": "Recent advances",
    "evaluation": "Benchmarks, surveys and critiques",
    "context": "Context",
}
_SURVEY = re.compile(r"\b(survey|review|benchmark|tutorial|overview|taxonomy)\b", re.I)
_FACTS = ("problem", "method", "key_contribution", "datasets", "metrics", "baselines", "results", "limitations", "future_work")


# ───────────────────────────── Creation and serialisation ─────────────────────────────


LEVELS = ("gap", "subproblem", "field")


def level_of(study: dict) -> str:
    """What a study covers: one gap, a whole sub-problem, or the whole field. Studies made before the
    levels were named are recognised by how they were created."""
    level = (study.get("data") or {}).get("level")
    if level in LEVELS:
        return level
    sub = study.get("subproblem") or {}
    return "subproblem" if sub and (study.get("gap") or "").startswith(f"The open problems in {sub.get('name', '')}") else "gap"


def create(db: Database, wid: str, subproblem_id: str | None, focus: str | None, title: str | None, level: str | None = None) -> str:
    """Start a study of one gap (a sub-problem's open aspect, or free text), of a whole sub-problem, or of the whole field."""
    if level == "field":
        ws = db.get_workspace(wid) or {}
        if not db.workspace_papers(wid):
            raise ValueError("Build the map first: a study of the field is made from its papers.")
        sid = db.create_study(wid, (title or f"The field: {ws.get('name', '')}").strip()[:140], f"The field as a whole: {ws.get('query', '')}", None)
        db.update_study(sid, data={"level": "field"})
        return sid
    sub = next((s for s in db.subproblems(wid) if s["id"] == subproblem_id), None) if subproblem_id else None
    focus = re.sub(r"\s+", " ", focus or "").strip()
    if not sub and len(focus) < 8:
        raise ValueError("Describe the gap or topic you want to study.")
    if focus:
        gap = focus
    else:
        open_points = "; ".join(p["point"].rstrip(".") for p in sub["open"][:4])
        gap = f"The open problems in {sub['name']}: {open_points}." if open_points else sub["definition"]
    if not title:
        if focus:
            words = focus.split()
            title = " ".join(words[:9]).rstrip(".,;:") + ("…" if len(words) > 9 else "")
        else:
            title = sub["name"]
    sid = db.create_study(wid, title.strip()[:140], gap, sub)
    db.update_study(sid, data={"level": "gap" if focus else "subproblem"})
    return sid


def summary_out(row: dict) -> dict:
    return {
        "id": row["id"], "title": row["title"], "gap": row["gap"] or "", "level": level_of(row),
        "subproblem_name": (row["subproblem"] or {}).get("name", ""),
        "paper_count": row.get("paper_count", 0), "done_count": row.get("done_count", 0),
        "planned": bool(row["data"].get("planned")), "created_at": row["created_at"], "updated_at": row["updated_at"],
        "watch": watch.summary(row),
    }


def _paper_out(p: dict, has_matrix: bool, also_in: list[dict] | None = None) -> dict:
    status = p["pdf_status"] if p["pdf_status"] in ("none", "parsed", "failed", "unavailable") else "none"
    return {
        # Reading status and notes are the reader's record of the paper, shared by every study that holds it:
        # these are the other studies, in any workspace, on whose plan it also is.
        "also_in": also_in or [],
        "paper_id": p["id"], "title": p["title"], "authors_short": Database.to_record(p).authors_short(), "year": p["year"],
        "venue": p["venue"] or "", "citation_count": p["citation_count"] or 0, "url": p["url"] or "",
        "position": p["position"], "stage": p["stage"] if p["stage"] in STAGES else "context",
        "depth": p["depth"] if p["depth"] in ("deep", "read", "skim") else "read",
        "why": p["why"] or "", "look_for": p["look_for"] or "",
        "status": p["read_status"] if p["read_status"] in ("todo", "reading", "done") else "todo",
        "note": p["study_note"] or "", "pdf_status": status, "has_matrix": has_matrix,
        "added_by": "user" if p["added_by"] == "user" else "plan",
    }


def study_out(db: Database, wid: str, sid: str) -> dict | None:
    row = db.get_study(wid, sid)
    if not row:
        return None
    papers = db.study_papers(sid)
    rows = db.matrix_rows(wid)
    data = row["data"]
    listed = [_paper_out(p, p["id"] in rows, [s for s in db.studies_holding(p["id"]) if s["study_id"] != sid]) for p in papers]
    return {
        **summary_out({**row, "paper_count": len(listed), "done_count": sum(p["status"] == "done" for p in listed)}),
        "subproblem": row["subproblem"], "papers": listed,
        "plan_rationale": data.get("plan_rationale", ""), "not_covered": data.get("not_covered", ""),
        "queries": data.get("queries", []), "candidates_considered": data.get("candidates_considered", 0),
        "overview_note": row["overview_note"] or "",
        "watch": watch.watch_out(db, wid, row),
    }


# ───────────────────────────── Reading plan ─────────────────────────────


def _norm(values: list[float]) -> list[float]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    return [0.5] * len(values) if hi - lo < 1e-9 else [(v - lo) / (hi - lo) for v in values]


async def _plan_queries(ctx: RunContext, study: dict) -> list[str]:
    sub = study["subproblem"] or {}
    seeds = [sub.get("core_query", ""), *sub.get("alt_queries", [])]
    written: list[str] = []
    if ctx.llm.ready():
        try:
            written = (await ctx.llm.structured(
                "lite", LLMQueries,
                "A researcher wants to master this niche before working in it:\n"
                f"<gap>{study['gap']}</gap>\n"
                + (f"It belongs to the sub-problem “{sub.get('name', '')}”: {sub.get('definition', '')}\n" if sub else "")
                + "\nWrite 5 short keyword search queries (3-6 words each, correct spelling, no boolean operators or quotes) "
                "for scholarly search engines that match every query word literally. Together they must surface: the "
                "papers attacking exactly this gap, the main method families used for it, the benchmarks or evaluations "
                "it is measured on, the technique it builds on, and the names recent work gives it. Make the queries "
                "complementary, not paraphrases.",
                system="You are an expert research librarian.", purpose="study_queries", ctx=ctx.billing, max_tokens=1200,
            )).queries
        except LLMError as exc:
            ctx.log(f"Query planning by the model failed ({exc}); using keywords instead.", "warn")
    if not written:
        written = [" ".join(query_builder.keywords(study["gap"])[0][:6])]
    queries = [re.sub(r"\s+", " ", q).strip() for q in [*written, *seeds] if q and q.strip()]
    return list(dict.fromkeys(q for q in queries if q))[:7]


async def _gather_candidates(ctx: RunContext, study: dict, queries: list[str]) -> dict[str, PaperRecord]:
    """Targeted search of the niche, then one hop along citations in both directions."""
    src, db = ctx.sources, ctx.db
    recent_from = (date.today() - timedelta(days=540)).isoformat()
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.02
    tasks = [src.oa_search(q, 25) for q in queries[: 5 if budget_ok else 2]]
    if budget_ok:
        tasks += [src.oa_search(q, 25, from_date=recent_from) for q in queries[:3]]  # what the last 18 months added
    tasks += [src.arxiv_search(q, 20) for q in queries[:4]]
    pool: dict[str, PaperRecord] = {}

    def absorb(results: list) -> None:
        for res in results:
            if isinstance(res, SourceUnavailable):
                ctx.log(str(res), "warn")
            elif isinstance(res, list):
                for rec in res:
                    pid = db.upsert_paper(rec)
                    stored = db.get_paper(pid)
                    pool[pid] = db.to_record(stored) if stored else rec

    absorb(await asyncio.gather(*tasks, return_exceptions=True))
    if len(pool) < 12:  # the queries were too strict for the engines: match any word instead
        absorb(await asyncio.gather(
            *(src.arxiv_search(q, 30, any_term=True) for q in queries[:2]),
            *(src.oa_search(q, 30, any_term=True) for q in queries[:1]),
            return_exceptions=True,
        ))

    # Papers already known locally: the sub-problem's key papers and the map's closest papers.
    for ref in (study["subproblem"] or {}).get("key_papers", []):
        if ref.get("paper_id") and (stored := db.get_paper(ref["paper_id"])):
            pool.setdefault(stored["id"], db.to_record(stored))
    workspace = db.workspace_papers(ctx.wid)
    scores = query_builder.lexical_relevance([study["gap"], *queries], [db.to_record(p) for p in workspace])
    for p, score in sorted(zip(workspace, scores), key=lambda pair: pair[1], reverse=True)[:15]:
        if score >= 0.3:
            pool.setdefault(p["id"], db.to_record(p))

    # One hop along citations from the most on-topic papers: the references they share are the
    # niche's foundations; the recent papers citing several of them are its frontier.
    ctx.progress("Following citations", 0.35)
    items = list(pool.items())
    lexical = query_builder.lexical_relevance([study["gap"], *queries], [rec for _, rec in items])
    top = [rec for (_, rec), score in sorted(zip(items, lexical), key=lambda pair: pair[1], reverse=True) if rec.openalex_id][:12]
    known = {rec.openalex_id for rec in pool.values() if rec.openalex_id}
    try:
        shared = Counter(ref for rec in top for ref in set(rec.refs))
        wanted = [oa for oa, n in shared.most_common(40) if n >= 3 and oa not in known][:15]
        if wanted:
            absorb([await src.oa_fetch(wanted)])
        if top and budget_ok:
            top_ids = {rec.openalex_id for rec in top}
            citers = await src.oa_citers(sorted(top_ids)[:10], "publication_date:desc", 100, from_date=recent_from)
            absorb([[rec for rec in citers if len(top_ids.intersection(rec.refs)) >= 2][:25]])
    except SourceUnavailable as exc:
        ctx.log(str(exc), "warn")
    return pool


def _heuristic_plan(ranked: list[tuple[str, PaperRecord, float]]) -> tuple[list[dict], str]:
    """Plan without a model: keep what clearly matches the gap's vocabulary, staged by simple signs."""
    this_year = date.today().year
    kept = [(pid, rec, score) for pid, rec, score in ranked if score >= 0.45][:20] or ranked[:8]
    items = []
    for pid, rec, _ in kept:
        if _SURVEY.search(rec.title):
            stage = "evaluation"
        elif rec.year and rec.year >= this_year - 1:
            stage = "frontier"
        elif rec.year and rec.year <= this_year - 5 and rec.citation_count >= 300:
            stage = "foundations"
        else:
            stage = "core"
        items.append({"paper_id": pid, "stage": stage, "depth": "read", "why": "Closely matches the vocabulary of this gap.", "look_for": ""})
    return items, (
        f"{len(items)} papers selected by how closely they match the gap's vocabulary, without a model. "
        "Add an API key and rebuild the plan for a curated one."
    )


async def build_plan(ctx: RunContext, study_id: str, fetch: bool = True) -> int:
    db, wid = ctx.db, ctx.wid
    study = db.get_study(wid, study_id)
    if not study:
        raise LLMError("Study not found.")
    sub = study["subproblem"] or {}
    level = level_of(study)
    if level == "field":
        plan_items, rationale, not_covered, considered = await _field_plan(ctx, study)
        return await _install_plan(ctx, study, plan_items, rationale, not_covered, [], considered, fetch)

    ctx.progress("Planning the search", 0.04)
    queries = await _plan_queries(ctx, study)
    ctx.log("Searching the niche: " + " · ".join(queries))
    ctx.progress("Searching the niche", 0.12)
    pool = await _gather_candidates(ctx, study, queries)
    if not pool:
        raise LLMError("The search found no papers for this gap. Rephrase it with the terms the literature uses, or check the connection.")

    # Pre-rank: vocabulary match first, then recency and standing.
    items = list(pool.items())
    this_year = date.today().year
    lexical = query_builder.lexical_relevance([study["gap"], *queries], [rec for _, rec in items])
    recency = [max(0.0, 1 - (this_year - (rec.year or this_year - 8)) / 8) for _, rec in items]
    standing = _norm([math.log1p(rec.citation_count) for _, rec in items])
    scored = sorted(
        ((pid, rec, 0.6 * lx + 0.25 * rc + 0.15 * st) for (pid, rec), lx, rc, st in zip(items, lexical, recency, standing)),
        key=lambda t: t[2], reverse=True,
    )
    shortlist = scored[:70]
    ctx.log(f"{len(pool)} candidate papers found; screening the {len(shortlist)} closest against the gap.")

    plan_items: list[dict] = []
    rationale, not_covered = "", ""
    if ctx.llm.ready():
        ctx.progress("Screening abstracts against the gap", 0.5)
        candidates = [Candidate(pid, rec, score=score) for pid, rec, score in shortlist]
        focus = study["gap"] + (f" (within the sub-problem “{sub['name']}”)" if sub.get("name") else "")
        await discovery._triage(ctx, focus, candidates)
        judged = [c for c in candidates if c.relevance is not None]
        if judged:
            kept = [c for c in judged if c.relevance >= 0.5] or sorted(judged, key=lambda c: c.relevance, reverse=True)[:10]
            kept.sort(key=lambda c: 0.7 * (c.relevance or 0) + 0.3 * c.score, reverse=True)
        else:
            kept = candidates
        listed = kept[:45]
        in_map = {p["id"] for p in db.workspace_papers(wid, include_hidden=True)}

        ctx.progress("Curating the reading plan", 0.64)
        listing = "\n\n".join(
            f"[{i + 1}] {c.record.title} ({c.record.year or 'n.d.'}) · cited {c.record.citation_count}× · "
            f"~{c.record.velocity():.0f} citations/year"
            + (" · survey/benchmark" if _SURVEY.search(c.record.title) else "")
            + (" · already in the reader's map" if c.paper_id in in_map else "")
            + f"\n{(c.record.abstract or c.record.tldr or 'No abstract available.')[:480]}"
            for i, c in enumerate(listed)
        )
        state = ""
        if sub:
            solved = "; ".join(p["point"] for p in sub.get("solved", [])[:5]) or "nothing identified"
            still_open = "; ".join(p["point"] for p in sub.get("open", [])[:5]) or "nothing identified"
            state = (f"Sub-problem: {sub.get('name')} ({sub.get('stage', 'unknown')} stage, about {sub.get('total_papers') or 'an unknown number of'} "
                     f"papers).\nAlready solved there: {solved}\nStill open there: {still_open}\n\n")
        try:
            plan = await ctx.llm.structured(
                "workhorse", LLMReadingPlan,
                f"The reader wants to master this niche well enough to do original work in it:\n<gap>{study['gap']}</gap>\n\n{state}"
                f"Candidate papers, already screened for relevance (numbered, most relevant first):\n{listing}\n\n"
                "Build the reading plan.\n"
                "- Choose the papers the reader must read. Include a paper only if skipping it would leave a real hole in "
                "their understanding of this niche; leave out papers that repeat what a better paper on the plan covers.\n"
                f"- There is no target length. A narrow niche may need eight papers and a rich one twenty-five; never more than {MAX_PLAN}. "
                "Do not pad the plan to look thorough and do not trim needed papers to look concise. The count must follow "
                "from the material.\n"
                "- Cover what the candidates allow: the foundations the niche builds on, the core methods and the current "
                "state of the art, what the last eighteen months changed, how the niche is evaluated (benchmarks, surveys, "
                "critiques and negative results), and adjacent context only where it genuinely helps.\n"
                "- Within each stage, list papers in the order they should be read.\n"
                "- For each paper: what the reader gets from it that nothing else on the plan gives, and what to watch for "
                "with respect to the gap.\n"
                + ("- This plan is for a whole sub-problem, not one gap: favour the papers that changed its direction (say in "
                   "`why` what changed because of each), the ones that define its open gaps, and the fastest-moving recent "
                   "lines, over covering every method.\n" if level == "subproblem" else "")
                + "- In rationale, justify the size and the coverage. In not_covered, say what is missing from the candidate "
                "list or was left out on purpose.",
                system=(
                    "You are a senior researcher preparing a reading list for a capable colleague entering your niche. "
                    "You value their time: every paper on the list earns its place, and nothing essential is missing."
                ),
                purpose="study_plan", ctx=ctx.billing, max_tokens=7000,
            )
            seen: set[int] = set()
            for item in plan.items:
                if 1 <= item.n <= len(listed) and item.n not in seen:
                    seen.add(item.n)
                    plan_items.append({"paper_id": listed[item.n - 1].paper_id, "stage": item.stage, "depth": item.depth,
                                       "why": item.why.strip(), "look_for": item.look_for.strip()})
            plan_items = plan_items[:MAX_PLAN]
            rationale, not_covered = plan.rationale.strip(), plan.not_covered.strip()
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Curation by the model failed ({exc}); falling back to a vocabulary-based plan.", "warn")
        if not plan_items:
            plan_items, rationale = _heuristic_plan([(c.paper_id, c.record, c.relevance if c.relevance is not None else c.score) for c in listed])
    else:
        ctx.log("No LLM configured: selecting papers by vocabulary match only.", "warn")
        lexical_ranked = sorted(zip(items, lexical), key=lambda pair: pair[1], reverse=True)
        plan_items, rationale = _heuristic_plan([(pid, rec, score) for (pid, rec), score in lexical_ranked])

    return await _install_plan(ctx, study, plan_items, rationale, not_covered, queries, len(pool), fetch)


async def _install_plan(ctx: RunContext, study: dict, plan_items: list[dict], rationale: str, not_covered: str,
                        queries: list[str], considered: int, fetch: bool) -> int:
    """Put a finished plan on the study, bring its papers into the map, then fetch and read them."""
    db, wid, study_id = ctx.db, ctx.wid, study["id"]
    # Reading order: by stage, keeping the planner's order inside each stage.
    order = {stage: i for i, stage in enumerate(STAGES)}
    plan_items.sort(key=lambda item: order.get(item["stage"], len(STAGES)))
    db.set_study_plan(study_id, plan_items)
    # The plan took minutes to build: write onto the study as it is now, not as it was at the start.
    current = (db.get_study(wid, study_id) or study)["data"]
    db.update_study(study_id, data={**current, "planned": True, "plan_rationale": rationale, "not_covered": not_covered,
                                    "queries": queries, "candidates_considered": considered})
    ids = [item["paper_id"] for item in plan_items]
    added = sum(db.add_to_workspace(wid, pid, "neighbor", ctx.run_id, True, f"reading plan: {study['title']}") for pid in ids)
    if added:
        graph_auditor.rebuild_edges(ctx, mark_new=True)
        await graph_auditor.compute_structure(ctx, incremental=True)
        ctx.emit({"type": "graph_updated"})
    ctx.emit({"type": "study_updated", "id": study_id})
    by_stage = Counter(item["stage"] for item in plan_items)
    ctx.log(f"Plan: {len(plan_items)} papers (" + ", ".join(f"{by_stage[s]} {s}" for s in STAGES if by_stage[s]) + f"), chosen from {considered} screened.", "success")
    # What the reader did with a paper belongs to the paper: one that is already read, or has notes, arrives that way.
    known = [db.reading(pid) for pid in ids]
    read, noted = sum(r["status"] == "done" for r in known), sum(bool(r["note"].strip()) for r in known)
    if read or noted:
        ctx.log(f"{read} of these papers you have already read in another study" + (f", and {noted} carry your notes" if noted else "")
                + ". They are marked as read here too.")

    if fetch:
        ctx.progress("Fetching and parsing the PDFs", 0.76)
        stats = await pdf_extractor.ingest_pdfs(ctx, ids)
        if stats["requested"]:
            ctx.log(f"Full text: {stats['parsed']} parsed, {stats['failed']} unavailable (attach those PDFs yourself in the paper inspector).")
        ctx.emit({"type": "study_updated", "id": study_id})
        if ctx.llm.ready():
            ctx.progress("Reading the papers into the matrix", 0.88)
            rows = db.matrix_rows(wid)
            await pdf_extractor.extract_matrix(ctx, [pid for pid in ids if pid not in rows or rows[pid].get("source") == "abstract"])
            ctx.emit({"type": "matrix_updated"})
            ctx.emit({"type": "study_updated", "id": study_id})
    return len(plan_items)


# ───────────────────────────── A plan for the whole field ─────────────────────────────


async def _field_candidates(ctx: RunContext) -> tuple[list[tuple[str, PaperRecord]], dict[str, list[str]]]:
    """The papers a newcomer to the field could not skip, each with the reasons it is a candidate.

    A field is not searched for the way a gap is: its landmarks are the papers the map's own papers
    build on, its structure is the scan's sub-problems, and its open fronts are where the scan found
    gaps and fast growth. So the candidates come from the map and the scan, plus one search for
    surveys, which a map built from recent seeds can miss."""
    db, wid, src = ctx.db, ctx.wid, ctx.sources
    papers = db.workspace_papers(wid)
    by_id = {p["id"]: p for p in papers}
    why: dict[str, list[str]] = {}
    pool: dict[str, PaperRecord] = {}

    def take(pid: str | None, reason: str, record: PaperRecord | None = None) -> None:
        if not pid:
            return
        if pid not in pool:
            stored = by_id.get(pid) or db.get_paper(pid)
            if not stored and not record:
                return
            pool[pid] = Database.to_record(stored) if stored else record
        if reason not in why.setdefault(pid, []):
            why[pid].append(reason)

    def found(ref: dict | None) -> str | None:
        if not ref:
            return None
        if ref.get("paper_id"):
            return ref["paper_id"]
        stored = db.paper_by_title(ref.get("title") or "")
        return stored["id"] if stored else None

    # Landmarks: what the map's own papers cite most, and what ranks highest in its citation graph.
    cited = Counter(e["dst"] for e in db.edges(wid))
    for pid, n in cited.most_common(12):
        if n >= 3:
            take(pid, f"landmark: {n} papers of this map build on it")
    for p in sorted(papers, key=lambda p: p.get("pagerank") or 0.0, reverse=True)[:10]:
        take(p["id"], "central in the map's citation graph")
    # One turning point per community of the map.
    for c in db.clusters(wid):
        members = [by_id[m] for m in c["members"] if m in by_id]
        if members:
            best = max(members, key=lambda p: (cited.get(p["id"], 0), p.get("pagerank") or 0.0))
            take(best["id"], f"the most built-upon paper of the “{c['label'] or 'unnamed'}” line of work")
    # The field's structure and open fronts, from the scan.
    for sub in db.subproblems(wid):
        name = sub["name"]
        for ref in (sub.get("key_papers") or [])[:3]:
            take(found(ref), f"key paper of the sub-problem “{name}”")
        for pt in (sub.get("solved") or [])[:2]:
            take(found(pt.get("paper")), f"what is solved in “{name}”: {pt['point'][:110]}")
        for pt in (sub.get("open") or [])[:3]:
            label = pt.get("title") or pt["point"][:90]
            for ref in [pt.get("paper"), *(pt.get("also_in") or [])][:2]:
                take(found(ref), f"states an open gap of “{name}”: {label}")
    # Recent and rising: the last two years, fastest first.
    this_year = date.today().year
    recent = [p for p in papers if (p.get("year") or 0) >= this_year - 1]
    for p in sorted(recent, key=lambda p: Database.to_record(p).velocity(), reverse=True)[:8]:
        take(p["id"], f"recent and rising: about {Database.to_record(p).velocity():.0f} citations a year")
    for p in papers:
        if _SURVEY.search(p["title"] or ""):
            take(p["id"], "survey or benchmark")
    # A survey the map may not hold.
    ws = db.get_workspace(wid) or {}
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.02
    words = " ".join(query_builder.keywords(ws.get("query", ""))[0][:4])
    if budget_ok and words:
        try:
            for rec in (await src.oa_search(f"{words} survey", 10))[:10]:
                if _SURVEY.search(rec.title) and (rec.citation_count or 0) >= 20:
                    take(db.upsert_paper(rec), "survey of the field, found by search", rec)
        except SourceUnavailable as exc:
            ctx.log(str(exc), "warn")
    ranked = sorted(pool.items(), key=lambda item: (-len(why[item[0]]), -(item[1].citation_count or 0)))
    return ranked[:60], why


async def _field_plan(ctx: RunContext, study: dict) -> tuple[list[dict], str, str, int]:
    """A reading plan for the whole field: the papers that changed it, its main lines of work today,
    and where it is open and moving. Returns (items, rationale, not_covered, candidates considered)."""
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    ctx.progress("Gathering the field's landmarks, key papers and open fronts", 0.1)
    listed, why = await _field_candidates(ctx)
    if not listed:
        raise LLMError("The map has no papers to plan a study of the field from. Build the map first.")
    subs = db.subproblems(wid)
    if not subs:
        ctx.log("The frontier has not been scanned, so this plan knows the field's landmarks but not its sub-problems and gaps. "
                "Scan the frontier and rebuild the plan for a better one.", "warn")
    plan_items: list[dict] = []
    rationale, not_covered = "", ""
    if ctx.llm.ready():
        ctx.progress("Curating the reading plan for the field", 0.45)
        listing = "\n\n".join(
            f"[{i + 1}] {rec.title} ({rec.year or 'n.d.'}) · cited {rec.citation_count}× · ~{rec.velocity():.0f} citations/year\n"
            f"    candidate because: {'; '.join(why[pid][:4])}\n    {(rec.abstract or rec.tldr or 'No abstract available.')[:380]}"
            for i, (pid, rec) in enumerate(listed)
        )
        structure = "\n".join(
            f"- {s['name']} ({s.get('stage', 'unknown')}"
            + (f", ×{s['growth']} in two years" if s.get("growth") else "") + (", on the frontier" if s.get("is_frontier") else "") + "): "
            + (s.get("about") or s.get("definition") or "")
            + (" Open: " + "; ".join((pt.get("title") or pt["point"][:80]) for pt in (s.get("open") or [])[:3]) if s.get("open") else "")
            for s in subs
        )
        try:
            plan = await ctx.llm.structured(
                "workhorse", LLMReadingPlan,
                f"The reader is new to this field and wants to understand it well enough to choose where to work in it:\n<field>{ws.get('query', '')}</field>\n\n"
                + (f"Its sub-problems, as measured from their own literature:\n{structure}\n\n" if structure else "")
                + f"Candidate papers (numbered), each with why it is a candidate:\n{listing}\n\n"
                "Build the reading plan for the WHOLE FIELD. It is for orientation, so it tells the field's story instead of covering every method:\n"
                "- foundations: the papers that changed the field's direction. Each introduced an idea that the rest is built on. Order them as "
                "the ideas arrived, and say in `why` what changed because of the paper: what it made possible, or what it replaced.\n"
                "- core: the main lines of work today. The one or two papers that best stand for each important sub-problem.\n"
                "- frontier: where the field is open and moving. The papers that state its strongest gaps and the fastest-rising recent "
                "work; say in `why` which gap or trend the paper stands for.\n"
                "- evaluation: the survey or benchmark that gives the overview, when there is a good one.\n"
                "- context: only where a paper outside these is needed to follow the rest.\n"
                f"- There is no target length; between twelve and twenty-two papers usually carry a field, never more than {MAX_PLAN}. "
                "Leave out a paper when a better one on the plan makes the same point.\n"
                "- look_for: what to take from the paper for understanding the field.\n"
                "- rationale: the story of the field in three or four sentences, as this plan tells it. not_covered: the sub-problems "
                "or lines of work the plan leaves out.",
                system=(
                    "You are a senior researcher introducing a capable newcomer to your field. You know which papers changed it and "
                    "which only followed, and you value the newcomer's time."
                ),
                purpose="study_plan_field", ctx=ctx.billing, max_tokens=7000,
            )
            seen: set[int] = set()
            for item in plan.items:
                if 1 <= item.n <= len(listed) and item.n not in seen:
                    seen.add(item.n)
                    plan_items.append({"paper_id": listed[item.n - 1][0], "stage": item.stage, "depth": item.depth,
                                       "why": item.why.strip(), "look_for": item.look_for.strip()})
            plan_items = plan_items[:MAX_PLAN]
            rationale, not_covered = plan.rationale.strip(), plan.not_covered.strip()
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Curation by the model failed ({exc}); falling back to a plan from the map's own signals.", "warn")
    if not plan_items:
        # Without a model: the candidates with the most reasons, staged by the kind of reason.
        for pid, rec in listed[:18]:
            reasons = why[pid]
            stage = ("evaluation" if any("survey" in r for r in reasons) else "frontier" if any(r.startswith(("states an open gap", "recent")) for r in reasons)
                     else "foundations" if any(r.startswith(("landmark", "the most built-upon")) for r in reasons) else "core")
            plan_items.append({"paper_id": pid, "stage": stage, "depth": "read", "why": reasons[0][0].upper() + reasons[0][1:] + ".", "look_for": ""})
        rationale = (f"{len(plan_items)} papers chosen from the map's own signals (what its papers build on, the scan's key papers and gaps, "
                     "recent fast-rising work), without a model. Add an API key and rebuild the plan for a curated one.")
    return plan_items, rationale, not_covered, len(listed)


# ───────────────────────────── Notes ─────────────────────────────

_NOTES_SYSTEM = (
    "You write study notes for a researcher who is about to read a paper closely. The notes are a scaffold for their "
    "own understanding, not a substitute for reading: precise, compact, and honest about what the text does not show. "
    "Use only what the provided text says."
)


async def draft_notes(ctx: RunContext, study_id: str, paper_ids: list[str] | None = None) -> int:
    """Draft notes from each paper's text. Existing notes are kept; the draft is appended below them."""
    db, wid = ctx.db, ctx.wid
    study = db.get_study(wid, study_id)
    papers = db.study_papers(study_id)
    if paper_ids:
        wanted = set(paper_ids)
        papers = [p for p in papers if p["id"] in wanted]
    else:
        papers = [p for p in papers if not (p["study_note"] or "").strip()]
    done = 0
    total = len(papers)

    async def one(paper: dict) -> None:
        nonlocal done
        markdown = pdf_extractor.read_markdown(paper["id"]) if paper["pdf_status"] == "parsed" else ""
        if markdown:
            text, _ = pdf_extractor.body_text(markdown, 60_000)
            basis = "the full text"
        else:
            text, basis = (paper.get("abstract") or paper.get("tldr") or ""), "the abstract only"
        if len(text.strip()) < 80:
            return
        try:
            draft = await ctx.llm.text(
                "workhorse",
                f"The reader is studying this gap:\n<gap>{study['gap']}</gap>\n\n"
                f"Paper: {paper['title']} ({paper.get('year') or 'n.d.'})\n"
                + (f"Why it is on their reading plan: {paper['why']}\n" if paper.get("why") else "")
                + f"\n<paper>\n{text}\n</paper>\n\n"
                "Write study notes in Markdown with exactly these headings, each followed by a few tight sentences or bullets:\n"
                "**In one sentence** · **Problem** · **Key idea** · **How it works** · **Evidence** (datasets, metrics, the headline "
                "numbers) · **Limitations** (stated, or evident from the setup) · **What it means for the gap** · **Questions to "
                "check while reading**.\n"
                "Write mathematics in LaTeX ($...$). Do not add a title or any text before the first heading.",
                system=_NOTES_SYSTEM, purpose="study_notes", ctx=ctx.billing, max_tokens=3000,
            )
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Could not draft notes for “{paper['title'][:60]}”: {exc}", "warn")
            return
        if not draft.strip():
            return
        heading = f"### Draft notes · from {basis} · {date.today().isoformat()}"
        existing = db.reading(paper["id"])["note"]
        note = f"{existing.rstrip()}\n\n---\n\n{heading}\n\n{draft.strip()}" if existing.strip() else f"{heading}\n\n{draft.strip()}"
        db.set_study_paper(study_id, paper["id"], note=note)
        done += 1
        ctx.progress("Drafting notes", 0.05 + 0.9 * done / max(1, total))
        ctx.emit({"type": "study_updated", "id": study_id})

    ctx.progress("Drafting notes", 0.05)
    await asyncio.gather(*(one(p) for p in papers))
    return done


# ───────────────────────────── Exports ─────────────────────────────


def _cite(p: dict) -> str:
    authors = Database.to_record(p).authors_short() or "Unknown authors"
    venue = f", {p['venue']}" if p.get("venue") else ""
    return f"{authors} ({p.get('year') or 'n.d.'}). *{p['title']}*{venue}."


def _link(p: dict) -> str:
    return p.get("url") or (f"https://arxiv.org/abs/{p['arxiv_id']}" if p.get("arxiv_id") else "")


def _fact_lines(row: dict | None, fields: tuple[str, ...] = _FACTS) -> list[str]:
    if not row:
        return []
    labels = {"key_contribution": "Contribution", "future_work": "Future work"}
    lines = []
    for field in fields:
        value = row.get(field)
        if isinstance(value, list):
            value = ", ".join(value)
        if value:
            lines.append(f"- **{labels.get(field, field.capitalize())}:** {value}")
    for key, value in (row.get("custom") or {}).items():
        if value:
            lines.append(f"- **{key.replace('_', ' ').capitalize()}:** {value}")
    return lines


def _subproblem_section(sub: dict | None) -> list[str]:
    if not sub:
        return []
    out = [f"## Where this sits: {sub['name']}", "", sub.get("definition", ""), ""]
    size = f"about {sub['total_papers']:,} papers" if sub.get("total_papers") is not None else "size not measured"
    growth = f", output ×{sub['growth']} over two years" if sub.get("growth") else ""
    out.append(f"- **Stage:** {sub.get('stage', 'unknown')} ({size}{growth})")
    if sub.get("by_year"):
        out.append("- **Papers per year:** " + ", ".join(f"{y}: {c}" for y, c in sub["by_year"].items()))
    if sub.get("summary"):
        out += ["", sub["summary"]]
    for label, key in (("Still open", "open"), ("Already solved", "solved")):
        points = sub.get(key) or []
        if points:
            out += ["", f"**{label}**", ""]
            for pt in points:
                ref = f" ({pt['paper']['title']}, {pt['paper'].get('year') or 'n.d.'})" if pt.get("paper") else ""
                out.append(f"- {pt['point']}{ref}{_check_line(pt)}")
    ruled_out = sub.get("ruled_out") or []
    if ruled_out:
        out += ["", "**Checked and ruled out** (looked open, but a search found work that already does it)", ""]
        for pt in ruled_out:
            by = pt.get("solved_by") or {}
            out.append(f"- {pt['point']} — done by {by.get('title', 'an existing paper')} ({by.get('year') or 'n.d.'})"
                       + (f": {by['overlap']}" if by.get("overlap") else ""))
    return out + [""]


def _check_line(pt: dict) -> str:
    """How far an open point can be trusted: who states it, what is solved next to it, what a search found."""
    check = pt.get("check")
    if not check:
        return ""
    parts = []
    support = pt.get("support") or ("single" if pt.get("scope") == "specific" else "")
    if support == "corroborated":
        parts.append(f"stated by {1 + len(pt.get('also_in') or [])} papers in their own words")
    elif support == "single":
        parts.append("stated by one paper only, so other approaches may not share it")
    elif support == "inferred":
        parts.append("no paper states this; it is what the analysis did not find in the papers it read")
    if pt.get("quote"):
        parts.append(f"the authors' words: “{pt['quote']}”")
    near = pt.get("near_solved")
    if near:
        parts.append(f"nearest solved aspect: {near['point'].rstrip('.')}" + (f" (what differs: {near['differs'].rstrip('.')})" if near.get("differs") else " (the analysis did not say what differs)"))
    status, screened = check.get("status"), check.get("screened") or 0
    if status == "open":
        parts.append(f"still open after a search that screened {screened} papers")
    elif status == "narrowed":
        closest = "; ".join(f"{c['title']} ({c.get('year') or 'n.d.'})" for c in check.get("closest") or [])
        parts.append(f"narrowed after a search that screened {screened} papers" + (f"; closest existing work: {closest}" if closest else ""))
    else:
        parts.append("not checked against the literature")
    if check.get("thin"):
        parts.append("weak check, few papers could be read")
    return " — " + "; ".join(parts)


def _disputes(db: Database, wid: str, ids: set[str], titles: dict[str, str]) -> list[str]:
    lines = []
    for e in db.edges(wid):
        if e["stance"] == "contrasting" and e["src"] in ids and e["dst"] in ids and (e["confidence"] or 0) >= 0.5:
            lines.append(f"- *{titles[e['src']]}* disputes *{titles[e['dst']]}*: “{(e['evidence'] or '').strip()[:300]}”")
    return lines


def context_pack(db: Database, wid: str, sid: str, detail: str = "full") -> dict | None:
    """Everything known about the gap as one Markdown brief to hand to another assistant."""
    study = db.get_study(wid, sid)
    if not study:
        return None
    full = detail != "compact"
    papers = db.study_papers(sid)
    rows = db.matrix_rows(wid)
    ws = db.get_workspace(wid) or {}
    done = sum(p["read_status"] == "done" for p in papers)
    out = [
        f"# Research context: {study['title']}", "",
        f"> Prepared with ResearchOS on {date.today().isoformat()}. This brief describes one research gap, the state of the "
        "sub-field around it, the papers that matter and what each one shows. Facts under “Extracted facts” were read from the "
        "papers by a model and may contain errors; “My notes” are the researcher's own.", "",
        "## The field" if level_of(study) == "field" else "## The gap", "", study["gap"], "",
        *([watch.status_line(study), ""] if watch.status_line(study) and level_of(study) != "field" else []),
        f"Field of the wider literature map: {ws.get('query', '')}", "",
    ]
    out += _subproblem_section(study["subproblem"])
    if study["overview_note"].strip():
        out += ["## My synthesis so far", "", study["overview_note"].strip(), ""]

    out += [f"## Reading list ({len(papers)} papers, {done} read)", ""]
    if study["data"].get("plan_rationale"):
        out += [study["data"]["plan_rationale"], ""]
    out += ["| # | Paper | Year | Role | Why it matters |", "|---|---|---|---|---|"]
    for i, p in enumerate(papers):
        why = (p["why"] or "").replace("|", "/")
        out.append(f"| {i + 1} | {p['title'].replace('|', '/')} | {p.get('year') or ''} | {STAGE_TITLES.get(p['stage'], p['stage'])} | {why} |")
    out.append("")

    out += ["## The papers", ""]
    for i, p in enumerate(papers):
        out += [f"### {i + 1}. {p['title']}", "", _cite(p) + (f" <{_link(p)}>" if _link(p) else ""), ""]
        facts = _fact_lines(rows.get(p["id"]), _FACTS if full else ("method", "key_contribution", "results", "limitations"))
        if facts:
            out += ["**Extracted facts**" + (" (from the abstract only)" if (rows.get(p["id"]) or {}).get("source") == "abstract" else ""), "", *facts, ""]
        elif p.get("abstract"):
            out += ["**Abstract**", "", p["abstract"][: 1500 if full else 500], ""]
        if full and facts and p.get("abstract"):
            out += ["**Abstract**", "", p["abstract"][:1500], ""]
        note = (p["study_note"] or "").strip()
        if note:
            out += ["**My notes**", "", note if full else note[:1200], ""]

    disputes = _disputes(db, wid, {p["id"] for p in papers}, {p["id"]: p["title"] for p in papers})
    if disputes:
        out += ["## Disagreements between these papers", "", *disputes, ""]
    if study["data"].get("not_covered"):
        out += ["## Known blind spots of this brief", "", study["data"]["not_covered"], ""]
    out += [
        "## How to use this brief", "",
        "Treat the above as the current state of knowledge about this gap. Useful requests: propose research directions that "
        "the listed work has not tried, and say which paper comes closest to each; find contradictions or untested assumptions "
        "across these papers; design the smallest experiment that would test a given idea against the strongest baseline here.", "",
    ]
    markdown = "\n".join(out).strip() + "\n"
    return {"markdown": markdown, "approx_tokens": len(markdown) // 4, "papers": len(papers)}


def notebook_markdown(db: Database, wid: str, sid: str) -> str | None:
    """The study as an organised notebook: synthesis, reading plan with progress, notes per paper, matrix."""
    study = db.get_study(wid, sid)
    if not study:
        return None
    papers = db.study_papers(sid)
    rows = db.matrix_rows(wid)
    done = sum(p["read_status"] == "done" for p in papers)
    out = [f"# {study['title']}", "", f"*Study notebook · exported from ResearchOS on {date.today().isoformat()} · {done} of {len(papers)} papers read*", "",
           "## The gap", "", study["gap"], ""]
    if watch.status_line(study):
        out += [watch.status_line(study), ""]
    out += _subproblem_section(study["subproblem"])
    out += ["## Synthesis", "", study["overview_note"].strip() or "*No synthesis notes yet.*", ""]

    out += ["## Reading plan", ""]
    if study["data"].get("plan_rationale"):
        out += [study["data"]["plan_rationale"], ""]
    numbers = {p["id"]: i + 1 for i, p in enumerate(papers)}
    for stage in STAGES:
        staged = [p for p in papers if p["stage"] == stage]
        if not staged:
            continue
        out += [f"### {STAGE_TITLES[stage]}", ""]
        for p in staged:
            box = "x" if p["read_status"] == "done" else " "
            state = " *(reading)*" if p["read_status"] == "reading" else ""
            out.append(f"- [{box}] **{numbers[p['id']]}. {p['title']}** ({p.get('year') or 'n.d.'}){state} — {p['why'] or 'added by hand'}")
        out.append("")

    out += ["## Notes by paper", ""]
    for p in papers:
        out += [f"### {numbers[p['id']]}. {p['title']}", "", _cite(p) + (f" <{_link(p)}>" if _link(p) else ""), ""]
        if p["look_for"]:
            out += [f"*Watch for:* {p['look_for']}", ""]
        facts = _fact_lines(rows.get(p["id"]))
        if facts:
            out += [*facts, ""]
        out += [(p["study_note"] or "").strip() or "*No notes yet.*", ""]

    with_rows = [p for p in papers if p["id"] in rows]
    if with_rows:
        def cell(value: object) -> str:
            text = ", ".join(value) if isinstance(value, list) else str(value or "")
            return text.replace("|", "/").replace("\n", " ")

        out += ["## Comparison matrix", "", "| # | Paper | Method | Datasets | Results | Limitations |", "|---|---|---|---|---|---|"]
        for p in with_rows:
            r = rows[p["id"]]
            out.append(f"| {numbers[p['id']]} | {cell(p['title'])} | {cell(r.get('method'))} | {cell(r.get('datasets'))} | {cell(r.get('results'))} | {cell(r.get('limitations'))} |")
        out.append("")
    return "\n".join(out).strip() + "\n"


def bibtex_entry(p: dict) -> str:
    first = (p["authors"][0].split()[-1] if p["authors"] and p["authors"][0].split() else "anon").lower()
    word = next((w for w in re.findall(r"[a-z]+", (p["title"] or "").lower()) if len(w) > 3), "paper")
    key = re.sub(r"[^a-z0-9]", "", f"{first}{p['year'] or ''}{word}")

    def esc(text: str) -> str:
        return (text or "").replace("{", "\\{").replace("}", "\\}")

    is_preprint = (p["venue"] or "").lower() in ("", "arxiv") or "arxiv" in (p["venue"] or "").lower()
    fields = [("title", "{" + esc(p["title"]) + "}"), ("author", esc(" and ".join(p["authors"]))), ("year", str(p["year"] or ""))]
    if is_preprint and p["arxiv_id"]:
        fields += [("eprint", p["arxiv_id"]), ("archivePrefix", "arXiv")]
    elif p["venue"]:
        fields.append(("journal", esc(p["venue"])))
    if p["doi"]:
        fields.append(("doi", p["doi"]))
    if p["url"]:
        fields.append(("url", p["url"]))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@{'misc' if is_preprint else 'article'}{{{key},\n{body}\n}}"


# ───────────────────────────── New papers that belong in a study ─────────────────────────────


async def impact_alerts(ctx: RunContext, new_paper_ids: list[str]) -> list[DeltaAlert]:
    """After an incremental update: which newly found papers belong in one of the reader's studies?"""
    db, wid = ctx.db, ctx.wid
    studies = [s for s in db.list_studies(wid) if level_of(s) != "field"][:6]  # every new paper "bears on" the whole field
    papers = [p for p in (db.get_paper(pid) for pid in new_paper_ids) if p and (p["abstract"] or p["tldr"])][:25]
    if not studies or not papers:
        return []
    pairs: list[tuple[dict, dict, str]] = []
    if ctx.llm.ready():
        try:
            result = await ctx.llm.structured(
                "lite", LLMStudyImpact,
                "Gaps the researcher is studying:\n"
                + "\n".join(f"S{i + 1}. {s['title']} — {s['gap'][:320]}" for i, s in enumerate(studies))
                + "\n\nNewly published papers:\n"
                + "\n\n".join(f"P{i + 1}. {p['title']} ({p['year'] or 'n.d.'})\n{(p['abstract'] or p['tldr'])[:600]}" for i, p in enumerate(papers))
                + "\n\nList only the (study, paper) pairs where the paper directly bears on that gap and belongs on its reading "
                "plan, with one line on why. Use the numbers after S and P. Most pairs do not qualify; return an empty list "
                "if none do.",
                system="You keep a researcher's reading plans current. Be literal about what each abstract claims.",
                purpose="delta_study_impact", ctx=ctx.billing, max_tokens=2000,
            )
            for item in result.items:
                if item.relevant and 1 <= item.study_n <= len(studies) and 1 <= item.paper_n <= len(papers):
                    pairs.append((studies[item.study_n - 1], papers[item.paper_n - 1], item.note.strip()))
        except LLMError as exc:
            ctx.log(f"Study-relevance check skipped: {exc}", "warn")
    else:
        records = [db.to_record(p) for p in papers]
        for s in studies:
            for p, score in zip(papers, query_builder.lexical_relevance([s["gap"]], records)):
                if score >= 0.55:
                    pairs.append((s, p, "Matches the vocabulary of this gap."))
    # The same findings go to each study's own "What's new" list, where they can be acted on.
    for s in studies:
        mine = [watch._item(db, p["id"], {"title": p["title"]}, "relevant", note, "update") for st, p, note in pairs if st["id"] == s["id"]]
        if mine and watch.add_items(db, wid, s["id"], mine):
            ctx.emit({"type": "study_updated", "id": s["id"]})
    return [
        DeltaAlert(severity="medium", kind="study_update", title=f"New paper for your study “{s['title']}”",
                   detail=f"“{p['title']}”. {note}".strip(), paper_id=p["id"], study_id=s["id"])
        for s, p, note in pairs
    ]
