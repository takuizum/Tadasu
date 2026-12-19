"""Sync from the Paperpile API (https://www.paperpile.dev), without Google Drive or BibTeX.

Two steps, so that a large library costs few requests: `refresh_library` stores the list of all
references (one request per 100), and `load_selected` reads the PDFs of those the user picked.
The text goes into the index and the PDF itself is not kept; evidence links open it in
Paperpile. Nothing is sent except the API key, so the manuscript never reaches Paperpile.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields
from typing import Any

import httpx
import pymupdf

from app.db.sqlite_store import PaperMeta, SqliteStore
from app.services.indexer import (
    API_PREFIX,
    IndexStats,
    chunk_pages,
    chunk_text,
    sync_abstracts,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.paperpile.com/v1"

_PAGE_SIZE = 100
_DOWNLOADS = 2  # Paperpile runs at most two file reads at a time per account
_ATTEMPTS = 4
_MAX_WAIT = 90.0  # the rate limit window is 60 seconds
_MAX_PDF_BYTES = 300 * 1024 * 1024
_GIVE_UP_AFTER = 6  # failures in a row: the connection is gone, not a single bad file
_FIELDS = (
    *("id", "title", "citekey", "author", "published", "url", "doi", "abstract"),
    *("files", "folders", "created_at"),
)
_TAG_RE = re.compile(r"</?(?:i|b|em|strong|sub|sup|span)\b[^>]*>", re.IGNORECASE)
_FILE_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


OnProgress = Callable[[int, int], Awaitable[None]]

# Keys of the `meta` table
REFRESHED_AT = "paperpile_library_at"
FOLDERS = "paperpile_folders"


class PaperpileError(Exception):
    """Message is for the user and never contains the key."""


@dataclass
class CloudReference:
    """One reference. Attribute names match `BibEntry`, so both can be indexed by abstract."""

    id: str
    key: str
    title: str | None = None
    authors: str | None = None
    year: int | None = None
    url: str | None = None
    doi: str | None = None
    abstract: str | None = None
    file_id: str | None = None  # main PDF
    file_size: int = 0
    file_time: float = 0.0
    folders: list[str] = field(default_factory=list)
    added: float = 0.0

    def row(self) -> dict[str, Any]:
        return {
            **{k: v for k, v in vars(self).items() if k != "key"},
            "citation_key": self.key,
            "folders": json.dumps(self.folders),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> CloudReference:
        names = {f.name for f in fields(cls)} - {"key", "folders"}
        return cls(
            key=row["citation_key"],
            folders=json.loads(row["folders"]),
            **{k: row[k] for k in names},
        )

    def meta(self) -> PaperMeta:
        return PaperMeta(
            path=f"{API_PREFIX}{self.file_id}",
            title=self.title or self.key,
            citation_key=self.key,
            authors=self.authors,
            year=self.year,
            mtime=self.file_time,
            url=self.url,
            doi=self.doi,
            abstract=self.abstract,
        )


def view_url(path: str, page: int) -> str | None:
    """Where the user reads a synced PDF (needs their Paperpile sign-in)."""
    if not path.startswith(API_PREFIX):
        return None
    url = f"https://app.paperpile.com/view/?id={path.removeprefix(API_PREFIX)}"
    return f"{url}&page={page}" if page > 0 else url


def _plain(value: Any) -> str | None:
    return " ".join(_TAG_RE.sub("", value).split()) or None if isinstance(value, str) else None


def _authors(people: Any) -> str | None:
    names = []
    for p in people if isinstance(people, list) else []:
        name = p.get("name") or ", ".join(x for x in (p.get("family"), p.get("given")) if x)
        if name:
            names.append(name)
    return " and ".join(names) or None


def parse_reference(raw: dict[str, Any]) -> CloudReference | None:
    """None without a citation key: nothing could refer to it, and the index needs one."""
    key = raw.get("citekey")
    if not key or not raw.get("id"):
        return None
    year = re.match(r"\d{4}", str(raw.get("published") or ""))
    doi = _plain(raw.get("doi"))
    urls = [u for u in str(raw.get("url") or "").split() if u.startswith(("http://", "https://"))]
    ref = CloudReference(
        id=raw["id"],
        key=key,
        title=_plain(raw.get("title")),
        authors=_authors(raw.get("author")),
        year=int(year.group()) if year else None,
        url=urls[0] if urls else (f"https://doi.org/{doi}" if doi else None),
        doi=doi,
        abstract=_plain(raw.get("abstract")),
        folders=[f for f in raw.get("folders") or [] if isinstance(f, str)],
        added=float(raw.get("created_at") or 0),
    )
    for f in raw.get("files") or []:
        if (
            isinstance(f, dict)
            and f.get("primary")
            and f.get("content_type") == "application/pdf"
            and _FILE_ID_RE.fullmatch(str(f.get("id")))
        ):
            ref.file_id = f["id"]
            ref.file_size = int(f.get("size") or 0)
            ref.file_time = float(f.get("created_at") or 0)
            break
    return ref


def extract_pdf_text(data: bytes) -> list[tuple[int, str]]:
    """Chunk PDF pages across boundaries, without annotations (user notes are not evidence)."""
    page_texts: list[tuple[int, str]] = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page_no, page in enumerate(doc, start=1):
            annotation = page.first_annot
            while annotation:
                annotation = page.delete_annot(annotation)
            page_texts.append((page_no, page.get_text()))
    return chunk_pages(page_texts)


def _error_message(resp: httpx.Response) -> str:
    try:
        code = resp.json()["error"].get("code")
    except (ValueError, KeyError, TypeError, AttributeError):
        code = None
    if resp.status_code == 401:
        return "Paperpile の APIキーが無効です。コピーし直して入力してください。"
    if code == "access_not_enabled":
        return (
            "この Paperpile アカウントでは、まだ API を使えません（限定ベータ）。"
            "support@paperpile.com に利用を申し込んでください。"
        )
    if resp.status_code == 403:
        return "この APIキーには、ライブラリを読む権限がありません。"
    if resp.status_code == 409:
        return "Paperpile 側の準備が終わっていません。少し待ってから試してください。"
    if resp.status_code == 429:
        return "Paperpile の回数制限に達しました。しばらく待ってから試してください。"
    return f"Paperpile がエラーを返しました（HTTP {resp.status_code}）。"


class PaperpileClient:
    def __init__(self, api_key: str, http: httpx.AsyncClient) -> None:
        self.http = http
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def _get(self, path: str, params: Any = None, timeout: float = 60) -> httpx.Response:
        """Waits and tries again when rate limited or busy. Raises PaperpileError otherwise,
        except for a 404, which is returned."""
        for attempt in range(1, _ATTEMPTS + 1):
            wait = 3.0 * attempt
            try:
                # Redirects to a file store: httpx drops the key when the host changes
                resp = await self.http.get(
                    f"{BASE_URL}{path}",
                    params=params,
                    headers=self.headers,
                    timeout=timeout,
                    follow_redirects=True,
                )
            except httpx.HTTPError as e:
                if attempt == _ATTEMPTS:
                    log.warning("Paperpile request failed: %s", type(e).__name__)
                    raise PaperpileError("Paperpile に接続できませんでした。") from None
            else:
                if resp.is_success or resp.status_code == 404:
                    return resp
                if attempt == _ATTEMPTS or (
                    resp.status_code != 429 and resp.status_code not in (500, 502, 503, 504)
                ):
                    raise PaperpileError(_error_message(resp))
                try:
                    wait = float(resp.headers["Retry-After"]) + 1
                except (KeyError, ValueError):
                    pass
            await asyncio.sleep(min(max(wait, 0), _MAX_WAIT))
        raise AssertionError("unreachable")

    async def _page(self, params: list[tuple[str, str]]) -> dict[str, Any]:
        resp = await self._get("/references", params)
        try:
            body = resp.json()
            if isinstance(body["data"], list):
                return body
        except (ValueError, KeyError, TypeError):
            pass
        raise PaperpileError("Paperpile から想定と違う応答が返りました。")

    async def count(self) -> int:
        return int((await self._page([("limit", "1"), ("fields", "id")])).get("total") or 0)

    async def folders(self) -> dict[str, str]:
        """Names by id, with the parents: "Statistics / IRT"."""
        resp = await self._get("/folders")
        try:
            raw = {f["id"]: f for f in resp.json()["data"]}
        except (ValueError, KeyError, TypeError):
            raise PaperpileError("Paperpile から想定と違う応答が返りました。") from None

        def path(folder_id: str, seen: tuple[str, ...] = ()) -> str:
            f = raw[folder_id]
            name, parent = str(f.get("name") or "?"), f.get("parent")
            if not isinstance(parent, str) or parent not in raw or parent in (*seen, folder_id):
                return name
            return f"{path(parent, (*seen, folder_id))} / {name}"

        return {i: path(i) for i in raw}

    async def references(self, on_progress: OnProgress) -> tuple[list[CloudReference], bool]:
        """The personal library, and whether the list is complete."""
        params = [("limit", str(_PAGE_SIZE)), ("sort", "date_added"), ("order", "desc")]
        params += [("fields", f) for f in _FIELDS] + [("expand", "files")]
        found: dict[str, CloudReference] = {}
        seen: set[str] = set()
        cursor: str | None = None
        cursors: set[str] = set()
        while True:
            body = await self._page([*params, ("cursor", cursor)] if cursor else params)
            for raw in body["data"]:
                seen.add(str(raw.get("id")))
                if ref := parse_reference(raw):
                    found[ref.id] = ref
            await on_progress(len(seen), int(body.get("total") or 0))
            cursor = body.get("cursor")
            if not cursor or cursor in cursors:
                break
            cursors.add(cursor)
        # The library can change between two pages; a short list must not delete anything
        return list(found.values()), bool(seen) and len(seen) >= int(body.get("total") or 0)

    async def pdf(self, file_id: str) -> bytes | None:
        resp = await self._get(f"/files/{file_id}/content", timeout=180)
        return resp.content if resp.is_success else None


async def refresh_library(
    store: SqliteStore, client: PaperpileClient, on_progress: OnProgress
) -> int:
    """Store the list of references. Returns how many papers were removed because they no
    longer exist at Paperpile."""
    refs, complete = await client.references(on_progress)
    if not refs:
        raise PaperpileError(
            "Paperpile から文献を1件も読み取れませんでした。既存の登録は変更していません。"
        )
    folders = await client.folders()

    def save() -> int:
        gone = store.save_library([r.row() for r in refs], complete)
        store.set_meta(FOLDERS, json.dumps(folders))
        store.set_meta(REFRESHED_AT, str(time.time()))
        return sum(store.delete_paperpile(key) for key in gone)

    return await asyncio.to_thread(save)


async def load_selected(
    store: SqliteStore, client: PaperpileClient, on_progress: OnProgress
) -> IndexStats:
    """Index the selected references: the PDF, or the abstract if there is none.

    Sends nothing when everything is already here, and can be cancelled at any point.
    """
    stats = IndexStats()

    def selected() -> list[CloudReference]:
        return [CloudReference.from_row(r) for r in store.list_library(selected_only=True)]

    refs = await asyncio.to_thread(selected)
    # Abstracts first: usable at once, long before many PDFs are read
    await asyncio.to_thread(sync_abstracts, store, refs, stats, prune=False)

    stored = {m.path: m for _, m in await asyncio.to_thread(store.list_papers_by_kind, "paperpile")}
    todo: list[CloudReference] = []
    for ref in (r for r in refs if r.file_id):
        meta, old = ref.meta(), stored.get(f"{API_PREFIX}{ref.file_id}")
        if old is None or old.mtime != meta.mtime:
            todo.append(ref)
        elif old != meta:
            await asyncio.to_thread(store.update_paper_meta, meta)
            stats.relinked += 1
        else:
            stats.unchanged += 1

    done = 0
    failures_in_a_row = 0
    queue = iter(todo)

    async def worker() -> None:
        nonlocal done, failures_in_a_row
        for ref in queue:
            try:
                ok = await _index_pdf(store, client, ref)
                failures_in_a_row = 0
            except PaperpileError:
                failures_in_a_row += 1
                if failures_in_a_row >= _GIVE_UP_AFTER:
                    raise
                ok = False
            if ok:
                stats.indexed += 1
            else:
                stats.failed += 1
            done += 1
            await on_progress(done, len(todo))

    if todo:
        await on_progress(0, len(todo))
        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(_DOWNLOADS):
                    group.create_task(worker())
        except ExceptionGroup as group_error:
            raise group_error.exceptions[0] from None

    def remove_unwanted() -> None:
        """Replaced PDFs, and those deselected while they were being read."""
        wanted = {f"{API_PREFIX}{r.file_id}" for r in selected() if r.file_id}
        for paper_id, m in store.list_papers_by_kind("paperpile"):
            if m.path.startswith(API_PREFIX) and m.path not in wanted:
                store.delete_paper(paper_id)
                stats.removed += 1

    await asyncio.to_thread(remove_unwanted)
    return stats


async def _index_pdf(store: SqliteStore, client: PaperpileClient, ref: CloudReference) -> bool:
    if ref.file_size > _MAX_PDF_BYTES:
        return False
    assert ref.file_id
    data = await client.pdf(ref.file_id)
    if data is None:
        return False
    try:
        pages = await asyncio.to_thread(extract_pdf_text, data)
    except Exception as e:  # broken or encrypted
        log.warning("failed to parse the PDF of %s: %s", ref.key, e)
        return False
    if not pages and ref.abstract:  # scanned, no text layer
        pages = [(0, c) for c in chunk_text(ref.abstract)]
    meta = ref.meta()
    await asyncio.to_thread(store.upsert_paper, meta, pages)
    # Its abstract, and a copy read from the folder earlier
    await asyncio.to_thread(store.delete_paperpile, ref.key, keep=meta.path)
    return True
