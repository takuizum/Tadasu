"""Thin structured-output LLM clients.

Every call returns an instance of a Pydantic model, so callers never parse free text:
- Anthropic: structured outputs (`output_config.format`) with the model's JSON Schema.
- Gemini: `generateContent` with `responseFormat` set to the JSON Schema (plain HTTP).
- Ollama: `/api/chat` with `format` set to the JSON Schema.
- OpenAI-compatible: `/chat/completions` with `response_format` set to the JSON Schema.
Keep output models flat (Literal instead of Enum, no nested models) so the schema has no
`$defs`/`$ref`, which small local models handle poorly.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol, TypeVar
from urllib.parse import quote

import anthropic
import httpx
from anthropic import AsyncAnthropic
from pydantic import BaseModel, ValidationError

from app.config import LLMProvider, Settings

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class MissingAPIKeyError(LLMError):
    pass


class RefusalError(LLMError):
    pass


class StructuredLLM(Protocol):
    async def generate(self, system: str, prompt: str, output: type[T]) -> T: ...


class AnthropicLLM:
    # max_tokens also covers the model's thinking, which newer models always do: a small cap
    # would cut the answer off. It is a ceiling, not a cost: only used tokens are billed.
    def __init__(self, model: str, client: AsyncAnthropic, max_tokens: int = 16000) -> None:
        self.model = model
        self.client = client
        self.max_tokens = max_tokens

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        msg = await self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=[
                {
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": prompt}],
            # Not a forced tool call: Opus 5.5 / Sonnet 5.5 and later answer that with a 400.
            # transform_schema moves limits the API does not accept (min/max) to descriptions.
            output_config={
                "format": {"type": "json_schema", "schema": anthropic.transform_schema(output)}
            },
        )
        if msg.stop_reason == "refusal":
            raise RefusalError("the model declined to answer")
        if msg.stop_reason == "max_tokens":
            raise LLMError("answer cut off at max_tokens")
        text = next((b.text for b in msg.content if b.type == "text"), None)
        if text is None:
            raise LLMError(f"no text in response (stop_reason={msg.stop_reason})")
        return output.model_validate_json(text)


class MissingKeyLLM:
    """Stands in for a cloud LLM when no key is set: nothing is sent and the app still starts.

    Given no key, the Anthropic SDK would look for other credentials on the machine (which the user
    did not choose for this app) and may raise while the server is starting.
    """

    def __init__(self, model: str) -> None:
        self.model = model

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        raise MissingAPIKeyError("no API key")


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_GEMINI_RETRY_STATUS = {429, 500, 503}
_GEMINI_BLOCKED = {"SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


class GeminiLLM:
    """Uses `generateContent`, not the newer Interactions API, which keeps conversations on
    Google's servers by default."""

    max_retries = 2
    max_wait_seconds = 40.0  # a per-minute limit clears within this; a daily one does not

    def __init__(
        self, model: str, client: httpx.AsyncClient, api_key: str, max_tokens: int = 16000
    ) -> None:
        self.model = model
        self.client = client
        self.api_key = api_key
        self.max_tokens = max_tokens  # includes thinking, as for Anthropic

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "maxOutputTokens": self.max_tokens,
                "responseFormat": {
                    "text": {
                        "mimeType": "APPLICATION_JSON",
                        "schema": output.model_json_schema(),
                    }
                },
            },
            "store": False,  # do not log the manuscript in the user's Google project
        }
        name = quote(self.model.removeprefix("models/"), safe="")
        for attempt in range(self.max_retries + 1):
            r = await self.client.post(
                f"/v1beta/models/{name}:generateContent",
                json=body,
                headers={"x-goog-api-key": self.api_key},  # not in the URL, which gets logged
            )
            if r.status_code not in _GEMINI_RETRY_STATUS or attempt == self.max_retries:
                break
            wait = _gemini_retry_delay(r, default=2.0**attempt)
            if wait > self.max_wait_seconds:
                break
            await asyncio.sleep(wait)
        r.raise_for_status()
        return output.model_validate_json(_gemini_text(r.json()))


