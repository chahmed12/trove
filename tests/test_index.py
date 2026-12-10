"""Tests for the local RAG index and cited answers (no Ollama required)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from trove.core import index as index_module
from trove.core.organize import Document


def _vector(text: str) -> list[float]:
    lowered = text.lower()
    if "mitose" in lowered:
        return [1.0, 0.0, 0.0]
    if "photosynthese" in lowered:
        return [0.0, 1.0, 0.0]
    return [0.0, 0.0, 1.0]


def _embed(texts, model, host, timeout):
    return [_vector(text) for text in texts]


def _documents() -> list[Document]:
    return [
        Document(
            path=Path("bio.txt"),
            text="La mitose est une division cellulaire qui produit deux cellules filles.",
        ),
        Document(
            path=Path("plantes.txt"),
            text="La photosynthese convertit la lumiere solaire en energie chimique.",
        ),
    ]


def _build(tmp_path: Path, model: str = "test-embed", **kwargs):
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(
        _documents(), model=model, db_path=db, embedder=_embed, **kwargs
    )
    return db, stats


def test_chunk_text_short_and_overlapping():
    assert index_module.chunk_text("  hello   world ") == ["hello world"]
    assert index_module.chunk_text("   ") == []

    words = " ".join(f"mot{position}" for position in range(400))
    chunks = index_module.chunk_text(words, size=100, overlap=20)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert chunks[0].startswith("mot0")
    assert chunks[0].split()[-1] in chunks[1].split()


def test_chunk_text_rejects_invalid_size():
    with pytest.raises(index_module.RagError):
        index_module.chunk_text("abc", size=0)


def test_collect_files_dedup_cap_and_warnings(tmp_path):
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "c.bin").write_bytes(b"\x00")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.md").write_text("beta", encoding="utf-8")

    documents, warnings = index_module.collect_files(
        [tmp_path, tmp_path / "a.txt", tmp_path / "missing", tmp_path / "c.bin"]
    )
    assert [document.path.name for document in documents] == ["a.txt", "b.md"]
    assert any("Introuvable" in warning for warning in warnings)
    assert any("Format non supporte" in warning for warning in warnings)

    capped, capped_warnings = index_module.collect_files([tmp_path], max_files=1)
    assert [document.path.name for document in capped] == ["a.txt"]
    assert any("limite 1" in warning for warning in capped_warnings)

    shallow, _ = index_module.collect_files([tmp_path], recursive=False)
    assert [document.path.name for document in shallow] == ["a.txt"]

    none, invalid = index_module.collect_files([tmp_path], max_files=0)
    assert none == []
    assert any("invalide" in warning for warning in invalid)


def test_collect_files_strips_utf8_bom(tmp_path):
    (tmp_path / "bom.txt").write_bytes(b"\xef\xbb\xbfLa mitose.")
    documents, _ = index_module.collect_files([tmp_path])
    assert documents[0].text == "La mitose."


def test_build_and_search_round_trip(tmp_path):
    db, stats = _build(tmp_path)
    assert stats.added == 2
    assert stats.updated == 0
    assert stats.skipped == 0
    assert stats.chunks_indexed == 2
    assert stats.chunks_total == 2
    assert Path(stats.path) == db

    info = index_module.index_info(db)
    assert info.exists
    assert info.documents == 2
    assert info.chunks == 2
    assert info.model == "test-embed"
    assert info.index_version == index_module.INDEX_VERSION
    assert info.vector_format == index_module.VECTOR_FORMAT
    assert info.cache_rows == 2
    assert info.db_size > 0
    assert info.journal_mode
    assert info.to_dict()["cache_rows"] == 2

    hits = index_module.search("Parle-moi de la mitose.", "test-embed", db_path=db, embedder=_embed)
    assert len(hits) == 2
    assert hits[0].path.endswith("bio.txt")
    assert hits[0].score == pytest.approx(1.0)
    assert hits[0].to_dict()["ordinal"] == 0
    assert "mitose" in hits[0].snippet()


def test_build_incremental_skip_and_update(tmp_path):
    db, first = _build(tmp_path)
    assert first.added == 2

    second = index_module.build_index(_documents(), model="test-embed", db_path=db, embedder=_embed)
    assert second.added == 0
    assert second.updated == 0
    assert second.skipped == 2
    assert second.chunks_indexed == 0
    assert second.chunks_total == 2

    changed = _documents()
    changed[0] = Document(
        path=Path("bio.txt"),
        text="La mitose a ete mise a jour dans ce document.",
    )
    third = index_module.build_index(changed, model="test-embed", db_path=db, embedder=_embed)
    assert third.updated == 1
    assert third.skipped == 1
    assert third.chunks_indexed == 1
    hits = index_module.search("mitose", "test-embed", db_path=db, embedder=_embed, top_k=1)
    assert "mise a jour" in hits[0].text


def test_rename_reuses_cached_embeddings(tmp_path):
    first = tmp_path / "bio.txt"
    first.write_text("La mitose est une division cellulaire.", encoding="utf-8")
    db = tmp_path / "index.sqlite3"
    text = "La mitose est une division cellulaire."
    index_module.build_index(
        [Document(path=first, text=text)],
        model="test-embed",
        db_path=db,
        embedder=_embed,
        roots=[tmp_path],
        content_ids={str(first): 42},
        content_hashes={str(first): "full-hash"},
    )

    second = tmp_path / "renamed.txt"
    first.rename(second)
    calls: list[int] = []

    def tracking(texts, model, host, timeout):
        calls.append(len(texts))
        return [_embed([text], model, host, timeout)[0] for text in texts]

    moved = index_module.build_index(
        [Document(path=second, text=text)],
        model="test-embed",
        db_path=db,
        embedder=tracking,
        roots=[tmp_path],
        content_ids={str(second): 43},
        content_hashes={str(second): "full-hash"},
    )
    assert moved.added == 1
    assert moved.removed == 1
    assert moved.reused_chunks == 1
    assert moved.chunks_embedded == 0
    assert calls == []
    assert index_module.index_info(db).documents == 1

    conn = index_module._connect(db)
    try:
        row = conn.execute("SELECT catalog_content_id, content_hash FROM documents").fetchone()
    finally:
        conn.close()
    assert row["catalog_content_id"] == 43
    assert row["content_hash"] == "full-hash"

    hits = index_module.lexical_search("mitose", db_path=db)
    assert hits[0].path.endswith("renamed.txt")


def test_scoped_removal_preserves_other_roots(tmp_path):
    first_root = tmp_path / "one"
    second_root = tmp_path / "two"
    first_root.mkdir()
    second_root.mkdir()
    first = first_root / "bio.txt"
    second = second_root / "plantes.txt"
    first.write_text("La mitose est une division cellulaire.", encoding="utf-8")
    second.write_text("La photosynthese convertit la lumiere.", encoding="utf-8")
    db = tmp_path / "index.sqlite3"
    documents = [
        Document(path=first, text="La mitose est une division cellulaire."),
        Document(path=second, text="La photosynthese convertit la lumiere."),
    ]
    index_module.build_index(
        documents,
        model="test-embed",
        db_path=db,
        embedder=_embed,
        roots=[first_root, second_root],
    )

    scoped = index_module.build_index(
        [documents[0]],
        model="test-embed",
        db_path=db,
        embedder=_embed,
        roots=[first_root],
    )
    assert scoped.removed == 0
    assert index_module.index_info(db).documents == 2

    second.unlink()
    pruned = index_module.build_index(
        [documents[0]],
        model="test-embed",
        db_path=db,
        embedder=_embed,
        roots=[first_root, second_root],
    )
    assert pruned.removed == 1
    assert index_module.index_info(db).documents == 1
    assert index_module.lexical_search("mitose", db_path=db)[0].path.endswith("bio.txt")
    with pytest.raises(index_module.RagError, match="Aucun passage"):
        index_module.lexical_search("photosynthese", db_path=db)


def _create_v2_index(db: Path, path: Path, text: str, vector: list[float]) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                text_hash TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                mtime REAL NOT NULL DEFAULT 0,
                chunks INTEGER NOT NULL DEFAULT 0,
                indexed_at TEXT NOT NULL
            );
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL,
                text TEXT NOT NULL,
                embedding TEXT,
                UNIQUE(document_id, ordinal)
            );
            """
        )
        chunk = index_module.chunk_text(text)[0]
        conn.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("index_version", "2"),
                ("embed_model", "test-embed"),
                ("dimensions", str(len(vector))),
            ],
        )
        cursor = conn.execute(
            "INSERT INTO documents (path, text_hash, size, mtime, chunks, indexed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                index_module._normalize_path(path),
                index_module._hash_text(text),
                path.stat().st_size,
                path.stat().st_mtime,
                1,
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO chunks (document_id, ordinal, text, embedding) VALUES (?, ?, ?, ?)",
            (
                cursor.lastrowid,
                0,
                chunk,
                json.dumps(vector, separators=(",", ":")),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_v2_index_migration_reuses_embeddings(tmp_path):
    path = tmp_path / "bio.txt"
    text = "La mitose est une division cellulaire."
    path.write_text(text, encoding="utf-8")
    db = tmp_path / "index.sqlite3"
    _create_v2_index(db, path, text, [1.0, 0.0, 0.0])

    calls: list[int] = []

    def tracking(texts, model, host, timeout):
        calls.append(len(texts))
        return [_embed([text], model, host, timeout)[0] for text in texts]

    stats = index_module.build_index(
        [Document(path=path, text=text)],
        model="test-embed",
        db_path=db,
        embedder=tracking,
        rebuild=True,
    )
    assert stats.reused_chunks == 1
    assert stats.chunks_embedded == 0
    assert calls == []
    assert index_module.index_info(db).model == "test-embed"

    conn = index_module._connect(db)
    try:
        version = conn.execute("SELECT value FROM meta WHERE key = 'index_version'").fetchone()[
            "value"
        ]
        cached = conn.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0]
        chunk_hash = conn.execute("SELECT chunk_hash FROM chunks").fetchone()["chunk_hash"]
    finally:
        conn.close()
    assert version == index_module.INDEX_VERSION
    assert cached == 1
    assert chunk_hash


def test_vector_codec_round_trip_and_invalid_blob():
    packed = index_module._encode_vector([1.0, -2.5, 0.0])
    assert isinstance(packed, bytes)
    assert index_module._decode_vector(packed) == pytest.approx([1.0, -2.5, 0.0])
    assert index_module._decode_vector(None) is None
    assert index_module._decode_vector(b"") is None
    assert index_module._decode_vector(b"\x00\x01") is None
    assert index_module._decode_vector("not json") is None


def test_rank_vectors_bytes_and_fallback():
    packed = index_module._encode_vector([1.0, 0.0])
    orthogonal = index_module._encode_vector([0.0, 1.0])
    zero = index_module._encode_vector([0.0, 0.0])
    scores = index_module._rank_vectors([1.0, 0.0], [packed, orthogonal, zero])
    assert scores == pytest.approx([1.0, 0.0, 0.0])
    assert index_module._rank_vectors([0.0, 0.0], [packed]) == [0.0]
    assert index_module._rank_vectors([1.0, 0.0], []) == []
    assert index_module._rank_vectors([1.0, 0.0], [b"\x00\x01"]) == [0.0]
    assert index_module._fallback_rank([1.0, 0.0], [packed, [0.0, 1.0]]) == pytest.approx(
        [1.0, 0.0]
    )
    assert index_module._fallback_rank([1.0, 0.0], [b"\x00\x01"]) == [0.0]
    assert index_module._rank_vectors([1.0, 0.0], [packed, [0.0, 1.0]]) == pytest.approx([1.0, 0.0])


def test_build_evicts_embedding_cache_lru(tmp_path):
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(
        _documents(),
        model="test-embed",
        db_path=db,
        embedder=_embed,
        cache_max_rows=1,
    )
    assert stats.cache_evicted == 1
    assert stats.to_dict()["cache_evicted"] == 1
    conn = index_module._connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0] == 1
    finally:
        conn.close()

    extra = _documents() + [Document(path=Path("c.txt"), text="La mitose encore.")]
    unlimited = index_module.build_index(
        extra,
        model="test-embed",
        db_path=db,
        embedder=_embed,
        cache_max_rows=0,
    )
    assert unlimited.cache_evicted == 0
    conn = index_module._connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0] == 2
    finally:
        conn.close()

    with pytest.raises(index_module.RagError, match="cache"):
        index_module.build_index(
            _documents(),
            model="test-embed",
            db_path=db,
            embedder=_embed,
            cache_max_rows=-1,
        )


