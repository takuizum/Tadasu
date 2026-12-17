"""Which papers should an uncited claim cite? Compare ways to pick them, before building it.

    uv run python eval/citation.py prepare   # download SciFact (3 MB) into data/bench
    uv run python eval/citation.py run       # embeds everything once (cached), then compares
    uv run python eval/citation.py find --llm ollama:qwen3:4b-instruct --limit 100
                                             # the app's own CitationFinder on SciFact dev

A  search passages, then rank papers by their best passage(s)
B  A + a bonus for papers in clusters close to the claim (nothing is excluded)
C  keep only the cluster closest to the claim, and search it with the claim's vector mixed with
   a vector made from the papers of that cluster
D  A + one more vector search, with the claim's vector mixed with the papers closest to it
   (the made vector of C, without the clusters)
"Best cluster known" is A inside the correct paper's cluster: what a perfect choice of cluster
would give.

Settings are chosen on SciFact "train"; only "dev" and SciCiteVal are reported. SciFact: claims
and abstracts (Wadden et al., EMNLP 2020, https://github.com/allenai/scifact). SciCiteVal: see
sciciteval.py (run its "prepare" first); its Japanese claims look for English passages.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import re
import sys
import tarfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.db.sqlite_store import PaperMeta, SqliteStore  # noqa: E402
from app.schemas import CitationSearchRequest, Claim  # noqa: E402
from app.services.citation_finder import CitationFinder  # noqa: E402
from app.services.embeddings import VectorIndex, make_embedder  # noqa: E402
from app.services.indexer import chunk_text  # noqa: E402
from app.services.nli import NliChecker  # noqa: E402
from app.services.retriever import Retriever  # noqa: E402
from app.services.verifier import Verifier  # noqa: E402

BENCH = Path(__file__).resolve().parents[1] / "data" / "bench"
SCIFACT = BENCH / "scifact"
SCICITEVAL = BENCH / "sciciteval"
VECTORS = BENCH / "citation_vectors.npz"
URL = "https://scifact.s3-us-west-2.amazonaws.com/release/latest/data.tar.gz"
SHA256 = "11c621288d41ac144d29b13b0f8503b3820b7d6e8b1f6ff24dff335c196d76be"

RRF_K = 60
PASSAGES = 50  # taken from each ranking
MIN_SIMILARITY = 0.4  # VECTOR_MIN_SIMILARITY

Scores = dict[int, float]  # paper -> score


@dataclass
class Query:
    text: str
    gold: set[int]
    # Read together with the claim by search and by the choice of cluster
    before: str = ""


@dataclass
class Library:
    """Papers, their passages and vectors. `papers` are positions in the full data set."""

    texts: list[str]
    vectors: dict[str, np.ndarray]
    papers: list[int]
    chunk_paper: np.ndarray = field(init=False)
    matrix: np.ndarray = field(init=False)
    centers: np.ndarray = field(init=False)  # one vector per paper
    store: SqliteStore = field(init=False)
    fts_cache: dict[str, list[int]] = field(default_factory=dict)
    cluster_cache: dict[int, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.store = SqliteStore(":memory:")
        owner, rows = [], []
        for i, p in enumerate(self.papers):
            pieces = chunk_text(self.texts[p])
            self.store.upsert_paper(
                PaperMeta(path=f"{i}.pdf", title=str(i)), [(1, t) for t in pieces]
            )
            owner += [i] * len(pieces)
            rows += [self.vectors[t] for t in pieces]
        self.chunk_paper = np.array(owner)
        self.matrix = np.stack(rows)
        sums = np.zeros((len(self.papers), self.matrix.shape[1]))
        np.add.at(sums, self.chunk_paper, self.matrix)
        self.centers = unit(sums)

    def fts(self, q: str) -> list[int]:
        """Papers of the best passages, in order (a paper can appear more than once)."""
        if q not in self.fts_cache:
            hits = self.store.search_fts(q, limit=PASSAGES)
            self.fts_cache[q] = [int(h.title) for h in hits]
        return self.fts_cache[q]

    def clusters(self, size: int) -> tuple[np.ndarray, np.ndarray]:
        if size not in self.cluster_cache:
            k = max(2, round(len(self.papers) / size))
            self.cluster_cache[size] = kmeans(self.centers, k)
        return self.cluster_cache[size]


def unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def kmeans(x: np.ndarray, k: int, rounds: int = 30) -> tuple[np.ndarray, np.ndarray]:
    """Spherical k-means (k-means++ start). Returns each row's cluster and the centroids."""
    rng = np.random.default_rng(0)
    chosen = [int(rng.integers(len(x)))]
    distance = 1 - x @ x[chosen[0]]
    while len(chosen) < k:
        p = np.maximum(distance, 0)
        total = p.sum()
        chosen.append(int(rng.choice(len(x), p=p / total if total > 0 else None)))
        distance = np.minimum(distance, 1 - x @ x[chosen[-1]])
    centroids = x[chosen]
    labels = np.full(len(x), -1)
    for _ in range(rounds):
        new = (x @ centroids.T).argmax(axis=1)
        if (new == labels).all():
            break
        labels = new
        sums = np.zeros_like(centroids)
        np.add.at(sums, labels, x)
        empty = np.linalg.norm(sums, axis=1) == 0
        centroids = np.where(empty[:, None], centroids, unit(sums))
    return labels, centroids


