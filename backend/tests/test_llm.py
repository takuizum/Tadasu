"""LLM clients against mocked HTTP: checks request shape and response parsing."""

import asyncio
import json

import httpx
import httpx2  # the Anthropic SDK uses httpx2, not httpx
import pytest
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from app.config import Settings
from app.services import llm as llm_module
from app.services.llm import (
    AnthropicLLM,
    GeminiLLM,
    LLMError,
    OllamaLLM,
    RefusalError,
    describe_llm_error,
)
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
        "supporting_evidence": [1],
        "truth_probability": 0.9,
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
    assert seen["options"] == {"temperature": 0, "num_ctx": 16384, "num_predict": 2048}
    assert seen["messages"][0] == {"role": "system", "content": "sys"}


def test_ollama_answer_cut_off_is_an_error():
    body = {"message": {"content": '{"answer": "4'}, "done_reason": "length"}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    client = httpx.AsyncClient(base_url="http://o", transport=transport)
    with pytest.raises(LLMError, match="num_predict") as e:
        asyncio.run(OllamaLLM("qwen", client).generate("sys", "q", Out))
    assert "構造化出力" in describe_llm_error(e.value, "ollama", "qwen")


def gemini_llm(*responses: httpx.Response) -> tuple[GeminiLLM, list[httpx.Request]]:
    """Answers with `responses` in turn."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[len(seen) - 1]

    client = httpx.AsyncClient(base_url="https://g", transport=httpx.MockTransport(handler))
    return GeminiLLM("gemini-4-hydrogen", client, "KEY"), seen


def gemini_answer(text='{"answer": "ok"}', reason="STOP") -> httpx.Response:
    parts = [{"text": "let me think", "thought": True}, {"text": text}]
    candidate = {"content": {"parts": parts}, "finishReason": reason}
    return httpx.Response(200, json={"candidates": [candidate]})


def test_gemini_request_and_answer_without_thoughts():
    llm, seen = gemini_llm(gemini_answer())
    assert asyncio.run(llm.generate("sys", "q", Out)) == Out(answer="ok")
    [request] = seen
    assert request.url == "https://g/v1beta/models/gemini-4-hydrogen:generateContent"
    assert request.headers["x-goog-api-key"] == "KEY"
    body = json.loads(request.content)
    assert body["store"] is False
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    fmt = body["generationConfig"]["responseFormat"]["text"]
    assert fmt["mimeType"] == "APPLICATION_JSON" and fmt["schema"]["required"] == ["answer"]


def test_gemini_model_name_cannot_change_the_path():
    llm, seen = gemini_llm(gemini_answer(), gemini_answer())
    llm.model = "models/gemini-x"  # as the API itself lists them
    asyncio.run(llm.generate("sys", "q", Out))
    llm.model = "../files?x="
    asyncio.run(llm.generate("sys", "q", Out))
    paths = [r.url.raw_path.decode() for r in seen]
    assert paths[0] == "/v1beta/models/gemini-x:generateContent"
    assert paths[1] == "/v1beta/models/..%2Ffiles%3Fx%3D:generateContent"


def test_gemini_waits_as_told_when_rate_limited(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(llm_module.asyncio, "sleep", sleep)
    info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"}
    limited = httpx.Response(429, json={"error": {"code": 429, "details": [info]}})
    llm, seen = gemini_llm(limited, httpx.Response(503, text="busy"), gemini_answer())
    assert asyncio.run(llm.generate("sys", "q", Out)) == Out(answer="ok")
    assert waits == [17.0, 2.0] and len(seen) == 3

    info["retryDelay"] = "3600s"  # used up for the day: do not keep the user waiting
    llm, seen = gemini_llm(httpx.Response(429, json={"error": {"details": [info]}}))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(llm.generate("sys", "q", Out))
    assert len(seen) == 1


def test_gemini_blocked_or_unfinished_answers_are_errors():
    blocked = httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    for response, expected in (
        (blocked, RefusalError),
        (gemini_answer(reason="RECITATION"), RefusalError),
        (gemini_answer('{"answer": "o', "MAX_TOKENS"), LLMError),
        (httpx.Response(200, json={}), LLMError),
    ):
        llm, _ = gemini_llm(response)
        with pytest.raises(expected):
            asyncio.run(llm.generate("sys", "q", Out))


def openai_llm(body: dict, base_url: str = "http://localhost:1234/v1", key: str | None = None):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    settings = Settings(_env_file=None, openai_base_url=base_url, openai_api_key=key)
    llm = llm_module.make_llm("openai", "m", settings)
    llm.client = httpx.AsyncClient(
        base_url=llm.client.base_url, transport=httpx.MockTransport(handler)
    )
    return llm, seen


def openai_answer(content='{"answer": "ok"}', finish="stop", **message) -> dict:
    return {"choices": [{"message": {"content": content, **message}, "finish_reason": finish}]}


def test_openai_compatible_request_and_answer():
    llm, seen = openai_llm(openai_answer(), key="sk-x")
    assert asyncio.run(llm.generate("sys", "q", Out)) == Out(answer="ok")
    request = seen[0]
    assert str(request.url) == "http://localhost:1234/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-x"
    body = json.loads(request.content)
    schema = body["response_format"]["json_schema"]
    assert schema["strict"] is True and schema["schema"]["additionalProperties"] is False
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    # No options some services reject; `store` only where it is known
    assert not {"temperature", "max_tokens", "max_completion_tokens", "store"} & set(body)


def test_openai_compatible_sends_no_key_when_none_and_store_only_to_openai():
    llm, seen = openai_llm(openai_answer())
    asyncio.run(llm.generate("sys", "q", Out))
    assert "authorization" not in seen[0].headers
    llm, seen = openai_llm(openai_answer(), base_url="https://api.openai.com/v1/", key="k")
    asyncio.run(llm.generate("sys", "q", Out))
    assert str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    assert json.loads(seen[0].content)["store"] is False


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (openai_answer(finish="length", content='{"answer": "o'), LLMError),
        (openai_answer(content=None, refusal="no"), RefusalError),
        (openai_answer(finish="content_filter"), RefusalError),
        ({"choices": []}, LLMError),
    ],
)
def test_openai_compatible_unfinished_or_refused_answers(body, error):
    llm, _ = openai_llm(body)
    with pytest.raises(error):
        asyncio.run(llm.generate("sys", "q", Out))


def test_openai_compatible_strips_unsupported_constraints_for_verdict_output():
    from app.services.verifier import VerdictOutput

    payload = json.dumps(
        {
            "rationale": "主張と根拠[1]が一致する。",
            "status": "supported",
            "supporting_evidence": [1],
            "truth_probability": 0.95,
        }
    )
    llm, seen = openai_llm(openai_answer(content=payload), key="sk-x")
    verdict = asyncio.run(llm.generate("sys", "q", VerdictOutput))
    assert verdict.status == "supported" and verdict.probability == 0.95
    schema = json.loads(seen[0].content)["response_format"]["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    prob_schema = schema["properties"]["truth_probability"]
    assert "minimum" not in prob_schema and "maximum" not in prob_schema