def test_cache_lookup_touches_last_used(tmp_path):
    db = tmp_path / "index.sqlite3"
    conn = index_module._connect(db)
    old = "2020-01-01T00:00:00+00:00"
    touched = "2026-12-10T12:00:00+00:00"
    try:
        index_module._store_embedding_cache(conn, "m", "h1", [1.0, 0.0], old)
        index_module._store_embedding_cache(conn, "m", "h2", [0.0, 1.0], old)
        conn.commit()
        cached = index_module._load_embedding_cache(conn, "m", ["h1", "missing"], touched)
        conn.commit()
        rows = {
            row["chunk_hash"]: row["last_used"]
            for row in conn.execute("SELECT chunk_hash, last_used FROM embedding_cache")
        }
    finally:
        conn.close()
    assert set(cached) == {"h1"}
    assert rows["h1"] == touched
    assert rows["h2"] == old


def test_build_purges_expired_embedding_cache(tmp_path):
    db = tmp_path / "index.sqlite3"
    fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn = index_module._connect(db)
    try:
        index_module._store_embedding_cache(
            conn, "test-embed", "old", [1.0], "2020-01-01T00:00:00+00:00"
        )
        index_module._store_embedding_cache(conn, "test-embed", "fresh", [1.0], fresh)
        conn.commit()
    finally:
        conn.close()

    stats = index_module.build_index(
        _documents(),
        model="test-embed",
        db_path=db,
        embedder=_embed,
        cache_max_age_days=30,
    )
    assert stats.cache_expired == 1
    assert stats.to_dict()["cache_expired"] == 1
    conn = index_module._connect(db)
    try:
        hashes = {
            row["chunk_hash"] for row in conn.execute("SELECT chunk_hash FROM embedding_cache")
        }
    finally:
        conn.close()
    assert "old" not in hashes
    assert "fresh" in hashes

    with pytest.raises(index_module.RagError, match="retention"):
        index_module.build_index(
            _documents(),
            model="test-embed",
            db_path=db,
            embedder=_embed,
            cache_max_age_days=-1,
        )


