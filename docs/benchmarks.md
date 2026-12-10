# Benchmarks

## Phase A: catalog schema

Date: 2026-12-05

The Phase A harness compares the two schemas proposed in ADR 0002 on a
deterministic 100,000-entry corpus with 100 snapshots and 1% churn per
incremental snapshot.

Environment:

- Windows 10.0.26300
- Python 3.11.5
- SQLite 3.42.0
- AMD64, Intel Core i7-1165G7, 16 GB RAM

Both schemas were measured with the same SQLite settings:
`journal_mode=OFF`, `synchronous=OFF`, `temp_store=MEMORY`, 200 MB cache, and
exclusive locking. The harness compares schema cost, not durability settings.

### Results

| Metric | Full-copy | Versioned | Phase 0 gate |
|---|---:|---:|---:|
| Initial 100k commit | 0.515 s | 0.767 s | <= 5.0 s |
| Incremental 1% commit p95 | 0.298 s | 0.091 s | <= 0.750 s |
| Scoped diff p95 | 0.149 s | 0.012 s | <= 0.250 s |
| Current-view query p95 | 0.0136 s | 0.0148 s | <= 0.100 s |
| Revert | 0.188 s | 1.068 s | <= 2.0 s |
| Second revert | 0.184 s | 1.154 s | <= 2.0 s |
| Build after revert | 0.253 s | 0.099 s | informational |
| Peak traced memory | 55.2 MB | 105.3 MB | <= 512 MB |
| Process RSS at end | 400.4 MB | 363.4 MB | informational |
| Database size after 100 snapshots | 1.304 GB | 0.035 GB | <= 2.0 GB |

### Relative checks

| Comparison | Measured | Gate |
|---|---:|---:|
| Versioned query vs full-copy | 1.09x | <= 1.25x |
| Versioned incremental commit vs full-copy | 0.31x | <= 1.00x |
| Versioned database size vs full-copy | 0.027x | <= 0.60x |

### Correctness checks

Both schemas passed:

- initial count: 100,000;
- latest count after 99 incremental snapshots: 100,000;
- revert to snapshot 50: 100,000;
- revert of revert to snapshot 100: 100,000;
- build after revert: 100,000.

The benchmark is a schema-cost comparison. Full correctness under rollback is
covered by the catalog test suite, not by count checks alone.

### Decision

ADR 0002 selects **append-only versioned rows**.

The versioned schema passes every absolute and relative gate. Full-copy is
simpler, but it uses 37x more disk at 100 snapshots, commits incrementally about
3.3x slower, and diffs about 13x slower. The versioned schema's extra complexity
is accepted and covered by dedicated visibility, revert, and GC tests.

### Reproduce

```text
uv run python bench/catalog_schema.py --entries 100000 --snapshots 100 \
  --out docs/benchmarks/catalog-schema-2026-12-05.json
```

Raw results are stored in `docs/benchmarks/catalog-schema-2026-12-05.json`.

## Phase D: exact retrieval at scale

Date: 2026-12-10

`bench/search_index.py` builds a real `trove` SQLite index with synthetic chunks
(384 dimensions, `float32` BLOBs) and times the production query paths:
`search` (semantic), `lexical_search` and `search_index` (hybrid). The harness
uses a stub embedder, so it measures ranking and SQLite cost rather than Ollama
latency. It reads the same index with and without the optional NumPy extra.

Environment:

- Windows 10.0.26300
- Python 3.11.5
- SQLite 3.42.0
- AMD64, Intel Core i7-1165G7, 16 GB RAM
- 5 repeats (10k), 3 repeats (100k), top-k = 5

### Results

| Chunks | Ranking | Semantic p50 | Semantic p95 | Lexical p50 | Hybrid p50 | Hybrid p95 | DB size |
|---:|---|---:|---:|---:|---:|---:|---:|
| 10,000 | NumPy | 0.129 s | 0.171 s | 0.0017 s | 0.139 s | 0.178 s | 23.0 MB |
| 10,000 | Python | 1.068 s | 1.178 s | 0.0031 s | 1.093 s | 1.152 s | 23.0 MB |
| 100,000 | NumPy | 1.240 s | 1.273 s | 0.0021 s | 1.258 s | 1.271 s | 230.9 MB |
| 100,000 | Python | 10.462 s | 10.855 s | 0.0013 s | 10.331 s | 10.336 s | 230.9 MB |

### Reading the numbers

- Exact semantic search stays interactive at 10k chunks with or without NumPy,
  and NumPy keeps 100k chunks near one second instead of roughly ten.
- Lexical search is effectively constant-time thanks to FTS5 and stays in the
  low milliseconds even at 100k chunks.
- Hybrid adds the semantic cost on top of the lexical pass, so it follows the
  same shape.
- Index size grows linearly (about 2.3 KB per 384-dimension chunk including FTS
  text), which is expected for exact search.

Timings are medians over interleaved repeats: the harness warms every path, then
rotates semantic, lexical and hybrid so the caches stay comparable. Absolute
values depend on CPU state and background load; repeated runs on the same
machine varied by up to about 2x for the pure-Python path. Treat the table as a
reference sample, not a CI threshold. WAL was enabled after this sample; spot
checks on the same machine showed no regression on the read paths.

### Decision

NumPy stays an optional `search` extra. The pure-Python path remains the
default so the core install does not grow, and the measured gap justifies
documenting `uv sync --extra search` for large local indexes. Exact search is
still accepted at the current `DEFAULT_MAX_FILES` ceiling; an ANN index remains
a future option rather than a Phase D requirement.

### Reproduce

```text
uv run python bench/search_index.py --count 10000 --repeat 5 \
  --out docs/benchmarks/search-10k-python-2026-12-10.json
uv run --extra search python bench/search_index.py --count 10000 --repeat 5 \
  --out docs/benchmarks/search-10k-numpy-2026-12-10.json
uv run python bench/search_index.py --count 100000 --repeat 3 \
  --out docs/benchmarks/search-100k-python-2026-12-10.json
uv run --extra search python bench/search_index.py --count 100000 --repeat 3 \
  --out docs/benchmarks/search-100k-numpy-2026-12-10.json
```

The 10k Python result above was produced with `--no-numpy` to force the
fallback in an environment that also had NumPy installed.
