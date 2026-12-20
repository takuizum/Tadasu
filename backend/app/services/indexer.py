"""Build the local paper index from Paperpile PDFs.

Usage:
    uv run python -m app.services.indexer [PDF_DIR]   # defaults to PAPERPILE_DIR

With a Paperpile BibTeX export (--bib or PAPERPILE_BIB), each PDF gets its citation key,
title, authors and year (see paper_matcher.py); otherwise the file name is used as the title.
Unchanged PDFs (same mtime) are not re-parsed, but their bibliographic data is still updated
when the BibTeX changed. When an embedding provider is configured (`EMBEDDING_PROVIDER`),
chunk embeddings are stored in `chunks_vec` and any existing chunks missing embeddings are
backfilled automatically.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

import pymupdf

from app.config import get_settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.services.bibtex import load_bibtex
from app.services.embeddings import make_vector_index
from app.services.paper_matcher import PaperLibrary

log = logging.getLogger(__name__)

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200

# English PDFs wrap words across line breaks with a trailing hyphen (or soft hyphen).
_HYPHEN_LOWER_RE = re.compile(r"([A-Za-z])[-\u00ad]\s*\n\s*([a-z])")
_HYPHEN_KEEP_RE = re.compile(r"([A-Za-z0-9])[-\u00ad]\s*\n\s*([A-Z0-9])")
_SENT_BOUNDARY_RE = re.compile(r"[。．！？!?]+|[.!?](?=\s)")


def _normalize_text(text: str) -> str:
    text = _HYPHEN_LOWER_RE.sub(r"\1\2", text)
    text = _HYPHEN_KEEP_RE.sub(r"\1-\2", text)
    return " ".join(text.split())


def _snap_end(text: str, start: int, limit: int, size: int) -> int:
    min_sent = start + int(size * 0.6)
    last_sent: int | None = None
    for m in _SENT_BOUNDARY_RE.finditer(text, min_sent, limit):
        last_sent = m.end()
    if last_sent is not None:
        return last_sent
    sp = text.rfind(" ", start + int(size * 0.7), limit)
    return sp if sp != -1 else limit


def _snap_start(text: str, raw_next: int, end: int) -> int:
    if raw_next == 0 or text[raw_next - 1].isspace() or text[raw_next - 1] in "。．！？!?":
        while raw_next < end and text[raw_next].isspace():
            raw_next += 1
        return raw_next
    sp = text.find(" ", raw_next, min(raw_next + 80, end))
    if sp != -1 and sp + 1 < end:
        return sp + 1
    return raw_next


def _chunk_spans(text: str, size: int, overlap: int) -> list[tuple[int, int]]:
    if not text:
        return []
    if len(text) <= size:
        return [(0, len(text))]
    overlap = min(overlap, size // 2)
    spans: list[tuple[int, int]] = []
    start = 0
    n = len(text)
    while start < n:
        limit = min(start + size, n)
        end = _snap_end(text, start, limit, size) if limit < n else limit
        if end <= start:
            end = limit
        spans.append((start, end))
        if end >= n:
            break
        raw_next = max(end - overlap, start + 1)
        next_start = _snap_start(text, raw_next, end)
        start = next_start if next_start > start else start + 1
    return spans


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = _normalize_text(text)
    if not text:
        return []
    return [chunk for s, e in _chunk_spans(text, size, overlap) if (chunk := text[s:e].strip())]


def _trailing_incomplete_sentence(text: str, max_chars: int) -> str:
    """Return the unfinished sentence at the end of a page, or '' if the page ends cleanly."""
    if not text or text[-1] in "。．！？!?.":
        return ""
    last_end = 0
    for m in _SENT_BOUNDARY_RE.finditer(text):
        last_end = m.end()
    tail = text[last_end:].strip()
    if len(tail) > max_chars:
        tail = tail[-max_chars:].lstrip()
    return tail


def chunk_pages(
    pages: Iterable[tuple[int, str]],
    size: int = CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP,
) -> list[tuple[int, str]]:
    """Chunk each PDF page while carrying any unfinished sentence across the page break."""
    out: list[tuple[int, str]] = []
    carry = ""
    for page_no, raw in pages:
        cleaned = _normalize_text(raw)
        if not cleaned:
            carry = ""
            continue
        if carry:
            if (
                len(carry) >= 2
                and carry[-1] in ("-", "\u00ad")
                and carry[-2].isascii()
                and carry[-2].isalpha()
                and cleaned[0].isascii()
                and cleaned[0].islower()
            ):
                page_text = carry[:-1] + cleaned
            else:
                page_text = f"{carry} {cleaned}"
        else:
            page_text = cleaned
        for s, e in _chunk_spans(page_text, size, overlap):
            if chunk := page_text[s:e].strip():
                out.append((page_no, chunk))
        carry = _trailing_incomplete_sentence(cleaned, overlap)
    return out


def extract_pages(pdf_path: Path) -> list[tuple[int, str]]:
    with pymupdf.open(pdf_path) as doc:
        return chunk_pages((page_no, page.get_text()) for page_no, page in enumerate(doc, start=1))


def _meta_from_entry(pdf: Path, mtime: float, entry) -> PaperMeta:
    return PaperMeta(
        path=str(pdf),
        title=entry.title or pdf.stem,
        citation_key=entry.key,
        authors=entry.authors,
        year=entry.year,
        mtime=mtime,
        url=entry.url,
        doi=entry.doi,
        abstract=entry.abstract,
    )


def paper_meta(pdf: Path, mtime: float, library: PaperLibrary | None) -> PaperMeta:
    entry = library.match(pdf) if library else None
    if entry is None:
        return PaperMeta(path=str(pdf), title=pdf.stem, mtime=mtime)
    return _meta_from_entry(pdf, mtime, entry)


# `papers.path` of a BibTeX entry indexed from its abstract, without a PDF
BIB_PREFIX = "bib:"
# ... and of a PDF read through the Paperpile API, which stays at Paperpile
API_PREFIX = "paperpile:"


@dataclass
class IndexStats:
    indexed: int = 0
    unchanged: int = 0
    relinked: int = 0  # PDF unchanged, bibliographic data updated
    bib_indexed: int = 0  # BibTeX entries without a local PDF indexed via their abstract
    removed: int = 0  # Stale Paperpile rows deleted because PDF/BibTeX entry disappeared
    failed: int = 0
    unmatched: list[str] = field(default_factory=list)


def index_directory(
    store: SqliteStore,
    pdf_dir: Path | None,
    library: PaperLibrary | None = None,
) -> IndexStats:
    """Bring the Paperpile rows in line with `pdf_dir` and the BibTeX `library`.

    Rows are deleted only when their source was really looked at: a missing or empty folder
    (Google Drive not mounted yet), a subfolder given on the command line, or an empty BibTeX
    must never wipe papers or citation keys that were indexed before.
    """
    stats = IndexStats()
    if library is not None and not library.entries:
        log.warning("BibTeX has no entries: keeping the existing bibliographic data")
        library = None

    if pdf_dir is not None:
        if pdf_dir.is_dir():
            _sync_pdfs(store, pdf_dir, library, stats)
        else:
            log.warning("PDF folder not found, keeping its papers: %s", pdf_dir)
    if library is not None:
        sync_abstracts(store, library.entries, stats)
    return stats


def _sync_pdfs(
    store: SqliteStore, pdf_dir: Path, library: PaperLibrary | None, stats: IndexStats
) -> None:
    found: set[str] = set()
    for pdf in sorted(pdf_dir.rglob("*.pdf")):
        found.add(str(pdf))
        mtime = pdf.stat().st_mtime
        stored = store.get_paper(str(pdf))
        if library is None and stored:
            meta = replace(stored, mtime=mtime)  # no BibTeX this time: keep what we know
        else:
            meta = paper_meta(pdf, mtime, library)
        if library and meta.citation_key is None and stored and stored.doi:
            if entry := library.match_doi(stored.doi):
                meta = _meta_from_entry(pdf, mtime, entry)
        if stored and stored.mtime == mtime:
            if library and meta.citation_key is None:
                stats.unmatched.append(pdf.name)
            if stored == meta:
                stats.unchanged += 1
            else:
                store.update_paper_meta(meta)
                stats.relinked += 1
            continue
        try:
            pages = extract_pages(pdf)
        except Exception as e:  # broken/encrypted PDFs should not stop the run
            log.warning("failed to parse %s: %s", pdf, e)
            stats.failed += 1
            continue
        if library and meta.citation_key is None and pages:
            opening = "\n".join(text for _, text in pages[:2])
            if entry := library.match_doi(opening):
                meta = _meta_from_entry(pdf, mtime, entry)
        if library and meta.citation_key is None:
            stats.unmatched.append(pdf.name)
        if not pages and meta.abstract:  # scanned PDF without a text layer
            pages = [(0, chunk) for chunk in chunk_text(meta.abstract)]
        store.upsert_paper(meta, pages)
        stats.indexed += 1
        log.info("indexed %s (%d chunks, key=%s)", pdf.name, len(pages), meta.citation_key)

    stale = [
        paper_id
        for paper_id, row in store.list_papers_by_kind("paperpile")
        if not _is_bib_row(row) and row.path not in found and Path(row.path).is_relative_to(pdf_dir)
    ]
    if stale and not found:
        log.warning("no PDFs in %s, keeping %d indexed papers", pdf_dir, len(stale))
        return
    # Back from the API to the folder: do not list the same paper twice
    rows = store.list_papers_by_kind("paperpile")
    in_folder = {m.citation_key for _, m in rows if m.path in found and m.citation_key}
    stale += [i for i, m in rows if m.path.startswith(API_PREFIX) and m.citation_key in in_folder]
    for paper_id in stale:
        store.delete_paper(paper_id)
        stats.removed += 1


class HasAbstract(Protocol):
    """A BibTeX entry or a reference from the Paperpile API."""

    @property
    def key(self) -> str: ...
    @property
    def title(self) -> str | None: ...
    @property
    def authors(self) -> str | None: ...
    @property
    def year(self) -> int | None: ...
    @property
    def url(self) -> str | None: ...
    @property
    def doi(self) -> str | None: ...
    @property
    def abstract(self) -> str | None: ...


def sync_abstracts(
    store: SqliteStore, entries: Iterable[HasAbstract], stats: IndexStats, prune: bool = True
) -> None:
    """Index the abstract of every entry that has no indexed PDF. `prune` removes the others."""
    rows = store.list_papers_by_kind("paperpile")
    with_pdf = {row.citation_key for _, row in rows if not _is_bib_row(row)}
    wanted: set[str] = set()
    for entry in entries:
        if entry.key in with_pdf or not entry.abstract:
            continue
        meta = PaperMeta(
            path=f"{BIB_PREFIX}{entry.key}",
            title=entry.title or entry.key,
            citation_key=entry.key,
            authors=entry.authors,
            year=entry.year,
            url=entry.url,
            doi=entry.doi,
            abstract=entry.abstract,
        )
        wanted.add(meta.path)
        if store.get_paper(meta.path) == meta:
            continue
        store.upsert_paper(meta, [(0, chunk) for chunk in chunk_text(entry.abstract)])
        stats.bib_indexed += 1
    for paper_id, row in rows if prune else []:
        if _is_bib_row(row) and row.path not in wanted:
            store.delete_paper(paper_id)
            stats.removed += 1


def _is_bib_row(meta: PaperMeta) -> bool:
    return meta.path.startswith(BIB_PREFIX)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per embed batch is noise
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Index Paperpile PDFs into SQLite")
    parser.add_argument("pdf_dir", nargs="?", type=Path, default=settings.paperpile_dir)
    parser.add_argument(
        "--bib", type=Path, default=settings.paperpile_bib, help="Paperpile BibTeX export"
    )
    args = parser.parse_args(argv)
    if (not args.pdf_dir or not args.pdf_dir.is_dir()) and not (args.bib and args.bib.is_file()):
        parser.error("Pass a PDF directory (or PAPERPILE_DIR) and/or --bib (PAPERPILE_BIB)")
    if args.pdf_dir and not args.pdf_dir.is_dir():
        parser.error(f"PDF directory not found: {args.pdf_dir}")
    library = None
    if args.bib:
        if not args.bib.is_file():
            parser.error(f"BibTeX file not found: {args.bib}")
        entries = load_bibtex(args.bib)
        library = PaperLibrary(entries)
        log.info("loaded %d BibTeX entries from %s", len(entries), args.bib)
    else:
        log.warning("no BibTeX given (--bib / PAPERPILE_BIB): citation keys will not be set")

    store = SqliteStore(settings.db_path)
    s = index_directory(store, args.pdf_dir, library)
    log.info(
        "done: %d indexed, %d unchanged, %d relinked, %d bib-only, %d removed, %d failed",
        s.indexed,
        s.unchanged,
        s.relinked,
        s.bib_indexed,
        s.removed,
        s.failed,
    )
    if s.unmatched:
        shown = ", ".join(s.unmatched[:10]) + (" …" if len(s.unmatched) > 10 else "")
        log.warning("%d PDFs matched no BibTeX entry: %s", len(s.unmatched), shown)

    vectors = make_vector_index(store, settings)
    if vectors is None:
        log.info("EMBEDDING_MODEL not set: skipping embeddings (full-text search only)")
        return 0
    try:
        n = asyncio.run(vectors.backfill(on_progress=_log_progress))
        log.info("embedded %d chunks with %s", n, vectors.embedder.model)
    except Exception as e:
        # The server retries missing embeddings at startup, so this is not fatal
        log.error("embedding failed (is Ollama running?): %s", e)
    return 0


def _log_progress(done: int, total: int) -> None:
    log.info("embeddings: %d / %d chunks", done, total)


if __name__ == "__main__":
    sys.exit(main())