def test_build_optimize_compacts_index(tmp_path):
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(
        _documents(),
        model="test-embed",
        db_path=db,
        embedder=_embed,
        optimize=True,
    )
    assert stats.optimized is True
    assert stats.to_dict()["optimized"] is True
    hits = index_module.lexical_search("mitose", db_path=db)
    assert hits[0].path.endswith("bio.txt")
    info = index_module.index_info(db)
    assert info.optimized_at
    assert info.to_dict()["optimized_at"] == info.optimized_at


def test_build_resumes_interrupted_semantic_stage(tmp_path, monkeypatch):
    db = tmp_path / "index.sqlite3"
    calls = {"n": 0}

    def flaky(texts, model, host, timeout):
        calls["n"] += 1
        if calls["n"] > 1:
            raise index_module.organize.EmbeddingError("down")
        return [_vector(text) for text in texts]

    monkeypatch.setattr(index_module.organize, "ollama_embed", flaky)
    first = index_module.build_index(_documents(), model="test-embed", db_path=db, batch_size=1)
    assert first.semantic_skipped is True
    assert first.embedded_chunks == 1
    assert index_module.index_info(db).coverage == pytest.approx(0.5)

    monkeypatch.setattr(index_module.organize, "ollama_embed", _embed)
    second = index_module.build_index(_documents(), model="test-embed", db_path=db, batch_size=1)
    assert second.resumed_documents == 1
    assert second.resumed_chunks == 1
    assert second.semantic_skipped is False
    info = index_module.index_info(db)
    assert info.coverage == pytest.approx(1.0)
    assert info.cache_rows == 2


