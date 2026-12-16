"""API for Paperpile library status, on-demand sync, citation keys, and inline PDF viewing.

GET  /api/papers/status        → PaperpileStatus
POST /api/papers/sync          → PaperpileStatus (with an API key: refreshes the list)
GET  /api/papers/library       → PaperpileLibrary (the stored list)
PUT  /api/papers/library/selection (LibrarySelection) → PaperpileStatus
GET  /api/papers/citations     → list[CitationCandidate]
GET  /api/papers/{paper_id}/pdf → application/pdf (inline, supports #page=N in browsers)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import (
    CitationCandidate,
    LibraryItem,
    LibrarySelection,
    PaperpileLibrary,
    PaperpileProgress,
    PaperpileStatus,
    PaperpileSyncStats,
)
from app.services.bibtex import BibEntry, load_bibtex, parse_bibtex
from app.services.embeddings import VectorIndex, backfill_in_background
from app.services.indexer import API_PREFIX, IndexStats, index_directory
from app.services.paper_matcher import PaperLibrary
from app.services.paperpile_api import (
    FOLDERS,
    REFRESHED_AT,
    PaperpileClient,
    PaperpileError,
    load_selected,
    refresh_library,
    view_url,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/papers")

_REFRESH_AFTER = 24 * 3600.0  # age of the list, with PAPERPILE_AUTO_SYNC
_EMBED_EVERY = 50  # PDFs; makes them searchable by meaning before the whole sync is done


def paperpile_configured(settings: Settings) -> bool:
    return bool(
        settings.paperpile_api_key
        or settings.paperpile_dir
        or settings.paperpile_bib
        or settings.paperpile_bib_url
    )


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
    configured = paperpile_configured(settings)
    listed, selected = store.library_counts()
    refreshed_at = store.get_meta(REFRESHED_AT)
    return PaperpileStatus(
        configured=configured,
        auto_sync=bool(configured and settings.paperpile_auto_sync),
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
        uses_api=bool(settings.paperpile_api_key),
        library_total=listed,
        library_selected=selected,
        library_refreshed_at=float(refreshed_at) if refreshed_at else None,
        progress=request.app.state.paperpile_progress,
        sync_error=request.app.state.paperpile_sync_error,
    )


async def _load_bib_entries(settings: Settings, client: httpx.AsyncClient) -> list[BibEntry] | None:
    """Entries of the configured BibTeX, or None if none is configured.

    Nothing parsed means a broken source (a login page, an expired URL), not an empty library.
    """
    entries = await _read_bib(settings, client)
    if entries == []:
        raise HTTPException(
            status_code=502,
            detail="BibTeXから文献を1件も読み取れませんでした。既存の登録は変更していません。"
            "URLの有効期限やファイルの内容を確認してください。",
        )
    return entries


async def _read_bib(settings: Settings, client: httpx.AsyncClient) -> list[BibEntry] | None:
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
    found = {
        r.citation_key: CitationCandidate(
            citation_key=r.citation_key,
            title=r.title,
            authors=r.authors,
            year=r.year,
        )
        for r in store.list_citations()
    }
    if request.app.state.settings.paperpile_api_key:  # can be cited before they are selected
        for row in store.list_library():
            key = row["citation_key"]
            found.setdefault(
                key,
                CitationCandidate(
                    citation_key=key,
                    title=row["title"] or key,
                    authors=row["authors"],
                    year=row["year"],
                ),
            )
    return sorted(found.values(), key=lambda c: (-(c.year or 0), c.citation_key))


@router.get("/library", response_model=PaperpileLibrary)
def paperpile_library(request: Request) -> PaperpileLibrary:
    """The stored list. Asks Paperpile nothing."""
    store: SqliteStore = request.app.state.store
    return PaperpileLibrary(
        items=[
            LibraryItem(
                id=r["id"],
                citation_key=r["citation_key"],
                title=r["title"],
                authors=r["authors"],
                year=r["year"],
                folders=json.loads(r["folders"]),
                has_pdf=r["file_id"] is not None,
                selected=bool(r["selected"]),
                content=r["content"],
                view_url=view_url(f"{API_PREFIX}{r['file_id']}", 0) if r["file_id"] else None,
            )
            for r in store.list_library()
        ],
        folders=json.loads(store.get_meta(FOLDERS) or "{}"),
    )


@router.put("/library/selection", response_model=PaperpileStatus)
async def select_papers(body: LibrarySelection, request: Request) -> PaperpileStatus:
    state = request.app.state
    if not state.settings.paperpile_api_key:
        raise HTTPException(
            status_code=422, detail="「設定」タブで Paperpile の APIキーを入力してください。"
        )

    def apply() -> None:
        for key in state.store.select_in_library(body.add, body.remove):
            state.store.delete_paperpile(key)

    await asyncio.to_thread(apply)
    await _request_api_sync(state, refresh=False)
    return _build_status(request)


async def run_paperpile_sync(app_state: Any) -> IndexStats:
    """Execute one serialized Paperpile sync pass against `app.state`."""
    settings: Settings = app_state.settings
    store: SqliteStore = app_state.store
    vectors: VectorIndex | None = app_state.vectors
    lock: asyncio.Lock = app_state.paperpile_sync_lock

    async with lock:
        entries = await _load_bib_entries(settings, app_state.http)
        library = PaperLibrary(entries) if entries is not None else None
        stats = await asyncio.to_thread(index_directory, store, settings.paperpile_dir, library)
        _finished(app_state, stats)
    _embed(app_state, vectors)
    return stats


def _finished(app_state: Any, stats: IndexStats) -> None:
    app_state.paperpile_last_synced_at = time.time()
    app_state.paperpile_last_sync = PaperpileSyncStats(
        indexed=stats.indexed,
        unchanged=stats.unchanged,
        relinked=stats.relinked,
        bib_indexed=stats.bib_indexed,
        removed=stats.removed,
        failed=stats.failed,
        unmatched=stats.unmatched,
    )


def _in_background(app_state: Any, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    task = asyncio.create_task(coro)
    background: set[asyncio.Task[None]] = app_state.background
    background.add(task)
    task.add_done_callback(background.discard)
    return task


def _embed(app_state: Any, vectors: VectorIndex | None) -> asyncio.Task[None] | None:
    # A whole library takes minutes to embed; full-text search already finds the papers
    if vectors is None:
        return None
    return _in_background(app_state, backfill_in_background(vectors))


async def _run_api_sync(app_state: Any) -> None:
    """Refresh the list if asked to, then read the selected PDFs that are missing.

    Never raises: the status carries the error. One runs at a time; requests made meanwhile
    are picked up before it ends. Saving the settings cancels it, and `follow_paperpile_api`
    then goes on from what is already stored.
    """
    settings: Settings = app_state.settings
    vectors: VectorIndex | None = app_state.vectors
    store: SqliteStore = app_state.store
    if not settings.paperpile_api_key or app_state.paperpile_progress is not None:
        return
    app_state.paperpile_progress = PaperpileProgress(listing=app_state.paperpile_refresh_wanted)
    app_state.paperpile_sync_error = None
    embedding: asyncio.Task[None] | None = None

    async def on_list(done: int, total: int) -> None:
        app_state.paperpile_progress = PaperpileProgress(listing=True, done=done, total=total)

    async def on_pdf(done: int, total: int) -> None:
        nonlocal embedding
        app_state.paperpile_progress = PaperpileProgress(done=done, total=total)
        if done % _EMBED_EVERY == 0 and (embedding is None or embedding.done()):
            embedding = _embed(app_state, vectors)

    try:
        async with app_state.paperpile_sync_lock:
            client = PaperpileClient(settings.paperpile_api_key, app_state.http)
            while True:
                app_state.paperpile_load_wanted = False
                removed = 0
                if app_state.paperpile_refresh_wanted:
                    removed = await refresh_library(store, client, on_list)
                    app_state.paperpile_refresh_wanted = False
                stats = await load_selected(store, client, on_pdf)
                stats.removed += removed
                _finished(app_state, stats)
                if stats.indexed or stats.bib_indexed:
                    _embed(app_state, vectors)
                if not (app_state.paperpile_load_wanted or app_state.paperpile_refresh_wanted):
                    break
    except PaperpileError as e:
        app_state.paperpile_refresh_wanted = False
        app_state.paperpile_sync_error = str(e)
    except Exception as e:
        log.exception("Paperpile API sync failed")
        app_state.paperpile_refresh_wanted = False
        app_state.paperpile_sync_error = f"読み込みが途中で止まりました（{type(e).__name__}）。"
    finally:
        app_state.paperpile_progress = None


async def _request_api_sync(app_state: Any, *, refresh: bool) -> None:
    app_state.paperpile_load_wanted = True
    app_state.paperpile_refresh_wanted |= refresh
    if app_state.paperpile_progress is None:
        _in_background(app_state, _run_api_sync(app_state))
        await asyncio.sleep(0)  # let it set `progress`


async def follow_paperpile_api(app_state: Any) -> None:
    """Background task: finish what was interrupted; with auto-sync, refresh the list daily."""
    settings: Settings = app_state.settings
    while True:
        refreshed_at = float(app_state.store.get_meta(REFRESHED_AT) or 0)
        if settings.paperpile_auto_sync and time.time() - refreshed_at > _REFRESH_AFTER:
            app_state.paperpile_refresh_wanted = True
        await _run_api_sync(app_state)
        await asyncio.sleep(3600)


def _is_relevant_fs_change(changed_path: str, bib_path: Path | None) -> bool:
    p = Path(changed_path)
    if p.suffix.lower() == ".pdf":
        return True
    if bib_path is not None and p.resolve() == bib_path.resolve():
        return True
    return False


async def watch_paperpile(app_state: Any, stop_event: asyncio.Event) -> None:
    """Background task: initial sync on startup, then watch PAPERPILE_DIR / PAPERPILE_BIB."""
    settings: Settings = app_state.settings
    try:
        s = await run_paperpile_sync(app_state)
        log.info(
            "auto-sync initial pass: %d indexed, %d relinked, %d bib-only, %d removed",
            s.indexed,
            s.relinked,
            s.bib_indexed,
            s.removed,
        )
    except Exception as e:
        log.warning("auto-sync initial pass failed: %s", e)

    watch_roots: list[Path] = []
    if settings.paperpile_dir and settings.paperpile_dir.is_dir():
        watch_roots.append(settings.paperpile_dir)
    bib_file = (
        settings.paperpile_bib
        if settings.paperpile_bib and settings.paperpile_bib.is_file()
        else None
    )
    if bib_file is not None:
        watch_roots.append(bib_file)
    if not watch_roots:
        return

    try:
        from watchfiles import awatch
    except ImportError:
        log.warning("watchfiles is not installed; continuous Paperpile watching is disabled")
        return

    async for changes in awatch(*watch_roots, stop_event=stop_event, debounce=1500, step=350):
        if stop_event.is_set():
            break
        if not any(_is_relevant_fs_change(path_str, bib_file) for _, path_str in changes):
            continue
        try:
            s = await run_paperpile_sync(app_state)
            log.info(
                "auto-sync updated: %d indexed, %d relinked, %d bib-only, %d removed",
                s.indexed,
                s.relinked,
                s.bib_indexed,
                s.removed,
            )
        except Exception as e:
            log.warning("auto-sync pass failed: %s", e)


@router.post("/sync", response_model=PaperpileStatus)
async def sync_paperpile(request: Request) -> PaperpileStatus:
    settings: Settings = request.app.state.settings
    if not paperpile_configured(settings):
        raise HTTPException(
            status_code=422,
            detail="「設定」タブで Paperpile の APIキーか、PDF フォルダを指定してください。",
        )
    if settings.paperpile_api_key:
        # Goes on in the background; the page follows `progress`
        await _request_api_sync(request.app.state, refresh=True)
        return _build_status(request)
    if settings.paperpile_dir and not settings.paperpile_dir.is_dir():
        raise HTTPException(
            status_code=422,
            detail=f"Paperpileフォルダが見つかりません: {settings.paperpile_dir}",
        )
    await run_paperpile_sync(request.app.state)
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
