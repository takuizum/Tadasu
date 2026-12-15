"""Compare evidence filtering with rerankers, and optionally verdicts with and without it.

    uv run python eval/run.py                                  # reranker scores only
    uv run python eval/run.py --llm ollama:qwen3:4b-instruct   # also run the verifier

Each case in cases.jsonl is a claim, candidate passages (marked relevant or not) and the
verdicts accepted as correct. The passages stand in for retrieval results, so retrieval
itself is not measured here: only "which evidence reaches the LLM" and "what it decides".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.schemas import Claim, Evidence, VerificationResult  # noqa: E402
from app.services.reranker import FastEmbedReranker  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402

CASES = Path(__file__).with_name("cases.jsonl")
THRESHOLDS = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.7]


@dataclass
class Case:
    id: str
    claim: str
    accept: list[str]
    passages: list[dict]

    @property
    def answerable(self) -> bool:
        return "unverified" not in self.accept

    def evidence(self) -> list[Evidence]:
        return [
            Evidence(source="local", title=p["title"], snippet=p["text"]) for p in self.passages
        ]

    def to_claim(self) -> Claim:
        return Claim(id=self.id, segment_hash="eval", text=self.claim, start=0, end=len(self.claim))


def load_cases() -> list[Case]:
    return [Case(**json.loads(line)) for line in CASES.read_text().splitlines() if line.strip()]


# ---- reranker ---------------------------------------------------------------------------


async def score_cases(model: str, cases: list[Case], cache: Path) -> dict[str, list[float]]:
    reranker = FastEmbedReranker(model, cache)
    t0 = time.perf_counter()
    await reranker.warm_up()
    load = time.perf_counter() - t0
    t0 = time.perf_counter()
    scores = {c.id: await reranker.score(c.claim, [p["text"] for p in c.passages]) for c in cases}
    per_claim = (time.perf_counter() - t0) / len(cases) * 1000
    print(f"\n### {model}\n読み込み {load:.1f} 秒、1主張あたり {per_claim:.0f} ミリ秒\n")
    return scores


def report_thresholds(cases: list[Case], scores: dict[str, list[float]]) -> None:
    print(
        "| しきい値 | 関連根拠を残す率 | 無関係を捨てる率 | LLM 省略 (根拠なし) | 答えのある主張で根拠を全部失う |"
    )
    print("|---|---|---|---|---|")
    rel = [(s, p["relevant"]) for c in cases for s, p in zip(scores[c.id], c.passages, strict=True)]
    n_rel = sum(r for _, r in rel)
    n_irr = len(rel) - n_rel
    for t in THRESHOLDS:
        kept_rel = sum(s >= t and r for s, r in rel)
        dropped_irr = sum(s < t and not r for s, r in rel)
        empty = [c for c in cases if all(s < t for s in scores[c.id])]
        lost = [c.id for c in empty if c.answerable]
        print(
            f"| {t} | {kept_rel}/{n_rel} | {dropped_irr}/{n_irr} | {len(empty)}/{len(cases)} "
            f"| {len(lost)} {' '.join(lost)} |"
        )


# ---- verifier ---------------------------------------------------------------------------


def flagged(r: VerificationResult) -> bool:
    """Highlighted in the editor: levels 3-4 (frontend lib/confidence.ts isFlagged)."""
    return r.probability is not None and r.probability < 0.6


def should_flag(c: Case) -> bool:
    return bool({"contradicted", "partially_supported"} & set(c.accept)) and c.answerable


async def run_verifier(
    verifier: Verifier,
    cases: list[Case],
    keep: dict[str, list[bool]] | None = None,
    found: dict[str, list[Evidence]] | None = None,  # search results instead of the passages
) -> dict:
    correct = flag_ok = missed = false_flags = calls = 0
    rows = []
    t0 = time.perf_counter()
    for c in cases:
        evidence = c.evidence() if found is None else found[c.id]
        if keep is not None:
            evidence = [e for e, k in zip(evidence, keep[c.id], strict=True) if k]
        calls += bool(evidence)
        r = await verifier.verify(c.to_claim(), evidence)
        ok = r.status.value in c.accept
        correct += ok
        should, did = should_flag(c), flagged(r)
        flag_ok += should == did
        missed += should and not did
        false_flags += did and not should
        rows.append((c.id, r.status.value, r.probability, ok))
    return {
        "status_accuracy": f"{correct}/{len(cases)}",
        "highlight_accuracy": f"{flag_ok}/{len(cases)}",
        "missed_errors": missed,
        "false_highlights": false_flags,
        "llm_calls": calls,
        "seconds": round(time.perf_counter() - t0, 1),
        "rows": rows,
    }


def print_verdicts(name: str, res: dict, show_rows: bool) -> None:
    print(
        f"| {name} | {res['status_accuracy']} | {res['highlight_accuracy']} | "
        f"{res['missed_errors']} | {res['false_highlights']} | {res['llm_calls']} | "
        f"{res['seconds']} |"
    )
    if show_rows:
        for cid, status, prob, ok in res["rows"]:
            print(f"    {'✓' if ok else '✗'} {cid}: {status} {prob}", file=sys.stderr)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--rerankers",
        nargs="+",
        default=["BAAI/bge-reranker-v2-m3-int8", "jinaai/jina-reranker-v2-base-multilingual"],
    )
    ap.add_argument("--llm", help="provider:model, e.g. ollama:qwen3:4b-instruct")
    ap.add_argument("--threshold", type=float, default=0.5, help="filter used with --llm")
    ap.add_argument("--rows", action="store_true", help="print per-case verdicts to stderr")
    args = ap.parse_args()

    settings = Settings()
    cases = load_cases()
    print(f"{len(cases)} 件（答えのある主張 {sum(c.answerable for c in cases)} 件）")
    all_scores = {}
    for model in args.rerankers:
        all_scores[model] = await score_cases(model, cases, settings.reranker_cache_dir)
        report_thresholds(cases, all_scores[model])

    if not args.llm:
        return
    provider, model = args.llm.split(":", 1)
    verifier = Verifier(
        settings.model_copy(update={"strict_llm_provider": provider, "strict_llm_model": model})
    )
    print(f"\n### 照合（{args.llm}、しきい値 {args.threshold}）\n")
    print(
        "| 構成 | 判定の正解 | ハイライトの正解 | 誤りの見逃し | 余計なハイライト | LLM 呼び出し | 秒 |"
    )
    print("|---|---|---|---|---|---|---|")
    print_verdicts("LLM のみ", await run_verifier(verifier, cases, None), args.rows)
    for name, scores in all_scores.items():
        keep = {cid: [s >= args.threshold for s in ss] for cid, ss in scores.items()}
        print_verdicts(f"{name} → LLM", await run_verifier(verifier, cases, keep), args.rows)


if __name__ == "__main__":
    asyncio.run(main())
