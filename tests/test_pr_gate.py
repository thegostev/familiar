import subprocess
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




# ---------- D5: every Familiar commit has the Familiar author ----------

def last_author(wt):
    return subprocess.run(["git", "log", "-1", "--format=%an"], cwd=wt,
                          capture_output=True, text=True).stdout.strip()


def last_author_email(wt):
    return subprocess.run(["git", "log", "-1", "--format=%ae"], cwd=wt,
                          capture_output=True, text=True).stdout.strip()


def test_follow_up_commit_uses_the_familiar_author(srv, state, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/1", ""))
    monkeypatch.setattr(srv, "edit_draft_pr", lambda *a: (True, ""))
    srv.tool_write_file(state, "new.py", "x = 1\n")
    srv.tool_run_checks(state)
    assert "Draft PR opened" in srv.tool_open_pull_request(state, "t", GOOD_BODY)
    srv.tool_write_file(state, "more.py", "y = 2\n")
    srv.tool_run_checks(state)
    assert "existing PR" in srv.tool_open_pull_request(state, "t2", GOOD_BODY)
    assert last_author(state["worktree"]) == "Familiar"


def test_familiar_commits_use_familiars_own_email_not_alexs(srv, state, monkeypatch):
    """D5: GitHub links a commit to an account by email, so the email must not be Alex's."""
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/3", ""))
    srv.tool_write_file(state, "new.py", "x = 1\n")
    srv.tool_run_checks(state)
    assert "Draft PR opened" in srv.tool_open_pull_request(state, "t", GOOD_BODY)
    assert last_author_email(state["worktree"]) == "fam@thegostev.com"


def test_wip_commit_uses_the_familiar_author(srv, state, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/2", ""))
    srv.tool_write_file(state, "new.py", "x = 1\n")
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url, why
    assert last_author(state["worktree"]) == "Familiar"


# ---------- D3: work is never local-only when a WIP PR is refused ----------

def on_origin(state):
    out = subprocess.run(["git", "ls-remote", "--heads", "origin", state["branch"]],
                         cwd=state["worktree"], capture_output=True, text=True).stdout
    return bool(out.strip())


def test_over_limit_wip_pushes_the_branch_without_a_pr(srv, state, monkeypatch):
    def no_pr(*a):
        raise AssertionError("over the limit must not open a PR")

    monkeypatch.setattr(srv, "create_draft_pr", no_pr)
    srv.tool_write_file(state, "big.py", "x = 1\n" * 30)
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url is None
    assert on_origin(state)
    assert f"https://github.com/x/demo/tree/{state['branch']}" in why
    assert "create_sub_ticket" in why


def test_protected_change_is_not_pushed_and_the_note_says_where_it_is(srv, state):
    (Path(state["worktree"]) / ".github" / "ci.yml").write_text("on: pull_request\n")
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url is None
    assert not on_origin(state)
    assert ".github/ci.yml" in why and state["worktree"] in why


def test_no_changed_file_still_ends_with_a_note_only(srv, state):
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url is None and "no file changed" in why
    assert not on_origin(state)


# ---------- D3: a repo's own commit hooks must not leave an empty pushed branch ----------

def install_hook(wt, tmp_path, name, script):
    hooks = tmp_path / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / name
    hook.write_text("#!/bin/sh\n" + script)
    hook.chmod(0o755)
    subprocess.run(["git", "config", "core.hooksPath", str(hooks)], cwd=wt, check=True)


def remote_has_file(state, name):
    wt = state["worktree"]
    subprocess.run(["git", "fetch", "-q", "origin", state["branch"]], cwd=wt, check=True)
    out = subprocess.run(["git", "ls-tree", "--name-only", "FETCH_HEAD"], cwd=wt,
                         capture_output=True, text=True).stdout.split()
    return name in out


# Like thegostev/spotify-transcriber: conventional type in the subject and a LAG id.
CONVENTIONAL_HOOK = ('head -1 "$1" | grep -Eq "^(feat|fix|chore|docs|test)(\\(.+\\))?: " '
                     '&& grep -Eq "LAG-[0-9]+" "$1"\n')


def test_over_limit_wip_commit_passes_a_conventional_commit_hook(srv, state, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: (None, "must not be called"))
    install_hook(state["worktree"], tmp_path, "commit-msg", CONVENTIONAL_HOOK)
    srv.tool_write_file(state, "big.py", "x = 1\n" * 30)
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url is None
    assert remote_has_file(state, "big.py"), why


def test_refused_commit_is_reported_and_nothing_is_pushed(srv, state, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: (None, "must not be called"))
    install_hook(state["worktree"], tmp_path, "pre-commit", "echo 'size check failed' >&2; exit 1\n")
    srv.tool_write_file(state, "big.py", "x = 1\n" * 30)
    url, why = srv.open_wip_pr(state, "s", "p", "the Budget ran out")
    assert url is None
    assert not on_origin(state)
    assert "pushed without a PR" not in why
    assert "commit" in why and "size check failed" in why
    assert state["worktree"] in why


def test_follow_up_with_refused_commit_does_not_claim_a_push(srv, state, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/4", ""))
    monkeypatch.setattr(srv, "edit_draft_pr", lambda *a: (True, ""))
    srv.tool_write_file(state, "new.py", "x = 1\n")
    srv.tool_run_checks(state)
    assert "Draft PR opened" in srv.tool_open_pull_request(state, "feat: t LAG-1", GOOD_BODY)
    install_hook(state["worktree"], tmp_path, "pre-commit", "echo 'hook said no' >&2; exit 1\n")
    srv.tool_write_file(state, "more.py", "y = 2\n")
    srv.tool_run_checks(state)
    out = srv.tool_open_pull_request(state, "feat: t2 LAG-1", GOOD_BODY)
    assert "Pushed new commits" not in out
    assert "hook said no" in out
