"""Local retrieval index and cited answers (RAG) over supported documents.

Text is chunked, embedded with local Ollama embeddings and stored in a small
SQLite database under the trove data directory. Queries embed locally, rank
chunks by cosine similarity and ask a local chat model to answer only from the
retrieved passages, with numbered citations. No document content leaves the
machine except to the configured Ollama host.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from trove.core import organize
from trove.core import revise as revise_mod
from trove.core.config import data_dir
from trove.core.organize import Document

INDEX_VERSION = "1"
DEFAULT_EMBED_TIMEOUT = 60.0
DEFAULT_CHAT_TIMEOUT = 120.0
DEFAULT_TOP = 5
MAX_TOP = 20
DEFAULT_MAX_FILES = 500
MAX_DOC_CHARS = 200_000
CHUNK_SIZE = 1200
CHUNK_OVERLAP = 200
EMBED_BATCH = 32
SNIPPET_DISPLAY = 280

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
    sha256 TEXT NOT NULL,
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
    embedding TEXT NOT NULL,
    UNIQUE(document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);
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
class IndexStats:
    path: str
    model: str
    built_at: str
    documents_scanned: int = 0
    added: int = 0
    updated: int = 0
    skipped: int = 0
    chunks_indexed: int = 0
    chunks_total: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "model": self.model,
            "built_at": self.built_at,
            "documents_scanned": self.documents_scanned,
            "added": self.added,
            "updated": self.updated,
            "skipped": self.skipped,
            "chunks_indexed": self.chunks_indexed,
            "chunks_total": self.chunks_total,
            "warnings": list(self.warnings),
        }


@dataclass
class IndexInfo:
    path: str
    exists: bool
    documents: int = 0
    chunks: int = 0
    model: str = ""
    built_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "exists": self.exists,
            "documents": self.documents,
            "chunks": self.chunks,
            "model": self.model,
            "built_at": self.built_at,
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
    sha256: str
    chunks: list[str]
    vectors: list[list[float]] = field(default_factory=list)


def index_path() -> Path:
    return Path(data_dir()) / "index.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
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


def _normalize_path(path: str | Path) -> str:
    target = Path(path)
    try:
        return str(target.resolve())
    except OSError:
        return str(target)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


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
) -> IndexStats:
    """Build or update the local index; unchanged documents are skipped."""
    if not model:
        raise RagError("Modele d'embedding requis.")
    if not documents:
        raise RagError("Aucun document a indexer.")
    if batch_size < 1:
        raise RagError("Taille de lot invalide.")

    target = Path(db_path) if db_path is not None else index_path()
    warnings: list[str] = []
    unique: dict[str, Document] = {}
    for document in documents:
        unique.setdefault(_normalize_path(document.path), document)

    conn = _connect(target)
    try:
        meta = _read_meta(conn)
        reset = rebuild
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
                row["path"]: row["sha256"]
                for row in conn.execute("SELECT path, sha256 FROM documents")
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
            if existing.get(key) == digest:
                skipped += 1
                continue
            if key in existing:
                updated += 1
            else:
                added += 1
            pending.append(_PendingDocument(path=key, sha256=digest, chunks=chunks))

        flat = [chunk for item in pending for chunk in item.chunks]
        vectors: list[list[float]] = []
        if flat:
            embed_fn = embedder or organize.ollama_embed
            for start in range(0, len(flat), batch_size):
                batch = flat[start : start + batch_size]
                fresh = embed_fn(batch, model, host, timeout)
                if len(fresh) != len(batch):
                    raise RagError("Reponse d'embedding incomplete.")
                vectors.extend([[float(value) for value in vector] for vector in fresh])
            dimensions = len(vectors[0])
            if dimensions < 1 or any(len(vector) != dimensions for vector in vectors):
                raise RagError("Dimensions d'embedding incoherentes.")
            position = 0
            for item in pending:
                count = len(item.chunks)
                item.vectors = vectors[position : position + count]
                position += count

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with conn:
            if reset:
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM documents")
                conn.execute("DELETE FROM meta")
            for item in pending:
                conn.execute("DELETE FROM documents WHERE path = ?", (item.path,))
                try:
                    stat = Path(item.path).stat()
                    size = stat.st_size
                    mtime = stat.st_mtime
                except OSError:
                    size = 0
                    mtime = 0.0
                cursor = conn.execute(
                    "INSERT INTO documents (path, sha256, size, mtime, chunks, indexed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (item.path, item.sha256, size, mtime, len(item.chunks), now),
                )
                document_id = cursor.lastrowid
                conn.executemany(
                    "INSERT INTO chunks (document_id, ordinal, text, embedding) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (
                            document_id,
                            ordinal,
                            chunk,
                            json.dumps(vector, separators=(",", ":")),
                        )
                        for ordinal, (chunk, vector) in enumerate(
                            zip(item.chunks, item.vectors, strict=True)
                        )
                    ],
                )
            _set_meta(conn, "index_version", INDEX_VERSION)
            _set_meta(conn, "embed_model", model)
            _set_meta(conn, "dimensions", str(len(vectors[0]) if vectors else 0))
            _set_meta(conn, "built_at", now)

        chunks_total = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    finally:
        conn.close()

    return IndexStats(
        path=str(target),
        model=model,
        built_at=now,
        documents_scanned=len(unique),
        added=added,
        updated=updated,
        skipped=skipped,
        chunks_indexed=len(flat),
        chunks_total=chunks_total,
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
    finally:
        conn.close()
    return IndexInfo(
        path=str(target),
        exists=True,
        documents=documents,
        chunks=chunks,
        model=meta.get("embed_model", ""),
        built_at=meta.get("built_at", ""),
    )


def search(
    question: str,
    model: str,
    host: str = "http://127.0.0.1:11434",
    db_path: Path | None = None,
    top_k: int = DEFAULT_TOP,
    timeout: float = DEFAULT_EMBED_TIMEOUT,
    embedder: EmbeddingFn | None = None,
) -> list[SearchHit]:
    """Embed a question and return the closest indexed chunks."""
    if not question.strip():
        raise RagError("Question vide.")
    if not model:
        raise RagError("Modele d'embedding requis.")
    target = Path(db_path) if db_path is not None else index_path()
    if not target.exists():
        raise RagError("Index introuvable. Lance : trove index <dossier>.")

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
            "SELECT c.text, c.embedding, c.ordinal, d.path "
            "FROM chunks c JOIN documents d ON d.id = c.document_id"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        raise RagError("Index vide. Lance : trove index <dossier>.")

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

    hits: list[SearchHit] = []
    for row in rows:
        try:
            vector = [float(value) for value in json.loads(row["embedding"])]
        except (ValueError, TypeError):
            continue
        score = _cosine(query_vector, vector)
        hits.append(
            SearchHit(path=row["path"], text=row["text"], score=score, ordinal=row["ordinal"])
        )
    if not hits:
        raise RagError("Aucun passage exploitable dans l'index.")
    hits.sort(key=lambda hit: (-hit.score, hit.path, hit.ordinal))
    return hits[: max(1, top_k)]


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
