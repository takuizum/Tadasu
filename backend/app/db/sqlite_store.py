"""SQLite store for the local paper index: FTS5 (trigram) full text + sqlite-vec vectors.

The trigram tokenizer is used so Japanese text (no word boundaries) is searchable.
The vector table is created only when the sqlite-vec extension can be loaded; nothing writes
embeddings yet (embedding model is still TODO), so `search_vec` returns [] on an empty index.
"""

from __future__ import annotations

import re
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_MAX_TERMS = 24


@dataclass
class PaperMeta:
    path: str
    title: str
    citation_key: str | None = None
    authors: str | None = None
    year: int | None = None
    mtime: float = 0.0


@dataclass
class ChunkHit:
    chunk_id: int
    paper_id: int
    page: int
    text: str
    title: str
    citation_key: str | None
    score: float


class SqliteStore:
    def __init__(self, db_path: Path | str, embedding_dim: int = 768) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.embedding_dim = embedding_dim
        self.vec_enabled = self._load_sqlite_vec()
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
            """
        )
        if self.vec_enabled:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec "
                f"USING vec0(embedding float[{self.embedding_dim}])"
            )
        self.conn.commit()

    # ---- writes ---------------------------------------------------------------------------

    def get_paper(self, path: str) -> PaperMeta | None:
        row = self.conn.execute(
            "SELECT path, title, citation_key, authors, year, mtime FROM papers WHERE path = ?",
            (path,),
        ).fetchone()
        return PaperMeta(**dict(row)) if row else None

    def update_paper_meta(self, meta: PaperMeta) -> None:
        """Update bibliographic fields only (PDF unchanged, so chunks are kept)."""
        self.conn.execute(
            "UPDATE papers SET citation_key=?, title=?, authors=?, year=? WHERE path=?",
            (meta.citation_key, meta.title, meta.authors, meta.year, meta.path),
        )
        self.conn.commit()

    def upsert_paper(self, meta: PaperMeta, pages: list[tuple[int, str]]) -> int:
        """Replace a paper and all its chunks. `pages` is [(page_number, chunk_text), ...]."""
        cur = self.conn.cursor()
        row = cur.execute("SELECT id FROM papers WHERE path = ?", (meta.path,)).fetchone()
        if row:
            paper_id = row["id"]
            self._delete_chunks(paper_id)
            cur.execute(
                "UPDATE papers SET citation_key=?, title=?, authors=?, year=?, mtime=? WHERE id=?",
                (meta.citation_key, meta.title, meta.authors, meta.year, meta.mtime, paper_id),
            )
        else:
            cur.execute(
                "INSERT INTO papers (path, citation_key, title, authors, year, mtime) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (meta.path, meta.citation_key, meta.title, meta.authors, meta.year, meta.mtime),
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

    def _delete_chunks(self, paper_id: int) -> None:
        ids = [
            r["id"]
            for r in self.conn.execute("SELECT id FROM chunks WHERE paper_id = ?", (paper_id,))
        ]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        self.conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", ids)
        if self.vec_enabled:
            self.conn.execute(f"DELETE FROM chunks_vec WHERE rowid IN ({marks})", ids)
        self.conn.execute("DELETE FROM chunks WHERE paper_id = ?", (paper_id,))

    def set_embedding(self, chunk_id: int, embedding: list[float]) -> None:
        if not self.vec_enabled:
            raise RuntimeError("sqlite-vec is not available")
        self.conn.execute(
            "INSERT OR REPLACE INTO chunks_vec (rowid, embedding) VALUES (?, ?)",
            (chunk_id, _serialize_f32(embedding)),
        )
        self.conn.commit()

    # ---- reads ----------------------------------------------------------------------------

    def search_fts(
        self, query: str, limit: int = 5, citation_key: str | None = None
    ) -> list[ChunkHit]:
        match = build_fts_query(query)
        if not match:
            return []
        sql = """
            SELECT c.id, c.paper_id, c.page, c.text, p.title, p.citation_key,
                   bm25(chunks_fts) AS rank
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
        return [
            ChunkHit(
                chunk_id=r["id"],
                paper_id=r["paper_id"],
                page=r["page"],
                text=r["text"],
                title=r["title"],
                citation_key=r["citation_key"],
                score=-float(r["rank"]),  # bm25: lower is better
            )
            for r in self.conn.execute(sql, params)
        ]

    def search_vec(self, embedding: list[float], limit: int = 5) -> list[ChunkHit]:
        if not self.vec_enabled:
            return []
        rows = self.conn.execute(
            """
            SELECT c.id, c.paper_id, c.page, c.text, p.title, p.citation_key, v.distance
            FROM chunks_vec v
            JOIN chunks c ON c.id = v.rowid
            JOIN papers p ON p.id = c.paper_id
            WHERE v.embedding MATCH ? AND k = ?
            ORDER BY v.distance
            """,
            (_serialize_f32(embedding), limit),
        )
        return [
            ChunkHit(
                chunk_id=r["id"],
                paper_id=r["paper_id"],
                page=r["page"],
                text=r["text"],
                title=r["title"],
                citation_key=r["citation_key"],
                score=-float(r["distance"]),
            )
            for r in rows
        ]

    def close(self) -> None:
        self.conn.close()


def build_fts_query(text: str) -> str:
    """Turn free text into an FTS5 OR-query of quoted substrings (trigram needs >= 3 chars).

    Long tokens (e.g. Japanese runs with no spaces) are cut into 4-char pieces so that
    partial overlap still matches; bm25 then ranks chunks sharing more pieces higher.
    """
    terms: list[str] = []
    for tok in _TOKEN_RE.findall(text):
        if len(tok) < 3:
            continue
        pieces = [tok] if len(tok) <= 8 else [tok[i : i + 4] for i in range(0, len(tok) - 2, 4)]
        for p in pieces:
            if len(p) >= 3 and p not in terms:
                terms.append(p)
    terms = terms[:_MAX_TERMS]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def _serialize_f32(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)
