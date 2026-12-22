from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import ENV_FILES

# "openai": any OpenAI-compatible Chat Completions API (OpenAI, Gemini, OpenRouter, LM Studio...).
# "gemini" (native API) is kept for settings made before; the app no longer offers it.
LLMProvider = Literal["anthropic", "openai", "ollama", "gemini"]


class Settings(BaseSettings):
    """All runtime configuration. Values come from env vars or .env (see paths.py)."""

    model_config = SettingsConfigDict(env_file=ENV_FILES, env_file_encoding="utf-8", extra="ignore")

    # Local paper index
    db_path: Path = Path("data/tadasu.sqlite3")
    paperpile_dir: Path | None = None
    # Paperpile BibTeX export: local .bib file or Paperpile's auto-updating BibTeX URL
    paperpile_bib: Path | None = None
    paperpile_bib_url: str | None = None
    # Paperpile API key (read-only is enough). When set, papers chosen in the app are read
    # from Paperpile, and the folder and BibTeX above are not used
    paperpile_api_key: str | None = None
    # Watch PAPERPILE_DIR / PAPERPILE_BIB in the background and auto-index changes
    paperpile_auto_sync: bool = False
    # Vector search: embeddings via Ollama. Empty model → full-text search only, which finds
    # few English passages for Japanese text (22 of 36 in eval/README.md; 36 with vectors).
    embedding_provider: Literal["none", "ollama"] = "ollama"
    embedding_model: str | None = "qwen3-embedding:0.6b"
    # None → chosen to fit the model (services/embeddings.py); "" → no prefix
    embedding_query_prefix: str | None = None
    embedding_document_prefix: str = ""
    # Vector hits less similar than this (cosine, -1..1) are dropped as unrelated.
    # 0.4 measured with qwen3-embedding:0.6b + query instruction on ~700-char chunks:
    # related claim/passage pairs scored 0.49-0.73, cross-topic pairs below that.
    vector_min_similarity: float = 0.4
    # Relevance filter (local cross-encoder via fastembed). Unset model → no filtering.
    # Evidence scoring below the threshold (0-1) is dropped; with nothing left, the LLM is
    # not called and the claim stays "unverified". Kept low on purpose: rerankers score
    # evidence that contradicts a claim as less relevant, so a high threshold drops exactly
    # the evidence that exposes errors (measured in eval/README.md).
    reranker_model: str | None = None
    reranker_min_score: float = 0.1
    reranker_cache_dir: Path = Path("data/models")
    # Second opinion on "supported" verdicts from a local NLI model (services/nli.py), which
    # is downloaded (about 340 MB) into reranker_cache_dir once an LLM is set up
    nli_check: bool = True
    # Where uploaded PDFs are kept (web pages are stored only as text in the DB)
    sources_dir: Path = Path("data/sources")

    # External search: "none" disables web search entirely
    search_provider: Literal["none", "tavily", "semantic_scholar"] = "none"
    tavily_api_key: str | None = None
    semantic_scholar_api_key: str | None = None

    # LLMs. An empty/unset model disables that stage (verifier falls back to "unverified").
    # light: fast Stage-1 triage (only escalates flagged claims to strict when both are set)
    light_llm_provider: LLMProvider = "ollama"
    light_llm_model: str | None = None
    strict_llm_provider: LLMProvider = "anthropic"
    strict_llm_model: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str | None = None  # local servers (LM Studio, llama.cpp) need none
    ollama_base_url: str = "http://localhost:11434"
    # Context window (tokens) for prompt and answer. Larger uses more memory.
    ollama_num_ctx: int = 16384
    llm_timeout_seconds: float = 120.0

    # Pipeline tuning
    max_concurrent_claims: int = 4
    evidence_per_source: int = 5
    # Cap on all evidence for one claim, so that several citations plus web results still
    # fit ollama_num_ctx (a Japanese passage is about 750 tokens)
    max_evidence: int = 12

    cors_origins: list[str] = ["http://localhost:5173"]
    # Host names the server answers to. Anything else is refused, so a web page cannot reach
    # the API through DNS rebinding (a domain re-pointed at 127.0.0.1) and read the papers.
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "::1"]

    @field_validator("paperpile_dir", "paperpile_bib", mode="before")
    @classmethod
    def _blank_path_is_unset(cls, v: object) -> object:
        # `PAPERPILE_DIR=` as in .env.example; Path("") would mean the current directory
        return None if isinstance(v, str) and not v.strip() else v


@lru_cache
def get_settings() -> Settings:
    return Settings()
