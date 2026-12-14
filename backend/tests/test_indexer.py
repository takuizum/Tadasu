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
    assert evidence[0].pdf_url.endswith("/pdf#page=1")


def test_japanese_claim_citing_english_paper_uses_fallback_chunks(tmp_path):
    store, pdfs = setup(tmp_path)
    library = PaperLibrary(
        parse_bibtex(
            '@article{Vaswani2017-ab, title="Attention is all you need", '
            'author="Vaswani, Ashish", year=2017, doi="10.5555/3295222.3295349", '
            'abstract="The dominant sequence transduction models are based on attention."}'
        )
    )
    index_directory(store, pdfs, library)
    # Purely Japanese claim: zero trigram overlap with the English PDF
    text = "自己注意機構のみに基づく変換モデルが提案された [@Vaswani2017-ab]。"
    claim = Claim(
        id="c",
        segment_hash="h",
        start=0,
        end=len(text),
        text=text,
        citation_keys=["Vaswani2017-ab"],
    )
    evidence = asyncio.run(Retriever(store, Settings(search_provider="none")).retrieve(claim))
    assert len(evidence) >= 2
    assert evidence[0].citation_key == "Vaswani2017-ab"
    assert "dominant sequence transduction" in evidence[0].snippet
    assert evidence[0].url == "https://doi.org/10.5555/3295222.3295349"
    assert evidence[0].pdf_url.endswith("/pdf#page=1")


def test_bib_only_abstract_indexing_and_orphan_cleanup(tmp_path):
    from app.db.sqlite_store import PaperMeta

    store, pdfs = setup(tmp_path)
    # User-added source must never be touched by Paperpile orphan cleanup
    store.upsert_paper(
        PaperMeta(
            path="https://example.com/a", title="User Web", kind="web", url="https://example.com/a"
        ),
        [(0, "User added web evidence.")],
    )
    library = PaperLibrary(
        parse_bibtex(
            '@article{Vaswani2017-ab, title="Attention is all you need", year=2017}'
            '@article{NoPdf2024, title="Paper without local PDF", year=2024, '
            'doi="10.1000/nopdf", abstract="Quantum error correction threshold improves."}'
        )
    )
    s1 = index_directory(store, pdfs, library)
    assert s1.indexed == 2 and s1.bib_indexed == 1 and s1.removed == 0
    hits = store.search_fts("Quantum error correction")
    assert len(hits) == 1 and hits[0].citation_key == "NoPdf2024" and hits[0].page == 0

    # Now the PDF arrives on disk and one old PDF is deleted
    (pdfs / "Other 2020 - Something else entirely.pdf").unlink()
    make_pdf(
        pdfs / "Author 2024 - Paper without local PDF.pdf",
        "Full PDF text for quantum error correction.",
    )
    s2 = index_directory(store, pdfs, library)
    # 1 new PDF indexed; old deleted PDF + old bib:NoPdf2024 row both cleaned up (removed == 2)
    assert s2.indexed == 1 and s2.removed == 2
    assert store.get_paper("bib:NoPdf2024") is None
    assert len(store.list_sources()) == 1  # user web source untouched
