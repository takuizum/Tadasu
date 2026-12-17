"""FastAPI entry point.

Flow (EventSource can only GET, so a check is two requests):
    POST /api/check            body: CheckRequest  → {"job_id": ...}
    GET  /api/check/{job_id}/stream                → SSE: `progress` / `result`* then `done`
                                                     (or `error`)
The pipeline runs inside the stream, so closing the EventSource cancels the work.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db.sqlite_store import SqliteStore
from app.paths import WEB_DIR, code_version
from app.routes_papers import router as papers_router
from app.routes_settings import router as settings_router
from app.routes_setup import router as setup_router
from app.routes_sources import router as sources_router
from app.runtime import start_services, stop_background
from app.schemas import (
    CheckJob,
    CheckProgress,
    CheckRequest,
    CitationSearchRequest,
    CitationSearchResponse,
    SuggestRequest,
    SuggestResponse,
    SystemDiagnostics,
)
from app.services.diagnostics import collect_diagnostics
from app.services.pipeline import Pipeline

log = logging.getLogger(__name__)

# Pending jobs: created by POST, consumed (popped) by the first GET stream
_jobs: dict[str, CheckRequest] = {}
MAX_PENDING_JOBS = 32


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    store = SqliteStore(settings.db_path)
    app.state.store = store
    app.state.http = httpx.AsyncClient(timeout=30)  # web sources, BibTeX URL, web search
    app.state.paperpile_sync_lock = asyncio.Lock()
    app.state.paperpile_last_synced_at = None
    app.state.paperpile_last_sync = None
    app.state.paperpile_progress = None  # only while reading from the Paperpile API
    app.state.paperpile_refresh_wanted = False
    app.state.paperpile_load_wanted = False
    app.state.paperpile_sync_error = None
    app.state.settings_lock = asyncio.Lock()
    app.state.pulls, app.state.pull_tasks = {}, set()  # routes_setup
    app.state.settings = app.state.reranker = app.state.nli = None
    start_services(app.state, settings)
    yield
    for task in app.state.pull_tasks:
        task.cancel()
    await asyncio.gather(*app.state.pull_tasks, return_exceptions=True)
    await stop_background(app.state)
    await app.state.http.aclose()
    store.close()


app = FastAPI(title="Tadasu", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _hostname(host_header: str) -> str:
    """'localhost:8000' → 'localhost', '[::1]:8000' → '::1'."""
    if host_header.startswith("["):
        return host_header[1 : host_header.find("]")]
    return host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header


@app.middleware("http")
async def local_only(request: Request, call_next):
    """The API has no login: only the user's own browser on this machine may use it.

    - Host must be a local name (blocks DNS rebinding).
    - A state-changing request sent by a browser must come from this app's own page or a
      configured dev origin. Other web pages the user visits can send "simple" POSTs
      without a CORS preflight (e.g. a PDF upload), and this stops them.
    """
    settings = get_settings()
    host = request.headers.get("host", "")
    if _hostname(host) not in settings.allowed_hosts:
        return JSONResponse({"detail": "許可されていないホストです。"}, status_code=403)
    origin = request.headers.get("origin")
    if request.method not in _SAFE_METHODS and origin is not None:
        own = {f"http://{host}", *settings.cors_origins}
        if origin not in own:
            return JSONResponse(
                {"detail": "他のサイトからの操作は受け付けません。"}, status_code=403
            )
    return await call_next(request)


app.include_router(sources_router)
app.include_router(papers_router)
app.include_router(settings_router)
app.include_router(setup_router)


CODE_VERSION = code_version()  # of the code loaded now, not of later edits


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "code": CODE_VERSION}


@app.get("/api/diagnostics", response_model=SystemDiagnostics)
async def diagnostics(request: Request) -> SystemDiagnostics:
    state = request.app.state
    return await collect_diagnostics(
        state.settings,
        state.store,
        state.http,
        nli_failed=state.nli is not None and state.nli.error is not None,
        nli_downloading=state.nli is not None and state.nli.downloading,
    )


@app.post("/api/check", response_model=CheckJob)
async def create_check(req: CheckRequest) -> CheckJob:
    while len(_jobs) >= MAX_PENDING_JOBS:  # drop the oldest never-streamed job
        _jobs.pop(next(iter(_jobs)))
    job_id = uuid.uuid4().hex
    _jobs[job_id] = req
    return CheckJob(job_id=job_id)


@app.post("/api/suggest", response_model=SuggestResponse)
async def suggest(req: SuggestRequest, request: Request) -> SuggestResponse:
    return await request.app.state.rewriter.suggest(req)


@app.post("/api/cite", response_model=CitationSearchResponse)
async def cite(req: CitationSearchRequest, request: Request) -> CitationSearchResponse:
    return await request.app.state.citation_finder.find(req)


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


@app.get("/api/check/{job_id}/stream")
async def stream_check(job_id: str) -> StreamingResponse:
    req = _jobs.pop(job_id, None)
    if req is None:
        raise HTTPException(status_code=404, detail="unknown or already consumed job")
    pipeline: Pipeline = app.state.pipeline

    async def events() -> AsyncIterator[str]:
        try:
            async for item in pipeline.run(req.segments, req.skip, progress=True):
                event = "progress" if isinstance(item, CheckProgress) else "result"
                yield _sse(event, item.model_dump_json())
            yield _sse("done", "{}")
        except Exception as e:  # surface pipeline failures to the client instead of hanging
            yield _sse("error", json.dumps({"message": str(e)}))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- built frontend ---------------------------------------------------------------------
# `tadasu` serves the built page from here (frontend/dist, or the copy inside an installed
# package), so the whole app is one process on one port. Mounted last: /api
# routes take precedence. In development the Vite dev server (:5173) is used instead.
if (WEB_DIR / "index.html").is_file():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="frontend")
