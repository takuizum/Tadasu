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
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>)\],;]+", re.IGNORECASE)


def normalize(s: str) -> str:
    """NFKC, casefold, keep only letters/digits (also CJK). File names replace ':' etc."""
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"[\W_]+", "", s)


class PaperLibrary:
    def __init__(self, entries: list[BibEntry]) -> None:
        self.entries = list(entries)
        self.by_file: dict[str, list[BibEntry]] = {}
        self.by_doi: dict[str, list[BibEntry]] = {}
        self.titled: list[tuple[str, BibEntry]] = []
        for e in entries:
            for f in e.files:
                self.by_file.setdefault(normalize(Path(f).stem), []).append(e)
            if e.doi:
                self.by_doi.setdefault(e.doi.lower(), []).append(e)
            if e.title:
                self.titled.append((normalize(e.title), e))

    def _match_title(self, candidate_title: str, stem: str) -> BibEntry | None:
        nt = normalize(candidate_title)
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

    def match(self, pdf: Path) -> BibEntry | None:
        stem = pdf.stem
        by_file = self.by_file.get(normalize(stem), [])
        if len(by_file) == 1:
            return by_file[0]

        if " - " in stem:
            after = stem.split(" - ", 1)[1]
            if hit := self._match_title(after, stem):
                return hit
            # Authorless title containing ':' (Paperpile turns ':' into ' - ')
            return self._match_title(stem, stem)
        return self._match_title(stem, stem)

    def match_doi(self, text: str) -> BibEntry | None:
        """Match a paper uniquely by a DOI found in its opening text."""
        found: dict[str, BibEntry] = {}
        for m in _DOI_RE.finditer(text):
            doi = m.group().rstrip(".").lower()
            entries = self.by_doi.get(doi, [])
            if len(entries) == 1:
                found[entries[0].key] = entries[0]
            elif len(entries) > 1:
                return None
        return next(iter(found.values())) if len(found) == 1 else None
