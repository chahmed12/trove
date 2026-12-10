# Commands

Every command accepts `--help`. Global options: `--version`, `--quiet`/`-q`
(suppresses the startup banner). Paths may be files or folders where the command
supports them; relative paths are resolved from the current directory.

## Setup and status

### `trove doctor`

Detects OS, CPU, RAM, GPU, disks and tools, then recommends a hardware profile.
Read-only.

### `trove setup`

Detects hardware and writes `config.toml`.

| Option | Meaning |
| --- | --- |
| `--force` | Overwrite an existing config. |
| `--write/--no-write` | Persist or only preview the config. |

### `trove models`

Lists installed Ollama models, recommended models for the current profile, OCR
languages, and missing recommended Tesseract languages.

### `trove status`

One-screen dashboard: config path and values, local retrieval index, detected
tools, and the five most recent audit entries. For the index it also reports the
stored index/vector format versions, embedding-cache rows, database size, SQLite
journal mode, and when `--optimize` last ran. Read-only apart from opening the
audit database if it does not exist yet.

## Inventory

### `trove scan [paths...]`

Read-only inventory: total files/dirs/size, free disk space, categories, top
extensions, big files and technical directories.

| Option | Meaning |
| --- | --- |
| `--big-mb FLOAT` | Big-file threshold in MB (default `100`). |
| `--json PATH` | Write the scan result as JSON. |
| `--prune/--no-prune` | Skip or include technical dirs (default `--prune`). |

### `trove report [paths...]`

Writes a standalone HTML report combining the scan, environment/tools, local
index state and recent audit activity. Inline CSS, no JavaScript, no external
assets.

| Option | Meaning |
| --- | --- |
| `--out PATH` | Output file (default `trove-report.html`). |
| `--big-mb FLOAT` | Big-file threshold in MB (default `100`). |
| `--prune/--no-prune` | Skip or include technical dirs. |
| `--open` | Open the finished report in the default browser. |

The report is written in UTF-8; filenames are HTML-escaped.

### `trove classify [path]`

Groups a directory's files into type-based categories and shows sample names.
No files are moved or deleted.

| Option | Meaning |
| --- | --- |
| `--samples INT` | Samples per category (default `5`). |
| `--json PATH` | Write the classification as JSON. |

## Cleanup

### `trove clean [paths...]`

Finds regenerable caches and build directories and proposes a cleanup plan. It
moves candidates to the OS trash only with `--apply`.

| Option | Meaning |
| --- | --- |
| `--include LIST` | Extra categories, for example `node_modules,build`. |
| `--apply` | Execute the plan (otherwise dry-run). |
| `--yes` | Skip the confirmation prompt. |
| `--json PATH` | Write the plan as JSON. |

### `trove dedupe [paths...]`

Groups files by size, confirms candidates with a full content hash (BLAKE3 when
available, SHA-256 otherwise), and proposes one keeper per group. Skips empty
files, symlinks and hardlinks. Dry-run by default.

| Option | Meaning |
| --- | --- |
| `--keep STR` | `oldest`, `newest`, `shortest` or `first` (default `oldest`). |
| `--min-bytes INT` | Ignore files smaller than this (default `1`). |
| `--prune/--no-prune` | Skip or include technical dirs. |
| `--apply` | Move duplicates to the OS trash. |
| `--yes` | Skip confirmation. |
| `--json PATH` | Write the plan as JSON. |

### `trove history`

Shows the audit log of past actions.

| Option | Meaning |
| --- | --- |
| `--limit INT` | Number of entries (default `20`). |

## Reversible archive

### `trove archive PATHS...`

Moves files or directories into a reversible archive session and writes a JSON
manifest both in the data directory and inside the session folder.

| Option | Meaning |
| --- | --- |
| `--dest PATH` | Archive destination (default from config). |
| `--apply` | Execute the move. |
| `--yes` | Skip confirmation. |
| `--json PATH` | Write the plan as JSON. |

### `trove archives`

Lists reversible archive sessions.

| Option | Meaning |
| --- | --- |
| `--limit INT` | Number of sessions (default `20`). |

### `trove restore [session]`

Restores a session to its original paths. `session` is an ID or `latest`
(default). Dry-run by default.

| Option | Meaning |
| --- | --- |
| `--overwrite` | Trash conflicting files at the destination first. |
| `--apply` | Execute the restore. |
| `--yes` | Skip confirmation. |

### `trove undo`

Shortcut for restoring the most recent archive session. Accepts the same
`--overwrite`, `--apply` and `--yes` options.

## OCR

### `trove ocr PATHS...`

Extracts text locally with Tesseract from images and PDFs. Prints text by
default; sources are never modified.

| Option | Meaning |
| --- | --- |
| `--langs STR` | Tesseract languages, for example `ara+fra+eng` (default from config). |
| `--recursive/--no-recursive` | Walk subfolders (default recursive). |
| `--write` | Write a `name.ext.txt` sidecar next to each source. |
| `--out PATH` | Write sidecars into this directory instead. |
| `--overwrite` | Replace an existing sidecar. |
| `--json PATH` | Write results and errors as JSON. |

PDFs require the OCR extra: `uv sync --extra ocr`.

## Local AI

All AI commands use the configured local Ollama host. Without Ollama, `organize`
can fall back to lexical similarity; the other commands report a clear error.

### `trove organize PATH`

Embeds text documents, builds a similarity graph and proposes topic folders.
Dry-run by default; `--apply` shows each group and asks accept / rename / skip.

