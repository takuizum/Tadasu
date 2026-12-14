"""API for Paperpile library status, on-demand sync, citation keys, and inline PDF viewing.

GET  /api/papers/status        → PaperpileStatus
POST /api/papers/sync          → PaperpileStatus
GET  /api/papers/citations     → list[CitationCandidate]
GET  /api/papers/{paper_id}/pdf → application/pdf (inline, supports #page=N in browsers)
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import CitationCandidate, PaperpileStatus, PaperpileSyncStats
from app.services.bibtex import BibEntry, load_bibtex, parse_bibtex
from app.services.indexer import index_directory
from app.services.paper_matcher import PaperLibrary

router = APIRouter(prefix="/api/papers")


def _bib_label(settings: Settings) -> str | None:
    if settings.paperpile_bib:
        return str(settings.paperpile_bib)
    if settings.paperpile_bib_url:
        host = urlparse(settings.paperpile_bib_url).netloc or "remote"
        return f"URL ({host})"
    return None


def _build_status(request: Request) -> PaperpileStatus:
    settings: Settings = request.app.state.settings
    store: SqliteStore = request.app.state.store
    counts = store.paperpile_counts()
    configured = bool(
        settings.paperpile_dir or settings.paperpile_bib or settings.paperpile_bib_url
    )
    return PaperpileStatus(
        configured=configured,
        pdf_dir=str(settings.paperpile_dir) if settings.paperpile_dir else None,
        bib_source=_bib_label(settings),
        total_papers=counts.total_papers,
        pdf_papers=counts.pdf_papers,
        bib_only_papers=counts.bib_only_papers,
        linked_papers=counts.linked_papers,
        unmatched_pdfs=counts.unmatched_pdfs,
        total_chunks=counts.total_chunks,
        last_synced_at=getattr(request.app.state, "paperpile_last_synced_at", None),
        last_sync=getattr(request.app.state, "paperpile_last_sync", None),
    )


async def _load_bib_entries(settings: Settings, client: httpx.AsyncClient) -> list[BibEntry] | None:
    if settings.paperpile_bib:
        if not settings.paperpile_bib.is_file():
            raise HTTPException(
                status_code=422,
                detail=f"BibTeXファイルが見つかりません: {settings.paperpile_bib}",
            )
        return await asyncio.to_thread(load_bibtex, settings.paperpile_bib)
    if settings.paperpile_bib_url:
        url = settings.paperpile_bib_url.strip()
        if urlparse(url).scheme not in ("http", "https"):
            raise HTTPException(
                status_code=422,
                detail="PAPERPILE_BIB_URL は http:// または https:// で指定してください。",
            )
        try:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise HTTPException(
                status_code=502,
                detail=f"BibTeX URLの取得に失敗しました（HTTP {e.response.status_code}）。",
            ) from e
        except httpx.HTTPError as e:
            raise HTTPException(
                status_code=502, detail=f"BibTeX URLの取得に失敗しました: {e}"
            ) from e
        return await asyncio.to_thread(parse_bibtex, resp.text)
    return None


@router.get("/status", response_model=PaperpileStatus)
async def paperpile_status(request: Request) -> PaperpileStatus:
    return _build_status(request)


@router.get("/citations", response_model=list[CitationCandidate])
async def list_citations(request: Request) -> list[CitationCandidate]:
    store: SqliteStore = request.app.state.store
    return [
        CitationCandidate(
            citation_key=r.citation_key,
            title=r.title,
            authors=r.authors,
            year=r.year,
        )
        for r in store.list_citations()
    ]


@router.post("/sync", response_model=PaperpileStatus)
async def sync_paperpile(request: Request) -> PaperpileStatus:
    settings: Settings = request.app.state.settings
    store: SqliteStore = request.app.state.store
    if not (settings.paperpile_dir or settings.paperpile_bib or settings.paperpile_bib_url):
        raise HTTPException(
            status_code=422,
            detail="PAPERPILE_DIR または PAPERPILE_BIB（PAPERPILE_BIB_URL）が設定されていません。",
        )
    if settings.paperpile_dir and not settings.paperpile_dir.is_dir():
        raise HTTPException(
            status_code=422,
            detail=f"Paperpileフォルダが見つかりません: {settings.paperpile_dir}",
        )

    lock: asyncio.Lock = request.app.state.paperpile_sync_lock
    async with lock:
        entries = await _load_bib_entries(settings, request.app.state.http)
        library = PaperLibrary(entries) if entries is not None else None
        stats = await asyncio.to_thread(index_directory, store, settings.paperpile_dir, library)
        request.app.state.paperpile_last_synced_at = time.time()
        request.app.state.paperpile_last_sync = PaperpileSyncStats(
            indexed=stats.indexed,
            unchanged=stats.unchanged,
            relinked=stats.relinked,
            bib_indexed=stats.bib_indexed,
            removed=stats.removed,
            failed=stats.failed,
            unmatched=stats.unmatched,
        )
    return _build_status(request)


@router.get("/{paper_id}/pdf")
async def view_paper_pdf(paper_id: int, request: Request) -> FileResponse:
    store: SqliteStore = request.app.state.store
    meta = store.get_paper_by_id(paper_id)
    if meta is None or meta.kind not in ("paperpile", "pdf") or meta.path.startswith("bib:"):
        raise HTTPException(status_code=404, detail="PDFが見つかりません。")
    pdf_path = Path(meta.path)
    if not pdf_path.is_file() or pdf_path.suffix.lower() != ".pdf":
        raise HTTPException(status_code=404, detail="PDFファイルがディスク上に存在しません。")
    return FileResponse(
        pdf_path,
        filename=pdf_path.name,
        media_type="application/pdf",
        content_disposition_type="inline",
    )
