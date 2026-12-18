#!/usr/bin/env python3
"""Familiar - a Linear agent that works on your repos with Ollama.

Flow:
  Linear (delegate / @mention) --webhook--> Tailscale Funnel --> bin/run.sh --> this server (:3000)
  -> start gates (signature, actor, agent:dev label)
  -> a non-dev agent:<kind> label is an Errand (LAG-1289): the shared kinds.yaml
     picks the Blocks, one read-only model call runs them, and the issue gets one
     Result comment plus agent:done (or questions plus needs-info). No Work copy, no PR.
  -> otherwise router picks the repo from the shared Registry (repo: label, then Linear project)
  -> tool loop with Ollama: explore, edit, run checks, compact history when needed
  -> PR gate (checks pass, diff size, protected paths) -> draft PR. You review and merge.
  -> Too big for one PR -> up to 5 Sub-tickets, delegated to Familiar (ADR 0007, ADR 0012).
  -> Budget runs out or the model stops early -> [WIP] draft PR with progress notes.
     Familiar never asks Alex to continue (ADR 0005, ADR 0008).

Standard library only (Python 3.11+ for tomllib). Run with `bin/run.sh`, or `python3 server.py`.
Secrets: ~/.secrets/familiar.env (override with FAMILIAR_ENV). Never in this folder.
"""

import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import stack
from meta_fallback import MetaFallback

HERE = Path(__file__).resolve().parent
ENV_PATH = Path(os.environ.get("FAMILIAR_ENV", "~/.secrets/familiar.env")).expanduser()
# The Registry is shared with Nightly and lives outside both code repos (ADR 0004):
# Heim/agents/repos.toml. FAMILIAR_REGISTRY in the environment or secrets file overrides.
_DEFAULT_REGISTRY = HERE.parents[2] / "agents" / "repos.toml" if len(HERE.parents) > 2 else HERE / "repos.toml"
# ADR 0006/0010: Guides and rules are shared with Nightly and live next to the Registry.
_DEFAULT_GUIDES = HERE.parents[2] / "agents" / "guides" if len(HERE.parents) > 2 else HERE / "guides"
# LAG-1289 / ADR 0002: Errands use the one shared kinds resolver and guardrails in Heim.
_DEFAULT_KINDSLIB = HERE.parents[1] / "kindslib.py" if len(HERE.parents) > 1 else HERE / "kindslib.py"
_DEFAULT_KINDS = HERE.parents[1] / "kinds.yaml" if len(HERE.parents) > 1 else HERE / "kinds.yaml"
_DEFAULT_AGENT_GUARDRAILS = HERE.parents[2] / "guardrails" if len(HERE.parents) > 2 else HERE / "guardrails"
# LAG-1290 / ADR 0003: Errands list and call their tools on the shared Heim MCP server.
_DEFAULT_TOOL_SERVER = HERE.parents[1] / "tools" / "server.py" if len(HERE.parents) > 1 else HERE / "server.py"
_DEFAULT_MCP_CLIENT = HERE.parents[1] / "tools" / "mcp_client.py" if len(HERE.parents) > 1 else HERE / "mcp_client.py"
_DEFAULT_GATES = HERE.parents[2] / "guardrails" / "gates.yaml" if len(HERE.parents) > 2 else HERE / "gates.yaml"
LINEAR_API = "https://api.linear.app/graphql"
LINEAR_TOKEN_URL = "https://api.linear.app/oauth/token"
# The dev Kind label (ADR 0001, LAG-1292). Matched exactly, never by substring.
READY_LABEL = "agent:dev"
REPO_LABEL_PREFIX = "repo:"
DEFAULT_PROTECTED = [".github/", ".env", ".secrets", ".venv/", "venv/", "node_modules/"]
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
REGISTRY_PATH = Path(os.environ.get("FAMILIAR_REGISTRY") or ENV.get("FAMILIAR_REGISTRY")
                     or str(_DEFAULT_REGISTRY)).expanduser()


def cfg(key, default=""):
    return os.environ.get(key) or ENV.get(key) or default


