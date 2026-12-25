"""Offline tests: no network, no API keys.

Run from the repository root:   .venv/bin/python -m pytest backend/tests -q
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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

from core import config, discovery, frontier, frontier_view, graph_auditor, ideas, merge, pairing, pdf_extractor, pipeline, query_builder, reader, scope, study, watch, zotero  # noqa: E402
from core.db import Database  # noqa: E402
from core.llm_client import LLMClient, LLMError, _Reply, extract_json  # noqa: E402
from core.runtime import RunContext  # noqa: E402
from core.schemas import LLMTriage, PaperRecord, clean_arxiv_id, clean_doi  # noqa: E402
from fake_llm import FakeLLM  # noqa: E402
from fake_zotero import FakeZotero  # noqa: E402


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


def test_a_pdf_is_parsed_in_its_own_process_and_a_slow_one_cannot_hold_up_the_app(db, monkeypatch):
    import pymupdf

    from core import pdf_worker

    # A paper with a text layer and one embedded picture.
    pdf = config.pdf_dir() / "ptest.pdf"
    doc = pymupdf.open()
    picture = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200))
    picture.clear_with(180)
    for n in range(3):
        page = doc.new_page()
        page.insert_text((72, 90), f"{n + 1} Section heading number {n + 1}", fontsize=15)
        page.insert_textbox(pymupdf.Rect(72, 110, 520, 420), "We study streaming reconstruction and report what remains open. " * 14, fontsize=10)
        if n == 0:
            page.insert_image(pymupdf.Rect(72, 440, 272, 640), pixmap=picture)
    doc.save(str(pdf))
    doc.close()

    # Images are blanked only past a size where they dominate the parse, and the text is unaffected.
    with pymupdf.open(str(pdf)) as opened:
        assert pdf_worker.blank_heavy_images(opened, [0, 1, 2]) == 0
        assert pdf_worker.blank_heavy_images(opened, [0, 1, 2], limit=1000) == 1
        assert "streaming reconstruction" in opened[0].get_text()

    pid = db.upsert_paper(PaperRecord(title="A paper to parse", doi="10.9/parse"))

    async def go():
        # The parse runs in a child process: this process's own loop keeps turning while it does.
        ticks = 0

        async def tick():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.create_task(tick())
        text, timed_out = await pdf_extractor.parse_isolated(pdf, "pymupdf4llm", 120)
        ticker.cancel()
        assert not timed_out and "streaming reconstruction" in text and ticks > 5

        # A parser that does not finish in time is stopped, not waited for.
        started = asyncio.get_running_loop().time()
        assert await pdf_extractor.parse_isolated(pdf, "pymupdf4llm", 0.01) == ("", True)
        assert asyncio.get_running_loop().time() - started < 5
        assert not list(config.markdown_dir().glob("*.part"))

        # Indexing such a PDF falls back to its plain text, so the paper is still readable and searchable.
        monkeypatch.setattr(pdf_extractor, "PARSE_TIMEOUT", 0.01)
        pdf_extractor.reset_parse_limiter()
        assert await pdf_extractor.index_pdf(db, pid, pdf, "pymupdf4llm")
        assert pid in pdf_extractor._slow

    asyncio.run(go())
    pdf_extractor.reset_parse_limiter()
    pdf_extractor._slow.clear()
    assert db.get_paper(pid)["pdf_status"] == "parsed" and "streaming reconstruction" in pdf_extractor.read_markdown(pid)
    assert db.search_chunks([pid], "streaming reconstruction")
    assert pdf_worker.main(["only", "two"]) == 2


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
    # The paired-device list can never be written through the settings API, nor read from it.
    config.update_settings({"devices": [{"id": "x", "name": "attacker", "token_hash": "0" * 64}]})
    assert config.load_settings().devices == [] and "devices" not in config.public_settings(config.load_settings())


def test_settings_from_before_the_reader_tier_get_their_providers_cheap_model():
    import json

    config.reset_cache()
    config.settings_path().write_text(json.dumps({
        "provider": "openrouter", "api_keys": {"openrouter": "sk-or-key-123456789"}, "lan_pin": "123456",
        "models": {"lite": "google/gemini-3.1-flash-lite", "workhorse": "anthropic/claude-sonnet-5.5", "reasoning": "anthropic/claude-opus-5.5"},
    }))
    settings = config.load_settings()
    assert settings.models.reader == "google/gemini-3.1-flash-lite"  # not another provider's default
    assert settings.models.workhorse == "anthropic/claude-sonnet-5.5" and settings.api_keys["openrouter"].endswith("6789")
    # Chat and gap analysis got models of their own later. Each keeps the model its tasks were using,
    # so an upgrade changes neither quality nor cost until the user chooses otherwise.
    assert (settings.models.chat, settings.models.gaps) == ("anthropic/claude-opus-5.5", "anthropic/claude-sonnet-5.5")
    for preset in config.PRESETS.values():
        assert (preset["models"]["chat"], preset["models"]["gaps"]) == (preset["models"]["reasoning"], preset["models"]["workhorse"]), preset["label"]
    # They are then set independently: a strong model for gaps and ideas does not make every chat message expensive.
    changed = config.update_settings({"models": {"chat": "google/gemini-3.1-flash-lite", "gaps": "anthropic/claude-opus-5.5"}}).models
    assert (changed.chat, changed.gaps, changed.reasoning, changed.workhorse) == (
        "google/gemini-3.1-flash-lite", "anthropic/claude-opus-5.5", "anthropic/claude-opus-5.5", "anthropic/claude-sonnet-5.5")
    # Every preset puts a cheap model on the tier that reads full PDFs.
    for preset in config.PRESETS.values():
        price = config.price_for(preset["models"]["reader"])
        assert price is not None and price[0] <= 0.30, preset["label"]
    config.reset_cache()
    config.settings_path().unlink()


def test_pairing_codes_work_once_and_devices_are_revocable_one_by_one():
    config.reset_cache()
    config.set_devices([])
    pairing.reset_for_tests()
    code, _ = pairing.current_code()
    assert len(code) == 8 and pairing.display(code)[4] == "-"
    with pytest.raises(pairing.PairingError) as wrong:
        pairing.pair("AAAA-AAAA", "iPad", "10.0.0.7")
    assert wrong.value.status == 401
    ipad = pairing.pair(pairing.display(code).lower(), "  My   iPad ", "10.0.0.7")  # typed with a dash, in lower case
    assert pairing.token_valid(ipad) and not pairing.token_valid("guess") and not pairing.token_valid("")
    with pytest.raises(pairing.PairingError):  # the same code cannot pair a second device
        pairing.pair(code, "Someone else", "10.0.0.8")
    second_code, _ = pairing.current_code()
    assert second_code != code
    laptop = pairing.pair(second_code, "Laptop", "10.0.0.9")
    listed = pairing.devices()
    assert [d["name"] for d in listed] == ["Laptop", "My iPad"] and all("token_hash" not in d for d in listed)
    assert all(len(d["token_hash"]) == 64 and ipad not in d["token_hash"] for d in config.load_settings().devices)  # only hashes at rest
    assert pairing.revoke(listed[1]["id"]) and not pairing.token_valid(ipad) and pairing.token_valid(laptop)
    # Guessing is throttled: after three wrong codes the address is locked out, even for the right code.
    pairing.reset_for_tests()
    good, _ = pairing.current_code()
    for _ in range(3):
        with pytest.raises(pairing.PairingError):
            pairing.pair("ZZZZZZZZ", "x", "10.0.0.66")
    with pytest.raises(pairing.PairingError) as locked:
        pairing.pair(good, "x", "10.0.0.66")
    assert locked.value.status == 429
    assert pairing.token_valid(pairing.pair(good, "Other device", "10.0.0.67"))  # other addresses are unaffected
    assert pairing.info(["http://192.168.1.20:8787"])["qr_svg"].startswith("<svg") and pairing.info([])["qr_svg"] == ""
    config.set_devices([])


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
        self.all_of_seen: list[list[list[str]]] = []
        self.counts_seen: list[tuple] = []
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

    def _all_of(self, groups):
        return [r for r in self.corpus.values() if all(scope.mentions(f"{r.title} {r.abstract}", g) for g in groups)]

    async def oa_all_of(self, groups, per_page=200, sort="cited_by_count:desc", from_date=None, year_from=None, page=1):
        self.all_of_seen.append(groups)
        hits = [r for r in self._all_of(groups) if not from_date or r.pub_date >= from_date]
        return len(hits), hits[(page - 1) * per_page : page * per_page]

    async def arxiv_all_of(self, groups, max_results=60, newest_first=False):
        return self._all_of(groups)[:max_results] if self.arxiv_enabled else []

    async def oa_year_counts(self, query, any_of=None, groups=None):
        self.counts_seen.append((query, groups))
        hits = self._match(query, False) if query.strip() else list(self.corpus.values())
        if any_of:
            words = [w for w in query_builder.tokenize(query) if w not in any_of]
            hits = [r for r in self._match(" ".join(words), False) if scope.mentions(f"{r.title} {r.abstract}", list(any_of))]
        if groups:
            hits = [r for r in hits if all(scope.mentions(f"{r.title} {r.abstract}", g) for g in groups)]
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


def _norm_text(text: str) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in text.lower()).split())


def test_open_problems_come_from_the_end_of_a_paper_not_from_its_motivation():
    paper = """# A Method

## Abstract

Prior methods fail to handle transparent surfaces. We propose a method that handles them.

## 1 Introduction

Existing approaches cannot handle transparent surfaces and remain limited to small scenes. Earlier work fails on reflections.
""" + ("Filler sentence about the background of the problem and its history. " * 40) + """

## 3 Method

Our network predicts a pointmap per view. The baseline of Smith et al. fails when views are sparse, whereas ours is unaffected.
""" + ("Filler sentence describing the architecture in more detail than needed. " * 60) + """

## 5 Experiments

""" + ("We compare against several baselines on three benchmarks and report the numbers. " * 40) + """

## 6 Limitations

Our method does not model calibrated uncertainty, so its confidence scores cannot be trusted outside the training distribution.
It also needs 24 GB of GPU memory for scenes with more than fifty views.

## 7 Conclusion

We presented a method for transparent surfaces. To address these limitations of earlier work we introduced a new loss.
Extending it to dynamic scenes remains an open problem that we leave for future work.

## References

