"""Runtime configuration & connectivity diagnostics surfaced to the UI.

Detects missing LLM configuration, missing API keys, unreachable Ollama daemon or unpulled
Ollama models, and empty evidence indexes so the user never mistakes "unverified because
nothing is configured" for "no factual errors found".
"""

from __future__ import annotations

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
    return target in installed or f"{target}:latest" in installed


async def collect_diagnostics(
    settings: Settings,
    store: SqliteStore,
    http: httpx.AsyncClient,
    *,
    nli_failed: bool = False,
    nli_downloading: bool = False,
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
                    "LLM照合モデルが設定されていません。「設定」タブで選んでください。"
                    "現在は根拠の検索のみ行われ、どの文も「未判定」になります。"
                ),
            )
        )

    used = {
        provider
        for provider, model in (
            (settings.strict_llm_provider, settings.strict_llm_model),
            (settings.light_llm_provider, settings.light_llm_model),
        )
        if model
    }
    for provider, label, key in (
        ("anthropic", "Anthropic", settings.anthropic_api_key),
        ("gemini", "Gemini", settings.gemini_api_key),
        # Only OpenAI's own API is sure to need one; local servers do not
        (
            "openai",
            "OpenAI 互換 API",
            settings.openai_api_key or "api.openai.com" not in settings.openai_base_url,
        ),
    ):
        if provider in used and not key:
            issues.append(
                DiagnosticIssue(
                    level="error",
                    code=f"{provider}_key_missing",
                    message=(
                        f"{label} のモデルが選ばれていますが、APIキーが未設定です。"
                        "「設定」タブで入力してください。"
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
                                f"`ollama pull {m}` を実行するか、「設定」タブで別のモデルを選んでください。"
                            ),
                        )
                    )
            if ollama_embed and not _model_installed(ollama_embed, installed):
                issues.append(
                    DiagnosticIssue(
                        level="warning",
                        code="ollama_embedding_missing",
                        message=(
                            f"意味の近さで探す検索が使えません。`ollama pull {ollama_embed}` を実行してください"
                            "（自動で使い始めます）。それまでは、日本語の文に合う英語論文の根拠を見落としやすくなります。"
                        ),
                    )
                )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            level = "error" if ollama_llms else "warning"
            effect = (
                "Ollama が起動しているか確認してください。"
                if ollama_llms
                else "意味の近さで探す検索が使えず、日本語の文に合う英語論文の根拠を見落としやすくなります。"
                "Ollama を起動するか、使わない場合は「設定」タブで埋め込みモデルを空にしてください。"
            )
            issues.append(
                DiagnosticIssue(
                    level=level,
                    code="ollama_unreachable",
                    message=(f"Ollama（{settings.ollama_base_url}）に接続できません。{effect}"),
                )
            )

    if nli_downloading:
        issues.append(
            DiagnosticIssue(
                level="warning",
                code="nli_downloading",
                message=(
                    "「裏付けあり」の二重チェックに使うモデル（約340MB）をダウンロードしています。"
                    "終わるまでは二重チェックなしで判定します。数分待ってから「再検証」を押してください。"
                ),
            )
        )
    elif nli_failed:
        issues.append(
            DiagnosticIssue(
                level="warning",
                code="nli_unavailable",
                message=(
                    "「裏付けあり」の二重チェックが動いていません（モデルを読み込めませんでした）。"
                    "初回はダウンロード（約340MB）が必要です。ネットワークとディスクの空きを確認し、「再検証」を押してください。"
                ),
            )
        )

    if settings.search_provider == "tavily" and not settings.tavily_api_key:
        issues.append(
            DiagnosticIssue(
                level="error",
                code="tavily_key_missing",
                message="Web検索に Tavily が選ばれていますが、APIキーが未設定です。「設定」タブで入力してください。",
            )
        )

    if not has_any_sources:
        issues.append(
            DiagnosticIssue(
                level="warning",
                code="no_evidence_sources",
                message=(
                    "照合に使う根拠資料がまだ登録されていません。「資料」タブから Webページ・PDF を"
                    "追加するか Paperpile の論文を読み込んでください（資料がない間はどの文も「資料なし」になります）。"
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
