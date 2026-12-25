"""What a reader sees of a frontier scan — nothing here finds or judges a gap.

The scan (frontier.py) ends with open points that are precise and carry their whole evidence trail:
who states them, in which words, what is solved next to them, what a search found. That is what a
gap has to rest on, and it is too much to take in at a glance. This module adds the reading layer:

  * a level   how open the gap still is, read off the check the scan already stored;
  * a title and a plain explanation   written last, from the finished gap, for a reader who is new
                  to the field. They are never fed back into the scan;
  * the field in one minute   what the field is after, its main approaches, what is settled and
                  where the activity is, with the terms a newcomer will meet;
  * a brief   the whole frontier as one Markdown document to hand to another assistant.
"""

from __future__ import annotations

import asyncio
from datetime import date

from .db import Database, now_iso
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import LLMFieldBrief, LLMPlainFrontier
from .synthesis_agents import _map_overview

# How open a gap still is, strongest claim first.
LEVELS = ("wide_open", "close_work", "partly_solved", "unverified")
LEVEL_LABEL = {
    "wide_open": "Wide open",
    "close_work": "Open, others are close",
    "partly_solved": "Partly solved",
    "unverified": "Not verified",
}
LEVEL_MEANING = {
    "wide_open": "the search for existing work read enough papers and found none that does even part of it",
    "close_work": "still open, but the search found papers that do part of it; read those before building on the gap",
    "partly_solved": "the search found part of it done, and the gap was rewritten to cover only what is left",
    "unverified": "the search read too few papers to say; treat it as a lead",
}
SUPPORT_LABEL = {
    "corroborated": "stated by {n} papers, each in its own words",
    "single": "stated by one paper only, so other approaches may not share it",
    "inferred": "no paper states it; it is what the analysis did not find in the papers it read",
}
BASIS_LABEL = {
    "limitation": "stated limitation", "future_work": "left as future work", "assumption": "shared assumption",
    "tradeoff": "unreconciled trade-off", "unexplored": "not attempted",
}


def openness(pt: dict) -> str:
    """One of LEVELS, from the check the scan stored. A gap without a real check claims nothing."""
    check = pt.get("check") or {}
    status = check.get("status")
    if status == "narrowed":
        return "partly_solved"
    if status != "open" or check.get("thin"):
        return "unverified"
    return "close_work" if check.get("closest") else "wide_open"


def support_of(pt: dict) -> str:
    """Scans from 0.2.1 graded gaps as field-level or specific to one method; map that onto today's classes."""
    return pt.get("support") or ("single" if pt.get("scope") == "specific" else "corroborated")


def present(subs: list[dict]) -> list[dict]:
    """The stored scan with each open point's level added. The level is computed, never stored,
    so a rule change reaches old scans too."""
    for sub in subs:
        for pt in sub.get("open") or []:
            pt["level"] = openness(pt)
    return subs


# ───────────────────────────── Plain words ─────────────────────────────


def needs_plain(sub: dict) -> bool:
    """True when a gap has no plain summary, or has one written for an earlier wording (a re-check narrowed it)."""
    return bool(sub.get("open")) and (not sub.get("about") or any(not pt.get("title") or pt.get("plain_of") != pt["point"] for pt in sub["open"]))