PORT = int(cfg("PORT", "3000"))
WEBHOOK_SECRET = cfg("LINEAR_WEBHOOK_SECRET")
CLIENT_ID = cfg("LINEAR_CLIENT_ID")
CLIENT_SECRET = cfg("LINEAR_CLIENT_SECRET")
OLLAMA_URL = cfg("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = cfg("OLLAMA_MODEL", "deepseek-v4.1-flash:1214-cloud")
OLLAMA_API_KEY = cfg("OLLAMA_API_KEY")
# Match the cloud model's context window (1,048,576). With 32768, ADR 0005's
# 70% limit was ~23k tokens, so Compaction fired constantly.
OLLAMA_NUM_CTX = int(cfg("OLLAMA_NUM_CTX", "1048576"))
WORK_ROOT = Path(cfg("WORK_ROOT", "~/familiar-work")).expanduser()
FAMILIAR_EMAIL = cfg("FAMILIAR_EMAIL", "fam@thegostev.com")
STATE_DIR = Path(cfg("STATE_DIR", "~/Library/Application Support/familiar")).expanduser()
META_FALLBACK_ENABLED = cfg("META_FALLBACK_ENABLED", "true").lower() in ("true", "1", "yes")
META_FALLBACK = MetaFallback(STATE_DIR, int(cfg("META_FALLBACK_MAX_CALLS", "30")))
# ADR 0006/0010: Guides live here; a Stack guide is injected by language and never
# loaded by name. `split` joins the allowlist with Sub-tickets (ADR 0012).
GUIDES_DIR = Path(os.environ.get("FAMILIAR_GUIDES") or ENV.get("FAMILIAR_GUIDES")
                  or str(_DEFAULT_GUIDES)).expanduser()
# LAG-1292: the shared dev rules live with the other Guardrails in Heim/guardrails/dev.md.
GUARDRAILS_DIR = Path(cfg("AGENT_GUARDRAILS", str(_DEFAULT_AGENT_GUARDRAILS))).expanduser()
RULES_PATH = GUARDRAILS_DIR / "dev.md"
GUIDES = {g.strip() for g in cfg("GUIDES", "tdd,debug,heim,split").split(",") if g.strip()}
ALLOWED_ACTOR_IDS = {a.strip() for a in cfg("ALLOWED_ACTOR_IDS").split(",") if a.strip()}
# LAG-1289: an Errand reads the same kinds.yaml, resolver and guardrails as Nightly.
KINDSLIB_PATH = Path(cfg("FAMILIAR_KINDSLIB", str(_DEFAULT_KINDSLIB))).expanduser()
KINDS_PATH = Path(cfg("FAMILIAR_KINDS", str(_DEFAULT_KINDS))).expanduser()
TOOL_SERVER_PATH = Path(cfg("FAMILIAR_TOOL_SERVER", str(_DEFAULT_TOOL_SERVER))).expanduser()
MCP_CLIENT_PATH = Path(cfg("FAMILIAR_MCP_CLIENT", str(_DEFAULT_MCP_CLIENT))).expanduser()
GATES_PATH = Path(cfg("FAMILIAR_GATES", str(_DEFAULT_GATES))).expanduser()
# Comment markers and model signals come from the shared resolver; these are fallbacks.
CLAIM_MARKER = "<!-- agent:claim -->"
RESULT_MARKER = "<!-- agent:result -->"
NEEDS_INFO_MARKER = "<!-- agent:needs-info -->"
DONE_LABEL = "agent:done"
NEEDS_INFO_LABEL = "needs-info"
NEEDS_INFO_SIGNAL = "NIGHTLY_NEEDS_INFO:"
DOCUMENT_SIGNAL = "NIGHTLY_DOCUMENT:"
LINEAR_PROGRESS_STATE = "In Progress"
LINEAR_TODO_STATE = "Todo"
MAX_STEPS = int(cfg("MAX_STEPS", "150"))
TURN_TIMEOUT = int(cfg("TURN_TIMEOUT", "7200"))
CMD_TIMEOUT = int(cfg("CMD_TIMEOUT", "300"))
SETUP_TIMEOUT = int(cfg("SETUP_TIMEOUT", "600"))
# ADR 0005: compact when the prompt reaches min(COMPACT_AT, 70% of num_ctx).
COMPACT_AT = int(cfg("COMPACT_AT", "200000"))
MAX_COMPACTIONS = int(cfg("MAX_COMPACTIONS", "3"))
KEEP_TOOL_RESULTS = 6
# ADR 0007/0012: Familiar splits a Ticket at most once, into at most five Sub-tickets.
MAX_SUB_TICKETS = 5
# Parent Ticket ids that an allowlisted actor delegated; Familiar's own delegation
# passes the actor gate only for these parents (ADR 0007).
APPROVALS_PATH = STATE_DIR / "approved-parents.json"
# ADR 0011: the model writes the summary; the shape is fixed so Assumptions survive.
SUMMARY_SECTIONS = ("## Done", "## Current state", "## Next", "## Assumptions", "## Files touched")
SUMMARY_REQUEST = """Summarize this run so a fresh context can continue it without the earlier messages.
Write exactly these five sections, with these exact headings, and nothing before them:
## Done
## Current state
## Next
## Assumptions
## Files touched

In Done, list what was actually completed. In Current state, give the branch, the last
check result and anything half-done. In Next, give the immediate next actions. In
Assumptions, list every decision recorded with record_assumption, or "none". In Files
touched, list the paths changed. Do not call tools."""
SHELL_BIN = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"
# Language detection, dependency setup and worktree ignores live in stack.py, shared with
# the Scripts in bin/ that start_work runs (ADR 0009).


# ---------- registry (shared with Nightly) ----------

def load_registry(path=None):
    """Load the shared Registry. The model never sees or edits it: gates live here."""
    p = Path(path or REGISTRY_PATH)
    if not p.exists():
        return {}
    repos = tomllib.loads(p.read_text()).get("repos", {})
    for r in repos.values():
        r["path"] = str(Path(r["path"]).expanduser())
        r["protected"] = list(dict.fromkeys(DEFAULT_PROTECTED + r.get("protected", [])))
    return repos


REGISTRY = load_registry()


# ---------- the shared kinds resolver (LAG-1289, ADR 0002) ----------

_kindslib = {"value": None}


def load_kindslib():
    """Load Heim/agents/kindslib.py by path, exactly as Nightly does.

    The module registers itself in sys.modules before exec because dataclasses
    looks up the defining module while the file runs (Python 3.11).
    """
    if _kindslib["value"] is not None:
        return _kindslib["value"]
    path = KINDSLIB_PATH
    if not path.is_file():
        raise RuntimeError(f"shared kinds resolver not found: {path}")
    spec = importlib.util.spec_from_file_location("heim_kindslib", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load the shared kinds resolver: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    _kindslib["value"] = module
    return module


def load_kinds():
    """The shared kinds.yaml, validated; an invalid file raises KindsError."""
    return load_kindslib().Kinds.from_file(KINDS_PATH)


# ---------- the shared tool server (LAG-1290, ADR 0003) ----------

_mcp_client = {"value": None}


def load_mcp_client():
    """Load Heim/agents/tools/mcp_client.py by path, like the shared resolver."""
    if _mcp_client["value"] is not None:
        return _mcp_client["value"]
    path = MCP_CLIENT_PATH
    if not path.is_file():
        raise RuntimeError(f"shared MCP client not found: {path}")
    spec = importlib.util.spec_from_file_location("heim_mcp_client", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load the shared MCP client: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    _mcp_client["value"] = module
    return module


def tool_server_env():
    """The tool server inherits this env; the Linear token stays in memory only."""
    env = {key: os.environ[key] for key in ("PATH", "LANG") if key in os.environ}
    if OLLAMA_API_KEY:
        env["OLLAMA_API_KEY"] = OLLAMA_API_KEY
    if token_state.get("access"):
        env["LINEAR_ACCESS_TOKEN"] = token_state["access"]
    return env


def open_tool_client(plan):
    """One MCP server for this Errand, fixed to its issue and Gates."""
    mcp = load_mcp_client()
    argv = [sys.executable, str(TOOL_SERVER_PATH),
            "--issue", plan.issue.get("id") or "",
            "--identifier", plan.identifier,
            "--gates", str(GATES_PATH),
            "--linear-url", LINEAR_API]
    argv += plan.server_args("familiar")
    client = mcp.MCPClient(argv, env=tool_server_env(), log=log)
    client.start()
    return client


def ollama_tool_specs(tools):
    """MCP tool listings as Ollama function specs; each description is the instruction."""
    return [{"type": "function", "function": {
        "name": tool.get("name", ""),
        "description": tool.get("description", ""),
        "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}}}}
        for tool in tools]


def label_names(issue):
    return {node.get("name") for node in
            ((issue.get("labels") or {}).get("nodes") or [])}


def has_kind_label(issue):
    """True when the issue carries a non-dev, non-done `agent:<kind>` label."""
    return any(name.startswith("agent:") and name != DONE_LABEL
               and name != READY_LABEL for name in label_names(issue))


# ADR 0010 (M3): a cheap model gets six Guardrails and three questions, no more.
GUARDRAILS = [
    "Stay in scope: change only what the Ticket asks; no drive-by refactors.",
    "Never weaken, skip or delete a test to make a check pass.",
    "Never invent a result: read the output and report what actually happened.",
    "Never decide silently: record every unasked decision with record_assumption.",
    "Call ask_user only for the three cases below; everything else is your decision.",
    "Keep the diff small. If the work is too large, split it with create_sub_ticket.",
]
ASK_USER_CASES = [
    "the Ticket contradicts itself or the code",
    "access or a secret is missing",
    "the change would alter public behavior the Ticket did not ask for",
]
SYSTEM_PROMPT = f"""You are Familiar, an AI developer working inside Linear for Alex. Alex gives you a Ticket and walks away. Work alone to a draft PR, a [WIP] PR, or one of the three questions below.

How to work:
1. The server usually starts the work copy. If its message says "Work copy ready", do not call start_work. Follow the repo rules in that message and the Stack guide in this prompt.
2. Explore with list_files, search, read_file. Edit with replace_in_file (preferred) or write_file.
3. Run run_checks after every edit; fix the cause. Then show_diff and review the whole change.
4. If the work will not fit the repo's line limit, call create_sub_ticket once per slice (see the split guide) instead of opening a PR.
5. Otherwise call open_pull_request with a title and a body with exactly these sections:
   ## What changed
   ## Why
   ## How Familiar tested it
   The server adds ## Assumptions from what you recorded.
6. Call finish with a short summary and the PR link.

Guardrails:
{chr(10).join(f"{i}. {g}" for i, g in enumerate(GUARDRAILS, 1))}

Ask with ask_user only when {ASK_USER_CASES[0]}, {ASK_USER_CASES[1]}, or {ASK_USER_CASES[2]}. It posts the question in Linear and ends the run until Alex replies.

Dependencies: add one only when the work needs it; justify it in the PR body.
Guides: load_guide has "tdd", "debug", "heim" and "split"; follow tdd when tests are possible.

Never work on main. open_pull_request is the only way to publish; you cannot push or merge. If you cannot finish, call finish: the server opens a [WIP] draft PR with your progress notes, or lists the Sub-tickets you split into."""


def system_prompt(state=None):
    """Build the system prompt; a started run also carries its language's Stack guide."""
    repos = "\n".join(f"- {n}: {r.get('github', '')}" for n, r in sorted(REGISTRY.items())) or "- (none)"
    rules = RULES_PATH.read_text().strip() if RULES_PATH.exists() else ""
    text = f"{SYSTEM_PROMPT}\n\nRepos you may work on:\n{repos}"
    if rules:
        text += f"\n\n## Dev rules (Heim/guardrails/dev.md)\n{rules}"
    state = state or {}
    if state.get("stack_guide"):
        text += f"\n\n## Stack guide ({state.get('stack')}) - follow it\n{state['stack_guide']}"
    return text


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


# ---------- approved parents (ADR 0007) ----------

approvals_lock = threading.RLock()


def approved_parents():
    """Issue ids an allowlisted actor delegated; Familiar may split only these."""
    with approvals_lock:
        try:
            return set(json.loads(APPROVALS_PATH.read_text()) or [])
        except (OSError, json.JSONDecodeError, TypeError):
            return set()


def approve_parent(issue_id, identifier=""):
    """Persist that an allowlisted actor delegated this Ticket. Return False when unwritable.

    The caller must not delegate unless this returns True: a session that starts
    without the approval on disk is refused by the actor gate. The write is atomic
    (tmp + replace) because the delegated session can read the file immediately.
    """
    keys = {k for k in (issue_id, identifier) if k}
    if not keys:
        return False
    with approvals_lock:
        ids = approved_parents()
        if keys <= ids:
            return True
        ids |= keys
        tmp = APPROVALS_PATH.with_name(f".{APPROVALS_PATH.name}.{os.getpid()}.tmp")
        try:
            APPROVALS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(sorted(ids)))
            os.replace(tmp, APPROVALS_PATH)
            return True
        except OSError as e:
            log(f"could not persist approved parent {identifier or issue_id}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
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


def post_action(sid, action, parameter, result=None, post=None):
    content = {"type": "action", "action": action, "parameter": clip(parameter, 300)}
    if result is not None:
        content["result"] = clip(result, 1500)
    (post or post_activity)(sid, content)


# ---------- start gates + router ----------

ISSUE_Q = """query($id: String!) { issue(id: $id) {
  identifier labels { nodes { name } } project { slugId name } } }"""
# ADR 0007/0012: splitting reads limits from Linear and creates one Sub-ticket.
PARENT_Q = """query($id: String!) { issue(id: $id) { id parent { id identifier } } }"""
SUBTICKET_Q = """query($id: String!) { issue(id: $id) {
  id identifier
  team { id labels(first: 100) { nodes { id name } } }
  project { id }
  parent { id identifier }
  children(first: 50) { nodes { id title identifier url } } } }"""
ISSUE_CREATE_M = """mutation($input: IssueCreateInput!) { issueCreate(input: $input) {
  success issue { id identifier url } } }"""
# ADR 0007 verified that issueUpdate(delegateId) starts the session; create first, then delegate.
ISSUE_UPDATE_M = """mutation($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success } }"""
LABEL_CREATE_M = """mutation($input: IssueLabelCreateInput!) { issueLabelCreate(input: $input) {
  success issueLabel { id } } }"""
# LAG-1289: one read for the Errand start gate. LAG-1290: the writes go through
# the shared tool server, so only the state updates below still use this client.
ERRAND_ISSUE_Q = """query($id: String!) { issue(id: $id) {
  id identifier title description url
  state { type name }
  labels { nodes { id name } }
  delegate { id name }
  team { id
    labels(first: 100) { nodes { id name } }
    states(first: 100) { nodes { id name } } } } }"""


def actor_id(event):
    """Best-effort id of the user who started the session. Confirm the field on a real payload."""
    s = event.get("agentSession") or {}
    return (s.get("creator") or {}).get("id") or s.get("creatorId") or ""


def start_gate_and_route(issue_ref):
    """Return (repo, refusal). A refusal stops the run before any work starts."""
    issue = (linear_gql(ISSUE_Q, {"id": issue_ref}) or {}).get("issue") or {}
    labels = {n["name"] for n in (issue.get("labels") or {}).get("nodes", [])}
    held = labels.intersection({DONE_LABEL, NEEDS_INFO_LABEL, "ready-for-human", "wontfix"})
    if held:
        return None, f"I did not start. This issue has {sorted(held)[0]}."
    if READY_LABEL not in labels:
        return None, (f"I did not start. Add the label `{READY_LABEL}` when the issue is "
                      "ready, then mention me again.")
    for lab in sorted(labels):
        if lab.startswith(REPO_LABEL_PREFIX):
            name = lab[len(REPO_LABEL_PREFIX):]
            if name in REGISTRY:
                return name, None
            return None, f"Label `{lab}` names a repo that is not in the Registry. I did not start."
    slug = (issue.get("project") or {}).get("slugId")
    hits = [n for n, r in REGISTRY.items() if slug and slug in r.get("linear_projects", [])]
    if len(hits) == 1:
        return hits[0], None
    known = ", ".join(sorted(REGISTRY)) or "none"
    return None, ("I did not start: I could not pick a repo. Add a `repo:<name>` label "
                  f"(known: {known}) or put the issue in a Linear project mapped in the Registry, "
                  "then mention me again.")


# ---------- Errands (LAG-1289): one Kind, one read-only call, one Result comment ----------

@dataclass
class ErrandOutcome:
    ticket: str
    kind: str
    status: str                 # done | needs-info | error
    reason: str = ""
    title: str = ""
    url: str = ""


def errand_chat(messages, tools=None, *, timeout=900):
    """The model seam for an Errand: one call with the shared server's tools."""
    return ollama_chat(messages, tools or [], timeout=timeout)


def build_errand_prompt(plan, guardrails, kind=None):
    """The instruction for one Kind of an Errand: guardrails, Blocks, issue, shape."""
    kinds = [kind] if kind is not None else [k for k in plan.kinds if not k.is_dev]
    parts = ["""You are Familiar, Alex's on-demand agent. Work this Errand for information.
There is no repo and no code: do not write files, run shell commands or change anything.
Never send, publish, contact anyone, spend money or write secrets.

You have tools from the shared Heim tool server. Each tool's description is its
instruction. Use web_search and web_fetch for facts that may have changed, and
give every source its URL and date. The server fixes which issue you work and
enforces the Gates, so a refused call is a rule, not a prompt to work around.
Do not post comments or labels yourself: reply with the Result comment body and
Familiar posts it through the server."""]
    if guardrails:
        parts.append("## Guardrails (Heim/guardrails)\n" + guardrails)
    for work in kinds:
        section = [f"## Kind {work.label}"]
        if work.description:
            section.append(work.description)
        if work.refs:
            section.append("Refs (open only if you need them): " + ", ".join(work.refs))
        section += [block.render() for block in work.blocks]
        parts.append("\n".join(section))
    if plan.note:
        parts.append("## Issue brief note\n" + plan.note)
    parts.append(f"## Issue {plan.identifier}: {plan.title}\n\n"
                 + (clip(plan.description, 20000) or "(the issue has no description)"))
    stop_rules = [("confidence below 0.6" if name == "confidence_below_0_6"
                   else name.replace("_", " ")) for name in plan.stop_and_ask]
    if stop_rules:
        parts.append("""## Stop and ask
Stop and ask instead of answering when: %s.
- A recipe Block with a missing input never guesses: ask the exact questions.
- An outcome or explore Block does a cheap first pass, then asks for what is
  still missing.

To ask, put %s on its own first line, then the comment body: the exact
questions (and, for outcome/explore, what the first pass found).""" % (
            "; ".join(stop_rules), NEEDS_INFO_SIGNAL))
    opening = next((block.start_with for work in kinds for block in work.blocks
                    if block.start_with), "")
    if opening:
        lead = (f'Begin the comment with "{opening}" as its first line, then '
                "your choice on the same line, then this shape:\n\n")
        closing = ("no preamble beyond that opening line, no title above "
                   "the verdict.")
    else:
        lead = ""
        closing = "no preamble, no title above the verdict."
    parts.append("""## Output
%sPost exactly one Result comment in this shape:

**Verdict:** one line with the bottom line.
- 3 to 5 bullets with the facts that matter to Alex.
- Each source carries its date inline, e.g. "(2026-03-14, example.com)".
- **Gaps / assumptions:** exactly 2 items.

If the full answer is longer than that shape, keep the comment short and put the
long Markdown after a line containing only %s; Familiar adds it to a Linear
Document and links it from the comment.

Reply with the comment body only: %s""" % (lead, DOCUMENT_SIGNAL, closing))
    return "\n\n".join(parts)


def parse_errand_output(text):
    """Split a model answer into (comment body, long document, needs-info)."""
    body_lines, document_lines = [], []
    needs_info, in_document = False, False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not in_document and stripped.startswith(DOCUMENT_SIGNAL):
            in_document = True
            rest = stripped[len(DOCUMENT_SIGNAL):].strip()
            if rest:
                document_lines.append(rest)
            continue
        if in_document:
            document_lines.append(line)
            continue
        if stripped.startswith(NEEDS_INFO_SIGNAL):
            needs_info = True
            rest = stripped[len(NEEDS_INFO_SIGNAL):].strip()
            if rest:
                body_lines.append(rest)
            continue
        body_lines.append(line)
    return ("\n".join(body_lines).strip(),
            "\n".join(document_lines).strip(), needs_info)


def _errand_sections(sections):
    """One section per Kind when there are several; the plain body when one."""
    if len(sections) == 1:
        return sections[0][1]
    return "\n\n".join(f"## {kind.label}\n\n{body}" for kind, body in sections)


class LinearTracker:
    """The Errand's state changes only (LAG-1290).

    Comments, labels and Documents go through the shared tool server, which
    enforces the Gates. The claim lock stays here: it is the agent's own move,
    never a tool the model can call.
    """

    def __init__(self, gql=None):
        self.gql = gql or linear_gql

    def _meta(self, issue):
        team = issue.get("team") or {}
        team_id = team.get("id")
        if not team_id:
            raise RuntimeError("the issue has no team")
        labels = {n.get("name"): n.get("id") for n in
                  ((team.get("labels") or {}).get("nodes") or [])}
        states = {n.get("name"): n.get("id") for n in
                  ((team.get("states") or {}).get("nodes") or [])}
        return team_id, labels, states

    def _update(self, issue_id, state_id=None, label_ids=None):
        inputs = {}
        if state_id:
            inputs["stateId"] = state_id
        if label_ids is not None:
            inputs["labelIds"] = label_ids
        if not inputs:
            return
        data = self.gql(ISSUE_UPDATE_M, {"id": issue_id, "input": inputs}) or {}
        if not (data.get("issueUpdate") or {}).get("success"):
            raise RuntimeError(f"Linear refused the update of {issue_id}")

    def _state(self, issue, name):
        _team_id, _labels, states = self._meta(issue)
        state_id = states.get(name)
        if not state_id:
            raise RuntimeError(f"Linear state {name!r} not found")
        self._update(issue["id"], state_id=state_id)

    def claim_state(self, issue):
        """Move an Errand to In Progress before any work (claim lock)."""
        self._state(issue, LINEAR_PROGRESS_STATE)

    def todo_state(self, issue):
        """Move an Errand back to Todo after questions."""
        self._state(issue, LINEAR_TODO_STATE)


class Errand:
    """One Errand: claim, tool-using model calls, one Result comment, agent:done."""

    def __init__(self, chat, tracker, guardrails_dir, tool_client=None,
                 claim_marker=CLAIM_MARKER, result_marker=RESULT_MARKER,
                 done_label=DONE_LABEL, needs_info_marker=NEEDS_INFO_MARKER,
                 needs_info_label=NEEDS_INFO_LABEL, log_fn=log):
        self.chat = chat
        self.tracker = tracker
        self.guardrails_dir = Path(guardrails_dir).expanduser()
        self.tool_client = tool_client
        self.claim_marker = claim_marker
        self.result_marker = result_marker
        self.done_label = done_label
        self.needs_info_marker = needs_info_marker
        self.needs_info_label = needs_info_label
        self.log = log_fn

    def guardrails(self, plan):
        parts = []
        for name in plan.guardrails:
            path = self.guardrails_dir / f"{name}.md"
            if not path.is_file():
                raise RuntimeError(
                    f"Guardrail {name}.md not found in {self.guardrails_dir}")
            parts.append(f"### {name}.md\n" + clip(path.read_text(errors="replace"), 8000))
        return "\n\n".join(parts)

    def _model_text(self, client, tools, prompt, plan):
        """One Kind of work: the model may call the server's tools, then answer."""
        messages = [{"role": "user", "content": prompt}]
        turns = max(1, int(plan.budget.get("max_turns") or 12))
        deadline = time.monotonic() + 60 * plan.budget.get("timeout_min", 20)
        for _ in range(turns):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Errand time budget exhausted")
            if self.chat is errand_chat:
                msg = self.chat(messages, tools, timeout=min(remaining, 900))
            else:
                msg = self.chat(messages, tools)
            if isinstance(msg, str):
                msg = {"content": msg}
            calls = msg.get("tool_calls") or []
            text = (msg.get("content") or "").strip()
            assistant = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                assistant["tool_calls"] = calls
            messages.append(assistant)
            if not calls:
                return text
            for call in calls:
                function = call.get("function") or {}
                name = function.get("name") or ""
                args = function.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                try:
                    if name not in ("web_search", "web_fetch"):
                        raise RuntimeError("Only read-only web tools are available to the model")
                    result = client.call_tool(name, args)
                except Exception as e:          # a refusal is feedback, not a crash
                    result = f"Refused or failed: {e}"
                messages.append({"role": "tool", "tool_name": name,
                                 "content": clip(result, 30000)})
        raise RuntimeError("Errand turn budget exhausted before a final answer")

    def _fail(self, outcome, reason):
        outcome.reason = reason
        self.log(f"errand {outcome.ticket}: {reason}")
        return outcome

    def run(self, plan):
        kinds = [kind for kind in plan.kinds if not kind.is_dev]
        label = ", ".join(kind.label for kind in kinds) or ", ".join(plan.kind_labels)
        outcome = ErrandOutcome(plan.identifier, label, "error",
                                title=plan.title, url=plan.url)
        try:
            guardrails = self.guardrails(plan)
        except RuntimeError as e:
            return self._fail(outcome, str(e))
        client = self.tool_client
        own_client = client is None
        try:
            if client is None:
                try:
                    client = open_tool_client(plan)
                except Exception as e:
                    return self._fail(outcome, f"could not open the tool server: {e}")
            try:
                tools = ollama_tool_specs([t for t in client.list_tools()
                                           if t["name"] in ("web_search", "web_fetch")])
                self.tracker.claim_state(plan.issue)
                client.call_tool("linear_comment", {
                    "body": f"{self.claim_marker}\n"
                            f"Familiar is working this Errand as {label}."})
            except Exception as e:
                return self._fail(outcome, f"could not claim the issue: {e}")
            sections, documents, questions = [], [], []
            for kind in kinds:                   # Queue order, one call per Kind
                prompt = build_errand_prompt(plan, guardrails, kind)
                try:
                    text = self._model_text(client, tools, prompt, plan)
                except Exception as e:
                    return self._fail(outcome, f"the model failed: {e}")
                body, document, needs_info = parse_errand_output(text)
                if needs_info:
                    if not body:
                        return self._fail(
                            outcome,
                            "the model asked for information but asked no questions")
                    questions.append((kind, body))
                    break
                if not body:
                    return self._fail(outcome, "the model returned no Result comment")
                sections.append((kind, body))
                if document:
                    documents.append((kind, document))

            if questions:
                body = _errand_sections(list(sections) + questions)
                try:
                    client.call_tool("linear_comment", {
                        "body": f"{self.needs_info_marker}\n{body}"})
                    client.call_tool("linear_label_add", {
                        "label": self.needs_info_label})
                    self.tracker.todo_state(plan.issue)
                except Exception as e:
                    return self._fail(outcome, f"could not post the questions: {e}")
                outcome.status = "needs-info"
                outcome.reason = "questions posted"
                return outcome
            if not sections:
                return self._fail(outcome, "the model returned no Result comment")

            body = _errand_sections(sections)
            if documents:
                title = clip(f"{plan.identifier}: {plan.title} - long output", 200)
                content = "\n\n".join(f"## {kind.label}\n\n{text}"
                                      for kind, text in documents)
                try:
                    url = client.call_tool("linear_document", {
                        "title": title, "content": content})
                except Exception as e:
                    return self._fail(
                        outcome, f"could not create the Linear Document: {e}")
                body += f"\n\nLong output: [{title}]({url})"
            try:
                client.call_tool("result_comment", {"body": body})
                # Release the claim only after the finish label is in place.
                self.tracker.todo_state(plan.issue)
            except Exception as e:
                return self._fail(
                    outcome, f"could not post the Result comment: {e}")
            outcome.status = "done"
            return outcome
        finally:
            if own_client and client is not None:
                client.close()


def errand_issue(issue_ref):
    """The issue fields the shared resolver reads, from one Linear query."""
    return (linear_gql(ERRAND_ISSUE_Q, {"id": issue_ref}) or {}).get("issue") or {}


def errand_refusal(skip):
    """A short reason a delegated Errand did not start."""
    if skip == f"has {DONE_LABEL}":
        return (f"I did not start: this issue has `{DONE_LABEL}`. "
                "Remove that label to run the Errand again.")
    if skip == "not delegated to Familiar":
        return "I did not start: Errands run only when the issue is delegated to me."
    return f"I did not start: {skip}."


def start_errand(sid, issue_ref, post=None, chat=None, tool_client=None):
    """Handle a non-dev Kind label. Return True when handled, None for a dev Ticket."""
    post = post or post_activity
    try:
        issue = errand_issue(issue_ref)
    except Exception:
        traceback.print_exc()
        post(sid, {"type": "error", "body": "Could not verify the issue or delegation."})
        return True
    if not has_kind_label(issue) and READY_LABEL not in label_names(issue):
        return None
    delegate = (issue.get("delegate") or {}).get("id")
    if not delegate or delegate != familiar_user_id():
        post(sid, {"type": "response", "body": "I only work issues delegated to Familiar."})
        return True
    try:
        kinds = load_kinds()
        resolution = kinds.resolve(issue, agent="familiar")
    except Exception as e:
        traceback.print_exc()
        post(sid, {"type": "error",
                   "body": f"I could not read the shared kinds config: {clip(str(e), 500)}. "
                           "I did not start."})
        return True
    if resolution.ok and not resolution.plan.is_dev:
        run_errand(sid, resolution.plan, post=post, chat=chat,
                   tool_client=tool_client)
        return True
    if resolution.ok:
        return None                          # a dev Ticket keeps the dev flow
    post(sid, {"type": "response", "body": errand_refusal(resolution.skip)})
    return True


def run_errand(sid, plan, post=None, chat=None, tool_client=None):
    """Run one Errand and tell the Linear session how it ended."""
    post = post or post_activity
    try:
        errand = Errand(chat or errand_chat, LinearTracker(), GUARDRAILS_DIR,
                        tool_client=tool_client,
                        log_fn=lambda *a: log(f"session {sid[:8]}:", *a))
        outcome = errand.run(plan)
    except Exception as e:
        traceback.print_exc()
        post(sid, {"type": "error", "body": f"Errand failed: {e}"})
        return None
    if outcome.status == "done":
        body = ("Errand done: one Result comment posted and "
                f"`{errand.done_label}` added.")
    elif outcome.status == "needs-info":
        body = ("I need answers before I can finish: I posted the questions and "
                f"added `{errand.needs_info_label}`.")
    else:
        body = f"I could not finish the Errand: {outcome.reason}"
    post(sid, {"type": "error" if outcome.status == "error" else "response",
               "body": body})
    return outcome


# ---------- Ollama ----------

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def ollama_chat(messages, tools, *, timeout=900):
    # The only retry is an inference call; tools are executed afterwards by the
    # existing loop. Never replay a tool or change its permissions.
    deadline = time.monotonic() + timeout
    headers = {"Authorization": f"Bearer {OLLAMA_API_KEY}"} if OLLAMA_API_KEY else {}
    try:
        status, data = http_json(f"{OLLAMA_URL}/api/chat", {
            "model": OLLAMA_MODEL, "messages": messages, "tools": tools,
            "stream": False, "think": False, "options": {"num_ctx": OLLAMA_NUM_CTX},
        }, headers, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        status, data = 503, {"error": "Ollama transport unavailable"}
    if status != 200:
        remaining = deadline - time.monotonic()
        if (META_FALLBACK_ENABLED and remaining > 0
                and status in (408, 429, 500, 502, 503, 504)):
            log(f"model failover: Ollama HTTP {status} -> Meta")
            return META_FALLBACK.chat(messages, tools, timeout=remaining)
        raise RuntimeError(f"Ollama error ({status}): {data.get('error', data)}")
    msg = data.get("message") or {}
    msg["content"] = THINK_RE.sub("", msg.get("content") or "").strip()
    # ADR 0011: Compaction triggers on the prompt token count the provider reports.
    msg["prompt_eval_count"] = int(data.get("prompt_eval_count") or 0)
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
               "LINEAR_ACCESS_TOKEN", "LINEAR_REFRESH_TOKEN", "OLLAMA_API_KEY", "META_API_KEY", "FAMILIAR_ENV"}


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in SECRET_KEYS}


def sh(args, cwd, timeout=120, env=None):
    full_env = clean_env()
    full_env.update(env or {})
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=full_env)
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


def touch_file(state, rel):
    """Remember an edited path for compaction and the WIP PR body."""
    files = state.setdefault("files_touched", [])
    rel = str(rel)
    if rel not in files:
        files.append(rel)


def record_action(state, name, param, result):
    """Keep a short log of what the run did; compaction and WIP notes read it."""
    actions = state.setdefault("actions", [])
    actions.append({"tool": name, "param": clip(param or "", 120), "outcome": clip(result or "", 160)})
    del actions[:-60]


# ---------- stack: language, dependencies, guide ----------

SCRIPTS_DIR = HERE / "bin"


def run_script(name, *args, timeout=None):
    """Run one Script from bin/ with the server's Python; return (exit code, output).

    The outer timeout is generous because setup-worktree enforces SETUP_TIMEOUT per step;
    it is only a guard against a hung Script.
    """
    return sh([sys.executable, str(SCRIPTS_DIR / name), *args], HERE,
              timeout=SETUP_TIMEOUT * 4 + 60 if timeout is None else timeout)


def load_guide_text(name):
    """Read one Familiar Guide from guides/<name>.md; empty when missing."""
    p = GUIDES_DIR / f"{name}.md"
    return p.read_text(errors="replace") if p.is_file() else ""


def load_stack_guide(name):
    return load_guide_text(name) if name in stack.STACK_GUIDES else ""


def stack_env(state):
    """Extra environment for commands in the work copy: its tool bins and quiet output."""
    wt = Path(state["worktree"])
    bins = [wt / ".venv" / "bin", wt / "venv" / "bin", wt / "node_modules" / ".bin"]
    present = [str(b) for b in bins if b.is_dir()]
    env = {"NO_COLOR": "1", "TERM": "dumb"}
    if present:
        env["PATH"] = os.pathsep.join(present + [os.environ.get("PATH", "")])
    return env


def refresh_system_prompt(state):
    """Replace the system message once the Stack guide is known; compaction keeps it."""
    for message in state.get("messages") or []:
        if message.get("role") == "system":
            message["content"] = system_prompt(state)
            return


def setup_report_text(report):
    """Short human summary of setup-worktree's JSON for Linear and the model."""
    steps = report.get("steps") or []
    if not steps:
        return report.get("error") or f"{report.get('stack') or 'stack'}: nothing to install."
    lines = []
    for step in steps:
        head = f"[{'PASS' if step.get('ok') else 'FAIL'}] {step.get('label', 'step')}"
        lines.append(head if step.get("ok") else f"{head}\n{clip(step.get('output') or '', 1200)}")
    return "\n".join(lines)


def prepare_stack(state):
    """M2: run bin/detect-stack, then bin/setup-worktree, and inject the Stack guide."""
    root = Path(state["worktree"])
    state["stack"], state["stack_guide"], state["stack_ok"] = None, "", True
    code, out = run_script("detect-stack", str(root))
    try:
        detected = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        detected = {}
    stack_name = detected.get("stack") if isinstance(detected, dict) else None
    if not stack_name:
        summary = ("Stack detection failed: " + clip(out, 800) if code != 0 else
                   "No language marker (go.mod, pyproject.toml/requirements.txt, package.json): "
                   "no Stack guide and no dependency setup.")
        state["stack_setup"] = summary
        refresh_system_prompt(state)
        return summary
    state["stack"] = stack_name
    state["stack_guide"] = clip(load_stack_guide(stack_name), 8000)
    custom = REGISTRY.get(state.get("repo", ""), {}).get("setup")
    if custom is False:
        summary = f"{stack_name}: setup skipped (setup = false in the Registry)."
    else:
        args = ["--stack", stack_name, "--timeout", str(SETUP_TIMEOUT)]
        if isinstance(custom, str) and custom.strip():
            args += ["--command", custom]
        code, out = run_script("setup-worktree", str(root), *args)
        try:
            report = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            report = {}
        state["stack_ok"] = code == 0 and bool(report.get("ok"))
        summary = setup_report_text(report or {"error": clip(out, 800), "stack": stack_name})
        if not state["stack_ok"]:
            summary += ("\nSetup failed. Fix the cause with run_command, or record an assumption "
                        "and continue with what is available.")
            state["stack_guide"] = ("Setup note: the dependency install did not complete. "
                                    "Verify the toolchain before trusting a check.\n\n"
                                    + state["stack_guide"])
    state["stack_setup"] = summary
    refresh_system_prompt(state)
    return summary


def branch_exists(src, branch):
    """True when the branch is in the local repo or on origin (after the fetch)."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        if sh(["git", "rev-parse", "--verify", "--quiet", ref], src)[0] == 0:
            return True
    return False


def free_branch(src, branch, limit=50):
    """D1 (ADR 0013): a rerun on the same issue gets familiar/<id>-<slug>-2, -3, ..."""
    if not branch_exists(src, branch):
        return branch, ""
    for n in range(2, limit + 1):
        if not branch_exists(src, f"{branch}-{n}"):
            return f"{branch}-{n}", f"-{n}"
    raise ValueError(f"no free branch name for {branch} after {limit} tries")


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
    branch, suffix = free_branch(src, f"familiar/{ident}-{slug(issue.get('title', ''))}".rstrip("-"))
    dest = WORK_ROOT / f"{ident}{suffix}-{repo}-{int(time.time())}"
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    code, out = sh(["git", "worktree", "add", "-b", branch, str(dest), base], src, timeout=120)
    if code != 0:
        return f"Could not create work copy: {out}"
    state.update(worktree=str(dest), repo=repo, branch=branch, base=base.split("/", 1)[-1],
                 src=str(src), checks_ok=False)
    stack.ensure_worktree_ignores(dest)
    setup = prepare_stack(state)
    limit = int(REGISTRY[repo].get("max_changed_lines", 400))
    msg = (f"Work copy ready for {repo} on new branch {branch} (from {base}). Paths are relative to its root.\n"
           f"PR size limit: {limit} changed lines. If the work will not fit, use create_sub_ticket "
           "(see the split guide) instead of one PR.")
    if state.get("stack"):
        msg += f"\n\nStack: {state['stack']} (guide injected into the system prompt)\n{clip(setup, 6000)}"
    rules = repo_rules(dest)
    return msg + (f"\n\nRepo rules - follow them:\n{rules}" if rules else "")


def need_worktree(state):
    if not state.get("worktree"):
        raise ValueError("Call start_work(repo) first.")


def after_edit(state):
    state["checks_ok"] = False
    state["checks_summary"] = "Checks have not run since the last edit."
    fmt = REGISTRY.get(state.get("repo", ""), {}).get("format")
    if fmt:
        try:
            sh([SHELL_BIN, "-lc", fmt], state["worktree"], timeout=120, env=stack_env(state))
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
    rel = str(p.relative_to(Path(state["worktree"]).resolve()))
    if is_protected(state, rel):
        return f"Blocked: {path} is a protected path for this repo. Record the assumption and work around it."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    touch_file(state, rel)
    after_edit(state)
    return f"Wrote {path} ({len(content)} chars)."


def tool_replace_in_file(state, path, old, new, **_):
    need_worktree(state)
    p = safe_path(state, path)
    if not p.is_file():
        return f"No such file: {path}"
    rel = str(p.relative_to(Path(state["worktree"]).resolve()))
    if is_protected(state, rel):
        return f"Blocked: {path} is a protected path for this repo. Record the assumption and work around it."
    text = p.read_text(errors="replace")
    n = text.count(old)
    if n != 1:
        return f"`old` must appear exactly once in {path}; found {n} times. Add more surrounding lines."
    p.write_text(text.replace(old, new, 1))
    touch_file(state, rel)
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
        code, out = sh([SHELL_BIN, "-lc", command], state["worktree"], timeout=CMD_TIMEOUT,
                       env=stack_env(state))
    except subprocess.TimeoutExpired:
        return f"Timed out after {CMD_TIMEOUT}s."
    return f"exit code {code}\n{clip(out, 8000)}"


def tool_run_checks(state, **_):
    need_worktree(state)
    checks = REGISTRY.get(state["repo"], {}).get("checks", {})
    if not checks:
        state["checks_ok"] = True
        state["checks_summary"] = "No checks are defined for this repo in the Registry."
        return "No checks defined for this repo in the Registry."
    lines, ok, failed = [], True, []
    for name, cmd in checks.items():
        try:
            code, out = sh([SHELL_BIN, "-lc", cmd], state["worktree"], timeout=CMD_TIMEOUT,
                           env=stack_env(state))
        except subprocess.TimeoutExpired:
            code, out = 124, f"timed out after {CMD_TIMEOUT}s"
        ok = ok and code == 0
        if code != 0:
            failed.append(name)
        head = f"[{'PASS' if code == 0 else 'FAIL'}] {name}: {cmd}"
        lines.append(head if code == 0 else f"{head}\n{clip(out, 3000)}")
    state["checks_ok"] = ok
    state["checks_summary"] = (("All checks passed: " + ", ".join(checks)) if ok
                               else ("Checks failing: " + ", ".join(failed)))
    return "\n".join(lines)


def tool_show_diff(state, **_):
    need_worktree(state)
    sh(["git", "add", "-N", "."], state["worktree"])
    _, out = sh(["git", "diff", "--stat", "-p"], state["worktree"])
    return clip(out, 12000) or "No changes."


def tool_load_guide(state, name, **_):
    # ADR 0010: only method Guides are loadable; Stack guides are injected, never loaded.
    if name not in GUIDES:
        return f"Unknown guide {name!r}. Known: {', '.join(sorted(GUIDES))}"
    text = load_guide_text(name)
    return clip(text, 8000) if text else f"Guide {name} is missing from {GUIDES_DIR}."


def tool_record_assumption(state, question, decision, **_):
    """M1: an unasked decision is recorded, never sent as a question."""
    state.setdefault("assumptions", []).append({"question": question, "decision": decision})
    return (f"Assumption recorded: {question} -> {decision}. "
            "It goes under Assumptions in the PR. Continue; do not wait for Alex.")


# ---------- sub-tickets (ADR 0007/0012) ----------

_viewer_id = {"value": ""}


def familiar_user_id():
    """Familiar's own Linear user id, used to delegate Sub-tickets to itself."""
    if not _viewer_id["value"]:
        try:
            viewer = (linear_gql("{ viewer { id } }") or {}).get("viewer") or {}
            _viewer_id["value"] = viewer.get("id") or ""
        except Exception:
            traceback.print_exc()
    return _viewer_id["value"]


def sub_ticket_label_ids(state, team):
    """Ids of the canonical ready label and repo:<name> for the team; create a missing label."""
    nodes = (team.get("labels") or {}).get("nodes") or []
    by_name = {n.get("name"): n.get("id") for n in nodes}
    wanted = [READY_LABEL]
    if state.get("repo"):
        wanted.append(f"{REPO_LABEL_PREFIX}{state['repo']}")
    ids = []
    for name in wanted:
        if by_name.get(name):
            ids.append(by_name[name])
            continue
        data = linear_gql(LABEL_CREATE_M, {"input": {"name": name, "teamId": team.get("id")}})
        label = (data.get("issueLabelCreate") or {}).get("issueLabel") or {}
        if not label.get("id"):
            raise RuntimeError(f"could not create the label {name!r}")
        ids.append(label["id"])
    return ids


def tool_create_sub_ticket(state, title, description, **_):
    """M5: create one Sub-ticket; the server owns every field except title and description."""
    if not state.get("worktree"):
        return "Call start_work(repo) first."
    title = (title or "").strip()
    description = (description or "").strip()
    if not title:
        return "A Sub-ticket needs a title."
    if not description:
        return ("A Sub-ticket needs a description with acceptance and files. "
                "Load the split guide with load_guide('split').")
    issue = state.get("issue") or {}
    ref = issue.get("id") or issue.get("identifier")
    if not ref:
        return "I do not know the parent Ticket id, so I cannot split it."
    try:
        found = (linear_gql(SUBTICKET_Q, {"id": ref}) or {}).get("issue") or {}
    except Exception as e:
        return f"Could not read the parent Ticket from Linear: {e}"
    if found.get("parent"):
        return ("Refused: this issue is already a Sub-ticket and cannot be split again; "
                "nesting is capped at one level. Finish its slice here or record an assumption.")
    children = (found.get("children") or {}).get("nodes") or []
    made_here = state.get("sub_tickets") or []
    if len(children) >= MAX_SUB_TICKETS or len(made_here) >= MAX_SUB_TICKETS:
        return (f"Refused: this Ticket already has {max(len(children), len(made_here))} Sub-tickets "
                f"(limit {MAX_SUB_TICKETS}). Finish the rest here or record an assumption.")
    if any((x.get("title") or "").strip().lower() == title.lower()
           for x in [*children, *made_here]):
        return (f"Refused: a Sub-ticket titled {title!r} already exists. Do not create it twice; "
                "split a different slice or finish.")
    team = found.get("team") or {}
    if not team.get("id"):
        return "Could not find this Ticket's team in Linear, so I cannot create a Sub-ticket."
    delegate = familiar_user_id()
    if not delegate:
        return "I do not know Familiar's Linear user id, so I cannot delegate a Sub-ticket."
    try:
        label_ids = sub_ticket_label_ids(state, team)
    except Exception as e:
        return f"Could not prepare the labels for a Sub-ticket: {e}"
    payload = {"title": title, "description": description, "teamId": team["id"],
               "parentId": found.get("id"), "labelIds": label_ids}
    project = (found.get("project") or {}).get("id")
    if project:
        payload["projectId"] = project
    try:
        result = (linear_gql(ISSUE_CREATE_M, {"input": payload}) or {}).get("issueCreate") or {}
    except Exception as e:
        return (f"Could not tell whether the Sub-ticket was created ({e}). You may retry the "
                "same title: an existing duplicate is refused, so a retry cannot create two.")
    created = result.get("issue") or {}
    if not result.get("success") or not created.get("identifier"):
        return "Linear refused the Sub-ticket; nothing was created."
    ticket = {"id": created.get("id"), "identifier": created.get("identifier"),
              "url": created.get("url", ""), "title": title, "delegated": False}
    state.setdefault("sub_tickets", []).append(ticket)
    # The approval must be on disk before the delegated session's webhook can arrive.
    if not approve_parent(found.get("id"), found.get("identifier", "")):
        return (f"Created Sub-ticket {created['identifier']} but could not save the split approval, "
                "so it was not delegated. Tell Alex; do not retry.")
    try:
        updated = linear_gql(ISSUE_UPDATE_M, {
            "id": created.get("id"), "input": {"delegateId": delegate}}) or {}
        if not (updated.get("issueUpdate") or {}).get("success"):
            return (f"Created Sub-ticket {created['identifier']} but Linear did not delegate it. "
                    "Record an assumption and tell Alex.")
    except Exception as e:
        return (f"Created Sub-ticket {created['identifier']} but delegation failed: {e}. "
                "Record an assumption and tell Alex.")
    ticket["delegated"] = True
    return (f"Created Sub-ticket {created['identifier']} {created.get('url', '')}. "
            f"It has {READY_LABEL}, repo:{state.get('repo', '')}, the project and is delegated to "
            "Familiar, so it starts as its own run. Do not do its work here; split the rest or finish.")


def changed_lines(state):
    """Stage everything, then return (changed line count, repo-relative paths)."""
    wt = state["worktree"]
    sh(["git", "add", "-A"], wt)
    _, stat = sh(["git", "diff", "--cached", "--shortstat", f"origin/{state['base']}"], wt)
    total = sum(int(n) for n in re.findall(r"(\d+) (?:insertion|deletion)", stat))
    _, names = sh(["git", "diff", "--cached", "--name-only", f"origin/{state['base']}"], wt)
    return total, [f for f in names.splitlines() if f]


def pr_gate(state):
    """Return a refusal string, or None when the PR may open. Limits come from the Registry."""
    r = REGISTRY.get(state["repo"], {})
    if r.get("checks") and not state.get("checks_ok"):
        return "Blocked: run_checks must pass after your last edit. Call run_checks and fix the failures."
    changed, names = changed_lines(state)
    limit = int(r.get("max_changed_lines", 400))
    if changed > limit:
        return (f"Blocked: {changed} changed lines (limit {limit}). Split the Ticket with "
                "create_sub_ticket into Sub-tickets (load_guide('split')); a WIP PR has the same limit.")
    bad = [f for f in names if is_protected(state, f)]
    if bad:
        return f"Blocked: protected paths changed: {', '.join(bad)}. Revert them; record an assumption if the change cannot be avoided."
    return None


PR_SECTIONS = [
    ("What changed", re.compile(r"^#+\s*what changed\s*$", re.I | re.M)),
    ("Why", re.compile(r"^#+\s*why\s*$", re.I | re.M)),
    ("How Familiar tested it", re.compile(r"^#+\s*how (familiar )?tested( it)?\s*$", re.I | re.M)),
]


def body_gate(body):
    """Every PR body has the same parts; the server adds Assumptions itself."""
    missing = [name for name, rx in PR_SECTIONS if not rx.search(body or "")]
    if not missing:
        return None
    return ("Blocked: the PR body needs these sections: " + ", ".join(missing) +
            ". Use exactly:\n## What changed\n...\n\n## Why\n...\n\n## How Familiar tested it\n...")


def assumptions_md(state):
    items = state.get("assumptions") or []
    if not items:
        return "None. Familiar made no unasked decisions during this run."
    return "\n".join(f"- **{a['question']}** -> {a['decision']}" for a in items)


def compose_pr_body(state, body, *, wip=False, progress=""):
    """Attach Assumptions and the footer to a model-written body (or a WIP body)."""
    issue = state.get("issue") or {}
    ident = issue.get("identifier", "")
    parts = [body.rstrip(), "", "## Assumptions", assumptions_md(state)]
    if progress:
        parts += ["", "## Progress notes", progress.rstrip()]
    note = ("Opened by Familiar (Linear agent) as a draft with unfinished work. "
            "Read the progress notes before merging.") if wip else \
           "Opened by Familiar (Linear agent) as a draft. Review before merging."
    parts += ["", "---", note]
    if ident:
        parts += ["", f"Fixes {ident}"]
    return "\n".join(parts)


def commit_as_familiar(wt, message):
    """Stage everything and commit with the Familiar author (D5: every commit, not only the first).

    Return (ok, output). A repo's own hooks can refuse the commit; callers must not push then.
    """
    sh(["git", "add", "-A"], wt)
    # D5: an email not tied to Alex's GitHub account, so commits show as Familiar.
    code, out = sh(["git", "commit", "-m", message, "--author", f"Familiar <{FAMILIAR_EMAIL}>"], wt)
    return code == 0 or "nothing to commit" in out, out


def wip_message(state, reason):
    """A WIP commit message that passes common commit-msg hooks (conventional type + issue id)."""
    ident = (state.get("issue") or {}).get("identifier", "")
    return f"chore(wip): {reason}" + (f"\n\nRefs {ident}" if ident else "")


def refused(out, wt):
    return f"the commit was refused, so nothing was pushed ({clip(out, 400)}). The work stays in the work copy {wt} on the Mac mini"


def branch_url(state):
    gh = REGISTRY.get(state.get("repo", ""), {}).get("github")
    return f"https://github.com/{gh}/tree/{state['branch']}" if gh else f"branch {state['branch']}"


def create_draft_pr(worktree, base, branch, title, body):
    """Create a draft PR. Return (url, error). Tests replace this function."""
    code, out = sh(["gh", "pr", "create", "--draft", "--base", base, "--head", branch,
                    "--title", title, "--body", body], worktree, timeout=120)
    if code != 0:
        return None, out
    return out.strip().splitlines()[-1], ""


def edit_draft_pr(worktree, url, title, body):
    """Replace the body of an existing draft PR (follow-up runs add assumptions)."""
    code, out = sh(["gh", "pr", "edit", url, "--title", title, "--body", body], worktree, timeout=120)
    return code == 0, out


def tool_open_pull_request(state, title, body, **_):
    need_worktree(state)
    refusal = body_gate(body) or pr_gate(state)
    if refusal:
        return refusal
    wt = state["worktree"]
    full_body = compose_pr_body(state, body)
    if state.get("pr_url"):
        ok, out = commit_as_familiar(wt, title)
        if not ok:
            return f"Commit refused, nothing pushed. Fix the cause and call open_pull_request again: {clip(out, 1500)}"
        code, out = sh(["git", "push", "origin", state["branch"]], wt, timeout=180)
        if code != 0:
            return f"Push failed: {out}"
        ok, err = edit_draft_pr(wt, state["pr_url"], title, full_body)
        return (f"Pushed new commits to the existing PR {state['pr_url']}" if ok
                else f"Pushed new commits, but could not update the PR body: {err}")
    ok, out = commit_as_familiar(wt, title)
    if not ok:
        return f"Commit refused, nothing pushed. Fix the cause and call open_pull_request again: {clip(out, 1500)}"
    code, ahead = sh(["git", "rev-list", "--count", f"origin/{state['base']}..HEAD"], wt)
    if code != 0 or ahead.strip() == "0":
        return "Nothing to publish: no changes compared with the base branch."
    code, out = sh(["git", "push", "-u", "origin", state["branch"]], wt, timeout=180)
    if code != 0:
        return f"Push failed: {out}"
    url, err = create_draft_pr(wt, state["base"], state["branch"], title, full_body)
    if not url:
        return f"Branch pushed, but PR creation failed: {err}"
    state["pr_url"] = url
    return f"Draft PR opened: {url}"


def wip_body_parts(state, reason, notes=""):
    """The three model sections for a WIP PR, plus progress notes."""
    wt, base = state["worktree"], state["base"]
    sh(["git", "add", "-A"], wt)
    _, stat = sh(["git", "diff", "--stat", f"origin/{base}"], wt)
    issue = state.get("issue") or {}
    checks = state.get("checks_summary") or "Checks have not run since the last edit."
    recent = "\n".join(f"- {a['tool']}({a['param']}) -> {a['outcome']}"
                       for a in (state.get("actions") or [])[-10:]) or "- (no tool calls recorded)"
    why = f"{issue.get('identifier', '')}: {issue.get('title', '')}"
    if notes.strip():
        why += f"\n\n{notes.strip()}"
    sections = (f"## What changed\n{stat.strip() or '(no file changed)'}\n\n"
                f"## Why\n{why}\n\n"
                f"## How Familiar tested it\n{checks}")
    progress = (f"Stopped because {reason}.\n\nRecent steps:\n{recent}\n\n"
                "Next: Alex reviews this draft; a reply on the Ticket continues the same "
                "work copy and this PR.")
    return sections, progress


def open_wip_pr(state, sections, progress, reason):
    """Commit and push what exists, then open a [WIP] draft PR. Return (url, error)."""
    if not state.get("worktree"):
        return None, "there is no work copy yet"
    wt, base = state["worktree"], state["base"]
    total, names = changed_lines(state)
    limit = int(REGISTRY.get(state.get("repo", ""), {}).get("max_changed_lines", 400))
    bad = [f for f in names if is_protected(state, f)]
    if bad:
        # ADR 0013: a pushed protected change (e.g. .github/) can run CI, so it stays local.
        return None, (f"protected paths changed ({', '.join(bad)}), so nothing was pushed. "
                      f"The work stays in the work copy {wt} on the Mac mini")
    if total > limit:
        # ADR 0013: over the limit, push the branch (no PR) so the work is never local-only.
        hint = "" if state.get("sub_tickets") else "; split it with create_sub_ticket"
        ok, out = commit_as_familiar(wt, wip_message(state, reason))
        if not ok:
            return None, f"the change is {total} lines, over the {limit}-line limit{hint}. {refused(out, wt)}"
        code, out = sh(["git", "push", "-u", "origin", state["branch"]], wt, timeout=180)
        where = (f"the branch is pushed without a PR: {branch_url(state)}" if code == 0
                 else f"the push failed too ({clip(out, 300)}); the work stays in {wt}")
        return None, f"the change is {total} lines, over the {limit}-line limit{hint}. {where}"
    if state.get("pr_url"):
        ok, out = commit_as_familiar(wt, wip_message(state, reason))
        if not ok:
            return None, refused(out, wt)
        code, out = sh(["git", "push", "origin", state["branch"]], wt, timeout=180)
        return (state["pr_url"], "") if code == 0 else (None, f"push failed: {out}")
    if not names:
        return None, "no file changed yet"
    ok, out = commit_as_familiar(wt, wip_message(state, reason))
    if not ok:
        return None, refused(out, wt)
    code, ahead = sh(["git", "rev-list", "--count", f"origin/{base}..HEAD"], wt)
    if code != 0 or ahead.strip() == "0":
        return None, "there are no commits to publish"
    code, out = sh(["git", "push", "-u", "origin", state["branch"]], wt, timeout=180)
    if code != 0:
        return None, f"push failed: {out}"
    issue = state.get("issue") or {}
    title = f"[WIP] {issue.get('identifier', '')}: {issue.get('title', '')}".strip()
    body = compose_pr_body(state, sections, wip=True, progress=progress)
    url, err = create_draft_pr(wt, base, state["branch"], title[:140], body)
    if not url:
        return None, f"PR creation failed: {err}"
    state["pr_url"] = url
    return url, ""


def open_wip(state, reason, notes=""):
    sections, progress = wip_body_parts(state, reason, notes)
    return open_wip_pr(state, sections, progress, reason)


TOOLS = {
    "start_work": (tool_start_work, "Create a work copy of a repo on a new branch; skip it when the server already did.",
                   {"repo": {"type": "string", "description": "Repo name from the system prompt list"}}),
    "list_files": (tool_list_files, "List tracked files under a folder of the work copy.",
                   {"path": {"type": "string", "description": "Folder relative to the work copy; default '.'"}}),
    "search": (tool_search, "Search tracked files with a regex (git grep).",
               {"pattern": {"type": "string", "description": "Extended regex for git grep"}}),
    "read_file": (tool_read_file, "Read a file with line numbers; 800 lines per call.",
                  {"path": {"type": "string", "description": "File relative to the work copy"},
                   "start_line": {"type": "integer", "description": "First line, 1-based"},
                   "end_line": {"type": "integer", "description": "Last line, inclusive"}}),
    "replace_in_file": (tool_replace_in_file, "Replace one exact block; `old` must appear exactly once.",
                        {"path": {"type": "string", "description": "File relative to the work copy"},
                         "old": {"type": "string", "description": "Exact text to replace; must occur once"},
                         "new": {"type": "string", "description": "Replacement text"}}),
    "write_file": (tool_write_file, "Create or fully overwrite a file.",
                   {"path": {"type": "string", "description": "File relative to the work copy"},
                    "content": {"type": "string", "description": "Full file content"}}),
    "run_checks": (tool_run_checks, "Run the repo's lint, type and test checks; required before a PR.", {}),
    "show_diff": (tool_show_diff, "Show the full change against the last commit.", {}),
    "run_command": (tool_run_command, "Run a shell command in the work copy; no push, no sudo.",
                    {"command": {"type": "string", "description": "Shell command; no push or sudo"}}),
    "open_pull_request": (tool_open_pull_request, "Commit, push and open a draft PR; call again to update it.",
                          {"title": {"type": "string", "description": "PR title"},
                           "body": {"type": "string",
                                    "description": "Sections: What changed, Why, How Familiar tested it"}}),
    "load_guide": (tool_load_guide, "Load an allowed how-to: tdd, debug, heim or split.",
                   {"name": {"type": "string", "description": "tdd, debug, heim or split"}}),
    "record_assumption": (tool_record_assumption, "Record an unasked decision for the PR; never stops the run.",
                          {"question": {"type": "string", "description": "Decision Alex would otherwise be asked"},
                           "decision": {"type": "string", "description": "What you decided"}}),
    "create_sub_ticket": (tool_create_sub_ticket,
                          "Split the Ticket: the server sets parent, labels, project and delegate.",
                          {"title": {"type": "string", "description": "Title of one slice"},
                           "description": {"type": "string",
                                           "description": "What, acceptance, files and order for the slice"}}),
    "ask_user": (None, "Ask one blocking question in Linear and stop for the reply.",
                 {"question": {"type": "string", "description": "What blocks you and what you need"}}),
    "finish": (None, "End with a summary; the server reports any Sub-tickets or PR.",
               {"summary": {"type": "string", "description": "Short result and PR link"}}),
}
REQUIRED = {"start_work": ["repo"], "search": ["pattern"], "read_file": ["path"], "write_file": ["path", "content"],
            "replace_in_file": ["path", "old", "new"], "run_command": ["command"], "load_guide": ["name"],
            "open_pull_request": ["title", "body"], "record_assumption": ["question", "decision"],
            "create_sub_ticket": ["title", "description"],
            "ask_user": ["question"], "finish": ["summary"]}
TOOL_SPECS = [{"type": "function", "function": {
    "name": name, "description": desc,
    "parameters": {"type": "object", "properties": props, "required": REQUIRED.get(name, [])}}}
    for name, (_, desc, props) in TOOLS.items()]

ACTION_LABEL = {"start_work": "Starting work", "list_files": "Listing files", "search": "Searching",
                "read_file": "Reading", "write_file": "Writing", "replace_in_file": "Editing",
                "run_checks": "Running checks", "show_diff": "Reviewing diff", "run_command": "Running",
                "open_pull_request": "Opening PR", "load_guide": "Reading guide",
                "record_assumption": "Recording assumption",
                "create_sub_ticket": "Creating sub-ticket"}
SHOW_RESULT = ("run_command", "run_checks", "open_pull_request", "start_work")


# ---------- agent loop ----------

def compact_at_tokens():
    """ADR 0005: min(COMPACT_AT, 70% of the model's context window)."""
    return min(COMPACT_AT, int(OLLAMA_NUM_CTX * 0.7))


def fallback_summary(state):
    """A factual summary from session state, used only when the model call fails."""
    actions = state.get("actions") or []
    done = "\n".join(f"- {a['tool']}({a['param']}) -> {a['outcome']}"
                     for a in actions[-20:]) or "- (nothing recorded)"
    files = state.get("files_touched") or []
    issue = state.get("issue") or {}
    return (
        f"## Done\n{done}\n\n"
        f"## Current state\n"
        f"- Ticket: {issue.get('identifier', '')} {issue.get('title', '')}\n"
        f"- Branch: {state.get('branch', '(none)')}\n"
        f"- Checks: {state.get('checks_summary') or 'not run since the last edit'}\n\n"
        f"## Next\nContinue the Ticket from this state. Run checks, then open_pull_request "
        f"when the work is done.\n\n"
        f"## Assumptions\n{assumptions_md(state)}\n\n"
        f"## Files touched\n"
        + ("\n".join(f"- {f}" for f in files) or "- (none)"))


def model_summary(chat, messages, state):
    """Ask the model for the fixed-shape summary; retry once when a section is missing.

    ADR 0011: a missing section is rejected once and asked for again; the second answer
    is accepted as is, so a stubborn model cannot loop the run. The deterministic
    fallback keeps the run alive when the model call itself fails.
    """
    request = [dict(m) for m in messages] + [{"role": "user", "content": SUMMARY_REQUEST}]
    summary = ""
    for attempt in (1, 2):
        try:
            msg = chat(request, [])
        except (RuntimeError, OSError, ValueError):
            traceback.print_exc()
            log("compaction summary call failed; using the state-based summary")
            return fallback_summary(state)
        summary = (msg.get("content") or "").strip()
        missing = [heading for heading in SUMMARY_SECTIONS if heading not in summary]
        if not missing:
            return summary
        if attempt == 1:
            log(f"compaction summary missing {', '.join(missing)}; asking again")
            request = request + [
                {"role": "assistant", "content": summary},
                {"role": "user", "content": (
                    f"Your summary is missing {', '.join(missing)}. Rewrite the whole "
                    "summary with all five headings exactly as listed.")},
            ]
    return summary or fallback_summary(state)


def compact_history(messages, state, step, chat):
    """Replace older loop history with one model-written, fixed-shape summary (ADR 0005).

    Keeps the system prompt (which carries the Stack guide), the Ticket, and the last
    KEEP_TOOL_RESULTS tool results in full. The summary shape is fixed: Done / Current
    state / Next / Assumptions / Files touched, because a free-form summary loses
    Assumptions (ADR 0011).
    """
    system = next((m for m in messages if m.get("role") == "system"), None)
    # Sessions saved before ADR 0005 have no ticket_message; their first user
    # message is the Ticket from new_session.
    ticket = state.get("ticket_message") or next(
        (m for m in messages if m.get("role") == "user"), None)
    tools = [m for m in messages if m.get("role") == "tool"][-KEEP_TOOL_RESULTS:]
    summary = model_summary(chat, messages, state)
    content = f"Summary of earlier work (compacted at step {step}):\n{summary}"
    messages[:] = ([system] if system else []) + ([ticket] if ticket else []) + \
                  [{"role": "user", "content": content}] + tools
    state["compactions"] = int(state.get("compactions") or 0) + 1
    # The next model call reports the compacted prompt size; never re-trigger before it does.
    state["prompt_tokens"] = 0
    return content


def sub_tickets_md(state):
    """One line per Sub-ticket this run created, with a delegation warning when needed."""
    lines = []
    for t in state.get("sub_tickets") or []:
        note = "" if t.get("delegated") else " - NOT delegated; tell Alex"
        lines.append(f"- {t.get('identifier')}: {t.get('title')} ({t.get('url', '')}){note}")
    return "\n".join(lines)


def stop_with_wip(state, sid, post, reason, notes=""):
    """M1: a run never ends by asking Alex to continue; it ends with a WIP PR or notes."""
    url, why = None, ""
    try:
        if state.get("worktree"):
            url, why = open_wip(state, reason, notes)
        else:
            why = "there is no work copy yet"
    except Exception:
        traceback.print_exc()
        why = "the WIP PR could not be opened"
    if url:
        body = f"I stopped because {reason}. Draft WIP PR with progress notes: {url}"
    else:
        body = f"I stopped because {reason}. No PR: {why}. Progress notes are in the session log."
    if state.get("sub_tickets"):
        body += f"\n\nSub-tickets created before the stop:\n{sub_tickets_md(state)}"
    post(sid, {"type": "response", "body": body})


def has_changes(state):
    """True when the work copy differs from the base, including edits made by run_command."""
    if not state.get("worktree"):
        return False
    try:
        return changed_lines(state)[0] > 0
    except Exception:
        traceback.print_exc()
        return bool(state.get("files_touched"))


def finish_run(state, sid, post, summary):
    """Post the model's summary; if no PR exists, open a WIP PR first (M1)."""
    tickets = state.get("sub_tickets") or []
    if tickets and not state.get("pr_url") and not has_changes(state):
        # ADR 0012: a split is the result; its Sub-tickets each run on their own.
        noun = "Sub-ticket" if len(tickets) == 1 else "Sub-tickets"
        body = f"{summary.rstrip()}\n\nSplit into {len(tickets)} {noun}:\n{sub_tickets_md(state)}"
        if state.get("assumptions"):
            body += f"\n\n## Assumptions\n{assumptions_md(state)}"
        post(sid, {"type": "response", "body": body})
        return
    if not state.get("pr_url"):
        url, why = None, ""
        try:
            url, why = open_wip(state, "the model called finish before opening a PR", summary)
        except Exception:
            traceback.print_exc()
            why = "the WIP PR could not be opened"
        summary = summary.rstrip()
        summary += (f"\n\nDraft WIP PR with progress notes: {url}" if url
                    else f"\n\nNo PR opened: {why}")
    if tickets:
        # Edits were made, so the WIP fallback still runs; list the split too.
        summary = summary.rstrip() + f"\n\nSub-tickets from this run:\n{sub_tickets_md(state)}"
    post(sid, {"type": "response", "body": summary})


def run_loop(sid, chat=None, post=None, *, max_steps=None, turn_timeout=None, clock=time.monotonic):
    """Run the agent loop for one session.

    Seams for tests: `chat(messages, tools)` replaces the model and
    `post(sid, activity)` replaces Linear. Both default to the real
    implementations when omitted. `max_steps`, `turn_timeout` and `clock` are
    the Budget seams; tests drive them instead of sleeping or waiting.
    """
    chat = chat or ollama_chat
    post = post or post_activity
    max_steps = MAX_STEPS if max_steps is None else max_steps
    turn_timeout = TURN_TIMEOUT if turn_timeout is None else turn_timeout
    state = sessions[sid]
    msgs = state["messages"]
    started = clock()
    compactions = int(state.get("compactions") or 0)
    for step in range(max_steps):
        if clock() - started > turn_timeout:
            stop_with_wip(state, sid, post, f"the {turn_timeout // 60}-minute Budget ran out")
            return
        # ADR 0011: prompt size comes from Ollama's last response, not an estimate.
        if int(state.get("prompt_tokens") or 0) >= compact_at_tokens():
            if compactions >= MAX_COMPACTIONS:
                stop_with_wip(state, sid, post, f"history hit the {MAX_COMPACTIONS}-compaction limit")
                return
            compact_history(msgs, state, step, chat)
            compactions = int(state.get("compactions") or 0)
            post(sid, {"type": "thought",
                       "body": f"Compacted history ({compactions}/{MAX_COMPACTIONS}) to keep the run in the model's smart zone."})
        if chat is ollama_chat:
            remaining = turn_timeout - (clock() - started)
            if remaining <= 0:
                stop_with_wip(state, sid, post, "the time Budget ran out")
                return
            msg = chat(msgs, TOOL_SPECS, timeout=min(remaining, 900))
        else:
            msg = chat(msgs, TOOL_SPECS)
        state["prompt_tokens"] = int(msg.get("prompt_eval_count") or 0)
        calls = msg.get("tool_calls") or []
        text = msg.get("content") or ""
        msgs.append({"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})})
        if text:
            state["last_text"] = text
        if not calls:
            # A reply with no tool call is a stall. Turn it into a WIP PR (M1).
            stop_with_wip(state, sid, post, "the model replied without finishing", text)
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
                # ADR 0010: the only question a run may ask; Alex's reply resumes the session.
                question = (str(args.get("question") or "").strip()
                            or "I need a decision before I can continue.")
                log(f"session {sid[:8]}: ask_user -> {clip(question, 100)!r}")
                state["asked_user"] = question
                post(sid, {"type": "elicitation", "body": question})
                msgs.append({"role": "tool", "tool_name": name,
                             "content": "Question sent. Waiting for Alex's reply."})
                return
            if name == "finish":
                msgs.append({"role": "tool", "tool_name": name, "content": "Finished."})
                finish_run(state, sid, post, args.get("summary", "Done."))
                return
            impl = TOOLS.get(name, (None,))[0]
            try:
                result = impl(state, **args) if impl else f"Unknown tool {name!r}."
            except Exception as e:
                result = f"Error: {e}"
            log(f"session {sid[:8]}: {name}({clip(json.dumps(args), 120)}) -> {clip(result, 100)!r}")
            param = args.get("command") or args.get("path") or args.get("pattern") or args.get("repo") or args.get("title") or args.get("name") or ""
            record_action(state, name, param, result)
            post_action(sid, ACTION_LABEL.get(name, name), param, result if name in SHOW_RESULT else None, post=post)
            msgs.append({"role": "tool", "tool_name": name, "content": clip(result, 30000)})
    stop_with_wip(state, sid, post, f"the {max_steps}-step Budget ran out")


def user_text_from_prompted(event):
    act = event.get("agentActivity") or {}
    return (act.get("content") or {}).get("body") or act.get("body") or ""


def parent_was_approved(issue_ref):
    """ADR 0007: Familiar's own delegation is allowed only under a delegated parent."""
    if not issue_ref:
        return False
    try:
        issue = (linear_gql(PARENT_Q, {"id": issue_ref}) or {}).get("issue") or {}
    except Exception:
        traceback.print_exc()
        return False
    parent = issue.get("parent") or {}
    approved = approved_parents()
    return bool((parent.get("id") in approved) or
                (parent.get("identifier") and parent["identifier"] in approved))


def familiar_is_app_user(event):
    """True when the session's app user is Familiar's own Linear user (ADR 0007/0012).

    Linear's AgentSessionEvent webhook carries flat ids, not objects: `appUserId` on
    the event and on `agentSession`, and no `appUser` (spike LAG-1244). Accept the
    nested object too, for payloads that do carry it.
    """
    session = event.get("agentSession") or {}
    app_user = event.get("appUserId") or session.get("appUserId")
    if not app_user:
        nested = session.get("appUser")
        app_user = nested.get("id") if isinstance(nested, dict) else nested
    return bool(app_user) and app_user == familiar_user_id()


def new_session(sid, event, post=None, chat=None, tool_client=None):
    """Start gates + router. Return True when the dev loop may run."""
    post = post or post_activity
    session = event.get("agentSession") or {}
    issue = session.get("issue") or {}
    who = actor_id(event)
    allowed = not ALLOWED_ACTOR_IDS or who in ALLOWED_ACTOR_IDS
    if ALLOWED_ACTOR_IDS and not allowed:
        # ADR 0007/0012: Familiar delegating to itself. Linear sends creatorId null
        # with appUserId Familiar (spike LAG-1244); accept creatorId == Familiar too,
        # in case Linear fills it.
        familiar_id = familiar_user_id()
        self_delegated = bool(familiar_id) and (
            who == familiar_id or
            (session.get("creator") is None and session.get("creatorId") is None
             and familiar_is_app_user(event)))
        if self_delegated:
            allowed = parent_was_approved(issue.get("id") or issue.get("identifier"))
        elif not who:
            app_user = event.get("appUserId") or session.get("appUserId")
            log(f"session {sid[:8]}: unknown app user {app_user!r}")
            post(sid, {"type": "response",
                       "body": "I only take sessions from Alex or Familiar. I did not start."})
            return False
    if not allowed:
        log(f"session {sid[:8]}: actor {who!r} not allowed")
        body = ("I only take tasks from Alex. I did not start." if who else
                "I may only take a Sub-ticket when its parent Ticket was delegated by Alex. I did not start.")
        post(sid, {"type": "response", "body": body})
        return False
    if not ALLOWED_ACTOR_IDS:
        log(f"session {sid[:8]}: ALLOWED_ACTOR_IDS empty - actor gate off (actor={who!r})")
    issue_ref = issue.get("id") or issue.get("identifier")
    # LAG-1289/1290: a non-dev Kind label is an Errand and never starts a Work copy.
    if start_errand(sid, issue_ref, post=post, chat=chat,
                    tool_client=tool_client):
        return False
    repo, refusal = start_gate_and_route(issue_ref)
    if refusal:
        post(sid, {"type": "response", "body": refusal})
        return False
    if who in ALLOWED_ACTOR_IDS:
        # Record the delegation so a Sub-ticket under this Ticket may be self-delegated.
        approve_parent(issue.get("id"), issue.get("identifier", ""))
    context = event.get("promptContext") or (
        f"Issue {issue.get('identifier', '')}: {issue.get('title', '')}\n\n{issue.get('description', '')}")
    ticket_message = {"role": "user", "content": context}
    sessions[sid] = {"issue": issue, "assumptions": [], "actions": [], "files_touched": [],
                     "ticket_message": ticket_message, "messages": [
                         {"role": "system", "content": system_prompt()},
                         dict(ticket_message)]}
    if repo:
        result = tool_start_work(sessions[sid], repo)
        post_action(sid, ACTION_LABEL["start_work"], repo, result, post=post)
        if not sessions[sid].get("worktree"):
            # D1: never run the loop without a work copy.
            sessions.pop(sid, None)
            log(f"session {sid[:8]}: start_work failed for {repo}")
            post(sid, {"type": "response",
                       "body": f"I could not set up a work copy in {repo}, so I did not start.\n\n"
                               f"{clip(result, 1500)}"})
            return False
        sessions[sid]["messages"].append({"role": "tool", "tool_name": "start_work", "content": clip(result, 30000)})
    return True


def handle_event(event, chat=None, post=None):
    post = post or post_activity
    session = event.get("agentSession") or {}
    sid, action = session.get("id"), event.get("action")
    if not sid or action not in ("created", "prompted"):
        return
    lock = session_locks.setdefault(sid, threading.Lock())
    with lock:
        try:
            post(sid, {"type": "thought", "body": "On it - working..."})
            known = sid in sessions or load_session(sid)
            if action == "created" or not known:
                if not new_session(sid, event, post=post, chat=chat):
                    return
                if action == "prompted":
                    sessions[sid]["messages"].append({"role": "user", "content": user_text_from_prompted(event)})
            else:
                sessions[sid]["messages"].append({"role": "user", "content": user_text_from_prompted(event)})
            log(f"session {sid[:8]}: {action} -> {OLLAMA_MODEL}")
            run_loop(sid, chat=chat, post=post)
        except Exception as e:
            traceback.print_exc()
            body = f"Familiar failed: {e}"
            url, why = None, "no work copy"
            try:
                if sid in sessions and sessions[sid].get("worktree"):
                    url, why = open_wip(sessions[sid], f"an error stopped the run: {e}")
            except Exception:
                traceback.print_exc()
                why = "the WIP PR could not be opened"
            body += (f"\n\nDraft WIP PR with progress notes: {url}" if url
                     else f"\n\nNo PR opened: {why}")
            if sid in sessions and sessions[sid].get("sub_tickets"):
                body += f"\n\nSub-tickets created before the error:\n{sub_tickets_md(sessions[sid])}"
            post(sid, {"type": "error", "body": body})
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
