"""Ideas on demand — proposed for one gap, from its evidence, and searched for before they are shown.

The frontier scan stops at gaps on purpose (see frontier.py). An idea is worth reading only when it
starts from a gap that survived a check, knows what is already solved next to it, and has itself
been looked for in the literature. So nothing here runs by default; the reader asks for ideas on a
gap, on a sub-problem's strongest gaps, or inside a study:

  1. Pack       everything the scan knows about the target: the gap and the words of the papers that
                state it, the nearest solved work and what separates the two, the closest papers and
                where they stop, what the check ruled out, how the sub-problem's key papers work, and
                mechanisms from the rest of the map that could be borrowed. A study adds the
                reader's own notes.
  2. Propose    a handful of candidates along different routes (reasoning tier): borrow a mechanism
                from elsewhere, drop an assumption every paper shares, reconcile a trade-off, make the
                gap measurable. Each names its evidence, its smallest experiment and what would kill it.
  3. Search     for each candidate, the same way a gap is checked: is there a paper that already does
                this? Done → dropped, and kept on record with the paper. Partly done → kept, with the
                closest work and what the idea still adds. A search that read little says so.

What comes out is a starting point that has been looked for, not a paper. The stress test
(synthesis_agents.critique_idea) is the next step, and it is given the same frontier context.
"""

from __future__ import annotations

import asyncio

from . import frontier, frontier_view, query_builder, watch
from .db import Database, new_id, now_iso
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import LLMIdea, LLMIdeaCheck, LLMIdeas, PaperRecord
from .synthesis_agents import _listing, _overlap, _rank_by_similarity, _tokens

MAX_TARGETS = 3   # gaps one request covers when it is made for a whole sub-problem
CANDIDATES = 6    # ideas asked of the model
KEPT = 4          # ideas shown after the search
THIN_SEARCH = 6   # a search that read fewer papers than this says little about novelty

ROUTE_LABEL = {
    "transfer": "Borrowed mechanism", "drop_assumption": "Drops a shared assumption", "reconcile": "Reconciles a trade-off",
    "measure": "Makes the gap measurable", "other": "",
}

_SYSTEM = (
    "You are a senior researcher who has published repeatedly at the top venues of this field and now advises a strong "
    "PhD student on what to work on next. You propose only ideas that are specific, falsifiable and justified by evidence, "
    "you know that most first ideas have already been done, and you say plainly when something rests on a guess."
)
_CHECK_SYSTEM = (
    "You are a meticulous reviewer checking a proposed research idea against search results before anyone spends time on it. "
    "You judge only from the results shown. A paper on the same topic is not the same idea; a paper that uses the same "
    "mechanism for the same problem is."
)


# ───────────────────────────── What the request is about ─────────────────────────────


def _strongest(sub: dict, limit: int) -> list[dict]:
    order = {"corroborated": 0, "single": 1, "inferred": 2}
    level = {name: i for i, name in enumerate(frontier_view.LEVELS)}
    return sorted(sub.get("open") or [], key=lambda pt: (order[frontier_view.support_of(pt)], level[frontier_view.openness(pt)]))[:limit]


def resolve(db: Database, wid: str, options: dict) -> dict:
    """What ideas are asked for: {kind, sub, targets, study}. Raises ValueError when it no longer exists."""
    study_id, sub_id, gap = options.get("study_id"), options.get("subproblem_id"), (options.get("gap") or "").strip()
    if study_id:
        study = db.get_study(wid, study_id)
        if not study:
            raise ValueError("Study not found.")
        found = watch.gap_point(db, wid, study)
        return {"kind": "study", "sub": found["sub"], "targets": [found["point"] or {"point": study["gap"]}], "study": study}
    sub = next((s for s in db.subproblems(wid) if s["id"] == sub_id), None)
    if not sub:
        raise ValueError("That sub-problem is not in the current scan. Scan the frontier, then ask again.")
    if gap:
        point = next((pt for pt in sub.get("open") or [] if gap in (pt["point"], pt.get("original"))), None)
        if not point:
            raise ValueError("That gap is no longer in the scan: a re-check may have reworded it or ruled it out.")
        return {"kind": "gap", "sub": sub, "targets": [point], "study": None}
    targets = _strongest(sub, MAX_TARGETS)
    if not targets:
        raise ValueError("This sub-problem has no open gap to propose ideas for.")
    return {"kind": "subproblem", "sub": sub, "targets": targets, "study": None}


