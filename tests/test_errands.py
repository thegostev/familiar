"""LAG-1289: Familiar works a delegated Errand through the shared resolver.

An Errand (any non-dev `agent:<kind>` label) is claimed, worked through the
Kind's Blocks with the shared kinds.yaml and Guardrails, and ends with one
Result comment plus `agent:done` - or questions plus `needs-info`. No Work
copy and no PR. Dev Tickets keep the existing flow.

The fake Linear replaces `linear_gql`; the scripted model replaces the chat
call. Both are the same seams the other tests use.
"""

import pytest


class ScriptedChat:
    """Replaces the model call; records messages/tools and returns scripted replies.

    A reply is a string (one answer) or a dict (e.g. one with `tool_calls`).
    """

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.tools = []

    def __call__(self, messages, tools=None):
        self.requests.append(list(messages))
        self.tools.append(tools or [])
        if not self.replies:
            raise AssertionError("the Errand called the model more times than scripted")
        reply = self.replies.pop(0)
        if isinstance(reply, str):
            return {"content": reply}
        return reply


class ScriptedToolClient:
    """The shared MCP server's interface, held in memory for the Errand tests.

    It applies the same writes as the real server (comment, Document, label,
    Result comment + agent:done) to the fake Linear, so the test asserts what
    reached Linear, not the server's internals.
    """

    TOOLS = [
        ("web_search", "Search the web read-only and return results with source and date."),
        ("web_fetch", "Fetch one URL read-only and return its text and links."),
        ("linear_comment", "Post one comment on this Errand's own issue."),
        ("linear_document", "Create one Linear Document on this Errand's own issue."),
        ("linear_label_add", "Add one label to this Errand's own issue."),
        ("result_comment", "Post the one Result comment and add agent:done."),
    ]

    def __init__(self, linear):
        self.linear = linear
        self.calls = []

    def list_tools(self):
        return [{"name": name, "description": description,
                 "inputSchema": {"type": "object", "properties": {}}}
                for name, description in self.TOOLS]

    def call_tool(self, name, arguments=None):
        arguments = arguments or {}
        self.calls.append((name, dict(arguments)))
        issue = self.linear.issue_data["issue"]
        if name == "linear_comment":
            self.linear.comments.append(arguments["body"])
            self.linear.writes.append(("comment", arguments["body"]))
            return "posted"
        if name == "linear_label_add":
            self._add_label(issue, arguments["label"])
            return f"Label added: {arguments['label']}"
        if name == "linear_document":
            self.linear.documents.append(dict(arguments))
            return "https://linear.app/lage/document/long-notes"
        if name == "result_comment":
            self.linear.comments.append("<!-- agent:result -->\n" + arguments["body"])
            self.linear.writes.append(("comment", arguments["body"]))
            self._add_label(issue, "agent:done")
            return "Result comment posted and agent:done added."
        if name in ("web_search", "web_fetch"):
            return "web result (2026-03-14, example.com)"
        raise AssertionError(f"unexpected tool call {name}")

    def _add_label(self, issue, name):
        known = {"agent:done": "lbl-done", "needs-info": "lbl-info",
                 "agent:summarize": "lbl-summarize"}
        label_id = known.get(name, "lbl-" + name.split(":")[-1])
        current = [node["id"] for node in issue["labels"]["nodes"]]
        if label_id not in current:
            issue["labels"]["nodes"].append({"id": label_id, "name": name})
            current.append(label_id)
        self.linear.writes.append(("update", issue["id"], {"labelIds": current}))

    def close(self):
        pass


class FakeLinear:
    """Stands in for linear_gql: one issue, comments, labels, states, documents."""

    def __init__(self, issue):
        self.issue_data = issue
        self.comments = []
        self.writes = []          # ("comment", body) | ("update", id, input)
        self.labels_created = []
        self.documents = []

    def __call__(self, query, variables=None):
        if "comments(last" in query:
            return {"issue": {"comments": {"nodes": [{"body": b} for b in self.comments]}}}
        if "commentCreate" in query:
            body = variables["input"]["body"]
            self.comments.append(body)
            self.writes.append(("comment", body))
            return {"commentCreate": {"success": True}}
        if "issueUpdate" in query:
            self.writes.append(("update", variables["id"], variables["input"]))
            return {"issueUpdate": {"success": True}}
        if "issueLabelCreate" in query:
            name = variables["input"]["name"]
            self.labels_created.append(name)
            return {"issueLabelCreate": {"success": True,
                                         "issueLabel": {"id": f"new-{name}"}}}
        if "documentCreate" in query:
            self.documents.append(variables["input"])
            return {"documentCreate": {"success": True, "document": {
                "id": "doc-1", "slugId": "slug-1",
                "url": "https://linear.app/lage/document/long-notes"}}}
        if "viewer" in query:
            return {"viewer": {"id": "fam-user"}}
        return self.issue_data

    def updates(self, key):
        return [write[2] for write in self.writes
                if write[0] == "update" and key in write[2]]

    def result_comments(self):
        return [body for body in self.comments if "<!-- agent:result -->" in body]

    def claim_comments(self):
        return [body for body in self.comments if "<!-- agent:claim -->" in body]


