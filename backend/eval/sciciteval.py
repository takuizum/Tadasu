"""Measure verdicts on SciCiteVal (public, English, CC BY 4.0).

    uv run python eval/sciciteval.py prepare        # download and pick the sample
    uv run python eval/sciciteval.py run --llm ollama:qwen3:4b-instruct --lang ja
    uv run python eval/sciciteval.py run ... --app /path/to/old/backend   # measure another version
    uv run python eval/sciciteval.py report FILE...  # print results saved by "run" again

Each item is a citation sentence and the passage of the cited paper it refers to. Retrieval is
not measured. "dev" may be used for tuning; "test" only for a final check (look at the totals,
not at the sentences). Items that share a passage are always in the same split. The Japanese
claims (sciciteval_ja.jsonl) were translated without looking at the labels.

https://huggingface.co/datasets/birdie0111/SciCiteVal (Liu, Zhou & Labbé, LREC 2026)
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

REVISION = "d0bcba167856c634237ee87afc564085ae3417b1"
URL = (
    f"https://huggingface.co/datasets/birdie0111/SciCiteVal/resolve/{REVISION}"
    "/experiment_dataset.tsv"
)
DATA = Path(__file__).resolve().parents[1] / "data" / "bench" / "sciciteval"
SAMPLE = DATA / "sample.jsonl"
# id -> Japanese claim
JA = Path(__file__).with_name("sciciteval_ja.jsonl")

PER_LABEL = 50  # for each split
# The app checks one sentence at a time, so paragraph-long citations are left out
CLAIM_CHARS = (40, 260)
CHUNK_CHARS = 1200  # as in services/indexer.py
MAX_CHUNKS = 4


def chunks(text: str) -> list[str]:
    """Cut at sentence ends into pieces of at most CHUNK_CHARS."""
    out = [""]
    for s in re.split(r"(?<=[.!?])\s*(?=[A-Z])", text):
        if out[-1] and len(out[-1]) + len(s) + 1 > CHUNK_CHARS:
            out.append("")
        out[-1] = f"{out[-1]} {s}".strip()
    return out


def prepare() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "experiment_dataset.tsv"
    if not path.exists():
        r = httpx.get(URL, follow_redirects=True, timeout=120)
        r.raise_for_status()
        path.write_bytes(r.content)
    rows = list(csv.DictReader(io.StringIO(path.read_text("utf-8-sig")), delimiter="\t"))
    groups: dict[str, list[dict]] = {}
    for i, row in enumerate(rows):
        claim = re.sub(r"\s+", " ", row["Citation_context"]).strip()
        passage = re.sub(r"\s+", " ", row["Cited_content"]).strip()
        pieces = chunks(passage)
        if not CLAIM_CHARS[0] <= len(claim) <= CLAIM_CHARS[1]:
            continue
        if len(pieces) > MAX_CHUNKS or max(map(len, pieces)) > 2 * CHUNK_CHARS:
            continue
        groups.setdefault(hashlib.sha256(passage.encode()).hexdigest(), []).append(
            {
                "id": f"s{i:04d}",
                # "[21]" would be mistaken for the number of an evidence item
                "claim": re.sub(r"\s*\[[\s\d,–-]+\]", "", claim),
                "evidence": pieces,
                "label": row["Label"].strip(),
                "twist": row["Twist_category"].strip(),
            }
        )
    keys = sorted(groups)
    random.Random(0).shuffle(keys)
    count: Counter[tuple[str, str]] = Counter()
    sample = []
    for key in keys:
        # The whole group goes to the split that still needs these labels more
        labels = Counter(x["label"] for x in groups[key])
        need = {
            s: sum(min(n, PER_LABEL - count[s, lb]) for lb, n in labels.items())
            for s in ("dev", "test")
        }
        split = max(need, key=lambda s: need[s])
        for x in groups[key]:
            if count[split, x["label"]] < PER_LABEL:
                count[split, x["label"]] += 1
                sample.append({"split": split, **x})
    # A few "Incorrect" claims were left identical to the correct one
    correct = {x["claim"] for x in sample if x["label"] == "Correct"}
    sample = [x for x in sample if x["label"] != "Incorrect" or x["claim"] not in correct]
    sample.sort(key=lambda x: hashlib.sha256(x["id"].encode()).hexdigest())
    SAMPLE.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in sample))
    print(len(sample), dict(count), Counter((x["split"], x["twist"]) for x in sample))


async def run(
    app: Path,
    llm: str,
    lang: str,
    limit: int | None,
    out: Path,
    split: str | None = None,
    cited: bool = False,
) -> None:
    sys.path.insert(0, str(app))
    from app.config import Settings
    from app.schemas import Claim, Evidence
    from app.services.verifier import Verifier

    provider, model = llm.split(":", 1)
    settings = Settings(strict_llm_provider=provider, strict_llm_model=model, light_llm_model=None)
    try:
        from app.services.nli import NliChecker

        nli = NliChecker(settings.reranker_cache_dir)
        await nli.warm_up()  # checks do not wait for the download
    except ImportError:  # a version without the double check
        nli = None
    verifier = Verifier(settings, **({"nli": nli} if nli else {}))
    sample = [json.loads(line) for line in SAMPLE.read_text().splitlines()]
    sample = [x for x in sample if split in (None, x["split"])][:limit]
    ja = {x["id"]: x["claim"] for x in map(json.loads, JA.read_text().splitlines())}
    rows = []
    for n, x in enumerate(sample):
        text = ja[x["id"]] if lang == "ja" else x["claim"]
        # --cited: the claim cites the paper the evidence comes from, as in the dataset
        keys = ["src"] if cited else []
        claim = Claim(
            id=x["id"], segment_hash="eval", text=text, start=0, end=len(text), citation_keys=keys
        )
        evidence = [
            Evidence(source="local", title="", snippet=t, citation_key=keys[0] if keys else None)
            for t in x["evidence"]
        ]
        t0 = time.perf_counter()
        r = await verifier.verify(claim, evidence)
        rows.append(
            {
                **{k: x[k] for k in ("id", "split", "label", "twist")},
                "status": r.status.value,
                "probability": r.probability,
                "needs_review": getattr(r, "needs_review", False),
                "rationale": r.rationale,
                "failed": bool(getattr(r, "error", None)),
                "seconds": time.perf_counter() - t0,
            }
        )
        if n % 50 == 0:
            print(n, file=sys.stderr, flush=True)
    out.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows))
    report([out])


def report(files: list[Path]) -> None:
    print(
        "| 実行 | 分割 | 正しい文: 裏付けあり | 正しい文に色 | 誤り: 色が付く | ＋要確認 "
        "| 正しい文に要確認 | 無関係: 未評価 | 無関係: 要確認 | 失敗 | 秒/件 |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for f in files:
        rows = [json.loads(line) for line in f.read_text().splitlines()]
        for split in ("dev", "test"):
            part = [x for x in rows if x["split"] == split]
            by = {
                lb: [x for x in part if x["label"] == lb]
                for lb in ("Correct", "Incorrect", "Unrelated")
            }
            if not all(by.values()):
                continue

            def rate(label: str, test, by=by) -> str:  # noqa: ANN001
                return f"{sum(map(test, by[label]))}/{len(by[label])}"

            def flagged(x: dict) -> bool:  # frontend lib/confidence.ts isFlagged
                return x["probability"] is not None and x["probability"] < 0.6

            cells = [
                rate("Correct", lambda x: x["status"] == "supported"),
                rate("Correct", flagged),
                rate("Incorrect", flagged),
                rate("Incorrect", lambda x: flagged(x) or x["needs_review"]),
                rate("Correct", lambda x: x["needs_review"]),
                rate("Unrelated", lambda x: x["status"] == "unverified"),
                rate("Unrelated", lambda x: x["needs_review"]),
                str(sum(x["failed"] for x in part)),
                f"{sum(x['seconds'] for x in part) / len(part):.1f}",
            ]
            print(f"| {f.stem} | {split} | " + " | ".join(cells) + " |")
    calibration(files)


def calibration(files: list[Path]) -> None:
    """How well the number itself separates correct from incorrect claims (unrelated left out).

    Brier: mean squared error against 1 (correct) / 0 (incorrect), "no number" counted as 0.5.
    AUROC: chance that a correct claim gets a higher number than an incorrect one."""
    print("\n| 実行 | 分割 | Brier | AUROC | 確率なし |")
    print("|---|---|---|---|---|")
    for f in files:
        rows = [json.loads(line) for line in f.read_text().splitlines()]
        for split in ("dev", "test"):
            part = [x for x in rows if x["split"] == split and x["label"] != "Unrelated"]
            if not part:
                continue
            truth = [(x["probability"], x["label"] == "Correct") for x in part]
            brier = sum(((0.5 if p is None else p) - t) ** 2 for p, t in truth) / len(truth)
            pos = [0.5 if p is None else p for p, t in truth if t]
            neg = [0.5 if p is None else p for p, t in truth if not t]
            auc = sum((a > b) + 0.5 * (a == b) for a in pos for b in neg) / (len(pos) * len(neg))
            none = sum(p is None for p, _ in truth)
            print(f"| {f.stem} | {split} | {brier:.3f} | {auc:.3f} | {none}/{len(truth)} |")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    p = sub.add_parser("run")
    p.add_argument("--llm", required=True, help="provider:model, e.g. ollama:qwen3:4b-instruct")
    p.add_argument("--lang", choices=["en", "ja"], default="ja")
    p.add_argument("--app", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--limit", type=int)
    p.add_argument("--split", choices=["dev", "test"], help="only this half")
    p.add_argument("--cited", action="store_true", help="claims cite the evidence's paper")
    p.add_argument("--out", type=Path, default=DATA / "result.jsonl")
    sub.add_parser("report").add_argument("files", type=Path, nargs="+")
    args = ap.parse_args()
    if args.command == "prepare":
        prepare()
    elif args.command == "run":
        a = args
        asyncio.run(run(a.app, a.llm, a.lang, a.limit, a.out, a.split, a.cited))
    else:
        report(args.files)