# ───────────────────────────── The pack ─────────────────────────────


def _ref(paper: dict | None) -> str:
    return f"{paper['title']} ({paper.get('year') or 'n.d.'})" if paper else ""


def _facts(row: dict | None, paper: dict, limit: int) -> str:
    """How a paper works, from the matrix when it was read and from its abstract otherwise."""
    if row:
        parts = [f"{label}: {row[key]}" for key, label in (("method", "method"), ("key_contribution", "contribution"), ("limitations", "limitation")) if row.get(key)]
        if parts:
            return "; ".join(parts)[:limit]
    return (paper.get("tldr") or paper.get("abstract") or "")[:limit]


def _target_block(n: int, pt: dict) -> str:
    out = [f"[G{n}] {pt['point']}"]
    if pt.get("check") or pt.get("support"):
        out.append(f"    how open: {frontier_view.LEVEL_LABEL[frontier_view.openness(pt)]}; {frontier_view.SUPPORT_LABEL[frontier_view.support_of(pt)].format(n=1 + len(pt.get('also_in') or []))}")
    voices = [(pt.get("paper"), pt.get("quote"))] + [(a, a.get("quote")) for a in pt.get("also_in") or []]
    for paper, quote in voices:
        if paper and quote:
            out.append(f"    stated by {_ref(paper)}: “{quote}”")
    near = pt.get("near_solved")
    if near:
        out.append(f"    nearest solved work: {near['point']}" + (f" ({_ref(near.get('paper'))})" if near.get("paper") else ""))
        if near.get("differs"):
            out.append(f"    what the gap needs beyond it: {near['differs']}")
    check = pt.get("check") or {}
    if check.get("note"):
        out.append(f"    what a search for existing work found: {check['note']}")
    for c in check.get("closest") or []:
        out.append(f"    closest existing work: {_ref(c)}" + (f": {c['overlap']}" if c.get("overlap") else ""))
    return "\n".join(out)


