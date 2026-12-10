# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/) and this
project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.1.1] - 2026-12-10

### Changed
- PyPI distribution renamed to `trove-local` because `trove` is owned by the
  OpenStack project. The CLI command and import package remain `trove`.

## [1.1.0] - 2026-12-10

### Added
- Versioned file catalog with linear snapshots, dry-run-safe revert, scoped diffs,
  quick signatures, on-demand full content hashes and `catalog gc` cleanup.
- `trove index` pipeline stages for catalog, lexical FTS5 and semantic embeddings,
  including `--budget`, partial coverage and lexical fallback for `trove ask`.
- Content-addressed embedding cache keyed by model and chunk text; renames, moves
  and rebuilds reuse vectors instead of recomputing them.
- Index rows now retain catalog `content_id`/`content_hash` links, and v2 indexes
  migrate in place while preserving existing embeddings.
- `trove search` retrieves passages without the chat model, with `hybrid`
  reciprocal-rank fusion plus `lexical` and `semantic` modes.
- Embeddings are stored as compact little-endian float32 BLOBs; v2/v3 indexes
  migrate in place without re-embedding.
- Optional NumPy acceleration for exact cosine ranking (`uv sync --extra search`);
  the pure-Python path remains the default and produces the same ordering.
- `bench/search_index.py` measures lexical, semantic and hybrid retrieval at
  10k/100k chunks, with a `--no-numpy` switch for the fallback comparison.

### Changed
- `trove index` removes documents that disappeared from fully scanned roots, while
  preserving entries outside the scanned roots or when the scan is truncated.
- `trove index` reports reused/computed chunks and removed documents in text and
  JSON output.
- `trove ask` now uses hybrid retrieval and refuses to answer when no passage is
  found.
- The embedding cache is bounded per model and evicts least recently used rows;
  `trove index` reports evictions in text and JSON output, and `--cache-max-rows`
  controls the limit. Cache hits now refresh `last_used`, so eviction follows real
  usage.
- `--cache-max-age-days` expires embedding-cache rows that have not been reused
  recently, and `--optimize` compacts the FTS5 index, refreshes SQLite statistics
  and checkpoints the WAL.
- The index now runs in SQLite WAL mode with `synchronous=NORMAL` for faster
  concurrent reads and cheaper commits. A non-WAL filesystem falls back safely.
- Re-running `trove index` after an interrupted semantic stage now reports
  `Reprise : ...` and completes only the missing embeddings.
- `trove status` reports index/vector format versions, embedding-cache rows,
  database size, SQLite journal mode and the last optimization time.

## [1.0.0] - 2026-12-05

### Added
- Project bootstrap: packaging (`uv`/hatchling), `trove` entry point, MIT license.
- Cross-platform environment detection (OS, CPU, RAM, GPU, disks, tools).
- Hardware-aware model profiles with safe universal fallback.
- CLI: `trove --version`, `trove doctor`, `trove setup`, `trove models`.
- TOML configuration load/save and hardware-derived config.
- Pytest suite with mocked hardware probes; GitHub Actions CI (Win/macOS/Linux).

### Milestone M1 — inventory & cleanup (dry-run first)
- `trove scan` — read-only inventory: sizes, categories, top extensions, big files,
  technical dirs (`node_modules`, caches), disk headroom; optional JSON report.
- `trove classify` — type-based buckets with sample filenames; optional JSON.
- `trove clean` — finds regenerable caches/build dirs, proposes a plan, and only
  moves to the OS trash on `--apply` (`--yes` for automation). Records an audit log.
- `trove history` — show past actions from the SQLite audit log.
- Safety layer: dry-run default, dangerous-path guard, injected trash for testing.

### Milestone M2 — byte-verified dedupe & reversible archive
- `trove dedupe` — groups files by size, then confirms every candidate with a full
  content hash (BLAKE3 when the `files` extra is installed, SHA-256 otherwise);
  skips empty files, symlinks and hardlinks; `--keep oldest|newest|shortest|first`.
  Dry-run by default, copies go to the OS trash only on `--apply`.
- `trove archive` — moves files/dirs into
  `trove-archive/<session-id>/NNNN_name` and writes a JSON manifest both in the
  user data dir and inside the session folder.
- `trove restore [ID|latest]` / `trove undo` — replay a manifest in reverse,
  optionally trashing conflicting destinations with `--overwrite`, then clean up
  the manifest and session folder.
- `trove archives` — list reversible sessions with size and destination.
- Safety: destination/source/data-dir conflicts and dangerous paths are skipped;
  every session is audited (`archive` / `restore` / `undo`).

### Milestone M3 — local OCR (Arabic / French / English)
- `trove ocr <image|pdf|dir>` — extract text locally with Tesseract; images go
  through the Tesseract CLI (no Pillow required), PDFs are rendered page by page
  via the optional PyMuPDF extra (`uv sync --extra ocr`).
- Prints text by default; `--write` drops a `name.ext.txt` sidecar, `--out DIR`
  writes elsewhere, `--overwrite` replaces an existing sidecar; sources are
  never modified.
