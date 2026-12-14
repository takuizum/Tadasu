"""Local text embedding clients for sqlite-vec hybrid retrieval.

Providers:
- `ollama`: calls Ollama `/api/embed` (works out of the box with models like `bge-m3` or
  `nomic-embed-text`).
- `fastembed`: runs ONNX models on CPU via `fastembed` (`uv sync --extra embed`), e.g.
  `intfloat/multilingual-e5-small` (384d) or `intfloat/multilingual-e5-base` (768d).

Methods are synchronous because both indexing and local retrieval run in worker threads
(`asyncio.to_thread`).
"""

from __future__ import annotations

from typing import Protocol

import httpx

from app.config import Settings

_BATCH_SIZE = 64


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


def _is_e5(model: str) -> bool:
    return "e5" in model.lower()


class OllamaEmbedder:
    def __init__(self, model: str, client: httpx.Client) -> None:
        self.model = model
        self.client = client
        self._e5 = _is_e5(model)

    def _embed_batch(self, inputs: list[str]) -> list[list[float]]:
        if not inputs:
            return []
        out: list[list[float]] = []
        for i in range(0, len(inputs), _BATCH_SIZE):
            batch = inputs[i : i + _BATCH_SIZE]
            r = self.client.post("/api/embed", json={"model": self.model, "input": batch})
            r.raise_for_status()
            vecs = r.json().get("embeddings")
            if not isinstance(vecs, list) or len(vecs) != len(batch):
                raise EmbeddingError(
                    f"unexpected /api/embed response for {self.model} (got {type(vecs).__name__})"
                )
            out.extend(vecs)
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        inputs = [f"passage: {t}" for t in texts] if self._e5 else texts
        return self._embed_batch(inputs)

    def embed_query(self, text: str) -> list[float]:
        q = f"query: {text}" if self._e5 else text
        return self._embed_batch([q])[0]


class FastEmbedder:
    def __init__(self, model: str) -> None:
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]
        except ImportError as e:
            raise RuntimeError(
                "fastembed が未インストールです。"
                "`cd backend && uv sync --extra embed` を実行してください。"
            ) from e
        self.model = model
        self._engine = TextEmbedding(model_name=model)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [vec.tolist() for vec in self._engine.passage_embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        vec = next(iter(self._engine.query_embed([text])))
        return vec.tolist()


def make_embedder(settings: Settings, client: httpx.Client | None = None) -> Embedder | None:
    if settings.embedding_provider == "none" or not settings.embedding_model:
        return None
    if settings.embedding_provider == "ollama":
        http = client or httpx.Client(
            base_url=settings.ollama_base_url, timeout=settings.llm_timeout_seconds
        )
        return OllamaEmbedder(settings.embedding_model, http)
    if settings.embedding_provider == "fastembed":
        return FastEmbedder(settings.embedding_model)
    raise ValueError(f"unknown embedding provider: {settings.embedding_provider}")
