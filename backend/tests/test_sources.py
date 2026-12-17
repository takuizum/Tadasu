import asyncio
import json
from pathlib import Path

import httpx
import pymupdf
import pytest

from app.db.sqlite_store import PaperMeta, SqliteStore
from app.services.claim_extractor import extract_citation_keys
from app.services.sources import SourceError, fetch_url, pdf_to_source

PDF = {"Content-Type": "application/pdf"}

ARTICLE = """<html><head><title>沸点の解説 | 理科ノート</title></head><body>
<nav>ホーム | 一覧 | お問い合わせ</nav>
<article><h1>水の沸点</h1>
<p>水は1気圧のもとで摂氏100度で沸騰する。標高が高い場所では気圧が低いため、沸点は下がる。</p>
<p>例えば富士山の山頂では、水はおよそ摂氏87度で沸騰することが知られている。</p>
<p>圧力鍋は内部の気圧を高めることで沸点を上げ、調理時間を短縮する。</p>
</article><footer>Copyright 理科ノート</footer></body></html>"""


def pdf_bytes(text: str, title: str | None = None) -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), text, fontsize=11)
    if title:
        doc.set_metadata({"title": title})
    return doc.tobytes()


def mock_client(routes: dict[str, httpx.Response]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(str(request.url), httpx.Response(404))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


ROUTES = {
    "https://ex.jp/boil": httpx.Response(
        200,
        content=ARTICLE.encode("shift_jis"),
        headers={"content-type": "text/html; charset=Shift_JIS"},
    ),
    "https://ex.jp/paper.pdf": httpx.Response(
        200,
        content=pdf_bytes("Water boils at 100 degrees at sea level."),
        headers={"content-type": "application/pdf"},
    ),
}


def test_fetch_html_keeps_main_text_and_decodes_shift_jis():
    seen_ua: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_ua.append(request.headers.get("user-agent", ""))
        return ROUTES.get(str(request.url), httpx.Response(404))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    src = asyncio.run(fetch_url("https://ex.jp/boil", client))
    text = " ".join(t for _, t in src.pages)
    assert "富士山の山頂" in text and "お問い合わせ" not in text
    assert src.title == "水の沸点" and src.url == "https://ex.jp/boil"
    assert all(page == 0 for page, _ in src.pages)
    # Wikimedia 403s User-Agents without a project/contact URL
    assert "https://" in seen_ua[0] and "compatible;" not in seen_ua[0]


def test_fetch_pdf_url():
    src = asyncio.run(fetch_url("https://ex.jp/paper.pdf", mock_client(ROUTES)))
    assert src.title == "paper" and src.pages[0][0] == 1 and "100 degrees" in src.pages[0][1]


def test_fetch_rejects_bad_scheme_and_http_errors():
    with pytest.raises(SourceError):
        asyncio.run(fetch_url("file:///etc/passwd", mock_client(ROUTES)))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(fetch_url("https://ex.jp/missing", mock_client(ROUTES)))


def test_pdf_title_prefers_real_metadata_over_junk():
    assert pdf_to_source(pdf_bytes("hello world text", "A Real Title"), "f").title == "A Real Title"
    junk = pdf_bytes("hello world text", "Microsoft Word - draft3.docx")
    assert pdf_to_source(junk, "fallback").title == "fallback"
    with pytest.raises(SourceError):
        pdf_to_source(b"not a pdf", "x")
    with pytest.raises(SourceError):  # no text layer
        pdf_to_source(_blank_pdf(), "x")


def _blank_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    return doc.tobytes()


# ---- API ------------------------------------------------------------------------------------


def check(client, text: str) -> list[dict]:
    job = client.post("/api/check", json={"segments": [{"hash": "h", "text": text}]}).json()
    results = []
    with client.stream("GET", f"/api/check/{job['job_id']}/stream") as r:
        for line in r.iter_lines():
            if line.startswith("data: ") and '"claim"' in line:
                results.append(json.loads(line[6:]))
    return results


def test_add_url_then_it_becomes_evidence_with_link(client):
    client.app.state.http = mock_client(ROUTES)
    r = client.post("/api/sources/url", json={"url": "https://ex.jp/boil"})
    assert r.status_code == 200, r.text
    src = r.json()
    assert src["kind"] == "web" and src["chunks"] >= 1
    assert [s["id"] for s in client.get("/api/sources").json()] == [src["id"]]

    [result] = check(client, "富士山の山頂では水はおよそ87度で沸騰する。")
    ev = result["evidence"][0]
    assert ev["url"] == "https://ex.jp/boil" and "(p." not in ev["title"]


def test_add_url_errors_are_reported(client):
    client.app.state.http = mock_client(ROUTES)
    assert client.post("/api/sources/url", json={"url": "ftp://x"}).status_code == 422
    r = client.post("/api/sources/url", json={"url": "https://ex.jp/missing"})
    assert r.status_code == 502 and "404" in r.json()["detail"]


def test_upload_pdf_list_and_delete(client):
    data = pdf_bytes("Uploaded evidence about boiling points.")
    r = client.post("/api/sources/pdf?filename=My%20notes.pdf", content=data, headers=PDF)
    assert r.status_code == 200, r.text
    src = r.json()
    assert (src["kind"], src["title"], src["url"]) == ("pdf", "My notes", None)
    stored = list(Path(client.app.state.settings.sources_dir).glob("*.pdf"))
    assert len(stored) == 1

    # same file again → same entry, not a duplicate
    assert (
        client.post("/api/sources/pdf?filename=x.pdf", content=data, headers=PDF).json()["id"]
        == src["id"]
    )

    assert client.delete(f"/api/sources/{src['id']}").status_code == 204
    assert client.get("/api/sources").json() == [] and not stored[0].exists()
    assert client.delete(f"/api/sources/{src['id']}").status_code == 404


def test_upload_rejects_non_pdf(client):
    assert (
        client.post("/api/sources/pdf?filename=a.pdf", content=b"hello", headers=PDF).status_code
        == 422
    )


def test_paperpile_papers_cannot_be_deleted_via_api(client):
    pid = client.app.state.store.upsert_paper(PaperMeta(path="/p.pdf", title="P"), [(1, "abc")])
    assert client.delete(f"/api/sources/{pid}").status_code == 404


# ---- citing added sources -------------------------------------------------------------------


def test_an_added_source_can_be_cited(client):
    client.app.state.http = mock_client(ROUTES)
    web = client.post("/api/sources/url", json={"url": "https://ex.jp/boil"}).json()
    data = pdf_bytes("Mount Fuji is the highest mountain of Japan.")
    pdf = client.post("/api/sources/pdf?filename=Fuji.pdf", content=data, headers=PDF).json()
    assert web["citation_key"].startswith("web-ex-") and pdf["citation_key"].startswith("pdf-fuji-")
    offered = {c["citation_key"] for c in client.get("/api/papers/citations").json()}
    assert {web["citation_key"], pdf["citation_key"]} <= offered

    text = "富士山の山頂では水はおよそ87度で沸騰する"
    for source in (web, pdf):  # only the cited one, also when the other fits better
        key = source["citation_key"]
        [result] = check(client, f"{text} [@{key}]。")
        assert result["claim"]["citation_keys"] == [key]
        assert {e["citation_key"] for e in result["evidence"]} == {key}


def test_the_key_of_an_added_source_can_be_changed(client):
    client.app.state.http = mock_client(ROUTES)
    src = client.post("/api/sources/url", json={"url": "https://ex.jp/boil"}).json()
    store = client.app.state.store
    paper = store.upsert_paper(
        PaperMeta(path="/p.pdf", title="P", citation_key="Smith2020"), [(1, "abc")]
    )

    def rename(key, source_id=src["id"]):
        return client.put(f"/api/sources/{source_id}/key", json={"citation_key": key})

    assert rename(" @MHLW2024 ").json()["citation_key"] == "MHLW2024"
    assert rename("MHLW2024").status_code == 200
    assert rename("Smith2020").status_code == 409  # a Paperpile paper
    assert [rename(k).status_code for k in ("", "a b", "a]", "厚労省2024", "a" * 81)] == [422] * 5
    assert rename("X1", paper).status_code == 404
    # Adding the page again updates the text, not the key
    again = client.post("/api/sources/url", json={"url": "https://ex.jp/boil"}).json()
    assert (again["id"], again["citation_key"]) == (src["id"], "MHLW2024")


def test_sources_from_before_keys_get_one(tmp_path):
    store = SqliteStore(tmp_path / "a.sqlite3")
    for path in ("https://www.mhlw.go.jp/a", "https://www.mhlw.go.jp/b"):
        store.upsert_paper(PaperMeta(path=path, title="資料", kind="web"), [(0, "本文")])
    store.upsert_paper(PaperMeta(path="/s/1.pdf", title="年次報告", kind="pdf"), [(1, "本文")])
    store.upsert_paper(PaperMeta(path="/p.pdf", title="P"), [(1, "本文")])
    store.conn.execute("UPDATE papers SET citation_key = NULL")
    store.conn.commit()
    store.close()

    store = SqliteStore(tmp_path / "a.sqlite3")
    keys = [s.citation_key for s in store.list_sources()]
    assert len(set(keys)) == 3 and all(extract_citation_keys(f"[@{k}]") == [k] for k in keys)
    assert sorted(k.rsplit("-", 1)[0] for k in keys) == ["pdf", "web-mhlw", "web-mhlw"]
    assert store.get_paper("/p.pdf").citation_key is None  # the indexer decides for papers
