"""Judge a claim against retrieved evidence, using LLM(s) + SQLite cache.

Without a configured model (STRICT_LLM_MODEL / LIGHT_LLM_MODEL), or when no evidence was found,
no LLM call is made and the claim is returned as UNVERIFIED.

When both LIGHT_LLM_MODEL and STRICT_LLM_MODEL are configured (and differ), verification runs as a
two-stage cascade:
  1. Stage 1 (light_llm): fast primary check. `supported` / `unverified` finish
     immediately without calling the strict model.
  2. Stage 2 (strict_llm): only claims flagged by Stage 1 (`partially_supported` / `contradicted`)
     are judged again by the strict model, yielding Stage 1 immediately and Stage 2 once ready over SSE.

With NLI_CHECK on, a small NLI model re-reads every "supported" verdict (services/nli.py). When
it disagrees, the claim goes to the strict model as if flagged by Stage 1; with no second
model left to ask, the result is marked `needs_review`.

A claim that cites a paper and is judged "unverified" against that paper is also marked
`needs_review` (and goes to the strict model): "the cited paper does not say this" is for the
author to check, unlike "nothing relevant was found" for a claim without a citation.

Successful verdicts are cached in SQLite, keyed by everything the LLM was given (see
`build_cache_key`). The context sent with a claim is only the sentence before it, so editing a
sentence re-checks that sentence and the next one, not the rest of the paragraph.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import Claim, Evidence, VerificationResult, VerificationStatus
from app.services.llm import StructuredLLM, describe_llm_error, make_llm
from app.services.nli import ContradictionChecker
from app.services.retriever import query_text

log = logging.getLogger(__name__)


class VerdictOutput(BaseModel):
    """Structured output the LLM must return. Keep flat (see services/llm.py).

    Every field is required (no defaults): small models silently omit optional fields.
    Short on purpose: writing the answer is most of the time a verdict takes. The rewrite is a
    separate question, asked only when the user wants one (services/rewriter.py).
    """

    # The order is the order the model writes in: it compares both sides first, then commits
    # to a verdict and, last, a number. Ollama ignores the declared order and writes the keys
    # alphabetically, so the JSON names must sort in this order too (test_verifier checks it);
    # hence the alias. Without it the number came first, before any comparison.
    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    rationale: str
    status: Literal["supported", "partially_supported", "contradicted", "unverified"]
    supporting_evidence: list[int] = Field(
        description="1-based numbers of the evidence items relied on"
    )
    probability: float = Field(
        alias="truth_probability",
        ge=0,
        le=1,
        description="Probability (0-1) that the claim is true, given the evidence",
    )


# Follows from the status, so the model is not asked for it
REWRITE_PRIORITY = {"supported": 0, "unverified": 1, "partially_supported": 2, "contradicted": 3}


SYSTEM_PROMPT = """\
あなたは学術文章のファクトチェッカーです。執筆中の文章の一文（主張）を、与えられた根拠資料だけに基づいて検証します。

判定（status）:
- supported: 根拠が主張を明確に支持している
- partially_supported: 一部のみ支持される、または数値・範囲・条件・因果の強さが根拠とずれている
- contradicted: 根拠が主張と矛盾している
- unverified: 根拠が主張と無関係、または根拠から判断できない

主張が正しい確率（truth_probability、0〜1）: 根拠から見て主張が正しいと思われる確率。目安:
- 0.9 以上: 根拠が主張とほぼ同じ内容をはっきり述べている
- 0.7〜0.9: 根拠から強く支持されるが、表現・条件・範囲に小さな差がある
- 0.4〜0.6: 一部だけ支持される、または根拠が間接的
- 0.1〜0.4: 根拠と食い違う点がある
- 0.1 未満: 根拠と明確に矛盾する
unverified の場合は 0.5 とする。

規則:
- 判定は根拠資料の内容のみに基づくこと。自分の知識で補って supported にしてはいけない。
- 根拠が主張と無関係なら unverified とする。
- rationale は日本語で1文（80字以内）。「主張は…、根拠[番号]は…」と両方の言い分を並べ、同じか違うかで結ぶ。向き（増減・肯定否定）、どちらがどちらか、数値、範囲、条件を比べる。
- supporting_evidence には判定に使った根拠の番号（1始まり）を入れる。
- 根拠資料が英語で主張が日本語の場合も、意味・数値・条件を正確に突き合わせて判定する。

