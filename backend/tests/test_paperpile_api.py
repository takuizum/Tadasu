"""Sync from the Paperpile API, against a fake server."""

import asyncio
import time

import httpx
import pymupdf
import pytest

from app.db.sqlite_store import PaperMeta, SqliteStore
from app.services import paperpile_api
from app.services.paperpile_api import (
    PaperpileClient,
    PaperpileError,
    extract_pdf_text,
    load_selected,
    parse_reference,
    refresh_library,
    view_url,
)
from app.services.retriever import _pdf_url

KEY = "pp-SECRET"


def pdf(text: str, note: str | None = None) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), text)
    if note:
        page.add_freetext_annot((50, 100, 300, 150), note)
        page.add_freetext_annot((50, 200, 300, 250), note)
    return doc.tobytes()


def reference(key: str, *, has_pdf: bool = True, **extra) -> dict:
    files = [
        {"id": f"sup-{key}", "primary": False, "content_type": "application/pdf"},
        {
            "id": f"file-{key}",
            "primary": True,
            "content_type": "application/pdf",
            "size": 1000,
            "created_at": 100.5,
        },
    ]
    return {
        "id": f"id-{key}",
        "citekey": key,
        "title": f"Title of {key}",
        "abstract": f"Abstract of {key}.",
        "published": "2014-04",
        "files": files if has_pdf else [],
        **extra,
    }


class FakePaperpile:
    def __init__(self, *refs: dict) -> None:
        self.refs = list(refs)
        self.total: int | None = None
        self.pdfs: dict[str, bytes | int] = {}
        self.downloads: list[str] = []
        self.requests = 0
        self.folders = [
            {"id": "f1", "name": "IRT", "parent": "f0"},
            {"id": "f0", "name": "Statistics", "parent": None},
        ]
        self.before: list[httpx.Response] = []  # answers to give first

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "api.paperpile.com"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        self.requests += 1
        if self.before:
            return self.before.pop(0)
        path = request.url.path.removeprefix("/v1")
        if path == "/folders":
            return httpx.Response(200, json={"data": self.folders, "cursor": None})
        if path == "/references":
            start = int(request.url.params.get("cursor") or 0)
            end = start + 2
            return httpx.Response(
                200,
                json={
                    "data": self.refs[start:end],
                    "total": len(self.refs) if self.total is None else self.total,
                    "cursor": str(end) if end < len(self.refs) else None,
                },
            )
        file_id = path.split("/")[2]
        self.downloads.append(file_id)
        content = self.pdfs.get(file_id, pdf(f"body of {file_id}"))
        if isinstance(content, int):
            return httpx.Response(content, json={"error": {"code": "x"}})
        return httpx.Response(200, content=content)

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[float]:
    waited: list[float] = []
    real = asyncio.sleep

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        await real(0)

    monkeypatch.setattr(paperpile_api.asyncio, "sleep", sleep)
    return waited


def sync(store: SqliteStore, server: FakePaperpile, select: bool = True):
    """Refresh the list, select everything, read the PDFs."""
    progress: list[tuple[int, int]] = []

    async def on_progress(done: int, total: int) -> None:
        progress.append((done, total))

    async def ignore(done: int, total: int) -> None:
        pass

    async def run():
        client = PaperpileClient(KEY, server.http())
        removed = await refresh_library(store, client, ignore)
        if select:
            store.select_in_library([r["id"] for r in store.list_library()], [])
        stats = await load_selected(store, client, on_progress)
        stats.removed += removed
        return stats

    return asyncio.run(run()), progress


def paths(store: SqliteStore) -> set[str]:
    return {m.path for _, m in store.list_papers_by_kind()}


