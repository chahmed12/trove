# trove documentation

`trove` is a local-first file librarian: inventory, cleanup proposals,
byte-verified dedupe, reversible archive, multilingual OCR, local AI study decks,
and cited answers from your own documents. It never uploads files and never
removes anything without an explicit, reviewable action.

## Requirements

- Python 3.10 or newer.
- Optional but recommended: [Ollama](https://ollama.com/) for local embeddings
  and chat, and Tesseract for OCR.
- Optional OCR PDF rendering: `uv sync --extra ocr` (PyMuPDF).
- Optional fast vector ranking: `uv sync --extra search` (NumPy); exact search
  falls back to pure Python with identical ordering when NumPy is absent.

Nothing is mandatory for the safe, deterministic commands: `scan`, `classify`,
`clean`, `dedupe`, `archive` and `restore` work without AI or OCR.

## First run

```bash
trove doctor          # hardware, tools, recommended profile
trove setup           # write config.toml for this machine
trove models          # installed + recommended models and OCR languages
trove status          # dashboard: config, index, tools, recent actions
```

`doctor` and `setup` never modify user files. They only write the trove config
when `setup` is called without `--no-write`.

## Command map

| Area | Commands |
| --- | --- |
| Setup | `doctor`, `setup`, `models`, `status` |
| Inventory | `scan`, `report`, `classify` |
| Cleanup | `clean`, `dedupe`, `history` |
| Reversible moves | `archive`, `archives`, `restore`, `undo` |
| OCR | `ocr` |
| Local AI | `organize`, `revise`, `index`, `search`, `ask` |

See [commands.md](commands.md) for options and examples.

## The safe loop

1. **Inspect** with `scan`, `classify` or `report`.
2. **Preview** with `clean`, `dedupe`, `organize` or `archive` (all dry-run by
   default).
3. **Apply deliberately** with `--apply`; destructive or moving commands also ask
   for confirmation unless `--yes` is provided.
4. **Reverse** moves with `trove undo` or `trove restore <id|latest>`.
5. **Review** what happened with `trove history` and the HTML report.

Read [safety.md](safety.md) before your first `--apply`.

## Local AI

Everything AI-related talks only to the configured Ollama host
(`http://127.0.0.1:11434` by default). There are no API keys, no telemetry and no
cloud fallback.

- `organize` groups related text documents. If Ollama is unavailable it falls
  back to local lexical vectors.
- `revise` generates flashcards and quizzes from text documents.
- `index` embeds documents into a SQLite index in the trove data directory.
- `search` retrieves passages with hybrid lexical/semantic ranking, without chat.
- `ask` retrieves passages from that index and answers with numbered citations.

See [configuration.md](configuration.md) for models and [troubleshooting.md](troubleshooting.md)
for common Ollama and OCR issues.

## Where trove stores data

`trove status` prints both paths for your platform. In general:

- Config: the platform config directory for `trove` (for example
  `%LOCALAPPDATA%\trove\trove\config.toml` on Windows).
- Data: the platform data directory (audit log, archive manifests, embeddings
  cache, retrieval index).

Your documents are never copied into the data directory. `archive` stores moved
files in the destination you choose and writes a manifest; `restore` and `undo`
replay that manifest.

## Roadmap

All milestones through M7 are shipped in v1.0: setup, inventory, cleanup,
dedupe, reversible archive, OCR, organize, revise, local RAG, HTML report and this
documentation set.
