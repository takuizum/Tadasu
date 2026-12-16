import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.main import app
from app.schemas import Evidence, SuggestRequest
from app.services.rewriter import Rewriter, clean_suggestion
from app.services.verifier import Verifier

TEXT = "水は50度で沸騰する [@a2020]。"
GOOD = "水は100度で沸騰する [@a2020]。"
REQUEST = SuggestRequest(
    text=TEXT,
    rationale="主張は50度、根拠[1]は100度で、数値が違う。",
    evidence=[Evidence(source="local", title="A", snippet="水は1気圧で100度で沸騰する")],
)


class FakeLLM:
    def __init__(self, suggestion=None, error=None, model="m"):
        self.suggestion, self.error, self.model, self.calls = suggestion, error, model, []

    async def generate(self, system, prompt, output):
        self.calls.append(prompt)
        if self.error:
            raise self.error
        return output(suggestion=self.suggestion)


def suggest(strict=None, light=None, store=None, request=REQUEST):
    verifier = Verifier(Settings(), strict, light_llm=light, store=store)
    return asyncio.run(Rewriter(verifier).suggest(request))


@pytest.mark.parametrize(
    ("raw", "original", "expected"),
    [
        (GOOD, TEXT, GOOD),
        ("水は100度で沸騰する [@a2020] [@2]。", TEXT, GOOD),  # invented citation removed
        ("水は100度で沸騰する。", TEXT, GOOD),  # the author's citation put back
        ("水は100度で沸騰する", TEXT, GOOD),  # ... and the punctuation
        (
            r"水は100度で沸騰する。",
            r"水は50度で沸騰する\cite{a,b}。",
            r"水は100度で沸騰する\cite{a,b}。",
        ),
        ("It is 28.4 BLEU. [@1]", "It is 20 BLEU.", "It is 28.4 BLEU."),
        ("A→Bの順に進む。", "B→Aの順に進む。", "A→Bの順に進む。"),
        ("水は50度 → 水は100度で沸騰する。", TEXT, None),
        (f"{TEXT} [@key]", TEXT, None),  # unchanged
        ("  ", TEXT, None),
        (None, TEXT, None),
    ],
)
def test_clean_suggestion(raw, original, expected):
    assert clean_suggestion(raw, original) == expected


def test_the_strict_model_writes_the_rewrite_and_it_is_reused():
    strict, light, store = (
        FakeLLM(GOOD, model="s"),
        FakeLLM("x", model="l"),
        SqliteStore(":memory:"),
    )
    for _ in range(2):
        assert suggest(strict, light, store).suggestion == GOOD
    assert len(strict.calls) == 1 and light.calls == []
    assert TEXT in strict.calls[0] and "100度で沸騰" in strict.calls[0]
    assert REQUEST.rationale in strict.calls[0]


def test_the_light_model_is_used_when_it_is_the_only_one():
    assert suggest(light=FakeLLM(GOOD)).suggestion == GOOD


def test_the_reason_is_given_when_there_is_no_rewrite():
    r = suggest(FakeLLM(None))
    assert r.suggestion is None and "作れませんでした" in r.message
    store = SqliteStore(":memory:")
    failed = suggest(FakeLLM(error=TimeoutError("slow")), store=store)
    assert failed.suggestion is None and failed.message
    assert suggest(FakeLLM(GOOD), store=store).suggestion == GOOD  # a failure is not stored
    assert "設定されていません" in suggest().message


def test_suggest_api():
    with TestClient(app, base_url="http://localhost:8000") as client:
        r = client.post("/api/suggest", json=REQUEST.model_dump())
        assert r.status_code == 200 and "設定されていません" in r.json()["message"]
        app.state.rewriter.llm = FakeLLM(GOOD)
        assert client.post("/api/suggest", json=REQUEST.model_dump()).json()["suggestion"] == GOOD
        assert (
            client.post("/api/suggest", json={**REQUEST.model_dump(), "evidence": []}).status_code
            == 422
        )
