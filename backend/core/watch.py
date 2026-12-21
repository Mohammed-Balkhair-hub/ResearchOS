"""Watching a study's gap.

Once a reader has picked a gap, the question changes from "what is open in this field?" to "has
anything happened to *my* gap?". A frontier scan answers the first in about ten minutes; this
answers the second in about one:

  1. search the gap's own queries for papers published since the last check, minus a margin
     (the indexes list a paper days or weeks after its date);
  2. drop what the study has already judged or already has on its reading plan;
  3. ask one question of each remaining paper: does it solve the gap, narrow it, or is it
     something the reader has to read anyway?

Nothing here changes the gap. What the check finds goes to the study's "What's new" list as a
proposal; the reader adds it to the plan, dismisses it, or confirms that the gap has narrowed or
closed. The same list receives what the workspace-wide update and a re-check of the scan turn up
for this gap, so there is one place to look.

State lives in the study's `data["watch"]`:
  enabled        check once a day while the app is open
  last_checked   the last check that reached a paper index; last_attempt: the last try
  last_result    what that try did (papers screened, how many matter, what went wrong)
  status         open | narrowed | addressed, set only by the reader; status_reason says why
  items          the findings, newest first, each new | added | accepted | dismissed
  seen           ids of the papers already judged, so no paper is paid for twice
"""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta, timezone

from . import config, frontier, query_builder
from .db import Database, new_id, now_iso
from .discovery import SourceUnavailable
from .llm_client import BudgetExceeded, LLMError
from .runtime import RunContext
from .schemas import LLMWatch, PaperRecord
from .synthesis_agents import _listing

CHECK_EVERY_H = 20  # "daily", with slack so opening the app a little earlier each morning still counts
RETRY_AFTER_H = 1  # after a check that could not reach any index
OVERLAP_DAYS = 30
MAX_JUDGED = 24  # per check; what is left over is read by the next one
MAX_ITEMS = 80
MAX_SEEN = 800
RELATIONS = ("solves", "narrows", "relevant")
_TROUBLE_TEXT = {
    "openalex_budget": "OpenAlex's free daily allowance was used up",
    "openalex_down": "OpenAlex did not answer",
    "arxiv_down": "arXiv did not answer",
    "model": "the model could not read the new papers",
}


# ───────────────────────────── State ─────────────────────────────


def state(study: dict) -> dict:
    w = dict((study.get("data") or {}).get("watch") or {})
    w.setdefault("enabled", False)
    w.setdefault("status", "open")
    w.setdefault("items", [])
    w.setdefault("seen", [])
    return w


def _save(db: Database, wid: str, sid: str, change, touch: bool = False) -> dict | None:
    """Apply `change(watch)` to the study as it is stored now. The check runs for a minute and the
    reader may act on the list meanwhile, so nothing read earlier is written back."""
    study = db.get_study(wid, sid)
    if not study:
        return None
    w = state(study)
    change(w)
    w["items"] = w["items"][:MAX_ITEMS]
    w["seen"] = w["seen"][-MAX_SEEN:]
    db.update_study(sid, touch=touch, data={**study["data"], "watch": w})
    return w


def _hours_since(iso: str | None) -> float:
    if not iso:
        return float("inf")
    try:
        then = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600


def is_due(w: dict) -> bool:
    return bool(w.get("enabled")) and _hours_since(w.get("last_checked")) >= CHECK_EVERY_H and _hours_since(w.get("last_attempt")) >= RETRY_AFTER_H


def _suggested(w: dict) -> str | None:
    """What the unreviewed findings would make of the gap, if the reader agrees."""
    fresh = {item["relation"] for item in w["items"] if item["state"] == "new"}
    if "solves" in fresh and w["status"] != "addressed":
        return "addressed"
    if "narrows" in fresh and w["status"] == "open":
        return "narrowed"
    return None


def summary(study: dict) -> dict:
    w = state(study)
    return {
        "enabled": w["enabled"], "last_checked": w.get("last_checked"), "due": is_due(w), "status": w["status"],
        "suggested": _suggested(w), "new_count": sum(item["state"] == "new" for item in w["items"]),
    }


# ───────────────────────────── What the gap rests on ─────────────────────────────


def _same(a: str, b: str) -> bool:
    norm = lambda t: re.sub(r"\s+", " ", t or "").strip().rstrip(".").lower()  # noqa: E731
    return bool(norm(a)) and norm(a) == norm(b)


