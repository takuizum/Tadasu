"""Settings tab API: edits .env without losing anything, never leaks secrets, applies at once."""

import io
import sys
from pathlib import Path

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic
from dotenv import dotenv_values

from app.config import Settings, get_settings
from app.schemas import SettingsUpdate
from app.services import connection_test, model_list
from app.services.embeddings import QWEN3_QUERY_PREFIX, query_prefix
from app.services.env_file import update_env_file, updated_text

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


@pytest.fixture
def env(client, tmp_path, monkeypatch) -> Path:
    """The .env the API edits, with nothing pinned by environment variables."""
    for name in (
        "STRICT_LLM_PROVIDER",
        "STRICT_LLM_MODEL",
        "LIGHT_LLM_PROVIDER",
        "LIGHT_LLM_MODEL",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "TAVILY_API_KEY",
        "EMBEDDING_PROVIDER",
        "EMBEDDING_MODEL",
        "EMBEDDING_QUERY_PREFIX",
        "RERANKER_MODEL",
        "PAPERPILE_DIR",
        "PAPERPILE_BIB",
        "PAPERPILE_BIB_URL",
        "PAPERPILE_API_KEY",
        "PAPERPILE_AUTO_SYNC",
        "SEARCH_PROVIDER",
        "OLLAMA_BASE_URL",
        "LLM_TIMEOUT_SECONDS",
        "MAX_CONCURRENT_CLAIMS",
        "RERANKER_MIN_SCORE",
        "VECTOR_MIN_SIMILARITY",
        "MAX_EVIDENCE",
        "OLLAMA_NUM_CTX",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "# メモ\nUNKNOWN_KEY=keep me  # note\nOLLAMA_BASE_URL=http://127.0.0.1:9\n",
        encoding="utf-8",
    )
    get_settings.cache_clear()
    return path


def read(text: str) -> dict:
    return dotenv_values(stream=io.StringIO(text))


# ---- .env editing -----------------------------------------------------------------------


def test_only_the_given_keys_change():
    before = ENV_EXAMPLE.read_text(encoding="utf-8")
    after = updated_text(before, {"STRICT_LLM_MODEL": "qwen3:4b-instruct", "NEW_KEY": "x"})
    expected = before.replace("STRICT_LLM_MODEL=\n", "STRICT_LLM_MODEL=qwen3:4b-instruct\n")
    assert after == expected + "NEW_KEY=x\n"


@pytest.mark.parametrize(
    "value",
    [
        "/Users/a b/My Drive/Paperpile",
        "with # hash",
        'it\'s "quoted"',
        "back\\slash\\n",
        "two\nlines",
        "日本語",
        "#start",
        "",
    ],
)
@pytest.mark.parametrize("line", ["K=old", "K='old'  # note", "K=", "export k = old # note", "X=1"])
def test_values_survive_a_round_trip(value, line):
    after = updated_text(f"A=1\n{line}\n# end\n", {"K": value})
    assert read(after)["K"] == value
    assert read(after)["A"] == "1" and "# end" in after
    assert ("# note" in after) == ("# note" in line)


def test_last_duplicate_is_changed_and_expansion_is_refused():
    assert read(updated_text("K=1\nK=2\n", {"K": "3"}))["K"] == "3"
    with pytest.raises(ValueError):
        updated_text("", {"K": "${HOME}"})


def test_new_env_file_is_private_and_existing_mode_is_kept(tmp_path):
    path = tmp_path / ".env"
    update_env_file(path, {"K": "1"})
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600
        path.chmod(0o640)
    update_env_file(path, {"K": "2"})
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.glob(".*")] == [".env"]  # no temporary file left


# ---- API --------------------------------------------------------------------------------


