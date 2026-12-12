#!/usr/bin/env python3
"""Familiar - a Linear agent that works on your repos with Ollama.

Flow:
  Linear (delegate / @mention) --webhook--> Tailscale Funnel --> bin/run.sh --> this server (:3000)
  -> start gates (signature, actor, ready-for-agent label)
  -> router picks the repo from repos.toml (repo: label, then Linear project)
  -> tool loop with Ollama: explore, edit, run checks
  -> PR gate (checks pass, diff size, protected paths) -> draft PR. You review and merge.

Standard library only (Python 3.11+ for tomllib). Run with `bin/run.sh`, or `python3 server.py`.
Secrets: ~/.secrets/familiar.env (override with FAMILIAR_ENV). Never in this folder.
"""

import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_PATH = Path(os.environ.get("FAMILIAR_ENV", "~/.secrets/familiar.env")).expanduser()
REGISTRY_PATH = Path(os.environ.get("FAMILIAR_REGISTRY", str(HERE / "repos.toml"))).expanduser()
RULES_PATH = HERE / "rules.md"
LINEAR_API = "https://api.linear.app/graphql"
LINEAR_TOKEN_URL = "https://api.linear.app/oauth/token"
READY_LABEL = "ready-for-agent"
REPO_LABEL_PREFIX = "repo:"
DEFAULT_PROTECTED = [".github/", ".env", ".secrets"]
RULE_FILES = ["AGENTS.md", "CLAUDE.md"]


# ---------- config (.env) ----------

