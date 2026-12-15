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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run import Case, load_cases, print_verdicts, run_verifier  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db.sqlite_store import PaperMeta, SqliteStore  # noqa: E402
from app.schemas import Evidence  # noqa: E402
from app.services.embeddings import make_vector_index  # noqa: E402
from app.services.reranker import FastEmbedReranker  # noqa: E402
from app.services.retriever import Retriever  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402


def build_index(cases: list[Case]) -> SqliteStore:
    store = SqliteStore(":memory:")
    passages = sorted({(p["title"], p["text"]) for c in cases for p in c.passages})
    for i, (title, text) in enumerate(passages):
        store.upsert_paper(PaperMeta(path=f"{i}.pdf", title=title), [(1, text)])
    return store


def report_search(name: str, cases: list[Case], found: dict[str, list[Evidence]]) -> None:
    missing, total = [], 0
    for c in cases:
        relevant = {p["text"] for p in c.passages if p["relevant"]}
        if relevant:
            total += 1
            if not relevant & {e.snippet for e in found[c.id]}:
                missing.append(c.id)
    mean = sum(map(len, found.values())) / len(cases)
    print(f"| {name} | {total - len(missing)}/{total} | {mean:.1f} | {' '.join(missing)} |")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", help="provider:model, e.g. ollama:qwen3:4b-instruct")
    ap.add_argument("--reranker", default="jinaai/jina-reranker-v2-base-multilingual")
    ap.add_argument("--rows", action="store_true", help="print per-case verdicts to stderr")
    args = ap.parse_args()

    settings = Settings(search_provider="none")
    cases = load_cases()
    store = build_index(cases)
    vectors = make_vector_index(store, settings)
    if vectors is None:
        sys.exit("EMBEDDING_MODEL が空です。埋め込みモデルを設定してください。")
    await vectors.backfill()
    reranker = FastEmbedReranker(args.reranker, settings.reranker_cache_dir)

    print("| 検索 | 正しい根拠が見つかる | 根拠の平均件数 | 見つからない例 |\n|---|---|---|---|")
    results: dict[str, dict[str, list[Evidence]]] = {}
    for name, retriever in (
        ("全文検索のみ", Retriever(store, settings)),
        ("全文＋ベクトル（既定）", Retriever(store, settings, vectors)),
        ("全文＋ベクトル＋リランカー", Retriever(store, settings, vectors, reranker)),
    ):
        found = {c.id: await retriever.retrieve(c.to_claim()) for c in cases}
        results[name] = found
        report_search(name, cases, found)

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
