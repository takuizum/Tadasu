"""Split segments into checkable claims and pull out citation keys.

Rules only, no LLM. Splitting compound sentences into single facts with a small LLM was measured
and rejected: it can lose the wrong half of a sentence (eval/README.md).
"""

from __future__ import annotations

import re

from app.schemas import Claim, Segment

# Sentence enders: Japanese/full-width punctuation always; ASCII . only before whitespace/end
_SENTENCE_END_RE = re.compile(r"[。．！？!?]+|\.(?=\s|$)")
# A period after these does not end the sentence (what follows decides for the last three)
_ABBREVIATION_RE = re.compile(r"(?:^|[\s(\[,;])(?:e\.g|i\.e|cf|vs|viz|approx|Dr|Prof|Mr|Mrs|Ms)$")
_BEFORE_NUMBER_RE = re.compile(
    r"(?:^|[\s(\[,;])(?:Figs?|Eqs?|Refs?|Secs?|Tab|Nos?|[Vv]ol|[Cc]h|pp?)$"
)
_ET_AL_RE = re.compile(r"\bet al$")
_ETC_RE = re.compile(r"\betc$")
_PANDOC_CITE_RE = re.compile(r"\[[^\]]*?@[^\]]*\]")
_PANDOC_KEY_RE = re.compile(r"@([A-Za-z0-9_](?:[\w:.#$%&\-+?<>~/]*\w)?)")
_LATEX_CITE_RE = re.compile(r"\\(?:[a-zA-Z]*cite[a-zA-Z]*)\*?(?:\[[^\]]*\])*\{([^}]+)\}")
# "@smith2020 は…" without brackets. Only with a digit, so that "@property" is not a citation,
# and ASCII, so that the key ends where Japanese text begins.
_BARE_CITE_RE = re.compile(
    r"(?<![\w.@/\\])@(?=[\w:.#$%&\-+?~]*\d)(\w(?:[\w:.#$%&\-+?~]*\w)?)", re.ASCII
)

MIN_CLAIM_CHARS = 10


def extract_citation_keys(text: str) -> list[str]:
    keys: list[str] = []
    for bracket in _PANDOC_CITE_RE.findall(text):
        keys.extend(_PANDOC_KEY_RE.findall(bracket))
    for group in _LATEX_CITE_RE.findall(text):
        keys.extend(k.strip() for k in group.split(",") if k.strip())
    keys.extend(_BARE_CITE_RE.findall(_LATEX_CITE_RE.sub(" ", _PANDOC_CITE_RE.sub(" ", text))))
    return list(dict.fromkeys(keys))


def without_citations(text: str) -> str:
    for pattern in (_PANDOC_CITE_RE, _LATEX_CITE_RE, _BARE_CITE_RE):
        text = pattern.sub("", text)
    return text.strip()


# ---- which lines are text -----------------------------------------------------------------

