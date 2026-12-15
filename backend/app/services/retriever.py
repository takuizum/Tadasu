"""Gather evidence for a claim from the local index and web/scholarly search, in parallel.

Local search is hybrid: full-text (FTS5 trigram, exact wording) and, when an embedding model
is configured and its vectors are built, vector search (meaning; also Japanese text against
English papers). The two rankings are merged with Reciprocal Rank Fusion.
Papers matching the claim's citation keys are searched first and listed ahead of others.
"""

from __future__ import annotations

import asyncio
import logging
import re

import httpx

from app.config import Settings
from app.db.sqlite_store import ChunkHit, SqliteStore
from app.schemas import Claim, Evidence
from app.services.embeddings import VectorIndex
from app.services.reranker import Reranker

log = logging.getLogger(__name__)

_CITATION_MARKUP_RE = re.compile(
    r"\[[^\]]*@[^\]]*\]"  # Pandoc [@key]
    r"|\\[a-zA-Z]*cite[a-zA-Z]*\*?(\[[^\]]*\])*\{[^}]*\}"  # LaTeX \cite{key}
)
# Whole chunks (indexer.CHUNK_CHARS) go to the verifier: the matching passage is often not
# at the start of a chunk, especially for vector hits.
_SNIPPET_CHARS = 1200
_RRF_K = 60  # standard Reciprocal Rank Fusion constant


def query_text(claim: Claim) -> str:
    return _CITATION_MARKUP_RE.sub("", claim.text).strip()


def _pdf_url(hit: ChunkHit) -> str | None:
    if hit.kind not in ("paperpile", "pdf") or not hit.path or hit.path.startswith("bib:"):
        return None
    base = f"/api/papers/{hit.paper_id}/pdf"
    return f"{base}#page={hit.page}" if hit.page > 0 else base


def fuse(rankings: list[list[ChunkHit]], limit: int) -> list[ChunkHit]:
    """Reciprocal Rank Fusion: a chunk ranked high by either method, or by both, wins."""
    scores: dict[int, float] = {}
    hits: dict[int, ChunkHit] = {}
    for ranking in rankings:
        for rank, h in enumerate(ranking):
            scores[h.chunk_id] = scores.get(h.chunk_id, 0.0) + 1.0 / (_RRF_K + rank + 1)
            hits.setdefault(h.chunk_id, h)
    ordered = sorted(scores, key=lambda i: scores[i], reverse=True)[:limit]
    out = []
    for i in ordered:
        h = hits[i]
        h.score = scores[i]
        out.append(h)
    return out


def cap_evidence(evidence: list[Evidence], cited: list[str], limit: int) -> list[Evidence]:
    """At most `limit` items, in the same order, taken evenly from each cited paper, the rest
    of the library and the web, so that the first citation cannot crowd out the others."""
    taken: dict[str, int] = {}
    turn: list[int] = []  # 0 = best of its group, 1 = second best, ...
    for ev in evidence:
        group = f"cited:{ev.citation_key}" if ev.citation_key in cited else ev.source
        turn.append(taken.get(group, 0))
        taken[group] = turn[-1] + 1
    keep = set(sorted(range(len(evidence)), key=lambda i: turn[i])[:limit])
    return [ev for i, ev in enumerate(evidence) if i in keep]


