"""Agent loop behaviour, driven by the scripted model and Linear recorder.

M1 (Never stall): a run ends with a draft PR or a [WIP] PR, never with a
"reply to continue" (ADR 0005, ADR 0008). M3 restores `ask_user` for the three
blocking cases only (ADR 0010).
"""

from harness import call, text_reply, tool_reply


def test_finish_posts_summary_and_stops(harness, state):
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(tool_reply(call("finish", summary="Draft PR opened: x")))
    h.run()
    assert h.linear.bodies("response") == ["Draft PR opened: x"]
    assert h.model.call_count == 1
    assert h.tool_messages[-1]["content"] == "Finished."


def test_record_assumption_records_and_continues(harness, state):
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(
        tool_reply(call("record_assumption", question="Branch name?", decision="familiar/lag-1")),
        tool_reply(call("finish", summary="Done.")),
    )
    h.run()
    assert state["assumptions"] == [{"question": "Branch name?", "decision": "familiar/lag-1"}]
    assert "Continue" in h.tool_messages[0]["content"]
    assert h.linear.bodies("response") == ["Done."]
    assert h.linear.of("elicitation") == []


def test_ask_user_posts_an_elicitation_and_stops(harness, state):
    h = harness(tool_reply(call("ask_user", question="Ticket says A, code says B. Which?")))
    h.run()
    assert h.linear.of("elicitation") == [
        {"type": "elicitation", "body": "Ticket says A, code says B. Which?"}]
    assert h.linear.bodies("response") == []
    assert h.model.call_count == 1
    assert "Waiting for Alex" in h.tool_messages[-1]["content"]


def test_ask_user_without_a_question_uses_a_fallback(harness, state):
    h = harness(tool_reply(call("ask_user")))
    h.run()
    assert h.linear.bodies("elicitation") == ["I need a decision before I can continue."]


def test_tool_action_is_recorded_and_result_fed_back(harness, state):
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(
        tool_reply(call("read_file", path="app.py")),
        tool_reply(call("finish", summary="Read it.")),
    )
    h.run()
    action = h.linear.of("action")[0]
    assert action["action"] == "Reading"
    assert action["parameter"] == "app.py"
    assert "print('hi')" in h.model.messages_at(1)[-1]["content"]
    assert h.linear.bodies("response") == ["Read it."]


def test_unknown_tool_error_is_fed_back(harness, state):
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(tool_reply(call("nope")), tool_reply(call("finish", summary="Stopping.")))
    h.run()
    assert "Unknown tool 'nope'" in h.model.messages_at(1)[-1]["content"]


def test_text_reply_without_pr_does_not_stall(harness):
    h = harness(text_reply("Which repo should I use?"))
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "replied without finishing" in body
    assert "Reply to let me continue" not in body
    assert h.linear.of("elicitation") == []


def test_finish_without_pr_opens_a_wip_pr(srv, state, harness, monkeypatch):
    srv.tool_write_file(state, "new.py", "x = 1\n")
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/9", ""))
    h = harness(tool_reply(call("finish", summary="Partly done.")))
    h.run()
    assert h.linear.bodies("response") == [
        "Partly done.\n\nDraft WIP PR with progress notes: https://github.com/x/demo/pull/9"
    ]
    assert state["pr_url"] == "https://github.com/x/demo/pull/9"


