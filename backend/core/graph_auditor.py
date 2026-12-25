"""Modules 2 & 3 — citation graph, ranking, clustering and the stance audit.

Graph    Seeds → 1-hop neighbours (their most-shared references and the papers citing several
         of them) → 2-hop "hubs" (works the whole map keeps citing that are still missing).
         Edges come from stored reference lists, so adding a paper later costs no extra calls.
Ranking  PageRank over the directed citation graph (pure Python; no SciPy in the bundle).
Clusters Louvain on citations + bibliographic coupling. Cluster IDs, colours and labels are
         matched to the previous run so an incremental update does not reshuffle the map.
Stance   For each audited citation the actual citing sentences are located (Semantic Scholar
         contexts when available, otherwise in the citing paper's parsed full text) and
         classified: supporting / contrasting / extending / mentioning.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter, defaultdict

import networkx as nx

from . import discovery, query_builder
from .db import now_iso
from .discovery import SourceUnavailable
from .llm_client import LLMError
from .pdf_extractor import read_markdown
from .runtime import RunContext
from .schemas import LLMClusterLabels, LLMStanceBatch, PaperRecord, normalize_title

# ───────────────────────────── Graph construction ─────────────────────────────


def _oa_index(papers: list[dict]) -> dict[str, str]:
    return {p["openalex_id"]: p["id"] for p in papers if p.get("openalex_id")}


async def expand_graph(ctx: RunContext, max_nodes: int, *, since: str | None = None) -> dict:
    """Grow the workspace around its seeds. In incremental mode (`since`) only forward citations
    published after that date are considered, and nothing already present is re-fetched."""
    db, src, wid = ctx.db, ctx.sources, ctx.wid
    papers = db.workspace_papers(wid, include_hidden=True)
    by_oa = _oa_index(papers)
    seeds = [p for p in papers if p["role"] in ("seed", "manual") and p.get("openalex_id")]
    stats = {"added_refs": 0, "added_citers": 0, "added_hubs": 0, "set_aside": 0}
    if not seeds:
        ctx.log("No seed has an OpenAlex record yet, so the citation graph cannot be expanded.", "warn")
        return stats
    seed_oa = {p["openalex_id"] for p in seeds}
    room = max(0, max_nodes - sum(1 for p in papers if not p["hidden"]))
    is_new = since is not None

    workspace = db.get_workspace(wid) or {}
    queries = workspace.get("queries") or []
    scope = (workspace.get("config") or {}).get("scope") or None

    def on_topic(records: list[PaperRecord]) -> list[PaperRecord]:
        """Drop ubiquitous utility papers (an optimiser, an image-quality metric) that everything cites
        but that say nothing about this subject: enormous citation counts and no subject vocabulary."""
        if not queries or not records:
            return records
        scores = query_builder.lexical_relevance(queries, records)
        return [r for r, score in zip(records, scores) if not (r.citation_count >= 20000 and score < 0.12)]

    def add(rec: PaperRecord, reason: str) -> bool:
        pid = db.upsert_paper(rec)
        added = db.add_to_workspace(wid, pid, "neighbor", ctx.run_id, is_new, reason)
        if added and rec.openalex_id:
            by_oa[rec.openalex_id] = pid
        return added

    try:
        # ── forward: papers that cite the seeds ──
        if since:
            citers = await src.oa_citers(sorted(seed_oa), "publication_date:desc", 200, from_date=since)
        else:
            top, recent = await asyncio.gather(
                src.oa_citers(sorted(seed_oa), "cited_by_count:desc", 200),
                src.oa_citers(sorted(seed_oa), "publication_date:desc", 100),
            )
            citers = top + recent
        scored: dict[str, tuple[float, PaperRecord, int]] = {}
        for rec in citers:
            if not rec.openalex_id or rec.openalex_id in by_oa:
                continue
            overlap = len(seed_oa.intersection(rec.refs))
            if overlap == 0:
                continue
            # Bibliographic coupling to the seed set first, momentum second.
            scored[rec.openalex_id] = (overlap + 0.35 * math.log1p(rec.velocity()), rec, overlap)
        min_overlap = 1 if len(seeds) <= 6 else 2  # must be coupled to at least two seeds to count as on-topic
        ranked = sorted((v for v in scored.values() if v[2] >= min_overlap), key=lambda v: v[0], reverse=True)

        # ── backward: references the seeds share ──
        ref_counts: Counter[str] = Counter()
        if not since:
            for p in seeds:
                ref_counts.update(set(p["refs"]))
        shared = [(oa, n) for oa, n in ref_counts.most_common() if oa not in by_oa and n >= (1 if len(seeds) <= 6 else 2)]

        citer_quota = min(room, 20) if since else room // 2  # an update adds the strongest newcomers, not every citer
        picked = ranked[:citer_quota]
        verdicts: dict[str, discovery.Candidate] = {}
        if scope and ctx.llm.ready() and picked:
            # Citing the map's papers is not being about its topic. Where the direction was read into
            # parts, a citing paper enters only when it is about every required part.
            shortlist = ranked[: citer_quota * 2]
            judged = [discovery.Candidate(db.upsert_paper(rec), rec) for _, rec, _ in shortlist]
            await discovery._triage(ctx, workspace.get("query", ""), judged, scope)
            verdicts = {c.record.openalex_id: c for c in judged if c.relevance is not None and c.record.openalex_id}
            if verdicts:
                db.mark_seen(wid, [(c.paper_id, c.relevance) for c in verdicts.values()])
                picked = [item for item in shortlist if item[1].openalex_id not in verdicts or verdicts[item[1].openalex_id].tier == "core"][:citer_quota]
                stats["set_aside"] = sum(1 for c in verdicts.values() if c.tier != "core")
        for _, rec, overlap in picked:
            if add(rec, f"cites {overlap} seed paper{'s' if overlap != 1 else ''}"):
                stats["added_citers"] += 1
                verdict = verdicts.get(rec.openalex_id)
                if verdict:
                    db.set_wp(wid, by_oa[rec.openalex_id], relevance=verdict.relevance, relevance_reason=verdict.reason)
        ref_quota = max(0, room - stats["added_citers"])
        if shared and ref_quota:
            wanted = dict(shared[: int(ref_quota * 0.8) or ref_quota])
            for rec in on_topic(await src.oa_fetch(list(wanted))):
                n = wanted.get(rec.openalex_id, 0)
                if add(rec, f"cited by {n} seed paper{'s' if n != 1 else ''}"):
                    stats["added_refs"] += 1

        # ── second hop: works the whole map cites that are still missing ──
        if not since:
            papers = db.workspace_papers(wid)
            room_left = max(0, max_nodes - len(papers))
            hub_counts: Counter[str] = Counter()
            for p in papers:
                hub_counts.update(set(p["refs"]))
            threshold = max(3, len(papers) // 12)
            hubs = dict([(oa, n) for oa, n in hub_counts.most_common(60) if oa not in by_oa and n >= threshold][:room_left])
            if hubs:
                for rec in on_topic(await src.oa_fetch(list(hubs))):
                    n = hubs.get(rec.openalex_id, 0)
                    if add(rec, f"foundational: cited by {n} papers in this map"):
                        stats["added_hubs"] += 1
    except SourceUnavailable as exc:
        ctx.log(str(exc), "warn")
    return stats


async def refresh_metadata(ctx: RunContext) -> list[dict]:
    """Re-fetch citation counts / retraction flags for existing nodes and resolve papers that had no
    OpenAlex record yet. Returns papers that became retracted since the last look."""
    db, src = ctx.db, ctx.sources
    papers = db.workspace_papers(ctx.wid, include_hidden=True)
    was_retracted = {p["id"] for p in papers if p["is_retracted"]}
    try:
        for rec in await src.oa_fetch([p["openalex_id"] for p in papers if p["openalex_id"]]):
            db.upsert_paper(rec)
        pending = [p for p in papers if not p["openalex_id"]]
        dois = [p["doi"] or (f"10.48550/arxiv.{p['arxiv_id']}" if p["arxiv_id"] else "") for p in pending]
        if any(dois):
            for rec in await src.oa_by_doi([d for d in dois if d]):
                db.upsert_paper(rec)
    except SourceUnavailable as exc:
        ctx.log(str(exc), "warn")
        return []
    return [p for p in db.workspace_papers(ctx.wid) if p["is_retracted"] and p["id"] not in was_retracted]


def rebuild_edges(ctx: RunContext, mark_new: bool) -> int:
    """Derive citation edges from stored reference lists. Idempotent; returns how many were added."""
    db, wid = ctx.db, ctx.wid
    papers = db.workspace_papers(wid, include_hidden=True)
    by_oa = _oa_index(papers)
    added = 0
    with db.tx():
        for p in papers:
            for ref in p["refs"]:
                target = by_oa.get(ref)
                if target and target != p["id"] and db.add_edge(wid, p["id"], target, ctx.run_id, mark_new):
                    added += 1
        db.prune_edges(wid)
    return added


# ───────────────────────────── Ranking & clustering ─────────────────────────────


def pagerank(nodes: list[str], edges: list[tuple[str, str]], alpha: float = 0.85, iterations: int = 80) -> dict[str, float]:
    """Power-iteration PageRank; rank flows from citing to cited papers."""
    n = len(nodes)
    if n == 0:
        return {}
    out: dict[str, list[str]] = defaultdict(list)
    node_set = set(nodes)
    for s, t in edges:
        if s in node_set and t in node_set:
            out[s].append(t)
    rank = dict.fromkeys(nodes, 1.0 / n)
    for _ in range(iterations):
        dangling = alpha * sum(rank[v] for v in nodes if not out[v]) / n
        nxt = dict.fromkeys(nodes, (1.0 - alpha) / n + dangling)
        for v in nodes:
            targets = out[v]
            if targets:
                share = alpha * rank[v] / len(targets)
                for t in targets:
                    nxt[t] += share
        delta = sum(abs(nxt[v] - rank[v]) for v in nodes)
        rank = nxt
        if delta < 1e-9:
            break
    return rank


_TITLE_STOP = frozenset(
    "a an and are as at be by for from in into is it its of on or that the this to with via using towards toward we our "
    "can do does new novel approach approaches method methods based study analysis learning model models large language "
    "neural network networks deep data paper survey review understanding improving efficient effective general".split()
)


def _keyword_label(titles: list[str]) -> str:
    words: Counter[str] = Counter()
    bigrams: Counter[str] = Counter()
    for title in titles:
        tokens = [t for t in normalize_title(title).split() if len(t) > 2]
        content = [t for t in tokens if t not in _TITLE_STOP]
        words.update(set(content))
        bigrams.update({f"{a} {b}" for a, b in zip(tokens, tokens[1:]) if a not in _TITLE_STOP and b not in _TITLE_STOP})
    best_bigram = next((b for b, n in bigrams.most_common(3) if n >= max(2, len(titles) // 4)), None)
    if best_bigram:
        extra = next((w for w, _ in words.most_common(6) if w not in best_bigram), "")
        return " ".join(x for x in (best_bigram, extra) if x).title()
    return " ".join(w for w, _ in words.most_common(3)).title() or "Unlabelled"


async def compute_structure(ctx: RunContext, incremental: bool = False) -> dict:
    """PageRank + communities.

    Full mode (a build) runs Louvain and matches the result to any previous clusters so IDs,
    colours and labels carry over. Incremental mode (an update, or a manually added paper) never
    re-partitions: existing papers keep their cluster, each new paper joins the cluster it is most
    strongly linked to, and only newcomers that attach to nothing form new clusters. That keeps
    the map stable from one update to the next.
    """
    db, wid = ctx.db, ctx.wid
    papers = db.workspace_papers(wid)
    if not papers:
        return {"clusters": 0, "new_clusters": []}
    ids = [p["id"] for p in papers]
    id_set = set(ids)
    edges = [(e["src"], e["dst"]) for e in db.edges(wid) if e["src"] in id_set and e["dst"] in id_set]

    ranks = pagerank(ids, edges)
    top = max(ranks.values()) or 1.0

    # Undirected similarity graph: direct citation + bibliographic coupling (shared references).
    g = nx.Graph()
    g.add_nodes_from(ids)
    for s, t in edges:
        g.add_edge(s, t, weight=g.get_edge_data(s, t, {}).get("weight", 0.0) + 1.0)
    refsets = {p["id"]: set(p["refs"]) for p in papers if len(p["refs"]) >= 5}
    keys = list(refsets)
    for i, a in enumerate(keys):
        ra = refsets[a]
        for b in keys[i + 1 :]:
            rb = refsets[b]
            inter = len(ra & rb)
            if inter >= 3:
                jaccard = inter / (len(ra) + len(rb) - inter)
                if jaccard >= 0.08:
                    g.add_edge(a, b, weight=g.get_edge_data(a, b, {}).get("weight", 0.0) + 3.0 * jaccard)

    min_size = max(3, len(ids) // 40)
    previous = db.clusters(wid)
    current = {p["id"]: p["cluster"] for p in papers}
    known_clusters = {c["cluster_id"] for c in previous}
    settled = {pid: c for pid, c in current.items() if c is not None and c in known_clusters}
    newcomers = [pid for pid in ids if pid not in settled]
    if incremental and previous and len(newcomers) <= max(12, len(settled) // 2):
        # Propagate from the settled papers outward; a few rounds let chains of newcomers resolve.
        for _ in range(3):
            changed = False
            for pid in sorted(newcomers, key=g.degree, reverse=True):
                if pid in settled:
                    continue
                pull: dict[int, float] = defaultdict(float)
                for nb, attrs in g[pid].items():
                    if nb in settled:
                        pull[settled[nb]] += attrs.get("weight", 1.0)
                if pull:
                    settled[pid] = max(pull, key=pull.get)  # type: ignore[arg-type]
                    changed = True
            if not changed:
                break
        leftover = [pid for pid in newcomers if pid not in settled]
        extra: list[set[str]] = []
        if len(leftover) >= min_size:
            sub = g.subgraph(leftover)
            if sub.number_of_edges():
                extra = [set(c) for c in nx.community.louvain_communities(sub, weight="weight", seed=7) if len(c) >= min_size]
        by_cluster: dict[int, set[str]] = defaultdict(set)
        for pid, cid in settled.items():
            by_cluster[cid].add(pid)
        # Present the carried-over clusters to the matcher exactly as they were, so each maps to itself.
        communities = [by_cluster[c["cluster_id"]] for c in previous if by_cluster.get(c["cluster_id"])] + extra
    else:
        communities = []
        if g.number_of_edges():
            communities = [set(c) for c in nx.community.louvain_communities(g, weight="weight", seed=7, resolution=1.0)]
        communities = sorted((c for c in communities if len(c) >= min_size), key=len, reverse=True)[:10]

    # Match to the previous clusters so IDs, colours and (mostly unchanged) labels persist.
    pairs = []
    for ni, comm in enumerate(communities):
        for old in previous:
            old_members = set(old["members"])
            union = len(comm | old_members)
            if union:
                pairs.append((len(comm & old_members) / union, ni, old["cluster_id"]))
    assigned: dict[int, dict] = {}
    used_old: set[int] = set()
    old_by_id = {c["cluster_id"]: c for c in previous}
    for jaccard, ni, old_id in sorted(pairs, reverse=True):
        if jaccard < 0.25 or ni in assigned or old_id in used_old:
            continue
        assigned[ni] = old_by_id[old_id]
        used_old.add(old_id)
    next_id = max([c["cluster_id"] for c in previous], default=-1) + 1
    used_colors = {assigned[ni]["color_index"] for ni in assigned}
    free_colors = [c for c in range(10) if c not in used_colors]

    clusters: list[dict] = []
    membership: dict[str, int] = {}
    need_label: list[dict] = []
    new_clusters: list[int] = []
    for ni, comm in enumerate(communities):
        ordered = sorted(comm, key=lambda pid: ranks.get(pid, 0.0), reverse=True)
        old = assigned.get(ni)
        if old:
            cid, color = old["cluster_id"], old["color_index"]
            labeled = set(old["labeled_members"] or old["members"])
            stable = bool(old["label"]) and len(comm & labeled) / max(1, len(comm | labeled)) >= 0.6
            cluster = {"cluster_id": cid, "color_index": color, "members": ordered,
                       "label": old["label"] if stable else "", "summary": old["summary"] if stable else "",
                       "labeled_members": old["labeled_members"] if stable else ordered}
        else:
            cid = next_id
            next_id += 1
            color = free_colors.pop(0) if free_colors else cid % 10
            cluster = {"cluster_id": cid, "color_index": color, "members": ordered, "label": "", "summary": "", "labeled_members": ordered}
            if previous:
                new_clusters.append(cid)
        if not cluster["label"]:
            need_label.append(cluster)
        clusters.append(cluster)
        for pid in comm:
            membership[pid] = cluster["cluster_id"]

    titles = {p["id"]: p["title"] for p in papers}
    if need_label:
        for c in need_label:
            c["label"] = _keyword_label([titles[pid] for pid in c["members"][:12]])
        if ctx.llm.ready():
            listing = "\n\n".join(
                f"Cluster {c['cluster_id']} ({len(c['members'])} papers):\n" + "\n".join(f"- {titles[pid]}" for pid in c["members"][:10])
                for c in need_label
            )
            taken = [c["label"] for c in clusters if c not in need_label and c["label"]]
            try:
                result = await ctx.llm.structured(
                    "lite", LLMClusterLabels,
                    "These are clusters from the citation graph of one research area. Name each cluster's theme so the "
                    "names clearly distinguish the clusters from one another (a name must not fit a sibling cluster).\n"
                    + (f"Names already used by other clusters, do not repeat them: {', '.join(taken)}\n" if taken else "")
                    + "\n" + listing,
                    system="You are a senior researcher organising a literature map.",
                    purpose="cluster_labels", ctx=ctx.billing, max_tokens=2000,
                )
                by_id = {c["cluster_id"]: c for c in need_label}
                for item in result.clusters:
                    if item.id in by_id and item.label.strip():
                        by_id[item.id]["label"] = item.label.strip().rstrip(".")
                        by_id[item.id]["summary"] = item.summary.strip()
            except LLMError as exc:
                ctx.log(f"Cluster naming fell back to keywords: {exc}", "warn")

    with db.tx():
        for pid in ids:
            db.set_wp(wid, pid, pagerank=ranks.get(pid, 0.0) / top, cluster=membership.get(pid))
        db.replace_clusters(wid, clusters)
    return {"clusters": len(clusters), "new_clusters": new_clusters}


# ───────────────────────────── Stance audit ─────────────────────────────

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[(])")
_REF_HEADING = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:\d+\.?\s*)?(references|bibliography|works cited|literature cited)\s*(?:\*\*|__)?\s*$",
    re.I | re.M,
)


_DOT = "\u2024"  # one-dot leader, stands in for an abbreviation's full stop while splitting sentences


def _plain(body: str) -> str:
    """Strip Markdown noise that would otherwise leak into quoted citation sentences."""
    body = re.sub(r"^\s{0,3}#{1,6}\s.*$", " ", body, flags=re.M)  # headings
    body = re.sub(r"</?(?:sup|sub)>", "", body)
    body = re.sub(r"\[(\d[\d\s,;–—-]*)\]\([^)]*\)", r"[\1]", body)  # linked numeric citations keep their brackets
    body = re.sub(r"\[([^\]]+)\]\((?:https?://|#)[^)]*\)", r"\1", body)  # other links → their text
    body = re.sub(r"[*_]{1,3}([^*_\n]+)[*_]{1,3}", r"\1", body)  # emphasis
    # Abbreviation dots must not end a sentence ("Vaswani et al. (2017) showed…"): park them as U+2024.
    body = re.sub(r"\b(et al|e\.g|i\.e|cf|Fig|Figs|Eq|Eqs|Sec|Tab|vs|resp|approx)\.", lambda m: m.group(1) + _DOT, body)
    return re.sub(r"\s+", " ", body)


def _split_references(markdown: str) -> tuple[str, str]:
    matches = list(_REF_HEADING.finditer(markdown))
    if not matches:
        return markdown, ""
    cut = matches[-1].start()
    if cut < len(markdown) * 0.3:  # a "References" heading this early is not the bibliography
        return markdown, ""
    return markdown[:cut], markdown[cut:]


def _numbers_in_bracket(content: str) -> set[int]:
    out: set[int] = set()
    for part in re.split(r"[,;]", content):
        part = part.strip()
        if m := re.fullmatch(r"(\d{1,3})\s*[-–—]\s*(\d{1,3})", part):
            lo, hi = int(m.group(1)), int(m.group(2))
            if 0 < hi - lo <= 30:
                out.update(range(lo, hi + 1))
        elif part.isdigit():
            out.add(int(part))
    return out


def find_citation_contexts(markdown: str, cited: dict, limit: int = 3) -> list[str]:
    """Sentences in a citing paper's full text that cite `cited`.

    Handles numeric styles ([12], [3, 12-15]) by locating the bibliography entry by title, and
    author-year styles (Vaswani et al., 2017) from the cited paper's metadata.
    """
    body, refs = _split_references(markdown)
    title_norm = normalize_title(cited.get("title") or "")
    title_key = " ".join(title_norm.split()[:6])
    number: int | None = None
    if refs and len(title_key) >= 15:
        entries = re.split(r"\n(?=\s*(?:\[\d{1,3}\]|\d{1,3}\.\s|\(\d{1,3}\)\s))", refs)
        for entry in entries:
            if title_key in normalize_title(entry):
                if m := re.match(r"\s*(?:\[(\d{1,3})\]|(\d{1,3})\.\s|\((\d{1,3})\)\s)", entry):
                    number = int(next(g for g in m.groups() if g))
                break

    authors = cited.get("authors") or []
    surname = authors[0].split()[-1] if authors and authors[0].split() else ""
    year = cited.get("year")
    author_year = None
    if len(surname) >= 3 and year:
        years = "|".join(str(y) for y in (year - 1, year, year + 1))  # preprint vs. published year
        # "Vaswani et al., 2017" · "Olshausen & Field (1997)" · "(Bricken, 2023a)"
        author_year = re.compile(
            rf"\b{re.escape(surname)}(?:\s+et\s+al[.{_DOT}]?|\s+(?:and|&)\s+[A-Z][\w'’\-]+)?\s*,?\s*[(\[]?\s*(?:{years})[a-z]?\b"
        )

    contexts: list[str] = []
    sentences = _SENTENCE_SPLIT.split(_plain(body))
    for i, sentence in enumerate(sentences):
        hit = False
        if number is not None:
            for bracket in re.findall(r"\[([\d\s,;–—-]{1,40})\]", sentence):
                if number in _numbers_in_bracket(bracket):
                    hit = True
                    break
        if not hit and author_year is not None and author_year.search(sentence):
            hit = True
        if not hit:
            continue
        text = sentence.strip()
        if len(text) < 80 and i > 0:  # a short sentence rarely carries the claim on its own
            text = f"{sentences[i - 1].strip()} {text}"
        text = text.replace(_DOT, ".")[:600]
        if len(text) >= 40 and text not in contexts:
            contexts.append(text)
        if len(contexts) >= limit:
            break
    return contexts


_CUES = {
    "contrasting": ("however", "in contrast", "unlike", "fail", "limitation", "does not", "do not", "cannot", "contrary", "whereas",
                    "problematic", "overestimat", "outperform", "struggle", "suffer", "challenge the", "question"),
    "supporting": ("consistent with", "in line with", "confirm", "as shown by", "corroborat", "agree with", "validat", "replicat"),
    "extending": ("extend", "build on", "builds on", "building on", "based on", "following", "inspired by", "we adopt", "we use",
                  "generaliz", "adapt", "improve upon", "variant of"),
}


def _heuristic_stance(contexts: list[str]) -> tuple[str, float]:
    text = " ".join(contexts).lower()
    for stance in ("contrasting", "supporting", "extending"):
        if any(cue in text for cue in _CUES[stance]):
            return stance, 0.4
    return "mentioning", 0.35


async def gather_contexts(ctx: RunContext, max_s2_targets: int = 12) -> int:
    """Attach citation sentences to edges that have none yet. Returns the number of edges enriched."""
    db, wid = ctx.db, ctx.wid
    papers = {p["id"]: p for p in db.workspace_papers(wid)}
    edges = [e for e in db.edges(wid) if e["src"] in papers and e["dst"] in papers]
    missing = {(e["src"], e["dst"]) for e in edges if not e["contexts"]}
    if not missing:
        return 0
    enriched = 0

    # 1) Full text of the citing paper, when we have parsed it (free, local).
    by_src: dict[str, list[str]] = defaultdict(list)
    for src, dst in missing:
        by_src[src].append(dst)
    for src, targets in by_src.items():
        markdown = read_markdown(src) if papers[src]["pdf_status"] == "parsed" else ""
        if not markdown:
            continue
        for dst in targets:
            found = find_citation_contexts(markdown, papers[dst])
            if found:
                db.set_edge(wid, src, dst, contexts=found, context_source="fulltext")
                missing.discard((src, dst))
                enriched += 1

    # 2) Semantic Scholar citation contexts for the most-cited targets (skipped when rate-limited).
    if missing and not ctx.sources.s2_disabled:
        indegree = Counter(dst for _, dst in missing)
        for dst, _ in indegree.most_common(max_s2_targets):
            if ctx.sources.s2_disabled:
                break
            for item in await ctx.sources.s2_citation_contexts(papers[dst]):
                citing_id = next((pid for alias in item["citing"].aliases() if (pid := db.find_paper(alias))), None)
                if not citing_id or citing_id not in papers or citing_id == dst:
                    continue
                db.add_edge(wid, citing_id, dst, ctx.run_id, False)  # S2 may know a citation OpenAlex missed
                if (citing_id, dst) in missing or not any(e["src"] == citing_id and e["dst"] == dst for e in edges):
                    db.set_edge(wid, citing_id, dst, contexts=item["contexts"], context_source="semantic_scholar")
                    missing.discard((citing_id, dst))
                    enriched += 1
    return enriched


async def audit_stances(ctx: RunContext, max_edges: int = 160) -> dict:
    """Classify every edge that has citation sentences but no verdict yet."""
    db, wid = ctx.db, ctx.wid
    enriched = await gather_contexts(ctx)
    papers = {p["id"]: p for p in db.workspace_papers(wid)}
    pending = [e for e in db.edges(wid) if e["contexts"] and not e["stance"] and e["src"] in papers and e["dst"] in papers]
    # Citations of important papers first; new edges ahead of old ones.
    pending.sort(key=lambda e: (e["is_new"], papers[e["dst"]]["pagerank"] or 0.0), reverse=True)
    pending = pending[:max_edges]
    stats = {"contexts_found": enriched, "audited": 0, "contrasting": 0}
    if not pending:
        return stats

    def save(edge: dict, stance: str, confidence: float, rationale: str) -> None:
        db.set_edge(wid, edge["src"], edge["dst"], stance=stance, confidence=round(confidence, 2),
                    evidence=edge["contexts"][0][:600], rationale=rationale, audited_at=now_iso())
        stats["audited"] += 1
        if stance == "contrasting":
            stats["contrasting"] += 1

    if not ctx.llm.ready():
        for e in pending:
            stance, conf = _heuristic_stance(e["contexts"])
            save(e, stance, conf, "Keyword heuristic (no LLM configured) — treat as a hint.")
        return stats

    batches = [pending[i : i + 8] for i in range(0, len(pending), 8)]

    async def run(batch: list[dict]) -> None:
        blocks = []
        for i, e in enumerate(batch):
            cited, citing = papers[e["dst"]], papers[e["src"]]
            gist = (cited.get("tldr") or cited.get("abstract") or "")[:320]
            quotes = "\n".join(f'  "{c[:500]}"' for c in e["contexts"][:3])
            blocks.append(
                f"[{i + 1}] CITED: {cited['title']} ({cited.get('year') or 'n.d.'})\n    gist: {gist or 'n/a'}\n"
                f"    CITING: {citing['title']} ({citing.get('year') or 'n.d.'})\n    citing sentences:\n{quotes}"
            )
        try:
            result = await ctx.llm.structured(
                "lite", LLMStanceBatch,
                "For each numbered citation, decide how the CITING paper treats the CITED paper, judging only from the "
                "quoted citing sentences.\n"
                "- supporting: confirms, replicates or relies on the cited result as correct\n"
                "- contrasting: disputes it, reports it failing, contradicts it, or names a specific flaw or limitation of it\n"
                "- extending: builds on, modifies or generalises the cited method or result\n"
                "- mentioning: background or related-work mention with no evaluation\n"
                "Merely outperforming a baseline is 'extending' unless the text criticises it. When unsure, choose "
                "'mentioning' with low confidence.\n\n" + "\n\n".join(blocks),
                system="You audit citations the way Scite does: precise, conservative, grounded in the quoted text only.",
                purpose="stance_audit", ctx=ctx.billing, max_tokens=2500,
            )
        except LLMError as exc:
            ctx.log(f"Stance batch failed: {exc}", "warn")
            return
        for item in result.items:
            if 1 <= item.n <= len(batch):
                save(batch[item.n - 1], item.stance, item.confidence, item.rationale)

    await asyncio.gather(*(run(b) for b in batches))
    return stats
