"""Judge a claim against retrieved evidence and propose a rewrite.

TODO: call the strict LLM (Settings.strict_llm_model) with structured output, using
`VerdictOutput.model_json_schema()` as the response schema. Until then this returns
UNVERIFIED with the retrieved evidence attached so the UI pipeline can be exercised end to end.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.config import Settings
from app.schemas import Claim, Evidence, VerificationResult, VerificationStatus


class VerdictOutput(BaseModel):
    """What the strict LLM must return (structured output schema)."""

    status: VerificationStatus
    rewrite_priority: int = Field(ge=0, le=3)
    rationale: str
    supporting_evidence_indices: list[int] = Field(default_factory=list)
    suggestion: str | None = None


class Verifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def verify(self, claim: Claim, evidence: list[Evidence]) -> VerificationResult:
        if self.settings.strict_llm_model:
            raise NotImplementedError("LLM verification is not implemented yet")
        rationale = (
            f"{len(evidence)} 件の候補根拠を取得しました（LLM照合は未設定）。"
            if evidence
            else "根拠が見つかりませんでした（LLM照合は未設定）。"
        )
        return VerificationResult(
            claim=claim,
            status=VerificationStatus.UNVERIFIED,
            rewrite_priority=0 if evidence else 1,
            rationale=rationale,
            evidence=evidence,
        )
