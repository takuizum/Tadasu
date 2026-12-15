"""LLM clients against mocked HTTP: checks request shape and response parsing."""

import asyncio
import json

import httpx
import httpx2  # the Anthropic SDK uses httpx2, not httpx
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from app.services.llm import AnthropicLLM, OllamaLLM


class Out(BaseModel):
    answer: str


def test_anthropic_forces_tool_and_parses_input():
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.update(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "submit", "input": {"answer": "42"}}
                ],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    client = AsyncAnthropic(
        api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )
    out = asyncio.run(AnthropicLLM("m", client).generate("sys", "q", Out))
    assert out == Out(answer="42")
    assert seen["tool_choice"] == {"type": "tool", "name": "submit"}
    assert seen["tools"][0]["input_schema"]["properties"]["answer"]["type"] == "string"
    assert seen["tools"][0]["cache_control"] == {"type": "ephemeral"}
    assert seen["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]


def test_ollama_sends_schema_format_and_parses_content():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"answer": "ok"}'}})

    client = httpx.AsyncClient(base_url="http://o", transport=httpx.MockTransport(handler))
    out = asyncio.run(OllamaLLM("qwen", client).generate("sys", "q", Out))
    assert out == Out(answer="ok")
    assert seen["format"]["required"] == ["answer"] and seen["stream"] is False
    assert seen["think"] is False
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