async def explain(ctx: RunContext, sub: dict) -> int:
    """Give each open point of one sub-problem a short title and a plain explanation. Returns how many were written."""
    points = sub.get("open") or []
    if not points:
        return 0
    lines = []
    for i, pt in enumerate(points, start=1):
        near = pt.get("near_solved") or {}
        note = (pt.get("check") or {}).get("note") or ""
        lines.append(
            f"[{i}] {pt['point']}"
            + (f"\n    already solved next to it: {near['point']}" if near.get("point") else "")
            + (f"\n    what is still missing: {near['differs']}" if near.get("differs") else "")
            + (f"\n    what a search for existing work found: {note}" if note else "")
        )
    result = await ctx.llm.structured(
        "workhorse", LLMPlainFrontier,
        f"Sub-problem: {sub['name']}\nDefinition: {sub.get('definition', '')}\nWhere it stands: {sub.get('summary', '')}\n\n"
        "Open problems found in its literature, each stated precisely:\n\n" + "\n".join(lines) + "\n\n"
        "A researcher who is NEW to this field will scan this list. For each open problem write:\n"
        "- title: what is missing, as a phrase of 3 to 8 words. No trailing period.\n"
        "- plain: one or two short sentences saying what can be done today, what cannot, and under which condition it breaks.\n"
        "Also write `about`: one sentence saying what this sub-problem is trying to achieve.\n\n"
        "Rules: use everyday words wherever one exists, and keep the names of methods and objects a newcomer will need to search for. "
        "Say only what the statement says: add no cause, no number and no consequence of your own, and do not make a problem "
        "sound bigger or smaller than it is stated. Two problems must not get the same title.",
        system="You explain research problems to a capable newcomer. You are exact: a simpler sentence must still be a true one.",
        purpose="frontier_explain", ctx=ctx.billing, max_tokens=2000,
    )
    written = 0
    for item in result.gaps:
        if 1 <= item.n <= len(points) and item.title.strip() and item.plain.strip():
            pt = points[item.n - 1]
            pt["title"], pt["plain"], pt["plain_of"] = item.title.strip().rstrip("."), item.plain.strip(), pt["point"]
            written += 1
    for pt in points:  # a summary of an earlier wording would describe a different gap
        if pt.get("plain_of") != pt["point"]:
            for key in ("title", "plain", "plain_of"):
                pt.pop(key, None)
    if result.about.strip():
        sub["about"] = result.about.strip()
    return written


async def explain_all(ctx: RunContext, subs: list[dict]) -> int:
    """Write the plain summaries that are missing or out of date. A failure here never costs the scan:
    the gaps are then shown in their precise wording, as before."""
    stale = [s for s in subs if needs_plain(s)]

    async def one(sub: dict) -> int:
        try:
            return await explain(ctx, sub)
        except BudgetExceeded:
            ctx.log(f"The run budget was reached before “{sub['name']}” got its plain summaries. Its gaps are shown in their precise wording.", "warn")
        except LLMError as exc:
            ctx.log(f"Could not write plain summaries for “{sub['name']}”: {exc}", "warn")
        return 0

    return sum(await asyncio.gather(*(one(s) for s in stale)))


async def explain_stored(ctx: RunContext) -> dict:
    """Add plain summaries to a scan that is already stored, without running any part of the scan again."""
    db, wid = ctx.db, ctx.wid
    subs = db.subproblems(wid)
    if not subs:
        raise LLMError("There is no scan yet. Scan the frontier first.")
    todo = [s for s in subs if needs_plain(s)]
    ctx.progress("Writing each gap in plain words", 0.2)
    written = await explain_all(ctx, subs)
    for s in todo:
        db.save_subproblem(wid, s)
    wrote_brief = False
    if not db.frontier_brief(wid):
        ctx.progress("Writing the field in one minute", 0.7)
        brief_now = await field_brief(ctx, subs)
        if brief_now:
            db.save_frontier_brief(wid, brief_now)
            wrote_brief = True
    ctx.emit({"type": "gaps_updated"})
    return {"subproblems": len(todo), "written": written, "missing": sum(1 for s in subs for pt in s["open"] if not pt.get("title")), "brief": wrote_brief}


# ───────────────────────────── The field in one minute ─────────────────────────────

MAX_TERMS = 10


