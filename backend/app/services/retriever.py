"""Gather evidence for a claim from the local paper index and web/scholarly search, in parallel.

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

log = logging.getLogger(__name__)

_CITATION_MARKUP_RE = re.compile(
    r"\[[^\]]*@[^\]]*\]"  # Pandoc [@key]
    r"|\\[a-zA-Z]*cite[a-zA-Z]*\*?(\[[^\]]*\])*\{[^}]*\}"  # LaTeX \cite{key}
)
_SNIPPET_CHARS = 800


def query_text(claim: Claim) -> str:
    return _CITATION_MARKUP_RE.sub("", claim.text).strip()


def _pdf_url(hit: ChunkHit) -> str | None:
    if hit.kind not in ("paperpile", "pdf") or not hit.path or hit.path.startswith("bib:"):
        return None
    base = f"/api/papers/{hit.paper_id}/pdf"
    return f"{base}#page={hit.page}" if hit.page > 0 else base


class Retriever:
    def __init__(
        self, store: SqliteStore, settings: Settings, http: httpx.AsyncClient | None = None
    ) -> None:
        self.store = store
        self.settings = settings
        self.http = http

    async def retrieve(self, claim: Claim) -> list[Evidence]:
        local, web = await asyncio.gather(
            asyncio.to_thread(self._search_local, claim),
            self._search_web(claim),
            return_exceptions=True,
        )
        evidence: list[Evidence] = []
        for name, result in (("local", local), ("web", web)):
            if isinstance(result, BaseException):
                log.warning("%s search failed: %s", name, result)
            else:
                evidence.extend(result)
        return evidence

    # ---- local ----------------------------------------------------------------------------

    def _search_local(self, claim: Claim) -> list[Evidence]:
        q = query_text(claim)
        limit = self.settings.evidence_per_source
        hits: list[ChunkHit] = []
        seen: set[int] = set()
        for key in claim.citation_keys:
            key_hits = self.store.search_fts(q, limit=limit, citation_key=key)
            if not key_hits:
                key_hits = self.store.get_fallback_chunks(key, limit=min(2, limit))
            for h in key_hits:
                if h.chunk_id not in seen:
                    hits.append(h)
                    seen.add(h.chunk_id)
        for h in self.store.search_fts(q, limit=limit):
            if h.chunk_id not in seen:
                hits.append(h)
                seen.add(h.chunk_id)
        # TODO: merge with store.search_vec once an embedding model is configured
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
        provider = self.settings.search_provider
        if provider == "none":
            return []
        if self.http is not None:
            return await self._dispatch_web(self.http, provider, query_text(claim))
        async with httpx.AsyncClient(timeout=15) as client:
            return await self._dispatch_web(client, provider, query_text(claim))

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
