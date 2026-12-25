"""Job orchestration: full build, 1-click incremental update, and the single-purpose jobs.

Build    plan queries → search + triage → expand the citation graph → rank + cluster →
         fetch PDFs + extract matrix rows → audit citation stances.
Update   the same stages restricted to what is new since the last run. Everything already known
         is skipped *before* any paid call: papers triaged earlier, PDFs parsed earlier, matrix
         rows extracted earlier, edges audited earlier. Cluster identity is preserved, and a
         Delta Impact report says what changed and why it matters.
"""

from __future__ import annotations

from datetime import date

from . import discovery, frontier, frontier_view, graph_auditor, ideas, merge, pdf_extractor, study, synthesis_agents, watch
from . import scope as scope_reading
from .db import now_iso
from .llm_client import LLMError
from .runtime import RunContext
from .schemas import DeltaAlert, DeltaPaper, DeltaReport, WorkspaceConfig


class PipelineError(Exception):
    """A job cannot continue; the message is shown to the user."""


def _config(ws: dict) -> WorkspaceConfig:
    return WorkspaceConfig.model_validate(ws.get("config") or {})


def _pdf_targets(ctx: RunContext, limit: int, only: set[str] | None = None) -> list[str]:
    """Papers worth fetching full text for: seeds by score, then neighbours by PageRank."""
    papers = [p for p in ctx.db.workspace_papers(ctx.wid) if only is None or p["id"] in only]
    papers.sort(key=lambda p: (p["role"] in ("seed", "manual"), p["score"] or 0.0, p["pagerank"] or 0.0), reverse=True)
    return [p["id"] for p in papers if p["pdf_status"] in ("none", "failed", "parsed")][:limit]


def _matrix_targets(ctx: RunContext, only: set[str] | None = None, explicit: bool = False) -> list[str]:
    """Seeds (abstract-level at least) plus every paper with parsed full text that still needs a row or a
    column. `explicit` (the user picked these papers) includes them even without full text."""
    ws = ctx.db.get_workspace(ctx.wid) or {}
    keys = {c.key for c in _config(ws).custom_columns}
    rows = ctx.db.matrix_rows(ctx.wid)
    out = []
    for p in ctx.db.workspace_papers(ctx.wid):
        if only is not None and p["id"] not in only:
            continue
        row = rows.get(p["id"])
        parsed = p["pdf_status"] == "parsed"
        if row is None:
            if parsed or p["role"] in ("seed", "manual") or explicit:
                out.append(p["id"])
        elif (row.get("source") == "abstract" and parsed) or (keys - set((row.get("custom") or {}).keys())):
            out.append(p["id"])
    return out


async def _enrich(ctx: RunContext, options: dict, only: set[str] | None, lo: float, hi: float) -> None:
    """PDF ingestion → matrix extraction → stance audit, mapped onto the progress range [lo, hi]."""
    from . import config

    span = hi - lo
    settings = config.load_settings()
    if not options.get("skip_extract"):
        ctx.progress("Fetching and parsing PDFs", lo)
        targets = _pdf_targets(ctx, settings.max_pdf_papers, only)
        stats = await pdf_extractor.ingest_pdfs(ctx, targets)
        if stats["requested"]:
            ctx.log(f"Full text: {stats['parsed']} parsed, {stats['failed']} unavailable (paywalled or scanned).",
                    "success" if stats["parsed"] else "warn")
        ctx.emit({"type": "graph_updated"})
        if ctx.llm.ready():
            ctx.progress("Extracting the comparison matrix", lo + span * 0.35)
            rows = await pdf_extractor.extract_matrix(ctx, _matrix_targets(ctx, only))
            if rows["extracted"]:
                ctx.log(f"Matrix: {rows['extracted']} rows extracted" + (f", {rows['failed']} failed" if rows["failed"] else "") + ".", "success")
            ctx.emit({"type": "matrix_updated"})
    if not options.get("skip_audit"):
        ctx.progress("Auditing citation stances", lo + span * 0.75)
        audit = await graph_auditor.audit_stances(ctx)
        if audit["audited"]:
            ctx.log(f"Stance audit: {audit['audited']} citations classified, {audit['contrasting']} critical.", "success")
        else:
            ctx.log("Stance audit: no citation sentences available yet (needs parsed PDFs of citing papers or a Semantic Scholar key).")
        ctx.emit({"type": "graph_updated"})


