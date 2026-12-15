import os

from fastapi.testclient import TestClient

from app import cli


def _touch(path, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    os.utime(path, (mtime, mtime))


def test_needs_build_when_missing_or_sources_newer(tmp_path):
    assert cli.needs_build(tmp_path)  # no dist yet
    _touch(tmp_path / "src" / "App.tsx", 100)
    _touch(tmp_path / "dist" / "index.html", 200)
    assert not cli.needs_build(tmp_path)
    _touch(tmp_path / "src" / "lib" / "new.ts", 300)  # edited after the last build
    assert cli.needs_build(tmp_path)


def test_needs_install_follows_lockfile(tmp_path):
    assert cli.needs_install(tmp_path)
    _touch(tmp_path / "package-lock.json", 100)
    _touch(tmp_path / "node_modules" / ".package-lock.json", 200)
    assert not cli.needs_install(tmp_path)
    _touch(tmp_path / "package-lock.json", 300)
    assert cli.needs_install(tmp_path)


def test_built_frontend_is_served_next_to_api(client: TestClient):
    from app.main import FRONTEND_DIST

    assert client.get("/api/health").json() == {"status": "ok"}
    if (FRONTEND_DIST / "index.html").is_file():
        r = client.get("/")
        assert r.status_code == 200 and '<div id="root"' in r.text
