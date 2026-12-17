"""Builds the services that depend on `Settings`, at startup and again when settings change."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.config import Settings
from app.routes_papers import follow_paperpile_api, paperpile_configured, watch_paperpile
from app.services.citation_finder import CitationFinder
from app.services.embeddings import backfill_in_background, make_vector_index
from app.services.nli import NliChecker, make_nli, nli_needed
from app.services.pipeline import Pipeline
from app.services.reranker import FastEmbedReranker, make_reranker
from app.services.retriever import Retriever
from app.services.rewriter import Rewriter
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
    nli: NliChecker | None = getattr(state, "nli", None)
    if old is None or (nli_needed(old), old.reranker_cache_dir) != (
        nli_needed(settings),
        settings.reranker_cache_dir,
    ):
        nli = make_nli(settings)
    vectors = make_vector_index(store, settings)
    pipeline = Pipeline(
        Retriever(store, settings, vectors, reranker, state.http),
        Verifier(settings, store=store, nli=nli),
        settings.max_concurrent_claims,
    )
    state.settings = settings
    state.reranker = reranker
    state.nli = nli
    state.vectors = vectors
    state.pipeline = pipeline
    state.rewriter = Rewriter(pipeline.verifier)
    state.citation_finder = CitationFinder(
        pipeline.retriever, pipeline.verifier, settings.max_concurrent_claims
    )

    # Embed chunks indexed without vectors (new model, CLI run without Ollama, ...) in the
    # background; until done, retrieval uses full text plus whatever vectors exist.
    # A Paperpile sync adds its own embedding task here.
    background: set[asyncio.Task[None]] = set()
    state.background = background
    if vectors:
        background.add(asyncio.create_task(backfill_in_background(vectors)))
    # Load (and on first run, download) the models now rather than on the first check
    if reranker:
        background.add(asyncio.create_task(_warm_up(reranker, "evidence not filtered")))
    if nli:
        background.add(asyncio.create_task(_warm_up(nli, "no second opinion on verdicts")))
    if settings.paperpile_api_key:
        background.add(asyncio.create_task(follow_paperpile_api(state)))
    elif settings.paperpile_auto_sync and paperpile_configured(settings):
        background.add(asyncio.create_task(watch_paperpile(state, asyncio.Event())))


async def stop_background(state: Any) -> None:
    tasks = list(state.background)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _warm_up(model: FastEmbedReranker | NliChecker, effect: str) -> None:
    try:
        await model.warm_up()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("%s could not be loaded (%s): %s", type(model).__name__, effect, e)
