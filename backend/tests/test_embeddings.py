import asyncio
import json

import httpx

from app.config import Settings
from app.db.sqlite_store import ChunkHit, PaperMeta, SqliteStore
from app.schemas import Claim
from app.services.embeddings import OllamaEmbedder, VectorIndex
from app.services.retriever import Retriever, fuse

PDF = {"Content-Type": "application/pdf"}

# Each axis is a "topic"; a text's vector counts the topic words it contains.
TOPICS = [
    ("boil", "沸騰", "沸点"),
    ("attention", "注意機構", "transformer"),
    ("coffee", "コーヒー"),
]


class FakeEmbedder:
    def __init__(self, model="fake", fail=False):
        self.model, self.fail, self.calls = model, fail, []

    async def embed(self, texts, kind):
        self.calls.append((kind, len(texts)))
        if self.fail:
            raise httpx.ConnectError("ollama down")
        return [
            [float(sum(w in t.lower() for w in words)) + 0.01 for words in TOPICS] for t in texts
        ]


def store_with_papers() -> SqliteStore:
    store = SqliteStore(":memory:")
    store.upsert_paper(
        PaperMeta(path="/boil.pdf", title="Boiling", citation_key="b2020"),
        [(1, "Water will boil at 100 C at sea level; the boil point drops with altitude.")],
    )
    store.upsert_paper(
        PaperMeta(path="/attn.pdf", title="Attention", citation_key="v2017"),
        [(1, "The Transformer relies on attention instead of recurrence.")],
    )
    return store


def claim(text: str, keys: list[str] | None = None) -> Claim:
    return Claim(
        id="c", segment_hash="h", start=0, end=len(text), text=text, citation_keys=keys or []
    )


def test_backfill_embeds_everything_once_and_rebuilds_for_new_model():
    store = store_with_papers()
    index = VectorIndex(store, FakeEmbedder("m1"))
    progress = []
    assert asyncio.run(index.backfill(on_progress=lambda d, t: progress.append((d, t)))) == 2
    assert index.ready and store.embedding_counts() == (2, 2) and progress == [(2, 2)]
    assert asyncio.run(index.backfill()) == 0  # nothing left

    other = VectorIndex(store, FakeEmbedder("m2"))
    assert not other.ready
    assert asyncio.run(other.backfill()) == 2 and other.ready and not index.ready


def test_vector_search_finds_japanese_claim_in_english_paper():
    store = store_with_papers()
    index = VectorIndex(store, FakeEmbedder())
    asyncio.run(index.backfill())
    settings = Settings(search_provider="none", vector_min_similarity=0.5)
    c = claim("標高が高いと水の沸点は下がる。")  # no word in common with the English paper
    assert Retriever(store, settings).store.search_fts("標高が高いと水の沸点は下がる") == []

    evidence = asyncio.run(Retriever(store, settings, index).retrieve(c))
    assert [e.title for e in evidence] == ["Boiling (p.1)"]  # unrelated paper filtered out


def test_full_text_only_when_embedding_fails_or_vectors_not_built():
    store = store_with_papers()
    settings = Settings(search_provider="none")
    c = claim("The Transformer relies on attention.")
    built = VectorIndex(store, FakeEmbedder())
    asyncio.run(built.backfill())
    failing = VectorIndex(store, FakeEmbedder(fail=True))
    failing.embedder.model = "fake"  # vectors exist for this model, but the server is down
    evidence = asyncio.run(Retriever(store, settings, failing).retrieve(c))
    assert evidence and evidence[0].citation_key == "v2017"  # full-text results still returned
    not_built = VectorIndex(SqliteStore(":memory:"), FakeEmbedder())
    assert not not_built.ready


def test_cited_paper_still_comes_first_with_vectors():
    store = store_with_papers()
    index = VectorIndex(store, FakeEmbedder())
    asyncio.run(index.backfill())
    settings = Settings(search_provider="none", vector_min_similarity=0.0)
    c = claim("水は100度で沸騰する [@v2017]。", ["v2017"])
    evidence = asyncio.run(Retriever(store, settings, index).retrieve(c))
    assert [e.citation_key for e in evidence] == ["v2017", "b2020"]


def test_fuse_rewards_agreement_between_rankings():
    def h(i):
        return ChunkHit(
            chunk_id=i, paper_id=1, page=1, text="", title="", citation_key=None, score=0
        )

    fused = fuse([[h(1), h(2), h(3)], [h(3), h(4)]], limit=3)
    assert [x.chunk_id for x in fused] == [3, 1, 2]
    assert fused[0].score > fused[1].score


def test_ollama_embedder_request_and_prefixes():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2]] * len(body["input"])})

    client = httpx.AsyncClient(base_url="http://o", transport=httpx.MockTransport(handler))
    emb = OllamaEmbedder("qwen3-embedding:0.6b", client, query_prefix="Query: ")
    assert asyncio.run(emb.embed(["a", "b"], "document")) == [[0.1, 0.2], [0.1, 0.2]]
    asyncio.run(emb.embed(["q"], "query"))
    assert seen[0] == {"model": "qwen3-embedding:0.6b", "input": ["a", "b"]}
    assert seen[1]["input"] == ["Query: q"]


def test_added_source_is_embedded_before_response(client):
    store = client.app.state.store
    client.app.state.vectors = VectorIndex(store, FakeEmbedder())
    pdf = __import__("pymupdf").open()
    pdf.new_page().insert_text((50, 72), "Coffee notes for testing.", fontsize=11)
    r = client.post("/api/sources/pdf?filename=c.pdf", content=pdf.tobytes(), headers=PDF)
    assert r.status_code == 200
    assert store.embedding_counts() == (1, 1)
