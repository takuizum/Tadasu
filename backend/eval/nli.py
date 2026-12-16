"""Evaluate the second opinion on "supported" verdicts (app/services/nli.py).

    uv run python eval/nli.py                                  # the NLI model alone
    uv run python eval/nli.py --llm ollama:qwen3:4b-instruct   # on the LLM's own verdicts

nli_cases.jsonl has one evidence text per topic with a right and a wrong claim about it. The
evidence is surrounded by neutral sentences to the length of a real chunk. The thresholds were
chosen on cases.jsonl, not on these. Downloads the model (about 340 MB) on the first run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.schemas import Claim, Evidence  # noqa: E402
from app.services.nli import NliChecker, is_doubtful  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402

FILLER = [
    "Data were collected between March and October and stored in an anonymised form.",
    "All analyses were carried out with the same software version on a single machine.",
    "The protocol was reviewed and approved by the local ethics committee.",
    "Further details are given in the supplementary material, which also lists the settings used.",
    "Values in the table are rounded to two decimal places unless stated otherwise.",
    "The remainder of this section describes the procedure and the order of the steps.",
    "Missing entries were handled in the same way for every condition.",
    "These choices follow common practice and were fixed before the analysis started.",
]


def chunk(text: str, seed: int) -> str:
    r = random.Random(seed)
    return " ".join([*r.sample(FILLER, 4), text, *r.sample(FILLER, 4)])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", help="provider:model; doubts are counted on its verdicts")
    ap.add_argument("--others", type=int, default=3, help="unrelated evidence items per claim")
    args = ap.parse_args()

    lines = Path(__file__).with_name("nli_cases.jsonl").read_text().splitlines()
    cases = [json.loads(line) for line in lines if line.strip()]
    chunks = [chunk(c["evidence"], i) for i, c in enumerate(cases)]
    settings = Settings(search_provider="none")
    nli = NliChecker(settings.reranker_cache_dir)
    await nli.warm_up()

    print("| 渡す根拠 | 誤った文を疑う | 正しい文を疑う | 1文の時間 |\n|---|---|---|---|")
    for name, n in (("該当する区画だけ", 0), (f"無関係な{args.others}件も", args.others)):
        doubted: dict[str, list[str]] = {"right": [], "wrong": []}
        t0 = time.perf_counter()
        for i, c in enumerate(cases):
            passages = [chunks[(i + k) % len(cases)] for k in range(n + 1)]
            for side, ids in doubted.items():
                ent, con = await nli.scores(c[side], passages)
                if is_doubtful(ent, con):
                    ids.append(f"{c['id']}({ent:.2f}/{con:.2f})")
        ms = (time.perf_counter() - t0) / (2 * len(cases)) * 1000
        print(
            f"| {name} | {len(doubted['wrong'])}/{len(cases)} | "
            f"{len(doubted['right'])}/{len(cases)} | {ms:.0f} ミリ秒 |"
        )
        print("  疑った正しい文:", " ".join(doubted["right"]), file=sys.stderr)

    if not args.llm:
        return
    provider, model = args.llm.split(":", 1)
    update = {
        "strict_llm_provider": provider,
        "strict_llm_model": model,
        "light_llm_model": None,
        "nli_check": True,
    }
    verifier = Verifier(settings.model_copy(update=update), nli=nli)
    supported: dict[str, list[str]] = {"right": [], "wrong": []}
    review: dict[str, list[str]] = {"right": [], "wrong": []}
    for i, c in enumerate(cases):
        evidence = [
            Evidence(source="local", title=f"paper {j}", snippet=chunks[j])
            for j in ((i + k) % len(cases) for k in range(args.others + 1))
        ]
        for side in supported:
            text = c[side]
            claim = Claim(id=c["id"], segment_hash="eval", text=text, start=0, end=len(text))
            r = await verifier.verify(claim, evidence)
            if r.status.value == "supported":
                supported[side].append(c["id"])
            if r.needs_review:
                review[side].append(c["id"])
    print("\n| LLM が「裏付けあり」とした文 | 件数 | うち「要確認」 |\n|---|---|---|")
    for side, name in (("wrong", "誤った文"), ("right", "正しい文")):
        print(
            f"| {name} | {len(supported[side])}/{len(cases)} | {len(review[side])} "
            f"{' '.join(review[side])} |"
        )
    print("  裏付けありとした誤った文:", " ".join(supported["wrong"]), file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