def test_v3_index_migrates_json_vectors_to_blob(tmp_path):
    db, _ = _build(tmp_path)
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE meta SET value = '3' WHERE key = 'index_version'")
        conn.execute("DELETE FROM meta WHERE key = 'vector_format'")
        for chunk_id, text in conn.execute("SELECT id, text FROM chunks").fetchall():
            conn.execute(
                "UPDATE chunks SET embedding = ? WHERE id = ?",
                (json.dumps(_vector(text)), chunk_id),
            )
        conn.execute(
            "UPDATE embedding_cache SET embedding = ?",
            (json.dumps([1.0, 0.0, 0.0]),),
        )
        conn.commit()
    finally:
        conn.close()

    conn = index_module._connect(db)
    try:
        rows = conn.execute("SELECT typeof(embedding) AS kind, embedding FROM chunks").fetchall()
        cached = conn.execute(
            "SELECT typeof(embedding) AS kind, embedding FROM embedding_cache"
        ).fetchall()
        meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()

    assert {row["kind"] for row in rows} == {"blob"}
    assert {row["kind"] for row in cached} == {"blob"}
    decoded = [index_module._decode_vector(row["embedding"]) for row in rows]
    assert any(vector == pytest.approx([1.0, 0.0, 0.0]) for vector in decoded if vector)
    assert meta["index_version"] == index_module.INDEX_VERSION
    assert meta["vector_format"] == index_module.VECTOR_FORMAT
    hits = index_module.search("mitose", "test-embed", db_path=db, embedder=_embed)
    assert hits[0].path.endswith("bio.txt")


