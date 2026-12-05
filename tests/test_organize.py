"""Tests for embedding-based organization (offline, no Ollama required)."""

from __future__ import annotations

import json
import sys
import types
import zipfile
from pathlib import Path

import pytest

from trove.core import archive
from trove.core import organize as organize_module
from trove.core.organize import (
    Document,
    EmbeddingError,
    apply_plan,
    build_plan,
    collect_documents,
    cosine,
    embed_documents,
    name_cluster,
    ollama_embed,
    read_snippet,
    sanitize_name,
    tf_vector,
    tokenize,
)


def _doc(name: str, text: str) -> Document:
    return Document(path=Path(name), text=text)


def test_tokenize_filters_stopwords_and_diacritics():
    tokens = tokenize("The book and الكتابُ الجديد")
    assert "the" not in tokens
    assert "and" not in tokens
    assert "book" in tokens
    assert "الكتاب" in tokens


def test_tf_vector_cosine_identity():
    a = tf_vector("biology cell biology")
    b = tf_vector("biology cell biology")
    assert cosine(a, b) == pytest.approx(1.0)
    assert cosine(a, tf_vector("history geography")) == pytest.approx(0.0)


def test_read_snippet_truncates_text(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("abcdef" * 100)
    assert read_snippet(path, limit=10) == "abcdefabcd"


def test_read_snippet_extracts_docx(tmp_path):
    path = tmp_path / "a.docx"
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("word/document.xml", "<w:p><w:t>Hello</w:t><w:t>world</w:t></w:p>")
    snippet = read_snippet(path)
    assert "Hello" in snippet and "world" in snippet


def test_read_snippet_extracts_pdf(tmp_path, monkeypatch):
    class _Page:
        def __init__(self, text: str) -> None:
            self._text = text

        def get_text(self) -> str:
            return self._text

    class _Document:
        def __init__(self, pages):
            self._pages = pages

        def __iter__(self):
            return iter(self._pages)

        def close(self) -> None:
            return None

    fake_fitz = types.SimpleNamespace(open=lambda path: _Document([_Page("Hello "), _Page("PDF")]))
    monkeypatch.setitem(sys.modules, "fitz", fake_fitz)

    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-fake")
    snippet = read_snippet(path)
    assert "Hello" in snippet and "PDF" in snippet


def test_collect_documents_filters_and_limits(tmp_path):
    (tmp_path / "a.txt").write_text("biologie")
    (tmp_path / "b.md").write_text("histoire")
    (tmp_path / "c.bin").write_bytes(b"\x00")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "d.txt").write_text("geographie")

    docs = collect_documents(tmp_path)
    assert [doc.path.name for doc in docs] == ["a.txt", "b.md", "d.txt"]

    capped = collect_documents(tmp_path, max_files=2)
    assert [doc.path.name for doc in capped] == ["a.txt", "b.md"]


def test_build_plan_groups_similar_vectors():
    docs = [_doc("a", "biologie cellule"), _doc("b", "biologie cellule"), _doc("c", "histoire")]
    vectors = [[1.0, 0.0, 0.0], [0.99, 0.01, 0.0], [0.0, 1.0, 0.0]]
    plan = build_plan(docs, vectors, threshold=0.9)
    assert len(plan.clusters) == 1
    assert set(plan.clusters[0].members) == {0, 1}
    assert plan.clusters[0].cohesion >= 0.9
    assert len(plan.edges) == 1
    assert plan.clusters[0].name


def test_build_plan_makes_unique_names():
    docs = [_doc(f"d{i}", "topic mot repete") for i in range(4)]
    vectors = [[1.0, 0.0], [0.99, 0.0], [0.0, 1.0], [0.0, 0.99]]
    plan = build_plan(docs, vectors, threshold=0.9)
    assert len(plan.clusters) == 2
    names = [cluster.name for cluster in plan.clusters]
    assert len(set(names)) == 2
    assert any(name.endswith("-2") for name in names)


def test_build_plan_respects_min_and_max_cluster():
    docs = [_doc(f"d{index}", "") for index in range(5)]
    vectors = [[1.0, 0.0]] * 3 + [[0.0, 1.0]] * 2

    wide = build_plan(docs, vectors, threshold=0.9, min_cluster=3)
    assert len(wide.clusters) == 1
    assert set(wide.clusters[0].members) == {0, 1, 2}

    narrow_docs = [_doc(f"n{index}", "") for index in range(4)]
    narrow = build_plan(narrow_docs, [[1.0, 0.0]] * 4, threshold=0.9, max_cluster=2)
    assert all(len(cluster.members) <= 2 for cluster in narrow.clusters)


def test_name_cluster_uses_keywords():
    name = name_cluster([_doc("a", "biologie cellule molecule"), _doc("b", "biologie cellule")])
    assert name.startswith("Biologie")


def test_sanitize_name_strips_invalid_characters():
    assert sanitize_name("a/b:c*?") == "a-b-c"
    assert sanitize_name("...") == ""
    assert len(sanitize_name("x" * 100)) <= 40


def test_embed_documents_uses_cache(tmp_path):
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("hello")
    second.write_text("world")
    docs = [Document(first, "hello"), Document(second, "world")]
    calls: list[list[str]] = []

    def fake_embed(texts, model, host, timeout):
        calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    vectors, mode, warning = embed_documents(
        docs, model="m", cache_dir=tmp_path / "cache", embedder=fake_embed
    )
    assert mode == "embeddings" and warning is None
    assert len(vectors) == 2 and len(calls) == 1

    again, mode, _warning = embed_documents(
        docs, model="m", cache_dir=tmp_path / "cache", embedder=fake_embed
    )
    assert mode == "embeddings"
    assert len(calls) == 1
    assert again == vectors