def load_env():
    env = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def save_env_values(updates):
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    done, out = set(), []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key in updates:
            out.append(f"{key}={updates[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done]
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENV_PATH.write_text("\n".join(out) + "\n")
    os.chmod(ENV_PATH, 0o600)


ENV = load_env()


def cfg(key, default=""):
    return os.environ.get(key) or ENV.get(key) or default


PORT = int(cfg("PORT", "3000"))
WEBHOOK_SECRET = cfg("LINEAR_WEBHOOK_SECRET")
CLIENT_ID = cfg("LINEAR_CLIENT_ID")
CLIENT_SECRET = cfg("LINEAR_CLIENT_SECRET")
OLLAMA_URL = cfg("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = cfg("OLLAMA_MODEL", "qwen3.5")
OLLAMA_API_KEY = cfg("OLLAMA_API_KEY")
OLLAMA_NUM_CTX = int(cfg("OLLAMA_NUM_CTX", "32768"))
WORK_ROOT = Path(cfg("WORK_ROOT", "~/familiar-work")).expanduser()
STATE_DIR = Path(cfg("STATE_DIR", "~/Library/Application Support/familiar")).expanduser()
GUIDES_ROOT = Path(cfg("GUIDES_ROOT", "~/Documents/Obsidian/Heim/Heim/claude/skills")).expanduser()
GUIDES = {g.strip() for g in cfg("GUIDES", "tdd,diagnosing-bugs,pr,codebase-design").split(",") if g.strip()}
ALLOWED_ACTOR_IDS = {a.strip() for a in cfg("ALLOWED_ACTOR_IDS").split(",") if a.strip()}
MAX_STEPS = int(cfg("MAX_STEPS", "40"))
TURN_TIMEOUT = int(cfg("TURN_TIMEOUT", "1800"))
CMD_TIMEOUT = int(cfg("CMD_TIMEOUT", "300"))
SHELL_BIN = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"


# ---------- registry (repos.toml) ----------

def load_registry(path=None):
    """Load repos.toml. The model never sees or edits this file: gates live here."""
    p = Path(path or REGISTRY_PATH)
    if not p.exists():
        return {}
    repos = tomllib.loads(p.read_text()).get("repos", {})
    for r in repos.values():
        r["path"] = str(Path(r["path"]).expanduser())
        r["protected"] = list(dict.fromkeys(DEFAULT_PROTECTED + r.get("protected", [])))
    return repos


REGISTRY = load_registry()


SYSTEM_PROMPT = """You are Familiar, an AI developer working inside Linear for Alex.
You get a task from a Linear issue. You work on Alex's git repos using tools.

How to work:
1. The server usually starts the work copy for you. If the first tool message says "Work copy ready",
   do not call start_work. If not, pick the repo from the list below; if unclear, call ask_user.
2. Read the repo rules in the start_work result and follow them.
3. Explore before editing: list_files, search, read_file.
4. Make small, focused changes with replace_in_file (preferred) or write_file.
5. Call run_checks. Fix every failure. Call run_checks again after each fix.
6. Call show_diff and check your whole change.
7. Call open_pull_request with a clear title and a body: what changed, why, how it was tested.
   It opens a draft PR. It refuses if checks did not pass, if the change is too large,
   or if you changed a protected path. Then fix the cause or call ask_user.
8. Call finish with a short summary for Alex (include the PR link).

Rules:
- Never work on main. You cannot push or merge yourself; open_pull_request is the only way to publish.
- If requirements are unclear or a decision is Alex's to make, call ask_user and stop.
- Do not invent results. If a command fails, read the output and fix the cause.
- load_guide gives you a how-to (for example "tdd" or "diagnosing-bugs") when you need one.
- Be brief in what you write to Alex. Use Markdown."""


def system_prompt():
    repos = "\n".join(f"- {n}: {r.get('github', '')}" for n, r in sorted(REGISTRY.items())) or "- (none)"
    rules = RULES_PATH.read_text().strip() if RULES_PATH.exists() else ""
    text = f"{SYSTEM_PROMPT}\n\nRepos you may work on:\n{repos}"
    return text + (f"\n\nAlex's coding rules:\n{rules}" if rules else "")


state_lock = threading.Lock()
token_state = {"access": cfg("LINEAR_ACCESS_TOKEN"), "refresh": cfg("LINEAR_REFRESH_TOKEN")}
sessions = {}        # agentSessionId -> {"messages", "worktree", "repo", "branch", "issue", ...}
session_locks = {}   # agentSessionId -> Lock


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def clip(text, n):
    text = str(text)
    return text if len(text) <= n else text[: n // 2] + f"\n...[{len(text) - n} chars cut]...\n" + text[-n // 2:]


# ---------- session persistence ----------

def session_file(sid):
    return STATE_DIR / "sessions" / f"{re.sub(r'[^A-Za-z0-9_-]', '', sid)}.json"


def save_session(sid):
    try:
        p = session_file(sid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(sessions[sid]))
    except Exception as e:
        log(f"session {sid[:8]}: could not save state: {e}")


def load_session(sid):
    p = session_file(sid)
    if p.is_file():
        try:
            sessions[sid] = json.loads(p.read_text())
            return True
        except json.JSONDecodeError:
            log(f"session {sid[:8]}: state file is broken, starting fresh")
    return False


# ---------- HTTP ----------

def http_json(url, payload=None, headers=None, form=None, timeout=60):
    headers = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(payload).encode() if payload is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


# ---------- Linear ----------

def refresh_token():
    with state_lock:
        if not token_state["refresh"]:
            raise RuntimeError("No LINEAR_REFRESH_TOKEN - redo the OAuth install")
        status, data = http_json(LINEAR_TOKEN_URL, form={
            "grant_type": "refresh_token", "refresh_token": token_state["refresh"],
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        })
        if status != 200 or "access_token" not in data:
            raise RuntimeError(f"Token refresh failed ({status}): {data.get('error', data)}")
        token_state["access"] = data["access_token"]
        token_state["refresh"] = data.get("refresh_token") or token_state["refresh"]
        save_env_values({"LINEAR_ACCESS_TOKEN": token_state["access"],
                         "LINEAR_REFRESH_TOKEN": token_state["refresh"]})
        log("Linear token refreshed")


def is_auth_error(status, data):
    if status == 401:
        return True
    for err in (data or {}).get("errors", []) or []:
        code = (err.get("extensions") or {}).get("code", "")
        if code in ("AUTHENTICATION_ERROR", "UNAUTHENTICATED") or "authenticat" in err.get("message", "").lower():
            return True
    return False


def linear_gql(query, variables=None):
    for attempt in (1, 2):
        status, data = http_json(LINEAR_API, {"query": query, "variables": variables or {}},
                                 {"Authorization": f"Bearer {token_state['access']}"})
        if is_auth_error(status, data) and attempt == 1:
            refresh_token()
            continue
        if data.get("errors"):
            raise RuntimeError(f"Linear API error: {data['errors']}")
        return data.get("data", {})


def post_activity(session_id, content):
    q = "mutation($input: AgentActivityCreateInput!) { agentActivityCreate(input: $input) { success } }"
    try:
        linear_gql(q, {"input": {"agentSessionId": session_id, "content": content}})
    except Exception:
        traceback.print_exc()


def post_action(sid, action, parameter, result=None):
    content = {"type": "action", "action": action, "parameter": clip(parameter, 300)}
    if result is not None:
        content["result"] = clip(result, 1500)
    post_activity(sid, content)


# ---------- start gates + router ----------

ISSUE_Q = """query($id: String!) { issue(id: $id) {
  identifier labels { nodes { name } } project { slugId name } } }"""


def actor_id(event):
    """Best-effort id of the user who started the session. Confirm the field on a real payload."""
    s = event.get("agentSession") or {}
    return (s.get("creator") or {}).get("id") or s.get("creatorId") or ""


def start_gate_and_route(issue_ref):
    """Return (repo, refusal). repo == "" means: no route, let the model ask."""
    issue = (linear_gql(ISSUE_Q, {"id": issue_ref}) or {}).get("issue") or {}
    labels = {n["name"] for n in (issue.get("labels") or {}).get("nodes", [])}
    if READY_LABEL not in labels:
        return None, (f"I did not start. Add the label `{READY_LABEL}` when the issue is ready, "
                      "then mention me again.")
    for lab in sorted(labels):
        if lab.startswith(REPO_LABEL_PREFIX):
            name = lab[len(REPO_LABEL_PREFIX):]
            if name in REGISTRY:
                return name, None
            return None, f"Label `{lab}` names a repo that is not in repos.toml. I did not start."
    slug = (issue.get("project") or {}).get("slugId")
    hits = [n for n, r in REGISTRY.items() if slug and slug in r.get("linear_projects", [])]
    if len(hits) == 1:
        return hits[0], None
    return "", None


# ---------- Ollama ----------

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def ollama_chat(messages, tools):
    headers = {"Authorization": f"Bearer {OLLAMA_API_KEY}"} if OLLAMA_API_KEY else {}
    status, data = http_json(f"{OLLAMA_URL}/api/chat", {
        "model": OLLAMA_MODEL, "messages": messages, "tools": tools,
        "stream": False, "think": False, "options": {"num_ctx": OLLAMA_NUM_CTX},
    }, headers, timeout=900)
    if status != 200:
        raise RuntimeError(f"Ollama error ({status}): {data.get('error', data)}")
    msg = data.get("message") or {}
    msg["content"] = THINK_RE.sub("", msg.get("content") or "").strip()
    return msg


# ---------- tools ----------

BLOCKED = [
    r"\bsudo\b", r"\bgit\s+push\b", r"\bgit\s+(checkout|switch)\s+(main|master)\b",
    r"\bgit\s+reset\s+--hard\s+origin", r"\bgit\s+branch\s+-D\b", r"\bgit\s+worktree\b",
    r"\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME)", r"\|\s*(ba|z)?sh\b", r"\bgh\s+pr\s+(merge|ready)\b",
    r"\bssh\b", r"\bscp\b", r"\bosascript\b", r"\blaunchctl\b", r"\bdefaults\s+write\b",
    r"\bkillall\b", r"\bshutdown\b", r"\breboot\b", r"\bchmod\s+-R\s+777\b",
    r"\.secrets\b", r"familiar\.env", r"repos\.toml", r"linear-ollama-agent",
]
SECRET_KEYS = {"LINEAR_WEBHOOK_SECRET", "LINEAR_CLIENT_ID", "LINEAR_CLIENT_SECRET",
               "LINEAR_ACCESS_TOKEN", "LINEAR_REFRESH_TOKEN", "OLLAMA_API_KEY", "FAMILIAR_ENV"}


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in SECRET_KEYS}


def sh(args, cwd, timeout=120):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=clean_env())
    return p.returncode, (p.stdout + p.stderr).strip()


def safe_path(state, rel):
    root = Path(state["worktree"]).resolve()
    p = (root / (rel or ".")).resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"Path {rel!r} is outside the work copy")
    return p


