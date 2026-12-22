"""Models the user can pick from in the settings tab, as reported by each service."""

from __future__ import annotations

from typing import Any

import httpx
from anthropic import AsyncAnthropic

from app.config import LLMProvider, Settings
from app.schemas import ModelChoice, ModelList
from app.services.llm import GEMINI_BASE_URL, MissingAPIKeyError, describe_llm_error

_TIMEOUT = 10.0
# Gemini models that list `generateContent` but do not answer with text, or only in
# special setups. The API has no field for this.
_GEMINI_SPECIAL = ("image", "tts", "audio", "live", "embedding", "robotics", "computer-use")
# OpenAI-compatible lists mix in models that cannot answer in text. The API has no field for
# this either, so they are recognised by name (OpenAI's own and common local ones).
_OPENAI_SPECIAL = (
    "embed", "tts", "whisper", "transcribe", "dall-e", "image", "audio", "realtime",
    "moderation", "search", "sora", "rerank",
)  # fmt: skip


async def list_models(
    provider: LLMProvider, settings: Settings, http: httpx.AsyncClient
) -> ModelList:
    try:
        if provider == "anthropic":
            models = await _anthropic(settings.anthropic_api_key)
        elif provider == "gemini":
            models = await _gemini(settings.gemini_api_key, http)
        elif provider == "openai":
            models = await _openai(settings.openai_base_url, settings.openai_api_key, http)
        else:
            models = await _ollama(settings.ollama_base_url, http)
    except (KeyError, TypeError, AttributeError, ValueError):  # not the expected JSON
        return ModelList(ok=False, message="モデルの一覧を読み取れませんでした。")
    except Exception as e:
        message = describe_llm_error(e, provider, None, settings.ollama_base_url, _TIMEOUT)
        return ModelList(ok=False, message=message)
    return ModelList(ok=True, models=models)


def _anthropic_client(api_key: str) -> AsyncAnthropic:
    return AsyncAnthropic(api_key=api_key, timeout=_TIMEOUT, max_retries=1)


async def _anthropic(api_key: str | None) -> list[ModelChoice]:
    if not api_key:
        raise MissingAPIKeyError("no API key")
    async with _anthropic_client(api_key) as client:
        found = [m async for m in client.models.list(limit=100)]  # newest first
    return [
        ModelChoice(id=m.id, label=m.display_name)
        for m in found
        if m.lifecycle != "retired"
        # The verifier depends on structured outputs
        and (m.capabilities is None or m.capabilities.structured_outputs.supported)
    ]


async def _gemini(api_key: str | None, http: httpx.AsyncClient) -> list[ModelChoice]:
    if not api_key:
        raise MissingAPIKeyError("no API key")
    r = await http.get(
        f"{GEMINI_BASE_URL}/v1beta/models",
        params={"pageSize": 1000},
        headers={"x-goog-api-key": api_key},
        timeout=_TIMEOUT,
    )
    r.raise_for_status()
    models = []
    for m in r.json()["models"]:
        name = m["name"].removeprefix("models/")
        if (
            name.startswith("gemini-")
            and "generateContent" in m.get("supportedGenerationMethods", [])
            and not any(word in name for word in _GEMINI_SPECIAL)
        ):
            models.append(ModelChoice(id=name, label=m.get("displayName") or name))
    return models


async def _openai(base_url: str, api_key: str | None, http: httpx.AsyncClient) -> list[ModelChoice]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    r = await http.get(f"{base_url.rstrip('/')}/models", headers=headers, timeout=_TIMEOUT)
    r.raise_for_status()
    ids = sorted({str(m["id"]) for m in r.json()["data"]})
    return [
        ModelChoice(id=i, label=i)
        for i in ids
        if not any(word in i.lower() for word in _OPENAI_SPECIAL)
    ]


async def _ollama(base_url: str, http: httpx.AsyncClient) -> list[ModelChoice]:
    r = await http.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
    r.raise_for_status()
    models = [
        ModelChoice(id=m["name"], label=m["name"], embedding=_is_embedding(m))
        for m in r.json()["models"]
    ]
    return sorted(models, key=lambda m: m.id)


def _is_embedding(model: dict[str, Any]) -> bool:
    capabilities = model.get("capabilities")
    if capabilities:
        return "embedding" in capabilities and "completion" not in capabilities
    return "embed" in model["name"]  # older Ollama versions do not report capabilities
