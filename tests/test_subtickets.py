"""M5 (Sub-tickets, ADR 0007/0012): splitting, limits and the actor exception.

A Sub-ticket is created by the server, never by free text: the tool takes only a
title and a description, and the server adds the parent, `ready-for-agent`, the
repo label, the project and the delegation. Depth is 1 and at most 5 children
per parent. Familiar's own delegation passes the actor gate only when the
session's parent Ticket was itself delegated by an allowlisted actor.
"""

import json

import pytest
from harness import call, tool_reply


class FakeLinear:
    """Stands in for linear_gql; records queries and mutations."""

    def __init__(self, issue=None, viewer="fam-user"):
        self.issue = issue or issue_info()
        self.viewer = viewer
        self.queries = []
        self.created = []
        self.delegations = []
        self.labels_created = []
        self.fail_update = False
        self.fail_create = False

    def __call__(self, query, variables=None):
        self.queries.append((query, variables))
        if "issueCreate" in query:
            if self.fail_create:
                raise RuntimeError("socket timed out")
            self.created.append(variables["input"])
            return {"issueCreate": {"success": True, "issue": {
                "id": "new-id", "identifier": "LAG-2", "url": "https://linear.app/x/issue/LAG-2"}}}
        if "issueUpdate" in query:
            if self.fail_update:
                raise RuntimeError("Linear is down")
            self.delegations.append({"id": variables["id"], **variables["input"]})
            return {"issueUpdate": {"success": True}}
        if "issueLabelCreate" in query:
            name = variables["input"]["name"]
            self.labels_created.append(name)
            return {"issueLabelCreate": {"success": True, "issueLabel": {"id": f"new-{name}"}}}
        if "viewer" in query:
            return {"viewer": {"id": self.viewer}}
        return self.issue


def issue_info(parent=None, children=0, project="proj-1", team="team-1",
               labels=("ready-for-agent", "repo:demo")):
    return {"issue": {
        "id": "parent-id", "identifier": "LAG-1", "title": "Parent",
        "team": {"id": team, "labels": {"nodes": [
            {"id": f"id-{n}", "name": n} for n in labels]}},
        "project": {"id": project} if project else None,
        "parent": {"id": parent} if parent else None,
        "children": {"nodes": [{"id": f"c{i}"} for i in range(children)]},
    }}


@pytest.fixture
def linear(srv, monkeypatch):
    fake = FakeLinear()
    monkeypatch.setattr(srv, "linear_gql", fake)
    monkeypatch.setattr(srv, "familiar_user_id", lambda: fake.viewer)
    return fake


@pytest.fixture
def approvals(srv, tmp_path, monkeypatch):
    path = tmp_path / "approved-parents.json"
    monkeypatch.setattr(srv, "APPROVALS_PATH", path)
    return path


# ---------- create_sub_ticket ----------

def test_create_sub_ticket_needs_a_started_run(srv, linear):
    assert "start_work" in srv.tool_create_sub_ticket({}, "Slice", "Acceptance: x\nFiles: a.py")


def test_work_copy_message_names_the_size_limit_and_the_split(srv, repo):
    out = srv.tool_start_work({"issue": {"identifier": "LAG-1", "title": "Test task"}}, "demo")
    assert "20 changed lines" in out
    assert "create_sub_ticket" in out


def test_create_sets_parent_labels_project_and_delegate(srv, state, linear, approvals):
    out = srv.tool_create_sub_ticket(state, "Add parser", "Acceptance: parses X.\nFiles: parser.py")
    assert "LAG-2" in out and "https://linear.app/x/issue/LAG-2" in out
    inp = linear.created[0]
    assert inp["parentId"] == "parent-id"
    assert inp["teamId"] == "team-1"
    assert inp["projectId"] == "proj-1"
    assert inp["title"] == "Add parser"
    # ADR 0007 verified delegation through issueUpdate, so it is a second step.
    assert linear.delegations == [{"id": "new-id", "delegateId": "fam-user"}]
    assert "id-ready-for-agent" in inp["labelIds"]
    assert "id-repo:demo" in inp["labelIds"]
    assert state["sub_tickets"][0]["identifier"] == "LAG-2"


def test_create_makes_a_missing_repo_label(srv, state, linear, approvals):
    linear.issue = issue_info(labels=("ready-for-agent",))
    srv.tool_create_sub_ticket(state, "Add parser", "Acceptance: x\nFiles: a.py")
    assert linear.labels_created == ["repo:demo"]
    assert "new-repo:demo" in linear.created[0]["labelIds"]


