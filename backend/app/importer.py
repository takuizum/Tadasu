"""`tadasu --import-from DIR`: copy the settings and data of a checkout into this home.

The old folder is only read. Nothing is overwritten: the import is refused when this home
already has settings or an index.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from dotenv import dotenv_values

from app.config import Settings
from app.services.env_file import update_env_file

# Storage settings: the copy always uses the default places below `home`
_STORAGE = ("DB_PATH", "SOURCES_DIR", "RERANKER_CACHE_DIR")
_USER_PATHS = ("PAPERPILE_DIR", "PAPERPILE_BIB")


class ImportFailed(Exception):
    """Message is for the user."""


def _default(key: str) -> Path:
    return Settings.model_fields[key.lower()].default


def import_from(source: Path, home: Path) -> list[str]:
    """Returns what was copied, as lines for the user."""
    source = source.expanduser().absolute()
    old = source / "backend" if (source / "backend").is_dir() else source
    if not old.is_dir():
        raise ImportFailed(f"フォルダが見つかりません: {source}")
    if old.resolve() == home.resolve():
        raise ImportFailed("取り込み元が、今の保存先と同じです。")

    # As the checkout reads them: the file at the repository root wins
    values: dict[str, str] = {}
    for f in (old / ".env", old.parent / ".env") if old != source else (old / ".env",):
        if f.is_file():
            values |= {k.upper(): v for k, v in dotenv_values(f).items() if v}
    old_db, old_sources, old_models = (old / (values.get(k) or _default(k)) for k in _STORAGE)
    if not values and not old_db.is_file():
        raise ImportFailed(f"Tadasu の設定もデータも見つかりません: {source}")

    new_env = home / ".env"
    new_db, new_sources, new_models = (home / _default(k) for k in _STORAGE)
    if new_env.exists() or new_db.exists():
        raise ImportFailed(f"保存先にすでに設定かデータがあります（上書きはしません）: {home}")

    # Large files first and the index and settings last: those two mark a finished import, so
    # one that was interrupted can simply be repeated
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    done: list[str] = []
    if old_sources.is_dir():
        shutil.copytree(old_sources, new_sources, dirs_exist_ok=True)
        done.append("追加した PDF")
    if old_models.is_dir():  # symlinks=True: the Hugging Face cache links to its own blobs
        shutil.rmtree(new_models, ignore_errors=True)
        shutil.copytree(old_models, new_models, symlinks=sys.platform != "win32")
        done.append("ダウンロード済みのモデル")
    if old_db.is_file():
        _copy_index(old_db, new_db, new_sources)
        done.append("論文と資料のインデックス、保存した判定")
    for key in _STORAGE:
        values.pop(key, None)
    for key in _USER_PATHS:
        if key in values:
            values[key] = str((old / Path(values[key]).expanduser()).resolve())
    if values:
        try:
            update_env_file(new_env, values)
            done.append("設定と API キー")
        except ValueError as e:
            done.append(f"（設定は取り込めませんでした。画面で設定してください: {e}）")
    return done


def _copy_index(old_db: Path, new_db: Path, new_sources: Path) -> None:
    new_db.parent.mkdir(parents=True, exist_ok=True)
    tmp = new_db.with_suffix(".importing")
    tmp.unlink(missing_ok=True)
    # backup(), not a file copy: recent changes may still be in the -wal file
    with (
        closing(sqlite3.connect(f"{old_db.resolve().as_uri()}?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(tmp)) as dst,
    ):
        src.backup(dst)
        # An uploaded PDF must point at its copy: deleting it here would otherwise delete the
        # original. Stored relative, as routes_sources does with the default SOURCES_DIR.
        for row_id, path in dst.execute(
            "SELECT id, path FROM papers WHERE kind = 'pdf'"
        ).fetchall():
            dst.execute(
                "UPDATE papers SET path = ? WHERE id = ?",
                (str(_default("SOURCES_DIR") / Path(path).name), row_id),
            )
        dst.commit()
    tmp.replace(new_db)