[1] Smith et al. A paper whose title says methods fail to generalise and remain limited.
"""
    out = pdf_extractor.open_problem_passages(paper)
    assert "calibrated uncertainty" in out and "24 GB" in out and "dynamic scenes" in out
    # What the introduction says earlier work could not do is this paper's motivation, and it solved it.
    assert "transparent" not in out and "reflections" not in out and "Smith" not in out and "these limitations of earlier work" not in out
    assert out.index("(6 Limitations)") < out.index("(7 Conclusion)")
    assert pdf_extractor.open_problem_passages("# T\n\n## 1 Introduction\n\n" + "Prior work fails here and remains limited. " * 30) == ""

    # A quote counts as evidence only if the words are really in the paper.
    assert frontier._quote_found("does not model calibrated uncertainty", paper)
    assert frontier._quote_found("Our method does not model cali-\nbrated uncertainty, so its confidence scores cannot be trusted", paper.replace("calibrated", "cali brated"))
    assert not frontier._quote_found("the method cannot run in real time on mobile devices", paper)


def test_the_assessment_reads_full_text_limitations_and_how_papers_judge_each_other(db):
    config.reset_cache()
    wid = db.create_workspace("t", "pointmap regression", "", {})
    ctx, _ = _ctx(db, FakeLLM(db), FakeSources(), wid, "gaps")
    recs = [PaperRecord(title=f"Pointmap regression paper number {i} with a long title", abstract=f"Earlier methods fail on thing {i}. We fix thing {i}.",
                        year=2021 + i, doi=f"10.5/q{i}", arxiv_id=f"2401.0000{i}" if i != 2 else "", source="arxiv") for i in range(5)]
    pool = [(db.upsert_paper(r), r) for r in reversed(recs)]  # best-first order is not chronological
    ids = [pid for pid, _ in reversed(pool)]
    for pid in ids[:2]:
        db.add_to_workspace(wid, pid, "seed", ctx.run_id, False)
    db.add_edge(wid, ids[1], ids[0], ctx.run_id, False)
    db.set_edge(wid, ids[1], ids[0], stance="contrasting", confidence=0.9, contexts=["Unlike [1], which breaks on wide baselines, we stay stable."])
    pdf_extractor.markdown_path(ids[4]).write_text(
        "# T\n\n## 1 Introduction\n\n" + "Earlier methods fail on thing four. " * 30 + "\n\n## 5 Limitations\n\nOur confidence head is not calibrated on out-of-distribution scenes.\n", "utf-8")
    db.set_paper(ids[4], pdf_status="parsed")

    # The newest papers are the ones fetched in full; one is already parsed and one has no PDF to fetch.
    assert frontier.fulltext_targets(ctx, {"s": pool}) == [ids[3], ids[1], ids[0]]

    listed = frontier._listed(pool)
    assert [rec.year for _, rec in listed] == [2021, 2022, 2023, 2024, 2025]  # oldest first: later work reads as an answer to earlier work
    text, meta = frontier._evidence(ctx, listed, {})
    assert "(2025) — full text read" in text and "Our confidence head is not calibrated on out-of-distribution scenes." in text and "(2021) — abstract only" in text
    assert meta[4]["fulltext"] and not meta[0]["fulltext"] and "thing four. Earlier" not in meta[4]["fulltext"]
    assert frontier._citation_notes(ctx, listed) == "- [2] criticises [1]: “Unlike [1], which breaks on wide baselines, we stay stable.”"


def test_a_subproblem_is_searched_inside_the_field_and_its_namesakes_elsewhere_are_set_aside(db):
    config.reset_cache()
    wid = db.create_workspace("t", "monoculer depth estimation", "", {})  # misspelled, as typed
    db.update_workspace(wid, queries=["monocular depth estimation", "self-supervised depth prediction"])

    class Mixed(FakeSources):
        def __init__(self):
            super().__init__()
            self.corpus = {}
            rows = [("Metric scale recovery for monocular depth networks", "We recover metric scale for depth."),
                    ("Scale ambiguity in self-supervised depth", "Metric scale from camera height."),
                    ("A metric scale for patient-reported outcomes", "We validate a metric scale in a clinical survey."),
                    ("Metric scale effects in macroeconomics", "The metric scale of regional economies is studied."),
                    ("Absolute metric scale from defocus", "Defocus cues give the metric scale of a predicted depth map.")]
            rows += [(f"Metric scale depth variant number {i} with a long title", "Metric scale for depth estimation.") for i in range(6)]
            for i, (title, abstract) in enumerate(rows):
                self.corpus[f"W9{i}"] = PaperRecord(title=title, abstract=abstract, year=2024, pub_date="2024-02-01", openalex_id=f"W9{i}",
                                                    doi=f"10.7/m{i}", citation_count=10, source="openalex")

    sources = Mixed()
    ctx, _ = _ctx(db, FakeLLM(db), sources, wid, "gaps")
    for r in list(sources.corpus.values())[:2]:
        db.add_to_workspace(wid, db.upsert_paper(r), "seed", ctx.run_id, False)

    # The anchor is the word the map's own papers use, taken from the corrected query and not from the typo.
    assert frontier.field_anchors(ctx) == ["depth"]
    assert frontier._anchored("metric scale", ["depth"]) == "metric scale depth"
    assert frontier._anchored("zero-shot depth", ["depth"]) == "zero-shot depth"  # already names the field

    # Searching the bare name returns its namesakes in medicine and economics; they do not reach the assessment.
    sub = {"core_query": "metric scale", "alt_queries": [], "map_paper_ids": []}
    pool = asyncio.run(frontier.deep_dive(ctx, sub))
    titles = [rec.title for _, rec in pool]
    assert len(titles) == 9 and sub["off_field"] == 2
    assert not any("patient" in t or "macroeconomics" in t for t in titles)
    assert "Absolute metric scale from defocus" in titles  # "depth" only in its abstract still counts


def test_the_same_bottleneck_listed_twice_becomes_one_gap_and_different_ones_stay_apart(db):
    config.reset_cache()
    wid = db.create_workspace("t", "monocular depth estimation", "", {})

    def ref(title):
        return {"title": title, "url": "", "year": 2025, "source": "arxiv", "paper_id": None, "overlap": ""}

    def point(text, basis, paper, quote, also=(), queries=()):
        return {"point": text, "basis": basis, "paper": ref(paper) if paper else None, "quote": quote, "grounded": "fulltext" if paper else "set",
                "support": "corroborated" if also else "single" if paper else "inferred", "scope": "field",
                "also_in": [{**ref(t), "quote": q} for t, q in also], "queries": list(queries), "near_solved": None, "source_id": None,
                "check": {"status": "unchecked", "screened": 0, "note": "", "closest": [], "thin": False}}

    sub = {"name": "Boundary Refinement", "open": [
        # One bottleneck, seen twice in the same two papers: once as future work, once as a trade-off.
        point("Diffusion-prior depth with sharp boundaries at real-time rates on edge hardware remains unshown.", "future_work", "DepthMaster",
              "lightweight diffusion models for real-time applications", [("PRDE", "real-time inference is left to future work")], ["real-time diffusion depth edge"]),
        point("No model matches the diffusion prior's boundary sharpness at low inference cost.", "tradeoff", "DepthMaster",
              "large parameter size limits its deployment on mobile devices", [("PRDE", "the sharpness comes at a high inference cost")], ["efficient sharp depth distillation"]),
        # Two different limitations of one paper: they share the paper, and must not be merged.
        point("Normal-depth consistency breaks when the normal estimator is unstable.", "limitation", "STATIC", "depends on the quality of surface normal estimation"),
        point("Temporal consistency is enforced over two adjacent frames only.", "limitation", "STATIC", "using only two adjacent frames"),
        point("Thin structures in aerial imagery are not evaluated by any listed paper.", "unexplored", None, ""),
    ]}
    assert frontier.duplicate_candidates(sub["open"]) == [(0, 1), (2, 3)]  # the last point shares nothing with the others

    class Editor(FakeLLM):
        def _answer(self, schema, prompt, purpose):
            if schema == "LLMDuplicates":
                assert "Pairs worth a look: 1 & 2, 3 & 4." in prompt
                return {"groups": [{"members": [1, 2], "merged": "Diffusion-prior depth is sharp at boundaries but too heavy for real-time use on edge devices."},
                                   {"members": [5, 9], "merged": "nonsense"}, {"members": [4], "merged": "alone"}]}
            return super()._answer(schema, prompt, purpose)

    llm = Editor(db)
    ctx, _ = _ctx(db, llm, FakeSources(), wid, "gaps")
    assert asyncio.run(frontier.merge_duplicates(ctx, sub)) == 1
    merged, *rest = sub["open"]
    assert merged["point"].startswith("Diffusion-prior depth is sharp") and len(merged["merged_from"]) == 2
    assert merged["basis"] == "future_work" and merged["also_basis"] == ["tradeoff"]  # both labels are kept
    # Nothing is lost: both of DepthMaster's quotes, PRDE as the second paper, and a search query from each angle.
    assert merged["quote"] == "lightweight diffusion models for real-time applications"
    assert merged["more_quotes"] == ["large parameter size limits its deployment on mobile devices"]
    assert [(a["title"], a["quote"]) for a in merged["also_in"]] == [("PRDE", "real-time inference is left to future work")]
    assert merged["support"] == "corroborated" and merged["queries"] == ["real-time diffusion depth edge", "efficient sharp depth distillation"]
    assert [p["point"][:22] for p in rest] == ["Normal-depth consisten", "Temporal consistency i", "Thin structures in aer"]

    # With nothing left that could be a repeat of anything else, the model is not asked at all.
    sub["open"] = [sub["open"][0], sub["open"][3]]
    asked = llm.calls.count("frontier_merge")
    assert asyncio.run(frontier.merge_duplicates(ctx, sub)) == 0 and llm.calls.count("frontier_merge") == asked


def test_a_gap_reads_as_a_level_a_title_and_plain_words_and_the_scan_exports_as_one_brief(db):
    # The level is read off the stored check and claims nothing the check did not establish.
    def checked(**over):
        return {"point": "p", "check": {"status": "open", "screened": 20, "note": "", "closest": [], "thin": False, **over}}

    assert frontier_view.openness(checked()) == "wide_open"
    assert frontier_view.openness(checked(closest=[{"title": "Does half of it"}])) == "close_work"
    assert frontier_view.openness(checked(status="narrowed", closest=[{"title": "Does half of it"}])) == "partly_solved"
    assert frontier_view.openness(checked(thin=True)) == "unverified"  # nothing found, but hardly anything was read
    assert frontier_view.openness(checked(status="unchecked")) == "unverified"
    assert frontier_view.openness({"point": "from a scan made before gaps were checked"}) == "unverified"

    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))

    # The scan ends by restating each surviving gap for the reader: a title and plain words, tied to the wording they describe.
    subs = db.subproblems(wid)
    for s in subs:
        assert s["about"] == "Stub: what this sub-problem is after." and not frontier_view.needs_plain(s)
        for n, pt in enumerate(s["open"], start=1):
            assert (pt["title"], pt["plain"], pt["plain_of"]) == (f"Stub title {n}", f"Stub: gap {n} in plain words.", pt["point"])
            assert "level" not in pt  # computed when shown, so a rule change reaches stored scans
    # They are written from the finished gap: after the check narrowed it, with what the check found.
    assert "narrowed to the half that nobody has done" in llm.prompts["frontier_explain"]
    assert "what a search for existing work found: Stub: half is done." in llm.prompts["frontier_explain"]
    shown = frontier_view.present(db.subproblems(wid))[0]["open"]
    assert [pt["level"] for pt in shown] == ["wide_open", "wide_open", "partly_solved", "wide_open"]

    # One brief for another assistant: every sub-problem, each gap with its level and evidence, and what was ruled out.
    full, compact = frontier_view.brief(db, wid), frontier_view.brief(db, wid, "compact")
    md, short = full["markdown"], compact["markdown"]
    assert (full["subproblems"], full["gaps"]) == (3, 12) and len(short) < len(md) and full["approx_tokens"] > 500
    first = subs[0]["open"][0]
    for needle in (
        "# Research frontier: t", "## How to read this", "not proof that nobody has done it", "| 1 | Synthetic Sub-Problem",
        "#### 1.1 Stub title 1 · Wide open", "**Gap, precisely:** Stub open aspect A.", "**In plain words:** Stub: gap 1 in plain words.",
        "stated by 2 papers, each in its own words (stated limitation)", "**Nearest solved:** Stub solved aspect, offline only.",
        "**What is still missing:** Stub: the streaming case is not covered.", "still open after a search that read",
        "### Weaker leads", "· Partly solved", "**Before the check, the gap read:** Stub open aspect D, partially done by later work.",
        "### Already solved", "### Checked and ruled out", "Stub open aspect C, already solved elsewhere. Done by", "## How to use this brief",
    ):
        assert needle in md, needle
    assert "None" not in md and "None" not in short
    # The short version drops the papers' own words, the per-paper notes and the key papers; the gaps and their levels stay.
    assert f"“{first['quote']}”" in md and first["quote"] not in short and "### Key papers" in md and "### Key papers" not in short
    assert "#### 1.1 Stub title 1 · Wide open" in short and "**Stub title 3.** Stub open aspect D, narrowed" in short
    assert frontier_view.brief(db, db.create_workspace("empty", "nothing scanned yet", "", {})) is None

    # Nothing is asked of the model again while the gaps keep their wording.
    asked = llm.calls.count("frontier_explain")
    ctx, events = _ctx(db, llm, sources, wid, "explain")
    assert asyncio.run(frontier_view.explain_stored(ctx)) == {"subproblems": 0, "written": 0, "missing": 0, "brief": False}
    assert llm.calls.count("frontier_explain") == asked

    # A re-check rewords a gap: its summary described the earlier wording and is written again. A gap the
    # model skips is shown in its precise wording rather than under a title that describes something else.
    sub = subs[0]
    sub["open"][0]["point"] = "Stub open aspect A, never summarised by the stub model."
    db.save_subproblem(wid, sub)
    assert asyncio.run(frontier_view.explain_stored(ctx)) == {"subproblems": 1, "written": 3, "missing": 1, "brief": False}
    stored = db.subproblems(wid)[0]
    assert not {"title", "plain", "plain_of"} & set(stored["open"][0]) and stored["open"][1]["title"] == "Stub title 2"
    assert {"type": "gaps_updated"} in events and frontier_view.needs_plain(stored)
    assert "#### 1.1 Stub open aspect A, never summarised by the stub model. · Wide open" in frontier_view.brief(db, wid)["markdown"]

    # The model failing here costs nothing that the scan found.
    async def down(*args, **kwargs):
        raise LLMError("the provider is not answering")

    llm.structured = down
    before = json.dumps(stored, sort_keys=True)
    assert asyncio.run(frontier_view.explain_all(ctx, [stored])) == 0 and json.dumps(stored, sort_keys=True) == before
    with pytest.raises(pipeline.PipelineError, match="did not return the summaries"):
        asyncio.run(pipeline.run_explain(ctx, {}))

    # A scan from before gaps were checked or graded still shows and exports.
    old = db.create_workspace("old", "an older scan", "", {})
    db.replace_subproblems(old, [{"id": "s-old", "name": "Legacy Line", "definition": "A sub-problem from an early version.", "stage": "growing",
                                  "total_papers": None, "is_frontier": True, "solved": [], "open": [{"point": "A gap nobody checked.", "paper": None}]}])
    assert frontier_view.present(db.subproblems(old))[0]["open"][0]["level"] == "unverified"
    legacy = frontier_view.brief(db, old)["markdown"]
    assert "#### 1.1 A gap nobody checked. · Not verified" in legacy and "not checked against the literature" in legacy and "None" not in legacy


def test_ideas_are_proposed_for_a_gap_searched_for_and_the_stress_test_knows_the_scan(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    assert not any(c.startswith("ideas_") for c in llm.calls)  # the scan still writes no ideas: they are asked for
    sub = db.subproblems(wid)[0]
    gap = sub["open"][0]

    # The scan ends with the field in one minute. A glossary term that is not in the scan is not shown.
    field = db.frontier_brief(wid)
    assert (field["goal"], field["approaches"], field["settled"]) == ("Stub: what the field is after.", ["Stub approach one.", "Stub approach two."], "Stub: what is settled.")
    assert field["terms"] == [{"term": "Stub open aspect", "meaning": "Stub: a placeholder gap."}] and field["written_at"]
    exported = frontier_view.brief(db, wid)["markdown"]
    assert "## The field in one minute" in exported and "- **Stub open aspect**: Stub: a placeholder gap." in exported and "**Where the activity is:** Stub" in exported
    # A stored scan without one gets it from the job that writes plain summaries; a failure leaves the scan as it is.
    db.save_frontier_brief(wid, None)
    ctx, _ = _ctx(db, llm, sources, wid, "explain")
    assert asyncio.run(frontier_view.explain_stored(ctx)) == {"subproblems": 0, "written": 0, "missing": 0, "brief": True} and db.frontier_brief(wid)["goal"]

    # Two things the sparks draw on when the workspace has them: a citation in which one paper of the niche
    # criticises another, and results that two of its papers report on the same data.
    pool = sub["pool_ids"]
    link = next(e for e in db.edges(wid) if e["src"] in pool and e["dst"] in pool)
    db.set_edge(wid, link["src"], link["dst"], stance="contrasting", confidence=0.9, contexts=["Unlike [1], which breaks on long inputs, we stay stable."])
    for pid, result in ((pool[0], "91.2% on StubSet-1, slow."), (pool[1], "88.0% on StubSet-1, real time.")):
        db.save_matrix_row(wid, pid, {"method": "Stub method.", "datasets": ["StubSet-1"], "results": result, "limitations": "Stub limitation."}, "fulltext", "fake")

    # Ideas for one gap. First the gap is read for its cause, the beliefs behind it and the same problem in other
    # disciplines; then five routes propose, each given the gap, that reading, and the sparks for its own move.
    ctx, events = _ctx(db, llm, sources, wid, "ideas")
    asyncio.run(pipeline.run_ideas(ctx, {"subproblem_id": sub["id"], "gap": gap["point"]}))
    reading = llm.prompts["ideas_read"]
    assert "[G1] Stub open aspect A." in reading and "\n[K1] " in reading and "analogues" in reading and "\n[M1] " not in reading
    asked = {route: llm.prompts[f"ideas_{route}"] for route in ideas.ROUTES}
    assert list(asked) == ["dissolve", "port", "invert", "collapse", "derive"]
    for route, prompt in asked.items():
        for needle in (
            "[G1] Stub open aspect A.", "how open: Wide open; stated by 2 papers, each in its own words", f"stated by {gap['paper']['title']}",
            "nearest solved work: Stub solved aspect, offline only.", "what the gap needs beyond it: Stub: the streaming case is not covered.",
            "ALREADY SOLVED in this sub-problem (do not propose these again):", "RULED OUT (looked open until a search found the paper that does it; do not propose these):",
            "- Stub open aspect C, already solved elsewhere. Done by", "Other open points of this sub-problem (context, not targets):",
            "HOW THE KEY PAPERS OF THIS NICHE WORK:\n[K1] ", "ANGLES worth a try", "RESOURCES: ordinary academic compute", "A benchmark, an evaluation protocol",
            "THE GAP, READ FOR ITS CAUSE:\n- Why it exists: Stub: the methods assume the input never changes.", "- DISSOLVE question: Stub: what if nothing had to be stored?",
            "It is NOT a patch.", "`insight` is the heart of it",
        ):
            assert needle in prompt, (route, needle)
        assert "[G2]" not in prompt and "THE RESEARCHER'S OWN NOTES" not in prompt and "ALREADY PROPOSED for this gap" not in prompt and "make the gap measurable" not in prompt.lower()
    assert "YOUR MOVE: MAKE THE GAP DISAPPEAR" in asked["dissolve"] and "YOUR MOVE: DROP A BELIEF" in asked["invert"] and "YOUR MOVE: REPLACE A HEURISTIC" in asked["derive"]
    # The beliefs go to the routes that break them; an empty one the model returned is not shown.
    assert "\n[B1] Stub belief: the input never changes. (shown by K1) If false: Stub: updates become free." in asked["invert"]
    assert "\n[B1] " in asked["dissolve"] and "\n[B2] " not in asked["invert"] and "\n[B1] " not in asked["derive"]
    # The analogues go to the routes that borrow. Each was looked up: one came back with a paper from its
    # discipline, one did not and stays a lead. A result that is about this field after all is not "another discipline".
    assert "THE SAME PROBLEM IN OTHER DISCIPLINES" in asked["port"]
    assert "\n[X1] (control theory) Stub: tracking a drifting state. Solved there by: Stub: a recursive filter. Why it is the same problem: Stub: both track a moving target." in asked["port"]
    assert "A paper from that field: Circuit Discovery Attribution study number" in asked["port"] and "\n[X2] (statistics) Stub: deciding when data has changed." in asked["port"]
    assert asked["port"].count("A paper from that field:") == 1 and "\n[X1] " in asked["dissolve"] and "\n[X1] " not in asked["invert"]
    # The disagreement and the shared results reach the routes that work from them, in the papers' own words.
    assert "\n[T1] " in asked["collapse"] and "criticises" in asked["collapse"] and "\n[T1] " not in asked["port"]
    assert "“Unlike [1], which breaks on long inputs, we stay stable.”" in asked["invert"]
    assert "\n[R1] On StubSet-1:" in asked["collapse"] and "91.2% on StubSet-1, slow." in asked["collapse"] and "\n[R1] " in asked["derive"] and "\n[R1] " not in asked["port"]
    assert "SOLVED IN OTHER SUB-PROBLEMS of this field:\n[S1] (Synthetic Sub-Problem" in asked["port"] and "\n[S1] " not in asked["invert"]

    # Six candidates (the same idea twice counts once). Each is searched for; then one reviewer reads the survivors
    # side by side with what the search found.
    batch = db.idea_batches(wid)[0]
    assert batch["candidates"] == 6 and batch["origin"]["kind"] == "gap" and batch["origin"]["subproblem_name"] == sub["name"] and batch["origin"]["resources"] == "full"
    assert batch["origin"]["gaps"] == [{"point": gap["point"], "title": gap["title"]}] and batch["sparks"] == {"outside": 2, "tensions": 1}
    # How the gap was read is kept with the ideas, so the reader can see the thinking they came from.
    read = batch["analysis"]
    assert read["root_cause"] == "Stub: the methods assume the input never changes." and read["beliefs"] == [{"belief": "Stub belief: the input never changes.", "if_false": "Stub: updates become free."}]
    assert [(a["field"], bool(a["paper"])) for a in read["analogues"]] == [("control theory", True), ("statistics", False)]
    # The papers the gap was read off are where an idea starts. The search is told so: finding them is not finding prior work.
    looked = llm.prompts["ideas_check"]
    assert "<gap>Stub open aspect A.</gap>" in looked and "They are its baseline, not prior work that does it:" in looked and f"- {gap['paper']['title']}" in looked
    assert "DISTINGUISHING MECHANISM" in looked
    panel = llm.prompts["ideas_review"]
    assert "CANDIDATE IDEAS for the target gap" in panel and "(route: dissolve)" in panel and "Insight: Stub: the field stores what it could recompute." in panel
    assert "A search of" in panel and "already done" not in panel.split("CANDIDATE IDEAS")[1].split("Review each candidate")[0] and "A patch on an existing system" in panel

    repaired, clean, standing = batch["ideas"]  # the reviewer's order, then the one whose objection still stands
    # A mechanism that would not work as described changes its core once, and is searched for again.
    assert (repaired["title"], repaired["route"]) == ("Stub idea ported from outside, repaired", "port")
    assert repaired["review"] == {"reviewed": True, "objection": "Stub: the borrowed step is unstable here.", "kind": "soundness", "severity": "serious",
                                  "trivial_baseline": "", "patch": False, "novelty": 5, "soundness": 2, "significance": 4, "simplicity": 4,
                                  "revised": True, "change": "Stub: constrained the borrowed step.", "standing": False}
    assert repaired["correspondence"] == "Stub: their state becomes our scene." and repaired["check"]["verdict"] == "novel"
    revision = llm.prompts["ideas_revise"]
    assert "A tough reviewer's strongest objection" in revision and "change or remove a part, do not add one" in revision
    assert (clean["title"], clean["route"], clean["gap"], clean["gap_title"]) == ("Stub idea: a fresh mechanism", "dissolve", gap["point"], gap["title"])
    assert clean["insight"] == "Stub: the field stores what it could recompute."
    assert clean["check"]["verdict"] == "novel" and clean["check"]["screened"] >= ideas.THIN_SEARCH and not clean["check"]["thin"] and clean["critique"] is None
    assert clean["check"]["queries"][0].startswith("sparse autoencoders features") and clean["check"]["queries"][1] == "dictionary learning features"
    assert clean["review"]["severity"] == "minor" and not clean["review"]["revised"] and not clean["review"]["standing"] and not clean["review"]["patch"]
    # What an idea was made of: the tagged items it names. A tag that does not exist is not shown.
    assert [s["kind"] for s in clean["sparks"]] == ["belief", "angle", "paper"] and clean["sparks"][0]["title"] == "Stub belief: the input never changes."
    assert clean["sparks"][1]["title"] in ideas.ANGLES and clean["sparks"][2]["tag"] == "K1"
    # An objection about novelty is not answered by adding parts to look different: the idea keeps it, is marked as a
    # patch on an existing system, and comes last. Only the unsound one was sent for revision.
    assert standing["title"] == "Stub idea that is partly done" and standing["route"] == "collapse" and standing["gap"] == gap["point"]  # a gap number out of range is tolerated
    assert standing["check"]["verdict"] == "partly_done" and standing["check"]["difference"] == "Stub: the other half is new." and standing["check"]["closest"][0]["overlap"] == "Stub: covers half."
    assert standing["review"]["standing"] and standing["review"]["patch"] and standing["review"]["kind"] == "novelty" and not standing["review"]["revised"]
    assert llm.calls.count("ideas_revise") == 1
    # Nothing is dropped in silence: each one says why.
    reasons = {d["title"]: d for d in batch["dropped"]}
    assert {t: d["reason"] for t, d in reasons.items()} == {"Stub idea that is already done": "done", "Stub idea that only audits": "evaluation", "Stub idea with a fatal flaw": "review"}
    assert reasons["Stub idea that is already done"]["done_by"]["overlap"] == "Stub: this paper does it." and reasons["Stub idea with a fatal flaw"]["note"] == "Stub: the mechanism cannot work."
    assert {"type": "ideas_done", "id": batch["id"]} in events
    assert {"ideas_read", "ideas_dissolve", "ideas_port", "ideas_invert", "ideas_collapse", "ideas_derive", "ideas_check", "ideas_review", "ideas_revise"} <= set(llm.calls)

    # Asking again for the same gap goes somewhere else: the earlier ideas are listed as taken, and other angles are offered.
    first_angles = set(re.findall(r"^\[(A\d+)\] ", asked["invert"], flags=re.M))
    asyncio.run(pipeline.run_ideas(ctx, {"subproblem_id": sub["id"], "gap": gap["point"]}))
    again = llm.prompts["ideas_invert"]
    assert "ALREADY PROPOSED for this gap" in again and "- Stub idea: a fresh mechanism: Stub: does what the closest work cannot." in again
    assert "- Stub idea with a fatal flaw (dropped: rejected in review)" in again and "- Stub idea that is already done (dropped: a paper already does it)" in again
    assert len(first_angles) == 3 and not first_angles & set(re.findall(r"^\[(A\d+)\] ", again, flags=re.M))
    assert ideas.angles_for([gap], 0) == ideas.angles_for([gap], 0) != ideas.angles_for([gap], 1)

    # For a whole sub-problem the request covers its strongest gaps. Inside a study it also reads the reader's notes,
    # and without a GPU it asks only for ideas whose first evidence a laptop can produce.
    asyncio.run(pipeline.run_ideas(ctx, {"subproblem_id": sub["id"]}))
    whole = db.idea_batches(wid)[0]
    assert whole["origin"]["kind"] == "subproblem" and [g["point"] for g in whole["origin"]["gaps"]][0] == gap["point"] and len(whole["origin"]["gaps"]) == ideas.MAX_TARGETS
    assert "[G3] " in llm.prompts["ideas_port"] and "TARGET GAPS" in llm.prompts["ideas_port"]
    sid = study.create(db, wid, sub["id"], gap["point"], None)
    db.update_study(sid, overview_note="My own observation: the streaming case breaks on long inputs.")
    asyncio.run(pipeline.run_ideas(ctx, {"study_id": sid, "resources": "light"}))
    mine = db.idea_batches(wid)[0]
    assert mine["origin"]["kind"] == "study" and mine["origin"]["study_id"] == sid and mine["origin"]["gaps"][0]["point"] == gap["point"] and mine["origin"]["resources"] == "light"
    for route in ideas.ROUTES:
        assert "THE RESEARCHER'S OWN NOTES" in llm.prompts[f"ideas_{route}"] and "My own observation: the streaming case breaks" in llm.prompts[f"ideas_{route}"]
        assert "RESOURCES: the researcher has NO GPU right now." in llm.prompts[f"ideas_{route}"]
    assert "The researcher has no GPU right now" in llm.prompts["ideas_review"] and mine["ideas"][1]["experiment"] == "Stub: laptop check."
    assert len(db.idea_batches(wid)) == 4
    for options, message in (({"subproblem_id": sub["id"], "gap": "A gap that a re-check reworded."}, "no longer in the scan"),
                             ({"subproblem_id": "nope"}, "not in the current scan"), ({"study_id": "nope"}, "Study not found")):
        with pytest.raises(pipeline.PipelineError, match=message):
            asyncio.run(pipeline.run_ideas(ctx, options))

    # A review that cannot be made is said on every idea; it is not passed off as a pass.
    real = llm.structured

    async def no_review(tier, schema, *args, **kwargs):
        if schema.__name__ == "LLMIdeaPanel":
            raise LLMError("the provider is not answering")
        return await real(tier, schema, *args, **kwargs)

    llm.structured = no_review
    asyncio.run(pipeline.run_ideas(ctx, {"subproblem_id": db.subproblems(wid)[1]["id"]}))
    llm.structured = real
    unreviewed = db.idea_batches(wid)[0]
    assert unreviewed["ideas"] and all(i["review"]["reviewed"] is False and not i["review"]["objection"] for i in unreviewed["ideas"])
    assert [d["reason"] for d in unreviewed["dropped"]] == ["done"] and len(unreviewed["ideas"]) == ideas.KEPT and len(unreviewed["outranked"]) == 2
    first = clean

    # The stress test of a proposed idea is told what the scan established next to it, reads the papers behind
    # those verdicts as prior work, and its verdict is kept on the idea.
    ctx, events = _ctx(db, llm, sources, wid, "critique")
    asyncio.run(pipeline.run_critique(ctx, {"batch_id": batch["id"], "idea_id": first["id"]}))
    critique = db.critiques(wid)[0]
    tested = next(i for i in db.idea_batch(wid, batch["id"])["ideas"] if i["id"] == first["id"])
    assert tested["critique"] == {"id": critique["id"], "verdict": critique["verdict"], "summary": critique["summary"]}
    assert critique["title"] == first["title"] and critique["used_scan"] and {"type": "ideas_updated"} in events
    review = llm.prompts["idea_critique"]
    assert "What the author's own frontier scan established in this area." in review and "- OPEN (Wide open) in " in review
    assert "- SOLVED in " in review and "- RULED OUT in " in review and "“Stub open aspect C, already solved elsewhere.” is already done by" in review
    assert f"[1] {sub['ruled_out'][0]['solved_by']['title']}" in review or any(f"] {s['ruled_out'][0]['solved_by']['title']}" in review for s in db.subproblems(wid))
    with pytest.raises(pipeline.PipelineError, match="no longer stored"):
        asyncio.run(pipeline.run_critique(ctx, {"batch_id": batch["id"], "idea_id": "gone"}))
    # An idea of the reader's own gets the same context when the scan has something next to it, and none when it has not.
    text, known = ideas.frontier_context(db, wid, "A new way to handle the open aspect of streaming inputs")
    assert "OPEN (" in text and known
    assert ideas.frontier_context(db, wid, "Quantum annealing schedules for protein folding hardware") == ("", [])
    asyncio.run(pipeline.run_critique(ctx, {"idea": "Quantum annealing schedules for protein folding on superconducting hardware."}))
    assert not db.critiques(wid)[0]["used_scan"] and "frontier scan established" not in llm.prompts["idea_critique"]

    # Which model setting each task uses. Judging gaps, ideas and new papers against the literature has its own
    # (gaps); proposing ideas and the review use the strongest (reasoning); neither is the chat's.
    used = {purpose: tier for purpose, tier in db.query("SELECT DISTINCT purpose, tier FROM llm_calls WHERE workspace_id=?", (wid,))}
    assert {k: used[k] for k in ("frontier_decompose", "frontier_assess", "frontier_merge", "frontier_verify", "frontier_explain", "frontier_brief",
                                 "ideas_read", "ideas_dissolve", "ideas_invert", "ideas_port", "ideas_collapse", "ideas_derive", "ideas_check", "ideas_review",
                                 "ideas_revise", "idea_critique")} == {
        "frontier_decompose": "reasoning", "frontier_assess": "gaps", "frontier_merge": "gaps", "frontier_verify": "gaps",
        "frontier_explain": "workhorse", "frontier_brief": "workhorse", "ideas_read": "reasoning", "ideas_dissolve": "reasoning", "ideas_invert": "reasoning", "ideas_port": "reasoning",
        "ideas_collapse": "reasoning", "ideas_derive": "reasoning", "ideas_check": "gaps", "ideas_review": "reasoning", "ideas_revise": "reasoning",
        "idea_critique": "reasoning"}
    assert "chat" not in used.values()


def test_frontier_scan_then_a_study_from_reading_plan_to_context_pack(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))

    # The frontier scan measures sub-problems and stops: it writes no ideas.
    ctx, events = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    subs = db.subproblems(wid)
    assert len(subs) == 3 and all(s["is_frontier"] for s in subs)  # none is saturated, all have open aspects
    assert all(s["stage"] in ("emerging", "growing", "maturing", "saturated") and 0 <= s["maturity"] <= 1 for s in subs)
    assert all(s["open"] and s["key_papers"] for s in subs)
    assert [s["frontier_score"] for s in subs] == sorted((s["frontier_score"] for s in subs), reverse=True)
    assert {"type": "gaps_updated"} in events
    assert {"frontier_decompose", "frontier_assess", "frontier_merge", "frontier_verify"} <= set(llm.calls)
    assert not {"frontier_claims", "idea_critique"} & set(llm.calls)

    # Every open point was checked by a search before being shown.
    for s in subs:
        points = {p["point"][:19]: p for p in s["open"]}
        assert set(points) == {"Stub open aspect A.", "Stub open aspect B.", "Stub open aspect D,", "Stub open aspect E."}
        assert all(p["check"]["status"] in ("open", "narrowed") and p["check"]["screened"] >= 3 and p["check"]["queries"] for p in s["open"])
        abstracts = {r.title: _norm_text(r.abstract) for r in sources.corpus.values()}

        # Stated by two papers, each in words that are really in its text. The third paper the model
        # named is dropped: the words attributed to it are not in it.
        a = points["Stub open aspect A."]
        assert a["support"] == "corroborated" and a["basis"] == "limitation" and a["grounded"] == "abstract" and len(a["also_in"]) == 1
        assert _norm_text(a["quote"]) in abstracts[a["paper"]["title"]]
        assert _norm_text(a["also_in"][0]["quote"]) in abstracts[a["also_in"][0]["title"]] and a["also_in"][0]["title"] != a["paper"]["title"]
        # It names the solved aspect next to it and what separates the two.
        assert a["near_solved"] == {"point": "Stub solved aspect, offline only.", "paper": s["solved"][0]["paper"], "differs": "Stub: the streaming case is not covered."}

        # No paper states B or D: they are what the model did not find, and say so.
        for key in ("Stub open aspect B.", "Stub open aspect D,"):
            assert points[key]["support"] == "inferred" and points[key]["grounded"] == "set" and points[key]["paper"] is None and not points[key]["quote"]
        # E was presented as a reported limitation, but its quote is not in the paper: it is not passed off as one.
        e = points["Stub open aspect E."]
        assert e["support"] == "inferred" and e["basis"] == "unexplored" and e["paper"] is None and e["unverified_source"]["title"]

        # Partly done elsewhere: narrowed to what is left, the original wording kept, the closest work named.
        d = points["Stub open aspect D,"]
        assert d["check"]["status"] == "narrowed" and "narrowed" in d["point"] and "partially done" in d["original"] and d["check"]["closest"]
        # Already done elsewhere: not shown as a gap, kept on record with the paper that did it.
        assert [r["point"] for r in s["ruled_out"]] == ["Stub open aspect C, already solved elsewhere."]
        ruled = s["ruled_out"][0]
        assert ruled["solved_by"]["title"] and ruled["solved_by"]["title"] != ruled["paper"]["title"]  # a paper never refutes its own limitation
        assert not any("paper_id" in p or "solved_by" in p for p in s["open"] + s["solved"])
        # Strongest evidence first.
        assert [p["support"] for p in s["open"]] == ["corroborated", "inferred", "inferred", "inferred"]
        assert not any(p["check"]["thin"] for p in s["open"])  # each check read search results, the sub-problem's papers and the map
    assert all(frontier._has_anchor(s["core_query"].split(), ["sparse", "autoencoders"]) for s in subs)
    # The check is shown the paper behind the scan's own "already solved" item first.
    assert "ALREADY SOLVED" in llm.prompts["frontier_verify"] and "result 1 is credited with: Stub solved aspect, offline only." in llm.prompts["frontier_verify"]

    # An open point worded like a solved one is caught even when the model does not link them.
    solved = [{"point": "Consistent depth over super-long videos at per-frame efficiency."}, {"point": "Sharp boundaries on driving scenes."}]
    assert frontier._closest_solved("Consistent depth over minutes-long, super-long streaming videos", solved) is solved[0]
    assert frontier._closest_solved("Depth under glare and strong point light sources", solved) is None

    # ── Re-checking a stored scan ──
    # The paper indexes were down for two gaps; only those are checked again, and the rest is left alone.
    stored, as_scanned = db.subproblems(wid), db.subproblems(wid)
    assert all(s["pool_ids"] and s["search_trouble"] == [] for s in stored)
    stored[0]["open"][0]["check"].update(thin=True, note="weak one")
    stored[0]["open"][1]["check"].update(status="unchecked", note="never ran")
    stored[1]["open"][0]["check"]["note"] = "left alone"
    scanned_at = db.subproblems_updated_at(wid)
    for s in stored:
        db.save_subproblem(wid, s)
    ctx, events = _ctx(db, llm, sources, wid, "recheck")
    asyncio.run(pipeline.run_recheck(ctx, {}))
    again = db.subproblems(wid)
    assert {"type": "gaps_updated"} in events
    assert [p["check"]["note"] for p in again[0]["open"][:2]] == ["Stub: nothing found does this."] * 2
    assert not any(p["check"]["thin"] or p["check"]["status"] == "unchecked" for p in again[0]["open"])
    assert again[1]["open"][0]["check"]["note"] == "left alone" and again[0]["rechecked_at"]
    assert db.subproblems_updated_at(wid) == scanned_at  # the scan keeps its own date
    assert [len(s["open"]) for s in again] == [len(s["open"]) for s in stored]

    # With nothing weak left, a re-check covers every gap. When the indexes return nothing, it says why.
    sources.oa_remaining_usd = 0.0
    ctx, _ = _ctx(db, llm, sources, wid, "recheck")
    asyncio.run(pipeline.run_recheck(ctx, {}))
    starved = db.subproblems(wid)
    assert all(p["check"]["thin"] for s in starved for p in s["open"])  # no search result came back, and the gap says so
    assert all(s["search_trouble"] == ["openalex_budget"] for s in starved)
    sources.oa_remaining_usd = 1.0

    # A scan stored before pools and checks existed can be re-checked too: its papers are found by title.
    legacy = db.subproblems(wid)
    for s in legacy:
        s.pop("pool_ids"), s.pop("search_trouble"), s.pop("ruled_out")
        for item in s["solved"]:
            item.pop("source_id")
        for p in s["open"]:
            for key in ("check", "source_id", "support", "queries", "basis", "near_solved"):
                p.pop(key, None)
        db.save_subproblem(wid, s)
    ctx, _ = _ctx(db, llm, sources, wid, "recheck")
    asyncio.run(pipeline.run_recheck(ctx, {}))
    revived = db.subproblems(wid)
    # (The stub's gap wording matches nothing in the corpus, so what these checks read is the scan's own papers, found again by title.)
    assert all(p["check"]["status"] in ("open", "narrowed") and p["check"]["screened"] >= 8 and p["check"]["queries"] for s in revived for p in s["open"])
    assert all("ruled_out" in s and all(item["source_id"] for item in s["solved"]) for s in revived)
    for s in as_scanned:  # back to the scan as it was, for the rest of this walk-through
        db.save_subproblem(wid, s)
    subs = db.subproblems(wid)

    # The reader picks one open aspect and gets a study.
    sub = subs[0]
    sid = study.create(db, wid, sub["id"], sub["open"][0]["point"], None)
    created = study.study_out(db, wid, sid)
    assert created["gap"] == sub["open"][0]["point"] and created["subproblem_name"] == sub["name"] and not created["planned"]
    whole = study.create(db, wid, sub["id"], None, None)
    assert study.study_out(db, wid, whole)["title"] == sub["name"] and "open problems" in study.study_out(db, wid, whole)["gap"]
    with pytest.raises(ValueError):
        study.create(db, wid, None, "  ", None)

    ctx, events = _ctx(db, llm, sources, wid, "study_plan")
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": sid}))
    planned = study.study_out(db, wid, sid)
    count = len(planned["papers"])
    assert planned["planned"] and 3 <= count <= study.MAX_PLAN and planned["candidates_considered"] >= count
    assert planned["plan_rationale"] and planned["queries"] and all(p["why"] and p["stage"] in study.STAGES for p in planned["papers"])
    order = [study.STAGES.index(p["stage"]) for p in planned["papers"]]
    assert order == sorted(order)  # reading order goes stage by stage
    in_map = {p["id"] for p in db.workspace_papers(wid)}
    assert all(p["paper_id"] in in_map for p in planned["papers"])  # plan papers join the map
    assert all(p["has_matrix"] for p in planned["papers"]) and {"type": "study_updated", "id": sid} in events
    assert "matrix_extraction" in llm.calls and db.workspace_stats(wid)["studies"] == 2

    # The reader's work survives a rebuilt plan.
    first, second = planned["papers"][0]["paper_id"], planned["papers"][1]["paper_id"]
    db.set_study_paper(sid, first, status="done", note="My own note.")
    extra = db.upsert_paper(PaperRecord(title="A paper the reader added by hand, with a long title", doi="10.9/hand"))
    db.add_study_paper(sid, extra, why="Added by hand.")
    ctx, _ = _ctx(db, llm, sources, wid, "study_plan")
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": sid}))
    rebuilt = {p["paper_id"]: p for p in study.study_out(db, wid, sid)["papers"]}
    assert rebuilt[first]["status"] == "done" and rebuilt[first]["note"] == "My own note."
    assert rebuilt[extra]["added_by"] == "user"

    # Drafted notes are appended below the reader's own, never over them.
    ctx, _ = _ctx(db, llm, sources, wid, "study_notes")
    asyncio.run(pipeline.run_study_notes(ctx, {"study_id": sid, "paper_ids": [first, second]}))
    notes = {p["paper_id"]: p["note"] for p in study.study_out(db, wid, sid)["papers"]}
    assert notes[first].startswith("My own note.") and "Draft notes" in notes[first] and "**Key idea**" in notes[second]

    # A hand-edited matrix row is kept by later extraction runs.
    db.edit_matrix_row(wid, first, {"method": "My wording of the method.", "custom": {"optimizer": "Adam"}})
    ctx, _ = _ctx(db, llm, sources, wid, "extract")
    asyncio.run(pipeline.run_extract(ctx, {"paper_ids": [first]}))
    row = db.matrix_rows(wid)[first]
    assert row["method"] == "My wording of the method." and row["edited"] and row["custom"]["optimizer"] == "Adam"

    # Hand-off: one brief with the gap, the sub-problem's state, every paper and the reader's notes.
    db.update_study(sid, overview_note="My synthesis: the field under-tests long sequences.")
    pack = study.context_pack(db, wid, sid, "full")
    text = pack["markdown"]
    assert pack["papers"] == len(rebuilt) and pack["approx_tokens"] > 200
    for expected in (planned["gap"], sub["name"], "Still open", "Checked and ruled out", "narrowed after a search", "no paper states this", "nearest solved aspect", "My synthesis: the field under-tests long sequences.",
                     "My own note.", "My wording of the method.", "## Reading list", "How to use this brief"):
        assert expected in text, expected
    assert all(p["title"] in text for p in db.study_papers(sid))
    compact = study.context_pack(db, wid, sid, "compact")
    assert compact["approx_tokens"] < pack["approx_tokens"]
    notebook = study.notebook_markdown(db, wid, sid)
    assert "- [x] **1." in notebook and "## Notes by paper" in notebook and "## Comparison matrix" in notebook
    assert study.context_pack(db, wid, "missing") is None

    # The tutor chat is grounded in the study's papers and keeps its own thread.
    from core.schemas import ChatScope
    from core.synthesis_agents import chat_stream

    async def ask(study_id):
        return [e async for e in chat_stream(llm, db, wid, "Explain the state of the art for this gap.", ChatScope(), study_id)]

    events = asyncio.run(ask(sid))
    assert events[0]["type"] == "sources" and {s["paper_id"] for s in events[0]["sources"]} <= set(rebuilt)
    assert events[-1]["type"] == "done" and "study_tutor" in llm.calls
    assert db.one("SELECT tier FROM llm_calls WHERE purpose='study_tutor'")[0] == "chat"  # the tutor answers with the chat model
    assert len(db.chat_messages(wid, sid)) == 2 and db.chat_messages(wid) == [] and db.chat_messages(wid, whole) == []

    # Stress-testing the reader's own idea still works.
    ctx, events = _ctx(db, llm, sources, wid, "critique")
    asyncio.run(pipeline.run_critique(ctx, {"idea": "Train sparse autoencoders on diffusion models and compare features across timesteps."}))
    critique = db.critiques(wid)[0]
    assert critique["verdict"] == "needs_work" and critique["closest_prior_work"] and critique["queries_used"]
    with pytest.raises(pipeline.PipelineError):
        asyncio.run(pipeline.run_critique(ctx, {"idea": "too short"}))

    # After an update, a new paper that bears on a study is flagged for it.
    sources.add_new(951, [p["openalex_id"] for p in db.workspace_papers(wid) if p["role"] == "seed"][:4])
    db.update_workspace(wid, last_run_at=(date.today() - timedelta(days=1)).isoformat())
    ctx, _ = _ctx(db, llm, sources, wid, "update")
    report = asyncio.run(pipeline.run_update(ctx, {"skip_audit": True, "skip_extract": True}))
    flagged = [a for a in report.alerts if a.kind == "study_update"]
    assert flagged and flagged[0].study_id in (sid, whole) and flagged[0].paper_id
    # ...and it is on that study's own "What's new" list, where it can be acted on.
    news = study.study_out(db, wid, flagged[0].study_id)["watch"]["items"]
    assert [(it["paper_id"], it["source"], it["state"], it["relation"]) for it in news] == [(flagged[0].paper_id, "update", "new", "relevant")]

    db.delete_study(wid, sid)
    assert db.get_study(wid, sid) is None and db.chat_messages(wid, sid) == [] and first in {p["id"] for p in db.workspace_papers(wid)}
    config.update_settings({"run_budget_usd": 2.0, "max_pdf_papers": 20})


def test_a_study_watches_its_gap_and_the_reader_decides_what_a_new_paper_means(db):
    from core.discovery import SourceUnavailable

    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    sub = db.subproblems(wid)[0]
    points = {p["point"][:19]: p for p in sub["open"]}
    gap = points["Stub open aspect A."]
    sid = study.create(db, wid, sub["id"], gap["point"], None)

    # The study knows what its gap rests on: who states it, the nearest solved aspect, how well it was checked.
    w = study.study_out(db, wid, sid)["watch"]
    assert (w["status"], w["enabled"], w["due"], w["items"], w["new_count"], w["suggested"]) == ("open", False, False, [], 0, None)
    ev = w["evidence"]
    assert ev["support"] == "corroborated" and ev["quote"] and ev["paper"]["title"] and len(ev["also_in"]) == 1
    assert ev["near_solved"]["point"] == "Stub solved aspect, offline only." and ev["check"]["status"] == "open" and not ev["narrowed_to"]
    assert study.study_out(db, wid, study.create(db, wid, None, "A topic typed by hand, with no scan behind it", None))["watch"]["evidence"] is None

    # Nothing has been published since the study began: the check says so and pays for no model call.
    def check(options=None):
        ctx, events = _ctx(db, llm, sources, wid, "study_watch")
        asyncio.run(pipeline.run_study_watch(ctx, options or {"study_id": sid}))
        return events

    check()
    w = study.study_out(db, wid, sid)["watch"]
    assert w["last_checked"] and w["last_result"]["ok"] and w["last_result"]["screened"] == 0 and w["items"] == []
    assert "study_watch" not in llm.calls

    # Four papers appear: one does the thing, one does half, one is a competitor, one is from another field.
    today = date.today()

    def publish(n, what, about="sparse autoencoders interpretability"):
        sources.corpus[f"W{n}"] = PaperRecord(
            title=f"{about.capitalize()} new paper {n} with a sufficiently long title", abstract=f"We study {about}. {what} Experiments and ablations follow.",
            year=today.year, pub_date=today.isoformat(), openalex_id=f"W{n}", doi=f"10.1/p{n}", authors=[f"New{n} Person{n}"], source="openalex")

    publish(901, "Our method closes this gap in the streaming case.")
    publish(902, "We solve part of this gap, offline only.")
    publish(903, "A different route to the same goal.")
    publish(904, "This is an unrelated field that shares the words.", about="sparse autoencoders interpretability for seismology")
    updated_before = db.get_study(wid, sid)["updated_at"]
    events = check()
    w = study.study_out(db, wid, sid)["watch"]
    assert [(it["relation"], it["state"], it["source"]) for it in w["items"]] == [("solves", "new", "watch"), ("narrows", "new", "watch"), ("relevant", "new", "watch")]
    assert w["new_count"] == 3 and w["suggested"] == "addressed" and w["status"] == "open"  # a proposal: the gap itself is untouched
    assert w["last_result"]["screened"] == 4 and w["last_result"]["found"] == 3 and all(not it["on_plan"] and not it["in_map"] for it in w["items"])
    assert {"type": "study_updated", "id": sid} in events and db.get_study(wid, sid)["updated_at"] == updated_before
    prompt = llm.prompts["study_watch"]
    assert gap["point"] in prompt and gap["quote"] in prompt and "The closest thing already solved" in prompt and "Stub solved aspect, offline only" in prompt
    assert next(study.summary_out(s) for s in db.list_studies(wid) if s["id"] == sid)["watch"] == {
        "enabled": False, "last_checked": w["last_checked"], "due": False, "status": "open", "suggested": "addressed", "new_count": 3}

    # The next check reads nothing twice.
    calls = llm.calls.count("study_watch")
    check()
    assert llm.calls.count("study_watch") == calls and len(study.study_out(db, wid, sid)["watch"]["items"]) == 3

    # The reader decides. Dismissing the claimed solution leaves "narrowed" as the open proposal.
    solves, narrows, relevant = w["items"]
    assert watch.set_item(db, wid, sid, solves["id"], "dismiss")["state"] == "dismissed"
    assert study.study_out(db, wid, sid)["watch"]["suggested"] == "narrowed"
    watch.set_item(db, wid, sid, narrows["id"], "accept")
    w = study.study_out(db, wid, sid)["watch"]
    assert w["status"] == "narrowed" and w["suggested"] is None and w["new_count"] == 1
    assert w["status_reason"]["paper"]["title"] == narrows["title"] and "streaming is still open" in w["status_reason"]["note"]
    assert "**Status: narrowed**" in study.context_pack(db, wid, sid)["markdown"] and narrows["title"] in study.notebook_markdown(db, wid, sid)
    assert watch.set_item(db, wid, sid, "nope", "dismiss") is None
    # A later check tells the model what the reader already decided, and putting the gap back to open is one step.
    publish(905, "A different route again.")
    check()
    assert "already considers the gap narrowed" in llm.prompts["study_watch"]
    watch.set_watch(db, wid, sid, reopen=True)
    w = study.study_out(db, wid, sid)["watch"]
    assert w["status"] == "open" and w["status_reason"] is None and next(it for it in w["items"] if it["id"] == narrows["id"])["state"] == "added"

    # Daily checks: only for studies that asked for them, once a day, and a failed try is repeated sooner.
    assert not any(watch.is_due(watch.state(s)) for s in db.list_studies(wid))
    watch.set_watch(db, wid, sid, enabled=True)
    assert not watch.is_due(watch.state(db.get_study(wid, sid)))  # checked a moment ago

    def backdate(**fields):
        st = db.get_study(wid, sid)
        db.update_study(sid, touch=False, data={**st["data"], "watch": {**st["data"]["watch"], **fields}})

    two_days_ago = (today - timedelta(days=2)).isoformat() + "T08:00:00Z"
    backdate(last_checked=two_days_ago, last_attempt=two_days_ago)
    assert watch.is_due(watch.state(db.get_study(wid, sid)))

    class Down(FakeSources):
        _arxiv_failures = 3

        async def oa_search(self, *a, **k):
            raise SourceUnavailable("OpenAlex request failed (HTTP 503)")

    working, sources = sources, Down()
    with pytest.raises(pipeline.PipelineError, match="could not reach the paper indexes"):
        check({})
    w = study.study_out(db, wid, sid)["watch"]
    assert w["last_checked"] == two_days_ago and not w["last_result"]["ok"] and set(w["last_result"]["trouble"]) == {"openalex_down", "arxiv_down"}
    assert not w["due"]  # tried a moment ago: again in an hour, not in a loop
    backdate(last_attempt=two_days_ago)
    sources = working
    check({})
    w = study.study_out(db, wid, sid)["watch"]
    assert w["last_checked"] != two_days_ago and w["last_result"]["ok"] and not w["due"]

    # A re-check of the scan that rules the gap out, or narrows it, reaches the study that was started from it.
    inferred = points["Stub open aspect B."]
    other = study.create(db, wid, sub["id"], inferred["point"], None)
    narrowed = next(p for p in sub["open"] if p.get("original"))  # aspect D, reworded by its check
    third = study.create(db, wid, sub["id"], narrowed["original"], None)
    ev = study.study_out(db, wid, third)["watch"]["evidence"]
    assert ev["narrowed_to"] == narrowed["point"] and ev["check"]["status"] == "narrowed"
    live = db.subproblems(wid)[0]
    solver = db.workspace_papers(wid)[0]
    live["open"] = [p for p in live["open"] if p["point"] != inferred["point"]]
    live["ruled_out"].append({"point": inferred["point"], "paper": None, "basis": "assumption", "note": "Found on re-check.",
                              "solved_by": {"title": solver["title"], "year": solver["year"], "url": "", "source": "workspace", "paper_id": solver["id"], "overlap": "Does exactly this."}})
    db.save_subproblem(wid, live)
    ctx, events = _ctx(db, llm, sources, wid, "recheck")
    assert watch.sync_all_with_scan(ctx) == 2 and watch.sync_all_with_scan(ctx) == 0
    from_scan = study.study_out(db, wid, other)["watch"]
    assert [(it["relation"], it["source"], it["paper_id"], it["note"], it["in_map"]) for it in from_scan["items"]] == [("solves", "scan", solver["id"], "Does exactly this.", True)]
    assert from_scan["suggested"] == "addressed" and {"type": "study_updated", "id": other} in events
    carried = study.study_out(db, wid, third)["watch"]["items"]
    assert [(it["relation"], it["source"]) for it in carried] == [("narrows", "scan")] and narrowed["point"] in carried[0]["note"]
    config.update_settings({"run_budget_usd": 2.0, "max_pdf_papers": 20})


def test_a_reading_plan_is_as_long_as_the_niche_needs_and_never_over_the_ceiling(db):
    """No target count: a thin niche gets a short plan, a rich one a long plan, capped at 30."""
    config.reset_cache()

    class Planner(FakeLLM):
        take = 0

        def _answer(self, schema, prompt, purpose):
            if schema == "LLMReadingPlan":
                nums = self._numbers(prompt)[: self.take]
                return {"items": [{"n": n, "stage": "core", "depth": "read", "why": "w", "look_for": ""} for n in nums] + [{"n": 999, "stage": "core", "why": "out of range"}],
                        "rationale": "r", "not_covered": ""}
            return super()._answer(schema, prompt, purpose)

    llm, sources = Planner(db), FakeSources()
    for n in range(300, 360):  # a rich niche: sixty on-topic papers
        sources.add_new(n, [])
    wid = db.create_workspace("t", "sparse autoencoders interpretability", "", {})
    sizes = {}
    for take in (4, 45):
        llm.take = take
        sid = study.create(db, wid, None, "sparse autoencoders interpretability of new results", None)
        ctx, _ = _ctx(db, llm, sources, wid, "study_plan")
        asyncio.run(study.build_plan(ctx, sid, fetch=False))
        sizes[take] = len(study.study_out(db, wid, sid)["papers"])
    assert sizes[4] == 4 and sizes[45] == study.MAX_PLAN == 30

    # Without a model there is still a plan, chosen by vocabulary match.
    config.update_settings({"provider": "gemini", "api_keys": {"gemini": ""}})
    sid = study.create(db, wid, None, "sparse autoencoders interpretability of new results", None)
    ctx, _ = _ctx(db, LLMClient(db), sources, wid, "study_plan")
    asyncio.run(study.build_plan(ctx, sid, fetch=False))
    plain = study.study_out(db, wid, sid)
    assert 1 <= len(plain["papers"]) <= 20 and "without a model" in plain["plan_rationale"]


def test_what_the_reader_did_with_a_paper_follows_it_into_every_study_and_workspace(db, tmp_path):
    a = db.create_workspace("A", "sparse autoencoders", "", {})
    b = db.create_workspace("B", "circuit discovery", "", {})
    paper = db.upsert_paper(PaperRecord(title="A paper that two studies in two workspaces both need", year=2025, doi="10.1/shared"))
    other = db.upsert_paper(PaperRecord(title="A paper that only the second study has on its plan", year=2025, doi="10.1/other"))
    first = study.create(db, a, None, "Features split when the dictionary grows", None)
    second = study.create(db, b, None, "Attribution is unstable across random seeds", None)
    db.add_study_paper(first, paper)
    db.add_study_paper(second, paper)
    db.add_study_paper(second, other)

    # Read and annotated in one study: read and annotated in the other, in another workspace.
    db.set_study_paper(first, paper, status="done", note="The ablation in section 4 is the part to reuse.", stage="core")
    there = {p["id"]: p for p in db.study_papers(second)}
    assert (there[paper]["read_status"], there[paper]["study_note"]) == ("done", "The ablation in section 4 is the part to reuse.")
    assert there[other]["read_status"] == "todo" and there[paper]["stage"] == "context"  # where it sits on a plan stays that plan's business
    assert [s["done_count"] for s in db.list_studies(b)] == [1]
    shown = study.study_out(db, b, second)
    held = next(p for p in shown["papers"] if p["paper_id"] == paper)
    assert held["status"] == "done" and held["note"].startswith("The ablation") and shown["done_count"] == 1
    assert held["also_in"] == [{"study_id": first, "title": "Features split when the dictionary grows", "workspace_id": a, "workspace_name": "A"}]
    assert next(p for p in shown["papers"] if p["paper_id"] == other)["also_in"] == []

    # A plan built later that includes the paper finds it already read, with its notes. Nothing has to be copied.
    third = study.create(db, b, None, "A third question that needs the same paper", None)
    db.set_study_plan(third, [{"paper_id": paper, "stage": "foundations", "depth": "deep", "why": "It defines the setting.", "look_for": ""}])
    arrived = db.study_papers(third)[0]
    assert (arrived["read_status"], arrived["study_note"], arrived["stage"]) == ("done", "The ablation in section 4 is the part to reuse.", "foundations")
    # A change anywhere is a change everywhere, in both directions.
    db.set_study_paper(third, paper, status="reading", note="The ablation in section 4 is the part to reuse.\n\nAlso check appendix B.")
    assert db.study_papers(first)[0]["read_status"] == "reading" and db.study_papers(first)[0]["study_note"].endswith("Also check appendix B.")
    # A paper the reader has worked on stays on a plan that is rebuilt without it; an untouched one goes.
    item = {"stage": "core", "depth": "read", "why": "", "look_for": ""}
    db.set_study_plan(third, [{"paper_id": paper, **item}, {"paper_id": other, **item}])
    db.set_study_plan(third, [])
    assert [p["id"] for p in db.study_papers(third)] == [paper]
    # Deleting a study does not delete what was learned from its papers.
    db.delete_study(a, first)
    assert db.reading(paper)["status"] == "reading" and len(db.studies_holding(paper)) == 2

    # Two library records that turn out to be one work: the record follows, with the further status and both notes.
    twin = db.upsert_paper(PaperRecord(title="The same work under an earlier title, before the two were linked", year=2024, doi="10.1/twin"))
    db.set_reading(twin, status="done", note="Read the preprint.")
    db._merge_papers(paper, twin)
    assert db.reading(paper) | {"updated_at": None} == {"status": "done", "updated_at": None, "step": 0,
                                                         "note": "The ablation in section 4 is the part to reuse.\n\nAlso check appendix B.\n\n---\n\nRead the preprint."}
    assert db.reading(twin) == {"status": "todo", "note": "", "step": 0, "updated_at": None}

    # A library from before this: status and notes were kept per study. Opening it folds them into the paper's record:
    # the furthest status counts, and notes from different studies are joined under the study they came from.
    old = Database(tmp_path / "older.sqlite3")
    w = old.create_workspace("W", "q", "", {})
    pid = old.upsert_paper(PaperRecord(title="A paper read in one study and annotated in another, long ago", year=2023, doi="10.1/old"))
    quiet = old.upsert_paper(PaperRecord(title="A paper nobody has touched in any study of this library", year=2023, doi="10.1/quiet"))
    s1, s2 = old.create_study(w, "First study", "gap one", None), old.create_study(w, "Second study", "gap two", None)
    for sid in (s1, s2):
        old.add_study_paper(sid, pid)
    old.add_study_paper(s1, quiet)
    old.execute("UPDATE study_papers SET status='done', note='Key result in table 2.' WHERE study_id=? AND paper_id=?", (s1, pid))
    old.execute("UPDATE study_papers SET status='reading', note='Compare with our baseline.' WHERE study_id=? AND paper_id=?", (s2, pid))
    old.execute("DELETE FROM reading")
    old.execute("PRAGMA user_version = 0")
    old.close()
    reopened = Database(tmp_path / "older.sqlite3")
    record = reopened.reading(pid)
    assert record["status"] == "done" and record["note"] == "*From the study “First study”*\n\nKey result in table 2.\n\n---\n\n*From the study “Second study”*\n\nCompare with our baseline."
    assert reopened.reading(quiet)["status"] == "todo" and {p["read_status"] for p in reopened.study_papers(s2)} == {"done"}
    reopened.set_study_paper(s2, pid, status="todo")
    reopened.close()
    assert Database(tmp_path / "older.sqlite3").reading(pid)["status"] == "todo"  # folded once; the reader's later change is not undone


def test_a_study_can_cover_a_gap_a_sub_problem_or_the_whole_field(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    wid = db.create_workspace("Interpretability", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20})
    with pytest.raises(ValueError, match="Build the map first"):
        study.create(db, wid, None, None, None, level="field")
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    sub = db.subproblems(wid)[0]

    one_gap = study.create(db, wid, sub["id"], sub["open"][0]["point"], None)
    whole_sub = study.create(db, wid, sub["id"], None, None)
    field = study.create(db, wid, None, None, None, level="field")
    levels = {s["id"]: study.summary_out(s)["level"] for s in db.list_studies(wid)}
    assert levels == {one_gap: "gap", whole_sub: "subproblem", field: "field"}
    assert db.get_study(wid, field)["title"] == "The field: Interpretability" and db.get_study(wid, field)["gap"] == "The field as a whole: sparse autoencoders interpretability"
    # Studies made before the levels were named are recognised by how they were created.
    assert study.level_of({"data": {}, "subproblem": {"name": "X"}, "gap": "The open problems in X: a; b."}) == "subproblem"
    assert study.level_of({"data": {}, "subproblem": {"name": "X"}, "gap": "One open aspect of X."}) == "gap"

    # A plan for the field is not searched for like a gap. Its candidates are what the map's papers build on, the scan's
    # key papers and the papers behind its gaps, and recent fast-rising work, each with the reason it is a candidate.
    searches = sources.search_calls
    ctx, events = _ctx(db, llm, sources, wid, "study_plan")
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": field, "skip_extract": True}))
    asked = llm.prompts["study_plan_field"]
    for needle in ("<field>sparse autoencoders interpretability</field>", "Build the reading plan for the WHOLE FIELD", "candidate because:",
                   "papers of this map build on it", "key paper of the sub-problem “Synthetic Sub-Problem", "states an open gap of “Synthetic Sub-Problem",
                   "the papers that changed the field's direction", "- Synthetic Sub-Problem 1 (", "Open: Stub title 1"):
        assert needle in asked, needle
    assert sources.search_calls - searches <= 1  # one look for a survey; no niche search
    planned = study.study_out(db, wid, field)
    in_map = {p["id"] for p in db.workspace_papers(wid, include_hidden=True)}
    assert planned["level"] == "field" and planned["planned"] and len(planned["papers"]) >= 3 and {p["paper_id"] for p in planned["papers"]} <= in_map
    assert planned["plan_rationale"] and {"type": "study_updated", "id": field} in events
    # The plan of a whole sub-problem is told to favour what changed its direction and what defines its gaps; a gap's plan is not.
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": whole_sub, "skip_extract": True}))
    assert "This plan is for a whole sub-problem, not one gap" in llm.prompts["study_plan"]
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": one_gap, "skip_extract": True}))
    assert "This plan is for a whole sub-problem" not in llm.prompts["study_plan"]
    # A paper read while studying the gap is already read on the field's plan when both hold it.
    both = {p["paper_id"] for p in planned["papers"]} & {p["id"] for p in db.study_papers(one_gap)}
    if both:
        pid = next(iter(both))
        db.set_study_paper(one_gap, pid, status="done")
        assert next(p for p in study.study_out(db, wid, field)["papers"] if p["paper_id"] == pid)["status"] == "done"
    # Without a model the field's plan is made from the same signals, staged by the kind of reason.
    bare = study.create(db, wid, None, None, "Field, no model", level="field")
    llm.ready = lambda: False
    asyncio.run(pipeline.run_study_plan(ctx, {"study_id": bare, "skip_extract": True}))
    assert len(db.study_papers(bare)) >= 3 and "without a model" in study.study_out(db, wid, bare)["plan_rationale"]


_PAPER_PAGES = [
    ("Sparse dictionaries that do not split their features\n\n"
     "Abstract. Sparse autoencoders are widely used to find interpretable features, but a feature learned at one dictionary size "
     "often splits into several when the dictionary grows, which makes any circuit built on it unstable. We introduce a nested "
     "training objective that ties each small dictionary to a prefix of a larger one. Across four language models the fraction of "
     "features that split falls from 41 percent to 9 percent while reconstruction error is unchanged. We conclude that feature "
     "splitting is an artefact of how dictionaries are trained and not a property of the representations themselves."),
    ("2 Method\n\n"
     "We train a single encoder whose first k latents must reconstruct the activation on their own, for every k in a fixed ladder "
     "of sizes. The loss is the sum of the reconstruction errors over the ladder, so that a small dictionary is always a prefix of "
     "the larger one. We define a feature as split when its nearest neighbours in the larger dictionary together cover its "
     "activations. All experiments use residual stream activations at the middle layer of each model, the same token budget, and "
     "the standard top-k baseline. Figure 2: the fraction of split features as the dictionary grows, for the baseline and for "
     "the nested objective."),
    ("5 Limitations\n\n"
     "Our analysis assumes that a feature is well described by its top activating examples, which may not hold for features "
     "that fire weakly on many inputs. The evaluation covers language models only and a single layer in each, so we cannot say "
     "whether the result transfers to vision models or to other depths. Splitting was measured with one similarity threshold and "
     "the numbers move when it changes. Whether nested dictionaries also make downstream circuits more stable is left open.\n\n"
     "References\n\n"
     "[1] A. Author. A study of dictionary learning that nobody should ever highlight in a reading guide. 2023.\n"
     "[2] B. Writer. Another reference with enough words in it to be found if someone went looking for it. 2024."),
]


def _write_pdf(path: Path, pages: list[str] = _PAPER_PAGES) -> None:
    import pymupdf

    doc = pymupdf.open()
    for body in pages:
        page = doc.new_page(width=595, height=842)
        y = 72.0
        for block in body.split("\n\n"):
            used = page.insert_textbox(pymupdf.Rect(72, y, 523, 800), block, fontsize=11, fontname="helv")
            y = 800 - used + 14 if used >= 0 else y + 60
    doc.save(path)
    doc.close()


def test_a_paper_is_marked_for_three_passes_and_every_mark_is_a_passage_that_is_really_there(db):
    wid = db.create_workspace("W", "sparse autoencoders", "", {})
    pid = db.upsert_paper(PaperRecord(title="Sparse dictionaries that do not split their features", year=2025, doi="10.1/nested",
                                      authors=["Ada Reader"], abstract="A nested objective."))
    db.add_to_workspace(wid, pid, "manual", "manual", False, "test")
    sid = study.create(db, wid, None, "Features split when the dictionary grows", None)
    db.add_study_paper(sid, pid, why="It names the cause of splitting.")
    _write_pdf(config.pdf_dir() / f"{pid}.pdf")

    # The PDF's own words, where they sit, and where the reference list begins.
    text = reader.paper_text(pid)
    assert len(text.pages) == 3 and text.references_at and text.references_at[0] == 2
    first = text.pages[0]
    assert all(0 <= w[0] < w[2] <= 1 and 0 <= w[1] < w[3] <= 1 for w in first.words)
    assert reader.page_words(text, 1)[0][4] == "Sparse" and reader.page_words(text, 9) == []
    body, truncated = reader.body_pages(text, reader.GUIDE_CHARS)
    assert [n for n, _ in body] == [1, 2, 3] and not truncated and "nobody should ever highlight" not in body[2][1]

    # A quotation is found whatever the line breaks did to it, on the page it is on, not the page it was said to be on.
    found = reader.locate(text, "the fraction of features   that split falls from 41 percent to 9 percent", 3)
    assert found["page"] == 1 and len(found["rects"]) >= 1 and found["quote"].startswith("the fraction of features that split")
    assert all(0 < r[2] <= 1 and 0 < r[3] < 0.05 for r in found["rects"])  # one thin box per line of text
    two_lines = reader.locate(text, "We train a single encoder whose first k latents must reconstruct the activation on their own, for every k in a fixed ladder", 2)
    assert two_lines["page"] == 2 and len(two_lines["rects"]) == 2
    assert reader.locate(text, "a sentence the authors never wrote anywhere in this paper", 1) is None
    assert reader.locate(text, "A study of dictionary learning that nobody should ever highlight in a reading guide", 3) is None  # the reference list
    assert reader.locate(text, "too short", 1) is None

    # The guide: marks for three passes, each a passage that is really in the PDF, in that pass's colour.
    llm = FakeLLM(db)
    ctx, _ = _ctx(db, llm, FakeSources(), wid, "build")
    db.add_annotations(pid, [reader.clean_annotation({"kind": "highlight", "page": 1, "color": "#3B9BF5", "quote": "mine",
                                                      "data": {"rects": [[0.1, 0.1, 0.3, 0.02]]}})])
    guide = asyncio.run(reader.build_guide(ctx, pid, sid))
    assert "It names the cause of splitting." in llm.prompts["reader_guide"] and "Features split when the dictionary grows" in llm.prompts["reader_guide"]
    assert "nobody should ever highlight" not in llm.prompts["reader_guide"]
    marks = db.annotations(pid, source="guide")
    assert guide["asked"] == 15 and guide["placed"] == len(marks) == 13  # the invented passage and the repeat are gone; the unknown kind never arrived
    assert {m["step"] for m in marks} == {1, 2, 3} and guide["counts"] == {"1": 4, "2": 5, "3": 4}
    assert all(m["color"] == reader.STEP_COLOR[m["step"]] and reader.KIND_STEP[m["label"]] == m["step"] for m in marks)
    for m in marks:
        page = text.pages[m["page"] - 1]
        assert reader._norm(m["quote"]) in page.stream and m["data"]["rects"] and m["note"].startswith("Stub")
    assert guide["five"]["category"].startswith("Stub") and guide["checks"]["3"] == ["Stub: what does it assume?"]
    assert guide["focus"] == {"study_id": sid, "title": db.get_study(wid, sid)["title"]}
    assert db.reading_guide(pid)["placed"] == 13

    # Marking again replaces the guide's marks and leaves the reader's own alone.
    asyncio.run(reader.build_guide(ctx, pid, None))
    assert len(db.annotations(pid, source="guide")) == 13 and [a["quote"] for a in db.annotations(pid, source="user")] == ["mine"]

    # A paper with no PDF, or a PDF with no text, is refused with a reason.
    bare = db.upsert_paper(PaperRecord(title="A paper with no file at all behind its record", year=2025, doi="10.1/bare"))
    with pytest.raises(ValueError, match="no PDF"):
        asyncio.run(reader.build_guide(ctx, bare, None))
    _write_pdf(config.pdf_dir() / f"{bare}.pdf", ["Scanned page."] * 8)
    with pytest.raises(ValueError, match="no text"):
        asyncio.run(reader.build_guide(ctx, bare, None))

    # The tutor is told the page the reader is on and the passage they point at; the thread is the paper's own.
    paper = db.get_paper(pid)

    async def ask() -> list[dict]:
        return [e async for e in reader.chat_stream(llm, db, wid, paper, "What does this mean?", page=2,
                                                    quote="a small dictionary is always a prefix of the larger one", study_id=sid)]

    events = asyncio.run(ask())
    assert events[0]["type"] == "sources" and events[-1]["type"] == "done"
    thread = db.chat_messages(wid, reader.thread_of(pid))
    assert [m["role"] for m in thread] == ["user", "assistant"] and thread[0]["content"].startswith("> a small dictionary is always a prefix")
    assert "(p. 2)" in thread[0]["content"] and db.chat_messages(wid) == [] and db.chat_messages(wid, sid) == []
    sent = [p for p in llm.calls if p == "reader_tutor"]
    assert len(sent) == 1

    # What the reader drew and marked goes into the PDF as standard annotations another program can show.
    db.add_annotations(pid, [
        reader.clean_annotation({"kind": "ink", "page": 2, "color": "#E03131", "data": {"pts": [0.2, 0.2, 0.25, 0.22, 0.3, 0.2], "w": 0.004}}),
        reader.clean_annotation({"kind": "note", "page": 3, "data": {"x": 0.8, "y": 0.1}, "note": "Check the threshold."}),
    ])
    import pymupdf

    with pymupdf.open(stream=reader.annotated_pdf(db, pid), filetype="pdf") as out:
        kinds = [a.type[1] for page in out for a in page.annots()]
        assert kinds.count("Highlight") == 14 and kinds.count("Ink") == 1 and kinds.count("Text") == 1
        notes = [a.info["content"] for a in out[2].annots()]
        assert "Check the threshold." in notes and any(n.startswith("Pass 3: ") for n in notes)
    assert reader.marks_as_notes(db, pid) == "- “mine” (p. 1)\n- Note on p. 3: Check the threshold."

    # What a device sends is checked before it is kept.
    with pytest.raises(ValueError):
        reader.clean_annotation({"kind": "stamp", "page": 1})
    with pytest.raises(ValueError):
        reader.clean_annotation({"kind": "highlight", "page": 0, "data": {"rects": [[0, 0, 1, 1]]}})
    with pytest.raises(ValueError):
        reader.clean_annotation({"kind": "ink", "page": 1, "data": {"pts": [0.1]}})
    cleaned = reader.clean_annotation({"kind": "ink", "page": 1, "color": "red; drop", "id": "x", "data": {"pts": [0.1, 0.2, 9, -9], "w": 5, "tool": "marker"}})
    assert cleaned["color"] == reader.INK_COLORS[0] and cleaned["id"] is None and cleaned["data"] == {"pts": [0.1, 0.2, 1.5, -0.5], "w": 0.05, "tool": "marker"}

    # Two records that turn out to be one paper: the marks, the guide, the pass reached and the conversation follow the kept one.
    db.set_reading(pid, status="reading", step=2)
    twin = db.upsert_paper(PaperRecord(title="Sparse dictionaries that do not split their features (preprint record)", year=2025, arxiv_id="2501.00001"))
    kept = db.upsert_paper(PaperRecord(title="Sparse dictionaries that do not split their features", year=2025, doi="10.1/nested", arxiv_id="2501.00001"))
    survivor = kept if db.get_paper(kept) else twin
    gone = pid if survivor != pid else twin
    if gone == pid:  # whichever record was kept, nothing the reader did is lost
        assert len(db.annotations(survivor)) == 16 and db.reading_guide(survivor) and db.reading(survivor)["step"] == 2
        assert len(db.chat_messages(wid, reader.thread_of(survivor))) == 2
    else:
        assert len(db.annotations(pid)) == 16 and db.reading(pid)["step"] == 2


def test_a_study_goes_to_zotero_and_what_is_annotated_there_comes_back(db):
    import pymupdf

    wid = db.create_workspace("W", "sparse autoencoders", "", {})
    sid = study.create(db, wid, None, "Features split when the dictionary grows", "Splitting study")
    nested = db.upsert_paper(PaperRecord(title="Sparse dictionaries that do not split their features", year=2025, doi="10.1/zot-nested",
                                         authors=["Ada Reader", "Grace B. Hopper"], venue="Journal of Dictionaries", abstract="A nested objective."))
    preprint = db.upsert_paper(PaperRecord(title="A preprint about ladders of dictionary sizes", year=2026, arxiv_id="2601.00001", authors=["Plato"]))
    known = db.upsert_paper(PaperRecord(title="Scaling and evaluating sparse autoencoders", year=2025, doi="10.1/zot-known", authors=["Leo Gao"],
                                        venue="International Conference on Learning Representations"))
    for position, (pid, stage) in enumerate([(nested, "core"), (preprint, "frontier"), (known, "foundations")]):
        db.add_to_workspace(wid, pid, "manual", "manual", False, "test")
        db.add_study_paper(sid, pid, stage=stage)
    db.set_reading(nested, status="reading", note="## What it claims\n\n- Splitting is an **artefact** of training.\n- See [the code](https://example.org/code).\n\n> check table 2")
    db.update_study(sid, overview_note="Nested objectives look like the way forward.")
    _write_pdf(config.pdf_dir() / f"{nested}.pdf")
    db.add_annotations(nested, [
        reader.clean_annotation({"kind": "highlight", "page": 1, "color": "#3B9BF5", "quote": "mine", "data": {"rects": [[0.2, 0.3, 0.4, 0.015]]}}),
        {"page": 2, "kind": "highlight", "source": "guide", "step": 2, "label": "method", "color": reader.STEP_COLOR[2], "quote": "theirs",
         "note": "The key step.", "data": {"rects": [[0.1, 0.2, 0.5, 0.015]]}},
    ])

    # The reader's library already has one of the papers, filed and tagged their own way.
    fake = FakeZotero()
    fake.refuse_fields = {"archiveID"}  # an older schema: the preprint has to go in its plain form
    theirs = fake.add({"itemType": "conferencePaper", "title": "Scaling and Evaluating Sparse Autoencoders", "DOI": "10.1/ZOT-KNOWN",
                       "tags": [{"tag": "to-cite"}, {"tag": "Read"}], "collections": ["OLDCOLL1"], "creators": [], "abstractNote": "Their own abstract."})
    client = fake.client()
    z = zotero.Zotero("goodkey", client)

    async def sync(with_pdfs: bool = True) -> dict:
        await z.whoami()
        return await zotero.sync_study(db, wid, sid, z, with_pdfs)

    report = asyncio.run(sync())
    assert (report["created"], report["matched"], report["updated"], report["notes"], report["pdfs"]) == (2, 1, 1, 2, 1) and not report["problems"]
    [collection] = fake.collections.values()
    assert collection["data"]["name"] == "Splitting study" and report["collection"] == collection["key"]
    by_title = {i["data"].get("title"): i["data"] for i in fake.items.values() if i["data"].get("title")}
    article = by_title["Sparse dictionaries that do not split their features"]
    assert article["itemType"] == "journalArticle" and article["publicationTitle"] == "Journal of Dictionaries" and article["DOI"] == "10.1/zot-nested"
    assert article["creators"][1] == {"creatorType": "author", "firstName": "Grace B.", "lastName": "Hopper"}
    assert {t["tag"] for t in article["tags"]} == {"ResearchOS", "Core methods", "Reading"} and article["collections"] == [collection["key"]]
    plain = by_title["A preprint about ladders of dictionary sizes"]
    assert plain["itemType"] == "journalArticle" and "archiveID" not in plain and "arXiv: 2601.00001" in plain["extra"]
    assert plain["creators"] == [{"creatorType": "author", "name": "Plato"}]
    # The item the library already had is matched, not copied: its own details, tags and collection stay.
    mine = fake.items[theirs]["data"]
    assert len([i for i in fake.items.values() if (i["data"].get("DOI") or "").lower() == "10.1/zot-known"]) == 1
    assert mine["abstractNote"] == "Their own abstract." and mine["title"] == "Scaling and Evaluating Sparse Autoencoders"
    assert {t["tag"] for t in mine["tags"]} == {"to-cite", "ResearchOS", "Foundations", "To read"}  # "Read" was ours to manage, "to-cite" was not
    assert mine["collections"] == ["OLDCOLL1", collection["key"]]
    # Notes: the reader's on the paper as a child note, the study's synthesis in the collection.
    notes = [i["data"] for i in fake.items.values() if i["data"]["itemType"] == "note"]
    child = next(n for n in notes if n.get("parentItem"))
    assert fake.items[child["parentItem"]]["data"]["title"].startswith("Sparse dictionaries")
    assert "<h1>ResearchOS notes</h1>" in child["note"] and "<h3>What it claims</h3>" in child["note"]
    assert "<li>Splitting is an <strong>artefact</strong> of training.</li>" in child["note"] and '<a href="https://example.org/code">the code</a>' in child["note"]
    assert "<blockquote><p>check table 2</p></blockquote>" in child["note"]
    loose = next(n for n in notes if not n.get("parentItem"))
    assert loose["collections"] == [collection["key"]] and "Synthesis: Splitting study" in loose["note"]
    # The PDF went up under the paper with the marks made here written into it.
    [attachment] = [i for i in fake.items.values() if i["data"]["itemType"] == "attachment"]
    assert attachment["data"]["parentItem"] == child["parentItem"] and attachment["data"]["title"] == "PDF (ResearchOS)" and attachment["data"]["md5"]
    with pymupdf.open(stream=fake.files_stored[attachment["key"]], filetype="pdf") as sent:
        assert sorted(a.type[1] for page in sent for a in page.annots()) == ["Highlight", "Highlight"]

    # In Zotero the reader annotates that PDF. Zotero measures from the bottom left, in points.
    att = attachment["key"]
    fake.annotate(att, "highlight", {"pageIndex": 0, "rects": [[72, 700, 300, 712], [72, 686, 200, 698]]}, annotationText="a nested training objective",
                  annotationComment="This is the idea.", annotationColor="#5fb236")
    fake.annotate(att, "underline", {"pageIndex": 1, "rects": [[72, 500, 172, 512]]}, annotationText="single encoder")
    fake.annotate(att, "note", {"pageIndex": 2, "rects": [[500, 780, 522, 802]]}, annotationComment="Ask about the threshold.")
    fake.annotate(att, "ink", {"pageIndex": 0, "width": 2, "paths": [[100, 100, 150, 120, 200, 100], [300, 300, 310, 310]]})
    fake.annotate(att, "image", {"pageIndex": 1, "rects": [[100, 200, 300, 400]]}, annotationComment="The key figure.")
    # ...and imports the annotations that were inside the PDF, so one of ours comes back as Zotero's.
    fake.annotate(att, "highlight", {"pageIndex": 0, "rects": [[0.2 * 595, 842 * (1 - 0.3 - 0.015), 0.6 * 595, 842 * (1 - 0.3)]]}, annotationText="mine")
    writes_before = [c for c in fake.calls if c.startswith("POST")]
    second = asyncio.run(sync())
    assert (second["created"], second["matched"], second["updated"], second["notes"], second["pdfs"], second["pdfs_unchanged"]) == (0, 0, 0, 0, 0, 1)
    assert [c for c in fake.calls if c.startswith("POST")] == writes_before  # nothing changed here, so nothing was written there
    back = {m["id"]: m for m in db.annotations(nested, source="zotero")}
    assert second["annotations"] == len(back) == 6  # highlight, underline, note, two pen strokes, the boxed area; our own is not doubled
    high = next(m for m in back.values() if m["label"] == "highlight")
    assert high["page"] == 1 and high["quote"] == "a nested training objective" and high["note"] == "This is the idea." and high["color"] == "#5fb236"
    assert high["data"]["rects"][0] == [round(72 / 595, 4), round(1 - 712 / 842, 4), round(228 / 595, 4), round(12 / 842, 4)] and len(high["data"]["rects"]) == 2
    under = next(m for m in back.values() if m["label"] == "underline")
    assert under["kind"] == "highlight" and under["data"]["rects"][0][3] < 0.003 and under["data"]["rects"][0][1] > 1 - 512 / 842  # a line under the words
    pin = next(m for m in back.values() if m["label"] == "note")
    assert pin["kind"] == "note" and pin["page"] == 3 and pin["note"] == "Ask about the threshold." and abs(pin["data"]["y"] - (1 - 802 / 842)) < 1e-3
    strokes = sorted((m for m in back.values() if m["label"] == "ink"), key=lambda m: m["id"])
    assert [len(m["data"]["pts"]) for m in strokes] == [6, 4] and strokes[0]["data"]["pts"][:2] == [round(100 / 595, 4), round(1 - 100 / 842, 4)]
    area = next(m for m in back.values() if m["label"] == "image")
    assert area["kind"] == "ink" and len(area["data"]["pts"]) == 10 and area["note"] == "The key figure."
    assert all(m["source"] == "zotero" for m in back.values()) and len(db.annotations(nested, source="user")) == 1
    assert "a nested training objective" in reader.marks_as_notes(db, nested)  # a highlight made in Zotero is the reader's own too

    # A new mark here, a paper finished, a study renamed: only those travel. Zotero's annotations stay on the PDF.
    db.add_annotations(nested, [reader.clean_annotation({"kind": "ink", "page": 1, "data": {"pts": [0.5, 0.5, 0.6, 0.6], "w": 0.003}})])
    db.set_reading(known, status="done")
    db.update_study(sid, title="Splitting, renamed")
    old_md5 = attachment["data"]["md5"]
    third = asyncio.run(sync())
    assert (third["created"], third["updated"], third["pdfs"], third["annotations"]) == (0, 1, 1, 6) and collection["data"]["name"] == "Splitting, renamed"
    assert {t["tag"] for t in fake.items[theirs]["data"]["tags"]} == {"to-cite", "ResearchOS", "Foundations", "Read"}
    assert attachment["data"]["md5"] != old_md5 and len([i for i in fake.items.values() if i["data"]["itemType"] == "attachment"]) == 1
    with pymupdf.open(stream=fake.files_stored[att], filetype="pdf") as sent:
        kinds = sorted(a.type[1] for page in sent for a in page.annots())
    assert kinds == ["Highlight", "Highlight", "Ink"]  # ours only: what was made in Zotero is not sent back to it
    assert len([i for i in fake.items.values() if i["data"].get("parentItem") == att]) == 6

    # An annotation removed in Zotero disappears here; a paper thrown away there is made again.
    gone = next(k for k, i in fake.items.items() if i["data"].get("annotationType") == "note")
    del fake.items[gone]
    fake.items[theirs]["data"]["deleted"] = 1
    fourth = asyncio.run(sync(with_pdfs=False))
    assert fourth["annotations"] == 5 and fourth["created"] == 1 and fourth["pdfs"] == 0
    assert len([i for i in fake.items.values() if (i["data"].get("DOI") or "").lower() == "10.1/zot-known" and not i["data"].get("deleted")]) == 1

    # Storage full: the PDF stays behind, with the reason, and everything else is still synced.
    _write_pdf(config.pdf_dir() / f"{preprint}.pdf")
    fake.quota_full = True
    full = asyncio.run(sync())
    assert full["storage_full"] and full["pdfs"] == 0 and any("storage is full" in p for p in full["problems"])
    fake.quota_full = False
    assert asyncio.run(sync())["pdfs"] == 1

    # What a sync would send, before it is sent; and a paper whose PDF is not in Zotero has nothing to bring back.
    assert zotero.estimate(db, "4242", sid) == {"pdf_count": 0, "pdf_bytes": 0}
    assert zotero.estimate(db, "someone-else", sid)["pdf_count"] == 2
    assert asyncio.run(zotero.pull_paper(db, z, known)) is None

    # A key Zotero does not know, and a key that may not write, are explained.
    with pytest.raises(zotero.ZoteroError, match="does not recognise this key"):
        asyncio.run(zotero.Zotero("wrong", client).whoami())
    fake.write = False
    assert asyncio.run(z.whoami()) == {"user_id": "4242", "username": "reader", "library": True, "write": False, "files": True, "notes": True}
    db.set_reading(preprint, status="done")  # something to write, with a key that may not
    with pytest.raises(zotero.ZoteroError, match="write access"):
        asyncio.run(zotero.sync_study(db, wid, sid, z, False))
    asyncio.run(client.aclose())


def test_workspaces_merge_into_a_new_one_with_each_paper_once_and_the_sources_left_alone(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    a = db.create_workspace("Autoencoders", "sparse autoencoders interpretability", "", {"max_seeds": 8, "max_nodes": 20, "year_from": 2019})
    b = db.create_workspace("Circuits", "circuit discovery attribution", "", {"max_seeds": 6, "max_nodes": 20,
                            "custom_columns": [{"key": "gpu", "label": "GPU hours", "question": "How many GPU hours?"}]})
    for wid in (a, b):
        ctx, _ = _ctx(db, llm, sources, wid, "build")
        asyncio.run(pipeline.run_build(ctx, {"skip_audit": True, "skip_extract": True}))
    in_a, in_b = ({p["id"]: p for p in db.workspace_papers(w, include_hidden=True)} for w in (a, b))
    assert in_a and in_b and not set(in_a) & set(in_b)  # two communities that share nothing yet

    # Three papers of A are also put into B, each with something the reader or an audit left on it.
    starred, noted, hidden_once = list(in_a)[:3]
    for pid in (starred, noted, hidden_once):
        db.add_to_workspace(b, pid, "neighbor", "r", False)
    db.set_wp(a, starred, starred=1)
    db.set_wp(a, noted, note="From the autoencoder side.")
    db.set_wp(b, noted, note="From the circuits side.", relevance=9.5, relevance_reason="central")
    db.set_wp(a, hidden_once, hidden=1)
    hidden_everywhere = list(in_a)[3]
    db.add_to_workspace(b, hidden_everywhere, "seed", "r", False)
    db.set_wp(a, hidden_everywhere, hidden=1)
    db.set_wp(b, hidden_everywhere, hidden=1)
    # The same citation audited in both maps: the more confident verdict is the one to keep.
    db.add_edge(a, starred, noted, "r", False)
    db.add_edge(b, starred, noted, "r", False)
    db.set_edge(a, starred, noted, stance="contrasting", confidence=0.9, contexts=["Unlike [3], we do not assume this."], evidence="Unlike [3]")
    db.set_edge(b, starred, noted, stance="supporting", confidence=0.4, contexts=["As in [3]."])
    # Matrix rows: a hand-edited row wins over a full-text one, a full-text one over an abstract one, and no custom answer is lost.
    db.save_matrix_row(a, starred, {"method": "From the abstract.", "custom": {"speed": "fast"}}, "abstract", "m")
    db.save_matrix_row(b, starred, {"method": "From the full text.", "custom": {"gpu": "12"}}, "fulltext", "m")
    db.save_matrix_row(b, noted, {"method": "Extracted."}, "fulltext", "m")
    db.edit_matrix_row(a, noted, {"method": "My own wording."})
    db.mark_seen(b, [("p-judged-and-rejected", 1.5)])
    # A preprint added to one map and its published version added to the other are one paper to the library
    # (it knows a paper by DOI, arXiv id, OpenAlex id or its full title), so the merge holds it once.
    preprint = db.upsert_paper(PaperRecord(title="Feature Dictionaries Recovered From Residual Streams At Scale", year=2024, doi="10.1/preprint", authors=["Ada Lovelace"]))
    published = db.upsert_paper(PaperRecord(title="Feature dictionaries recovered from residual streams at scale", year=2025, doi="10.9/published",
                                            authors=["Ada Lovelace", "Bo Chen"], abstract="We recover feature dictionaries from residual streams.", citation_count=40))
    assert preprint == published
    db.add_to_workspace(a, preprint, "manual", "r", False)
    db.add_to_workspace(b, published, "neighbor", "r", False)
    # A paper of B cites one of A: a link neither map could hold by itself.
    citing = next(pid for pid in in_b)
    cited = db.get_paper(starred)
    db.execute("UPDATE papers SET refs=? WHERE id=?", (json.dumps([*db.get_paper(citing)["refs"], cited["openalex_id"]]), citing))
    before = {w: (sorted(p["id"] for p in db.workspace_papers(w, include_hidden=True)), len(db.edges(w)), db.matrix_rows(w)) for w in (a, b)}

    # What a merge would give is shown before anything is made.
    seen = merge.preview(db, [a, b, a])
    assert [s["name"] for s in seen["sources"]] == ["Autoencoders", "Circuits"] and seen["suggested_name"] == "Autoencoders + Circuits"
    assert seen["suggested_query"] == "sparse autoencoders interpretability; circuit discovery attribution"
    total = len(before[a][0]) + len(before[b][0])
    assert seen["duplicates"] == 5 and seen["papers"] == total - 5  # four shared papers, and the one added as preprint and as published
    for bad in ([a], [a, "nope"], []):
        with pytest.raises(ValueError):
            merge.preview(db, bad)

    wid = merge.merge(db, [a, b], "Both sides", "interpretability of language models: sparse autoencoders and circuits")
    merged = {p["id"]: p for p in db.workspace_papers(wid, include_hidden=True)}
    assert len(merged) == seen["papers"] and set(merged) == set(before[a][0]) | set(before[b][0])
    assert merged[published]["role"] == "manual"  # added by hand in one source: that is not lost
    assert merged[starred]["starred"] and merged[noted]["note"] == "From the autoencoder side.\n\nFrom the circuits side." and merged[noted]["relevance"] == 9.5
    assert not merged[hidden_once]["hidden"] and merged[hidden_everywhere]["hidden"] and merged[hidden_everywhere]["role"] == "seed"
    assert all(not p["is_new"] for p in merged.values())
    link = next(e for e in db.edges(wid) if (e["src"], e["dst"]) == (starred, noted))
    assert (link["stance"], link["confidence"], link["contexts"]) == ("contrasting", 0.9, ["Unlike [3], we do not assume this."])
    assert len(db.edges(wid)) == before[a][1] + before[b][1] - 1  # the link both maps held is there once
    rows = db.matrix_rows(wid)
    assert rows[starred]["method"] == "From the full text." and rows[starred]["custom"] == {"speed": "fast", "gpu": "12"} and rows[starred]["source"] == "fulltext"
    assert rows[noted]["method"] == "My own wording." and rows[noted]["edited"]
    assert "p-judged-and-rejected" in db.seen_ids(wid)
    ws = db.get_workspace(wid)
    assert ws["name"] == "Both sides" and ws["config"]["max_seeds"] == 8 and ws["config"]["max_nodes"] == 40 and ws["config"]["year_from"] is None
    assert [c["key"] for c in ws["config"]["custom_columns"]] == ["gpu"] and ws["last_run_at"] == min(db.get_workspace(w)["last_run_at"] for w in (a, b))
    assert set(ws["queries"]) == set(db.get_workspace(a)["queries"]) | set(db.get_workspace(b)["queries"])
    # Each source's field word is carried, so a scan of the merged map searches inside both fields.
    words = frontier.anchors_of(db, wid)
    assert words == [*frontier.anchors_of(db, a), *frontier.anchors_of(db, b)] and len(words) == 2
    assert frontier.nearest_anchors(words, ["A study of " + words[1], words[1] + " again"])[0] == words[1] and frontier.nearest_anchors(words[:1], []) == words[:1]

    # Nothing is carried that was made for one map, and the sources are exactly as they were.
    assert not db.subproblems(wid) and not db.list_studies(wid) and not db.idea_batches(wid)
    assert {w: (sorted(p["id"] for p in db.workspace_papers(w, include_hidden=True)), len(db.edges(w)), db.matrix_rows(w)) for w in (a, b)} == before

    # The rest needs the whole map: links between the sources' papers, then ranking and clusters.
    ctx, events = _ctx(db, llm, sources, wid, "merge")
    asyncio.run(pipeline.run_merge(ctx, {}))
    assert any((e["src"], e["dst"]) == (citing, starred) for e in db.edges(wid))
    after = db.workspace_papers(wid)
    assert len(db.clusters(wid)) >= 2 and sum(p["cluster"] is not None for p in after) > len(after) / 2 and any(p["pagerank"] > 0 for p in after)
    assert {"type": "graph_updated"} in events and (config.graphs_dir() / f"{wid}.graphml").exists()
    # And it is a workspace like any other: it can be scanned.
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    asyncio.run(pipeline.run_gaps(ctx, {}))
    assert db.subproblems(wid) and "sparse autoencoders and circuits" in llm.prompts["frontier_decompose"]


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
        async def oa_year_counts(self, query, any_of=None, groups=None):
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
    # A sub-problem whose name exists in every field is searched and measured inside this one.
    assert subs["Settled Line"]["core_query"] == "circuit discovery attribution sparse"
    # The misnamed one was re-measured with its alternative vocabulary instead of being called empty.
    assert subs["Misnamed Line"]["stats_query"] == "sparse autoencoders" and subs["Misnamed Line"]["total_papers"] == 900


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


# ───────────────────────────── Reading a direction before searching it ─────────────────────────────


def _reading(parts, **extra):
    return scope.LLMScope.model_validate({"reading": "Deep generative models of alloys.", "parts": parts, **extra})


def test_a_direction_is_read_into_parts_and_no_word_of_it_is_generalised_away():
    direction = "Generative Nano-Structural Alloy Modeling"
    assert scope.distinctive_words(direction) == ["generative", "structural", "alloy"]  # "modeling" is activity, "nano" a fragment

    # The failure this guards against: the model reads "nano-structural alloy" as "alloy" and the word is never searched.
    loose = scope.normalise(direction, _reading([
        {"name": "generative models", "words": ["generative"], "terms": ["generative model", "GAN", "diffusion model"]},
        {"name": "alloy modeling", "words": ["nano-structural", "alloy", "modeling"], "terms": ["alloy design", "metallic alloy", "materials modeling"]},
    ]))
    assert loose["restored"] == ["structural"]
    put_back = loose["parts"][-1]
    assert put_back["required"] and put_back["terms"] == ["structural"]
    queries = scope.queries(loose)
    assert queries and all("structural" in q for q in queries)  # every query names every required part
    assert all(any(t in q for t in ("generative model", "gan", "diffusion model")) for q in queries)

    # A careful reading keeps the word, in the sense the discipline gives it, and nothing has to be added.
    careful = scope.normalise(direction, _reading([
        {"name": "generative models", "words": ["generative"], "terms": ["generative model", "GAN", "diffusion model"]},
        {"name": "microstructure", "words": ["nano-structural"], "terms": ["microstructure", "structural model", "grain boundary", "precipitate"]},
        {"name": "alloys", "words": ["alloy", "modeling"], "terms": ["alloy", "metallic material"]},
    ], field_words=["alloy", "Metallic", "model"], angles=["GAN grain boundary generation"]))
    assert careful["restored"] == [] and [p["name"] for p in careful["parts"]] == ["generative models", "microstructure", "alloys"]
    assert careful["field_words"] == ["alloy", "metallic"]  # "model" names an activity, not a field
    # An angle that leaves a part out is completed, not sent as it is.
    assert any(q.startswith("gan grain boundary generation") and "alloy" in q for q in scope.queries(careful))
    assert scope.boolean(scope.groups(careful)[:2]) == '("generative model" OR gan OR "diffusion model") AND (microstructure OR "structural model" OR "grain boundary" OR precipitate)'

    # A word named by a part but searched only under other words is searched as itself too.
    named = scope.normalise("causal representation learning", _reading([
        {"name": "causal structure", "words": ["causal"], "terms": ["structural equation model", "interventions"]},
        {"name": "representation learning", "words": ["representation"], "terms": ["representation learning", "latent variables"]},
    ]))
    assert named["restored"] == [] and named["parts"][0]["terms"][0] == "causal"

    # Matching tolerates word forms and keeps phrases in order.
    assert scope.mentions("Generating Grain Boundaries with a GAN", ["grain boundary"])
    assert not scope.mentions("A boundary drawn around each grain", ["grain boundary"])
    assert scope.mentions("Structural uncertainty in alloys", ["structure"]) and not scope.mentions("A modern approach", ["model"])


def _alloy_corpus(sources):
    """A field with a neighbour that shares two of its three parts, the way the real literature does."""
    sources.corpus.clear()

    def paper(n, title, abstract, refs=(), cites=50):
        sources.corpus[f"W{n}"] = PaperRecord(title=title, abstract=abstract, year=2024, pub_date="2024-05-01", openalex_id=f"W{n}", doi=f"10.1/g{n}",
                                             authors=[f"Author{n} Surname{n}"], citation_count=cites, counts_by_year={2025: 10, 2026: 12}, refs=list(refs), source="openalex")

    structural = [f"W{n}" for n in range(1, 13)]
    for n in range(1, 13):  # the topic itself, in the direction's own words
        paper(n, f"Generative adversarial network for structural models of metallic alloys, study {n} with a long title",
              "We train a generative model that produces structural models of alloy grains and precipitates that honour the micrographs.",
              refs=structural[max(0, n - 5):n - 1], cites=60 - n)
    for n in range(21, 27):  # the topic, called something else: reachable only through the field's own vocabulary
        paper(n, f"Diffusion model for grain boundary generation in alloys, study {n} with a long title",
              "A diffusion model samples the grain boundaries and precipitates of an alloy that are consistent with microscopy.",
              refs=structural[:4])
    for n in range(41, 71):  # the neighbour: generative, about alloys, and not about their structure. It cites the topic's papers heavily.
        paper(n, f"Generative model of compositions for alloy design, study {n} with a long title",
              "A generative model of chemical compositions and target properties for alloy design.",
              refs=structural[:6], cites=400 - n)
    for n in range(81, 85):  # shares one word and nothing else
        paper(n, f"Acceptance of generative tools in education, study {n} with a long title", "A survey of students on generative tools.", cites=900)


def test_a_search_keeps_every_part_of_the_direction_and_judges_each_paper_against_all_of_them(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    _alloy_corpus(sources)
    # The model reads the direction the way it did in the real run this test comes from: "structural" is gone.
    llm.scope_answer = {
        "reading": "Deep generative models that produce models of alloys.", "ambiguity": "", "field_words": ["alloy", "generative", "metallic"],
        "out_of_scope": ["polymer design"], "angles": [],
        "parts": [{"name": "generative models", "words": ["generative"], "terms": ["generative", "diffusion model"], "required": True},
                  {"name": "alloy modeling", "words": ["nano-structural", "alloy"], "terms": ["alloy", "metallic"], "required": True}],
    }
    # What the papers found call the part the code put back.
    llm.more_terms = [{"n": 3, "terms": ["grains", "invented term nobody uses"]}]
    llm.judge_knows = {3: ["grain"]}  # a judge that knows the field recognises the part under its other name
    wid = db.create_workspace("alloys", "Generative Nano-Structural Alloy Modeling", "", {"max_seeds": 10, "max_nodes": 40})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True}))

    ws = db.get_workspace(wid)
    reading, check = ws["config"]["scope"], ws["config"]["search_check"]
    assert reading["restored"] == ["structural"] and any("left out “structural”" in w for w in check["warnings"])
    assert all("structural" in q for q in ws["queries"])
    # The second round searched with a word learned from the papers, and only with one they really use.
    # It is kept apart from the reading's own terms: it widens the search and does not decide what belongs.
    assert reading["parts"][2]["terms"] == ["structural"] and reading["parts"][2]["learned"] == ["grains"]
    assert len(check["rounds"]) == 2 and check["rounds"][1]["new_terms"] == ["grains"] and check["rounds"][1]["on_topic"] == 6

    papers = {p["openalex_id"]: p for p in db.workspace_papers(wid)}
    on_topic = {f"W{n}" for n in [*range(1, 13), *range(21, 27)]}
    assert on_topic <= set(papers)  # recall: all eighteen, including the six that never say "structural"
    assert check["on_topic"] == 18 and check["in_map"] == 18 and check["left_out"] == 0 and check["matching"] == 18
    seeds = [p for p in papers.values() if p["role"] == "seed"]
    assert len(seeds) == 10 and all(p["openalex_id"] in on_topic for p in seeds)  # precision: no neighbour seeds the map
    # Thirty papers of the neighbouring field cite the topic's papers, and four more share a word with it. None is in the map:
    # no query fetched them, and citing the topic's papers did not let them in.
    assert not any(41 <= int(oa[1:]) <= 84 for oa in papers)
    assert any("citing papers were set aside" in e["message"] for e in db.events(wid))
    assert [p["name"] for p in check["parts"]] == ["generative models", "alloy modeling", "structural"]

    # A sub-problem is counted inside the field's words, whichever of them a paper uses, and "generative" is not one of them.
    assert reading["field_words"] == ["alloy", "metallic"]  # "generative" is a method every field shares
    assert frontier.anchors_of(db, wid) == ["alloy", "metallic"]


def test_too_few_papers_on_every_part_fills_the_map_with_neighbours_and_says_so(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})
    llm, sources = FakeLLM(db), FakeSources()
    _alloy_corpus(sources)
    for oa in [f"W{n}" for n in [*range(4, 13), *range(21, 27)]]:  # only three papers on the whole topic exist
        del sources.corpus[oa]
    llm.scope_answer = {
        "reading": "Generative models of the microstructure of alloys.", "ambiguity": "Read “structural” as the microstructure of the material, not structural engineering.",
        "field_words": ["alloy"], "out_of_scope": [], "angles": [],
        "parts": [{"name": "generative models", "words": ["generative"], "terms": ["generative"], "required": True},
                  {"name": "microstructure", "words": ["nano-structural"], "terms": ["structural", "grain"], "required": True},
                  {"name": "alloys", "words": ["alloy"], "terms": ["alloy"], "required": True}],
    }
    wid = db.create_workspace("alloys", "Generative Nano-Structural Alloy Modeling", "", {"max_seeds": 10, "max_nodes": 40})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True}))
    check = db.get_workspace(wid)["config"]["search_check"]
    assert check["on_topic"] == 3 and check["widened"]
    assert any(w.startswith("Only 3 papers found are about every part") and "not about microstructure" in w for w in check["warnings"])
    assert any("structural engineering" in w for w in check["warnings"])  # the two readings of the word are put in front of the reader
    seeds = [p for p in db.workspace_papers(wid) if p["role"] == "seed"]
    assert len(seeds) == 8 and sum(p["added_reason"].startswith("adjacent") for p in seeds) == 5


def test_the_combined_search_and_the_field_count_are_sent_as_the_engines_expect():
    sources = discovery.Sources()
    sent: list[dict] = []

    async def capture(params):
        sent.append(params)
        return {"meta": {"count": 7}, "results": [], "group_by": [{"key": "2025", "count": 7}]}

    sources._oa = capture
    groups = [["generative model", "gan"], ["grain boundary", "microstructure"]]
    assert asyncio.run(sources.oa_all_of(groups, year_from=2020)) == (7, [])
    assert sent[0]["filter"] == 'title_and_abstract.search:("generative model" OR gan) AND ("grain boundary" OR microstructure),from_publication_date:2020-01-01'
    # A sub-problem's size: its own words, inside any of the field's words. The field word it was given is not required twice.
    assert asyncio.run(sources.oa_year_counts("grain-growth generative adversarial alloy", ["alloy", "metallic"])) == (7, {2025: 7})
    assert sent[1]["filter"] == "title_and_abstract.search:(grain-growth AND generative AND adversarial) AND (alloy OR metallic)"
    # Its size inside a topic: its own words, in papers that name every part. With no words of its own, the topic's size.
    asyncio.run(sources.oa_year_counts("precipitates", groups=groups))
    assert sent[2]["filter"] == 'title_and_abstract.search:(precipitates) AND ("generative model" OR gan) AND ("grain boundary" OR microstructure)'
    asyncio.run(sources.oa_year_counts("", groups=groups))
    assert sent[3]["filter"] == 'title_and_abstract.search:("generative model" OR gan) AND ("grain boundary" OR microstructure)'
    asyncio.run(sources.aclose())


def test_the_frontier_scan_works_inside_the_topic_and_leaves_neighbouring_fields_out(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})

    class Planner(FakeLLM):
        """Proposes two lines of work inside the topic and one made only of what the topic's papers cite."""

        def _answer(self, schema, prompt, purpose):
            if schema != "LLMSubproblems":
                return super()._answer(schema, prompt, purpose)
            on = [int(n) for n in re.findall(r"^\[(\d+)\] .* — ON TOPIC — ", prompt, flags=re.M)]
            back = [int(n) for n in re.findall(r"^\[(\d+)\] .* — background — ", prompt, flags=re.M)]
            return {"subproblems": [
                {"name": "Precipitate Structure Generation", "definition": "Generating precipitate structures.", "core_query": "precipitates generative alloy",
                 "alt_queries": ["precipitates diffusion model alloy"], "paper_ns": back[:1] + on[:9]},
                {"name": "Grain Boundary Sampling", "definition": "Sampling grain boundaries.", "core_query": "grain boundaries alloy", "alt_queries": [], "paper_ns": on[9:]},
                {"name": "Phase-Field Solidification", "definition": "Simulating solidification.", "core_query": "phase-field solidification alloy", "alt_queries": [], "paper_ns": back},
            ]}

    llm, sources = Planner(db), FakeSources()
    _alloy_corpus(sources)
    on_topic = [f"W{n}" for n in [*range(1, 13), *range(21, 27)]]
    for n in range(91, 97):  # what the topic's papers build on: a neighbouring field, well represented in the map
        sources.corpus[f"W{n}"] = PaperRecord(title=f"Phase-field simulation of alloy solidification, study {n} with a long title", abstract="A phase-field model of dendrite growth.",
                                             year=2015, pub_date="2015-01-01", openalex_id=f"W{n}", doi=f"10.1/b{n}", citation_count=3000, source="openalex")
    for oa in on_topic:
        sources.corpus[oa].refs = [*sources.corpus[oa].refs, *(f"W{n}" for n in range(91, 97))]
    for n in range(101, 105):  # shares the first sub-problem's words and two of the topic's three parts
        sources.corpus[f"W{n}"] = PaperRecord(title=f"Generative model for alloy compositions that avoid precipitates, study {n} with a long title", abstract="Composition design.",
                                             year=2025, pub_date="2025-01-01", openalex_id=f"W{n}", doi=f"10.1/c{n}", citation_count=40, source="openalex")
    llm.scope_answer = {
        "reading": "Generative models of the microstructure of alloys.", "ambiguity": "", "field_words": ["alloy"], "out_of_scope": ["alloy composition design"], "angles": [],
        "parts": [{"name": "generative models", "words": ["generative"], "terms": ["generative", "diffusion model"], "required": True},
                  {"name": "microstructure", "words": ["nano-structural"], "terms": ["structural", "grain"], "required": True},
                  {"name": "alloys", "words": ["alloy"], "terms": ["alloy"], "required": True}],
    }
    wid = db.create_workspace("alloys", "Generative Nano-Structural Alloy Modeling", "", {"max_seeds": 10, "max_nodes": 40})
    ctx, _ = _ctx(db, llm, sources, wid, "build")
    asyncio.run(pipeline.run_build(ctx, {"skip_audit": True}))
    papers = {p["id"]: p for p in db.workspace_papers(wid)}
    core = frontier.on_topic_ids(db, wid)
    assert {papers[i]["openalex_id"] for i in core} == set(on_topic)
    assert sum(p["openalex_id"] in {f"W{n}" for n in range(91, 97)} for p in papers.values()) == 6  # the background is in the map

    # ── the sub-problems ──
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    subs = asyncio.run(frontier.decompose(ctx))
    prompt = llm.prompts["frontier_decompose"]
    assert "How the direction is read: Generative models of the microstructure of alloys." in prompt and "Not part of it: alloy composition design." in prompt
    assert "18 papers of the map were judged to be about every part and are marked ON TOPIC" in prompt
    first_background = prompt.index(" — background — ")
    assert prompt.count(" — ON TOPIC — ") == 18 and prompt.rindex(" — ON TOPIC — ") < first_background  # the topic's papers lead the list
    # The line of work made only of background papers is a neighbouring field, and is not a sub-problem of this topic.
    assert [s["name"] for s in subs] == ["Precipitate Structure Generation", "Grain Boundary Sampling"]
    assert any("Left out 1 proposed sub-problem with no on-topic paper" in e["message"] and "Phase-Field Solidification" in e["message"] for e in db.events(wid))
    assert subs[0]["map_paper_ids"][0] in core and subs[0]["map_paper_ids"][-1] not in core  # its own papers first, the background after

    # ── one sub-problem: sized and searched inside the topic ──
    pool = asyncio.run(frontier.deep_dive(ctx, subs[0]))
    query, groups = sources.counts_seen[-1]
    assert query == "precipitates"  # its own word: "generative" and "alloy" are the topic, which the groups already require
    assert groups == [["generative", "diffusion model"], ["structural", "grain"], ["alloy"]]
    assert subs[0]["total_papers"] == 18  # not the four composition papers, which use the same words
    titles = [rec.title for _, rec in pool]
    assert not any("compositions" in t or "Phase-field" in t for t in titles) and subs[0]["off_field"] >= 4
    assert scope.own_words(llm.scope_answer, "grain boundaries alloy") == ["boundaries"]
    assert scope.parts_named(llm.scope_answer, "Generative model for alloy compositions") == 2


