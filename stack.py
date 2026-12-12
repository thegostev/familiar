"""Stack library for Familiar: language detection, dependency setup, worktree ignores.

Standard library only. Used by server.py and by the two Scripts in bin/:

    bin/detect-stack <worktree>           -> short JSON {"stack", "marker", "guide"}
    bin/setup-worktree <worktree> ...     -> short JSON {"stack", "ok", "dry_run", "steps", ...}

The scripts print one line of JSON; human output is not mixed into stdout. ADR 0009.
"""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

DEFAULT_SETUP_TIMEOUT = 600
SHELL_BIN = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"

# First match wins: go, python, typescript.
STACK_MARKERS = (
    ("go", ("go.mod",)),
    ("python", ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile", "uv.lock")),
    ("typescript", ("package.json",)),
)
STACK_GUIDES = {"python", "go", "typescript"}
PY_EXTRAS = ("dev", "test", "tests")
PY_REQUIREMENTS = ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt",
                   "requirements-test.txt")
STACK_IGNORES = (".venv/", "venv/", "node_modules/", ".tox/", ".nox/", "__pycache__/",
                 ".mypy_cache/", ".pytest_cache/", ".ruff_cache/", ".coverage", "htmlcov/")
SECRET_KEYS = {"LINEAR_WEBHOOK_SECRET", "LINEAR_CLIENT_ID", "LINEAR_CLIENT_SECRET",
               "LINEAR_ACCESS_TOKEN", "LINEAR_REFRESH_TOKEN", "OLLAMA_API_KEY", "FAMILIAR_ENV"}


def clip(text, n=400):
    text = str(text)
    return text if len(text) <= n else text[:n] + f"\n...[{len(text) - n} chars cut]"


def detect_stack_details(root):
    """Return (stack, marker file) for a work copy; (None, None) when no marker matches."""
    root = Path(root)
    for stack, markers in STACK_MARKERS:
        for marker in markers:
            if (root / marker).exists():
                return stack, marker
    return None, None


def detect_stack(root):
    return detect_stack_details(root)[0]


def _pyproject(root):
    p = Path(root) / "pyproject.toml"
    if not p.is_file():
        return {}
    try:
        return tomllib.loads(p.read_text(errors="replace"))
    except tomllib.TOMLDecodeError:
        return {}


def project_extras(root):
    """The dev/test extras in [project.optional-dependencies]; unknown names would fail pip."""
    optional = ((_pyproject(root).get("project") or {}).get("optional-dependencies") or {})
    return [name for name in PY_EXTRAS if name in optional]


def group_dependencies(root):
    """PEP 735 [dependency-groups] for dev/test. pip has no extras syntax for these."""
    groups = _pyproject(root).get("dependency-groups") or {}
    deps = []
    for name in PY_EXTRAS:
        deps += [dep for dep in (groups.get(name) or []) if isinstance(dep, str)]
    return deps


def python_dependencies(root):
    """Dependency specs from [project] and its dev/test extras, for projects without a build backend."""
    data = _pyproject(root)
    project = data.get("project") or {}
    optional = project.get("optional-dependencies") or {}
    deps = list(project.get("dependencies") or [])
    for extra in project_extras(root):
        deps += list(optional.get(extra) or [])
    return deps + group_dependencies(root)


def python_interpreter(root):
    """A Python that satisfies [project].requires-python; the server's own when it fits."""
    match = re.search(r">=\s*3\.(\d+)", ((_pyproject(root).get("project") or {}).get("requires-python") or ""))
    need = int(match.group(1)) if match else 0
    if sys.version_info >= (3, need):
        return sys.executable
    for minor in range(13, need - 1, -1):
        found = shutil.which(f"python3.{minor}")
        if found:
            return found
    return sys.executable


def python_plan(root, which):
    root = Path(root)
    if (root / "uv.lock").exists() and which("uv"):
        return [("uv sync (uv.lock)", ["uv", "sync", "--frozen"], {})]
    if (root / "poetry.lock").exists() and which("poetry"):
        return [("poetry install", ["poetry", "install", "--no-interaction"],
                 {"POETRY_VIRTUALENVS_IN_PROJECT": "true"})]
    if (root / "Pipfile").exists() and which("pipenv"):
        return [("pipenv install --dev", ["pipenv", "install", "--dev"],
                 {"PIPENV_VENV_IN_PROJECT": "1"})]
    venv_python = root / ".venv" / "bin" / "python"
    plan = [] if venv_python.exists() else [
        ("create .venv", [python_interpreter(root), "-m", "venv", ".venv"], {})]
    data = _pyproject(root)
    has_backend = bool(data.get("build-system")) or (root / "setup.py").exists()
    extras = project_extras(root)
    targets = []
    if has_backend:
        targets += ["-e", ".[" + ",".join(extras) + "]" if extras else "."]
        targets += group_dependencies(root)
    else:
        targets += python_dependencies(root)
    for req in PY_REQUIREMENTS:
        if (root / req).exists():
            targets += ["-r", req]
    if targets:
        plan.append(("install Python dependencies",
                     [str(venv_python), "-m", "pip", "install", "--quiet",
                      "--disable-pip-version-check", *targets], {}))
    return plan


