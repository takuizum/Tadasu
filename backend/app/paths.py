"""Where settings and data live, and where the built web page is.

A checkout keeps everything in `backend/`, as development always did. An installed copy
(see scripts/build_release.sh) must not: upgrading replaces its folder. It uses the user's
application data folder instead. `TADASU_HOME` overrides both.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"

IS_CHECKOUT = (BACKEND_DIR / "pyproject.toml").is_file() and (
    FRONTEND_DIR / "package.json"
).is_file()

# app/web is put into the wheel by scripts/build_release.sh
WEB_DIR = FRONTEND_DIR / "dist" if IS_CHECKOUT else APP_DIR / "web"

# Relative to the working directory, which the CLI sets to home_dir(). Later files win. Only a
# checkout has a second place (the repository root): elsewhere, and with TADASU_HOME, the
# parent folder is not ours and must not receive API keys.
ENV_FILES = (".env", "../.env") if IS_CHECKOUT and not os.environ.get("TADASU_HOME") else (".env",)


def code_version() -> str:
    """Changes whenever the program does, so that a server still running the old one shows."""
    return str(max(f.stat().st_mtime_ns for f in APP_DIR.rglob("*.py")))


def user_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Tadasu"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Tadasu"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "tadasu"


def home_dir() -> Path:
    """The folder holding .env and data/."""
    if custom := os.environ.get("TADASU_HOME"):
        return Path(custom).expanduser().absolute()
    return BACKEND_DIR if IS_CHECKOUT else user_data_dir()