| Option | Meaning |
| --- | --- |
| `--recursive/--no-recursive` | Walk subfolders (default recursive). |
| `--threshold FLOAT` | Minimum similarity, 0–1 (default `0.78`). |
| `--model STR` | Embedding model (default from config). |
| `--lexical` | Force lexical similarity instead of embeddings. |
| `--max-files INT` | Maximum documents (default `300`). |
| `--min-cluster INT` | Minimum group size (default `2`). |
| `--apply` | Move accepted groups. |
| `--yes` | Accept all groups without prompting. |
| `--json PATH` | Write the plan as JSON. |

Applied moves are reversible with `trove restore latest --apply`.

### `trove revise PATHS...`

Generates flashcards and multiple-choice questions from local documents using a
local chat model. Prints Markdown by default.

| Option | Meaning |
| --- | --- |
| `--cards INT` | Cards per document (default `5`). |
| `--quiz INT` | Quiz questions per document; `0` disables (default `0`). |
| `--lang STR` | `auto`, `fr`, `ar` or `en` (default `auto`). |
| `--model STR` | Chat model (default from config). |
| `--recursive/--no-recursive` | Walk subfolders. |
| `--max-files INT` | Maximum documents (default `20`). |
| `--out PATH` | Write the Markdown deck to a file. |
| `--json PATH` | Write the structured deck as JSON. |

### `trove catalog`

Manages the versioned file catalog. Snapshots are linear; `revert` creates a new
snapshot and never modifies user files. Active entries link to content rows, and
full hashes are computed on demand (`hash`/`verify`) or during `build --verify`.

| Command | Meaning |
| --- | --- |
| `catalog build [paths...]` | Create a snapshot; `--verify` hashes files, `--prune/--no-prune`. |
| `catalog list` / `show [ID]` / `current` | Inspect snapshots and active entries. |
| `catalog diff LEFT [RIGHT]` | Compare two snapshots. |
| `catalog revert ID` | Restore a past view as a new snapshot. |
| `catalog hash [paths...]` / `verify` | Compute full content hashes and mark entries verified. |
| `catalog gc` | Remove abandoned snapshots and unreferenced content rows. |

### `trove index [paths...]`

Builds or updates the local SQLite retrieval index in independent stages:
catalog snapshot, lexical FTS5 index and semantic embeddings. Unchanged
documents are skipped; changed documents are re-lexicalized and re-embedded.
Embeddings are cached by model and chunk content, so renames/moves under the
scanned roots and later `--rebuild` runs reuse vectors instead of recomputing
them. Vectors are stored as compact little-endian float32 BLOBs; v2/v3 indexes
migrate in place without re-embedding. Documents that disappeared from a fully
scanned root are removed from the index; pruning is disabled when `--max-files`
truncates the scan or `--no-recursive` is used. A changed embedding model still
rebuilds embeddings. If Ollama is unavailable or `--no-semantic` is used, the
lexical index is still built and `ask` falls back to it.

| Option | Meaning |
| --- | --- |
| `--model STR` | Embedding model (default from config). |
| `--recursive/--no-recursive` | Walk subfolders. |
| `--max-files INT` | Maximum documents (default `500`). |
| `--rebuild` | Rebuild the whole index; cached embeddings are still reused. |
| `--semantic/--no-semantic` | Compute local embeddings (default: on). |
| `--budget SECONDS` | Stop the semantic stage after this many seconds (`0` = no limit). |
| `--cache-max-rows INT` | Keep at most this many embedding-cache rows per model (`0` = unlimited, default `50000`); least recently used rows are evicted. |
| `--cache-max-age-days INT` | Purge cache rows not used for this many days (`0` = disabled). |
| `--optimize` | Compact the FTS5 index, run `ANALYZE`/`PRAGMA optimize` and checkpoint the WAL. |
| `--json PATH` | Write statistics, coverage, removals, embedding reuse, cache evictions and stages as JSON. |

The index uses SQLite WAL mode with `synchronous=NORMAL`. Cache hits refresh
`last_used`, so eviction is a true least-recently-used policy. Run
`trove index <root> --optimize` after large rebuilds or many deletions to
compact the FTS index and refresh query-planner statistics; it is safe to run
repeatedly and never touches your documents.

### `trove search QUERY`

Retrieves indexed passages without calling the chat model. `hybrid` (default)
combines FTS5 lexical and semantic results with reciprocal-rank fusion; if one
retriever is unavailable it reports the actual mode and continues with the other.
`--mode lexical` never calls Ollama; `--mode semantic` requires compatible
embeddings. An empty result is not an error.

| Option | Meaning |
| --- | --- |
| `--top INT` | Passages to retrieve, 1–20 (default `5`). |
| `--mode STR` | `hybrid`, `lexical` or `semantic` (default `hybrid`). |
| `--embed-model STR` | Retrieval model; must match the index. |
| `--json PATH` | Write query, mode, warning, count and results as JSON. |

### `trove ask QUESTION`

Retrieves the closest index blocks with hybrid search and asks a local chat model
to answer only from those passages with numbered `[1]` citations. If the semantic
index or embedding model is unavailable, retrieval falls back to the FTS5 lexical
index built by `trove index`. If neither retriever returns a passage, `ask` exits
with an error instead of inventing an answer.

| Option | Meaning |
| --- | --- |
| `--top INT` | Passages to retrieve, 1–20 (default `5`). |
| `--model STR` | Chat model (default from config). |
| `--embed-model STR` | Retrieval model; must match the index. |
| `--lang STR` | `auto`, `fr`, `ar` or `en` (default `auto`). |
| `--json PATH` | Write the answer, sources and index metadata as JSON. |

Run `trove index` again after adding or changing documents. If a previous run
stopped mid-way through the semantic stage, the next run reports
`Reprise : N document(s), M bloc(s)` and completes only the missing embeddings,
reusing everything already computed.
