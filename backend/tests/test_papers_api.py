from pathlib import Path

import httpx
import pymupdf


def make_pdf(path: Path, text: str) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), text, fontsize=11)
    doc.save(path)


def test_paperpile_status_sync_and_pdf_view(client, tmp_path):
    # Initially unconfigured
    st0 = client.get("/api/papers/status").json()
    assert st0["configured"] is False and st0["total_papers"] == 0
    assert client.post("/api/papers/sync").status_code == 422

    pdf_dir = tmp_path / "paperpile"
    pdf_dir.mkdir()
    pdf_file = pdf_dir / "Vaswani et al. 2017 - Attention is all you need.pdf"
    make_pdf(pdf_file, "Self-attention reaches 28.4 BLEU on WMT 2014.")

    bib_file = tmp_path / "paperpile.bib"
    bib_file.write_text(
        '@article{Vaswani2017-ab, title="Attention is all you need", '
        'author="Vaswani, Ashish", year=2017, doi="10.5555/3295222"}\n'
        '@article{BibOnly2025, title="Future work", year=2025, '
        'abstract="Abstract without a downloaded PDF."}\n',
        encoding="utf-8",
    )

    client.app.state.settings.paperpile_dir = pdf_dir
    client.app.state.settings.paperpile_bib = bib_file

    r = client.post("/api/papers/sync")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["configured"] is True
    assert st["total_papers"] == 2
    assert st["pdf_papers"] == 1
    assert st["bib_only_papers"] == 1
    assert st["linked_papers"] == 2
    assert st["last_sync"]["indexed"] == 1
    assert st["last_sync"]["bib_indexed"] == 1

    # Inline PDF viewing works for real PDF rows and 404s for bib-only or missing rows
    papers = dict(client.app.state.store.list_papers_by_kind("paperpile"))
    pdf_id = next(pid for pid, m in papers.items() if not m.path.startswith("bib:"))
    bib_id = next(pid for pid, m in papers.items() if m.path.startswith("bib:"))

    pdf_resp = client.get(f"/api/papers/{pdf_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert "inline" in pdf_resp.headers.get("content-disposition", "")
    assert pdf_resp.content.startswith(b"%PDF")

    assert client.get(f"/api/papers/{bib_id}/pdf").status_code == 404
    assert client.get("/api/papers/99999/pdf").status_code == 404

    # Citation autocomplete endpoint returns linked entries ordered by year DESC
    cites = client.get("/api/papers/citations").json()
    assert [c["citation_key"] for c in cites] == ["BibOnly2025", "Vaswani2017-ab"]
    assert cites[1]["authors"] == "Vaswani, Ashish" and cites[1]["year"] == 2017


def test_paperpile_sync_via_remote_bib_url_masks_secret_token(client):
    secret_url = "https://paperpile.com/eb/superSecretToken123"
    bib_body = (
        '@article{Remote2024, title="Synced from URL", year=2024, '
        'abstract="Synced directly from Paperpile auto-update URL."}'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == secret_url:
            return httpx.Response(200, text=bib_body)
        return httpx.Response(404)

    client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.app.state.settings.paperpile_bib_url = secret_url

    r = client.post("/api/papers/sync")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["bib_only_papers"] == 1
    assert st["bib_source"] == "URL (paperpile.com)"
    assert "superSecretToken123" not in r.text
