import asyncio

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import Claim, Evidence
from app.services import verifier as verifier_module
from app.services.verifier import VerdictOutput, Verifier, build_prompt, clean_suggestion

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


def test_maps_verdict_and_orders_supporting_evidence_first():
    llm = FakeLLM(
        {
            "status": "contradicted",
            "rewrite_priority": 3,
            "rationale": " 沸点は100度 [2] ",
            "probability": 0.95,
            "supporting_evidence": [2, 2, 9],
            "suggestion": "水は1気圧で100度で沸騰する [@a2020]。",
        }
    )
    r = run(Verifier(Settings(), llm))
    assert r.status == "contradicted" and r.rewrite_priority == 3
    assert r.rationale == "沸点は100度 [2]"
    assert [e.title for e in r.evidence] == ["B", "A"]
    assert r.suggestion == "水は1気圧で100度で沸騰する [@a2020]。"


def test_drops_suggestion_when_no_rewrite_needed_or_unchanged():
    base = {
        "status": "supported",
        "rationale": "ok",
        "probability": 0.9,
        "suggestion": "別の文",
        "supporting_evidence": [],
    }
    r = run(Verifier(Settings(), FakeLLM({**base, "rewrite_priority": 0})))
    assert r.status == "supported" and r.suggestion is None
    same = {**base, "rewrite_priority": 1, "suggestion": CLAIM.text}
    r = run(Verifier(Settings(), FakeLLM(same)))
    assert r.status == "supported" and r.suggestion is None


def test_no_evidence_skips_llm():
    llm = FakeLLM(error=AssertionError("should not be called"))
    r = run(Verifier(Settings(), llm), evidence=[])
    assert r.status == "unverified" and r.rewrite_priority == 1 and llm.calls == []


def test_llm_failure_is_per_claim():
    r = run(Verifier(Settings(), FakeLLM(error=TimeoutError("slow"))))
    assert r.status == "unverified" and "slow" in r.rationale and len(r.evidence) == 2


def test_unconfigured_llm_returns_unverified():
    r = run(Verifier(Settings(strict_llm_model=None)))
    assert r.status == "unverified" and r.rewrite_priority == 0


def test_prompt_numbers_evidence_and_includes_context():
    p = build_prompt(CLAIM, EVIDENCE, "前の文。" + CLAIM.text)
    assert "[1] (ローカル論文 @a2020) A" in p and "[2] (Web) B" in p
    assert "前の文。" in p and "a2020" in p


def test_verdict_schema_is_flat():
    assert "$defs" not in VerdictOutput.model_json_schema()


def test_drops_arrow_style_or_unchanged_suggestion():
    base = {"status": "contradicted", "rewrite_priority": 3, "rationale": "x", "probability": 0.1}
    base["supporting_evidence"] = [2]
    good = "水は100度で沸騰する [@a2020]。"
    assert run(Verifier(Settings(), FakeLLM({**base, "suggestion": good}))).suggestion == good
    for bad in ["水は50度 → 水は100度で沸騰する [@a2020]。", f"{CLAIM.text} [@key]"]:
        r = run(Verifier(Settings(), FakeLLM({**base, "suggestion": bad})))
        # status proves the LLM output was accepted, not swallowed by the error path
        assert r.status == "contradicted" and r.suggestion is None, bad


def test_clean_suggestion_strips_only_invented_citations():
    assert (
        clean_suggestion("水は100度で沸騰する [@a2020] [@2]。", CLAIM)
        == "水は100度で沸騰する [@a2020]。"
    )
    assert clean_suggestion("It is 28.4 BLEU. [@1]", CLAIM) == "It is 28.4 BLEU."
    assert clean_suggestion(r"水は100度 \cite{x}。", CLAIM) == "水は100度。"
    assert clean_suggestion("  ", CLAIM) is None


