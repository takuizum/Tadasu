"""Judge a claim against retrieved evidence and propose a rewrite, using LLM(s) + SQLite cache.

Without a configured model (STRICT_LLM_MODEL / LIGHT_LLM_MODEL), or when no evidence was found,
no LLM call is made and the claim is returned as UNVERIFIED.

When both LIGHT_LLM_MODEL and STRICT_LLM_MODEL are configured (and differ), verification runs as a
two-stage cascade:
  1. Stage 1 (light_llm): fast primary check. `supported` / `unverified` (priority <= 1) finish
     immediately without calling the strict model.
  2. Stage 2 (strict_llm): only claims flagged by Stage 1 (`partially_supported` / `contradicted`
     or priority >= 2) are sent to the strict model for high-precision rewrite generation,
     yielding Stage 1 immediately and Stage 2 once ready over SSE.

Successful verdicts are cached in SQLite, keyed by everything the LLM was given (see
`build_cache_key`). The context sent with a claim is only the text before it in its paragraph, so
editing a sentence re-checks that sentence and the ones after it, not the ones before.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel, Field

from app.config import Settings
from app.db.sqlite_store import SqliteStore
from app.schemas import Claim, Evidence, VerificationResult, VerificationStatus
from app.services.claim_extractor import extract_citation_keys
from app.services.llm import StructuredLLM, describe_llm_error, make_llm

log = logging.getLogger(__name__)


class VerdictOutput(BaseModel):
    """Structured output the strict LLM must return. Keep flat (see services/llm.py).

    Every field is required (no defaults): small models silently omit optional fields,
    which dropped rewrite suggestions entirely with qwen3:4b.
    """

    status: Literal["supported", "partially_supported", "contradicted", "unverified"]
    rationale: str
    # After the rationale on purpose: the model reasons first, then commits to a number
    probability: float = Field(
        ge=0, le=1, description="Probability (0-1) that the claim is true, given the evidence"
    )
    rewrite_priority: int = Field(ge=0, le=3)
    supporting_evidence: list[int] = Field(
        description="1-based numbers of the evidence items relied on"
    )
    suggestion: str | None = Field(
        description="Minimal rewrite of the claim; null only when rewrite_priority is 0"
    )


SYSTEM_PROMPT = """\
あなたは学術文章のファクトチェッカーです。執筆中の文章の一文（主張）を、与えられた根拠資料だけに基づいて検証します。

判定（status）:
- supported: 根拠が主張を明確に支持している
- partially_supported: 一部のみ支持される、または数値・範囲・条件・因果の強さが根拠とずれている
- contradicted: 根拠が主張と矛盾している
- unverified: 根拠が主張と無関係、または根拠から判断できない

主張が正しい確率（probability、0〜1）: 根拠から見て主張が正しいと思われる確率。目安:
- 0.9 以上: 根拠が主張とほぼ同じ内容をはっきり述べている
- 0.7〜0.9: 根拠から強く支持されるが、表現・条件・範囲に小さな差がある
- 0.4〜0.6: 一部だけ支持される、または根拠が間接的
- 0.1〜0.4: 根拠と食い違う点がある
- 0.1 未満: 根拠と明確に矛盾する
unverified の場合は 0.5 とする。

書き直し推奨度（rewrite_priority）:
- 0: 修正不要
- 1: 軽微（表現の明確化、出典の追加など）
- 2: 推奨（不正確・誇張された部分がある）
- 3: 強く推奨（根拠と矛盾する誤りがある）

規則:
- 判定は根拠資料の内容のみに基づくこと。自分の知識で補って supported にしてはいけない。
- 根拠が主張と無関係なら unverified とし、推奨度は 1 にする（出典の追加を促す）。
- rationale は日本語で1〜2文。依拠した根拠を [番号] で示す。
- supporting_evidence には判定に使った根拠の番号（1始まり）を入れる。
- suggestion は rewrite_priority が 1 以上のときだけ書く。rewrite_priority が 0 なら null。
- suggestion は元の主張をそのまま置き換える「修正後の一文」だけを書く。矢印（→）、元の文の繰り返し、\
注釈、括弧書きの説明は書かない。
- suggestion は主張と同じ言語・文体で、最小限の修正にとどめる。根拠にない新しい事実を書き加えない。
- 元の主張にある引用記法（[@key] や \\cite{key}）はそのまま残す。新しい引用キーを作らない\
（[@2] や [@key] のような根拠番号・仮のキーは禁止）。
- unverified の場合は断定を弱める表現にするか、null にする。
- 根拠資料が英語で主張が日本語の場合も、意味・数値・条件を正確に突き合わせて判定し、suggestion は主張と同じ日本語で書くこと。

