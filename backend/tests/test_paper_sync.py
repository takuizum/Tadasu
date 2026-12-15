"""A sync must never wipe papers or citation keys because their source was unreachable."""

import httpx
import pymupdf
import pytest

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.services.bibtex import parse_bibtex
from app.services.indexer import index_directory
from app.services.paper_matcher import PaperLibrary

BIB = (
    '@article{A2020, title="Alpha paper", year=2020, abstract="Alpha abstract."}'
    '@article{B2021, title="Beta paper", year=2021, abstract="Beta abstract."}'
    '@article{C2022, title="Gamma paper", year=2022, abstract="Gamma abstract."}'
)


def make_pdf(path, text):
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), text, fontsize=11)
    doc.save(path)


@pytest.fixture
def papers(tmp_path):
    """Two PDFs (one in a subfolder) and one entry known only by its abstract."""
    root = tmp_path / "papers"
    (root / "sub").mkdir(parents=True)
    make_pdf(root / "A 2020 - Alpha paper.pdf", "alpha body")
    make_pdf(root / "sub" / "B 2021 - Beta paper.pdf", "beta body")
    return root


def library():
    return PaperLibrary(parse_bibtex(BIB))


def indexed(store):
    return {(m.citation_key, m.path.startswith("bib:")) for _, m in store.list_papers_by_kind()}


ALL = {("A2020", False), ("B2021", False), ("C2022", True)}


def test_unreachable_sources_keep_everything(papers, tmp_path):
    store = SqliteStore(":memory:")
    index_directory(store, papers, library())
    assert indexed(store) == ALL
    (tmp_path / "empty").mkdir()
    for pdf_dir, lib in [
        (tmp_path / "not-mounted", library()),
        (tmp_path / "empty", library()),
        (papers / "sub", library()),  # only a subfolder given on the command line
        (None, library()),
        (papers, PaperLibrary([])),
        (papers, None),
    ]:
        stats = index_directory(store, pdf_dir, lib)
        assert (stats.removed, stats.relinked, stats.bib_indexed) == (0, 0, 0)
        assert indexed(store) == ALL


def test_folder_that_became_empty_keeps_its_papers(papers):
    store = SqliteStore(":memory:")
    index_directory(store, papers, library())
    for pdf in papers.rglob("*.pdf"):
        pdf.unlink()
    assert index_directory(store, papers, library()).removed == 0
    assert indexed(store) == ALL


def test_deleted_pdf_is_removed_and_falls_back_to_its_abstract(papers):
    store = SqliteStore(":memory:")
    index_directory(store, papers, library())
    (papers / "A 2020 - Alpha paper.pdf").unlink()
    assert index_directory(store, papers, library()).removed == 1
    assert indexed(store) == {("A2020", True), ("B2021", False), ("C2022", True)}


def test_login_page_instead_of_bibtex_is_an_error_and_changes_nothing(client, papers):
    body = {"text": BIB}
    client.app.state.http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body["text"]))
    )
    client.app.state.settings.paperpile_dir = papers
    client.app.state.settings.paperpile_bib_url = "https://example.com/lib.bib"
    assert client.post("/api/papers/sync").status_code == 200
    body["text"] = "<html>Please sign in</html>"
    r = client.post("/api/papers/sync")
    assert r.status_code == 502 and "読み取れません" in r.json()["detail"]
    assert indexed(client.app.state.store) == ALL


def test_blank_paperpile_settings_mean_unset(monkeypatch):
    monkeypatch.setenv("PAPERPILE_DIR", "")
    monkeypatch.setenv("PAPERPILE_BIB", "")
    settings = Settings()
    assert settings.paperpile_dir is None and settings.paperpile_bib is None