def pack(ctx: RunContext, request: dict) -> str:
    """Everything the model may build on, numbered so that an idea can say what it rests on."""
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    sub, targets, study = request["sub"], request["targets"], request["study"]
    rows = db.matrix_rows(wid)
    out = [f"Field: {ws.get('query', '')}"]
    if sub:
        out += [f"Sub-problem: {sub['name']}. {sub.get('definition', '')}", f"Where it stands: {sub.get('summary', '')}"]
    out += ["", "TARGET GAP" + ("S" if len(targets) > 1 else "") + " (what the ideas must close or decisively narrow):",
            *(_target_block(i, pt) for i, pt in enumerate(targets, start=1))]

    if sub:
        if sub.get("solved"):
            out += ["", "ALREADY SOLVED in this sub-problem (do not propose these again):",
                    *(f"- {pt['point']}" + (f" ({_ref(pt['paper'])})" if pt.get("paper") else "") for pt in sub["solved"])]
        if sub.get("ruled_out"):
            out += ["", "RULED OUT (looked open until a search found the paper that does it; do not propose these):",
                    *(f"- {pt['point']} Done by {_ref(pt.get('solved_by')) or 'an existing paper'}." for pt in sub["ruled_out"])]
        others = [pt for pt in sub.get("open") or [] if all(pt is not t for t in targets)]
        if others:
            out += ["", "Other open points of this sub-problem (context, not targets):", *(f"- {pt['point']}" for pt in others[:4])]

    # How the papers of this niche work: a study's reading plan when there is one, the sub-problem's pool otherwise.
    own_ids = [p["id"] for p in db.study_papers(study["id"])] if study else []
    own_ids += [pid for pid in (sub or {}).get("pool_ids") or [] if pid not in own_ids]
    own = [p for p in (db.get_paper(pid) for pid in own_ids) if p]
    # First the papers the gap itself rests on (who states it, the nearest solved work), then the ones read in full.
    behind = {pt.get("source_id") for pt in targets} | {
        ref.get("title") for pt in targets for ref in [*(pt.get("also_in") or []), (pt.get("near_solved") or {}).get("paper") or {}, pt.get("paper") or {}]}
    own.sort(key=lambda p: (p["id"] not in behind and p["title"] not in behind, p["id"] not in rows))
    if own:
        out += ["", "HOW THE KEY PAPERS OF THIS NICHE WORK:",
                *(f"[K{i}] {p['title']} ({p.get('year') or 'n.d.'}): {_facts(rows.get(p['id']), p, 420)}" for i, p in enumerate(own[:8], start=1))]

    # Mechanisms to borrow: what the rest of the map does that reads closest to the gap, and what other sub-problems have solved.
    wanted = _tokens(" ".join(f"{pt['point']} {(pt.get('near_solved') or {}).get('differs', '')}" for pt in targets))
    elsewhere = [p for p in db.workspace_papers(wid) if p["id"] not in set(own_ids)]
    elsewhere.sort(key=lambda p: (p["id"] in rows, _overlap(wanted, f"{p['title']} {_facts(rows.get(p['id']), p, 600)}")), reverse=True)
    if elsewhere:
        out += ["", "MECHANISMS FROM ELSEWHERE IN THE FIELD (candidates to borrow):",
                *(f"[M{i}] {p['title']} ({p.get('year') or 'n.d.'}): {_facts(rows.get(p['id']), p, 360)}" for i, p in enumerate(elsewhere[:8], start=1))]
    solved_elsewhere = [(s["name"], pt) for s in db.subproblems(wid) if not sub or s["id"] != sub["id"] for pt in (s.get("solved") or [])[:2]]
    if solved_elsewhere:
        out += ["", "SOLVED IN OTHER SUB-PROBLEMS of this field:",
                *(f"[S{i}] ({name}) {pt['point']}" for i, (name, pt) in enumerate(solved_elsewhere[:8], start=1))]

    if study:
        notes = [(p["title"], (p.get("study_note") or "").strip()) for p in db.study_papers(study["id"])]
        notes = [(title, note) for title, note in notes if note]
        if (study.get("overview_note") or "").strip() or notes:
            out += ["", "THE RESEARCHER'S OWN NOTES on this gap (their reading so far; take their observations seriously):"]
            if (study.get("overview_note") or "").strip():
                out.append(study["overview_note"].strip()[:2500])
            out += [f"- on “{title[:80]}”: {note[:500]}" for title, note in notes[:8]]
    return "\n".join(out)


# ───────────────────────────── Propose ─────────────────────────────


async def propose(ctx: RunContext, material: str, targets: int) -> list[LLMIdea]:
    result = await ctx.llm.structured(
        "reasoning", LLMIdeas,
        f"{material}\n\n"
        f"Propose up to {CANDIDATES} research ideas that would close, or decisively narrow, " + ("the target gap." if targets == 1 else "one of the target gaps.") + "\n\n"
        "Rules:\n"
        "- Each idea attacks a target gap as it is stated. Give its number in gap_n.\n"
        "- An idea is a mechanism someone could start implementing next week, not a direction. “Apply a larger model”, or a "
        "popular technique named without a reason it removes the obstacle the gap states, is not an idea.\n"
        "- Take different routes, and use each one the material supports: transfer (borrow a mechanism from an [M] or [S] item, "
        "or from a neighbouring field you know, and say what in the gap's difficulty matches what that mechanism handles), "
        "drop_assumption (remove something every [K] paper assumes), reconcile (one design that gets what two branches each "
        "get separately), measure (a benchmark, protocol or diagnostic, when missing measurement is what blocks progress).\n"
        "- Never propose what is listed as ALREADY SOLVED or RULED OUT, or what a “closest existing work” already does. "
        "The pitch says what the idea supplies that the closest work lacks.\n"
        "- why_it_could_work names the evidence it rests on ([K2], [M1], [S3], a quoted sentence). Where it rests on knowledge "
        "that is not in the material, write “not in the material:” before that part.\n"
        "- experiment is the smallest test: data named in the material where there is any, the strongest baseline by name, "
        "the metric, and the result that would count as success.\n"
        "- kill is the outcome that would show the idea is wrong.\n"
        "- queries: what a paper that ALREADY does this idea would be titled or abstracted as. They are used to search for it.\n"
        "Prefer ideas whose success would matter beyond one dataset. Return fewer ideas rather than weak ones.",
        system=_SYSTEM, purpose="ideas_propose", ctx=ctx.billing, max_tokens=9000,
    )
    seen: set[str] = set()
    ideas = []
    for idea in result.ideas:
        key = " ".join(sorted(_tokens(idea.title)))
        if idea.title.strip() and idea.mechanism.strip() and key not in seen:
            seen.add(key)
            ideas.append(idea)
    return ideas[:CANDIDATES]


