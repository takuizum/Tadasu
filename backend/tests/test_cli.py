import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.paths import BACKEND_DIR, code_version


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
    from app.paths import WEB_DIR

    assert client.get("/api/health").json()["status"] == "ok"
    if (WEB_DIR / "index.html").is_file():
        r = client.get("/")
        assert r.status_code == 200 and '<div id="root"' in r.text


@pytest.mark.parametrize(("home", "expected"), [("", "('.env', '../.env')"), ("x", "('.env',)")])
def test_tadasu_home_keeps_settings_inside(home, expected):
    """A checkout also reads ../.env, which must not become e.g. /tmp/.env."""
    code = "from app.paths import ENV_FILES; print(ENV_FILES)"
    env = {**os.environ, "TADASU_HOME": home}
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env, capture_output=True, text=True
    )
    assert out.stdout.strip() == expected


@pytest.mark.parametrize(("code", "stale"), [(code_version(), False), ("1", True), ("", True)])
def test_server_left_from_before_an_update_is_reported(monkeypatch, tmp_path, code, stale):
    """It would serve the new page from the old program, which then refuses new settings."""
    monkeypatch.setenv("TADASU_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_running_code", lambda url: code)
    if stale:
        with pytest.raises(SystemExit, match="Ctrl"):
            cli.main(["--no-browser"])
    else:
        cli.main(["--no-browser"])


def test_port_taken_by_another_app_is_reported(monkeypatch, tmp_path):
    """uvicorn would only log an English bind error; the Mac app shows this message instead."""
    import socket

    monkeypatch.setenv("TADASU_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_running_code", lambda url: None)  # not a Tadasu
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(SystemExit, match=f"ポート {port} はほかのアプリ"):
            cli.main(["--no-browser", "--port", str(port)])