_LATEX_STRUCTURE = (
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
_NOT_TEXT_RE = re.compile(
    r"#|---|%|\||!\["  # headings, rules, LaTeX comments, table rows, images
    r"|@\w+\s*\{"  # BibTeX entry
    r"|\w+\s*=\s*[{\"].*[}\"],?\s*$"  # BibTeX field
    r"|</?\w[^>]*>\s*$|<!--"  # a line that is only an HTML tag, comments
    r"|.*&.*\\\\\s*(?:\\hline\s*)?$"  # LaTeX table row
)
_FENCE_RE = re.compile(r"\s*(?:```|~~~)(.*)")
# Environments without sentences; others (abstract, itemize, figure captions) have them
_BLOCK_BEGIN_RE = re.compile(
    r"\s*\\begin\{((?:equation|align|gather|multline|eqnarray|tabular|verbatim|lstlisting"
    r"|tikzpicture|thebibliography)\*?)\}"
)
# Quote and list markers are not part of the sentence
_MARKER_RE = re.compile(
    r"\s*(?:>\s*)*"
    r"(?:(?:[-*+•]\s+|・\s*|\d{1,3}[.)]\s+|\\item\b(?:\[[^\]]*\])?\s*)(?:\[[ xX]\]\s+)?)?"
)


def _text_lines(text: str) -> list[tuple[int, int]]:
    """(start, end) of the lines that hold sentences, without list and quote markers."""
    lines = [(m.group(), m.start()) for m in re.finditer(r"[^\n]+", text)]
    skip = [False] * len(lines)

    # Code fences. A blank line inside the code puts its two fences in different segments:
    # a bare fence after other lines then closes code that began earlier.
    fences = [
        (i, m.group(1).strip()) for i, (ln, _) in enumerate(lines) if (m := _FENCE_RE.match(ln))
    ]
    while fences:
        i, info = fences.pop(0)
        if fences:
            first, last = i, fences.pop(0)[0]
        elif i == 0 or info:
            first, last = i, len(lines) - 1
        else:
            first, last = 0, i
        skip[first : last + 1] = [True] * (last + 1 - first)

    closing: str | None = None  # what ends the current math or table block
    for i, (line, _) in enumerate(lines):
        if skip[i]:
            continue
        stripped = line.strip()
        if closing:
            skip[i] = True
            if closing in stripped:
                closing = None
        elif m := _BLOCK_BEGIN_RE.match(line):
            skip[i] = True
            end = f"\\end{{{m.group(1)}}}"
            closing = None if end in stripped else end
        elif stripped.startswith(("$$", "\\[")):
            skip[i] = True
            end = "$$" if stripped.startswith("$$") else "\\]"
            closing = None if end in stripped[2:] else end
        else:
            skip[i] = stripped.startswith(_LATEX_STRUCTURE) or bool(_NOT_TEXT_RE.match(stripped))

    out = []
    for (line, base), skipped in zip(lines, skip, strict=True):
        if not skipped:
            out.append((base + _MARKER_RE.match(line).end(), base + len(line)))
    return out


# ---- which sentences state something to check -----------------------------------------------

_QUESTION_RE = re.compile(
    r"(?:[？?]|(?:だろう|でしょう|です|ます|の|る|た|ない)か[。．]?)[」』)）]*$"
)
_MARKUP_ONLY_RE = re.compile(r"\$[^$]*\$|https?://\S+")
_PLAN_VERB = (
    r"(?:目的とする|目的とした|目的である|述べる|論じる|議論する|検討する|提案する|比較する|検証する"
    r"|概観する|整理する|説明する|紹介する|考察する|まとめる)[。．]?$"
)
# What the text itself does, or leaves open. No source can support or refute these.
_ABOUT_THIS_TEXT_RE = re.compile(
    # 本研究では…を比較する。 / 次章では…を述べる。 A percentage or decimal may be a finding
    r"(?:本(?:研究|稿|論文|章|節|報告)|(?:次|第?\s*\d+|この)\s*[章節])(?:の|で|は|に)[^%％.．]*"
    + _PLAN_VERB
    # 図2に…を示す。
    + r"|[図表]\s*\d+(?:に|は|で)[^%％.．]*(?:示す|示した|まとめる|まとめた)[。．]?$"
    r"|.*今後の(?:研究|検討)?課題(?:である|です|だ|とする|としたい|となる)?[。．]?$"
    r"|In this (?:paper|study|section|chapter|work|article), we (?:propose|present|describe"
    r"|discuss|review|compare|examine|investigate|introduce)\b[^%.]*\.?$"
    r"|The (?:rest|remainder) of this (?:paper|article|chapter|section)\b"
)


def _is_checkable(sentence: str) -> bool:
    """Rules only, and narrow: a claim dropped here would be an error nobody hears about.
    The user can still check any range by selecting it."""
    s = sentence.strip()
    if len(s) < MIN_CLAIM_CHARS or _QUESTION_RE.search(s):
        return False
    if (
        len(re.findall(r"\w", _MARKUP_ONLY_RE.sub("", without_citations(s)))) < 3
    ):  # only math, a URL, citations
        return False
    return bool(extract_citation_keys(s)) or not _ABOUT_THIS_TEXT_RE.match(s)


def _ends_sentence(line: str, m: re.Match[str]) -> bool:
    if m.group() != ".":
        return True
    before, after = line[: m.start()], line[m.end() :].lstrip()
    if _ABBREVIATION_RE.search(before):
        return False
    if _BEFORE_NUMBER_RE.search(before):
        return not re.match(r"[\d(]", after)
    if _ET_AL_RE.search(before):  # "et al. (2017)", "et al. proposed" / "et al. The next one"
        return not after or bool(re.match(r"[A-Z]", after))
    if _ETC_RE.search(before):
        return not re.match(r"[a-z,;)]", after)
    return True


def _is_only_citations(text: str) -> bool:
    return bool(extract_citation_keys(text)) and not re.search(r"\w", without_citations(text))


def _text_blocks(text: str) -> list[tuple[int, int]]:
    """Merge consecutive plain continuation lines (soft-wrapped paragraphs) into single blocks
    so a sentence wrapped across lines stays intact while keeping list/quote lines apart."""
    blocks: list[tuple[int, int]] = []
    for start, end in _text_lines(text):
        if blocks:
            gap = text[blocks[-1][1] : start]
            if gap.count("\n") == 1 and not gap.strip():
                blocks[-1] = (blocks[-1][0], end)
                continue
        blocks.append((start, end))
    return blocks


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return (start, end) spans of sentences, trimmed of surrounding whitespace.

    A citation belongs to the sentence it is in. One after the last period of a block
    ("…した。[@key]") belongs to that last sentence; between two sentences, to the second.
    """
    spans: list[tuple[int, int]] = []
    for line_start, line_end in _text_blocks(text):
        line = text[line_start:line_end]
        ends = [m.end() for m in _SENTENCE_END_RE.finditer(line) if _ends_sentence(line, m)]
        begin = 0
        first = len(spans)
        for end in [*ends, len(line)]:
            raw = line[begin:end]
            if len(spans) > first and _is_only_citations(raw):
                spans[-1] = (spans[-1][0], line_start + begin + len(raw.rstrip()))
            elif raw.strip():
                lead = len(raw) - len(raw.lstrip())
                spans.append((line_start + begin + lead, line_start + begin + len(raw.rstrip())))
            begin = end
    return spans


# A sentence without punctuation can be a whole page
MAX_CONTEXT_CHARS = 500


def previous_sentence(claim: Claim, paragraph: str | None) -> str | None:
    """The sentence before the claim: usually what "this method" or a missing subject means.

    Only one, because everything given to the verifier is part of the question: with the whole
    text before the claim, fixing a typo in the first sentence judged the paragraph again.
    """
    if not paragraph:
        return None
    start = claim.start
    if paragraph[start : start + len(claim.text)] != claim.text:  # selected span: offset differs
        pos = paragraph.find(claim.text)
        # If paragraph is already the preceding text (e.g. cross-paragraph manual selection),
        # every sentence in it precedes the claim.
        start = pos if pos >= 0 else len(paragraph)
    before = [(s, e) for s, e in split_sentences(paragraph) if e <= start]
    if not before:
        return None
    s, e = before[-1]
    return paragraph[s:e][-MAX_CONTEXT_CHARS:]


def extract_claims(segment: Segment) -> list[Claim]:
    return _with_section_citations(
        _forced_claim(segment) if segment.forced else _sentence_claims(segment), segment
    )


def _with_section_citations(claims: list[Claim], segment: Segment) -> list[Claim]:
    """Citations under a heading hold for every sentence there that cites nothing itself."""
    keys = extract_citation_keys(segment.scope or "")
    if not keys:
        return claims
    return [
        c
        if c.citation_keys
        else c.model_copy(update={"citation_keys": keys, "section_citation": True})
        for c in claims
    ]


def _sentence_claims(segment: Segment) -> list[Claim]:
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