# ───────────────────────────── Search for each candidate ─────────────────────────────


def _idea_text(idea: LLMIdea | dict) -> str:
    get = idea.get if isinstance(idea, dict) else lambda key: getattr(idea, key, "")
    return f"{get('title')}. {get('pitch')} {get('mechanism')}"


async def check(ctx: RunContext, idea: LLMIdea, target: dict, anchors: list[str]) -> dict:
    """Look for a paper that already does `idea`. Returns its check: verdict, what was read, the closest work."""
    workspace = ctx.db.workspace_papers(ctx.wid, include_hidden=True)
    in_map = {p["id"] for p in workspace}
    queries = [" ".join(query_builder.tokenize(q)[:7]) for q in idea.queries if q.strip()][:2] or [" ".join(query_builder.tokenize(idea.title)[:6])]
    queries[0] = frontier._anchored(queries[0], anchors)  # the first in this field; the second is another community's wording and stays as it is
    out = {"verdict": "unchecked", "screened": 0, "note": "", "difference": "", "closest": [], "done_by": None, "thin": False, "queries": queries}
    found = await frontier._search_solvers(ctx, queries, None, arxiv=True)
    external = len(found)
    text = _idea_text(idea)
    # The papers the gap's own check found closest are the first thing an idea has to differ from.
    for ref in (target.get("check") or {}).get("closest") or []:
        paper = ctx.db.get_paper(ref["paper_id"]) if ref.get("paper_id") else ctx.db.paper_by_title(ref.get("title") or "")
        if paper:
            found.setdefault(paper["id"], Database.to_record(paper))
    for pid, rec in _rank_by_similarity(text, [(p["id"], Database.to_record(p)) for p in workspace if not p["hidden"]], 6):
        found.setdefault(pid, rec)
    listed: list[tuple[str, PaperRecord]] = _rank_by_similarity(f"{text} {' '.join(queries)}", list(found.items()), 14)
    if not listed:
        out["note"] = "The search returned nothing to check this against."
        return out
    result = await ctx.llm.structured(
        "workhorse", LLMIdeaCheck,
        f"A research idea proposed for this open problem:\n<gap>{target['point']}</gap>\n\n"
        f"<idea>\n{idea.title}\n{idea.pitch}\nMechanism: {idea.mechanism}\n</idea>\n\n"
        f"Results of a search for work that already does this (numbered):\n{_listing(listed, 620)}\n\n"
        "Decide:\n"
        "- 'done' if a result uses essentially this mechanism for this problem (give its number in solver_n);\n"
        "- 'partly_done' if results do part of it: the same mechanism on a neighbouring problem, or this problem with a weaker "
        "form of the mechanism. Then say in difference what the idea still adds over the closest one;\n"
        "- 'novel' if nothing here does it.\n"
        "List in findings only the results that do the idea ('same') or part of it ('partial'), with one line on exactly what "
        "they do. A paper that merely works on the same topic is 'adjacent' and is left out.",
        system=_CHECK_SYSTEM, purpose="ideas_check", ctx=ctx.billing, max_tokens=2000,
    )
    closest = {}
    for f in result.findings:
        if 1 <= f.n <= len(listed) and f.relation in ("same", "partial"):
            pid, rec = listed[f.n - 1]
            closest[pid] = frontier._as_prior(ctx, pid, rec, in_map, f.note.strip())
    verdict = result.verdict
    if verdict == "done":
        n = result.solver_n if 1 <= result.solver_n <= len(listed) else next((f.n for f in result.findings if f.relation == "same" and 1 <= f.n <= len(listed)), 0)
        if n:
            pid, rec = listed[n - 1]
            out["done_by"] = closest.get(pid) or frontier._as_prior(ctx, pid, rec, in_map, result.note.strip())
        else:  # "done" without a paper to point at is not evidence
            verdict = "partly_done" if closest else "novel"
    out.update(verdict=verdict, screened=len(listed), note=result.note.strip(), difference=result.difference.strip() if verdict == "partly_done" else "",
               closest=sorted(closest.values(), key=lambda p: p["overlap"] == "")[:3])
    # "Nothing found" means little when little was read, or when no search result came back at all.
    out["thin"] = verdict != "done" and (len(listed) < THIN_SEARCH or external == 0)
    return out


