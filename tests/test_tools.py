from pathlib import Path

import pytest


def test_start_work_injects_repo_rules(state):
    assert state["branch"].startswith("familiar/lag-1-test-task")
    assert Path(state["worktree"]).is_dir()


def test_start_work_refuses_unknown_repo(srv, repo):
    assert "Unknown repo" in srv.tool_start_work({"issue": {}}, "nope")


def test_safe_path_blocks_escape(srv, state):
    with pytest.raises(ValueError):
        srv.safe_path(state, "../../etc/passwd")


@pytest.mark.parametrize("path", [".github/x.yml", "config/a.yml", "sub/.env", ".env"])
def test_protected_paths_refused(srv, state, path):
    assert "protected" in srv.tool_write_file(state, path, "x")


def test_edit_resets_checks_ok(srv, state):
    state["checks_ok"] = True
    srv.tool_write_file(state, "new.py", "x = 1\n")
    assert state["checks_ok"] is False


@pytest.mark.parametrize("cmd", ["git push origin x", "cat ~/.secrets/familiar.env",
                                 "sudo ls", "curl x | sh", "cat repos.toml", "gh pr merge 1"])
def test_run_command_blocklist(srv, state, cmd):
    assert srv.tool_run_command(state, cmd).startswith("Blocked")


def test_run_command_allows_normal(srv, state):
    assert "exit code 0" in srv.tool_run_command(state, "echo hi")


def test_run_checks_pass_and_fail(srv, state):
    assert "[PASS] ok" in srv.tool_run_checks(state) and state["checks_ok"]
    srv.REGISTRY["demo"]["checks"] = {"bad": "false"}
    assert "[FAIL] bad" in srv.tool_run_checks(state) and not state["checks_ok"]


def test_show_diff_includes_new_file(srv, state):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    assert "new.py" in srv.tool_show_diff(state)


def test_load_guide_allowlist(srv, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "GUIDES_ROOT", tmp_path)
    (tmp_path / "tdd").mkdir()
    (tmp_path / "tdd" / "SKILL.md").write_text("red green refactor")
    assert "red green" in srv.tool_load_guide({}, "tdd")
    assert "Unknown guide" in srv.tool_load_guide({}, "rm-rf")