判定例（Few-shot）:

例1（日英照合・裏付けあり）
主張: Transformerは再帰や畳み込みを排し、注意機構のみに基づくアーキテクチャとして提案された [@Vaswani2017-ab]。
根拠 [1] (ローカル論文 @Vaswani2017-ab): We propose a new simple network architecture, the Transformer, based solely on attention mechanisms, dispensing with recurrence and convolutions entirely.
出力:
- status: "supported"
- rationale: "根拠[1]にて、Transformerは再帰と畳み込みを完全に排し注意機構のみに基づくアーキテクチャとして提案されている。"
- probability: 0.97
- rewrite_priority: 0
- supporting_evidence: [1]
- suggestion: null

例2（数値・条件のズレ・矛盾または一部裏付け）
主張: TransformerはWMT 2014英独翻訳タスクで41.8 BLEUを達成した [@Vaswani2017-ab]。
根拠 [1] (ローカル論文 @Vaswani2017-ab): On the WMT 2014 English-to-German translation task, the big Transformer model achieves 28.4 BLEU. On the WMT 2014 English-to-French translation task, our model establishes a new single-model state-of-the-art BLEU score of 41.8.
出力:
- status: "contradicted"
- rationale: "根拠[1]によれば、41.8 BLEUは英仏翻訳タスクのスコアであり、英独翻訳タスクのスコアは28.4 BLEUである。"
- probability: 0.05
- rewrite_priority: 3
- supporting_evidence: [1]
- suggestion: "TransformerはWMT 2014英独翻訳タスクで28.4 BLEU（英仏翻訳タスクで41.8 BLEU）を達成した [@Vaswani2017-ab]。"

