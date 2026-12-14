from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Values come from env vars or the repo-root .env."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore"
    )

    # Local paper index
    db_path: Path = Path("data/tadasu.sqlite3")
    paperpile_dir: Path | None = None
    # Paperpile BibTeX export: local .bib file or Paperpile's auto-updating BibTeX URL
    paperpile_bib: Path | None = None
    paperpile_bib_url: str | None = None
    # Watch PAPERPILE_DIR / PAPERPILE_BIB in the background and auto-index changes
    paperpile_auto_sync: bool = False
    # Vector embeddings for sqlite-vec hybrid search ("none" = FTS5 only)
    embedding_provider: Literal["none", "ollama", "fastembed"] = "none"
    embedding_model: str | None = None
    embedding_dim: int = 768
    # Where uploaded PDFs are kept (web pages are stored only as text in the DB)
    sources_dir: Path = Path("data/sources")

    # External search: "none" disables web search entirely
    search_provider: Literal["none", "tavily", "semantic_scholar"] = "none"
    tavily_api_key: str | None = None
    semantic_scholar_api_key: str | None = None

    # LLMs. An empty/unset model disables that stage (verifier falls back to "unverified").
    # light: fast Stage-1 triage (only escalates flagged claims to strict when both are set)
    light_llm_provider: Literal["anthropic", "ollama"] = "ollama"
    light_llm_model: str | None = None
    strict_llm_provider: Literal["anthropic", "ollama"] = "anthropic"
    strict_llm_model: str | None = None
    anthropic_api_key: str | None = None
    ollama_base_url: str = "http://localhost:11434"
    llm_timeout_seconds: float = 120.0

    # Pipeline tuning
    max_concurrent_claims: int = 4
    evidence_per_source: int = 5

    cors_origins: list[str] = ["http://localhost:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
