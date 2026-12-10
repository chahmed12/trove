"""Local retrieval index and cited answers (RAG) over supported documents.

Text is chunked, embedded with local Ollama embeddings and stored in a small
SQLite database under the trove data directory. Queries embed locally, rank
chunks by cosine similarity and ask a local chat model to answer only from the
retrieved passages, with numbered citations. No document content leaves the
machine except to the configured Ollama host.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trove.core import organize
from trove.core import revise as revise_mod
from trove.core.config import data_dir
from trove.core.organize import Document

INDEX_VERSION = "4"
VECTOR_FORMAT = "f32le"
DEFAULT_EMBED_TIMEOUT = 60.0
DEFAULT_CHAT_TIMEOUT = 120.0
DEFAULT_TOP = 5
MAX_TOP = 20
DEFAULT_MAX_FILES = 500
MAX_DOC_CHARS = 200_000
CHUNK_SIZE = 1200
CHUNK_OVERLAP = 200
EMBED_BATCH = 32
CACHE_LOOKUP_BATCH = 500
DEFAULT_CACHE_MAX_ROWS = 50_000
SNIPPET_DISPLAY = 280
HYBRID_RRF_K = 60
SEARCH_MODES = ("hybrid", "lexical", "semantic")

EmbeddingFn = Callable[[Sequence[str], str, str, float], list[list[float]]]
ChatFn = Callable[[Sequence[Mapping[str, str]], str, str, float], str]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    text_hash TEXT NOT NULL,
    catalog_content_id INTEGER,
    content_hash TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    chunks INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL,
    chunk_hash TEXT,
    embedding BLOB,
    UNIQUE(document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    path UNINDEXED,
    text,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS embedding_cache (
    model TEXT NOT NULL,
    chunk_hash TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    last_used TEXT NOT NULL,
    PRIMARY KEY (model, chunk_hash)
);
CREATE TABLE IF NOT EXISTS index_stages (
    stage TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'
);
"""


class RagError(RuntimeError):
    """Raised when the local index cannot be built or queried."""


@dataclass
class SearchHit:
    path: str
    text: str
    score: float
    ordinal: int

    def snippet(self, limit: int = SNIPPET_DISPLAY) -> str:
        text = re.sub(r"\s+", " ", self.text).strip()
        if len(text) <= limit:
            return text
        return text[:limit].rstrip() + "..."

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "score": round(self.score, 4),
            "ordinal": self.ordinal,
            "text": self.text,
        }


@dataclass
class SearchOutcome:
    query: str
    hits: list[SearchHit]
    mode: str
    warning: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "query": self.query,
            "mode": self.mode,
            "warning": self.warning,
            "count": len(self.hits),
            "results": [hit.to_dict() for hit in self.hits],
        }


@dataclass
class IndexStats:
    path: str
    model: str
    built_at: str
    documents_scanned: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    chunks_indexed: int = 0
    chunks_embedded: int = 0
    reused_chunks: int = 0
    chunks_total: int = 0
    embedded_chunks: int = 0
    semantic_skipped: bool = False
    semantic_skipped_chunks: int = 0
    resumed_documents: int = 0
    resumed_chunks: int = 0
    cache_evicted: int = 0
    cache_expired: int = 0
    optimized: bool = False
    coverage: float = 0.0
    stages: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "model": self.model,
            "built_at": self.built_at,
            "documents_scanned": self.documents_scanned,
            "added": self.added,
            "updated": self.updated,
            "removed": self.removed,
            "skipped": self.skipped,
            "chunks_indexed": self.chunks_indexed,
            "chunks_embedded": self.chunks_embedded,
            "reused_chunks": self.reused_chunks,
            "chunks_total": self.chunks_total,
            "embedded_chunks": self.embedded_chunks,
            "semantic_skipped": self.semantic_skipped,
            "semantic_skipped_chunks": self.semantic_skipped_chunks,
            "resumed_documents": self.resumed_documents,
            "resumed_chunks": self.resumed_chunks,
            "cache_evicted": self.cache_evicted,
            "cache_expired": self.cache_expired,
            "optimized": self.optimized,
            "coverage": round(self.coverage, 4),
            "stages": dict(self.stages),
            "warnings": list(self.warnings),
        }


@dataclass
class IndexInfo:
    path: str
    exists: bool
    documents: int = 0
    chunks: int = 0
    embedded_chunks: int = 0
    coverage: float = 0.0
    model: str = ""
    built_at: str = ""
    stages: dict[str, str] = field(default_factory=dict)
    index_version: str = ""
    vector_format: str = ""
    cache_rows: int = 0
    db_size: int = 0
    journal_mode: str = ""
    optimized_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "exists": self.exists,
            "documents": self.documents,
            "chunks": self.chunks,
            "embedded_chunks": self.embedded_chunks,
            "coverage": round(self.coverage, 4),
            "model": self.model,
            "built_at": self.built_at,
            "stages": dict(self.stages),
            "index_version": self.index_version,
            "vector_format": self.vector_format,
            "cache_rows": self.cache_rows,
            "db_size": self.db_size,
            "journal_mode": self.journal_mode,
            "optimized_at": self.optimized_at,
        }


@dataclass
class Answer:
    question: str
    answer: str
    model: str
    created: str
    sources: list[SearchHit] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "question": self.question,
            "answer": self.answer,
            "model": self.model,
            "created": self.created,
            "sources": [source.to_dict() for source in self.sources],
        }


