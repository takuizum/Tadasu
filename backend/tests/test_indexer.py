import asyncio
from pathlib import Path

import pymupdf

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import Claim
from app.services.bibtex import parse_bibtex
from app.services.indexer import index_directory
from app.services.paper_matcher import PaperLibrary
from app.services.retriever import Retriever


def make_pdf(path: Path, text: str) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), text, fontsize=11)
    doc.save(path)


def setup(tmp_path: Path) -> tuple[SqliteStore, Path]:
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    make_pdf(
        pdfs / "Vaswani et al. 2017 - Attention is all you need.pdf",
        "Self-attention model reaches 28.4 BLEU on translation.",
    )
    make_pdf(
        pdfs / "Other 2020 - Something else entirely.pdf",
        "Self-attention model reaches 41.0 BLEU on translation.",
    )
    return SqliteStore(":memory:", embedding_dim=4), pdfs


def bib(year: int = 2017) -> PaperLibrary:
    return PaperLibrary(
        parse_bibtex(
            f'@article{{Vaswani2017-ab, title="Attention is all you need", '
            f'author="Vaswani, Ashish", year={year}}}'
        )
    )


def test_index_sets_citation_keys_and_reports_unmatched(tmp_path):
    store, pdfs = setup(tmp_path)
    stats = index_directory(store, pdfs, bib())
    assert stats.indexed == 2 and stats.unmatched == ["Other 2020 - Something else entirely.pdf"]
    paper = store.get_paper(str(pdfs / "Vaswani et al. 2017 - Attention is all you need.pdf"))
    assert (paper.citation_key, paper.title, paper.year) == (
        "Vaswani2017-ab",
        "Attention is all you need",
        2017,
    )


def test_bib_change_relinks_without_reparsing(tmp_path):
    store, pdfs = setup(tmp_path)
    index_directory(store, pdfs, bib())
    again = index_directory(store, pdfs, bib())
    assert (again.indexed, again.unchanged, again.relinked) == (0, 2, 0)
    changed = index_directory(store, pdfs, bib(year=2018))
    assert (changed.indexed, changed.relinked) == (0, 1)
    assert (
        store.get_paper(str(pdfs / "Vaswani et al. 2017 - Attention is all you need.pdf")).year
        == 2018
    )


def test_cited_paper_is_ranked_first_by_retriever(tmp_path):
    store, pdfs = setup(tmp_path)
    index_directory(store, pdfs, bib())
    text = "Self-attention reaches 41.0 BLEU on translation [@Vaswani2017-ab]."
    claim = Claim(
        id="c",
        segment_hash="h",
        start=0,
        end=len(text),
        text=text,
        citation_keys=["Vaswani2017-ab"],
    )
    evidence = asyncio.run(Retriever(store, Settings(search_provider="none")).retrieve(claim))
    # The other paper matches the wording better, but the cited one must come first
    assert [e.citation_key for e in evidence] == ["Vaswani2017-ab", None]
