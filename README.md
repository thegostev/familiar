# Familiar - Linear agent on Ollama

> [!IMPORTANT] Do I have to start it?
> Once only. Familiar is a launchd service on the Mac mini (`com.thegostev.familiar`). After the first setup it runs on its own and waits for Linear webhooks - you just delegate a Ticket to Familiar.
> - **First time:** `cd ~/"Documents/Obsidian/Heim/agents/familiar - linear/familiar" && bin/migrate.sh` (installs + starts the job). Full steps: `docs/runbook.md` > First start.
> - **Is it up?** `curl -s localhost:3000` and `tailscale funnel status`
> - **(Re)start:** `launchctl kickstart -k gui/$(id -u)/com.thegostev.familiar`
> - **Stop:** `launchctl bootout gui/$(id -u)/com.thegostev.familiar`


Familiar takes issues delegated to its own Linear account.
The shared `Heim/agents/kinds.yaml` selects job-opening, summarize, research and
freestyle Blocks. A description can override them under `## Agent brief`.
The model has read-only web tools. The runtime claims the issue and posts one
result through Heim MCP. It returns the issue to Todo with `agent:done` or
`needs-info`. Remove the marker to allow another pass. For web access set
`OLLAMA_API_KEY` in the service environment. See
[the Kind guide](../../linear/kinds-yaml-guide.md).


Delegate a Linear issue to **Familiar**. For code, add `agent:dev` and select a registered repo. Familiar opens a **draft** PR.
You review and merge. It never pushes to `main` and never asks you to continue. It asks only
when the Ticket contradicts the code, access or a secret is missing, or a change would alter
public behavior the Ticket did not ask for; every other decision appears under Assumptions
in the PR.

<img width="2048" height="2048" alt="Gemini_Generated_Image_kyi764kyi764kyi7" src="https://github.com/user-attachments/assets/d636f67f-708a-48f1-9fae-cb7503256beb" />

```
Linear --webhook--> Tailscale Funnel --> bin/run.sh (launchd) --> server.py :3000
  start gates: signature, 60 s, actor = Alex (or Familiar under an Alex-delegated parent),
               label agent:dev, repo route
  router:      label repo:<name>  ->  Linear project  ->  shared Registry
  stack:       worktree + dependencies (venv / node_modules / go mod) + Stack guide
  tool loop:   Ollama + 15 tools in a git worktree under ~/familiar-work
  compaction:  min(COMPACT_AT, 70% of num_ctx), fixed-shape summary, max 3 per run
  PR gate:     checks pass, diff size, protected paths, four body sections
               -> gh pr create --draft  ("Fixes LAG-n")
  split:       too big or the size gate refuses -> <=5 Sub-tickets, delegated to Familiar
  fallback:    Budget out or model stops early -> [WIP] draft PR with progress notes
```

Docs and decisions live one folder up: `../README.md`, `../docs/adr/`.

## Where things are

| What | Where |
|---|---|
| Code (this repo) | `Heim/agents/familiar - linear/familiar/` |
| Secrets + settings | `~/.secrets/familiar.env` (0600) - never in the vault |
| Repo registry + gates | `Heim/agents/repos.toml` (shared with Nightly; the model cannot edit it) |
| Coding rules for the model | `Heim/agents/guides/`: `rules.md` (cross-language) + one Guide per language (shared with Nightly) |
| Stack Scripts | `bin/detect-stack`, `bin/setup-worktree` (stdlib, JSON, `--dry-run`) |
| Sessions | `~/Library/Application Support/familiar/sessions/` |
| Logs | `~/Library/Logs/familiar/` |
| Work copies | `~/familiar-work/` (each holds `.venv` or `node_modules`; remove with `git worktree remove --force`) |

## ▶️ Run

```bash
bin/migrate.sh --dry-run     # first time: see what will change
bin/migrate.sh               # copy secrets, install + start the launchd job
launchctl kickstart -k gui/$(id -u)/com.thegostev.familiar   # restart after a code change
tail -f ~/Library/Logs/familiar/out.log
```

