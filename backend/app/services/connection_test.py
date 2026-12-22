"""Try the configured LLM or search service once, with a fixed sample instead of the manuscript."""

from __future__ import annotations

import asyncio
import time
from typing import Literal

import httpx

from app.config import Settings
from app.schemas import Claim, ConnectionTestResult, Evidence
from app.services.llm import (
    AnthropicLLM,
    GeminiLLM,
    OllamaLLM,
    OpenAICompatibleLLM,
    describe_llm_error,
    make_llm,
)
from app.services.paperpile_api import PaperpileClient, PaperpileError
from app.services.retriever import Retriever
from app.services.verifier import SYSTEM_PROMPT, VerdictOutput, build_prompt

_TEXT = "水は1気圧のもとで摂氏50度で沸騰する。"
_CLAIM = Claim(id="test", segment_hash="test", text=_TEXT, start=0, end=len(_TEXT))
_EVIDENCE = Evidence(
    source="local",
    title="Sample",
    snippet="At a pressure of 1 atm, water boils at 100 degrees Celsius.",
)
_QUERY = "boiling point of water"


async def check_llm(stage: Literal["strict", "light"], settings: Settings) -> ConnectionTestResult:
    """Ask for one real verdict: this also shows whether the model can fill in the output
    format, and how long a sentence takes."""
    provider = getattr(settings, f"{stage}_llm_provider")
    model = getattr(settings, f"{stage}_llm_model")
    llm = make_llm(provider, model, settings)
    if llm is None:
        return ConnectionTestResult(ok=False, message="モデル名を入力してください。")
    started = time.monotonic()
    try:
        async with asyncio.timeout(settings.llm_timeout_seconds):
            verdict = await llm.generate(
                SYSTEM_PROMPT, build_prompt(_CLAIM, [_EVIDENCE], None), VerdictOutput
            )
    except Exception as e:
        message = describe_llm_error(
            e, provider, model, settings.ollama_base_url, settings.llm_timeout_seconds
        )
        return ConnectionTestResult(ok=False, message=message)
    finally:
        if isinstance(llm, AnthropicLLM):
            await llm.client.close()
        elif isinstance(llm, (GeminiLLM, OllamaLLM, OpenAICompatibleLLM)):
            await llm.client.aclose()
    took = f"{time.monotonic() - started:.1f} 秒"
    if verdict.status != "contradicted":
        return ConnectionTestResult(
            ok=True,
            message=(
                f"接続できました（{took}）。ただし、簡単な誤りの例文を見分けられませんでした。"
                "別のモデルも検討してください。"
            ),
        )
    return ConnectionTestResult(
        ok=True, message=f"接続できました。誤りの例文を正しく判定しました（{took}）。"
    )


async def check_search(settings: Settings, retriever: Retriever) -> ConnectionTestResult:
    name = {"tavily": "Tavily", "semantic_scholar": "Semantic Scholar"}.get(
        settings.search_provider
    )
    if name is None:
        return ConnectionTestResult(ok=False, message="検索サービスを選んでください。")
    if settings.search_provider == "tavily" and not settings.tavily_api_key:
        return ConnectionTestResult(ok=False, message="Tavily APIキーを入力してください。")
    try:
        found = await retriever.search_web(_QUERY)
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in (401, 403):
            message = f"{name} のAPIキーが無効か、権限がありません。"
        elif code in (429, 432, 433):  # 432/433: Tavily's plan and spending limits
            message = f"{name} の利用上限に達しています。しばらく待ってから試してください。"
        else:
            message = f"{name} がエラーを返しました（HTTP {code}）。"
        return ConnectionTestResult(ok=False, message=message)
    except httpx.TimeoutException:
        return ConnectionTestResult(ok=False, message=f"{name} の応答がタイムアウトしました。")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return ConnectionTestResult(ok=False, message=f"{name} に接続できませんでした。")
    return ConnectionTestResult(ok=True, message=f"接続できました（検索結果 {len(found)} 件）。")


async def check_paperpile(settings: Settings, http: httpx.AsyncClient) -> ConnectionTestResult:
    if not settings.paperpile_api_key:
        return ConnectionTestResult(ok=False, message="Paperpile の APIキーを入力してください。")
    try:
        count = await PaperpileClient(settings.paperpile_api_key, http).count()
    except PaperpileError as e:
        return ConnectionTestResult(ok=False, message=str(e))
    return ConnectionTestResult(ok=True, message=f"接続できました（文献 {count} 件）。")
