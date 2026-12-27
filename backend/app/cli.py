"""`tadasu`: start the server and open the browser (in a checkout, build the frontend first).

One process serves both the API and the built frontend (see main.FRONTEND_DIST), so there
is nothing else to start. Development still uses two processes (uvicorn --reload + Vite).
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import warnings
import webbrowser
from pathlib import Path

import httpx

from app.paths import FRONTEND_DIR, IS_CHECKOUT, WEB_DIR, code_version, home_dir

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
    return _running_code(url) is not None


def _running_code(url: str) -> str | None:
    """Code version of the Tadasu at `url`; "" from versions that did not report it yet."""
    try:
        resp = httpx.get(f"{url}/api/health", timeout=1)
        return str(resp.json().get("code", "")) if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


def _port_is_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _open_when_ready(url: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_running(url):
            webbrowser.open(url)
            return
        time.sleep(0.3)


def _import(source: Path, home: Path) -> None:
    from app.importer import ImportFailed, import_from

    try:
        done = import_from(source, home)
    except (ImportFailed, OSError, sqlite3.Error) as e:
        sys.exit(f"取り込めませんでした。{e}")
    print(f"{home} に取り込みました（元のフォルダはそのままです）。")
    for line in done:
        print(f"  - {line}")


def _install_app() -> None:
    from app.mac_app import AppInstallError, build_app

    # The path it was started by (~/.local/bin/tadasu for uv tool), which upgrades keep
    tadasu = Path(sys.argv[0]).absolute()
    try:
        app = build_app(Path.home() / "Applications", tadasu)
    except (AppInstallError, OSError) as e:
        sys.exit(f"起動用のアプリを作れませんでした。{e}")
    print(f"起動用のアプリを作りました: {app}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tadasu", description="Tadasu を起動します")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを開かない")
    parser.add_argument(
        "--import-from",
        type=Path,
        metavar="フォルダ",
        help="以前のフォルダ（リポジトリ）の設定とデータをコピーして終わる",
    )
    if sys.platform == "darwin" and not IS_CHECKOUT:
        parser.add_argument(
            "--install-app",
            action="store_true",
            help="起動用の Tadasu.app を ~/Applications に作って終わる",
        )
    if IS_CHECKOUT:
        parser.add_argument("--rebuild", action="store_true", help="画面を必ずビルドし直す")
    args = parser.parse_args(argv)

    if getattr(args, "install_app", False):
        _install_app()
        return
    home = home_dir()
    if args.import_from:
        _import(args.import_from, home)
        return
    # .env and data/ are relative to the working directory. Private: .env holds API keys
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chdir(home)
    url = f"http://localhost:{args.port}"

    if (running := _running_code(url)) is not None:
        if running != code_version():
            how = (
                "Dock の Tadasu を終了するか、起動したターミナルで Ctrl+C を押してから、"
                if sys.platform == "darwin"
                else "起動したターミナルで Ctrl+C を押して終了してから、"
            )
            sys.exit(
                f"更新前の Tadasu が動いたままです: {url}\n{how}もう一度起動してください。"
            )
        print(f"Tadasu はすでに起動しています: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return

    if not _port_is_free(args.port):
        sys.exit(
            f"ポート {args.port} はほかのアプリが使っています。"
            "そのアプリを終了してから、もう一度起動してください"
            "（ターミナルからなら --port で別のポートも使えます）。"
        )

    if IS_CHECKOUT:
        try:
            build_frontend(force=args.rebuild)
        except subprocess.CalledProcessError as e:
            sys.exit(f"画面のビルドに失敗しました（終了コード {e.returncode}）。")
    elif not (WEB_DIR / "index.html").is_file():
        sys.exit("画面のファイルがありません。Tadasu をインストールし直してください。")

    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    print(f"Tadasu: {url}  （終了は Ctrl+C）\n保存先: {home}", flush=True)

    # urllib3 (pulled in by trafilatura) warns about optional SOCKS support when a proxy is
    # set in the environment; irrelevant to a local app and confusing at startup
    warnings.filterwarnings("ignore", message="SOCKS support")
    import uvicorn

    # Loopback only, on purpose (no --host option): the API has no login, and a request from
    # another machine could simply claim Host: localhost.
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