def test_listing_reads_no_pdf_and_adds_no_evidence():
    server = FakePaperpile(reference("A", folders=["f1"]), reference("B", has_pdf=False))
    store = SqliteStore(":memory:")
    sync(store, server, select=False)
    assert server.requests == 2  # one page of references, the folders
    assert (paths(store), store.library_counts()) == (set(), (2, 0))
    assert store.get_meta(paperpile_api.FOLDERS) == '{"f1": "Statistics / IRT", "f0": "Statistics"}'


def test_only_selected_papers_are_read_and_deselecting_removes_them():
    server = FakePaperpile(reference("A"), reference("B"), reference("C", has_pdf=False))
    store = SqliteStore(":memory:")
    sync(store, server, select=False)
    assert store.select_in_library(["id-A", "id-C"], []) == []

    async def load():
        async def ignore(done: int, total: int) -> None:
            pass

        return await load_selected(store, PaperpileClient(KEY, server.http()), ignore)

    asyncio.run(load())
    assert server.downloads == ["file-A"]
    assert paths(store) == {"paperpile:file-A", "bib:C"}
    assert {r["citation_key"]: r["content"] for r in store.list_library()} == {
        "A": "pdf",
        "B": None,
        "C": "abstract",
    }
    # A new list keeps the selection
    sync(store, server, select=False)
    assert store.library_counts() == (3, 2)
    before = server.requests
    asyncio.run(load())
    assert server.requests == before  # nothing missing, nothing asked

    for key in store.select_in_library([], ["id-A", "id-C"]):
        store.delete_paperpile(key)
    assert paths(store) == set()


def test_folders_that_contain_each_other_do_not_loop():
    server = FakePaperpile(reference("A"))
    server.folders = [
        {"id": "x", "name": "X", "parent": "y"},
        {"id": "y", "name": "Y", "parent": "x"},
    ]
    sync(SqliteStore(":memory:"), server)


def test_library_is_indexed_and_unchanged_pdfs_are_not_read_again():
    server = FakePaperpile(reference("A"), reference("B", has_pdf=False), reference("C"))
    store = SqliteStore(":memory:")
    stats, progress = sync(store, server)
    assert paths(store) == {"paperpile:file-A", "bib:B", "paperpile:file-C"}
    assert (stats.indexed, stats.failed, stats.removed) == (2, 0, 0)
    assert (progress[0], progress[-1]) == ((0, 2), (2, 2))
    hit = store.search_fts("body of file-A", 1)[0]
    assert (hit.citation_key, hit.page) == ("A", 1)
    assert _pdf_url(hit) == "https://app.paperpile.com/view/?id=file-A&page=1"

    server.downloads.clear()
    server.refs[0]["title"] = "New title"
    stats, _ = sync(store, server)
    assert server.downloads == []
    assert (stats.relinked, stats.unchanged, stats.indexed) == (1, 1, 0)
    assert store.get_paper("paperpile:file-A").title == "New title"


def test_own_annotations_are_not_evidence():
    assert extract_pdf_text(pdf("body text", note="my private note")) == [(1, "body text")]


def test_deleted_at_paperpile_is_removed_unless_the_list_is_short():
    server = FakePaperpile(reference("A"), reference("B", has_pdf=False), reference("C"))
    store = SqliteStore(":memory:")
    sync(store, server)
    server.refs = server.refs[:1]
    server.total = 3
    assert sync(store, server)[0].removed == 0
    assert len(paths(store)) == 3
    server.total = None
    assert sync(store, server)[0].removed == 2
    assert paths(store) == {"paperpile:file-A"}


def test_empty_library_changes_nothing():
    server = FakePaperpile(reference("A"))
    store = SqliteStore(":memory:")
    sync(store, server)
    server.refs = []
    with pytest.raises(PaperpileError):
        sync(store, server)
    assert paths(store) == {"paperpile:file-A"}