def test_search_index_modes_and_rrf(tmp_path):
    db, _ = _build(tmp_path)

    hybrid = index_module.search_index("mitose", "test-embed", db_path=db, embedder=_embed, top_k=2)
    assert hybrid.mode == "hybrid"
    assert hybrid.warning == ""
    assert hybrid.hits[0].path.endswith("bio.txt")
    assert 0.0 < hybrid.hits[0].score < 1.0
    assert hybrid.to_dict()["count"] == len(hybrid.hits)
    keys = [(hit.path, hit.ordinal) for hit in hybrid.hits]
    assert len(keys) == len(set(keys))

    lexical = index_module.search_index(
        "mitose", "test-embed", db_path=db, embedder=_embed, mode="lexical"
    )
    assert lexical.mode == "lexical"
    assert lexical.hits[0].path.endswith("bio.txt")

    semantic = index_module.search_index(
        "mitose", "test-embed", db_path=db, embedder=_embed, mode="semantic"
    )
    assert semantic.mode == "semantic"
    assert semantic.hits[0].score == pytest.approx(1.0)


def test_search_index_falls_back_to_semantic_without_lexical(tmp_path):
    db, _ = _build(tmp_path)
    outcome = index_module.search_index(
        "a", "test-embed", db_path=db, embedder=_embed, mode="hybrid"
    )
    assert outcome.mode == "semantic"
    assert "Lexical indisponible" in outcome.warning
    assert outcome.hits


def test_search_index_falls_back_to_lexical_without_embeddings(tmp_path, monkeypatch):
    db, _ = _build(tmp_path)

    def boom(texts, model, host, timeout):
        raise index_module.organize.EmbeddingError("down")

    monkeypatch.setattr(index_module.organize, "ollama_embed", boom)
    outcome = index_module.search_index("mitose", "test-embed", db_path=db, mode="hybrid")
    assert outcome.mode == "lexical"
    assert "Semantique indisponible" in outcome.warning
    assert outcome.hits[0].path.endswith("bio.txt")


