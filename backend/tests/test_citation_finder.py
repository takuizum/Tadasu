import asyncio

import pytest

from app.config import Settings
from app.db.sqlite_store import PaperMeta, SqliteStore
from app.schemas import CitationSearchRequest
from app.services.citation_finder import CitationFinder
from app.services.retriever import Retriever
from app.services.verifier import Verifier

CLAIM = "夜間の照明は渡り鳥の衝突を増やす。"


class FakeLLM:
    """Answers by what the evidence of the prompt contains."""

    model = "fake"

    def __init__(self, answers, error=None):
        self.answers, self.error, self.prompts = answers, error, []

    async def generate(self, system, prompt, output):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        status = next((s for text, s in self.answers.items() if text in prompt), "unverified")
        return output(
            rationale=f"{status} の理由 [1]",
            status=status,
            probability=0.9 if status == "supported" else 0.2,
            supporting_evidence=[] if status == "unverified" else [1],
        )


@pytest.fixture
def store():
    s = SqliteStore(":memory:")
    papers = {
        "against2019": "夜間の照明は渡り鳥の衝突を増やすという証拠はなかった。",
        "mori2018": "夜間の照明は渡り鳥の衝突を増やすことが示された。",
        "other2020": "夜間の照明は街路の安全に役立つ。",
        "far2021": "水は100度で沸騰する。",
        None: "夜間の照明は渡り鳥の衝突を増やす。キーのない資料。",
    }
    for key, text in papers.items():
        # Many passages must not push a paper up
        pages = [(1, text)] + [(n, "夜間の照明についての別の話。") for n in range(2, 9)]
        s.upsert_paper(
            PaperMeta(path=f"{key}.pdf", title=f"題 {key}", citation_key=key),
            pages if key == "other2020" else pages[:1],
        )
    return s


def find(store, llm, text=CLAIM, context=None):
    settings = Settings(search_provider="none")
    finder = CitationFinder(Retriever(store, settings), Verifier(settings, llm), 2)
    return asyncio.run(finder.find(CitationSearchRequest(text=text, context=context)))


def test_judged_papers_are_listed_supporting_ones_first(store):
    llm = FakeLLM({"証拠はなかった": "contradicted", "示された": "supported"})
    r = find(store, llm)
    assert [(c.citation_key, c.status) for c in r.candidates] == [
        ("mori2018", "supported"),
        ("against2019", "contradicted"),
    ]
    assert r.checked == 3  # other2020 says nothing about the claim: compared but not listed
    assert r.message is None
    assert r.candidates[0].title == "題 mori2018"
    assert [e.citation_key for e in r.candidates[0].evidence] == ["mori2018"]


def test_each_paper_is_judged_alone_and_not_as_a_citation(store):
    llm = FakeLLM({})
    find(store, llm, context="渡り鳥の話をする。")
    assert len(llm.prompts) == 3
    for p in llm.prompts:
        assert sum(k in p for k in ("@mori2018", "@against2019", "@other2020")) == 1
        assert "主張が引用している文献キー" not in p
        assert "渡り鳥の話をする。" in p
        assert "キーのない資料" not in p


def test_nothing_fits(store):
    r = find(store, FakeLLM({}))
    assert r.candidates == [] and r.checked == 3 and r.message is None


def test_no_paper_is_close(store):
    llm = FakeLLM({})
    r = find(store, llm, text="Quantum error correction codes")
    assert r.candidates == [] and r.checked == 0 and llm.prompts == []


def test_failure_is_not_reported_as_no_candidates(store):
    r = find(store, FakeLLM({}, error=RuntimeError("boom")))
    assert r.candidates == [] and r.checked == 0 and r.message


def test_api_without_llm(client):
    r = client.post("/api/cite", json={"text": CLAIM})
    assert r.status_code == 200
    assert "LLM" in r.json()["message"]
    assert client.post("/api/cite", json={"text": ""}).status_code == 422


def test_api_uses_the_configured_services(client, store):
    settings = Settings(search_provider="none")
    llm = FakeLLM({"示された": "supported"})
    client.app.state.citation_finder = CitationFinder(
        Retriever(store, settings), Verifier(settings, llm), 1
    )
    body = client.post("/api/cite", json={"text": CLAIM, "context": None}).json()
    assert [c["citation_key"] for c in body["candidates"]] == ["mori2018"]
    assert body["checked"] == 3
