"""Request/response models.

Keep in sync with frontend/src/types/factcheck.ts. These models are also the source of the
JSON Schemas handed to LLMs for structured output.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class VerificationStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"


class Segment(BaseModel):
    """A paragraph of the document. `hash` is computed by the frontend over `text`."""

    hash: str
    text: str


class CheckRequest(BaseModel):
    segments: list[Segment]


class CheckJob(BaseModel):
    job_id: str


class Claim(BaseModel):
    id: str
    segment_hash: str
    # Character offsets relative to the start of the segment's text
    start: int
    end: int
    text: str
    citation_keys: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    source: Literal["local", "web"]
    title: str
    snippet: str
    url: str | None = None
    citation_key: str | None = None
    score: float = 0.0


class VerificationResult(BaseModel):
    claim: Claim
    status: VerificationStatus
    # 0 = no change needed … 3 = rewrite strongly recommended
    rewrite_priority: int = Field(ge=0, le=3)
    rationale: str
    # Estimated probability (0-1) that the claim is true given the evidence.
    # None when it could not be judged (unverified, no evidence, no LLM).
    probability: float | None = Field(default=None, ge=0, le=1)
    evidence: list[Evidence] = Field(default_factory=list)
    suggestion: str | None = None


# ---- user-added sources -----------------------------------------------------------------

SourceKind = Literal["pdf", "web"]


class AddUrlRequest(BaseModel):
    url: str


class SourceInfo(BaseModel):
    id: int
    kind: SourceKind
    title: str
    url: str | None = None
    chunks: int
    added_at: float  # unix seconds
