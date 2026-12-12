"""Test setup: point Familiar at temp config before the module is imported."""

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness import LoopHarness

_TMP = Path(tempfile.mkdtemp(prefix="familiar-test-"))
os.environ["FAMILIAR_ENV"] = str(_TMP / "missing.env")
os.environ["FAMILIAR_REGISTRY"] = str(_TMP / "missing.toml")
os.environ["STATE_DIR"] = str(_TMP / "state")
os.environ["WORK_ROOT"] = str(_TMP / "work")
os.environ["LINEAR_WEBHOOK_SECRET"] = "test-secret"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # server.py imports stack.py
_spec = importlib.util.spec_from_file_location("server", ROOT / "server.py")
server = importlib.util.module_from_spec(_spec)
sys.modules["server"] = server
_spec.loader.exec_module(server)


def git(cwd, *args):
    """Run git quietly with a fixed identity."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


@pytest.fixture
def srv():
    return server


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo with a bare origin, registered as 'demo' in REGISTRY."""
    origin = tmp_path / "origin.git"
    src = tmp_path / "demo"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", str(origin), str(src))
    git(src, "checkout", "-b", "main")
    (src / "app.py").write_text("print('hi')\n")
    (src / "AGENTS.md").write_text("Use pytest.\n")
    (src / ".github").mkdir()
    (src / ".github" / "ci.yml").write_text("on: push\n")
    git(src, "add", "-A")
    git(src, "commit", "-m", "init")
    git(src, "push", "-u", "origin", "main")
    git(src, "remote", "set-head", "origin", "main")
    reg = {"demo": {"path": str(src), "github": "x/demo", "linear_projects": ["abc123"],
                    "checks": {"ok": "true"}, "max_changed_lines": 20,
                    "protected": server.DEFAULT_PROTECTED + ["config/"]}}
    monkeypatch.setattr(server, "REGISTRY", reg)
    monkeypatch.setattr(server, "WORK_ROOT", tmp_path / "work")
    return src


@pytest.fixture
def state(repo, monkeypatch):
    """A session state with a started worktree. Git identity is set for commits."""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    st = {"issue": {"identifier": "LAG-1", "title": "Test task"}, "messages": []}
    out = server.tool_start_work(st, "demo")
    assert "Work copy ready" in out, out
    return st


@pytest.fixture
def harness(srv, state):
    """Build a scripted loop turn: harness(reply(...), reply(...))."""

    def make(*replies, session_id="harness"):
        return LoopHarness(srv, state, *replies, session_id=session_id)

    return make