def test_embedding_cache_invalidated_when_file_changes(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("hello")
    docs = [Document(path, "hello")]
    calls: list[list[str]] = []

    def fake_embed(texts, model, host, timeout):
        calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    cache = tmp_path / "cache"
    embed_documents(docs, model="m", cache_dir=cache, embedder=fake_embed)
    embed_documents(docs, model="m", cache_dir=cache, embedder=fake_embed)
    assert len(calls) == 1

    path.write_text("hello world")
    embed_documents(docs, model="m", cache_dir=cache, embedder=fake_embed)
    assert len(calls) == 2


def test_embed_documents_falls_back_to_lexical():
    docs = [_doc("a", "biologie cellule"), _doc("b", "histoire")]

    def boom(texts, model, host, timeout):
        raise EmbeddingError("ollama down")

    vectors, mode, warning = embed_documents(docs, embedder=boom)
    assert mode == "lexical"
    assert warning is not None and "repli" in warning
    assert all(isinstance(vector, dict) for vector in vectors)


def test_embed_documents_forced_lexical():
    docs = [_doc("a", "biologie cellule")]
    vectors, mode, warning = embed_documents(docs, prefer_embeddings=False)
    assert mode == "lexical"
    assert warning == "mode lexical force"
    assert isinstance(vectors[0], dict)


class _Response:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args) -> bool:
        return False


def test_ollama_embed_batch_endpoint():
    seen: list[str] = []

    def opener(request, timeout=0):
        seen.append(request.full_url)
        return _Response({"embeddings": [[1, 2], [3, 4]]})

    vectors = ollama_embed(["a", "b"], "m", opener=opener)
    assert vectors == [[1.0, 2.0], [3.0, 4.0]]
    assert seen == ["http://127.0.0.1:11434/api/embed"]


def test_ollama_embed_legacy_fallback():
    def opener(request, timeout=0):
        if request.full_url.endswith("/api/embed"):
            raise OSError("not found")
        return _Response({"embedding": [9, 8]})

    assert ollama_embed(["x", "y"], "m", opener=opener) == [[9.0, 8.0], [9.0, 8.0]]


def test_ollama_embed_raises_when_unreachable():
    def opener(request, timeout=0):
        raise OSError("connection refused")

    with pytest.raises(EmbeddingError):
        ollama_embed(["x"], "m", opener=opener)


def test_apply_plan_moves_and_restores(tmp_path, monkeypatch):
    monkeypatch.setattr(organize_module.archive, "data_dir", lambda: tmp_path / "data")
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("biologie cellule")
    (root / "b.txt").write_text("biologie cellule")
    docs = [
        Document(root / "a.txt", "biologie cellule"),
        Document(root / "b.txt", "biologie cellule"),
    ]
    plan = build_plan(docs, [[1.0, 0.0], [0.99, 0.0]], threshold=0.9)
    plan.root = str(root)

    manifest, failures = apply_plan(plan, {0: plan.clusters[0].name})
    assert failures == []
    assert len(manifest.entries) == 2
    folder = root / plan.clusters[0].name
    assert (folder / "a.txt").exists() and (folder / "b.txt").exists()
    assert archive.load_manifest(manifest.id) is not None

    loaded = archive.load_manifest(manifest.id)
    assert loaded is not None
    done, restore_failures = archive.restore(loaded)
    assert done == 2 and restore_failures == []
    assert (root / "a.txt").exists() and (root / "b.txt").exists()


def test_apply_plan_collision_appends_suffix(tmp_path, monkeypatch):
    monkeypatch.setattr(organize_module.archive, "data_dir", lambda: tmp_path / "data")
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("biologie")
    docs = [Document(root / "a.txt", "biologie")]
    plan = build_plan(docs, [[1.0]], threshold=0.5)
    plan.root = str(root)
    plan.clusters = [organize_module.Cluster(name="Biologie", members=[0], cohesion=1.0)]

    folder = root / "Biologie"
    folder.mkdir()
    (folder / "a.txt").write_text("existing")

    manifest, failures = apply_plan(plan, {0: "Biologie"})
    assert failures == []
    assert (folder / "a.txt").read_text() == "existing"
    assert (folder / "a (2).txt").exists()
    assert manifest.entries[0].archived.endswith("a (2).txt")


def test_apply_plan_preserves_arabic_folder_name(tmp_path, monkeypatch):
    monkeypatch.setattr(organize_module.archive, "data_dir", lambda: tmp_path / "data")
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("تقارير", encoding="utf-8")
    (root / "b.txt").write_text("تقارير", encoding="utf-8")
    docs = [Document(root / "a.txt", "تقارير"), Document(root / "b.txt", "تقارير")]
    plan = build_plan(docs, [[1.0, 0.0], [0.99, 0.0]], threshold=0.9)
    plan.root = str(root)

    manifest, failures = apply_plan(plan, {0: "تقارير"})
    assert failures == []
    assert (root / "تقارير" / "a.txt").exists()
    assert (root / "تقارير" / "b.txt").exists()
    assert len(manifest.entries) == 2


def test_apply_plan_skips_invalid_folder_name(tmp_path, monkeypatch):
    monkeypatch.setattr(organize_module.archive, "data_dir", lambda: tmp_path / "data")
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("x")
    docs = [Document(root / "a.txt", "x")]
    plan = build_plan(docs, [[1.0]], threshold=0.5)
    cluster = organize_module.Cluster(name="..", members=[0], cohesion=1.0)
    plan.root = str(root)
    plan.clusters = [cluster]

    manifest, failures = apply_plan(plan, {0: ".."})
    assert manifest.entries == []
    assert failures and failures[0][1] == "nom de dossier invalide"
    assert (root / "a.txt").exists()