async def field_brief(ctx: RunContext, subs: list[dict]) -> dict | None:
    """What the field is after, how it is attacked, what is settled and where the activity is, plus the
    terms a newcomer will meet in the gaps. Written from the scan alone. None when it cannot be written."""
    if not subs:
        return None
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    blocks = []
    for i, s in enumerate(subs, start=1):
        size = f"about {s['total_papers']:,} papers" if s.get("total_papers") is not None else "size not measured"
        growth = f", output ×{s['growth']} in two years" if s.get("growth") else ""
        blocks.append("\n".join([
            f"[{i}] {s['name']} ({s.get('stage', 'unknown')}, {size}{growth}{', on the frontier' if s.get('is_frontier') else ''})",
            f"    {s.get('definition', '')}", f"    {s.get('summary', '')}",
            *(f"    solved: {pt['point']}" for pt in (s.get("solved") or [])[:4]),
            *(f"    open: {pt['point']}" for pt in (s.get("open") or [])[:5]),
        ]))
    material = (f"Field: {ws.get('query', '')}\n\nThemes of its literature map:\n{_map_overview(db, wid, db.workspace_papers(wid)) or '(not clustered)'}\n\n"
                "Its sub-problems, measured from their own literature:\n\n" + "\n\n".join(blocks))
    try:
        result = await ctx.llm.structured(
            "workhorse", LLMFieldBrief,
            f"{material}\n\n"
            "A capable researcher who is NEW to this field will read this before anything else. Write the field in one minute:\n"
            "- goal: what the field is trying to achieve and why that is hard.\n"
            "- approaches: its 2 to 4 main lines of attack, one sentence each.\n"
            "- settled: what is largely solved today, and under which conditions.\n"
            "- active: where the open questions and the fastest-growing work are; name the sub-problems.\n"
            f"- terms: up to {MAX_TERMS} technical terms or abbreviations that appear in the open problems above and that a newcomer "
            "from a neighbouring field would not know, each with one plain sentence on what it means. Copy each term exactly as written above.\n\n"
            "Say only what the material above supports, in everyday words. No hype and no advice.",
            system="You brief a capable newcomer on a research field. You are exact: a simpler sentence must still be a true one.",
            purpose="frontier_brief", ctx=ctx.billing, max_tokens=2500,
        )
    except BudgetExceeded:
        ctx.log("The run budget was reached before the field brief could be written.", "warn")
        return None
    except LLMError as exc:
        ctx.log(f"Could not write the field brief: {exc}", "warn")
        return None
    if not result.goal.strip():
        return None
    # A glossary entry for a word that is not in the scan would explain something the reader never meets.
    text = material.lower()
    terms, seen = [], set()
    for t in result.terms:
        term = t.term.strip()
        if 2 <= len(term) <= 60 and t.meaning.strip() and term.lower() in text and term.lower() not in seen:
            seen.add(term.lower())
            terms.append({"term": term, "meaning": t.meaning.strip()})
    return {"goal": result.goal.strip(), "approaches": [a.strip() for a in result.approaches if a.strip()][:4],
            "settled": result.settled.strip(), "active": result.active.strip(), "terms": terms[:MAX_TERMS], "written_at": now_iso()}


# ───────────────────────────── The frontier as a brief ─────────────────────────────


def _ref(paper: dict | None) -> str:
    if not paper:
        return ""
    return f"{paper['title']} ({paper.get('year') or 'n.d.'})" + (f" <{paper['url']}>" if paper.get("url") else "")


def _evidence_line(pt: dict) -> str:
    support = support_of(pt)
    said = SUPPORT_LABEL[support].format(n=1 + len(pt.get("also_in") or []))
    kinds = [BASIS_LABEL[b] for b in [pt.get("basis"), *(pt.get("also_basis") or [])] if b in BASIS_LABEL]
    return said + (f" ({', '.join(kinds)})" if kinds else "")


def _check_line(pt: dict) -> str:
    check = pt.get("check") or {}
    status, screened = check.get("status"), check.get("screened") or 0
    if status == "open":
        head = f"still open after a search that read {screened} papers"
    elif status == "narrowed":
        head = f"narrowed after a search that read {screened} papers"
    else:
        head = "not checked against the literature"
    weak = "; weak check, few papers could be read" if check.get("thin") else ""
    return head + weak + (f". {check['note']}" if check.get("note") else ".")


