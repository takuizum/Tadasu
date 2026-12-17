"""Citation keys for sources added in the app, so that a sentence can cite them like papers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from urllib.parse import urlparse

# Must stay a subset of what claim_extractor reads as a key
KEY_RE = re.compile(r"[A-Za-z0-9_](?:[\w:.+/-]*\w)?", re.ASCII)
MAX_KEY_CHARS = 80


def default_key(kind: str, path: str, title: str, taken: Callable[[str], bool]) -> str:
    """Short and readable, e.g. "web-mhlw-3f2a" or "pdf-annual-report-9c01".

    `path` is the URL or the stored file. The hash keeps two pages of one site apart.
    """
    if kind == "web":
        labels = (urlparse(path).hostname or "").removeprefix("www.").split(".")[:-1]
        name = max(labels, key=len, default="")  # mhlw.go.jp, en.wikipedia.org
    else:
        name = title
    words = re.findall(r"[a-z0-9]+", name.lower())  # nothing is left of a Japanese title
    slug = ""
    for w in words:
        if len(slug) + len(w) > 24:
            break
        slug += f"{w}-"
    digest = hashlib.sha256(path.encode()).hexdigest()
    for n in range(4, len(digest)):
        key = f"{kind}-{slug}{digest[:n]}"
        if not taken(key):
            break
    return key
