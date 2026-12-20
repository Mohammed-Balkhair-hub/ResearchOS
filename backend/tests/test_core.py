"""Offline tests: no network, no API keys.

Run from the repository root:   .venv/bin/python -m pytest backend/tests -q
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

_tmp = tempfile.mkdtemp(prefix="researchos-test-")
os.environ["RESEARCHOS_DATA_DIR"] = _tmp

from core import config, frontier, graph_auditor, pdf_extractor, pipeline, query_builder  # noqa: E402
from core.db import Database  # noqa: E402
from core.llm_client import LLMClient, LLMError, _Reply, extract_json  # noqa: E402
from core.runtime import RunContext  # noqa: E402
from core.schemas import LLMTriage, PaperRecord, clean_arxiv_id, clean_doi  # noqa: E402
from fake_llm import FakeLLM  # noqa: E402


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "test.sqlite3")
    yield database
    database.close()


# ───────────────────────────── identifiers & dedup ─────────────────────────────


def test_identifier_cleaning():
    assert clean_doi("https://doi.org/10.48550/arXiv.2309.08600") == "10.48550/arxiv.2309.08600"
    assert clean_doi("not a doi") == ""
    assert clean_arxiv_id("https://arxiv.org/abs/2309.08600v3") == "2309.08600"
    assert clean_arxiv_id("arXiv:2309.08600") == "2309.08600"
    assert clean_arxiv_id("10.48550/arxiv.2309.08600") == "2309.08600"
    assert clean_arxiv_id("hep-th/9901001") == "hep-th/9901001"
    assert clean_arxiv_id("some title") == ""


def test_same_paper_from_three_sources_is_stored_once(db):
    arxiv = PaperRecord(title="Sparse Autoencoders Find Highly Interpretable Features in Language Models", arxiv_id="2309.08600", source="arxiv")
    openalex = PaperRecord(title="Sparse Autoencoders Find Highly Interpretable Features in Language Models", doi="10.48550/arxiv.2309.08600",
                           openalex_id="W1", citation_count=900, refs=["W7", "W8"], abstract="A longer abstract text.", source="openalex")
    s2 = PaperRecord(title="Sparse autoencoders find highly interpretable features in language models.", s2_id="abc", citation_count=950)
    a, b, c = db.upsert_paper(arxiv), db.upsert_paper(openalex), db.upsert_paper(s2)
    assert a == b == c
    stored = db.get_paper(a)
    assert stored["openalex_id"] == "W1" and stored["arxiv_id"] == "2309.08600" and stored["s2_id"] == "abc"
    assert stored["citation_count"] == 950 and stored["refs"] == ["W7", "W8"] and stored["abstract"].startswith("A longer")
    assert db.one("SELECT COUNT(*) FROM papers")[0] == 1


def test_two_records_linked_later_are_merged(db):
    wid = db.create_workspace("w", "q", "", {})
    preprint = db.upsert_paper(PaperRecord(title="A", arxiv_id="2401.00001"))
    published = db.upsert_paper(PaperRecord(title="B", doi="10.1000/xyz"))
    assert preprint != published
    db.add_to_workspace(wid, preprint, "seed", "r1", False)
    db.add_to_workspace(wid, published, "neighbor", "r1", False)
    merged = db.upsert_paper(PaperRecord(title="A", arxiv_id="2401.00001", doi="10.1000/xyz"))
    assert merged in (preprint, published)
    assert db.one("SELECT COUNT(*) FROM papers")[0] == 1
    assert len(db.workspace_papers(wid)) == 1


# ───────────────────────────── ranking & text utilities ─────────────────────────────


def test_pagerank_ranks_the_most_cited_paper_first():
    nodes = ["a", "b", "c", "d"]
    ranks = graph_auditor.pagerank(nodes, [("b", "a"), ("c", "a"), ("d", "a"), ("d", "b")])
    assert max(ranks, key=ranks.get) == "a"
    assert abs(sum(ranks.values()) - 1.0) < 1e-6


def test_citation_sentences_numeric_and_author_year():
    cited = {"title": "Attention Is All You Need", "authors": ["Ashish Vaswani", "Noam Shazeer"], "year": 2017}
    numeric = (
        "# Intro\n\nRecurrent models were dominant for years. The Transformer [3, 12-14] removed recurrence entirely and "
        "changed the field. Other work [5] is unrelated.\n\n## References\n\n[1] Someone. Something else. 2015.\n"
        "[12] A. Vaswani et al. Attention is all you need. NeurIPS, 2017.\n[13] Other. Paper. 2018.\n"
    )
    found = graph_auditor.find_citation_contexts(numeric, cited)
    assert len(found) == 1 and "removed recurrence" in found[0]

    author_year = (
        "# Intro\n\nHowever, self-attention scales quadratically, which Vaswani et al. (2017) did not address in their "
        "original formulation. Later work (Shazeer, 2019) differs.\n\n**References**\n\nVaswani, A. et al. (2017). Attention is all you need.\n"
    )
    found = graph_auditor.find_citation_contexts(author_year, cited)
    assert len(found) == 1 and "scales quadratically" in found[0]
    assert graph_auditor._heuristic_stance(found)[0] == "contrasting"
    assert graph_auditor.find_citation_contexts("# Intro\n\nNothing cites it here.\n", cited) == []


def test_chunking_keeps_sections_and_body_drops_references():
    md = "# Title\n\nIntro text " + "word " * 80 + "\n\n## Method\n\n" + "step " * 900 + "\n\n## References\n\n[1] A ref entry that is long enough to be a chunk of its own, 2020.\n"
    chunks = pdf_extractor.chunk_markdown(md)
    sections = [s for s, _ in chunks]
    assert sections[0] == "Title" and "Method" in sections and sections[-1] == "References"
    assert all(len(text) <= pdf_extractor.CHUNK_CHARS * 2 + 10 for _, text in chunks)
    body, trimmed = pdf_extractor.body_text(md)
    assert "A ref entry" not in body and not trimmed
    assert pdf_extractor.clean_markdown("a <!-- Start of picture text --> junk <!-- End of picture text --> b<br>c") .split() == ["a", "b", "c"]


def test_extract_json_tolerates_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! Here it is: {"a": {"b": [1, 2]}} hope that helps') == {"a": {"b": [1, 2]}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_fulltext_search_is_scoped_and_ranked(db):
    p1 = db.upsert_paper(PaperRecord(title="Paper one about dictionaries and features", doi="10.1/one"))
    p2 = db.upsert_paper(PaperRecord(title="Paper two about something unrelated entirely", doi="10.1/two"))
    db.replace_chunks(p1, [("Method", "We train a sparse autoencoder with a TopK activation."), ("Results", "Dead latents fall below one percent.")])
    db.replace_chunks(p2, [("Method", "A sparse autoencoder is mentioned once here.")])
    hits = db.search_chunks([p1], "TopK sparse autoencoder dead latents", k=5)
    assert hits and {h["paper_id"] for h in hits} == {p1}
    assert db.search_chunks([p1, p2], "the of and", k=5) == []


# ───────────────────────────── settings & LLM client ─────────────────────────────


def test_settings_secrets_are_masked_and_preserved():
    config.reset_cache()
    config.update_settings({"provider": "anthropic", "api_keys": {"anthropic": "sk-ant-secret-1234"}, "models": {"lite": "claude-haiku-5-5"}})
    public = config.public_settings(config.load_settings())
    assert public["api_keys"]["anthropic"] == "••••1234" and "secret" not in public
    # Echoing the masked value back (what the UI does for untouched fields) must not overwrite the key.
    config.update_settings({"api_keys": {"anthropic": public["api_keys"]["anthropic"]}, "run_budget_usd": 1.5})
    assert config.load_settings().api_keys["anthropic"] == "sk-ant-secret-1234"
    config.update_settings({"api_keys": {"anthropic": ""}})
    assert config.load_settings().api_keys["anthropic"] == ""
    token = config.session_token(config.load_settings())
    assert config.token_valid(config.load_settings(), token)
    config.update_settings({"lan_pin": "4821"})
    assert not config.token_valid(config.load_settings(), token)  # changing the PIN revokes paired devices


def test_prices_resolve_by_longest_prefix():
    assert config.price_for("claude-opus-5-5") == (4.0, 20.0)
    assert config.price_for("claude-opus-5") == (5.0, 25.0)
    assert config.price_for("anthropic/claude-haiku-5-5") == (0.10, 0.50)
    assert config.price_for("gpt-5.4-mini-2026-03-01") == (0.75, 4.50)
    assert config.price_for("totally-unknown-model") is None


class _FlakyLLM(LLMClient):
    """Returns invalid JSON once, then a valid reply; counts provider calls."""

    def __init__(self, db):
        super().__init__(db)
        self.n = 0

    def _resolve(self, tier):
        return "anthropic", "claude-haiku-5-5", "k"

    async def _anthropic(self, model, key, system, prompt, max_tokens, schema):
        self.n += 1
        if self.n == 1:
            return _Reply('{"items": [{"n": "one"}]}', 1000, 50, model)
        assert "previous reply was rejected" in prompt
        return _Reply('Here you go:\n```json\n{"items": [{"n": 1, "score": 14, "reason": "x"}]}\n```', 1000, 50, model)


def test_structured_output_retries_then_caches_and_bills(db):
    llm = _FlakyLLM(db)

    async def go():
        first = await llm.structured("lite", LLMTriage, "Score these", purpose="t")
        second = await llm.structured("lite", LLMTriage, "Score these", purpose="t")
        return first, second

    first, second = asyncio.run(go())
    assert first.items[0].score == 10  # clamped from 14
    assert second == first and llm.n == 2  # the third request never reached the provider
    rows = db.query("SELECT cached, cost_usd, input_tokens FROM llm_calls ORDER BY id")
    assert [r["cached"] for r in rows] == [0, 0, 1]
    assert rows[0]["cost_usd"] == pytest.approx((1000 * 0.10 + 50 * 0.50) / 1e6)
    assert rows[2]["cost_usd"] == 0


def test_run_budget_stops_further_calls(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0.00015})
    llm = FakeLLM(db)  # each stub call "costs" $0.0001
    from core.llm_client import BudgetExceeded, LLMContext

    async def go():
        ctx = LLMContext("w", "run1")
        await llm.structured("lite", LLMTriage, "[1] a", purpose="t", ctx=ctx)
        await llm.structured("lite", LLMTriage, "[1] b", purpose="t", ctx=ctx)
        with pytest.raises(BudgetExceeded):
            await llm.structured("lite", LLMTriage, "[1] c", purpose="t", ctx=ctx)

    asyncio.run(go())
    config.update_settings({"run_budget_usd": 2.0})


# ───────────────────────────── pipeline: build, then incremental update ─────────────────────────────


class FakeSources:
    """A tiny synthetic corpus with two topical communities and realistic reference structure."""

    def __init__(self) -> None:
        self.s2_disabled, self.oa_disabled, self.oa_remaining_usd, self.oa_calls = True, False, 1.0, 0
        self.http = None
        self.search_calls = 0
        self.queries_seen: list[str] = []
        self.arxiv_enabled = False
        self.corpus: dict[str, PaperRecord] = {}
        for group, topic in enumerate(("sparse autoencoders interpretability", "circuit discovery attribution")):
            for i in range(20):
                n = group * 100 + i + 1
                refs = [f"W{group * 100 + j + 1}" for j in range(max(0, i - 6), i)]
                self.corpus[f"W{n}"] = PaperRecord(
                    title=f"{topic.title()} study number {n} with a sufficiently long title", abstract=f"We study {topic} in depth and report detailed experiments, ablations and comparisons for paper {n}.",
                    year=2020 + i // 5, pub_date=f"{2020 + i // 5}-03-01", openalex_id=f"W{n}", doi=f"10.1/p{n}",
                    authors=[f"Author{n} Surname{n}", "Co Author"], citation_count=200 - i * 5,
                    counts_by_year={2025: 30 - i, 2026: 40 - i}, refs=refs, source="openalex",
                )

    def add_new(self, n: int, cites: list[str]) -> None:
        today = date.today().isoformat()
        self.corpus[f"W{n}"] = PaperRecord(
            title=f"Sparse Autoencoders Interpretability brand new result {n} with a long title", abstract="A new result on sparse autoencoders interpretability, with experiments that revisit earlier findings in detail.",
            year=date.today().year, pub_date=today, openalex_id=f"W{n}", doi=f"10.1/p{n}", authors=[f"New{n} Person{n}"],
            citation_count=3, counts_by_year={date.today().year: 3}, refs=cites, source="openalex",
        )

    async def aclose(self): ...

    def _match(self, query, any_term):
        """Like the real engines: every query word must occur, unless any-word matching is requested."""
        words = set(query_builder.tokenize(query)) - {"or"}
        hits = []
        for r in self.corpus.values():
            text = set(query_builder.tokenize(f"{r.title} {r.abstract}"))
            if (words & text) if any_term else (words <= text):
                hits.append((len(words & text), r))
        return [r for _, r in sorted(hits, key=lambda h: -h[0])]

    async def oa_search(self, query, per_page=25, from_date=None, year_from=None, any_term=False):
        self.search_calls += 1
        self.queries_seen.append(query)
        return [r for r in self._match(query, any_term) if not from_date or r.pub_date >= from_date][:per_page]

    async def arxiv_search(self, query, max_results=25, newest_first=False, any_term=False):
        return self._match(query, any_term)[:max_results] if self.arxiv_enabled else []

    async def s2_search(self, *a, **k):
        return []

    async def s2_citation_contexts(self, *a, **k):
        return []

    async def oa_year_counts(self, query):
        hits = self._match(query, False)
        by_year: dict[int, int] = {}
        for r in hits:
            by_year[r.year] = by_year.get(r.year, 0) + 1
        return len(hits), by_year

    async def oa_fetch(self, ids):
        return [self.corpus[i] for i in ids if i in self.corpus]

    async def oa_by_doi(self, dois):
        return [r for r in self.corpus.values() if r.doi in dois]

    async def oa_citers(self, ids, sort, limit=200, from_date=None):
        wanted = set(ids)
        return [r for r in self.corpus.values() if wanted & set(r.refs) and (not from_date or r.pub_date >= from_date)][:limit]


def _ctx(db, llm, sources, wid, kind):
    events: list[dict] = []
    ctx = RunContext(db=db, llm=llm, sources=sources, wid=wid, run_id=db.start_run(wid, kind), kind=kind,
                     emit=events.append, set_progress=lambda stage, fraction: None)
    return ctx, events


def test_build_then_incremental_update_does_no_duplicate_work(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 10, "max_nodes": 30})

    # ── build ──
    ctx, events = _ctx(db, llm, sources, wid, "build")
    report = asyncio.run(pipeline.run_build(ctx, {"skip_audit": True}))
    papers = db.workspace_papers(wid)
    assert 10 < len(papers) <= 30 and report.new_papers == []
    assert sum(p["role"] == "seed" for p in papers) == 10
    assert len(db.edges(wid)) > 20 and all(e["src"] != e["dst"] for e in db.edges(wid))
    clusters = db.clusters(wid)
    assert clusters and all(c["label"].startswith("Synthetic Theme") for c in clusters)
    assert max(p["pagerank"] for p in papers) == pytest.approx(1.0)
    assert len(db.matrix_rows(wid)) == 10  # abstract-level rows for the seeds
    assert any(e["type"] == "graph_updated" for e in events)
    assert (config.graphs_dir() / f"{wid}.graphml").exists()
    baseline = {k: llm.calls.count(k) for k in ("abstract_triage", "matrix_extraction", "cluster_labels")}
    cluster_of = {p["id"]: p["cluster"] for p in papers}
    colors = {c["cluster_id"]: c["color_index"] for c in clusters}

    # ── update with nothing new: no paid work at all ──
    db.update_workspace(wid, last_run_at=(date.today() - timedelta(days=1)).isoformat())
    ctx, _ = _ctx(db, llm, sources, wid, "update")
    report = asyncio.run(pipeline.run_update(ctx, {"skip_audit": True}))
    assert report.new_papers == [] and report.kind == "update"
    assert {k: llm.calls.count(k) for k in baseline} == baseline
    assert len(db.workspace_papers(wid)) == len(papers)

    # ── three new papers appear ──
    seed_oa = [p["openalex_id"] for p in papers if p["role"] == "seed"]
    for n in (901, 902, 903):
        sources.add_new(n, seed_oa[:4])
    ctx, _ = _ctx(db, llm, sources, wid, "update")
    report = asyncio.run(pipeline.run_update(ctx, {"skip_audit": True}))
    new_titles = {p.title for p in report.new_papers}
    assert len(new_titles) == 3 and all("brand new result" in t for t in new_titles)
    after = db.workspace_papers(wid)
    assert sum(p["is_new"] for p in after) == 3 and report.new_edges >= 12
    assert any(a.kind == "gap_overlap" for a in report.alerts) is False  # no gaps saved yet, so nothing to overlap
    assert llm.calls.count("abstract_triage") == baseline["abstract_triage"] + 1  # only the new abstracts were judged
    assert llm.calls.count("matrix_extraction") == baseline["matrix_extraction"] + 3  # only the new papers were extracted
    # Existing papers keep their cluster, and clusters keep their colour.
    kept = [p for p in after if p["id"] in cluster_of and cluster_of[p["id"]] is not None]
    assert all(p["cluster"] == cluster_of[p["id"]] for p in kept)  # an update never re-partitions the map
    assert all(p["cluster"] is not None for p in after if p["is_new"])  # newcomers join the cluster they cite
    assert all(colors.get(c["cluster_id"], c["color_index"]) == c["color_index"] for c in db.clusters(wid))

    # ── running the update again finds nothing and re-judges nothing ──
    calls_before = len(llm.calls)
    ctx, _ = _ctx(db, llm, sources, wid, "update")
    report = asyncio.run(pipeline.run_update(ctx, {"skip_audit": True}))
    assert report.new_papers == [] and len(llm.calls) == calls_before
    config.update_settings({"run_budget_usd": 2.0, "max_pdf_papers": 20})


def test_gaps_and_critique_produce_valid_records(db):
    config.reset_cache()
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))

    ctx, events = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    # The field was decomposed, each sub-problem measured, and only some declared frontier.
    subs = db.subproblems(wid)
    assert len(subs) == 3 and all(s["is_frontier"] for s in subs)  # none is saturated, all have open aspects
    assert all(s["stage"] in ("emerging", "growing", "maturing", "saturated") and 0 <= s["maturity"] <= 1 for s in subs)
    assert all(s["open"] and s["key_papers"] for s in subs if s["is_frontier"])
    assert [s["frontier_score"] for s in subs] == sorted((s["frontier_score"] for s in subs), reverse=True)
    # Every proposed gap went through the refutation loop; none is shown unverified.
    gaps = db.gaps(wid)
    assert len(gaps) == 6 and all(g["verification"] and g["subproblem"]["name"].startswith("Synthetic Sub-Problem") for g in gaps)
    ruled_out = [g for g in gaps if g["status"] == "ruled_out"]
    kept = [g for g in gaps if g["status"] == "new"]
    assert len(ruled_out) == 3 and len(kept) == 3
    for g in ruled_out:  # killed by a specific paper, and that paper is on record
        assert g["verification"]["status"] == "ruled_out" and g["verification"]["solved_by"]["title"]
        assert g["novelty_check"]["verdict"] == "likely_addressed"
    for g in kept:  # partly solved → narrowed to the residual, then checked again
        v = g["verification"]
        assert v["status"] == "refined" and "narrowed" in g["claim"] and "NARROW" in g["original_claim"]
        assert [r["verdict"] for r in v["rounds"]] == ["partially_solved", "open"] and v["screened"] > 0
        assert g["novelty_check"]["verdict"] == "partially_addressed" and g["novelty_check"]["prior_work"]
    assert db.workspace_stats(wid)["gaps"] == 3  # ruled-out candidates are not counted as gaps
    assert {"type": "gaps_updated"} in events
    assert {"frontier_decompose", "frontier_assess", "frontier_claims", "frontier_verify"} <= set(llm.calls)

    ctx, events = _ctx(db, llm, sources, wid, "critique")
    asyncio.run(pipeline.run_critique(ctx, {"idea": "Train sparse autoencoders on diffusion models and compare features across timesteps."}))
    critique = db.critiques(wid)[0]
    assert critique["verdict"] == "needs_work" and critique["closest_prior_work"] and critique["queries_used"]
    assert any(e["type"] == "critique_done" for e in events)
    with pytest.raises(pipeline.PipelineError):
        asyncio.run(pipeline.run_critique(ctx, {"idea": "too short"}))


def test_maturity_separates_an_exploding_young_topic_from_a_settled_one():
    today = date(2026, 12, 20)
    young = frontier.maturity_profile(1190, {2023: 4, 2024: 85, 2025: 323, 2026: 775}, surveys=0, today=today)
    settled = frontier.maturity_profile(42000, {y: 3000 for y in range(2012, 2027)}, surveys=5, crowded=True, today=today)
    tiny = frontier.maturity_profile(3, {2026: 3}, surveys=0, today=today)
    assert young["stage"] in ("emerging", "growing") and young["momentum"] > 0.8 and young["growth"] > 10
    assert settled["stage"] == "saturated" and settled["momentum"] < 0.05 and settled["age_years"] >= 10
    assert young["maturity"] < settled["maturity"]
    # A young accelerating field with open aspects outranks a settled one; a near-empty one is discounted.
    assert frontier.frontier_score(young, 3, 1190) > frontier.frontier_score(settled, 3, 42000)
    assert frontier.frontier_score(tiny, 3, 3) < frontier.frontier_score(young, 3, 1190)
    # Mid-year, the running year is scaled up rather than read as a collapse.
    march = frontier.maturity_profile(400, {2024: 100, 2025: 200, 2026: 60}, surveys=0, today=date(2026, 3, 31))
    assert march["momentum"] > 0


def test_frontier_never_picks_a_saturated_or_unmeasurable_subproblem_over_a_young_one(db):
    """Where gaps get proposed is decided by measurement, and a failed measurement is not read as 'young'."""
    config.reset_cache()

    class Planner(FakeLLM):
        def _answer(self, schema, prompt, purpose):
            if schema == "LLMSubproblems":
                nums = self._numbers(prompt)
                return {"subproblems": [
                    {"name": "Settled Line", "definition": "d", "core_query": "circuit discovery attribution", "alt_queries": [], "paper_ns": nums[:3]},
                    {"name": "Young Line", "definition": "d", "core_query": "sparse autoencoders interpretability", "alt_queries": [], "paper_ns": nums[3:6]},
                    {"name": "Misnamed Line", "definition": "d", "core_query": "zzqx nonexistent wording", "alt_queries": ["sparse autoencoders"], "paper_ns": nums[6:9]},
                ]}
            return super()._answer(schema, prompt, purpose)

    class Measured(FakeSources):
        async def oa_year_counts(self, query):
            if "circuit" in query:  # huge, flat, old
                return 60000, {y: 4000 for y in range(2012, 2027)}
            if "zzqx" in query:  # the model's wording matches nothing
                return 0, {}
            return 900, {2024: 60, 2025: 240, 2026: 600}  # young and accelerating

    llm, sources = Planner(db), Measured()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 10, "max_nodes": 30})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    subs = {s["name"]: s for s in db.subproblems(wid)}
    assert subs["Settled Line"]["stage"] == "saturated" and not subs["Settled Line"]["is_frontier"]
    assert subs["Young Line"]["is_frontier"] and subs["Young Line"]["momentum"] > 0.5
    # The misnamed one was re-measured with its alternative vocabulary instead of being called empty.
    assert subs["Misnamed Line"]["stats_query"] == "sparse autoencoders" and subs["Misnamed Line"]["total_papers"] == 900
    assert all(g["subproblem"]["name"] != "Settled Line" for g in db.gaps(wid))


def test_a_claim_nobody_refutes_is_verified_and_a_vague_solved_verdict_is_not_trusted(db):
    config.reset_cache()

    class Judge(FakeLLM):
        script: list[dict] = []

        def _answer(self, schema, prompt, purpose):
            return self.script.pop(0) if schema == "LLMVerification" else super()._answer(schema, prompt, purpose)

    llm, sources = Judge(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {})
    pool = [(db.upsert_paper(r), r) for r in list(sources.corpus.values())[:6]]
    gap = {"id": "g1", "title": "A gap", "claim": "No published method does this specific thing.", "description": "", "status": "new",
           "subproblem": {"id": "s", "name": "Sub", "stage": "growing"}}

    llm.script = [{"verdict": "open", "solver_n": 0, "findings": [], "note": "Nothing does it.", "followup_queries": []}]
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(frontier.verify(ctx, gap, pool, ["sparse autoencoders interpretability"]))
    assert gap["verification"]["status"] == "verified" and gap["status"] == "new" and gap["novelty_check"]["verdict"] == "open"
    assert gap["verification"]["screened"] >= 6  # the sub-problem's own literature was screened, not only search hits

    # "Solved" with no paper to point at is not evidence: the gap is not ruled out on that basis.
    gap2 = {**gap, "id": "g2"}
    llm.script = [{"verdict": "solved", "solver_n": 0, "findings": [], "note": "Surely someone did this.", "followup_queries": []}]
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(frontier.verify(ctx, gap2, pool, ["sparse autoencoders interpretability"]))
    assert gap2["status"] == "new" and gap2["verification"]["solved_by"] is None and gap2["verification"]["rounds"][0]["verdict"] == "open"


# ───────────────────────────── plain-language directions (no LLM) ─────────────────────────────

SENTENCE = "3d novel view sythesesi for example using 3dgs all recent techniques with all variatns and trade-offs"


def _nvs_corpus() -> list[PaperRecord]:
    titles = [
        "3D Gaussian Splatting for Real-Time Radiance Field Rendering", "Mip-Splatting: Alias-Free 3D Gaussian Splatting",
        "Compressed 3D Gaussian Splatting for Accelerated Novel View Synthesis", "COLMAP-Free 3D Gaussian Splatting",
        "LP-3DGS: Learning to Prune 3D Gaussian Splatting", "Sparse View Synthesis Using 3D Gaussian Splatting",
        "Feature 3DGS: Supercharging 3D Gaussian Splatting", "NeRF: Representing Scenes as Neural Radiance Fields for View Synthesis",
        "Generalizable Novel View Synthesis from Sparse Inputs", "Variational Novel View Synthesis with Diffusion Priors",
    ]
    return [
        PaperRecord(title=t, abstract="We address novel view synthesis of 3D scenes; our 3DGS variant renders views in real time.",
                    year=2024, pub_date="2024-05-01", openalex_id=f"W5{i}", doi=f"10.2/n{i}", authors=[f"A{i} B{i}"],
                    citation_count=100 + i, counts_by_year={2025: 40, 2026: 50}, refs=[f"W5{j}" for j in range(i)], source="openalex")
        for i, t in enumerate(titles)
    ]


def test_request_wording_is_removed_but_subject_terms_are_kept():
    terms, dropped = query_builder.keywords(SENTENCE)
    assert terms == ["3d", "novel", "view", "sythesesi", "3dgs", "variatns"]  # typos are handled later, with a vocabulary
    assert {"for example", "all recent techniques", "trade-offs"} <= set(dropped)
    # Words that are filler in one sentence are the subject of another; those must survive.
    assert query_builder.keywords("neural radiance fields")[0] == ["neural", "radiance", "fields"]
    assert query_builder.keywords("domain adaptation for question answering")[0] == ["domain", "adaptation", "question", "answering"]
    assert query_builder.keywords("neural architecture search")[0] == ["neural", "architecture", "search"]
    assert query_builder.keywords("a survey of formal methods for smart contracts")[0] == ["formal", "methods", "smart", "contracts"]
    assert query_builder.keywords("genetic variants in autism")[0] == ["genetic", "variants", "autism"]
    assert query_builder.keywords("GPT-4 vs LLaMA-3 on C++ code generation")[0] == ["gpt-4", "llama-3", "c++", "code", "generation"]
    assert query_builder.keywords("the latest methods")[0]  # never empty


def test_misspellings_are_corrected_from_the_literature_vocabulary():
    reading = query_builder.interpret(SENTENCE, _nvs_corpus())
    assert reading.query == "3d novel view synthesis 3dgs"
    assert reading.corrections == {"sythesesi": "synthesis"}
    assert "variatns" in reading.dropped and "variatns" not in reading.terms  # misspelled request wording, not a subject
    assert "3d gaussian splatting" in reading.phrases
    assert "synthesis" in reading.describe() and "sythesesi" in reading.describe()
    # A correctly spelled term that resembles request wording is left alone when the literature uses it.
    kept = query_builder.interpret("variational novel view synthesis", _nvs_corpus())
    assert kept.terms == ["variational", "novel", "view", "synthesis"] and not kept.corrections
    # With no first-pass results there is nothing to correct against; terms pass through unchanged.
    assert query_builder.interpret(SENTENCE, []).terms == ["3d", "novel", "view", "sythesesi", "3dgs", "variatns"]


def test_topical_match_outranks_fame():
    records = _nvs_corpus() + [PaperRecord(title="Adam: A Method for Stochastic Optimization", abstract="An optimizer.", citation_count=200000)]
    scores = query_builder.lexical_relevance(["3d novel view synthesis 3dgs", "3d gaussian splatting"], records)
    assert scores[-1] < 0.05 and min(scores[:-1]) > 0.3 and max(scores) <= 1.0


@pytest.mark.parametrize("arxiv_has_the_topic", [True, False])
def test_a_misspelled_sentence_still_builds_a_map_without_any_llm(db, arxiv_has_the_topic):
    """The exact failure a user hit: no key configured, a direction typed as a casual sentence with typos."""
    config.reset_cache()
    config.update_settings({"provider": "gemini", "api_keys": {"gemini": ""}, "max_pdf_papers": 0})
    llm = LLMClient(db)
    assert not llm.ready()
    sources = FakeSources()
    sources.corpus = {r.openalex_id: r for r in _nvs_corpus()}
    sources.arxiv_enabled = arxiv_has_the_topic  # False: the vocabulary has to come from OpenAlex instead
    wid = db.create_workspace("nvs", SENTENCE, "", {"max_seeds": 8, "max_nodes": 20})
    ctx, events = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    papers = db.workspace_papers(wid)
    assert len(papers) >= 8 and len(db.edges(wid)) > 0
    assert db.get_workspace(wid)["queries"][0] == "3d novel view synthesis 3dgs"
    assert SENTENCE not in sources.queries_seen  # the raw sentence never reaches a search engine
    log = " ".join(e["message"] for e in events if e.get("type") == "log")
    assert "corrected “sythesesi” → “synthesis”" in log
    config.update_settings({"max_pdf_papers": 20})


def test_search_widens_when_strict_matching_finds_too_little(db):
    """A term the literature does not use (and that cannot be corrected) must not sink the whole search."""
    config.reset_cache()
    config.update_settings({"provider": "gemini", "api_keys": {"gemini": ""}, "max_pdf_papers": 0})
    sources = FakeSources()
    sources.corpus = {r.openalex_id: r for r in _nvs_corpus()}
    wid = db.create_workspace("nvs", "3dgs novel view synthesis zzyzxqq", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, events = _ctx(db, LLMClient(db), sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    assert len(db.workspace_papers(wid)) >= 8
    config.update_settings({"max_pdf_papers": 20})


def test_an_empty_result_explains_itself(db):
    config.reset_cache()
    config.update_settings({"provider": "gemini", "api_keys": {"gemini": ""}})
    sources = FakeSources()
    sources.corpus = {}
    wid = db.create_workspace("x", "quantum basket weaving", "", {})
    ctx, _ = _ctx(db, LLMClient(db), sources, wid, "build")
    with pytest.raises(pipeline.PipelineError, match="quantum basket weaving"):
        asyncio.run(pipeline.run_build(ctx, {}))
    sources.oa_disabled = True
    ctx, _ = _ctx(db, LLMClient(db), sources, wid, "build")
    with pytest.raises(pipeline.PipelineError, match="daily budget"):
        asyncio.run(pipeline.run_build(ctx, {}))


# ───────────────────────────── HTTP surface ─────────────────────────────


def test_api_guard_and_basic_routes():
    from fastapi.testclient import TestClient

    import main

    config.reset_cache()
    config.update_settings({"lan_enabled": False})
    with TestClient(main.create_app(), base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as local:
        assert local.get("/api/health").json()["authed"] is True
        ws = local.post("/api/workspaces", json={"query": "graph neural networks for molecules"}).json()
        assert ws["config"]["max_seeds"] == 25 and ws["stats"]["edges"] == 0
        assert local.get(f"/api/workspaces/{ws['id']}/graph").json()["nodes"] == []
        cols = local.put(f"/api/workspaces/{ws['id']}/matrix/columns",
                         json={"columns": [{"key": "", "label": "Optimizer", "question": "Which optimizer is used?"}]}).json()
        assert cols["custom_columns"][0]["key"] == "optimizer"
        assert local.post(f"/api/workspaces/{ws['id']}/jobs", json={"kind": "nope"}).status_code == 422
        assert local.delete(f"/api/workspaces/{ws['id']}").status_code == 204
    # A remote device is refused outright while LAN mode is off…
    with TestClient(main.create_app(), base_url="http://192.168.1.5:8787", client=("192.168.1.9", 50000)) as remote:
        assert remote.get("/api/health").status_code == 403
    # …a DNS-rebinding page (loopback socket, foreign Host header) is refused…
    with TestClient(main.create_app(), base_url="http://evil.example", client=("127.0.0.1", 50000)) as rebinding:
        assert rebinding.get("/api/workspaces").status_code == 403
    # …and in LAN mode a remote device needs the PIN-derived token.
    config.update_settings({"lan_enabled": True, "lan_pin": "135790"})
    with TestClient(main.create_app(bound_host="0.0.0.0"), base_url="http://192.168.1.5:8787", client=("192.168.1.9", 50000)) as remote:
        assert remote.get("/api/health").json() == {"ok": True, "version": config.VERSION, "auth_required": True, "authed": False}
        assert remote.get("/api/workspaces").status_code == 401
        assert remote.post("/api/auth/pin", json={"pin": "000000"}).status_code == 401
        token = remote.post("/api/auth/pin", json={"pin": "135790"}).json()["token"]
        assert remote.get("/api/workspaces", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    config.update_settings({"lan_enabled": False})


def test_llm_errors_are_actionable():
    class Boom(Exception):
        status_code = 404
        message = "model not found"

    err = LLMClient._friendly(Boom(), "openai", "gpt-nope")
    assert isinstance(err, LLMError) and "gpt-nope" in str(err) and "Settings" in str(err)