def gap_point(db: Database, wid: str, study: dict) -> dict:
    """The open point this study was started from, as the latest scan has it and as it was when the
    study began. `ruled_out` is set when a later re-check of the scan found work that already does it."""
    snap = study.get("subproblem") or {}
    live = next((s for s in db.subproblems(wid) if s["id"] == snap.get("id")), None) if snap.get("id") else None
    wordings = [study["gap"]]

    def find(points: list[dict] | None) -> dict | None:
        return next((pt for pt in points or [] if any(_same(pt["point"], w) or _same(pt.get("original") or "", w) for w in wordings)), None)

    then = find(snap.get("open"))
    if then:
        wordings += [then["point"], then.get("original") or ""]
    now = find((live or {}).get("open"))
    return {"point": now or then, "then": then, "sub": live or snap or None, "fresh": bool(now),
            "ruled_out": find((live or {}).get("ruled_out")) if not now else None}


def _evidence_out(found: dict, gap: str) -> dict | None:
    pt = found["point"]
    if not pt:
        return None
    check = pt.get("check")
    return {
        "support": pt.get("support") or ("single" if pt.get("scope") == "specific" else None),
        "basis": pt.get("basis"), "quote": pt.get("quote") or "", "paper": pt.get("paper"),
        "also_in": [ref for ref in pt.get("also_in") or [] if ref.get("title")],
        "near_solved": pt.get("near_solved"),
        "check": {"status": check.get("status"), "screened": check.get("screened") or 0, "thin": bool(check.get("thin")),
                  "note": check.get("note") or ""} if check else None,
        # A re-check of the scan reworded the point after the study was started.
        "narrowed_to": pt["point"] if found["fresh"] and not _same(pt["point"], gap) and _same(pt.get("original") or "", gap) else "",
    }


def _item_out(db: Database, wid: str, item: dict, planned: set[str]) -> dict:
    return {**item, "in_map": bool(item.get("paper_id") and db.workspace_paper(wid, item["paper_id"])),
            "on_plan": item.get("paper_id") in planned}


def watch_out(db: Database, wid: str, study: dict) -> dict:
    w = state(study)
    planned = {p["id"] for p in db.study_papers(study["id"])}
    return {
        **summary(study),
        "last_attempt": w.get("last_attempt"), "last_result": w.get("last_result"),
        "status_reason": w.get("status_reason"),
        "items": [_item_out(db, wid, item, planned) for item in w["items"]],
        "evidence": _evidence_out(gap_point(db, wid, study), study["gap"]),
    }


# ───────────────────────────── Findings ─────────────────────────────


def _item(db: Database, pid: str | None, ref: dict, relation: str, note: str, source: str) -> dict:
    paper = db.get_paper(pid) if pid else None
    rec = Database.to_record(paper) if paper else None
    return {
        "id": new_id("n"), "paper_id": pid, "title": rec.title if rec else ref.get("title", ""),
        "year": rec.year if rec else ref.get("year"), "authors_short": rec.authors_short() if rec else "",
        "venue": (rec.venue if rec else "") or "", "url": (rec.url if rec else "") or ref.get("url", ""),
        "pub_date": (rec.pub_date if rec else "") or "",
        "relation": relation if relation in RELATIONS else "relevant", "note": re.sub(r"\s+", " ", note or "").strip(),
        "source": source, "state": "new", "found_at": now_iso(),
    }


def add_items(db: Database, wid: str, sid: str, found: list[dict]) -> int:
    """Put findings on the study's list. A paper the list already has is kept as it is, unless the
    new finding says more about the gap (relevant → narrows → solves) and the reader has not ruled on it."""
    rank = {"relevant": 0, "narrows": 1, "solves": 2}
    added = 0

    def change(w: dict) -> None:
        nonlocal added
        for new in found:
            old = next((it for it in w["items"] if (new["paper_id"] and it.get("paper_id") == new["paper_id"]) or _same(it["title"], new["title"])), None)
            if old is None:
                w["items"].insert(0, new)
                added += 1
            elif old["state"] in ("new", "added") and rank[new["relation"]] > rank[old["relation"]]:
                old.update(relation=new["relation"], note=new["note"], source=new["source"], found_at=new["found_at"], state="new")
                added += 1
            if new["paper_id"] and new["paper_id"] not in w["seen"]:
                w["seen"].append(new["paper_id"])

    _save(db, wid, sid, change)
    return added