def _gap_block(number: str, pt: dict, full: bool) -> list[str]:
    level = LEVEL_LABEL[openness(pt)]
    out = [f"#### {number} {pt.get('title') or pt['point']} · {level}", ""]
    if pt.get("title"):
        out += [f"**Gap, precisely:** {pt['point']}", ""]
    if pt.get("plain"):
        out += [f"**In plain words:** {pt['plain']}", ""]
    out.append(f"- **Evidence:** {_evidence_line(pt)}")
    voices = [(pt.get("paper"), [pt.get("quote"), *(pt.get("more_quotes") or [])])] + [(a, [a.get("quote")]) for a in pt.get("also_in") or []]
    for paper, quotes in voices:
        if paper:
            said = " ".join(f"“{q}”" for q in quotes if q) if full else ""
            out.append(f"  - {_ref(paper)}" + (f": {said}" if said else ""))
    near = pt.get("near_solved")
    if near:
        out.append(f"- **Nearest solved:** {near['point']}" + (f" ({_ref(near.get('paper'))})" if near.get("paper") else ""))
        out.append(f"- **What is still missing:** {near['differs'] or 'not stated by the analysis; compare the two before relying on this gap'}")
    out.append(f"- **Check:** {_check_line(pt)}")
    if pt.get("also_under"):
        out.append(f"- **Also applies to:** {'; '.join(pt['also_under'])}. The same gap was read off there, and is listed once.")
    if pt.get("original") and pt["original"] != pt["point"]:
        out.append(f"- **Before the check, the gap read:** {pt['original']}")
    closest = (pt.get("check") or {}).get("closest") or []
    if closest:
        out.append("- **Closest existing work:**")
        for c in closest:
            out.append(f"  - {_ref(c)}" + (f": {c['overlap']}" if full and c.get("overlap") else ""))
    return out + [""]


def _lead_line(pt: dict) -> str:
    title = f"**{pt['title']}.** " if pt.get("title") else ""
    outside = "; its paper is one part short of the topic" if pt.get("outside") else ""
    also = f"; also applies to {', '.join(pt['also_under'])}" if pt.get("also_under") else ""
    return f"- {title}{pt['point']} ({LEVEL_LABEL[openness(pt)]}; {_evidence_line(pt)}{outside}{also}" + (f"; {_ref(pt['paper'])}" if pt.get("paper") else "") + ")"