def test_folder_copies_are_replaced_only_once_their_text_is_here():
    store = SqliteStore(":memory:")
    for key in ("A", "B", None):
        store.upsert_paper(
            PaperMeta(path=f"/papers/{key}.pdf", title=str(key), citation_key=key), [(1, "old")]
        )
    server = FakePaperpile(reference("A"), reference("B"))
    server.pdfs["file-B"] = b"not a pdf"
    stats, _ = sync(store, server)
    assert stats.failed == 1
    assert paths(store) == {"paperpile:file-A", "/papers/B.pdf", "/papers/None.pdf"}
    del server.pdfs["file-B"]
    sync(store, server)
    assert paths(store) == {"paperpile:file-A", "paperpile:file-B", "/papers/None.pdf"}


def test_one_bad_file_does_not_stop_the_rest_and_its_abstract_is_used():
    server = FakePaperpile(reference("A"), reference("B"), reference("C"))
    server.pdfs |= {"file-A": 404, "file-B": 500}
    store = SqliteStore(":memory:")
    stats, _ = sync(store, server)
    assert (stats.indexed, stats.failed) == (1, 2)
    assert paths(store) == {"bib:A", "bib:B", "paperpile:file-C"}


def test_gives_up_when_everything_fails_and_continues_next_time():
    server = FakePaperpile(*[reference(f"K{i:02}") for i in range(20)])
    server.pdfs = {f"file-K{i:02}": 503 for i in range(5, 20)}
    store = SqliteStore(":memory:")
    with pytest.raises(PaperpileError):
        sync(store, server)
    assert len([p for p in paths(store) if p.startswith("paperpile:")]) == 5
    server.pdfs, server.downloads = {}, []
    sync(store, server)
    assert len(server.downloads) == 15


def test_rate_limit_is_waited_for(waits):
    server = FakePaperpile(reference("A"))
    server.before = [httpx.Response(429, headers={"Retry-After": "42"})]
    sync(SqliteStore(":memory:"), server)
    assert waits == [43.0]


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (401, "unauthorized", "APIキーが無効"),
        (403, "access_not_enabled", "限定ベータ"),
        (403, "forbidden", "権限"),
        (409, "not_ready", "準備"),
        (418, "odd", "HTTP 418"),
    ],
)
def test_errors_are_explained_without_retrying(waits, status, code, expected):
    server = FakePaperpile()
    server.before = [httpx.Response(status, json={"error": {"code": code}})]
    with pytest.raises(PaperpileError, match=expected) as e:
        asyncio.run(PaperpileClient(KEY, server.http()).count())
    assert KEY not in str(e.value)
    assert waits == []


def test_key_is_not_sent_to_another_host():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.host, "Authorization" in request.headers))
        if request.url.host == "api.paperpile.com":
            return httpx.Response(302, headers={"Location": "https://files.example/x"})
        return httpx.Response(200, content=b"x")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert asyncio.run(PaperpileClient(KEY, http).pdf("f")) == b"x"
    assert sent == [("api.paperpile.com", True), ("files.example", False)]


def test_reference_fields():
    ref = parse_reference(
        reference(
            "A",
            title="On <i>E. coli</i>\n growth for p < 0.05",
            author=[
                {"kind": "person", "family": "Templin", "given": "Jonathan"},
                {"kind": "collective", "name": "WHO"},
            ],
            url="http://dx.doi.org/10.1/x\nhttps://example.com",
        )
    )
    assert ref is not None
    assert ref.title == "On E. coli growth for p < 0.05"
    assert (ref.authors, ref.year) == ("Templin, Jonathan and WHO", 2014)
    assert (ref.url, ref.file_id) == ("http://dx.doi.org/10.1/x", "file-A")
    assert parse_reference({"id": "x", "title": "no key"}) is None
    # The id becomes part of a link and a request path
    bad = reference("A", files=[{"id": "../x", "primary": True, "content_type": "application/pdf"}])
    assert parse_reference(bad).file_id is None
    assert view_url("/papers/a.pdf", 1) is None


# ---- through the app -------------------------------------------------------------------