launchd runs the Python binary directly (macOS privacy blocks a launchd shell from reading `~/Documents`). That one binary needs **Full Disk Access**; `migrate.sh` prints its path. `server.py` exits on any Mac except `FAMILIAR_HOST`, because this folder syncs to other Macs. `bin/run.sh` is for manual runs in Terminal.

## 🛠️ Tools the model has

| Tool | What it does |
|---|---|
| `start_work` | Worktree on a new branch + dependency setup. The server calls it when the router finds the repo |
| `list_files`, `search`, `read_file` | Look around the work copy |
| `replace_in_file`, `write_file` | Edit; refuses protected paths; runs `format`; resets "checks passed" |
| `run_checks` | Runs the repo's checks from the shared Registry with the work copy's tools on PATH |
| `show_diff` | Full diff for self-review |
| `run_command` | Shell in the work copy, with a blocklist |
| `open_pull_request` | PR gate, then commit, push, draft PR |
| `load_guide` | Method Guide from `guides/` (`tdd`, `debug`, `heim`, `split`); Stack guides are injected, not loaded |
| `record_assumption` | Records an unasked decision for the PR; never stops the loop |
| `create_sub_ticket` | Adds one Sub-ticket; the server sets parent, `agent:dev`, repo label, project and delegate |
| `ask_user` | Posts one blocking question and stops; the reply resumes the same work copy |
| `finish` | Summary in Linear; if no PR is open, the server opens a `[WIP]` draft PR |

## Stack setup (M2)

A fresh worktree has no `.venv` and no `node_modules`. Before the model's first turn,
`start_work` runs two Scripts; both are stdlib-only, need Python 3.11+, and print one line
of short JSON:

```bash
bin/detect-stack <worktree>     # {"stack":"go","marker":"go.mod","guide":"guides/go.md"}
bin/setup-worktree <worktree>   # {"stack":"go","ok":true,"dry_run":false,"ignored":[...],"steps":[...]}
bin/setup-worktree <worktree> --dry-run   # the plan; runs and writes nothing
```

Manual runs need Python 3.11+ (`python3.13 bin/detect-stack ...`); the server runs them with
its own interpreter.

`setup-worktree` detects the language from `go.mod`, `pyproject.toml`/`requirements.txt` or
`package.json` (or takes `--stack`) and installs what the repo needs:

| Language | Default setup |
|---|---|
| Python | `uv sync --frozen` with `uv.lock`; Poetry/Pipenv when present; else `.venv` + pip install of the project and dev/test extras |
| TypeScript / Node | the lockfile's manager (`pnpm`, `yarn`, `bun`, else npm `ci`/`install`) |
| Go | `go mod download` (module cache is shared) |

Override with `setup = "<command>"` in the shared Registry (passed to the Script as `--command`), or
`setup = false`. Install directories
are written to the clone's `.git/info/exclude`, so they never enter a PR. Checks and
commands run with `.venv/bin` and `node_modules/.bin` on PATH. A Stack guide
(`Heim/agents/guides/python.md`, `go.md`, `typescript.md`) is injected into the system
prompt and survives Compaction. A setup failure is reported, not fatal.

## Prompt and Guides (M3)

The model-facing surface is deliberately small (ADR 0010):

- The system prompt is built from six Guardrails: stay in scope, never weaken tests, never
  invent results, list Assumptions, `ask_user` only for the three cases, small diffs.
- `ask_user` is the only question a run may ask: the Ticket contradicts itself or the code,
  access or a secret is missing, or a change would alter public behavior the Ticket did not
  ask for. The reply resumes the session. Every other decision is a `record_assumption` line
  in the PR.
- `load_guide` serves only the method Guides in the shared `Heim/agents/guides/` (`tdd`, `debug`, `heim`, `split`).
  Stack guides are injected by language and cannot be loaded by name.
- Dependencies are added when the work needs them and justified in the PR body.
- Every tool description is one line (≤100 characters) and every parameter has a one-line
  description; `tests/test_prompt.py` enforces both.

## Compaction (M4)