def test_verdict_cache_is_reused_only_for_the_same_question():
    llm = FakeLLM(
        {
            "status": "supported",
            "rewrite_priority": 0,
            "rationale": "根拠と一致 [2]",
            "probability": 0.9,
            "supporting_evidence": [2],
            "suggestion": None,
        }
    )
    verifier = Verifier(Settings(), llm, store=SqliteStore(":memory:"))

    def calls(**kw):
        run(verifier, **kw)
        return len(llm.calls)

    assert calls(context=CLAIM.text + "続きの文。") == 1
    # Editing what comes after the claim (the usual case while writing) costs nothing
    assert calls(context=CLAIM.text + "書き直した続きの文。") == 1
    # Text before it can change what the claim means ("this method"), so it is judged again
    assert calls(context="BERTを提案する。" + CLAIM.text) == 2
    assert calls(context="ResNetを提案する。" + CLAIM.text) == 3
    assert "ResNet" in llm.calls[-1]
    assert calls(context="BERTを提案する。" + CLAIM.text) == 3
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
            "rewrite_priority": 0,
            "rationale": "一致 [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
            "suggestion": None,
        }
    )
    light_ok.model = "haiku"
    strict_unused = FakeLLM(error=AssertionError("strict should not run for supported claims"))
    strict_unused.model = "sonnet"
    res_ok = asyncio.run(collect(Verifier(Settings(), strict_unused, light_llm=light_ok)))
    assert len(res_ok) == 1 and res_ok[0].status == "supported"
    assert len(light_ok.calls) == 1 and len(strict_unused.calls) == 0

    # Case 2: Stage-1 flags contradiction → yields fast Stage-1 result, then Stage-2 rewrite
    light_flag = FakeLLM(
        {
            "status": "contradicted",
            "rewrite_priority": 3,
            "rationale": "一次判定: 沸点が異なる [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
            "suggestion": None,
        }
    )
    light_flag.model = "haiku"
    strict_fix = FakeLLM(
        {
            "status": "contradicted",
            "rewrite_priority": 3,
            "rationale": "精密判定: 水は1気圧で100度で沸騰する [2]",
            "probability": 0.5,
            "supporting_evidence": [2],
            "suggestion": "水は100度で沸騰する [@a2020]。",
        }
    )
    strict_fix.model = "sonnet"
    cascade = Verifier(Settings(), strict_fix, light_llm=light_flag, store=store)
    streamed = asyncio.run(collect(cascade))
    assert len(streamed) == 2
    assert streamed[0].suggestion is None
    assert streamed[1].suggestion == "水は100度で沸騰する [@a2020]。"
    assert len(light_flag.calls) == 1 and len(strict_fix.calls) == 1

    # Re-checking the same claim hits strict cache directly (0 calls to light or strict!)
    cached_stream = asyncio.run(collect(cascade))
    assert len(cached_stream) == 1
    assert cached_stream[0].suggestion == "水は100度で沸騰する [@a2020]。"
    assert len(light_flag.calls) == 1 and len(strict_fix.calls) == 1


def test_probability_is_clamped_to_status_and_none_when_unverified():
    def verdict(status, prob):
        return {
            "status": status,
            "rationale": "r",
            "probability": prob,
            "rewrite_priority": 1,
            "supporting_evidence": [],
            "suggestion": None,
        }

    def prob(status, p):
        return run(Verifier(Settings(), FakeLLM(verdict(status, p)))).probability

    # contradicted at 0.95 is clamped down (the model wrote a number inconsistent with its verdict)
    assert prob("contradicted", 0.95) == 0.4
    assert prob("supported", 0.2) == 0.6 and prob("supported", 0.93) == 0.93
    assert prob("partially_supported", 1.0) == 0.59  # never shown as "おおむね確か"
    assert prob("unverified", 0.5) is None
    assert run(Verifier(Settings(), FakeLLM()), evidence=[]).probability is None


def test_context_keeps_the_nearest_text_of_a_huge_paragraph():
    before = "遠い文。" * 1000 + "直前の文。"
    c = Claim(id="c", segment_hash="h", start=len(before), end=len(before) + 4, text="主張だ。")
    context = verifier_module.preceding_context(c, before + c.text)
    assert len(context) <= verifier_module.MAX_CONTEXT_CHARS and context.endswith("直前の文。")
