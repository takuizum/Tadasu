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
    return SqliteStore(":memory:"), pdfs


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


def test_only_the_cited_paper_is_evidence(tmp_path):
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
    # The other paper matches the wording better, but the claim is about the cited one
    assert [e.citation_key for e in evidence] == ["Vaswani2017-ab"]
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


def test_chunk_text_joins_hyphenation_and_snaps_to_sentences():
    from app.services.indexer import chunk_text

    # Line-break hyphenation joined cleanly; uppercase/numeric hyphen preserved without space
    joined = chunk_text("Self-attention trans-\nformer models on COVID-\n19 data.")
    assert joined == ["Self-attention transformer models on COVID-19 data."]

    # Sentence-boundary snapping avoids slicing mid-sentence
    s1 = "First sentence ends cleanly here. " * 3  # 102 chars
    s2 = "Second sentence also ends cleanly. " * 3  # 105 chars
    chunks = chunk_text(s1 + s2, size=120, overlap=30)
    assert len(chunks) >= 2
    assert chunks[0].endswith(".")
    assert not chunks[1].startswith(" ")


def test_chunk_pages_bridges_page_breaks_and_tracks_page_number():
    from app.services.indexer import chunk_pages

    p1 = ("Alpha sentence on page one. " * 10).strip() + " The model achieved trans-"
    p2 = "former accuracy of 94.2%. " + ("Beta sentence on page two. " * 10).strip()
    chunks = chunk_pages([(1, p1), (2, p2)], size=200, overlap=50)
    # Cross-page hyphenation and sentence spanning p1 -> p2 are preserved intact in a chunk
    assert any("transformer accuracy of 94.2%." in text for _, text in chunks)
    # Primary page numbers reflect where each chunk lives
    assert chunks[0][0] == 1
    assert chunks[-1][0] == 2


def test_index_falls_back_to_pdf_doi_when_filename_unmatched(tmp_path):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    make_pdf(pdfs / "scan_001.pdf", "An obscure filename paper. https://doi.org/10.1000/abc999.")
    library = PaperLibrary(
        parse_bibtex('@article{DoiPaper2025, title="Real Title", year=2025, doi="10.1000/abc999"}')
    )
    store = SqliteStore(":memory:")
    stats = index_directory(store, pdfs, library)
    assert stats.indexed == 1 and stats.unmatched == []
    paper = store.get_paper(str(pdfs / "scan_001.pdf"))
    assert paper and paper.citation_key == "DoiPaper2025" and paper.title == "Real Title"