# ───────────────────────────── Orchestration ─────────────────────────────


def _origin(request: dict) -> dict:
    sub, study = request["sub"], request["study"]
    return {
        "kind": request["kind"], "subproblem_id": sub["id"] if sub else None, "subproblem_name": sub["name"] if sub else "",
        "study_id": study["id"] if study else None, "study_title": study["title"] if study else "",
        "gaps": [{"point": pt["point"], "title": pt.get("title") or ""} for pt in request["targets"]],
    }


async def run(ctx: RunContext, options: dict) -> dict:
    """Propose ideas for a gap, a sub-problem or a study, search for each, and store what survives."""
    db, wid = ctx.db, ctx.wid
    request = resolve(db, wid, options)
    targets = request["targets"]
    ctx.progress("Gathering what is known about the gap", 0.05)
    material = pack(ctx, request)
    ctx.progress("Proposing candidate ideas", 0.15)
    candidates = await propose(ctx, material, len(targets))
    if not candidates:
        raise LLMError("The model proposed nothing usable for this gap. Try again, or study the gap first so the ideas can build on your notes.")
    ctx.log(f"{len(candidates)} candidate ideas proposed: " + " · ".join(c.title for c in candidates))

    ctx.progress(f"Searching for work that already does each of the {len(candidates)} ideas", 0.45)
    anchors = frontier.field_anchors(ctx)
    target_of = [targets[c.gap_n - 1] if 1 <= c.gap_n <= len(targets) else targets[0] for c in candidates]

    async def one(idea: LLMIdea, target: dict) -> dict:
        try:
            return await check(ctx, idea, target, anchors)
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Could not check “{idea.title}” against the literature: {exc}", "warn")
            return {"verdict": "unchecked", "screened": 0, "note": "The search for existing work could not be judged.", "difference": "",
                    "closest": [], "done_by": None, "thin": False, "queries": []}

    checks = await asyncio.gather(*(one(c, t) for c, t in zip(candidates, target_of)))

    kept, dropped = [], []
    for idea, target, verdict in zip(candidates, target_of, checks):
        if verdict["verdict"] == "done":
            dropped.append({"title": idea.title.strip(), "pitch": idea.pitch.strip(), "done_by": verdict["done_by"], "note": verdict["note"]})
            continue
        kept.append({
            "id": new_id("d"), "title": idea.title.strip().rstrip("."), "pitch": idea.pitch.strip(), "route": idea.route, "borrowed_from": idea.borrowed_from.strip(),
            "gap": target["point"], "gap_title": target.get("title") or "", "mechanism": idea.mechanism.strip(),
            "why_it_could_work": idea.why_it_could_work.strip(), "why_not_done": idea.why_not_done.strip(), "experiment": idea.experiment.strip(),
            "risk": idea.risk.strip(), "kill": idea.kill.strip(),
            "check": {k: v for k, v in verdict.items() if k != "done_by"}, "critique": None,
        })
    # Best searched first: nothing close found, then others are close, then the ones the search could not say much about.
    rank = {"novel": 0, "partly_done": 1, "unchecked": 2}
    kept.sort(key=lambda idea: (idea["check"]["thin"] or idea["check"]["verdict"] == "unchecked", rank[idea["check"]["verdict"]]))
    kept = kept[:KEPT]
    stats = {"candidates": len(candidates), "kept": len(kept), "dropped": len(dropped),
             "weak": sum(1 for idea in kept if idea["check"]["thin"] or idea["check"]["verdict"] == "unchecked")}
    if not kept:
        ctx.log("Every candidate idea turned out to be done already: " + " · ".join(f"{d['title']} ({(d['done_by'] or {}).get('title', 'existing work')})" for d in dropped), "warn")
    batch = {"id": new_id("i"), "origin": _origin(request), "ideas": kept, "dropped": dropped, "candidates": len(candidates),
             "search_trouble": sorted(ctx.notes.get("search_trouble") or []), "created_at": now_iso()}
    db.save_idea_batch(wid, batch)
    ctx.emit({"type": "ideas_done", "id": batch["id"]})
    return {**stats, "batch": batch["id"]}


