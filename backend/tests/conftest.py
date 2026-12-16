import pytest
from fastapi.testclient import TestClient

from app.config import get_settings


@pytest.fixture(autouse=True)
def away_from_dotenv(tmp_path, monkeypatch):
    """`Settings()` reads .env relative to the working directory. Using the developer's own
    would call their real (possibly paid) LLM, and the settings API would overwrite it."""
    (tmp_path / "backend").mkdir()
    monkeypatch.chdir(tmp_path / "backend")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("SOURCES_DIR", str(tmp_path / "sources"))
    monkeypatch.setenv("SEARCH_PROVIDER", "none")
    monkeypatch.setenv("STRICT_LLM_MODEL", "")  # never call a real LLM from tests
    monkeypatch.setenv("LIGHT_LLM_MODEL", "")
    monkeypatch.setenv("EMBEDDING_MODEL", "")
    monkeypatch.setenv("RERANKER_MODEL", "")
    monkeypatch.setenv("NLI_CHECK", "false")  # would download a model
    # A developer's .env must not make tests read their real library
    monkeypatch.setenv("PAPERPILE_DIR", "")
    monkeypatch.setenv("PAPERPILE_BIB", "")
    monkeypatch.setenv("PAPERPILE_BIB_URL", "")
    monkeypatch.setenv("PAPERPILE_API_KEY", "")
    monkeypatch.setenv("PAPERPILE_AUTO_SYNC", "false")
    get_settings.cache_clear()
    from app.main import app

    # A local host name, as the browser sends it (other hosts are refused)
    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c
    get_settings.cache_clear()
