# Familiar - code repo

Self-hosted Linear agent. One file, `server.py`, Python standard library only (3.11+ for tomllib).
Docs, ADRs and decisions are one folder up, in the Heim repo: `../docs/adr/`. Write new ADRs there, not here.

## Rules for agents working on this repo

- Keep `server.py` stdlib only. No pip dependencies without an ADR.
- Every gate change needs a test in `tests/` (red first). Run `python3 -m pytest tests/ -q`.
- Gates live in `repos.toml` or in code, never in a file inside a target repo.
- Never log issue bodies, tokens or secrets. Log tool names and outcomes.
- Secrets are only in `~/.secrets/familiar.env`. Never create `.env` in this folder.
- Scripts that change files support `--dry-run` (see `bin/migrate.sh`).
- Familiar must never be listed in its own `repos.toml`.

## Known gaps

- Actor gate reads `agentSession.creator.id`; confirm the field on a real webhook payload.
- `run_command` blocklist is soft. Stronger isolation = separate macOS user (planned).
- History in a session file; old worktrees are not cleaned up yet.
