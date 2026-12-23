"""Ideas on demand — a gap is read for its cause, attacked along five routes, searched for, reviewed and revised.

The frontier scan stops at gaps on purpose (see frontier.py). An idea is worth reading only when it
starts from a gap that survived a check, has something to be non-obvious *with*, and has itself been
looked for and attacked. So nothing here runs by default; the reader asks for ideas on a gap, on a
sub-problem's strongest gaps, or inside a study:

  1. Read       the gap before proposing anything (one reasoning call): why it exists, the wider
                problem it is an instance of, the same problem with none of the field's words, the
                beliefs the whole line of work shares [B], and problems with the same structure in
                other disciplines with the way those disciplines solve them [X]. Each analogue is
                then looked up, so that it comes with a real paper where one is found.
                Without this step every idea is a repair of the systems the gap names: the first
                real runs showed ideas resting on the gap's own two or three papers and little else.
  2. Sparks     gathered without a model: how the niche's key papers work [K], where they criticise
                each other [T], their results on the same data [R], one method from each other part
                of the map [M], what other sub-problems have solved [S], a few research moves from a
                fixed deck [A], and in a study the reader's notes. Ideas already proposed for the gap
                are listed, so that asking again goes somewhere else.
  3. Propose    five focused calls (reasoning tier), each with its own move:
                  dissolve  change the formulation so that the gap does not arise
                  port      carry a mechanism over from an analogue, with the correspondence spelled out
                  invert    drop a belief every key paper shares
                  collapse  one design that gets what two branches each get at the other's cost
                  derive    replace a heuristic by something derived, with the exact claim
                An idea must change how something is computed, learned or proven, and must say in one
                sentence what it holds to be wrong or unnecessary in the current line of work.
  4. Search     for each candidate, the way a gap is checked. The papers the gap itself rests on are
                the idea's starting point and do not count as "close work".
  5. Review     one tough reviewer reads all candidates side by side with what the search found, names
                the strongest objection to each, says whether it is a patch on an existing system, and
                ranks them: bold and simple before safe and elaborate.
  6. Revise     a candidate whose mechanism would not work as described gets one chance to change its
                core. It may not answer by adding parts: revisions that only piled on components are
                what made the first real runs read as patches.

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
from .schemas import LLMGapAnalysis, LLMIdea, LLMIdeaCheck, LLMIdeaPanel, LLMIdeaReview, LLMIdeaRevision, LLMIdeas, PaperRecord
from .synthesis_agents import _listing, _overlap, _rank_by_similarity, _tokens

MAX_TARGETS = 3   # gaps one request covers when it is made for a whole sub-problem
PER_ROUTE = 2     # ideas asked of each route
KEPT = 3          # ideas shown
MAX_REVISED = 3   # candidates that get a revision
THIN_SEARCH = 6   # a search that read fewer papers than this says little about novelty

ROUTES = ("dissolve", "port", "invert", "collapse", "derive")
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
    "PhD student on what to build next. The ideas you are known for did not repair an existing system: they changed how "
    "the problem was posed, or brought in a mechanism nobody in the field was looking at. You propose only ideas that are "
    "specific, falsifiable and justified by evidence, and you say plainly when something rests on a guess."
)
_ANALYSIS_SYSTEM = (
    "You are a researcher with unusually wide reading across engineering, mathematics and the sciences. Before proposing "
    "anything you work out why a problem exists and what it is an instance of. You name mechanisms precisely and you do "
    "not force an analogy that does not hold."
)
_CHECK_SYSTEM = (
    "You are a meticulous reviewer checking a proposed research idea against search results before anyone spends time on it. "
    "You judge only from the results shown. A paper on the same topic is not the same idea; a paper that uses the same "
    "mechanism for the same problem is."
)
_REVIEW_SYSTEM = (
    "You are the toughest fair reviewer at a top venue, reading candidate ideas before the author invests months in one. "
    "You look for the reason each would be rejected or would fail: it is what the closest work already does, a much simpler "
    "method would do as well, the mechanism rests on something that does not hold, or it cannot be tested. You also know "
    "what a strong accept looks like: one clear new mechanism or a new way to pose the problem, simple enough to state in "
    "a sentence, not an existing system with parts bolted on. You do not soften, and you do not invent a flaw."
)

_RULES = (
    "Rules for every idea:\n"
    "- It closes a target gap or makes it disappear; give the gap's number in gap_n. It may solve the wider problem the gap "
    "is an instance of, when that is the more natural thing to solve.\n"
    "- `insight` is the heart of it: one sentence saying what this line of work believes, assumes or does that the idea "
    "holds to be wrong or unnecessary, and what it does instead. If you cannot write that sentence, it is not an idea yet.\n"
    "- It is NOT a patch. “Take a system named in the gap and add a module, a test, a gate or a loss to it” is a patch. "
    "The core mechanism must still make sense if the systems named in the gap had never been built.\n"
    "- It is simple at its core: one mechanism that can be said in a sentence. Several interacting components are a sign "
    "that the idea is compensating for not having one.\n"
    "- It is constructive: it changes how something is computed, learned or proven. A benchmark, an evaluation protocol, "
    "an audit or a study showing that existing methods fail is NOT an idea here; a diagnostic may appear only inside the experiment.\n"
    "- It is not listed under ALREADY SOLVED, RULED OUT or ALREADY PROPOSED, and it is not what a “closest existing work” already does.\n"
    "- why_it_could_work names the items it rests on by tag ([B2], [X1], [K2], [T1] ...). You may and should use what you "
    "know beyond the material; write “not in the material:” before those parts so they can be checked.\n"
    "- rests_on lists the tags of the items actually used, including an [A] angle if one shaped the idea.\n"
    "- kill is the outcome that would show the idea is wrong.\n"
    "- queries are what a paper that ALREADY does this would be titled or abstracted as; they are used to search for it.\n"
    f"Give {PER_ROUTE} ideas that differ in kind. Give fewer only if this move truly does not apply to the gap."
)

_MOVES = {
    "dissolve": (
        "YOUR MOVE: MAKE THE GAP DISAPPEAR.\n"
        "Do not repair the systems the gap names. Start from the root cause and the DISSOLVE question in the reading of the "
        "gap: under which formulation, representation or choice of what is estimated would this failure not arise at all? "
        "Propose that formulation and the smallest method that realises it. The test of a good answer: the gap's failure "
        "case is handled without any component written for it."
    ),
    "port": (
        "YOUR MOVE: CARRY A MECHANISM OVER.\n"
        "Choose one mechanism from an [X] analogue (another discipline), an [M] item (another part of this field) or an [S] "
        "item (solved in another sub-problem) whose problem has the same structure as the gap's. Prefer the source that is "
        "furthest from this sub-problem and still fits; you may use an analogue you know that is not listed. Fill "
        "`correspondence`: what each element of the source mechanism becomes here, and where the analogy breaks and what you "
        "do about that. A metaphor without that mapping is not a port."
    ),
    "invert": (
        "YOUR MOVE: DROP A BELIEF.\n"
        "Take one of the [B] beliefs that the whole line of work shares, the one whose removal would change the most, or a "
        "stronger one you see in the [K] papers. Assume it is false or unnecessary. Design the method that follows; it must "
        "say what takes the belief's place. An idea that keeps the belief and works around its consequences does not count."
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
        "exact statement and its assumptions, and say which known tools the derivation needs. The derived thing replaces the "
        "heuristic; it is not added next to it."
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
    "dissolve": ("D", "B", "X", "K", "N", "A"),
    "port": ("D", "X", "M", "S", "K", "N", "A"),
    "invert": ("D", "B", "K", "T", "N", "A"),
    "collapse": ("D", "T", "R", "K", "X", "N", "A"),
    "derive": ("D", "K", "R", "N", "A"),
}
_SPARK_ORDER = ("outside", "belief", "tension", "map", "solved", "angle", "results", "notes", "paper")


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


async def read_gap(ctx: RunContext, material: str) -> LLMGapAnalysis | None:
    """Why the gap exists and what it is an instance of, before anything is proposed for it. None when it
    could not be made: the routes then work from the sparks alone, as they did before this step existed."""
    try:
        return await ctx.llm.structured(
            "reasoning", LLMGapAnalysis,
            f"{material}\n\n"
            "Before anyone proposes a solution, read this gap properly.\n"
            "- root_cause: why does it exist? Not “nobody has done it”: what in the way the [K] methods represent or compute "
            "things makes them fail here?\n"
            "- general_problem: the broader problem in this field of which this gap is one instance.\n"
            "- abstract_problem: the same problem with no term of this field.\n"
            "- dissolve: a change of formulation or representation under which the gap would not arise at all, put as a question.\n"
            "- beliefs: 3 to 5 things every paper of this line of work assumes or does without testing, each stated as a claim "
            "that could be false, with what would become possible if it were. Prefer the ones nobody states because they seem obvious.\n"
            "- analogues: 3 to 5 problems from OTHER disciplines (signal processing, control, statistics, physics, coding and "
            "information theory, databases and systems, operations research, biology, economics ...) that have the same "
            "structure as abstract_problem, each with the named mechanism that discipline uses, why the structures match and "
            "where they differ, and keywords that would find its classic paper. Use what you know; these are not in the material.",
            system=_ANALYSIS_SYSTEM, purpose="ideas_read", ctx=ctx.billing, max_tokens=5000,
        )
    except BudgetExceeded:
        raise
    except LLMError as exc:
        ctx.log(f"The gap could not be read in depth before proposing, so the ideas rest on the map's material alone: {exc}", "warn")
        return None


async def ground_analogues(ctx: RunContext, analogues: list, anchors: list[str], known: set[str]) -> list[dict]:
    """Look each analogue up, so that it comes with a real paper from its discipline where one is found.

    An analogue the model names from memory is a lead; a well-cited paper on that mechanism makes it
    something the reader can open. Results that are about this field after all are set aside."""
    src = ctx.sources
    budget_ok = (bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.03) and not getattr(src, "oa_disabled", False)
    items = [{"field": a.field.strip() or "another discipline", "problem": a.problem.strip(), "mechanism": a.mechanism.strip(), "why_same": a.why_same.strip(),
              "query": " ".join(query_builder.tokenize(a.query)[:7]), "id": None, "rec": None} for a in analogues if a.mechanism.strip()][:5]
    if not budget_ok:
        return items

    async def search(query: str) -> list[PaperRecord]:
        if not query:
            return []
        strict = await src.oa_search(query, 15)
        return strict if len(strict) >= 3 else strict + await src.oa_search(query, 15, any_term=True)

    results = await asyncio.gather(*(search(item["query"]) for item in items), return_exceptions=True)
    seen = set(known)
    for item, res in zip(items, results):
        if isinstance(res, SourceUnavailable):
            ctx.log(str(res), "warn")
            continue
        if not isinstance(res, list):
            continue
        # The most cited among the most relevant: relevance keeps it on the mechanism, citations favour work that is understood.
        # A result has to share most of the query's words: a loose match from a widened search would put an unrelated
        # famous paper next to the analogue, and that is worse than no paper.
        wanted = set(query_builder.tokenize(item["query"])) - query_builder.STOPWORDS
        need = max(2, (len(wanted) + 1) // 2)

        def on_topic(rec: PaperRecord) -> bool:
            return len(wanted & set(query_builder.tokenize(f"{rec.title} {rec.abstract or rec.tldr}"))) >= need

        outside = [r for r in res if (r.abstract or r.tldr) and frontier._field_hit(r, anchors) == 0.0 and on_topic(r)][:8]
        for rec in sorted(outside, key=lambda r: -(r.citation_count or 0))[:1]:
            pid = ctx.db.upsert_paper(rec)
            if pid not in seen:
                seen.add(pid)
                item["id"], item["rec"] = pid, rec
    return items


async def gather(ctx: RunContext, request: dict) -> dict:
    """Everything an idea may be made of. Returns {core, sections: {letter: text}, index: {tag: spark}, analysis}."""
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

    # ── [D] [B] [X] the gap read for its cause, the beliefs behind it, and the same problem in other disciplines ──
    reading = await read_gap(ctx, "\n\n".join([core_text(core), *(sections[k] for k in ("K", "T") if k in sections)]))
    analysis: dict = {}
    outside: list[dict] = []
    if reading:
        sections["D"] = ("THE GAP, READ FOR ITS CAUSE:\n"
                         f"- Why it exists: {reading.root_cause.strip()}\n- The wider problem it is an instance of: {reading.general_problem.strip()}\n"
                         f"- The same problem in neutral words: {reading.abstract_problem.strip()}\n- DISSOLVE question: {reading.dissolve.strip()}")
        beliefs = [b for b in reading.beliefs if b.belief.strip()][:5]
        if beliefs:
            sections["B"] = "BELIEFS THIS LINE OF WORK SHARES (each could be false):\n" + "\n".join(
                f"[B{i}] {b.belief.strip()}" + (f" (shown by {b.held_by.strip()})" if b.held_by.strip() else "") + (f" If false: {b.if_false.strip()}" if b.if_false.strip() else "")
                for i, b in enumerate(beliefs, start=1))
            for i, b in enumerate(beliefs, start=1):
                index[f"B{i}"] = {"kind": "belief", "label": "Drops a belief", "title": b.belief.strip(), "year": None, "url": "", "paper_id": None}
        outside = await ground_analogues(ctx, reading.analogues, frontier.field_anchors(ctx), in_map | niche)
        if outside:
            lines = []
            for i, item in enumerate(outside, start=1):
                rec = item["rec"]
                lines.append(f"[X{i}] ({item['field']}) {item['problem']} Solved there by: {item['mechanism']} Why it is the same problem: {item['why_same']}"
                             + (f"\n    A paper from that field: {rec.title} ({rec.year or 'n.d.'}, cited {rec.citation_count or 0}×): {(rec.abstract or rec.tldr or '')[:260]}" if rec else ""))
                index[f"X{i}"] = ({**paper_spark("outside", f"From {item['field']}", rec, item["id"]), "note": item["mechanism"]} if rec else
                                  {"kind": "outside", "label": f"From {item['field']}", "title": item["mechanism"], "year": None, "url": "", "paper_id": None})
            sections["X"] = "THE SAME PROBLEM IN OTHER DISCIPLINES (and how they solve it):\n" + "\n".join(lines)
        analysis = {"root_cause": reading.root_cause.strip(), "general_problem": reading.general_problem.strip(), "abstract_problem": reading.abstract_problem.strip(),
                    "dissolve": reading.dissolve.strip(), "beliefs": [{"belief": b.belief.strip(), "if_false": b.if_false.strip()} for b in beliefs],
                    "analogues": [{"field": o["field"], "problem": o["problem"], "mechanism": o["mechanism"], "why_same": o["why_same"],
                                   "paper": ({"title": o["rec"].title, "year": o["rec"].year, "url": o["rec"].url or ""} if o["rec"] else None)} for o in outside]}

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

    return {"core": core_text(core), "sections": sections, "index": index, "analysis": analysis, "outside": len(outside), "tensions": len(tensions[:6])}


def core_text(core: list[str]) -> str:
    return "\n".join(core)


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
    # The papers that state the gap, and the nearest solved work, are what the idea starts from. A search will
    # always find them, and they say nothing about whether the idea's own mechanism exists.
    starts_from = list(dict.fromkeys(ref["title"] for ref in [target.get("paper"), *(target.get("also_in") or []), (target.get("near_solved") or {}).get("paper")]
                                     if ref and ref.get("title")))
    result = await ctx.llm.structured(
        "gaps", LLMIdeaCheck,
        f"A research idea proposed for this open problem:\n<gap>{target['point']}</gap>\n\n"
        f"<idea>\n{idea.title}\n{idea.insight}\n{idea.pitch}\nMechanism: {idea.mechanism}\n</idea>\n\n"
        + ("The gap was read off these papers, so the idea starts from them. They are its baseline, not prior work that does it:\n"
           + "\n".join(f"- {t}" for t in starts_from) + "\n\n" if starts_from else "")
        + f"Results of a search for work that already does this (numbered):\n{_listing(listed, 620)}\n\n"
        "Judge the idea's DISTINGUISHING MECHANISM: the thing it does that the baseline does not.\n"
        "- 'done' if a result uses essentially this mechanism for this problem (give its number in solver_n);\n"
        "- 'partly_done' only if a result already contains that distinguishing mechanism in part: the same mechanism on a "
        "neighbouring problem, or a weaker form of it on this problem. Then say in difference what the idea still adds;\n"
        "- 'novel' if no result contains it. A paper the idea builds on, improves or compares against is its baseline: that "
        "the baseline exists does not make the idea partly done.\n"
        "List in findings only the results that contain the distinguishing mechanism ('same') or part of it ('partial'), with "
        "one line on exactly what they do. A paper that works on the same topic, or that the idea extends, is 'adjacent' and is left out.",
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
    lines = [f"[{n}] {idea.title} (route: {route})", *([f"    Insight: {idea.insight}"] if idea.insight.strip() else []), f"    {idea.pitch}", f"    Mechanism: {idea.mechanism}"]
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
        "- patch: true if the idea is essentially a system named in the gap, or its closest work, with a component, rule, gate "
        "or test added. False if its core mechanism would still make sense had those systems never existed.\n"
        "- objection: the single strongest reason it would be rejected or fail, specific to this mechanism (not “needs more experiments”).\n"
        "- objection_kind: soundness, testability, novelty or significance.\n"
        "- severity: fatal, serious or minor, as defined in the schema.\n"
        "- trivial_baseline: a much simpler method that would plausibly bring the same benefit, if there is one.\n"
        "- fix: for a soundness or testability objection, how the CORE of the mechanism could change to answer it. Never a part to add.\n"
        "- novelty, soundness, significance, simplicity: 1 to 5.\n"
        "Then rank all candidates, best first, the way a programme chair picks what to highlight: a new way to pose the problem, or "
        "one clear mechanism from somewhere unexpected, with a test that could fail, comes first. A patch on an existing system "
        "ranks below any sound non-patch, however careful it is. An elaborate idea ranks below a simple one of equal promise.",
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
        + "\nRevise the CORE of the mechanism so that the objection no longer holds. Keep the insight. The revised idea must be "
        "no more complicated than the original: change or remove a part, do not add one. A gate, a test, a fallback, an extra "
        "loss or a second pathway added to save the idea is not a revision, and neither is an evaluation, a caveat or a larger "
        "experiment. Return the whole idea after the change, with its experiment, risk, kill and queries updated to match, and "
        "say in `change` what you changed or removed. If the objection can only be answered by adding machinery, or by turning "
        "this into a different or weaker idea, set repaired to false.\n\n"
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
    text = " ".join([idea.why_it_could_work, idea.correspondence, idea.mechanism, idea.claim, idea.pitch, idea.insight])
    tags = list(dict.fromkeys([*idea.rests_on, *(t.upper() for t in re.findall(r"\[([A-Za-z]\d{1,2})\]", text))]))
    found = [{"tag": t, **index[t]} for t in tags if t in index]
    found.sort(key=lambda s: _SPARK_ORDER.index(s["kind"]))
    return found[:6]


def _stored(route: str, idea: LLMIdea, target: dict, found: dict, index: dict[str, dict]) -> dict:
    return {
        "id": new_id("d"), "title": idea.title.strip().rstrip("."), "insight": idea.insight.strip(), "pitch": idea.pitch.strip(), "route": route,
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
    ctx.progress("Reading the gap for its cause and gathering what an idea can be made of", 0.04)
    sparks = await gather(ctx, request)
    index = sparks["index"]
    ctx.log(f"Sparks gathered: {sum(1 for t in index if t[0] == 'K')} key papers, {sparks['tensions']} disagreements, "
            f"{sum(1 for t in index if t[0] == 'M')} methods from other parts of the map, {sparks['outside']} analogues from other disciplines"
            + (f". Why the gap exists: {sparks['analysis']['root_cause']}" if sparks["analysis"] else "."))

    ctx.progress("Proposing along five routes", 0.2)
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

    # A serious objection that the mechanism would not work, or could not be tested, earns one revision of the core.
    # An objection about novelty does not: answering "this is close to X" by adding parts to look different is how
    # ideas turn into patches, so such an idea keeps its objection and ranks after the others.
    def needs_work(verdict: LLMIdeaReview | None) -> bool:
        return bool(verdict and verdict.severity == "serious")

    def repairable(verdict: LLMIdeaReview | None) -> bool:
        return needs_work(verdict) and verdict.objection_kind in ("soundness", "testability")

    to_revise = [k for k, item in enumerate(ranked[:KEPT + 2]) if repairable(item[4])][:MAX_REVISED]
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
        note = {"reviewed": reviewed, "objection": "", "kind": "", "severity": "", "trivial_baseline": "", "patch": False, "novelty": None, "soundness": None,
                "significance": None, "simplicity": None, "revised": False, "change": "", "standing": False}
        if verdict:
            note.update(objection=verdict.objection.strip(), kind=verdict.objection_kind, severity=verdict.severity, trivial_baseline=verdict.trivial_baseline.strip(),
                        patch=verdict.patch, novelty=verdict.novelty, soundness=verdict.soundness, significance=verdict.significance, simplicity=verdict.simplicity)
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
    # Stable, so the reviewer's order holds within each group: first the ideas that stand on their own, then the patches
    # on existing systems, then the ones with a serious objection nobody answered.
    kept.sort(key=lambda item: (item["review"]["standing"], item["review"]["patch"]))
    surplus, kept = kept[KEPT:], kept[:KEPT]

    stats = {"candidates": len(proposed), "kept": len(kept), "done": sum(1 for d in dropped if d["reason"] == "done"),
             "rejected": sum(1 for d in dropped if d["reason"] != "done"), "revised": sum(1 for item in kept if item["review"]["revised"]),
             "weak": sum(1 for item in kept if item["check"]["thin"] or item["check"]["verdict"] == "unchecked"), "reviewed": reviewed,
             "outranked": len(surplus)}
    batch = {"id": new_id("i"), "origin": _origin(request), "ideas": kept, "dropped": dropped, "candidates": len(proposed), "outranked": [s["title"] for s in surplus],
             "sparks": {"outside": sparks["outside"], "tensions": sparks["tensions"]}, "analysis": sparks["analysis"],
             "search_trouble": sorted(ctx.notes.get("search_trouble") or []), "created_at": now_iso()}
    db.save_idea_batch(wid, batch)
    ctx.emit({"type": "ideas_done", "id": batch["id"]})
    return {**stats, "batch": batch["id"]}


# ───────────────────────────── What the stress test should know ─────────────────────────────


def idea_as_text(idea: dict) -> str:
    """A stored idea as the text the stress test reads."""
    return (f"{idea['title']}\n\n" + (f"{idea['insight']}\n\n" if idea.get("insight") else "")
            + f"{idea['pitch']}\n\nThe gap it addresses: {idea['gap']}\n\nMechanism: {idea['mechanism']}\n\n"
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
