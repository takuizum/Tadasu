"""Claim extraction → retrieval → verification, yielding results in completion order."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Collection

from app.schemas import Claim, Segment, VerificationResult
from app.services.claim_extractor import extract_claims, previous_sentence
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
        # For a forced span, the paragraph around it
        paragraphs = {seg.hash: seg.context or seg.text for seg in segments}
        sem = asyncio.Semaphore(self.max_concurrency)
        queue: asyncio.Queue[VerificationResult | BaseException | None] = asyncio.Queue()

        async def check(claim: Claim) -> None:
            try:
                async with sem:
                    # The store is synchronous and locked, like the search in the retriever
                    missing = await asyncio.to_thread(self.retriever.missing_citations, claim)
                    if missing and len(missing) == len(claim.citation_keys):
                        await queue.put(self.verifier.citations_not_loaded(claim))
                        return
                    context = previous_sentence(claim, paragraphs.get(claim.segment_hash))
                    evidence = await self.retriever.retrieve(claim, context)
                    async for res in self.verifier.verify_stream(claim, evidence, context):
                        res.missing_citations = missing
                        res.context = context
                        await queue.put(res)
            except BaseException as e:
                await queue.put(e)
            finally:
                await queue.put(None)

        tasks = [asyncio.create_task(check(c)) for c in claims]
        remaining = len(tasks)
        try:
            while remaining > 0:
                item = await queue.get()
                if item is None:
                    remaining -= 1
                elif isinstance(item, BaseException):
                    raise item
                else:
                    yield item
        finally:
            # Client disconnected or a new check superseded this one
            for t in tasks:
                t.cancel()
