"""Builds the services that depend on `Settings`, at startup and again when settings change."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.config import Settings
from app.routes_papers import watch_paperpile
from app.services.embeddings import backfill_in_background, make_vector_index
from app.services.pipeline import Pipeline
from app.services.reranker import FastEmbedReranker, make_reranker
from app.services.retriever import Retriever
from app.services.verifier import Verifier

log = logging.getLogger(__name__)


def start_services(state: Any, settings: Settings) -> None:
    """(Re)build the pipeline and background tasks on `app.state`.

    `state.store` and `state.http` must exist. A check that is already streaming keeps the
    pipeline it started with.
    """
    store = state.store
    old: Settings | None = getattr(state, "settings", None)
    reranker: FastEmbedReranker | None = getattr(state, "reranker", None)
    # Loading the reranker takes seconds and about 1 GB: keep it unless it changed
    if old is None or (old.reranker_model, old.reranker_cache_dir) != (
        settings.reranker_model,
        settings.reranker_cache_dir,
    ):
        reranker = make_reranker(settings)
    vectors = make_vector_index(store, settings)
    pipeline = Pipeline(
        Retriever(store, settings, vectors, reranker, state.http),
        Verifier(settings, store=store),
        settings.max_concurrent_claims,
    )
    state.settings = settings
    state.reranker = reranker
    state.vectors = vectors
    state.pipeline = pipeline

    # Embed chunks indexed without vectors (new model, CLI run without Ollama, ...) in the
    # background; until done, retrieval uses full text plus whatever vectors exist.
    # A Paperpile sync adds its own embedding task here.
    background: set[asyncio.Task[None]] = set()
    state.background = background
    if vectors:
        background.add(asyncio.create_task(backfill_in_background(vectors)))
    # Load (and on first run, download) the reranker now rather than on the first check
    if reranker:
        background.add(asyncio.create_task(_warm_up_reranker(reranker)))
    if settings.paperpile_auto_sync and (
        settings.paperpile_dir or settings.paperpile_bib or settings.paperpile_bib_url
    ):
        background.add(asyncio.create_task(watch_paperpile(state, asyncio.Event())))


async def stop_background(state: Any) -> None:
    tasks = list(state.background)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _warm_up_reranker(reranker: FastEmbedReranker) -> None:
    try:
        await reranker.warm_up()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("reranker could not be loaded (evidence not filtered): %s", e)