@dataclass
class _PendingDocument:
    path: str
    text_hash: str
    chunks: list[str]
    catalog_content_id: int | None = None
    content_hash: str | None = None
    chunk_hashes: list[str] = field(default_factory=list)
    vectors: list[list[float] | None] = field(default_factory=list)
    reused: list[bool] = field(default_factory=list)
    write_lexical: bool = True


def index_path() -> Path:
    return Path(data_dir()) / "index.sqlite3"


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row["name"] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _upgrade_v2_columns(conn: sqlite3.Connection) -> None:
    with conn:
        if not _has_column(conn, "documents", "catalog_content_id"):
            conn.execute("ALTER TABLE documents ADD COLUMN catalog_content_id INTEGER")
        if not _has_column(conn, "documents", "content_hash"):
            conn.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT")
        if not _has_column(conn, "chunks", "chunk_hash"):
            conn.execute("ALTER TABLE chunks ADD COLUMN chunk_hash TEXT")


def _backfill_v2_cache(conn: sqlite3.Connection) -> None:
    meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
    model = meta.get("embed_model", "")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    hashes: list[tuple[str, int]] = []
    cache_rows: list[tuple[str, str, int, bytes, str]] = []
    for row in conn.execute("SELECT id, text, embedding FROM chunks"):
        chunk_hash = _hash_text(row["text"])
        hashes.append((chunk_hash, int(row["id"])))
        if not model or row["embedding"] is None:
            continue
        vector = _decode_vector(row["embedding"])
        if not vector:
            continue
        cache_rows.append((model, chunk_hash, len(vector), _encode_vector(vector), now))
    with conn:
        if hashes:
            conn.executemany("UPDATE chunks SET chunk_hash = ? WHERE id = ?", hashes)
        if cache_rows:
            conn.executemany(
                "INSERT OR REPLACE INTO embedding_cache "
                "(model, chunk_hash, dimensions, embedding, last_used) VALUES (?, ?, ?, ?, ?)",
                cache_rows,
            )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('index_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (INDEX_VERSION,),
        )


def _migrate_vectors(conn: sqlite3.Connection) -> None:
    chunk_updates: list[tuple[bytes | None, int]] = []
    cache_updates: list[tuple[bytes, int, str, str, str]] = []
    cache_deletes: list[tuple[str, str]] = []
    for row in conn.execute("SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL"):
        if isinstance(row["embedding"], (bytes, bytearray, memoryview)):
            continue
        vector = _decode_vector(row["embedding"])
        chunk_updates.append((_encode_vector(vector) if vector else None, int(row["id"])))
    for row in conn.execute("SELECT model, chunk_hash, embedding FROM embedding_cache"):
        if isinstance(row["embedding"], (bytes, bytearray, memoryview)):
            continue
        vector = _decode_vector(row["embedding"])
        if not vector:
            cache_deletes.append((str(row["model"]), str(row["chunk_hash"])))
            continue
        cache_updates.append(
            (
                _encode_vector(vector),
                len(vector),
                str(row["model"]),
                str(row["chunk_hash"]),
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
        )
    with conn:
        if chunk_updates:
            conn.executemany("UPDATE chunks SET embedding = ? WHERE id = ?", chunk_updates)
        if cache_updates:
            conn.executemany(
                "UPDATE embedding_cache SET embedding = ?, dimensions = ?, last_used = ? "
                "WHERE model = ? AND chunk_hash = ?",
                [
                    (embedding, dimensions, used_at, model, chunk_hash)
                    for embedding, dimensions, model, chunk_hash, used_at in cache_updates
                ],
            )
        if cache_deletes:
            conn.executemany(
                "DELETE FROM embedding_cache WHERE model = ? AND chunk_hash = ?",
                cache_deletes,
            )
        _set_meta(conn, "vector_format", VECTOR_FORMAT)
        _set_meta(conn, "index_version", INDEX_VERSION)


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL keeps readers from blocking the writer; the index is rebuildable, so
    # NORMAL synchronous mode is an acceptable trade-off. Both are best-effort:
    # network filesystems may refuse WAL and fall back to the rollback journal.
    try:
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() == "wal":
            conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.DatabaseError:
        pass
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    row = conn.execute("SELECT value FROM meta WHERE key = 'index_version'").fetchone()
    previous = row["value"] if row is not None else None
    if previous == "2":
        _upgrade_v2_columns(conn)
        conn.executescript(SCHEMA)
        _backfill_v2_cache(conn)
        _migrate_vectors(conn)
    elif previous == "3":
        conn.executescript(SCHEMA)
        _migrate_vectors(conn)
    elif previous is not None and previous != INDEX_VERSION:
        conn.executescript(
            "DROP TABLE IF EXISTS embedding_cache;"
            "DROP TABLE IF EXISTS chunks_fts;"
            "DROP TABLE IF EXISTS chunks;"
            "DROP TABLE IF EXISTS documents;"
            "DROP TABLE IF EXISTS index_stages;"
            "DELETE FROM meta;"
        )
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO meta (key, value) VALUES ('migrated_from', ?)", (previous,))
        conn.commit()
    else:
        conn.executescript(SCHEMA)
    return conn


def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _set_stage(
    conn: sqlite3.Connection,
    stage: str,
    status: str,
    detail: Mapping[str, object] | None = None,
) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO index_stages (stage, status, updated_at, detail) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(stage) DO UPDATE SET status = excluded.status, "
        "updated_at = excluded.updated_at, detail = excluded.detail",
        (stage, status, now, json.dumps(dict(detail or {}), separators=(",", ":"))),
    )


def _read_stages(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        row["stage"]: row["status"]
        for row in conn.execute("SELECT stage, status FROM index_stages")
    }


