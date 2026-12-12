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


GOOD_BODY = "## What changed\nx\n## Why\ny\n## How Familiar tested it\nz"


def test_pr_body_gate_requires_the_three_sections(srv):
    assert srv.body_gate(GOOD_BODY) is None
    refusal = srv.body_gate("just text")
    for heading in ("What changed", "Why", "How Familiar tested it"):
        assert heading in refusal


def test_pr_body_gate_accepts_a_shorter_test_heading(srv):
    assert srv.body_gate("## What changed\nx\n## Why\ny\n## How tested\nz") is None


def test_open_pr_requires_passing_checks_even_with_a_good_body(srv, state):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    assert "run_checks must pass" in srv.tool_open_pull_request(state, "t", GOOD_BODY)


def test_composed_pr_body_lists_recorded_assumptions(srv, state):
    state["assumptions"] = [{"question": "Which file?", "decision": "new.py"}]
    body = srv.compose_pr_body(state, GOOD_BODY)
    assert "## Assumptions" in body
    assert "**Which file?** -> new.py" in body
    assert "Fixes LAG-1" in body


def test_composed_pr_body_says_none_when_there_are_no_assumptions(srv, state):
    body = srv.compose_pr_body(state, GOOD_BODY)
    assert "None. Familiar made no unasked decisions" in body


def test_follow_up_run_updates_the_pr_body_with_new_assumptions(srv, state, monkeypatch):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    srv.tool_run_checks(state)
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    state["assumptions"] = [{"question": "Which name?", "decision": "familiar/lag-1"}]
    seen = {}

    def fake_edit(worktree, url, title, body):
        seen.update(url=url, body=body)
        return True, ""

    monkeypatch.setattr(srv, "edit_draft_pr", fake_edit)
    out = srv.tool_open_pull_request(state, "t", GOOD_BODY)
    assert "existing PR" in out
    assert seen["url"] == state["pr_url"]
    assert "**Which name?** -> familiar/lag-1" in seen["body"]


