"""Request/response models.

Keep in sync with frontend/src/types/factcheck.ts. These models are also the source of the
JSON Schemas handed to LLMs for structured output.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.config import LLMProvider


class VerificationStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"


class Segment(BaseModel):
    """A paragraph of the document, or a span the user selected for checking.

    `hash` is computed by the frontend. A `forced` segment is checked as one claim as-is:
    no sentence splitting and no "is this checkable" filter. `context` is the surrounding
    paragraph for a forced span (given to the verifier).
    """

    hash: str
    text: str
    forced: bool = False
    context: str | None = None
    # Citations written under the heading the segment is in (frontend lib/sectionCitations.ts):
    # its sentences without a citation of their own are checked against them
    scope: str | None = None


class CheckRequest(BaseModel):
    segments: list[Segment]
    # Claim texts the user marked OK: not verified again until their text changes
    skip: list[str] = Field(default_factory=list)


class CheckJob(BaseModel):
    job_id: str


class CheckProgress(BaseModel):
    """Claims finished so far in one check, out of all the claims it found."""

    done: int
    total: int


class Claim(BaseModel):
    id: str
    segment_hash: str
    # Character offsets relative to the start of the segment's text
    start: int
    end: int
    text: str
    citation_keys: list[str] = Field(default_factory=list)
    # The keys come from under the heading (Segment.scope), not from the sentence
    section_citation: bool = False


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
    # Estimated probability (0-1) that the claim is true given the evidence.
    # None when it could not be judged (unverified, no evidence, no LLM).
    probability: float | None = Field(default=None, ge=0, le=1)
    # Why a claim is "unverified". "inconclusive" is a verdict: the LLM read the evidence and
    # could not decide from it. In the other cases no LLM has judged the claim.
    unverified_reason: (
        Literal["inconclusive", "no_evidence", "citation_missing", "no_llm", "error"] | None
    ) = None
    # Cited keys with no text in the library. A claim with citations is checked against the cited
    # papers only; when all are missing it is not checked ("citation_missing").
    missing_citations: list[str] = Field(default_factory=list)
    # The sentence before the claim, if it was read together with it (CitationSearchRequest)
    context: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    # The first this many items of `evidence` are the ones the verdict relies on
    used_evidence: int = 0
    # "supported", but the second opinion (services/nli.py) sees a contradiction; or the claim
    # cites papers that do not settle it ("unverified"). Not highlighted in the editor: it is
    # right about most errors but also doubts correct claims.
    needs_review: bool = False
    # Non-null when verification failed due to an operational/LLM error rather than lack of evidence
    error: str | None = None


class SuggestRequest(BaseModel):
    """Ask for a rewrite of a claim, with the verdict and evidence the page already has."""

    text: str = Field(min_length=1)
    rationale: str
    evidence: list[Evidence] = Field(min_length=1)


class SuggestResponse(BaseModel):
    suggestion: str | None = None
    message: str | None = None  # why there is no suggestion


class CitationSearchRequest(BaseModel):
    """Find papers to cite for a sentence without a citation."""

    text: str = Field(min_length=1)
    context: str | None = None  # VerificationResult.context


class CitationSuggestion(BaseModel):
    """A paper and what it says about the sentence. "contradicted" ones are included."""

    citation_key: str
    title: str
    status: VerificationStatus
    probability: float | None
    rationale: str
    needs_review: bool
    evidence: list[Evidence]


class CitationSearchResponse(BaseModel):
    candidates: list[CitationSuggestion] = Field(default_factory=list)
    checked: int = 0  # papers compared with the sentence, including those not listed
    message: str | None = None  # what went wrong, if anything


# ---- user-added sources -----------------------------------------------------------------

SourceKind = Literal["pdf", "web"]


class AddUrlRequest(BaseModel):
    url: str


class SourceKeyRequest(BaseModel):
    citation_key: str


class SourceInfo(BaseModel):
    id: int
    kind: SourceKind
    citation_key: str  # cited as [@key], like a paper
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
    failed: int
    unmatched: list[str] = Field(default_factory=list)


class PaperpileProgress(BaseModel):
    """References listed, or PDFs read, so far. `total` is 0 until known."""

    listing: bool = False
    done: int = 0
    total: int = 0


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
    # With the Paperpile API, which is read in the background
    uses_api: bool = False
    library_total: int = 0  # references in the list
    library_selected: int = 0  # those used as evidence
    library_refreshed_at: float | None = None
    progress: PaperpileProgress | None = None  # None: not running
    sync_error: str | None = None  # why the last one stopped


class LibraryItem(BaseModel):
    """A reference at Paperpile. Only selected ones are read and used as evidence."""

    id: str
    citation_key: str
    title: str | None
    authors: str | None
    year: int | None
    folders: list[str]  # ids
    has_pdf: bool
    selected: bool
    content: Literal["pdf", "abstract"] | None  # what is indexed
    view_url: str | None  # the PDF in Paperpile's viewer


class PaperpileLibrary(BaseModel):
    items: list[LibraryItem]
    folders: dict[str, str]  # id → name with parents, "Statistics / IRT"


class LibrarySelection(BaseModel):
    """Reference ids to start and to stop using. Others stay as they are."""

    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


class CitationCandidate(BaseModel):
    citation_key: str
    title: str
    authors: str | None = None
    year: int | None = None


# ---- system diagnostics -----------------------------------------------------------------


class DiagnosticIssue(BaseModel):
    level: Literal["error", "warning"]
    code: str
    message: str


class SystemDiagnostics(BaseModel):
    llm_configured: bool
    llm_label: str | None = None
    has_any_sources: bool
    local_sources_count: int
    search_provider: str
    issues: list[DiagnosticIssue] = Field(default_factory=list)


# ---- settings tab -----------------------------------------------------------------------

SearchProvider = Literal["none", "tavily", "semantic_scholar"]


class EditableSettings(BaseModel):
    """Current values of the settings that can be edited in the app (no secrets)."""

    strict_llm_provider: LLMProvider
    strict_llm_model: str | None
    light_llm_provider: LLMProvider
    light_llm_model: str | None
    ollama_base_url: str
    openai_base_url: str
    llm_timeout_seconds: float
    paperpile_dir: str | None
    paperpile_bib: str | None
    paperpile_auto_sync: bool
    search_provider: SearchProvider
    embedding_model: str | None
    reranker_model: str | None
    nli_check: bool
    # Fine tuning ("詳細設定")
    vector_min_similarity: float
    reranker_min_score: float
    evidence_per_source: int
    max_evidence: int
    max_concurrent_claims: int
    ollama_num_ctx: int


class SecretsSet(BaseModel):
    """Whether each secret has a value. The values themselves are never sent to the page."""

    anthropic_api_key: bool
    gemini_api_key: bool
    openai_api_key: bool
    tavily_api_key: bool
    semantic_scholar_api_key: bool
    paperpile_bib_url: bool  # the URL contains an access token
    paperpile_api_key: bool


class SettingsInfo(BaseModel):
    values: EditableSettings
    defaults: EditableSettings
    secrets_set: SecretsSet
    # Fields fixed by environment variables: editing .env would have no effect
    overridden: list[str]
    env_path: str


class SettingsUpdate(BaseModel):
    """Fields to change. A field left out keeps its value; null or "" clears it."""

    model_config = ConfigDict(extra="forbid")

    strict_llm_provider: LLMProvider = "anthropic"
    strict_llm_model: str | None = None
    light_llm_provider: LLMProvider = "ollama"
    light_llm_model: str | None = None
    ollama_base_url: str | None = None
    openai_base_url: str | None = None
    llm_timeout_seconds: float = Field(default=120, ge=5, le=3600)
    paperpile_dir: str | None = None
    paperpile_bib: str | None = None
    paperpile_auto_sync: bool = False
    search_provider: SearchProvider = "none"
    embedding_model: str | None = None
    reranker_model: str | None = None
    nli_check: bool = True
    vector_min_similarity: float = Field(default=0.4, ge=0, le=1)
    reranker_min_score: float = Field(default=0.1, ge=0, le=1)
    evidence_per_source: int = Field(default=5, ge=1, le=20)
    max_evidence: int = Field(default=12, ge=1, le=40)
    max_concurrent_claims: int = Field(default=4, ge=1, le=16)
    ollama_num_ctx: int = Field(default=16384, ge=2048, le=262144)
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    tavily_api_key: str | None = None
    semantic_scholar_api_key: str | None = None
    paperpile_bib_url: str | None = None
    paperpile_api_key: str | None = None


class ConnectionTestRequest(BaseModel):
    """Try the service with the values on the page, saved or not."""

    target: Literal["strict_llm", "light_llm", "search", "paperpile"]
    changes: SettingsUpdate = Field(default_factory=SettingsUpdate)


class ConnectionTestResult(BaseModel):
    ok: bool
    message: str


class ModelListRequest(BaseModel):
    """The models a service offers, using the values on the page, saved or not."""

    provider: LLMProvider
    changes: SettingsUpdate = Field(default_factory=SettingsUpdate)


class ModelChoice(BaseModel):
    id: str
    label: str
    embedding: bool = False  # for vector search, cannot answer


class ModelList(BaseModel):
    ok: bool
    models: list[ModelChoice] = Field(default_factory=list)
    message: str | None = None  # why there is no list


# ---- first-run guide ----------------------------------------------------------------------


class PullRequest(BaseModel):
    model: str


class PullStatus(BaseModel):
    """Download of an Ollama model. Sizes in bytes, 0 until known."""

    model: str
    state: Literal["none", "running", "done", "failed"]
    completed: int = 0
    total: int = 0
    message: str | None = None  # why it failed