def sync_with_scan(db: Database, wid: str, study: dict) -> int:
    """A re-check of the frontier scan may have found work that already does this study's gap, or
    narrowed it. Bring that to the study instead of leaving it on the scan's page."""
    found = gap_point(db, wid, study)
    items = []
    out = found["ruled_out"]
    if out and out.get("solved_by"):
        by = out["solved_by"]
        paper = db.paper_by_title(by["title"]) if by.get("title") else None
        note = by.get("overlap") or out.get("note") or "The re-check of the frontier scan found that this paper already does it."
        items.append(_item(db, by.get("paper_id") or (paper["id"] if paper else None), by, "solves", note, "scan"))
    pt = found["point"]
    if pt and found["fresh"] and not _same(pt["point"], study["gap"]) and _same(pt.get("original") or "", study["gap"]):
        for by in ((pt.get("check") or {}).get("closest") or [])[:1]:
            paper = db.paper_by_title(by["title"]) if by.get("title") else None
            note = (by.get("overlap") or "").rstrip(".") + ". " if by.get("overlap") else ""
            items.append(_item(db, by.get("paper_id") or (paper["id"] if paper else None), by, "narrows",
                               f"{note}The re-check of the scan narrowed this gap to: {pt['point']}", "scan"))
    return add_items(db, wid, study["id"], items) if items else 0


def sync_all_with_scan(ctx: RunContext) -> int:
    """After a re-check of the scan: carry its verdicts to the studies that were started from those gaps."""
    total = 0
    for study in ctx.db.list_studies(ctx.wid):
        added = sync_with_scan(ctx.db, ctx.wid, study)
        if added:
            total += added
            ctx.emit({"type": "study_updated", "id": study["id"]})
    return total


# ───────────────────────────── The check ─────────────────────────────


def _queries(study: dict, pt: dict | None) -> list[str]:
    sub = study.get("subproblem") or {}
    raw = [*((pt or {}).get("queries") or []), *(study["data"].get("queries") or [])[:3], sub.get("core_query", "")]
    queries = list(dict.fromkeys(re.sub(r"\s+", " ", q).strip() for q in raw if q and q.strip()))
    if not queries:
        queries = [" ".join(query_builder.keywords(study["gap"])[0][:6]) or " ".join(query_builder.tokenize(study["gap"])[:6])]
    return [q for q in queries if q][:4]


def _published_since(rec: PaperRecord, since: str) -> bool:
    if rec.pub_date:
        return rec.pub_date[:10] >= since
    return bool(rec.year) and rec.year >= int(since[:4])


async def _search_new(ctx: RunContext, queries: list[str], since: str) -> tuple[dict[str, PaperRecord], list[str], bool]:
    """Papers published since `since` for these queries. Returns them, what went wrong, and whether
    any index answered at all."""
    src = ctx.sources
    budget_ok = bool(config.load_settings().openalex_api_key) or src.oa_remaining_usd is None or src.oa_remaining_usd > 0.02
    trouble: set[str] = set()
    answered = False
    found: dict[str, PaperRecord] = {}

    def take(results: list, index: str) -> None:
        nonlocal answered
        for res in results:
            if isinstance(res, SourceUnavailable):
                trouble.add("openalex_budget" if "budget" in str(res).lower() else "openalex_down")
            elif isinstance(res, list):
                answered = answered or index == "openalex"
                for rec in res:
                    if _published_since(rec, since):
                        found[ctx.db.upsert_paper(rec)] = rec

    if budget_ok and not getattr(src, "oa_disabled", False):
        take(await asyncio.gather(*(src.oa_search(q, 15, from_date=since) for q in queries[:3]), return_exceptions=True), "openalex")
        if answered and len(found) < 6:  # every word had to match: ask again for any of them
            take(await asyncio.gather(src.oa_search(queries[0], 20, from_date=since, any_term=True), return_exceptions=True), "openalex")
    else:
        trouble.add("openalex_budget")
    # arXiv lists a preprint the day it appears, weeks before the other index has it.
    failures_before = getattr(src, "_arxiv_failures", 0)
    take(await asyncio.gather(*(src.arxiv_search(q, 25, newest_first=True) for q in queries[:2]), return_exceptions=True), "arxiv")
    if getattr(src, "_arxiv_failures", 0) > failures_before or getattr(src, "_arxiv_failures", 0) >= 3:
        trouble.add("arxiv_down")
    else:
        answered = True
    return found, sorted(trouble), answered


def _origin(found: dict) -> str:
    pt = found["point"]
    if not pt:
        return ""
    lines = []
    if pt.get("paper") and pt.get("quote"):
        lines.append(f"It was stated by “{pt['paper']['title']}” ({pt['paper'].get('year') or 'n.d.'}) in these words: “{pt['quote']}”")
    near = pt.get("near_solved")
    if near:
        lines.append(f"The closest thing already solved before this check: {near['point'].rstrip('.')}"
                     + (f" (what differs from the gap: {near['differs'].rstrip('.')})" if near.get("differs") else "") + ".")
    return "\n".join(lines)


