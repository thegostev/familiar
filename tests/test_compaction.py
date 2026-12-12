"""M4 Compaction (ADR 0005, ADR 0011).

The trigger is the prompt token count Ollama reports; the model writes a summary in a
fixed shape; the server keeps the system prompt (with the Stack guide), the Ticket and
the last six tool results. After three compactions the run opens a [WIP] PR.
"""

from harness import ScriptedModel, call, reply, text_reply, tool_reply

SUMMARY = """## Done
- read the files
## Current state
- branch familiar/lag-1, checks passed
## Next
- open the PR
## Assumptions
- none
## Files touched
- app.py"""

SHORT = SUMMARY.replace("## Assumptions\n- none\n", "")


def test_compaction_triggers_on_ollama_prompt_tokens(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 10)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 100_000)
    state["pr_url"] = "https://github.com/x/demo/pull/1"
    h = harness(
        reply("", call("list_files"), prompt_eval_count=50),
        text_reply(SUMMARY),
        tool_reply(call("finish", summary="Done.")),
    )
    h.run()
    assert h.model.call_count == 3
    summary_request = h.model.requests[1]
    assert summary_request["tools"] == []
    assert "Summarize this run" in summary_request["messages"][-1]["content"]
    assert any("Compacted history (1/3)" in (a.get("body") or "")
               for a in h.linear.of("thought"))
    assert state["compactions"] == 1
    assert "Summary of earlier work" in state["messages"][0]["content"]
    assert SUMMARY in state["messages"][0]["content"]


def test_compaction_keeps_system_ticket_stack_guide_and_last_six_tool_results(srv, state):
    ticket = {"role": "user", "content": "LAG-1: Test task"}
    system = {"role": "system", "content": "sys\n\n## Stack guide (python)\nPYTHON-GUIDE"}
    state.update(ticket_message=ticket, compactions=0, prompt_tokens=500)
    msgs = [system, ticket, {"role": "assistant", "content": "old work"},
            *[{"role": "tool", "tool_name": "read_file", "content": f"result {i}"}
              for i in range(8)]]
    model = ScriptedModel(text_reply(SUMMARY))
    srv.compact_history(msgs, state, 7, model)
    assert msgs[0] == system and "PYTHON-GUIDE" in msgs[0]["content"]
    assert msgs[1] == ticket
    assert msgs[2]["role"] == "user"
    assert msgs[2]["content"].startswith("Summary of earlier work (compacted at step 7):")
    assert [m["content"] for m in msgs[3:]] == [f"result {i}" for i in range(2, 8)]
    assert model.requests[0]["messages"][-1]["content"].startswith("Summarize this run")
    assert state["compactions"] == 1
    assert state["prompt_tokens"] == 0


def test_summary_missing_a_section_is_asked_again_once(srv, state):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "ticket"}]
    model = ScriptedModel(text_reply(SHORT), text_reply(SUMMARY))
    srv.compact_history(msgs, state, 3, model)
    assert model.call_count == 2
    assert "missing ## Assumptions" in model.requests[1]["messages"][-1]["content"]
    assert "## Assumptions" in msgs[2]["content"]


def test_summary_missing_a_section_a_second_time_is_accepted(srv, state):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "ticket"}]
    model = ScriptedModel(text_reply(SHORT), text_reply("## Done\nstill short"))
    srv.compact_history(msgs, state, 3, model)
    assert model.call_count == 2
    assert "still short" in msgs[2]["content"]
    assert state["compactions"] == 1


def test_a_failed_summary_call_falls_back_to_session_state(srv, state):
    state.update(branch="familiar/lag-1", files_touched=["app.py"])

    def down(messages, tools):
        raise RuntimeError("Ollama is down")

    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "ticket"}]
    srv.compact_history(msgs, state, 4, down)
    summary = msgs[2]["content"]
    for heading in srv.SUMMARY_SECTIONS:
        assert heading in summary, heading
    assert "familiar/lag-1" in summary and "app.py" in summary
    assert state["compactions"] == 1


def test_three_compactions_then_a_fourth_opens_a_wip_pr(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 10)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 100_000)
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/5", ""))
    h = harness(
        reply("", call("write_file", path="new.py", content="x = 1\n"), prompt_eval_count=50),
        text_reply(SUMMARY),
        reply("", call("list_files"), prompt_eval_count=50),
        text_reply(SUMMARY),
        reply("", call("list_files"), prompt_eval_count=50),
        text_reply(SUMMARY),
        reply("", call("list_files"), prompt_eval_count=50),
    )
    h.run()
    body = h.linear.bodies("response")[-1]
    assert "3-compaction limit" in body
    assert "https://github.com/x/demo/pull/5" in body
    assert state["pr_url"] == "https://github.com/x/demo/pull/5"
    assert h.model.call_count == 7
    assert state["compactions"] == 3


def test_compaction_cap_survives_a_resumed_session(srv, state, harness, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 10)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 100_000)
    monkeypatch.setattr(srv, "create_draft_pr", lambda *a: ("https://github.com/x/demo/pull/6", ""))
    srv.tool_write_file(state, "new.py", "x = 1\n")
    state.update(compactions=3, prompt_tokens=50)
    h = harness(tool_reply(call("list_files")))
    h.run()
    assert h.model.call_count == 0
    assert "3-compaction limit" in h.linear.bodies("response")[-1]


def test_ollama_chat_returns_the_prompt_token_count(srv, monkeypatch):
    monkeypatch.setattr(srv, "http_json",
                        lambda *a, **k: (200, {"message": {"content": "ok"},
                                               "prompt_eval_count": 4321}))
    msg = srv.ollama_chat([], [])
    assert msg["prompt_eval_count"] == 4321
