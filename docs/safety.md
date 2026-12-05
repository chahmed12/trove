# Safety model

`trove` is designed so that a mistyped command does not quietly destroy work.
The deterministic layer does the acting; AI only proposes.

## Propose first

Commands that remove or move data are **dry-run by default**:

- `clean` proposes regenerable caches.
- `dedupe` proposes one keeper per byte-verified duplicate group.
- `archive` proposes moves into a reversible session.
- `organize` proposes topic folders and asks about each group.
- `restore` and `undo` propose replaying a manifest.

Nothing changes until `--apply` is supplied. For destructive or moving actions,
`--yes` is also required to skip the interactive confirmation. Automation can
pass both flags deliberately.

## No irreversible deletion

- `clean` and `dedupe` send candidates to the operating system trash, not to
  oblivion. Recovery depends on the OS trash implementation.
- `archive` moves files into the destination you choose and writes a JSON
  manifest mapping every archived path back to its original path.
- `restore` and `undo` replay a manifest in reverse. If an original destination
  is occupied, the restore is refused unless `--overwrite` is given; with
  `--overwrite`, the conflicting file is sent to the trash first.
- A successful restore removes the manifest and session folder so it cannot be
  replayed twice accidentally.

## Guards

- Dangerous paths (filesystem roots and equivalent high-risk locations) are
  skipped.
- Archive rejects source/destination/data-directory conflicts.
- Dedupe skips empty files, symlinks and hardlinks, and verifies candidate
  groups with a full content hash before proposing anything.
- `organize` never moves a group unless you accept it (or explicitly pass
  `--yes`).
- OCR never edits the source image or PDF; it only prints text or writes a
  separate `.txt` sidecar.

## Audit trail

Every mutating action is recorded in a local SQLite audit log with a timestamp,
action, category, path and size. Inspect it with:

```bash
trove history --limit 50
```

`trove report` includes recent actions in the HTML file. Running `trove report`
itself is audited.

## Local-only by design

- No telemetry, accounts or API keys.
- No cloud fallback.
- AI commands talk only to the configured Ollama host.
- The HTML report is a static file with inline CSS and no scripts; it does not
  load remote fonts or tracking pixels.

## Before your first `--apply`

1. Run the same command without `--apply` and read the plan.
2. Prefer an explicit path over a broad home directory.
3. Make sure `archive_dest` or `--dest` points to a disk with enough free space.
4. Keep a normal backup habit. `trove` reduces mistakes; it is not a substitute
   for backups, and trash/archive recovery is not guaranteed forever.
