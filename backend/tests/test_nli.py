import asyncio
import threading

import pytest

from app.config import Settings
from app.schemas import Claim, Evidence
from app.services import nli as nli_module
from app.services.nli import NliChecker, evidence_sentences, is_doubtful, make_nli
from app.services.verifier import Verifier

CLAIM = Claim(
    id="h:0",
    segment_hash="h",
    start=0,
    end=20,
    text="水は50度で沸騰する [@a2020]。",
    citation_keys=["a2020"],
)
EVIDENCE = [Evidence(source="local", title="A", snippet="水は1気圧で100度で沸騰する。")]


class FakeLLM:
    def __init__(self, status=None, model="m", error=None):
        self.status, self.model, self.error, self.calls = status, model, error, 0

    async def generate(self, system, prompt, output):
        self.calls += 1
        if self.error:
            raise self.error
        flagged = self.status != "supported"
        return output(
            status=self.status,
            rationale=f"{self.model} の判定",
            probability=0.1 if flagged else 0.95,
            supporting_evidence=[1],
        )


class FakeNli:
    def __init__(self, answer=True, error=None):
        self.answer, self.error, self.seen = answer, error, []

    async def doubts(self, claim, passages):
        self.seen.append((claim, passages))
        if self.error:
            raise self.error
        return self.answer


def collect(verifier):
    async def go():
        return [r async for r in verifier.verify_stream(CLAIM, EVIDENCE)]

    return asyncio.run(go())


def test_doubted_verdict_is_marked_when_no_other_model_can_judge():
    nli = FakeNli()
    [r] = collect(Verifier(Settings(), FakeLLM("supported"), nli=nli))
    assert r.status == "supported" and r.needs_review
    assert r.probability == 0.95  # not highlighted
    assert nli.seen == [("水は50度で沸騰する 。", ["水は1気圧で100度で沸騰する。"])]
    [r] = collect(Verifier(Settings(), FakeLLM("supported"), nli=FakeNli(False)))
    assert r.status == "supported" and not r.needs_review


def test_only_supported_verdicts_are_double_checked():
    nli = FakeNli()
    [r] = collect(Verifier(Settings(), FakeLLM("contradicted"), nli=nli))
    assert r.status == "contradicted" and not r.needs_review and nli.seen == []


@pytest.mark.parametrize("final", ["contradicted", "supported"])
def test_doubt_sends_the_claim_to_the_strict_model(final):
    light, strict = FakeLLM("supported", "light"), FakeLLM(final, "strict")
    first, last = collect(Verifier(Settings(), strict, light_llm=light, nli=FakeNli()))
    assert first.status == "supported" and first.needs_review
    assert last.status == final and not last.needs_review  # the strict model settles it
    assert (light.calls, strict.calls) == (1, 1)


def test_doubt_remains_when_the_strict_model_fails():
    strict = FakeLLM(model="strict", error=RuntimeError("down"))
    light = FakeLLM("supported", "light")
    results = collect(Verifier(Settings(), strict, light_llm=light, nli=FakeNli()))
    assert results[-1].status == "supported"
    assert results[-1].needs_review and results[-1].error


def test_broken_nli_model_leaves_the_verdict():
    nli = FakeNli(error=RuntimeError("offline"))
    [r] = collect(Verifier(Settings(), FakeLLM("supported"), nli=nli))
    assert len(nli.seen) == 1
    assert r.status == "supported" and not r.needs_review and r.error is None


def test_evidence_is_split_into_sentences():
    text = "The error was 3.57% in\nthe test set. It won.  This was the best result."
    assert evidence_sentences([text, "水は沸騰する液体だ。温度は100度である。", text]) == [
        "The error was 3.57% in the test set.",
        "This was the best result.",
        "水は沸騰する液体だ。",
        "温度は100度である。",
    ]


def test_clear_support_outweighs_a_contradiction():
    assert is_doubtful(0.1, 0.9)
    assert not is_doubtful(0.9, 0.9)  # another, unrelated sentence often looks contradictory
    assert not is_doubtful(0.1, 0.3)  # merely unrelated


def test_failed_load_is_reported_and_not_retried_for_every_claim(monkeypatch):
    tries = []

    def offline(self, name):
        tries.append(name)
        raise OSError("no connection")

    monkeypatch.setattr(NliChecker, "_file", offline)
    checker = NliChecker()
    for _ in range(3):
        with pytest.raises((OSError, RuntimeError)):
            asyncio.run(checker.doubts("主張", ["根拠となる文がここにある。"]))
    assert len(tries) == 1 and "no connection" in checker.error
    monkeypatch.setattr(nli_module, "_RETRY_SECONDS", 0)
    with pytest.raises(OSError):
        asyncio.run(checker.doubts("主張", ["根拠となる文がここにある。"]))
    assert len(tries) == 2


def test_checks_do_not_wait_for_the_download(monkeypatch):
    finish = threading.Event()
    checker = NliChecker()

    def slow(self, name):
        self.downloading = True
        finish.wait(5)
        raise OSError("interrupted")

    monkeypatch.setattr(NliChecker, "_file", slow)

    async def go():
        for _ in range(2):  # the one that starts the download, and the next
            with pytest.raises(RuntimeError, match="being downloaded"):
                await asyncio.wait_for(checker.doubts("主張", ["根拠となる文がここにある。"]), 2)
        assert checker.downloading and checker.error is None
        finish.set()

    asyncio.run(go())
    assert not checker.downloading and "interrupted" in checker.error


def test_on_by_default_and_switched_in_settings(client, monkeypatch):
    loaded = []

    async def no_download(self):
        loaded.append(self)

    monkeypatch.setattr(NliChecker, "warm_up", no_download)
    monkeypatch.delenv("NLI_CHECK")
    llm = {"_env_file": None, "light_llm_model": None, "strict_llm_model": "m"}
    assert make_nli(Settings(**llm)) is not None
    assert make_nli(Settings(**llm, nli_check=False)) is None
    state = client.app.state
    assert state.nli is None and state.pipeline.verifier.nli is None
    monkeypatch.delenv("STRICT_LLM_MODEL")
    client.put("/api/settings", json={"nli_check": True})
    assert state.nli is None  # no LLM, no verdicts to doubt: nothing to download
    r = client.put("/api/settings", json={"strict_llm_model": "m"})
    assert r.status_code == 200 and r.json()["values"]["nli_check"] is True
    assert state.pipeline.verifier.nli is state.nli is not None
    kept = state.nli
    client.put("/api/settings", json={"max_evidence": 10})
    assert state.nli is kept  # not loaded again for an unrelated change
    client.put("/api/settings", json={"nli_check": False})
    assert state.nli is None and state.pipeline.verifier.nli is None
