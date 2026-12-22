"""How many tokens one sentence costs, for each step that calls the LLM.

    uv run python eval/tokens.py                       # qwen3:4b-instruct on Ollama
    uv run python eval/tokens.py --model qwen3.5:27b

Every case of cases.jsonl goes through the app's own search (passages of a real chunk's
length, as `retrieval.py --long`) and prompts. Input is counted with the model family's
tokenizer (Ollama does not count a prompt prefix it has cached); output is what the model
actually wrote. The index is tiny, so the evidence per sentence is fewer than in a real
library: the table gives the cost of the instructions and of one passage, and the totals
for the default cap. Results are in eval/README.md.
Needs Ollama with the model and the embedding model.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
from pathlib import Path

import httpx
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nli import chunk  # noqa: E402
from run import load_cases  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db.sqlite_store import PaperMeta, SqliteStore  # noqa: E402
from app.schemas import CitationSearchRequest, Evidence  # noqa: E402
from app.services import rewriter  # noqa: E402
from app.services.citation_finder import CitationFinder  # noqa: E402
from app.services.embeddings import make_vector_index  # noqa: E402
from app.services.indexer import CHUNK_CHARS  # noqa: E402
from app.services.llm import OllamaLLM  # noqa: E402
from app.services.retriever import Retriever  # noqa: E402
from app.services.verifier import SYSTEM_PROMPT, Verifier, build_prompt  # noqa: E402

# The tokenizer is the same across the Qwen3 family
TOKENIZER = ("Qwen/Qwen3-4B", "tokenizer.json")


class Counting:
    """An Ollama client that keeps the length of every prompt and answer."""

    def __init__(self, model: str, settings: Settings, tokenizer: Tokenizer) -> None:
        self.calls: list[tuple[int, int]] = []  # (input, output) tokens
        self.tokenizer = tokenizer
        client = httpx.AsyncClient(
            base_url=settings.ollama_base_url,
            timeout=settings.llm_timeout_seconds,
            event_hooks={"response": [self._read]},
        )
        self.llm = OllamaLLM(model, client, settings.ollama_num_ctx)
        self._pending: int | None = None

    def count(self, text: str) -> int:
        return len(self.tokenizer.encode(text).ids)

    async def _read(self, response: httpx.Response) -> None:
        await response.aread()
        if response.is_success and self._pending is not None:
            self.calls.append((self._pending, int(response.json().get("eval_count", 0))))

    async def generate(self, system, prompt, output):
        self._pending = self.count(system) + self.count(prompt)
        return await self.llm.generate(system, prompt, output)


def summary(name: str, calls: list[tuple[int, int]], sentences: int) -> None:
    if not calls:
        print(f"| {name} | 0 | - | - | - |")
        return
    inputs, outputs = zip(*calls, strict=True)
    print(
        f"| {name} | {len(calls) / sentences:.1f} | {statistics.mean(inputs):,.0f} "
        f"| {statistics.mean(outputs):,.0f} | {sum(inputs) / sentences:,.0f} + "
        f"{sum(outputs) / sentences:,.0f} |"
    )


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:4b-instruct")
    ap.add_argument("--limit", type=int, default=0, help="only the first N cases")
    args = ap.parse_args()

    settings = Settings(_env_file=None, search_provider="none")
    tokenizer = Tokenizer.from_file(hf_hub_download(*TOKENIZER))
    cases = load_cases()[: args.limit or None]
    # As retrieval.build_index(long=True), with citation keys for the citation search
    store = SqliteStore(":memory:")
    passages = sorted({(p["title"], p["text"]) for c in cases for p in c.passages})
    for i, (title, text) in enumerate(passages):
        meta = PaperMeta(path=f"{i}.pdf", title=title, citation_key=f"p{i}")
        store.upsert_paper(meta, [(1, chunk(text, i))])
    vectors = make_vector_index(store, settings)
    if vectors is None:
        sys.exit("EMBEDDING_MODEL が空です。")
    await vectors.backfill()
    retriever = Retriever(store, settings, vectors)

    # Instructions and one passage, on their own
    claim0 = cases[0].to_claim()
    count = Counting(args.model, settings, tokenizer).count
    base = count(SYSTEM_PROMPT) + count(build_prompt(claim0, [], None))
    # A passage as the indexer cuts it (CHUNK_CHARS), in English and in Japanese
    texts = [p["text"] for c in load_cases() for p in c.passages]
    print(f"指示文と文: {base:,} トークン（{args.model} の数え方）")
    cap = settings.max_evidence
    for lang, pick in (("英語", str.isascii), ("日本語", lambda t: not t.isascii())):
        snippet = " ".join(t for t in texts if pick(t))[:CHUNK_CHARS]
        evidence = Evidence(source="local", title="T", snippet=snippet)
        one = count(build_prompt(claim0, [evidence], None)) - count(build_prompt(claim0, [], None))
        print(
            f"{lang}の根拠1件（{CHUNK_CHARS}字）: {one:,} トークン → "
            f"根拠5件で {base + 5 * one:,}、上限の{cap}件で {base + cap * one:,}"
        )
    print()

    verify = Counting(args.model, settings, tokenizer)
    verifier = Verifier(settings, llm=verify)
    rewrite = Counting(args.model, settings, tokenizer)
    flagged = []
    for c in cases:
        claim = c.to_claim()
        evidence = await retriever.retrieve(claim)
        result = await verifier.verify(claim, evidence, None)
        if result.status in ("contradicted", "partially_supported") and result.rationale:
            flagged.append((c.claim, result.rationale, result.evidence[: result.used_evidence]))
    for text, rationale, used in flagged:
        await rewrite.generate(
            rewriter.SYSTEM_PROMPT,
            rewriter.build_prompt(text, rationale, used),
            rewriter.RewriteOutput,
        )

    cite = Counting(args.model, settings, tokenizer)
    finder = CitationFinder(retriever, Verifier(settings, llm=cite), settings.max_concurrent_claims)
    for c in cases:
        await finder.find(CitationSearchRequest(text=c.claim))

    n = len(cases)
    print(
        f"| 工程（{n} 文） | 1文あたりの呼び出し | 1回の入力 | 1回の出力 | 1文あたり（入力＋出力） |\n"
        "|---|---|---|---|---|"
    )
    summary("照合", verify.calls, n)
    summary("修正案（ボタンを押した文だけ）", rewrite.calls, len(flagged) or 1)
    summary("引用候補（ボタンか「自動で探す」）", cite.calls, n)
    mean_evidence = statistics.mean(
        len(e) for e in [await retriever.retrieve(c.to_claim()) for c in cases]
    )
    print(f"\n根拠の平均件数（この小さな索引）: {mean_evidence:.1f}")


if __name__ == "__main__":
    asyncio.run(main())
