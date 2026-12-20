import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.routes_papers import _is_relevant_fs_change, watch_paperpile
from app.schemas import Claim
from app.services.bibtex import parse_bibtex
from app.services.embeddings import VectorIndex
from app.services.indexer import index_directory
from app.services.paper_matcher import PaperLibrary
from app.services.retriever import Retriever


class FakeMultilingualEmbedder:
    """Deterministic 4-dim semantic embedder mapping JP/EN concepts into the same axes."""

    model = "fake"

    def _vec(self, text: str) -> list[float]:
        t = text.lower()
        return [
            1.0 if ("attention" in t or "自己注意" in t) else 0.0,
            1.0 if ("quantum" in t or "量子" in t) else 0.0,
            1.0 if ("ablation" in t or "アブレーション" in t) else 0.0,
            0.1,
        ]

    async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        return [self._vec(t) for t in texts]


def make_multipage_pdf(path: Path, page_texts: list[str]) -> None:
    doc = pymupdf.open()
    for text in page_texts:
        doc.new_page().insert_text((50, 72), text, fontsize=11)
    doc.save(path)


def test_citation_scoped_vec_search_finds_paper_outside_global_top_k():
    store = SqliteStore(":memory:")
    store.configure_vec("m", 2)
    store.upsert_paper(PaperMeta(path="/a.pdf", title="A", citation_key="a"), [(1, "x")] * 300)
    store.upsert_paper(PaperMeta(path="/b.pdf", title="B", citation_key="b"), [(1, "beta")])
    ids = [i for i, _ in store.chunks_missing_embedding(1000)]
    store.set_embeddings([(i, [1.0, 0.0]) for i in ids[:-1]] + [(ids[-1], [0.6, 0.8])])
    [hit] = store.search_vec([1.0, 0.0], limit=1, citation_key="b")
    assert hit.citation_key == "b" and abs(hit.score - 0.6) < 1e-5


def test_backfill_and_cross_lingual_rrf_hybrid_retrieval(tmp_path):
    store = SqliteStore(":memory:")
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    make_multipage_pdf(
        pdfs / "Vaswani 2017 - Attention paper.pdf",
        [
            "Page one covers general background on neural networks.",
            "Page two describes training hardware.",
            "Page three reports ablation results on attention heads.",
        ],
    )
    make_multipage_pdf(
        pdfs / "Shor 1997 - Quantum paper.pdf",
        ["Quantum factoring algorithms achieve exponential speedup."],
    )
    library = PaperLibrary(
        parse_bibtex(
            '@article{Vaswani2017, title="Attention paper", year=2017}'
            '@article{Shor1997, title="Quantum paper", year=1997}'
        )
    )

    assert index_directory(store, pdfs, library).indexed == 2
    vectors = VectorIndex(store, FakeMultilingualEmbedder())
    assert asyncio.run(vectors.backfill()) == 4
    retriever = Retriever(store, Settings(search_provider="none"), vectors)

    # 1) Uncited Japanese claim finds the English Quantum paper via sqlite-vec!
    uncited_jp = "量子アルゴリズムは指数的な高速化を達成する。"
    ev_uncited = asyncio.run(
        retriever.retrieve(
            Claim(id="u", segment_hash="h", start=0, end=len(uncited_jp), text=uncited_jp)
        )
    )
    assert ev_uncited and ev_uncited[0].citation_key == "Shor1997"

    # 2) Cited Japanese claim pinpoints Page 3 (ablation) of Vaswani2017 via scoped vec search!
    cited_jp = "アブレーション実験の結果が報告されている [@Vaswani2017]。"
    ev_cited = asyncio.run(
        retriever.retrieve(
            Claim(
                id="c",
                segment_hash="h",
                start=0,
                end=len(cited_jp),
                text=cited_jp,
                citation_keys=["Vaswani2017"],
            )
        )
    )
    assert ev_cited[0].citation_key == "Vaswani2017"
    assert "(p.3)" in ev_cited[0].title
    assert ev_cited[0].pdf_url.endswith("/pdf#page=3")


