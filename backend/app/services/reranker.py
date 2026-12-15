"""Score how relevant each evidence passage is to a claim, with a local cross-encoder.

A cross-encoder reads the claim and a passage together, so it judges relevance far better
than search scores (full text matches words, vectors only compare two separate summaries).
Retrieval uses it to drop unrelated evidence: when nothing relevant is left, the verifier
returns "unverified" without calling the LLM.

Models run with fastembed (ONNX Runtime, CPU), downloaded once from Hugging Face into
`RERANKER_CACHE_DIR`. Loading takes a while, so the server loads the model in the
background at startup (`warm_up`).
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from pathlib import Path
from typing import Protocol

from app.config import Settings

log = logging.getLogger(__name__)


class Reranker(Protocol):
    model: str

    async def score(self, query: str, passages: list[str]) -> list[float]:
        """Relevance of each passage to the query, 0-1 (higher is more relevant)."""
        ...


def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


class FastEmbedReranker:
    def __init__(self, model: str, cache_dir: Path | None = None) -> None:
        self.model = model
        self.cache_dir = cache_dir
        self._encoder = None
        self._load_lock = threading.Lock()

    def _load(self):
        with self._load_lock:  # warm_up and the first check may both try to load
            if self._encoder is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                cache = str(self.cache_dir) if self.cache_dir else None
                try:
                    # Without this, fastembed asks Hugging Face for the model's metadata on
                    # every load; once downloaded, the model should load offline.
                    self._encoder = TextCrossEncoder(
                        self.model, cache_dir=cache, local_files_only=True
                    )
                except Exception:
                    log.info("downloading reranker model %s", self.model)
                    self._encoder = TextCrossEncoder(self.model, cache_dir=cache)
                log.info("reranker loaded: %s", self.model)
            return self._encoder

    def _score(self, query: str, passages: list[str]) -> list[float]:
        logits = self._load().rerank(query, passages)
        return [sigmoid(float(x)) for x in logits]

    async def score(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        return await asyncio.to_thread(self._score, query, passages)

    async def warm_up(self) -> None:
        await asyncio.to_thread(self._load)


def make_reranker(settings: Settings) -> FastEmbedReranker | None:
    if not settings.reranker_model:
        return None
    return FastEmbedReranker(settings.reranker_model, settings.reranker_cache_dir)
