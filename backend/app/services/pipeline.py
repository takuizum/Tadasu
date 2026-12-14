"""Claim extraction → retrieval → verification, yielding results in completion order."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from app.schemas import Claim, Segment, VerificationResult
from app.services.claim_extractor import extract_claims
from app.services.retriever import Retriever
from app.services.verifier import Verifier


class Pipeline:
    def __init__(self, retriever: Retriever, verifier: Verifier, max_concurrency: int) -> None:
        self.retriever = retriever
        self.verifier = verifier
        self.max_concurrency = max_concurrency

    async def run(self, segments: list[Segment]) -> AsyncIterator[VerificationResult]:
        claims = [c for seg in segments for c in extract_claims(seg)]
        if not claims:
            return
        context = {seg.hash: seg.text for seg in segments}  # paragraph given to the verifier
        sem = asyncio.Semaphore(self.max_concurrency)
        queue: asyncio.Queue[VerificationResult | BaseException | None] = asyncio.Queue()

        async def check(claim: Claim) -> None:
            try:
                async with sem:
                    evidence = await self.retriever.retrieve(claim)
                    async for res in self.verifier.verify_stream(
                        claim, evidence, context.get(claim.segment_hash)
                    ):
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
