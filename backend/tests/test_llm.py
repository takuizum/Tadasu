"""LLM clients against mocked HTTP: checks request shape and response parsing."""

import asyncio
import json

import httpx
import httpx2  # the Anthropic SDK uses httpx2, not httpx
import pytest
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from app.services.llm import AnthropicLLM, LLMError, OllamaLLM, describe_llm_error
from app.services.verifier import VerdictOutput


class Out(BaseModel):
    answer: str


def anthropic_llm(content, stop_reason, seen=None) -> AnthropicLLM:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.update(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return AnthropicLLM("m", AsyncAnthropic(api_key="test", http_client=http))


def test_anthropic_uses_structured_output_and_skips_thinking():
    seen = {}
    content = [
        {"type": "thinking", "thinking": "", "signature": "s"},
        {"type": "text", "text": '{"answer": "42"}'},
    ]
    out = asyncio.run(anthropic_llm(content, "end_turn", seen).generate("sys", "q", Out))
    assert out == Out(answer="42")
    # Opus 5.5 / Sonnet 5.5 reject a forced tool call and sampling parameters with a 400
    assert not {"tool_choice", "tools", "temperature", "top_p", "top_k"} & set(seen)
    assert seen["output_config"]["format"]["type"] == "json_schema"
    assert seen["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]


def test_anthropic_schema_has_no_unsupported_limits():
    seen = {}
    answer = {
        "status": "supported",
        "rationale": "r",
        "probability": 0.9,
        "rewrite_priority": 0,
        "supporting_evidence": [1],
        "suggestion": None,
    }
    llm = anthropic_llm([{"type": "text", "text": json.dumps(answer)}], "end_turn", seen)
    assert asyncio.run(llm.generate("sys", "q", VerdictOutput)).status == "supported"
    schema = seen["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(answer)
    assert not any({"minimum", "maximum"} & set(p) for p in schema["properties"].values())


@pytest.mark.parametrize(
    ("stop_reason", "message"), [("refusal", "断りました"), ("max_tokens", "構造化出力")]
)
def test_anthropic_unfinished_answer_is_an_error(stop_reason, message):
    llm = anthropic_llm([{"type": "text", "text": '{"answer": "4'}], stop_reason)
    with pytest.raises(LLMError) as e:
        asyncio.run(llm.generate("sys", "q", Out))
    assert message in describe_llm_error(e.value, "anthropic", "m")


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
    assert seen["options"] == {"temperature": 0, "num_ctx": 16384}
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
