"""Tests for local LLM study material generation (no Ollama required)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trove.core import revise
from trove.core.organize import Document


def _doc(name: str = "note.txt", text: str = "La mitose divise une cellule.") -> Document:
    return Document(path=Path(name), text=text)


def _payload(cards: int = 1, quiz: int = 0) -> str:
    data = {
        "cards": [
            {"question": f"Question {index} ?", "answer": f"Reponse {index}."}
            for index in range(cards)
        ],
        "quiz": [
            {
                "question": f"QCM {index} ?",
                "choices": ["A", "B", "C"],
                "answer": 1,
                "explanation": "Parce que B.",
            }
            for index in range(quiz)
        ],
    }
    return json.dumps(data)


class _Response:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args) -> bool:
        return False


def test_collect_sources_filters_recursive_and_caps(tmp_path):
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "b.md").write_text("beta", encoding="utf-8")
    (tmp_path / "c.bin").write_bytes(b"\x00")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "d.txt").write_text("delta", encoding="utf-8")

    documents, warnings = revise.collect_sources([tmp_path])
    assert [document.path.name for document in documents] == ["a.txt", "b.md", "d.txt"]
    assert warnings == []

    capped, capped_warnings = revise.collect_sources([tmp_path], max_files=2)
    assert [document.path.name for document in capped] == ["a.txt", "b.md"]
    assert any("limite 2" in warning for warning in capped_warnings)

    shallow, _ = revise.collect_sources([tmp_path], recursive=False)
    assert [document.path.name for document in shallow] == ["a.txt", "b.md"]


def test_collect_sources_handles_missing_and_unsupported(tmp_path):
    (tmp_path / "notes.bin").write_bytes(b"\x00")
    documents, warnings = revise.collect_sources([tmp_path / "missing", tmp_path / "notes.bin"])
    assert documents == []
    assert any("Introuvable" in warning for warning in warnings)
    assert any("Format non supporte" in warning for warning in warnings)


def test_build_messages_includes_schema_and_language():
    messages = revise.build_messages(_doc(), cards=2, quiz=1, lang="fr")
    assert messages[0]["role"] == "system"
    assert "French" in messages[0]["content"]
    user = messages[1]["content"]
    assert "note.txt" in user
    assert "La mitose" in user
    assert '"cards"' in user and '"quiz"' in user


def test_parse_payload_accepts_fences_and_lists():
    fenced = revise.parse_payload('```json\n{"cards": []}\n```')
    assert fenced["cards"] == []

    listed = revise.parse_payload('[{"question": "q", "answer": "a"}]')
    assert listed["cards"][0]["question"] == "q"


def test_parse_payload_rejects_garbage():
    with pytest.raises(revise.ReviseError):
        revise.parse_payload("definitely not json")


def test_revise_documents_builds_deck_and_sets_source():
    seen: list[str] = []

    def chat(messages, model, host, timeout):
        seen.append(messages[-1]["content"])
        return json.dumps(
            {
                "cards": [
                    {"question": "Q1 ?", "answer": "A1."},
                    {"question": "Q1 ?", "answer": "doublon"},
                ],
                "quiz": [
                    {
                        "question": "QCM ?",
                        "choices": ["un", "deux", "trois"],
                        "answer": "B",
                    }
                ],
            }
        )

    deck = revise.revise_documents(
        [_doc()], model="test-chat", host="http://x", cards=3, quiz=2, chat=chat
    )
    assert deck.model == "test-chat"
    assert len(deck.cards) == 1
    assert deck.cards[0].source == "note.txt"
    assert len(deck.quiz) == 1
    assert deck.quiz[0].answer == 1
    assert seen and "flashcard" in seen[0].lower()


def test_revise_documents_tolerates_bad_json_per_doc():
    calls = {"count": 0}

    def chat(messages, model, host, timeout):
        calls["count"] += 1
        if calls["count"] == 1:
            return "broken"
        return _payload(cards=1)

    docs = [_doc("first.txt"), _doc("second.txt")]
    deck = revise.revise_documents(docs, model="m", host="h", chat=chat)
    assert len(deck.cards) == 1
    assert deck.cards[0].source == "second.txt"
    assert deck.warnings and "first.txt" in deck.warnings[0]


def test_revise_documents_raises_when_nothing_usable():
    def chat(messages, model, host, timeout):
        return "{}"

    with pytest.raises(revise.ReviseError, match="Aucun contenu exploitable"):
        revise.revise_documents([_doc()], model="m", host="h", chat=chat)


def test_revise_documents_stops_when_backend_unavailable():
    calls = {"count": 0}

    def chat(messages, model, host, timeout):
        calls["count"] += 1
        raise revise.ChatUnavailable("down")

    docs = [_doc("a.txt"), _doc("b.txt")]
    with pytest.raises(revise.ChatUnavailable):
        revise.revise_documents(docs, model="m", host="h", chat=chat)
    assert calls["count"] == 1


def test_extract_quiz_validates_answers():
    payload = {
        "quiz": [
            {"question": "ok", "choices": ["a", "b"], "answer": 1},
            {"question": "bad", "choices": ["a", "b"], "answer": 9},
            {"question": "no choices", "choices": [], "answer": 0},
        ]
    }
    questions = revise.extract_quiz(payload, "note.txt", limit=2)
    assert len(questions) == 1
    assert questions[0].answer == 1


def test_ollama_chat_posts_to_chat_endpoint():
    seen: list[tuple[str, dict]] = []

    def opener(request, timeout=0):
        seen.append((request.full_url, json.loads(request.data.decode("utf-8"))))
        return _Response({"message": {"content": "bonjour"}})

    messages = [{"role": "user", "content": "salut"}]
    content = revise.ollama_chat(messages, "m", "http://127.0.0.1:11434/", opener=opener)
    assert content == "bonjour"
    url, payload = seen[0]
    assert url == "http://127.0.0.1:11434/api/chat"
    assert payload["model"] == "m"
    assert payload["messages"] == messages
    assert payload["stream"] is False
    assert payload["format"] == "json"


def test_ollama_chat_raises_on_transport_error():
    def opener(request, timeout=0):
        raise OSError("connection refused")

    with pytest.raises(revise.ChatUnavailable):
        revise.ollama_chat([{"role": "user", "content": "x"}], "m", "http://x", opener=opener)


def test_render_markdown_contains_cards_and_quiz():
    deck = revise.Deck(
        model="m",
        created="2026-01-01T00:00:00+00:00",
        documents=["note.txt"],
        cards=[revise.Card("Q ?", "A.", "note.txt")],
        quiz=[revise.QuizQuestion("QCM ?", ["un", "deux"], 1, "explication", "note.txt")],
    )
    markdown = revise.render_markdown(deck)
    assert "## Cartes" in markdown
    assert "**Question :** Q ?" in markdown
    assert "## Quiz" in markdown
    assert "**Reponse :** deux (1)" in markdown
    assert "**Explication :** explication" in markdown


def test_deck_to_dict_counts():
    deck = revise.Deck(
        model="m",
        created="now",
        cards=[revise.Card("q", "a")],
        quiz=[revise.QuizQuestion("q", ["a", "b"], 0)],
    )
    payload = deck.to_dict()
    assert payload["counts"] == {"cards": 1, "quiz": 1}
    assert payload["quiz"][0]["answer"] == 0
