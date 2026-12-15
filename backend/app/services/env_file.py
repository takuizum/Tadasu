"""Edit a .env file in place: only the given keys change.

Comments, blank lines, key order and keys this app does not know are kept as they are.
"""

from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

_PLAIN_VALUE = re.compile(r"[\w./:@%+,\-]+")
# `KEY=value   # note` → the note (after a quoted or unquoted value)
_TRAILING_COMMENT = re.compile(
    r"""^[^=\n]*=[^\S\n]*(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[^\s'"#][^\n]*?)"""
    r"""(?P<comment>[^\S\n]+\#[^\n]*)?\s*$""",
    re.X,
)


def _quote(value: str, force: bool) -> str:
    if not force and (not value or _PLAIN_VALUE.fullmatch(value)):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"'


def updated_text(text: str, values: dict[str, str]) -> str:
    """`text` with each KEY set to its value; keys not present yet are appended."""
    for key, value in values.items():
        if "${" in value:  # python-dotenv expands this even inside quotes; no way to escape it
            raise ValueError(f"{key}: 「${{」を含む値は保存できません。")
    bindings = list(parse_stream(io.StringIO(text)))
    # With duplicates the last one wins when reading, so that is the one to change.
    # Names are compared case-insensitively, as pydantic-settings does.
    last = {b.key.upper(): i for i, b in enumerate(bindings) if b.key}
    out = [b.original.string for b in bindings]
    for key, value in values.items():
        i = last.get(key)
        if i is None:
            continue
        original = out[i]
        # The parser puts blank lines before a binding into its text: keep them
        lead = original[: len(original) - len(original.lstrip())]
        newline = "\n" if original.endswith("\n") else ""
        m = _TRAILING_COMMENT.match(original[len(lead) :])
        comment = (m and m["comment"]) or ""
        # `KEY= # note` would be read as the value "# note", hence the forced quotes
        out[i] = f"{lead}{key}={_quote(value, bool(comment))}{comment}{newline}"
    result = "".join(out)
    missing = [k for k in values if k not in last]
    if missing:
        if result and not result.endswith("\n"):
            result += "\n"
        result += "".join(f"{k}={_quote(values[k], False)}\n" for k in missing)
    # Never save a file that would be read back differently
    read = {k.upper(): v for k, v in dotenv_values(stream=io.StringIO(result)).items()}
    for key, value in values.items():
        if (read.get(key) or "") != value:
            raise ValueError(f"{key}: この値は .env に保存できません。")
    return result


def update_env_file(path: Path, values: dict[str, str]) -> None:
    """Atomically apply `values`. The file may hold API keys, so a new one is private (0600)."""
    path = path.resolve()  # keep a symlinked .env a symlink
    exists = path.is_file()
    text = path.read_text(encoding="utf-8") if exists else ""
    new = updated_text(text, values)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.tmp-")  # created with 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(new)
        if exists:
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
