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


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    step = size - overlap
    return [text[i : i + size] for i in range(0, max(len(text) - overlap, 1), step)]


def extract_pages(pdf_path: Path) -> list[tuple[int, str]]:
    chunks: list[tuple[int, str]] = []
    with pymupdf.open(pdf_path) as doc:
        for page_no, page in enumerate(doc, start=1):
            for chunk in chunk_text(page.get_text()):
                chunks.append((page_no, chunk))
    return chunks


def paper_meta(pdf: Path, mtime: float, library: PaperLibrary | None) -> PaperMeta:
    entry = library.match(pdf) if library else None
    if entry is None:
        return PaperMeta(path=str(pdf), title=pdf.stem, mtime=mtime)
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
        if library and meta.citation_key is None:
            stats.unmatched.append(pdf.name)
        if stored and stored.mtime == mtime:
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
