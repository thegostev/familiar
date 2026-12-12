"""M2 "Ready worktree + stack": language detection, dependency setup, Stack guides."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git

# ---------- detection ----------


@pytest.mark.parametrize("marker, expected", [
    ("go.mod", "go"),
    ("pyproject.toml", "python"),
    ("requirements.txt", "python"),
    ("uv.lock", "python"),
    ("package.json", "typescript"),
])
def test_detect_stack_from_marker(srv, tmp_path, marker, expected):
    (tmp_path / marker).write_text("")
    assert srv.stack.detect_stack(tmp_path) == expected


def test_detect_stack_prefers_go_over_python_and_node(srv, tmp_path):
    for marker in ("go.mod", "pyproject.toml", "package.json"):
        (tmp_path / marker).write_text("")
    assert srv.stack.detect_stack(tmp_path) == "go"


def test_detect_stack_returns_none_without_marker(srv, tmp_path):
    assert srv.stack.detect_stack(tmp_path) is None


# ---------- setup plans (pure, no subprocesses) ----------


def test_python_plan_creates_venv_and_installs_dev_extras(srv, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "demo"\nversion = "0"\ndependencies = ["requests>=2"]\n'
        '[project.optional-dependencies]\ndev = ["pytest>=8"]\n'
    )
    plan = srv.stack.plan_stack_setup(tmp_path, "python", which=lambda _: None)
    labels = [label for label, _, _ in plan]
    argv = " ".join(" ".join(a) for _, a, _ in plan)
    assert any("venv" in label for label in labels)
    assert "-e" in argv and ".[dev]" in argv


def test_python_plan_uses_uv_sync_for_uv_lock(srv, tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0"\n')
    (tmp_path / "uv.lock").write_text("")
    plan = srv.stack.plan_stack_setup(tmp_path, "python", which=lambda name: f"/fake/{name}")
    assert plan[0][1] == ["uv", "sync", "--frozen"]


def test_python_plan_installs_pep735_groups_explicitly(srv, tmp_path):
    # spotify-transcriber uses [dependency-groups].dev; ".[dev]" would not exist.
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "demo"\nversion = "0"\n'
        '[dependency-groups]\ndev = ["pytest>=8"]\n'
    )
    plan = srv.stack.plan_stack_setup(tmp_path, "python", which=lambda _: None)
    argv = " ".join(" ".join(a) for _, a, _ in plan)
    assert ".[dev]" not in argv
    assert "pytest>=8" in argv


def test_python_plan_installs_requirements_without_pyproject(srv, tmp_path):
    (tmp_path / "requirements.txt").write_text("requests>=2\n")
    plan = srv.stack.plan_stack_setup(tmp_path, "python", which=lambda _: None)
    argv = " ".join(" ".join(a) for _, a, _ in plan)
    assert "-r" in argv and "requirements.txt" in argv


@pytest.mark.parametrize("lock, tool", [
    ("package-lock.json", "npm"),
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("bun.lock", "bun"),
])
def test_node_plan_picks_package_manager_from_lockfile(srv, tmp_path, lock, tool):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / lock).write_text("")
    plan = srv.stack.plan_stack_setup(tmp_path, "typescript", which=lambda name: f"/fake/{name}")
    assert plan and plan[0][1][0] == tool


def test_npm_plan_uses_ci_with_lock_and_install_without(srv, tmp_path):
    (tmp_path / "package.json").write_text("{}")
    plan = srv.stack.plan_stack_setup(tmp_path, "typescript", which=lambda name: f"/fake/{name}")
    assert "install" in plan[0][1]
    (tmp_path / "package-lock.json").write_text("")
    plan = srv.stack.plan_stack_setup(tmp_path, "typescript", which=lambda name: f"/fake/{name}")
    assert "ci" in plan[0][1]


def test_go_plan_downloads_modules(srv, tmp_path):
    (tmp_path / "go.mod").write_text("module demo\n")
    plan = srv.stack.plan_stack_setup(tmp_path, "go", which=lambda name: f"/fake/{name}")
    assert plan[0][1] == ["go", "mod", "download"]


# ---------- running the plan ----------


def test_run_stack_setup_reports_pass_and_fail(srv, tmp_path):
    def fake_run(argv, cwd, timeout=0, env=None):
        return (0, "ok") if argv[0] == "good" else (1, "boom")

    ok, lines = srv.stack.run_stack_setup(
        tmp_path, [("first", ["good"], {}), ("second", ["bad"], {})], run=fake_run)
    assert ok is False
    assert "[PASS] first" in lines[0]
    assert "[FAIL] second" in lines[1] and "boom" in lines[1]


def test_run_stack_setup_survives_a_missing_tool(srv, tmp_path):
    def fake_run(argv, cwd, timeout=0, env=None):
        raise OSError("not found")

    ok, lines = srv.stack.run_stack_setup(tmp_path, [("go", ["go", "mod", "download"], {})],
                                   run=fake_run)
    assert ok is False and "not found" in lines[0]


# ---------- worktree preparation ----------


@pytest.fixture
def fake_tool(tmp_path, monkeypatch):
    """Put a fake executable first on PATH; return its marker file."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    marker = tmp_path / "ran.txt"

    def install(name):
        script = bin_dir / name
        script.write_text(f'#!/bin/sh\necho {name} >> "{marker}"\nexit 0\n')
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
        return script

    return install


