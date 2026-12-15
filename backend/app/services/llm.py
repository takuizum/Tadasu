"""Thin structured-output LLM clients.

Every call returns an instance of a Pydantic model, so callers never parse free text:
- Anthropic: a single forced tool call whose `input_schema` is the model's JSON Schema.
- Ollama: `/api/chat` with `format` set to the JSON Schema.
Keep output models flat (Literal instead of Enum, no nested models) so the schema has no
`$defs`/`$ref`, which small local models handle poorly.
"""

from __future__ import annotations

from typing import Literal, Protocol, TypeVar

import anthropic
import httpx
from anthropic import AsyncAnthropic
from pydantic import BaseModel, ValidationError

from app.config import Settings

T = TypeVar("T", bound=BaseModel)

_TOOL_NAME = "submit"


class LLMError(RuntimeError):
    pass


class MissingAPIKeyError(LLMError):
    pass


class StructuredLLM(Protocol):
    async def generate(self, system: str, prompt: str, output: type[T]) -> T: ...


class AnthropicLLM:
    def __init__(self, model: str, client: AsyncAnthropic, max_tokens: int = 2048) -> None:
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
            tools=[
                {
                    "name": _TOOL_NAME,
                    "description": "Submit the final answer.",
                    "input_schema": output.model_json_schema(),
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tool_choice={"type": "tool", "name": _TOOL_NAME},
        )
        for block in msg.content:
            if block.type == "tool_use" and block.name == _TOOL_NAME:
                return output.model_validate(block.input)
        raise LLMError(f"no tool_use in response (stop_reason={msg.stop_reason})")


class MissingKeyLLM:
    """Stands in for Anthropic when no key is set, so nothing is sent and the app still starts.

    Given no key, the SDK would look for other credentials on the machine (which the user
    did not choose for this app) and may raise while the server is starting.
    """

    def __init__(self, model: str) -> None:
        self.model = model

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        raise MissingAPIKeyError("no Anthropic API key")


class OllamaLLM:
    def __init__(self, model: str, client: httpx.AsyncClient) -> None:
        self.model = model
        self.client = client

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
                "options": {"temperature": 0},
            },
        )
        r.raise_for_status()
        return output.model_validate_json(r.json()["message"]["content"])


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
        return "Anthropic APIキーが設定されていません（「設定」タブで入力してください）。"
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
        suffix = f": {detail}" if detail else "。"
        return f"Ollama リクエストエラー（HTTP {code}）{suffix}"
    if isinstance(exc, httpx.HTTPError):
        return f"LLM（{label}）との通信中にエラーが発生しました（{type(exc).__name__}）。"
    if isinstance(exc, (ValidationError, LLMError)):
        return f"LLM（{label}）から有効な構造化出力を受け取れませんでした。対応モデルか確認してください。"
    return f"LLM照合に失敗しました: {exc}"


def make_llm(
    provider: Literal["anthropic", "ollama"], model: str | None, settings: Settings
) -> StructuredLLM | None:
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
    if provider == "ollama":
        client = httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=settings.llm_timeout_seconds
        )
        return OllamaLLM(model, client)
    raise ValueError(f"unknown LLM provider: {provider}")
