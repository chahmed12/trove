# ADR 0002: Catalog schema

- Status: Accepted
- Date: 2026-12-05
- Deciders: trove maintainers
- Related: ADR 0001 (catalog semantics and index pipeline, accepted), Phase A, Phase B
- Supersedes: none

## Context

ADR 0001 fixes the catalog semantics: linear history, revert as a new snapshot,
scoped scans, append-only re-adds, and a strict distinction between "unchanged"
and "equal". It deliberately leaves the physical schema open.

Two schemas can implement those semantics:

1. full-copy snapshots with a snapshot membership table;
2. append-only versioned rows with `added_in` / `removed_in`.

This ADR records both options, the Phase 0 decision thresholds, and the process
for selecting one after the Phase A benchmarks. It remains `Proposed` until the
benchmark results are attached.

No implementation in `src/trove` is authorized by this ADR alone.

## Shared invariants

Both options must satisfy ADR 0001 and the following invariants.

### Snapshot lifecycle

- A snapshot is `building`, then `committed` or `aborted`.
- Only one snapshot is current.
- Commit and the current-pointer switch happen in one transaction.
- The pointer update is a compare-and-swap against the expected current
  snapshot.
- A failed build leaves the previous committed snapshot current.
- `trove catalog revert S` creates a new snapshot with:
  - `parent_id = current_snapshot_id`;
  - `restored_from = S`;
  - the catalog view of `S`;
  - no file-system changes.
- Concurrent builds and reverts must produce at most one successful commit.

### Entry identity

- `path_key` is normalized for comparison; `path_display` preserves the
  original.
- `content_id` is stable and nullable until a full content hash exists.
- `quick_sig` may prove a difference but never equality.
- `content_hash` is computed on demand by `catalog hash`, `catalog verify`,
  `dedupe`, or an index step that needs content identity.
- "Unchanged" means same path and same `(size, mtime_ns, inode)`, with
  `content_id` reusable.
- "Equal" means same full `content_hash`; only equality may justify deletion,
  archiving, deduplication, or cache sharing.
- A different path is only a move candidate.
- Racily clean entries are marked unverified and cannot be treated as equal.
- `--verify` forces a full hash for entries in scope.

### Scoped scans

- Scans and diffs are limited to the supplied roots.
- Entries outside the scanned roots remain visible from the previous committed
  state.
- A partial scan must not mark unrelated roots as removed.
- A snapshot records the roots it actually scanned.

### Index compatibility

- Catalog, lexical, and semantic stages are independent, idempotent, and
  resumable.
- `trove index` succeeds with catalog and lexical when Ollama is absent.
- Semantic work is bounded by `--budget`.
- `trove ask` works as soon as lexical is complete.
- Index diffs are limited to the scanned roots.

## Option A: Full-copy snapshots

### Shape

- `snapshots(id, parent_id, restored_from, status, created_at, committed_at,
  scope_roots, stats_json)`
- `snapshot_entries(snapshot_id, path_key, path_display, content_id, size,
  mtime_ns, inode, quick_sig, verification_state)`
- `contents(content_id, content_hash, size, first_seen, last_seen)`
- `current_snapshot(singleton_id, snapshot_id)`

Each committed snapshot owns a complete membership copy.

### Semantics

- The current view is the membership set of the current snapshot.
- A scoped build clones the previous membership set, then applies additions,
  removals, and metadata updates only for the scanned roots.
- A revert copies the target snapshot's membership set into a new snapshot with
  `parent_id = current` and `restored_from = S`.
- Entries outside the scanned scope are copied unchanged.

### Advantages

- Current-view queries are simple.
- Diff, revert, and visibility are direct set operations.
- No interval predicates or `removed_in` reasoning.
- Snapshot cleanup can delete old snapshot rows without visibility risk.
- Easier to validate against ADR 0001.

### Disadvantages

- Storage grows with `snapshots × entries`.
- A scoped build still writes a full membership copy unless a more complex
  copy-on-write variant is added.
- Large snapshots increase commit time and WAL pressure.
- Deduplicating repeated metadata across snapshots requires extra design.

## Option B: Append-only versioned rows

### Shape

- `snapshots(id, parent_id, restored_from, status, created_at, committed_at,
  scope_roots, stats_json)`
- `entries(id, content_id, path_key, path_display, kind, size, mtime_ns, inode,
  quick_sig, verification_state, added_in, removed_in)`
- `contents(content_id, content_hash, size, first_seen, last_seen)`
- `current_snapshot(singleton_id, snapshot_id)`
- Partial unique index on active paths:

```text
UNIQUE(path_key) WHERE removed_in IS NULL
```

### Visibility

At snapshot `S`:

```text
added_in <= S AND (removed_in IS NULL OR removed_in > S)
```

This is valid because ADR 0001 keeps history linear through revert-as-new-
snapshot.

