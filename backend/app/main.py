"""FastAPI entry point.

Flow (EventSource can only GET, so a check is two requests):
    POST /api/check            body: CheckRequest  → {"job_id": ...}
    GET  /api/check/{job_id}/stream                → SSE: `result`* then `done` (or `error`)
The pipeline runs inside the stream, so closing the EventSource cancels the work.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.config import get_settings
from app.db.sqlite_store import SqliteStore
from app.routes_papers import router as papers_router
from app.routes_papers import watch_paperpile
from app.routes_sources import router as sources_router
from app.schemas import CheckJob, CheckRequest
from app.services.embedder import make_embedder
from app.services.pipeline import Pipeline
from app.services.retriever import Retriever
from app.services.verifier import Verifier

# Pending jobs: created by POST, consumed (popped) by the first GET stream
_jobs: dict[str, CheckRequest] = {}
MAX_PENDING_JOBS = 32


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    store = SqliteStore(settings.db_path, settings.embedding_dim)
    embedder = make_embedder(settings)
    app.state.settings = settings
    app.state.store = store
    app.state.embedder = embedder
    app.state.http = httpx.AsyncClient(timeout=30)  # fetching web sources, BibTeX URLs & search
    app.state.paperpile_sync_lock = asyncio.Lock()
    app.state.paperpile_last_synced_at = None
    app.state.paperpile_last_sync = None
    app.state.pipeline = Pipeline(
        Retriever(store, settings, app.state.http, embedder),
        Verifier(settings, store=store),
        settings.max_concurrent_claims,
    )
    stop_watch = asyncio.Event()
    watch_task: asyncio.Task[None] | None = None
    if settings.paperpile_auto_sync and (
        settings.paperpile_dir or settings.paperpile_bib or settings.paperpile_bib_url
    ):
        watch_task = asyncio.create_task(watch_paperpile(app.state, stop_watch))
    yield
    if watch_task is not None:
        stop_watch.set()
        watch_task.cancel()
        with suppress(asyncio.CancelledError):
            await watch_task
    if hasattr(embedder, "client") and hasattr(embedder.client, "close"):
        embedder.client.close()
    await app.state.http.aclose()
    store.close()


app = FastAPI(title="Tadasu", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(sources_router)
app.include_router(papers_router)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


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
            async for result in pipeline.run(req.segments):
                yield _sse("result", result.model_dump_json())
            yield _sse("done", "{}")
        except Exception as e:  # surface pipeline failures to the client instead of hanging
            yield _sse("error", json.dumps({"message": str(e)}))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
