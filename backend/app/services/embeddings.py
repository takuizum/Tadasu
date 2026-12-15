"""Embeddings for vector search (Ollama `/api/embed`, runs locally).

`VectorIndex` ties an embedder to the store: it sizes `chunks_vec` for the model
(`prepare`), embeds chunks that have no vector yet (`backfill`, safe to call any time and
from several places), and embeds search queries. Retrieval only uses vectors when the stored
vectors were made by the configured model (`ready`); otherwise it falls back to full text.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Literal, Protocol

import httpx

from app.config import Settings
from app.db.sqlite_store import SqliteStore

log = logging.getLogger(__name__)

BATCH_SIZE = 32
RETRY_SECONDS = 30

# Retrieval with qwen3-embedding is better with this in front of the query
QWEN3_QUERY_PREFIX = (
    "Instruct: Given a claim from a paper, retrieve passages that support or refute it\nQuery: "
)


class Embedder(Protocol):
    model: str

    async def embed(
        self, texts: list[str], kind: Literal["query", "document"]
    ) -> list[list[float]]: ...


class OllamaEmbedder:
    def __init__(
        self,
        model: str,
        client: httpx.AsyncClient,
        query_prefix: str = "",
        document_prefix: str = "",
    ) -> None:
        self.model = model
        self.client = client
        # Some models expect an instruction before queries (e.g. qwen3-embedding, e5)
        self.prefix = {"query": query_prefix, "document": document_prefix}

    async def embed(
        self, texts: list[str], kind: Literal["query", "document"]
    ) -> list[list[float]]:
        r = await self.client.post(
            "/api/embed",
            json={"model": self.model, "input": [self.prefix[kind] + t for t in texts]},
        )
        r.raise_for_status()
        vectors = r.json()["embeddings"]
        if len(vectors) != len(texts):
            raise RuntimeError(f"expected {len(texts)} embeddings, got {len(vectors)}")
        return vectors


def query_prefix(settings: Settings) -> str:
    if settings.embedding_query_prefix is not None:
        return settings.embedding_query_prefix
    is_qwen3 = (settings.embedding_model or "").startswith("qwen3-embedding")
    return QWEN3_QUERY_PREFIX if is_qwen3 else ""


def make_embedder(settings: Settings) -> Embedder | None:
    if settings.embedding_provider == "none" or not settings.embedding_model:
        return None
    client = httpx.AsyncClient(
        base_url=settings.ollama_base_url, timeout=settings.llm_timeout_seconds
    )
    return OllamaEmbedder(
        settings.embedding_model,
        client,
        query_prefix=query_prefix(settings),
        document_prefix=settings.embedding_document_prefix,
    )


class VectorIndex:
    def __init__(self, store: SqliteStore, embedder: Embedder) -> None:
        self.store = store
        self.embedder = embedder
        self._lock: asyncio.Lock | None = None  # created lazily, inside the running loop

    @property
    def ready(self) -> bool:
        return self.store.vec_model == self.embedder.model

    async def prepare(self) -> None:
        """Size chunks_vec for the model (probes the dimension with one embedding call)."""
        if self.ready:
            return
        [probe] = await self.embedder.embed(["dimension probe"], "document")
        if await asyncio.to_thread(self.store.configure_vec, self.embedder.model, len(probe)):
            log.info("vector table created for %s (dim=%d)", self.embedder.model, len(probe))

    async def backfill(self, on_progress: Callable[[int, int], None] | None = None) -> int:
        """Embed every chunk that has no vector yet. Returns how many were embedded."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:  # one backfill at a time; later callers find little left
            await self.prepare()
            embedded = 0
            while items := await asyncio.to_thread(self.store.chunks_missing_embedding, BATCH_SIZE):
                vectors = await self.embedder.embed([t for _, t in items], "document")
                await asyncio.to_thread(
                    self.store.set_embeddings,
                    [(i, v) for (i, _), v in zip(items, vectors, strict=True)],
                )
                embedded += len(items)
                if on_progress:
                    on_progress(*self.store.embedding_counts())
            return embedded

    async def embed_query(self, text: str) -> list[float]:
        [vector] = await self.embedder.embed([text], "query")
        return vector


def make_vector_index(store: SqliteStore, settings: Settings) -> VectorIndex | None:
    embedder = make_embedder(settings)
    if embedder is None:
        return None
    if not store.vec_available:
        log.warning("sqlite-vec could not be loaded: vector search is disabled")
        return None
    return VectorIndex(store, embedder)


async def backfill_in_background(vectors: VectorIndex) -> None:
    """`backfill` for fire-and-forget tasks: until it succeeds, search is full text only.

    Retries, so vector search starts by itself once Ollama is started or the model pulled.
    """
    warned = False
    while True:
        try:
            n = await vectors.backfill()
            if n:
                log.info("embedded %d chunks with %s", n, vectors.embedder.model)
            return
        except Exception as e:
            if not warned:
                log.warning("embedding failed, full-text search only until it works: %s", e)
                warned = True
        await asyncio.sleep(RETRY_SECONDS)