def test_search_index_reports_both_failures_and_empty_results(tmp_path, monkeypatch):
    db, _ = _build(tmp_path)
    empty = index_module.search_index(
        "introuvable", "test-embed", db_path=db, embedder=_embed, mode="lexical"
    )
    assert empty.mode == "lexical"
    assert empty.hits == []

    def boom(texts, model, host, timeout):
        raise index_module.organize.EmbeddingError("down")

    monkeypatch.setattr(index_module.organize, "ollama_embed", boom)
    with pytest.raises(index_module.RagError, match="Recherche impossible"):
        index_module.search_index("a", "test-embed", db_path=db, mode="hybrid")
    with pytest.raises(index_module.organize.EmbeddingError):
        index_module.search_index("mitose", "test-embed", db_path=db, mode="semantic")
    with pytest.raises(index_module.RagError, match="sans terme"):
        index_module.search_index("a", "test-embed", db_path=db, mode="lexical")
    with pytest.raises(index_module.RagError, match="Mode de recherche"):
        index_module.search_index("mitose", "test-embed", db_path=db, mode="bogus")

    conn = index_module._connect(db)
    try:
        conn.execute("DELETE FROM chunks")
        conn.commit()
    finally:
        conn.close()
    no_chunks = index_module.search_index(
        "mitose", "test-embed", db_path=db, embedder=_embed, mode="semantic"
    )
    assert no_chunks.hits == []


def test_hybrid_search_filters_by_roots(tmp_path):
    first_root = tmp_path / "one"
    second_root = tmp_path / "two"
    first_root.mkdir()
    second_root.mkdir()
    first = first_root / "bio.txt"
    second = second_root / "plantes.txt"
    first.write_text("La mitose est une division cellulaire.", encoding="utf-8")
    second.write_text("La mitose des plantes est differente.", encoding="utf-8")
    db = tmp_path / "index.sqlite3"
    index_module.build_index(
        [
            Document(path=first, text="La mitose est une division cellulaire."),
            Document(path=second, text="La mitose des plantes est differente."),
        ],
        model="test-embed",
        db_path=db,
        embedder=_embed,
        roots=[first_root, second_root],
    )

    hybrid = index_module.search_index(
        "mitose", "test-embed", db_path=db, embedder=_embed, roots=[first_root]
    )
    assert hybrid.hits
    assert all(hit.path.endswith("bio.txt") for hit in hybrid.hits)

    lexical = index_module.search_index(
        "mitose", "test-embed", db_path=db, mode="lexical", roots=[second_root]
    )
    assert lexical.hits
    assert all(hit.path.endswith("plantes.txt") for hit in lexical.hits)


def test_lexical_stage_without_embeddings(tmp_path):
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(_documents(), model="test-embed", db_path=db, semantic=False)
    assert stats.added == 2
    assert stats.chunks_indexed == 0
    assert stats.chunks_total == 2
    assert stats.embedded_chunks == 0
    assert stats.coverage == 0.0
    assert stats.semantic_skipped
    assert stats.stages["lexical"] == "ok"
    assert stats.stages["semantic"] == "skipped"

    info = index_module.index_info(db)
    assert info.embedded_chunks == 0
    assert info.coverage == 0.0
    assert info.stages["semantic"] == "skipped"

    hits = index_module.lexical_search("mitose", db_path=db)
    assert hits[0].path.endswith("bio.txt")
    assert "mitose" in hits[0].text


def test_semantic_stage_fills_existing_lexical_index(tmp_path):
    db = tmp_path / "index.sqlite3"
    index_module.build_index(_documents(), model="test-embed", db_path=db, semantic=False)
    stats = index_module.build_index(_documents(), model="test-embed", db_path=db, embedder=_embed)
    assert stats.added == 0
    assert stats.updated == 0
    assert stats.skipped == 0
    assert stats.chunks_indexed == 2
    assert stats.embedded_chunks == 2
    assert stats.coverage == 1.0
    assert stats.stages["semantic"] == "ok"
    assert index_module.index_info(db).embedded_chunks == 2