def test_a_gap_listed_under_two_sub_problems_is_kept_once_and_a_thin_sub_problem_says_so(db):
    config.reset_cache()
    config.update_settings({"run_budget_usd": 0, "max_pdf_papers": 0})

    def ref(title):
        return {"title": title, "url": "", "year": 2026, "source": "arxiv", "paper_id": None, "overlap": ""}

    def point(text, paper, quote, also=()):
        return {"point": text, "basis": "limitation", "paper": ref(paper) if paper else None, "quote": quote, "grounded": "fulltext", "scope": "field",
                "support": "corroborated" if also else "single", "also_in": [{**ref(t), "quote": q} for t, q in also], "queries": [text[:30]],
                "near_solved": None, "source_id": None, "check": {"status": "unchecked", "screened": 0, "note": "", "closest": [], "thin": False}}

    # ── one paper belongs to two lines of work, and its limitation was read off in both ──
    realism = "The realism of simulated training structures cannot be checked against real alloys."
    subs = [
        {"id": "a", "name": "Grain Boundary Sampling", "inside": 9, "open": [
            point(realism, "Synthetic Alloys", "validation is by visual inspection only", [("Diffusion Grains", "realism of the training set is unverified")]),
            point("No metric scores a generated grain structure against a measured one.", "Diffusion Grains", "judged only by eye")]},
        {"id": "b", "name": "Structural Priors for Inversion", "inside": 4, "open": [
            point("Simulated training structures have unverifiable realism and hidden bias.", "Synthetic Alloys", "hand-tuned process settings"),
            point("No inversion with a structural prior has been run on measured data.", "Synthetic Alloys", "left for future work")]},
    ]

    class Editor(FakeLLM):
        def _answer(self, schema, prompt, purpose):
            if schema == "LLMDuplicates" and purpose == "frontier_merge_across":
                # Only points of different sub-problems that share a paper or their wording are asked about.
                assert "[1] under “Grain Boundary Sampling”" in prompt and "[2] under “Structural Priors for Inversion”" in prompt
                assert "No metric scores" not in prompt
                return {"groups": [{"members": [1, 2], "merged": "The realism of simulated training structures cannot be verified."},
                                   {"members": [2, 3], "merged": "would merge two different limitations of one paper"}]}
            return super()._answer(schema, prompt, purpose)

    wid = db.create_workspace("alloys", "Generative Nano-Structural Alloy Modeling", "", {})
    ctx, _ = _ctx(db, Editor(db), FakeSources(), wid, "gaps")
    assert asyncio.run(frontier.merge_across(ctx, subs)) == 1
    home, other = subs
    kept = home["open"][0]
    assert [pt["point"] for pt in home["open"]] == ["The realism of simulated training structures cannot be verified.", "No metric scores a generated grain structure against a measured one."]
    assert kept["also_under"] == ["Structural Priors for Inversion"] and kept["support"] == "corroborated"
    assert [a["title"] for a in kept["also_in"]] == ["Diffusion Grains"] and "hand-tuned process settings" in kept["more_quotes"]  # every quote kept
    # The copy is gone from the other sub-problem, which says where it went. Its other limitation of the same paper stays.
    assert [pt["point"] for pt in other["open"]] == ["No inversion with a structural prior has been run on measured data."]
    assert other["listed_elsewhere"] == [{"point": kept["point"], "under": "Grain Boundary Sampling"}]

    # ── a sub-problem with two papers of its own is not padded up with a neighbour's, and says it is thin ──
    llm, sources = FakeLLM(db), FakeSources()
    sources.corpus.clear()
    topic = {"reading": "Generative models of the microstructure of alloys.", "out_of_scope": [], "field_words": ["alloy"],
             "parts": [{"name": "generative models", "terms": ["generative"], "required": True}, {"name": "microstructure", "terms": ["structural", "grain"], "required": True},
                       {"name": "alloys", "terms": ["alloy"], "required": True}]}
    rows = [(f"Generative model of structural dendrites in an alloy, study {n}", "dendrites") for n in (1, 2)]
    rows += [(f"Generative tomography of dendrites in an alloy melt, study {n}", "dendrites") for n in range(3, 9)]  # no microstructure part
    for i, (title, abstract) in enumerate(rows):
        sources.corpus[f"W7{i}"] = PaperRecord(title=title, abstract=abstract, year=2025, pub_date="2025-02-01", openalex_id=f"W7{i}", doi=f"10.7/d{i}", citation_count=10, source="openalex")
    db.update_workspace(wid, config={"scope": topic}, queries=["generative structural alloy"])
    ctx, _ = _ctx(db, llm, sources, wid, "gaps")
    sub = {"id": "d", "name": "Dendrite Generation", "core_query": "dendrites alloy", "alt_queries": [], "map_paper_ids": []}
    pool = asyncio.run(frontier.deep_dive(ctx, sub))
    assert sub["inside"] == 2 and sub["thin"] and sub["off_field"] == 5
    assert len(pool) == 3 and sum("structural" in rec.title for _, rec in pool) == 2  # one neighbour, only to reach the three an assessment needs
    # A gap that only the neighbour's paper states is that neighbour's gap: kept as a lead, and marked.
    neighbour = next(rec.title for _, rec in pool if "tomography" in rec.title)
    sub["open"] = [point("Tomography is too slow for casting.", neighbour, "slow", [(neighbour + " b", "slow too")]),
                   point("Generated dendrites are not compared with measured ones.", pool[0][1].title, "not compared")]
    assert frontier._demote_outside(ctx, sub) == 1
    lead = next(pt for pt in sub["open"] if pt.get("outside"))
    assert lead["point"].startswith("Tomography") and lead["support"] == "single" and sub["open"][-1] is lead
    sub.update(total_papers=2, by_year={}, surveys=0, crowded=False)
    frontier.score(sub, pool)
    plain = dict(sub, thin=False)
    frontier.score(plain, pool)
    assert sub["frontier_score"] == pytest.approx(plain["frontier_score"] * 0.7, abs=0.002)  # two papers do not make a front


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
    # …and in LAN mode a remote device must pair with the one-time code shown on the computer.
    config.update_settings({"lan_enabled": True})
    config.set_devices([])
    pairing.reset_for_tests()
    app = main.create_app(bound_host="0.0.0.0")
    with TestClient(app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as local, \
         TestClient(app, base_url="http://192.168.1.5:8787", client=("192.168.1.9", 50000)) as remote:
        assert remote.get("/api/health").json() == {"ok": True, "version": config.VERSION, "auth_required": True, "authed": False}
        assert remote.get("/api/workspaces").status_code == 401
        assert remote.get("/api/pairing").status_code == 401  # the code is only visible on the computer itself
        shown = local.get("/api/pairing").json()
        assert shown["qr_svg"].startswith("<svg") and shown["urls"] and shown["devices"] == []
        assert remote.post("/api/auth/pair", json={"code": "AAAA-AAAA", "device_name": "iPad"}).status_code == 401
        token = remote.post("/api/auth/pair", json={"code": shown["code"], "device_name": "iPad"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        assert remote.get("/api/workspaces", headers=auth).status_code == 200
        assert remote.get("/api/health", headers=auth).json()["authed"] is True
        # A paired device can use the app but cannot mint codes, list devices or revoke anyone.
        assert remote.get("/api/pairing", headers=auth).status_code == 403
        assert remote.post("/api/pairing/refresh", headers=auth).status_code == 403
        devices = local.get("/api/pairing").json()["devices"]
        assert [d["name"] for d in devices] == ["iPad"] and local.get("/api/pairing").json()["code"] != shown["code"]
        assert local.delete(f"/api/pairing/devices/{devices[0]['id']}").json()["devices"] == []
        assert remote.get("/api/workspaces", headers=auth).status_code == 401  # revoked
    config.update_settings({"lan_enabled": False})


def test_study_routes_matrix_editing_and_exports_over_http():
    from fastapi.testclient import TestClient

    import main

    config.reset_cache()
    config.update_settings({"lan_enabled": False})
    with TestClient(main.create_app(), base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as c:
        ws = c.post("/api/workspaces", json={"query": "graph neural networks for molecules"}).json()
        base = f"/api/workspaces/{ws['id']}"
        assert c.get(f"{base}/frontier").json() == {"subproblems": [], "updated_at": None, "brief": None}
        assert c.get(f"{base}/frontier/brief").status_code == 404  # nothing scanned, nothing to export
        assert c.post(f"{base}/studies", json={"focus": "x"}).status_code == 422
        st = c.post(f"{base}/studies", json={"focus": "Message passing fails on long-range interactions in large molecules"}).json()
        assert st["papers"] == [] and st["subproblem"] is None and not st["planned"]
        assert [s["id"] for s in c.get(f"{base}/studies").json()] == [st["id"]]
        assert c.get(f"{base}").json()["stats"]["studies"] == 1
        sbase = f"{base}/studies/{st['id']}"
        assert c.patch(sbase, json={"title": "Long-range GNNs", "overview_note": "## Synthesis\nNotes."}).json()["title"] == "Long-range GNNs"

        # A paper already known to the library can be added to the plan by its ID.
        db = c.app.state.db
        pid = db.upsert_paper(PaperRecord(title="Neural Message Passing for Quantum Chemistry", year=2017, doi="10.5/mpnn",
                                         authors=["Justin Gilmer", "Samuel Schoenholz"], venue="ICML", abstract="We reformulate existing models as message passing neural networks and report results on molecular property prediction."))
        added = c.post(f"{sbase}/papers", json={"identifier": pid}).json()
        assert [p["paper_id"] for p in added["papers"]] == [pid] and added["papers"][0]["added_by"] == "user"
        assert pid in {n["id"] for n in c.get(f"{base}/graph").json()["nodes"]}
        paper = c.patch(f"{sbase}/papers/{pid}", json={"status": "reading", "note": "Read section 3."}).json()
        assert paper["status"] == "reading" and paper["note"] == "Read section 3."
        assert c.patch(f"{sbase}/papers/{pid}", json={"status": "finished"}).status_code == 422
        assert c.patch(f"{sbase}/papers/nope", json={"status": "done"}).status_code == 404

        # The reader fills the matrix by hand.
        row = c.patch(f"{base}/matrix/{pid}", json={"method": "Message passing", "datasets": ["QM9", " "], "custom": {"note": "x"}}).json()
        assert row["source"] == "manual" and row["edited"] and row["datasets"] == ["QM9"] and row["custom"] == {"note": "x"}
        assert c.get(f"{base}/matrix").json()["rows"][0]["method"] == "Message passing"

        # The reading room: the PDF, the words on a page, marks, the pass reached, the guide and the tutor.
        rbase = f"{base}/papers/{pid}"
        room = c.get(f"{rbase}/reader?study_id={st['id']}").json()
        assert not room["has_pdf"] and room["pages"] == [] and room["annotations"] == [] and room["guide"] is None
        assert room["study"]["gap"].startswith("Message passing") and [p["step"] for p in room["passes"]] == [1, 2, 3]
        assert len({p["color"] for p in room["passes"]} | set(room["user_colors"])) == 6  # a pass colour is never the reader's own
        assert c.get(f"{rbase}/pdf").status_code == 404 and c.get(f"{rbase}/reader/words?page=1").status_code == 404
        assert c.post(f"{rbase}/reader/guide", json={}).status_code == 400  # no key in this test server
        _write_pdf(config.pdf_dir() / f"{pid}.pdf")
        room = c.get(f"{rbase}/reader").json()
        assert room["has_pdf"] and room["has_text"] and [round(p["w"]) for p in room["pages"]] == [595, 595, 595] and room["study"] is None
        pdf = c.get(f"{rbase}/pdf")
        assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
        words = c.get(f"{rbase}/reader/words?page=2").json()
        assert words[0][4] == "2" and words[1][4] == "Method" and len(words[0]) == 6
        made = c.post(f"{rbase}/reader/annotations", json={"items": [
            {"id": "aclient0001", "kind": "highlight", "page": 2, "color": "#9B6DF2", "quote": "a single encoder", "data": {"rects": [[0.1, 0.2, 0.3, 0.02]]}},
            {"kind": "ink", "page": 1, "color": "#1F2933", "data": {"pts": [0.1, 0.1, 0.2, 0.2], "w": 0.003}}]}).json()
        assert [a["id"] for a in made][0] == "aclient0001" and made[1]["id"].startswith("a") and made[1]["kind"] == "ink"
        assert c.post(f"{rbase}/reader/annotations", json={"items": [{"kind": "highlight", "page": 1, "data": {}}]}).status_code == 422
        noted = c.patch(f"{rbase}/reader/annotations/aclient0001", json={"note": "The key design choice.", "color": "#FF8A1F"}).json()
        assert noted["note"] == "The key design choice." and noted["color"] == "#FF8A1F" and noted["quote"] == "a single encoder"
        assert c.patch(f"{rbase}/reader/annotations/aclient0001", json={"color": "orange"}).status_code == 422
        assert c.patch(f"{rbase}/reader/annotations/anothing00", json={"note": "x"}).status_code == 404
        assert c.get(f"{rbase}/reader/marks").json()["markdown"] == "- “a single encoder” (p. 2)\n  - The key design choice."
        assert c.post(f"{rbase}/reader/annotations/delete", json={"ids": [made[1]["id"]]}).status_code == 204
        assert [a["id"] for a in c.get(f"{rbase}/reader").json()["annotations"]] == ["aclient0001"]
        exported = c.get(f"{rbase}/reader/export")
        assert exported.status_code == 200 and exported.content.startswith(b"%PDF") and "annotated.pdf" in exported.headers["content-disposition"]
        # Finishing a pass is the paper's own record: the study's plan shows it too.
        assert c.patch(f"{rbase}/reader/progress", json={"step": 1, "status": "reading"}).json() == {"status": "reading", "note": "Read section 3.", "step": 1}
        assert c.patch(f"{rbase}/reader/progress", json={"step": 4}).status_code == 422
        assert c.get(sbase).json()["papers"][0]["status"] == "reading"
        from fake_llm import FakeLLM as _Fake

        real_llm, c.app.state.llm = c.app.state.llm, _Fake(db)
        try:
            assert c.post(f"{rbase}/reader/guide", json={"study_id": "nope"}).status_code == 404
            c.post(f"{rbase}/reader/guide", json={"study_id": st["id"]})
            for _ in range(100):
                room = c.get(f"{rbase}/reader").json()
                if not room["guide_state"]["running"]:
                    break
            assert room["guide_state"]["error"] is None and room["guide"]["placed"] == 13
            assert len([a for a in room["annotations"] if a["source"] == "guide"]) == 13
            stream = c.post(f"{rbase}/reader/chat", json={"message": "Explain this.", "page": 2, "quote": "a single encoder"})
            assert stream.status_code == 200 and '"type": "done"' in stream.text
            thread = c.get(f"{rbase}/reader/chat").json()
            assert [m["role"] for m in thread] == ["user", "assistant"] and thread[0]["content"].startswith("> a single encoder")
            assert c.get(f"{base}/chat?study_id={st['id']}").json() == []  # the study's own conversation is a different one
            assert c.delete(f"{rbase}/reader/chat").status_code == 204 and c.get(f"{rbase}/reader/chat").json() == []
            cleared = c.delete(f"{rbase}/reader/guide").json()
            assert cleared["guide"] is None and [a["id"] for a in cleared["annotations"]] == ["aclient0001"]
        finally:
            c.app.state.llm = real_llm
        assert c.get(f"{base}/papers/nope/reader").status_code == 404

        # Zotero: nothing happens without a key; with one, a study is sent in the background and reports what it did.
        status = c.get(f"{sbase}/zotero").json()
        assert not status["connected"] and not status["has_key"] and status["last"] is None and status["pdf_count"] == 1 and not status["running"]
        assert c.post(f"{sbase}/zotero", json={"with_pdfs": True}).status_code == 400
        assert c.post("/api/zotero/check").status_code == 400
        assert c.post(f"{rbase}/zotero/pull").json() == {"linked": False, "annotations": []}
        pretend = FakeZotero()
        real_client, zotero.make_client = zotero.make_client, pretend.client
        try:
            shown = c.put("/api/settings", json={"zotero_api_key": "not-the-key"}).json()
            assert shown["settings"]["zotero_api_key"].startswith("••••") and not shown["meta"]["zotero_connected"]
            refused = c.post("/api/zotero/check")
            assert refused.status_code == 400 and "does not recognise this key" in refused.json()["detail"]
            c.put("/api/settings", json={"zotero_api_key": "goodkey"})
            assert c.post("/api/zotero/check").json()["username"] == "reader"
            assert c.get("/api/settings").json()["meta"]["zotero_connected"]
            started = c.post(f"{sbase}/zotero", json={"with_pdfs": True}).json()
            assert started["connected"] and started["username"] == "reader"
            for _ in range(200):
                status = c.get(f"{sbase}/zotero").json()
                if not status["running"]:
                    break
            assert status["error"] is None and status["last"]["created"] == 1 and status["last"]["pdfs"] == 1 and status["pdf_count"] == 0
            assert status["collection_url"] == f"https://www.zotero.org/reader/collections/{status['last']['collection']}"
            attached = next(k for k, i in pretend.items.items() if i["data"]["itemType"] == "attachment")
            pretend.annotate(attached, "highlight", {"pageIndex": 0, "rects": [[72, 700, 300, 712]]}, annotationText="made in Zotero")
            pulled = c.post(f"{rbase}/zotero/pull").json()
            assert pulled["linked"] and [a["quote"] for a in pulled["annotations"]] == ["made in Zotero"] and pulled["annotations"][0]["source"] == "zotero"
            assert "made in Zotero" in [a["quote"] for a in c.get(f"{rbase}/reader").json()["annotations"]]
            # Another key is another account: the links made with the first are not used with it.
            c.put("/api/settings", json={"zotero_api_key": "another-key"})
            assert not c.get("/api/settings").json()["meta"]["zotero_connected"] and c.get(f"{sbase}/zotero").json()["last"] is None
        finally:
            zotero.make_client = real_client
            c.put("/api/settings", json={"zotero_api_key": ""})

        pack = c.get(f"{sbase}/context?detail=compact").json()
        assert "Long-range GNNs" in pack["markdown"] and "Message passing" in pack["markdown"] and "Read section 3." in pack["markdown"]
        notebook = c.get(f"{sbase}/export/notebook")
        assert notebook.status_code == 200 and "attachment" in notebook.headers["content-disposition"] and "Gilmer & Schoenholz (2017)" in notebook.text
        assert "@article{gilmer2017neural" in c.get(f"{sbase}/export/bibtex").text
        assert c.get(f"{sbase}/export/pdf").status_code == 404

        # Each study has its own chat thread, separate from the workspace's.
        db.add_chat_message(ws["id"], "user", "in the study", [], None, st["id"])
        db.add_chat_message(ws["id"], "user", "in the workspace", [], None)
        assert [m["content"] for m in c.get(f"{base}/chat?study_id={st['id']}").json()] == ["in the study"]
        assert [m["content"] for m in c.get(f"{base}/chat").json()] == ["in the workspace"]
        assert c.delete(f"{base}/chat?study_id={st['id']}").status_code == 204 and len(c.get(f"{base}/chat").json()) == 1

        # What's new: a finding goes onto the reading plan or changes the gap, and only when the reader says so.
        other = db.upsert_paper(PaperRecord(title="Long-Range Message Passing with Virtual Nodes", year=2026, doi="10.5/virtual",
                                           authors=["Ada Example"], abstract="We add virtual nodes so that message passing reaches distant atoms in large molecules."))
        watch.add_items(db, ws["id"], st["id"], [watch._item(db, other, {}, "narrows", "Covers molecules up to 200 atoms.", "watch"),
                                                watch._item(db, None, {"title": "A paper the library does not hold", "year": 2026}, "relevant", "", "scan")])
        got = c.get(sbase).json()["watch"]
        assert got["new_count"] == 2 and got["suggested"] == "narrowed" and got["evidence"] is None
        held, missing = (next(it for it in got["items"] if bool(it["paper_id"]) == want) for want in (True, False))
        assert c.post(f"{sbase}/watch/items/{missing['id']}", json={"action": "add"}).status_code == 409
        assert c.post(f"{sbase}/watch/items/nope", json={"action": "dismiss"}).status_code == 404
        assert c.post(f"{sbase}/watch/items/{held['id']}", json={"action": "explode"}).status_code == 422
        after = c.post(f"{sbase}/watch/items/{held['id']}", json={"action": "accept"}).json()
        assert after["watch"]["status"] == "narrowed" and after["watch"]["status_reason"]["paper"]["paper_id"] == other
        on_plan = next(p for p in after["papers"] if p["paper_id"] == other)
        assert on_plan["stage"] == "frontier" and on_plan["why"] == "Covers molecules up to 200 atoms."
        assert next(it for it in after["watch"]["items"] if it["id"] == held["id"])["on_plan"]
        assert c.post(f"{sbase}/watch/items/{missing['id']}", json={"action": "dismiss"}).json()["watch"]["new_count"] == 0
        assert c.patch(f"{sbase}/watch", json={"reopen": True}).json()["watch"]["status"] == "open"
        assert c.get(base).json()["studies_due"] == 0
        assert c.patch(f"{sbase}/watch", json={"enabled": True}).json()["watch"]["due"]  # never checked: due at once
        assert c.get(base).json()["studies_due"] == 1 and c.get(f"{base}/studies").json()[0]["watch"]["enabled"]
        assert c.delete(f"{sbase}/papers/{other}").status_code == 200

        # The frontier is served with each gap's level, and exports as one brief.
        db.replace_subproblems(ws["id"], [{"id": "s1", "name": "Long-Range Interactions", "definition": "Reaching distant atoms.", "stage": "growing",
                                           "total_papers": 120, "is_frontier": True, "solved": [], "about": "Letting far-apart atoms influence each other.",
                                           "open": [{"point": "Message passing does not reach beyond a few bonds.", "paper": None, "support": "inferred", "title": "Reach beyond a few bonds",
                                                     "plain": "Information stops after a few hops.", "plain_of": "Message passing does not reach beyond a few bonds.",
                                                     "check": {"status": "open", "screened": 14, "note": "Nothing found.", "thin": False,
                                                               "closest": [{"title": "Virtual Nodes", "year": 2026, "url": "", "overlap": "Covers small molecules."}]}}]}])
        served = c.get(f"{base}/frontier").json()["subproblems"][0]["open"][0]
        assert served["level"] == "close_work" and served["title"] == "Reach beyond a few bonds"
        pack = c.get(f"{base}/frontier/brief?detail=compact").json()
        assert (pack["subproblems"], pack["gaps"]) == (1, 1) and "**Reach beyond a few bonds.**" in pack["markdown"] and "Open, others are close" in pack["markdown"]
        assert c.get(f"{base}/export/json").json()["frontier"][0]["open"][0]["level"] == "close_work"

        # Proposed ideas are listed newest first; one idea can be removed, and a batch goes with its last idea.
        assert c.get(f"{base}/ideas").json() == []
        db.save_idea_batch(ws["id"], {"id": "i1", "origin": {"kind": "gap"}, "ideas": [{"id": "d1", "title": "One"}, {"id": "d2", "title": "Two"}], "dropped": [], "created_at": "2026-01-01T00:00:00Z"})
        assert c.delete(f"{base}/ideas/i1?idea=d1").status_code == 204 and [i["id"] for i in c.get(f"{base}/ideas").json()[0]["ideas"]] == ["d2"]
        assert c.delete(f"{base}/ideas/i1?idea=d2").status_code == 204 and c.get(f"{base}/ideas").json() == []
        db.save_idea_batch(ws["id"], {"id": "i2", "origin": {"kind": "gap"}, "ideas": [{"id": "d3", "title": "Three"}], "dropped": [], "created_at": "2026-01-02T00:00:00Z"})
        assert c.delete(f"{base}/ideas/i2").status_code == 204 and c.get(f"{base}/ideas").json() == []
        assert c.post(f"{base}/jobs", json={"kind": "brainstorm"}).status_code == 422

        # A study of the whole field needs a map; the route says so, and makes one when there are papers.
        empty = c.post("/api/workspaces", json={"query": "an empty workspace with no papers yet"}).json()
        assert c.post(f"/api/workspaces/{empty['id']}/studies", json={"level": "field"}).status_code == 422
        whole = c.post(f"{base}/studies", json={"level": "field"}).json()
        assert whole["level"] == "field" and whole["gap"].startswith("The field as a whole:") and not whole["planned"]
        assert c.delete(f"{base}/studies/{whole['id']}").status_code == 204

        # Merging: a preview, then a new workspace made from the sources, which stay.
        other = c.post("/api/workspaces", json={"query": "equivariant networks for molecular dynamics"}).json()
        db.add_to_workspace(other["id"], pid, "seed", "r", False)
        assert c.get(f"/api/workspaces/merge/preview?ids={ws['id']}").status_code == 422
        seen = c.get(f"/api/workspaces/merge/preview?ids={ws['id']},{other['id']}").json()
        assert [s["id"] for s in seen["sources"]] == [ws["id"], other["id"]] and seen["papers"] >= 1 and seen["not_carried"]["studies"] == 1
        assert c.post("/api/workspaces/merge", json={"source_ids": [ws["id"]], "name": "x", "query": "molecules"}).status_code == 422
        both = c.post("/api/workspaces/merge", json={"source_ids": [ws["id"], other["id"]], "name": "Molecules, both ways", "query": "neural networks for molecules"}).json()
        assert both["name"] == "Molecules, both ways" and both["id"] not in (ws["id"], other["id"]) and both["stats"]["studies"] == 0
        assert pid in {n["id"] for n in c.get(f"/api/workspaces/{both['id']}/graph").json()["nodes"]}
        assert {w["id"] for w in c.get("/api/workspaces").json()} >= {ws["id"], other["id"], both["id"]}

        assert c.post(f"{base}/jobs", json={"kind": "study_plan", "options": {"study_id": "missing"}}).status_code == 200  # fails inside the job, reported on the socket
        assert c.delete(f"{sbase}/papers/{pid}").json()["papers"] == []
        assert c.delete(sbase).status_code == 204 and c.get(sbase).status_code == 404


def test_llm_errors_are_actionable():
    class Boom(Exception):
        status_code = 404
        message = "model not found"

    err = LLMClient._friendly(Boom(), "openai", "gpt-nope")
    assert isinstance(err, LLMError) and "gpt-nope" in str(err) and "Settings" in str(err)
