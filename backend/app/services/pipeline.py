"""Claim extraction → retrieval → verification, yielding results in completion order."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Collection

from app.schemas import Claim, Segment, VerificationResult
from app.services.claim_extractor import extract_claims
from app.services.retriever import Retriever
from app.services.verifier import Verifier


class Pipeline:
    def __init__(self, retriever: Retriever, verifier: Verifier, max_concurrency: int) -> None:
        self.retriever = retriever
        self.verifier = verifier
        self.max_concurrency = max_concurrency

    async def run(
        self, segments: list[Segment], skip: Collection[str] = ()
    ) -> AsyncIterator[VerificationResult]:
        approved = {t.strip() for t in skip}
        claims = [
            c for seg in segments for c in extract_claims(seg) if c.text.strip() not in approved
        ]
        if not claims:
            return
        # Paragraph given to the verifier (for a forced span, the paragraph around it)
        context = {seg.hash: seg.context or seg.text for seg in segments}
        sem = asyncio.Semaphore(self.max_concurrency)

        async def check(claim: Claim) -> VerificationResult:
            async with sem:
                evidence = await self.retriever.retrieve(claim)
                return await self.verifier.verify(claim, evidence, context.get(claim.segment_hash))

        tasks = [asyncio.create_task(check(c)) for c in claims]
        try:
            for fut in asyncio.as_completed(tasks):
                yield await fut
        finally:
            # Client disconnected or a new check superseded this one
            for t in tasks:
                t.cancel()
