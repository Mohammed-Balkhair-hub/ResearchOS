"""The reading room: a paper's PDF with marks on it, a guide for reading it in three passes, and a
tutor that answers about what is on the page.

Where things are   Every position is kept as a fraction of the page (0 to 1 from the top left), so a
                   mark lands in the same place at any zoom and on any screen. Pages are numbered
                   from 1, as a reader counts them.
Finding a passage  The guide's marks are quotations. Each is looked up in the PDF's own text; one
                   that cannot be found is dropped, never placed by guesswork.
The three passes   After S. Keshav, "How to Read a Paper": a skim to see what the paper is, a second
                   read to understand it, a third to question it. Each pass has one fixed colour.
Who owns a mark    The paper. Like its reading status and notes, the marks, the guide and the pen
                   strokes show wherever the paper is opened, in any study or workspace.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

from . import config, pdf_extractor
from .db import Database, now_iso
from .llm_client import LLMClient, LLMContext, LLMError
from .runtime import RunContext
from .schemas import LLMReadingGuide

# One fixed colour per pass. The reader's own highlighter uses other colours, so a glance tells
# whose mark it is.
PASSES = [
    {"step": 1, "name": "Skim", "color": "#F2C200", "minutes": "5 to 10 minutes",
     "goal": "See what the paper is: the problem, what it claims, the headline result and the conclusion. Read only the marked "
             "passages, the section titles and the figures. Then decide whether it deserves a second pass.",
     "kinds": ["problem", "claim", "result", "conclusion"]},
    {"step": 2, "name": "Understand", "color": "#2FB55D", "minutes": "up to an hour",
     "goal": "Follow the substance: how the method works, what the experiments are, and which results carry the claims. Study the "
             "marked figures and tables. Skip proofs and derivations for now.",
     "kinds": ["method", "definition", "setup", "evidence", "figure"]},
    {"step": 3, "name": "Question", "color": "#F0605D", "minutes": "as long as it takes",
     "goal": "Read as a sceptic: what does it assume, where is the evidence thinner than the claim, what would you have done "
             "differently, and what is left open.",
     "kinds": ["assumption", "limitation", "weak_point", "open_question"]},
]
KIND_STEP = {kind: p["step"] for p in PASSES for kind in p["kinds"]}
KIND_LABEL = {
    "problem": "Problem", "claim": "Claim", "result": "Headline result", "conclusion": "Conclusion", "method": "Method",
    "definition": "Definition", "setup": "Experimental setup", "evidence": "Evidence", "figure": "Figure or table",
    "assumption": "Assumption", "limitation": "Limitation", "weak_point": "Weak point", "open_question": "Open question",
}
STEP_COLOR = {p["step"]: p["color"] for p in PASSES}
USER_COLORS = ["#3B9BF5", "#9B6DF2", "#FF8A1F"]  # the reader's highlighter
INK_COLORS = ["#1F2933", "#E03131", "#1C7ED6", "#2F9E44"]  # the reader's pen
ANNOTATION_KINDS = ("highlight", "ink", "note")

GUIDE_CHARS = 110_000  # of the paper's text shown to the model that writes the guide
CHAT_CHARS = 120_000
_REFERENCES = re.compile(r"^(?:\d+\.?\s*)?(references|bibliography|works cited|literature cited)\s*$", re.I)


# ───────────────────────────── The PDF's own text and geometry ─────────────────────────────


def pdf_file(paper_id: str) -> Path | None:
    path = config.pdf_dir() / f"{paper_id}.pdf"
    return path if path.exists() and path.stat().st_size > 1024 else None


def _norm(text: str) -> str:
    """Letters and digits only, lower case: the same passage compares equal however the PDF broke
    its lines, hyphenated its words or drew its ligatures."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).lower() if ch.isalnum())


@dataclass
class PageText:
    width: float
    height: float
    words: list[tuple[float, float, float, float, str, int]]  # x0, y0, x1, y1 as fractions; text; line key
    stream: str = ""  # every word normalised and joined, to search in
    owner: list[int] = field(default_factory=list)  # for each character of `stream`, the word it came from

    def text(self, upto_word: int | None = None) -> str:
        """The page as paragraphs, in the PDF's own reading order."""
        words = self.words if upto_word is None else self.words[:upto_word]
        out, block, current = [], None, []
        for w in words:
            key = w[5] // 1000
            if block is not None and key != block and current:
                out.append(" ".join(current))
                current = []
            block = key
            current.append(w[4])
        if current:
            out.append(" ".join(current))
        return "\n\n".join(out)