例3（根拠と無関係）
主張: 学習率はウォームアップ期間後にステップ数の平方根に反比例して減衰させた。
根拠 [1] (ローカル論文): Batch normalization reduces internal covariate shift in deep networks.
出力:
- status: "unverified"
- rationale: "提示された根拠[1]はバッチ正規化に関する記述であり、学習率スケジュールの裏付けが含まれていない。"
- probability: 0.5
- rewrite_priority: 1
- supporting_evidence: []
- suggestion: null
"""


def build_prompt(claim: Claim, evidence: list[Evidence], context: str | None) -> str:
    parts = []
    if context and context.strip() != claim.text.strip():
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


def clean_suggestion(suggestion: str | None, claim: Claim) -> str | None:
    """Make an LLM rewrite safe to apply, or return None.

    Small models often append made-up citations ([@1], [@key]); those citation groups are
    removed so the rewrite never inserts a reference the author did not write.
    """
    s = (suggestion or "").strip()
    if not s or "→" in s:  # "old → new" instead of just the new sentence
        return None
    allowed = set(claim.citation_keys)

    def drop_invented(m: re.Match[str]) -> str:
        return m.group() if set(extract_citation_keys(m.group())) <= allowed else ""

    s = _CITATION_GROUP_RE.sub(drop_invented, s).strip()
    s = re.sub(r"\s+([。．.,，、])", r"\1", s)  # space left before punctuation
    if not s or s == claim.text.strip():
        return None
    return s


# A citation group plus the whitespace before it: Pandoc [@a; @b] or LaTeX \cite{a,b}
_CITATION_GROUP_RE = re.compile(
    r"\s*(?:\[[^\]]*@[^\]]*\]|\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{[^}]*\})"
)


def _model_tag(provider: str, model: str | None, llm: StructuredLLM | None) -> str:
    if model:
        return f"{provider}:{model}"
    return f"custom:{getattr(llm, 'model', type(llm).__name__)}"


def preceding_context(claim: Claim, paragraph: str | None) -> str | None:
    """Text before the claim in its paragraph: what words like "this method" refer to."""
    if not paragraph:
        return None
    start = claim.start
    if paragraph[start : start + len(claim.text)] != claim.text:  # manual span: offset differs
        start = paragraph.find(claim.text)
    return paragraph[:start].strip() or None if start >= 0 else paragraph


def build_cache_key(model_tag: str, prompt: str) -> str:
    """Hash of the full LLM input, so a verdict is reused only for an identical question."""
    raw = json.dumps(
        [model_tag, SYSTEM_PROMPT, VerdictOutput.model_json_schema(), prompt], ensure_ascii=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _needs_strict_escalation(verdict: VerdictOutput) -> bool:
    return (
        verdict.status in ("contradicted", "partially_supported") or verdict.rewrite_priority >= 2
    )


# probability must agree with status; the LLM's number is clamped into these ranges.
# Thresholds match the 4 display levels (frontend lib/confidence.ts: 0.8 / 0.6 / 0.4).
PROBABILITY_RANGE: dict[str, tuple[float, float]] = {
    "supported": (0.6, 0.99),
    # Capped below level 2 ("おおむね確か"): a claim with a wrong part (e.g. a wrong number in
    # an otherwise correct sentence) must not be highlighted as nearly correct.
    "partially_supported": (0.3, 0.59),
    "contradicted": (0.01, 0.4),
}


def consistent_probability(status: str, probability: float) -> float | None:
    """None for unverified: "no idea" must not be shown as a 50% estimate."""
    if status not in PROBABILITY_RANGE:
        return None
    lo, hi = PROBABILITY_RANGE[status]
    return round(min(max(probability, lo), hi), 2)


class Verifier:
    def __init__(
        self,
        settings: Settings,
        llm: StructuredLLM | None = None,
        *,
        light_llm: StructuredLLM | None = None,
        store: SqliteStore | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.llm = llm or make_llm(
            settings.strict_llm_provider, settings.strict_llm_model, settings
        )
        self.strict_tag = _model_tag(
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
        self.light_tag = _model_tag(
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

    async def verify_stream(
        self, claim: Claim, evidence: list[Evidence], context: str | None = None
    ) -> AsyncIterator[VerificationResult]:
        if not evidence:
            yield self._unverified(
                claim, evidence, "根拠が見つかりませんでした。出典の追加を検討してください。"
            )
            return
        if self.llm is None and self.light_llm is None:
            yield self._unverified(
                claim,
                evidence,
                f"{len(evidence)} 件の候補根拠を取得しました（LLM照合は未設定）。",
                0,
            )
            return

        prompt = build_prompt(claim, evidence, preceding_context(claim, context))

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
                yield light_res
                if not _needs_strict_escalation(light_verdict):
                    return
                # Escalate flagged claim to strict LLM for precision rewrite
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
            yield self._unverified(claim, evidence, msg, 0, error=msg)
            return
        yield self._to_result(claim, evidence, verdict)

    async def verify(
        self, claim: Claim, evidence: list[Evidence], context: str | None = None
    ) -> VerificationResult:
        last: VerificationResult | None = None
        async for res in self.verify_stream(claim, evidence, context):
            last = res
        assert last is not None
        return last

    @staticmethod
    def _unverified(
        claim: Claim,
        evidence: list[Evidence],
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
        ordered = [evidence[i] for i in used] + [
            ev for i, ev in enumerate(evidence) if i not in set(used)
        ]
        suggestion = clean_suggestion(verdict.suggestion, claim)
        if verdict.rewrite_priority == 0:
            suggestion = None
        return VerificationResult(
            claim=claim,
            status=VerificationStatus(verdict.status),
            rewrite_priority=verdict.rewrite_priority,
            rationale=verdict.rationale.strip(),
            probability=consistent_probability(verdict.status, verdict.probability),
            evidence=ordered,
            suggestion=suggestion,
        )
