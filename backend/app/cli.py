"""`uv run tadasu`: build the frontend if needed, start the server, open the browser.

One process serves both the API and the built frontend (see main.FRONTEND_DIST), so there
is nothing else to start. Development still uses two processes (uvicorn --reload + Vite).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
import warnings
import webbrowser
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
# Inputs of the frontend build: if any is newer than dist/index.html, rebuild
BUILD_INPUTS = ["src", "index.html", "package.json", "package-lock.json", "vite.config.ts"]


def _newest_mtime(paths: list[Path]) -> float:
    newest = 0.0
    for p in paths:
        if p.is_file():
            newest = max(newest, p.stat().st_mtime)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    newest = max(newest, f.stat().st_mtime)
    return newest


def needs_build(frontend: Path = FRONTEND_DIR) -> bool:
    index = frontend / "dist" / "index.html"
    if not index.is_file():
        return True
    return _newest_mtime([frontend / p for p in BUILD_INPUTS]) > index.stat().st_mtime


def needs_install(frontend: Path = FRONTEND_DIR) -> bool:
    marker = frontend / "node_modules" / ".package-lock.json"  # written by npm install
    lock = frontend / "package-lock.json"
    return not marker.is_file() or (
        lock.is_file() and lock.stat().st_mtime > marker.stat().st_mtime
    )


def build_frontend(force: bool = False) -> None:
    if not force and not needs_build():
        return
    npm = shutil.which("npm")
    if npm is None:
        sys.exit("画面のビルドに npm（Node.js）が必要です。Node.js をインストールしてください。")
    if needs_install():
        print("フロントエンドの依存をインストールしています…", flush=True)
        subprocess.run([npm, "install"], cwd=FRONTEND_DIR, check=True)
    print("画面をビルドしています…", flush=True)
    subprocess.run([npm, "run", "build"], cwd=FRONTEND_DIR, check=True)


def _is_running(url: str) -> bool:
    try:
        return httpx.get(f"{url}/api/health", timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


def _open_when_ready(url: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_running(url):
            webbrowser.open(url)
            return
        time.sleep(0.3)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tadasu", description="Tadasu を起動します")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを開かない")
    parser.add_argument("--rebuild", action="store_true", help="画面を必ずビルドし直す")
    args = parser.parse_args(argv)

    # Same working directory as `uv run uvicorn` in backend/: .env and data/ resolve as before
    os.chdir(BACKEND_DIR)
    url = f"http://localhost:{args.port}"

    if _is_running(url):
        print(f"Tadasu はすでに起動しています: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return

    try:
        build_frontend(force=args.rebuild)
    except subprocess.CalledProcessError as e:
        sys.exit(f"画面のビルドに失敗しました（終了コード {e.returncode}）。")

    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    print(f"Tadasu: {url}  （終了は Ctrl+C）", flush=True)

    # urllib3 (pulled in by trafilatura) warns about optional SOCKS support when a proxy is
    # set in the environment; irrelevant to a local app and confusing at startup
    warnings.filterwarnings("ignore", message="SOCKS support")
    import uvicorn

    # Loopback only, on purpose (no --host option): the API has no login, and a request from
    # another machine could simply claim Host: localhost.
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
