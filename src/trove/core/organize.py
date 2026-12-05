"""Propose topic folders from local embeddings, with a human review step.

The AI part (Ollama embeddings) only *proposes* clusters; moving files happens
through the deterministic ``apply_plan`` path, writes a manifest and can be
reversed with ``trove restore``. When Ollama is unavailable a lexical TF fallback
keeps the command usable fully offline.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import shutil
import zipfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from trove.core import archive

SUPPORTED_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".org",
    ".log",
    ".csv",
    ".pdf",
    ".docx",
}
SNIPPET_LIMIT = 4000
DEFAULT_THRESHOLD = 0.78
DEFAULT_MAX_FILES = 300
DEFAULT_MAX_CLUSTER = 12
ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

STOPWORDS = set(
    [
        "a",
        "au",
        "aux",
        "avec",
        "ce",
        "ces",
        "dans",
        "de",
        "des",
        "du",
        "elle",
        "en",
        "et",
        "eux",
        "il",
        "je",
        "la",
        "le",
        "les",
        "leur",
        "lui",
        "ma",
        "mais",
        "me",
        "meme",
        "mes",
        "moi",
        "mon",
        "ne",
        "nos",
        "notre",
        "nous",
        "on",
        "ou",
        "par",
        "pas",
        "pour",
        "qu",
        "que",
        "qui",
        "sa",
        "se",
        "ses",
        "son",
        "sur",
        "ta",
        "te",
        "tes",
        "toi",
        "ton",
        "tu",
        "un",
        "une",
        "vos",
        "votre",
        "vous",
        "y",
        "est",
        "sont",
        "etre",
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "as",
        "by",
        "is",
        "are",
        "be",
        "this",
        "that",
        "these",
        "those",
        "from",
        "at",
        "it",
        "its",
        "into",
        "about",
        "your",
        "our",
        "their",
        "we",
        "you",
        "they",
        "he",
        "she",
        "not",
        "no",
        "yes",
        "في",
        "من",
        "على",
        "الى",
        "إلى",
        "عن",
        "مع",
        "هذا",
        "هذه",
        "ذلك",
        "التي",
        "الذي",
        "كان",
        "كانت",
        "هو",
        "هي",
        "هم",
        "ان",
        "أن",
        "او",
        "أو",
        "ثم",
        "قد",
        "كل",
        "بعض",
        "غير",
        "بين",
        "حتى",
        "لكن",
        "ولا",
        "ما",
        "لا",
        "لم",
        "لن",
    ]
)


EmbeddingFn = Callable[[Sequence[str], str, str, float], list[list[float]]]
Opener = Callable[..., Any]


class EmbeddingError(RuntimeError):
    """Raised when the local embedding backend cannot be reached."""


# --------------------------------------------------------------------------- #
# Text extraction and lightweight lexical vectors
# --------------------------------------------------------------------------- #
@dataclass
class Document:
    path: Path
    text: str

    @property
    def chars(self) -> int:
        return len(self.text)

    def to_dict(self) -> dict[str, object]:
        return {"path": str(self.path), "chars": self.chars}


def _pdf_text(path: Path, limit: int) -> str:
    try:
        import fitz
    except ImportError:
        return ""
    parts: list[str] = []
    total = 0
    try:
        document = fitz.open(str(path))
    except Exception:  # noqa: BLE001 - corrupt/encrypted pdfs are skipped
        return ""
    try:
        for page in document:
            chunk = page.get_text() or ""
            parts.append(chunk)
            total += len(chunk)
            if total >= limit:
                break
    finally:
        document.close()
    return " ".join(parts)[:limit]


def _docx_text(path: Path, limit: int) -> str:
    try:
        with zipfile.ZipFile(path) as bundle:
            xml = bundle.read("word/document.xml").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    text = re.sub(r"<[^>]+>", " ", xml)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()[:limit]


def read_snippet(path: str | Path, limit: int = SNIPPET_LIMIT) -> str:
    target = Path(path)
    suffix = target.suffix.lower()
    try:
        if suffix == ".pdf":
            return _pdf_text(target, limit)
        if suffix == ".docx":
            return _docx_text(target, limit)
        return target.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")[:limit]
    except OSError:
        return ""


def collect_documents(
    root: str | Path,
    recursive: bool = True,
    max_files: int = DEFAULT_MAX_FILES,
    limit: int = SNIPPET_LIMIT,
) -> list[Document]:
    base = Path(root).expanduser()
    candidates: list[Path] = []
    if base.is_file():
        if base.suffix.lower() in SUPPORTED_EXTENSIONS:
            candidates.append(base)
    elif base.is_dir():
        iterator = base.rglob("*") if recursive else base.glob("*")
        for child in iterator:
            if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                candidates.append(child)

    documents: list[Document] = []
    for path in sorted(candidates)[: max(0, max_files)]:
        text = read_snippet(path, limit)
        if text.strip():
            documents.append(Document(path=path, text=text))
    return documents


def _normalize_token(token: str) -> str:
    token = ARABIC_DIACRITICS.sub("", token)
    token = token.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    token = token.replace("ى", "ي").replace("ة", "ه")
    return token


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in TOKEN_RE.findall(text.lower()):
        token = _normalize_token(raw)
        if len(token) < 2 or token in STOPWORDS or token.isdigit():
            continue
        tokens.append(token)
    return tokens


def tf_vector(text: str) -> dict[str, float]:
    counts = Counter(tokenize(text))
    if not counts:
        return {}
    norm = math.sqrt(sum(value * value for value in counts.values()))
    return {token: value / norm for token, value in counts.items()}


def _norm(vector: Sequence[float] | Mapping[str, float]) -> float:
    if isinstance(vector, Mapping):
        return math.sqrt(sum(value * value for value in vector.values()))
    return math.sqrt(sum(value * value for value in vector))


def _dot(
    a: Sequence[float] | Mapping[str, float], b: Sequence[float] | Mapping[str, float]
) -> float:
    if isinstance(a, Mapping) or isinstance(b, Mapping):
        da = a if isinstance(a, Mapping) else {str(i): v for i, v in enumerate(a)}
        db = b if isinstance(b, Mapping) else {str(i): v for i, v in enumerate(b)}
        if len(da) > len(db):
            da, db = db, da
        return sum(value * db.get(key, 0.0) for key, value in da.items())
    return sum(x * y for x, y in zip(a, b, strict=False))


def cosine(
    a: Sequence[float] | Mapping[str, float],
    b: Sequence[float] | Mapping[str, float],
) -> float:
    denominator = _norm(a) * _norm(b)
    if denominator == 0:
        return 0.0
    return _dot(a, b) / denominator


# --------------------------------------------------------------------------- #
# Ollama embeddings (with cache) and lexical fallback
# --------------------------------------------------------------------------- #
def _post_json(url: str, payload: dict, timeout: float, opener: Opener) -> dict:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with opener(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
    return json.loads(body)


def ollama_embed(
    texts: Sequence[str],
    model: str,
    host: str = "http://127.0.0.1:11434",
    timeout: float = 60.0,
    opener: Opener = urlopen,
) -> list[list[float]]:
    if not texts:
        return []
    base = (host or "http://127.0.0.1:11434").rstrip("/")
    try:
        data = _post_json(
            f"{base}/api/embed",
            {"model": model, "input": list(texts)},
            timeout,
            opener,
        )
        embeddings = data.get("embeddings")
        if isinstance(embeddings, list) and len(embeddings) == len(texts):
            return [[float(value) for value in vector] for vector in embeddings]
    except (OSError, ValueError, TypeError):
        pass

    vectors: list[list[float]] = []
    for text in texts:
        try:
            data = _post_json(
                f"{base}/api/embeddings",
                {"model": model, "prompt": text},
                timeout,
                opener,
            )
            embedding = data.get("embedding")
            if not embedding:
                raise EmbeddingError("reponse vide")
            vectors.append([float(value) for value in embedding])
        except (OSError, ValueError, TypeError) as exc:
            raise EmbeddingError(f"Ollama embeddings indisponible ({model}): {exc}") from exc
    return vectors


def _cache_key(doc: Document, model: str) -> str | None:
    try:
        stat = doc.path.stat()
    except OSError:
        return None
    raw = f"{model}|{doc.path}|{stat.st_size}|{stat.st_mtime_ns}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _cache_get(cache_dir: Path, doc: Document, model: str) -> list[float] | None:
    key = _cache_key(doc, model)
    if key is None:
        return None
    target = cache_dir / f"{key}.json"
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return [float(value) for value in data["vector"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _cache_put(cache_dir: Path, doc: Document, model: str, vector: Sequence[float]) -> None:
    key = _cache_key(doc, model)
    if key is None:
        return
    target = cache_dir / f"{key}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"model": model, "vector": list(vector)}), encoding="utf-8")


def embed_documents(
    docs: Sequence[Document],
    model: str = "",
    host: str = "http://127.0.0.1:11434",
    cache_dir: Path | None = None,
    timeout: float = 60.0,
    prefer_embeddings: bool = True,
    embedder: EmbeddingFn | None = None,
) -> tuple[list[Sequence[float] | Mapping[str, float]], str, str | None]:
    if not docs:
        return [], "lexical", None

    if not prefer_embeddings:
        return [tf_vector(doc.text) for doc in docs], "lexical", "mode lexical force"

    vectors: list[Sequence[float] | Mapping[str, float] | None] = [None] * len(docs)
    pending: list[int] = []
    for index, doc in enumerate(docs):
        cached = _cache_get(cache_dir, doc, model) if cache_dir is not None else None
        if cached is not None:
            vectors[index] = cached
        else:
            pending.append(index)

    if pending:
        embed_fn = embedder or ollama_embed
        try:
            fresh = embed_fn([docs[i].text for i in pending], model, host, timeout)
            if len(fresh) != len(pending):
                raise EmbeddingError("reponse d'embedding incomplete")
        except EmbeddingError as exc:
            return (
                [tf_vector(doc.text) for doc in docs],
                "lexical",
                f"Embeddings indisponibles, repli lexical : {exc}",
            )
        for position, vector in zip(pending, fresh, strict=True):
            vectors[position] = vector
            if cache_dir is not None:
                _cache_put(cache_dir, docs[position], model, vector)

    resolved = [
        vector if vector is not None else tf_vector(doc.text)
        for vector, doc in zip(vectors, docs, strict=True)
    ]
    return resolved, "embeddings", None


# --------------------------------------------------------------------------- #
# Clustering and naming
# --------------------------------------------------------------------------- #
@dataclass
class Edge:
    source: int
    target: int
    score: float


@dataclass
class Cluster:
    name: str
    members: list[int]
    cohesion: float


@dataclass
class OrganizePlan:
    root: str
    mode: str
    threshold: float
    documents: list[Document] = field(default_factory=list)
    clusters: list[Cluster] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "mode": self.mode,
            "threshold": self.threshold,
            "documents": [doc.to_dict() for doc in self.documents],
            "clusters": [
                {
                    "name": cluster.name,
                    "cohesion": round(cluster.cohesion, 4),
                    "files": [str(self.documents[member].path) for member in cluster.members],
                }
                for cluster in self.clusters
            ],
            "edges": [
                {
                    "source": str(self.documents[edge.source].path),
                    "target": str(self.documents[edge.target].path),
                    "score": round(edge.score, 4),
                }
                for edge in self.edges[:500]
            ],
        }


def _pairwise_dense(
    vectors: Sequence[Sequence[float] | Mapping[str, float]],
) -> list[list[float]] | None:
    if any(isinstance(vector, Mapping) for vector in vectors):
        return None
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - optional speedup
        return None
    try:
        matrix = np.asarray(vectors, dtype=float)
    except ValueError:  # ragged / mixed dimensions
        return None
    if matrix.ndim != 2:
        return None
    norms = np.linalg.norm(matrix, axis=1)
    norms[norms == 0] = 1.0
    sims = (matrix @ matrix.T) / np.outer(norms, norms)
    np.clip(sims, -1.0, 1.0, out=sims)
    return sims.tolist()


def sanitize_name(name: str) -> str:
    cleaned = INVALID_NAME.sub(" ", name).strip().strip(".")
    cleaned = re.sub(r"\s+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = cleaned[:40].strip("-.")
    return "" if cleaned in {"", ".", ".."} else cleaned


def name_cluster(docs: Sequence[Document]) -> str:
    counts: Counter[str] = Counter()
    for doc in docs:
        counts.update(tokenize(doc.text))
    top = [token for token, _count in counts.most_common(6) if len(token) > 2]
    if not top:
        return "Groupe"
    return sanitize_name("-".join(token.capitalize() for token in top[:2])) or "Groupe"


def build_plan(
    docs: Sequence[Document],
    vectors: Sequence[Sequence[float] | Mapping[str, float]],
    threshold: float = DEFAULT_THRESHOLD,
    min_cluster: int = 2,
    max_cluster: int = DEFAULT_MAX_CLUSTER,
) -> OrganizePlan:
    n = len(docs)
    plan = OrganizePlan(root="", mode="", threshold=threshold, documents=list(docs))
    if n < 2:
        return plan

    norms = [_norm(vector) for vector in vectors]
    dense = _pairwise_dense(vectors)

    adjacency: dict[int, list[tuple[float, int]]] = {index: [] for index in range(n)}
    for i in range(n):
        for j in range(i + 1, n):
            if dense is not None:
                score = dense[i][j]
            else:
                denominator = norms[i] * norms[j]
                score = _dot(vectors[i], vectors[j]) / denominator if denominator else 0.0
            if score >= threshold:
                plan.edges.append(Edge(source=i, target=j, score=score))
                adjacency[i].append((score, j))
                adjacency[j].append((score, i))

    plan.edges.sort(key=lambda edge: edge.score, reverse=True)
    for neighbours in adjacency.values():
        neighbours.sort(reverse=True)

    degrees = {index: len(neighbours) for index, neighbours in adjacency.items()}
    assigned: set[int] = set()
    used_names: set[str] = set()

    for seed in sorted(range(n), key=lambda index: (-degrees[index], index)):
        if seed in assigned or not adjacency[seed]:
            continue
        members = [seed]
        assigned.add(seed)
        for _score, neighbour in adjacency[seed]:
            if len(members) >= max_cluster:
                break
            if neighbour in assigned:
                continue
            members.append(neighbour)
            assigned.add(neighbour)
        if len(members) < min_cluster:
            assigned.difference_update(members)
            continue

        pair_scores = [
            cosine(vectors[a], vectors[b])
            for position, a in enumerate(members)
            for b in members[position + 1 :]
        ]
        cohesion = sum(pair_scores) / len(pair_scores) if pair_scores else 0.0
        name = name_cluster([docs[member] for member in members])
        unique = name
        suffix = 2
        while unique.lower() in used_names:
            unique = f"{name}-{suffix}"
            suffix += 1
        used_names.add(unique.lower())
        plan.clusters.append(Cluster(name=unique, members=members, cohesion=cohesion))

    plan.clusters.sort(key=lambda cluster: (-len(cluster.members), -cluster.cohesion))
    return plan


# --------------------------------------------------------------------------- #
# Deterministic apply (manifest-backed, reversible)
# --------------------------------------------------------------------------- #
def _unique_target(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def apply_plan(
    plan: OrganizePlan,
    decisions: Mapping[int, str | None],
) -> tuple[archive.ArchiveManifest, list[tuple[str, str]]]:
    root = Path(plan.root).expanduser()
    entries: list[archive.ArchiveEntry] = []
    failures: list[tuple[str, str]] = []

    for index, cluster in enumerate(plan.clusters):
        folder = decisions.get(index)
        if not folder:
            continue
        safe = sanitize_name(folder)
        if not safe:
            failures.append((cluster.name, "nom de dossier invalide"))
            continue
        target_dir = root / safe
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            failures.append((str(target_dir), str(exc)))
            continue
        for member in cluster.members:
            source = plan.documents[member].path
            if not source.exists():
                failures.append((str(source), "introuvable"))
                continue
            target = _unique_target(target_dir / source.name)
            try:
                size = source.stat().st_size
                shutil.move(str(source), str(target))
            except OSError as exc:
                failures.append((str(source), str(exc)))
                continue
            entries.append(
                archive.ArchiveEntry(original=str(source), archived=str(target), size=size)
            )

    manifest = archive.ArchiveManifest(
        id=archive.new_session_id(),
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        dest=str(root),
        entries=entries,
    )
    if entries:
        archive.save_manifest(manifest)
    return manifest, failures