def _finish(ctx: RunContext, new_ids: list[str], new_edges: int, alerts: list[DeltaAlert]) -> DeltaReport:
    db, wid = ctx.db, ctx.wid
    db.export_graphml(wid)
    cost = db.run_cost(ctx.run_id)
    papers = {p["id"]: p for p in db.workspace_papers(wid)}
    order = {"high": 0, "medium": 1, "info": 2}
    kinds = {"retraction": 0, "study_update": 1, "critique": 2, "high_impact": 3, "cluster_shift": 4}
    caps = {"critique": 5, "high_impact": 3, "study_update": 6}
    kept: list[DeltaAlert] = []
    seen: dict[str, int] = {}
    for alert in sorted(alerts, key=lambda a: (order[a.severity], kinds[a.kind])):
        seen[alert.kind] = seen.get(alert.kind, 0) + 1
        if seen[alert.kind] <= caps.get(alert.kind, 99):  # a banner with twenty items is noise
            kept.append(alert)
    alerts = kept
    report = DeltaReport(
        run_id=ctx.run_id, kind=ctx.kind, finished_at=now_iso(),  # type: ignore[arg-type]
        new_papers=[DeltaPaper(id=pid, title=papers[pid]["title"], year=papers[pid]["year"], reason=papers[pid]["added_reason"] or "")
                    for pid in new_ids if pid in papers][:60],
        new_edges=new_edges, alerts=alerts[:12], **cost,
    )
    db.update_workspace(wid, last_run_at=now_iso(), delta=report.model_dump())
    return report


# ───────────────────────────── Build ─────────────────────────────