# ---- the three ways ------------------------------------------------------------------------


def rank_papers(
    lib: Library, q: Query, vecs: list[np.ndarray], top: int, inside: np.ndarray | None = None
) -> Scores:
    """Passages from full text and vectors, merged as in Retriever, then scored per paper by
    the sum of the best `top` passages. `inside`: look only at these papers."""
    passages: dict[tuple[int, int], float] = {}
    # A full-text hit and a vector hit are matched by paper and order within the paper: the
    # passage itself is not needed for ranking papers
    for ranking in [lib.fts(q.text)] + [vector_ranking(lib, v, inside) for v in vecs]:
        seen: dict[int, int] = {}
        for rank, paper in enumerate(ranking):
            if inside is not None and not inside[paper]:
                continue
            n = seen.get(paper, 0)
            seen[paper] = n + 1
            passages[paper, n] = passages.get((paper, n), 0.0) + 1 / (RRF_K + rank + 1)
    scores: Scores = {}
    for (paper, n), s in passages.items():
        if n < top:
            scores[paper] = scores.get(paper, 0.0) + s
    return scores


def vector_ranking(lib: Library, v: np.ndarray, inside: np.ndarray | None) -> list[int]:
    sim = lib.matrix @ v
    if inside is not None:
        sim = np.where(inside[lib.chunk_paper], sim, -1.0)
    order = np.argsort(-sim)[:PASSAGES]
    return [int(lib.chunk_paper[i]) for i in order if sim[i] >= MIN_SIMILARITY]


def way_a(lib: Library, q: Query, vecs: list[np.ndarray], top: int = 1) -> Scores:
    return rank_papers(lib, q, vecs, top)


def way_b(
    lib: Library, q: Query, vecs: list[np.ndarray], size: int, weight: float, top: int = 1
) -> Scores:
    scores = way_a(lib, q, vecs, top)
    labels, centroids = lib.clusters(size)
    order = np.argsort(-(centroids @ vecs[-1]))
    place = np.empty(len(order), int)
    place[order] = np.arange(len(order))
    return {p: s + weight / (RRF_K + place[labels[p]] + 1) for p, s in scores.items()}


def way_c(
    lib: Library,
    q: Query,
    vecs: list[np.ndarray],
    size: int,
    mix: float,
    nearest: int | None,
    top: int = 1,
) -> Scores:
    """`nearest`: build the vector from this many papers of the cluster, the closest to the
    claim (None = all of them). `mix`: its share in the query; 1 = the claim is not used."""
    labels, centroids = lib.clusters(size)
    inside = labels == int((centroids @ vecs[-1]).argmax())
    members = np.flatnonzero(inside)
    if nearest:
        members = members[np.argsort(-(lib.centers[members] @ vecs[-1]))[:nearest]]
    made = unit(lib.centers[members].sum(axis=0))
    return rank_papers(lib, q, [unit((1 - mix) * v + mix * made) for v in vecs], top, inside)


def way_d(
    lib: Library, q: Query, vecs: list[np.ndarray], mix: float, nearest: int, top: int = 1
) -> Scores:
    members = np.argsort(-(lib.centers @ vecs[-1]))[:nearest]
    made = unit(lib.centers[members].sum(axis=0))
    return rank_papers(lib, q, [*vecs, unit((1 - mix) * vecs[-1] + mix * made)], top)


def best_cluster(lib: Library, q: Query, vecs: list[np.ndarray], size: int, top: int = 1) -> Scores:
    labels, _ = lib.clusters(size)
    inside = np.isin(labels, [labels[g] for g in q.gold])
    return rank_papers(lib, q, vecs, top, inside)


# ---- measuring -----------------------------------------------------------------------------


