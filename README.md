<p align="center">
  <img src="assets/trove.svg" width="112" alt="trove logo">
</p>

<h1 align="center">trove</h1>

<p align="center">
  <a href="https://github.com/chahmed12/trove/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/chahmed12/trove/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Code style: ruff" src="https://img.shields.io/badge/style-ruff-000000">
</p>

**Your files' local vault: triage, dedupe, reversible archive, multilingual OCR and AI study — 100% on your machine, no cloud.**

`trove` is a local-first file librarian for people whose disk is full of course
PDFs, lab folders, screenshots and duplicate installers — especially if those
documents are in **Arabic and French**. It reduces clutter safely, understands
which files belong together, reads scanned PDFs (OCR), and helps you study them
with a local LLM. Nothing leaves your computer, and nothing is ever deleted
irreversibly without your approval.

> **Safety first:** every action is a *proposal* you review. Deletions go to the
> trash, moves are journaled to a manifest + audit log, and `trove undo` reverses
> them. AI *suggests*; deterministic code *acts*.

## Why trove

Most tools do one thing: `fclones`/`czkawka` find duplicates, `BleachBit` clears
caches, OCR tools read one PDF at a time. `trove` combines the whole workflow for
a **messy, multilingual drive** — and adds a local-AI study assistant.

| Tool | Duplicates | Reversible archive | Multilingual OCR | Local AI study / RAG |
| --- | :---: | :---: | :---: | :---: |
| czkawka / Krokiet | ✅ | ❌ | ❌ | ❌ |
| fclones / fdupes / rmlint | ✅ | partial | ❌ | ❌ |
| BleachBit | ❌ | ❌ | ❌ | ❌ |
| **trove** | ✅ verified | ✅ undoable | ✅ ara/fra/eng | ✅ Ollama |

We do **not** claim to be faster than Rust dedupe tools. We claim to be the only
one that unifies *triage + reversible organization + Arabic/French OCR + local AI*
with human-in-the-loop safety.

## Install

```bash
# zero-install run (once published; PyPI distribution is trove-local)
uvx --from trove-local trove --help

# or from source
git clone https://github.com/chahmed12/trove
cd trove
uv sync --extra dev
```

## Quick start

```bash
trove doctor            # detect CPU/GPU/RAM/tools, recommend a profile
trove setup             # write an adapted config.toml
trove models            # see recommended local models + OCR languages
trove status            # one-screen dashboard: config, index, tools, history

trove scan ~/Downloads               # read-only inventory
trove report ~/Downloads             # standalone HTML report (no scripts)
trove clean ~/Downloads              # propose regenerable caches (dry-run)
trove dedupe ~/Downloads             # byte-verified duplicates (dry-run)
trove archive ~/Downloads/old.zip --dest D:/Archive --apply
trove undo                           # reverse the last archive session

trove ocr ~/Scans --langs ara+fra    # extract text locally (Tesseract)
trove ocr ~/Scans/course.pdf --write # drop a course.pdf.txt sidecar

trove organize ~/Documents           # propose topic folders (dry-run, review)
trove revise ~/Documents --quiz 3    # flashcards + quiz via local Ollama

trove index ~/Documents              # build/update the local retrieval index
trove search "mitose" --mode hybrid   # retrieve passages without the chat model
trove ask "Que dit mon cours ?"      # cited answer from indexed documents
```

## Documentation

- [Guide and command map](docs/index.md)
- [All commands and options](docs/commands.md)
- [Configuration and profiles](docs/configuration.md)
- [Safety model](docs/safety.md)
- [Troubleshooting](docs/troubleshooting.md)

## Hardware-aware, not machine-specific

`trove` ships **no hard-coded model for a single machine**. It detects your
resources and picks a profile, with a safe universal fallback:

| Profile | Detected | Embeddings | Chat / generation | Context |
| --- | --- | --- | --- | --- |
| `minimal` | no Ollama / RAM < 8 GB | heuristics | disabled | — |
| `cpu-low` | 8–12 GB CPU | `qwen3-embedding:0.6b` | `qwen3:4b` | 4k |
| `cpu-ok` | ≥ 16 GB CPU | `qwen3-embedding:0.6b` | `qwen3:4b` (8b optional) | 8k |
| `gpu-6gb` | GPU ~6 GB | `qwen3-embedding:0.6b` | `qwen3:8b` | 8k |
| `gpu-12gb+` | GPU ≥ 12 GB | `qwen3-embedding:4b` | `qwen3:14b` | 16k |
| `apple-metal` | Apple Silicon | `qwen3-embedding:0.6b` | `qwen3:8b` | 8k |

Unknown hardware always falls back to `cpu-low`/`minimal` — never a crash. GPU
probes use `nvidia-smi`, `rocm-smi` and macOS `system_profiler`; detection is
tested with mocked probes across Windows, macOS and Linux.

## Roadmap

| Milestone | Ships |
| --- | --- |
| **M0** | packaging + hardware detection + `doctor` / `setup` / `models` + CI |
| **M1** | `scan` · `classify` · `clean` |
| **M2** | `dedupe` (byte-verified) · `archive` / `restore` / `undo` |
| **M3** | `ocr` Arabic/French/English + `models` |
| M4 | `organize` — relationship graph + embeddings, with a review screen |
| M5 | `revise` — flashcards & quizzes via local LLM |
| **M6** | `index` · `ask` — local RAG with citations |
| **M7** | `status` · `report` (HTML) · docs · v1.0 |
| **M8** | versioned `catalog` · content-addressed index reuse |
| **M9** | `search` — hybrid lexical/semantic retrieval without chat |
| **M10** | float32 vectors · bounded LRU cache · index maintenance · scale benchmarks |

## Philosophy

- **Local-only.** No telemetry, no cloud, no API keys.
- **Human-in-the-loop.** AI proposes; you accept, edit or reject.
- **Reversible by default.** Trash, manifest, audit log, `undo`.
- **Graceful degradation.** Every external tool is optional with a clear message.

## License

MIT — see [LICENSE](LICENSE).