async def check(ctx: RunContext, study_id: str) -> dict:
    """One watch of one study. Returns {"ok", "screened", "found", "trouble"}."""
    db, wid = ctx.db, ctx.wid
    study = db.get_study(wid, study_id)
    if not study:
        raise LLMError("Study not found.")
    sync_with_scan(db, wid, study)
    # Recorded before anything can fail, so a check that dies is not started again a minute later.
    _save(db, wid, study_id, lambda state_now: state_now.update(last_attempt=now_iso()))
    study = db.get_study(wid, study_id)
    w = state(study)
    found_point = gap_point(db, wid, study)
    pt = found_point["point"]
    sub = found_point["sub"] or {}
    base = w.get("last_checked") or study["created_at"]
    since = (date.fromisoformat(base[:10]) - timedelta(days=OVERLAP_DAYS)).isoformat()
    queries = _queries(study, pt)

    ctx.progress(f"Searching for new work on “{study['title'][:60]}”", 0.1)
    found, trouble, answered = await _search_new(ctx, queries, since)
    planned = {p["id"] for p in db.study_papers(study_id)}
    skip = set(w["seen"]) | planned | ({pt["source_id"]} if pt and pt.get("source_id") else set())
    fresh = [(pid, rec) for pid, rec in found.items() if pid not in skip and (rec.abstract or rec.tldr)]

    # Closest to the gap first; a paper from another field that shares its words goes last.
    anchors = frontier.field_anchors(ctx)
    lexical = query_builder.lexical_relevance([study["gap"], *queries], [rec for _, rec in fresh])
    ranked = sorted(zip(fresh, lexical), key=lambda pair: pair[1] * (0.55 + 0.45 * frontier._field_hit(pair[0][1], anchors)), reverse=True)
    listed = [item for item, _ in ranked[:MAX_JUDGED]]
    scores = {item[0]: score for item, score in ranked}

    items: list[dict] = []
    note = ""
    if listed and ctx.llm.ready():
        ctx.progress("Reading what is new against the gap", 0.6)
        ws = db.get_workspace(wid) or {}
        origin = _origin(found_point)
        status_line = ""
        if w["status"] != "open" and w.get("status_reason"):
            reason = w["status_reason"]
            status_line = (f"The researcher already considers the gap {w['status']} because of “{(reason.get('paper') or {}).get('title', 'a paper')}”: "
                           f"{reason.get('note', '')}\n")
        try:
            result = await ctx.llm.structured(
                "workhorse", LLMWatch,
                f"A researcher is working on this open problem in the field “{ws.get('query', '')}”"
                + (f", sub-field “{sub['name']}”" if sub.get("name") else "") + f":\n<gap>{study['gap']}</gap>\n"
                + (origin + "\n" if origin else "") + status_line
                + f"\nPapers published since {since} that a search for this problem returned (numbered):\n{_listing(listed, 700)}\n\n"
                "For each paper, decide what it means for the researcher:\n"
                "- 'solves': it does the specific thing the gap says is not done, under the conditions the gap states. After "
                "this paper the gap is no longer open.\n"
                "- 'narrows': it does part of it, or does it only in a restricted regime (one dataset, offline but not "
                "streaming, a special case). Say exactly which part is now done and what is still not.\n"
                "- 'relevant': it closes no part of the gap, but someone working on it has to read it: a new method aimed at "
                "the same goal, a benchmark or evaluation for it, a negative result, a direct competitor.\n"
                "- 'unrelated': it shares words with the gap and nothing else. Most search results are this.\n"
                "Be literal about what each abstract says the paper does. Do not call a paper 'solves' because it works on "
                "the same topic, and do not call it 'relevant' because it is recent. Return an item only for the papers that "
                "are not unrelated, each with one sentence a busy researcher can act on.",
                system="You keep one researcher informed about one open problem. You read new abstracts for them and report only "
                       "what changes their work. False alarms cost them a day; a missed solution costs them months.",
                purpose="study_watch", ctx=ctx.billing, max_tokens=2500,
            )
            note = result.summary.strip()
            taken: set[int] = set()
            for it in result.items:
                if 1 <= it.n <= len(listed) and it.n not in taken and it.relation in RELATIONS:
                    taken.add(it.n)
                    pid, rec = listed[it.n - 1]
                    items.append(_item(db, pid, {"title": rec.title, "year": rec.year, "url": rec.url}, it.relation, it.note, "watch"))
        except BudgetExceeded:
            raise
        except LLMError as exc:
            ctx.log(f"The new papers could not be read against the gap ({exc}); they will be tried again at the next check.", "warn")
            listed = []
            trouble.append("model")
    elif listed:
        for pid, rec in listed:
            if scores.get(pid, 0) >= 0.55:
                items.append(_item(db, pid, {"title": rec.title, "year": rec.year, "url": rec.url}, "relevant",
                                   "Matches the vocabulary of this gap. No model read it: add an API key for a real reading.", "watch"))

    order = {"solves": 0, "narrows": 1, "relevant": 2}
    items.sort(key=lambda it: order[it["relation"]], reverse=True)  # add_items puts each at the front: the strongest ends up first
    added = add_items(db, wid, study_id, items) if items else 0
    judged = [pid for pid, _ in listed]
    result_out = {"at": now_iso(), "ok": answered, "since": since, "screened": len(judged), "left": max(0, len(fresh) - len(judged)) if judged else 0,
                  "found": added, "trouble": trouble, "summary": note}

    def finish(state_now: dict) -> None:
        state_now["last_attempt"] = result_out["at"]
        if answered:
            state_now["last_checked"] = result_out["at"]
        state_now["last_result"] = result_out
        state_now["seen"] += [pid for pid in judged if pid not in state_now["seen"]]

    _save(db, wid, study_id, finish)
    ctx.emit({"type": "study_updated", "id": study_id})
    return result_out


