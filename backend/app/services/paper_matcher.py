"""Map PDF files on disk to Paperpile BibTeX entries.

Order of evidence, first match wins:
1. The entry's `file` field names this PDF (compared by normalized file name).
2. The title part of the file name (Paperpile: "Author et al. 2020 - Title.pdf") equals the
   entry title, or is a prefix of it (Paperpile truncates long titles in file names).
   Several candidates are narrowed by the year in the file name.
Ambiguous matches return None rather than guessing: a wrong citation key would make the
verifier trust the wrong paper.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from app.services.bibtex import BibEntry

MIN_PREFIX_CHARS = 20  # a truncated title shorter than this is too ambiguous to trust


def normalize(s: str) -> str:
    """NFKC, casefold, keep only letters/digits (also CJK). File names replace ':' etc."""
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"[\W_]+", "", s)


class PaperLibrary:
    def __init__(self, entries: list[BibEntry]) -> None:
        self.entries = list(entries)
        self.by_file: dict[str, list[BibEntry]] = {}
        self.titled: list[tuple[str, BibEntry]] = []
        for e in entries:
            for f in e.files:
                self.by_file.setdefault(normalize(Path(f).stem), []).append(e)
            if e.title:
                self.titled.append((normalize(e.title), e))

    def match(self, pdf: Path) -> BibEntry | None:
        stem = pdf.stem
        by_file = self.by_file.get(normalize(stem), [])
        if len(by_file) == 1:
            return by_file[0]

        title_part = stem.split(" - ", 1)[1] if " - " in stem else stem
        nt = normalize(title_part)
        if not nt:
            return None
        candidates = [
            e
            for t, e in self.titled
            if t == nt or (len(nt) >= MIN_PREFIX_CHARS and t.startswith(nt))
        ]
        if len(candidates) > 1:
            years = {int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", stem)}
            candidates = [e for e in candidates if e.year in years]
        return candidates[0] if len(candidates) == 1 else None
