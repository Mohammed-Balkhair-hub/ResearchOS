"""Merging workspaces — several maps become one new workspace; the originals are left as they are.

Two maps of neighbouring fields usually share papers and cite across each other. Merged:

  * papers      each paper once. The library stores a paper once however many workspaces hold it,
                and recognises it by DOI, arXiv id, OpenAlex id or its full title, so a preprint and
                its published version are already one record. A paper that several sources hold is
                therefore simply counted once here.
  * what you did  stars, notes and hidden marks survive: a paper is starred if it was starred anywhere,
                hidden only if it was hidden everywhere, and its notes are joined.
  * links       every citation link of the sources, with its audited stance and citing sentence; where
                two sources audited the same link, the more confident verdict is kept. Links *between*
                the sources' papers, which no single map could have, are then derived from the
                reference lists, and the ranking and clusters are computed afresh for the whole.
  * matrix      a paper's extracted row comes along (a row you edited by hand wins, then one read from
                the full text, then the newest), with every source's custom columns.
  * memory      what each source had already searched and judged, so that a later "Check for New
                Papers" pays for nothing twice, and the field word of each source, so that a frontier
                scan of the merged map searches inside all of its fields.

Not carried over: frontier scans, studies, ideas and chats. They were made for one map and stay with
it; the merged workspace is scanned again.
"""

from __future__ import annotations

import json
from collections import defaultdict

from . import graph_auditor
from .db import Database, now_iso
from .runtime import RunContext
from .schemas import WorkspaceConfig

_ROLE_RANK = {"seed": 0, "manual": 1, "neighbor": 2}


def _sources(db: Database, ids: list[str]) -> list[dict]:
    ids = list(dict.fromkeys(ids))
    found = [ws for ws in (db.get_workspace(i) for i in ids) if ws]
    if len(found) != len(ids):
        raise ValueError("One of these workspaces no longer exists.")
    if len(found) < 2:
        raise ValueError("Choose at least two workspaces to merge.")
    return found


def _members(db: Database, ids: list[str]) -> list[dict]:
    """Every paper row of the sources: one per (workspace, paper)."""
    marks = ",".join("?" * len(ids))
    rows = [dict(r) for r in db.query(
        f"SELECT wp.* FROM workspace_papers wp JOIN papers p ON p.id = wp.paper_id WHERE wp.workspace_id IN ({marks})", tuple(ids))]
    order = {wid: n for n, wid in enumerate(ids)}
    return sorted(rows, key=lambda r: order[r["workspace_id"]])  # the sources in the order they were named: joined notes read that way


def preview(db: Database, ids: list[str]) -> dict:
    """What merging these workspaces would give, without doing it."""
    sources = _sources(db, ids)
    ids = [ws["id"] for ws in sources]
    rows = _members(db, ids)
    per_source = {i: sum(1 for r in rows if r["workspace_id"] == i) for i in ids}
    merged = {r["paper_id"] for r in rows}
    return {
        "sources": [{"id": ws["id"], "name": ws["name"], "papers": per_source[ws["id"]]} for ws in sources],
        "papers": len(merged), "duplicates": sum(per_source.values()) - len(merged),
        "suggested_name": " + ".join(ws["name"] for ws in sources)[:120],
        "suggested_query": "; ".join(dict.fromkeys(ws["query"].strip() for ws in sources if ws["query"].strip()))[:2000],
        "not_carried": {
            "scans": sum(1 for ws in sources if db.subproblems(ws["id"])),
            "studies": sum(len(db.list_studies(ws["id"])) for ws in sources),
            "ideas": sum(len(b.get("ideas") or []) for ws in sources for b in db.idea_batches(ws["id"])),
        },
    }


