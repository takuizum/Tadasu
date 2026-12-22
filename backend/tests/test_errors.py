"""Failures are turned into messages that say what to do, and the diagnostics find their cause."""

import asyncio

import anthropic
import httpx
import httpx2
import pytest

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.routes_sources import _describe_url_fetch_error
from app.schemas import Claim, Evidence, SystemDiagnostics
from app.services.diagnostics import collect_diagnostics
from app.services.llm import AnthropicLLM, GeminiLLM, OllamaLLM, describe_llm_error, make_llm
from app.services.verifier import VerdictOutput, Verifier


def failure(llm) -> Exception:
    with pytest.raises(Exception) as e:
        asyncio.run(llm.generate("s", "p", VerdictOutput))
    return e.value


def anthropic_error(handler) -> Exception:
    client = anthropic.AsyncAnthropic(
        api_key="k",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return failure(AnthropicLLM("claude-x", client))


def ollama_error(handler) -> Exception:
    client = httpx.AsyncClient(
        base_url="http://localhost:11434", transport=httpx.MockTransport(handler)
    )
    return failure(OllamaLLM("qwen3", client))


# ---- LLM --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "APIキーが無効"),
        (403, "APIキーが無効"),
        (404, "「claude-x」が見つかりません"),
        (429, "利用上限"),
        (500, "HTTP 500"),
    ],
)
def test_anthropic_status_messages(status, expected):
    body = {"type": "error", "error": {"type": "x", "message": "m"}}
    exc = anthropic_error(lambda _: httpx2.Response(status, json=body))
    assert expected in describe_llm_error(exc, "anthropic", "claude-x")


def test_anthropic_network_messages():
    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    def hang(request):
        raise httpx2.ReadTimeout("slow", request=request)

    assert "接続できません" in describe_llm_error(anthropic_error(refuse), "anthropic", "m")
    assert "タイムアウト" in describe_llm_error(anthropic_error(hang), "anthropic", "m")


@pytest.mark.parametrize("key", [None, ""])
def test_missing_anthropic_key_message(key, monkeypatch):
    # The SDK would fall back to credentials found here, and raises when the file is broken
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", "/nonexistent")
    llm = make_llm("anthropic", "claude-x", Settings(_env_file=None, anthropic_api_key=key))
    assert "APIキーが設定されていません" in describe_llm_error(failure(llm), "anthropic", "x")


def test_ollama_messages():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    def hang(request):
        raise httpx.ReadTimeout("", request=request)

    def describe(handler):
        return describe_llm_error(ollama_error(handler), "ollama", "qwen3", timeout_seconds=30)

    assert "起動しているか" in describe(refuse)
    assert "上限 30 秒" in describe(hang)
    missing = describe(lambda _: httpx.Response(404, json={"error": "model 'qwen3' not found"}))
    assert "ollama pull qwen3" in missing
    assert "HTTP 400" in describe(lambda _: httpx.Response(400, json={"error": "bad"}))
    too_long = {"error": "request (5051 tokens) exceeds the available context size (4096 tokens)"}
    assert "詳細設定" in describe(lambda _: httpx.Response(400, json=too_long))
    not_json = describe(lambda _: httpx.Response(200, json={"message": {"content": "hello"}}))
    assert "構造化出力" in not_json


def gemini_error(handler) -> Exception:
    client = httpx.AsyncClient(base_url="https://g", transport=httpx.MockTransport(handler))
    return failure(GeminiLLM("gemini-x", client, "key"))


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        # What the real API answered to a wrong key (2026-12-15)
        (
            400,
            {"message": "API key not valid.", "details": [{"reason": "API_KEY_INVALID"}]},
            "APIキーが無効",
        ),
        (400, {"message": "User location is not supported"}, "User location"),
        (402, {}, "前払い残高"),
        (403, {}, "APIキーが無効"),
        (404, {}, "「gemini-x」が見つかりません"),
        (429, {"details": [{"@type": "x/google.rpc.RetryInfo", "retryDelay": "3600s"}]}, "上限"),
    ],
)
def test_gemini_status_messages(status, error, expected):
    exc = gemini_error(lambda _: httpx.Response(status, json={"error": error}))
    assert expected in describe_llm_error(exc, "gemini", "gemini-x")


def test_gemini_network_and_key_messages():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    assert "Gemini API に接続" in describe_llm_error(gemini_error(refuse), "gemini", "m")
    llm = make_llm("gemini", "m", Settings(_env_file=None, gemini_api_key=""))
    assert "Gemini APIキーが設定" in describe_llm_error(failure(llm), "gemini", "m")


def test_failed_second_stage_keeps_first_verdict_and_reports_error():
    verdict = VerdictOutput(
        status="contradicted",
        rationale="数値が違う",
        probability=0.1,
        rewrite_priority=3,
        supporting_evidence=[1],
        suggestion="",
    )

    class Light:
        model = "light"

        async def generate(self, *_):
            return verdict

    class Broken:
        model = "strict"

        async def generate(self, *_):
            raise httpx.ConnectError("refused")

    verifier = Verifier(Settings(_env_file=None), Broken(), light_llm=Light())
    claim = Claim(id="c", segment_hash="h", start=0, end=2, text="主張")
    evidence = [Evidence(source="local", title="t", snippet="s")]
    r = asyncio.run(verifier.verify(claim, evidence))
    assert r.status == "contradicted" and r.probability == 0.1
    assert r.error and "接続できません" in r.error