def test_create_refuses_a_sub_ticket_of_a_sub_ticket(srv, state, linear, approvals):
    linear.issue = issue_info(parent="grandparent-id")
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "cannot be split" in out.lower()
    assert linear.created == []


def test_create_refuses_a_sixth_child(srv, state, linear, approvals):
    linear.issue = issue_info(children=5)
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "5" in out and "limit" in out.lower()
    assert linear.created == []


def test_create_allows_the_fifth_child(srv, state, linear, approvals):
    linear.issue = issue_info(children=4)
    assert "LAG-2" in srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")


def test_create_refuses_an_empty_description(srv, state, linear, approvals):
    assert "description" in srv.tool_create_sub_ticket(state, "Slice", " ").lower()
    assert linear.created == []


def test_create_approves_the_parent_before_delegating(srv, state, linear, approvals):
    srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "parent-id" in json.loads(approvals.read_text())


def test_create_refuses_a_duplicate_title(srv, state, linear, approvals):
    linear.issue = issue_info(children=1)
    linear.issue["issue"]["children"]["nodes"][0]["title"] = "Slice"
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "already exists" in out
    assert linear.created == []


def test_create_refuses_a_duplicate_title_from_the_same_run(srv, state, linear, approvals):
    # Linear's children query may lag; the run's own list still catches a retry.
    srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "already exists" in out
    assert len(linear.created) == 1


def test_ambiguous_create_tells_the_model_a_retry_is_safe(srv, state, linear, approvals):
    linear.fail_create = True
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "retry" in out.lower() and "cannot create two" in out


def test_create_does_not_delegate_when_the_approval_cannot_be_saved(srv, state, linear, approvals,
                                                                    monkeypatch):
    monkeypatch.setattr(srv, "approve_parent", lambda *a, **k: False)
    out = srv.tool_create_sub_ticket(state, "Slice", "Acceptance: x\nFiles: a.py")
    assert "could not save the split approval" in out
    assert linear.delegations == []
    assert state["sub_tickets"][0]["delegated"] is False


def test_delegation_failure_is_not_reported_as_success(srv, state, linear, approvals, harness,
                                                       monkeypatch):
    linear.fail_update = True
    monkeypatch.setattr(srv, "create_draft_pr",
                        lambda *a: (_ for _ in ()).throw(AssertionError("no WIP expected")))
    h = harness(
        tool_reply(call("create_sub_ticket", title="Slice", description="Acceptance: x\nFiles: a.py")),
        tool_reply(call("finish", summary="Split it.")),
    )
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "NOT delegated" in body


def test_finish_after_a_split_does_not_open_a_wip_pr(srv, state, harness, linear, approvals,
                                                     monkeypatch):
    def no_pr(*a):
        raise AssertionError("a split must not open a WIP PR")

    monkeypatch.setattr(srv, "create_draft_pr", no_pr)
    h = harness(
        tool_reply(call("create_sub_ticket", title="Slice", description="Acceptance: x\nFiles: a.py")),
        tool_reply(call("finish", summary="Split it.")),
    )
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "LAG-2" in body
    assert "Sub-ticket" in body
    assert state.get("pr_url") is None


def test_a_split_with_edited_files_still_gets_the_wip_fallback(srv, state, harness, linear,
                                                              approvals, monkeypatch):
    seen = {}

    def fake_create(worktree, base, branch, title, body):
        seen.update(title=title, body=body)
        return "https://github.com/x/demo/pull/5", ""

    monkeypatch.setattr(srv, "create_draft_pr", fake_create)
    srv.tool_write_file(state, "new.py", "x = 1\n")
    h = harness(
        tool_reply(call("create_sub_ticket", title="Slice", description="Acceptance: x\nFiles: a.py")),
        tool_reply(call("finish", summary="Split it.")),
    )
    h.run()
    assert seen["title"].startswith("[WIP]")
    assert "LAG-2" in h.linear.bodies("response")[-1]


