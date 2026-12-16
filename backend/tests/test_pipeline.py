import asyncio

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.schemas import Claim, Segment
from app.services.embeddings import VectorIndex
from app.services.pipeline import Pipeline
from app.services.retriever import Retriever
from app.services.verifier import Verifier

SENTENCES = [
    "喫煙は肺がんのリスクを高める。",
    "運動は糖尿病のリスクを下げる。",
    "睡眠は記憶の定着を助ける。",
    "減塩は血圧を下げる効果がある。",
    "飲酒は肝臓に負担をかける。",
]
EDITED = [
    "喫煙は、肺がんのリスクを高める。",
    "飲酒は肝臓に大きな負担をかける。",
    "歩行は骨密度を保つのに役立つ。",
]


class CountingLLM:
    model = "fake"

    def __init__(self):
        self.prompts = []

    async def generate(self, system, prompt, output):
        self.prompts.append(prompt)
        return output(
            status="supported",
            rationale="一致",
            probability=0.9,
            supporting_evidence=[1],
        )


def test_editing_a_sentence_judges_only_it_and_the_next_one():
    store = SqliteStore(":memory:")
    store.upsert_paper(PaperMeta(path="a.pdf", title="A"), [(1, "".join([*SENTENCES, *EDITED]))])
    settings, llm = Settings(search_provider="none"), CountingLLM()
    pipeline = Pipeline(Retriever(store, settings), Verifier(settings, llm, store=store), 4)

    def calls(sentences):
        llm.prompts.clear()

        async def go():
            segment = Segment(hash="h", text="".join(sentences))
            return [r async for r in pipeline.run([segment])]

        results = asyncio.run(go())
        assert {r.status for r in results} == {"supported"} and len(results) == len(sentences)
        return len(llm.prompts)

    assert calls(SENTENCES) == 5
    assert calls(SENTENCES) == 0
    assert calls([EDITED[0], *SENTENCES[1:]]) == 2  # was 5
    assert calls([*SENTENCES[:4], EDITED[1]]) == 1
    assert calls([*SENTENCES, EDITED[2]]) == 1


class TopicEmbedder:
    """One axis per topic, so similarity is under the test's control."""

    model = "topic"
    vectors = {"スタチン": [1.0, 0.0, 0.0], "statin": [1.0, 0.0, 0.0], "気候": [0.0, 1.0, 0.0]}

    def __init__(self):
        self.queries = []

    async def embed(self, texts, kind):
        if kind == "query":
            self.queries.append(texts)
        return [
            next((v for k, v in self.vectors.items() if k in t), [0.35, 0.0, 0.94]) for t in texts
        ]


def retrieve(text, context=None, **settings):
    store = SqliteStore(":memory:")
    store.upsert_paper(
        PaperMeta(path="s.pdf", title="Statins"), [(1, "statins inhibit the enzyme")]
    )
    embedder = TopicEmbedder()
    index = VectorIndex(store, embedder)
    asyncio.run(index.backfill())
    claim = Claim(id="c", segment_hash="h", text=text, start=0, end=len(text))
    retriever = Retriever(store, Settings(search_provider="none", **settings), index)
    return [e.title for e in asyncio.run(retriever.retrieve(claim, context))], embedder.queries


def test_the_sentence_before_helps_a_claim_that_refers_back():
    text, before = "この薬は律速酵素を阻害する。", "スタチンは広く使われる [@s2020]。"
    strict = {"vector_min_similarity": 0.6}
    assert retrieve(text, **strict)[0] == []
    found, queries = retrieve(text, before, **strict)
    assert found == ["Statins (p.1)"]
    assert queries == [[text, f"スタチンは広く使われる 。 {text}"]]  # one request, no citations


def test_context_on_another_topic_does_not_hide_evidence():
    assert retrieve("スタチンは酵素を阻害する。", "気候は変動している。")[0] == ["Statins (p.1)"]


def test_weaker_matches_are_used_only_when_nothing_else_is_found():
    text = "この薬は律速酵素を阻害する。"  # similarity 0.35
    assert retrieve(text, vector_min_similarity=0.4)[0] == ["Statins (p.1)"]
    assert retrieve(text, vector_min_similarity=0.5)[0] == []  # still below the relaxed limit