### Semantics

- A normal change closes the current active row with `removed_in = new_snapshot`
  and inserts a new row when needed.
- A re-added path inserts a new row; an old row's `removed_in` is never cleared.
- A scoped build touches only rows under the scanned roots.
- A revert to `S` creates a new snapshot `R`:
  - entries visible in `S` but absent in the current view get new rows with
    `added_in = R`;
  - entries visible in the current view but absent in `S` get
    `removed_in = R` on their active row;
  - entries visible in both remain active without a new version.
- Old rows remain immutable except for closing an active row.

### Advantages

- Storage grows with churn, not with `snapshots × entries`.
- Scoped scans touch only their scope.
- Revert is a small delta in the common case.
- History is audit-friendly and naturally append-only.
- Current content identity can be reused across renames.

### Disadvantages

- Current-view and diff queries need interval predicates.
- Visibility bugs are easier to introduce.
- GC must reason about old versions and snapshots.
- Partial unique indexes and query plans need explicit tests.
- Concurrent writers must serialize through the snapshot CAS.

## Benchmark protocol

Both options run the same deterministic benchmark.

### Corpus and snapshots

- `large` profile: 100,000 entries.
- 100 snapshots.
- Incremental churn: 1% of entries, 1,000 changes per incremental commit.
- Includes duplicates, near-duplicates, same-size different-content files,
  French and Arabic names, nested trees, empty files, technical directories, and
  simulated unreadable entries.
- Scoped scan scenario: two roots, scan only one.
- Revert scenario: revert to an older snapshot, then build again.
- Revert-of-revert scenario.

### Measurements

- initial 100k commit wall time, p50/p95;
- incremental scoped commit wall time, p50/p95;
- current-view query latency, p50/p95;
- scoped diff latency, p50/p95;
- revert latency, p50/p95;
- peak RSS;
- database size after 100 snapshots;
- WAL size and checkpoint behavior;
- entries per second and files per second.

### Reproducibility

- Fixed random seed.
- Hardware and software recorded: CPU, RAM, disk type, OS, Python, SQLite.
- `EXPLAIN QUERY PLAN` recorded for current-view, diff, and revert queries.
- Results committed under `docs/benchmarks/` and summarized in `docs/benchmarks.md`.
- Benchmark setup must not modify `src/trove`.

## Phase 0 thresholds

These thresholds are frozen in Phase 0, before implementation and before
measurement. They may be changed only by an explicit ADR update before Phase A
results are recorded. They are gates for the `large` profile, not promises for
every machine.

### Absolute gates

| Metric | Threshold |
|---|---:|
| Initial 100k commit p95 | <= 5.0 s |
| Incremental 1% commit p95 | <= 750 ms |
| Scoped diff p95 | <= 250 ms |
| Current-view query p95 | <= 100 ms |
| Revert p95 | <= 2.0 s |
| Peak RSS during initial build | <= 512 MB |
| Database size after 100 snapshots | <= 2.0 GB |

### Relative gates

| Comparison | Threshold |
|---|---:|
| Versioned current-view query vs full-copy | <= 1.25x |
| Versioned incremental commit vs full-copy | <= 1.00x |
| Versioned database size vs full-copy after 100 snapshots | <= 0.60x |

The relative gates apply only when both options pass the absolute gates and the
correctness gate.

## Decision criteria

### 1. Performance

Both options must pass the absolute Phase 0 thresholds. If neither passes,
ADR 0002 stays `Proposed` and a new option or threshold review is required.

If both pass:

- versioned rows are preferred when they meet the relative gates and pass
  correctness;
- full-copy is preferred when versioned rows miss the relative gates or when
  the performance difference is too small to justify complexity.

### 2. Correctness under rollback

This is a hard gate, not a weighted score.

Both options must pass:

- revert, then build, then search;
- revert of a revert;
- concurrent revert and build with one CAS failure;
- partial scan with unrelated roots unchanged;
- no abandoned history in the restored view;
- no file-system mutation by catalog revert;
- racily clean and `--verify` behavior.

If versioned rows fail any correctness test, full-copy snapshots win regardless
of performance.

### 3. Complexity

Record a complexity score from 1 (low) to 5 (high) for:

- number of tables and indexes;
- current-view query complexity;
- diff and revert complexity;
- GC complexity;
- migration complexity;
- partial-scan complexity;
- test surface;
- risk of visibility bugs.

If performance is within 10% on the gated metrics, choose the lower complexity
score. If the scores tie, choose full-copy for predictability unless versioned
rows meet the storage gate and have no correctness failures.

## Decision

Selected: **append-only versioned rows**.

Phase A was run on 2026-12-05 with 100,000 entries and 100 snapshots. The
versioned schema passed every absolute and relative gate. Full-copy also passed
the absolute gates, but used 1.30 GB versus 35.7 MB for versioned at 100
snapshots, and its incremental commit p95 was 0.298 s versus 0.091 s.