def test_a_split_after_run_command_edits_still_gets_the_wip_fallback(srv, state, harness, linear,
                                                                     approvals, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr",
                        lambda *a: ("https://github.com/x/demo/pull/6", ""))
    assert "exit code 0" in srv.tool_run_command(state, "echo x > made.py")
    h = harness(
        tool_reply(call("create_sub_ticket", title="Slice", description="Acceptance: x\nFiles: a.py")),
        tool_reply(call("finish", summary="Split it.")),
    )
    h.run()
    assert state.get("pr_url") == "https://github.com/x/demo/pull/6"


def test_split_finish_keeps_recorded_assumptions(srv, state, harness, linear, approvals,
                                                 monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr",
                        lambda *a: (_ for _ in ()).throw(AssertionError("no WIP expected")))
    h = harness(
        tool_reply(call("record_assumption", question="Slice order?", decision="parser first")),
        tool_reply(call("create_sub_ticket", title="Slice", description="Acceptance: x\nFiles: a.py")),
        tool_reply(call("finish", summary="Split it.")),
    )
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "## Assumptions" in body and "Slice order?" in body


# ---------- size gate points at the split ----------

def test_size_gate_suggests_sub_tickets(srv, state):
    srv.tool_write_file(state, "big.py", "x = 1\n" * 30)
    state["checks_ok"] = True
    refusal = srv.pr_gate(state)
    assert refusal and "create_sub_ticket" in refusal


def test_wip_pr_size_still_applies_and_suggests_split(srv, state):
    srv.tool_write_file(state, "big.py", "x = 1\n" * 30)
    url, why = srv.open_wip_pr(state, "sections", "progress", "the Budget ran out")
    assert url is None and "create_sub_ticket" in why


def test_a_size_refusal_leads_to_sub_tickets_not_a_stop(srv, state, harness, linear, approvals,
                                                        monkeypatch):
    """LAG-1248: the refused PR becomes a split, and the Ticket gets the list."""
    def no_pr(*a):
        raise AssertionError("a split must not open a PR")

    monkeypatch.setattr(srv, "create_draft_pr", no_pr)
    body = ("## What changed\nbig change\n\n## Why\nneeded\n\n"
            "## How Familiar tested it\nchecks pass")
    h = harness(
        tool_reply(call("write_file", path="big.py", content="x = 1\n" * 30)),
        tool_reply(call("run_checks")),
        tool_reply(call("open_pull_request", title="Big", body=body)),
        tool_reply(call("create_sub_ticket", title="Slice one",
                        description="Acceptance: x\nFiles: big.py")),
        tool_reply(call("finish", summary="Too big for one PR, split it.")),
    )
    h.run()
    refused = next(m["content"] for m in h.tool_messages
                   if m.get("tool_name") == "open_pull_request")
    assert "Blocked" in refused and "create_sub_ticket" in refused
    assert h.model.call_count == 5  # the refusal did not end the run
    final = h.linear.bodies("response")[-1]
    assert "LAG-2" in final and "Sub-ticket" in final
    assert state.get("pr_url") is None


# ---------- actor gate: Familiar's own delegation ----------

def session_event(issue_id="child-id", creator_id=None, app_user_id="fam-user"):
    """Linear's AgentSessionEvent webhook shape: flat ids, no appUser object (LAG-1244)."""
    return {"appUserId": app_user_id,
            "agentSession": {"id": f"s-{issue_id}", "creatorId": creator_id,
                             "appUserId": app_user_id,
                             "issue": {"id": issue_id, "identifier": "LAG-2",
                                       "title": "Sub"}}}


def test_self_delegation_allowed_for_an_approved_parent(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    srv.approve_parent("parent-id", "LAG-1")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "child-id", "parent": {"id": "parent-id"}}})
    monkeypatch.setattr(srv, "start_gate_and_route", lambda ref: ("demo", None))
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda st, repo: st.update(worktree="/tmp/wt") or "Work copy ready")
    posted = []
    assert srv.new_session("s-self-ok", session_event(), post=lambda sid, c: posted.append(c)) is True
    assert not any("only take" in (c.get("body") or "") for c in posted)


def test_self_delegation_without_an_approved_parent_is_refused(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "child-id", "parent": {"id": "parent-id"}}})
    posted = []
    assert srv.new_session("s-self-bad", session_event(), post=lambda sid, c: posted.append(c)) is False
    assert "parent" in posted[0]["body"].lower()


