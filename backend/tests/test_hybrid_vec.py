import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.routes_papers import _is_relevant_fs_change, watch_paperpile
from app.schemas import Claim
from app.services.bibtex import parse_bibtex
from app.services.embedder import OllamaEmbedder
from app.services.indexer import index_directory
from app.services.paper_matcher import PaperLibrary
from app.services.retriever import Retriever


class FakeMultilingualEmbedder:
    """Deterministic 4-dim semantic embedder mapping JP/EN concepts into the same axes."""

    def _vec(self, text: str) -> list[float]:
        t = text.lower()
        return [
            1.0 if ("attention" in t or "自己注意" in t) else 0.0,
            1.0 if ("quantum" in t or "量子" in t) else 0.0,
            1.0 if ("ablation" in t or "アブレーション" in t) else 0.0,
            0.1,
        ]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def make_multipage_pdf(path: Path, page_texts: list[str]) -> None:
    doc = pymupdf.open()
    for text in page_texts:
        doc.new_page().insert_text((50, 72), text, fontsize=11)
    doc.save(path)


def test_ollama_embedder_batches_and_adds_e5_prefixes():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        vecs = [[float(i), 1.0] for i in range(len(body["input"]))]
        return httpx.Response(200, json={"embeddings": vecs})

    client = httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(handler))
    bge = OllamaEmbedder("bge-m3", client)
    assert len(bge.embed_documents(["doc a", "doc b"])) == 2
    assert calls[-1]["input"] == ["doc a", "doc b"]

    e5 = OllamaEmbedder("multilingual-e5-small", client)
    e5.embed_documents(["hello"])
    assert calls[-1]["input"] == ["passage: hello"]
    e5.embed_query("world")
    assert calls[-1]["input"] == ["query: world"]


def test_vec_dimension_migration_and_citation_scoped_vec_search(tmp_path):
    db_file = tmp_path / "vec.sqlite3"
    s4 = SqliteStore(db_file, embedding_dim=4)
    if not s4.vec_enabled:
        s4.close()
        return
    s4.upsert_paper(
        PaperMeta(path="/a.pdf", title="A", citation_key="a2020"),
        [(1, "alpha")],
        [[1.0, 0.0, 0.0, 0.0]],
    )
    s4.close()

    # Re-opening with a new embedding_dim (e.g. switching from 768d to 384d) recreates chunks_vec
    s3 = SqliteStore(db_file, embedding_dim=3)
    assert len(s3.chunks_missing_embeddings()) == 1
    s3.upsert_paper(
        PaperMeta(path="/a.pdf", title="A", citation_key="a2020"),
        [(1, "alpha")],
        [[1.0, 0.0, 0.0]],
    )
    s3.upsert_paper(
        PaperMeta(path="/b.pdf", title="B", citation_key="b2021"),
        [(1, "beta")],
        [[0.8, 0.6, 0.0]],
    )
    # Global top-1 is a2020, but citation_key='b2021' scopes KNN strictly to b2021
    assert s3.search_vec([1.0, 0.0, 0.0], limit=1)[0].citation_key == "a2020"
    scoped = s3.search_vec([1.0, 0.0, 0.0], limit=1, citation_key="b2021")
    assert len(scoped) == 1 and scoped[0].citation_key == "b2021"
    s3.close()


def test_backfill_and_cross_lingual_rrf_hybrid_retrieval(tmp_path):
    store = SqliteStore(":memory:", embedding_dim=4)
    if not store.vec_enabled:
        return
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

    # First index without an embedder (simulates existing FTS-only DB)
    st1 = index_directory(store, pdfs, library, embedder=None)
    assert st1.indexed == 2 and st1.embedded == 0
    assert len(store.chunks_missing_embeddings()) == 4

    # Second pass with embedder enabled: 0 PDFs re-parsed, all 4 chunks backfilled!
    embedder = FakeMultilingualEmbedder()
    st2 = index_directory(store, pdfs, library, embedder=embedder)
    assert st2.indexed == 0 and st2.unchanged == 2 and st2.embedded == 4
    assert store.chunks_missing_embeddings() == []

    retriever = Retriever(store, Settings(search_provider="none"), embedder=embedder)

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

    store = SqliteStore(":memory:", embedding_dim=4)
    settings = Settings(paperpile_dir=pdfs, paperpile_bib=bib, paperpile_auto_sync=True)

    async def run_once():
        state = SimpleNamespace(
            settings=settings,
            store=store,
            embedder=None,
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