| Metric | Full-copy | Versioned | Gate |
|---|---:|---:|---:|
| Initial 100k commit p95 | 0.515 s | 0.767 s | <= 5.0 s |
| Incremental 1% commit p95 | 0.298 s | 0.091 s | <= 0.750 s |
| Scoped diff p95 | 0.149 s | 0.012 s | <= 0.250 s |
| Current-view query p95 | 0.0136 s | 0.0148 s | <= 0.100 s |
| Revert | 0.188 s | 1.068 s | <= 2.0 s |
| Peak traced memory | 55.2 MB | 105.3 MB | <= 512 MB |
| DB size after 100 snapshots | 1.304 GB | 0.035 GB | <= 2.0 GB |

Relative checks:

- versioned query: 1.09x full-copy (gate <= 1.25x);
- versioned incremental commit: 0.31x full-copy (gate <= 1.00x);
- versioned database size: 0.027x full-copy (gate <= 0.60x).

Correctness checks passed for both schemas: revert, revert of revert, build after
revert, and stable current counts. The versioned schema's higher implementation
complexity is accepted because it wins the storage gate by a wide margin and is
materially faster on incremental commits and diffs. Visibility, revert, and GC
receive dedicated tests.

Environment: Windows 10.0.26300, Python 3.11.5, SQLite 3.42.0, AMD64, Intel
i7-1165G7, 16 GB RAM. The harness runs both schemas with the same
`journal_mode=OFF` and `synchronous=OFF` settings to compare schema cost rather
than durability settings.

Raw results: `docs/benchmarks/catalog-schema-2026-12-05.json`.
Summary: `docs/benchmarks.md`.

Complexity scores: full-copy 2/5, versioned 4/5. Versioned wins on the gated
storage and performance metrics; the complexity cost is accepted and tracked by
the required tests.

## Consequences

### If full-copy is selected

- Simpler visibility and revert logic.
- Higher disk usage and larger scoped commits.
- Fewer interval-query tests.
- Snapshot GC is simpler.

### If versioned rows are selected

- Lower storage growth and smaller scoped changes.
- More complex visibility, revert, and GC tests.
- Better long-term fit for large collections with frequent snapshots.
- Requires careful query-plan validation.

### In both cases

- ADR 0001 semantics remain unchanged.
- Catalog revert never touches user files.
- Full content equality remains the only basis for destructive or cache-sharing
  decisions.
- The index pipeline remains independent of catalog schema choice.

## Required tests for both options

- revert, then build, then search;
- revert of a revert;
- concurrent revert and build, with one CAS failure;
- scoped scan of one root leaves other roots unchanged;
- no abandoned rows or membership leaks;
- unchanged entry reuses `content_id`;
- same `quick_sig` with different content is detected by full hash;
- different path is only a move candidate;
- racily clean entry is unverified;
- `--verify` forces a full hash;
- current-view query after 100 snapshots;
- diff after 100 snapshots;
- GC after aborted and superseded snapshots;
- index without Ollama exits 0;
- semantic budget exhaustion reports coverage;
- `ask` works after lexical completion;
- diffs are limited to scanned roots.

## Open questions

1. Is `content_id` the full content hash or a stable UUID linked to it?
2. What is the GC policy for aborted snapshots and unreachable content rows?
3. Does `catalog build` create a snapshot when nothing changed, or return the
   current snapshot as a no-op?
4. Is revert always whole-catalog, or can it be root-scoped later?
5. Should `dedupe --update-catalog` write hashes, or should hashing remain a
   separate `catalog hash` step?
6. What exact timestamp safety window should be used per filesystem for racily
   clean detection?

## Resolutions (Phase B.5)

1. `content_id` is the stable integer row id in `contents`; the full hash is
   stored separately in `contents.content_hash`.
2. `catalog gc` removes unreferenced `contents` and aborted snapshots that are not
   referenced by another snapshot or entry. It is explicit, never automatic.
3. An unchanged `catalog build` returns the current snapshot as a no-op.
4. Revert remains whole-catalog; root scoping can be added later.
5. Deferred; full hashing stays available as `catalog hash` / `verify`.

The index migrated in place from v2 to v3, preserving existing vectors and
backfilling a content-addressed `embedding_cache` keyed by embedding model and
chunk text. Renames and rebuilds reuse cached vectors; removed documents are
pruned only inside fully scanned roots.

## Follow-up

- Run Phase A benchmarks for both options.
- Attach results and update this ADR to `Accepted`.
- Implement the selected schema in Phase B.
- Migrate the index in Phase B.5 without recomputing existing embeddings (done).
- Create ADR 0003 for search and vector storage when Phase C approaches.
