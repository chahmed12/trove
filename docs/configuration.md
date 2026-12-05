# Configuration

`trove` reads one TOML file. `trove setup` writes a starting point adapted to
your hardware; `trove status` shows the exact path in use.

Typical locations:

| Platform | Config |
| --- | --- |
| Windows | `%LOCALAPPDATA%\trove\trove\config.toml` |
| macOS | `~/Library/Application Support/trove/config.toml` |
| Linux | `~/.config/trove/config.toml` |

Trove data (audit log, archive manifests, embeddings cache, retrieval index)
lives in the platform data directory, shown by `trove status`.

## Default shape

```toml
[general]
roots = ["~/Downloads", "~/Documents", "~/Desktop"]
archive_dest = "D:/Archive"

[hardware]
profile = "cpu-ok"
ram_gb = 0.0
gpu = "unknown"

[ai]
host = "http://127.0.0.1:11434"
embed_model = "qwen3-embedding:0.6b"
chat_model = "qwen3:4b"
classify_model = "qwen3:4b"
num_ctx = 8192
enabled = true

[ocr]
langs = ["ara", "fra", "eng"]
```

Missing keys fall back to these defaults, so you only need to override what you
want to change. `archive_dest` should point to a disk with free space; it is used
by `archive` when `--dest` is not supplied.

## Roots

`general.roots` is the default set of directories for commands that accept
optional paths (`scan`, `report`, `classify`, `clean`, `dedupe`, `index`). Passing
paths on the command line overrides the config for that run. `~` is expanded.

## Profiles

Profiles only choose recommended local models; they never prevent deterministic
commands from running.

| Profile | Typical machine | Embeddings | Chat |
| --- | --- | --- | --- |
| `minimal` | no Ollama / under 8 GB RAM | lexical fallback | disabled |
| `cpu-low` | 8–12 GB CPU | `qwen3-embedding:0.6b` | `qwen3:4b` |
| `cpu-ok` | 16 GB+ CPU | `qwen3-embedding:0.6b` | `qwen3:4b` |
| `gpu-6gb` | ~6 GB VRAM | `qwen3-embedding:0.6b` | `qwen3:8b` |
| `gpu-12gb+` | 12 GB+ VRAM | `qwen3-embedding:4b` | `qwen3:14b` |
| `apple-metal` | Apple Silicon | `qwen3-embedding:0.6b` | `qwen3:8b` |

`trove doctor` explains the recommendation; `trove models` prints the matching
`ollama pull` commands and checks which models are already installed.

## Local AI settings

- `ai.host` — Ollama base URL. Keep it local unless you deliberately run a
  trusted Ollama server elsewhere.
- `ai.embed_model` — used by `organize` and `index`, and by `ask` for retrieval
  unless `--embed-model` overrides it.
- `ai.chat_model` — used by `revise` and `ask` unless `--model` overrides it.
- `ai.classify_model` — stored for classification-oriented workflows; the
  deterministic `classify` command does not need AI.
- `ai.num_ctx` — context window requested from the chat model.
- `ai.enabled` — disable AI-oriented behavior in environments where it is not
  wanted.

The retrieval index records the embedding model that built it. If you change
`ai.embed_model`, run `trove index --rebuild`; otherwise `trove ask` reports a
model mismatch instead of mixing incompatible vectors.

## OCR

`ocr.langs` is the default language list for `trove ocr`. Arabic, French and
English are the primary targets (`ara`, `fra`, `eng`). Tesseract only uses
languages installed on your machine; `trove models` lists what is available and
what is missing.

PDF rendering is optional and needs PyMuPDF:

```bash
uv sync --extra ocr
```

## Offline behavior

- `doctor`, `setup`, `models`, `scan`, `report`, `classify`, `clean`, `dedupe`,
  `archive`, `restore`, `undo`, `ocr` and `history` do not need a network.
- `organize` tries local embeddings first and falls back to lexical similarity.
- `revise`, `index` and `ask` need a reachable local Ollama server and the
  selected models. They never call a cloud API.
