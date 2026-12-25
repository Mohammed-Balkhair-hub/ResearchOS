"""Module 6 — grounded chat, gap synthesis and the devil's advocate.

Grounded chat     BM25 retrieval over the parsed full text of the papers in scope (plus abstract /
                  matrix "cards" for papers without a PDF), answered by the chat tier with
                  numbered citations that map back to exact passages.
Gap discovery     lives in frontier.py (decompose → deep-dive → claim → verify); this module supplies
                  its evidence digest and the live prior-work search it shares with the critic.
Devil's advocate  Stress-tests a user's idea: a two-round live prior-work search (the second round
                  is steered by what the first one found) followed by an adversarial review.
"""

from __future__ import annotations

import asyncio
import math
import re
from typing import AsyncIterator

from . import config
from .db import Database, new_id, now_iso
from .discovery import SourceUnavailable
from .llm_client import LLMClient, LLMContext, LLMError
from .pdf_extractor import is_reference_section
from .runtime import RunContext
from .schemas import (
    ChatScope, LLMCritique, LLMQueries, PaperRecord,
)

_WORD = re.compile(r"[a-z0-9][a-z0-9\-]{2,}")
_STOP = frozenset(
    "the and for with that this from are was were has have had not but can could would should may might will into than then "
    "their there these those which what when where who why how does did been being also such more most some any each over "
    "under between about across using use used via our your its they them paper papers study work method methods approach "
    "results result show shows based propose proposed new novel".split()
)


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def _overlap(query_tokens: set[str], text: str) -> float:
    doc = _tokens(text)
    if not doc or not query_tokens:
        return 0.0
    return len(query_tokens & doc) / math.sqrt(len(doc))


def _authors_short(paper: dict) -> str:
    return Database.to_record(paper).authors_short()


def _map_overview(db: Database, wid: str, papers: list[dict]) -> str:
    titles = {p["id"]: p["title"] for p in papers}
    lines = []
    for c in db.clusters(wid):
        members = [titles[m] for m in c["members"] if m in titles]
        if members:
            examples = "; ".join(t[:80] for t in members[:3])
            lines.append(f"- {c['label'] or 'Cluster ' + str(c['cluster_id'])} ({len(members)} papers): {c['summary']} e.g. {examples}")
    return "\n".join(lines)


# ───────────────────────────── Grounded chat ─────────────────────────────

_CHAT_SYSTEM = (
    "You are ResearchOS, a research assistant that answers strictly from the numbered sources provided.\n"
    "Rules:\n"
    "- Support every factual claim with a citation like [3] or [1][4], placed right after the claim. Cite only "
    "source numbers that exist.\n"
    "- If the sources do not contain the answer, say so plainly and say what is missing; never fill gaps from memory.\n"
    "- When sources disagree, lay out the disagreement and who says what.\n"
    "- Write for an expert: precise, compact, no preamble. Use Markdown; use tables for comparisons.\n"
    "- Write mathematics in LaTeX: inline as $...$ and display equations as $$...$$."
)


def scope_paper_ids(db: Database, wid: str, scope: ChatScope) -> list[dict]:
    papers = db.workspace_papers(wid)
    if scope.paper_ids:
        wanted = set(scope.paper_ids)
        return [p for p in papers if p["id"] in wanted]
    if scope.cluster_ids:
        wanted_clusters = set(scope.cluster_ids)
        return [p for p in papers if p["cluster"] in wanted_clusters]
    return papers


