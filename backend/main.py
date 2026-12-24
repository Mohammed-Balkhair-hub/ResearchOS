"""ResearchOS backend: FastAPI app, REST endpoints, WebSocket progress stream, static frontend.

Run for development:   python backend/main.py            (http://127.0.0.1:8787)
Packaged apps call:    serve(port=<free port>, on_ready=<open the window>)

Security model
  * Default: bound to 127.0.0.1 only. Loopback requests are trusted, but the Host header must
    also be a loopback name (defeats DNS-rebinding from a web page).
  * LAN mode (Settings → iPad access): bound to 0.0.0.0. A non-loopback client must be paired:
    it exchanges a one-time code shown on this computer for its own revocable token (core/pairing.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import config, frontier_view, graph_auditor, merge, pairing, pdf_extractor, pipeline, reader, study, synthesis_agents, watch, zotero  # noqa: E402
from core.db import Database, new_id, now_iso  # noqa: E402
from core.discovery import Sources, SourceUnavailable  # noqa: E402
from core.llm_client import LLMClient, LLMError  # noqa: E402
from core.runtime import RunContext  # noqa: E402
from core.schemas import ChatScope, CustomColumn, JobInfo, PaperRecord, WorkspaceConfig  # noqa: E402

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def frontend_dir() -> Path | None:
    candidates = [
        os.environ.get("RESEARCHOS_FRONTEND_DIR"),
        str(Path(getattr(sys, "_MEIPASS", "")) / "frontend_dist") if getattr(sys, "_MEIPASS", None) else None,
        str(BACKEND_DIR.parent / "frontend" / "dist"),
    ]
    for c in candidates:
        if c and (Path(c) / "index.html").exists():
            return Path(c)
    return None


# ───────────────────────────── Event hub & job manager ─────────────────────────────


class Hub:
    """Fan-out of workspace events to WebSocket subscribers."""

    def __init__(self, on_change: Callable[[str], None] | None = None) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self.on_change = on_change  # called before graph/matrix change events go out

    def subscribe(self, wid: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._subs.setdefault(wid, set()).add(q)
        return q

    def unsubscribe(self, wid: str, q: asyncio.Queue) -> None:
        self._subs.get(wid, set()).discard(q)

    def publish(self, wid: str, event: dict) -> None:
        if self.on_change and event.get("type") in ("graph_updated", "matrix_updated"):
            self.on_change(wid)
        for q in list(self._subs.get(wid, ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stalled client must not block the pipeline


class Jobs:
    """At most one job per workspace, run as an asyncio task on the server loop."""

    def __init__(self, db: Database, llm: LLMClient, hub: Hub) -> None:
        self.db, self.llm, self.hub = db, llm, hub
        self.active: dict[str, tuple[JobInfo, asyncio.Task]] = {}

    def info(self, wid: str) -> JobInfo | None:
        entry = self.active.get(wid)
        return entry[0] if entry else None

    def start(self, wid: str, kind: str, options: dict) -> JobInfo:
        if wid in self.active:
            raise HTTPException(409, "A job is already running in this workspace.")
        run_id = self.db.start_run(wid, kind)
        job = JobInfo(id=run_id, kind=kind, started_at=now_iso(), stage="Starting")  # type: ignore[arg-type]
        task = asyncio.create_task(self._run(wid, job, options))
        self.active[wid] = (job, task)
        self.hub.publish(wid, {"type": "progress", "job": job.model_dump()})
        return job

    def cancel(self, wid: str) -> bool:
        entry = self.active.get(wid)
        if not entry:
            return False
        entry[1].cancel()
        return True

    async def shutdown(self) -> None:
        tasks = [t for _, t in self.active.values()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, wid: str, job: JobInfo, options: dict) -> None:
        db, hub = self.db, self.hub

        def emit(event: dict) -> None:
            hub.publish(wid, event)

        def set_progress(stage: str, fraction: float) -> None:
            job.stage, job.progress = stage, round(fraction, 3)
            emit({"type": "progress", "job": job.model_dump()})
            emit({"type": "cost", "total_usd": db.workspace_cost(wid)})

        sources = Sources(log=lambda message, level: emit(db.add_event(wid, level, job.stage, message)))
        ctx = RunContext(db=db, llm=self.llm, sources=sources, wid=wid, run_id=job.id, kind=job.kind, emit=emit, set_progress=set_progress)
        delta = None
        try:
            result = await pipeline.HANDLERS[job.kind](ctx, options)
            delta = result.model_dump() if result is not None else None
            job.status, job.progress, job.stage = "done", 1.0, "Done"
        except asyncio.CancelledError:
            job.status, job.stage = "cancelled", "Cancelled"
            ctx.log("Job cancelled. Everything completed so far has been kept.", "warn")
        except (pipeline.PipelineError, LLMError, SourceUnavailable) as exc:
            job.status, job.error, job.stage = "error", str(exc), "Failed"
            ctx.log(str(exc), "error")
        except Exception as exc:  # unexpected: keep the server alive and show what happened
            traceback.print_exc()
            job.status, job.error, job.stage = "error", f"{type(exc).__name__}: {exc}", "Failed"
            ctx.log(f"Unexpected error — {type(exc).__name__}: {exc}", "error")
        finally:
            job.finished_at = now_iso()
            try:
                await asyncio.shield(sources.aclose())
            except BaseException:
                pass
            db.finish_run(job.id, job.status, db.run_cost(job.id), job.error)
            self.active.pop(wid, None)
            emit({"type": "cost", "total_usd": db.workspace_cost(wid)})
            emit({"type": "job_done", "job": job.model_dump(), "delta": delta})


# ───────────────────────────── Request bodies ─────────────────────────────


class PairBody(BaseModel):
    code: str = Field(min_length=4, max_length=24)
    device_name: str = Field(default="", max_length=80)


class TestBody(BaseModel):
    tier: str = "lite"


class WorkspaceCreate(BaseModel):
    query: str = Field(min_length=3, max_length=2000)
    name: str | None = None
    description: str = ""
    config: dict = Field(default_factory=dict)


class WorkspaceMerge(BaseModel):
    source_ids: list[str] = Field(min_length=2, max_length=12)
    name: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=3, max_length=2000)
    description: str = ""


class WorkspacePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    config: dict | None = None


class JobBody(BaseModel):
    kind: str
    options: dict = Field(default_factory=dict)


class PaperPatch(BaseModel):
    note: str | None = None
    starred: bool | None = None
    hidden: bool | None = None


class AddPaperBody(BaseModel):
    identifier: str = Field(min_length=3, max_length=600)


class ColumnsBody(BaseModel):
    columns: list[CustomColumn]


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    scope: ChatScope = Field(default_factory=ChatScope)
    study_id: str | None = None


class AnnotationsBody(BaseModel):
    items: list[dict] = Field(min_length=1, max_length=500)


class AnnotationPatch(BaseModel):
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    note: str | None = Field(default=None, max_length=20_000)


class AnnotationIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=2000)


class ZoteroSyncBody(BaseModel):
    with_pdfs: bool = False


class GuideBody(BaseModel):
    study_id: str | None = None


class ReadingPatch(BaseModel):
    status: Literal["todo", "reading", "done"] | None = None
    note: str | None = Field(default=None, max_length=400_000)
    step: int | None = Field(default=None, ge=0, le=3)


class ReaderChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    page: int = Field(default=1, ge=1, le=5000)
    quote: str = Field(default="", max_length=6000)
    study_id: str | None = None


class StudyCreate(BaseModel):
    subproblem_id: str | None = None
    focus: str | None = Field(default=None, max_length=2000)
    title: str | None = Field(default=None, max_length=140)
    # "field" studies the whole workspace; otherwise the level follows from what is given:
    # a sub-problem with a focus is one gap, a sub-problem alone is the whole sub-problem.
    level: Literal["field"] | None = None


class StudyPatch(BaseModel):
    title: str | None = Field(default=None, max_length=140)
    overview_note: str | None = Field(default=None, max_length=400_000)


class WatchPatch(BaseModel):
    enabled: bool | None = None
    reopen: bool = False


class WatchItemAction(BaseModel):
    action: Literal["add", "dismiss", "restore", "accept"]
    status: Literal["narrowed", "addressed"] | None = None


class StudyPaperPatch(BaseModel):
    status: str | None = None
    note: str | None = Field(default=None, max_length=400_000)
    stage: str | None = None
    depth: str | None = None


class MatrixPatch(BaseModel):
    problem: str | None = None
    method: str | None = None
    key_contribution: str | None = None
    datasets: list[str] | None = None
    metrics: list[str] | None = None
    baselines: list[str] | None = None
    results: str | None = None
    limitations: str | None = None
    future_work: str | None = None
    code_url: str | None = None
    custom: dict[str, str] | None = None


# ───────────────────────────── App factory ─────────────────────────────


def create_app(bound_host: str = "127.0.0.1", port: int = config.DEFAULT_PORT) -> FastAPI:
    state: dict[str, Any] = {"restart": False, "server": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pdf_extractor.reset_parse_limiter()
        db = Database()
        hub = Hub(on_change=db.touch_workspace)
        llm = LLMClient(db)
        app.state.db, app.state.hub, app.state.llm = db, hub, llm
        app.state.jobs = Jobs(db, llm, hub)
        # Runs left "running" by a crash or forced quit are not running any more.
        db.execute("UPDATE runs SET status='cancelled', finished_at=? WHERE status='running'", (now_iso(),))
        yield
        await app.state.jobs.shutdown()
        db.close()

    app = FastAPI(title="ResearchOS", version=config.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.restart_requested = False
    lan_active = bound_host == "0.0.0.0"

    def db() -> Database:
        return app.state.db

    def jobs() -> Jobs:
        return app.state.jobs

    def llm() -> LLMClient:
        return app.state.llm

    # ── auth guard ────────────────────────────────────────────────────────

    def _authorised(client_host: str | None, host_header: str | None, token: str) -> tuple[bool, int, str]:
        """(ok, status, reason). Loopback is trusted; everyone else needs LAN mode and a token."""
        if client_host in LOOPBACK:
            header = (host_header or "").strip()
            hostname = header[1:].split("]", 1)[0] if header.startswith("[") else header.split(":", 1)[0]
            if hostname and hostname not in LOOPBACK:
                return False, 403, "Unexpected Host header."
            return True, 200, ""
        settings = config.load_settings()
        if not (lan_active and settings.lan_enabled):
            return False, 403, "Remote access is disabled on this ResearchOS server."
        if not pairing.token_valid(token):
            return False, 401, "Pair this device with the code shown in ResearchOS on the computer (Settings → iPad access)."
        return True, 200, ""

    def _token_from(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return request.query_params.get("token", "")

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable):
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api"):
            return await call_next(request)
        client = request.client.host if request.client else None
        if path in ("/api/health", "/api/auth/pair") and client not in LOOPBACK:
            if not (lan_active and config.load_settings().lan_enabled):
                return JSONResponse({"detail": "Remote access is disabled on this ResearchOS server."}, status_code=403)
            return await call_next(request)
        ok, status, reason = _authorised(client, request.headers.get("host"), _token_from(request))
        if not ok:
            return JSONResponse({"detail": reason}, status_code=status)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        # In LAN mode the iPad wrapper (capacitor://localhost) and other devices call cross-origin;
        # access is controlled by the bearer token, not by origin, and no cookies are used.
        allow_origins=["*"] if lan_active else ["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=False,
    )

    # ── serialisers ───────────────────────────────────────────────────────

    def ws_or_404(wid: str) -> dict:
        ws = db().get_workspace(wid)
        if not ws:
            raise HTTPException(404, "Workspace not found.")
        return ws

    def summary_out(row: dict) -> dict:
        job = jobs().info(row["id"])
        return {
            "id": row["id"], "name": row["name"], "query": row["query"], "created_at": row["created_at"],
            "updated_at": row["updated_at"], "last_run_at": row["last_run_at"], "paper_count": row["paper_count"],
            "new_count": row["new_count"], "total_cost_usd": round(row["total_cost_usd"] or 0.0, 5),
            "active_job": job.model_dump() if job else None,
        }

    def workspace_out(wid: str) -> dict:
        ws = ws_or_404(wid)
        row = next((r for r in db().list_workspaces() if r["id"] == wid), None) or {**ws, "paper_count": 0, "new_count": 0, "total_cost_usd": 0}
        return {
            **summary_out(row),
            "description": ws["description"] or "",
            "config": WorkspaceConfig.model_validate(ws["config"] or {}).model_dump(),
            "queries": ws["queries"],
            "stats": db().workspace_stats(wid),
            "delta": ws["delta"],
            # Studies whose daily check is due: the app starts one 'study_watch' job for them.
            "studies_due": sum(watch.is_due(watch.state(s)) for s in db().list_studies(wid)),
        }

    def node_out(p: dict, stance: dict[str, dict[str, int]], rows: set[str]) -> dict:
        rec = Database.to_record(p)
        return {
            "id": p["id"], "title": p["title"], "authors_short": rec.authors_short(), "year": p["year"], "venue": p["venue"] or "",
            "citation_count": p["citation_count"] or 0, "velocity": rec.velocity(),
            "relevance": p["relevance"], "pagerank": round(p["pagerank"] or 0.0, 4), "cluster": p["cluster"],
            "role": p["role"] if p["role"] in ("seed", "neighbor", "manual") else "neighbor",
            "is_new": bool(p["is_new"]), "starred": bool(p["starred"]), "has_fulltext": p["pdf_status"] == "parsed",
            "has_matrix": p["id"] in rows, "is_retracted": bool(p["is_retracted"]),
            "stance": {"supporting": 0, "contrasting": 0, "extending": 0, "mentioning": 0, **stance.get(p["id"], {})},
        }

    def clusters_out(wid: str, visible: set[str]) -> list[dict]:
        out = []
        for c in db().clusters(wid):
            members = [m for m in c["members"] if m in visible]
            if members:
                out.append({"id": c["cluster_id"], "label": c["label"] or f"Cluster {c['cluster_id'] + 1}", "summary": c["summary"] or "",
                            "size": len(members), "color_index": c["color_index"], "top_paper_ids": members[:5]})
        return out

    def stance_counts(edges: list[dict]) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = {}
        for e in edges:
            if e["stance"]:
                bucket = counts.setdefault(e["dst"], {})
                bucket[e["stance"]] = bucket.get(e["stance"], 0) + 1
        return counts

    def matrix_row_out(p: dict, row: dict) -> dict:
        return {
            "paper_id": p["id"], "title": p["title"], "authors_short": Database.to_record(p).authors_short(), "year": p["year"],
            "cluster": p["cluster"], "source": row.get("source") if row.get("source") in ("fulltext", "abstract", "manual") else "abstract",
            "edited": bool(row.get("edited")),
            **{k: row.get(k) or "" for k in ("problem", "method", "key_contribution", "results", "limitations", "future_work", "code_url")},
            **{k: row.get(k) or [] for k in ("datasets", "metrics", "baselines")},
            "custom": row.get("custom") or {}, "model": row.get("model") or "", "extracted_at": row.get("extracted_at") or "",
        }

    def paper_out(wid: str, pid: str) -> dict:
        p = db().workspace_paper(wid, pid)
        if not p:
            raise HTTPException(404, "Paper not found in this workspace.")
        papers = {x["id"]: x for x in db().workspace_papers(wid)}
        edges = [e for e in db().edges(wid) if e["src"] in papers and e["dst"] in papers]
        rows = db().matrix_rows(wid)
        cited_by, cites, neighbors = [], [], []
        for e in edges:
            if pid not in (e["src"], e["dst"]):
                continue
            other = papers[e["src"] if e["dst"] == pid else e["dst"]]
            direction = "cited_by" if e["dst"] == pid else "cites"
            if e["stance"]:
                audit = {
                    "citing_id": e["src"], "cited_id": e["dst"], "citing_title": papers[e["src"]]["title"],
                    "cited_title": papers[e["dst"]]["title"], "stance": e["stance"], "confidence": e["confidence"] or 0.0,
                    "evidence": e["evidence"] or "", "rationale": e["rationale"] or "",
                    "source": e["context_source"] if e["context_source"] in ("semantic_scholar", "fulltext", "abstract") else "fulltext",
                }
                (cited_by if direction == "cited_by" else cites).append(audit)
            else:
                neighbors.append({"id": other["id"], "title": other["title"], "year": other["year"], "direction": direction})
        row = rows.get(pid)
        status = p["pdf_status"] if p["pdf_status"] in ("none", "parsed", "failed", "unavailable") else "none"
        return {
            **node_out(p, stance_counts(edges), set(rows)),
            "authors": p["authors"], "abstract": p["abstract"] or "", "tldr": p["tldr"] or "", "doi": p["doi"] or "",
            "arxiv_id": p["arxiv_id"] or "", "url": p["url"] or "", "pdf_url": p["pdf_url"] or "", "fields": p["fields"],
            "note": p["note"] or "", "pdf_status": status, "matrix": matrix_row_out(p, row) if row else None,
            "cited_by": sorted(cited_by, key=lambda a: a["confidence"], reverse=True),
            "cites": sorted(cites, key=lambda a: a["confidence"], reverse=True),
            "neighbors": sorted(neighbors, key=lambda n: n["year"] or 0, reverse=True)[:80],
        }

    def adhoc_context(wid: str, sources: Sources) -> RunContext:
        hub: Hub = app.state.hub
        return RunContext(db=db(), llm=llm(), sources=sources, wid=wid, run_id=new_id("r"), kind="build",
                          emit=lambda event: hub.publish(wid, event), set_progress=lambda stage, fraction: None)

    async def settings_out() -> dict:
        settings = config.load_settings()
        presets = {}
        for name, preset in config.PRESETS.items():
            live = await llm().list_models(name) if settings.api_keys.get(name) or name == "openrouter" else []
            suggestions = list(dict.fromkeys([*preset["models"].values(), *preset["suggestions"], *live]))
            presets[name] = {"label": preset["label"], "models": preset["models"], "key_url": preset["key_url"],
                             "suggestions": suggestions[:400], "sdk_available": llm().sdk_available(name)}
        return {
            "settings": config.public_settings(settings),
            "meta": {
                "presets": presets, "marker_available": pdf_extractor.marker_available(), "data_dir": str(config.data_dir()),
                "version": config.VERSION, "host": bound_host, "port": port,
                "lan_urls": [f"http://{ip}:{port}" for ip in config.lan_addresses()],
                "lan_active": lan_active, "llm_ready": llm().ready(), "restart_required": settings.lan_enabled != lan_active,
                # A key has been checked and the account it belongs to is known.
                "zotero_connected": bool(settings.zotero_api_key and settings.zotero_user_id),
            },
        }

    # ── system ────────────────────────────────────────────────────────────

    @app.get("/api/health")
    async def health(request: Request) -> dict:
        client = request.client.host if request.client else None
        remote = client not in LOOPBACK
        authed = not remote or pairing.token_valid(_token_from(request))
        return {"ok": True, "version": config.VERSION, "auth_required": remote, "authed": authed}

    @app.post("/api/auth/pair")
    async def auth_pair(body: PairBody, request: Request) -> dict:
        client = (request.client.host if request.client else "") or "unknown"
        try:
            return {"token": pairing.pair(body.code, body.device_name, client)}
        except pairing.PairingError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    def _local_only(request: Request) -> None:
        """Pairing is managed from the computer itself; a paired tablet must not mint or revoke access."""
        if (request.client.host if request.client else None) not in LOOPBACK:
            raise HTTPException(403, "Devices are managed on the computer running ResearchOS.")

    def _pairing_info(refresh: bool = False) -> dict:
        urls = [f"http://{ip}:{port}" for ip in config.lan_addresses()] if lan_active else []
        return pairing.info(urls, refresh)

    @app.get("/api/pairing")
    async def get_pairing(request: Request) -> dict:
        _local_only(request)
        return _pairing_info()

    @app.post("/api/pairing/refresh")
    async def refresh_pairing(request: Request) -> dict:
        _local_only(request)
        return _pairing_info(refresh=True)

    @app.delete("/api/pairing/devices/{device_id}")
    async def revoke_device(device_id: str, request: Request) -> dict:
        _local_only(request)
        if not pairing.revoke(device_id):
            raise HTTPException(404, "Device not found.")
        return _pairing_info()

    @app.post("/api/system/restart")
    async def restart() -> dict:
        server = state.get("server")
        if server is None:
            raise HTTPException(400, "Restart is only available when ResearchOS was started with its own launcher.")
        app.state.restart_requested = True

        async def later() -> None:
            await asyncio.sleep(0.4)  # let this response reach the client first
            server.should_exit = True

        asyncio.create_task(later())
        return {"ok": True}

    # ── settings ──────────────────────────────────────────────────────────

    @app.get("/api/settings")
    async def get_settings() -> dict:
        return await settings_out()

    @app.put("/api/settings")
    async def put_settings(partial: dict) -> dict:
        try:
            config.update_settings(partial)
        except ValueError as exc:
            raise HTTPException(422, f"Invalid settings: {exc}") from exc
        return await settings_out()

    @app.post("/api/settings/test")
    async def test_llm(body: TestBody) -> dict:
        tier = body.tier if body.tier in config.TIERS else "lite"
        try:
            return await llm().test(tier)
        except LLMError as exc:
            return {"ok": False, "model": llm().model_for(tier), "latency_ms": 0, "message": str(exc)}

    # ── workspaces ────────────────────────────────────────────────────────

    @app.get("/api/workspaces")
    async def list_workspaces() -> list[dict]:
        return [summary_out(r) for r in db().list_workspaces()]

    @app.post("/api/workspaces")
    async def create_workspace(body: WorkspaceCreate) -> dict:
        query = re.sub(r"\s+", " ", body.query).strip()
        cfg = WorkspaceConfig.model_validate(body.config or {})
        name = (body.name or "").strip() or (query if len(query) <= 60 else query[:57].rsplit(" ", 1)[0] + "…")
        wid = db().create_workspace(name, query, body.description.strip(), cfg.model_dump())
        return workspace_out(wid)

    # Merging makes a new workspace and leaves its sources as they are. Declared before the
    # "/{wid}" routes so that "merge" is not read as a workspace id.
    @app.get("/api/workspaces/merge/preview")
    async def merge_preview(ids: str) -> dict:
        try:
            return merge.preview(db(), [i for i in ids.split(",") if i])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/workspaces/merge")
    async def merge_workspaces(body: WorkspaceMerge) -> dict:
        busy = [ws["name"] for ws in (db().get_workspace(i) for i in body.source_ids) if ws and jobs().active.get(ws["id"])]
        if busy:
            raise HTTPException(409, f"A job is still running in “{busy[0]}”. Merge when it has finished, so that nothing half-done is copied.")
        try:
            wid = merge.merge(db(), body.source_ids, body.name, body.query, body.description)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        jobs().start(wid, "merge", {})  # links between the sources, ranking and clusters need the whole map
        return workspace_out(wid)

    @app.get("/api/workspaces/{wid}")
    async def get_workspace(wid: str) -> dict:
        return workspace_out(wid)

    @app.patch("/api/workspaces/{wid}")
    async def patch_workspace(wid: str, body: WorkspacePatch) -> dict:
        ws = ws_or_404(wid)
        fields: dict[str, Any] = {}
        if body.name is not None and body.name.strip():
            fields["name"] = body.name.strip()[:120]
        if body.description is not None:
            fields["description"] = body.description.strip()
        if body.config is not None:
            fields["config"] = WorkspaceConfig.model_validate({**(ws["config"] or {}), **body.config}).model_dump()
        db().update_workspace(wid, **fields)
        return workspace_out(wid)

    @app.delete("/api/workspaces/{wid}", status_code=204)
    async def delete_workspace(wid: str) -> Response:
        ws_or_404(wid)
        jobs().cancel(wid)
        db().delete_workspace(wid)
        return Response(status_code=204)

    @app.post("/api/workspaces/{wid}/delta/dismiss")
    async def dismiss_delta(wid: str) -> dict:
        ws = ws_or_404(wid)
        if ws["delta"]:
            db().update_workspace(wid, delta={**ws["delta"], "dismissed": True})
        return workspace_out(wid)

    # ── jobs & events ─────────────────────────────────────────────────────

    @app.post("/api/workspaces/{wid}/jobs")
    async def start_job(wid: str, body: JobBody) -> dict:
        ws_or_404(wid)
        if body.kind not in pipeline.HANDLERS:
            raise HTTPException(422, f"Unknown job kind: {body.kind}")
        return jobs().start(wid, body.kind, body.options).model_dump()

    @app.post("/api/workspaces/{wid}/jobs/cancel")
    async def cancel_job(wid: str) -> dict:
        return {"ok": jobs().cancel(wid)}

    @app.get("/api/workspaces/{wid}/events")
    async def get_events(wid: str, limit: int = 300) -> list[dict]:
        ws_or_404(wid)
        return db().events(wid, max(1, min(1000, limit)))

    @app.websocket("/ws/workspaces/{wid}")
    async def workspace_socket(websocket: WebSocket, wid: str) -> None:
        client = websocket.client.host if websocket.client else None
        ok, _, _ = _authorised(client, websocket.headers.get("host"), websocket.query_params.get("token", ""))
        if not ok or not db().get_workspace(wid):
            await websocket.close(code=4401 if not ok else 4404)
            return
        await websocket.accept()
        hub: Hub = app.state.hub
        queue = hub.subscribe(wid)
        job = jobs().info(wid)
        if job:
            await websocket.send_json({"type": "progress", "job": job.model_dump()})
        await websocket.send_json({"type": "cost", "total_usd": db().workspace_cost(wid)})

        async def pump() -> None:
            while True:
                await websocket.send_json(await queue.get())

        async def watch() -> None:
            while True:
                await websocket.receive_text()  # raises on disconnect

        tasks = [asyncio.create_task(pump()), asyncio.create_task(watch())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            hub.unsubscribe(wid, queue)

    # ── graph & papers ────────────────────────────────────────────────────

    @app.get("/api/workspaces/{wid}/graph")
    async def get_graph(wid: str) -> dict:
        ws = ws_or_404(wid)
        papers = db().workspace_papers(wid)
        visible = {p["id"] for p in papers}
        edges = [e for e in db().edges(wid) if e["src"] in visible and e["dst"] in visible]
        counts = stance_counts(edges)
        rows = set(db().matrix_rows(wid))
        return {
            "nodes": [node_out(p, counts, rows) for p in papers],
            "edges": [{"id": f"{e['src']}>{e['dst']}", "source": e["src"], "target": e["dst"], "stance": e["stance"],
                       "confidence": e["confidence"], "is_new": bool(e["is_new"])} for e in edges],
            "clusters": clusters_out(wid, visible),
            "updated_at": ws["updated_at"],
        }

    @app.get("/api/workspaces/{wid}/papers/{pid}")
    async def get_paper(wid: str, pid: str) -> dict:
        ws_or_404(wid)
        return paper_out(wid, pid)

    @app.patch("/api/workspaces/{wid}/papers/{pid}")
    async def patch_paper(wid: str, pid: str, body: PaperPatch) -> dict:
        ws_or_404(wid)
        fields = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump(exclude_none=True).items()}
        db().set_wp(wid, pid, **fields)
        db().touch_workspace(wid)
        if body.hidden is not None:
            app.state.hub.publish(wid, {"type": "graph_updated"})
        return paper_out(wid, pid)

    @app.post("/api/workspaces/{wid}/papers")
    async def add_paper(wid: str, body: AddPaperBody) -> dict:
        ws_or_404(wid)
        if jobs().info(wid):
            raise HTTPException(409, "A job is running in this workspace. Add the paper when it finishes.")
        sources = Sources()
        try:
            try:
                rec: PaperRecord | None = await sources.resolve(body.identifier)
            except SourceUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            if rec is None:
                raise HTTPException(404, "No paper found for that DOI, arXiv ID or title.")
            pid = db().upsert_paper(rec)
            db().add_to_workspace(wid, pid, "manual", "manual", False, "added manually")
            db().set_wp(wid, pid, hidden=0)
            ctx = adhoc_context(wid, sources)
            graph_auditor.rebuild_edges(ctx, mark_new=False)
            await graph_auditor.compute_structure(ctx, incremental=True)
            db().export_graphml(wid)
        finally:
            await sources.aclose()
        app.state.hub.publish(wid, {"type": "graph_updated"})
        return paper_out(wid, pid)

    @app.post("/api/workspaces/{wid}/papers/{pid}/pdf")
    async def upload_pdf(wid: str, pid: str, file: UploadFile = File(...)) -> dict:
        ws_or_404(wid)
        if not db().workspace_paper(wid, pid):
            raise HTTPException(404, "Paper not found in this workspace.")
        data = await file.read(pdf_extractor.MAX_PDF_BYTES + 1)
        if len(data) > pdf_extractor.MAX_PDF_BYTES:
            raise HTTPException(413, "PDF is larger than 45 MB.")
        if not data[:1024].lstrip().startswith(b"%PDF"):
            raise HTTPException(415, "That file is not a PDF.")
        path = config.pdf_dir() / f"{pid}.pdf"
        path.write_bytes(data)
        if not await pdf_extractor.index_pdf(db(), pid, path, config.load_settings().pdf_parser):
            raise HTTPException(422, "No text could be extracted from this PDF (it may be a scanned image).")
        app.state.hub.publish(wid, {"type": "graph_updated"})
        return paper_out(wid, pid)

    # ── matrix ────────────────────────────────────────────────────────────

    def matrix_out(wid: str) -> dict:
        ws = ws_or_404(wid)
        papers = db().workspace_papers(wid)
        rows = db().matrix_rows(wid)
        out = [matrix_row_out(p, rows[p["id"]]) for p in papers if p["id"] in rows]
        out.sort(key=lambda r: (r["cluster"] if r["cluster"] is not None else 999, -(r["year"] or 0), r["title"]))
        return {
            "rows": out,
            "custom_columns": WorkspaceConfig.model_validate(ws["config"] or {}).model_dump()["custom_columns"],
            "clusters": clusters_out(wid, {p["id"] for p in papers}),
            "missing": sum(1 for p in papers if p["id"] not in rows),
        }

    @app.get("/api/workspaces/{wid}/matrix")
    async def get_matrix(wid: str) -> dict:
        return matrix_out(wid)

    @app.put("/api/workspaces/{wid}/matrix/columns")
    async def put_columns(wid: str, body: ColumnsBody) -> dict:
        ws = ws_or_404(wid)
        seen: set[str] = set()
        columns = []
        for col in body.columns[:12]:
            key = re.sub(r"[^a-z0-9]+", "_", (col.key or col.label).lower()).strip("_")[:40] or new_id("col")
            if key in seen or not col.question.strip():
                continue
            seen.add(key)
            columns.append({"key": key, "label": col.label.strip()[:60] or key, "question": col.question.strip()[:400]})
        cfg = WorkspaceConfig.model_validate({**(ws["config"] or {}), "custom_columns": columns})
        db().update_workspace(wid, config=cfg.model_dump())
        return matrix_out(wid)

    @app.patch("/api/workspaces/{wid}/matrix/{pid}")
    async def patch_matrix_row(wid: str, pid: str, body: MatrixPatch) -> dict:
        ws_or_404(wid)
        paper = db().workspace_paper(wid, pid)
        if not paper:
            raise HTTPException(404, "Paper not found in this workspace.")
        patch = body.model_dump(exclude_none=True)
        for key in ("datasets", "metrics", "baselines"):
            if key in patch:
                patch[key] = [item.strip() for item in patch[key] if item and item.strip()]
        row = db().edit_matrix_row(wid, pid, patch)
        app.state.hub.publish(wid, {"type": "matrix_updated"})
        return matrix_row_out(paper, row)

    # ── chat ──────────────────────────────────────────────────────────────

    @app.get("/api/workspaces/{wid}/chat")
    async def get_chat(wid: str, study_id: str | None = None) -> list[dict]:
        ws_or_404(wid)
        return db().chat_messages(wid, study_id or None)

    @app.delete("/api/workspaces/{wid}/chat", status_code=204)
    async def clear_chat(wid: str, study_id: str | None = None) -> Response:
        ws_or_404(wid)
        db().clear_chat(wid, study_id or None)
        return Response(status_code=204)

    @app.post("/api/workspaces/{wid}/chat")
    async def post_chat(wid: str, body: ChatBody) -> StreamingResponse:
        ws_or_404(wid)
        if not llm().ready():
            raise HTTPException(400, "Chat needs an LLM API key. Add one in Settings.")
        if body.study_id and not db().get_study(wid, body.study_id):
            raise HTTPException(404, "Study not found.")

        async def events():
            try:
                async for event in synthesis_agents.chat_stream(llm(), db(), wid, body.message.strip(), body.scope, body.study_id):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except Exception as exc:  # the response has started; report in-band
                traceback.print_exc()
                yield f"data: {json.dumps({'type': 'error', 'message': f'{type(exc).__name__}: {exc}'})}\n\n"
            app.state.hub.publish(wid, {"type": "cost", "total_usd": db().workspace_cost(wid)})

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    # ── the reading room ──────────────────────────────────────────────────

    background: set[asyncio.Task] = set()  # keeps work started by a request alive after the request has answered

    def reader_paper(wid: str, pid: str) -> dict:
        ws_or_404(wid)
        paper = db().workspace_paper(wid, pid)
        if not paper:
            raise HTTPException(404, "Paper not found in this workspace.")
        return paper

    async def reader_out(wid: str, pid: str, study_id: str | None = None) -> dict:
        paper = reader_paper(wid, pid)
        out = reader.view(db(), wid, paper, db().get_study(wid, study_id) if study_id else None)
        text = await asyncio.to_thread(reader.paper_text, pid) if out["has_pdf"] else None
        out["pages"] = [{"w": round(p.width, 2), "h": round(p.height, 2)} for p in text.pages] if text else []
        out["has_text"] = bool(text and sum(len(p.words) for p in text.pages) > 200)
        out["guide_state"] = reader.guide_state(pid)
        return out

    def reading_changed(wid: str, pid: str) -> None:
        """Reading status and notes show on every plan that holds the paper."""
        for held in db().studies_holding(pid):
            app.state.hub.publish(held["workspace_id"], {"type": "study_updated", "id": held["study_id"]})

    @app.get("/api/workspaces/{wid}/papers/{pid}/reader")
    async def get_reader(wid: str, pid: str, study_id: str | None = None) -> dict:
        return await reader_out(wid, pid, study_id)

    @app.get("/api/workspaces/{wid}/papers/{pid}/pdf")
    async def get_pdf(wid: str, pid: str) -> FileResponse:
        reader_paper(wid, pid)
        path = reader.pdf_file(pid)
        if path is None:
            raise HTTPException(404, "There is no PDF for this paper yet.")
        return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/workspaces/{wid}/papers/{pid}/pdf/fetch")
    async def fetch_pdf(wid: str, pid: str, study_id: str | None = None) -> dict:
        """Get the PDF of one paper now, for reading, without waiting for a build to reach it."""
        paper = reader_paper(wid, pid)
        if reader.pdf_file(pid) is None:
            sources = Sources()
            try:
                path = await pdf_extractor.download_pdf(sources.http, paper)
            finally:
                await sources.aclose()
            if path is None:
                raise HTTPException(404, "No freely available PDF was found for this paper. If you have the file, attach it here.")
            if paper["pdf_status"] != "parsed":
                # Reading can start at once. Parsing the text for the matrix and the workspace chat takes
                # longer and goes on behind.
                async def index() -> None:
                    try:
                        await pdf_extractor.index_pdf(db(), pid, path, config.load_settings().pdf_parser)
                        app.state.hub.publish(wid, {"type": "graph_updated"})
                    except Exception:
                        traceback.print_exc()

                task = asyncio.get_running_loop().create_task(index())
                background.add(task)
                task.add_done_callback(background.discard)
        return await reader_out(wid, pid, study_id)

    @app.get("/api/workspaces/{wid}/papers/{pid}/reader/words")
    async def reader_words(wid: str, pid: str, page: int) -> list[list]:
        reader_paper(wid, pid)
        text = await asyncio.to_thread(reader.paper_text, pid)
        if text is None:
            raise HTTPException(404, "There is no PDF for this paper yet.")
        return reader.page_words(text, page)

    @app.post("/api/workspaces/{wid}/papers/{pid}/reader/annotations")
    async def add_annotations(wid: str, pid: str, body: AnnotationsBody) -> list[dict]:
        reader_paper(wid, pid)
        try:
            items = [reader.clean_annotation(item) for item in body.items]
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return db().add_annotations(pid, items)

    @app.patch("/api/workspaces/{wid}/papers/{pid}/reader/annotations/{aid}")
    async def patch_annotation(wid: str, pid: str, aid: str, body: AnnotationPatch) -> dict:
        reader_paper(wid, pid)
        updated = db().update_annotation(pid, aid, color=body.color, note=body.note)
        if updated is None:
            raise HTTPException(404, "That mark is no longer on the paper.")
        return updated

    @app.post("/api/workspaces/{wid}/papers/{pid}/reader/annotations/delete", status_code=204)
    async def delete_annotations(wid: str, pid: str, body: AnnotationIds) -> Response:
        reader_paper(wid, pid)
        db().delete_annotations(pid, ids=body.ids)
        return Response(status_code=204)

    @app.post("/api/workspaces/{wid}/papers/{pid}/reader/guide")
    async def start_reading_guide(wid: str, pid: str, body: GuideBody) -> dict:
        """Mark the paper for three reading passes. Runs beside any job the workspace has going."""
        reader_paper(wid, pid)
        if not llm().ready():
            raise HTTPException(400, "Marking a paper needs an LLM API key. Add one in Settings.")
        if reader.pdf_file(pid) is None:
            raise HTTPException(409, "This paper has no PDF to mark.")
        if body.study_id and not db().get_study(wid, body.study_id):
            raise HTTPException(404, "Study not found.")
        sources = Sources()
        ctx = adhoc_context(wid, sources)

        def done() -> None:
            asyncio.get_running_loop().create_task(sources.aclose())
            app.state.hub.publish(wid, {"type": "cost", "total_usd": db().workspace_cost(wid)})

        reader.start_guide(ctx, pid, body.study_id, done)
        return reader.guide_state(pid)

    @app.delete("/api/workspaces/{wid}/papers/{pid}/reader/guide")
    async def remove_reading_guide(wid: str, pid: str, study_id: str | None = None) -> dict:
        reader_paper(wid, pid)
        db().delete_annotations(pid, source="guide")
        db().execute("DELETE FROM reading_guides WHERE paper_id=?", (pid,))
        return await reader_out(wid, pid, study_id)

    @app.patch("/api/workspaces/{wid}/papers/{pid}/reader/progress")
    async def patch_reading(wid: str, pid: str, body: ReadingPatch) -> dict:
        reader_paper(wid, pid)
        db().set_reading(pid, status=body.status, note=body.note, step=body.step)
        reading_changed(wid, pid)
        current = db().reading(pid)
        return {"status": current["status"], "note": current["note"], "step": current["step"]}

    @app.get("/api/workspaces/{wid}/papers/{pid}/reader/marks")
    async def reader_marks(wid: str, pid: str) -> dict:
        """The reader's own highlights and notes as Markdown, to paste into the paper's notes."""
        reader_paper(wid, pid)
        return {"markdown": reader.marks_as_notes(db(), pid)}

    @app.get("/api/workspaces/{wid}/papers/{pid}/reader/export")
    async def export_annotated(wid: str, pid: str) -> Response:
        paper = reader_paper(wid, pid)
        data = await asyncio.to_thread(reader.annotated_pdf, db(), pid)
        if data is None:
            raise HTTPException(404, "There is no PDF for this paper yet.")
        name = re.sub(r"[^A-Za-z0-9]+", "-", paper["title"] or "paper").strip("-")[:70] or "paper"
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}-annotated.pdf"'})

    @app.get("/api/workspaces/{wid}/papers/{pid}/reader/chat")
    async def get_reader_chat(wid: str, pid: str) -> list[dict]:
        reader_paper(wid, pid)
        return db().chat_messages(wid, reader.thread_of(pid))

    @app.delete("/api/workspaces/{wid}/papers/{pid}/reader/chat", status_code=204)
    async def clear_reader_chat(wid: str, pid: str) -> Response:
        reader_paper(wid, pid)
        db().clear_chat(wid, reader.thread_of(pid))
        return Response(status_code=204)

    @app.post("/api/workspaces/{wid}/papers/{pid}/reader/chat")
    async def post_reader_chat(wid: str, pid: str, body: ReaderChatBody) -> StreamingResponse:
        paper = reader_paper(wid, pid)
        if not llm().ready():
            raise HTTPException(400, "The tutor needs an LLM API key. Add one in Settings.")

        async def events():
            try:
                async for event in reader.chat_stream(llm(), db(), wid, paper, body.message.strip(), page=body.page, quote=body.quote,
                                                      study_id=body.study_id):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except Exception as exc:  # the response has started; report in-band
                traceback.print_exc()
                yield f"data: {json.dumps({'type': 'error', 'message': f'{type(exc).__name__}: {exc}'})}\n\n"
            app.state.hub.publish(wid, {"type": "cost", "total_usd": db().workspace_cost(wid)})

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    # ── Zotero ────────────────────────────────────────────────────────────

    @app.post("/api/zotero/check")
    async def zotero_check() -> dict:
        """Ask Zotero whose key is in Settings and what it may do."""
        try:
            return await zotero.check()
        except zotero.ZoteroError as exc:
            raise HTTPException(400, str(exc)) from exc

    def zotero_status(wid: str, sid: str) -> dict:
        known = zotero.connection()
        link = db().zotero_link(known["user_id"], "collection", sid) if known["user_id"] else None
        return {
            "connected": bool(known["has_key"] and known["user_id"]), "has_key": known["has_key"], "username": known["username"],
            "collection_url": f"https://www.zotero.org/{known['username']}/collections/{link['key']}" if link and known["username"] else None,
            "last": (link or {}).get("data", {}).get("last"),
            **zotero.estimate(db(), known["user_id"], sid), **zotero.sync_state(sid),
        }

    @app.get("/api/workspaces/{wid}/studies/{sid}/zotero")
    async def get_zotero(wid: str, sid: str) -> dict:
        study_or_404(wid, sid)
        return zotero_status(wid, sid)

    @app.post("/api/workspaces/{wid}/studies/{sid}/zotero")
    async def sync_zotero(wid: str, sid: str, body: ZoteroSyncBody) -> dict:
        """Send the study to Zotero and bring back what was annotated there. Runs beside any job."""
        study_or_404(wid, sid)
        if not config.load_settings().zotero_api_key:
            raise HTTPException(400, f"Add a Zotero API key in Settings first. Make one at {zotero.KEY_PAGE}.")
        zotero.start_sync(db(), wid, sid, body.with_pdfs, lambda: study_changed(wid, sid))
        return zotero_status(wid, sid)

    @app.post("/api/workspaces/{wid}/papers/{pid}/zotero/pull")
    async def pull_zotero(wid: str, pid: str) -> dict:
        """Bring one paper's Zotero annotations up to date, for the reading room as it opens."""
        reader_paper(wid, pid)
        settings = config.load_settings()
        if not (settings.zotero_api_key and settings.zotero_user_id) or not db().zotero_link(settings.zotero_user_id, "attachment", pid):
            return {"linked": False, "annotations": []}
        client = zotero.make_client()
        try:
            await zotero.pull_paper(db(), zotero.Zotero(settings.zotero_api_key, client, settings.zotero_user_id), pid)
        except zotero.ZoteroError as exc:
            raise HTTPException(502, str(exc)) from exc
        finally:
            await client.aclose()
        return {"linked": True, "annotations": db().annotations(pid, source="zotero")}

    # ── frontier and studies ──────────────────────────────────────────────

    @app.get("/api/workspaces/{wid}/frontier")
    async def get_frontier(wid: str) -> dict:
        ws_or_404(wid)
        return {"subproblems": frontier_view.present(db().subproblems(wid)), "updated_at": db().subproblems_updated_at(wid),
                "brief": db().frontier_brief(wid)}

    @app.get("/api/workspaces/{wid}/frontier/brief")
    async def frontier_brief(wid: str, detail: str = "full") -> dict:
        ws_or_404(wid)
        pack = frontier_view.brief(db(), wid, "compact" if detail == "compact" else "full")
        if pack is None:
            raise HTTPException(404, "There is no scan to export yet. Scan the frontier first.")
        return pack

    def study_or_404(wid: str, sid: str) -> dict:
        out = study.study_out(db(), wid, sid)
        if out is None:
            raise HTTPException(404, "Study not found.")
        return out

    def study_changed(wid: str, sid: str) -> None:
        app.state.hub.publish(wid, {"type": "study_updated", "id": sid})

    @app.get("/api/workspaces/{wid}/studies")
    async def list_studies(wid: str) -> list[dict]:
        ws_or_404(wid)
        return [study.summary_out(row) for row in db().list_studies(wid)]

    @app.post("/api/workspaces/{wid}/studies")
    async def create_study(wid: str, body: StudyCreate) -> dict:
        ws_or_404(wid)
        try:
            sid = study.create(db(), wid, body.subproblem_id, body.focus, body.title, body.level)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        study_changed(wid, sid)
        return study_or_404(wid, sid)

    @app.get("/api/workspaces/{wid}/studies/{sid}")
    async def get_study(wid: str, sid: str) -> dict:
        return study_or_404(wid, sid)

    @app.patch("/api/workspaces/{wid}/studies/{sid}")
    async def patch_study(wid: str, sid: str, body: StudyPatch) -> dict:
        study_or_404(wid, sid)
        fields = body.model_dump(exclude_none=True)
        if "title" in fields:
            fields["title"] = fields["title"].strip() or "Untitled study"
        if fields:
            db().update_study(sid, **fields)
        return study_or_404(wid, sid)

    @app.delete("/api/workspaces/{wid}/studies/{sid}", status_code=204)
    async def delete_study(wid: str, sid: str) -> Response:
        study_or_404(wid, sid)
        db().delete_study(wid, sid)
        study_changed(wid, sid)
        return Response(status_code=204)

    @app.patch("/api/workspaces/{wid}/studies/{sid}/papers/{pid}")
    async def patch_study_paper(wid: str, sid: str, pid: str, body: StudyPaperPatch) -> dict:
        current = study_or_404(wid, sid)
        if not any(p["paper_id"] == pid for p in current["papers"]):
            raise HTTPException(404, "That paper is not in this study.")
        fields = body.model_dump(exclude_none=True)
        if fields.get("status") not in (None, "todo", "reading", "done"):
            raise HTTPException(422, "status must be todo, reading or done")
        if fields.get("stage") not in (None, *study.STAGES):
            raise HTTPException(422, "Unknown stage.")
        if fields.get("depth") not in (None, "deep", "read", "skim"):
            raise HTTPException(422, "Unknown depth.")
        db().set_study_paper(sid, pid, **fields)
        return next(p for p in study_or_404(wid, sid)["papers"] if p["paper_id"] == pid)

    @app.post("/api/workspaces/{wid}/studies/{sid}/papers")
    async def add_study_paper(wid: str, sid: str, body: AddPaperBody) -> dict:
        study_or_404(wid, sid)
        identifier = body.identifier.strip()
        pid = identifier if db().get_paper(identifier) else None
        if pid is None:
            sources = Sources()
            try:
                rec = await sources.resolve(identifier)
            except SourceUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            finally:
                await sources.aclose()
            if rec is None:
                raise HTTPException(404, "No paper found for that DOI, arXiv ID or title.")
            pid = db().upsert_paper(rec)
        await put_on_plan(wid, sid, pid, "Added by hand.")
        study_changed(wid, sid)
        return study_or_404(wid, sid)

    async def put_on_plan(wid: str, sid: str, pid: str, why: str, stage: str = "context") -> None:
        db().add_study_paper(sid, pid, stage=stage, why=why)
        if db().add_to_workspace(wid, pid, "manual", "manual", False, "added to a study") and not jobs().info(wid):
            sources = Sources()
            try:
                ctx = adhoc_context(wid, sources)
                graph_auditor.rebuild_edges(ctx, mark_new=False)
                await graph_auditor.compute_structure(ctx, incremental=True)
            finally:
                await sources.aclose()
            app.state.hub.publish(wid, {"type": "graph_updated"})

    @app.patch("/api/workspaces/{wid}/studies/{sid}/watch")
    async def patch_watch(wid: str, sid: str, body: WatchPatch) -> dict:
        """Turn the daily check on or off, or put a gap the reader marked narrowed or addressed back to open."""
        study_or_404(wid, sid)
        watch.set_watch(db(), wid, sid, enabled=body.enabled, reopen=body.reopen)
        study_changed(wid, sid)
        return study_or_404(wid, sid)

    @app.post("/api/workspaces/{wid}/studies/{sid}/watch/items/{item_id}")
    async def act_on_watch_item(wid: str, sid: str, item_id: str, body: WatchItemAction) -> dict:
        """The reader's decision on one finding: onto the reading plan, dismissed, or it changes the gap."""
        current = study_or_404(wid, sid)
        item = next((it for it in current["watch"]["items"] if it["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "That finding is no longer on the list.")
        if body.action in ("add", "accept"):
            if not item.get("paper_id") or not db().get_paper(item["paper_id"]):
                raise HTTPException(409, "This paper is not in the library, so it cannot go on the reading plan. Add it by its DOI or arXiv ID instead.")
            await put_on_plan(wid, sid, item["paper_id"], item.get("note") or "Found by the gap check.", stage="frontier")
        watch.set_item(db(), wid, sid, item_id, body.action, body.status)
        study_changed(wid, sid)
        return study_or_404(wid, sid)

    @app.delete("/api/workspaces/{wid}/studies/{sid}/papers/{pid}")
    async def remove_study_paper(wid: str, sid: str, pid: str) -> dict:
        study_or_404(wid, sid)
        db().remove_study_paper(sid, pid)  # the paper stays in the map; only the plan entry goes
        study_changed(wid, sid)
        return study_or_404(wid, sid)

    @app.get("/api/workspaces/{wid}/studies/{sid}/context")
    async def study_context(wid: str, sid: str, detail: str = "full") -> dict:
        pack = study.context_pack(db(), wid, sid, "compact" if detail == "compact" else "full")
        if pack is None:
            raise HTTPException(404, "Study not found.")
        return pack

    @app.get("/api/workspaces/{wid}/studies/{sid}/export/{fmt}")
    async def study_export(wid: str, sid: str, fmt: str) -> Response:
        current = study_or_404(wid, sid)
        slug = re.sub(r"[^a-z0-9]+", "-", current["title"].lower()).strip("-")[:60] or "study"
        if fmt == "notebook":
            return PlainTextResponse(
                study.notebook_markdown(db(), wid, sid) or "", media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{slug}.md"'},
            )
        if fmt == "bibtex":
            return PlainTextResponse(
                "\n\n".join(study.bibtex_entry(p) for p in db().study_papers(sid)), media_type="application/x-bibtex",
                headers={"Content-Disposition": f'attachment; filename="{slug}.bib"'},
            )
        raise HTTPException(404, "Unknown export format.")

    @app.get("/api/workspaces/{wid}/critiques")
    async def get_critiques(wid: str) -> list[dict]:
        ws_or_404(wid)
        return db().critiques(wid)

    @app.get("/api/workspaces/{wid}/ideas")
    async def get_ideas(wid: str) -> list[dict]:
        ws_or_404(wid)
        return db().idea_batches(wid)

    @app.delete("/api/workspaces/{wid}/ideas/{bid}", status_code=204)
    async def delete_ideas(wid: str, bid: str, idea: str | None = None) -> Response:
        """Without `idea`, the whole batch; with it, that one idea (and the batch once it holds nothing)."""
        batch = db().idea_batch(wid, bid)
        if batch and idea:
            batch["ideas"] = [i for i in batch["ideas"] if i["id"] != idea]
            if batch["ideas"]:
                db().save_idea_batch(wid, batch)
                return Response(status_code=204)
        db().delete_idea_batch(wid, bid)
        return Response(status_code=204)

    @app.delete("/api/workspaces/{wid}/critiques/{cid}", status_code=204)
    async def delete_critique(wid: str, cid: str) -> Response:
        db().delete_critique(wid, cid)
        return Response(status_code=204)

    # ── costs & exports ───────────────────────────────────────────────────

    @app.get("/api/workspaces/{wid}/costs")
    async def get_costs(wid: str) -> dict:
        ws_or_404(wid)
        return db().cost_summary(wid)

    @app.get("/api/workspaces/{wid}/export/{fmt}")
    async def export(wid: str, fmt: str) -> Response:
        ws = ws_or_404(wid)
        slug = re.sub(r"[^a-z0-9]+", "-", ws["name"].lower()).strip("-")[:50] or "workspace"
        if fmt == "graphml":
            return FileResponse(db().export_graphml(wid), media_type="application/graphml+xml", filename=f"{slug}.graphml")
        papers = db().workspace_papers(wid)
        if fmt == "bibtex":
            return PlainTextResponse(
                "\n\n".join(study.bibtex_entry(p) for p in papers), media_type="application/x-bibtex",
                headers={"Content-Disposition": f'attachment; filename="{slug}.bib"'},
            )
        if fmt == "json":
            payload = {"workspace": workspace_out(wid), "graph": await get_graph(wid), "matrix": matrix_out(wid), "frontier": frontier_view.present(db().subproblems(wid)),
                       "studies": [study.study_out(db(), wid, row["id"]) for row in db().list_studies(wid)]}
            return JSONResponse(payload, headers={"Content-Disposition": f'attachment; filename="{slug}.json"'})
        raise HTTPException(404, "Unknown export format.")

    # ── static frontend (SPA) ─────────────────────────────────────────────

    dist = frontend_dir()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path.startswith(("api/", "ws/")):
            raise HTTPException(404, "Not found.")
        if dist is None:
            return PlainTextResponse(
                "ResearchOS backend is running, but the frontend has not been built.\n"
                "Run `npm install && npm run build` in frontend/, or `npm run dev` and open http://localhost:5173.",
                status_code=200,
            )
        target = (dist / path).resolve()
        if path and target.is_file() and dist.resolve() in target.parents:
            # The service worker and manifest must never be served stale.
            fresh = target.name in ("sw.js", "registerSW.js", "manifest.webmanifest") or target.name.startswith("workbox-")
            return FileResponse(target, headers={"Cache-Control": "no-cache"} if fresh else None)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    app.state.internal = state
    return app


# ───────────────────────────── Server loop ─────────────────────────────


def serve(port: int | None = None, on_ready: Callable[[str], None] | None = None) -> None:
    """Run the server; re-create it whenever a restart is requested (to apply the LAN toggle)."""
    port = port or int(os.environ.get("RESEARCHOS_PORT", config.DEFAULT_PORT))
    announced = False
    while True:
        settings = config.load_settings()
        host = "0.0.0.0" if settings.lan_enabled else "127.0.0.1"
        app = create_app(bound_host=host, port=port)
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", ws_ping_interval=20, ws_ping_timeout=30))
        app.state.internal["server"] = server
        url = f"http://127.0.0.1:{port}"
        print(f"ResearchOS {config.VERSION} listening on {host}:{port}  →  {url}", flush=True)
        if settings.lan_enabled:
            for ip in config.lan_addresses():
                print(f"  iPad / LAN: http://{ip}:{port}   (pair with the code in Settings → iPad access)", flush=True)
        if on_ready and not announced:
            announced = True

            original_startup = server.startup

            async def startup(sockets=None, _orig=original_startup):  # announce once the socket is listening
                await _orig(sockets=sockets)
                on_ready(url)

            server.startup = startup  # type: ignore[method-assign]
        server.run()
        if not app.state.restart_requested:
            break


if __name__ == "__main__":
    serve()
