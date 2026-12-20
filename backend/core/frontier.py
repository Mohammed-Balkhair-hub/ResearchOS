"""Frontier scan — research gaps that have earned the name.

Proposing gaps from a broad literature map produces ideas that sound open and turn out to be
solved: the map only shows what its seed search happened to surface. This module goes deep
before it proposes anything, and tries to kill every proposal before it is shown.

  1. Decompose    the map into concrete sub-problems (reasoning tier).
  2. Deep-dive    each sub-problem with its own targeted search, well beyond the map, and measure
                  its maturity from the literature itself: size, growth by year, age, surveys.
  3. Assess       what is convincingly solved and what is still open in each (workhorse tier).
  4. Select       the frontier: sub-problems that are young, still accelerating and have open
                  aspects. Their key papers are merged into the map, so it grows where it matters.
  5. Claim        gaps only inside frontier sub-problems, each as a falsifiable statement of
                  absence together with the queries that would find a refuting paper (reasoning tier).
  6. Verify       hunt for the refuting paper, two rounds, the second steered by what the first
                  found. Solved → ruled out and kept on record with the solver. Partly solved →
                  narrowed to what is actually left and checked again. Only survivors are gaps.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, timedelta

from . import config, graph_auditor, query_builder
from .db import new_id, now_iso
from .discovery import SourceUnavailable
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import (
    LLMClaim, LLMClaims, LLMSubfieldAssessment, LLMSubproblems, LLMVerification, PaperRecord,
)
from .synthesis_agents import _digest, _listing, _live_search, _map_overview, _rank_by_similarity

MAX_SUBPROBLEMS = 8
FRONTIER_SIZE = 4
CLAIMS_PER_SUBPROBLEM = 2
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


def frontier_score(profile: dict, open_points: int, total: int) -> float:
    """Where new work has the best odds: not settled, accelerating, with identified open aspects.
    A sub-field with almost no literature is discounted: it may be a wording artefact, not a frontier."""
    openness = min(1.0, open_points / 4.0)
    score = 0.5 * (1.0 - profile["maturity"]) + 0.25 * profile["momentum"] + 0.25 * openness
    if total < 5:
        score *= 0.6
    return round(score, 3)


# ───────────────────────────── 1. Decompose ─────────────────────────────


async def decompose(ctx: RunContext) -> list[dict]:
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    digest, chosen = _digest(ctx, limit=60)
    if len(chosen) < 8:
        raise LLMError("The map needs at least a handful of papers before it can be decomposed. Build the map first.")
    result = await ctx.llm.structured(
        "reasoning", LLMSubproblems,
        f"Research direction: {ws.get('query', '')}\n\n"
        f"Clusters found in the citation graph:\n{_map_overview(db, wid, db.workspace_papers(wid)) or '(not clustered)'}\n\n"
        f"Papers in the map (numbered):\n{digest}\n\n"
        f"Break this field into {MAX_SUBPROBLEMS - 2}-{MAX_SUBPROBLEMS} distinct technical sub-problems that researchers actually "
        "work on as separate lines of work (for example, for 3D Gaussian splatting: sparse-view reconstruction, "
        "compression, dynamic scenes, anti-aliasing, relighting). Rules:\n"
        "- A sub-problem is a problem, not a method family and not a venue or an application sector.\n"
        "- Make them non-overlapping and at the same level of granularity; include young lines of work even if only "
        "one or two papers in the map belong to them.\n"
        "- core_query must be the words such papers really use (it is matched literally against titles and "
        "abstracts), so prefer the established term over a paraphrase and do not add generic words.\n"
        "- alt_queries name the same sub-problem in another community's vocabulary.",
        system="You are a senior researcher who knows how this field is organised and what its open fronts are.",
        purpose="frontier_decompose", ctx=ctx.billing, max_tokens=6000,
    )
    subs: list[dict] = []
    seen: set[str] = set()
    for item in result.subproblems[:MAX_SUBPROBLEMS]:
        core = " ".join(query_builder.tokenize(item.core_query)[:5])
        if not core or core in seen:
            continue
        seen.add(core)
        subs.append({
            "id": new_id("s"), "name": item.name.strip(), "definition": item.definition.strip(), "core_query": core,
            "alt_queries": [q.strip() for q in item.alt_queries if q.strip()][:2],
            "map_paper_ids": [chosen[n - 1]["id"] for n in item.paper_ns if 1 <= n <= len(chosen)],
        })
    if len(subs) < 2:
        raise LLMError("The model could not split this field into sub-problems. Try again or use a stronger reasoning model.")
    return subs


# ───────────────────────────── 2-3. Deep-dive and assess ─────────────────────────────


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
    tasks = [src.oa_year_counts(core), src.oa_search(core, 25), src.arxiv_search(core, 20)]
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
                alt_total, alt_years = await src.oa_year_counts(alt)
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
    scored = sorted(
        zip(items, lexical),
        key=lambda pair: pair[1] + 0.12 * max(0.0, 1 - (this_year - (pair[0][1].year or this_year - 6)) / 6) + 0.05 * min(1.0, math.log1p(pair[0][1].citation_count) / 8),
        reverse=True,
    )
    ranked = [item for item, score in scored if score >= 0.2] or [item for item, _ in scored]
    # A count this small next to a sizeable search pool is a failed measurement, not a tiny field.
    reliable = measured and (total >= 5 or len(ranked) < 8)
    sub["total_papers"] = total if reliable else None
    sub["by_year"] = {str(y): c for y, c in sorted(by_year.items()) if this_year - 9 <= y <= this_year} if reliable else {}
    sub["surveys"] = sum(1 for _, rec in ranked[:40] if _SURVEY.search(rec.title))
    sub["pool_size"] = len(ranked)
    return ranked


async def assess(ctx: RunContext, sub: dict, pool: list[tuple[str, PaperRecord]]) -> None:
    """What is solved and what is open in one sub-problem, judged from its own literature."""
    in_map = {p["id"] for p in ctx.db.workspace_papers(ctx.wid, include_hidden=True)}
    listed = pool[:24]
    sub["summary"], sub["solved"], sub["open"], crowded = "", [], [], False
    if len(listed) >= 3:
        by_year = ", ".join(f"{y}: {c}" for y, c in sub["by_year"].items()) or "unknown"
        try:
            result = await ctx.llm.structured(
                "workhorse", LLMSubfieldAssessment,
                f"Sub-problem: {sub['name']}\nDefinition: {sub['definition']}\n"
                f"Papers whose title or abstract match “{sub['core_query']}”: {sub['total_papers'] if sub['total_papers'] is not None else 'unknown'} "
                f"(per year — {by_year}).\n\n"
                f"Its most relevant and most recent papers (numbered):\n{_listing(listed, 520)}\n\n"
                "Assess the state of this sub-problem from these papers only.\n"
                "- solved: aspects where the listed work reports convincing results; name the aspect, not the paper.\n"
                "- open: aspects the papers themselves flag as unsolved, fail on, avoid, or that nobody here attempts. "
                "Be specific (a condition, a scale, a data regime, a guarantee), never generic ('more evaluation').\n"
                "- crowded: true if many of these papers are near-identical incremental variants.\n"
                "Cite the supporting paper number for each point where one exists.",
                system="You are a meticulous area chair summarising the state of a sub-field. Report what the evidence shows, not what is fashionable.",
                purpose="frontier_assess", ctx=ctx.billing, max_tokens=3500,
            )
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Could not assess “{sub['name']}”: {exc}", "warn")
            result = None
        if result is not None:
            def point(p) -> dict:
                ref = _as_prior(ctx, *listed[p.n - 1], in_map) if 1 <= p.n <= len(listed) else None
                return {"point": p.point.strip(), "paper": ref}

            sub["summary"] = result.summary.strip()
            sub["solved"] = [point(p) for p in result.solved if p.point.strip()][:6]
            sub["open"] = [point(p) for p in result.open if p.point.strip()][:6]
            crowded = result.crowded
    if sub["total_papers"] is None:
        # No reliable size: estimate from the papers the deep-dive actually found.
        found_years: dict[int, int] = {}
        for _, rec in pool:
            if rec.year:
                found_years[rec.year] = found_years.get(rec.year, 0) + 1
        profile = maturity_profile(len(pool), found_years, sub["surveys"], crowded)
    else:
        profile = maturity_profile(sub["total_papers"], {int(y): c for y, c in sub["by_year"].items()}, sub["surveys"], crowded)
    sub.update(profile)
    sub["crowded"] = crowded
    sub["frontier_score"] = frontier_score(profile, len(sub["open"]), sub["total_papers"] if sub["total_papers"] is not None else len(pool))
    if sub["total_papers"] is None:
        sub["frontier_score"] = round(sub["frontier_score"] * 0.85, 3)  # an estimate deserves less confidence than a measurement
    sub["key_papers"] = [_as_prior(ctx, pid, rec, in_map) for pid, rec in pool[:6]]
    sub["is_frontier"] = False


# ───────────────────────────── 5. Claim ─────────────────────────────


async def propose_claims(ctx: RunContext, sub: dict, pool: list[tuple[str, PaperRecord]], avoid: list[str]) -> list[tuple[LLMClaim, list[tuple[str, PaperRecord]]]]:
    listed = pool[:22]
    matrix = ctx.db.matrix_rows(ctx.wid)
    facts = []
    for i, (pid, _) in enumerate(listed):
        row = matrix.get(pid)
        if row and (row.get("limitations") or row.get("future_work")):
            facts.append(f"[{i + 1}] limitations: {row.get('limitations', '')[:260]} | future work: {row.get('future_work', '')[:200]}")
    solved = "\n".join(f"- {p['point']}" for p in sub["solved"]) or "- (none identified)"
    open_points = "\n".join(f"- {p['point']}" for p in sub["open"]) or "- (none identified)"
    result = await ctx.llm.structured(
        "reasoning", LLMClaims,
        f"Sub-problem: {sub['name']} — {sub['definition']}\n"
        f"Stage: {sub['stage']} (about {sub['total_papers'] or 'an unknown number of'} papers; output growing ×{sub.get('growth') or '?'} over two years).\n\n"
        f"Already solved in this sub-problem:\n{solved}\n\nStill open according to its literature:\n{open_points}\n\n"
        f"Its literature (numbered):\n{_listing(listed, 560)}\n\n"
        + ("Limitations and future work extracted from full texts:\n" + "\n".join(facts) + "\n\n" if facts else "")
        + (f"Do not repeat these earlier proposals: {'; '.join(avoid)}\n\n" if avoid else "")
        + f"Propose the {CLAIMS_PER_SUBPROBLEM} research gaps in this sub-problem most worth months of work. For each:\n"
        "- claim: a precise, falsifiable statement of absence ('No published method …', 'No evaluation of … under …'). "
        "It must be narrow enough that one paper could refute it, and must not be something the listed papers already do.\n"
        "- kill_queries: three keyword queries that would find such a refuting paper if it exists. Write them the way "
        "that paper's own title would read, each in different vocabulary. You are trying to get your claim refuted now "
        "rather than after months of work.\n"
        "- evidence: listed papers showing the absence (they attempt nearby things, or state the limitation).\n"
        "- proposed_approach, first_experiment (about two weeks), and honest 1-5 scores for novelty, feasibility, impact.\n"
        "Prefer gaps the open aspects above point at. Do not propose generic gaps.",
        system=(
            "You are a principal investigator choosing what your lab works on next. You only back gaps you would bet "
            "your own time on, and you assume a sharp reviewer will search for prior work the moment they read the claim."
        ),
        purpose="frontier_claims", ctx=ctx.billing, max_tokens=7000,
    )
    return [(claim, listed) for claim in result.claims[:CLAIMS_PER_SUBPROBLEM] if claim.claim.strip()]


# ───────────────────────────── 6. Verify ─────────────────────────────

_VERIFY_SYSTEM = (
    "You are checking whether a claimed research gap is real. Your job is to refute the claim if the evidence allows. "
    "Be literal about what each abstract says it does: a paper 'solves' the claim only if it does the specific thing "
    "claimed to be missing, under the stated conditions; work on the same topic that does not do that is 'adjacent'. "
    "Do not be charitable to the claim, and do not refute it with a paper that merely sounds related."
)


async def verify(ctx: RunContext, gap: dict, pool: list[tuple[str, PaperRecord]], kill_queries: list[str]) -> None:
    """Try to refute `gap['claim']`. Mutates the gap: verification trail, final claim, status."""
    in_map = {p["id"] for p in ctx.db.workspace_papers(ctx.wid, include_hidden=True)}
    queries = [q.strip() for q in kill_queries if q.strip()][:3] or [gap["title"]]
    screened: dict[str, PaperRecord] = {}
    rounds: list[dict] = []
    closest: dict[str, dict] = {}
    searches = 0
    solved_by = None
    refined = False
    for round_no in (1, 2):
        found = dict(await _live_search(ctx, queries, openalex_queries=1))
        searches += len(queries)
        if round_no == 1:
            # The sub-problem's own literature is where a solver is most likely to be hiding.
            for pid, rec in _rank_by_similarity(gap["claim"], pool, 8):
                found.setdefault(pid, rec)
        fresh = [(pid, rec) for pid, rec in found.items() if pid not in screened]
        listed = _rank_by_similarity(f"{gap['title']}. {gap['claim']}", fresh, 14)
        for pid, rec in listed:
            screened[pid] = rec
        if not listed:
            rounds.append({"queries": queries, "screened": 0, "verdict": "open", "note": "The search returned nothing new for these queries."})
            break
        result = await ctx.llm.structured(
            "workhorse", LLMVerification,
            f"Claimed research gap:\n<claim>{gap['claim']}</claim>\nContext: {gap['title']} — sub-problem “{(gap.get('subproblem') or {}).get('name', '')}”.\n\n"
            f"Results of a prior-work search (numbered):\n{_listing(listed, 620)}\n\n"
            "Decide:\n"
            "- 'solved' if a result does what the claim says nobody has done (give its number in solver_n);\n"
            "- 'partially_solved' if results cover part of it; then rewrite the claim in residual_claim so it covers only "
            "what is still not done, keeping it precise and falsifiable;\n"
            "- 'open' if nothing here does it.\n"
            "List in findings only the results that solve or partially address the claim, with one line on exactly what "
            "they do. If a refuting paper could plausibly exist under vocabulary this search did not use, give up to two "
            "followup_queries; otherwise leave them empty.",
            system=_VERIFY_SYSTEM, purpose="frontier_verify", ctx=ctx.billing, max_tokens=3000,
        )
        for f in result.findings:
            if 1 <= f.n <= len(listed) and f.relation in ("solves", "partial"):
                pid, rec = listed[f.n - 1]
                closest[pid] = _as_prior(ctx, pid, rec, in_map, f.note.strip())
        rounds.append({"queries": queries, "screened": len(listed), "verdict": result.verdict, "note": result.note.strip()})
        if result.verdict == "solved":
            n = result.solver_n if 1 <= result.solver_n <= len(listed) else next((f.n for f in result.findings if f.relation == "solves" and 1 <= f.n <= len(listed)), 0)
            if n:
                pid, rec = listed[n - 1]
                solved_by = closest.get(pid) or _as_prior(ctx, pid, rec, in_map, result.note.strip())
                break
            # "Solved" without a paper to point at is not evidence; treat as unresolved and keep looking.
            rounds[-1]["verdict"] = "open"
        elif result.verdict == "partially_solved" and len(result.residual_claim.strip()) > 30:
            gap["original_claim"] = gap.get("original_claim") or gap["claim"]
            gap["claim"] = result.residual_claim.strip()
            refined = True
        queries = [q.strip() for q in result.followup_queries if q.strip()][:2]
        if not queries:
            break

    status = "ruled_out" if solved_by else "refined" if refined else "verified"
    prior = sorted(closest.values(), key=lambda p: p["overlap"] == "")[:6]
    gap["verification"] = {"status": status, "searches": searches, "screened": len(screened), "rounds": rounds, "solved_by": solved_by}
    gap["novelty_check"] = {
        "verdict": "likely_addressed" if solved_by else "partially_addressed" if refined else "open",
        "rationale": rounds[-1]["note"] if rounds else "", "prior_work": prior, "checked_at": now_iso(),
    }
    if solved_by:
        gap["status"] = "ruled_out"
    if refined:
        gap["description"] = gap["claim"]


# ───────────────────────────── Orchestration ─────────────────────────────


async def run(ctx: RunContext) -> dict:
    db, wid = ctx.db, ctx.wid
    stats = {"subproblems": 0, "frontier": 0, "proposed": 0, "verified": 0, "refined": 0, "ruled_out": 0}

    ctx.progress("Splitting the field into sub-problems", 0.04)
    subs = await decompose(ctx)
    stats["subproblems"] = len(subs)
    ctx.log(f"{len(subs)} sub-problems: " + " · ".join(s["name"] for s in subs))

    ctx.progress("Deep-diving each sub-problem", 0.12)
    pools: dict[str, list[tuple[str, PaperRecord]]] = {}

    async def dive(sub: dict) -> None:
        pools[sub["id"]] = await deep_dive(ctx, sub)
        await assess(ctx, sub, pools[sub["id"]])

    await asyncio.gather(*(dive(s) for s in subs))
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
    db.replace_subproblems(wid, subs)
    ctx.emit({"type": "gaps_updated"})
    for s in subs:
        size = f"{s['total_papers']:,} papers" if s["total_papers"] is not None else f"size not measurable, {s['pool_size']} papers found"
        growth = f", ×{s['growth']} in two years" if s.get("growth") else ""
        ctx.log(f"{'▲ frontier' if s['is_frontier'] else '  settled '} {s['name']}: {s['stage']} ({size}{growth}), {len(s['open'])} open aspects")
    if not frontier:
        raise LLMError("No sub-problem showed open aspects to build on. Extract more matrix rows or widen the map, then scan again.")

    # Grow the map where it matters: the frontier's key papers join the citation graph.
    ctx.progress("Extending the map into the frontier", 0.42)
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

    ctx.progress("Stating candidate gaps", 0.48)
    avoid = [g["title"] for g in db.gaps(wid) if g["status"] in ("saved", "dismissed")]
    proposals = await asyncio.gather(*(propose_claims(ctx, s, pools[s["id"]], avoid) for s in frontier), return_exceptions=True)
    candidates: list[tuple[dict, list[tuple[str, PaperRecord]], list[str]]] = []
    for sub, result in zip(frontier, proposals):
        if isinstance(result, BudgetExceeded):
            raise result
        if isinstance(result, Exception):
            ctx.log(f"No gaps proposed for “{sub['name']}”: {result}", "warn")
            continue
        for claim, listed in result:
            evidence = [
                {"paper_id": listed[e.n - 1][0], "title": listed[e.n - 1][1].title, "note": e.note}
                for e in claim.evidence if 1 <= e.n <= len(listed)
            ]
            gap = {
                "id": new_id("g"), "title": claim.title.strip(), "description": claim.claim.strip(), "claim": claim.claim.strip(),
                "gap_type": claim.gap_type, "evidence": evidence, "why_now": claim.why_it_matters.strip(),
                "proposed_approach": claim.proposed_approach.strip(), "first_experiment": claim.first_experiment.strip(),
                "novelty": claim.novelty, "feasibility": claim.feasibility, "impact": claim.impact,
                "subproblem": {"id": sub["id"], "name": sub["name"], "stage": sub["stage"]},
                "verification": None, "novelty_check": {"verdict": "unchecked", "rationale": "", "prior_work": [], "checked_at": None},
                "status": "new", "created_at": now_iso(),
                "rank_score": round(0.5 * sub["frontier_score"] + 0.5 * (claim.novelty + claim.impact + claim.feasibility) / 15.0, 3),
            }
            candidates.append((gap, pools[sub["id"]], claim.kill_queries))
    stats["proposed"] = len(candidates)
    if not candidates:
        raise LLMError("The model proposed no gaps in the frontier sub-problems. Try again or use a stronger reasoning model.")
    db.clear_unsaved_gaps(wid)
    ctx.log(f"{len(candidates)} candidate gaps stated. Now trying to refute each one against live prior-work searches…")

    for i, (gap, pool, kill_queries) in enumerate(candidates):
        ctx.progress(f"Trying to refute gap {i + 1} of {len(candidates)}", 0.52 + 0.46 * i / len(candidates))
        try:
            await verify(ctx, gap, pool, kill_queries)
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Verification failed for “{gap['title'][:60]}”: {exc}", "warn")
            gap["verification"] = {"status": "unverified", "searches": 0, "screened": 0, "rounds": [], "solved_by": None}
        status = (gap["verification"] or {}).get("status", "unverified")
        if status in stats:
            stats[status] += 1
        verdict = {
            "verified": "survived", "refined": "narrowed to what is still open", "unverified": "could not be checked",
            "ruled_out": f"ruled out — already done by “{((gap['verification'] or {}).get('solved_by') or {}).get('title', '')[:70]}”",
        }[status]
        ctx.log(f"Gap {i + 1}/{len(candidates)} “{gap['title'][:70]}”: {verdict}.", "warn" if status == "ruled_out" else "info")
        db.save_gap(wid, gap)
        ctx.emit({"type": "gaps_updated"})
    return stats
