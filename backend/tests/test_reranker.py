import asyncio

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.schemas import Claim
from app.services.reranker import make_reranker, sigmoid
from app.services.retriever import Retriever


class FakeReranker:
    """Relevance = share of the query's topic words found in the passage."""

    model = "fake"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def score(self, query: str, passages: list[str]) -> list[float]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("model not available")
        words = ["沸騰", "100", "attention"]
        wanted = [w for w in words if w in query]
        return [sum(w in p for w in wanted) / max(len(wanted), 1) for p in passages]


def store() -> SqliteStore:
    s = SqliteStore(":memory:")
    for path, title, key, text in [
        ("a.pdf", "Water", "w", "水は1気圧で100度で沸騰する。"),
        ("b.pdf", "Coffee", "c", "水出しコーヒーは沸騰させずに作る。"),
        ("c.pdf", "Boil", "b", "沸騰する温度は気圧で変わる。"),
    ]:
        s.upsert_paper(PaperMeta(path=path, title=title, citation_key=key), [(1, text)])
    return s


def claim(text: str, keys: list[str] | None = None) -> Claim:
    return Claim(
        id="c1", segment_hash="h", text=text, start=0, end=len(text), citation_keys=keys or []
    )


def settings(**kw) -> Settings:
    return Settings(search_provider="none", **kw)


def test_unrelated_evidence_is_dropped_and_best_comes_first():
    r = Retriever(store(), settings(reranker_min_score=0.4), reranker=FakeReranker())
    evidence = asyncio.run(r.retrieve(claim("水は100度で沸騰する。")))
    assert evidence[0].title == "Water (p.1)" and evidence[0].score == 1.0
    assert {e.score for e in evidence[1:]} == {0.5}
    strict = Retriever(store(), settings(reranker_min_score=0.6), reranker=FakeReranker())
    evidence = asyncio.run(strict.retrieve(claim("水は100度で沸騰する。")))
    assert [e.title for e in evidence] == ["Water (p.1)"]  # the others only mention 沸騰


def test_nothing_relevant_leaves_no_evidence():
    r = Retriever(store(), settings(reranker_min_score=0.9), reranker=FakeReranker())
    evidence = asyncio.run(r.retrieve(claim("沸騰と attention の関係")))
    assert evidence == []  # no passage mentions attention: the LLM will not be called


def test_a_better_match_does_not_replace_the_cited_paper():
    r = Retriever(store(), settings(reranker_min_score=0.4), reranker=FakeReranker())
    evidence = asyncio.run(r.retrieve(claim("水は100度で沸騰する [@b]。", ["b"])))
    assert [e.citation_key for e in evidence] == ["b"]  # b scores 0.5, w 1.0


def test_best_passage_of_a_cited_paper_is_never_dropped():
    # Evidence contradicting the claim scores low; without it the error would go unnoticed
    s = store()
    s.upsert_paper(
        PaperMeta(path="d.pdf", title="Two", citation_key="d"),
        [(1, "沸騰について。"), (2, "水は100度で沸騰する。"), (3, "沸騰の歴史。")],
    )
    r = Retriever(s, settings(reranker_min_score=1.1), reranker=FakeReranker())
    evidence = asyncio.run(r.retrieve(claim("水は100度で沸騰する [@b; @d]。", ["b", "d"])))
    assert {(e.citation_key, e.score) for e in evidence} == {("b", 0.5), ("d", 1.0)}
    assert len(evidence) == 2
    assert asyncio.run(r.retrieve(claim("水は100度で沸騰する。"))) == []


def test_reranker_failure_keeps_evidence():
    fake = FakeReranker(fail=True)
    r = Retriever(store(), settings(), reranker=fake)
    evidence = asyncio.run(r.retrieve(claim("水は100度で沸騰する。")))
    assert fake.calls == 1 and len(evidence) >= 2


def test_reranker_only_when_configured():
    assert make_reranker(settings(reranker_model=None)) is None
    assert make_reranker(settings(reranker_model="BAAI/bge-reranker-v2-m3-int8")) is not None
    assert sigmoid(0) == 0.5


def test_high_similarity_vector_hit_is_protected_for_uncited_claim():
    from app.services.embeddings import VectorIndex

    class FixedVecEmbedder:
        model = "fixed"

        async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
            return [[1.0, 0.0] if "Transformer" in t else [0.0, 1.0] for t in texts]

    class LowReranker:
        model = "low"

        async def score(self, query: str, passages: list[str]) -> list[float]:
            return [0.05 for _ in passages]  # below reranker_min_score=0.1

    s = SqliteStore(":memory:")
    s.upsert_paper(
        PaperMeta(path="t.pdf", title="Attention", citation_key="v2017"),
        [(1, "The Transformer dispenses with convolutions entirely.")],
    )
    vectors = VectorIndex(s, FixedVecEmbedder())
    asyncio.run(vectors.backfill())
    r = Retriever(s, settings(reranker_min_score=0.1), vectors=vectors, reranker=LowReranker())
    # Contradicting claim has high vector similarity (1.0 >= 0.55) so it survives reranker drop
    ev = asyncio.run(r.retrieve(claim("Transformer は畳み込みだけで構成される。")))
    assert len(ev) == 1 and ev[0].citation_key == "v2017"
    # Off-topic claim has vector similarity 0.0 -> still dropped cleanly
    assert asyncio.run(r.retrieve(claim("江戸幕府は1603年に開かれた。"))) == []
