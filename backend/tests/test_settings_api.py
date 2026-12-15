"""Settings tab API: edits .env without losing anything, never leaks secrets, applies at once."""

import io
from pathlib import Path

import pytest
from dotenv import dotenv_values

from app.config import get_settings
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
        "PAPERPILE_AUTO_SYNC",
        "SEARCH_PROVIDER",
        "OLLAMA_BASE_URL",
        "LLM_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("# メモ\nUNKNOWN_KEY=keep me  # note\nOLLAMA_BASE_URL=http://127.0.0.1:9\n")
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
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o640)
    update_env_file(path, {"K": "2"})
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
    text = env.read_text()
    assert "# メモ\nUNKNOWN_KEY=keep me  # note\n" in text
    assert read(text)["STRICT_LLM_MODEL"] == "qwen3:4b-instruct"
    # The running pipeline and the diagnostics both use the new model
    assert client.app.state.pipeline.verifier.llm.model == "qwen3:4b-instruct"
    assert client.get("/api/diagnostics").json()["llm_label"] == "ollama/qwen3:4b-instruct"


def test_secrets_are_never_returned(client, env):
    secrets = {
        "anthropic_api_key": "sk-ant-SECRET1",
        "gemini_api_key": "AIza-SECRET4",
        "tavily_api_key": "tvly-SECRET2",
        "paperpile_bib_url": "https://paperpile.com/eb/SECRET3/x.bib",
    }
    r = client.put("/api/settings", json=secrets)
    assert r.status_code == 200
    for res in (r, client.get("/api/settings"), client.get("/api/diagnostics")):
        assert "SECRET" not in res.text
    assert r.json()["secrets_set"] == {
        "anthropic_api_key": True,
        "gemini_api_key": True,
        "tavily_api_key": True,
        "semantic_scholar_api_key": False,
        "paperpile_bib_url": True,
    }
    # Other changes keep a stored key; an empty value removes it
    r = client.put("/api/settings", json={"search_provider": "tavily"})
    assert r.json()["secrets_set"]["anthropic_api_key"] is True
    r = client.put("/api/settings", json={"anthropic_api_key": ""})
    assert r.json()["secrets_set"]["anthropic_api_key"] is False


def test_bad_values_leave_the_file_alone(client, env):
    before = env.read_text()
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
    assert env.read_text() == before


def test_environment_variables_win_and_are_reported(client, env, monkeypatch):
    monkeypatch.setenv("STRICT_LLM_MODEL", "from-env")
    assert client.get("/api/settings").json()["overridden"] == ["strict_llm_model"]
    r = client.put("/api/settings", json={"strict_llm_model": "x"})
    assert r.status_code == 422 and "STRICT_LLM_MODEL" in r.json()["detail"]


def test_other_sites_cannot_change_settings(client, env):
    before = env.read_text()
    for origin in ("https://evil.example", "null"):
        r = client.put(
            "/api/settings",
            json={"ollama_base_url": "https://evil.example"},
            headers={"Origin": origin},
        )
        assert r.status_code == 403
    assert env.read_text() == before


def test_query_instruction_follows_the_embedding_model(client, env):
    """Copied from an older .env.example, the instruction must not stay for another model."""
    with env.open("a") as f:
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


def test_ollama_models_when_not_running(client, env):
    client.put("/api/settings", json={"llm_timeout_seconds": 30})  # reload with the closed port
    assert client.get("/api/settings/ollama-models").json() == {"reachable": False, "models": []}