def test_prepare_stack_sets_guide_and_runs_setup(srv, tmp_path, fake_tool):
    (tmp_path / "go.mod").write_text("module demo\n")
    fake_tool("go")
    st = {"worktree": str(tmp_path), "repo": "demo", "messages": []}
    summary = srv.prepare_stack(st)
    assert st["stack"] == "go"
    assert "Go" in st["stack_guide"]
    assert "[PASS] go mod download" in summary
    assert (tmp_path / "ran.txt").exists()


def test_prepare_stack_updates_the_system_message(srv, tmp_path, monkeypatch):
    def fake_script(name, *args, **kwargs):
        if name == "detect-stack":
            return 0, '{"stack":"go","marker":"go.mod","guide":"guides/go.md"}'
        return 0, '{"stack":"go","ok":true,"dry_run":false,"ignored":[],"steps":[]}'

    monkeypatch.setattr(srv, "run_script", fake_script)
    st = {"worktree": str(tmp_path), "repo": "demo",
          "messages": [{"role": "system", "content": "old prompt"}]}
    srv.prepare_stack(st)
    assert "Stack guide (go)" in st["messages"][0]["content"]


def test_prepare_stack_reports_a_detection_failure(srv, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "run_script", lambda name, *a, **k: (1, "boom"))
    st = {"worktree": str(tmp_path), "repo": "demo", "messages": []}
    summary = srv.prepare_stack(st)
    assert st["stack"] is None and "Stack detection failed" in summary


def test_prepare_stack_reports_a_setup_failure(srv, tmp_path, monkeypatch):
    def fake_script(name, *args, **kwargs):
        if name == "detect-stack":
            return 0, '{"stack":"go","marker":"go.mod","guide":"guides/go.md"}'
        return 1, ('{"stack":"go","ok":false,"dry_run":false,"ignored":[],'
                   '"steps":[{"label":"go mod download","cmd":"go mod download",'
                   '"ok":false,"output":"no network"}]}')

    monkeypatch.setattr(srv, "run_script", fake_script)
    st = {"worktree": str(tmp_path), "repo": "demo", "messages": []}
    summary = srv.prepare_stack(st)
    assert st["stack_ok"] is False
    assert "[FAIL] go mod download" in summary and "no network" in summary
    assert "Setup note" in st["stack_guide"]


def test_start_work_prepares_stack_and_injects_guide(srv, repo, fake_tool):
    (repo / "go.mod").write_text("module demo\n")
    git(repo, "add", "go.mod")
    git(repo, "commit", "-m", "add go.mod")
    git(repo, "push")
    fake_tool("go")
    st = {"issue": {"identifier": "LAG-2", "title": "Go task"},
          "messages": [{"role": "system", "content": "old prompt"}]}
    out = srv.tool_start_work(st, "demo")
    assert "Work copy ready" in out
    assert st["stack"] == "go"
    assert "Stack guide (go)" in st["messages"][0]["content"]


# ---------- checks and staging use the worktree stack ----------


def test_checks_find_tools_in_the_worktree_venv(srv, state):
    bin_dir = Path(state["worktree"]) / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    tool = bin_dir / "familiar-check-tool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    srv.REGISTRY["demo"]["checks"] = {"path": "command -v familiar-check-tool"}
    out = srv.tool_run_checks(state)
    assert "[PASS] path" in out, out


def test_changed_lines_ignore_stack_artifacts(srv, state):
    wt = Path(state["worktree"])
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("x")
    (wt / ".venv" / "lib").mkdir(parents=True)
    (wt / ".venv" / "lib" / "site.py").write_text("x")
    (wt / "src.py").write_text("x = 1\n")
    total, names = srv.changed_lines(state)
    assert names == ["src.py"], names
    assert total == 1


