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
    pdf_url: str | None = None
    citation_key: str | None = None
    score: float = 0.0


class VerificationResult(BaseModel):
    claim: Claim
    status: VerificationStatus
    # 0 = no change needed … 3 = rewrite strongly recommended
    rewrite_priority: int = Field(ge=0, le=3)
    rationale: str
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


# ---- Paperpile library status & sync ----------------------------------------------------


class PaperpileSyncStats(BaseModel):
    indexed: int
    unchanged: int
    relinked: int
    bib_indexed: int
    removed: int
    embedded: int = 0
    failed: int
    unmatched: list[str] = Field(default_factory=list)


class PaperpileStatus(BaseModel):
    configured: bool
    auto_sync: bool = False
    pdf_dir: str | None = None
    bib_source: str | None = None
    total_papers: int
    pdf_papers: int
    bib_only_papers: int
    linked_papers: int
    unmatched_pdfs: int
    total_chunks: int
    last_synced_at: float | None = None
    last_sync: PaperpileSyncStats | None = None


class CitationCandidate(BaseModel):
    citation_key: str
    title: str
    authors: str | None = None
    year: int | None = None
