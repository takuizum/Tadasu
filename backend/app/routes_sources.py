"""API for evidence sources the user adds in the app (web pages, PDF URLs, uploaded PDFs).

    GET    /api/sources                       → list[SourceInfo]
    POST   /api/sources/url   {"url": ...}    → SourceInfo   (re-adding a URL re-fetches it)
    POST   /api/sources/pdf?filename=x.pdf    → SourceInfo   (raw application/pdf body)
    PUT    /api/sources/{id}/key {"citation_key": ...} → SourceInfo
    DELETE /api/sources/{id}                  → 204

Paperpile papers are not listed or deletable here; they are managed by the indexer CLI.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.db.sqlite_store import USER_SOURCE_KINDS, PaperMeta, SourceRow, SqliteStore
from app.schemas import AddUrlRequest, SourceInfo, SourceKeyRequest
from app.services.embeddings import VectorIndex
from app.services.sources import MAX_BYTES, ExtractedSource, SourceError, fetch_url, pdf_to_source
from app.source_keys import KEY_RE, MAX_KEY_CHARS

router = APIRouter(prefix="/api/sources")
log = logging.getLogger(__name__)


def _store(request: Request) -> SqliteStore:
    return request.app.state.store


def _info(row: SourceRow) -> SourceInfo:
    return SourceInfo(
        id=row.id,
        kind=row.kind,
        citation_key=row.citation_key,
        title=row.title,
        url=row.url,
        chunks=row.chunks,
        added_at=row.mtime,
    )


async def _save(
    store: SqliteStore,
    vectors: VectorIndex | None,
    src: ExtractedSource,
    path: str,
    kind: str,
) -> SourceInfo:
    meta = PaperMeta(path=path, title=src.title, kind=kind, url=src.url, mtime=time.time())
    paper_id = await asyncio.to_thread(store.upsert_paper, meta, src.pages)
    if vectors is not None:
        # Embed now so the re-check the UI starts right after this already uses vectors.
        # Failure is not fatal: the source is still found by full-text search.
        try:
            await vectors.backfill()
        except Exception as e:
            log.warning("embedding %s failed: %s", path, e)
    return _info(_find(store, paper_id))


def _find(store: SqliteStore, source_id: int) -> SourceRow:
    """Only sources added in the app: Paperpile papers are not changed here."""
    row = next((r for r in store.list_sources(USER_SOURCE_KINDS) if r.id == source_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="資料が見つかりません。")
    return row


@router.get("", response_model=list[SourceInfo])
async def list_sources(request: Request) -> list[SourceInfo]:
    return [_info(r) for r in _store(request).list_sources()]


def _describe_url_fetch_error(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return (
                f"アクセスが拒否されました（HTTP {code}）。ログインが必要なページや自動取得を"
                "制限しているサイトの可能性があります（PDFの場合は保存して「PDFファイルを選択して追加」から登録できます）。"
            )
        if code == 404:
            return "ページが見つかりませんでした（HTTP 404）。URLを確認してください。"
        if code == 429:
            return "アクセス集中のため一時的に制限されました（HTTP 429）。しばらく待ってから再試行してください。"
        if code >= 500:
            return f"取得先サイトのサーバーエラーです（HTTP {code}）。しばらく待ってから再試行してください。"
        return f"取得に失敗しました（HTTP {code}）。"
    if isinstance(exc, httpx.TimeoutException):
        return "ページの取得がタイムアウトしました。サイトが応答していないかファイルが大きすぎる可能性があります。"
    if isinstance(exc, httpx.ConnectError):
        return (
            "サイトに接続できませんでした。URLに誤りがないか、ネットワーク接続を確認してください。"
        )
    return f"取得に失敗しました（{type(exc).__name__}）。"


@router.post("/url", response_model=SourceInfo)
async def add_url(body: AddUrlRequest, request: Request) -> SourceInfo:
    client: httpx.AsyncClient = request.app.state.http
    try:
        src = await fetch_url(body.url, client)
    except SourceError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=_describe_url_fetch_error(e)) from e
    assert src.url
    return await _save(_store(request), request.app.state.vectors, src, src.url, "web")


@router.post("/pdf", response_model=SourceInfo)
async def upload_pdf(request: Request, filename: str = Query(...)) -> SourceInfo:
    # Not a CORS-safelisted type, so a cross-site page cannot send this without a preflight
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/pdf":
        raise HTTPException(
            status_code=415, detail="Content-Type は application/pdf にしてください。"
        )
    data = await request.body()
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="ファイルが大きすぎます。")
    title = Path(filename).stem or "uploaded"
    try:
        src = await asyncio.to_thread(pdf_to_source, data, title)
    except SourceError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Content-addressed, so uploading the same file twice updates one entry
    sources_dir: Path = request.app.state.settings.sources_dir
    sources_dir.mkdir(parents=True, exist_ok=True)
    dest = sources_dir / f"{hashlib.sha256(data).hexdigest()[:16]}.pdf"
    dest.write_bytes(data)
    return await _save(_store(request), request.app.state.vectors, src, str(dest), "pdf")


@router.put("/{source_id}/key", response_model=SourceInfo)
async def set_key(source_id: int, body: SourceKeyRequest, request: Request) -> SourceInfo:
    store = _store(request)
    _find(store, source_id)
    key = body.citation_key.strip().removeprefix("@")
    if not KEY_RE.fullmatch(key) or len(key) > MAX_KEY_CHARS:
        raise HTTPException(
            status_code=422,
            detail="引用キーは半角の英数字と _ - . : + / で書いてください（最初と最後は英数字か _）。",
        )
    if not store.rename_source(source_id, key):
        raise HTTPException(status_code=409, detail=f"「{key}」はほかの文献が使っています。")
    return _info(_find(store, source_id))


@router.delete("/{source_id}", status_code=204)
async def delete_source(source_id: int, request: Request) -> Response:
    store = _store(request)
    _find(store, source_id)
    deleted = store.delete_paper(source_id)
    if deleted and deleted.kind == "pdf":
        Path(deleted.path).unlink(missing_ok=True)
    return Response(status_code=204)
