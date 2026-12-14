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

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.config import get_settings
from app.db.sqlite_store import SqliteStore
from app.routes_sources import router as sources_router
from app.schemas import CheckJob, CheckRequest
from app.services.embeddings import VectorIndex, make_vector_index
from app.services.pipeline import Pipeline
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
    app.state.http = httpx.AsyncClient(timeout=30)  # fetching user-added web sources
    vectors = make_vector_index(store, settings)
    app.state.vectors = vectors
    app.state.pipeline = Pipeline(
        Retriever(store, settings, vectors), Verifier(settings), settings.max_concurrent_claims
    )
    # Embed chunks indexed without vectors (new model, CLI run without Ollama, ...) in the
    # background; until done, retrieval uses full text plus whatever vectors exist.
    backfill = asyncio.create_task(_startup_backfill(vectors)) if vectors else None
    yield
    if backfill:
        backfill.cancel()
    await app.state.http.aclose()
    store.close()


async def _startup_backfill(vectors: VectorIndex) -> None:
    try:
        n = await vectors.backfill()
        if n:
            log.info("embedded %d chunks with %s", n, vectors.embedder.model)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("embedding backfill failed (vector search unavailable): %s", e)


app = FastAPI(title="Tadasu", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(sources_router)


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