def trouble_text(codes: list[str]) -> str:
    return " and ".join(_TROUBLE_TEXT[c] for c in codes if c in _TROUBLE_TEXT)


async def run(ctx: RunContext, study_id: str | None = None) -> dict:
    """Check one study, or every study whose daily check is due."""
    db, wid = ctx.db, ctx.wid
    if study_id:
        targets = [s for s in [db.get_study(wid, study_id)] if s]
    else:
        targets = [s for s in db.list_studies(wid) if is_due(state(s))]
    stats = {"studies": len(targets), "found": 0, "screened": 0, "failed": 0, "trouble": set()}
    for i, study in enumerate(targets):
        ctx.progress(f"Checking “{study['title'][:60]}”", 0.05 + 0.9 * i / max(1, len(targets)))
        result = await check(ctx, study["id"])
        stats["found"] += result["found"]
        stats["screened"] += result["screened"]
        stats["failed"] += not result["ok"]
        stats["trouble"].update(result["trouble"])
    stats["trouble"] = sorted(stats["trouble"])
    return stats


# ───────────────────────────── The reader's decisions ─────────────────────────────


def set_item(db: Database, wid: str, sid: str, item_id: str, action: str, status: str | None = None) -> dict | None:
    """add: it is on the reading plan now · dismiss · restore · accept: it changes the gap (`status`
    narrowed or addressed, by default what the finding claimed). Returns the item, or None if unknown."""
    hit: dict | None = None

    def change(w: dict) -> None:
        nonlocal hit
        item = next((it for it in w["items"] if it["id"] == item_id), None)
        if item is None:
            return
        hit = item
        if action == "dismiss":
            item["state"] = "dismissed"
        elif action == "restore":
            item["state"] = "new"
        elif action == "add":
            item["state"] = "added"
        elif action == "accept":
            new_status = status if status in ("narrowed", "addressed") else "addressed" if item["relation"] == "solves" else "narrowed"
            item["state"] = "accepted"
            w["status"] = new_status
            w["status_reason"] = {"paper": {"title": item["title"], "year": item.get("year"), "url": item.get("url", ""), "paper_id": item.get("paper_id")},
                                  "note": item.get("note", ""), "at": now_iso(), "item_id": item["id"]}

    _save(db, wid, sid, change, touch=True)
    return hit


def set_watch(db: Database, wid: str, sid: str, enabled: bool | None = None, reopen: bool = False) -> None:
    def change(w: dict) -> None:
        if enabled is not None:
            w["enabled"] = enabled
        if reopen:
            reason = w.pop("status_reason", None) or {}
            w["status"] = "open"
            for item in w["items"]:
                if item["id"] == reason.get("item_id") and item["state"] == "accepted":
                    item["state"] = "added"

    _save(db, wid, sid, change, touch=reopen)


def status_line(study: dict) -> str:
    """For the exports: what the reader has decided about the gap since the study began."""
    w = state(study)
    if w["status"] == "open" or not w.get("status_reason"):
        return ""
    reason = w["status_reason"]
    paper = reason.get("paper") or {}
    label = "narrowed" if w["status"] == "narrowed" else "considered addressed"
    return (f"**Status: {label}** on {reason.get('at', '')[:10]} because of *{paper.get('title', 'a paper')}*"
            f" ({paper.get('year') or 'n.d.'})" + (f": {reason['note']}" if reason.get("note") else "."))
