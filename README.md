# Familiar - Linear agent on Ollama

Delegate a Linear issue to **Familiar**, or @mention it. It works on a registered repo and opens a **draft** PR.
You review and merge. It never pushes to `main`.

```
Linear --webhook--> Tailscale Funnel --> bin/run.sh (launchd) --> server.py :3000
  start gates: signature, 60 s, actor = Alex, label ready-for-agent
  router:      label repo:<name>  ->  Linear project  ->  repos.toml
  tool loop:   Ollama + 13 tools in a git worktree under ~/familiar-work
  PR gate:     checks pass, diff size, protected paths  ->  gh pr create --draft  ("Fixes LAG-n")
```

Docs and decisions live one folder up: `../README.md`, `../docs/adr/`.

## Where things are

| What | Where |
|---|---|
| Code (this repo) | `Heim/Heim/agents/familiar - linear/familiar/` |
| Secrets + settings | `~/.secrets/familiar.env` (0600) - never in the vault |
| Repo registry + gates | `repos.toml` (here; the model cannot edit it) |
| Coding rules for the model | `rules.md` |
| Sessions | `~/Library/Application Support/familiar/sessions/` |
| Logs | `~/Library/Logs/familiar/` |
| Work copies | `~/familiar-work/` |

## Run

```bash
bin/migrate.sh --dry-run     # first time: see what will change
bin/migrate.sh               # copy secrets, install + start the launchd job
launchctl kickstart -k gui/$(id -u)/com.thegostev.familiar   # restart after a code change
tail -f ~/Library/Logs/familiar/out.log
```

launchd runs the Python binary directly (macOS privacy blocks a launchd shell from reading `~/Documents`). That one binary needs **Full Disk Access**; `migrate.sh` prints its path. `server.py` exits on any Mac except `FAMILIAR_HOST`, because this folder syncs to other Macs. `bin/run.sh` is for manual runs in Terminal.

## Tools the model has

| Tool | What it does |
|---|---|
| `start_work` | Worktree on a new branch. The server calls it when the router finds the repo |
| `list_files`, `search`, `read_file` | Look around the work copy |
| `replace_in_file`, `write_file` | Edit; refuses protected paths; runs `format`; resets "checks passed" |
| `run_checks` | Runs the repo's checks from `repos.toml` |
| `show_diff` | Full diff for self-review |
| `run_command` | Shell in the work copy, with a blocklist |
| `open_pull_request` | PR gate, then commit, push, draft PR |
| `load_guide` | Allowlisted SKILL.md from `Heim/claude/skills/` |
| `ask_user`, `finish` | Question / summary in Linear; loop stops |

## Settings (`~/.secrets/familiar.env`)

| Key | Default |
|---|---|
| `FAMILIAR_HOST` | required - Mac mini LocalHostName |
| `ALLOWED_ACTOR_IDS` | empty = actor gate off. Your Linear user id |
| `OLLAMA_MODEL` / `OLLAMA_URL` / `OLLAMA_API_KEY` | `qwen3.5` / `http://localhost:11434` / none |
| `OLLAMA_NUM_CTX` | `32768` |
| `MAX_STEPS` / `TURN_TIMEOUT` / `CMD_TIMEOUT` | `40` / `1800` s / `300` s |
| `WORK_ROOT` / `STATE_DIR` / `GUIDES_ROOT` | see table above |
| `GUIDES` | `tdd,diagnosing-bugs,pr,codebase-design` |
| `PORT` | `3000` (must match Tailscale Funnel) |
| `LINEAR_*` | app credentials and tokens (token refreshes itself) |

## Test

```bash
python3 -m pytest tests/ -q
```

## Limits

`run_command` is a real shell as your macOS user. The blocklist stops mistakes, not a determined model.
The hard walls are: path jail, repos.toml outside the worktree, the PR gate, draft-only PRs, and GitHub-side rules.
