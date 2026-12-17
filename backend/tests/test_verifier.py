import asyncio

import pytest

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import Claim, Evidence
from app.services.verifier import VerdictOutput, Verifier, build_prompt

CLAIM = Claim(
    id="h:0",
    segment_hash="h",
    start=0,
    end=20,
    text="水は50度で沸騰する [@a2020]。",
    citation_keys=["a2020"],
)
EVIDENCE = [
    Evidence(source="local", title="A", snippet="無関係な記述", citation_key="a2020"),
    Evidence(source="web", title="B", snippet="水は1気圧で100度で沸騰する", url="https://x"),
]


class FakeLLM:
    def __init__(self, verdict=None, error=None):
        self.verdict, self.error, self.calls = verdict, error, []

    async def generate(self, system, prompt, output):
        self.calls.append(prompt)
        if self.error:
            raise self.error
        return output.model_validate(self.verdict)


def run(verifier, evidence=EVIDENCE, context=None):
    return asyncio.run(verifier.verify(CLAIM, evidence, context))


def test_verdict_keys_sort_in_writing_order():
    """Ollama writes the keys alphabetically, whatever the schema's order: the number must
    still come after the comparison it rests on."""
    keys = list(VerdictOutput.model_json_schema()["properties"])
    assert keys == sorted(keys)
    assert keys[0] == "rationale" and keys[-1] == "truth_probability"
    # The model answers with the alias; the cache stores (and reads back) the field name
    v = VerdictOutput.model_validate_json(
        '{"rationale": "r", "status": "supported", "supporting_evidence": [], '
        '"truth_probability": 0.8}'
    )
    assert VerdictOutput.model_validate_json(v.model_dump_json()) == v


def test_maps_verdict_and_orders_supporting_evidence_first():
    llm = FakeLLM(
        {
            "status": "contradicted",
            "rationale": " 沸点は100度 [2] ",
            "probability": 0.95,
            "supporting_evidence": [2, 2, 9],
        }
    )
    r = run(Verifier(Settings(), llm))
    assert r.status == "contradicted" and r.rewrite_priority == 3
    assert [e.title for e in r.evidence] == ["B", "A"] and r.used_evidence == 1
    assert r.rationale == "沸点は100度 [1]"  # the number as displayed


def test_no_evidence_skips_llm():
    llm = FakeLLM(error=AssertionError("should not be called"))
    r = run(Verifier(Settings(), llm), evidence=[])
    assert r.status == "unverified" and r.rewrite_priority == 1 and llm.calls == []
    assert r.unverified_reason == "no_evidence"


def test_llm_failure_is_per_claim():
    r = run(Verifier(Settings(), FakeLLM(error=TimeoutError("slow"))))
    assert r.status == "unverified" and "slow" in r.rationale and len(r.evidence) == 2
    assert r.unverified_reason == "error"


def test_unconfigured_llm_returns_unverified():
    r = run(Verifier(Settings(strict_llm_model=None)))
    assert r.status == "unverified" and r.rewrite_priority == 0
    assert r.unverified_reason == "no_llm"


def test_prompt_numbers_evidence_and_includes_context():
    p = build_prompt(CLAIM, EVIDENCE, "前の文。" + CLAIM.text)
    assert "[1] (ローカル論文 @a2020) A" in p and "[2] (Web) B" in p
    assert "前の文。" in p and "a2020" in p


def test_verdict_schema_is_flat():
    assert "$defs" not in VerdictOutput.model_json_schema()


def test_verdict_cache_is_reused_only_for_the_same_question():
    llm = FakeLLM(
        {
            "status": "supported",
            "rationale": "根拠と一致 [2]",
            "probability": 0.9,
            "supporting_evidence": [2],
        }
    )
    verifier = Verifier(Settings(), llm, store=SqliteStore(":memory:"))

    def calls(**kw):
        run(verifier, **kw)
        return len(llm.calls)

    assert calls() == 1
    assert calls() == 1
    # The sentence before can change what the claim means ("this method"): judged again
    assert calls(context="BERTを提案する。") == 2
    assert calls(context="ResNetを提案する。") == 3
    assert "ResNet" in llm.calls[-1]
    assert calls(context="BERTを提案する。") == 3
    # Different evidence is a different question
    assert calls(evidence=[Evidence(source="web", title="New", snippet="新しい根拠")]) == 4


