# ADR 0001: Catalog semantics and index pipeline

- Status: Accepted
- Date: 2026-12-05
- Deciders: trove maintainers
- Related: ADR 0002 (catalog schema, proposed), Phase B, Phase B.5, Phase C
- Supersedes: none

## Context

`trove` v1.0 has no persistent inventory catalog. The retrieval index is keyed by
path, so a rename can force unnecessary work, and there is no shared notion of a
catalog snapshot, a scoped scan, or a safe rollback.

Large collections need stable semantics before a physical schema is chosen:

- a catalog view that can be restored without touching files;
- linear, auditable history;
- partial scans that do not erase unrelated roots;
- a clear separation between "unchanged" and "equal";
- an index pipeline that works without Ollama for its catalog and lexical layers.

This ADR fixes those semantics. It does not choose between full-copy snapshots
and append-only versioned rows; that choice belongs to ADR 0002.

## Decision

### 1. Revert is a new snapshot

`trove catalog revert S` creates a new snapshot. It never rewinds the current
pointer to `S`.

The new snapshot has:

- `parent_id = current_snapshot_id`;
- `restored_from = S`;
- a normal `building` to `committed` lifecycle;
- a compare-and-swap commit against the expected current snapshot.

The operation restores the **catalog view** represented by `S`. It never moves,
restores, deletes, or modifies user files. File-level recovery remains the job of
`archive`, `restore`, and `undo`.

With append-only versioned rows, re-adding an entry creates a new version. An
existing row with `removed_in` is not edited back to `NULL`. History remains
linear, so snapshot visibility intervals remain valid after revert.

### 2. Catalog history is linear and add-only

- Only one snapshot is current at a time.
- A new snapshot's parent is the current snapshot at the start of the operation.
- A failed build or commit leaves the previous snapshot current.
- `building`, `committed`, and `aborted` are distinct states.
- `committed` and the pointer switch happen in the same transaction.
- Aborted snapshots are garbage-collected later, outside the commit transaction.

This linearity is the invariant that makes revert compatible with versioned
rows. It also means a revert is represented as a new state, not as abandoned
history.

### 3. Scans and diffs are scoped to scanned roots

A scan may cover only a subset of the catalog's roots.

- A snapshot records the roots it scanned.
- Only entries under those roots are compared and versioned.
- Entries outside the scanned roots remain visible from the previous committed
  state.
- Diffs and removals are limited to the scanned roots.
- `trove index <path>` must not mark unrelated roots as removed.

Example: build roots A and B, then scan only A. Root B must remain visible and
unchanged in the new snapshot.

### 4. `trove index` is a pipeline of independent stages

`trove index` runs three stages:

1. catalog;
2. lexical;
3. semantic.

Each stage is independent, idempotent, and resumable. Each stage records
progress and coverage that `trove status` can display.

Rules:

- catalog must commit before lexical or semantic depends on it;
- lexical works without Ollama;
- semantic is optional and bounded by `--budget`;
- if Ollama is unavailable, semantic is skipped with a warning, coverage is
  displayed, and `trove index` exits 0 when catalog and lexical succeeded;
- semantic budget exhaustion leaves explicit partial coverage and exits 0 with a
  warning;
- catalog or lexical failure returns non-zero;
- `trove ask` works as soon as lexical is complete;
- semantic improves ranking and citations but is not required for basic search;
- diffs are limited to the roots scanned by the command.

### 5. "Unchanged" and "Equal" are different

#### Unchanged

An entry is unchanged when all of the following match:

- same normalized path key;
- same `size`;
- same `mtime_ns`;
- same `inode`, when available and usable.

If unchanged, the existing `content_id` may be reused. This is an identity and
performance optimization, not proof of content equality.

#### Equal

Two files are equal only when their full `content_hash` values match.

Only full `content_hash` equality may be used for:

- deletion;
- archiving;
- deduplication;
- sharing cached content or embeddings.

#### Quick signature

`quick_sig` is a cheap fingerprint, for example:

```text
size + mtime_ns + inode + optional head/tail hash
```

Contract:

- `quick_sig` may prove a difference;
- `quick_sig` never proves equality;
- same size, same mtime, and same inode are not proof of equal content;
- `content_hash` is computed on demand, not during a default catalog stat scan.

#### Move candidate

A file appearing at a different path is only a move candidate.

- path change alone does not prove a move;
- a move candidate requires content evidence, such as a matching full
  `content_hash`;
- a move candidate must never justify deletion by itself.

### 6. Racily clean entries are unverified

A file can change while preserving the same `size`, `mtime_ns`, and inode on
filesystems with coarse timestamp granularity.

Entries whose timestamps are too close to the scan or commit time are marked
`unverified` or `racily clean`.

- unverified entries are not considered equal;
- they are rehashed before any destructive or cache-sharing use;
- `--verify` forces a full hash regardless of the safety window;
- if the full hash differs, the entry is treated as changed even when
  `quick_sig` matched.

The exact timestamp safety window is filesystem-dependent and belongs in the
catalog implementation and its documentation.

### 7. Content hashing is on demand

Default catalog scans collect metadata only. Full content hashing happens when a
command needs equality or content identity:

- `catalog hash`;
- `catalog verify`;
- `dedupe`;
- `index`, when it needs a content-addressed key.

`dedupe` remains read-only by default. Updating catalog hashes from `dedupe` is
opt-in.

## Consequences

### Positive

- Catalog history is linear and auditable.
- Revert is safe and never touches user files.
- Partial scans do not erase unrelated roots.
- Renames can reuse content-addressed retrieval.
- Deletion and cache sharing require full content equality.
- Search can work without Ollama.
- The index can succeed partially without hiding what is missing.

### Negative

- Append-only history needs garbage collection.
- Versioned visibility queries require careful tests.
- Full-copy snapshots may use more disk.
- `quick_sig` cannot be treated as content equality.
- Racily clean detection is filesystem-dependent.
- Index staging temporarily needs extra disk space.

## Required tests

- revert, then build, then search;
- revert of a revert;
- concurrent revert and build, with one compare-and-swap failure;
- no abandoned history leaks into the restored view;
- partial scan of one root leaves other roots visible and unchanged;
- unchanged entry reuses `content_id`;
- same `quick_sig` with different content is detected by full hash;
- a different path is only a move candidate;
- racily clean entry is unverified;
- `--verify` forces a full hash;
- `trove index` without Ollama exits 0 with semantic skipped and coverage shown;
- semantic budget exhaustion reports partial coverage;
- `trove ask` works after lexical completion;
- index stages are idempotent and resumable;
- diffs are limited to scanned roots;
- catalog operations never modify user files.

## Out of scope

- Choosing the physical catalog schema; see ADR 0002.
- Choosing the search and vector storage layout; see a future ADR.
- File-level restore or undo semantics; existing archive semantics remain.
- Embedding model choice or prompt design.

## References

- ADR 0002: Catalog schema (proposed).
- `docs/safety.md` for the v1 safety model.
- Phase A benchmark protocol.
