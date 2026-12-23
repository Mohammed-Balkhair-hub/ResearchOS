"""Ideas on demand — built from sparks, proposed along four routes, searched for, reviewed and revised.

The frontier scan stops at gaps on purpose (see frontier.py). An idea is worth reading only when it
starts from a gap that survived a check, has something to be non-obvious *with*, and has itself been
looked for and attacked. So nothing here runs by default; the reader asks for ideas on a gap, on a
sub-problem's strongest gaps, or inside a study:

  1. Sparks     what a new idea can be made of, gathered without a model where possible:
                  [K] how the niche's key papers work          [T] where its papers criticise each other
                  [R] their results on the same data           [M] one method from each other part of the map
                  [S] what other sub-problems have solved      [X] classic mechanisms from outside the field,
                  [A] a few research moves from a fixed deck       found by restating the gap in neutral words
                A study adds the reader's own notes. Ideas already proposed for the gap are listed so
                that asking again goes somewhere else.
  2. Propose    four focused calls instead of one broad one (reasoning tier), each with its own move:
                  invert    drop an assumption every key paper shares
                  port      carry a mechanism over from elsewhere, with the correspondence spelled out
                  collapse  one design that gets what two branches each get at the other's cost
                  derive    replace a heuristic by something derived, with the exact claim
                Each idea must change how something is computed, learned or proven. A benchmark or an
                audit is not an idea here: when the reader asks for ideas they want something to build.
  3. Search     for each candidate, the way a gap is checked: is there a paper that already does this?
  4. Review     one tough reviewer reads all candidates side by side with what the search found, names
                the strongest objection to each and ranks them.
  5. Revise     candidates with a serious objection get one chance to change their mechanism; the
                revised idea is searched for again.

What comes out is a starting point that has been looked for and attacked once, not a paper. Each
idea carries where it came from and what the reviewer said. The full stress test
(synthesis_agents.critique_idea) is the next step, and it is given the same frontier context.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter

from . import config, frontier, frontier_view, query_builder, watch
from .db import Database, new_id, now_iso
from .discovery import SourceUnavailable
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import LLMAnalogy, LLMIdea, LLMIdeaCheck, LLMIdeaPanel, LLMIdeaReview, LLMIdeaRevision, LLMIdeas, PaperRecord
from .synthesis_agents import _listing, _overlap, _rank_by_similarity, _tokens

MAX_TARGETS = 3   # gaps one request covers when it is made for a whole sub-problem
PER_ROUTE = 2     # ideas asked of each route
KEPT = 3          # ideas shown
MAX_REVISED = 3   # candidates that get a revision
THIN_SEARCH = 6   # a search that read fewer papers than this says little about novelty

ROUTES = ("invert", "port", "collapse", "derive")
RESOURCES = ("full", "light")

# Research moves, not techniques. A few are offered per request, a different few each time, and a
# route uses one only when it fits: forced, they produce gimmicks.
ANGLES = (
    "Solve the reverse problem as well (recover the input from the output) and use the agreement between the two directions as the signal.",
    "Treat what current methods discard as noise (the residual, the rejected samples, the failure cases) as the main signal.",
    "Move the expensive step from test time to training time, or the other way round.",
    "Replace an iterative optimisation by a closed-form or single-pass step, and bound what is lost.",
    "Give up exactness in a controlled way: an approximation with a known error instead of an exact method that does not scale.",
    "Make a quantity that is set by hand (a threshold, a schedule, a prior) something the method estimates, and say why it is identifiable.",
    "Change the representation so that the hard constraint holds by construction instead of being penalised.",
    "Split the problem along a different axis than the literature does (time scale, frequency, confidence) and treat the parts differently.",
    "Use a symmetry or invariance the problem has and current methods do not exploit.",
    "Solve the dual or a relaxed problem in which the constraint that makes the original hard is absent.",
    "Let two components that are trained separately supervise each other.",
    "Ask what the method would be if its scarcest resource (labels, views, compute, memory) were ten times scarcer, and design for that.",
    "Predict when the method is wrong, and act on that prediction instead of on the output alone.",
    "Replace a learned component by a known physical or geometric law where one applies, and learn only the remainder.",
    "Keep several hypotheses alive instead of committing early, and decide when the evidence arrives.",
    "Reuse a computation the method already makes for one purpose as free supervision for another.",
)

_SYSTEM = (
    "You are a senior researcher who has published repeatedly at the top venues of this field and now advises a strong "
    "PhD student on what to build next. You propose only ideas that are specific, falsifiable and justified by evidence, "
    "you know that most first ideas have already been done, and you say plainly when something rests on a guess. "
    "You would rather return nothing than a forced idea."
)
_CHECK_SYSTEM = (
    "You are a meticulous reviewer checking a proposed research idea against search results before anyone spends time on it. "
    "You judge only from the results shown. A paper on the same topic is not the same idea; a paper that uses the same "
    "mechanism for the same problem is."
)
_REVIEW_SYSTEM = (
    "You are the toughest fair reviewer at a top venue, reading candidate ideas before the author invests months in one. "
    "You look for the reason each would be rejected or would fail: it is what the closest work already does, a much simpler "
    "method would do as well, the mechanism rests on something that does not hold, or it cannot be tested. You do not "
    "soften, and you do not invent a flaw the description does not support."
)

_RULES = (
    "Rules for every idea:\n"
    "- It attacks a target gap as stated; give the gap's number in gap_n.\n"
    "- It is constructive: it changes how something is computed, learned or proven. A benchmark, an evaluation protocol, "
    "an audit or a study showing that existing methods fail is NOT an idea here; a diagnostic may appear only inside the experiment.\n"
    "- It is a mechanism someone could start building next week, not a direction. A popular technique named without a "
    "reason it removes the obstacle the gap states is not an idea.\n"
    "- It is not listed under ALREADY SOLVED, RULED OUT or ALREADY PROPOSED, and it is not what a “closest existing work” "
    "already does. The pitch says what it supplies that the closest work lacks.\n"
    "- why_it_could_work names the items it rests on by tag ([K2], [T1], [X1] ...). Where it rests on knowledge that is "
    "not in the material, write “not in the material:” before that part.\n"
    "- rests_on lists the tags of the items actually used, including an [A] angle if one shaped the idea.\n"
    "- kill is the outcome that would show the idea is wrong.\n"
    "- queries are what a paper that ALREADY does this would be titled or abstracted as; they are used to search for it.\n"
    f"Return at most {PER_ROUTE} ideas, and none if this move does not fit the gap: a forced idea wastes the reader's time."
)

_MOVES = {
    "invert": (
        "YOUR MOVE: REMOVE A SHARED ASSUMPTION.\n"
        "Find the strongest assumption that the [K] papers share and never test: about the data, the setting, the supervision, "
        "the order of operations, what is known in advance. State it in one sentence and name the papers that make it. Then design "
        "a method that does not need it. The mechanism must say what takes the assumption's place."
    ),
    "port": (
        "YOUR MOVE: CARRY A MECHANISM OVER.\n"
        "Choose one mechanism from an [X] item (another discipline), an [M] item (another part of this field) or an [S] item "
        "(solved in another sub-problem) whose difficulty has the same structure as the gap's. Fill `correspondence`: what each "
        "element of the source mechanism becomes here, and where the analogy breaks and what you do about that. A metaphor "
        "without that mapping is not a port. Prefer the source that is furthest from this sub-problem and still fits."
    ),
    "collapse": (
        "YOUR MOVE: COLLAPSE A TRADE-OFF.\n"
        "Find two lines of work that each buy one property at the cost of the other ([T] and [R] items and the limitations of "
        "the [K] papers show them). Say why prior work treated the trade-off as unavoidable. Then give one design that gets "
        "both, or that shows under which condition the trade-off disappears. Bolting the two methods together is not a design."
    ),
    "derive": (
        "YOUR MOVE: REPLACE A HEURISTIC BY SOMETHING DERIVED.\n"
        "Find a component of the [K] papers that is hand-tuned, chosen by trial, or learned by brute force although it has "
        "structure: a schedule, a threshold, a weighting, a selection rule, an initialisation. Replace it by something derived: "
        "a closed form, an estimator with a guarantee, or a bound that says when the method must fail. Fill `claim` with the "
        "exact statement and its assumptions, and say which known tools the derivation needs."
    ),
}

_RESOURCE_NOTE = {
    "full": "RESOURCES: ordinary academic compute (a few GPUs). `experiment` is the smallest experiment that tests the idea: the data "
            "(named in the material where there is any), the strongest baseline by name, the metric, and the result that would count as success.",
    "light": "RESOURCES: the researcher has NO GPU right now. Propose only ideas whose first convincing evidence can be produced on a "
             "laptop: a derivation or proof, a closed-form or training-free method, an analysis of outputs that published models already "
             "provide, or an experiment on synthetic or small public data that runs in minutes. `experiment` must be exactly such a check: "
             "what is computed, on what, with which few lines of numerical or symbolic code, and which outcome supports the idea. An idea "
             "that needs a large model trained before it shows anything is out of scope.",
}

# Which sparks each route reads. Fewer, relevant items keep the call on its move.
_ROUTE_SECTIONS = {
    "invert": ("K", "T", "N", "A"),
    "port": ("X", "M", "S", "K", "N", "A"),
    "collapse": ("T", "R", "K", "N", "A"),
    "derive": ("K", "R", "N", "A"),
}
_SPARK_ORDER = ("outside", "tension", "map", "solved", "angle", "results", "notes", "paper")


# ───────────────────────────── What the request is about ─────────────────────────────


def _strongest(sub: dict, limit: int) -> list[dict]:
    order = {"corroborated": 0, "single": 1, "inferred": 2}
    level = {name: i for i, name in enumerate(frontier_view.LEVELS)}
    return sorted(sub.get("open") or [], key=lambda pt: (order[frontier_view.support_of(pt)], level[frontier_view.openness(pt)]))[:limit]


def resolve(db: Database, wid: str, options: dict) -> dict:
    """What ideas are asked for: {kind, sub, targets, study, resources}. Raises ValueError when it no longer exists."""
    study_id, sub_id, gap = options.get("study_id"), options.get("subproblem_id"), (options.get("gap") or "").strip()
    resources = options.get("resources") if options.get("resources") in RESOURCES else "full"
    if study_id:
        study = db.get_study(wid, study_id)
        if not study:
            raise ValueError("Study not found.")
        found = watch.gap_point(db, wid, study)
        return {"kind": "study", "sub": found["sub"], "targets": [found["point"] or {"point": study["gap"]}], "study": study, "resources": resources}
    sub = next((s for s in db.subproblems(wid) if s["id"] == sub_id), None)
    if not sub:
        raise ValueError("That sub-problem is not in the current scan. Scan the frontier, then ask again.")
    if gap:
        point = next((pt for pt in sub.get("open") or [] if gap in (pt["point"], pt.get("original"))), None)
        if not point:
            raise ValueError("That gap is no longer in the scan: a re-check may have reworded it or ruled it out.")
        return {"kind": "gap", "sub": sub, "targets": [point], "study": None, "resources": resources}
    targets = _strongest(sub, MAX_TARGETS)
    if not targets:
        raise ValueError("This sub-problem has no open gap to propose ideas for.")
    return {"kind": "subproblem", "sub": sub, "targets": targets, "study": None, "resources": resources}


# ───────────────────────────── Sparks ─────────────────────────────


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


def _wordings(targets: list[dict]) -> set[str]:
    return {w for pt in targets for w in (pt["point"], pt.get("original")) if w}


def earlier_ideas(db: Database, wid: str, targets: list[dict]) -> list[str]:
    """Titles of ideas already proposed for these gaps, kept or dropped: asking again must go somewhere else."""
    wanted = _wordings(targets)
    out = []
    for batch in db.idea_batches(wid):
        out += [f"{i['title']}: {i['pitch']}" for i in batch.get("ideas") or [] if i.get("gap") in wanted]
        if wanted & {g["point"] for g in (batch.get("origin") or {}).get("gaps") or []}:
            out += [f"{d['title']} (dropped: {'a paper already does it' if d.get('done_by') else 'rejected in review'})" for d in batch.get("dropped") or []]
    return list(dict.fromkeys(out))[:14]


def angles_for(targets: list[dict], runs: int, count: int = 3) -> list[tuple[int, str]]:
    """A few moves from the deck: fixed for a gap, and a different few each time ideas are asked for it again."""
    seed = int(hashlib.sha1(" ".join(sorted(_wordings(targets))).encode("utf-8")).hexdigest(), 16)
    start = (seed + count * runs) % len(ANGLES)
    return [((start + i) % len(ANGLES), ANGLES[(start + i) % len(ANGLES)]) for i in range(count)]


async def scout_outside(ctx: RunContext, targets: list[dict], anchors: list[str], known: set[str]) -> tuple[str, list[dict]]:
    """Classic mechanisms from other disciplines that face the gap's problem in the abstract.

    The gap is restated without this field's vocabulary and searched for in other disciplines' words.
    Results that are about this field after all are set aside, and the most cited of the rest are kept:
    a transfer is worth most from work that is well understood where it comes from."""
    try:
        restated = await ctx.llm.structured(
            "lite", LLMAnalogy,
            "An open problem in one research field:\n" + "\n".join(f"- {pt['point']}" for pt in targets) + "\n\n"
            "Other disciplines often solved the same abstract problem long ago under another name. Restate the problem with no "
            "term specific to this field, then write 3 search queries, each for a DIFFERENT discipline that faces it "
            "(for example signal processing, control theory, statistics, physics, operations research, information theory, "
            "biology, economics), using that discipline's own vocabulary for the problem and its classic solutions.",
            purpose="ideas_analogy", ctx=ctx.billing, max_tokens=900,
        )
    except BudgetExceeded:
        raise
    except LLMError as exc:
        ctx.log(f"Could not look outside the field for this gap: {exc}", "warn")
        return "", []
    src = ctx.sources
    budget_ok = (bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.03) and not getattr(src, "oa_disabled", False)
    queries = [(q.field.strip(), " ".join(query_builder.tokenize(q.query)[:7])) for q in restated.queries if q.query.strip()][:3]
    if not budget_ok or not queries:
        return restated.problem.strip(), []

    async def search(query: str) -> list[PaperRecord]:
        strict = await src.oa_search(query, 15)
        return strict if len(strict) >= 3 else strict + await src.oa_search(query, 15, any_term=True)

    results = await asyncio.gather(*(search(q) for _, q in queries), return_exceptions=True)
    found: list[dict] = []
    seen = set(known)
    for (field, query), res in zip(queries, results):
        if isinstance(res, SourceUnavailable):
            ctx.log(str(res), "warn")
            continue
        if not isinstance(res, list):
            continue
        # The most cited among the most relevant: relevance keeps it on the problem, citations favour work that is understood.
        outside = [r for r in res if (r.abstract or r.tldr) and frontier._field_hit(r, anchors) == 0.0][:8]
        for rec in sorted(outside, key=lambda r: -(r.citation_count or 0))[:2]:
            pid = ctx.db.upsert_paper(rec)
            if pid not in seen:
                seen.add(pid)
                found.append({"id": pid, "rec": rec, "field": field or "another discipline", "query": query})
    return restated.problem.strip(), found[:5]


async def gather(ctx: RunContext, request: dict) -> dict:
    """Everything an idea may be made of. Returns {core, sections: {letter: text}, index: {tag: spark}, restated}."""
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    sub, targets, study = request["sub"], request["targets"], request["study"]
    rows = db.matrix_rows(wid)
    workspace = db.workspace_papers(wid)
    in_map = {p["id"] for p in workspace}
    index: dict[str, dict] = {}
    sections: dict[str, str] = {}

    def paper_spark(kind: str, label: str, paper: dict | PaperRecord, pid: str) -> dict:
        get = paper.get if isinstance(paper, dict) else lambda key: getattr(paper, key, None)
        return {"kind": kind, "label": label, "title": get("title"), "year": get("year"), "url": get("url") or "", "paper_id": pid if pid in in_map else None}

    # ── The core: the gap, and what must not be proposed ──
    core = [f"Field: {ws.get('query', '')}"]
    if sub:
        core += [f"Sub-problem: {sub['name']}. {sub.get('definition', '')}", f"Where it stands: {sub.get('summary', '')}"]
    core += ["", "TARGET GAP" + ("S" if len(targets) > 1 else "") + " (what the ideas must close or decisively narrow):",
             *(_target_block(i, pt) for i, pt in enumerate(targets, start=1))]
    if sub:
        if sub.get("solved"):
            core += ["", "ALREADY SOLVED in this sub-problem (do not propose these again):",
                     *(f"- {pt['point']}" + (f" ({_ref(pt['paper'])})" if pt.get("paper") else "") for pt in sub["solved"])]
        if sub.get("ruled_out"):
            core += ["", "RULED OUT (looked open until a search found the paper that does it; do not propose these):",
                     *(f"- {pt['point']} Done by {_ref(pt.get('solved_by')) or 'an existing paper'}." for pt in sub["ruled_out"])]
        others = [pt for pt in sub.get("open") or [] if all(pt is not t for t in targets)]
        if others:
            core += ["", "Other open points of this sub-problem (context, not targets):", *(f"- {pt['point']}" for pt in others[:4])]
    earlier = earlier_ideas(db, wid, targets)
    if earlier:
        core += ["", "ALREADY PROPOSED for this gap (do not repeat these or vary them lightly; go somewhere else):", *(f"- {line}" for line in earlier)]

    # ── [K] how the papers of this niche work: a study's reading plan when there is one, the sub-problem's pool otherwise ──
    own_ids = [p["id"] for p in db.study_papers(study["id"])] if study else []
    own_ids += [pid for pid in (sub or {}).get("pool_ids") or [] if pid not in own_ids]
    own = [p for p in (db.get_paper(pid) for pid in own_ids) if p]
    # First the papers the gap itself rests on (who states it, the nearest solved work), then the ones read in full.
    behind = {pt.get("source_id") for pt in targets} | {
        ref.get("title") for pt in targets for ref in [*(pt.get("also_in") or []), (pt.get("near_solved") or {}).get("paper") or {}, pt.get("paper") or {}]}
    own.sort(key=lambda p: (p["id"] not in behind and p["title"] not in behind, p["id"] not in rows))
    key_papers = own[:8]
    if key_papers:
        sections["K"] = "HOW THE KEY PAPERS OF THIS NICHE WORK:\n" + "\n".join(
            f"[K{i}] {p['title']} ({p.get('year') or 'n.d.'}): {_facts(rows.get(p['id']), p, 420)}" for i, p in enumerate(key_papers, start=1))
        for i, p in enumerate(key_papers, start=1):
            index[f"K{i}"] = paper_spark("paper", "Builds on", p, p["id"])
    niche = {p["id"] for p in own}

    # ── [T] where papers of the niche criticise each other, in the citing paper's own sentence ──
    titles = {p["id"]: p for p in own} | {p["id"]: p for p in workspace}
    tensions = [e for e in db.edges(wid) if e["stance"] == "contrasting" and (e["confidence"] or 0) >= 0.5 and e["contexts"]
                and (e["src"] in niche or e["dst"] in niche) and e["src"] in titles and e["dst"] in titles]
    tensions.sort(key=lambda e: (not (e["src"] in niche and e["dst"] in niche), -(e["confidence"] or 0)))
    if tensions:
        lines = []
        for i, e in enumerate(tensions[:6], start=1):
            a, b = titles[e["src"]], titles[e["dst"]]
            sentence = re.sub(r"\s+", " ", e["contexts"][0])[:300]
            lines.append(f"[T{i}] {_ref(a)} criticises {_ref(b)}: “{sentence}”")
            index[f"T{i}"] = {"kind": "tension", "label": "Disagreement", "title": f"{a['title']} criticises {b['title']}", "year": None, "url": "",
                              "paper_id": a["id"] if a["id"] in in_map else None}
        sections["T"] = "WHERE THESE PAPERS DISAGREE (one criticising another, in its own words):\n" + "\n".join(lines)

    # ── [R] results the niche's papers report on the same data: where a trade-off shows ──
    by_data: dict[str, list[dict]] = {}
    for p in own:
        row = rows.get(p["id"]) or {}
        if row.get("results"):
            for name in row.get("datasets") or []:
                if isinstance(name, str) and name.strip():
                    by_data.setdefault(name.strip().lower(), []).append({"name": name.strip(), "paper": p, "results": str(row["results"])})
    shared = sorted((items for items in by_data.values() if len({it["paper"]["id"] for it in items}) > 1), key=len, reverse=True)[:2]
    if shared:
        lines = []
        for i, items in enumerate(shared, start=1):
            lines.append(f"[R{i}] On {items[0]['name']}:")
            lines += [f"    - {it['paper']['title'][:80]} ({it['paper'].get('year') or 'n.d.'}): {it['results'][:200]}" for it in items[:4]]
            index[f"R{i}"] = {"kind": "results", "label": "Compared results", "title": f"Results on {items[0]['name']}", "year": None, "url": "", "paper_id": None}
        sections["R"] = "RESULTS THESE PAPERS REPORT ON THE SAME DATA:\n" + "\n".join(lines)

    # ── [M] the rest of the map: one method from each other community, then what reads closest to the gap ──
    wanted = _tokens(" ".join(f"{pt['point']} {(pt.get('near_solved') or {}).get('differs', '')}" for pt in targets))
    elsewhere = [p for p in workspace if p["id"] not in niche]
    home = Counter(p.get("cluster") for p in workspace if p["id"] in niche and p.get("cluster") is not None).most_common(1)
    labels = {c["cluster_id"]: c["label"] for c in db.clusters(wid)}
    borrowed: list[tuple[dict, str]] = []
    for cluster_id, label in labels.items():
        if home and cluster_id == home[0][0]:
            continue
        members = [p for p in elsewhere if p.get("cluster") == cluster_id]
        if members:
            best = max(members, key=lambda p: (p["id"] in rows, p.get("pagerank") or 0.0))
            borrowed.append((best, f"from the “{label}” part of the map" if label else "from another part of the map"))
    taken = {p["id"] for p, _ in borrowed}
    by_fit = sorted((p for p in elsewhere if p["id"] not in taken), key=lambda p: (p["id"] in rows, _overlap(wanted, f"{p['title']} {_facts(rows.get(p['id']), p, 600)}")), reverse=True)
    borrowed = (borrowed[:5] + [(p, "close to the gap's wording") for p in by_fit])[:8]
    if borrowed:
        sections["M"] = "MECHANISMS FROM ELSEWHERE IN THIS FIELD (other communities of the map):\n" + "\n".join(
            f"[M{i}] {p['title']} ({p.get('year') or 'n.d.'}), {where}: {_facts(rows.get(p['id']), p, 340)}" for i, (p, where) in enumerate(borrowed, start=1))
        for i, (p, _) in enumerate(borrowed, start=1):
            index[f"M{i}"] = paper_spark("map", "From another community", p, p["id"])

    # ── [S] what other sub-problems have solved ──
    solved_elsewhere = [(s["name"], pt) for s in db.subproblems(wid) if not sub or s["id"] != sub["id"] for pt in (s.get("solved") or [])[:2]][:8]
    if solved_elsewhere:
        sections["S"] = "SOLVED IN OTHER SUB-PROBLEMS of this field:\n" + "\n".join(f"[S{i}] ({name}) {pt['point']}" for i, (name, pt) in enumerate(solved_elsewhere, start=1))
        for i, (name, pt) in enumerate(solved_elsewhere, start=1):
            index[f"S{i}"] = {"kind": "solved", "label": f"Solved in {name}", "title": pt["point"], "year": (pt.get("paper") or {}).get("year"),
                              "url": (pt.get("paper") or {}).get("url") or "", "paper_id": (pt.get("paper") or {}).get("paper_id")}

    # ── [X] outside the field ──
    restated, outside = await scout_outside(ctx, targets, frontier.field_anchors(ctx), in_map | niche)
    if outside:
        sections["X"] = ("MECHANISMS FROM OUTSIDE THE FIELD. The gap, in neutral words: " + restated + "\n" + "\n".join(
            f"[X{i}] ({item['field']}) {item['rec'].title} ({item['rec'].year or 'n.d.'}, cited {item['rec'].citation_count or 0}×): "
            f"{(item['rec'].abstract or item['rec'].tldr or '')[:340]}" for i, item in enumerate(outside, start=1)))
        for i, item in enumerate(outside, start=1):
            index[f"X{i}"] = paper_spark("outside", f"From {item['field']}", item["rec"], item["id"])

    # ── [N] the reader's own notes ──
    if study:
        notes = [(p["title"], (p.get("study_note") or "").strip()) for p in db.study_papers(study["id"])]
        notes = [(title, note) for title, note in notes if note]
        overview = (study.get("overview_note") or "").strip()
        if overview or notes:
            sections["N"] = ("THE RESEARCHER'S OWN NOTES on this gap (their reading so far; take their observations seriously):\n"
                             + (overview[:2500] + "\n" if overview else "") + "\n".join(f"- on “{title[:80]}”: {note[:500]}" for title, note in notes[:8])).strip()

    # ── [A] research moves ──
    runs = sum(1 for b in db.idea_batches(wid) if _wordings(targets) & {g["point"] for g in (b.get("origin") or {}).get("gaps") or []})
    picked = angles_for(targets, runs)
    sections["A"] = ("ANGLES worth a try (use one only where it truly fits the gap, and then list its tag in rests_on):\n"
                     + "\n".join(f"[A{n + 1}] {text}" for n, text in picked))
    for n, text in picked:
        index[f"A{n + 1}"] = {"kind": "angle", "label": "Angle", "title": text, "year": None, "url": "", "paper_id": None}

    return {"core": "\n".join(core), "sections": sections, "index": index, "restated": restated, "outside": len(outside), "tensions": len(tensions[:6])}


def material_for(sparks: dict, route: str) -> str:
    """The core and the sparks one route reads."""
    parts = [sparks["core"]] + [sparks["sections"][s] for s in _ROUTE_SECTIONS[route] if s in sparks["sections"]]
    return "\n\n".join(parts)


# ───────────────────────────── Propose ─────────────────────────────


async def propose_route(ctx: RunContext, sparks: dict, route: str, resources: str) -> list[LLMIdea]:
    result = await ctx.llm.structured(
        "reasoning", LLMIdeas,
        f"{material_for(sparks, route)}\n\n{_MOVES[route]}\n\n{_RESOURCE_NOTE[resources]}\n\n{_RULES}",
        system=_SYSTEM, purpose=f"ideas_{route}", ctx=ctx.billing, max_tokens=6000,
    )
    return [idea for idea in result.ideas if idea.title.strip() and idea.mechanism.strip()][:PER_ROUTE]


async def propose(ctx: RunContext, sparks: dict, resources: str) -> list[tuple[str, LLMIdea]]:
    """Up to two ideas from each route, as (route, idea). A route that fails or has nothing to say is skipped."""

    async def one(route: str) -> list[LLMIdea]:
        try:
            return await propose_route(ctx, sparks, route, resources)
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"The “{route}” route proposed nothing: {exc}", "warn")
            return []

    per_route = await asyncio.gather(*(one(r) for r in ROUTES))
    seen: set[str] = set()
    out = []
    for route, ideas in zip(ROUTES, per_route):
        for idea in ideas:
            key = " ".join(sorted(_tokens(idea.title)))
            if key not in seen:
                seen.add(key)
                out.append((route, idea))
    return out


# ───────────────────────────── Search for each candidate ─────────────────────────────


def _idea_text(idea: LLMIdea | dict) -> str:
    get = idea.get if isinstance(idea, dict) else lambda key: getattr(idea, key, "")
    return f"{get('title')}. {get('pitch')} {get('mechanism')}"


_UNCHECKED = {"verdict": "unchecked", "screened": 0, "note": "The search for existing work could not be judged.", "difference": "",
              "closest": [], "done_by": None, "thin": False, "queries": []}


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
        "gaps", LLMIdeaCheck,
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


async def _checked(ctx: RunContext, idea: LLMIdea, target: dict, anchors: list[str]) -> dict:
    try:
        return await check(ctx, idea, target, anchors)
    except BudgetExceeded:
        raise
    except LLMError as exc:
        ctx.log(f"Could not check “{idea.title}” against the literature: {exc}", "warn")
        return dict(_UNCHECKED)


# ───────────────────────────── Review and revise ─────────────────────────────


def _candidate_block(n: int, route: str, idea: LLMIdea, found: dict) -> str:
    lines = [f"[{n}] {idea.title} (route: {route})", f"    {idea.pitch}", f"    Mechanism: {idea.mechanism}"]
    if idea.correspondence.strip():
        lines.append(f"    Correspondence: {idea.correspondence}")
    if idea.claim.strip():
        lines.append(f"    Claim: {idea.claim}")
    lines += [f"    Why it could work: {idea.why_it_could_work}", f"    First test: {idea.experiment}"]
    verdict = {"novel": "nothing found does it", "partly_done": "papers do part of it", "unchecked": "the search could not be judged"}.get(found["verdict"], found["verdict"])
    lines.append(f"    A search of {found['screened']} papers for work that already does this: {verdict}. {found['note']}")
    lines += [f"    Closest: {_ref(c)}" + (f": {c['overlap']}" if c.get("overlap") else "") for c in found["closest"]]
    return "\n".join(lines)


async def review(ctx: RunContext, sparks: dict, candidates: list[tuple[str, LLMIdea, dict, dict]], resources: str) -> tuple[dict[int, LLMIdeaReview], list[int]]:
    """One reviewer reads every candidate next to the others and to what the search found.
    Returns (review by candidate position, positions best first). No review is not a pass: the caller says so."""
    blocks = "\n\n".join(_candidate_block(i, route, idea, found) for i, (route, idea, _, found) in enumerate(candidates, start=1))
    result = await ctx.llm.structured(
        "reasoning", LLMIdeaPanel,
        f"{sparks['core']}\n\nCANDIDATE IDEAS for the target gap, each with what a literature search found:\n\n{blocks}\n\n"
        + ("The researcher has no GPU right now: an idea whose first evidence needs a large model trained is a serious objection.\n\n" if resources == "light" else "")
        + "Review each candidate as you would a submission.\n"
        "- constructive: true only if the idea changes how something is computed, learned or proven. A benchmark, an evaluation "
        "protocol, an audit or a demonstration that existing methods fail is not constructive, however useful.\n"
        "- objection: the single strongest reason it would be rejected or fail, specific to this mechanism (not “needs more experiments”).\n"
        "- severity: fatal, serious or minor, as defined in the schema.\n"
        "- trivial_baseline: a much simpler method that would plausibly bring the same benefit, if there is one.\n"
        "- fix: for a serious objection or a trivial baseline, the change to the MECHANISM that would answer it.\n"
        "- novelty, soundness, significance: 1 to 5.\n"
        "Then rank all candidates, best first, judging each as a whole: a new mechanism with a clear test beats a safe increment, "
        "and an idea the closest work nearly covers ranks low however well it is written.",
        system=_REVIEW_SYSTEM, purpose="ideas_review", ctx=ctx.billing, max_tokens=5000,
    )
    reviews = {r.n - 1: r for r in result.reviews if 1 <= r.n <= len(candidates)}
    order = [n - 1 for n in dict.fromkeys(result.ranking) if 1 <= n <= len(candidates)]
    order += [i for i in range(len(candidates)) if i not in order]  # anything the reviewer left out of the ranking goes last
    return reviews, order


async def revise(ctx: RunContext, sparks: dict, route: str, idea: LLMIdea, found: dict, verdict: LLMIdeaReview, resources: str) -> tuple[LLMIdea, str] | None:
    """One chance to change the mechanism so the objection no longer holds. None when it cannot be repaired."""
    result = await ctx.llm.structured(
        "reasoning", LLMIdeaRevision,
        f"{sparks['core']}\n\nAn idea proposed for the target gap:\n\n{_candidate_block(1, route, idea, found)}\n"
        f"    Risk: {idea.risk}\n    Kill: {idea.kill}\n\n"
        f"A tough reviewer's strongest objection ({verdict.severity}): {verdict.objection}\n"
        + (f"A simpler method the reviewer says would do as well: {verdict.trivial_baseline}\n" if verdict.trivial_baseline.strip() else "")
        + (f"The reviewer's suggested direction for a fix: {verdict.fix}\n" if verdict.fix.strip() else "")
        + "\nRevise the MECHANISM so that the objection no longer holds and the simpler method would not do as well. Keep what is new "
        "about the idea. Do not answer by adding an evaluation, a caveat or a larger experiment: the mechanism itself has to change. "
        "Return the whole idea after the change, with its experiment, risk, kill and queries updated to match, and say in `change` "
        "what you changed. If the objection cannot be answered without turning this into a different or weaker idea, set repaired to false.\n\n"
        f"{_RESOURCE_NOTE[resources]}",
        system=_SYSTEM, purpose="ideas_revise", ctx=ctx.billing, max_tokens=5000,
    )
    if not result.repaired or not result.idea or not result.idea.mechanism.strip() or not result.idea.title.strip():
        return None
    return result.idea, result.change.strip()


# ───────────────────────────── Orchestration ─────────────────────────────


def _origin(request: dict) -> dict:
    sub, study = request["sub"], request["study"]
    return {
        "kind": request["kind"], "subproblem_id": sub["id"] if sub else None, "subproblem_name": sub["name"] if sub else "",
        "study_id": study["id"] if study else None, "study_title": study["title"] if study else "",
        "gaps": [{"point": pt["point"], "title": pt.get("title") or ""} for pt in request["targets"]],
        "resources": request["resources"],
    }


def sparks_of(idea: LLMIdea, index: dict[str, dict]) -> list[dict]:
    """What the idea was made of: the tagged items it names, in the order a reader cares about. Only tags that exist count."""
    text = " ".join([idea.why_it_could_work, idea.correspondence, idea.mechanism, idea.claim, idea.pitch])
    tags = list(dict.fromkeys([*idea.rests_on, *(t.upper() for t in re.findall(r"\[([A-Za-z]\d{1,2})\]", text))]))
    found = [{"tag": t, **index[t]} for t in tags if t in index]
    found.sort(key=lambda s: _SPARK_ORDER.index(s["kind"]))
    return found[:6]


def _stored(route: str, idea: LLMIdea, target: dict, found: dict, index: dict[str, dict]) -> dict:
    return {
        "id": new_id("d"), "title": idea.title.strip().rstrip("."), "pitch": idea.pitch.strip(), "route": route,
        "gap": target["point"], "gap_title": target.get("title") or "", "mechanism": idea.mechanism.strip(),
        "correspondence": idea.correspondence.strip(), "claim": idea.claim.strip(),
        "why_it_could_work": idea.why_it_could_work.strip(), "why_not_done": idea.why_not_done.strip(), "experiment": idea.experiment.strip(),
        "risk": idea.risk.strip(), "kill": idea.kill.strip(), "sparks": sparks_of(idea, index),
        "check": {k: v for k, v in found.items() if k != "done_by"}, "review": None, "critique": None,
    }


async def run(ctx: RunContext, options: dict) -> dict:
    """Propose ideas for a gap, a sub-problem or a study; search for each, have them reviewed, revise once, keep the best."""
    db, wid = ctx.db, ctx.wid
    request = resolve(db, wid, options)
    targets, resources = request["targets"], request["resources"]
    ctx.progress("Gathering what an idea can be made of", 0.04)
    sparks = await gather(ctx, request)
    index = sparks["index"]
    ctx.log(f"Sparks gathered: {sum(1 for t in index if t[0] == 'K')} key papers, {sparks['tensions']} disagreements, "
            f"{sum(1 for t in index if t[0] == 'M')} methods from other parts of the map, {sparks['outside']} from outside the field"
            + (f" (the gap in neutral words: {sparks['restated']})" if sparks["restated"] else "") + ".")

    ctx.progress("Proposing along four routes", 0.15)
    proposed = await propose(ctx, sparks, resources)
    if not proposed:
        raise LLMError("The model proposed nothing usable for this gap. Try again, or study the gap first so the ideas can build on your notes.")
    ctx.log(f"{len(proposed)} candidate ideas proposed: " + " · ".join(f"{idea.title} ({route})" for route, idea in proposed))

    ctx.progress(f"Searching for work that already does each of the {len(proposed)} ideas", 0.42)
    sub = request["sub"]
    anchors = frontier.nearest_anchors(frontier.field_anchors(ctx), [f"{sub['core_query']} {sub['name']}"] if sub and sub.get("core_query") else [])

    def target_of(idea: LLMIdea) -> dict:
        return targets[idea.gap_n - 1] if 1 <= idea.gap_n <= len(targets) else targets[0]

    checks = await asyncio.gather(*(_checked(ctx, idea, target_of(idea), anchors) for _, idea in proposed))
    dropped: list[dict] = []
    alive: list[tuple[str, LLMIdea, dict, dict]] = []  # route, idea, its gap, its search
    for (route, idea), found in zip(proposed, checks):
        if found["verdict"] == "done":
            dropped.append({"title": idea.title.strip(), "pitch": idea.pitch.strip(), "reason": "done", "done_by": found["done_by"], "note": found["note"]})
        else:
            alive.append((route, idea, target_of(idea), found))

    # One reviewer reads them all. A failed review is reported on each idea, not passed over in silence.
    reviews: dict[int, LLMIdeaReview] = {}
    order = list(range(len(alive)))
    reviewed = False
    if alive:
        ctx.progress("A tough reviewer reads the candidates", 0.62)
        try:
            reviews, order = await review(ctx, sparks, alive, resources)
            reviewed = True
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"The review of the candidates could not be made, so they are shown unreviewed: {exc}", "warn")

    ranked = []  # (position, route, idea, target, found, review)
    for i in order:
        route, idea, target, found = alive[i]
        verdict = reviews.get(i)
        if verdict and not verdict.constructive:
            dropped.append({"title": idea.title.strip(), "pitch": idea.pitch.strip(), "reason": "evaluation", "done_by": None,
                            "note": verdict.objection.strip() or "It evaluates existing methods instead of proposing one."})
        elif verdict and verdict.severity == "fatal":
            dropped.append({"title": idea.title.strip(), "pitch": idea.pitch.strip(), "reason": "review", "done_by": None, "note": verdict.objection.strip()})
        else:
            ranked.append((route, idea, target, found, verdict))

    # The best few with a serious objection, or a simpler method that would do as well, change their mechanism once.
    def needs_work(verdict: LLMIdeaReview | None) -> bool:
        return bool(verdict and (verdict.severity == "serious" or verdict.trivial_baseline.strip()))

    to_revise = [k for k, item in enumerate(ranked[:KEPT + 2]) if needs_work(item[4])][:MAX_REVISED]
    revised: dict[int, tuple[LLMIdea, str, dict] | None] = {}
    if to_revise:
        ctx.progress(f"Revising {len(to_revise)} idea{'s' if len(to_revise) != 1 else ''} against the reviewer's objection", 0.76)

        async def again(k: int) -> tuple[LLMIdea, str, dict] | None:
            route, idea, target, found, verdict = ranked[k]
            try:
                changed = await revise(ctx, sparks, route, idea, found, verdict, resources)
            except BudgetExceeded:
                raise
            except LLMError as exc:
                ctx.log(f"Could not revise “{idea.title}”: {exc}", "warn")
                return None
            if not changed:
                return None
            return changed[0], changed[1], await _checked(ctx, changed[0], target, anchors)  # a changed mechanism is searched for again

        for k, outcome in zip(to_revise, await asyncio.gather(*(again(k) for k in to_revise))):
            revised[k] = outcome

    kept = []
    for k, (route, idea, target, found, verdict) in enumerate(ranked):
        outcome = revised.get(k)
        note = {"reviewed": reviewed, "objection": "", "severity": "", "trivial_baseline": "", "novelty": None, "soundness": None, "significance": None,
                "revised": False, "change": "", "standing": False}
        if verdict:
            note.update(objection=verdict.objection.strip(), severity=verdict.severity, trivial_baseline=verdict.trivial_baseline.strip(),
                        novelty=verdict.novelty, soundness=verdict.soundness, significance=verdict.significance)
        if outcome:
            new_idea, change, new_found = outcome
            if new_found["verdict"] == "done":  # the repair walked into existing work
                dropped.append({"title": new_idea.title.strip(), "pitch": new_idea.pitch.strip(), "reason": "done", "done_by": new_found["done_by"], "note": new_found["note"]})
                continue
            idea, found = new_idea, new_found
            note.update(revised=True, change=change)
        elif needs_work(verdict):
            note["standing"] = True  # a serious objection that no revision answered: said on the idea, and ranked after the others
        item = _stored(route, idea, target, found, index)
        item["review"] = note
        kept.append(item)
    kept.sort(key=lambda item: item["review"]["standing"])  # stable: the reviewer's order holds within each group
    surplus, kept = kept[KEPT:], kept[:KEPT]

    stats = {"candidates": len(proposed), "kept": len(kept), "done": sum(1 for d in dropped if d["reason"] == "done"),
             "rejected": sum(1 for d in dropped if d["reason"] != "done"), "revised": sum(1 for item in kept if item["review"]["revised"]),
             "weak": sum(1 for item in kept if item["check"]["thin"] or item["check"]["verdict"] == "unchecked"), "reviewed": reviewed,
             "outranked": len(surplus)}
    batch = {"id": new_id("i"), "origin": _origin(request), "ideas": kept, "dropped": dropped, "candidates": len(proposed), "outranked": [s["title"] for s in surplus],
             "sparks": {"outside": sparks["outside"], "tensions": sparks["tensions"], "restated": sparks["restated"]},
             "search_trouble": sorted(ctx.notes.get("search_trouble") or []), "created_at": now_iso()}
    db.save_idea_batch(wid, batch)
    ctx.emit({"type": "ideas_done", "id": batch["id"]})
    return {**stats, "batch": batch["id"]}


# ───────────────────────────── What the stress test should know ─────────────────────────────


def idea_as_text(idea: dict) -> str:
    """A stored idea as the text the stress test reads."""
    return (f"{idea['title']}\n\n{idea['pitch']}\n\nThe gap it addresses: {idea['gap']}\n\nMechanism: {idea['mechanism']}\n\n"
            + (f"Correspondence: {idea['correspondence']}\n\n" if idea.get("correspondence") else "")
            + (f"Claim: {idea['claim']}\n\n" if idea.get("claim") else "")
            + f"Why it could work: {idea['why_it_could_work']}\n\nFirst experiment: {idea['experiment']}")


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