def test_two_stage_cascade_skips_strict_on_supported_and_escalates_flagged():
    store = SqliteStore(":memory:")

    async def collect(verifier):
        items = []
        async for item in verifier.verify_stream(CLAIM, EVIDENCE):
            items.append(item)
        return items

    # Case 1: Stage-1 says supported → strict LLM is never called
    light_ok = FakeLLM(
        {
            "status": "supported",
            "rationale": "一致 [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
        }
    )
    light_ok.model = "haiku"
    strict_unused = FakeLLM(error=AssertionError("strict should not run for supported claims"))
    strict_unused.model = "sonnet"
    res_ok = asyncio.run(collect(Verifier(Settings(), strict_unused, light_llm=light_ok)))
    assert len(res_ok) == 1 and res_ok[0].status == "supported"
    assert len(light_ok.calls) == 1 and len(strict_unused.calls) == 0

    # Case 2: Stage-1 flags contradiction → yields fast Stage-1 result, then the Stage-2 verdict
    light_flag = FakeLLM(
        {
            "status": "contradicted",
            "rationale": "一次判定: 沸点が異なる [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
        }
    )
    light_flag.model = "haiku"
    strict_fix = FakeLLM(
        {
            "status": "contradicted",
            "rationale": "精密判定: 水は1気圧で100度で沸騰する [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
        }
    )
    strict_fix.model = "sonnet"
    cascade = Verifier(Settings(), strict_fix, light_llm=light_flag, store=store)
    streamed = asyncio.run(collect(cascade))
    assert len(streamed) == 2
    assert "一次判定" in streamed[0].rationale and "精密判定" in streamed[1].rationale
    assert len(light_flag.calls) == 1 and len(strict_fix.calls) == 1

    # Re-checking the same claim hits strict cache directly (0 calls to light or strict!)
    cached_stream = asyncio.run(collect(cascade))
    assert len(cached_stream) == 1
    assert "精密判定" in cached_stream[0].rationale
    assert len(light_flag.calls) == 1 and len(strict_fix.calls) == 1


def test_probability_is_clamped_to_status_and_none_when_unverified():
    def verdict(status, prob):
        return {
            "status": status,
            "rationale": "r",
            "probability": prob,
            "supporting_evidence": [],
        }

    def prob(status, p):
        return run(Verifier(Settings(), FakeLLM(verdict(status, p)))).probability

    # contradicted at 0.95 is clamped down (the model wrote a number inconsistent with its verdict)
    assert prob("contradicted", 0.95) == 0.39
    assert prob("supported", 0.2) == 0.6 and prob("supported", 0.93) == 0.93
    assert prob("partially_supported", 1.0) == 0.59  # never shown as "おおむね確か"
    assert prob("unverified", 0.5) is None
    assert run(Verifier(Settings(), FakeLLM()), evidence=[]).probability is None


@pytest.mark.parametrize(
    ("status", "reason"), [("unverified", "inconclusive"), ("supported", None)]
)
def test_a_verdict_of_cannot_tell_is_not_reported_as_unjudged(status, reason):
    verdict = VerdictOutput(
        rationale="主張は…", status=status, probability=0.7, supporting_evidence=[1]
    )
    r = Verifier._to_result(CLAIM, EVIDENCE, verdict)
    assert (r.status, r.unverified_reason) == (status, reason)


def test_cited_paper_that_does_not_settle_the_claim_needs_review():
    """ "The cited paper does not say this" is for the author to check; without a citation,
    "nothing relevant was found" is not."""
    unverified = {
        "rationale": "主張は沸点、根拠は無関係",
        "status": "unverified",
        "probability": 0.5,
        "supporting_evidence": [],
    }
    cited = run(Verifier(Settings(), FakeLLM(unverified)))
    assert cited.needs_review and cited.probability is None
    uncited = CLAIM.model_copy(update={"citation_keys": []})
    plain = asyncio.run(Verifier(Settings(), FakeLLM(unverified)).verify(uncited, EVIDENCE))
    assert not plain.needs_review

    # With two models, the strict one gets a second look, as for a doubted "supported"
    light = FakeLLM(unverified)
    strict = FakeLLM({**unverified, "status": "contradicted", "probability": 0.1})
    light.model, strict.model = "haiku", "sonnet"
    results = asyncio.run(_collect(Verifier(Settings(), strict, light_llm=light)))
    assert [r.needs_review for r in results] == [True, False]
    assert results[-1].status == "contradicted"


async def _collect(verifier):
    return [r async for r in verifier.verify_stream(CLAIM, EVIDENCE)]