def is_protected(state, rel_path):
    """True if a repo-relative path matches a protected entry: 'dir/' = folder, 'name' = file or folder anywhere."""
    rel = str(rel_path).removeprefix("./")
    for pat in REGISTRY.get(state.get("repo", ""), {}).get("protected", DEFAULT_PROTECTED):
        p = pat.removeprefix("./")
        if p.endswith("/"):
            if rel.startswith(p) or rel == p.rstrip("/"):
                return True
        elif rel == p or rel.startswith(p + "/") or p in Path(rel).parts:
            return True
    return False


def slug(text, n=40):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-")


def repo_rules(worktree):
    parts = []
    for name in RULE_FILES:
        p = Path(worktree) / name
        if p.is_file():
            parts.append(f"## {name}\n{clip(p.read_text(errors='replace'), 6000)}")
    return "\n\n".join(parts)


def tool_start_work(state, repo, **_):
    if state.get("worktree"):
        return f"Already working in {state['repo']} on branch {state['branch']}."
    if repo not in REGISTRY:
        return f"Unknown repo {repo!r}. Known: {', '.join(sorted(REGISTRY)) or 'none'}"
    src = Path(REGISTRY[repo]["path"])
    if not (src / ".git").exists():
        return f"Repo {repo} is not a git checkout at {src}. Tell Alex."
    sh(["git", "fetch", "origin"], src, timeout=120)
    code, base = sh(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], src)
    base = base if code == 0 and base else "origin/main"
    issue = state.get("issue") or {}
    ident = (issue.get("identifier") or "task").lower()
    branch = f"familiar/{ident}-{slug(issue.get('title', ''))}".rstrip("-")
    dest = WORK_ROOT / f"{ident}-{repo}-{int(time.time())}"
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    code, out = sh(["git", "worktree", "add", "-b", branch, str(dest), base], src, timeout=120)
    if code != 0:
        return f"Could not create work copy: {out}"
    state.update(worktree=str(dest), repo=repo, branch=branch, base=base.split("/", 1)[-1],
                 src=str(src), checks_ok=False)
    msg = f"Work copy ready for {repo} on new branch {branch} (from {base}). Paths are relative to its root."
    rules = repo_rules(dest)
    return msg + (f"\n\nRepo rules - follow them:\n{rules}" if rules else "")