def errand_issue(labels=("agent:summarize",), state="backlog",
                 delegate={"id": "fam-user", "name": "Familiar"}):
    known = {"agent:summarize": "lbl-summarize", "agent:done": "lbl-done",
             "needs-info": "lbl-info"}
    return {"issue": {
        "id": "iss-1", "identifier": "LAG-2", "title": "A course",
        "description": "Turn this course into notes: https://example.com/course",
        "url": "https://linear.app/lage/issue/LAG-2",
        "state": {"type": state, "name": state},
        "labels": {"nodes": [{"id": known.get(name, f"lbl-{name}"), "name": name}
                             for name in labels]},
        "delegate": delegate,
        "team": {"id": "team-1",
                 "labels": {"nodes": [
                     {"id": "lbl-summarize", "name": "agent:summarize"},
                     {"id": "lbl-done", "name": "agent:done"},
                     {"id": "lbl-info", "name": "needs-info"}]},
                 "states": {"nodes": [
                     {"id": "st-todo", "name": "Todo"},
                     {"id": "st-progress", "name": "In Progress"}]}},
    }}


def webhook_event(issue_id="iss-1"):
    return {"agentSession": {
        "id": "s1", "creator": {"id": "alex"},
        "issue": {"id": issue_id, "identifier": "LAG-2", "title": "A course"}}}


@pytest.fixture
def linear(srv, monkeypatch):
    fake = FakeLinear(errand_issue())
    monkeypatch.setattr(srv, "linear_gql", fake)
    return fake


def run_errand(srv, linear, chat, event=None, tool_client=None):
    """Drive one delegated Errand through the start gate; return the activities."""
    posted = []
    client = tool_client or ScriptedToolClient(linear)
    handled = srv.new_session("s1", event or webhook_event(),
                              post=lambda sid, content: posted.append(content),
                              chat=chat, tool_client=client)
    return handled, posted, client


def test_a_delegated_summarize_errand_posts_one_result_and_agent_done(srv, linear):
    chat = ScriptedChat(
        "**Verdict:** Worth doing.\n"
        "- The core idea is clear (2026-03-14, example.com).\n"
        "- It gives three concrete actions.\n"
        "- The advanced part needs a paid account.\n\n"
        "**Gaps / assumptions:**\n"
        "- Not verified: the current price.\n"
        "- Assumed: Alex wants the notes for work.")

    handled, posted, client = run_errand(srv, linear, chat)
    assert handled is False                    # the dev loop must not run

    assert len(linear.claim_comments()) == 1
    assert linear.claim_comments()[0].count("agent:summarize") == 1
    results = linear.result_comments()
    assert len(results) == 1                   # exactly one Result comment
    assert "**Verdict:**" in results[0]
    assert "**Gaps / assumptions:**" in results[0]
    assert "2026-03-14" in results[0]

    updates = [write[2] for write in linear.writes if write[0] == "update"]
    assert updates[0]["stateId"] == "st-progress"       # claimed (In Progress)
    done = [upd for upd in updates if "labelIds" in upd]
    assert "lbl-done" in done[-1]["labelIds"]
    assert "lbl-summarize" in done[-1]["labelIds"]      # Kind label is kept
    assert linear.labels_created == []                  # both labels already exist
    assert posted[-1]["body"].startswith("Errand done")