def test_auto_sync_watcher_runs_initial_pass_and_stops_cleanly(tmp_path):
    pdfs = tmp_path / "pp"
    pdfs.mkdir()
    make_multipage_pdf(pdfs / "Test 2024 - Sample.pdf", ["Sample PDF content for auto sync."])
    bib = tmp_path / "lib.bib"
    bib.write_text('@article{Sample2024, title="Sample", year=2024}', encoding="utf-8")

    assert _is_relevant_fs_change(str(pdfs / "a.pdf"), bib) is True
    assert _is_relevant_fs_change(str(bib), bib) is True
    assert _is_relevant_fs_change(str(pdfs / ".DS_Store"), bib) is False

    store = SqliteStore(":memory:")
    settings = Settings(paperpile_dir=pdfs, paperpile_bib=bib, paperpile_auto_sync=True)

    async def run_once():
        state = SimpleNamespace(
            settings=settings,
            store=store,
            vectors=None,
            background=set(),
            http=httpx.AsyncClient(),
            paperpile_sync_lock=asyncio.Lock(),
            paperpile_last_synced_at=None,
            paperpile_last_sync=None,
        )
        stop = asyncio.Event()
        stop.set()  # stop immediately after initial startup sync
        await watch_paperpile(state, stop)
        await state.http.aclose()
        return state

    state = asyncio.run(run_once())
    assert state.paperpile_last_sync is not None
    assert state.paperpile_last_sync.indexed == 1
    assert store.paperpile_counts().linked_papers == 1


def test_uncited_local_search_diversifies_across_papers():
    store = SqliteStore(":memory:")
    # Paper A has 5 matching chunks; Paper B has 1 matching chunk
    store.upsert_paper(
        PaperMeta(path="/a.pdf", title="Long Paper A", citation_key="a2020"),
        [(p, f"Transformer self-attention mechanism detail number {p}.") for p in range(1, 6)],
    )
    store.upsert_paper(
        PaperMeta(path="/b.pdf", title="Paper B", citation_key="b2021"),
        [(1, "Transformer self-attention comparison on benchmarks.")],
    )
    retriever = Retriever(store, Settings(search_provider="none", evidence_per_source=4))
    text = "Transformer self-attention mechanism."
    evidence = asyncio.run(
        retriever.retrieve(Claim(id="d", segment_hash="h", start=0, end=len(text), text=text))
    )
    keys = [e.citation_key for e in evidence]
    # Paper B must not be crowded out by Paper A's 5 chunks
    assert "b2021" in keys
    assert len(evidence) == 4


def test_cited_fts_only_single_hit_still_includes_abstract_fallback():
    store = SqliteStore(":memory:")
    store.upsert_paper(
        PaperMeta(
            path="/en.pdf",
            title="English Paper",
            citation_key="en2020",
            abstract="Artificial light at night increases migratory bird collisions.",
        ),
        [
            (1, "Introduction to urban ecology."),
            (9, "References: Smith 2020, Jones 2019."),
        ],
    )
    # Vector search is off; "2020" only hits the References page via FTS
    retriever = Retriever(store, Settings(search_provider="none"))
    text = "2020年の研究では夜間の照明が衝突を増やす [@en2020]。"
    evidence = asyncio.run(
        retriever.retrieve(
            Claim(
                id="f",
                segment_hash="h",
                start=0,
                end=len(text),
                text=text,
                citation_keys=["en2020"],
            )
        )
    )
    assert any("Artificial light at night" in e.snippet for e in evidence)


def test_semantic_scholar_uses_tldr_and_skips_empty_snippets():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "tldr" in str(request.url)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"title": "Empty Paper", "year": 2024, "abstract": None, "tldr": None},
                    {
                        "title": "TLDR Paper",
                        "year": 2023,
                        "abstract": None,
                        "tldr": {"text": "Concise summary from TLDR."},
                        "url": "https://example.com/tldr",
                    },
                    {
                        "title": "Abstract Paper",
                        "year": 2022,
                        "abstract": "Full abstract text.",
                        "url": "https://example.com/abs",
                    },
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    retriever = Retriever(
        SqliteStore(":memory:"),
        Settings(search_provider="semantic_scholar", evidence_per_source=2),
        http=client,
    )
    evidence = asyncio.run(retriever.search_web("attention"))
    asyncio.run(client.aclose())
    assert [(e.title, e.snippet) for e in evidence] == [
        ("TLDR Paper (2023)", "Concise summary from TLDR."),
        ("Abstract Paper (2022)", "Full abstract text."),
    ]