A run compacts when the prompt token count Ollama returns for the last call reaches
`min(COMPACT_AT, 70% of OLLAMA_NUM_CTX)`. The model writes one summary with five fixed
sections - Done, Current state, Next, Assumptions, Files touched. A summary missing a
section is asked for again once, then accepted as is. The server rebuilds the history from
the system prompt (with the Stack guide), the Ticket, that summary and the last six tool
results. After three compactions the run opens a `[WIP]` PR (ADR 0005, ADR 0011).

## Sub-tickets (M5)

When the planned change will not fit `max_changed_lines`, or the PR gate refuses it for
size, Familiar splits the Ticket instead of asking Alex. `create_sub_ticket(title,
description)` takes only those two fields: the server sets the parent, `agent:dev`,
the repo label, the project and the delegation, so the new ticket starts as its own run.
The server enforces one level of nesting and at most five Sub-tickets per parent, and
refuses a duplicate title; a Sub-ticket that needs splitting finishes its slice or records
an assumption. After a split with an unchanged work copy (checked against the base, so
`run_command` edits count) the run ends with the list of Sub-tickets and Assumptions instead
of a `[WIP]` PR; a run that changed files still gets the WIP fallback so partial work is not
hidden (ADR 0007, ADR 0012).

The actor gate accepts a session with no creator (Familiar delegating to itself) only when
its `appUser` is Familiar and the issue's parent is a Ticket an allowlisted actor
delegated. Approved parent ids persist in `STATE_DIR/approved-parents.json`, written
atomically before the delegation.

## 📄 Settings (`~/.secrets/familiar.env`)

| Key | Default |
|---|---|
| `FAMILIAR_HOST` | required - Mac mini LocalHostName |
| `ALLOWED_ACTOR_IDS` | empty = actor gate off. Your Linear user id |
| `OLLAMA_MODEL` / `OLLAMA_URL` / `OLLAMA_API_KEY` | `deepseek-v4.1-flash:1214-cloud` / `http://localhost:11434` / none |
| `OLLAMA_NUM_CTX` | `1048576` (the cloud model's context window) |
| `MAX_STEPS` / `TURN_TIMEOUT` / `CMD_TIMEOUT` | `150` / `7200` s / `300` s |
| `COMPACT_AT` / `MAX_COMPACTIONS` | `200000` tokens / `3` per run |
| `WORK_ROOT` / `STATE_DIR` | see table above |
| `GUIDES` | `tdd,debug,heim,split` (allowlist for `load_guide`) |
| `SETUP_TIMEOUT` | `600` seconds per setup command |
| `PORT` | `3000` (must match Tailscale Funnel) |
| `LINEAR_*` | app credentials and tokens (token refreshes itself) |

## Test

```bash
python3 -m pytest tests/ -q
```

Loop tests use `tests/harness.py`: a scripted model and a Linear recorder, so they
never call Ollama or Linear. Add new loop tests there rather than mocking globals.

## Limits

`run_command` is a real shell as your macOS user. The blocklist stops mistakes, not a determined model.
The hard walls are: path jail, the Registry outside the worktree, the PR gate, draft-only PRs, and GitHub-side rules.

### Meta inference fallback

Ollama remains the primary model. On HTTP 408, 429, 500, 502, 503 or 504
(including connection failure), Familiar can make one Meta Messages API
request against `https://api.meta.ai/v1/messages`, using
`muse-ember-1.1` and the existing macOS Keychain service `META_API_KEY`.
The adapter translates tool declarations, history and results without
executing tools; the original Loop and Errand Gates remain in charge.
Both providers share the inference call's wall-clock budget. Bad requests,
permissions errors and failed Meta calls are not recursively retried.

`META_FALLBACK_ENABLED=false` disables the fallback;
`META_FALLBACK_MAX_CALLS` sets the persistent daily Meta request cap (default
30, at most 100); each request is limited to 512 KB and 8192 output tokens.
This is a usage guard, not a currency estimate. The key is read from Keychain
only immediately before a fallback, never written into the agent's env file.
A missing key or invalid ledger refuses the fallback. The shared web tools
still use Ollama; model failover cannot replace their search/fetch service.

Before enabling unattended use, test Meta Keychain access as the actual
launchd service account and exercise a supervised read-only request with
a tool round trip. The included unit tests mock the network and Keychain.
