"""Split segments into checkable claims and pull out citation keys.

Currently heuristic (sentence splitting + simple filters). The plan is to put a light LLM
(Ollama or a small cloud model, Settings.light_llm_model) behind `extract_claims` to drop
non-factual sentences and split compound claims; keep the same return type when doing so.
"""

from __future__ import annotations

import re

from app.schemas import Claim, Segment

# Sentence enders: Japanese/full-width punctuation always; ASCII . only before whitespace/end
_SENTENCE_RE = re.compile(r".+?(?:[。．！？!?]+|\.(?=\s)|\.$|$)", re.DOTALL)
_PANDOC_CITE_RE = re.compile(r"\[[^\]]*?@[^\]]*\]")
_PANDOC_KEY_RE = re.compile(r"@([A-Za-z0-9_](?:[\w:.#$%&\-+?<>~/]*\w)?)")
_LATEX_CITE_RE = re.compile(r"\\(?:[a-zA-Z]*cite[a-zA-Z]*)\*?(?:\[[^\]]*\])*\{([^}]+)\}")

MIN_CLAIM_CHARS = 10


def extract_citation_keys(text: str) -> list[str]:
    keys: list[str] = []
    for bracket in _PANDOC_CITE_RE.findall(text):
        keys.extend(_PANDOC_KEY_RE.findall(bracket))
    for group in _LATEX_CITE_RE.findall(text):
        keys.extend(k.strip() for k in group.split(",") if k.strip())
    return list(dict.fromkeys(keys))


def _is_checkable(sentence: str) -> bool:
    s = sentence.strip()
    if len(s) < MIN_CLAIM_CHARS:
        return False
    # Markdown headings, rules, LaTeX structural/comment lines, and code fences
    if s.startswith(
        (
            "#",
            "```",
            "---",
            "%",
            "\\section",
            "\\subsection",
            "\\subsubsection",
            "\\chapter",
            "\\begin",
            "\\end",
            "\\label",
            "\\usepackage",
            "\\documentclass",
            "\\maketitle",
            "\\bibliography",
            "\\includegraphics",
        )
    ):
        return False
    return True


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return (start, end) spans of sentences, trimmed of surrounding whitespace."""
    spans: list[tuple[int, int]] = []
    for line_match in re.finditer(r"[^\n]+", text):
        line, base = line_match.group(), line_match.start()
        for m in _SENTENCE_RE.finditer(line):
            raw = m.group()
            lead = len(raw) - len(raw.lstrip())
            trail = len(raw) - len(raw.rstrip())
            start, end = base + m.start() + lead, base + m.end() - trail
            if end > start:
                spans.append((start, end))
    return spans


def extract_claims(segment: Segment) -> list[Claim]:
    if segment.forced:
        return _forced_claim(segment)
    claims: list[Claim] = []
    for start, end in split_sentences(segment.text):
        sentence = segment.text[start:end]
        if not _is_checkable(sentence):
            continue
        claims.append(
            Claim(
                id=f"{segment.hash}:{start}",
                segment_hash=segment.hash,
                start=start,
                end=end,
                text=sentence,
                citation_keys=extract_citation_keys(sentence),
            )
        )
    return claims


def _forced_claim(segment: Segment) -> list[Claim]:
    """A user-selected span is one claim, trimmed of surrounding whitespace."""
    text = segment.text
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    if start >= end:
        return []
    sentence = text[start:end]
    return [
        Claim(
            id=f"{segment.hash}:{start}",
            segment_hash=segment.hash,
            start=start,
            end=end,
            text=sentence,
            citation_keys=extract_citation_keys(sentence),
        )
    ]
