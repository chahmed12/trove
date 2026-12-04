# Security Policy

`trove` moves and proposes deletion of user files, so safety is a core feature.

## Design guarantees

- Deletions are sent to the OS trash, never removed permanently.
- Structural changes are journaled (manifest + audit log) and reversible via `trove undo`.
- Duplicate deletion requires byte-verified hashes.
- AI never performs destructive actions; it only proposes, and a human approves.
- No telemetry, no network calls except explicit model pulls or local Ollama.

## Reporting a vulnerability

If you find a way to cause **data loss**, **path escape**, **symlink traversal**
or an **unsafe default**, please report it privately via a GitHub security
advisory (Security → Advisories → Report a vulnerability) rather than a public
issue. Include reproduction steps and the affected version.

We aim to acknowledge reports within 72 hours.