def ranks(
    runs: Iterable[tuple[Library, list[Query]]],
    vectors: dict[str, np.ndarray],
    way: Callable[..., Scores],
    **options: object,
) -> np.ndarray:
    """Position of the first correct paper for each claim (0 = first, inf = not found)."""
    out = []
    for lib, queries in runs:
        for q in queries:
            vecs = [vectors[t] for t in query_texts(q)]
            scores = way(lib, q, vecs, **options)
            order = sorted(scores, key=lambda p: (-scores[p], p))
            out.append(next((i for i, p in enumerate(order) if p in q.gold), np.inf))
    return np.array(out)


def hit(r: np.ndarray, n: int) -> float:
    return float((r < n).mean())


def query_texts(q: Query) -> list[str]:
    return [q.text, f"{q.before} {q.text}"] if q.before else [q.text]


def choose(runs: list[tuple[Library, list[Query]]], vectors: dict, way, grid: dict) -> dict:
    """The options with the most correct papers in the top 3 (then: the best mean of 1/rank)."""
    best, best_score = {}, (-1.0, -1.0)
    for values in product(*grid.values()):
        options = dict(zip(grid, values, strict=True))
        r = ranks(runs, vectors, way, **options)
        score = (hit(r, 3), float((1 / (1 + r)).mean()))
        if score > best_score:
            best, best_score = options, score
    return best


TOP = [1, 2, 3]
SIZES = [5, 10, 30, 100]
GRID_A = {"top": TOP}
GRID_B = {"size": SIZES, "weight": [0.1, 0.25, 0.5, 1.0, 2.0]}
GRID_C = {"size": SIZES, "mix": [0.25, 0.5, 0.75], "nearest": [3, 10, None]}


def tune(runs: list[tuple[Library, list[Query]]], vectors: dict) -> list[tuple[str, object, dict]]:
    smallest = min(len(lib.papers) for lib, _ in runs)
    sizes = {"size": [s for s in SIZES if s * 2 <= smallest]}
    top = choose(runs, vectors, way_a, GRID_A)
    b = choose(runs, vectors, way_b, GRID_B | sizes | {"top": [top["top"]]})
    c = choose(runs, vectors, way_c, GRID_C | sizes | {"top": [top["top"]]})
    pure = choose(
        runs, vectors, way_c, sizes | {"mix": [1.0], "nearest": [3, 10, None], "top": [top["top"]]}
    )
    d = choose(
        runs, vectors, way_d, {"mix": [0.25, 0.5, 0.75], "nearest": [3, 10], "top": [top["top"]]}
    )
    return [
        ("A 文献ごとにまとめる", way_a, top),
        ("B A＋クラスタの加点", way_b, b),
        ("C 最も近いクラスタ＋合成ベクトル", way_c, c),
        ("C' 同（主張を混ぜない）", way_c, pure),
        ("D A＋合成ベクトル（絞り込まない）", way_d, d),
        ("参考: 正しいクラスタを教えたA", best_cluster, {"size": c["size"], **top}),
    ]


def report(name: str, runs: list, vectors: dict, ways: list[tuple[str, object, dict]]) -> None:
    n = sum(len(qs) for _, qs in runs)
    print(f"\n### {name}（主張 {n} 件）\n")
    print("| 方式 | 1位 | 3位以内 | 10位以内 | Aとの差（3位以内の増 / 減） | 設定 |")
    print("|---|---|---|---|---|---|")
    base = None
    for label, way, options in ways:
        r = ranks(runs, vectors, way, **options)
        base = r if base is None else base
        gained, lost = int(((r < 3) & (base >= 3)).sum()), int(((r >= 3) & (base < 3)).sum())
        shown = " ".join(f"{k}={v}" for k, v in options.items())
        rates = " | ".join(f"{hit(r, k):.1%}" for k in (1, 3, 10))
        print(f"| {label} | {rates} | +{gained} / -{lost} | {shown} |", flush=True)


# ---- data ----------------------------------------------------------------------------------