def _gemini_error(response: httpx.Response) -> dict[str, Any]:
    try:
        error = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return {}
    return error if isinstance(error, dict) else {}


def _gemini_retry_delay(response: httpx.Response, default: float) -> float:
    """Seconds the server asks to wait (`RetryInfo`, e.g. "17s")."""
    for d in _gemini_error(response).get("details") or []:
        if isinstance(d, dict) and str(d.get("@type", "")).endswith("RetryInfo"):
            try:
                return float(str(d["retryDelay"]).removesuffix("s"))
            except (KeyError, ValueError):
                break
    return default


def _gemini_text(data: dict[str, Any]) -> str:
    if reason := (data.get("promptFeedback") or {}).get("blockReason"):
        raise RefusalError(f"prompt blocked: {reason}")
    candidate = (data.get("candidates") or [{}])[0]
    reason = candidate.get("finishReason")
    if reason in _GEMINI_BLOCKED:
        raise RefusalError(f"answer blocked: {reason}")
    if reason != "STOP":  # e.g. MAX_TOKENS: the JSON is cut off
        raise LLMError(f"answer not finished: {reason}")
    parts = (candidate.get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


# Keywords OpenAI's strict JSON Schema rejects (400). Pydantic still enforces them when parsing.
_OPENAI_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
    }
)