# ---- fetching a URL ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "アクセスが拒否"),
        (403, "アクセスが拒否"),
        (404, "見つかりません"),
        (429, "429"),
        (503, "サーバーエラー"),
        (418, "HTTP 418"),
    ],
)
def test_url_fetch_status_messages(status, expected):
    request = httpx.Request("GET", "https://example.com")
    exc = httpx.HTTPStatusError(
        "x", request=request, response=httpx.Response(status, request=request)
    )
    assert expected in _describe_url_fetch_error(exc)


def test_url_fetch_network_messages():
    assert "タイムアウト" in _describe_url_fetch_error(httpx.ReadTimeout(""))
    assert "接続できません" in _describe_url_fetch_error(httpx.ConnectError(""))
    assert "RemoteProtocolError" in _describe_url_fetch_error(httpx.RemoteProtocolError(""))


# ---- diagnostics ------------------------------------------------------------------------


def diagnose(handler=None, *, with_paper=True, **settings) -> SystemDiagnostics:
    store = SqliteStore(":memory:")
    if with_paper:
        store.upsert_paper(PaperMeta(path="/a.pdf", title="A"), [(1, "text")])

    def unexpected(request):
        raise AssertionError(f"unexpected request: {request.url}")

    async def go():
        transport = httpx.MockTransport(handler or unexpected)
        async with httpx.AsyncClient(transport=transport) as http:
            base = {"anthropic_api_key": None, "strict_llm_model": None, "light_llm_model": None}
            base |= {"embedding_model": None, "search_provider": "none"}
            return await collect_diagnostics(
                Settings(_env_file=None, **(base | settings)), store, http
            )

    return asyncio.run(go())


def codes(d: SystemDiagnostics) -> dict[str, str]:
    return {i.code: i.level for i in d.issues}


def tags(*names: str):
    return lambda _: httpx.Response(200, json={"models": [{"name": n} for n in names]})


def test_diagnostics_nothing_configured():
    d = diagnose(with_paper=False)
    assert codes(d) == {"llm_unconfigured": "warning", "no_evidence_sources": "warning"}
    assert not d.llm_configured and not d.has_any_sources


def test_diagnostics_missing_keys():
    d = diagnose(strict_llm_provider="anthropic", strict_llm_model="m", search_provider="tavily")
    assert codes(d) == {"anthropic_key_missing": "error", "tavily_key_missing": "error"}
    d = diagnose(light_llm_provider="gemini", light_llm_model="m", gemini_api_key="")
    assert codes(d) == {"gemini_key_missing": "error"}
    assert (
        diagnose(strict_llm_provider="gemini", strict_llm_model="m", gemini_api_key="k").issues
        == []
    )


def test_diagnostics_ollama():
    use = {"strict_llm_provider": "ollama", "strict_llm_model": "qwen3"}
    assert codes(diagnose(tags("qwen3:latest"), **use)) == {}
    assert codes(diagnose(tags("other"), **use)) == {"ollama_model_missing": "error"}
    assert codes(diagnose(tags("qwen3:latest"), **use, embedding_model="e")) == {
        "ollama_embedding_missing": "warning"
    }

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    assert codes(diagnose(refuse, **use)) == {"ollama_unreachable": "error"}
    # Something else answers on that port
    html = diagnose(lambda _: httpx.Response(200, text="<html>"), **use)
    assert codes(html) == {"ollama_unreachable": "error"}


def test_diagnostics_api(client):
    body = client.get("/api/diagnostics").json()
    assert body["llm_configured"] is False
    assert "llm_unconfigured" in [i["code"] for i in body["issues"]]


@pytest.mark.parametrize(
    "flag, code", [("nli_failed", "nli_unavailable"), ("nli_downloading", "nli_downloading")]
)
def test_diagnostics_second_opinion_not_running(flag, code):
    async def go():
        async with httpx.AsyncClient() as http:
            s = Settings(_env_file=None, embedding_model=None, nli_check=True)
            return await collect_diagnostics(s, SqliteStore(":memory:"), http, **{flag: True})

    assert codes(asyncio.run(go()))[code] == "warning"


def openai_error(handler) -> Exception:
    llm = make_llm("openai", "m", Settings(_env_file=None, openai_base_url="http://x/v1"))
    llm.client = httpx.AsyncClient(base_url="http://x/v1/", transport=httpx.MockTransport(handler))
    return failure(llm)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, {"error": {"message": "Incorrect API key"}}, "APIキーが無効"),
        (404, {"error": "model not found"}, "/chat/completions の手前"),
        (429, {}, "利用上限"),
        (
            400,
            {"error": {"message": "response_format json_schema is not supported"}},
            "JSON Schema",
        ),
        (400, {"error": {"message": "something else"}}, "something else"),
        (503, {}, "混み合って"),
    ],
)
def test_openai_compatible_status_messages(status, body, expected):
    exc = openai_error(lambda _: httpx.Response(status, json=body))
    assert expected in describe_llm_error(exc, "openai", "m")


def test_openai_compatible_unreachable_names_the_url_setting():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    assert "URL を確認" in describe_llm_error(openai_error(refuse), "openai", "m")
