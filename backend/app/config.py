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
    embedding_dim: int = 768

    # External search: "none" disables web search entirely
    search_provider: Literal["none", "tavily", "semantic_scholar"] = "none"
    tavily_api_key: str | None = None
    semantic_scholar_api_key: str | None = None

    # LLMs (not wired yet: see services/claim_extractor.py and services/verifier.py)
    light_llm_model: str | None = None
    strict_llm_model: str | None = None
    ollama_base_url: str = "http://localhost:11434"

    # Pipeline tuning
    max_concurrent_claims: int = 4
    evidence_per_source: int = 5

    cors_origins: list[str] = ["http://localhost:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