def test_semantic_budget_stops_with_partial_coverage(tmp_path, monkeypatch):
    values = iter([0.0, 0.0, 10.0])
    monkeypatch.setattr(index_module.time, "monotonic", lambda: next(values))
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(
        _documents(),
        model="test-embed",
        db_path=db,
        embedder=_embed,
        batch_size=1,
        budget=0.5,
    )
    assert stats.chunks_indexed == 1
    assert stats.embedded_chunks == 1
    assert stats.coverage == 0.5
    assert stats.semantic_skipped
    assert stats.stages["semantic"] == "partial"
    assert index_module.lexical_search("photosynthese", db_path=db)


def test_semantic_ollama_unavailable_keeps_lexical_index(tmp_path, monkeypatch):
    def boom(texts, model, host, timeout):
        raise index_module.organize.EmbeddingError("down")

    monkeypatch.setattr(index_module.organize, "ollama_embed", boom)
    db = tmp_path / "index.sqlite3"
    stats = index_module.build_index(_documents(), model="test-embed", db_path=db)
    assert stats.chunks_total == 2
    assert stats.embedded_chunks == 0
    assert stats.semantic_skipped
    assert stats.stages["semantic"] == "skipped"
    assert any("incomplete" in warning for warning in stats.warnings)
    assert index_module.lexical_search("mitose", db_path=db)


def test_build_model_change_rebuilds_and_batches(tmp_path):
    db, _ = _build(tmp_path)
    changed = index_module.build_index(
        _documents(), model="other-embed", db_path=db, embedder=_embed
    )
    assert changed.added == 2
    assert any("Modele d'embedding change" in warning for warning in changed.warnings)
    assert index_module.index_info(db).model == "other-embed"

    rebuilt = index_module.build_index(
        _documents(), model="other-embed", db_path=db, embedder=_embed, rebuild=True
    )
    assert rebuilt.added == 2
    assert rebuilt.chunks_indexed == 2
    assert rebuilt.chunks_embedded == 0
    assert rebuilt.reused_chunks == 2

    conn = index_module._connect(db)
    try:
        conn.execute("DELETE FROM embedding_cache")
        conn.commit()
    finally:
        conn.close()

    calls: list[int] = []

    def batching(texts, model, host, timeout):
        calls.append(len(texts))
        return [_embed([text], model, host, timeout)[0] for text in texts]

    extra = _documents() + [Document(path=Path("c.txt"), text="La mitose encore.")]
    index_module.build_index(
        extra, model="other-embed", db_path=db, embedder=batching, rebuild=True, batch_size=2
    )
    assert calls == [2, 1]


def test_build_validates_embeddings_and_inputs(tmp_path):
    db = tmp_path / "index.sqlite3"
    with pytest.raises(index_module.RagError, match="Aucun document"):
        index_module.build_index([], model="m", db_path=db)
    with pytest.raises(index_module.RagError, match="Modele"):
        index_module.build_index(_documents(), model="", db_path=db)

    def incomplete(texts, model, host, timeout):
        return []

    with pytest.raises(index_module.RagError, match="incomplete"):
        index_module.build_index(_documents(), model="m", db_path=db, embedder=incomplete)

    def mixed(texts, model, host, timeout):
        return [[1.0, 0.0] if "mitose" in text else [1.0, 0.0, 0.0] for text in texts]

    with pytest.raises(index_module.RagError, match="incoherentes"):
        index_module.build_index(_documents(), model="m", db_path=db, embedder=mixed)
    assert index_module.index_info(db).documents == 0


def test_search_errors(tmp_path):
    db = tmp_path / "index.sqlite3"
    with pytest.raises(index_module.RagError, match="introuvable"):
        index_module.search("q", "m", db_path=db, embedder=_embed)

    with pytest.raises(index_module.RagError, match="Question vide"):
        index_module.search("  ", "m", db_path=db, embedder=_embed)

    db, _ = _build(tmp_path)
    with pytest.raises(index_module.RagError, match="construit"):
        index_module.search("mitose", "other", db_path=db, embedder=_embed)


