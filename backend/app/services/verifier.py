"""Judge a claim against retrieved evidence and propose a rewrite, using the strict LLM.

Without a configured strict model (STRICT_LLM_MODEL), or when no evidence was found, no LLM
call is made and the claim is returned as UNVERIFIED. LLM failures are per-claim: they are
reported in `rationale` instead of aborting the whole stream.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import BaseModel, Field

from app.config import Settings
from app.schemas import Claim, Evidence, VerificationResult, VerificationStatus
from app.services.claim_extractor import extract_citation_keys
from app.services.llm import StructuredLLM, make_llm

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
"""


def build_prompt(claim: Claim, evidence: list[Evidence], context: str | None) -> str:
    parts = []
    if context and context.strip() != claim.text.strip():
        parts.append(f"## 前後の文脈（参考）\n{context.strip()}")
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
    def __init__(self, settings: Settings, llm: StructuredLLM | None = None) -> None:
        self.settings = settings
        self.llm = llm or make_llm(
            settings.strict_llm_provider, settings.strict_llm_model, settings
        )

    async def verify(
        self, claim: Claim, evidence: list[Evidence], context: str | None = None
    ) -> VerificationResult:
        if not evidence:
            return self._unverified(
                claim, evidence, "根拠が見つかりませんでした。出典の追加を検討してください。"
            )
        if self.llm is None:
            return self._unverified(
                claim,
                evidence,
                f"{len(evidence)} 件の候補根拠を取得しました（LLM照合は未設定）。",
                0,
            )
        try:
            verdict = await self.llm.generate(
                SYSTEM_PROMPT, build_prompt(claim, evidence, context), VerdictOutput
            )
        except Exception as e:
            log.warning("LLM verification failed for %s: %s", claim.id, e)
            return self._unverified(claim, evidence, f"LLM照合に失敗しました: {e}", 0)
        return self._to_result(claim, evidence, verdict)

    @staticmethod
    def _unverified(
        claim: Claim, evidence: list[Evidence], rationale: str, priority: int = 1
    ) -> VerificationResult:
        return VerificationResult(
            claim=claim,
            status=VerificationStatus.UNVERIFIED,
            rewrite_priority=priority,
            rationale=rationale,
            evidence=evidence,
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
