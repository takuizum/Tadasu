"""SQLite store for the local evidence index: FTS5 (trigram) full text + sqlite-vec vectors.

A "paper" row is any indexed document: a Paperpile PDF (kind="paperpile"), or a source the
user added in the app: an uploaded PDF (kind="pdf") or a fetched web page/PDF URL (kind="web").

The trigram tokenizer is used so Japanese text (no word boundaries) is searchable.

Vectors live in `chunks_vec` (sqlite-vec, cosine distance). Its dimension depends on the
embedding model, so the table is created by `configure_vec(model, dim)`, not at startup, and
is dropped and rebuilt when the model changes (old vectors are meaningless for a new model).
The model and dimension are remembered in the `meta` table.

One connection is shared by the API (event loop thread) and retrieval (worker threads via
asyncio.to_thread), so every public method holds `_lock`.
"""

from __future__ import annotations

import functools
import re
import sqlite3
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, ParamSpec, TypeVar

from app.source_keys import default_key

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_ASCII_TERM_RE = re.compile(r"[A-Za-z0-9]+(?:[-.][A-Za-z0-9]+)*")
_CJK_CONTENT_RE = re.compile(r"[一-龥々ヶ]{3,}|[ァ-ヶー]{3,}")
_HIRAGANA_ONLY_RE = re.compile(r"^[ぁ-ゖー]+$")
_EN_STOPWORDS = frozenset(
    {
        "about",
        "after",
        "all",
        "also",
        "and",
        "any",
        "are",
        "been",
        "before",
        "being",
        "between",
        "both",
        "but",
        "can",
        "could",
        "did",
        "does",
        "during",
        "each",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "into",
        "its",
        "just",
        "many",
        "may",
        "might",
        "more",
        "most",
        "not",
        "only",
        "other",
        "our",
        "over",
        "should",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "there",
        "these",
        "this",
        "those",
        "through",
        "under",
        "used",
        "using",
        "very",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "would",
    }
)
_MAX_TERMS = 32
MAX_VERIFICATION_CACHE_ROWS = 10_000

SourceKind = Literal["paperpile", "pdf", "web"]
USER_SOURCE_KINDS: tuple[SourceKind, ...] = ("pdf", "web")

P = ParamSpec("P")
R = TypeVar("R")


