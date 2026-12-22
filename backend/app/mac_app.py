"""`tadasu --install-app`: a Tadasu.app in ~/Applications that starts the installed `tadasu`.

The app is an AppleScript applet made on the user's own Mac with osacompile, so it is not
downloaded and needs no notarization. It stays open while the server runs: its Dock icon is
how the user sees Tadasu is running, clicking it opens the page again, and quitting it stops
the server (the CLI in a terminal still works as before).

The server runs in a subshell that records its pid and, once it ends, its exit status. Only a
server whose status is not yet written is killed, so a pid that has since been reused by another
program is never signalled. Besides the quit handler, a watcher stops the server once the applet
process is gone by any means (Force Quit, a crash, install.sh's update), which needs no Apple
Event and so no Automation permission.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from app.paths import APP_DIR

APP_NAME = "Tadasu.app"
BUNDLE_ID = "io.github.takuizum.tadasu"
ICON = APP_DIR / "assets" / "Tadasu.icns"
PORT = 8000

SCRIPT = """\
property tadasu : {tadasu}
property logDir : {log_dir}
property appURL : "http://localhost:{port}"

on run
	startServer()
end run

-- The Dock icon was clicked while the app was open
on reopen
	if serverUp() then
		open location appURL
	else
		startServer()
	end if
end reopen

on quit
	stopServer()
	continue quit
end quit

on serverUp()
	try
		do shell script "/usr/bin/curl -fs -m 2 -o /dev/null " & quoted form of (appURL & "/api/health")
		return true
	on error
		return false
	end try
end serverUp

on startServer()
	set pidFile to logDir & "/server.pid"
	set statusFile to logDir & "/server.status"
	set logFile to logDir & "/tadasu.log"
	do shell script "mkdir -p " & quoted form of logDir & " && rm -f " & quoted form of pidFile & " " & quoted form of statusFile & " && (" & quoted form of tadasu & " --port {port} >> " & quoted form of logFile & " 2>&1 & echo $! > " & quoted form of pidFile & "; wait $!; echo $? > " & quoted form of statusFile & ") > /dev/null 2>&1 & app=$PPID; (while kill -0 $app 2>/dev/null; do sleep 2; done; [ -e " & quoted form of statusFile & " ] || kill $(cat " & quoted form of pidFile & ")) > /dev/null 2>&1 &"
	-- tadasu opens the browser itself once the page is ready
	repeat 240 times
		delay 0.5
		try
			set code to do shell script "cat " & quoted form of statusFile
		on error
			set code to ""
		end try
		if code is "0" then
			-- Another Tadasu was already running and has been opened: nothing of ours to keep
			quit
			return
		else if code is not "" then
			set msg to do shell script "tail -n 6 " & quoted form of logFile
			activate
			display dialog "Tadasu を起動できませんでした。" & return & return & msg & return & return & "記録: " & logFile buttons {{"OK"}} default button 1 with icon stop
			quit
			return
		end if
		if serverUp() then return
	end repeat
end startServer

on stopServer()
	set pidFile to logDir & "/server.pid"
	set statusFile to logDir & "/server.status"
	try
		do shell script "[ -e " & quoted form of statusFile & " ] || kill $(cat " & quoted form of pidFile & ") 2>/dev/null; rm -f " & quoted form of pidFile
	end try
end stopServer
"""


class AppInstallError(Exception):
    pass


def applescript_string(value: str) -> str:
    """An AppleScript string literal holding `value`."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def applet_source(tadasu: Path | str, log_dir: Path | str, port: int = PORT) -> str:
    return SCRIPT.format(
        tadasu=applescript_string(str(tadasu)),
        log_dir=applescript_string(str(log_dir)),
        port=port,
    )


def default_log_dir() -> Path:
    return Path.home() / "Library" / "Logs" / "Tadasu"


def _version() -> str:
    try:
        return version("tadasu")
    except PackageNotFoundError:
        return "0"


def _run(*cmd: str) -> None:
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AppInstallError(f"{cmd[0]} が失敗しました: {done.stderr.strip()}")


def build_app(dest_dir: Path, tadasu: Path, log_dir: Path | None = None, port: int = PORT) -> Path:
    """Makes (or replaces) dest_dir/Tadasu.app. Returns its path."""
    if sys.platform != "darwin":
        raise AppInstallError("起動用のアプリを作れるのは Mac だけです。")
    log_dir = log_dir or default_log_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / APP_NAME
    # Built next to the target, then swapped in, so a failure leaves the old app as it was
    with tempfile.TemporaryDirectory(dir=dest_dir, prefix=".tadasu-app-") as work:
        script = Path(work) / "tadasu.applescript"
        script.write_text(applet_source(tadasu, log_dir, port), encoding="utf-8")
        app = Path(work) / APP_NAME
        _run("/usr/bin/osacompile", "-s", "-o", str(app), str(script))

        plist = str(app / "Contents" / "Info.plist")
        for key, value in (
            ("CFBundleIdentifier", BUNDLE_ID),
            ("CFBundleName", "Tadasu"),
            ("CFBundleShortVersionString", _version()),
        ):
            _run("/usr/bin/plutil", "-replace", key, "-string", value, plist)
        # osacompile's own icon is in Assets.car, which wins over applet.icns
        subprocess.run(
            ["/usr/bin/plutil", "-remove", "CFBundleIconName", plist], capture_output=True
        )
        resources = app / "Contents" / "Resources"
        (resources / "Assets.car").unlink(missing_ok=True)
        shutil.copyfile(ICON, resources / "applet.icns")
        # Editing the bundle broke osacompile's signature; Apple silicon runs nothing unsigned
        _run("/usr/bin/codesign", "--force", "--sign", "-", str(app))

        if target.exists():
            old = Path(work) / "old.app"
            target.rename(old)
        app.rename(target)
    os.utime(target)  # Finder and the Dock pick up the new icon
    return target