def need_worktree(state):
    if not state.get("worktree"):
        raise ValueError("Call start_work(repo) first.")


def after_edit(state):
    state["checks_ok"] = False
    fmt = REGISTRY.get(state.get("repo", ""), {}).get("format")
    if fmt:
        try:
            sh([SHELL_BIN, "-lc", fmt], state["worktree"], timeout=120)
        except subprocess.TimeoutExpired:
            log("formatter timed out")


def tool_list_files(state, path=".", **_):
    need_worktree(state)
    root = Path(state["worktree"])
    target = safe_path(state, path)
    code, out = sh(["git", "ls-files", "--", str(target.relative_to(root.resolve())) if target != root.resolve() else "."], root)
    files = out.splitlines()
    return clip("\n".join(files[:400]) + (f"\n... {len(files) - 400} more" if len(files) > 400 else ""), 12000) or "(no tracked files)"


def tool_search(state, pattern, **_):
    need_worktree(state)
    code, out = sh(["git", "grep", "-n", "-I", "-E", pattern], state["worktree"])
    return clip(out, 8000) if out else "No matches."


def tool_read_file(state, path, start_line=1, end_line=None, **_):
    need_worktree(state)
    p = safe_path(state, path)
    if not p.is_file():
        return f"No such file: {path}"
    lines = p.read_text(errors="replace").splitlines()
    s = max(int(start_line or 1), 1)
    e = min(int(end_line or len(lines)), len(lines), s + 799)
    body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
    more = f"\n... file has {len(lines)} lines; read more with start_line={e + 1}" if e < len(lines) else ""
    return clip(body, 30000) + more