def _clean_strict_node(node: Any) -> Any:
    if isinstance(node, list):
        return [_clean_strict_node(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned = {
        k: _clean_strict_node(v)
        for k, v in node.items()
        if k not in _OPENAI_UNSUPPORTED_SCHEMA_KEYS
    }
    if cleaned.get("type") == "object" or "properties" in cleaned:
        cleaned["additionalProperties"] = False
    return cleaned


def _strict_schema(output: type[BaseModel]) -> dict[str, Any]:
    """OpenAI's strict mode wants every object closed and rejects range/length keywords
    (e.g. `minimum`/`maximum` on VerdictOutput). Output models are flat (no $defs)."""
    return _clean_strict_node(output.model_json_schema())


class OpenAICompatibleLLM:
    """Any service that speaks OpenAI's Chat Completions: OpenAI, Gemini, OpenRouter, a local
    LM Studio or llama.cpp server, Ollama's /v1. Sends no sampling options and no token cap:
    reasoning models reject them, and the services disagree on their names."""

    def __init__(self, model: str, client: httpx.AsyncClient, api_key: str | None) -> None:
        self.model = model
        self.client = client
        self.api_key = api_key

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": output.__name__,
                    "schema": _strict_schema(output),
                    "strict": True,
                },
            },
        }
        if self.client.base_url.host == "api.openai.com":
            # Do not keep the manuscript for evals or distillation. Only OpenAI's own API:
            # other services may refuse a field they do not know.
            body["store"] = False
        r = await self.client.post("chat/completions", headers=headers, json=body)
        r.raise_for_status()
        choice = (r.json().get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise RefusalError("the model declined to answer")
        if choice.get("finish_reason") == "length":
            raise LLMError("answer cut off at the token limit")
        content = message.get("content")
        if not isinstance(content, str):
            raise LLMError("no text in response")
        return output.model_validate_json(content)


class OllamaLLM:
    # Ollama's default has no limit: a small model can repeat itself until the timeout. Normal
    # answers are under 400 tokens; a long selected range with a rewrite needs more.
    max_tokens = 2048

    def __init__(self, model: str, client: httpx.AsyncClient, num_ctx: int = 16384) -> None:
        self.model = model
        self.client = client
        # Ollama's default (4096 tokens) rejects about 4 Japanese passages. Always the same
        # value: Ollama reloads the model whenever it changes.
        self.num_ctx = num_ctx

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        r = await self.client.post(
            "/api/chat",
            json={
                "model": self.model,
                "think": False,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "format": output.model_json_schema(),
                "stream": False,
                "options": {
                    "temperature": 0,
                    "num_ctx": self.num_ctx,
                    "num_predict": self.max_tokens,
                },
            },
        )
        r.raise_for_status()
        data = r.json()
        if data.get("done_reason") == "length":
            raise LLMError("answer cut off at num_predict")
        return output.model_validate_json(data["message"]["content"])


def describe_llm_error(
    exc: BaseException,
    provider: str,
    model: str | None,
    ollama_base_url: str = "http://localhost:11434",
    timeout_seconds: float = 120.0,
) -> str:
    """Turn raw SDK / HTTP / validation errors into actionable Japanese messages for the UI."""
    label = f"{provider}/{model}" if model else provider

    if isinstance(exc, MissingAPIKeyError):
        name = {"gemini": "Gemini", "openai": "OpenAI 互換 API の"}.get(provider, "Anthropic")
        return f"{name} APIキーが設定されていません（「設定」タブで入力してください）。"
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "Anthropic APIキーが無効または権限がありません（「設定」タブで確認してください）。"
    if isinstance(exc, anthropic.NotFoundError):
        return f"Anthropic のモデル「{model or label}」が見つかりません（「設定」タブでモデル名を確認してください）。"
    if isinstance(exc, anthropic.RateLimitError):
        return "Anthropic API のレート制限または利用上限に達しました。しばらく待ってから再試行してください。"
    if isinstance(exc, (anthropic.APITimeoutError, httpx.TimeoutException, TimeoutError)):
        extra = f"（{exc}）" if str(exc) else ""
        return (
            f"LLM（{label}）の応答がタイムアウトしました（上限 {int(timeout_seconds)} 秒）{extra}。"
            "ローカルCPU実行で時間がかかっている場合は、「設定」タブでタイムアウトを延ばすか、"
            "軽量モデル・クラウドAPIへの切替を検討してください。"
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return "Anthropic API に接続できませんでした。ネットワーク接続を確認してください。"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Anthropic API エラーが発生しました（HTTP {exc.status_code}）。"
    if isinstance(exc, anthropic.AnthropicError):
        return f"Anthropic クライアントエラー: {exc}"

    if provider == "openai" and isinstance(exc, httpx.HTTPStatusError):
        return _describe_openai_status(exc.response, model)
    if provider == "openai" and isinstance(exc, httpx.ConnectError):
        return "OpenAI 互換 API に接続できません。「設定」タブで URL を確認してください（手元のサーバーなら起動しているかも）。"
    if provider == "gemini" and isinstance(exc, httpx.HTTPStatusError):
        return _describe_gemini_status(exc.response, model)
    if provider == "gemini" and isinstance(exc, httpx.ConnectError):
        return "Gemini API に接続できませんでした。ネットワーク接続を確認してください。"
    if isinstance(exc, httpx.ConnectError):
        return f"Ollama（{ollama_base_url}）に接続できません。Ollama が起動しているか確認してください。"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        detail = ""
        try:
            body = exc.response.json()
            if isinstance(body, dict) and isinstance(body.get("error"), str):
                detail = body["error"]
        except Exception:
            detail = ""
        if code == 404 or "not found" in detail.lower():
            cmd = f"ollama pull {model}" if model else "ollama list"
            return f"Ollama にモデル「{model or label}」が見つかりません（`{cmd}` を実行するかモデル名を確認してください）。"
        if "context size" in detail or "context length" in detail:
            return (
                f"LLM（{label}）に渡す文章と根拠が長すぎます。"
                "「設定」タブの「詳細設定」で、Ollama に渡せる長さを増やすか、根拠の件数を減らしてください。"
            )
        suffix = f": {detail}" if detail else "。"
        return f"Ollama リクエストエラー（HTTP {code}）{suffix}"
    if isinstance(exc, httpx.HTTPError):
        return f"LLM（{label}）との通信中にエラーが発生しました（{type(exc).__name__}）。"
    if isinstance(exc, RefusalError):
        return f"LLM（{label}）がこの文の判定を断りました。別のモデルなら判定できることがあります。"
    if isinstance(exc, (ValidationError, LLMError)):
        return f"LLM（{label}）から有効な構造化出力を受け取れませんでした。対応モデルか確認してください。"
    return f"LLM照合に失敗しました: {exc}"


def _describe_openai_status(response: httpx.Response, model: str | None) -> str:
    code = response.status_code
    try:
        error = response.json().get("error")
        detail = str(error.get("message") if isinstance(error, dict) else error or "")[:200]
    except (ValueError, AttributeError):
        detail = ""
    if code in (401, 403):
        return "OpenAI 互換 API の APIキーが無効か、権限がありません（「設定」タブで確認してください）。"
    if code == 404:
        return (
            f"OpenAI 互換 API でモデル「{model}」か URL が見つかりません。"
            "URL は /v1 などの、/chat/completions の手前までを入力してください。"
        )
    if code == 429:
        return (
            "OpenAI 互換 API の利用上限に達しました。しばらく待ってから「再検証」を押してください。"
        )
    if code == 400 and ("response_format" in detail or "json_schema" in detail):
        return (
            f"モデル「{model}」は、決まった形式（JSON Schema）での回答に対応していないようです。"
            "別のモデルかサービスを選んでください。"
        )
    if code in (500, 502, 503, 504):
        return f"OpenAI 互換 API が混み合っているか、一時的に止まっています（HTTP {code}）。"
    return f"OpenAI 互換 API がエラーを返しました（HTTP {code}）" + (
        f": {detail}" if detail else "。"
    )


def _describe_gemini_status(response: httpx.Response, model: str | None) -> str:
    code, error = response.status_code, _gemini_error(response)
    reasons = {d.get("reason") for d in error.get("details") or [] if isinstance(d, dict)}
    # Google answers a wrong key with 400, not 401
    if code in (401, 403) or "API_KEY_INVALID" in reasons:
        return "Gemini APIキーが無効または権限がありません（「設定」タブで確認してください）。"
    if code == 404:
        return f"Gemini のモデル「{model}」が見つかりません（「設定」タブでモデル名を確認してください）。"
    if code == 402:
        return "Gemini API の前払い残高がありません。Google AI Studio で確認してください。"
    if code == 429:
        return (
            "Gemini API の利用上限に達しました。しばらく待ってから「再検証」を押してください"
            "（有料のモデルは無料枠では使えません）。"
        )
    if code in (500, 503, 504):
        return f"Gemini API が混み合っているか、一時的に止まっています（HTTP {code}）。"
    detail = str(error.get("message") or "")[:200]
    return f"Gemini API エラーが発生しました（HTTP {code}）" + (f": {detail}" if detail else "。")


def make_llm(provider: LLMProvider, model: str | None, settings: Settings) -> StructuredLLM | None:
    if not model:
        return None
    if provider == "anthropic":
        if not settings.anthropic_api_key:
            return MissingKeyLLM(model)
        client = AsyncAnthropic(
            api_key=settings.anthropic_api_key,
            timeout=settings.llm_timeout_seconds,
        )
        return AnthropicLLM(model, client)
    if provider == "gemini":
        if not settings.gemini_api_key:
            return MissingKeyLLM(model)
        client = httpx.AsyncClient(
            base_url=GEMINI_BASE_URL,
            timeout=settings.llm_timeout_seconds,
        )
        return GeminiLLM(model, client, settings.gemini_api_key)
    if provider == "openai":
        client = httpx.AsyncClient(
            # The trailing slash keeps the path: "chat/completions" is joined after /v1
            base_url=settings.openai_base_url.rstrip("/") + "/",
            timeout=settings.llm_timeout_seconds,
        )
        return OpenAICompatibleLLM(model, client, settings.openai_api_key)
    if provider == "ollama":
        client = httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=settings.llm_timeout_seconds
        )
        return OllamaLLM(model, client, settings.ollama_num_ctx)
    raise ValueError(f"unknown LLM provider: {provider}")
