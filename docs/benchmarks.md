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