def test_show_diff_hides_stack_artifacts(srv, state):
    wt = Path(state["worktree"])
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("x")
    srv.tool_write_file(state, "src.py", "x = 1\n")
    assert "node_modules" not in srv.tool_show_diff(state)


# ---------- guides ----------


def test_load_guide_reads_the_familiar_guides_folder(srv, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "GUIDES_DIR", tmp_path)
    (tmp_path / "tdd.md").write_text("red green refactor")
    assert "red green" in srv.tool_load_guide({}, "tdd")
    assert "Unknown guide" in srv.tool_load_guide({}, "rm-rf")


def test_every_stack_has_a_short_guide(srv):
    for stack in srv.stack.STACK_GUIDES:
        guide = srv.GUIDES_DIR / f"{stack}.md"
        assert guide.is_file(), f"missing Stack guide: {guide}"
        assert len(guide.read_text().splitlines()) <= 40, f"{guide} is over 40 lines"


def test_system_prompt_carries_the_stack_guide(srv):
    assert "## Stack guide (" not in srv.system_prompt()
    text = srv.system_prompt({"stack": "go", "stack_guide": "use %w"})
    assert "## Stack guide (go)" in text and "use %w" in text


# ---------- the Scripts in bin/ ----------


def run_script(srv, name, *args):
    return subprocess.run([sys.executable, str(srv.SCRIPTS_DIR / name), *args],
                          capture_output=True, text=True, timeout=120, check=False)


def one_json(result):
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 1, f"stdout was not one JSON line:\n{result.stdout}\n{result.stderr}"
    return json.loads(lines[0])


def test_detect_stack_script_prints_one_short_json_line(srv, tmp_path):
    (tmp_path / "package.json").write_text("{}")
    data = one_json(run_script(srv, "detect-stack", str(tmp_path)))
    assert data == {"stack": "typescript", "marker": "package.json",
                    "guide": "guides/typescript.md"}


def test_detect_stack_script_accepts_dry_run(srv, tmp_path):
    (tmp_path / "go.mod").write_text("module demo\n")
    data = one_json(run_script(srv, "detect-stack", str(tmp_path), "--dry-run"))
    assert data["stack"] == "go"


def test_setup_worktree_dry_run_plans_without_running(srv, tmp_path, fake_tool):
    (tmp_path / "go.mod").write_text("module demo\n")
    fake_tool("go")
    data = one_json(run_script(srv, "setup-worktree", str(tmp_path), "--dry-run"))
    assert data["dry_run"] is True
    assert data["steps"][0]["cmd"] == "go mod download"
    assert not (tmp_path / "ran.txt").exists()


def test_setup_worktree_runs_the_plan_and_prints_json(srv, tmp_path, fake_tool):
    (tmp_path / "go.mod").write_text("module demo\n")
    fake_tool("go")
    result = run_script(srv, "setup-worktree", str(tmp_path))
    data = one_json(result)
    assert result.returncode == 0 and data["ok"] is True
    assert data["steps"][0]["ok"] is True
    assert (tmp_path / "ran.txt").exists()


def test_setup_worktree_command_override_and_failure(srv, tmp_path):
    good = one_json(run_script(srv, "setup-worktree", str(tmp_path),
                               "--stack", "go", "--command", "true"))
    assert good["ok"] is True and good["steps"][0]["label"] == "setup (repos.toml)"
    bad = run_script(srv, "setup-worktree", str(tmp_path),
                     "--stack", "go", "--command", "exit 7")
    data = one_json(bad)
    assert bad.returncode == 1 and data["ok"] is False and data["steps"][0]["ok"] is False


def test_setup_worktree_dry_run_does_not_touch_info_exclude(srv, repo):
    (repo / "go.mod").write_text("module demo\n")
    exclude = srv.stack.exclude_path(repo)
    before = exclude.read_text() if exclude and exclude.exists() else ""
    one_json(run_script(srv, "setup-worktree", str(repo), "--dry-run"))
    after = exclude.read_text() if exclude and exclude.exists() else ""
    assert after == before


def test_setup_worktree_adds_ignore_rules_only_when_running(srv, repo, fake_tool):
    (repo / "go.mod").write_text("module demo\n")
    fake_tool("go")
    data = one_json(run_script(srv, "setup-worktree", str(repo), "--stack", "go"))
    assert ".venv/" in data["ignored"]
    assert ".venv/" in srv.stack.exclude_path(repo).read_text()