def test_self_delegation_does_not_reach_a_sub_ticket_of_a_sub_ticket(srv, monkeypatch, tmp_path):
    """Depth 1: approving the top Ticket does not authorize a grandchild."""
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    srv.approve_parent("ticket-id", "LAG-9")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "grandchild-id",
                                                     "parent": {"id": "child-id",
                                                                "identifier": "LAG-2"}}})
    posted = []
    ev = session_event(issue_id="grandchild-id")
    assert srv.new_session("s-depth-2", ev, post=lambda sid, c: posted.append(c)) is False
    assert "only take" in posted[0]["body"]


def test_self_delegation_without_a_parent_is_refused(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    monkeypatch.setattr(srv, "linear_gql", lambda q, v=None: {"issue": {"id": "child-id", "parent": None}})
    posted = []
    assert srv.new_session("s-self-orphan", session_event(), post=lambda sid, c: posted.append(c)) is False
    assert "only take" in posted[0]["body"]


def test_a_different_app_user_is_refused(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "child-id", "parent": {"id": "parent-id"}}})
    posted = []
    ev = session_event(app_user_id="another-agent")
    assert srv.new_session("s-foreign-app", ev, post=lambda sid, c: posted.append(c)) is False
    assert "only take" in posted[0]["body"]


def test_self_delegation_with_a_creator_id_is_allowed_when_it_is_familiar(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    srv.approve_parent("parent-id", "LAG-1")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "child-id", "parent": {"id": "parent-id"}}})
    monkeypatch.setattr(srv, "start_gate_and_route", lambda ref: ("demo", None))
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda st, repo: st.update(worktree="/tmp/wt") or "Work copy ready")
    ev = session_event(creator_id="fam-user")
    assert srv.new_session("s-cid", ev, post=lambda sid, c: None) is True


def test_a_nested_app_user_object_is_still_accepted(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    srv.approve_parent("parent-id", "LAG-1")
    monkeypatch.setattr(srv, "linear_gql",
                        lambda q, v=None: {"issue": {"id": "child-id", "parent": {"id": "parent-id"}}})
    monkeypatch.setattr(srv, "start_gate_and_route", lambda ref: ("demo", None))
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda st, repo: st.update(worktree="/tmp/wt") or "Work copy ready")
    ev = {"agentSession": {"id": "s-nested", "issue": {"id": "child-id", "identifier": "LAG-2"},
                           "appUser": {"id": "fam-user"}}}
    assert srv.new_session("s-nested", ev, post=lambda sid, c: None) is True


def test_a_session_with_no_app_user_is_refused(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "familiar_user_id", lambda: "fam-user")
    ev = session_event()
    ev.pop("appUserId")
    ev["agentSession"].pop("appUserId")
    posted = []
    assert srv.new_session("s-no-app", ev, post=lambda sid, c: posted.append(c)) is False
    assert "only take" in posted[0]["body"]


def test_other_actors_are_still_refused(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "linear_gql", lambda q, v=None: {"issue": {"id": "child-id"}})
    posted = []
    ev = session_event(creator_id="someone")
    assert srv.new_session("s-other", ev, post=lambda sid, c: posted.append(c)) is False
    assert "only take" in posted[0]["body"]


def test_an_allowlisted_actor_approves_the_ticket_it_delegates(srv, monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "APPROVALS_PATH", tmp_path / "approved.json")
    monkeypatch.setattr(srv, "linear_gql", lambda q, v=None: {"issue": {"id": "ticket-9"}})
    monkeypatch.setattr(srv, "start_gate_and_route", lambda ref: ("demo", None))
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda st, repo: st.update(worktree="/tmp/wt") or "Work copy ready")
    ev = {"agentSession": {"id": "s-alex", "creatorId": "alex",
                           "issue": {"id": "ticket-9", "identifier": "LAG-9", "title": "T"}}}
    assert srv.new_session("s-alex", ev, post=lambda sid, c: None) is True
    assert "ticket-9" in json.loads((tmp_path / "approved.json").read_text())


# ---------- split guide and prompt ----------

def test_split_guide_is_allowlisted_and_short(srv):
    assert "split" in srv.GUIDES
    guide = srv.GUIDES_DIR / "split.md"
    assert guide.is_file()
    text = guide.read_text().lower()
    assert len(text.splitlines()) <= 40
    for word in ("title", "acceptance", "files"):
        assert word in text, word


def test_prompt_tells_the_model_to_split(srv):
    assert "create_sub_ticket" in srv.SYSTEM_PROMPT
