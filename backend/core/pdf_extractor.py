"""Modules 4 & 5 — PDF ingestion and comparison-matrix extraction.

Ingestion   async download (open-access URL → arXiv) → Markdown via pymupdf4llm (or marker-pdf when
            enabled and installed), parsed in a child process with a time limit (see pdf_worker)
            → heading-aware chunks in an FTS5 index. Files and chunks are
            stored per paper, not per workspace, so a paper is fetched and parsed once ever.
Extraction  one reader-tier call per paper returns a validated MatrixRow; custom question
            columns are answered in a second, smaller call only for the columns still missing.
            Papers without an accessible PDF fall back to an abstract-only row (flagged as such)
            on the lite tier.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

from . import config
from .llm_client import BudgetExceeded, LLMError
from .pdf_worker import MAX_PAGES, marker_available  # noqa: F401  (re-exported)
from .runtime import RunContext
from .schemas import CustomColumn, LLMCustomAnswers, LLMMatrix

MAX_PDF_BYTES = 45 * 1024 * 1024
CHUNK_CHARS = 1800
FULLTEXT_CHARS = 80_000  # ≈20k tokens handed to the extractor per paper

_parse_sem: asyncio.Semaphore | None = None
_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_BOLD_HEADING = re.compile(r"^\*\*(\d+(?:\.\d+)*\.?\s+[^*]{3,80})\*\*\s*$")
_REFERENCES = re.compile(r"^(?:\d+\.?\s*)?(references|bibliography|works cited|literature cited)\b", re.I)


def markdown_path(paper_id: str) -> Path:
    return config.markdown_dir() / f"{paper_id}.md"


def read_markdown(paper_id: str) -> str:
    path = markdown_path(paper_id)
    return path.read_text("utf-8", errors="replace") if path.exists() else ""


# ───────────────────────────── Download ─────────────────────────────


def _pdf_candidates(paper: dict) -> list[str]:
    urls = []
    if paper.get("arxiv_id"):
        urls.append(f"https://arxiv.org/pdf/{paper['arxiv_id']}")
    if paper.get("pdf_url"):
        urls.append(paper["pdf_url"])
    return list(dict.fromkeys(urls))


async def download_pdf(http: httpx.AsyncClient, paper: dict) -> Path | None:
    target = config.pdf_dir() / f"{paper['id']}.pdf"
    if target.exists() and target.stat().st_size > 1024:
        return target
    for url in _pdf_candidates(paper):
        try:
            async with http.stream("GET", url, headers={"Accept": "application/pdf,*/*"}) as res:
                if res.status_code != 200:
                    continue
                data = bytearray()
                async for block in res.aiter_bytes(64 * 1024):
                    data.extend(block)
                    if len(data) > MAX_PDF_BYTES:
                        break
                if len(data) > MAX_PDF_BYTES or not bytes(data[:1024]).lstrip().startswith(b"%PDF"):
                    continue  # too large, or an HTML landing page / paywall
                target.write_bytes(data)
                return target
        except (httpx.HTTPError, OSError):
            continue
    return None


# ───────────────────────────── Parse & chunk ─────────────────────────────


PARSE_TIMEOUT = 180.0  # seconds one PDF may take before its parser is stopped
PLAIN_TIMEOUT = 60.0
_slow: set[str] = set()  # papers whose full parse was stopped in this session (ingest_pdfs reports them)


def _worker_command(pdf_path: Path, out_path: Path, parser: str) -> tuple[list[str], str | None]:
    """The command that parses one PDF in a process of its own, and the directory to run it in."""
    if getattr(sys, "frozen", False):  # the bundled app: its own executable takes --parse-pdf
        return [sys.executable, "--parse-pdf", str(pdf_path), str(out_path), parser], None
    return [sys.executable, "-m", "core.pdf_worker", str(pdf_path), str(out_path), parser], str(Path(__file__).resolve().parents[1])


async def parse_isolated(pdf_path: Path, parser: str, timeout: float) -> tuple[str, bool]:
    """Markdown of a PDF, parsed by a child process. Returns (text, timed_out).

    The PDF library holds Python's global lock while it works, so parsing inside this process
    (even on a worker thread) stops the server and the window until it is done. A child process
    cannot do that, runs in parallel with the others, and can be stopped when a PDF takes too long."""
    out_path = config.markdown_dir() / f"{pdf_path.stem}.{os.getpid()}.part"
    command, cwd = _worker_command(pdf_path, out_path, parser)
    flags = 0x08000000 | 0x00004000 if os.name == "nt" else 0  # no console window, below-normal priority
    try:
        proc = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags)
    except OSError:
        return "", False
    timed_out = False
    try:
        await asyncio.to_thread(proc.wait, timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:  # also when the job is cancelled or the app is quitting: never leave a parser running
        if proc.poll() is None:
            proc.kill()
            await asyncio.to_thread(proc.wait)
    try:
        return (out_path.read_text("utf-8", errors="replace") if proc.returncode == 0 and out_path.exists() else ""), timed_out
    finally:
        out_path.unlink(missing_ok=True)


def clean_markdown(markdown: str) -> str:
    """Remove parser artefacts: text recovered from inside figures, HTML comments and line-break tags."""
    text = re.sub(r"<!--\s*Start of picture text\s*-->.*?<!--\s*End of picture text\s*-->", " ", markdown, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    return re.sub(r"\n{4,}", "\n\n\n", text)


def chunk_markdown(markdown: str) -> list[tuple[str, str]]:
    """Split Markdown into (section, text) chunks of roughly CHUNK_CHARS, never across headings."""
    chunks: list[tuple[str, str]] = []
    section = ""
    buffer: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal buffer, size
        text = "\n".join(buffer).strip()
        if len(text) >= 40:
            chunks.append((section, text))
        buffer, size = [], 0

    for paragraph in re.split(r"\n\s*\n", markdown):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        first = paragraph.split("\n", 1)[0].strip()
        heading = _HEADING.match(first) or _BOLD_HEADING.match(first)
        if heading:
            flush()
            section = re.sub(r"[*_`#]+", "", heading.group(heading.lastindex or 1)).strip()[:120]
            rest = paragraph.split("\n", 1)[1].strip() if "\n" in paragraph else ""
            if not rest:
                continue
            paragraph = rest
        if size + len(paragraph) > CHUNK_CHARS and buffer:
            flush()
        while len(paragraph) > CHUNK_CHARS * 2:  # a table or an unbroken block
            cut = paragraph.rfind(" ", 0, CHUNK_CHARS * 2)
            cut = cut if cut > CHUNK_CHARS else CHUNK_CHARS * 2
            buffer.append(paragraph[:cut])
            flush()
            paragraph = paragraph[cut:].strip()
        buffer.append(paragraph)
        size += len(paragraph)
    flush()
    return chunks


def is_reference_section(section: str) -> bool:
    return bool(_REFERENCES.match(section or ""))


def body_text(markdown: str, limit: int = FULLTEXT_CHARS) -> tuple[str, bool]:
    """The paper without its bibliography, trimmed to `limit` chars (head + tail). Returns (text, was_trimmed)."""
    kept: list[str] = []
    for section, text in chunk_markdown(markdown):
        if is_reference_section(section):
            break
        kept.append(f"## {section}\n{text}" if section else text)
    body = "\n\n".join(kept) or markdown
    if len(body) <= limit:
        return body, False
    head, tail = int(limit * 0.68), int(limit * 0.32)
    return f"{body[:head]}\n\n[… middle of the paper omitted for length …]\n\n{body[-tail:]}", True


# ───────────────────────────── What the authors say is still open ─────────────────────────────

# A paper's introduction and related-work sections say what *earlier* work could not do; that is the
# paper's motivation, and the paper then goes on to address it. What is still open after the paper
# is written elsewhere: in its limitations, failure cases, discussion, conclusion and future work.
_FRONT_SECTION = re.compile(r"^(?:[\dIVX]+[.\d]*\s*)?(abstract|introduction|related works?|background|preliminar|prior work|motivation|overview)", re.I)
# A heading that announces the authors' own caveats: "6 Limitations", "Conclusion and Future Work",
# "H. Limitations and Failure Cases". Not "2.1 Limitations of existing methods", which is about others.
_OPEN_SECTION = re.compile(
    r"^(?:[A-Z]\.|[\dIVXA-Z]+(?:\.\d+)*\.?)?\s*(?:(?:discussions?|conclusions?|concluding remarks|summary)\s*(?:,|and|&)\s*)?"
    r"(?:limitations?|failure (?:cases?|modes?|analysis)|future (?:work|directions?|research)|open (?:problems?|questions?|challenges?)|shortcomings?|weaknesses)(?!\s+of\b)",
    re.I,
)
_CLOSING_SECTION = re.compile(r"\b(discussion|conclusions?|concluding|summary|outlook)\b", re.I)
_OPEN_CUE = re.compile(
    r"\b(limitations?|limited (?:to|by)|fail(?:s|ed|ure)?\b|future work|future research|we leave|left (?:for|to) future|"
    r"remains? (?:an? )?(?:open|unsolved|unclear|challenging|difficult|unexplored)|open (?:problem|question|challenge)|"
    r"(?:does|do|did) not (?:handle|support|generali[sz]e|scale|address|consider|account|work|model|extend)|"
    r"cannot (?:handle|recover|model|scale|generali[sz]e|be applied|deal)|unable to|struggles?|drawbacks?|shortcomings?|"
    r"beyond the scope|not (?:yet )?(?:addressed|explored|studied|evaluated|tested|supported)|we (?:did|do) not (?:evaluate|test|explore|consider|study)|"
    r"degrades?|breaks? down|still (?:requires?|suffers?|relies|struggles?))",
    re.I,
)
_SELF_REFERENCE = re.compile(r"\b(we|our|ours|this (?:work|paper|method|approach|study|model)|the proposed|future)\b", re.I)


_INLINE_OPEN = re.compile(r"\*\*\s*(?:limitations?|failure cases?|future work)(?:\s+and\s+[a-z ]{3,20})?\s*[.:]?\s*\*\*", re.I)
_RESOLVED = re.compile(
    r"\b(address(?:es|ed|ing)?|overcom(?:e|es|ing)|avoid(?:s|ing)?|tackl(?:e|es|ing)|resolv(?:e|es|ing)|alleviat(?:e|es|ing)|mitigat(?:e|es|ing)|solv(?:e|es|ing))"
    r" (?:this|these|the|such|those) (?:limitations?|issues?|problems?|drawbacks?|shortcomings?|challenges?)", re.I)


def open_problem_passages(markdown: str, limit: int = 1500) -> str:
    """The authors' own statements of what their work leaves open, taken from the back of the paper.

    Returns short passages prefixed with their section name, in reading order, or "" when the paper
    has no recognisable statement of this kind. Front matter is skipped on purpose (see above)."""
    chunks = [(section, text) for section, text in chunk_markdown(markdown) if not is_reference_section(section)]
    if not chunks:
        return ""
    total = sum(len(t) for _, t in chunks) or 1
    picked: list[tuple[float, int, str, str]] = []
    seen_chars = 0
    for idx, (section, text) in enumerate(chunks):
        position = seen_chars / total
        seen_chars += len(text)
        if _FRONT_SECTION.match(section) or (not section and position < 0.2):
            continue
        text = re.sub(r"\s+", " ", text)
        if "Answer: [" in text:
            continue  # a conference checklist ("Does the paper discuss limitations? Answer: [Yes]")
        dedicated = bool(_OPEN_SECTION.search(section))
        closing = bool(_CLOSING_SECTION.search(section))
        inline = _INLINE_OPEN.search(text)
        if inline and not dedicated:  # a "Limitations." paragraph inside another section
            text, dedicated, closing = text[inline.start():], True, False
        if not dedicated and not closing and position < 0.6:
            continue  # method and experiment sections: "X fails" there is usually about a baseline
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(\[*])", text) if len(s.strip()) > 25 and s.count("|") < 2]
        if dedicated and closing:  # "Conclusion and limitations": skip the recap, start where the caveats do
            first = next((i for i, s in enumerate(sentences) if _OPEN_CUE.search(s) and not _RESOLVED.search(s)), len(sentences))
            kept = sentences[first:]
        elif dedicated:
            kept = sentences
        else:
            kept = []
            for i, sentence in enumerate(sentences):
                if not _OPEN_CUE.search(sentence) or _RESOLVED.search(sentence):
                    continue
                # Outside a conclusion, only the authors speaking about their own work counts:
                # "X et al. fails on ..." in an experiment section describes a baseline.
                if not closing and (not _SELF_REFERENCE.search(sentence) or "et al" in sentence):
                    continue
                if i and re.match(r"(These|This|Such|Those)\b", sentence):
                    kept.append(sentences[i - 1])  # "These limitations ..." points at the sentence before
                kept.append(sentence)
                if i + 1 < len(sentences) and len(sentence) < 160:
                    kept.append(sentences[i + 1])  # a short cue sentence needs the one after it
        kept = list(dict.fromkeys(kept))
        if not kept:
            continue
        score = (3.0 if dedicated else 1.5 if closing else 0.4) + min(3, len(kept)) * 0.3
        picked.append((score, idx, section, " ".join(kept)))
    if any(score >= 3.0 for score, *_ in picked):
        picked = [p for p in picked if p[0] >= 1.5]  # a dedicated section exists: stray body sentences add only noise
    else:
        stray = [p for p in picked if p[0] < 1.5][:2]
        picked = [p for p in picked if p[0] >= 1.5] + stray
    if not picked:
        return ""
    out: list[tuple[int, str]] = []
    used = 0
    for score, idx, section, text in sorted(picked, key=lambda p: (-p[0], p[1])):
        room = limit - used
        if room < 160:
            break
        piece = text if len(text) <= room else text[:room].rsplit(" ", 1)[0] + " …"
        out.append((idx, f"({section or 'body'}) {piece}"))
        used += len(piece)
    return "\n".join(text for _, text in sorted(out))


async def index_pdf(ctx_db, paper_id: str, pdf_path: Path, parser: str) -> bool:
    """Parse a PDF on a worker thread and index its chunks. Returns False when no text came out."""
    global _parse_sem
    if _parse_sem is None:
        _parse_sem = asyncio.Semaphore(max(2, min(4, (os.cpu_count() or 4) // 2)))  # parsing is CPU-bound native code
    async with _parse_sem:
        # marker loads its models in every new process, so it gets much longer.
        text, timed_out = await parse_isolated(pdf_path, parser, PARSE_TIMEOUT * (5 if parser == "marker" and marker_available() else 1))
        if timed_out:
            # Too heavy for the full parse: take the text layer as it is, which is quick, so the
            # paper can still be read, searched and put in the matrix.
            _slow.add(paper_id)
            text, _ = await parse_isolated(pdf_path, "plain", PLAIN_TIMEOUT)
        markdown = clean_markdown(text)
    if len(markdown.strip()) < 500:  # scanned image PDF or a parser failure
        ctx_db.set_paper(paper_id, pdf_status="failed")
        return False
    markdown_path(paper_id).write_text(markdown, "utf-8")
    ctx_db.replace_chunks(paper_id, chunk_markdown(markdown))
    ctx_db.set_paper(paper_id, pdf_status="parsed", md_path=str(markdown_path(paper_id)))
    return True


def reset_parse_limiter() -> None:
    """The semaphore is bound to an event loop; the server calls this when it (re)starts."""
    global _parse_sem
    _parse_sem = None


async def ingest_pdfs(ctx: RunContext, paper_ids: list[str]) -> dict:
    """Download + parse the given papers (skipping any already parsed)."""
    db = ctx.db
    parser = config.load_settings().pdf_parser
    todo = [p for p in (db.get_paper(pid) for pid in paper_ids) if p and p["pdf_status"] in ("none", "failed") and _pdf_candidates(p)]
    for pid in paper_ids:
        p = db.get_paper(pid)
        if p and p["pdf_status"] == "none" and not _pdf_candidates(p):
            db.set_paper(pid, pdf_status="unavailable")
    stats = {"parsed": 0, "failed": 0, "requested": len(todo)}
    if not todo:
        return stats
    gate = asyncio.Semaphore(4)
    done = 0

    async def one(paper: dict) -> None:
        nonlocal done
        async with gate:
            path = await download_pdf(ctx.sources.http, paper)
            if path is None:
                db.set_paper(paper["id"], pdf_status="unavailable")
                stats["failed"] += 1
            elif await index_pdf(db, paper["id"], path, parser):
                stats["parsed"] += 1
            else:
                stats["failed"] += 1
            done += 1
            if done % 4 == 0 or done == len(todo):
                ctx.log(f"PDFs processed: {done}/{len(todo)} ({stats['parsed']} parsed)")

    await asyncio.gather(*(one(p) for p in todo))
    slow = [p for p in todo if p["id"] in _slow]
    if slow:
        _slow.difference_update(p["id"] for p in slow)
        ctx.log(f"{len(slow)} PDF{'s' if len(slow) != 1 else ''} took too long to parse in full (very large or image-heavy), so only "
                f"the plain text was kept: " + "; ".join(p["title"][:70] for p in slow[:4]) + ("…" if len(slow) > 4 else "") + ".", "warn")
    return stats


# ───────────────────────────── Matrix extraction ─────────────────────────────

_EXTRACT_SYSTEM = (
    "You extract structured facts from research papers for a comparison table. Report only what the paper states; "
    "use an empty string or empty list when the paper does not say. Be concrete: name architectures, datasets and "
    "numbers rather than describing them generically. Write for an expert reader, without filler."
)


async def _extract_one(ctx: RunContext, paper: dict, columns: list[CustomColumn], existing: dict | None) -> bool:
    db, wid = ctx.db, ctx.wid
    markdown = read_markdown(paper["id"]) if paper["pdf_status"] == "parsed" else ""
    if markdown:
        text, trimmed = body_text(markdown)
        source, tier = "fulltext", "reader"
    else:
        text, trimmed = (paper.get("abstract") or paper.get("tldr") or ""), False
        source, tier = "abstract", "lite"
    if len(text.strip()) < 80:
        return False
    header = f"Title: {paper['title']}\nYear: {paper.get('year') or 'unknown'}\nVenue: {paper.get('venue') or 'unknown'}\n"
    material = (
        f"{header}\n<paper>\n{text}\n</paper>" if source == "fulltext"
        else f"{header}\nOnly the abstract is available:\n<abstract>\n{text}\n</abstract>\n"
             "Fill what the abstract supports and leave the rest empty."
    )

    data = dict(existing or {})
    data.setdefault("custom", {})
    # Re-extract when we now have full text for a row that was built from the abstract.
    # ...unless the reader has edited the row by hand: their wording is never overwritten.
    edited = bool(existing and existing.get("edited"))
    needs_base = existing is None or (existing.get("source") == "abstract" and source == "fulltext" and not edited)
    model = existing.get("model", "") if existing else ""
    if needs_base:
        row = await ctx.llm.structured(
            tier, LLMMatrix, f"Extract the comparison-table fields for this paper.\n\n{material}",
            system=_EXTRACT_SYSTEM, purpose="matrix_extraction", ctx=ctx.billing, max_tokens=4000,
        )
        custom = data["custom"] if not (existing and existing.get("source") == "abstract" and source == "fulltext") else {}
        data = {**row.model_dump(), "custom": custom}
        model = ctx.llm.model_for(tier)
        if trimmed:
            ctx.notes["trimmed_papers"] = ctx.notes.get("trimmed_papers", 0) + 1

    missing = [c for c in columns if c.key not in data["custom"]]
    if missing:
        questions = "\n".join(f'- key "{c.key}": {c.question}' for c in missing)
        try:
            answers = await ctx.llm.structured(
                tier, LLMCustomAnswers,
                "Answer each question about this paper in at most two sentences. If the paper does not say, answer "
                f'"Not reported".\n\nQuestions:\n{questions}\n\n{material}',
                system=_EXTRACT_SYSTEM, purpose="matrix_custom_columns", ctx=ctx.billing, max_tokens=2500,
            )
            wanted = {c.key for c in missing}
            for a in answers.answers:
                if a.key in wanted:
                    data["custom"][a.key] = a.answer.strip()
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"Custom columns failed for “{paper['title'][:60]}”: {exc}", "warn")
    elif not needs_base:
        return False
    data.pop("source", None), data.pop("model", None), data.pop("extracted_at", None)
    db.save_matrix_row(wid, paper["id"], data, source if needs_base else (existing or {}).get("source", source), model)
    return True


async def extract_matrix(ctx: RunContext, paper_ids: list[str]) -> dict:
    """Create or complete matrix rows for the given papers, in parallel."""
    db, wid = ctx.db, ctx.wid
    ws = db.get_workspace(wid) or {}
    columns = [CustomColumn(**c) for c in (ws.get("config") or {}).get("custom_columns", [])]
    existing = db.matrix_rows(wid)
    stats = {"extracted": 0, "failed": 0, "skipped": 0}
    if not ctx.llm.ready():
        ctx.log("Matrix extraction needs an LLM API key (Settings).", "warn")
        return stats
    papers = [p for p in (db.get_paper(pid) for pid in paper_ids) if p]
    total, done = len(papers), 0
    budget_hit = False

    async def one(paper: dict) -> None:
        nonlocal done, budget_hit
        if budget_hit:
            return
        try:
            changed = await _extract_one(ctx, paper, columns, existing.get(paper["id"]))
            stats["extracted" if changed else "skipped"] += 1
        except BudgetExceeded:
            budget_hit = True
        except LLMError as exc:
            stats["failed"] += 1
            ctx.log(f"Extraction failed for “{paper['title'][:60]}”: {exc}", "warn")
        done += 1
        if done % 5 == 0 or done == total:
            ctx.log(f"Matrix rows: {done}/{total}")
            ctx.emit({"type": "matrix_updated"})

    await asyncio.gather(*(one(p) for p in papers))
    if budget_hit:
        ctx.log(f"Stopped extracting: the per-run budget (${config.load_settings().run_budget_usd:.2f}) was reached.", "warn")
    if ctx.notes.get("trimmed_papers"):
        ctx.log(f"{ctx.notes['trimmed_papers']} long paper(s) were trimmed to ~{FULLTEXT_CHARS // 1000}k characters (start + end) for extraction.")
    return stats