def tool_write_file(state, path, content, **_):
    need_worktree(state)
    p = safe_path(state, path)
    if is_protected(state, p.relative_to(Path(state["worktree"]).resolve())):
        return f"Blocked: {path} is a protected path for this repo. Call ask_user if it must change."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    after_edit(state)
    return f"Wrote {path} ({len(content)} chars)."


def tool_replace_in_file(state, path, old, new, **_):
    need_worktree(state)
    p = safe_path(state, path)
    if not p.is_file():
        return f"No such file: {path}"
    if is_protected(state, p.relative_to(Path(state["worktree"]).resolve())):
        return f"Blocked: {path} is a protected path for this repo. Call ask_user if it must change."
    text = p.read_text(errors="replace")
    n = text.count(old)
    if n != 1:
        return f"`old` must appear exactly once in {path}; found {n} times. Add more surrounding lines."
    p.write_text(text.replace(old, new, 1))
    after_edit(state)
    return f"Replaced 1 block in {path}."


def tool_run_command(state, command, **_):
    need_worktree(state)
    if str(HERE) in command:
        return "Blocked: the agent's own folder is off-limits."
    for pat in BLOCKED:
        if re.search(pat, command):
            return f"Blocked by safety rules ({pat}). Use the dedicated tools instead."
    try:
        code, out = sh([SHELL_BIN, "-lc", command], state["worktree"], timeout=CMD_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"Timed out after {CMD_TIMEOUT}s."
    return f"exit code {code}\n{clip(out, 8000)}"


def tool_run_checks(state, **_):
    need_worktree(state)
    checks = REGISTRY.get(state["repo"], {}).get("checks", {})
    if not checks:
        state["checks_ok"] = True
        return "No checks defined for this repo in repos.toml."
    lines, ok = [], True
    for name, cmd in checks.items():
        try:
            code, out = sh([SHELL_BIN, "-lc", cmd], state["worktree"], timeout=CMD_TIMEOUT)
        except subprocess.TimeoutExpired:
            code, out = 124, f"timed out after {CMD_TIMEOUT}s"
        ok = ok and code == 0
        head = f"[{'PASS' if code == 0 else 'FAIL'}] {name}: {cmd}"
        lines.append(head if code == 0 else f"{head}\n{clip(out, 3000)}")
    state["checks_ok"] = ok
    return "\n".join(lines)


def tool_show_diff(state, **_):
    need_worktree(state)
    sh(["git", "add", "-N", "."], state["worktree"])
    _, out = sh(["git", "diff", "--stat", "-p"], state["worktree"])
    return clip(out, 12000) or "No changes."


def tool_load_guide(state, name, **_):
    if name not in GUIDES:
        return f"Unknown guide {name!r}. Known: {', '.join(sorted(GUIDES))}"
    p = GUIDES_ROOT / name / "SKILL.md"
    return clip(p.read_text(errors="replace"), 8000) if p.is_file() else f"Guide {name} is not installed in Heim."


def pr_gate(state):
    """Return a refusal string, or None when the PR may open. Limits come from repos.toml."""
    r = REGISTRY.get(state["repo"], {})
    wt, base = state["worktree"], state["base"]
    if r.get("checks") and not state.get("checks_ok"):
        return "Blocked: run_checks must pass after your last edit. Call run_checks and fix the failures."
    sh(["git", "add", "-A"], wt)
    _, stat = sh(["git", "diff", "--cached", "--shortstat", f"origin/{base}"], wt)
    changed = sum(int(n) for n in re.findall(r"(\d+) (?:insertion|deletion)", stat))
    limit = int(r.get("max_changed_lines", 400))
    if changed > limit:
        return f"Blocked: {changed} changed lines (limit {limit}). Split the work or call ask_user."
    _, names = sh(["git", "diff", "--cached", "--name-only", f"origin/{base}"], wt)
    bad = [f for f in names.splitlines() if is_protected(state, f)]
    if bad:
        return f"Blocked: protected paths changed: {', '.join(bad)}. Revert them or call ask_user."
    return None


def tool_open_pull_request(state, title, body, **_):
    need_worktree(state)
    refusal = pr_gate(state)
    if refusal:
        return refusal
    wt = state["worktree"]
    if state.get("pr_url"):
        sh(["git", "add", "-A"], wt)
        sh(["git", "commit", "-m", title], wt)
        code, out = sh(["git", "push", "origin", state["branch"]], wt, timeout=180)
        return f"Pushed new commits to the existing PR {state['pr_url']}" if code == 0 else f"Push failed: {out}"
    sh(["git", "add", "-A"], wt)
    _, email = sh(["git", "config", "user.email"], wt)
    sh(["git", "commit", "-m", title, "--author", f"Familiar <{email or 'familiar@localhost'}>"], wt)
    code, ahead = sh(["git", "rev-list", "--count", f"origin/{state['base']}..HEAD"], wt)
    if code != 0 or ahead.strip() == "0":
        return "Nothing to publish: no changes compared with the base branch."
    code, out = sh(["git", "push", "-u", "origin", state["branch"]], wt, timeout=180)
    if code != 0:
        return f"Push failed: {out}"
    ident = (state.get("issue") or {}).get("identifier", "")
    full_body = f"{body}\n\n---\nOpened by Familiar (Linear agent) as a draft. Review before merging.\n\nFixes {ident}"
    code, out = sh(["gh", "pr", "create", "--draft", "--base", state["base"], "--head", state["branch"],
                    "--title", title, "--body", full_body], wt, timeout=120)
    if code != 0:
        return f"Branch pushed, but PR creation failed: {out}"
    url = out.strip().splitlines()[-1]
    state["pr_url"] = url
    return f"Draft PR opened: {url}"


TOOLS = {
    "start_work": (tool_start_work, "Create a fresh work copy of a repo on a new branch. Only if the server did not do it.",
                   {"repo": {"type": "string", "description": "Repo name from the list in the system prompt"}}),
    "list_files": (tool_list_files, "List tracked files under a folder of the work copy.",
                   {"path": {"type": "string", "description": "Folder, default '.'"}}),
    "search": (tool_search, "Search the work copy with a regex (git grep).",
               {"pattern": {"type": "string"}}),
    "read_file": (tool_read_file, "Read a file with line numbers (up to 800 lines per call).",
                  {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}),
    "replace_in_file": (tool_replace_in_file, "Replace one exact block of text in a file. `old` must appear exactly once.",
                        {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}),
    "write_file": (tool_write_file, "Create or fully overwrite a file.",
                   {"path": {"type": "string"}, "content": {"type": "string"}}),
    "run_checks": (tool_run_checks, "Run the repo's lint, type and test checks. Must pass before open_pull_request.", {}),
    "show_diff": (tool_show_diff, "Show your full change compared with the last commit.", {}),
    "run_command": (tool_run_command, "Run a shell command in the work copy. No push, no sudo. Prefer run_checks for tests.",
                    {"command": {"type": "string"}}),
    "open_pull_request": (tool_open_pull_request, "Commit, push the branch and open a draft GitHub PR. Call again to push follow-up commits.",
                          {"title": {"type": "string"}, "body": {"type": "string"}}),
    "load_guide": (tool_load_guide, "Load a how-to guide by name, for example 'tdd' or 'diagnosing-bugs'.",
                   {"name": {"type": "string"}}),
    "ask_user": (None, "Ask Alex a question in Linear and stop until he replies.",
                 {"question": {"type": "string"}}),
    "finish": (None, "End the task with a short summary for Alex (include the PR link).",
               {"summary": {"type": "string"}}),
}
REQUIRED = {"start_work": ["repo"], "search": ["pattern"], "read_file": ["path"], "write_file": ["path", "content"],
            "replace_in_file": ["path", "old", "new"], "run_command": ["command"], "load_guide": ["name"],
            "open_pull_request": ["title", "body"], "ask_user": ["question"], "finish": ["summary"]}
TOOL_SPECS = [{"type": "function", "function": {
    "name": name, "description": desc,
    "parameters": {"type": "object", "properties": props, "required": REQUIRED.get(name, [])}}}
    for name, (_, desc, props) in TOOLS.items()]

ACTION_LABEL = {"start_work": "Starting work", "list_files": "Listing files", "search": "Searching",
                "read_file": "Reading", "write_file": "Writing", "replace_in_file": "Editing",
                "run_checks": "Running checks", "show_diff": "Reviewing diff", "run_command": "Running",
                "open_pull_request": "Opening PR", "load_guide": "Reading guide"}
SHOW_RESULT = ("run_command", "run_checks", "open_pull_request", "start_work")


# ---------- agent loop ----------

def run_loop(sid):
    state = sessions[sid]
    msgs = state["messages"]
    started = time.monotonic()
    for step in range(MAX_STEPS):
        if time.monotonic() - started > TURN_TIMEOUT:
            post_activity(sid, {"type": "response",
                                "body": f"I stopped after {TURN_TIMEOUT // 60} minutes without finishing. Reply to let me continue."})
            return
        msg = ollama_chat(msgs, TOOL_SPECS)
        calls = msg.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": msg.get("content", ""), **({"tool_calls": calls} if calls else {})})
        if not calls:
            post_activity(sid, {"type": "response", "body": msg.get("content") or "(no answer)"})
            return
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if name == "ask_user":
                post_activity(sid, {"type": "elicitation", "body": args.get("question", "I need more information.")})
                msgs.append({"role": "tool", "tool_name": name, "content": "Question sent. Waiting for Alex's reply."})
                return
            if name == "finish":
                post_activity(sid, {"type": "response", "body": args.get("summary", "Done.")})
                msgs.append({"role": "tool", "tool_name": name, "content": "Finished."})
                return
            impl = TOOLS.get(name, (None,))[0]
            try:
                result = impl(state, **args) if impl else f"Unknown tool {name!r}."
            except Exception as e:
                result = f"Error: {e}"
            log(f"session {sid[:8]}: {name}({clip(json.dumps(args), 120)}) -> {clip(result, 100)!r}")
            param = args.get("command") or args.get("path") or args.get("pattern") or args.get("repo") or args.get("title") or args.get("name") or ""
            post_action(sid, ACTION_LABEL.get(name, name), param, result if name in SHOW_RESULT else None)
            msgs.append({"role": "tool", "tool_name": name, "content": clip(result, 30000)})
    post_activity(sid, {"type": "response",
                        "body": f"I stopped after {MAX_STEPS} steps without finishing. Reply to let me continue."})


def user_text_from_prompted(event):
    act = event.get("agentActivity") or {}
    return (act.get("content") or {}).get("body") or act.get("body") or ""


def new_session(sid, event):
    """Start gates + router. Return True when the loop may run."""
    session = event.get("agentSession") or {}
    issue = session.get("issue") or {}
    who = actor_id(event)
    if ALLOWED_ACTOR_IDS and who not in ALLOWED_ACTOR_IDS:
        log(f"session {sid[:8]}: actor {who!r} not allowed")
        post_activity(sid, {"type": "response", "body": "I only take tasks from Alex. I did not start."})
        return False
    if not ALLOWED_ACTOR_IDS:
        log(f"session {sid[:8]}: ALLOWED_ACTOR_IDS empty - actor gate off (actor={who!r})")
    repo, refusal = start_gate_and_route(issue.get("id") or issue.get("identifier"))
    if refusal:
        post_activity(sid, {"type": "response", "body": refusal})
        return False
    context = event.get("promptContext") or (
        f"Issue {issue.get('identifier', '')}: {issue.get('title', '')}\n\n{issue.get('description', '')}")
    sessions[sid] = {"issue": issue, "messages": [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": context}]}
    if repo:
        result = tool_start_work(sessions[sid], repo)
        post_action(sid, ACTION_LABEL["start_work"], repo, result)
        sessions[sid]["messages"].append({"role": "tool", "tool_name": "start_work", "content": clip(result, 30000)})
    return True


def handle_event(event):
    session = event.get("agentSession") or {}
    sid, action = session.get("id"), event.get("action")
    if not sid or action not in ("created", "prompted"):
        return
    lock = session_locks.setdefault(sid, threading.Lock())
    with lock:
        try:
            post_activity(sid, {"type": "thought", "body": "On it - working with the local model..."})
            known = sid in sessions or load_session(sid)
            if action == "created" or not known:
                if not new_session(sid, event):
                    return
                if action == "prompted":
                    sessions[sid]["messages"].append({"role": "user", "content": user_text_from_prompted(event)})
            else:
                sessions[sid]["messages"].append({"role": "user", "content": user_text_from_prompted(event)})
            log(f"session {sid[:8]}: {action} -> {OLLAMA_MODEL}")
            run_loop(sid)
        except Exception as e:
            traceback.print_exc()
            post_activity(sid, {"type": "error", "body": f"Familiar failed: {e}"})
        finally:
            if sid in sessions:
                save_session(sid)


# ---------- webhook server ----------

def valid_signature(raw, header):
    if not WEBHOOK_SECRET or not header:
        return False
    expected = hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip())


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"ok"):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, b"Familiar is running\n")

    def do_POST(self):
        if self.path.rstrip("/") != "/linear":
            return self._send(404, b"not found")
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not valid_signature(raw, self.headers.get("Linear-Signature")):
            log("rejected webhook: bad signature")
            return self._send(401, b"bad signature")
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            return self._send(400, b"bad json")
        ts = event.get("webhookTimestamp")
        if ts and abs(time.time() * 1000 - ts) > 60_000:
            log("rejected webhook: too old")
            return self._send(401, b"stale")
        self._send(200)
        if event.get("type") == "AgentSessionEvent":
            threading.Thread(target=handle_event, args=(event,), daemon=True).start()
        else:
            log(f"{event.get('type')} / {event.get('action')} received (no handler)")

    def log_message(self, *args):
        pass


