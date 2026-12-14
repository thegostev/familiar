"""D1: a new session on an issue that already has a familiar/ branch (ADR 0013)."""

import subprocess

from conftest import git


def on_origin(repo, branch):
    out = subprocess.run(["git", "ls-remote", "--heads", "origin", branch], cwd=repo,
                         capture_output=True, text=True).stdout
    return bool(out.strip())


def test_second_session_on_the_same_issue_gets_a_suffixed_branch(srv, state):
    first = state["branch"]
    again = {"issue": dict(state["issue"]), "messages": []}
    out = srv.tool_start_work(again, "demo")
    assert "Work copy ready" in out, out
    assert again["branch"] == f"{first}-2"
    assert again["worktree"] != state["worktree"]


def test_third_session_takes_the_next_free_suffix(srv, state):
    second = {"issue": dict(state["issue"]), "messages": []}
    srv.tool_start_work(second, "demo")
    third = {"issue": dict(state["issue"]), "messages": []}
    out = srv.tool_start_work(third, "demo")
    assert "Work copy ready" in out, out
    assert third["branch"] == f"{state['branch']}-3"


def test_a_branch_that_exists_only_on_origin_is_also_skipped(srv, state, repo):
    first = state["branch"]
    git(state["worktree"], "commit", "--allow-empty", "-m", "x")
    git(state["worktree"], "push", "-u", "origin", first)
    git(repo, "worktree", "remove", "--force", state["worktree"])
    git(repo, "branch", "-D", first)
    assert on_origin(repo, first)
    again = {"issue": dict(state["issue"]), "messages": []}
    out = srv.tool_start_work(again, "demo")
    assert "Work copy ready" in out, out
    assert again["branch"] == f"{first}-2"


def test_rerun_branch_never_is_main(srv, state):
    again = {"issue": dict(state["issue"]), "messages": []}
    srv.tool_start_work(again, "demo")
    assert again["branch"].startswith("familiar/")
    assert again["base"] == "main"


def test_new_session_refuses_cleanly_when_start_work_fails(srv, monkeypatch):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", set())
    monkeypatch.setattr(srv, "linear_gql", lambda q, v=None: {"issue": {
        "labels": {"nodes": [{"name": "agent:dev"}]},
        "delegate": {"id": "fam-user"}, "state": {"type": "backlog"}}})
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    monkeypatch.setattr(srv, "start_gate_and_route", lambda ref: ("demo", None))
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda st, repo: "Could not create work copy: boom")
    posted = []
    ev = {"agentSession": {"id": "s-fail", "issue": {"id": "i", "identifier": "LAG-9",
                                                     "title": "T"}}}
    assert srv.new_session("s-fail", ev, post=lambda sid, c: posted.append(c)) is False
    final = [c for c in posted if c.get("type") == "response"]
    assert final and "did not start" in final[-1]["body"]
    assert "boom" in final[-1]["body"]
    assert "s-fail" not in srv.sessions