def wait_until_done(client) -> dict:
    for _ in range(200):
        status = client.get("/api/papers/status").json()
        if status["progress"] is None:
            return status
        time.sleep(0.01)
    raise AssertionError("sync did not finish")


def test_list_then_select_through_the_api(client):
    server = FakePaperpile(reference("A", folders=["f1"]), reference("B", has_pdf=False))
    client.app.state.http = server.http()
    client.app.state.settings.paperpile_api_key = KEY
    started = client.post("/api/papers/sync").json()
    assert (started["uses_api"], started["progress"]["listing"]) == (True, True)
    status = wait_until_done(client)
    assert (status["library_total"], status["library_selected"]) == (2, 0)
    assert (status["total_papers"], status["sync_error"]) == (0, None)
    library = client.get("/api/papers/library").json()
    item = next(i for i in library["items"] if i["id"] == "id-A")
    assert (item["has_pdf"], item["selected"], item["content"]) == (True, False, None)
    assert library["folders"][item["folders"][0]] == "Statistics / IRT"
    assert item["view_url"] == "https://app.paperpile.com/view/?id=file-A"
    assert next(i for i in library["items"] if i["id"] == "id-B")["view_url"] is None
    # Can be cited before it is read
    assert {c["citation_key"] for c in client.get("/api/papers/citations").json()} == {"A", "B"}

    before = server.requests
    r = client.put("/api/papers/library/selection", json={"add": ["id-A", "unknown"]})
    assert r.status_code == 200
    status = wait_until_done(client)
    assert server.requests == before + 1  # the PDF only
    assert (status["pdf_papers"], status["library_selected"]) == (1, 1)
    client.put("/api/papers/library/selection", json={"remove": ["id-A"]})
    assert wait_until_done(client)["total_papers"] == 0

    server.before = [httpx.Response(401)]
    client.post("/api/papers/sync")
    status = wait_until_done(client)
    assert "APIキーが無効" in status["sync_error"]
    assert status["library_total"] == 2
    assert KEY not in client.get("/api/papers/status").text


def test_selection_needs_a_key(client):
    r = client.put("/api/papers/library/selection", json={"add": ["x"]})
    assert r.status_code == 422


def test_saving_settings_does_not_lose_a_running_load(client, monkeypatch):
    for name in ("PAPERPILE_API_KEY", "MAX_CONCURRENT_CLAIMS"):
        monkeypatch.delenv(name, raising=False)
    release = False

    async def handler(request: httpx.Request) -> httpx.Response:
        while not release and "/content" in request.url.path:
            await asyncio.sleep(0.005)
        return server(request)

    server = FakePaperpile(reference("A"), reference("B"))
    client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert client.put("/api/settings", json={"paperpile_api_key": KEY}).status_code == 200
    client.post("/api/papers/sync")
    wait_until_done(client)
    selection = "/api/papers/library/selection"
    assert client.put(selection, json={"add": ["id-A"]}).json()["progress"] is not None
    # Selected while another one is being read: picked up by the same run
    client.put(selection, json={"add": ["id-B"]})
    assert client.put("/api/settings", json={"max_concurrent_claims": 3}).status_code == 200
    client.put(selection, json={"add": ["id-B"]})
    release = True
    assert wait_until_done(client)["pdf_papers"] == 2


def test_connection_test(client, monkeypatch):
    monkeypatch.delenv("PAPERPILE_API_KEY")
    client.app.state.http = FakePaperpile(reference("A"), reference("B")).http()

    def check(changes: dict) -> dict:
        body = {"target": "paperpile", "changes": changes}
        return client.post("/api/settings/test", json=body).json()

    assert check({})["ok"] is False
    result = check({"paperpile_api_key": KEY})
    assert result == {"ok": True, "message": "接続できました（文献 2 件）。"}
    # Nothing was saved
    assert client.get("/api/settings").json()["secrets_set"]["paperpile_api_key"] is False