def test_update_is_saved_and_applied_without_restart(client, env):
    r = client.put(
        "/api/settings",
        json={"strict_llm_provider": "ollama", "strict_llm_model": "qwen3:4b-instruct"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["values"]["strict_llm_model"] == "qwen3:4b-instruct"
    text = env.read_text(encoding="utf-8")
    assert "# メモ\nUNKNOWN_KEY=keep me  # note\n" in text
    assert read(text)["STRICT_LLM_MODEL"] == "qwen3:4b-instruct"
    # The running pipeline and the diagnostics both use the new model
    assert client.app.state.pipeline.verifier.llm.model == "qwen3:4b-instruct"
    assert client.get("/api/diagnostics").json()["llm_label"] == "ollama/qwen3:4b-instruct"


def test_secrets_are_never_returned(client, env):
    secrets = {
        "anthropic_api_key": "sk-ant-SECRET1",
        "gemini_api_key": "AIza-SECRET4",
        "openai_api_key": "sk-SECRET6",
        "tavily_api_key": "tvly-SECRET2",
        "paperpile_bib_url": "https://paperpile.com/eb/SECRET3/x.bib",
        "paperpile_api_key": "pp-SECRET5",
    }
    r = client.put("/api/settings", json=secrets)
    assert r.status_code == 200
    for res in (r, client.get("/api/settings"), client.get("/api/diagnostics")):
        assert "SECRET" not in res.text
    assert r.json()["secrets_set"] == {
        "anthropic_api_key": True,
        "gemini_api_key": True,
        "openai_api_key": True,
        "tavily_api_key": True,
        "semantic_scholar_api_key": False,
        "paperpile_bib_url": True,
        "paperpile_api_key": True,
    }
    # Other changes keep a stored key; an empty value removes it
    r = client.put("/api/settings", json={"search_provider": "tavily"})
    assert r.json()["secrets_set"]["anthropic_api_key"] is True
    r = client.put("/api/settings", json={"anthropic_api_key": ""})
    assert r.json()["secrets_set"]["anthropic_api_key"] is False


def test_bad_values_leave_the_file_alone(client, env):
    before = env.read_text(encoding="utf-8")
    for body in (
        {"paperpile_dir": "/no/such/folder"},
        {"paperpile_bib_url": "file:///etc/SECRET"},
        {"ollama_base_url": "localhost:11434"},
        {"strict_llm_model": "a\nALLOWED_HOSTS=[]"},
        {"anthropic_api_key": "${HOME}"},
        {"gemini_api_key": "ＡＩza"},
        {"llm_timeout_seconds": 0},
        {"allowed_hosts": ["evil.example"]},  # not editable here
        {"db_path": "/tmp/x"},
    ):
        r = client.put("/api/settings", json=body)
        assert r.status_code == 422, body
        if "paperpile_bib_url" in body:
            assert "SECRET" not in r.text
    assert env.read_text(encoding="utf-8") == before


def test_environment_variables_win_and_are_reported(client, env, monkeypatch):
    monkeypatch.setenv("STRICT_LLM_MODEL", "from-env")
    monkeypatch.delenv("NLI_CHECK")  # set by the `client` fixture
    assert client.get("/api/settings").json()["overridden"] == ["strict_llm_model"]
    r = client.put("/api/settings", json={"strict_llm_model": "x"})
    assert r.status_code == 422 and "STRICT_LLM_MODEL" in r.json()["detail"]


def test_other_sites_cannot_change_settings(client, env):
    before = env.read_text(encoding="utf-8")
    for origin in ("https://evil.example", "null"):
        r = client.put(
            "/api/settings",
            json={"ollama_base_url": "https://evil.example"},
            headers={"Origin": origin},
        )
        assert r.status_code == 403
    assert env.read_text(encoding="utf-8") == before


def test_query_instruction_follows_the_embedding_model(client, env):
    """Copied from an older .env.example, the instruction must not stay for another model."""
    with env.open("a", encoding="utf-8") as f:
        f.write(
            'EMBEDDING_QUERY_PREFIX="Instruct: Given a claim from a paper, '
            'retrieve passages that support or refute it\\nQuery: "\n'
        )
    get_settings.cache_clear()
    client.app.state.settings = get_settings()
    client.put("/api/settings", json={"embedding_model": "bge-m3"})
    assert query_prefix(get_settings()) == ""
    client.put("/api/settings", json={"embedding_model": "qwen3-embedding:0.6b"})
    assert query_prefix(get_settings()) == QWEN3_QUERY_PREFIX


def test_embedding_model_can_be_turned_off(client, env):
    assert get_settings().embedding_model == "qwen3-embedding:0.6b"  # on by default
    client.put("/api/settings", json={"embedding_model": ""})
    assert not get_settings().embedding_model and client.app.state.vectors is None


def test_saving_waits_for_a_running_sync(client, env, monkeypatch):
    monkeypatch.setattr(client.app.state.paperpile_sync_lock, "locked", lambda: True)
    r = client.put("/api/settings", json={"strict_llm_model": "x"})
    assert r.status_code == 409


# ---- advanced settings and connection test ----------------------------------------------


def test_advanced_settings_are_saved_and_checked(client, env):
    info = client.get("/api/settings").json()
    assert info["defaults"]["max_evidence"] == 12 and info["defaults"]["ollama_num_ctx"] == 16384
    r = client.put("/api/settings", json={"max_concurrent_claims": 2, "reranker_min_score": 0.05})
    assert r.status_code == 200, r.text
    assert read(env.read_text(encoding="utf-8"))["RERANKER_MIN_SCORE"] == "0.05"
    assert client.app.state.settings.max_concurrent_claims == 2
    assert r.json()["defaults"]["max_concurrent_claims"] == 4
    before = env.read_text(encoding="utf-8")
    for bad in ({"vector_min_similarity": 1.5}, {"max_evidence": 0}, {"ollama_num_ctx": None}):
        assert client.put("/api/settings", json=bad).status_code == 422
    assert env.read_text(encoding="utf-8") == before


def test_defaults_and_limits_match_the_settings():
    for name, field in SettingsUpdate.model_fields.items():
        if field.metadata:  # numbers with limits
            assert field.default == Settings.model_fields[name].default, name


class SampleLLM:
    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    async def generate(self, system, prompt, output):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return output(
            status=self.answer,
            rationale="",
            probability=0.1,
            supporting_evidence=[],
        )


def run_test(client, target, **changes):
    r = client.post("/api/settings/test", json={"target": target, "changes": changes})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    ("answer", "ok", "text"),
    [
        ("contradicted", True, "正しく判定"),
        ("supported", True, "見分けられませんでした"),
        (httpx.ConnectError("x"), False, "接続できません"),
    ],
)
def test_llm_is_tried_with_unsaved_values(client, env, monkeypatch, answer, ok, text):
    seen = []
    llm = SampleLLM(answer)

    def fake_make_llm(provider, model, settings):
        seen.append((provider, model, settings.gemini_api_key))
        return llm

    monkeypatch.setattr(connection_test, "make_llm", fake_make_llm)
    before = env.read_text(encoding="utf-8")
    result = run_test(
        client,
        "strict_llm",
        strict_llm_provider="gemini",
        strict_llm_model="m",
        gemini_api_key="SECRET",
    )
    assert result["ok"] is ok and text in result["message"]
    assert "SECRET" not in result["message"]
    assert seen == [("gemini", "m", "SECRET")] and len(llm.prompts) == 1
    assert env.read_text(encoding="utf-8") == before  # nothing is saved


def test_llm_test_without_model_or_key(client, env):
    assert "モデル名" in run_test(client, "light_llm")["message"]
    changes = {"strict_llm_provider": "anthropic", "strict_llm_model": "m"}
    result = run_test(client, "strict_llm", **changes)
    assert not result["ok"] and "APIキーが設定されていません" in result["message"]


@pytest.mark.parametrize(
    ("status", "ok", "text"), [(200, True, "1 件"), (401, False, "無効"), (432, False, "上限")]
)
def test_search_is_tried(client, env, monkeypatch, status, ok, text):
    def handler(request):
        assert request.headers["authorization"] == "Bearer KEY"
        return httpx.Response(status, json={"results": [{"title": "t", "url": "https://x"}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(client.app.state, "http", http)
    result = run_test(client, "search", search_provider="tavily", tavily_api_key="KEY")
    assert result["ok"] is ok and text in result["message"]


def test_connection_test_respects_locked_fields(client, env, monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    body = {"target": "strict_llm", "changes": {"ollama_base_url": "http://other:1"}}
    assert client.post("/api/settings/test", json=body).status_code == 422


# ---- model lists ------------------------------------------------------------------------


def models(client, provider, **changes):
    r = client.post("/api/settings/models", json={"provider": provider, "changes": changes})
    assert r.status_code == 200, r.text
    return r.json()


def use_http(client, monkeypatch, handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(client.app.state, "http", http)


def test_gemini_models_that_can_answer(client, env, monkeypatch):
    def handler(request):
        assert request.headers["x-goog-api-key"] == "SECRET" and "SECRET" not in str(request.url)
        answers, other = ["generateContent"], ["embedContent"]
        found = [
            ("models/gemini-4-hydrogen", "Gemini 4 Hydrogen", answers),
            ("models/gemini-4-hydrogen-image", "Image", answers),
            ("models/gemini-embedding-001", "Embedding", other),
            ("models/imagen-9", "Imagen", other),
        ]
        keys = ("name", "displayName", "supportedGenerationMethods")
        return httpx.Response(
            200, json={"models": [dict(zip(keys, m, strict=True)) for m in found]}
        )

    use_http(client, monkeypatch, handler)
    result = models(client, "gemini", gemini_api_key="SECRET")
    assert [m["id"] for m in result["models"]] == ["gemini-4-hydrogen"]
    assert result["models"][0]["label"] == "Gemini 4 Hydrogen"
    assert "GEMINI_API_KEY" not in env.read_text(encoding="utf-8")


def test_anthropic_models_that_can_answer(client, env, monkeypatch):
    def model(name, lifecycle="active"):
        return {
            "type": "model",
            "id": name,
            "display_name": name.upper(),
            "created_at": "2026-01-01T00:00:00Z",
            "lifecycle": lifecycle,
        }

    def handler(request):
        assert request.headers["authorization"] == "Bearer KEY"
        data = [model("claude-a"), model("claude-b", "retired")]
        body = {"data": data, "has_more": False, "first_id": "claude-a", "last_id": "claude-b"}
        return httpx2.Response(200, json=body)

    def fake_client(key):
        transport = httpx2.MockTransport(handler)
        return AsyncAnthropic(api_key=key, http_client=httpx2.AsyncClient(transport=transport))

    monkeypatch.setattr(model_list, "_anthropic_client", fake_client)
    result = models(client, "anthropic", anthropic_api_key="KEY")
    assert result["ok"], result
    assert [m["id"] for m in result["models"]] == ["claude-a"]


def test_ollama_models_are_split_by_use(client, env, monkeypatch):
    def handler(request):
        assert request.url == "http://other:1/api/tags"  # the URL typed on the page
        found = [
            {"name": "qwen3", "capabilities": ["tools", "completion"]},
            {"name": "bge-m3", "capabilities": ["embedding"]},
            {"name": "nomic-embed-text"},  # older Ollama
        ]
        return httpx.Response(200, json={"models": found})

    use_http(client, monkeypatch, handler)
    result = models(client, "ollama", ollama_base_url="http://other:1")
    kinds = {m["id"]: m["embedding"] for m in result["models"]}
    assert kinds == {"qwen3": False, "bge-m3": True, "nomic-embed-text": True}


@pytest.mark.parametrize(
    ("provider", "response", "text"),
    [
        ("gemini", None, "APIキーが設定されていません"),
        ("anthropic", None, "APIキーが設定されていません"),
        ("ollama", httpx.Response(200, json={"x": 1}), "読み取れません"),
        ("ollama", httpx.Response(200, text="<html>"), "読み取れません"),
        ("ollama", httpx.ConnectError("refused"), "接続できません"),
    ],
)
def test_no_model_list(client, env, monkeypatch, provider, response, text):
    def handler(request):
        assert response is not None, "nothing may be sent without a key"
        if isinstance(response, Exception):
            raise response
        return response

    use_http(client, monkeypatch, handler)
    result = models(client, provider)
    assert not result["ok"] and result["models"] == [] and text in result["message"]