def local_host():
    """macOS LocalHostName (same value bin/migrate.sh writes to FAMILIAR_HOST)."""
    try:
        out = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    import socket
    return socket.gethostname().split(".")[0]


def host_allowed():
    """Familiar runs only on FAMILIAR_HOST: the code syncs to other Macs through Obsidian Sync."""
    want = cfg("FAMILIAR_HOST")
    return not want or local_host() == want


def main():
    if not host_allowed():
        log(f"Familiar runs only on {cfg('FAMILIAR_HOST')}; this is {local_host()} - exit")
        sys.exit(0)
    missing = [k for k, v in {"LINEAR_WEBHOOK_SECRET": WEBHOOK_SECRET, "LINEAR_CLIENT_ID": CLIENT_ID,
                              "LINEAR_CLIENT_SECRET": CLIENT_SECRET,
                              "LINEAR_ACCESS_TOKEN": token_state["access"]}.items() if not v]
    if missing:
        sys.exit(f"Missing in {ENV_PATH}: {', '.join(missing)}")
    try:
        me = linear_gql("{ viewer { name app } }")["viewer"]
        log(f"Linear OK - acting as {me['name']} (app={me['app']})")
    except Exception as e:
        log(f"Warning: Linear check failed: {e}")
    for name, r in sorted(REGISTRY.items()):
        ok = (Path(r["path"]) / ".git").exists()
        log(f"repo {name}: {r['path']} {'OK' if ok else 'MISSING - start_work will fail'}")
    if not REGISTRY:
        log(f"Warning: no repos in {REGISTRY_PATH}")
    if not ALLOWED_ACTOR_IDS:
        log("Warning: ALLOWED_ACTOR_IDS is empty - actor gate is off")
    code, out = sh(["gh", "auth", "status"], str(HERE))
    log("gh: logged in" if code == 0 else f"gh: NOT ready - PRs will fail ({clip(out, 150)})")
    log(f"Ollama: {OLLAMA_URL}  model: {OLLAMA_MODEL}  num_ctx: {OLLAMA_NUM_CTX}")
    log(f"State: {STATE_DIR}")
    log(f"Listening on http://127.0.0.1:{PORT}/linear")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