def test_search_empty_and_dimension_mismatch(tmp_path):
    db, _ = _build(tmp_path)
    conn = index_module._connect(db)
    try:
        conn.execute("DELETE FROM chunks")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(index_module.RagError, match="vide"):
        index_module.search("mitose", "test-embed", db_path=db, embedder=_embed)

    db2, _ = _build(tmp_path / "second")
    conn = index_module._connect(db2)
    try:
        conn.execute("UPDATE meta SET value = '99' WHERE key = 'dimensions'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(index_module.RagError, match="Dimension"):
        index_module.search("mitose", "test-embed", db_path=db2, embedder=_embed)


def test_search_skips_unreadable_vectors(tmp_path):
    db, _ = _build(tmp_path)
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE chunks SET embedding = 'not json'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(index_module.RagError, match="Aucun passage exploitable"):
        index_module.search("mitose", "test-embed", db_path=db, embedder=_embed)


def test_index_info_missing(tmp_path):
    info = index_module.index_info(tmp_path / "absent.sqlite3")
    assert not info.exists
    assert info.documents == 0
    assert info.to_dict()["exists"] is False


def test_build_answer_messages_and_answer(tmp_path):
    db, _ = _build(tmp_path)
    hits = index_module.search("mitose", "test-embed", db_path=db, embedder=_embed)
    messages = index_module.build_answer_messages("Pourquoi la mitose ?", hits, "ar")
    assert messages[0]["role"] == "system"
    assert "only the numbered sources" in messages[0]["content"]
    assert "Arabic" in messages[0]["content"]
    assert "[1]" in messages[1]["content"]
    assert "Pourquoi la mitose ?" in messages[1]["content"]

    seen: list[str] = []

    def chat(messages, model, host, timeout):
        seen.append(messages[1]["content"])
        return "Une division cellulaire [1]."

    answer = index_module.answer_question(
        "Pourquoi la mitose ?", hits, model="test-chat", chat=chat
    )
    assert answer.answer == "Une division cellulaire [1]."
    assert len(answer.sources) == len(hits)
    payload = answer.to_dict()
    assert payload["model"] == "test-chat"
    assert payload["sources"][0]["path"].endswith("bio.txt")
    assert seen and "Question:" in seen[0]


def test_answer_question_errors_and_empty_response():
    hit = index_module.SearchHit(path="a.txt", text="texte", score=1.0, ordinal=0)
    with pytest.raises(index_module.RagError, match="Question vide"):
        index_module.answer_question("", [hit], model="m", chat=lambda *a: "x")
    with pytest.raises(index_module.RagError, match="Aucun passage"):
        index_module.answer_question("q", [], model="m", chat=lambda *a: "x")

    def empty(messages, model, host, timeout):
        return "   "

    with pytest.raises(index_module.RagError, match="vide"):
        index_module.answer_question("q", [hit], model="m", chat=empty)


def test_answer_language_defaults_to_question_language():
    messages = index_module.build_answer_messages(
        "q", [index_module.SearchHit("a.txt", "x", 1.0, 0)]
    )
    assert "same language as the question" in messages[0]["content"]
    french = index_module.build_answer_messages(
        "q", [index_module.SearchHit("a.txt", "x", 1.0, 0)], "fr"
    )
    assert "French" in french[0]["content"]


def test_snippet_truncates():
    hit = index_module.SearchHit(path="a.txt", text="mot " * 200, score=0.5, ordinal=2)
    snippet = hit.snippet(limit=20)
    assert len(snippet) <= 23
    assert snippet.endswith("...")


def test_revise_chat_supports_plain_mode(monkeypatch):
    from trove.core import revise

    seen: dict = {}

    class Response:
        def read(self):
            return json.dumps({"message": {"content": "ok"}}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout=0):
        seen.update(json.loads(request.data.decode()))
        return Response()

    content = revise.ollama_chat(
        [{"role": "user", "content": "x"}],
        "m",
        "http://x",
        opener=opener,
        json_mode=False,
    )
    assert content == "ok"
    assert "format" not in seen