def _locked(method: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(method)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with args[0]._lock:  # type: ignore[attr-defined]
            return method(*args, **kwargs)

    return wrapper


@dataclass
class PaperMeta:
    path: str
    title: str
    citation_key: str | None = None
    authors: str | None = None
    year: int | None = None
    mtime: float = 0.0
    kind: SourceKind = "paperpile"
    url: str | None = None
    doi: str | None = None
    abstract: str | None = None


@dataclass
class SourceRow:
    id: int
    kind: SourceKind
    citation_key: str
    title: str
    path: str
    url: str | None
    mtime: float
    chunks: int


@dataclass
class PaperpileCounts:
    total_papers: int = 0
    pdf_papers: int = 0
    bib_only_papers: int = 0
    linked_papers: int = 0
    unmatched_pdfs: int = 0
    total_chunks: int = 0


@dataclass
class CitationRow:
    citation_key: str
    title: str
    authors: str | None
    year: int | None


@dataclass
class ChunkHit:
    chunk_id: int
    paper_id: int
    page: int  # 1-based PDF page; 0 for sources without pages (web pages / BibTeX abstracts)
    text: str
    title: str
    citation_key: str | None
    score: float
    kind: SourceKind = "paperpile"
    url: str | None = None
    path: str = ""


_LIBRARY_COLS = (
    "id",
    "citation_key",
    "title",
    "authors",
    "year",
    "url",
    "doi",
    "abstract",
    "file_id",
    "file_size",
    "file_time",
    "folders",
    "added",
    "selected",
)
_PAPER_COLS = "path, title, citation_key, authors, year, mtime, kind, url, doi, abstract"
_HIT_COLS = "c.id, c.paper_id, c.page, c.text, p.title, p.citation_key, p.kind, p.url, p.path"


def _hit(r: sqlite3.Row, score: float) -> ChunkHit:
    return ChunkHit(
        chunk_id=r["id"],
        paper_id=r["paper_id"],
        page=r["page"],
        text=r["text"],
        title=r["title"],
        citation_key=r["citation_key"],
        score=score,
        kind=r["kind"],
        url=r["url"],
        path=r["path"],
    )


class SqliteStore:
    def __init__(self, db_path: Path | str) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if str(db_path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self._lock = threading.RLock()
        self.vec_available = self._load_sqlite_vec()
        self._init_schema()

    def _load_sqlite_vec(self) -> bool:
        try:
            import sqlite_vec

            self.conn.enable_load_extension(True)
            sqlite_vec.load(self.conn)
            self.conn.enable_load_extension(False)
            return True
        except (ImportError, AttributeError, sqlite3.OperationalError):
            return False

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS papers (
                id INTEGER PRIMARY KEY,
                path TEXT UNIQUE NOT NULL,
                citation_key TEXT,
                title TEXT NOT NULL,
                authors TEXT,
                year INTEGER,
                mtime REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS papers_citation_key ON papers(citation_key);
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                page INTEGER NOT NULL,
                text TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, tokenize='trigram');
            CREATE TABLE IF NOT EXISTS verification_cache (
                cache_key TEXT PRIMARY KEY,
                verdict_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS verification_cache_created_at
                ON verification_cache(created_at);
            """
        )
        # Migrations for databases created before user-added sources existed
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(papers)")}
        if "kind" not in cols:
            self.conn.execute(
                "ALTER TABLE papers ADD COLUMN kind TEXT NOT NULL DEFAULT 'paperpile'"
            )
        if "url" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN url TEXT")
        if "doi" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN doi TEXT")
        if "abstract" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN abstract TEXT")
        # The user's Paperpile library as listed by its API. Only `selected` ones are read in
        # full and become rows of `papers`.
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS paperpile_library (
                id TEXT PRIMARY KEY,
                citation_key TEXT NOT NULL,
                title TEXT,
                authors TEXT,
                year INTEGER,
                url TEXT,
                doi TEXT,
                abstract TEXT,
                file_id TEXT,
                file_size INTEGER NOT NULL DEFAULT 0,
                file_time REAL NOT NULL DEFAULT 0,
                folders TEXT NOT NULL DEFAULT '[]',
                added REAL NOT NULL DEFAULT 0,
                selected INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        # Sources added before they had citation keys
        for r in self.conn.execute(
            "SELECT id, kind, path, title FROM papers "
            "WHERE kind IN ('web', 'pdf') AND citation_key IS NULL"
        ).fetchall():
            key = default_key(r["kind"], r["path"], r["title"], self._key_taken)
            self.conn.execute("UPDATE papers SET citation_key = ? WHERE id = ?", (key, r["id"]))
        self.conn.commit()
        self.prune_verification_cache()

    def _key_taken(self, key: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM papers WHERE citation_key = :k "
                "UNION SELECT 1 FROM paperpile_library WHERE citation_key = :k",
                {"k": key},
            ).fetchone()
        )

    # ---- vectors --------------------------------------------------------------------------

    def _meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def _vec_table_exists(self) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_vec'"
            ).fetchone()
            is not None
        )

    @property
    def vec_model(self) -> str | None:
        """Embedding model the stored vectors belong to (None: no usable vector table)."""
        with self._lock:
            if not self.vec_available or not self._vec_table_exists():
                return None
            return self._meta("vec_model")

    @_locked
    def configure_vec(self, model: str, dim: int) -> bool:
        """Make chunks_vec hold `dim`-dim vectors of `model`. Returns True if (re)created."""
        if not self.vec_available:
            raise RuntimeError("sqlite-vec extension is not available")
        if (
            self._vec_table_exists()
            and self._meta("vec_model") == model
            and self._meta("vec_dim") == str(dim)
        ):
            return False
        self.conn.execute("DROP TABLE IF EXISTS chunks_vec")
        self.conn.execute(
            f"CREATE VIRTUAL TABLE chunks_vec USING vec0("
            f"embedding float[{int(dim)}] distance_metric=cosine)"
        )
        self.conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [("vec_model", model), ("vec_dim", str(dim))],
        )
        self.conn.commit()
        return True

    @_locked
    def chunks_missing_embedding(self, limit: int) -> list[tuple[int, str]]:
        if not self._vec_table_exists():
            return []
        rows = self.conn.execute(
            "SELECT id, text FROM chunks WHERE id NOT IN (SELECT rowid FROM chunks_vec) "
            "ORDER BY id LIMIT ?",
            (limit,),
        )
        return [(r["id"], r["text"]) for r in rows]

    @_locked
    def embedding_counts(self) -> tuple[int, int]:
        """(chunks with a vector, all chunks)."""
        total = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        if not self._vec_table_exists():
            return 0, total
        done = self.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]
        return done, total

    @_locked
    def set_embeddings(self, items: list[tuple[int, list[float]]]) -> None:
        # Chunks deleted while their batch was being embedded must not get orphan vectors
        ids = [i for i, _ in items]
        marks = ",".join("?" * len(ids))
        alive = {
            r["id"] for r in self.conn.execute(f"SELECT id FROM chunks WHERE id IN ({marks})", ids)
        }
        self.conn.execute(f"DELETE FROM chunks_vec WHERE rowid IN ({marks})", ids)
        self.conn.executemany(
            "INSERT INTO chunks_vec (rowid, embedding) VALUES (?, ?)",
            [(i, _serialize_f32(v)) for i, v in items if i in alive],
        )
        self.conn.commit()

    # ---- writes ---------------------------------------------------------------------------

    @_locked
    def get_paper(self, path: str) -> PaperMeta | None:
        row = self.conn.execute(
            f"SELECT {_PAPER_COLS} FROM papers WHERE path = ?", (path,)
        ).fetchone()
        return PaperMeta(**dict(row)) if row else None

    @_locked
    def get_paper_by_id(self, paper_id: int) -> PaperMeta | None:
        row = self.conn.execute(
            f"SELECT {_PAPER_COLS} FROM papers WHERE id = ?", (paper_id,)
        ).fetchone()
        return PaperMeta(**dict(row)) if row else None

    @_locked
    def list_papers_by_kind(self, kind: SourceKind = "paperpile") -> list[tuple[int, PaperMeta]]:
        rows = self.conn.execute(
            f"SELECT id, {_PAPER_COLS} FROM papers WHERE kind = ?", (kind,)
        ).fetchall()
        return [(r["id"], PaperMeta(**{k: r[k] for k in r.keys() if k != "id"})) for r in rows]

    @_locked
    def update_paper_meta(self, meta: PaperMeta) -> None:
        """Update bibliographic fields only (PDF unchanged, so chunks are kept)."""
        self.conn.execute(
            "UPDATE papers SET citation_key=?, title=?, authors=?, year=?, url=?, doi=?, "
            "abstract=? WHERE path=?",
            (
                meta.citation_key,
                meta.title,
                meta.authors,
                meta.year,
                meta.url,
                meta.doi,
                meta.abstract,
                meta.path,
            ),
        )
        self.conn.commit()

    @_locked
    def upsert_paper(
        self,
        meta: PaperMeta,
        pages: list[tuple[int, str]],
    ) -> int:
        """Replace a paper and all its chunks. `pages` is [(page_number, chunk_text), ...].

        Sources added in the app get a citation key, and keep it when they are added again."""
        cur = self.conn.cursor()
        row = cur.execute(
            "SELECT id, citation_key FROM papers WHERE path = ?", (meta.path,)
        ).fetchone()
        citation_key = meta.citation_key
        if citation_key is None and meta.kind in USER_SOURCE_KINDS:
            citation_key = (row and row["citation_key"]) or default_key(
                meta.kind, meta.path, meta.title, self._key_taken
            )
        values = (
            citation_key,
            meta.title,
            meta.authors,
            meta.year,
            meta.mtime,
            meta.kind,
            meta.url,
            meta.doi,
            meta.abstract,
        )
        if row:
            paper_id = row["id"]
            self._delete_chunks(paper_id)
            cur.execute(
                "UPDATE papers SET citation_key=?, title=?, authors=?, year=?, mtime=?, kind=?, "
                "url=?, doi=?, abstract=? WHERE id=?",
                (*values, paper_id),
            )
        else:
            cur.execute(
                "INSERT INTO papers (citation_key, title, authors, year, mtime, kind, url, doi, "
                "abstract, path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, meta.path),
            )
            paper_id = cur.lastrowid
        for page, text in pages:
            cur.execute(
                "INSERT INTO chunks (paper_id, page, text) VALUES (?, ?, ?)",
                (paper_id, page, text),
            )
            cur.execute("INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)", (cur.lastrowid, text))
        self.conn.commit()
        return paper_id

    @_locked
    def rename_source(self, source_id: int, citation_key: str) -> bool:
        """Change the key of a source added in the app. False when the key is in use."""
        row = self.conn.execute(
            "SELECT citation_key FROM papers WHERE id = ?", (source_id,)
        ).fetchone()
        if row["citation_key"] != citation_key:
            if self._key_taken(citation_key):
                return False
            self.conn.execute(
                "UPDATE papers SET citation_key = ? WHERE id = ?", (citation_key, source_id)
            )
            self.conn.commit()
        return True

    @_locked
    def delete_paperpile(self, citation_key: str, keep: str | None = None) -> int:
        """Delete the Paperpile rows of a citation key, except the one at the path `keep`."""
        rows = self.conn.execute(
            "SELECT id FROM papers WHERE kind = 'paperpile' AND citation_key = ? AND path IS NOT ?",
            (citation_key, keep),
        ).fetchall()
        for r in rows:
            self.delete_paper(r["id"])
        return len(rows)

    @_locked
    def delete_paper(self, paper_id: int) -> PaperMeta | None:
        """Delete a paper and its chunks. Returns what was deleted (None if it did not exist)."""
        row = self.conn.execute(
            f"SELECT {_PAPER_COLS} FROM papers WHERE id = ?", (paper_id,)
        ).fetchone()
        if not row:
            return None
        self._delete_chunks(paper_id)
        self.conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
        self.conn.commit()
        return PaperMeta(**dict(row))

    def _delete_chunks(self, paper_id: int) -> None:
        ids = [
            r["id"]
            for r in self.conn.execute("SELECT id FROM chunks WHERE paper_id = ?", (paper_id,))
        ]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        self.conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", ids)
        if self._vec_table_exists():
            self.conn.execute(f"DELETE FROM chunks_vec WHERE rowid IN ({marks})", ids)
        self.conn.execute("DELETE FROM chunks WHERE paper_id = ?", (paper_id,))

    # ---- reads ----------------------------------------------------------------------------

    @_locked
    def list_sources(self, kinds: tuple[SourceKind, ...] = USER_SOURCE_KINDS) -> list[SourceRow]:
        marks = ",".join("?" * len(kinds))
        rows = self.conn.execute(
            f"""
            SELECT p.id, p.kind, p.citation_key, p.title, p.path, p.url, p.mtime,
                COUNT(c.id) AS chunks
            FROM papers p LEFT JOIN chunks c ON c.paper_id = p.id
            WHERE p.kind IN ({marks})
            GROUP BY p.id ORDER BY p.mtime DESC
            """,
            kinds,
        )
        return [SourceRow(**dict(r)) for r in rows]

    @_locked
    def list_citations(self) -> list[CitationRow]:
        rows = self.conn.execute(
            """
            SELECT citation_key, title, authors, year
            FROM papers
            WHERE citation_key IS NOT NULL AND citation_key != ''
            GROUP BY citation_key
            ORDER BY COALESCE(year, 0) DESC, citation_key ASC
            """
        )
        return [CitationRow(**dict(r)) for r in rows]

    # ---- library at Paperpile ---------------------------------------------------------------

    @_locked
    def save_library(self, rows: list[dict[str, Any]], complete: bool) -> list[str]:
        """Store the list, keeping what is selected. Returns the citation keys of selected
        references that no longer exist (only looked for when the list is complete)."""
        cols = [c for c in _LIBRARY_COLS if c != "selected"]
        self.conn.executemany(
            f"INSERT INTO paperpile_library ({', '.join(cols)}) "
            f"VALUES ({', '.join(':' + c for c in cols)}) ON CONFLICT(id) DO UPDATE SET "
            + ", ".join(f"{c}=excluded.{c}" for c in cols if c != "id"),
            rows,
        )
        gone: list[str] = []
        if complete:
            ids = {r["id"] for r in rows}
            for r in self.conn.execute(
                "SELECT id, citation_key, selected FROM paperpile_library"
            ).fetchall():
                if r["id"] not in ids:
                    self.conn.execute("DELETE FROM paperpile_library WHERE id = ?", (r["id"],))
                    if r["selected"]:
                        gone.append(r["citation_key"])
        self.conn.commit()
        return gone

    @_locked
    def list_library(self, selected_only: bool = False) -> list[dict[str, Any]]:
        """Newest first. `content`: what is indexed under the citation key, "pdf" or "abstract"."""
        where = "WHERE l.selected = 1" if selected_only else ""
        rows = self.conn.execute(
            f"""
            SELECT {", ".join("l." + c for c in _LIBRARY_COLS)},
                CASE p.pdf WHEN 1 THEN 'pdf' WHEN 0 THEN 'abstract' END AS content
            FROM paperpile_library l
            LEFT JOIN (
                SELECT citation_key, MAX(path NOT LIKE 'bib:%') AS pdf
                FROM papers WHERE kind = 'paperpile' GROUP BY citation_key
            ) p ON p.citation_key = l.citation_key
            {where}
            ORDER BY l.added DESC, l.id
            """
        )
        return [dict(r) for r in rows]

    @_locked
    def library_counts(self) -> tuple[int, int]:
        """(listed, selected)."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(selected), 0) AS s FROM paperpile_library"
        ).fetchone()
        return row["n"], row["s"]

    @_locked
    def select_in_library(self, add: list[str], remove: list[str]) -> list[str]:
        """Returns the citation keys that are no longer selected at all."""
        for ids, value in ((remove, 0), (add, 1)):
            self.conn.executemany(
                "UPDATE paperpile_library SET selected = ? WHERE id = ?", [(value, i) for i in ids]
            )
        self.conn.commit()
        keys = {
            row["citation_key"]
            for i in remove
            for row in self.conn.execute(
                "SELECT citation_key FROM paperpile_library WHERE id = ?", (i,)
            )
        }
        kept = {
            r["citation_key"]
            for r in self.conn.execute(
                "SELECT citation_key FROM paperpile_library WHERE selected = 1"
            )
        }
        return sorted(keys - kept)

    @_locked
    def get_meta(self, key: str) -> str | None:
        return self._meta(key)

    @_locked
    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
        self.conn.commit()

    @_locked
    def paperpile_counts(self) -> PaperpileCounts:
        row = self.conn.execute(
            """
            SELECT
                COUNT(*) AS total_papers,
                COALESCE(SUM(CASE WHEN path NOT LIKE 'bib:%' THEN 1 ELSE 0 END), 0) AS pdf_papers,
                COALESCE(SUM(CASE WHEN path LIKE 'bib:%' THEN 1 ELSE 0 END), 0) AS bib_only_papers,
                COALESCE(
                    SUM(CASE WHEN citation_key IS NOT NULL THEN 1 ELSE 0 END), 0
                ) AS linked_papers,
                COALESCE(
                    SUM(CASE WHEN path NOT LIKE 'bib:%' AND citation_key IS NULL THEN 1 ELSE 0 END),
                    0
                ) AS unmatched_pdfs
            FROM papers
            WHERE kind = 'paperpile'
            """
        ).fetchone()
        chunks_row = self.conn.execute(
            """
            SELECT COUNT(c.id) AS total_chunks
            FROM chunks c JOIN papers p ON p.id = c.paper_id
            WHERE p.kind = 'paperpile'
            """
        ).fetchone()
        return PaperpileCounts(
            total_papers=row["total_papers"],
            pdf_papers=row["pdf_papers"],
            bib_only_papers=row["bib_only_papers"],
            linked_papers=row["linked_papers"],
            unmatched_pdfs=row["unmatched_pdfs"],
            total_chunks=chunks_row["total_chunks"],
        )

    @_locked
    def get_fallback_chunks(self, citation_key: str, limit: int = 2) -> list[ChunkHit]:
        """Return abstract / opening chunks of a cited paper when lexical FTS finds no hit."""
        if limit <= 0:
            return []
        hits: list[ChunkHit] = []
        papers = self.conn.execute(
            "SELECT id, title, citation_key, kind, url, path, abstract "
            "FROM papers WHERE citation_key = ?",
            (citation_key,),
        ).fetchall()
        for p in papers:
            is_pdf = not str(p["path"]).startswith("bib:")
            if p["abstract"] and is_pdf:
                hits.append(
                    ChunkHit(
                        chunk_id=-int(p["id"]),
                        paper_id=p["id"],
                        page=1 if p["kind"] in ("paperpile", "pdf") else 0,
                        text=p["abstract"],
                        title=p["title"],
                        citation_key=p["citation_key"],
                        score=0.0,
                        kind=p["kind"],
                        url=p["url"],
                        path=p["path"],
                    )
                )
            remaining = limit - len(hits)
            if remaining <= 0:
                break
            rows = self.conn.execute(
                f"""
                SELECT {_HIT_COLS}
                FROM chunks c
                JOIN papers p ON p.id = c.paper_id
                WHERE c.paper_id = ?
                ORDER BY c.page ASC, c.id ASC
                LIMIT ?
                """,
                (p["id"], remaining),
            )
            hits.extend(_hit(r, 0.0) for r in rows)
            if len(hits) >= limit:
                break
        return hits[:limit]

    @_locked
    def search_fts(
        self, query: str, limit: int = 5, citation_key: str | None = None
    ) -> list[ChunkHit]:
        match = build_fts_query(query)
        if not match:
            return []
        sql = f"""
            SELECT {_HIT_COLS}, bm25(chunks_fts) AS rank
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            JOIN papers p ON p.id = c.paper_id
            WHERE chunks_fts MATCH ?
        """
        params: list[object] = [match]
        if citation_key:
            sql += " AND p.citation_key = ?"
            params.append(citation_key)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        # bm25: lower is better
        return [_hit(r, -float(r["rank"])) for r in self.conn.execute(sql, params)]

    @_locked
    def search_vec(
        self, embedding: list[float], limit: int = 5, citation_key: str | None = None
    ) -> list[ChunkHit]:
        if not self._vec_table_exists():
            return []
        if citation_key:
            # Scan just the cited paper: a library-wide KNN could miss it entirely
            rows = self.conn.execute(
                f"""
                SELECT {_HIT_COLS}, vec_distance_cosine(v.embedding, ?) AS distance
                FROM chunks c
                JOIN papers p ON p.id = c.paper_id
                JOIN chunks_vec v ON v.rowid = c.id
                WHERE p.citation_key = ?
                ORDER BY distance
                LIMIT ?
                """,
                (_serialize_f32(embedding), citation_key, limit),
            )
            return [_hit(r, 1.0 - float(r["distance"])) for r in rows]
        rows = self.conn.execute(
            f"""
            SELECT {_HIT_COLS}, v.distance
            FROM chunks_vec v
            JOIN chunks c ON c.id = v.rowid
            JOIN papers p ON p.id = c.paper_id
            WHERE v.embedding MATCH ? AND k = ?
            ORDER BY v.distance
            """,
            (_serialize_f32(embedding), limit),
        )
        # cosine distance: 0 = same direction; score = similarity
        return [_hit(r, 1.0 - float(r["distance"])) for r in rows]

    @_locked
    def get_cached_verdict(self, cache_key: str) -> str | None:
        row = self.conn.execute(
            "SELECT verdict_json FROM verification_cache WHERE cache_key = ?", (cache_key,)
        ).fetchone()
        return str(row["verdict_json"]) if row else None

    @_locked
    def set_cached_verdict(self, cache_key: str, verdict_json: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO verification_cache (cache_key, verdict_json, created_at) "
            "VALUES (?, ?, ?)",
            (cache_key, verdict_json, time.time()),
        )
        self.conn.commit()

    @_locked
    def prune_verification_cache(self, max_rows: int = MAX_VERIFICATION_CACHE_ROWS) -> int:
        """Delete oldest cached verdicts beyond `max_rows` so the table does not grow forever."""
        cur = self.conn.execute(
            """
            DELETE FROM verification_cache
            WHERE cache_key IN (
                SELECT cache_key FROM verification_cache
                ORDER BY created_at DESC
                LIMIT -1 OFFSET ?
            )
            """,
            (max_rows,),
        )
        if cur.rowcount:
            self.conn.commit()
        return cur.rowcount

    @_locked
    def close(self) -> None:
        self.conn.close()


def _window_pieces(token: str, size: int = 4, step: int = 2) -> list[str]:
    if len(token) <= size:
        return [token]
    pieces = [token[i : i + size] for i in range(0, len(token) - size + 1, step)]
    tail = token[-size:]
    if pieces[-1] != tail:
        pieces.append(tail)
    return pieces


def build_fts_query(text: str) -> str:
    """Turn free text into an FTS5 OR-query of quoted substrings (trigram needs >= 3 chars).

    Prioritizes high-signal tokens (ASCII/numeric/hyphenated terms, kanji/katakana runs) so
    important domain words and numbers are never truncated by `_MAX_TERMS`, then fills remaining
    slots with overlapping substrings for mixed Japanese runs so particle boundaries never split
    a keyword in half.
    """
    terms: list[str] = []
    seen: set[str] = set()

    def add(piece: str) -> None:
        if len(piece) >= 3 and piece not in seen:
            seen.add(piece)
            terms.append(piece)

    # 1. High-signal terms: ASCII / hyphenated / decimal numbers, kanji runs, katakana runs
    for m in _ASCII_TERM_RE.finditer(text):
        tok = m.group()
        if len(tok) >= 3 and tok.lower() not in _EN_STOPWORDS:
            add(tok)
        if "-" in tok:
            for part in tok.split("-"):
                if len(part) >= 3 and part.lower() not in _EN_STOPWORDS:
                    add(part)

    for m in _CJK_CONTENT_RE.finditer(text):
        tok = m.group()
        for piece in [tok] if len(tok) <= 8 else _window_pieces(tok, size=4, step=2):
            add(piece)

    # 2. Overlapping 3-char windows for mixed Japanese runs (e.g. "肺がん"), skipping pure
    # hiragana noise and pieces already covered by a Priority-1 term.
    primary = list(terms)
    for tok in _TOKEN_RE.findall(text):
        if len(tok) < 3:
            continue
        if tok.isascii():
            if tok.lower() not in _EN_STOPWORDS:
                add(tok)
        else:
            pieces = [tok] if len(tok) <= 3 else _window_pieces(tok, size=3, step=1)
            for p in pieces:
                if _HIRAGANA_ONLY_RE.match(p):
                    continue
                if any(p in big for big in primary):
                    continue
                add(p)

    # Fallback if the input consisted solely of stopwords
    if not terms:
        for tok in _TOKEN_RE.findall(text):
            add(tok)

    terms = terms[:_MAX_TERMS]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def _serialize_f32(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)
