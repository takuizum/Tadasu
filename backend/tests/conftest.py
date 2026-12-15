import pytest
from fastapi.testclient import TestClient

from app.config import get_settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("SOURCES_DIR", str(tmp_path / "sources"))
    monkeypatch.setenv("SEARCH_PROVIDER", "none")
    monkeypatch.setenv("STRICT_LLM_MODEL", "")  # never call a real LLM from tests
    monkeypatch.setenv("EMBEDDING_MODEL", "")
    get_settings.cache_clear()
    from app.main import app

    # A local host name, as the browser sends it (other hosts are refused)
    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c
    get_settings.cache_clear()
