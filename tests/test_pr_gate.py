from pathlib import Path


def test_gate_blocks_without_passing_checks(srv, state):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    assert "run_checks must pass" in srv.pr_gate(state)


def test_gate_blocks_large_diff(srv, state):
    srv.tool_write_file(state, "big.py", "x = 1\n" * 50)
    srv.tool_run_checks(state)
    assert "changed lines" in srv.pr_gate(state)


def test_gate_blocks_protected_change_made_by_shell(srv, state):
    (Path(state["worktree"]) / "config").mkdir()
    (Path(state["worktree"]) / "config" / "a.yml").write_text("k: v\n")
    srv.tool_run_checks(state)
    assert "protected paths changed" in srv.pr_gate(state)


def test_gate_passes_small_clean_change(srv, state):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    srv.tool_run_checks(state)
    assert srv.pr_gate(state) is None


def test_open_pr_respects_gate(srv, state):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    assert srv.tool_open_pull_request(state, "t", "b").startswith("Blocked")
