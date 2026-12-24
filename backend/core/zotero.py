"""Keeping a study in step with the reader's Zotero library.

Out   A study becomes a collection. Each paper on its plan becomes an item in it (or is matched to
      an item the library already has), tagged with its place on the plan and whether it has been
      read. The reader's notes on a paper go under it as a note, and the study's synthesis goes in
      the collection. The PDF goes under the item with the marks made in ResearchOS written into it.
In    Annotations made in Zotero on that PDF come back and show in the reading room.

One rule keeps the two from fighting: a mark is edited where it was made. Marks made here reach
Zotero inside the PDF, where Zotero shows them and does not change them. Marks made in Zotero are
shown here and changed there. Nothing has two homes, so nothing can be overwritten.

Zotero keeps an item's details once it has them: after an item is created (or matched), its title,
authors and so on are the library's business and are never rewritten from here. Only the tags this
module manages, the collection membership, the notes it wrote and the PDF it sent are kept current.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import time
from typing import Any, Callable

import httpx

from . import config, reader
from .db import Database, now_iso
from .schemas import normalize_title

API = "https://api.zotero.org"
KEY_PAGE = "https://www.zotero.org/settings/keys"
OUR_TAG = "ResearchOS"
STAGE_TAGS = {"foundations": "Foundations", "core": "Core methods", "frontier": "Recent advances",
              "evaluation": "Benchmarks and surveys", "context": "Context"}
STATUS_TAGS = {"todo": "To read", "reading": "Reading", "done": "Read"}
MANAGED_TAGS = {OUR_TAG, *STAGE_TAGS.values(), *STATUS_TAGS.values()}
PDF_TITLE = "PDF (ResearchOS)"
_CONFERENCE = re.compile(r"\b(conference|proceedings|workshop|symposium|neurips|icml|iclr|cvpr|eccv|iccv|acl|emnlp|naacl|aaai|ijcai|kdd|sigir|siggraph)\b", re.I)


class ZoteroError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def make_client() -> httpx.AsyncClient:
    """Tests replace this to talk to a pretend Zotero."""
    return httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=True)


class Zotero:
    """The few calls of Zotero's web API that a sync needs."""

    def __init__(self, key: str, http: httpx.AsyncClient, user_id: str = "", base: str = API) -> None:
        self.key, self.http, self.user_id, self.base = key, http, user_id, base

    @property
    def lib(self) -> str:
        return f"/users/{self.user_id}"

    async def send(self, method: str, path: str, *, ok: tuple[int, ...] = (200, 201, 204), **kwargs: Any) -> httpx.Response:
        headers = {"Zotero-API-Version": "3", "Zotero-API-Key": self.key, **kwargs.pop("headers", {})}
        for attempt in range(4):
            try:
                res = await self.http.request(method, self.base + path, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise ZoteroError("Cannot reach zotero.org. Check the internet connection and try again.") from exc
            if res.status_code in (429, 503) and attempt < 3:  # asked to slow down
                await asyncio.sleep(min(15.0, float(res.headers.get("Retry-After") or 2 * (attempt + 1))))
                continue
            if res.headers.get("Backoff"):
                await asyncio.sleep(min(5.0, float(res.headers["Backoff"])))
            if res.status_code in ok:
                return res
            raise ZoteroError(_explain(res), res.status_code)
        raise ZoteroError("Zotero is busy. Try again in a few minutes.", 429)

    async def whoami(self) -> dict:
        """The account a key belongs to and what the key may do."""
        try:
            data = (await self.send("GET", "/keys/current")).json()
        except ZoteroError as exc:
            if exc.status in (403, 404):
                raise ZoteroError(f"Zotero does not recognise this key. Make a new one at {KEY_PAGE} and paste it again.", 403) from exc
            raise
        access = (data.get("access") or {}).get("user") or {}
        self.user_id = str(data.get("userID") or "")
        return {"user_id": self.user_id, "username": data.get("username") or "", "library": bool(access.get("library")),
                "write": bool(access.get("write")), "files": bool(access.get("files")), "notes": bool(access.get("notes"))}

    async def write(self, what: str, objects: list[dict]) -> tuple[dict[int, dict], dict[int, str]]:
        """Create or change up to any number of items or collections, fifty at a time. Returns, by
        position in `objects`, what was written ({key, version}) and why the rest was refused."""
        written: dict[int, dict] = {}
        refused: dict[int, str] = {}
        for start in range(0, len(objects), 50):
            body = (await self.send("POST", f"{self.lib}/{what}", json=objects[start:start + 50], ok=(200,))).json()
            for index, obj in (body.get("successful") or {}).items():
                written[start + int(index)] = {"key": obj["key"], "version": obj.get("version", 0)}
            for index, key in (body.get("unchanged") or {}).items():
                written[start + int(index)] = {"key": key, "version": objects[start + int(index)].get("version", 0)}
            for index, why in (body.get("failed") or {}).items():
                refused[start + int(index)] = str(why.get("message") or why.get("code") or "refused")
        return written, refused

    async def items(self, keys: list[str]) -> dict[str, dict]:
        """The items with these keys that still exist and are not in the trash."""
        found: dict[str, dict] = {}
        for start in range(0, len(keys), 50):
            res = await self.send("GET", f"{self.lib}/items", params={"itemKey": ",".join(keys[start:start + 50]), "limit": 50, "includeTrashed": 1})
            for item in res.json():
                if not item["data"].get("deleted"):
                    found[item["key"]] = item
        return found

    async def collection(self, key: str) -> dict | None:
        try:
            return (await self.send("GET", f"{self.lib}/collections/{key}")).json()
        except ZoteroError as exc:
            if exc.status == 404:
                return None
            raise

    async def find(self, title: str, doi: str) -> dict | None:
        """An item already in the library that is this paper: the same DOI, or the same title."""
        res = await self.send("GET", f"{self.lib}/items/top", params={"q": title[:120], "qmode": "titleCreatorYear", "limit": 10})
        wanted = normalize_title(title)
        for item in res.json():
            data = item["data"]
            if data.get("deleted") or data.get("itemType") in ("note", "attachment", "annotation"):
                continue
            if (doi and (data.get("DOI") or "").strip().lower() == doi.lower()) or (wanted and normalize_title(data.get("title") or "") == wanted):
                return item
        return None

    async def children(self, key: str) -> list[dict]:
        out: list[dict] = []
        while True:
            res = await self.send("GET", f"{self.lib}/items/{key}/children", params={"limit": 100, "start": len(out)})
            page = res.json()
            out.extend(page)
            if len(page) < 100:
                return out

    async def upload(self, key: str, content: bytes, filename: str, old_md5: str | None) -> str:
        """Put a file on an attachment item, replacing the one it had. Returns the file's md5."""
        md5 = hashlib.md5(content).hexdigest()
        if md5 == old_md5:
            return md5
        condition = {"If-Match": old_md5} if old_md5 else {"If-None-Match": "*"}
        grant = (await self.send("POST", f"{self.lib}/items/{key}/file", headers=condition, ok=(200,),
                                 data={"md5": md5, "filename": filename, "filesize": str(len(content)), "mtime": str(int(time.time() * 1000))})).json()
        if grant.get("exists"):
            return md5
        try:  # the file itself goes to the storage service Zotero names, without Zotero's own headers
            put = await self.http.post(grant["url"], content=grant["prefix"].encode() + content + grant["suffix"].encode(),
                                       headers={"Content-Type": grant["contentType"]})
        except httpx.HTTPError as exc:
            raise ZoteroError("The PDF could not be uploaded to Zotero's storage. Try again.") from exc
        if put.status_code not in (200, 201, 204):
            raise ZoteroError(f"Zotero's storage refused the PDF ({put.status_code}).", put.status_code)
        await self.send("POST", f"{self.lib}/items/{key}/file", headers=condition, data={"upload": grant["uploadKey"]}, ok=(204,))
        return md5


def _explain(res: httpx.Response) -> str:
    text = " ".join(res.text.split())[:200]
    if res.status_code == 403:
        return (f"Zotero refused this (403). The key needs access to your personal library with write access, and file access "
                f"to send PDFs. Edit it at {KEY_PAGE}." + (f" Zotero said: {text}" if text else ""))
    if res.status_code == 413:
        return "Your Zotero storage is full, so the PDF was not uploaded."
    if res.status_code == 412:
        return "The item was changed in Zotero at the same moment. Sync again."
    return f"Zotero answered {res.status_code}" + (f": {text}" if text else ".")


# ───────────────────────────── A paper as a Zotero item ─────────────────────────────


def _creators(authors: list[str]) -> list[dict]:
    out = []
    for name in authors[:60]:
        parts = name.strip().rsplit(" ", 1)
        out.append({"creatorType": "author", "firstName": parts[0], "lastName": parts[1]} if len(parts) == 2
                   else {"creatorType": "author", "name": name.strip()})
    return out


def item_for(paper: dict, minimal: bool = False) -> dict:
    """A paper as Zotero wants a new item. `minimal` leaves out everything Zotero might refuse."""
    venue = (paper.get("venue") or "").strip()
    arxiv = (paper.get("arxiv_id") or "").strip()
    doi = (paper.get("doi") or "").strip()
    url = paper.get("url") or (f"https://arxiv.org/abs/{arxiv}" if arxiv else f"https://doi.org/{doi}" if doi else "")
    item: dict[str, Any] = {"title": paper.get("title") or "Untitled", "creators": _creators(paper.get("authors") or []),
                            "abstractNote": paper.get("abstract") or "", "date": paper.get("pub_date") or str(paper.get("year") or ""), "url": url}
    if minimal:
        return {"itemType": "journalArticle", **item, "extra": "\n".join(x for x in (f"DOI: {doi}" if doi else "", f"arXiv: {arxiv}" if arxiv else "") if x)}
    if arxiv and (not venue or "arxiv" in venue.lower()):
        return {"itemType": "preprint", **item, "repository": "arXiv", "archiveID": f"arXiv:{arxiv}", "DOI": doi}
    extra = f"arXiv: {arxiv}" if arxiv else ""
    if _CONFERENCE.search(venue):
        return {"itemType": "conferencePaper", **item, "proceedingsTitle": venue, "DOI": doi, "extra": extra}
    return {"itemType": "journalArticle", **item, "publicationTitle": venue, "DOI": doi, "extra": extra}


def _tags_for(paper: dict) -> set[str]:
    return {OUR_TAG, STAGE_TAGS.get(paper.get("stage") or "", STAGE_TAGS["context"]), STATUS_TAGS.get(paper.get("read_status") or "todo", "To read")}


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<em>\1</em>", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', text)


def note_html(markdown: str, heading: str) -> str:
    """Notes are written in Markdown here and kept as HTML in Zotero. Enough of Markdown for notes:
    headings, lists, quotations, bold, italic, code and links. Mathematics is left as typed."""
    out = [f"<h1>{html.escape(heading)}</h1>"]
    kind = ""  # the list or quotation being built
    buffer: list[str] = []

    def close() -> None:
        nonlocal kind, buffer
        if kind in ("ul", "ol"):
            out.append(f"<{kind}>" + "".join(f"<li>{line}</li>" for line in buffer) + f"</{kind}>")
        elif kind == "quote":
            out.append("<blockquote><p>" + "<br>".join(buffer) + "</p></blockquote>")
        elif kind == "p":
            out.append("<p>" + "<br>".join(buffer) + "</p>")
        kind, buffer = "", []

    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            close()
        elif (m := re.match(r"(#{1,6})\s+(.*)", line)):
            close()
            level = min(6, len(m.group(1)) + 1)  # the note's own title is the only h1
            out.append(f"<h{level}>{_inline(m.group(2))}</h{level}>")
        elif re.fullmatch(r"\s*([-*_])\1{2,}\s*", line):
            close()
            out.append("<hr>")
        else:
            want, body = "p", line.strip()
            if (m := re.match(r"\s*[-*+]\s+(.*)", line)):
                want, body = "ul", m.group(1)
            elif (m := re.match(r"\s*\d+[.)]\s+(.*)", line)):
                want, body = "ol", m.group(1)
            elif (m := re.match(r"\s*>\s?(.*)", line)):
                want, body = "quote", m.group(1)
            if want != kind:
                close()
                kind = want
            buffer.append(_inline(body))
    close()
    return "\n".join(out) + "\n<p><em>Written in ResearchOS. Edit it there: a change made here is replaced at the next sync.</em></p>"


# ───────────────────────────── Zotero's annotations as marks here ─────────────────────────────


def marks_from(annotations: list[dict], pages: list[tuple[float, float]], own: list[dict]) -> list[dict]:
    """Zotero's annotations on a PDF as marks for the reading room. Zotero measures from the bottom
    left of the page in points; marks here are fractions of the page from the top left. A mark that
    is one of ours come back (the reader imported the PDF's annotations in Zotero) is left out."""

    def twin(kind: str, page: int, x: float, y: float) -> bool:
        for m in own:
            if m["kind"] != kind or m["page"] != page:
                continue
            d = m["data"]
            mx, my = (d["rects"][0][0], d["rects"][0][1]) if kind == "highlight" and d.get("rects") else \
                     (d["pts"][0], d["pts"][1]) if kind == "ink" and d.get("pts") else (d.get("x", -1), d.get("y", -1))
            if abs(mx - x) < 0.006 and abs(my - y) < 0.006:
                return True
        return False

    marks: list[dict] = []
    for item in annotations:
        data = item.get("data") or {}
        if data.get("itemType") != "annotation" or data.get("deleted"):
            continue
        position = data.get("annotationPosition") or {}
        if isinstance(position, str):
            try:
                position = json.loads(position)
            except ValueError:
                continue
        index = int(position.get("pageIndex") or 0)
        if not 0 <= index < len(pages):
            continue
        w, h = pages[index]
        page, key = index + 1, item["key"]
        color = data.get("annotationColor") or "#FFD400"
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = "#FFD400"
        comment = (data.get("annotationComment") or "").strip()
        base = {"page": page, "source": "zotero", "step": 0, "label": data.get("annotationType") or "", "color": color, "note": comment, "quote": ""}

        def box(r: list[float]) -> list[float]:
            x1, y1, x2, y2 = (float(v) for v in r[:4])
            return [round(min(x1, x2) / w, 4), round(1 - max(y1, y2) / h, 4), round(abs(x2 - x1) / w, 4), round(abs(y2 - y1) / h, 4)]

        kind = data.get("annotationType")
        rects = [box(r) for r in position.get("rects") or [] if len(r) >= 4]
        if kind in ("highlight", "underline") and rects:
            if twin("highlight", page, rects[0][0], rects[0][1]):
                continue
            if kind == "underline":  # drawn as a line under the words
                rects = [[r[0], round(r[1] + r[3] * 0.9, 4), r[2], round(max(0.0012, r[3] * 0.12), 4)] for r in rects]
            marks.append({**base, "id": f"z{key}", "kind": "highlight", "data": {"rects": rects}, "quote": (data.get("annotationText") or "").strip()})
        elif kind in ("note", "text") and rects:
            x, y = rects[0][0], rects[0][1]
            if not twin("note", page, x, y):
                marks.append({**base, "id": f"z{key}", "kind": "note", "data": {"x": x, "y": y}})
        elif kind == "image" and rects:  # an area the reader boxed: shown as its outline
            x, y, bw, bh = rects[0]
            marks.append({**base, "id": f"z{key}", "kind": "ink", "data": {"pts": [x, y, x + bw, y, x + bw, y + bh, x, y + bh, x, y], "w": 0.0018, "tool": "pen"}})
        elif kind == "ink":
            width = max(0.0006, min(0.05, float(position.get("width") or 2) / w))
            for n, path in enumerate(position.get("paths") or []):
                pts = [round(float(v) / w, 4) if i % 2 == 0 else round(1 - float(v) / h, 4) for i, v in enumerate(path[: len(path) // 2 * 2])]
                if len(pts) >= 2 and not twin("ink", page, pts[0], pts[1]):
                    marks.append({**base, "id": f"z{key}_{n}", "kind": "ink", "data": {"pts": pts, "w": round(width, 5), "tool": "pen"}})
    return marks


async def pull_paper(db: Database, z: Zotero, paper_id: str) -> int | None:
    """Bring the annotations made in Zotero on a paper's PDF into the reading room, in place of the
    ones brought before. None when the paper's PDF is not in Zotero (nothing to bring)."""
    link = db.zotero_link(z.user_id, "attachment", paper_id)
    text = await asyncio.to_thread(reader.paper_text, paper_id) if link else None
    if not link or text is None:
        return None
    try:
        children = await z.children(link["key"])
    except ZoteroError as exc:
        if exc.status == 404:  # the PDF was removed from Zotero: its annotations went with it
            db.replace_annotations(paper_id, "zotero", [])
            return 0
        raise
    own = [m for m in db.annotations(paper_id) if m["source"] != "zotero"]
    marks = marks_from(children, [(p.width, p.height) for p in text.pages], own)
    db.replace_annotations(paper_id, "zotero", marks)
    return len(marks)


# ───────────────────────────── Sending a study ─────────────────────────────


def _signature(db: Database, paper_id: str) -> str:
    """Changes when the copy of the PDF that Zotero should have changes: the file or a mark on it."""
    path = reader.pdf_file(paper_id)
    marks = [(m["id"], m["updated_at"], m["color"], m["note"]) for m in db.annotations(paper_id) if m["source"] != "zotero"]
    stat = path.stat() if path else None
    return hashlib.sha1(json.dumps([stat.st_size if stat else 0, int(stat.st_mtime) if stat else 0, marks]).encode()).hexdigest()


def estimate(db: Database, library: str, study_id: str) -> dict:
    """How many PDFs a sync would send and how large they are, so the reader can check their storage."""
    count = total = 0
    for p in db.study_papers(study_id):
        path = reader.pdf_file(p["id"])
        link = db.zotero_link(library, "attachment", p["id"]) if library else None
        if path and not (link and link["data"].get("md5")):
            count += 1
            total += path.stat().st_size
    return {"pdf_count": count, "pdf_bytes": total}


async def sync_study(db: Database, wid: str, study_id: str, z: Zotero, with_pdfs: bool,
                     progress: Callable[[str, int, int], None] = lambda stage, done, total: None) -> dict:
    """Bring a study and the reader's Zotero library into step. Returns what was done."""
    study = db.get_study(wid, study_id)
    if not study:
        raise ZoteroError("That study no longer exists.")
    lib = z.user_id
    papers = db.study_papers(study_id)
    report: dict[str, Any] = {"created": 0, "matched": 0, "updated": 0, "notes": 0, "pdfs": 0, "pdfs_unchanged": 0, "annotations": 0,
                              "storage_full": False, "problems": []}

    # 1. The collection.
    progress("Collection", 0, 1)
    title = (study["title"] or "ResearchOS study")[:250]
    link = db.zotero_link(lib, "collection", study_id)
    existing = await z.collection(link["key"]) if link else None
    if existing and not existing["data"].get("deleted"):
        collection = existing["key"]
        if existing["data"].get("name") != title:
            await z.write("collections", [{"key": collection, "version": existing["version"], "name": title}])
    else:
        written, refused = await z.write("collections", [{"name": title, "parentCollection": False}])
        if 0 not in written:
            raise ZoteroError(f"Zotero would not create the collection: {refused.get(0, 'no reason given')}")
        collection = written[0]["key"]
    previous = (link or {}).get("data") or {}
    db.set_zotero_link(lib, "collection", study_id, collection, data=previous)

    # 2. The papers: the ones Zotero already has under a link, the ones it has under another name, the new ones.
    progress("Papers", 0, len(papers))
    links = {p["id"]: db.zotero_link(lib, "item", p["id"]) for p in papers}
    current = await z.items([l["key"] for l in links.values() if l])
    fresh: list[dict] = []
    for n, p in enumerate(papers):
        l = links[p["id"]]
        if l and l["key"] in current:
            continue
        found = await z.find(p["title"] or "", p.get("doi") or "")
        if found:
            current[found["key"]] = found
            links[p["id"]] = {"key": found["key"], "version": found["version"], "data": {"matched": True}}
            db.set_zotero_link(lib, "item", p["id"], found["key"], found["version"], {"matched": True})
            report["matched"] += 1
        else:
            links[p["id"]] = None
            fresh.append(p)
        progress("Papers", n + 1, len(papers))
    if fresh:
        payload = [{**item_for(p), "tags": [{"tag": t} for t in sorted(_tags_for(p))], "collections": [collection]} for p in fresh]
        written, refused = await z.write("items", payload)
        again = sorted(refused)
        if again:  # a field Zotero does not take for that kind of item: send the plain form
            plain = [{**item_for(fresh[i], minimal=True), "tags": payload[i]["tags"], "collections": [collection]} for i in again]
            second, still = await z.write("items", plain)
            for j, i in enumerate(again):
                if j in second:
                    written[i] = second[j]
                else:
                    report["problems"].append(f"“{(fresh[i]['title'] or '')[:70]}” was not added: {still.get(j, refused[i])}")
        for i, got in written.items():
            links[fresh[i]["id"]] = {"key": got["key"], "version": got["version"], "data": {}}
            db.set_zotero_link(lib, "item", fresh[i]["id"], got["key"], got["version"])
            report["created"] += 1

    # Items Zotero already had: only the tags this app manages and the collection are kept current.
    changes, owners = [], []
    for p in papers:
        l = links[p["id"]]
        item = current.get(l["key"]) if l else None
        if not item:
            continue
        data = item["data"]
        have = {t["tag"] for t in data.get("tags") or []}
        want = (have - MANAGED_TAGS) | _tags_for(p)
        places = list(data.get("collections") or [])
        if want != have or collection not in places:
            kept = [t for t in data.get("tags") or [] if t["tag"] not in MANAGED_TAGS]
            changes.append({"key": item["key"], "version": item["version"],
                            "tags": kept + [{"tag": t} for t in sorted(_tags_for(p))],
                            "collections": places if collection in places else [*places, collection]})
            owners.append(p)
    if changes:
        written, refused = await z.write("items", changes)
        report["updated"] += len(written)
        for i, why in refused.items():
            report["problems"].append(f"“{(owners[i]['title'] or '')[:70]}” was not updated: {why}")

    # 3. Notes: the reader's notes on each paper, and the study's synthesis.
    progress("Notes", 0, 1)
    wanted: list[tuple[str, str, dict]] = []  # (kind, local id, note item without key)
    for p in papers:
        l = links[p["id"]]
        text = (p.get("study_note") or "").strip()
        if l and text:
            wanted.append(("note", p["id"], {"itemType": "note", "parentItem": l["key"], "note": note_html(text, "ResearchOS notes"),
                                             "tags": [{"tag": OUR_TAG}]}))
    synthesis = (study.get("overview_note") or "").strip()
    if synthesis:
        wanted.append(("synthesis", study_id, {"itemType": "note", "collections": [collection], "tags": [{"tag": OUR_TAG}],
                                               "note": note_html(synthesis, f"Synthesis: {title}")}))
    note_links = {(kind, local): db.zotero_link(lib, kind, local) for kind, local, _ in wanted}
    live = await z.items([l["key"] for l in note_links.values() if l])
    batch, targets = [], []
    for kind, local, note in wanted:
        digest = hashlib.sha1(note["note"].encode()).hexdigest()
        l = note_links[(kind, local)]
        there = live.get(l["key"]) if l else None
        if there and l["data"].get("hash") == digest:
            continue
        batch.append({"key": there["key"], "version": there["version"], "note": note["note"]} if there else note)
        targets.append((kind, local, digest))
    if batch:
        written, refused = await z.write("items", batch)
        for i, got in written.items():
            kind, local, digest = targets[i]
            db.set_zotero_link(lib, kind, local, got["key"], got["version"], {"hash": digest})
            report["notes"] += 1
        for i, why in refused.items():
            report["problems"].append(f"A note was not saved: {why}")

    # 4. PDFs, with the marks made here written into them.
    with_file = [p for p in papers if links[p["id"]] and reader.pdf_file(p["id"])] if with_pdfs else []
    att_links = {p["id"]: db.zotero_link(lib, "attachment", p["id"]) for p in with_file}
    att_live = await z.items([l["key"] for l in att_links.values() if l]) if with_file else {}
    for n, p in enumerate(with_file):
        progress("PDFs", n, len(with_file))
        if report["storage_full"]:
            break
        l = att_links[p["id"]]
        there = att_live.get(l["key"]) if l else None
        signature = _signature(db, p["id"])
        if there and there["data"].get("md5") and l["data"].get("signature") == signature:
            report["pdfs_unchanged"] += 1
            continue
        try:
            if not there:
                name = re.sub(r"[^A-Za-z0-9]+", "-", p["title"] or "paper").strip("-")[:80] or "paper"
                written, refused = await z.write("items", [{"itemType": "attachment", "linkMode": "imported_file", "parentItem": links[p["id"]]["key"],
                                                            "title": PDF_TITLE, "contentType": "application/pdf", "filename": f"{name}.pdf",
                                                            "tags": [{"tag": OUR_TAG}]}])
                if 0 not in written:
                    report["problems"].append(f"The PDF of “{(p['title'] or '')[:70]}” was not attached: {refused.get(0, 'refused')}")
                    continue
                key, old_md5, filename = written[0]["key"], None, f"{name}.pdf"
            else:
                key, old_md5, filename = there["key"], there["data"].get("md5"), there["data"].get("filename") or "paper.pdf"
            db.set_zotero_link(lib, "attachment", p["id"], key, data={"md5": old_md5})
            content = await asyncio.to_thread(reader.annotated_pdf, db, p["id"], ("user", "guide"))
            if content is None:
                continue
            md5 = await z.upload(key, content, filename, old_md5)
            db.set_zotero_link(lib, "attachment", p["id"], key, data={"md5": md5, "signature": signature})
            report["pdfs"] += 1
        except ZoteroError as exc:
            if exc.status == 413:
                report["storage_full"] = True
                report["problems"].append("Your Zotero storage is full. The remaining PDFs were not uploaded; everything else was synced.")
            else:
                report["problems"].append(f"The PDF of “{(p['title'] or '')[:70]}” was not uploaded: {exc}")

    # 5. Back: what was annotated in Zotero.
    held = [p for p in papers if db.zotero_link(lib, "attachment", p["id"])]
    for n, p in enumerate(held):
        progress("Annotations from Zotero", n, len(held))
        try:
            report["annotations"] += await pull_paper(db, z, p["id"]) or 0
        except ZoteroError as exc:
            report["problems"].append(f"Annotations of “{(p['title'] or '')[:70]}” could not be read: {exc}")

    report.update({"collection": collection, "synced_at": now_iso(), "with_pdfs": with_pdfs, "papers": len(papers)})
    db.set_zotero_link(lib, "collection", study_id, collection, data={"last": report})
    return report


# ───────────────────────────── Running a sync beside everything else ─────────────────────────────

_running: dict[str, asyncio.Task] = {}
_progress: dict[str, dict] = {}
_failed: dict[str, str] = {}


def sync_state(study_id: str) -> dict:
    task = _running.get(study_id)
    return {"running": bool(task and not task.done()), "progress": _progress.get(study_id), "error": _failed.get(study_id)}


def connection() -> dict:
    """What is known about the reader's Zotero account without asking Zotero."""
    settings = config.load_settings()
    return {"has_key": bool(settings.zotero_api_key), "user_id": settings.zotero_user_id, "username": settings.zotero_username}


async def check(http: httpx.AsyncClient | None = None) -> dict:
    """Ask Zotero whose key this is and what it may do, and remember the account."""
    settings = config.load_settings()
    if not settings.zotero_api_key:
        raise ZoteroError(f"Add a Zotero API key first. Make one at {KEY_PAGE}.")
    client = http or make_client()
    try:
        who = await Zotero(settings.zotero_api_key, client).whoami()
    finally:
        if http is None:
            await client.aclose()
    config.update_settings({"zotero_user_id": who["user_id"], "zotero_username": who["username"]})
    return who


def start_sync(db: Database, wid: str, study_id: str, with_pdfs: bool, done: Callable[[], None]) -> bool:
    if sync_state(study_id)["running"]:
        return False
    _failed.pop(study_id, None)
    _progress[study_id] = {"stage": "Connecting", "done": 0, "total": 1}

    async def work() -> None:
        client = make_client()
        try:
            settings = config.load_settings()
            z = Zotero(settings.zotero_api_key, client)
            who = await z.whoami()
            if not (who["library"] and who["write"]):
                raise ZoteroError(f"This key cannot write to your Zotero library. Allow library and write access at {KEY_PAGE}.")
            if with_pdfs and not who["files"]:
                raise ZoteroError(f"This key cannot upload files. Allow file access at {KEY_PAGE}, or sync without PDFs.")
            config.update_settings({"zotero_user_id": who["user_id"], "zotero_username": who["username"]})
            await sync_study(db, wid, study_id, z, with_pdfs,
                             lambda stage, n, total: _progress.__setitem__(study_id, {"stage": stage, "done": n, "total": total}))
        except asyncio.CancelledError:
            raise
        except ZoteroError as exc:
            _failed[study_id] = str(exc)
        except Exception as exc:  # reported to the reader rather than lost in a background task
            _failed[study_id] = f"{type(exc).__name__}: {exc}"
        finally:
            await client.aclose()
            _running.pop(study_id, None)
            _progress.pop(study_id, None)
            done()

    _running[study_id] = asyncio.get_running_loop().create_task(work())
    return True
