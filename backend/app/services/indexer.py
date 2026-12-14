"""Build the local paper index from Paperpile PDFs.

Usage:
    uv run python -m app.services.indexer [PDF_DIR]   # defaults to PAPERPILE_DIR

With a Paperpile BibTeX export (--bib or PAPERPILE_BIB), each PDF gets its citation key,
title, authors and year (see paper_matcher.py); otherwise the file name is used as the title.
Unchanged PDFs (same mtime) are not re-parsed, but their bibliographic data is still updated
when the BibTeX changed. TODO: compute embeddings for chunks_vec.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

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
    )


@dataclass
class IndexStats:
    indexed: int = 0
    unchanged: int = 0
    relinked: int = 0  # PDF unchanged, bibliographic data updated
    failed: int = 0
    unmatched: list[str] = field(default_factory=list)


def index_directory(
    store: SqliteStore, pdf_dir: Path, library: PaperLibrary | None = None
) -> IndexStats:
    stats = IndexStats()
    for pdf in sorted(pdf_dir.rglob("*.pdf")):
        mtime = pdf.stat().st_mtime
        meta = paper_meta(pdf, mtime, library)
        if library and meta.citation_key is None:
            stats.unmatched.append(pdf.name)
        stored = store.get_paper(str(pdf))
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
        store.upsert_paper(meta, pages)
        stats.indexed += 1
        log.info("indexed %s (%d chunks, key=%s)", pdf.name, len(pages), meta.citation_key)
    return stats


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
    if not args.pdf_dir or not args.pdf_dir.is_dir():
        parser.error("PDF directory not found: pass it or set PAPERPILE_DIR")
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
        "done: %d indexed, %d unchanged, %d relinked, %d failed",
        s.indexed,
        s.unchanged,
        s.relinked,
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
