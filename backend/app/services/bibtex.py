"""Minimal, tolerant BibTeX reader for Paperpile exports.

Handles `{...}` (nested) and `"..."` values, bare numbers/macros, `#` concatenation, and
skips @comment / @preamble / @string blocks. Malformed entries are skipped, never fatal:
a single bad entry must not stop the whole library from indexing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

_MONTHS = {
    m: str(i)
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
_SKIP_TYPES = {"comment", "preamble", "string"}

_COMBINING_ACCENTS = {
    '"': "\u0308",
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "u": "\u0306",
    "v": "\u030c",
    "H": "\u030b",
    "c": "\u0327",
    "k": "\u0328",
    "r": "\u030a",
}
_SPECIAL_MACROS = {
    "aa": "å",
    "AA": "Å",
    "ae": "æ",
    "AE": "Æ",
    "oe": "œ",
    "OE": "Œ",
    "ss": "ß",
    "o": "ø",
    "O": "Ø",
    "l": "ł",
    "L": "Ł",
}
_SYM_ACCENT_RE = re.compile(r"""\\(["'`^~=.])(?:\{([A-Za-z])\}|([A-Za-z]))""")
_LET_ACCENT_RE = re.compile(r"""\\([uvHckr])(?:\{([A-Za-z])\}|\s+([A-Za-z]))""")
_SPECIAL_MACRO_RE = re.compile(r"\\(aa|AA|ae|AE|oe|OE|ss|o|O|l|L)(?![A-Za-z])")
_TEXT_MACRO_RE = re.compile(
    r"\\(?:emph|textit|textbf|textrm|texttt|textsc|textsf|textup|textmd|underline|mbox)(?![A-Za-z])"
)
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


@dataclass
class BibEntry:
    key: str
    entry_type: str
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str | None:
        t = self.fields.get("title")
        return clean_latex(t) or None if t else None

    @property
    def year(self) -> int | None:
        m = re.search(r"\d{4}", self.fields.get("year") or self.fields.get("date") or "")
        return int(m.group()) if m else None

    @property
    def authors(self) -> str | None:
        a = self.fields.get("author")
        return clean_latex(a) or None if a else None

    @property
    def abstract(self) -> str | None:
        a = self.fields.get("abstract")
        return clean_latex(a) or None if a else None

    @property
    def doi(self) -> str | None:
        raw = strip_braces(self.fields.get("doi") or "").strip()
        if not raw:
            return None
        cleaned = _DOI_PREFIX_RE.sub("", raw).strip()
        return cleaned or None

    @property
    def url(self) -> str | None:
        raw = strip_braces(self.fields.get("url") or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
        if self.doi:
            return f"https://doi.org/{self.doi}"
        return None

    @property
    def files(self) -> list[str]:
        """PDF paths from the `file` field.

        Paperpile writes plain paths separated by `;`. JabRef-style `desc:path:PDF` is also
        accepted. Colons inside plain paths (titles like "BERT: ...") are kept.
        """
        out = []
        for part in (self.fields.get("file") or "").split(";"):
            part = part.strip()
            if re.search(r":pdf$", part, re.IGNORECASE):  # JabRef: desc:path:PDF
                part = part[: -len(":pdf")].split(":", 1)[-1]
            if part.lower().endswith(".pdf"):
                out.append(part)
        return out


def strip_braces(s: str) -> str:
    return re.sub(r"[{}]", "", s).strip()


def clean_latex(s: str) -> str:
    """Decode common BibTeX/LaTeX accents, macros and escapes into plain Unicode text."""
    s = re.sub(r"\\([ij])(?![A-Za-z])", r"\1", s)  # dotless \i, \j inside accents
    s = _SYM_ACCENT_RE.sub(
        lambda m: unicodedata.normalize(
            "NFC", (m.group(2) or m.group(3)) + _COMBINING_ACCENTS[m.group(1)]
        ),
        s,
    )
    s = _LET_ACCENT_RE.sub(
        lambda m: unicodedata.normalize(
            "NFC", (m.group(2) or m.group(3)) + _COMBINING_ACCENTS[m.group(1)]
        ),
        s,
    )
    s = _SPECIAL_MACRO_RE.sub(lambda m: _SPECIAL_MACROS[m.group(1)], s)
    s = _TEXT_MACRO_RE.sub("", s)
    s = s.replace("---", "—").replace("--", "–").replace("~", " ")
    s = s.replace(r"\&", "&").replace(r"\%", "%").replace(r"\_", "_")
    return " ".join(strip_braces(s).split())


def parse_bibtex(text: str) -> list[BibEntry]:
    entries: list[BibEntry] = []
    pos = 0
    while (at := text.find("@", pos)) != -1:
        m = re.compile(r"@\s*(\w+)\s*([{(])").match(text, at)
        if not m:
            pos = at + 1
            continue
        entry_type = m.group(1).lower()
        close = "}" if m.group(2) == "{" else ")"
        end = _find_closing(text, m.end() - 1, m.group(2), close)
        if end is None:
            break  # unterminated entry: nothing after it can be trusted
        body = text[m.end() : end]
        pos = end + 1
        if entry_type in _SKIP_TYPES:
            continue
        entry = _parse_body(entry_type, body)
        if entry:
            entries.append(entry)
    return entries


def load_bibtex(path: Path) -> list[BibEntry]:
    return parse_bibtex(path.read_text(encoding="utf-8", errors="replace"))


def _find_closing(text: str, start: int, open_ch: str, close_ch: str) -> int | None:
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return None


def _parse_body(entry_type: str, body: str) -> BibEntry | None:
    key, sep, rest = body.partition(",")
    key = key.strip()
    if not sep or not key or "=" in key:
        return None
    entry = BibEntry(key=key, entry_type=entry_type)
    i, n = 0, len(rest)
    while i < n:
        m = re.compile(r"\s*([\w\-:.]+)\s*=\s*").match(rest, i)
        if not m:
            nxt = rest.find(",", i)
            if nxt == -1:
                break
            i = nxt + 1
            continue
        name = m.group(1).lower()
        i = m.end()
        parts: list[str] = []
        while i < n:
            c = rest[i]
            if c == "{":
                end = _find_closing(rest, i, "{", "}")
                if end is None:
                    return entry
                parts.append(rest[i + 1 : end])
                i = end + 1
            elif c == '"':
                j, depth = i + 1, 0
                while j < n and not (rest[j] == '"' and depth == 0):
                    depth += {"{": 1, "}": -1}.get(rest[j], 0)
                    j += 1
                parts.append(rest[i + 1 : j])
                i = j + 1
            else:
                bare = re.compile(r"[^,#\s]+").match(rest, i)
                if bare:
                    word = bare.group()
                    parts.append(_MONTHS.get(word.lower(), word))
                    i = bare.end()
            ws = re.compile(r"\s*").match(rest, i)
            i = ws.end() if ws else i
            if i < n and rest[i] == "#":
                i += 1
                ws = re.compile(r"\s*").match(rest, i)
                i = ws.end() if ws else i
                continue
            break
        entry.fields[name] = " ".join("".join(parts).split())
        comma = rest.find(",", i)
        i = n if comma == -1 else comma + 1
    return entry
