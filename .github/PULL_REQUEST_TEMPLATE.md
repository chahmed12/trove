## Summary

## Safety check
- [ ] No irreversible deletion (trash + manifest + `undo` preserved)
- [ ] Human-in-the-loop retained for destructive/structural actions
- [ ] Cross-platform (no OS-specific assumptions without fallback)
- [ ] Uses the same embedding model for index and query

## Tests
- [ ] `uv run ruff check .`
- [ ] `uv run ruff format --check .`
- [ ] `uv run mypy src`
- [ ] `uv run pytest`

## Related issues
