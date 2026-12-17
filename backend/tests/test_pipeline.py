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


# ---- citations -----------------------------------------------------------------------------


def check(text, llm=None, search=None, scope=None):
    """Two papers about boiling water; only "a1" and "b1" can be cited."""
    store = SqliteStore(":memory:")
    for key, body in (("a1", "水は1気圧では100度で沸騰する。"), ("b1", "コーヒーの淹れ方。")):
        paper = PaperMeta(path=f"{key}.pdf", title=key, citation_key=key)
        store.upsert_paper(paper, [(1, body)])
    settings, llm = Settings(search_provider="none"), llm or CountingLLM()
    retriever = Retriever(store, settings)
    if search:
        retriever.search_web = search
    pipeline = Pipeline(retriever, Verifier(settings, llm), 1)

    async def go():
        return [r async for r in pipeline.run([Segment(hash="h", text=text, scope=scope)])]

    [result] = asyncio.run(go())
    return result, llm.prompts


def test_a_cited_claim_is_checked_against_the_cited_paper_only():
    searched = []

    async def search(q):
        searched.append(q)
        return []

    result, prompts = check("水は1気圧では100度で沸騰する [@b1]。", search=search)
    assert {e.citation_key for e in result.evidence} == {"b1"}  # a1 says exactly this
    assert "a1" not in prompts[0] and searched == [] and result.missing_citations == []
    result, _ = check("水は1気圧では100度で沸騰する。", search=search)
    assert "a1" in {e.citation_key for e in result.evidence} and len(searched) == 1


def test_other_papers_do_not_stand_in_for_a_cited_one_that_is_not_loaded():
    result, prompts = check("水は1気圧では100度で沸騰する [@x9]。")
    assert (result.status, result.unverified_reason) == ("unverified", "citation_missing")
    assert prompts == [] and result.evidence == [] and "@x9" in result.rationale


def test_the_loaded_one_of_two_cited_papers_is_used():
    result, prompts = check("水は1気圧では100度で沸騰する [@x9; @a1]。")
    assert result.status == "supported" and len(prompts) == 1
    assert result.missing_citations == ["x9"]


def test_citations_under_a_heading_hold_for_sentences_without_their_own():
    result, prompts = check("水は1気圧では100度で沸騰する。", scope="[@b1]")
    assert {e.citation_key for e in result.evidence} == {"b1"}
    assert result.claim.citation_keys == ["b1"] and result.claim.section_citation
    assert "a1" not in prompts[0]
    # A sentence's own citation comes first
    result, _ = check("水は1気圧では100度で沸騰する [@a1]。", scope="[@b1]")
    assert result.claim.citation_keys == ["a1"] and not result.claim.section_citation


def test_citations_under_a_heading_that_are_not_loaded():
    result, prompts = check("水は1気圧では100度で沸騰する。", scope="\\cite{x9}")
    assert result.unverified_reason == "citation_missing" and prompts == []
    assert "見出しの下で指定した文献（@x9）" in result.rationale