# ───────────────────────────── What the stress test should know ─────────────────────────────


def idea_as_text(idea: dict) -> str:
    """A stored idea as the text the stress test reads."""
    return (f"{idea['title']}\n\n{idea['pitch']}\n\nThe gap it addresses: {idea['gap']}\n\nMechanism: {idea['mechanism']}\n\n"
            f"Why it could work: {idea['why_it_could_work']}\n\nFirst experiment: {idea['experiment']}")


def find_idea(db: Database, wid: str, batch_id: str, idea_id: str) -> tuple[dict, dict] | None:
    batch = db.idea_batch(wid, batch_id)
    idea = next((i for i in (batch or {}).get("ideas") or [] if i["id"] == idea_id), None)
    return (batch, idea) if batch and idea else None


def frontier_context(db: Database, wid: str, text: str) -> tuple[str, list[tuple[str, PaperRecord]]]:
    """What the scan established next to an idea: the gaps it is closest to, what is solved there and what the
    check ruled out, plus the papers behind those verdicts so the reviewer reads them as prior work.

    Without this the reviewer only knows what its own search happens to find, and an idea that re-does a
    ruled-out gap is caught only by luck."""
    words = _tokens(text)
    scored: list[tuple[float, str, str, dict | None]] = []
    for sub in db.subproblems(wid):
        for pt in sub.get("open") or []:
            near = pt.get("near_solved") or {}
            line = (f"OPEN ({frontier_view.LEVEL_LABEL[frontier_view.openness(pt)]}) in {sub['name']}: {pt['point']}"
                    + (f" Nearest solved: {near['point']}" if near.get("point") else ""))
            scored.append((_overlap(words, pt["point"]), "open", line, None))
            for c in (pt.get("check") or {}).get("closest") or []:
                scored.append((_overlap(words, f"{pt['point']} {c.get('title', '')} {c.get('overlap', '')}"), "close",
                               f"CLOSE TO THAT GAP: {_ref(c)}" + (f": {c['overlap']}" if c.get("overlap") else ""), c))
        for pt in sub.get("solved") or []:
            scored.append((_overlap(words, pt["point"]), "solved", f"SOLVED in {sub['name']}: {pt['point']}" + (f" ({_ref(pt['paper'])})" if pt.get("paper") else ""), pt.get("paper")))
        for pt in sub.get("ruled_out") or []:
            by = pt.get("solved_by") or {}
            scored.append((_overlap(words, f"{pt['point']} {by.get('overlap', '')}"), "ruled_out",
                           f"RULED OUT in {sub['name']}: “{pt['point']}” is already done by {_ref(by) or 'an existing paper'}" + (f": {by['overlap']}" if by.get("overlap") else ""), by))
    limits = {"open": 3, "close": 3, "solved": 4, "ruled_out": 4}
    lines, papers, taken = [], {}, dict.fromkeys(limits, 0)
    for score, kind, line, ref in sorted(scored, key=lambda item: -item[0]):
        if score <= 0 or taken[kind] >= limits[kind]:
            continue
        taken[kind] += 1
        lines.append(f"- {line}")
        paper = (db.get_paper(ref["paper_id"]) if ref.get("paper_id") else db.paper_by_title(ref.get("title") or "")) if ref else None
        if paper:
            papers.setdefault(paper["id"], Database.to_record(paper))
    return "\n".join(lines), list(papers.items())
