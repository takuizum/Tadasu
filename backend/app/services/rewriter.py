"""Rewrite one sentence so that it agrees with the evidence, when the user asks for it.

Separate from the verdict (services/verifier.py): most sentences need no rewrite, so writing one
with every verdict cost time and money for nothing, and small models wrote worse rewrites when
they had to judge at the same time. Uses the strict model when there is one.

The NLI model (services/nli.py) is not used to check rewrites: in the evaluation it doubted only
correct ones. The user reads the rewrite before applying it.
"""

from __future__ import annotations

import logging
import re

from pydantic import BaseModel, Field

from app.schemas import Evidence, SuggestRequest, SuggestResponse
from app.services.claim_extractor import extract_citation_keys
from app.services.llm import describe_llm_error
from app.services.verifier import Verifier, build_cache_key

log = logging.getLogger(__name__)


class RewriteOutput(BaseModel):
    suggestion: str | None = Field(description="The corrected sentence only, or null")


SYSTEM_PROMPT = """\
あなたは学術文章の編集者です。根拠と食い違う一文を、根拠に合うように直します。

規則:
- 食い違っている語句だけを置き換える。それ以外の語・語順・文体・文末の句点は、元の文のまま残す。
- 根拠が正しい値や向きを述べていれば、それに置き換える。「〜ではない」と打ち消すだけの文は、根拠から正しい内容が分からないときだけにする。
- 元の文と同じ対象（薬・モデル・集団など）についての根拠だけを使う。別の対象の値を持ち込まない。
- 根拠に書かれていないことを加えない。注釈、括弧書きの説明、根拠の番号も加えない。
- 元の文にある引用（[@key] や \\cite{key}）はそのまま残し、新しい引用は作らない。
- 元の文と同じ言語で書く。
- 根拠だけでは正しく直せないときは null にする。

例:
元の文: 夜間の照明は渡り鳥の衝突を減らす [@Mori2018-aa]。
食い違い: 主張は「減る」、根拠[1]は「有意に増えた」で、向きが逆。
根拠 [1]: Artificial light at night significantly increased the number of collisions of migratory birds with buildings.
suggestion: "夜間の照明は渡り鳥の衝突を増やす [@Mori2018-aa]。"
"""


def build_prompt(text: str, rationale: str, evidence: list[Evidence]) -> str:
    # Same order as displayed, so the "[1]" in the rationale means the same item here
    sources = "\n\n".join(f"[{i}] {e.title}\n{e.snippet}" for i, e in enumerate(evidence, 1))
    return f"## 元の文\n{text}\n\n## 食い違い\n{rationale}\n\n## 根拠\n{sources}"


# A citation group plus the whitespace before it: Pandoc [@a; @b] or LaTeX \\cite{a,b}
_CITATION_GROUP_RE = re.compile(
    r"\s*(?:\[[^\]]*@[^\]]*\]|\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{[^}]*\})"
)
_SENTENCE_END = "。．.!?！？"


def clean_suggestion(suggestion: str | None, original: str) -> str | None:
    """Make an LLM rewrite safe to apply, or return None.

    - Made-up citations ([@1], [@key]) are removed: never a reference the author did not write.
    - The author's citations and closing punctuation are put back if the model dropped them.
    """
    original = original.strip()
    s = (suggestion or "").strip()
    if not s or ("→" in s and "→" not in original):  # "old → new" instead of just the new sentence
        return None
    allowed = set(extract_citation_keys(original))

    def drop_invented(m: re.Match[str]) -> str:
        return m.group() if set(extract_citation_keys(m.group())) <= allowed else ""

    s = _CITATION_GROUP_RE.sub(drop_invented, s).strip()
    s = re.sub(r"\s+([。．.,，、])", r"\1", s)  # space left before punctuation
    if not s:
        return None
    end = original[-1] if original[-1] in _SENTENCE_END else ""
    if end and s[-1] not in _SENTENCE_END:
        s += end
    kept = set(extract_citation_keys(s))
    for m in _CITATION_GROUP_RE.finditer(original):
        if not set(extract_citation_keys(m.group())) <= kept:
            body = s.rstrip(_SENTENCE_END)
            s = body + m.group() + s[len(body) :]
            kept |= set(extract_citation_keys(m.group()))
    return None if s == original else s


class Rewriter:
    """Shares the verifier's models, so that both follow the same settings."""

    def __init__(self, verifier: Verifier) -> None:
        self.settings = verifier.settings
        self.store = verifier.store
        strict = verifier.llm is not None
        self.llm = verifier.llm or verifier.light_llm
        self.tag = verifier.strict_tag if strict else verifier.light_tag
        s = self.settings
        self.provider = s.strict_llm_provider if strict else s.light_llm_provider
        self.model = s.strict_llm_model if strict else s.light_llm_model

    async def suggest(self, req: SuggestRequest) -> SuggestResponse:
        if self.llm is None:
            return SuggestResponse(message="照合に使う LLM が設定されていません。")
        prompt = build_prompt(req.text, req.rationale, req.evidence)
        key = build_cache_key(self.tag, prompt, SYSTEM_PROMPT, RewriteOutput)
        cached = self.store.get_cached_verdict(key) if self.store else None
        if cached is not None:
            output = RewriteOutput.model_validate_json(cached)
        else:
            try:
                output = await self.llm.generate(SYSTEM_PROMPT, prompt, RewriteOutput)
            except Exception as e:
                log.warning("rewrite failed: %s", e)
                s = self.settings
                return SuggestResponse(
                    message=describe_llm_error(
                        e, self.provider, self.model, s.ollama_base_url, s.llm_timeout_seconds
                    )
                )
            if self.store:
                self.store.set_cached_verdict(key, output.model_dump_json())
        suggestion = clean_suggestion(output.suggestion, req.text)
        if suggestion is None:
            return SuggestResponse(
                message="この根拠からは修正案を作れませんでした。根拠を読んで直してください。"
            )
        return SuggestResponse(suggestion=suggestion)
