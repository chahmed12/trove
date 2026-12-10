"""Benchmark exact semantic, lexical and hybrid retrieval.

This harness fills a real ``trove`` index with synthetic chunks, then measures
the actual ``trove.core.index`` query paths. It needs no Ollama and writes a
JSON report. Run it with the optional NumPy extra to compare the accelerated
ranking path:

    uv run python bench/search_index.py --count 10000 --out /tmp/search-10k.json
    uv run --extra search python bench/search_index.py --count 10000
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from trove.core import index as index_module

DEFAULT_COUNT = 10_000
DEFAULT_DIMENSIONS = 384
DEFAULT_REPEAT = 5


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
    return ordered[position]


def _vector(position: int, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[position % dimensions] = 1.0
    vector[(position * 7 + 3) % dimensions] += 0.5
    return vector


def _query_vector(dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[0] = 1.0
    return vector


def _prepare_index(db_path: Path, count: int, dimensions: int) -> None:
    conn = index_module._connect(db_path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with conn:
            for start in range(0, count, 1_000):
                stop = min(count, start + 1_000)
                documents = []
                chunks = []
                fts_rows = []
                for position in range(start, stop):
                    text = f"chunk {position} token{position} local retrieval benchmark"
                    documents.append(
                        (
                            position + 1,
                            f"root/file{position:07d}.txt",
                            index_module._hash_text(text),
                            1,
                            0.0,
                            1,
                            now,
                        )
                    )
                    chunks.append(
                        (
                            position + 1,
                            position + 1,
                            0,
                            text,
                            index_module._hash_text(text),
                            index_module._encode_vector(_vector(position, dimensions)),
                        )
                    )
                    fts_rows.append(
                        (
                            position + 1,
                            f"root/file{position:07d}.txt",
                            text,
                        )
                    )
                conn.executemany(
                    "INSERT INTO documents "
                    "(id, path, text_hash, size, mtime, chunks, indexed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    documents,
                )
                conn.executemany(
                    "INSERT INTO chunks "
                    "(id, document_id, ordinal, text, chunk_hash, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    chunks,
                )
                conn.executemany(
                    "INSERT INTO chunks_fts (chunk_id, path, text) VALUES (?, ?, ?)",
                    fts_rows,
                )
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
            for key, value in (
                ("index_version", index_module.INDEX_VERSION),
                ("vector_format", index_module.VECTOR_FORMAT),
                ("embed_model", "bench-embed"),
                ("dimensions", str(dimensions)),
                ("built_at", now),
                ("lexical_built_at", now),
                ("semantic_built_at", now),
                ("semantic_skipped", "0"),
            ):
                index_module._set_meta(conn, key, value)
    finally:
        conn.close()


def _timed_many(calls, repeat: int) -> dict[str, list[float]]:
    """Warm every path, then interleave repeats so caches stay comparable."""
    for _name, call in calls:
        call()
    durations: dict[str, list[float]] = {name: [] for name, _call in calls}
    for _ in range(repeat):
        for name, call in calls:
            started = time.perf_counter()
            call()
            durations[name].append(time.perf_counter() - started)
    return durations


def _summary(values: list[float]) -> dict[str, float]:
    return {
        "p50": round(statistics.median(values), 4),
        "p95": round(_percentile(values, 0.95), 4),
        "max": round(max(values), 4),
    }


def run(
    count: int, dimensions: int, repeat: int, force_no_numpy: bool = False
) -> dict[str, object]:
    query_vector = _query_vector(dimensions)

    def embedder(texts, model, host, timeout):
        return [query_vector for _ in texts]

    with tempfile.TemporaryDirectory(prefix="trove-search-bench-") as directory:
        db_path = Path(directory) / "index.sqlite3"
        started = time.perf_counter()
        _prepare_index(db_path, count, dimensions)
        prepare_s = time.perf_counter() - started

        context = (
            mock.patch.dict(sys.modules, {"numpy": None})
            if force_no_numpy
            else contextlib.nullcontext()
        )
        with context:
            timings = _timed_many(
                [
                    (
                        "semantic",
                        lambda: index_module.search(
                            "token37",
                            "bench-embed",
                            db_path=db_path,
                            top_k=5,
                            embedder=embedder,
                        ),
                    ),
                    (
                        "lexical",
                        lambda: index_module.lexical_search("token37", db_path=db_path, top_k=5),
                    ),
                    (
                        "hybrid",
                        lambda: index_module.search_index(
                            "token37",
                            "bench-embed",
                            db_path=db_path,
                            top_k=5,
                            embedder=embedder,
                        ),
                    ),
                ],
                repeat,
            )
        db_size = db_path.stat().st_size

    return {
        "count": count,
        "dimensions": dimensions,
        "repeat": repeat,
        "prepare_s": round(prepare_s, 3),
        "db_size_mb": round(db_size / (1024 * 1024), 2),
        "numpy": not force_no_numpy and importlib.util.find_spec("numpy") is not None,
        "semantic_s": _summary(timings["semantic"]),
        "lexical_s": _summary(timings["lexical"]),
        "hybrid_s": _summary(timings["hybrid"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--dimensions", type=int, default=DEFAULT_DIMENSIONS)
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT)
    parser.add_argument("--no-numpy", action="store_true", help="Force the Python fallback.")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    if args.count < 1 or args.dimensions < 1 or args.repeat < 1:
        parser.error("--count, --dimensions and --repeat must be >= 1")

    results = run(args.count, args.dimensions, args.repeat, force_no_numpy=args.no_numpy)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "results": results,
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