def test_step_budget_opens_a_wip_pr(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/2", ""))
    h = harness(tool_reply(call("write_file", path="new.py", content="x = 1\n")),
                tool_reply(call("list_files")))
    h.run(max_steps=2)
    assert h.model.call_count == 2
    body = h.linear.bodies("response")[-1]
    assert "2-step Budget ran out" in body
    assert "https://github.com/x/demo/pull/2" in body
    assert "Reply to let me continue" not in body


def test_turn_timeout_opens_a_wip_pr(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/3", ""))
    ticks = iter([0, 0, 121])
    h = harness(tool_reply(call("write_file", path="new.py", content="x = 1\n")))
    h.run(turn_timeout=120, clock=lambda: next(ticks))
    assert h.model.call_count == 1
    body = h.linear.bodies("response")[-1]
    assert "2-minute Budget ran out" in body
    assert "https://github.com/x/demo/pull/3" in body


def test_wip_pr_has_the_same_parts_and_progress_notes(srv, state, harness, monkeypatch):
    seen = {}

    def fake_create(worktree, base, branch, title, body):
        seen.update(title=title, body=body, branch=branch)
        return "https://github.com/x/demo/pull/4", ""

    monkeypatch.setattr(srv, "create_draft_pr", fake_create)
    state["assumptions"] = [{"question": "Which file?", "decision": "new.py"}]
    h = harness(tool_reply(call("write_file", path="new.py", content="x = 1\n")),
                tool_reply(call("list_files")))
    h.run(max_steps=2)
    assert seen["title"] == "[WIP] LAG-1: Test task"
    for heading in ("## What changed", "## Why", "## How Familiar tested it",
                    "## Assumptions", "## Progress notes"):
        assert heading in seen["body"], heading
    assert "new.py" in seen["body"]
    assert "Which file?" in seen["body"]
    assert "Checks have not run since the last edit." in seen["body"]


def test_happy_path_opens_a_normal_draft_pr_with_the_four_parts(srv, state, harness, monkeypatch):
    seen = {}

    def fake_create(worktree, base, branch, title, body):
        seen.update(title=title, body=body)
        return "https://github.com/x/demo/pull/7", ""

    monkeypatch.setattr(srv, "create_draft_pr", fake_create)
    body = ("## What changed\nnew.py\n## Why\nLAG-1\n"
            "## How Familiar tested it\nrun_checks passed")
    h = harness(
        tool_reply(call("record_assumption", question="Which name?", decision="familiar/lag-1")),
        tool_reply(call("write_file", path="new.py", content="x = 1\n")),
        tool_reply(call("run_checks")),
        tool_reply(call("open_pull_request", title="Add new.py", body=body)),
        tool_reply(call("finish", summary="Draft PR opened: https://github.com/x/demo/pull/7")),
    )
    h.run()
    assert seen["title"] == "Add new.py"
    for heading in ("## What changed", "## Why", "## How Familiar tested it", "## Assumptions"):
        assert heading in seen["body"], heading
    assert "Which name?" in seen["body"]
    assert state["pr_url"] == "https://github.com/x/demo/pull/7"
    assert h.linear.bodies("response") == ["Draft PR opened: https://github.com/x/demo/pull/7"]
    assert h.linear.of("elicitation") == []


def test_compaction_keeps_system_ticket_and_last_six_tools(srv, state):
    ticket = {"role": "user", "content": "Issue LAG-1: Test task"}
    state.update(ticket_message=ticket, branch="familiar/lag-1", checks_summary="All checks passed: ok",
                 files_touched=["new.py"], messages=[])
    msgs = [{"role": "system", "content": "sys"}, ticket,
            {"role": "assistant", "content": "old work"},
            *[{"role": "tool", "tool_name": "read_file", "content": f"result {i}"} for i in range(8)]]
    state["messages"] = msgs
    srv.compact_history(msgs, state, 7)
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[1] == ticket
    assert msgs[2]["role"] == "user" and msgs[2]["content"].startswith("Summary of earlier work")
    assert [m["content"] for m in msgs[3:]] == [f"result {i}" for i in range(2, 8)]
    for heading in ("## Done", "## Current state", "## Next", "## Assumptions", "## Files touched"):
        assert heading in msgs[2]["content"]
    assert "new.py" in msgs[2]["content"]


def test_compaction_posts_a_thought(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 1)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 1000)
    state["messages"] = [{"role": "system", "content": "sys"},
                         {"role": "user", "content": "ticket"}]
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(tool_reply(call("finish", summary="Done.")))
    h.run()
    assert any("Compacted history (1/3)" in (a.get("body") or "") for a in h.linear.of("thought"))


def test_three_compactions_open_a_wip_pr(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 1)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 1000)
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/5", ""))
    state["messages"] = [{"role": "system", "content": "sys"},
                         {"role": "user", "content": "ticket"}]
    h = harness(tool_reply(call("write_file", path="new.py", content="x = 1\n")),
                tool_reply(call("list_files")),
                tool_reply(call("list_files")))
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "3-compaction limit" in body
    assert "https://github.com/x/demo/pull/5" in body
    assert state["pr_url"] == "https://github.com/x/demo/pull/5"