def test_an_errand_never_starts_a_work_copy_or_a_pr(srv, linear, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("an Errand must not start a Work copy")
    monkeypatch.setattr(srv, "tool_start_work", refuse)
    monkeypatch.setattr(srv, "create_draft_pr", refuse)

    handled, _, client = run_errand(srv, linear, ScriptedChat("**Verdict:** Done."))
    assert handled is False
    assert len(linear.result_comments()) == 1


def test_a_missing_input_asks_and_adds_needs_info(srv, linear):
    question = ("NIGHTLY_NEEDS_INFO:\n"
                "- Which course URL should I use?\n"
                "- Do you want notes or an outline?")
    handled, posted, client = run_errand(srv, linear, ScriptedChat(question))
    assert handled is False

    assert linear.result_comments() == []               # no Result, no agent:done
    assert len(linear.comments) == 2                    # claim + questions
    assert "Which course URL should I use?" in linear.comments[-1]
    updates = [write[2] for write in linear.writes if write[0] == "update"]
    assert updates[-1]["stateId"] == "st-todo"          # back to Todo
    label_updates = [upd for upd in updates if "labelIds" in upd]
    assert "lbl-info" in label_updates[-1]["labelIds"]  # added through the server
    assert not any("lbl-done" in (upd.get("labelIds") or []) for upd in updates)
    assert "needs-info" in posted[-1]["body"]


def test_a_delegated_issue_with_agent_done_is_refused_with_a_short_comment(srv, monkeypatch):
    fake = FakeLinear(errand_issue(labels=("agent:summarize", "agent:done")))
    monkeypatch.setattr(srv, "linear_gql", fake)

    handled, posted, client = run_errand(srv, fake, ScriptedChat())
    assert handled is False
    assert fake.comments == []
    assert fake.writes == []
    assert len(posted) == 1
    assert "agent:done" in posted[0]["body"]
    assert len(posted[0]["body"]) < 300                # short: one sentence of reason


def test_long_output_goes_to_a_document_linked_from_the_comment(srv, linear):
    chat = ScriptedChat("**Verdict:** Worth doing.\n"
                        "- One fact (2026-03-14, example.com).\n\n"
                        "NIGHTLY_DOCUMENT:\n# Long notes\n\nA long section.")
    run_errand(srv, linear, chat)

    assert len(linear.documents) == 1
    assert linear.documents[0]["title"].startswith("LAG-2:")
    assert len(linear.result_comments()) == 1
    assert "Long output: [" in linear.result_comments()[0]


def test_a_freestyle_errand_starts_the_comment_with_what_i_chose_and_why(srv, monkeypatch):
    fake = FakeLinear(errand_issue(labels=("agent:freestyle",)))
    monkeypatch.setattr(srv, "linear_gql", fake)
    chat = ScriptedChat(
        "What I chose and why: the two risks are the only urgent part.\n\n"
        "**Verdict:** Handle the risks first.\n"
        "- Risk one is real (2026-03-14, example.com).\n\n"
        "**Gaps / assumptions:**\n- Not verified: cost.\n- Assumed: deadline.")

    handled, posted, client = run_errand(srv, fake, chat)
    assert handled is False
    prompt = chat.requests[0][0]["content"]
    assert "Start with: What I chose and why" in prompt
    assert 'Begin the comment with "What I chose and why"' in prompt
    result = fake.result_comments()[0]
    assert result.split("\n", 1)[1].startswith("What I chose and why")


def test_the_prompt_carries_the_kind_blocks_guardrails_and_issue(srv, linear):
    chat = ScriptedChat("**Verdict:** Done.")
    run_errand(srv, linear, chat)

    prompt = chat.requests[0][0]["content"]
    assert "## Kind agent:summarize" in prompt
    assert "### Block notes (recipe)" in prompt
    assert "5-7 key ideas in plain words." in prompt
    assert "Errand output" in prompt                    # Heim/guardrails/errand-output.md
    assert "LAG-2: A course" in prompt
    assert "https://example.com/course" in prompt


def test_the_errand_lists_the_server_tools_with_their_instructions(srv, linear):
    chat = ScriptedChat("**Verdict:** Done.")
    _, _, client = run_errand(srv, linear, chat)

    # The runtime can list all six tools. Only web tools reach the model.
    specs = chat.tools[0]
    names = {spec["function"]["name"] for spec in specs}
    assert names == {"web_search", "web_fetch"}
    assert {t["name"] for t in client.list_tools()} == {"web_search", "web_fetch", "linear_comment",
                     "linear_document", "linear_label_add", "result_comment"}
    assert all(spec["function"]["description"].strip() for spec in specs)
    assert [name for name, _ in client.calls][-1] == "result_comment"


def test_a_research_errand_searches_and_fetches_through_the_server(srv, linear):
    chat = ScriptedChat(
        {"content": "", "tool_calls": [{"function": {
            "name": "web_search", "arguments": {"query": "a course"}}}]},
        {"content": "", "tool_calls": [{"function": {
            "name": "web_fetch",
            "arguments": {"url": "https://example.com/course"}}}]},
        "**Verdict:** Sourced.\n"
        "- A fact (2026-03-14, example.com).\n\n"
        "**Gaps / assumptions:**\n- Not verified: price.\n- Assumed: notes.")
    handled, posted, client = run_errand(srv, linear, chat)

    assert handled is False
    web_calls = [(name, args) for name, args in client.calls
                 if name in ("web_search", "web_fetch")]
    assert [name for name, _ in web_calls] == ["web_search", "web_fetch"]
    assert web_calls[0][1] == {"query": "a course"}
    assert web_calls[1][1] == {"url": "https://example.com/course"}
    assert len(linear.result_comments()) == 1
    assert "Sourced." in linear.result_comments()[0]


def test_a_refused_tool_call_is_feedback_not_a_crash(srv, linear):
    client = ScriptedToolClient(linear)
    original = client.call_tool

    def refuse(name, arguments=None):
        if name == "web_search":
            client.calls.append((name, arguments or {}))
            raise RuntimeError("Refused by the Gates: web_search needs web:read")
        return original(name, arguments)
    client.call_tool = refuse
    chat = ScriptedChat(
        {"content": "", "tool_calls": [{"function": {
            "name": "web_search", "arguments": {"query": "x"}}}]},
        "**Verdict:** Worked without the web.")
    handled, posted, _ = run_errand(srv, linear, chat, tool_client=client)

    assert handled is False
    second_turn = chat.requests[1][-1]
    assert second_turn["role"] == "tool"
    assert "Refused by the Gates" in second_turn["content"]
    assert len(linear.result_comments()) == 1


def test_a_dev_ticket_still_uses_the_dev_flow(srv, monkeypatch):
    fake = FakeLinear(errand_issue(labels=("agent:dev", "repo:demo")))
    monkeypatch.setattr(srv, "linear_gql", fake)
    monkeypatch.setattr(srv, "REGISTRY", {"demo": {"linear_projects": []}})
    started = {}
    monkeypatch.setattr(srv, "tool_start_work",
                        lambda state, repo: started.update(repo=repo) or "Work copy refused")
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", set())

    handled = srv.new_session("s1", webhook_event(), post=lambda *a: None,
                              chat=ScriptedChat())
    # The dev path continues past the Errand gate; it starts a Work copy.
    assert handled is False
    assert started.get("repo") == "demo"
    assert fake.result_comments() == []


def test_errand_rejects_another_delegate(srv, linear):
    linear.issue_data["issue"]["delegate"] = {"id": "other", "name": "Other"}
    run_errand(srv, linear, ScriptedChat("Never work this"))
    assert not linear.writes


def test_the_model_cannot_post_premature_results(srv, linear):
    chat = ScriptedChat({"tool_calls": [{"function": {
        "name": "result_comment", "arguments": {"body": "Premature"}}}]},
        "**Verdict:** Finished.")
    run_errand(srv, linear, chat)
    assert len(linear.result_comments()) == 1
    assert "Finished" in linear.result_comments()[0]
    assert linear.updates("stateId")[-1]["stateId"] == "st-todo"


def test_tool_loop_exhaustion_never_publishes_a_draft(srv, linear):
    chat = ScriptedChat(*[{"content": "Still working", "tool_calls": [{"function": {
        "name": "web_search", "arguments": {"query": "news"}}}]}] * 40)
    run_errand(srv, linear, chat)
    assert not linear.result_comments()


def test_tool_server_gets_configured_key_but_repo_commands_do_not(srv, monkeypatch):
    monkeypatch.setattr(srv.os, "environ", {})
    monkeypatch.setattr(srv, "OLLAMA_API_KEY", "from-config")
    monkeypatch.setitem(srv.token_state, "access", "current-token")
    monkeypatch.setenv("LINEAR_CLIENT_SECRET", "private")
    env = srv.tool_server_env()
    assert env.get("OLLAMA_API_KEY") == "from-config"
    assert env.get("LINEAR_ACCESS_TOKEN") == "current-token"
    assert "LINEAR_CLIENT_SECRET" not in env
    assert "OLLAMA_API_KEY" not in srv.os.environ
    monkeypatch.setenv("OLLAMA_API_KEY", "ambient")
    assert "OLLAMA_API_KEY" not in srv.clean_env()
    assert "LINEAR_ACCESS_TOKEN" not in srv.clean_env()
