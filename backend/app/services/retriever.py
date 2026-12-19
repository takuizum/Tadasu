"""Gather evidence for a claim from the local index and web/scholarly search, in parallel.

Local search is hybrid: full-text (FTS5 trigram, exact wording) and, when an embedding model
is configured and its vectors are built, vector search (meaning; also Japanese text against
English papers). The two rankings are merged with Reciprocal Rank Fusion.
Vector search also runs with the sentence before the claim in front, for claims like "this drug
...". It is an extra ranking, not a replacement: after a change of topic, the added sentence
alone would pull the search away (measured in eval/README.md).
A claim with citations is checked against the cited papers only: nothing else in the library and
no web search, because the question is whether *those* papers say it. If none of them has been
loaded, the claim is not checked (missing_citations). Claims without citations use everything.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from app.config import Settings
from app.db.sqlite_store import ChunkHit, SqliteStore
from app.schemas import Claim, Evidence
from app.services.claim_extractor import without_citations
from app.services.embeddings import VectorIndex
from app.services.paperpile_api import view_url
from app.services.reranker import Reranker

log = logging.getLogger(__name__)

# Whole chunks (indexer.CHUNK_CHARS) go to the verifier: the matching passage is often not
# at the start of a chunk, especially for vector hits.
_SNIPPET_CHARS = 1200
# With no evidence at all, vector hits this much below vector_min_similarity are used after all:
# a wrong claim left without evidence is never questioned
_RELAX_SIMILARITY = 0.1
_RELAXED_LIMIT = 3
# High-similarity vector hits (>= vector_min_similarity + this margin) are protected from
# being completely dropped by the cross-encoder reranker, which scores contradicting evidence low.
_RERANK_PROTECT_MARGIN = 0.15
# Passages per ranking when choosing papers to cite: one long paper can take many places
_PAPER_SEARCH_PASSAGES = 100
_RRF_K = 60  # standard Reciprocal Rank Fusion constant
_MAX_CHUNKS_PER_UNCITED_PAPER = 2


def _diversify_by_paper(
    hits: list[ChunkHit], limit: int, max_per_paper: int = _MAX_CHUNKS_PER_UNCITED_PAPER
) -> list[ChunkHit]:
    """Keep at most `max_per_paper` chunks per paper first so one long paper cannot crowd out
    others; backfill from overflow if fewer than `limit` chunks exist across distinct papers."""
    picked: list[ChunkHit] = []
    overflow: list[ChunkHit] = []
    counts: dict[int, int] = {}
    for h in hits:
        n = counts.get(h.paper_id, 0)
        if n < max_per_paper:
            picked.append(h)
            counts[h.paper_id] = n + 1
            if len(picked) == limit:
                return picked
        else:
            overflow.append(h)
    return (picked + overflow)[:limit]


def query_text(claim: Claim) -> str:
    return without_citations(claim.text)


def _with_context(claim: Claim, context: str | None) -> list[str]:
    """The claim alone and, when there is a sentence before it, both together."""
    q = query_text(claim)
    before = without_citations(context or "")
    return [q, f"{before} {q}"] if before else [q]


def _pdf_url(hit: ChunkHit) -> str | None:
    if hit.kind not in ("paperpile", "pdf") or not hit.path or hit.path.startswith("bib:"):
        return None
    if url := view_url(hit.path, hit.page):
        return url
    base = f"/api/papers/{hit.paper_id}/pdf"
    return f"{base}#page={hit.page}" if hit.page > 0 else base


def _evidence(h: ChunkHit) -> Evidence:
    return Evidence(
        source="local",
        title=f"{h.title} (p.{h.page})" if h.page else h.title,
        snippet=h.text[:_SNIPPET_CHARS],
        url=h.url,
        pdf_url=_pdf_url(h),
        citation_key=h.citation_key,
        score=h.score,
    )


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
    """At most `limit` items, in the same order, taken evenly from each cited paper (or from the
    library and the web), so that the first citation cannot crowd out the others."""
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

    def missing_citations(self, claim: Claim) -> list[str]:
        """Cited keys without any text to check against: not loaded, or mistyped."""
        return [k for k in claim.citation_keys if not self.store.get_fallback_chunks(k, limit=1)]

    async def _embed(self, queries: list[str]) -> list[list[float]]:
        if self.vectors and self.vectors.ready:
            try:
                return await self.vectors.embed_queries(queries)
            except Exception as e:  # embedding server down: full-text search still works
                log.warning("query embedding failed, using full-text only: %s", e)
        return []

    async def closest_papers(
        self, claim: Claim, context: str | None, limit: int
    ) -> list[tuple[str, str]]:
        """(citation key, title) of the papers with the passages closest to the claim.

        A paper counts by its best passage only, so that long papers get no advantage.
        """
        query_vecs = await self._embed(_with_context(claim, context))
        hits = await asyncio.to_thread(
            self._ranked, query_text(claim), query_vecs, None, _PAPER_SEARCH_PASSAGES
        )
        papers: dict[str, str] = {}
        for h in hits:
            if h.citation_key:
                papers.setdefault(h.citation_key, h.title)
        return list(papers.items())[:limit]

    async def retrieve(self, claim: Claim, context: str | None = None) -> list[Evidence]:
        """`context`: the sentence before the claim. It is never sent to the web search."""
        queries = _with_context(claim, context)
        query_vecs = await self._embed(queries)
        local, web = await asyncio.gather(
            asyncio.to_thread(self._search_local, claim, query_vecs),
            self._search_web(claim),
            return_exceptions=True,
        )
        evidence: list[Evidence] = []
        protected: set[int] = set()
        if isinstance(local, BaseException):
            log.warning("local search failed: %s", local)
        else:
            local_ev, protected = local
            evidence.extend(local_ev)
        if isinstance(web, BaseException):
            log.warning("web search failed: %s", web)
        else:
            evidence.extend(web)
        nothing = not evidence and not isinstance(local, BaseException)
        if nothing and query_vecs and not claim.citation_keys:
            evidence = await asyncio.to_thread(self._search_relaxed, query_vecs)
        if self.reranker and evidence:
            evidence = await self._rerank(claim, queries, evidence, protected)
        return cap_evidence(evidence, claim.citation_keys, self.settings.max_evidence)

    async def _rerank(
        self,
        claim: Claim,
        queries: list[str],
        evidence: list[Evidence],
        protected: set[int] = frozenset(),  # type: ignore[assignment]
    ) -> list[Evidence]:
        """Drop evidence the cross-encoder judges unrelated; best first.

        The best passage of each cited paper is always kept: the author says it is relevant,
        and one that contradicts the claim scores low exactly when it matters most.
        For uncited claims, the best high-similarity vector hit (if any) is also protected so
        contradicting evidence is not silently dropped.
        """
        try:
            snippets = [e.snippet for e in evidence]
            # Best of both readings, so that the context can only keep evidence, not drop it
            per_query = [await self.reranker.score(q, snippets) for q in queries]
            scores = [max(s) for s in zip(*per_query, strict=True)]
        except Exception as e:  # model missing or broken: keep the unfiltered evidence
            log.warning("reranking failed, evidence not filtered: %s", e)
            return evidence
        cited = set(claim.citation_keys)
        best = {
            key: max((s for ev, s in zip(evidence, scores, strict=True) if ev.citation_key == key))
            for key in cited & {ev.citation_key for ev in evidence}
        }
        keep_idx = {
            i
            for i, (ev, s) in enumerate(zip(evidence, scores, strict=True))
            if s >= self.settings.reranker_min_score or s == best.get(ev.citation_key)
        }
        if protected and not (keep_idx & protected):
            best_protected = max(protected, key=lambda i: scores[i])
            keep_idx.add(best_protected)
        kept = [
            evidence[i].model_copy(update={"score": round(scores[i], 3)}) for i in sorted(keep_idx)
        ]
        kept.sort(key=lambda ev: -ev.score)
        return kept

    # ---- local ----------------------------------------------------------------------------

    def _ranked(
        self,
        q: str,
        query_vecs: list[list[float]],
        key: str | None,
        limit: int | None = None,
        high_vec_ids: set[int] | None = None,
    ) -> list[ChunkHit]:
        limit = limit or self.settings.evidence_per_source
        pool = min(max(limit * 6, 30), max(limit * 2, 100))
        rankings = [self.store.search_fts(q, limit=pool, citation_key=key)]
        min_sim = self.settings.vector_min_similarity
        protect_sim = min_sim + _RERANK_PROTECT_MARGIN
        for query_vec in query_vecs:
            vec_hits = [
                h
                for h in self.store.search_vec(query_vec, limit=pool, citation_key=key)
                if h.score >= min_sim
            ]
            if high_vec_ids is not None:
                high_vec_ids.update(h.chunk_id for h in vec_hits if h.score >= protect_sim)
            rankings.append(vec_hits)
        return fuse(rankings, limit)

    def _search_relaxed(self, query_vecs: list[list[float]]) -> list[Evidence]:
        min_sim = self.settings.vector_min_similarity - _RELAX_SIMILARITY
        rankings = [
            [h for h in self.store.search_vec(v, limit=_RELAXED_LIMIT) if h.score >= min_sim]
            for v in query_vecs
        ]
        return [_evidence(h) for h in fuse(rankings, _RELAXED_LIMIT)]

    def _search_local(
        self, claim: Claim, query_vecs: list[list[float]]
    ) -> tuple[list[Evidence], set[int]]:
        q = query_text(claim)
        limit = self.settings.evidence_per_source
        if not claim.citation_keys:
            high_vec_ids: set[int] = set()
            ranked = self._ranked(
                q, query_vecs, None, limit=max(limit * 3, 15), high_vec_ids=high_vec_ids
            )
            chosen = _diversify_by_paper(ranked, limit)
            protected = {i for i, h in enumerate(chosen) if h.chunk_id in high_vec_ids}
            return [_evidence(h) for h in chosen], protected
        hits: dict[int, ChunkHit] = {}
        fallback_target = min(2, limit)
        for key in claim.citation_keys:
            # A Japanese claim shares no words with the English paper it cites: without a hit
            # (or with only a single FTS-only hit when vectors are off), include the paper's
            # abstract / opening chunks as fallback.
            key_hits = self._ranked(q, query_vecs, key)
            if not key_hits or (not query_vecs and len(key_hits) < fallback_target):
                existing = {h.chunk_id for h in key_hits}
                for fb in self.store.get_fallback_chunks(key, limit=fallback_target):
                    if fb.chunk_id not in existing and len(key_hits) < fallback_target:
                        key_hits.append(fb)
                        existing.add(fb.chunk_id)
            for h in key_hits:
                hits.setdefault(h.chunk_id, h)
        return [_evidence(h) for h in hits.values()], set()

    # ---- web ------------------------------------------------------------------------------

    async def _search_web(self, claim: Claim) -> list[Evidence]:
        return [] if claim.citation_keys else await self.search_web(query_text(claim))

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
        limit = self.settings.evidence_per_source
        r = await client.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={
                "query": q[:300],
                "limit": limit * 2,
                "fields": "title,abstract,tldr,url,year",
            },
            headers=headers,
        )
        r.raise_for_status()
        out: list[Evidence] = []
        for p in r.json().get("data", []):
            tldr = p.get("tldr")
            tldr_text = tldr.get("text") if isinstance(tldr, dict) else ""
            snippet = (p.get("abstract") or tldr_text or "").strip()
            if not snippet:
                continue
            out.append(
                Evidence(
                    source="web",
                    title=f"{p.get('title', '')} ({p.get('year') or 'n.d.'})",
                    snippet=snippet[:_SNIPPET_CHARS],
                    url=p.get("url"),
                )
            )
            if len(out) >= limit:
                break
        return out
