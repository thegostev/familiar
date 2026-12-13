# Familiar - code repo

Self-hosted Linear agent. `server.py` (the agent) plus `stack.py` (language detection and
dependency setup shared with the Scripts). Python standard library only (3.11+ for tomllib).
Docs, ADRs and decisions are one folder up, in the Heim repo: `../docs/adr/`. Write new ADRs there, not here.

## Rules for agents working on this repo

- Keep `server.py` stdlib only. No pip dependencies without an ADR.
- Every gate change needs a test in `tests/` (red first). Run `python3 -m pytest tests/ -q`.
- Gates live in the shared Registry (`Heim/agents/repos.toml`) or in code, never in a file inside a target repo.
- Never log issue bodies, tokens or secrets. Log tool names and outcomes.
- Secrets are only in `~/.secrets/familiar.env`. Never create `.env` in this folder.
- Scripts that change files support `--dry-run` (see `bin/migrate.sh`).
- Familiar must never be listed in the shared Registry.
- Guides live in the shared `../guides/` next to the Registry (ADR 0006), read by both
  Familiar and Nightly. They stay ≤40 lines. Language rules go in a Stack guide; the
  cross-language dev rules are `Heim/guardrails/dev.md`. Stack detection and setup live in
  `stack.py` and the Scripts `bin/detect-stack` and `bin/setup-worktree`.
- `load_guide` accepts only the names in `GUIDES` (`tdd`, `debug`, `heim`, `split`); Stack
  guides are injected by `prepare_stack` and never loaded by name (ADR 0010).
- The system prompt holds at most six Guardrails and the three `ask_user` cases. Every tool
  description is one line, at most 100 characters; `tests/test_prompt.py` enforces both.
- Compaction triggers only on Ollama's `prompt_eval_count`, and its summary is written by
  the model in the five fixed sections (ADR 0011). Tests live in `tests/test_compaction.py`.
- Scripts in `bin/` are stdlib-only, print one short JSON line on stdout, take `--dry-run`
  when they change files, and are run by `start_work` through the server's Python.
- Sub-tickets are created only through `create_sub_ticket`; the server owns the parent,
  labels, project and delegate, and enforces depth 1 and five per parent (ADR 0012).
  Tests live in `tests/test_subtickets.py`.
- Errands (a non-dev `agent:<kind>` label) load the shared `Heim/agents/kindslib.py` and
  `kinds.yaml`, never start a Work copy or a PR, list and call the tools on the shared
  MCP server in `Heim/agents/tools/`, and end with one Result comment posted through
  that server plus `agent:done` or questions plus `needs-info`. Tests live in
  `tests/test_errands.py`.

## Known gaps

- Self-delegated sessions (`creatorId: null`, `appUserId` = Familiar) are allowed only when
  the issue's parent is in `STATE_DIR/approved-parents.json`. Linear's webhook sends flat
  ids, not an `appUser` object (LAG-1244). Nothing revokes an old approval automatically.
- `run_command` blocklist is soft. Stronger isolation = separate macOS user (planned).
- History in a session file; old worktrees are not cleaned up yet. They now hold
  `.venv`/`node_modules`, so `git worktree remove --force` is needed (ADR 0009).
- A `[WIP]` PR needs at least one changed file; a run that only explored ends with Linear progress notes (ADR 0008).
- A refused WIP PR: over the size limit pushes the branch without a PR; a protected-path
  change is never pushed and stays in the work copy (ADR 0013).
- Target repos may have their own git hooks. WIP commits use `chore(wip): <reason>` + `Refs <id>`;
  a refused commit is reported and never followed by a push.
- A rerun on the same issue gets a new branch `familiar/<id>-<slug>-2`, `-3`, ... (ADR 0013).
- Stack setup is per worktree and serial inside `start_work`; a large `npm ci` can take
  minutes before the first model call (ADR 0009).