- `--json` output includes chosen/missing languages, page counts, character
  counts and per-file errors.
- Language resolution uses `ocr.langs` from the config, warns about requested
  languages that are not installed and refuses when none is available, linking
  to the tessdata files.
- `trove models` now reports missing recommended OCR languages with that hint.
- Every written sidecar is recorded in the audit log (`ocr` action).

### Milestone M4 — organize (relationship graph + review screen)
- `trove organize <dir>` — reads text-like files (txt/md/rst/csv, PDF text via
  PyMuPDF, DOCX via the standard library), embeds them locally with Ollama
  (`ai.embed_model`), builds a similarity graph and proposes topic folders.
- Graceful offline fallback to TF lexical vectors when Ollama is unavailable, so
  the command still works with no network and no model installed.
- Human-in-the-loop review: dry-run first; `--apply` shows each group with its
  files, cohesion and a suggested keyword name, then asks accept / rename / skip;
  `--yes` accepts all. Nothing moves without that step.
- Reversible: applied moves are recorded in a manifest and can be undone with
  `trove restore <session-id> --apply` (or `trove restore latest`).
- Embedding cache keyed by model + path + size + mtime; options `--threshold`,
  `--max-files`, `--min-cluster`, `--model`, `--lexical` and `--json`.
- The audit log records each organize session.

### Milestone M5 — revise (flashcards & quizzes from local LLM)
- `trove revise <file|dir>` — reads the same text formats as `organize` and asks a
  local Ollama chat model (`ai.chat_model`, overridable with `--model`) for
  flashcards and multiple-choice questions grounded in each document.
- Safe parsing: JSON-only prompts, tolerant extraction of fenced JSON, validation
  and de-duplication of cards/questions, per-document warnings, and a clear error
  with `ollama serve` / `trove models` hints when the backend is unavailable.
- `--cards` (per document, default 5), `--quiz` (0 = off), `--lang auto|fr|ar|en`,
  `--recursive/--no-recursive`, `--max-files` (default 20).
- Prints Markdown to stdout or writes it with `--out`; `--json` writes a structured
  deck (model, sources, counts, warnings). Each run is recorded in the audit log.
- No cloud calls and no document data is sent anywhere except the configured local
  Ollama host.

### Milestone M6 — index & ask (local RAG with citations)
- `trove index <file|dir>` — reads txt/md/rst/csv, PDF and DOCX text, splits it
  into overlapping blocks, embeds them with local Ollama embeddings and stores a
  compact SQLite index in the trove data directory.
- Incremental and safe: unchanged documents are skipped, changed documents are
  re-embedded, a changed embedding model (or `--rebuild`) rebuilds the index, and
  failed embeddings leave the previous index untouched.
- `--model` (embedding model), `--recursive/--no-recursive`, `--max-files`,
  `--rebuild` and `--json` statistics; each run is recorded in the audit log.
- `trove ask "question"` — embeds the question locally, ranks indexed blocks by
  cosine similarity, and asks a local chat model to answer **only from those
  passages** with numbered `[1]` citations. Sources are printed with path, score
  and a short excerpt; `--json` writes the full answer and retrieved passages.
- `--top` (1–20 passages), `--model` (chat), `--embed-model` (must match the
  index) and `--lang auto|fr|ar|en`. Missing/empty indexes and model mismatches
  produce clear hints (`trove index ...`).
- No cloud calls: indexing and answering only talk to the configured local
  Ollama host.

### Milestone M7 — TUI polish, HTML report, docs, v1.0
- `trove status` — one-screen dashboard for config values, local RAG index,
  detected tools and the five most recent audit entries.
- `trove report` — writes a self-contained HTML report combining the scan,
  environment/tools, index state and recent activity; inline CSS, no scripts,
  escaped filenames, `--out`, `--open` and the usual `--big-mb`/`--prune`
  options. Each generated report is recorded in the audit log.
- Documentation set under `docs/`: guide, full command reference, configuration
  and profiles, safety model and troubleshooting, linked from the README.
- Version bumped to **1.0.0**.

### Added — terminal experience
- Gradient "TROVE" startup banner on a bare `trove`, shown only on a real
  terminal (never when output is redirected/CI); disable with `--quiet`/`-q` or
  `TROVE_NO_BANNER`.
- UTF-8 safe output on Windows: streams and console code page switched to UTF-8
  so Arabic/French filenames render without crashing; regression-tested.

### Docs
- README: centered `trove` vault logo (gold→orange SVG) plus CI, Python,
  license and code-style badges.

### Fixed
- Python 3.10 support: `tomllib` (3.11+) now has a `tomli` fallback so the
  CI matrix for 3.10 no longer fails on import.

[Unreleased]: https://github.com/chahmed12/trove/compare/v1.1.1...HEAD
[1.1.1]: https://github.com/chahmed12/trove/releases/tag/v1.1.1
[1.1.0]: https://github.com/chahmed12/trove/releases/tag/v1.1.0
[1.0.0]: https://github.com/chahmed12/trove/releases/tag/v1.0.0