def retrieve(db: Database, wid: str, question: str, scope: ChatScope, history_hint: str = "") -> list[dict]:
    """Build the numbered source list for a question."""
    papers = scope_paper_ids(db, wid, scope)
    by_id = {p["id"]: p for p in papers}
    query = f"{question} {history_hint}".strip()
    q_tokens = _tokens(query)
    narrow = len(papers) <= 3
    matrix = db.matrix_rows(wid)

    sources: list[dict] = []
    parsed = [p["id"] for p in papers if p["pdf_status"] == "parsed"]
    hits = db.search_chunks(parsed, query, k=30 if narrow else 22, per_paper=12 if narrow else 4)
    covered: set[str] = set()
    for hit in hits:
        if is_reference_section(hit["section"]):
            continue
        p = by_id[hit["paper_id"]]
        covered.add(p["id"])
        sources.append({"paper": p, "section": hit["section"] or "Full text", "text": hit["text"]})
        if len(sources) >= (16 if narrow else 12):
            break

    # Paper-level cards: abstract + matrix facts, for papers with no PDF or no passage hit.
    remaining = [p for p in papers if p["id"] not in covered]
    remaining.sort(
        key=lambda p: _overlap(q_tokens, f"{p['title']} {p['abstract']}") + 0.15 * (p["pagerank"] or 0.0) + 0.1 * (p["relevance"] or 0.0),
        reverse=True,
    )
    card_quota = max(4, 18 - len(sources)) if not narrow else len(remaining)
    for p in remaining[:card_quota]:
        row = matrix.get(p["id"])
        parts = [p["tldr"] or "", p["abstract"] or ""]
        if row:
            parts.append(
                "Extracted facts — "
                + " | ".join(f"{k}: {v if isinstance(v, str) else ', '.join(v)}" for k, v in row.items()
                             if k in ("method", "key_contribution", "datasets", "results", "limitations", "future_work") and v)
            )
        text = "\n".join(x for x in parts if x).strip()
        if text:
            sources.append({"paper": p, "section": "Abstract & extracted facts" if row else "Abstract", "text": text[:1800]})
    return sources


def _public_sources(sources: list[dict]) -> list[dict]:
    return [
        {"n": i + 1, "paper_id": s["paper"]["id"], "title": s["paper"]["title"], "authors_short": _authors_short(s["paper"]),
         "year": s["paper"]["year"], "section": s["section"], "snippet": s["text"][:420]}
        for i, s in enumerate(sources)
    ]


_TUTOR_SYSTEM = (
    "You are a patient, rigorous tutor helping a researcher master the literature around one research gap. You teach "
    "from the numbered sources provided and from nothing else.\n"
    "Rules:\n"
    "- Support every factual claim about a paper with a citation like [3], placed right after the claim. Cite only source "
    "numbers that exist. If the sources do not say something, say so; never fill gaps from memory.\n"
    "- Explain so that it sticks: start from the problem, give the key idea in plain words before the formalism, define "
    "terms the first time they appear, and use a small concrete example when it helps.\n"
    "- When asked to explain a paper, cover: the problem, the key idea, how it works, the evidence (datasets, metrics, "
    "numbers), its limits, and what it means for the gap being studied.\n"
    "- Be honest about weaknesses and about what a result does not show. Separate what the authors claim from what they "
    "demonstrate.\n"
    "- Connect papers to each other when the sources allow: who builds on whom, who disagrees.\n"
    "- Write in Markdown; use tables for comparisons; write mathematics in LaTeX, inline as $...$ and display as $$...$$.\n"
    "- When the reader asks to be quizzed, ask one question at a time and wait for their answer."
)


def _walkthrough_sources(db: Database, paper: dict, budget: int = 48_000) -> list[dict]:
    """The whole paper, in order, as a handful of numbered blocks: for explaining one paper a
    keyword search over its passages would miss most of it."""
    blocks: list[dict] = []
    current, section, size, total = [], "", 0, 0
    for chunk in db.paper_chunks(paper["id"]):
        if is_reference_section(chunk["section"]) or total >= budget:
            break
        if size + len(chunk["text"]) > 4500 and current:
            blocks.append({"paper": paper, "section": section or "Full text", "text": "\n\n".join(current)})
            current, size = [], 0
        if not current:
            section = chunk["section"]
        current.append(chunk["text"])
        size += len(chunk["text"])
        total += len(chunk["text"])
    if current:
        blocks.append({"paper": paper, "section": section or "Full text", "text": "\n\n".join(current)})
    return blocks


