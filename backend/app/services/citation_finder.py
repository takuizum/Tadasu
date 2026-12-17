"""Find papers to cite for a sentence without a citation, when the user asks for it.

1. The same search as for checking, but over more passages, picks the closest papers
   (Retriever.closest_papers).
2. Each of them is searched again by itself and judged like a cited paper.
Being about the same subject is not enough to be cited, so only papers the verdict is about are
returned, including those that contradict the sentence. Papers without a citation key are left
out: there would be nothing to write into the text.

Clusters of papers were tried as well and did not help (eval/README.md, eval/citation.py).
"""

from __future__ import annotations

import asyncio

from app.schemas import (
    CitationSearchRequest,
    CitationSearchResponse,
    CitationSuggestion,
    Claim,
    VerificationResult,
    VerificationStatus,
)
from app.services.retriever import Retriever
from app.services.verifier import Verifier

MAX_PAPERS = 3  # each one is an LLM call

_ORDER = [
    VerificationStatus.SUPPORTED,
    VerificationStatus.PARTIALLY_SUPPORTED,
    VerificationStatus.CONTRADICTED,
]


class CitationFinder:
    def __init__(self, retriever: Retriever, verifier: Verifier, max_concurrency: int) -> None:
        self.retriever = retriever
        self.verifier = verifier
        self._slots = asyncio.Semaphore(max_concurrency)

    async def find(self, req: CitationSearchRequest) -> CitationSearchResponse:
        if self.verifier.llm is None and self.verifier.light_llm is None:
            return CitationSearchResponse(message="照合に使う LLM が設定されていません。")
        claim = Claim(id="cite", segment_hash="", start=0, end=len(req.text), text=req.text)
        papers = await self.retriever.closest_papers(claim, req.context, MAX_PAPERS)
        results = await asyncio.gather(*(self._judge(claim, key, req.context) for key, _ in papers))
        found = [
            CitationSuggestion(
                citation_key=key,
                title=title,
                status=r.status,
                probability=r.probability,
                rationale=r.rationale,
                needs_review=r.needs_review,
                evidence=r.evidence[: r.used_evidence] or r.evidence[:1],
            )
            for (key, title), r in zip(papers, results, strict=True)
            if r.status in _ORDER
        ]
        found.sort(key=lambda c: _ORDER.index(c.status))  # stable: the closest first
        return CitationSearchResponse(
            candidates=found,
            checked=sum(r.unverified_reason != "error" for r in results),
            message=next((r.error for r in results if r.error), None),
        )

    async def _judge(self, claim: Claim, key: str, context: str | None) -> VerificationResult:
        async with self._slots:
            cited = claim.model_copy(update={"citation_keys": [key]})
            evidence = await self.retriever.retrieve(cited, context)
            # Judged without the key: the author has not said that this paper is the source
            return await self.verifier.verify(claim, evidence, context)
