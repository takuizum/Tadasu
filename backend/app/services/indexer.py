"""Build the local paper index from Paperpile PDFs.

Usage:
    uv run python -m app.services.indexer [PDF_DIR]   # defaults to PAPERPILE_DIR

Unchanged files (same mtime) are skipped. Citation keys are not resolved yet: Paperpile
filenames are used as titles. TODO: read a Paperpile BibTeX export to map PDFs → citation keys,
authors and years, and compute embeddings for chunks_vec.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import fitz  # PyMuPDF

from app.config import get_settings
from app.db.sqlite_store import PaperMeta, SqliteStore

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
    with fitz.open(pdf_path) as doc:
        for page_no, page in enumerate(doc, start=1):
            for chunk in chunk_text(page.get_text()):
                chunks.append((page_no, chunk))
    return chunks


def index_directory(store: SqliteStore, pdf_dir: Path) -> tuple[int, int]:
    indexed = skipped = 0
    for pdf in sorted(pdf_dir.rglob("*.pdf")):
        mtime = pdf.stat().st_mtime
        if store.paper_mtime(str(pdf)) == mtime:
            skipped += 1
            continue
        try:
            pages = extract_pages(pdf)
        except Exception as e:  # broken/encrypted PDFs should not stop the run
            log.warning("failed to parse %s: %s", pdf, e)
            continue
        store.upsert_paper(PaperMeta(path=str(pdf), title=pdf.stem, mtime=mtime), pages)
        indexed += 1
        log.info("indexed %s (%d chunks)", pdf.name, len(pages))
    return indexed, skipped


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Index Paperpile PDFs into SQLite")
    parser.add_argument("pdf_dir", nargs="?", type=Path, default=settings.paperpile_dir)
    args = parser.parse_args(argv)
    if not args.pdf_dir or not args.pdf_dir.is_dir():
        parser.error("PDF directory not found: pass it or set PAPERPILE_DIR")
    store = SqliteStore(settings.db_path, settings.embedding_dim)
    indexed, skipped = index_directory(store, args.pdf_dir)
    log.info("done: %d indexed, %d unchanged", indexed, skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