@dataclass
class PaperText:
    pages: list[PageText]
    references_at: tuple[int, int] | None = None  # (page index, word index) where the reference list starts


_cache: OrderedDict[tuple[str, int, int], PaperText] = OrderedDict()


def _parse(path: Path) -> PaperText:
    import pymupdf

    pages: list[PageText] = []
    references_at = None
    with pymupdf.open(path) as doc:
        for index, page in enumerate(doc):
            w, h = float(page.rect.width) or 1.0, float(page.rect.height) or 1.0
            words: list[tuple[float, float, float, float, str, int]] = []
            stream: list[str] = []
            owner: list[int] = []
            block_start: dict[int, int] = {}
            for x0, y0, x1, y1, text, block, line, _ in page.get_text("words"):
                if not text.strip() or x1 <= x0 or y1 <= y0:
                    continue
                block_start.setdefault(block, len(words))
                words.append((round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4), text, block * 1000 + line))
                normal = _norm(text)
                stream.append(normal)
                owner.extend([len(words) - 1] * len(normal))
            parsed = PageText(w, h, words, "".join(stream), owner)
            pages.append(parsed)
            if references_at is None and index > 0:
                for block, start in block_start.items():
                    heading = " ".join(t[4] for t in words[start:start + 4] if t[5] // 1000 == block)
                    if _REFERENCES.match(heading.strip()):
                        references_at = (index, start)
                        break
    return PaperText(pages, references_at)


def paper_text(paper_id: str) -> PaperText | None:
    """The words of a paper's PDF and where each one sits. Reading a PDF takes a moment, so the last
    few are kept in memory; call this from a worker thread."""
    path = pdf_file(paper_id)
    if path is None:
        return None
    stat = path.stat()
    key = (paper_id, int(stat.st_mtime), stat.st_size)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    try:
        parsed = _parse(path)
    except Exception:  # a damaged file: the reader shows the paper without its PDF
        return None
    _cache[key] = parsed
    while len(_cache) > 4:
        _cache.popitem(last=False)
    return parsed


def _line_rects(page: PageText, first: int, last: int) -> list[list[float]]:
    """One box per line of text between two words, as [x, y, width, height]."""
    rects: list[list[float]] = []
    key = None
    for x0, y0, x1, y1, _, line in page.words[first:last + 1]:
        if line == key and rects:
            r = rects[-1]
            right, bottom = max(r[0] + r[2], x1), max(r[1] + r[3], y1)
            r[0], r[1] = min(r[0], x0), min(r[1], y0)
            r[2], r[3] = right - r[0], bottom - r[1]
        else:
            rects.append([x0, y0, x1 - x0, y1 - y0])
            key = line
    return [[round(v, 4) for v in r] for r in rects]


def _find(stream: str, needle: str, loose: bool) -> tuple[int, int] | None:
    at = stream.find(needle)
    if at >= 0:
        return at, at + len(needle)
    if not loose or len(needle) < 60:
        return None
    # The quotation differs from the page by a word or a symbol somewhere inside: accept the span
    # between its opening and closing words when that span is about as long as the quotation.
    head, tail = needle[:24], needle[-24:]
    start = stream.find(head)
    while start >= 0:
        end = stream.find(tail, start + len(head))
        if end >= 0 and 0.6 * len(needle) <= end + len(tail) - start <= 1.5 * len(needle):
            return start, end + len(tail)
        start = stream.find(head, start + 1)
    return None


def locate(text: PaperText, quote: str, page: int) -> dict | None:
    """Where a quotation sits in the PDF: {page, rects, quote, span}, or None when it is not there.
    The stated page is tried first, then the others from nearest to farthest."""
    needle = _norm(quote)
    if len(needle) < 16:
        return None
    hint = min(max(page - 1, 0), len(text.pages) - 1)
    for index in sorted(range(len(text.pages)), key=lambda i: abs(i - hint)):
        current = text.pages[index]
        span = _find(current.stream, needle, loose=abs(index - hint) <= 1)
        if span is None:
            continue
        first, last = current.owner[span[0]], current.owner[span[1] - 1]
        if text.references_at and (index, first) >= text.references_at:
            return None
        return {"page": index + 1, "rects": _line_rects(current, first, last), "span": (first, last),
                "quote": " ".join(w[4] for w in current.words[first:last + 1])}
    return None


def page_words(text: PaperText, page: int) -> list[list]:
    """What the highlighter snaps to: every word of a page as [x0, y0, x1, y1, text, line]."""
    if not 1 <= page <= len(text.pages):
        return []
    return [list(w) for w in text.pages[page - 1].words]


def body_pages(text: PaperText, limit: int) -> tuple[list[tuple[int, str]], bool]:
    """(page number, text) up to the reference list and within `limit` characters; and whether the
    paper was longer than that."""
    out: list[tuple[int, str]] = []
    used = 0
    for index, page in enumerate(text.pages):
        upto = None
        if text.references_at and index >= text.references_at[0]:
            if index > text.references_at[0]:
                break
            upto = text.references_at[1]
        body = page.text(upto).strip()
        if not body:
            continue
        if used + len(body) > limit:
            room = limit - used
            if room > 1500:
                out.append((index + 1, body[:room]))
            return out, True
        out.append((index + 1, body))
        used += len(body)
    return out, False


# ───────────────────────────── What the reader sees ─────────────────────────────


def view(db: Database, wid: str, paper: dict, study: dict | None = None) -> dict:
    """Everything the reading room needs except the page geometry, which is read on a worker thread."""
    record = Database.to_record(paper)
    reading = db.reading(paper["id"])
    plan = next((p for p in db.study_papers(study["id"]) if p["id"] == paper["id"]), None) if study else None
    return {
        "paper": {"id": paper["id"], "title": paper["title"], "authors_short": record.authors_short(), "year": paper["year"],
                  "venue": paper["venue"] or "", "url": paper["url"] or "", "pdf_status": paper["pdf_status"],
                  "can_fetch": bool(pdf_extractor._pdf_candidates(paper))},
        "has_pdf": pdf_file(paper["id"]) is not None,
        "reading": {"status": reading["status"], "note": reading["note"], "step": reading["step"]},
        "annotations": db.annotations(paper["id"]),
        "guide": db.reading_guide(paper["id"]),
        "passes": PASSES, "kind_labels": KIND_LABEL, "user_colors": USER_COLORS, "ink_colors": INK_COLORS,
        "study": {"id": study["id"], "title": study["title"], "gap": study["gap"], "why": (plan or {}).get("why") or "",
                  "look_for": (plan or {}).get("look_for") or ""} if study else None,
    }


def clean_annotation(item: dict, pages: int | None = None) -> dict:
    """A mark as sent by the reader's device, checked before it is stored. Raises ValueError."""
    kind = item.get("kind")
    if kind not in ANNOTATION_KINDS:
        raise ValueError("Unknown kind of mark.")
    page = int(item.get("page") or 0)
    if page < 1 or (pages is not None and page > pages):
        raise ValueError("That page does not exist.")
    data = item.get("data") or {}

    def unit(v: object) -> float:
        return round(min(1.5, max(-0.5, float(v))), 4)  # a stroke may run slightly off the page

    if kind == "highlight":
        rects = [[unit(n) for n in r[:4]] for r in (data.get("rects") or [])[:400] if len(r) >= 4]
        if not rects:
            raise ValueError("A highlight needs at least one box.")
        data = {"rects": rects}
    elif kind == "ink":
        points = [unit(n) for n in (data.get("pts") or [])[:20_000]]
        if len(points) < 2 or len(points) % 2:
            raise ValueError("A pen stroke needs points.")
        data = {"pts": points, "w": round(min(0.05, max(0.0005, float(data.get("w") or 0.003))), 5),
                "tool": "marker" if data.get("tool") == "marker" else "pen"}
    else:
        data = {"x": unit(data.get("x") or 0), "y": unit(data.get("y") or 0)}
    color = str(item.get("color") or "")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = USER_COLORS[0] if kind != "ink" else INK_COLORS[0]
    aid = str(item.get("id") or "")
    return {"id": aid if re.fullmatch(r"a[0-9a-zA-Z_-]{6,40}", aid) else None, "page": page, "kind": kind, "source": "user", "step": 0,
            "label": "", "color": color, "data": data, "quote": str(item.get("quote") or "")[:4000], "note": str(item.get("note") or "")[:20_000]}


# ───────────────────────────── The guide: three passes ─────────────────────────────

_GUIDE_SYSTEM = (
    "You prepare a research paper for a careful reader who follows the three-pass method (S. Keshav, \"How to Read a "
    "Paper\"). You choose the passages that deserve the reader's attention on each pass. Every passage you choose is an "
    "exact quotation, because it is then found in the PDF and highlighted: a quotation that is not word for word in the "
    "text is thrown away. You are selective. A page covered in highlights teaches nothing."
)

_running: dict[str, asyncio.Task] = {}
_failed: dict[str, str] = {}


def guide_state(paper_id: str) -> dict:
    """Whether a guide is being written for this paper right now, and why the last attempt failed."""
    task = _running.get(paper_id)
    return {"running": bool(task and not task.done()), "error": _failed.get(paper_id)}


def _guide_prompt(paper: dict, study: dict | None, plan: dict | None, pages: list[tuple[int, str]], truncated: bool) -> str:
    record = Database.to_record(paper)
    purpose = ""
    if study:
        purpose = f"\nWHY THE READER IS READING IT\nThey are studying this: {study['gap']}\n"
        if plan and plan.get("why"):
            purpose += f"It is on their reading plan because: {plan['why']}\n"
        if plan and plan.get("look_for"):
            purpose += f"They were told to look for: {plan['look_for']}\n"
    body = "\n\n".join(f"=== Page {n} ===\n{text}" for n, text in pages)
    return (
        f"PAPER: {paper['title']} — {record.authors_short()} ({paper['year'] or 'n.d.'})\n"
        f"{purpose}\n"
        "THE THREE PASSES AND WHAT TO MARK ON EACH\n"
        "Pass 1, the skim (5 to 10 minutes). What a reader needs in order to say what the paper is and whether to go on. Mark the "
        "problem it addresses [problem], its central claims or contributions [claim], the headline result [result] and the "
        "conclusion [conclusion]. 5 to 8 marks, mostly from the abstract, the introduction and the conclusion.\n"
        "Pass 2, understanding (up to an hour). The substance, without the detail of proofs. Mark the key steps of the method "
        "[method], definitions the rest depends on [definition], the experimental setup the numbers rest on, meaning data, "
        "baselines and metrics [setup], the results that carry the claims [evidence], and the caption of each figure or table "
        "worth studying [figure]. 10 to 18 marks.\n"
        "Pass 3, questioning. Where a sceptical expert would push. Mark assumptions the method or the evaluation rests on "
        "[assumption], limitations the authors admit [limitation], places where the evidence is thinner than the claim made "
        "from it [weak_point], and what is left open [open_question]. 5 to 10 marks."
        + (" Prefer the passages that bear on what the reader is studying.\n" if study else "\n")
        + "\nRULES\n"
        "- \"quote\" is copied EXACTLY from the page text below, word for word, 8 to 35 words, all from one paragraph. Do not "
        "paraphrase, do not join sentences that are apart, do not correct typos or the hyphens left by line breaks.\n"
        "- \"page\" is the number in the \"=== Page N ===\" header above the passage.\n"
        "- \"kind\" is one of the words in square brackets above. It decides the pass, so choose it with care.\n"
        "- Never mark the reference list, the acknowledgements, author names or affiliations.\n"
        "- A passage is marked once. No two marks overlap.\n"
        "- \"note\" is one short sentence to the reader in plain words: why the passage matters or what to ask of it. For pass 3, "
        "say what to doubt or check. Do not repeat the passage.\n"
        "- Also answer the five questions of the first pass (category, context, contributions, correctness, clarity), and write "
        "for each pass 2 or 3 questions the reader should be able to answer before moving on. The questions are about this "
        "paper, specific enough that a wrong answer is possible.\n"
        + ("- The paper is long: only its first part is shown. Mark what is shown.\n" if truncated else "")
        + f"\n<paper>\n{body}\n</paper>"
    )


async def build_guide(ctx: RunContext, paper_id: str, study_id: str | None = None) -> dict:
    """Write the three-pass guide for a paper and put its marks on the PDF. Replaces an earlier guide;
    the reader's own marks are not touched. Raises ValueError with a message for the reader."""
    db = ctx.db
    paper = db.get_paper(paper_id)
    text = await asyncio.to_thread(paper_text, paper_id)
    if not paper or text is None:
        raise ValueError("This paper has no PDF to mark.")
    pages, truncated = body_pages(text, GUIDE_CHARS)
    if sum(len(t) for _, t in pages) < 1500:
        raise ValueError("This PDF has no text to mark. It is probably a scan.")
    study = db.get_study(ctx.wid, study_id) if study_id else None
    plan = next((p for p in db.study_papers(study_id) if p["id"] == paper_id), None) if study else None

    reply = await ctx.llm.structured("workhorse", LLMReadingGuide, _guide_prompt(paper, study, plan, pages, truncated),
                                     system=_GUIDE_SYSTEM, purpose="reader_guide", ctx=ctx.billing, max_tokens=7000)
    marks: list[dict] = []
    taken: dict[int, list[tuple[int, int]]] = {}
    for mark in reply.marks:
        found = locate(text, mark.quote, mark.page)
        if found is None:
            continue
        first, last = found["span"]
        if any(first <= b and a <= last for a, b in taken.get(found["page"], [])):
            continue  # overlaps a passage already marked
        taken.setdefault(found["page"], []).append((first, last))
        step = KIND_STEP[mark.kind]
        marks.append({"page": found["page"], "kind": "highlight", "source": "guide", "step": step, "label": mark.kind,
                      "color": STEP_COLOR[step], "data": {"rects": found["rects"]}, "quote": found["quote"], "note": mark.note.strip()})
    if not marks:
        raise ValueError("None of the passages the model chose could be found in the PDF, so nothing was marked. Try again.")
    marks.sort(key=lambda m: (m["page"], m["data"]["rects"][0][1]))
    with db.tx():
        db.delete_annotations(paper_id, source="guide")
        db.add_annotations(paper_id, marks)
    guide = {
        "created_at": now_iso(), "model": ctx.llm.model_for("workhorse"),
        "five": {"category": reply.category.strip(), "context": reply.context.strip(), "contributions": [c.strip() for c in reply.contributions if c.strip()][:5],
                 "correctness": reply.correctness.strip(), "clarity": reply.clarity.strip()},
        "checks": {"1": reply.check_1[:3], "2": reply.check_2[:3], "3": reply.check_3[:3]},
        "counts": {str(p["step"]): sum(m["step"] == p["step"] for m in marks) for p in PASSES},
        "asked": len(reply.marks), "placed": len(marks), "truncated": truncated,
        "focus": {"study_id": study["id"], "title": study["title"]} if study else None,
    }
    db.save_reading_guide(paper_id, guide)
    return guide


def start_guide(ctx: RunContext, paper_id: str, study_id: str | None, done) -> bool:
    """Write the guide in the background; `done()` is called when it ends either way. False when one
    is already being written for this paper."""
    if guide_state(paper_id)["running"]:
        return False
    _failed.pop(paper_id, None)

    async def work() -> None:
        try:
            await build_guide(ctx, paper_id, study_id)
        except asyncio.CancelledError:
            raise
        except (ValueError, LLMError) as exc:
            _failed[paper_id] = str(exc)
        except Exception as exc:  # reported to the reader rather than lost in a background task
            _failed[paper_id] = f"{type(exc).__name__}: {exc}"
        finally:
            _running.pop(paper_id, None)
            done()

    _running[paper_id] = asyncio.get_running_loop().create_task(work())
    return True


# ───────────────────────────── The tutor beside the page ─────────────────────────────

_READER_SYSTEM = (
    "You are a patient, rigorous tutor sitting beside a researcher while they read one paper. The paper's text is given "
    "to you page by page. They may point at a passage and ask about it.\n"
    "Rules:\n"
    "- Answer from the paper. After each claim about what the paper says, give the page like (p. 4). Use only page numbers "
    "that exist. If the paper does not say, say so plainly.\n"
    "- You may add background the paper assumes (a definition, the standard method it builds on). Mark it as background, "
    "so the reader knows it is not from the paper.\n"
    "- When they point at a passage, explain that passage first: what it says in plain words, then what it depends on. "
    "Define each term the first time. Use a small concrete example when it helps.\n"
    "- Keep it short. The reader is in the middle of reading: two or three short paragraphs unless they ask for more.\n"
    "- Be honest about weaknesses. Separate what the authors claim from what they show.\n"
    "- Write in Markdown; write mathematics in LaTeX, inline as $...$ and display as $$...$$.\n"
    "- When asked to quiz them, ask one question at a time and wait for the answer. Then say what was right, what was "
    "missing, and where in the paper to look."
)


def thread_of(paper_id: str) -> str:
    return f"paper:{paper_id}"


def _pages_for_chat(text: PaperText, page: int) -> tuple[list[tuple[int, str]], bool]:
    """The whole paper when it fits. Otherwise the opening pages and the pages around where the
    reader is, in full, and as much of the rest as fits."""
    whole = [(i + 1, p.text().strip()) for i, p in enumerate(text.pages)]
    whole = [(n, t) for n, t in whole if t]
    if sum(len(t) for _, t in whole) <= CHAT_CHARS:
        return whole, False
    near = {n for n, _ in whole if n <= 2 or abs(n - page) <= 3}
    room = CHAT_CHARS - sum(len(t) for n, t in whole if n in near)
    rest = [(n, t) for n, t in whole if n not in near]
    share = max(0, room) // max(1, len(rest))
    out = [(n, t if n in near else t[:share]) for n, t in whole]
    return [(n, t) for n, t in out if t], True


async def chat_stream(llm: LLMClient, db: Database, wid: str, paper: dict, message: str, *, page: int = 1, quote: str = "",
                      study_id: str | None = None) -> AsyncIterator[dict]:
    """Yield the same events as the workspace chat: sources → delta… → done (or error)."""
    pid = paper["id"]
    thread = thread_of(pid)
    record = Database.to_record(paper)
    study = db.get_study(wid, study_id) if study_id else None
    history = db.chat_messages(wid, thread)[-6:]
    quote = " ".join(quote.split())[:3000]
    yield {"type": "sources", "sources": []}

    text = await asyncio.to_thread(paper_text, pid)
    partial = False
    if text is not None:
        pages, partial = _pages_for_chat(text, page)
        body = "\n\n".join(f"=== Page {n} ===\n{t}" for n, t in pages)
        position = f"The reader has page {page} of {len(text.pages)} in front of them.\n"
    else:
        markdown = pdf_extractor.read_markdown(pid)
        body = markdown[:CHAT_CHARS] if markdown else f"(Only the abstract is available.)\n{paper['abstract'] or ''}"
        position = "The PDF is not available, so page numbers cannot be given: say which section instead.\n"

    shown = f"> {quote}\n>\n> (p. {page})\n\n{message}" if quote else message
    scope = {"paper_ids": [pid], "cluster_ids": []}
    user_msg = db.add_chat_message(wid, "user", shown, [], scope, thread)
    transcript = "\n".join(f"{m['role'].upper()}: {m['content'][:1500]}" for m in history)
    prompt = (
        f"PAPER: {paper['title']} — {record.authors_short()} ({paper['year'] or 'n.d.'})\n"
        + (f"The reader is studying this, and reads the paper for it: {study['gap']}\n" if study else "")
        + position
        + ("The paper is long: pages far from where the reader is are shortened.\n" if partial else "")
        + f"\n<paper>\n{body}\n</paper>\n"
        + (f"\n<conversation_so_far>\n{transcript}\n</conversation_so_far>\n" if transcript else "")
        + (f"\nThe reader points at this passage on page {page}:\n<passage>\n{quote}\n</passage>\n" if quote else "")
        + f"\nQuestion: {message}"
    )
    answer = ""
    try:
        async for delta in llm.stream("chat", prompt, system=_READER_SYSTEM, purpose="reader_tutor",
                                      ctx=LLMContext(workspace_id=wid), max_tokens=5000):
            answer += delta
            yield {"type": "delta", "text": delta}
    except LLMError as exc:
        db.execute("DELETE FROM chat_messages WHERE id=?", (user_msg["id"],))
        yield {"type": "error", "message": str(exc)}
        return
    if not answer.strip():
        db.execute("DELETE FROM chat_messages WHERE id=?", (user_msg["id"],))
        yield {"type": "error", "message": "The model returned an empty answer. Try again or pick another chat model."}
        return
    yield {"type": "done", "message": db.add_chat_message(wid, "assistant", answer, [], scope, thread)}


# ───────────────────────────── Taking the marks elsewhere ─────────────────────────────


def _rgb(color: str) -> tuple[float, float, float]:
    try:
        return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return (1.0, 0.8, 0.0)


def annotated_pdf(db: Database, paper_id: str, sources: tuple[str, ...] | None = None) -> bytes | None:
    """The PDF with every mark written into it as a standard annotation, so another reader
    (Zotero, Preview, GoodNotes, Acrobat) shows the same highlights, pen strokes and notes.
    `sources` keeps only the marks made in those places (the copy sent to Zotero leaves out the
    marks that came from Zotero, which it already has)."""
    import pymupdf

    path = pdf_file(paper_id)
    if path is None:
        return None
    with pymupdf.open(path) as doc:
        for a in db.annotations(paper_id):
            if not 1 <= a["page"] <= doc.page_count or (sources is not None and a["source"] not in sources):
                continue
            page = doc[a["page"] - 1]
            w, h, back = page.rect.width, page.rect.height, page.derotation_matrix
            try:
                if a["kind"] == "highlight":
                    quads = [(pymupdf.Rect(x * w, y * h, (x + rw) * w, (y + rh) * h) * back).quad for x, y, rw, rh in a["data"].get("rects", [])]
                    annot = page.add_highlight_annot(quads)
                    annot.set_colors(stroke=_rgb(a["color"]))
                    label = KIND_LABEL.get(a["label"], "")
                    content = " — ".join(part for part in (f"Pass {a['step']}: {label}" if a["step"] else "", a["note"]) if part)
                elif a["kind"] == "ink":
                    pts = a["data"].get("pts", [])
                    stroke = [tuple(pymupdf.Point(pts[i] * w, pts[i + 1] * h) * back) for i in range(0, len(pts) - 1, 2)]
                    if len(stroke) < 2:
                        stroke = stroke * 2
                    annot = page.add_ink_annot([stroke])
                    annot.set_border(width=max(0.4, float(a["data"].get("w") or 0.003) * w))
                    annot.set_colors(stroke=_rgb(a["color"]))
                    if a["data"].get("tool") == "marker":
                        annot.set_opacity(0.4)
                    content = a["note"]
                else:
                    annot = page.add_text_annot(pymupdf.Point(a["data"].get("x", 0) * w, a["data"].get("y", 0) * h) * back, a["note"] or "")
                    annot.set_colors(stroke=_rgb(a["color"]))
                    content = a["note"]
                annot.set_info(content=content, title="ResearchOS")
                annot.update()
            except Exception:  # one mark that the PDF library refuses should not cost the others
                continue
        return doc.tobytes(garbage=3, deflate=True)


def marks_as_notes(db: Database, paper_id: str) -> str:
    """The reader's own highlights and notes as Markdown, in page order, for the paper's notes.
    Marks made in Zotero are the reader's own too."""
    lines = []
    for a in (m for m in db.annotations(paper_id) if m["source"] != "guide"):
        if a["kind"] == "highlight" and a["quote"].strip():
            lines.append(f"- “{' '.join(a['quote'].split())}” (p. {a['page']})" + (f"\n  - {a['note'].strip()}" if a["note"].strip() else ""))
        elif a["kind"] == "note" and a["note"].strip():
            lines.append(f"- Note on p. {a['page']}: {a['note'].strip()}")
    return "\n".join(lines)