async def chat_stream(llm: LLMClient, db: Database, wid: str, message: str, scope: ChatScope,
                      study_id: str | None = None) -> AsyncIterator[dict]:
    """Yield ChatStreamEvent dicts: sources → delta… → done (or error).

    With `study_id` the conversation belongs to that study: it is grounded in the study's papers,
    kept in the study's own thread, and answered in a tutor's manner."""
    ws = db.get_workspace(wid) or {}
    study = db.get_study(wid, study_id) if study_id else None
    study_papers = db.study_papers(study_id) if study else []
    if study and not scope.paper_ids:
        scope = ChatScope(paper_ids=[p["id"] for p in study_papers], cluster_ids=[])
    history = db.chat_messages(wid, study_id)[-6:]
    last_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    # Short follow-ups ("and its limitations?") need the previous question to retrieve well.
    hint = last_user if len(message.split()) < 7 else ""

    sources: list[dict] = []
    single = None
    if study and len(scope.paper_ids) == 1:
        single = next((p for p in study_papers if p["id"] == scope.paper_ids[0]), None) or db.workspace_paper(wid, scope.paper_ids[0])
        if single and single["pdf_status"] == "parsed":
            sources = _walkthrough_sources(db, single)
    if not sources:
        sources = retrieve(db, wid, message, scope, hint)
    public = _public_sources(sources)
    yield {"type": "sources", "sources": public}

    scope_dict = scope.model_dump()
    user_msg = db.add_chat_message(wid, "user", message, [], scope_dict, study_id)
    if not sources:
        text = (
            "There is nothing to ground an answer on yet: the selected scope has no papers with an abstract or parsed "
            "full text. " + ("Build the reading plan first." if study else "Build the map (or widen the scope) and ask again.")
        )
        yield {"type": "delta", "text": text}
        yield {"type": "done", "message": db.add_chat_message(wid, "assistant", text, [], scope_dict, study_id)}
        return

    blocks = "\n\n".join(
        f"[{i + 1}] {s['paper']['title']} — {_authors_short(s['paper'])} ({s['paper']['year'] or 'n.d.'}) · {s['section']}\n{s['text']}"
        for i, s in enumerate(sources)
    )
    transcript = "\n".join(f"{m['role'].upper()}: {m['content'][:1200]}" for m in history)
    if study:
        reading = "\n".join(
            f"- {p['title']} ({p['year'] or 'n.d.'}) — {p['stage']}, {p['read_status']}" for p in study_papers[:30]
        )
        focus = ""
        if single:
            own = next((p for p in study_papers if p["id"] == single["id"]), None)
            focus = f"The reader is asking about one paper: {single['title']}." + (
                f" It is on their plan because: {own['why']}" if own and own.get("why") else "") + "\n"
            if single["pdf_status"] != "parsed":
                focus += "Only its abstract and extracted facts are available, not the full text: say so if detail is missing.\n"
        context = (
            f"The gap being studied: {study['gap']}\n"
            + (f"Sub-problem: {(study['subproblem'] or {}).get('name', '')}\n" if study["subproblem"] else "")
            + f"\nThe reader's reading plan:\n{reading}\n\n{focus}"
        )
        system = _TUTOR_SYSTEM
    else:
        overview = _map_overview(db, wid, db.workspace_papers(wid))
        scope_note = (
            f"{len(scope.paper_ids)} selected paper(s)" if scope.paper_ids
            else f"{len(scope.cluster_ids)} selected cluster(s)" if scope.cluster_ids else "the whole workspace"
        )
        context = (
            f"Research direction of this workspace: {ws.get('query', '')}\n"
            f"Scope of this question: {scope_note}.\n"
            + (f"\nMap overview (clusters):\n{overview}\n" if overview else "")
        )
        system = _CHAT_SYSTEM
    prompt = (
        context
        + f"\n<sources>\n{blocks}\n</sources>\n"
        + (f"\n<conversation_so_far>\n{transcript}\n</conversation_so_far>\n" if transcript else "")
        + f"\nQuestion: {message}"
    )
    answer = ""
    try:
        async for delta in llm.stream("chat", prompt, system=system, purpose="study_tutor" if study else "grounded_chat",
                                      ctx=LLMContext(workspace_id=wid), max_tokens=7000 if study else 6000):
            answer += delta
            yield {"type": "delta", "text": delta}
    except LLMError as exc:
        db.execute("DELETE FROM chat_messages WHERE id=?", (user_msg["id"],))
        yield {"type": "error", "message": str(exc)}
        return
    if not answer.strip():
        db.execute("DELETE FROM chat_messages WHERE id=?", (user_msg["id"],))
        yield {"type": "error", "message": "The model returned an empty answer. Try again or pick another reasoning model."}
        return
    cited = {int(n) for group in re.findall(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]", answer) for n in re.split(r"\s*[,;]\s*", group)}
    kept = [s for s in public if s["n"] in cited] or public[:6]
    yield {"type": "done", "message": db.add_chat_message(wid, "assistant", answer, kept, scope_dict, study_id)}


# ───────────────────────────── Live prior-work search ─────────────────────────────


async def _live_search(ctx: RunContext, queries: list[str], *, openalex_queries: int = 1) -> list[tuple[str, PaperRecord]]:
    """Search arXiv (and OpenAlex / Semantic Scholar when affordable). Returns (paper_id, record), deduplicated."""
    src = ctx.sources
    tasks = [src.arxiv_search(q, 12) for q in queries]
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.03
    if budget_ok:
        tasks += [src.oa_search(q, 12) for q in queries[:openalex_queries]]
    tasks += [src.s2_search(q, 10) for q in queries[:1]]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    found: dict[str, PaperRecord] = {}
    for res in results:
        if isinstance(res, SourceUnavailable):
            ctx.log(str(res), "warn")
        elif isinstance(res, list):
            for rec in res:
                pid = ctx.db.upsert_paper(rec)
                if pid not in found or len(rec.abstract) > len(found[pid].abstract):
                    found[pid] = rec
    # The engines match every query word literally, so a strict search can come back empty even when
    # close prior work exists. An empty result must never be read as "novel": widen to any-word
    # matching (relevance-ranked) before concluding anything.
    if len(found) < 3 and queries:
        widened = [src.arxiv_search(q, 12, any_term=True) for q in queries[:2]]
        if budget_ok:
            widened.append(src.oa_search(queries[0], 15, any_term=True))
        for res in await asyncio.gather(*widened, return_exceptions=True):
            if isinstance(res, SourceUnavailable):
                ctx.log(str(res), "warn")
            elif isinstance(res, list):
                for rec in res:
                    found.setdefault(ctx.db.upsert_paper(rec), rec)
    return list(found.items())


def _prior_work(ctx: RunContext, listed: list[tuple[str, PaperRecord]], overlaps: list) -> list[dict]:
    in_workspace = {p["id"] for p in ctx.db.workspace_papers(ctx.wid, include_hidden=True)}
    out = []
    seen: set[int] = set()
    for item in overlaps:
        if not (1 <= item.n <= len(listed)) or item.n in seen:
            continue
        seen.add(item.n)
        pid, rec = listed[item.n - 1]
        source = "workspace" if pid in in_workspace else rec.source if rec.source in ("arxiv", "openalex", "semantic_scholar") else "arxiv"
        out.append({"title": rec.title, "url": rec.url, "year": rec.year, "source": source,
                    "paper_id": pid if pid in in_workspace else None, "overlap": item.overlap.strip()})
    return out


def _listing(listed: list[tuple[str, PaperRecord]], abstract_chars: int = 500) -> str:
    return "\n\n".join(
        f"[{i + 1}] {rec.title} ({rec.year or 'n.d.'})\n{(rec.abstract or rec.tldr or 'No abstract available.')[:abstract_chars]}"
        for i, (_, rec) in enumerate(listed)
    )


def _rank_by_similarity(text: str, found: list[tuple[str, PaperRecord]], keep: int) -> list[tuple[str, PaperRecord]]:
    tokens = _tokens(text)
    return sorted(found, key=lambda item: _overlap(tokens, f"{item[1].title} {item[1].abstract}"), reverse=True)[:keep]


# ───────────────────────────── Evidence digest (used by the frontier scan) ─────────────────────────────

def _digest(ctx: RunContext, limit: int = 45, on_topic: set[str] | None = None) -> tuple[str, list[dict]]:
    """Numbered evidence digest of the workspace's most important papers.

    `on_topic` are the papers judged to be about the whole direction. They come first and are marked,
    so that a reader of the digest can tell the topic's papers from what they cite."""
    db, wid = ctx.db, ctx.wid
    papers = db.workspace_papers(wid)
    matrix = db.matrix_rows(wid)
    labels = {c["cluster_id"]: c["label"] for c in db.clusters(wid)}
    marked = on_topic or set()
    papers.sort(key=lambda p: (p["id"] in marked, p["id"] in matrix, (p["relevance"] or 0.0) + (p["pagerank"] or 0.0)), reverse=True)
    chosen = papers[:limit]
    lines = []
    for i, p in enumerate(chosen):
        row = matrix.get(p["id"])
        tag = "" if on_topic is None else " — ON TOPIC" if p["id"] in marked else " — background"
        head = f"[{i + 1}] {p['title']} ({p['year'] or 'n.d.'}){tag} — cluster: {labels.get(p['cluster'], 'none')}; cited {p['citation_count']}×"
        if row:
            facts = "; ".join(
                f"{k}: {v if isinstance(v, str) else ', '.join(v)}" for k, v in row.items()
                if k in ("method", "key_contribution", "datasets", "results", "limitations", "future_work") and v
            )
            lines.append(f"{head}\n    {facts[:900]}")
        else:
            lines.append(f"{head}\n    {(p['tldr'] or p['abstract'] or '')[:420]}")
    return "\n".join(lines), chosen


# ───────────────────────────── Devil's advocate ─────────────────────────────

_CRITIC_SYSTEM = (
    "You are the toughest fair reviewer at a top venue, asked to stress-test a research idea before the author "
    "spends months on it. Your job is to find the reasons it would be rejected or fail — prior work that already "
    "did it, flawed assumptions, confounds, infeasible experiments, weak evaluation — and then say what would make "
    "it survive. Ground every claim about prior work in the supplied material. Do not soften the verdict, and do not "
    "invent flaws that the evidence does not support."
)


async def critique_idea(ctx: RunContext, idea: str, *, context: str = "", known: list[tuple[str, PaperRecord]] | None = None,
                        title: str = "") -> dict:
    """Adversarial review of an idea. `context` is what the frontier scan established next to it (open gaps,
    what is solved, what a check ruled out) and `known` the papers behind those verdicts: the reviewer reads
    both, so an idea that re-does something the scan already found done is not left to the luck of one search."""
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    idea = idea.strip()
    ctx.progress("Planning prior-work search", 0.05)
    queries = (await ctx.llm.structured(
        "lite", LLMQueries,
        "A researcher proposes this idea:\n"
        f"<idea>{idea[:3000]}</idea>\n\n"
        "Write 3 short keyword search queries (3-6 words each) most likely to surface papers that already did this or "
        "something very close. Vary the vocabulary: one query in the author's terms, others using the names a "
        "different sub-community would give the same thing.",
        purpose="critique_queries", ctx=ctx.billing, max_tokens=800,
    )).queries[:3]
    ctx.log("Live prior-work search: " + " · ".join(queries))
    ctx.progress("Searching arXiv and OpenAlex", 0.15)
    found = dict(await _live_search(ctx, queries))

    # Round two: let the model steer the search using what round one surfaced.
    used = list(queries)
    if found:
        ctx.progress("Refining the search", 0.4)
        first_pass = _rank_by_similarity(idea, list(found.items()), 10)
        try:
            refined = (await ctx.llm.structured(
                "lite", LLMQueries,
                f"Idea:\n{idea[:1500]}\n\nA first search found:\n" + "\n".join(f"- {rec.title}" for _, rec in first_pass)
                + "\n\nWrite up to 2 further queries (3-6 words) aimed at the closest threat to this idea's novelty that the "
                "first search may have missed: e.g. the specific technique these results use, or the task framed "
                "differently. Return an empty list if the first search already covers it.",
                purpose="critique_queries", ctx=ctx.billing, max_tokens=800,
            )).queries[:2]
        except LLMError:
            refined = []
        refined = [q for q in refined if q.strip() and q.lower() not in {u.lower() for u in used}]
        if refined:
            ctx.log("Refined search: " + " · ".join(refined))
            used += refined
            for pid, rec in await _live_search(ctx, refined, openalex_queries=1):
                found.setdefault(pid, rec)

    # Add the workspace's own closest papers so "already in your map" prior work is not missed.
    idea_tokens = _tokens(idea)
    workspace = db.workspace_papers(wid)
    for p in sorted(workspace, key=lambda p: _overlap(idea_tokens, f"{p['title']} {p['abstract']}"), reverse=True)[:8]:
        found.setdefault(p["id"], Database.to_record(p))
    scan_papers = [item for item in known or [] if item[0] not in found][:6]
    listed = scan_papers + _rank_by_similarity(idea, list(found.items()), 18 - len(scan_papers))
    ctx.log(f"{len(found)} candidate prior works found; the {len(listed)} closest go to the reviewer.")

    parsed = [p["id"] for p in workspace if p["pdf_status"] == "parsed"]
    passages = [h for h in db.search_chunks(parsed, idea, k=8, per_paper=2) if not is_reference_section(h["section"])]
    titles = {p["id"]: p["title"] for p in workspace}
    passage_text = "\n\n".join(f"From “{titles.get(h['paper_id'], '')[:90]}” ({h['section']}):\n{h['text'][:900]}" for h in passages)

    ctx.progress("Writing the adversarial review", 0.6)
    review = await ctx.llm.structured(
        "reasoning", LLMCritique,
        f"Field context (the author's literature map): {ws.get('query', '')}\n"
        f"Themes in the map:\n{_map_overview(db, wid, workspace) or '(not clustered)'}\n\n"
        f"<idea>\n{idea[:6000]}\n</idea>\n\n"
        f"Closest prior work found by a live search (numbered):\n{_listing(listed, 650)}\n\n"
        + (f"Relevant passages from papers in the map:\n{passage_text}\n\n" if passage_text else "")
        + ("What the author's own frontier scan established in this area. Each line was checked against the literature. An idea "
           "that does what a RULED OUT or SOLVED line says is 'already_done'; one that targets an OPEN line is aimed at a real gap, "
           f"which says nothing yet about whether it would work:\n{context}\n\n" if context else "")
        + "Write the review.\n"
        "- verdict: 'already_done' only if a numbered result does essentially this; 'fatally_flawed' only for a flaw "
        "no redesign fixes; otherwise 'needs_work' or 'promising'.\n"
        "- closest_prior_work: the numbered results that overlap most, each with one line on exactly what overlaps "
        "and what the idea would still add.\n"
        "- fatal_flaws: only genuine show-stoppers (may be empty).\n"
        "- weaknesses: each with severity and a concrete mitigation.\n"
        "- reviewer_questions: the hardest questions a reviewer would ask.\n"
        "- strengthening_moves: changes that would most improve its odds.\n"
        "- kill_experiment: the cheapest experiment whose outcome could show the idea does not work.\n"
        "- pivots: nearby ideas that keep the insight but dodge the biggest threat.\n"
        "Score novelty, feasibility and impact from 1 to 10.",
        system=_CRITIC_SYSTEM, purpose="idea_critique", ctx=ctx.billing, max_tokens=9000,
    )
    critique = {
        "id": new_id("c"), "idea": idea, "title": title, "used_scan": bool(context), "verdict": review.verdict, "summary": review.summary.strip(),
        "novelty": review.novelty, "feasibility": review.feasibility, "impact": review.impact,
        "closest_prior_work": _prior_work(ctx, listed, review.closest_prior_work)[:8],
        "fatal_flaws": [x.strip() for x in review.fatal_flaws if x.strip()],
        "weaknesses": [w.model_dump() for w in review.weaknesses],
        "reviewer_questions": [x.strip() for x in review.reviewer_questions if x.strip()],
        "strengthening_moves": [x.strip() for x in review.strengthening_moves if x.strip()],
        "kill_experiment": review.kill_experiment.strip(), "pivots": [x.strip() for x in review.pivots if x.strip()],
        "queries_used": used, "created_at": now_iso(),
    }
    db.save_critique(wid, critique)
    ctx.emit({"type": "critique_done", "id": critique["id"]})
    return critique
