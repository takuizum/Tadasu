"""How stable and how well calibrated the "probability that the claim is true" is.

    uv run python eval/stability.py --llm ollama:qwen3:4b-instruct
    uv run python eval/stability.py --llm ollama:qwen3:4b-instruct --app ../別の版/backend

Each claim in cases.jsonl is judged three times, with the same evidence in different shapes:
as given, in reverse order, and with two unrelated passages from other cases added. A stable
estimate shows the same display level (frontend lib/confidence.ts) every time.

Calibration uses the answerable claims only: the truth is 1 when "supported" is accepted, else
0. Brier score (lower is better) and AUROC (how well the number ranks true over false claims).
Unverified results count as 0.5 for Brier and are reported separately.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--llm", required=True, help="provider:model, e.g. ollama:qwen3:4b-instruct")
parser.add_argument("--app", help="backend folder of another version to measure")
parser.add_argument("--rows", action="store_true", help="print each claim")
parser.add_argument("--out", help="write per-claim results (JSONL)")
args = parser.parse_args()

APP = Path(args.app).resolve() if args.app else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run import load_cases  # noqa: E402

from app.config import Settings  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402

LEVEL_MINS = [(1, 0.8), (2, 0.6), (3, 0.4), (4, 0.0)]  # lib/confidence.ts


def level(p: float | None) -> int | None:
    if p is None:
        return None
    return next(lv for lv, lo in LEVEL_MINS if p >= lo)


def auroc(pos: list[float], neg: list[float]) -> float:
    pairs = [(p > n) + 0.5 * (p == n) for p in pos for n in neg]
    return sum(pairs) / len(pairs) if pairs else float("nan")


async def main() -> None:
    provider, model = args.llm.split(":", 1)
    settings = Settings(strict_llm_provider=provider, strict_llm_model=model, light_llm_model="")
    verifier = Verifier(settings)  # no store: every call reaches the model
    cases = load_cases()
    rows = []
    t0 = time.perf_counter()
    for i, c in enumerate(cases):
        ev = c.evidence()
        others = [p for d in cases[i + 1 :] + cases[:i] for p in d.evidence()][::7][:2]
        variants = {"as_given": ev, "reversed": ev[::-1], "with_unrelated": ev + others}
        out = {}
        for name, evidence in variants.items():
            r = await verifier.verify(c.to_claim(), evidence)
            out[name] = (r.status.value, r.probability)
        rows.append({"id": c.id, "answerable": c.answerable, "accept": c.accept, **out})
        if args.rows:
            print(c.id, out, flush=True)
    seconds = time.perf_counter() - t0
    if args.out:
        Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    names = ["as_given", "reversed", "with_unrelated"]
    same_level = sum(len({level(r[n][1]) for n in names}) == 1 for r in rows)
    same_status = sum(len({r[n][0] for n in names}) == 1 for r in rows)
    spreads = [
        max(ps) - min(ps)
        for r in rows
        if len(ps := [r[n][1] for n in names if r[n][1] is not None]) > 1
    ]
    print(f"\n## {args.llm}（{APP.name if args.app else '現在の版'}、{seconds:.0f} 秒）\n")
    print(f"- 3回とも同じ段階: {same_level}/{len(rows)}")
    print(f"- 3回とも同じ判定: {same_status}/{len(rows)}")
    print(f"- 確率の幅（最大−最小）の平均: {statistics.mean(spreads):.3f}（{len(spreads)}件）")

    truth = [(r, "supported" in r["accept"]) for r in rows if r["answerable"]]
    for n in names:
        ps = [(r[n][1], t) for r, t in truth]
        brier = statistics.mean(((0.5 if p is None else p) - t) ** 2 for p, t in ps)
        pos = [p for p, t in ps if t and p is not None]
        neg = [p for p, t in ps if not t and p is not None]
        none = sum(p is None for p, _ in ps)
        flagged_ok = sum((p is not None and p < 0.6) == (not t) for p, t in ps)
        print(
            f"- {n}: Brier {brier:.3f}、AUROC {auroc(pos, neg):.3f}、"
            f"色付けの正解 {flagged_ok}/{len(ps)}、確率なし {none}"
        )


asyncio.run(main())
