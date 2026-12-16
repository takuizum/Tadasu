"""Evaluate search and verdicts together, through the app's own Retriever and Verifier.

    uv run python eval/retrieval.py                                  # search only
    uv run python eval/retrieval.py --llm ollama:qwen3:4b-instruct   # also the verdicts

`run.py` hands the verifier a fixed set of passages. Here every passage of cases.jsonl goes
into one index and each claim has to find its own evidence, as in the app. The index is tiny
compared to a real library, so "found" is an upper bound.
Needs Ollama with the embedding model (default settings: qwen3-embedding:0.6b).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nli import chunk  # noqa: E402
from run import Case, load_cases, print_verdicts, run_verifier  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db.sqlite_store import PaperMeta, SqliteStore  # noqa: E402
from app.schemas import Claim, Evidence  # noqa: E402
from app.services.embeddings import make_vector_index  # noqa: E402
from app.services.reranker import FastEmbedReranker  # noqa: E402
from app.services.retriever import Retriever  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402

CONTEXT_CASES = Path(__file__).with_name("context_cases.jsonl")


def build_index(cases: list[Case], long: bool = False) -> SqliteStore:
    store = SqliteStore(":memory:")
    passages = sorted({(p["title"], p["text"]) for c in cases for p in c.passages})
    for i, (title, text) in enumerate(passages):
        store.upsert_paper(
            PaperMeta(path=f"{i}.pdf", title=title), [(1, chunk(text, i) if long else text)]
        )
    return store


def report_search(name: str, cases: list[Case], found: dict[str, list[Evidence]]) -> None:
    missing, total = [], 0
    for c in cases:
        relevant = {p["text"] for p in c.passages if p["relevant"]}
        if relevant:
            total += 1
            if not any(r in e.snippet for r in relevant for e in found[c.id]):
                missing.append(c.id)
    mean = sum(map(len, found.values())) / len(cases)
    print(f"| {name} | {total - len(missing)}/{total} | {mean:.1f} | {' '.join(missing)} |")


async def report_context(name: str, cases: list[Case], retriever: Retriever) -> None:
    """Claims that need the sentence before them, and claims that follow another topic."""

    def claim(text: str) -> Claim:
        return Claim(id="c", segment_hash="eval", text=text, start=0, end=len(text))

    refer = [json.loads(line) for line in CONTEXT_CASES.read_text().splitlines()]
    alone = together = 0
    for r in refer:
        for before in (None, r["before"]):
            evidence = await retriever.retrieve(claim(r["claim"]), before)
            hit = any(r["target"] in e.snippet for e in evidence)
            alone += hit and before is None
            together += hit and before is not None
    answerable = [c for c in cases if any(p["relevant"] for p in c.passages)]
    changed = 0
    for i, c in enumerate(answerable):
        before = answerable[(i + 17) % len(answerable)].claim
        evidence = await retriever.retrieve(c.to_claim(), before)
        relevant = [p["text"] for p in c.passages if p["relevant"]]
        changed += any(r in e.snippet for r in relevant for e in evidence)
    print(
        f"| {name} | {alone}/{len(refer)} | {together}/{len(refer)} | {changed}/{len(answerable)} |"
    )


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", help="provider:model, e.g. ollama:qwen3:4b-instruct")
    ap.add_argument("--reranker", default="jinaai/jina-reranker-v2-base-multilingual")
    ap.add_argument("--long", action="store_true", help="passages of a real chunk's length")
    ap.add_argument("--no-reranker", action="store_true", help="skip the reranker rows")
    ap.add_argument("--rows", action="store_true", help="print per-case verdicts to stderr")
    args = ap.parse_args()

    settings = Settings(search_provider="none")
    cases = load_cases()
    store = build_index(cases, args.long)
    vectors = make_vector_index(store, settings)
    if vectors is None:
        sys.exit("EMBEDDING_MODEL が空です。埋め込みモデルを設定してください。")
    await vectors.backfill()
    reranker = FastEmbedReranker(args.reranker, settings.reranker_cache_dir)

    print("| 検索 | 正しい根拠が見つかる | 根拠の平均件数 | 見つからない例 |\n|---|---|---|---|")
    results: dict[str, dict[str, list[Evidence]]] = {}
    retrievers = {
        "全文検索のみ": Retriever(store, settings),
        "全文＋ベクトル（既定）": Retriever(store, settings, vectors),
    }
    if not args.no_reranker:
        retrievers["全文＋ベクトル＋リランカー"] = Retriever(store, settings, vectors, reranker)
    for name, retriever in retrievers.items():
        found = {c.id: await retriever.retrieve(c.to_claim()) for c in cases}
        results[name] = found
        report_search(name, cases, found)

    print(
        "\n| 検索 | 前の文に依存する主張（1文だけで検索） | 同（前の文も使う） "
        "| 前の文が別の話題の主張 |\n|---|---|---|---|"
    )
    for name, retriever in retrievers.items():
        await report_context(name, cases, retriever)

    if not args.llm:
        return
    provider, model = args.llm.split(":", 1)
    verifier = Verifier(
        settings.model_copy(
            update={
                "strict_llm_provider": provider,
                "strict_llm_model": model,
                "light_llm_model": None,
            }
        )
    )
    print(
        "\n| 検索 | 判定の正解 | ハイライトの正解 | 誤りの見逃し | 余計なハイライト "
        "| LLM 呼び出し | 秒 |\n|---|---|---|---|---|---|---|"
    )
    for name, found in results.items():
        print_verdicts(name, await run_verifier(verifier, cases, found=found), args.rows)


if __name__ == "__main__":
    asyncio.run(main())
