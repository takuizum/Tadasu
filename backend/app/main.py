"""FastAPI entry point.

Flow (EventSource can only GET, so a check is two requests):
    POST /api/check            body: CheckRequest  → {"job_id": ...}
    GET  /api/check/{job_id}/stream                → SSE: `result`* then `done` (or `error`)
The pipeline runs inside the stream, so closing the EventSource cancels the work.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db.sqlite_store import SqliteStore
from app.routes_papers import router as papers_router
from app.routes_papers import watch_paperpile
from app.routes_sources import router as sources_router
from app.schemas import CheckJob, CheckRequest, SystemDiagnostics
from app.services.diagnostics import collect_diagnostics
from app.services.embeddings import backfill_in_background, make_vector_index
from app.services.pipeline import Pipeline
from app.services.reranker import FastEmbedReranker, make_reranker
from app.services.retriever import Retriever
from app.services.verifier import Verifier

log = logging.getLogger(__name__)

# Pending jobs: created by POST, consumed (popped) by the first GET stream
_jobs: dict[str, CheckRequest] = {}
MAX_PENDING_JOBS = 32


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    store = SqliteStore(settings.db_path)
    app.state.settings = settings
    app.state.store = store
    app.state.http = httpx.AsyncClient(timeout=30)  # web sources, BibTeX URL, web search
    vectors = make_vector_index(store, settings)
    app.state.vectors = vectors
    app.state.paperpile_sync_lock = asyncio.Lock()
    app.state.paperpile_last_synced_at = None
    app.state.paperpile_last_sync = None
    reranker = make_reranker(settings)
    app.state.pipeline = Pipeline(
        Retriever(store, settings, vectors, reranker, app.state.http),
        Verifier(settings, store=store),
        settings.max_concurrent_claims,
    )
    # Embed chunks indexed without vectors (new model, CLI run without Ollama, ...) in the
    # background; until done, retrieval uses full text plus whatever vectors exist.
    # A Paperpile sync adds its own embedding task here.
    background: set[asyncio.Task[None]] = set()
    app.state.background = background
    if vectors:
        background.add(asyncio.create_task(backfill_in_background(vectors)))
    # Load (and on first run, download) the reranker now rather than on the first check
    if reranker:
        background.add(asyncio.create_task(_warm_up_reranker(reranker)))
    if settings.paperpile_auto_sync and (
        settings.paperpile_dir or settings.paperpile_bib or settings.paperpile_bib_url
    ):
        background.add(asyncio.create_task(watch_paperpile(app.state, asyncio.Event())))
    yield
    for task in background:
        task.cancel()
    await asyncio.gather(*background, return_exceptions=True)
    await app.state.http.aclose()
    store.close()


async def _warm_up_reranker(reranker: FastEmbedReranker) -> None:
    try:
        await reranker.warm_up()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("reranker could not be loaded (evidence not filtered): %s", e)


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


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/diagnostics", response_model=SystemDiagnostics)
async def diagnostics(request: Request) -> SystemDiagnostics:
    return await collect_diagnostics(
        request.app.state.settings, request.app.state.store, request.app.state.http
    )


@app.post("/api/check", response_model=CheckJob)
async def create_check(req: CheckRequest) -> CheckJob:
    while len(_jobs) >= MAX_PENDING_JOBS:  # drop the oldest never-streamed job
        _jobs.pop(next(iter(_jobs)))
    job_id = uuid.uuid4().hex
    _jobs[job_id] = req
    return CheckJob(job_id=job_id)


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
            async for result in pipeline.run(req.segments, req.skip):
                yield _sse("result", result.model_dump_json())
            yield _sse("done", "{}")
        except Exception as e:  # surface pipeline failures to the client instead of hanging
            yield _sse("error", json.dumps({"message": str(e)}))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- built frontend ---------------------------------------------------------------------
# `uv run tadasu` builds frontend/dist and serves it from here, so the whole app is one
# process on one port. Mounted last: /api routes take precedence. In development the Vite
# dev server (:5173) is used instead and this mount is simply unused.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if (FRONTEND_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
