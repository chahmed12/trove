# Contributing to trove

Thanks for wanting to help. `trove` is a safety-sensitive tool (it touches
files), so contributions must preserve the guarantees:

- **Reversible / non-destructive by default.**
- **Human-in-the-loop:** the tool proposes, the user approves.
- **Cross-platform:** no OS-specific assumptions; probes degrade gracefully.

## Setup

```bash
uv sync --extra dev
uv run pre-commit install
```

## Before opening a PR

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest
```

All four must pass. Add tests for new behaviour, especially around the safety
layer (deletion, moves, `undo`) and cross-platform path handling (Unicode and
Arabic filenames included).

## Commit style

Conventional Commits, e.g. `feat(cli): add hash cache` or `fix(dedupe): verify bytes`.

## Reporting security issues

Please do not open a public issue for sensitive problems; see [SECURITY.md](SECURITY.md).
