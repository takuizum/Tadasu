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
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from app.config import get_settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.services.bibtex import load_bibtex
from app.services.embedder import Embedder, make_embedder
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


@dataclass
class IndexStats:
    indexed: int = 0
    unchanged: int = 0
    relinked: int = 0  # PDF unchanged, bibliographic data updated
    bib_indexed: int = 0  # BibTeX entries without a local PDF indexed via their abstract
    removed: int = 0  # Stale Paperpile rows deleted because PDF/BibTeX entry disappeared
    embedded: int = 0  # Chunks embedded (new + backfilled)
    failed: int = 0
    unmatched: list[str] = field(default_factory=list)


_BACKFILL_BATCH = 64


def _embed_pages(
    store: SqliteStore, embedder: Embedder | None, pages: list[tuple[int, str]]
) -> list[list[float]] | None:
    if embedder is None or not store.vec_enabled or not pages:
        return None
    try:
        return embedder.embed_documents([text for _, text in pages])
    except Exception as e:
        log.warning("embedding failed (chunks will be stored without vectors): %s", e)
        return None


def backfill_embeddings(store: SqliteStore, embedder: Embedder) -> int:
    """Compute embeddings for any chunks currently in SQLite that lack a row in `chunks_vec`."""
    if not store.vec_enabled:
        return 0
    missing = store.chunks_missing_embeddings()
    if not missing:
        return 0
    total = 0
    for i in range(0, len(missing), _BACKFILL_BATCH):
        batch = missing[i : i + _BACKFILL_BATCH]
        try:
            vecs = embedder.embed_documents([text for _, text in batch])
        except Exception as e:
            log.warning("embedding backfill stopped early after %d chunks: %s", total, e)
            break
        store.set_embeddings([(cid, vec) for (cid, _), vec in zip(batch, vecs, strict=True)])
        total += len(batch)
    return total


def index_directory(
    store: SqliteStore,
    pdf_dir: Path | None,
    library: PaperLibrary | None = None,
    embedder: Embedder | None = None,
) -> IndexStats:
    stats = IndexStats()
    seen_paths: set[str] = set()
    matched_keys: set[str] = set()

    if pdf_dir and pdf_dir.is_dir():
        for pdf in sorted(pdf_dir.rglob("*.pdf")):
            path_str = str(pdf)
            seen_paths.add(path_str)
            mtime = pdf.stat().st_mtime
            meta = paper_meta(pdf, mtime, library)
            if meta.citation_key:
                matched_keys.add(meta.citation_key)
            elif library:
                stats.unmatched.append(pdf.name)
            stored = store.get_paper(path_str)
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
            if not pages and meta.abstract:
                pages = [(0, chunk) for chunk in chunk_text(meta.abstract)]
            vecs = _embed_pages(store, embedder, pages)
            store.upsert_paper(meta, pages, vecs)
            if vecs:
                stats.embedded += len(vecs)
            stats.indexed += 1
            log.info("indexed %s (%d chunks, key=%s)", pdf.name, len(pages), meta.citation_key)

    if library:
        for entry in library.entries:
            if entry.key in matched_keys or not entry.abstract:
                continue
            bib_path = f"bib:{entry.key}"
            seen_paths.add(bib_path)
            bib_meta = PaperMeta(
                path=bib_path,
                title=entry.title or entry.key,
                citation_key=entry.key,
                authors=entry.authors,
                year=entry.year,
                url=entry.url,
                doi=entry.doi,
                abstract=entry.abstract,
            )
            stored = store.get_paper(bib_path)
            if stored == bib_meta:
                continue
            pages = [(0, chunk) for chunk in chunk_text(entry.abstract)]
            vecs = _embed_pages(store, embedder, pages)
            store.upsert_paper(bib_meta, pages, vecs)
            if vecs:
                stats.embedded += len(vecs)
            stats.bib_indexed += 1

    # Remove stale Paperpile entries (deleted/moved PDFs or bib-only rows now backed by a PDF)
    for paper_id, existing in store.list_papers_by_kind("paperpile"):
        if existing.path not in seen_paths:
            store.delete_paper(paper_id)
            stats.removed += 1

    if embedder is not None:
        stats.embedded += backfill_embeddings(store, embedder)

    return stats


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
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

    store = SqliteStore(settings.db_path, settings.embedding_dim)
    embedder = make_embedder(settings)
    s = index_directory(store, args.pdf_dir, library, embedder)
    log.info(
        "done: %d indexed, %d unchanged, %d relinked, %d bib-only, "
        "%d removed, %d embedded, %d failed",
        s.indexed,
        s.unchanged,
        s.relinked,
        s.bib_indexed,
        s.removed,
        s.embedded,
        s.failed,
    )
    if s.unmatched:
        shown = ", ".join(s.unmatched[:10]) + (" …" if len(s.unmatched) > 10 else "")
        log.warning("%d PDFs matched no BibTeX entry: %s", len(s.unmatched), shown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