def prepare() -> None:
    SCIFACT.mkdir(parents=True, exist_ok=True)
    path = SCIFACT / "data.tar.gz"
    if not path.exists():
        r = httpx.get(URL, follow_redirects=True, timeout=120)
        r.raise_for_status()
        path.write_bytes(r.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
        sys.exit("SciFact のファイルが、測定に使ったものと違います。")
    with tarfile.open(path) as tar:
        tar.extractall(SCIFACT, filter="data")


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def scifact() -> tuple[list[str], dict[str, list[Query]]]:
    corpus = read_jsonl(SCIFACT / "data" / "corpus.jsonl")
    position = {d["doc_id"]: i for i, d in enumerate(corpus)}
    queries = {
        split: [
            Query(x["claim"], {position[d] for d in x["cited_doc_ids"]})
            for x in read_jsonl(SCIFACT / "data" / f"claims_{split}.jsonl")
        ]
        for split in ("train", "dev")
    }
    return [f"{d['title']}\n{' '.join(d['abstract'])}" for d in corpus], queries


def sciciteval() -> tuple[list[str], dict[str, list[Query]]]:
    """Every cited passage of the data set is a "paper"; claims as in sciciteval.py, without
    the ones paired with an unrelated passage."""
    raw = (SCICITEVAL / "experiment_dataset.tsv").read_text("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(raw), delimiter="\t"))
    passages = [re.sub(r"\s+", " ", r["Cited_content"]).strip() for r in rows]
    papers = {t: i for i, t in enumerate(dict.fromkeys(passages))}
    ja = {x["id"]: x["claim"] for x in read_jsonl(Path(__file__).with_name("sciciteval_ja.jsonl"))}
    out: dict[str, list[Query]] = {"en": [], "ja": []}
    for x in read_jsonl(SCICITEVAL / "sample.jsonl"):
        if x["label"] == "Unrelated":
            continue
        gold = {papers[passages[int(x["id"][1:])]]}
        out["en"].append(Query(x["claim"], gold))
        out["ja"].append(Query(ja[x["id"]], gold))
    return list(papers), out


def own_cases() -> tuple[list[str], list[Query]]:
    """Claims that cannot be understood without the sentence before them."""
    here = Path(__file__).parent
    papers: dict[str, list[str]] = {}
    for c in read_jsonl(here / "cases.jsonl"):
        for p in c["passages"]:
            texts = papers.setdefault(re.sub(r"\s*\(p\.\d+\)$", "", p["title"]), [])
            if p["text"] not in texts:
                texts.append(p["text"])
    texts = ["\n".join(t) for t in papers.values()]
    queries = [
        Query(x["claim"], {i for i, t in enumerate(texts) if x["target"] in t}, x["before"])
        for x in read_jsonl(here / "context_cases.jsonl")
    ]
    return texts, queries


async def embed(docs: Iterable[str], queries: Iterable[str]) -> tuple[dict, dict]:
    """Vectors of passages and of queries, cached on disk."""
    settings = Settings()
    embedder = make_embedder(settings)
    if embedder is None:
        sys.exit("EMBEDDING_MODEL が空です。埋め込みモデルを設定してください。")

    def key(kind: str, text: str) -> str:
        return hashlib.sha256(f"{embedder.model}\0{kind}\0{text}".encode()).hexdigest()

    cache: dict[str, np.ndarray] = {}
    if VECTORS.exists():
        with np.load(VECTORS) as saved:
            cache = dict(zip(saved["keys"].tolist(), saved["vectors"], strict=True))
    wanted = {
        "document": list(dict.fromkeys(t for d in docs for t in chunk_text(d))),
        "query": list(dict.fromkeys(queries)),
    }
    for kind, texts in wanted.items():
        todo = [t for t in texts if key(kind, t) not in cache]
        for i in range(0, len(todo), 32):
            batch = todo[i : i + 32]
            for t, v in zip(batch, await embedder.embed(batch, kind), strict=True):
                cache[key(kind, t)] = unit(np.array(v, dtype=np.float32))
            print(f"\r{kind} {i + len(batch)}/{len(todo)}", end="", file=sys.stderr, flush=True)
        if todo:
            np.savez(VECTORS, keys=np.array(list(cache)), vectors=np.stack(list(cache.values())))
    doc_vecs = {t: cache[key("document", t)] for t in wanted["document"]}
    return doc_vecs, {t: cache[key("query", t)] for t in wanted["query"]}


def focused(
    full: Library, queries: list[Query], size: int, count: int, seed: int
) -> list[tuple[Library, list[Query]]]:
    """Small libraries about one subject: a cited paper and the `size - 1` closest to it."""
    rng = np.random.default_rng(seed)
    cited = sorted({g for q in queries for g in q.gold})
    runs = []
    for start in rng.choice(cited, size=count, replace=False):
        papers = np.argsort(-(full.centers @ full.centers[start]))[:size].tolist()
        place = {p: i for i, p in enumerate(papers)}
        inside = [
            Query(q.text, {place[g] for g in q.gold if g in place}, q.before)
            for q in queries
            if q.gold & place.keys()
        ]
        runs.append((Library(full.texts, full.vectors, papers), inside))
    return runs


async def run() -> None:
    texts, queries = scifact()
    cite_texts, cite_queries = sciciteval()
    own_texts, own_queries = own_cases()
    every = [*queries["train"], *queries["dev"], *cite_queries["en"], *cite_queries["ja"]]
    docs, vectors = await embed(
        [*texts, *cite_texts, *own_texts],
        [t for q in [*every, *own_queries] for t in query_texts(q)],
    )
    full = Library(texts, docs, list(range(len(texts))))
    ways = tune([(full, queries["train"])], vectors)
    report(f"SciFact dev・全{len(texts)}件", [(full, queries["dev"])], vectors, ways)

    for size, count in ((500, 20), (50, 60)):
        small = tune(focused(full, queries["train"], size, count, seed=1), vectors)
        runs = focused(full, queries["dev"], size, count, seed=2)
        report(f"SciFact dev・話題の近い{size}件 × {count}組", runs, vectors, small)
        if size == 500:
            medium = small

    cite = Library(cite_texts, docs, list(range(len(cite_texts))))
    for lang, name in (("en", "英語"), ("ja", "日本語")):
        title = f"SciCiteVal・{name}の主張・{len(cite_texts)}件"
        report(title, [(cite, cite_queries[lang])], vectors, medium)

    own = Library(own_texts, docs, list(range(len(own_texts))))
    report(
        f"手元の例文・前の文に依存する主張・{len(own_texts)}件",
        [(own, own_queries)],
        vectors,
        small,
    )


async def find(llm: str, limit: int) -> None:
    """The app's own code: which papers it picks, and what it then says about them."""
    provider, model = llm.split(":", 1)
    settings = Settings(
        search_provider="none",
        strict_llm_provider=provider,
        strict_llm_model=model,
        light_llm_model=None,
    )
    texts, queries = scifact()
    docs, _ = await embed(texts, [])
    store = SqliteStore(":memory:")
    for i, t in enumerate(texts):
        store.upsert_paper(
            PaperMeta(path=f"{i}.pdf", title=t.split("\n")[0], citation_key=f"p{i}"),
            [(1, piece) for piece in chunk_text(t)],
        )
    store.configure_vec(settings.embedding_model, len(next(iter(docs.values()))))
    while items := store.chunks_missing_embedding(1000):
        store.set_embeddings([(i, docs[t].tolist()) for i, t in items])
    retriever = Retriever(store, settings, VectorIndex(store, make_embedder(settings)))

    found = 0
    for q in queries["dev"]:
        claim = Claim(id="c", segment_hash="", start=0, end=len(q.text), text=q.text)
        papers = await retriever.closest_papers(claim, None, 3)
        found += any(int(key[1:]) in q.gold for key, _ in papers)
    print(f"正しい文献が3件以内: {found}/{len(queries['dev'])}")

    nli = NliChecker(settings.reranker_cache_dir)
    await nli.warm_up()
    finder = CitationFinder(retriever, Verifier(settings, nli=nli), settings.max_concurrent_claims)
    position = {d["doc_id"]: i for i, d in enumerate(read_jsonl(SCIFACT / "data/corpus.jsonl"))}
    labelled = [x for x in read_jsonl(SCIFACT / "data/claims_dev.jsonl") if x["evidence"]][:limit]
    # label of the claim's paper -> what was said about that paper
    said: dict[str, dict[str, int]] = {"SUPPORT": {}, "CONTRADICT": {}}
    others: dict[str, int] = {}
    seconds = time.perf_counter()
    for n, x in enumerate(labelled, 1):
        r = await finder.find(CitationSearchRequest(text=x["claim"]))
        shown = {c.citation_key: c for c in r.candidates}
        for doc, notes in x["evidence"].items():
            c = shown.pop(f"p{position[int(doc)]}", None)
            name = "表示なし" if c is None else c.status.value + ("＋要確認" * c.needs_review)
            row = said[notes[0]["label"]]
            row[name] = row.get(name, 0) + 1
        for c in shown.values():
            others[c.status.value] = others.get(c.status.value, 0) + 1
        print(f"\r{n}/{len(labelled)}", end="", file=sys.stderr, flush=True)
    seconds = time.perf_counter() - seconds
    print(f"主張を支持する文献: {said['SUPPORT']}\n主張と矛盾する文献: {said['CONTRADICT']}")
    print(f"正解に入っていない文献: {others}\n1文あたり {seconds / len(labelled):.1f} 秒")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["prepare", "run", "find"])
    ap.add_argument("--llm", default="ollama:qwen3:4b-instruct", help="provider:model, for find")
    ap.add_argument("--limit", type=int, default=100, help="claims to judge, for find")
    args = ap.parse_args()
    if args.command == "prepare":
        prepare()
    elif args.command == "find":
        asyncio.run(find(args.llm, args.limit))
    else:
        asyncio.run(run())
