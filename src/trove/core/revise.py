"""Generate study material (flashcards and quizzes) from local documents.

The only external dependency is a local Ollama server using its ``/api/chat``
endpoint. Documents are read locally, the model output is parsed defensively and
nothing is written unless the CLI is asked to produce an output file.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from trove.core.organize import SUPPORTED_EXTENSIONS, Document, read_snippet

DEFAULT_CARDS = 5
DEFAULT_QUIZ = 0
DEFAULT_MAX_FILES = 20
MAX_CARDS = 20
MAX_QUIZ = 10
CHAT_TIMEOUT = 120.0
SNIPPET_LIMIT = 4000
MAX_QUESTION = 500
MAX_ANSWER = 800
MAX_CHOICE = 300
MAX_EXPLANATION = 800

LANGUAGES = {"auto", "fr", "ar", "en"}
LANGUAGE_NAMES = {"fr": "French", "ar": "Arabic", "en": "English"}

ChatFn = Callable[[Sequence[Mapping[str, str]], str, str, float], str]
Opener = Callable[..., Any]


class ReviseError(RuntimeError):
    """Raised when study material cannot be generated."""


class ChatUnavailable(ReviseError):
    """Raised when the local chat backend cannot be reached."""


@dataclass
class Card:
    question: str
    answer: str
    source: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"question": self.question, "answer": self.answer, "source": self.source}


@dataclass
class QuizQuestion:
    question: str
    choices: list[str]
    answer: int
    explanation: str = ""
    source: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "question": self.question,
            "choices": list(self.choices),
            "answer": self.answer,
            "explanation": self.explanation,
            "source": self.source,
        }


@dataclass
class Deck:
    model: str
    created: str
    documents: list[str] = field(default_factory=list)
    cards: list[Card] = field(default_factory=list)
    quiz: list[QuizQuestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "created": self.created,
            "documents": list(self.documents),
            "counts": {"cards": len(self.cards), "quiz": len(self.quiz)},
            "cards": [card.to_dict() for card in self.cards],
            "quiz": [item.to_dict() for item in self.quiz],
            "warnings": list(self.warnings),
        }


def collect_sources(
    paths: Sequence[str | Path],
    recursive: bool = True,
    max_files: int = DEFAULT_MAX_FILES,
    limit: int = SNIPPET_LIMIT,
) -> tuple[list[Document], list[str]]:
    """Read supported text documents from files/directories, with warnings."""
    warnings: list[str] = []
    candidates: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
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
            if base.suffix.lower() in SUPPORTED_EXTENSIONS:
                add(base)
            else:
                warnings.append(f"Format non supporte : {base}")
            continue
        iterator = base.rglob("*") if recursive else base.glob("*")
        for child in iterator:
            if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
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
        text = read_snippet(path, limit)
        if text.strip():
            documents.append(Document(path=path, text=text))
        else:
            empty += 1
    if empty:
        warnings.append(f"{empty} document(s) vide(s) ou illisible(s) ignore(s).")
    return documents, warnings


def language_instruction(lang: str) -> str:
    if lang == "auto":
        return "Write every question and answer in the same language as the source text."
    name = LANGUAGE_NAMES.get(lang, "French")
    return f"Write every question and answer in {name}."


def _schema(cards: int, quiz: int) -> dict[str, object]:
    return {
        "cards": [{"question": "string", "answer": "string"}],
        "quiz": [
            {
                "question": "string",
                "choices": ["string", "string", "string"],
                "answer": "0-based index of the correct choice",
                "explanation": "string",
            }
        ]
        if quiz
        else [],
        "_counts": {"cards": cards, "quiz": quiz},
    }


def build_messages(
    document: Document, cards: int, quiz: int, lang: str = "auto"
) -> list[dict[str, str]]:
    system = (
        "You are a meticulous study assistant. Use only facts present in the "
        "provided source text. Never invent names, numbers or citations. "
        "Return one JSON object only, without markdown fences or commentary. "
        + language_instruction(lang)
    )
    request = [
        f"Source file: {document.path.name}",
        "",
        "---",
        document.text[:SNIPPET_LIMIT],
        "---",
        "",
        f"Create exactly {cards} flashcard(s)",
    ]
    if quiz:
        request.append(
            f"and exactly {quiz} multiple-choice question(s) with 3 choices each "
            "(answer is the 0-based index of the correct choice)"
        )
    request.append(".")
    request.append("JSON shape: " + json.dumps(_schema(cards, quiz)))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n".join(request)},
    ]


def ollama_chat(
    messages: Sequence[Mapping[str, str]],
    model: str,
    host: str,
    timeout: float = CHAT_TIMEOUT,
    opener: Opener | None = None,
    json_mode: bool = True,
) -> str:
    url = host.rstrip("/") + "/api/chat"
    payload: dict[str, object] = {
        "model": model,
        "messages": list(messages),
        "stream": False,
        "options": {"temperature": 0.2},
    }
    if json_mode:
        payload["format"] = "json"
    body = json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type": "application/json"})
    open_fn = opener or urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise ChatUnavailable(f"Ollama chat indisponible ({model}): {exc}") from exc

    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not content:
        content = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ChatUnavailable("reponse Ollama vide")
    return content


def parse_payload(raw: str) -> Mapping[str, Any]:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ReviseError("JSON invalide renvoye par le modele") from None
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ReviseError(f"JSON invalide renvoye par le modele: {exc}") from exc

    if isinstance(data, list):
        data = {"cards": data}
    if not isinstance(data, dict):
        raise ReviseError("Le modele n'a pas renvoye un objet JSON")
    return data


def _clean(value: object, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _answer_index(value: object, choices: list[str]) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        index = value
    elif isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            index = int(text)
        elif len(text) == 1 and text.isalpha():
            index = ord(text.upper()) - ord("A")
        else:
            return None
    else:
        return None
    return index if 0 <= index < len(choices) else None


def extract_cards(
    payload: Mapping[str, Any], source: str, limit: int = DEFAULT_CARDS
) -> list[Card]:
    if limit < 1:
        return []
    raw = payload.get("cards")
    if raw is None:
        raw = payload.get("flashcards")
    if not isinstance(raw, list):
        return []

    cards: list[Card] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        question = _clean(item.get("question"), MAX_QUESTION)
        answer = _clean(item.get("answer"), MAX_ANSWER)
        if question and answer:
            cards.append(Card(question=question, answer=answer, source=source))
        if len(cards) >= limit:
            break
    return cards


def extract_quiz(
    payload: Mapping[str, Any], source: str, limit: int = DEFAULT_QUIZ
) -> list[QuizQuestion]:
    if limit < 1:
        return []
    raw = payload.get("quiz")
    if raw is None:
        raw = payload.get("questions")
    if raw is None:
        raw = payload.get("mcq")
    if isinstance(raw, dict):
        raw = raw.get("questions")
    if not isinstance(raw, list):
        return []

    questions: list[QuizQuestion] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        question = _clean(item.get("question"), MAX_QUESTION)
        raw_choices = item.get("choices") or item.get("options")
        if not isinstance(raw_choices, list):
            continue
        choices = [
            choice for choice in (_clean(value, MAX_CHOICE) for value in raw_choices) if choice
        ]
        if not question or len(choices) < 2:
            continue
        answer = _answer_index(item.get("answer"), choices)
        if answer is None:
            continue
        explanation = _clean(item.get("explanation") or item.get("reason"), MAX_EXPLANATION)
        questions.append(
            QuizQuestion(
                question=question,
                choices=choices,
                answer=answer,
                explanation=explanation,
                source=source,
            )
        )
        if len(questions) >= limit:
            break
    return questions


def _dedupe(
    cards: Sequence[Card], quiz: Sequence[QuizQuestion]
) -> tuple[list[Card], list[QuizQuestion]]:
    seen_cards: set[str] = set()
    unique_cards: list[Card] = []
    for card in cards:
        key = card.question.casefold()
        if key in seen_cards:
            continue
        seen_cards.add(key)
        unique_cards.append(card)

    seen_quiz: set[str] = set()
    unique_quiz: list[QuizQuestion] = []
    for item in quiz:
        key = item.question.casefold()
        if key in seen_quiz:
            continue
        seen_quiz.add(key)
        unique_quiz.append(item)
    return unique_cards, unique_quiz


def revise_documents(
    documents: Sequence[Document],
    model: str,
    host: str,
    cards: int = DEFAULT_CARDS,
    quiz: int = DEFAULT_QUIZ,
    lang: str = "auto",
    timeout: float = CHAT_TIMEOUT,
    chat: ChatFn | None = None,
) -> Deck:
    if not documents:
        raise ReviseError("Aucun document a reviser.")

    chat_fn = chat or ollama_chat
    all_cards: list[Card] = []
    all_quiz: list[QuizQuestion] = []
    warnings: list[str] = []
    used: list[str] = []

    for document in documents:
        if not document.text.strip():
            continue
        used.append(str(document.path))
        messages = build_messages(document, cards, quiz, lang)
        try:
            raw = chat_fn(messages, model, host, timeout)
            payload = parse_payload(raw)
        except ChatUnavailable:
            raise
        except ReviseError as exc:
            warnings.append(f"{document.path.name}: {exc}")
            continue
        all_cards.extend(extract_cards(payload, str(document.path), cards))
        all_quiz.extend(extract_quiz(payload, str(document.path), quiz))

    if not all_cards and not all_quiz:
        detail = warnings[-1] if warnings else "reponse vide"
        raise ReviseError(f"Aucun contenu exploitable ({detail})")

    unique_cards, unique_quiz = _dedupe(all_cards, all_quiz)
    return Deck(
        model=model,
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        documents=used,
        cards=unique_cards,
        quiz=unique_quiz,
        warnings=warnings,
    )


def render_markdown(deck: Deck) -> str:
    lines = [
        "# Trove revise",
        "",
        f"- Modele : `{deck.model}`",
        f"- Genere : {deck.created}",
        f"- Documents : {len(deck.documents)}",
        "",
    ]
    if deck.cards:
        lines.extend(["## Cartes", ""])
        for index, card in enumerate(deck.cards, start=1):
            label = Path(card.source).name if card.source else "source"
            lines.extend(
                [
                    f"### Carte {index} ({label})",
                    "",
                    f"**Question :** {card.question}",
                    "",
                    f"**Reponse :** {card.answer}",
                    "",
                ]
            )
    if deck.quiz:
        lines.extend(["## Quiz", ""])
        for index, item in enumerate(deck.quiz, start=1):
            label = Path(item.source).name if item.source else "source"
            lines.extend([f"### Question {index} ({label})", "", item.question, ""])
            for choice in item.choices:
                lines.append(f"- [ ] {choice}")
            lines.extend(
                [
                    "",
                    f"**Reponse :** {item.choices[item.answer]} ({item.answer})",
                ]
            )
            if item.explanation:
                lines.extend(["", f"**Explication :** {item.explanation}"])
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