def record_stage(
    stage: str,
    status: str,
    detail: Mapping[str, object] | None = None,
    db_path: Path | None = None,
) -> None:
    """Record the status of an independent pipeline stage."""
    target = Path(db_path) if db_path is not None else index_path()
    conn = _connect(target)
    try:
        with conn:
            _set_stage(conn, stage, status, detail)
    finally:
        conn.close()


def _normalize_path(path: str | Path) -> str:
    target = Path(path)
    try:
        return str(target.resolve())
    except OSError:
        return str(target)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encode_vector(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *(float(value) for value in vector))


def _decode_vector(value: object) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        if not data or len(data) % 4:
            return None
        try:
            return [float(item) for item in struct.unpack(f"<{len(data) // 4}f", data)]
        except (OverflowError, struct.error):
            return None
    try:
        parsed = json.loads(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    try:
        return [float(item) for item in parsed]
    except (TypeError, ValueError):
        return None


def _vector_payload(value: object) -> bytes | list[float] | None:
    """Keep BLOBs packed for the NumPy path, decode legacy JSON immediately."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        if not data or len(data) % 4:
            return None
        return data
    return _decode_vector(value)


def _root_keys(roots: Sequence[str | Path] | None) -> list[str]:
    return [_normalize_path(root) for root in roots] if roots else []


def _under_any(path: str, roots: Sequence[str]) -> bool:
    candidate = os.path.normcase(path)
    for root in roots:
        normalized = os.path.normcase(root)
        try:
            if os.path.commonpath([candidate, normalized]) == normalized:
                return True
        except ValueError:
            continue
    return False


def _load_embedding_cache(
    conn: sqlite3.Connection,
    model: str,
    chunk_hashes: Sequence[str],
    used_at: str | None = None,
) -> dict[str, list[float]]:
    unique = list(dict.fromkeys(chunk_hashes))
    cached: dict[str, list[float]] = {}
    for start in range(0, len(unique), CACHE_LOOKUP_BATCH):
        batch = unique[start : start + CACHE_LOOKUP_BATCH]
        placeholders = ",".join("?" for _ in batch)
        rows = conn.execute(
            "SELECT chunk_hash, embedding FROM embedding_cache "
            f"WHERE model = ? AND chunk_hash IN ({placeholders})",
            (model, *batch),
        ).fetchall()
        for row in rows:
            vector = _decode_vector(row["embedding"])
            if vector:
                cached[str(row["chunk_hash"])] = vector
        if used_at is not None and rows:
            found = [str(row["chunk_hash"]) for row in rows]
            placeholders = ",".join("?" for _ in found)
            conn.execute(
                "UPDATE embedding_cache SET last_used = ? "
                f"WHERE model = ? AND chunk_hash IN ({placeholders})",
                (used_at, model, *found),
            )
    return cached


def _store_embedding_cache(
    conn: sqlite3.Connection,
    model: str,
    chunk_hash: str,
    vector: Sequence[float],
    used_at: str,
) -> None:
    conn.execute(
        "INSERT INTO embedding_cache (model, chunk_hash, dimensions, embedding, last_used) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(model, chunk_hash) DO UPDATE SET "
        "dimensions = excluded.dimensions, embedding = excluded.embedding, "
        "last_used = excluded.last_used",
        (
            model,
            chunk_hash,
            len(vector),
            _encode_vector(vector),
            used_at,
        ),
    )


def _evict_embedding_cache(
    conn: sqlite3.Connection,
    model: str,
    max_rows: int,
    max_age_days: int = 0,
) -> tuple[int, int]:
    """Drop expired cache rows, then enforce the row cap; return (evicted, expired)."""
    expired = 0
    if max_age_days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat(
            timespec="seconds"
        )
        cursor = conn.execute(
            "DELETE FROM embedding_cache WHERE model = ? AND last_used < ?",
            (model, cutoff),
        )
        expired = max(0, int(cursor.rowcount))
    if max_rows <= 0:
        return 0, expired
    total = int(
        conn.execute("SELECT COUNT(*) FROM embedding_cache WHERE model = ?", (model,)).fetchone()[0]
    )
    if total <= max_rows:
        return 0, expired
    conn.execute(
        "DELETE FROM embedding_cache WHERE model = ? AND rowid NOT IN ("
        "SELECT rowid FROM embedding_cache WHERE model = ? "
        "ORDER BY last_used DESC, rowid DESC LIMIT ?)",
        (model, model, max_rows),
    )
    return total - max_rows, expired


def _optimize_index(conn: sqlite3.Connection) -> str:
    """Compact the FTS5 index and refresh SQLite statistics."""
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
    conn.execute("ANALYZE")
    conn.execute("PRAGMA optimize")
    conn.commit()
    with contextlib.suppress(sqlite3.DatabaseError):  # busy or non-WAL database
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _set_meta(conn, "optimized_at", now)
    conn.commit()
    return now


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def _fallback_rank(
    query_vector: Sequence[float],
    vectors: Sequence[bytes | Sequence[float]],
) -> list[float]:
    scores: list[float] = []
    for vector in vectors:
        decoded = _decode_vector(vector) if isinstance(vector, bytes) else list(vector)
        scores.append(_cosine(query_vector, decoded) if decoded else 0.0)
    return scores


def _rank_vectors(
    query_vector: Sequence[float],
    vectors: Sequence[bytes | Sequence[float]],
) -> list[float]:
    """Return cosine scores, using NumPy when the optional extra is installed."""
    if not vectors:
        return []
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - depends on the optional search extra
        return _fallback_rank(query_vector, vectors)
    query = np.asarray(query_vector, dtype=float)
    if query.ndim != 1 or query.shape[0] == 0:
        return [0.0 for _ in vectors]
    packed: list[bytes] = []
    for vector in vectors:
        if not isinstance(vector, bytes):
            packed = []
            break
        packed.append(vector)
    if packed:
        width = len(query_vector)
        if any(len(vector) != width * 4 for vector in packed):
            return _fallback_rank(query_vector, vectors)
        matrix = np.frombuffer(b"".join(packed), dtype="<f4").reshape(len(packed), width)
    else:
        try:
            matrix = np.asarray(vectors, dtype=float)
        except (TypeError, ValueError):  # pragma: no cover - ragged / corrupted vectors
            return _fallback_rank(query_vector, vectors)
        if matrix.ndim != 2 or matrix.shape[1] != query.shape[0]:
            return _fallback_rank(query_vector, vectors)
    query_norm = float(np.linalg.norm(query))
    if query_norm == 0.0:
        return [0.0 for _ in vectors]
    norms = np.linalg.norm(matrix, axis=1)
    norms[norms == 0.0] = 1.0
    scores = (matrix @ query) / (norms * query_norm)
    np.clip(scores, -1.0, 1.0, out=scores)
    return [float(score) for score in scores]


def chunk_text(
    text: str,
    size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    """Split text into overlapping word-boundary windows."""
    if size < 1:
        raise RagError("Taille de bloc invalide.")
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= size:
        return [cleaned]

    overlap = max(0, min(overlap, size - 1))
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + size, len(cleaned))
        if end < len(cleaned):
            boundary = cleaned.rfind(" ", start + size // 2, end)
            if boundary > start:
                end = boundary
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(cleaned):
            break
        next_start = max(end - overlap, start + 1)
        space = cleaned.find(" ", next_start)
        if space != -1 and space - next_start < 40:
            next_start = space + 1
        start = next_start
    return chunks


def collect_files(
    paths: Sequence[str | Path],
    recursive: bool = True,
    max_files: int = DEFAULT_MAX_FILES,
    limit: int = MAX_DOC_CHARS,
) -> tuple[list[Document], list[str]]:
    """Collect supported documents from several files/directories."""
    warnings: list[str] = []
    candidates: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = _normalize_path(path)
        if key in seen:
            return
        seen.add(key)
        candidates.append(path)

    for raw in paths:
        base = Path(raw).expanduser()
        if not base.exists():
            warnings.append(f"Introuvable : {base}")
            continue
        if base.is_file():
            if base.suffix.lower() in organize.SUPPORTED_EXTENSIONS:
                add(base)
            else:
                warnings.append(f"Format non supporte : {base}")
            continue
        iterator = base.rglob("*") if recursive else base.glob("*")
        for child in iterator:
            if child.is_file() and child.suffix.lower() in organize.SUPPORTED_EXTENSIONS:
                add(child)

    ordered = sorted(candidates)
    if max_files < 1:
        warnings.append("Limite de documents invalide, aucun document retenu.")
        ordered = []
    elif len(ordered) > max_files:
        warnings.append(f"{len(ordered) - max_files} document(s) ignore(s) (limite {max_files}).")
        ordered = ordered[:max_files]

    documents: list[Document] = []
    empty = 0
    for path in ordered:
        text = organize.read_snippet(path, limit)
        if text.strip():
            documents.append(Document(path=path, text=text))
        else:
            empty += 1
    if empty:
        warnings.append(f"{empty} document(s) vide(s) ou illisible(s) ignore(s).")
    return documents, warnings


def build_index(
    documents: Sequence[Document],
    model: str,
    host: str = "http://127.0.0.1:11434",
    db_path: Path | None = None,
    rebuild: bool = False,
    timeout: float = DEFAULT_EMBED_TIMEOUT,
    embedder: EmbeddingFn | None = None,
    batch_size: int = EMBED_BATCH,
    budget: float | None = None,
    semantic: bool = True,
    roots: Sequence[str | Path] | None = None,
    prune_missing: bool = True,
    content_ids: Mapping[str, int | None] | None = None,
    content_hashes: Mapping[str, str | None] | None = None,
    cache_max_rows: int = DEFAULT_CACHE_MAX_ROWS,
    cache_max_age_days: int = 0,
    optimize: bool = False,
) -> IndexStats:
    """Build lexical and semantic index stages; unchanged documents are skipped."""
    if not model:
        raise RagError("Modele d'embedding requis.")
    if not documents:
        raise RagError("Aucun document a indexer.")
    if batch_size < 1:
        raise RagError("Taille de lot invalide.")
    if budget is not None and budget < 0:
        raise RagError("Budget invalide.")
    if cache_max_rows < 0:
        raise RagError("Limite du cache d'embeddings invalide.")
    if cache_max_age_days < 0:
        raise RagError("Duree de retention du cache d'embeddings invalide.")

    target = Path(db_path) if db_path is not None else index_path()
    warnings: list[str] = []
    unique: dict[str, Document] = {}
    for document in documents:
        unique.setdefault(_normalize_path(document.path), document)
    content_id_map = {
        _normalize_path(path): content_id for path, content_id in (content_ids or {}).items()
    }
    content_hash_map = {
        _normalize_path(path): content_hash for path, content_hash in (content_hashes or {}).items()
    }

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn = _connect(target)
    try:
        meta = _read_meta(conn)
        reset = rebuild
        if meta.get("migrated_from"):
            reset = True
            warnings.append("Ancien format d'index detecte : reconstruction complete.")
        if not reset and meta.get("index_version") not in (None, INDEX_VERSION):
            reset = True
            warnings.append("Ancien format d'index detecte : reconstruction complete.")
        if not reset and meta.get("embed_model") not in (None, model):
            reset = True
            warnings.append(
                f"Modele d'embedding change ({meta.get('embed_model')} -> {model}) : "
                "reconstruction complete."
            )
        existing = (
            {}
            if reset
            else {
                row["path"]: row
                for row in conn.execute(
                    "SELECT id, path, text_hash, catalog_content_id, content_hash FROM documents"
                )
            }
        )

        pending: list[_PendingDocument] = []
        added = 0
        updated = 0
        skipped = 0
        for key, document in unique.items():
            chunks = chunk_text(document.text)
            if not chunks:
                skipped += 1
                warnings.append(f"{document.path.name}: document vide, ignore.")
                continue
            digest = _hash_text(document.text)
            previous = existing.get(key)
            if key in content_id_map:
                catalog_content_id = content_id_map[key]
            elif previous is not None and previous["catalog_content_id"] is not None:
                catalog_content_id = int(previous["catalog_content_id"])
            else:
                catalog_content_id = None
            if key in content_hash_map:
                content_hash = content_hash_map[key]
            elif previous is not None:
                content_hash = str(previous["content_hash"]) if previous["content_hash"] else None
            else:
                content_hash = None
            if previous is not None and previous["text_hash"] == digest:
                missing = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM chunks WHERE document_id = ? AND embedding IS NULL",
                        (previous["id"],),
                    ).fetchone()[0]
                )
                if missing and semantic:
                    pending.append(
                        _PendingDocument(
                            path=key,
                            text_hash=digest,
                            chunks=chunks,
                            catalog_content_id=catalog_content_id,
                            content_hash=content_hash,
                            write_lexical=False,
                        )
                    )
                else:
                    skipped += 1
                continue
            if previous is not None:
                updated += 1
            else:
                added += 1
            pending.append(
                _PendingDocument(
                    path=key,
                    text_hash=digest,
                    chunks=chunks,
                    catalog_content_id=catalog_content_id,
                    content_hash=content_hash,
                )
            )

        removed_paths: list[str] = []
        if not reset and prune_missing and roots:
            active_roots = [
                _normalize_path(root) for root in roots if Path(root).expanduser().exists()
            ]
            if active_roots:
                removed_paths = sorted(
                    path
                    for path in existing
                    if path not in unique and _under_any(path, active_roots)
                )
        removed = len(removed_paths)

        resumed_documents = sum(1 for item in pending if not item.write_lexical)
        resumed_chunks = sum(len(item.chunks) for item in pending if not item.write_lexical)

        cache_updates: dict[str, list[float]] = {}
        for item in pending:
            item.chunk_hashes = [_hash_text(chunk) for chunk in item.chunks]
            item.vectors = [None] * len(item.chunks)
            item.reused = [False] * len(item.chunks)
        embedded_total = 0
        semantic_skipped = False
        semantic_status = "ok"
        if pending and not semantic:
            semantic_skipped = True
            semantic_status = "skipped"
            warnings.append("Etape semantique desactivee : index lexical seulement.")
        elif pending:
            embed_fn = embedder or organize.ollama_embed
            deadline = time.monotonic() + budget if budget else None
            cached = _load_embedding_cache(
                conn,
                model,
                [chunk_hash for item in pending for chunk_hash in item.chunk_hashes],
                now,
            )
            flat: list[tuple[_PendingDocument, int, str, str]] = []
            for item in pending:
                for ordinal, (chunk, chunk_hash) in enumerate(
                    zip(item.chunks, item.chunk_hashes, strict=True)
                ):
                    vector = cached.get(chunk_hash)
                    if vector is not None:
                        item.vectors[ordinal] = vector
                        item.reused[ordinal] = True
                    else:
                        flat.append((item, ordinal, chunk, chunk_hash))
            stop_reason = ""
            for start in range(0, len(flat), batch_size):
                if deadline is not None and time.monotonic() >= deadline:
                    stop_reason = "budget"
                    break
                batch = flat[start : start + batch_size]
                try:
                    fresh = embed_fn(
                        [chunk for _item, _ordinal, chunk, _chunk_hash in batch],
                        model,
                        host,
                        timeout,
                    )
                except organize.EmbeddingError as exc:
                    if embedder is not None:
                        raise
                    stop_reason = f"ollama: {exc}"
                    break
                if len(fresh) != len(batch):
                    raise RagError("Reponse d'embedding incomplete.")
                for (item, ordinal, _chunk, chunk_hash), embedding in zip(
                    batch, fresh, strict=True
                ):
                    vector = [float(value) for value in embedding]
                    item.vectors[ordinal] = vector
                    cache_updates[chunk_hash] = vector

            if stop_reason:
                semantic_skipped = True
                warnings.append(
                    "Etape semantique incomplete "
                    f"({stop_reason}) : les passages restants restent lexicaux."
                )
                for item in pending:
                    if item.write_lexical:
                        continue
                    if any(candidate is None for candidate in item.vectors):
                        item.write_lexical = False
                        item.vectors = []
                        item.reused = []

        dimensions = 0
        written_items = [item for item in pending if item.write_lexical or item.vectors]
        for item in written_items:
            for candidate in item.vectors:
                if candidate is None:
                    continue
                if dimensions == 0:
                    dimensions = len(candidate)
                elif len(candidate) != dimensions:
                    raise RagError("Dimensions d'embedding incoherentes.")
        embedded_total = sum(
            1 for item in written_items for candidate in item.vectors if candidate is not None
        )
        reused_total = sum(
            1
            for item in written_items
            for candidate, reused in zip(item.vectors, item.reused, strict=True)
            if candidate is not None and reused
        )
        fresh_total = embedded_total - reused_total
        if dimensions < 1 and embedded_total:
            raise RagError("Dimensions d'embedding incoherentes.")
        if semantic_skipped:
            semantic_status = "partial" if embedded_total else "skipped"

        written = False
        lexical_chunks = 0
        cache_evicted = 0
        cache_expired = 0
        with conn:
            if reset:
                conn.execute("DELETE FROM chunks_fts")
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM documents")
                conn.execute("DELETE FROM index_stages")
                conn.execute("DELETE FROM meta")
            if removed_paths:
                conn.executemany(
                    "DELETE FROM chunks_fts WHERE path = ?",
                    [(path,) for path in removed_paths],
                )
                conn.executemany(
                    "DELETE FROM documents WHERE path = ?",
                    [(path,) for path in removed_paths],
                )
            for item in pending:
                if not item.write_lexical and not item.vectors:
                    continue
                written = True
                lexical_chunks += len(item.chunks)
                conn.execute("DELETE FROM chunks_fts WHERE path = ?", (item.path,))
                conn.execute("DELETE FROM documents WHERE path = ?", (item.path,))
                try:
                    stat = Path(item.path).stat()
                    size = stat.st_size
                    mtime = stat.st_mtime
                except OSError:
                    size = 0
                    mtime = 0.0
                cursor = conn.execute(
                    "INSERT INTO documents "
                    "(path, text_hash, catalog_content_id, content_hash, size, mtime, chunks, "
                    "indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item.path,
                        item.text_hash,
                        item.catalog_content_id,
                        item.content_hash,
                        size,
                        mtime,
                        len(item.chunks),
                        now,
                    ),
                )
                document_id = cursor.lastrowid
                for ordinal, (chunk, chunk_hash, stored) in enumerate(
                    zip(item.chunks, item.chunk_hashes, item.vectors, strict=True)
                ):
                    chunk_cursor = conn.execute(
                        "INSERT INTO chunks "
                        "(document_id, ordinal, text, chunk_hash, embedding) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            document_id,
                            ordinal,
                            chunk,
                            chunk_hash,
                            _encode_vector(stored) if stored is not None else None,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO chunks_fts (chunk_id, path, text) VALUES (?, ?, ?)",
                        (chunk_cursor.lastrowid, item.path, chunk),
                    )
            for chunk_hash, vector in cache_updates.items():
                _store_embedding_cache(conn, model, chunk_hash, vector, now)
            cache_evicted, cache_expired = _evict_embedding_cache(
                conn, model, cache_max_rows, cache_max_age_days
            )
            _set_meta(conn, "index_version", INDEX_VERSION)
            _set_meta(conn, "vector_format", VECTOR_FORMAT)
            _set_meta(conn, "embed_model", model)
            _set_meta(conn, "built_at", now)
            if dimensions:
                _set_meta(conn, "dimensions", str(dimensions))
            elif reset:
                _set_meta(conn, "dimensions", "0")
            if written:
                _set_meta(conn, "lexical_built_at", now)
            if embedded_total:
                _set_meta(conn, "semantic_built_at", now)
            _set_meta(conn, "semantic_skipped", "1" if semantic_skipped else "0")
            _set_stage(
                conn,
                "lexical",
                "ok",
                {
                    "documents": len(pending),
                    "chunks": lexical_chunks,
                    "removed": removed,
                    "reused": reused_total,
                },
            )
            _set_stage(
                conn,
                "semantic",
                semantic_status,
                {
                    "embedded": embedded_total,
                    "computed": fresh_total,
                    "reused": reused_total,
                    "skipped": semantic_skipped,
                },
            )

        optimized = False
        if optimize:
            _optimize_index(conn)
            optimized = True

        chunks_total = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        embedded_chunks = int(
            conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        )
        stages = _read_stages(conn)
    finally:
        conn.close()

    coverage = embedded_chunks / chunks_total if chunks_total else 0.0
    return IndexStats(
        path=str(target),
        model=model,
        built_at=now,
        documents_scanned=len(unique),
        added=added,
        updated=updated,
        removed=removed,
        skipped=skipped,
        chunks_indexed=embedded_total,
        chunks_embedded=fresh_total,
        reused_chunks=reused_total,
        chunks_total=chunks_total,
        embedded_chunks=embedded_chunks,
        semantic_skipped=semantic_skipped,
        semantic_skipped_chunks=max(0, chunks_total - embedded_chunks),
        resumed_documents=resumed_documents,
        resumed_chunks=resumed_chunks,
        cache_evicted=cache_evicted,
        cache_expired=cache_expired,
        optimized=optimized,
        coverage=coverage,
        stages=stages,
        warnings=warnings,
    )


def index_info(db_path: Path | None = None) -> IndexInfo:
    target = Path(db_path) if db_path is not None else index_path()
    if not target.exists():
        return IndexInfo(path=str(target), exists=False)
    conn = _connect(target)
    try:
        meta = _read_meta(conn)
        documents = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        embedded_chunks = int(
            conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        )
        cache_rows = int(conn.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0])
        db_size = int(conn.execute("PRAGMA page_count").fetchone()[0]) * int(
            conn.execute("PRAGMA page_size").fetchone()[0]
        )
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        stages = _read_stages(conn)
    finally:
        conn.close()
    return IndexInfo(
        path=str(target),
        exists=True,
        documents=documents,
        chunks=chunks,
        embedded_chunks=embedded_chunks,
        coverage=embedded_chunks / chunks if chunks else 0.0,
        model=meta.get("embed_model", ""),
        built_at=meta.get("built_at", ""),
        stages=stages,
        index_version=meta.get("index_version", ""),
        vector_format=meta.get("vector_format", ""),
        cache_rows=cache_rows,
        db_size=db_size,
        journal_mode=journal_mode,
        optimized_at=meta.get("optimized_at", ""),
    )


def search(
    question: str,
    model: str,
    host: str = "http://127.0.0.1:11434",
    db_path: Path | None = None,
    top_k: int = DEFAULT_TOP,
    timeout: float = DEFAULT_EMBED_TIMEOUT,
    embedder: EmbeddingFn | None = None,
    roots: Sequence[str | Path] | None = None,
    raise_on_empty: bool = True,
) -> list[SearchHit]:
    """Embed a question and return the closest indexed chunks."""
    if not question.strip():
        raise RagError("Question vide.")
    if not model:
        raise RagError("Modele d'embedding requis.")
    target = Path(db_path) if db_path is not None else index_path()
    if not target.exists():
        raise RagError("Index introuvable. Lance : trove index <dossier>.")

    root_keys = _root_keys(roots)
    conn = _connect(target)
    try:
        meta = _read_meta(conn)
        built = meta.get("embed_model")
        if built and built != model:
            raise RagError(
                f"Index construit avec '{built}' (modele actuel '{model}'). "
                f"Utilise --embed-model {built} ou relance : trove index <dossier> --rebuild."
            )
        rows = conn.execute(
            "SELECT c.id, c.embedding, c.ordinal, d.path "
            "FROM chunks c JOIN documents d ON d.id = c.document_id"
        ).fetchall()
        if not rows:
            if raise_on_empty:
                raise RagError("Index vide. Lance : trove index <dossier>.")
            return []

        embed_fn = embedder or organize.ollama_embed
        query = embed_fn([question], model, host, timeout)
        if len(query) != 1:
            raise RagError("Reponse d'embedding incomplete.")
        query_vector = [float(value) for value in query[0]]
        dimensions = meta.get("dimensions")
        if dimensions and dimensions.isdigit() and int(dimensions) != len(query_vector):
            raise RagError(
                "Dimension d'embedding incompatible avec l'index. "
                "Relance : trove index <dossier> --rebuild."
            )

        candidates: list[tuple[sqlite3.Row, bytes | list[float]]] = []
        for row in rows:
            if root_keys and not _under_any(row["path"], root_keys):
                continue
            vector = _vector_payload(row["embedding"])
            if vector is None:
                continue
            candidates.append((row, vector))
        if not candidates:
            if raise_on_empty:
                raise RagError("Aucun passage exploitable dans l'index.")
            return []
        scores = _rank_vectors(query_vector, [vector for _, vector in candidates])
        ranked = [(row, score) for (row, _), score in zip(candidates, scores, strict=True)]
        ranked.sort(key=lambda item: (-item[1], item[0]["path"], item[0]["ordinal"]))
        selected = ranked[: max(1, top_k)]
        chunk_ids = [int(row["id"]) for row, _ in selected]
        placeholders = ",".join("?" for _ in chunk_ids)
        texts = {
            int(row["id"]): str(row["text"])
            for row in conn.execute(
                f"SELECT id, text FROM chunks WHERE id IN ({placeholders})",
                chunk_ids,
            )
        }
        return [
            SearchHit(
                path=row["path"],
                text=texts.get(int(row["id"]), ""),
                score=score,
                ordinal=row["ordinal"],
            )
            for row, score in selected
        ]
    finally:
        conn.close()


_FTS_TOKEN = re.compile(r"[\w]+", re.UNICODE)


def _fts_query(question: str) -> str:
    tokens = [token for token in _FTS_TOKEN.findall(question) if len(token) > 1]
    if not tokens:
        raise RagError("Question vide ou sans terme exploitable.")
    return " OR ".join(f'"{token}"' for token in tokens)


def lexical_search(
    question: str,
    db_path: Path | None = None,
    top_k: int = DEFAULT_TOP,
    roots: Sequence[str | Path] | None = None,
    raise_on_empty: bool = True,
) -> list[SearchHit]:
    """Search the FTS5 lexical index without calling Ollama."""
    if not question.strip():
        raise RagError("Question vide.")
    target = Path(db_path) if db_path is not None else index_path()
    if not target.exists():
        raise RagError("Index introuvable. Lance : trove index <dossier>.")

    root_keys = _root_keys(roots)
    sql = (
        "SELECT f.chunk_id, f.path, f.text, c.ordinal, bm25(chunks_fts) AS rank "
        "FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id "
        "WHERE chunks_fts MATCH ? ORDER BY rank"
    )
    params: list[object] = [_fts_query(question)]
    if not root_keys:
        sql += " LIMIT ?"
        params.append(max(1, top_k))
    conn = _connect(target)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        raise RagError(f"Index lexical indisponible : {exc}") from None
    finally:
        conn.close()
    hits = [
        SearchHit(
            path=row["path"],
            text=row["text"],
            score=-float(row["rank"]),
            ordinal=row["ordinal"],
        )
        for row in rows
        if not root_keys or _under_any(row["path"], root_keys)
    ]
    if not hits:
        if raise_on_empty:
            raise RagError("Aucun passage lexical ne correspond a la question.")
        return []
    hits.sort(key=lambda hit: (-hit.score, hit.path, hit.ordinal))
    return hits[: max(1, top_k)]


def _rrf_fuse(result_lists: Sequence[Sequence[SearchHit]], top_k: int) -> list[SearchHit]:
    scores: dict[tuple[str, int], float] = {}
    representatives: dict[tuple[str, int], SearchHit] = {}
    for hits in result_lists:
        for rank, hit in enumerate(hits, 1):
            key = (hit.path, hit.ordinal)
            scores[key] = scores.get(key, 0.0) + 1.0 / (HYBRID_RRF_K + rank)
            representatives.setdefault(key, hit)
    ordered = sorted(
        scores.items(),
        key=lambda item: (-item[1], item[0][0], item[0][1]),
    )
    fused = []
    for key, score in ordered:
        hit = representatives[key]
        fused.append(SearchHit(path=hit.path, text=hit.text, score=score, ordinal=hit.ordinal))
    return fused[: max(1, top_k)]


def search_index(
    question: str,
    model: str,
    host: str = "http://127.0.0.1:11434",
    db_path: Path | None = None,
    top_k: int = DEFAULT_TOP,
    timeout: float = DEFAULT_EMBED_TIMEOUT,
    embedder: EmbeddingFn | None = None,
    roots: Sequence[str | Path] | None = None,
    mode: str = "hybrid",
) -> SearchOutcome:
    """Run lexical, semantic or hybrid retrieval and report the actual mode."""
    requested = mode.strip().lower()
    if requested not in SEARCH_MODES:
        raise RagError(f"Mode de recherche inconnu : {mode} (choix: {', '.join(SEARCH_MODES)}).")

    if requested == "lexical":
        hits = lexical_search(
            question, db_path=db_path, top_k=top_k, roots=roots, raise_on_empty=False
        )
        return SearchOutcome(question, hits, "lexical")
    if requested == "semantic":
        hits = search(
            question,
            model,
            host=host,
            db_path=db_path,
            top_k=top_k,
            timeout=timeout,
            embedder=embedder,
            roots=roots,
            raise_on_empty=False,
        )
        return SearchOutcome(question, hits, "semantic")

    lexical_error: RagError | None = None
    semantic_error: Exception | None = None
    lexical_hits: list[SearchHit] = []
    semantic_hits: list[SearchHit] = []
    try:
        lexical_hits = lexical_search(
            question, db_path=db_path, top_k=max(1, top_k) * 2, roots=roots, raise_on_empty=False
        )
    except RagError as exc:
        lexical_error = exc
    try:
        semantic_hits = search(
            question,
            model,
            host=host,
            db_path=db_path,
            top_k=max(1, top_k) * 2,
            timeout=timeout,
            embedder=embedder,
            roots=roots,
            raise_on_empty=False,
        )
    except (organize.EmbeddingError, RagError) as exc:
        semantic_error = exc

    if lexical_hits and semantic_hits:
        return SearchOutcome(question, _rrf_fuse([lexical_hits, semantic_hits], top_k), "hybrid")
    if lexical_hits:
        warning = f"Semantique indisponible : {semantic_error}" if semantic_error else ""
        return SearchOutcome(question, lexical_hits[: max(1, top_k)], "lexical", warning)
    if semantic_hits:
        warning = f"Lexical indisponible : {lexical_error}" if lexical_error else ""
        return SearchOutcome(question, semantic_hits[: max(1, top_k)], "semantic", warning)
    if lexical_error and semantic_error:
        raise RagError(
            f"Recherche impossible (lexical: {lexical_error}; semantique: {semantic_error})"
        )
    return SearchOutcome(question, [], "hybrid")


def _answer_language(lang: str) -> str:
    if lang == "auto":
        return "Answer in the same language as the question."
    name = revise_mod.LANGUAGE_NAMES.get(lang, "French")
    return f"Answer in {name}."


def build_answer_messages(
    question: str, hits: Sequence[SearchHit], lang: str = "auto"
) -> list[dict[str, str]]:
    system = (
        "You are a careful retrieval-grounded assistant. Answer using only the numbered "
        "sources. Cite supporting sources inline like [1] or [2]. If the sources do not "
        "contain the answer, say that you cannot find it in the indexed documents. "
        "Never invent facts or citations. " + _answer_language(lang)
    )
    blocks = [f"[{position}] {hit.path}\n{hit.text}" for position, hit in enumerate(hits, 1)]
    user = "Sources:\n\n" + "\n\n".join(blocks) + f"\n\nQuestion: {question}\nAnswer:"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _chat_text(messages: Sequence[Mapping[str, str]], model: str, host: str, timeout: float) -> str:
    return revise_mod.ollama_chat(messages, model, host, timeout, json_mode=False)


def answer_question(
    question: str,
    hits: Sequence[SearchHit],
    model: str,
    host: str = "http://127.0.0.1:11434",
    lang: str = "auto",
    timeout: float = DEFAULT_CHAT_TIMEOUT,
    chat: ChatFn | None = None,
) -> Answer:
    if not question.strip():
        raise RagError("Question vide.")
    if not hits:
        raise RagError("Aucun passage pour repondre.")
    if not model:
        raise RagError("Modele de chat requis.")
    messages = build_answer_messages(question, hits, lang)
    chat_fn = chat or _chat_text
    answer = chat_fn(messages, model, host, timeout).strip()
    if not answer:
        raise RagError("Reponse vide du modele.")
    return Answer(
        question=question,
        answer=answer,
        model=model,
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        sources=list(hits),
    )