判定例（Few-shot）:

例1（日英照合・裏付けあり）
主張: 夜間の照明は渡り鳥の衝突を増やす [@Mori2018-aa]。
根拠 [1] (ローカル論文 @Mori2018-aa): Artificial light at night significantly increased the number of collisions of migratory birds with buildings.
出力:
- rationale: "主張は衝突が「増える」、根拠[1]も「有意に増えた」で、同じ。"
- status: "supported"
- supporting_evidence: [1]
- truth_probability: 0.97

例2（向きが逆・矛盾）
主張: 夜間の照明は渡り鳥の衝突を減らす [@Mori2018-aa]。
根拠 [1] (ローカル論文 @Mori2018-aa): Artificial light at night significantly increased the number of collisions of migratory birds with buildings.
出力:
- rationale: "主張は衝突が「減る」、根拠[1]は「有意に増えた」で、向きが逆。"
- status: "contradicted"
- supporting_evidence: [1]
- truth_probability: 0.03

例3（根拠と無関係）
主張: 学習率はウォームアップ期間後にステップ数の平方根に反比例して減衰させた。
根拠 [1] (ローカル論文): Batch normalization reduces internal covariate shift in deep networks.
出力:
- rationale: "主張は学習率の減衰の話、根拠[1]はバッチ正規化の話で、比べられる記述がない。"
- status: "unverified"
- supporting_evidence: []
- truth_probability: 0.5
"""


def build_prompt(claim: Claim, evidence: list[Evidence], context: str | None) -> str:
    parts = []
    if context:
        parts.append(f"## 直前の文脈（参考）\n{context.strip()}")
    parts.append(f"## 検証する主張\n{claim.text}")
    if claim.citation_keys:
        parts.append("## 主張が引用している文献キー\n" + ", ".join(claim.citation_keys))
    lines = []
    for i, ev in enumerate(evidence, start=1):
        origin = "ローカル論文" if ev.source == "local" else "Web"
        key = f" @{ev.citation_key}" if ev.citation_key else ""
        lines.append(f"[{i}] ({origin}{key}) {ev.title}\n{ev.snippet}")
    parts.append("## 根拠資料\n" + "\n\n".join(lines))
    return "\n\n".join(parts)


def model_tag_of(provider: str, model: str | None, llm: StructuredLLM | None) -> str:
    if model:
        return f"{provider}:{model}"
    return f"custom:{getattr(llm, 'model', type(llm).__name__)}"


def build_cache_key(
    model_tag: str,
    prompt: str,
    system: str = SYSTEM_PROMPT,
    output: type[BaseModel] = VerdictOutput,
) -> str:
    """Hash of the full LLM input, so an answer is reused only for an identical question."""
    raw = json.dumps([model_tag, system, output.model_json_schema(), prompt], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _needs_strict_escalation(verdict: VerdictOutput) -> bool:
    return verdict.status in ("contradicted", "partially_supported")


# probability must agree with status; the LLM's number is clamped into these ranges.
# Thresholds match the 4 display levels (frontend lib/confidence.ts: 0.8 / 0.6 / 0.4).
PROBABILITY_RANGE: dict[str, tuple[float, float]] = {
    "supported": (0.6, 0.99),
    # Capped below level 2 ("おおむね確か"): a claim with a wrong part (e.g. a wrong number in
    # an otherwise correct sentence) must not be highlighted as nearly correct.
    "partially_supported": (0.3, 0.59),
    # Below level 3 ("不確か"): small models often answer with their confidence in the verdict
    # (0.99), and the clamped number must still be shown as "疑わしい"
    "contradicted": (0.01, 0.39),
}


def consistent_probability(status: str, probability: float) -> float | None:
    """None for unverified: "no idea" must not be shown as a 50% estimate."""
    if status not in PROBABILITY_RANGE:
        return None
    lo, hi = PROBABILITY_RANGE[status]
    return round(min(max(probability, lo), hi), 2)


_EVIDENCE_NUMBER_RE = re.compile(r"\[(\d+)\]")


def renumber(rationale: str, order: list[int]) -> str:
    """Make "[2]" in the rationale mean the second item as displayed.

    `order`: for each displayed position, the index the evidence had in the prompt."""
    shown = {index + 1: pos + 1 for pos, index in enumerate(order)}
    return _EVIDENCE_NUMBER_RE.sub(
        lambda m: f"[{shown.get(int(m.group(1)), m.group(1))}]", rationale
    )


class Verifier:
    def __init__(
        self,
        settings: Settings,
        llm: StructuredLLM | None = None,
        *,
        light_llm: StructuredLLM | None = None,
        store: SqliteStore | None = None,
        nli: ContradictionChecker | None = None,
    ) -> None:
        self.settings = settings
        self.nli = nli
        self.store = store
        self.llm = llm or make_llm(
            settings.strict_llm_provider, settings.strict_llm_model, settings
        )
        self.strict_tag = model_tag_of(
            settings.strict_llm_provider, settings.strict_llm_model, self.llm
        )
        same_model = (
            llm is None
            and light_llm is None
            and settings.light_llm_model
            and settings.strict_llm_model
            and settings.light_llm_provider == settings.strict_llm_provider
            and settings.light_llm_model == settings.strict_llm_model
        )
        self.light_llm = (
            None
            if same_model
            else (
                light_llm
                or make_llm(settings.light_llm_provider, settings.light_llm_model, settings)
            )
        )
        self.light_tag = model_tag_of(
            settings.light_llm_provider, settings.light_llm_model, self.light_llm
        )

    async def _call_or_cached(
        self,
        llm: StructuredLLM,
        model_tag: str,
        prompt: str,
    ) -> VerdictOutput:
        cache_key = build_cache_key(model_tag, prompt) if self.store else None
        if self.store and cache_key:
            cached = self.store.get_cached_verdict(cache_key)
            if cached is not None:
                return VerdictOutput.model_validate_json(cached)
        verdict = await llm.generate(SYSTEM_PROMPT, prompt, VerdictOutput)
        if self.store and cache_key:
            self.store.set_cached_verdict(cache_key, verdict.model_dump_json())
        return verdict

    async def _doubted(
        self, claim: Claim, evidence: list[Evidence], verdict: VerdictOutput
    ) -> bool:
        """Whether the NLI model disagrees with a "supported" verdict."""
        if self.nli is None or verdict.status != "supported":
            return False
        try:
            return await self.nli.doubts(query_text(claim), [ev.snippet for ev in evidence])
        except Exception as e:  # model not downloaded or broken: the verdict stands
            log.warning("NLI check failed for %s: %s", claim.id, e)
            return False

    async def verify_stream(
        self, claim: Claim, evidence: list[Evidence], context: str | None = None
    ) -> AsyncIterator[VerificationResult]:
        """`context`: the sentence before the claim (claim_extractor.previous_sentence)."""
        if not evidence:
            yield self._unverified(
                claim,
                evidence,
                "no_evidence",
                "根拠が見つかりませんでした。出典の追加を検討してください。",
            )
            return
        if self.llm is None and self.light_llm is None:
            yield self._unverified(
                claim,
                evidence,
                "no_llm",
                f"{len(evidence)} 件の候補根拠を取得しました（LLM照合は未設定）。",
                0,
            )
            return

        prompt = build_prompt(claim, evidence, context)

        # Two-stage cascade when both light_llm and strict llm are configured
        if self.light_llm is not None and self.llm is not None:
            # Fast path: if strict verdict is already cached, return it immediately (0 LLM calls)
            if self.store:
                strict_key = build_cache_key(self.strict_tag, prompt)
                cached_strict = self.store.get_cached_verdict(strict_key)
                if cached_strict is not None:
                    yield self._to_result(
                        claim, evidence, VerdictOutput.model_validate_json(cached_strict)
                    )
                    return

            try:
                light_verdict = await self._call_or_cached(self.light_llm, self.light_tag, prompt)
            except Exception as e:
                log.warning("Light LLM failed for %s, falling back to strict: %s", claim.id, e)
                light_verdict = None

            if light_verdict is not None:
                light_res = self._to_result(claim, evidence, light_verdict)
                escalate = _needs_strict_escalation(light_verdict) or light_res.needs_review
                if await self._doubted(claim, evidence, light_verdict):
                    light_res.needs_review = escalate = True
                yield light_res
                if not escalate:
                    return
                # The strict model has the last word on a flagged claim
                try:
                    strict_verdict = await self._call_or_cached(self.llm, self.strict_tag, prompt)
                except Exception as e:
                    log.warning("Strict LLM escalation failed for %s: %s", claim.id, e)
                    # Keep the first-stage verdict, but say that it was not double-checked
                    msg = describe_llm_error(
                        e,
                        self.settings.strict_llm_provider,
                        self.settings.strict_llm_model,
                        self.settings.ollama_base_url,
                        self.settings.llm_timeout_seconds,
                    )
                    yield light_res.model_copy(update={"error": msg})
                    return
                yield self._to_result(claim, evidence, strict_verdict)
                return

        # Single-stage (either strict_llm alone, light_llm alone, or light_llm errored)
        use_strict = self.llm is not None
        active_llm = self.llm or self.light_llm
        active_tag = self.strict_tag if use_strict else self.light_tag
        active_provider = (
            self.settings.strict_llm_provider if use_strict else self.settings.light_llm_provider
        )
        active_model = (
            self.settings.strict_llm_model if use_strict else self.settings.light_llm_model
        )
        assert active_llm is not None
        try:
            verdict = await self._call_or_cached(active_llm, active_tag, prompt)
        except Exception as e:
            log.warning("LLM verification failed for %s: %s", claim.id, e)
            msg = describe_llm_error(
                e,
                active_provider,
                active_model,
                self.settings.ollama_base_url,
                self.settings.llm_timeout_seconds,
            )
            yield self._unverified(claim, evidence, "error", msg, 0, error=msg)
            return
        result = self._to_result(claim, evidence, verdict)
        result.needs_review = result.needs_review or await self._doubted(claim, evidence, verdict)
        yield result

    async def verify(
        self, claim: Claim, evidence: list[Evidence], context: str | None = None
    ) -> VerificationResult:
        last: VerificationResult | None = None
        async for res in self.verify_stream(claim, evidence, context):
            last = res
        assert last is not None
        return last

    def citations_not_loaded(self, claim: Claim) -> VerificationResult:
        """Other papers are no substitute: the author says where the claim comes from."""
        keys = "、".join(f"@{k}" for k in claim.citation_keys)
        cited = "見出しの下で指定した文献" if claim.section_citation else "引用している文献"
        result = self._unverified(
            claim,
            [],
            "citation_missing",
            f"{cited}（{keys}）が資料に読み込まれていないため、照合していません。"
            "「資料」タブで読み込むか、引用キーを確かめてください。",
            0,
        )
        result.missing_citations = list(claim.citation_keys)
        return result

    @staticmethod
    def _unverified(
        claim: Claim,
        evidence: list[Evidence],
        reason: Literal["no_evidence", "citation_missing", "no_llm", "error"],
        rationale: str,
        priority: int = 1,
        *,
        error: str | None = None,
    ) -> VerificationResult:
        return VerificationResult(
            claim=claim,
            status=VerificationStatus.UNVERIFIED,
            rewrite_priority=priority,
            rationale=rationale,
            unverified_reason=reason,
            evidence=evidence,
            error=error,
        )

    @staticmethod
    def _to_result(
        claim: Claim, evidence: list[Evidence], verdict: VerdictOutput
    ) -> VerificationResult:
        # Evidence the model relied on goes first; out-of-range numbers are ignored
        used = [
            i - 1 for i in dict.fromkeys(verdict.supporting_evidence) if 1 <= i <= len(evidence)
        ]
        order = used + [i for i in range(len(evidence)) if i not in used]
        return VerificationResult(
            claim=claim,
            status=VerificationStatus(verdict.status),
            rewrite_priority=REWRITE_PRIORITY[verdict.status],
            rationale=renumber(verdict.rationale.strip(), order),
            probability=consistent_probability(verdict.status, verdict.probability),
            unverified_reason="inconclusive" if verdict.status == "unverified" else None,
            # Evidence comes only from the cited papers (retriever), and they do not settle it
            needs_review=verdict.status == "unverified" and bool(claim.citation_keys),
            evidence=[evidence[i] for i in order],
            used_evidence=len(used),
        )