def node_plan(root, which):
    root = Path(root)
    if (root / "pnpm-lock.yaml").exists() and which("pnpm"):
        return [("pnpm install", ["pnpm", "install", "--frozen-lockfile"], {})]
    if (root / "yarn.lock").exists() and which("yarn"):
        flag = "--immutable" if (root / ".yarnrc.yml").exists() else "--frozen-lockfile"
        return [("yarn install", ["yarn", "install", flag], {})]
    if ((root / "bun.lock").exists() or (root / "bun.lockb").exists()) and which("bun"):
        return [("bun install", ["bun", "install", "--frozen-lockfile"], {})]
    if not which("npm"):
        return []
    has_lock = (root / "package-lock.json").exists() or (root / "npm-shrinkwrap.json").exists()
    if has_lock:
        return [("npm ci", ["npm", "ci", "--no-audit", "--no-fund"], {"CI": "1"})]
    # --no-package-lock: install into the work copy without creating a lockfile the Ticket did not ask for.
    return [("npm install", ["npm", "install", "--no-package-lock", "--no-audit", "--no-fund"],
             {"CI": "1"})]


def go_plan(root, which):
    root = Path(root)
    if not which("go"):
        return []
    if (root / "go.mod").exists():
        return [("go mod download", ["go", "mod", "download"], {})]
    return []


def plan_stack_setup(root, stack, which=shutil.which):
    """Return [(label, argv, env)] that installs the repo's dependencies in a fresh work copy."""
    plans = {"python": python_plan, "typescript": node_plan, "go": go_plan}
    make_plan = plans.get(stack)
    return make_plan(Path(root), which) if make_plan else []


def custom_plan(command):
    """A setup command from repos.toml, run through the login shell like repo checks."""
    return [("setup (repos.toml)", [SHELL_BIN, "-lc", command], {})]


def _run(argv, cwd, timeout, env=None):
    full = {k: v for k, v in os.environ.items() if k not in SECRET_KEYS}
    full.update(env or {})
    p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=full, check=False)
    return p.returncode, (p.stdout + p.stderr).strip()


def run_plan(root, plan, run=None, timeout=DEFAULT_SETUP_TIMEOUT):
    """Run a setup plan. Return (all_passed, steps) where a step is a short dict for JSON."""
    run = run or _run
    ok, steps = True, []
    for label, argv, env in plan:
        try:
            code, out = run(argv, root, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            code, out = 124, f"timed out after {timeout}s"
        except OSError as e:
            code, out = 127, str(e)
        ok = ok and code == 0
        steps.append({"label": label, "cmd": " ".join(argv), "ok": code == 0,
                      "output": clip(out, 400) if code != 0 else ""})
    return ok, steps


def run_stack_setup(root, plan, run=None, timeout=None):
    """Text report for callers that do not need JSON; kept for the server's older tests."""
    ok, steps = run_plan(root, plan, run=run,
                         timeout=DEFAULT_SETUP_TIMEOUT if timeout is None else timeout)
    lines = [f"[{'PASS' if step['ok'] else 'FAIL'}] {step['label']}"
             + ("" if step["ok"] else f"\n{step['output']}") for step in steps]
    return ok, lines


def exclude_path(worktree):
    """The clone's info/exclude, or None when the work copy is not a git checkout."""
    code, out = _run(["git", "rev-parse", "--git-path", "info/exclude"], worktree, timeout=30)
    if code != 0 or not out.strip():
        return None
    p = Path(out.strip().splitlines()[-1])
    return p if p.is_absolute() else Path(worktree) / p


def missing_ignores(worktree):
    p = exclude_path(worktree)
    if p is None:
        return []
    present = set(p.read_text(errors="replace").splitlines()) if p.exists() else set()
    return [pat for pat in STACK_IGNORES if pat not in present]


def ensure_worktree_ignores(worktree):
    """Add stack artifacts to the clone's info/exclude; return the rules that were added."""
    p = exclude_path(worktree)
    if p is None:
        return []
    missing = missing_ignores(worktree)
    if not missing:
        return []
    existing = p.read_text(errors="replace") if p.exists() else ""
    p.parent.mkdir(parents=True, exist_ok=True)
    block = "# Familiar: per-worktree stack artifacts (not committed)\n" + "\n".join(missing) + "\n"
    p.write_text(existing.rstrip("\n") + "\n\n" + block if existing.strip() else block)
    return missing