def merge(db: Database, ids: list[str], name: str, query: str, description: str = "") -> str:
    """Create the merged workspace and copy everything that can be copied. Returns its id.
    The links between the sources and the map's structure are computed afterwards (see `finish`)."""
    from . import frontier  # here, not at the top: frontier imports half the package

    sources = _sources(db, ids)
    ids = [ws["id"] for ws in sources]
    rows = _members(db, ids)

    configs = [WorkspaceConfig.model_validate(ws["config"] or {}) for ws in sources]
    columns = {c.key: c for cfg in configs for c in cfg.custom_columns}
    years = [cfg.year_from for cfg in configs]
    anchors = list(dict.fromkeys(a for ws in sources for a in frontier.anchors_of(db, ws["id"])))
    config = WorkspaceConfig(
        max_seeds=max(cfg.max_seeds for cfg in configs), max_nodes=sum(cfg.max_nodes for cfg in configs),
        year_from=None if any(y is None for y in years) else min(y for y in years if y is not None),
        custom_columns=list(columns.values()), anchors=anchors,
    )
    marks = ",".join("?" * len(ids))
    with db.tx():
        wid = db.create_workspace(name.strip()[:120], " ".join(query.split())[:2000], description.strip(), config.model_dump())
        runs = [ws["last_run_at"] for ws in sources if ws.get("last_run_at")]
        db.update_workspace(
            wid, queries=list(dict.fromkeys(q for ws in sources for q in ws.get("queries") or []))[:12],
            # The earliest: an update then looks back far enough for every source, and nothing it finds twice is paid for twice.
            last_run_at=min(runs) if runs else None,
        )

        # ── papers ──
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            groups[r["paper_id"]].append(r)
        for pid, members in groups.items():
            best = max(members, key=lambda r: r["relevance"] if r["relevance"] is not None else -1.0)
            notes = list(dict.fromkeys(n.strip() for n in (r["note"] or "" for r in members) if n.strip()))
            db.execute(
                "INSERT INTO workspace_papers (workspace_id, paper_id, role, relevance, relevance_reason, score, is_new, added_reason, "
                "starred, hidden, note, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (wid, pid, min((r["role"] or "neighbor" for r in members), key=lambda role: _ROLE_RANK.get(role, 2)),
                 best["relevance"], best["relevance_reason"] or "", max(r["score"] or 0.0 for r in members), 0,
                 next((r["added_reason"] for r in members if r["added_reason"]), ""),
                 int(any(r["starred"] for r in members)), int(all(r["hidden"] for r in members)), "\n\n".join(notes),
                 min(r["added_at"] or now_iso() for r in members)),
            )

        # ── what was already searched and judged ──
        seen: dict[str, float | None] = {}
        for r in db.query(f"SELECT paper_id, relevance FROM workspace_seen WHERE workspace_id IN ({marks})", tuple(ids)):
            pid = r["paper_id"]
            seen[pid] = r["relevance"] if seen.get(pid) is None else max(seen[pid], r["relevance"] or 0.0)
        db.mark_seen(wid, list(seen.items()))

        # ── links, with what the audit found on them ──
        links: dict[tuple[str, str], dict] = {}
        for e in db.query(f"SELECT * FROM edges WHERE workspace_id IN ({marks})", tuple(ids)):
            e = dict(e)
            key = (e["src"], e["dst"])
            if key[0] not in groups or key[1] not in groups:
                continue
            held = links.get(key)
            if held is None or (bool(e["stance"]), e["confidence"] or 0.0, len(e["contexts"] or "")) > (bool(held["stance"]), held["confidence"] or 0.0, len(held["contexts"] or "")):
                links[key] = e
        for (src, dst), e in links.items():
            db.execute(
                "INSERT INTO edges (workspace_id, src, dst, is_new, contexts, context_source, stance, confidence, evidence, rationale, audited_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (wid, src, dst, 0, e["contexts"] or "[]", e["context_source"] or "", e["stance"], e["confidence"], e["evidence"] or "", e["rationale"] or "", e["audited_at"]),
            )

        # ── matrix rows ──
        table: dict[str, dict] = {}
        for r in db.query(f"SELECT * FROM matrix_rows WHERE workspace_id IN ({marks})", tuple(ids)):
            r = dict(r)
            pid = r["paper_id"]
            if pid not in groups:
                continue
            data = json.loads(r["data"])
            rank = (bool(data.get("edited")), r["source"] != "abstract", r["extracted_at"] or "")
            held = table.get(pid)
            if held is None or rank > held["rank"]:
                custom = {**((held or {}).get("data", {}).get("custom") or {}), **(data.get("custom") or {})}
                table[pid] = {"rank": rank, "data": {**data, "custom": custom}, "row": r}
            else:  # the weaker row may still answer a custom column the kept one lacks
                held["data"]["custom"] = {**(data.get("custom") or {}), **(held["data"].get("custom") or {})}
        for pid, item in table.items():
            db.execute("INSERT INTO matrix_rows (workspace_id, paper_id, data, source, model, extracted_at) VALUES (?,?,?,?,?,?)",
                       (wid, pid, json.dumps(item["data"]), item["row"]["source"], item["row"]["model"], item["row"]["extracted_at"]))
    return wid


async def finish(ctx: RunContext) -> dict:
    """The part of a merge that needs the whole: citation links between the sources' papers, then
    ranking and clusters for the merged map."""
    db, wid = ctx.db, ctx.wid
    before = len(db.edges(wid))
    ctx.progress("Linking the papers across the merged maps", 0.2)
    crossing = graph_auditor.rebuild_edges(ctx, mark_new=False)
    ctx.progress("Ranking and clustering the merged map", 0.5)
    structure = await graph_auditor.compute_structure(ctx)
    db.export_graphml(wid)
    ctx.emit({"type": "graph_updated"})
    return {"papers": len(db.workspace_papers(wid, include_hidden=True)), "links": before + crossing, "new_links": crossing, "clusters": structure["clusters"]}