async def run_build(ctx: RunContext, options: dict) -> DeltaReport:
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid)
    if not ws:
        raise PipelineError("Workspace not found.")
    cfg = _config(ws)
    if not ctx.llm.ready():
        ctx.log("No LLM configured: mapping with search ranking only (no triage, matrix, or stance verdicts). Add a key in Settings to enable them.", "warn")

    ctx.progress("Reading the topic", 0.02)
    scope = await scope_reading.read(ctx, ws["query"], ws.get("description") or "")
    if scope:
        ctx.log(scope_reading.describe(scope))
        if scope["out_of_scope"]:
            ctx.log("Left out as neighbouring topics: " + "; ".join(scope["out_of_scope"]))

    ctx.progress("Planning the search", 0.04)
    queries = await discovery.plan_queries(ctx, ws["query"], ws.get("description") or "", scope)
    db.update_workspace(wid, queries=queries)
    ctx.log("Search queries: " + " · ".join(queries))

    ctx.progress("Searching OpenAlex, arXiv and Semantic Scholar", 0.08)
    candidates = await discovery.discover(ctx, ws["query"], queries, year_from=cfg.year_from, limit=cfg.max_seeds, scope=scope)
    if not candidates:
        if ctx.sources.oa_disabled:
            raise PipelineError(
                "The search could not run: OpenAlex's free daily budget for this network is used up. Add a free "
                "OpenAlex API key in Settings (its own $1/day) or try again tomorrow."
            )
        raise PipelineError(
            f"No papers matched even a relaxed search for: {' · '.join(queries)}. If the wording looks right, check "
            "the internet connection; otherwise name the topic with its usual terms (for example the method or task name)."
        )
    db.clear_new_flags(wid)
    for c in candidates:
        db.add_to_workspace(wid, c.paper_id, "seed", ctx.run_id, False, c.reason or "matched the search")
        db.set_wp(wid, c.paper_id, relevance=c.relevance, relevance_reason=c.reason, score=c.score)
    ctx.log(f"{len(candidates)} seed papers selected.", "success")

    # Everything else the search judged to be on topic belongs in the map too. Seeds are the papers the
    # graph is grown from and the matrix is extracted for; the rest are there so that nothing found is lost.
    found = ctx.notes.get("search") or {}
    if scope:
        check = found.get("check") or {}
        extras = found.get("extras") or []
        room = max(0, cfg.max_nodes * 2 // 3 - len(candidates))  # the rest is for what the topic's papers build on
        for c in extras[:room]:
            db.add_to_workspace(wid, c.paper_id, "neighbor", ctx.run_id, False, "on topic: " + (c.reason or "about every part of the direction"))
            db.set_wp(wid, c.paper_id, relevance=c.relevance, relevance_reason=c.reason, score=c.score)
        near = (found.get("adjacent") or [])[: max(3, cfg.max_seeds // 5)]
        for c in near:
            db.add_to_workspace(wid, c.paper_id, "neighbor", ctx.run_id, False, c.reason)
            db.set_wp(wid, c.paper_id, relevance=c.relevance, relevance_reason=c.reason, score=c.score)
        check["in_map"] = len(candidates) + min(room, len(extras))
        check["left_out"] = max(0, len(extras) - room)
        if check["left_out"]:
            line = (f"{check['left_out']} more on-topic papers did not fit in a map of {cfg.max_nodes} papers. The most relevant were kept. "
                    "A broader search, chosen when the workspace is made, holds more.")
            check.setdefault("warnings", []).append(line)
            ctx.log(line, "warn")
        elif extras:
            ctx.log(f"{min(room, len(extras))} more on-topic papers added to the map.")
        cfg.scope, cfg.search_check = found.get("scope") or scope, check
        db.update_workspace(wid, config=cfg.model_dump())
    ctx.emit({"type": "graph_updated"})

    ctx.progress("Expanding the citation graph", 0.30)
    grown = await graph_auditor.expand_graph(ctx, cfg.max_nodes)
    edges = graph_auditor.rebuild_edges(ctx, mark_new=False)
    ctx.log(
        f"Graph: +{grown['added_citers']} citing papers, +{grown['added_refs']} shared references, "
        f"+{grown['added_hubs']} foundational hubs, {edges} citation links."
        + (f" {grown['set_aside']} citing papers were set aside: not about every part of the topic." if grown.get("set_aside") else "")
    )

    ctx.progress("Ranking and clustering", 0.44)
    structure = await graph_auditor.compute_structure(ctx)
    ctx.log(f"{structure['clusters']} clusters identified.", "success")
    ctx.emit({"type": "graph_updated"})

    await _enrich(ctx, options, None, 0.50, 0.97)

    alerts = [
        DeltaAlert(severity="high", kind="retraction", title="Retracted paper in the map",
                   detail=f"“{p['title']}” is flagged as retracted.", paper_id=p["id"])
        for p in db.workspace_papers(wid) if p["is_retracted"]
    ]
    report = _finish(ctx, [], edges, alerts)
    ctx.log(f"Map ready: {len(db.workspace_papers(wid))} papers. Run cost ${report.cost_usd:.3f} "
            f"({report.llm_calls} model calls, {report.cached_calls} from cache).", "success")
    return report


# ───────────────────────────── Incremental update ─────────────────────────────


async def run_update(ctx: RunContext, options: dict) -> DeltaReport:
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid)
    if not ws:
        raise PipelineError("Workspace not found.")
    existing = db.workspace_papers(wid, include_hidden=True)
    if not existing:
        return await run_build(ctx, options)
    cfg = _config(ws)
    since = discovery.incremental_since(ws.get("last_run_at"))
    db.clear_new_flags(wid)
    clusters_before = {c["cluster_id"] for c in db.clusters(wid)}
    known = {p["id"] for p in existing} | db.seen_ids(wid)

    ctx.progress("Refreshing citation counts", 0.05)
    retracted = await graph_auditor.refresh_metadata(ctx)

    ctx.progress("Searching for new papers", 0.15)
    queries = ws.get("queries") or await discovery.plan_queries(ctx, ws["query"], ws.get("description") or "")
    ctx.log(f"Looking for papers published since {since} (last run {(ws.get('last_run_at') or 'never')[:10]}).")
    fresh = await discovery.discover(ctx, ws["query"], queries, year_from=cfg.year_from,
                                     limit=max(8, cfg.max_seeds // 2), since=since, known=known, scope=cfg.scope or None)
    for c in fresh:
        db.add_to_workspace(wid, c.paper_id, "seed", ctx.run_id, True, c.reason or "new and relevant")
        db.set_wp(wid, c.paper_id, relevance=c.relevance, relevance_reason=c.reason, score=c.score)

    ctx.progress("Merging into the citation graph", 0.32)
    visible = sum(1 for p in existing if not p["hidden"])
    grown = await graph_auditor.expand_graph(ctx, visible + len(fresh) + 30, since=since)
    new_edges = graph_auditor.rebuild_edges(ctx, mark_new=True)
    structure = await graph_auditor.compute_structure(ctx, incremental=True)
    ctx.emit({"type": "graph_updated"})

    new_ids = [p["id"] for p in db.workspace_papers(wid) if p["added_run"] == ctx.run_id]
    if not new_ids:
        ctx.log("No new relevant papers since the last run. Citation counts and rankings were refreshed.", "success")
    else:
        ctx.log(f"{len(new_ids)} new papers merged ({len(fresh)} from search, {grown['added_citers']} citing the map), "
                f"{new_edges} new citation links.", "success")
        await _enrich(ctx, options, set(new_ids), 0.45, 0.88)

    # ── Delta Impact alerts ──
    ctx.progress("Assessing impact", 0.92)
    papers = {p["id"]: p for p in db.workspace_papers(wid)}
    new_set = set(new_ids)
    alerts: list[DeltaAlert] = [
        DeltaAlert(severity="high", kind="retraction", title="A paper in your map was retracted",
                   detail=f"“{p['title']}” is now flagged as retracted.", paper_id=p["id"])
        for p in retracted
    ]
    for e in db.edges(wid):
        if e["stance"] == "contrasting" and e["src"] in new_set and e["dst"] in papers and (e["confidence"] or 0) >= 0.55:
            target = papers[e["dst"]]
            alerts.append(DeltaAlert(
                severity="high" if target["role"] in ("seed", "manual") else "medium", kind="critique",
                title="New paper critiques work in your map",
                detail=f"“{papers[e['src']]['title']}” disputes “{target['title']}”: {e['evidence'][:240]}",
                paper_id=e["src"],
            ))
    incoming: dict[str, int] = {}
    outgoing: dict[str, int] = {}
    for e in db.edges(wid):
        incoming[e["dst"]] = incoming.get(e["dst"], 0) + 1
        outgoing[e["src"]] = outgoing.get(e["src"], 0) + 1
    this_year = date.today().year
    impact: list[tuple[float, DeltaAlert]] = []
    for pid in new_ids:
        p = papers.get(pid)
        if not p:
            continue
        links = outgoing.get(pid, 0) + incoming.get(pid, 0)
        velocity = db.to_record(p).velocity()
        if links >= 5 or ((p["year"] or 0) >= this_year - 1 and velocity >= 25):
            impact.append((links + velocity / 10.0, DeltaAlert(
                severity="medium", kind="high_impact", title="High-impact new paper",
                detail=f"“{p['title']}” connects to {links} papers in your map" + (f" and is gaining ~{velocity:.0f} citations/year." if velocity >= 5 else "."),
                paper_id=pid,
            )))
    alerts += [alert for _, alert in sorted(impact, key=lambda item: item[0], reverse=True)]
    labels = {c["cluster_id"]: c["label"] for c in db.clusters(wid)}
    for cid in structure["new_clusters"]:
        if cid not in clusters_before:
            alerts.append(DeltaAlert(severity="info", kind="cluster_shift", title="A new cluster emerged",
                                     detail=f"The map now has a distinct theme: “{labels.get(cid, 'Unlabelled')}”."))
    if new_ids:
        try:
            alerts += await study.impact_alerts(ctx, new_ids)
        except LLMError as exc:
            ctx.log(f"Study-relevance check skipped: {exc}", "warn")

    report = _finish(ctx, new_ids, new_edges, alerts)
    ctx.log(f"Update finished. Run cost ${report.cost_usd:.3f} ({report.llm_calls} model calls, {report.cached_calls} from cache).", "success")
    return report


# ───────────────────────────── Single-purpose jobs ─────────────────────────────


async def run_extract(ctx: RunContext, options: dict) -> None:
    from . import config

    ids = options.get("paper_ids")
    only = set(ids) if ids else None
    ctx.progress("Fetching and parsing PDFs", 0.05)
    await pdf_extractor.ingest_pdfs(ctx, _pdf_targets(ctx, len(only) if only else config.load_settings().max_pdf_papers, only))
    ctx.emit({"type": "graph_updated"})
    if not ctx.llm.ready():
        raise PipelineError("Matrix extraction needs an LLM API key. Add one in Settings.")
    ctx.progress("Extracting the comparison matrix", 0.4)
    targets = _matrix_targets(ctx, only, explicit=only is not None)
    if only is None:
        # Explicit "extract missing": cover every paper, abstract-level where no PDF is available.
        rows = ctx.db.matrix_rows(ctx.wid)
        targets = list(dict.fromkeys(targets + [p["id"] for p in ctx.db.workspace_papers(ctx.wid) if p["id"] not in rows]))
    stats = await pdf_extractor.extract_matrix(ctx, targets)
    ctx.log(f"Matrix: {stats['extracted']} rows written, {stats['skipped']} already complete, {stats['failed']} failed.", "success")
    ctx.emit({"type": "matrix_updated"})


async def run_audit(ctx: RunContext, options: dict) -> None:
    ctx.progress("Auditing citation stances", 0.1)
    stats = await graph_auditor.audit_stances(ctx, max_edges=300)
    ctx.log(
        f"Stance audit: {stats['audited']} citations classified ({stats['contrasting']} critical); "
        f"citation sentences found for {stats['contexts_found']} more links.",
        "success" if stats["audited"] else "info",
    )
    ctx.db.export_graphml(ctx.wid)
    ctx.emit({"type": "graph_updated"})


async def run_gaps(ctx: RunContext, options: dict) -> None:
    """The frontier scan: sub-problems, their maturity, and what is still open in each."""
    if not ctx.llm.ready():
        raise PipelineError("The frontier scan needs an LLM API key. Add one in Settings.")
    stats = await frontier.run(ctx)
    ctx.log(
        f"Frontier scan complete: {stats['subproblems']} sub-problems measured, {stats['frontier']} on the frontier, "
        f"{stats['open_aspects']} open aspects left after checking each one against the literature"
        + (f" ({stats['ruled_out']} ruled out as already solved)" if stats["ruled_out"] else "") + ". Pick one to study.",
        "success",
    )


async def run_recheck(ctx: RunContext, options: dict) -> None:
    """Run the checks of a stored frontier scan again, without repeating the scan."""
    if not ctx.llm.ready():
        raise PipelineError("Re-checking gaps needs an LLM API key. Add one in Settings.")
    stats = await frontier.recheck(ctx, everything=bool(options.get("all")))
    weak = stats["thin"] + stats["unchecked"]
    ctx.log(
        f"Re-checked {stats['points']} gaps: {stats['ruled_out']} already solved and ruled out, {stats['narrowed']} narrowed, "
        f"{stats['checked'] - stats['narrowed']} still open as stated."
        + (f" {weak} checks are still weak: the paper indexes returned too little. Add a free OpenAlex key in Settings or try again later." if weak else ""),
        "warn" if weak else "success",
    )
    carried = watch.sync_all_with_scan(ctx)
    if carried:
        ctx.log(f"{carried} of these results concern a gap you are studying; see What's new in that study.")


async def run_explain(ctx: RunContext, options: dict) -> None:
    """Give the gaps of a stored scan a short title and a plain explanation. The scan itself is not touched."""
    if not ctx.llm.ready():
        raise PipelineError("Writing plain summaries needs an LLM API key. Add one in Settings.")
    stats = await frontier_view.explain_stored(ctx)
    if stats["missing"] and not stats["written"]:
        raise PipelineError("The model did not return the summaries. Nothing was changed; try again.")
    ctx.log(
        f"Plain summaries written for {stats['written']} gap{'s' if stats['written'] != 1 else ''}"
        + (" and the field brief." if stats["brief"] else ".")
        + (f" {stats['missing']} could not be written and keep their precise wording." if stats["missing"] else ""),
        "warn" if stats["missing"] else "success",
    )


async def run_merge(ctx: RunContext, options: dict) -> None:
    """Finish a merged workspace: link its papers across the maps it came from, then rank and cluster the whole."""
    stats = await merge.finish(ctx)
    ctx.log(
        f"Merged map ready: {stats['papers']} papers, {stats['links']} citation links"
        + (f" ({stats['new_links']} of them between the merged maps)" if stats["new_links"] else "")
        + f", {stats['clusters']} clusters. Scan the frontier to see what is open across the whole.",
        "success",
    )


async def run_study_plan(ctx: RunContext, options: dict) -> None:
    study_id = options.get("study_id") or ""
    if not ctx.db.get_study(ctx.wid, study_id):
        raise PipelineError("Study not found.")
    count = await study.build_plan(ctx, study_id, fetch=not options.get("skip_extract"))
    ctx.log(f"Reading plan ready: {count} papers.", "success")


async def run_study_notes(ctx: RunContext, options: dict) -> None:
    study_id = options.get("study_id") or ""
    if not ctx.db.get_study(ctx.wid, study_id):
        raise PipelineError("Study not found.")
    if not ctx.llm.ready():
        raise PipelineError("Drafting notes needs an LLM API key. Add one in Settings.")
    count = await study.draft_notes(ctx, study_id, options.get("paper_ids"))
    ctx.log(f"Drafted notes for {count} paper{'s' if count != 1 else ''}.", "success")


async def run_study_watch(ctx: RunContext, options: dict) -> None:
    """What has been published on a study's gap since the last check. One study, or every study that is due."""
    study_id = options.get("study_id") or None
    if study_id and not ctx.db.get_study(ctx.wid, study_id):
        raise PipelineError("Study not found.")
    stats = await watch.run(ctx, study_id)
    if not stats["studies"]:
        ctx.log("No study is due for a check.")
        return
    which = "This gap" if study_id else f"{stats['studies']} stud{'y' if stats['studies'] == 1 else 'ies'}"
    trouble = watch.trouble_text(stats["trouble"])
    if stats["failed"] == stats["studies"]:
        raise PipelineError(f"The check could not reach the paper indexes ({trouble or 'no answer'}). Nothing was changed; try again later.")
    ctx.log(
        f"{which} checked: {stats['screened']} new paper{'s' if stats['screened'] != 1 else ''} read, "
        + (f"{stats['found']} worth your attention." if stats["found"] else "nothing that changes the gap.")
        + (f" {trouble[0].upper()}{trouble[1:]}, so the search was narrower than usual." if trouble else ""),
        "success" if stats["found"] else "info",
    )


async def run_ideas(ctx: RunContext, options: dict) -> None:
    """Ideas on demand for one gap, a sub-problem's strongest gaps, or a study. Each is searched for before it is kept."""
    if not ctx.llm.ready():
        raise PipelineError("Proposing ideas needs an LLM API key. Add one in Settings.")
    try:
        stats = await ideas.run(ctx, options)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc
    trouble = watch.trouble_text(sorted(ctx.notes.get("search_trouble") or []))
    parts = [f"{stats['kept']} kept"]
    if stats["done"]:
        parts.append(f"{stats['done']} dropped because a paper already does them")
    if stats["rejected"]:
        parts.append(f"{stats['rejected']} rejected in review")
    if stats["outranked"]:
        parts.append(f"{stats['outranked']} ranked below the ones shown")
    ctx.log(
        f"{stats['candidates']} ideas proposed, searched for and reviewed: " + ", ".join(parts) + "."
        + (f" {stats['revised']} of the kept ones changed their mechanism to answer the reviewer." if stats["revised"] else "")
        + ("" if stats["reviewed"] else " The review could not be made, so the ideas are shown unreviewed.")
        + (f" The search behind {stats['weak']} of them read too little to say much." if stats["weak"] else "")
        + (f" {trouble[0].upper()}{trouble[1:]}." if trouble else ""),
        "warn" if stats["weak"] or not stats["kept"] or not stats["reviewed"] else "success",
    )


async def run_critique(ctx: RunContext, options: dict) -> None:
    """Stress-test an idea: one the reader typed, or one proposed for a gap (options batch_id + idea_id)."""
    if not ctx.llm.ready():
        raise PipelineError("The stress-test needs an LLM API key. Add one in Settings.")
    stored = ideas.find_idea(ctx.db, ctx.wid, options.get("batch_id") or "", options.get("idea_id") or "") if options.get("idea_id") else None
    if options.get("idea_id") and not stored:
        raise PipelineError("That idea is no longer stored.")
    idea = ideas.idea_as_text(stored[1]) if stored else (options.get("idea") or "").strip()
    if len(idea) < 20:
        raise PipelineError("Describe the idea in at least a sentence or two.")
    # The reviewer is told what the scan already established next to the idea, and reads the papers behind it.
    context, known = ideas.frontier_context(ctx.db, ctx.wid, idea)
    critique = await synthesis_agents.critique_idea(ctx, idea, context=context, known=known, title=stored[1]["title"] if stored else "")
    if stored:
        batch = ctx.db.idea_batch(ctx.wid, stored[0]["id"])
        for item in (batch or {}).get("ideas") or []:
            if item["id"] == stored[1]["id"]:
                item["critique"] = {"id": critique["id"], "verdict": critique["verdict"], "summary": critique["summary"]}
                ctx.db.save_idea_batch(ctx.wid, batch)
                ctx.emit({"type": "ideas_updated"})
    ctx.log(f"Stress-test complete: verdict “{critique['verdict'].replace('_', ' ')}”.", "success")


HANDLERS = {
    "build": run_build,
    "update": run_update,
    "extract": run_extract,
    "audit": run_audit,
    "gaps": run_gaps,
    "recheck": run_recheck,
    "explain": run_explain,
    "ideas": run_ideas,
    "merge": run_merge,
    "critique": run_critique,
    "study_plan": run_study_plan,
    "study_notes": run_study_notes,
    "study_watch": run_study_watch,
}
