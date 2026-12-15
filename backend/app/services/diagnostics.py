"""Runtime configuration & connectivity diagnostics surfaced to the UI.

Detects missing LLM configuration, missing API keys, unreachable Ollama daemon or unpulled
Ollama models, and empty evidence indexes so the user never mistakes "unverified because
nothing is configured" for "no factual errors found".
"""

from __future__ import annotations

import os

import httpx

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import DiagnosticIssue, SystemDiagnostics


def _llm_label(settings: Settings) -> str | None:
    strict = (
        f"{settings.strict_llm_provider}/{settings.strict_llm_model}"
        if settings.strict_llm_model
        else None
    )
    light = (
        f"{settings.light_llm_provider}/{settings.light_llm_model}"
        if settings.light_llm_model
        else None
    )
    if light and strict and light != strict:
        return f"{light} → {strict}"
    return strict or light


def _model_installed(target: str, installed: set[str]) -> bool:
    if target in installed or f"{target}:latest" in installed:
        return True
    return False


async def collect_diagnostics(
    settings: Settings, store: SqliteStore, http: httpx.AsyncClient
) -> SystemDiagnostics:
    issues: list[DiagnosticIssue] = []

    user_sources = len(store.list_sources())
    paperpile_papers = store.paperpile_counts().total_papers
    local_count = user_sources + paperpile_papers
    has_any_sources = local_count > 0 or settings.search_provider != "none"

    llm_label = _llm_label(settings)
    llm_configured = llm_label is not None

    if not llm_configured:
        issues.append(
            DiagnosticIssue(
                level="warning",
                code="llm_unconfigured",
                message=(
                    "LLM照合モデルが設定されていません（.env の STRICT_LLM_MODEL）。"
                    "現在は根拠の検索のみ行われ、すべての文が「未評価」になります。"
                ),
            )
        )

    uses_anthropic = (
        bool(settings.strict_llm_model) and settings.strict_llm_provider == "anthropic"
    ) or (bool(settings.light_llm_model) and settings.light_llm_provider == "anthropic")
    if uses_anthropic and not (settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")):
        issues.append(
            DiagnosticIssue(
                level="error",
                code="anthropic_key_missing",
                message=(
                    "Anthropic モデルが指定されていますが ANTHROPIC_API_KEY が未設定です。"
                    ".env に ANTHROPIC_API_KEY を設定してください。"
                ),
            )
        )

    ollama_llms: list[str] = []
    if settings.strict_llm_model and settings.strict_llm_provider == "ollama":
        ollama_llms.append(settings.strict_llm_model)
    if (
        settings.light_llm_model
        and settings.light_llm_provider == "ollama"
        and settings.light_llm_model not in ollama_llms
    ):
        ollama_llms.append(settings.light_llm_model)
    ollama_embed = (
        settings.embedding_model
        if settings.embedding_provider == "ollama" and settings.embedding_model
        else None
    )

    if ollama_llms or ollama_embed:
        tags_url = f"{settings.ollama_base_url.rstrip('/')}/api/tags"
        try:
            resp = await http.get(tags_url, timeout=1.5)
            resp.raise_for_status()
            models_data = resp.json().get("models", [])
            installed = {str(m.get("name", "")) for m in models_data if isinstance(m, dict)}
            for m in ollama_llms:
                if not _model_installed(m, installed):
                    issues.append(
                        DiagnosticIssue(
                            level="error",
                            code="ollama_model_missing",
                            message=(
                                f"Ollama に照合モデル「{m}」がインストールされていません。"
                                f"`ollama pull {m}` を実行するか .env のモデル名を確認してください。"
                            ),
                        )
                    )
            if ollama_embed and not _model_installed(ollama_embed, installed):
                issues.append(
                    DiagnosticIssue(
                        level="warning",
                        code="ollama_embedding_missing",
                        message=(
                            f"Ollama に埋め込みモデル「{ollama_embed}」が見つかりません"
                            f"（全文検索のみで動作中。`ollama pull {ollama_embed}` で有効化できます）。"
                        ),
                    )
                )
        except httpx.HTTPError:
            level = "error" if ollama_llms else "warning"
            issues.append(
                DiagnosticIssue(
                    level=level,
                    code="ollama_unreachable",
                    message=(
                        f"Ollama（{settings.ollama_base_url}）に接続できません。"
                        "Ollama が起動しているか確認してください。"
                    ),
                )
            )

    if settings.search_provider == "tavily" and not settings.tavily_api_key:
        issues.append(
            DiagnosticIssue(
                level="error",
                code="tavily_key_missing",
                message="Web検索（SEARCH_PROVIDER=tavily）が指定されていますが TAVILY_API_KEY が未設定です。",
            )
        )

    if not has_any_sources:
        issues.append(
            DiagnosticIssue(
                level="warning",
                code="no_evidence_sources",
                message=(
                    "照合に使う根拠資料がまだ登録されていません。「資料」タブから Webページ・PDF を"
                    "追加するか Paperpile を同期してください（資料がない間はすべて「未評価」になります）。"
                ),
            )
        )

    return SystemDiagnostics(
        llm_configured=llm_configured,
        llm_label=llm_label,
        has_any_sources=has_any_sources,
        local_sources_count=local_count,
        search_provider=settings.search_provider,
        issues=issues,
    )
