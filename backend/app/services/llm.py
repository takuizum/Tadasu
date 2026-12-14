"""Thin structured-output LLM clients.

Every call returns an instance of a Pydantic model, so callers never parse free text:
- Anthropic: a single forced tool call whose `input_schema` is the model's JSON Schema.
- Ollama: `/api/chat` with `format` set to the JSON Schema.
Keep output models flat (Literal instead of Enum, no nested models) so the schema has no
`$defs`/`$ref`, which small local models handle poorly.
"""

from __future__ import annotations

from typing import Literal, Protocol, TypeVar

import httpx
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from app.config import Settings

T = TypeVar("T", bound=BaseModel)

_TOOL_NAME = "submit"


class LLMError(RuntimeError):
    pass


class StructuredLLM(Protocol):
    async def generate(self, system: str, prompt: str, output: type[T]) -> T: ...


class AnthropicLLM:
    def __init__(self, model: str, client: AsyncAnthropic, max_tokens: int = 1024) -> None:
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


class OllamaLLM:
    def __init__(self, model: str, client: httpx.AsyncClient) -> None:
        self.model = model
        self.client = client

    async def generate(self, system: str, prompt: str, output: type[T]) -> T:
        r = await self.client.post(
            "/api/chat",
            json={
                "model": self.model,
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


def make_llm(
    provider: Literal["anthropic", "ollama"], model: str | None, settings: Settings
) -> StructuredLLM | None:
    if not model:
        return None
    if provider == "anthropic":
        client = AsyncAnthropic(
            api_key=settings.anthropic_api_key,  # None → SDK reads ANTHROPIC_API_KEY
            timeout=settings.llm_timeout_seconds,
        )
        return AnthropicLLM(model, client)
    if provider == "ollama":
        client = httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=settings.llm_timeout_seconds
        )
        return OllamaLLM(model, client)
    raise ValueError(f"unknown LLM provider: {provider}")