class Retriever:
    def __init__(
        self,
        store: SqliteStore,
        settings: Settings,
        vectors: VectorIndex | None = None,
        reranker: Reranker | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.vectors = vectors
        self.reranker = reranker
        self.http = http

    async def retrieve(self, claim: Claim) -> list[Evidence]:
        query_vec = None
        if self.vectors and self.vectors.ready:
            try:
                query_vec = await self.vectors.embed_query(query_text(claim))
            except Exception as e:  # embedding server down: full-text search still works
                log.warning("query embedding failed, using full-text only: %s", e)
        local, web = await asyncio.gather(
            asyncio.to_thread(self._search_local, claim, query_vec),
            self._search_web(claim),
            return_exceptions=True,
        )
        evidence: list[Evidence] = []
        for name, result in (("local", local), ("web", web)):
            if isinstance(result, BaseException):
                log.warning("%s search failed: %s", name, result)
            else:
                evidence.extend(result)
        if self.reranker and evidence:
            evidence = await self._rerank(claim, evidence)
        return cap_evidence(evidence, claim.citation_keys, self.settings.max_evidence)

    async def _rerank(self, claim: Claim, evidence: list[Evidence]) -> list[Evidence]:
        """Drop evidence the cross-encoder judges unrelated; best first, cited papers first.

        The best passage of each cited paper is always kept: the author says it is relevant,
        and one that contradicts the claim scores low exactly when it matters most.
        """
        try:
            scores = await self.reranker.score(query_text(claim), [e.snippet for e in evidence])
        except Exception as e:  # model missing or broken: keep the unfiltered evidence
            log.warning("reranking failed, evidence not filtered: %s", e)
            return evidence
        cited = set(claim.citation_keys)
        best = {
            key: max((s for ev, s in zip(evidence, scores, strict=True) if ev.citation_key == key))
            for key in cited & {ev.citation_key for ev in evidence}
        }
        kept = [
            ev.model_copy(update={"score": round(s, 3)})
            for ev, s in zip(evidence, scores, strict=True)
            if s >= self.settings.reranker_min_score or s == best.get(ev.citation_key)
        ]
        kept.sort(key=lambda ev: (ev.citation_key not in cited, -ev.score))
        return kept

    # ---- local ----------------------------------------------------------------------------

    def _ranked(self, q: str, query_vec: list[float] | None, key: str | None) -> list[ChunkHit]:
        limit = self.settings.evidence_per_source
        rankings = [self.store.search_fts(q, limit=limit * 2, citation_key=key)]
        if query_vec is not None:
            min_sim = self.settings.vector_min_similarity
            rankings.append(
                [
                    h
                    for h in self.store.search_vec(query_vec, limit=limit * 2, citation_key=key)
                    if h.score >= min_sim
                ]
            )
        return fuse(rankings, limit)

    def _search_local(self, claim: Claim, query_vec: list[float] | None = None) -> list[Evidence]:
        q = query_text(claim)
        limit = self.settings.evidence_per_source
        hits: list[ChunkHit] = []
        seen: set[int] = set()
        for key in claim.citation_keys:
            # A Japanese claim shares no words with the English paper it cites: without a hit,
            # show the verifier that paper's abstract / opening instead of nothing
            key_hits = self._ranked(q, query_vec, key) or self.store.get_fallback_chunks(
                key, limit=min(2, limit)
            )
            for h in key_hits:
                if h.chunk_id not in seen:
                    hits.append(h)
                    seen.add(h.chunk_id)
        for h in self._ranked(q, query_vec, None):
            if h.chunk_id not in seen:
                hits.append(h)
                seen.add(h.chunk_id)
        return [
            Evidence(
                source="local",
                title=f"{h.title} (p.{h.page})" if h.page else h.title,
                snippet=h.text[:_SNIPPET_CHARS],
                url=h.url,
                pdf_url=_pdf_url(h),
                citation_key=h.citation_key,
                score=h.score,
            )
            for h in hits[: limit + len(claim.citation_keys) * limit]
        ]

    # ---- web ------------------------------------------------------------------------------

    async def _search_web(self, claim: Claim) -> list[Evidence]:
        return await self.search_web(query_text(claim))

    async def search_web(self, q: str) -> list[Evidence]:
        provider = self.settings.search_provider
        if provider == "none":
            return []
        if self.http is not None:
            return await self._dispatch_web(self.http, provider, q)
        async with httpx.AsyncClient(timeout=15) as client:
            return await self._dispatch_web(client, provider, q)

    async def _dispatch_web(
        self, client: httpx.AsyncClient, provider: str, q: str
    ) -> list[Evidence]:
        if provider == "tavily":
            return await self._tavily(client, q)
        if provider == "semantic_scholar":
            return await self._semantic_scholar(client, q)
        raise ValueError(f"unknown search provider: {provider}")

    async def _tavily(self, client: httpx.AsyncClient, q: str) -> list[Evidence]:
        if not self.settings.tavily_api_key:
            raise RuntimeError("TAVILY_API_KEY is not set")
        r = await client.post(
            "https://api.tavily.com/search",
            json={"query": q, "max_results": self.settings.evidence_per_source},
            headers={"Authorization": f"Bearer {self.settings.tavily_api_key}"},
        )
        r.raise_for_status()
        return [
            Evidence(
                source="web",
                title=item.get("title") or item.get("url", ""),
                snippet=(item.get("content") or "")[:_SNIPPET_CHARS],
                url=item.get("url"),
                score=float(item.get("score") or 0.0),
            )
            for item in r.json().get("results", [])
        ]

    async def _semantic_scholar(self, client: httpx.AsyncClient, q: str) -> list[Evidence]:
        headers = {}
        if self.settings.semantic_scholar_api_key:
            headers["x-api-key"] = self.settings.semantic_scholar_api_key
        r = await client.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={
                "query": q[:300],
                "limit": self.settings.evidence_per_source,
                "fields": "title,abstract,url,year",
            },
            headers=headers,
        )
        r.raise_for_status()
        return [
            Evidence(
                source="web",
                title=f"{p.get('title', '')} ({p.get('year') or 'n.d.'})",
                snippet=(p.get("abstract") or "")[:_SNIPPET_CHARS],
                url=p.get("url"),
            )
            for p in r.json().get("data", [])
        ]
