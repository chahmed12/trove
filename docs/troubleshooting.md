# Troubleshooting

Start with `trove status` and `trove doctor`. They show the config path, detected
tools, model settings, index state and recent actions.

## Ollama is unavailable

Symptoms: `revise` or `ask` fail with a message mentioning `ollama serve` or an
unreachable host.

1. Start Ollama and keep it running.
2. Check the host in `config.toml` (`ai.host`, default
   `http://127.0.0.1:11434`).
3. Run `trove models` to see which recommended models are installed.
4. Pull a missing model with the printed `ollama pull ...` command.

`index` does not fail when Ollama is unavailable: it builds the lexical FTS5
index and reports partial semantic coverage. `ask` then falls back to lexical
retrieval, but still needs the chat model to write the final answer.
`organize` likewise falls back to local lexical similarity.

## The embedding model changed

The retrieval index embeds documents with a specific model. If `ai.embed_model`
changes, the stored vectors are no longer compatible. Rebuild:

```bash
trove index <path> --rebuild
```

You can temporarily query with the index's original model via
`trove ask "..." --embed-model <model>`. If no compatible semantic model is
available, `ask` uses the lexical index instead.

`--model` on `trove ask` selects the chat model, not the embedding model.

## Renamed or removed documents

`trove index` stores embeddings in a content-addressed cache keyed by embedding
model and chunk text. Renaming or moving a document inside the scanned roots
reuses its vectors, so the second run is fast and reports `reutilise`.
Documents deleted from a fully scanned root are removed from the index.
Removal is intentionally disabled when `--max-files` truncates the scan or when
`--no-recursive` is used, to avoid deleting entries that were merely not
visited. Run `trove index <root> --rebuild` to re-lexicalize the current view;
cached vectors for the same model are reused.

## `No documents` or an empty index

`index` only reads supported text formats (txt/md/rst/csv, PDF text and DOCX).
Scanned PDFs may have no extractable text; run OCR first:

```bash
trove ocr ~/Scans/course.pdf --write
trove index ~/Scans
```

Check `--max-files` and `--recursive` if documents are nested or numerous.

## OCR says Tesseract is missing

Install Tesseract and make sure it is on `PATH`. Then check languages:

```bash
trove models
```

The Arabic, French and English language data are usually separate packages. Add
the missing `ara`, `fra` or `eng` files to the Tesseract `tessdata` directory.
Use `trove ocr ... --langs ara+fra` to select languages explicitly.

## PDF OCR fails

Rendering PDF pages requires the optional OCR extra:

```bash
uv sync --extra ocr
```

If PyMuPDF is installed and a specific PDF still fails, the file may be
encrypted, damaged or image-only in an unsupported way. Try extracting an image
page and running `trove ocr` on it.

## Report opens blank or looks wrong

`trove report` writes one self-contained HTML file with inline CSS and no
JavaScript. If it looks wrong:

- confirm the file finished writing (the command prints its size);
- open the file directly from disk rather than through a restricted previewer;
- regenerate with an explicit path: `trove report ~/Docs --out report.html`;
- avoid opening it in an environment that blocks local HTML.

## Colors, accents or Arabic filenames look broken on Windows

Recent versions force UTF-8 for console output and streams. If you see mojibake,
check the terminal font and code page, then retry in Windows Terminal. Use
`--quiet` if the startup banner interferes with redirected output.

## `clean` or `dedupe` finds nothing

Paths default to `general.roots` in the config. Pass an explicit directory to be
sure. Dedupe ignores empty files, symlinks and hardlinks, and only reports groups
confirmed by a full content hash. `clean` only targets known regenerable
categories; add extras with `--include`.

## A restore refuses to overwrite

That is intentional. An existing file at the destination is protected. Inspect
the conflict, then use `--overwrite` only if you accept that the conflicting file
goes to the OS trash first.

## Audit log or index location

Both live in the trove data directory printed by `trove status`. They do not
contain copies of your documents. Removing them loses history or forces a new
index build but does not touch your files.

## Still stuck

Run the failing command without `--apply`, capture the exact output, and include
`trove doctor`, `trove status` and `trove --version` in a bug report. Do not
attach private documents; a redacted filename and error message are enough.