def brief(db: Database, wid: str, detail: str = "full") -> dict | None:
    """The scan as one Markdown brief for another assistant: every sub-problem, what is solved in it,
    each gap with its level and evidence, and what the check ruled out. None when nothing was scanned."""
    subs = db.subproblems(wid)
    if not subs:
        return None
    full = detail != "compact"
    ws = db.get_workspace(wid) or {}
    scanned = (db.subproblems_updated_at(wid) or "")[:10]
    gaps = [(s, pt) for s in subs for pt in s.get("open") or []]
    strong = [1 for _, pt in gaps if support_of(pt) == "corroborated"]
    out = [
        f"# Research frontier: {ws.get('name') or ws.get('query') or 'workspace'}", "",
        f"> Prepared with ResearchOS on {date.today().isoformat()}" + (f" from a scan made on {scanned}" if scanned else "") + ". "
        f"It maps where the field “{ws.get('query', '')}” is still open: {len(subs)} sub-problems measured from their own literature, "
        f"{sum(1 for s in subs if s.get('is_frontier'))} of them on the frontier, {len(gaps)} open points ({len(strong)} stated by two or more papers).", "",
        "## How to read this", "",
        "- **Where a gap comes from.** The scan read the limitations and future-work sections of the newest key papers of each sub-problem, "
        "and the abstracts of the rest. A paper counts as stating a gap only when the quoted words were found in that paper's own text.",
        "- **How it was checked.** Every gap then went through a search for work that already does it (OpenAlex, arXiv and the "
        "workspace's own papers). Gaps that a paper already solves were removed and are listed under “Checked and ruled out”.",
        "- **Levels.** " + " ".join(f"*{LEVEL_LABEL[k]}*: {LEVEL_MEANING[k]}." for k in LEVELS),
        "- **Limits.** “Open” means “not found in that search”, not proof that nobody has done it. The plain-words lines were written "
        "by a model from the precise statement; where they differ, the precise statement holds.", "",
    ]
    field = db.frontier_brief(wid)
    if field:
        out += ["## The field in one minute", "", field["goal"], ""]
        if field.get("approaches"):
            out += ["**Main approaches**", "", *(f"- {a}" for a in field["approaches"]), ""]
        out += [line for label, key in (("Largely settled", "settled"), ("Where the activity is", "active")) if field.get(key)
                for line in (f"**{label}:** {field[key]}", "")]
        if field.get("terms"):
            out += ["**Terms**", "", *(f"- **{t['term']}**: {t['meaning']}" for t in field["terms"]), ""]
    out += [
        "## Overview", "",
        "| # | Sub-problem | Stage | Papers | Growth in two years | Frontier | Open gaps |", "|---|---|---|---|---|---|---|",
    ]
    for i, s in enumerate(subs, start=1):
        size = f"{s['total_papers']:,}" if s.get("total_papers") is not None else "not measured"
        out.append(f"| {i} | {s['name'].replace('|', '/')} | {s.get('stage', '')} | {size} | {'×' + str(s['growth']) if s.get('growth') else ''} "
                   f"| {'yes' if s.get('is_frontier') else ''} | {len(s.get('open') or [])} |")
    out.append("")

    for i, s in enumerate(subs, start=1):
        out += [f"## {i}. {s['name']}", ""]
        if s.get("about"):
            out += [s["about"], ""]
        out += [f"**Definition:** {s.get('definition', '')}", ""]
        size = f"about {s['total_papers']:,} papers" if s.get("total_papers") is not None else "size not measured"
        growth = f", output ×{s['growth']} over two years" if s.get("growth") else ""
        out.append(f"- **Stage:** {s.get('stage', 'unknown')} ({size}{growth})" + (" · on the frontier" if s.get("is_frontier") else ""))
        if full and s.get("by_year"):
            out.append("- **Papers per year:** " + ", ".join(f"{y}: {c}" for y, c in s["by_year"].items()))
        if s.get("evidence"):
            out.append(f"- **Judged from:** {s['evidence']['papers']} papers, {s['evidence']['fulltext']} read in full")
        if s.get("thin"):
            n = s.get("inside") or 0
            out.append(f"- **Thin evidence:** only {n} paper{'s' if n != 1 else ''} found {'are' if n != 1 else 'is'} about this sub-problem and every part of "
                       "the topic. Read what follows as leads.")
        if s.get("summary"):
            out += ["", s["summary"]]
        out.append("")

        points = s.get("open") or []
        shared = [pt for pt in points if support_of(pt) == "corroborated"]
        leads = [pt for pt in points if support_of(pt) != "corroborated"]
        out += ["### Open gaps", ""]
        if not shared:
            out += ["No gap here is stated by more than one paper." if leads else "No open aspect was identified.", ""]
        for k, pt in enumerate(shared, start=1):
            out += _gap_block(f"{i}.{k}", pt, full)
        if leads:
            out += ["### Weaker leads", "", "Stated by one paper, or by none. Leads to look into, not yet gaps of the field.", ""]
            if full:
                for k, pt in enumerate(leads, start=len(shared) + 1):
                    out += _gap_block(f"{i}.{k}", pt, full)
            else:
                out += [*(_lead_line(pt) for pt in leads), ""]
        if s.get("listed_elsewhere"):
            out += ["### Listed under another sub-problem", "", "Read off here too, and kept once where more papers state it.", "",
                    *(f"- {item['point']} (see {item['under']})" for item in s["listed_elsewhere"]), ""]
        if s.get("solved"):
            out += ["### Already solved", "", *(f"- {pt['point']}" + (f" ({_ref(pt['paper'])})" if pt.get("paper") else "") for pt in s["solved"]), ""]
        if s.get("ruled_out"):
            out += ["### Checked and ruled out", "", "These looked open until the search found the paper that already does them.", ""]
            for pt in s["ruled_out"]:
                by = pt.get("solved_by") or {}
                why = by.get("overlap") or pt.get("note") or ""
                out.append(f"- {pt['point']} Done by {_ref(by) or 'an existing paper'}" + (f": {why}" if why else ""))
            out.append("")
        if full and s.get("key_papers"):
            out += ["### Key papers", "", *(f"- {_ref(p)}" for p in s["key_papers"]), ""]

    out += [
        "## How to use this brief", "",
        "Treat it as a map of one field at one date. Useful requests: explain a sub-problem and its gaps to someone new to the field; "
        "compare the gaps and say which is the most promising to work on and why; for one gap, propose approaches that the closest "
        "existing work has not tried, and say what would have to be true for each to work; point out gaps that look like the same "
        "problem, or a gap that a paper you know already closes.", "",
    ]
    markdown = "\n".join(out).strip() + "\n"
    return {"markdown": markdown, "approx_tokens": len(markdown) // 4, "subproblems": len(subs), "gaps": len(gaps)}
