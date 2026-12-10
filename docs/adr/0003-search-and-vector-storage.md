# ADR 0003: Search and vector storage

- Status: Accepted
- Date: 2026-12-09
- Deciders: trove maintainers
- Related: ADR 0001 (catalog semantics and index pipeline), ADR 0002 (catalog schema)
- Supersedes: none

## Context

`trove index` stores a lexical FTS5 layer and, when Ollama is available, one
embedding per text chunk. `trove ask` retrieves passages and then asks a local
chat model for a cited answer.

The v3 index stored each vector as JSON text. That was convenient for
debugging, but it inflates the database and forces `json.loads` for every
candidate on every query. `trove search` also did not exist: callers either used
the semantic-only `search()` or the lexical-only `lexical_search()`, and `ask`
did not combine them.

ADR 0001 requires search to work as soon as the lexical stage is complete, with
semantic ranking as an optional improvement. It also leaves the retrieval
layout open. This ADR chooses that layout.

## Decision

### 1. Store vectors as little-endian float32 BLOB

`chunks.embedding` and `embedding_cache.embedding` store packed
little-endian `float32` values:

```text
struct.pack("<{dimensions}f", *vector)
```

Rules:

- `dimensions` is recorded in `meta` for chunks and in `embedding_cache`;
- a BLOB whose length is not a multiple of 4 is unreadable and skipped;
- legacy JSON text is still accepted when reading, so a partially migrated or
  externally produced index remains readable;
- writes always use the binary format.

Rationale:

- roughly 2x smaller than JSON for typical vectors;
- no parsing or locale-sensitive text conversion on the query path;
- predictable layout independent of Python's JSON representation;
- SQLite treats it as a normal BLOB, so no extension is required.

### 2. Migrate in place; do not recompute embeddings

`INDEX_VERSION` becomes `"4"`.

On open:

- v2 indexes first gain the missing columns and content-addressed cache;
- v3 and migrated v2 indexes convert chunk and cache vectors from JSON text to
  BLOB;
- the conversion preserves vector values and `embedding_cache` entries;
- an unknown older version is still rebuilt destructively, as before.

No migration calls Ollama and no migration re-embeds a chunk.

### 3. Exact search first, no ANN

Phase C uses exact cosine similarity over the indexed chunks. This keeps the
first `trove search` implementation deterministic, dependency-free and easy to
verify.

ANN indexes, quantization and external vector stores are explicitly deferred.
They become relevant only after a benchmark shows that exact search on the
target corpus is too slow.

### 4. Hybrid retrieval uses reciprocal rank fusion

`trove search` supports three modes:

| Mode | Retrieval |
| --- | --- |
| `lexical` | FTS5 BM25 only |
| `semantic` | exact cosine over embeddings only |
| `hybrid` | both, fused with reciprocal rank fusion |

Fusion:

```text
score(document chunk) = sum over result lists of 1 / (60 + rank)
```

Rules:

- each list contributes at most `2 * top_k` candidates;
- duplicates are merged by `(path, ordinal)`;
- the final list is sorted by fused score, then path, then ordinal;
- `hybrid` falls back to lexical when Ollama, the embedding model or the
  semantic index is unavailable;
- `hybrid` falls back to semantic when the FTS query cannot be built or the
  lexical layer is missing;
- explicit `lexical` and `semantic` modes do not silently switch.

The fused score is a ranking signal, not a calibrated probability.

### 5. Filters and empty results

- `roots` limits both lexical and semantic candidates to normalized paths under
  the requested roots.
- `trove search` returns exit code 0 with an empty result set when the index is
  valid but nothing matches.
- `trove ask` still requires at least one passage before calling the chat model.
- `trove search` never writes to the index, the audit log or user files.

## Consequences

### Positive

- Smaller index and cache for the same vectors.
- One retrieval path shared by `trove search` and `trove ask`.
- Search works without Ollama through lexical mode and automatic fallback.
- Existing v2/v3 indexes keep their vectors.
- Filtering by root is available without a new schema.

### Negative

- Binary vectors are less convenient to inspect with plain SQL.
- Exact search is linear in the number of embedded chunks.
- The migration adds one pass over chunks and cache rows on first open.
- Hybrid ranking needs dedicated tests: a bug can silently drop one retriever.

### Required tests

- BLOB encode/decode round trip and invalid BLOB rejection;
- v3 JSON vectors migrate to BLOB and remain searchable;
- v2 indexes still migrate and reuse their cached embeddings;
- hybrid fusion merges the same chunk only once;
- semantic failure falls back to lexical;
- lexical failure falls back to semantic;
- root filters apply to both retrievers;
- explicit modes do not silently fall back;
- `trove search` JSON includes query, actual mode, warning and results;
- `trove ask` still produces citations from hybrid hits.

## Follow-up

- Benchmark exact search on 10k and 100k chunks before considering ANN.
- Add cache eviction for `embedding_cache.last_used`.
- Consider optional `numpy` acceleration without making it mandatory.
