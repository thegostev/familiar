"""Deterministic harness for the agent loop.

`run_loop` reaches outside through two seams: `chat` (the model) and `post`
(Linear activities). This module replaces both, so tests make no network
calls and never wait on a real model:

    h = LoopHarness(server, state, tool_reply(call("finish", summary="done")))
    h.run()
    assert h.linear.bodies("response") == ["done"]

Replies are consumed in order. Running out raises immediately, so a test
fails instead of falling through to the real model.
"""

from copy import deepcopy


class ScriptedModel:
    """Replaces `ollama_chat`. Records every request, returns scripted replies."""

    def __init__(self, *replies):
        self._replies = list(replies)
        self.requests = []  # [{"messages": [...], "tools": [...]}]

    def __call__(self, messages, tools):
        self.requests.append({"messages": deepcopy(messages), "tools": tools})
        if not self._replies:
            raise AssertionError(
                f"model called {len(self.requests)} times but the script has "
                f"{len(self.requests) - 1} replies"
            )
        reply = self._replies.pop(0)
        return reply(messages, tools) if callable(reply) else deepcopy(reply)

    @property
    def call_count(self):
        return len(self.requests)

    def messages_at(self, index):
        """Messages the model saw on call `index` (0-based)."""
        return self.requests[index]["messages"]


class LinearRecorder:
    """Replaces `post_activity`. Keeps every activity instead of sending it."""

    def __init__(self):
        self.activities = []  # [{"session": sid, "content": {...}}]

    def __call__(self, session_id, content):
        self.activities.append({"session": session_id, "content": deepcopy(content)})

    def of(self, type_):
        """Activity contents of one type, in order."""
        return [a["content"] for a in self.activities if a["content"].get("type") == type_]

    def bodies(self, type_=None):
        """Bodies in order, optionally filtered by activity type."""
        contents = self.of(type_) if type_ else [a["content"] for a in self.activities]
        return [c.get("body") for c in contents]

    @property
    def last(self):
        return self.activities[-1]["content"] if self.activities else None


class LoopHarness:
    """A session wired to a ScriptedModel and a LinearRecorder."""

    def __init__(self, server, state, *replies, session_id="harness"):
        self.server = server
        self.state = state
        self.session_id = session_id
        self.model = ScriptedModel(*replies)
        self.linear = LinearRecorder()
        state.setdefault("messages", [])
        server.sessions[session_id] = state

    def run(self, **kwargs):
        """Run one loop turn. Extra kwargs go to `run_loop` (e.g. max_steps)."""
        self.server.run_loop(
            self.session_id, chat=self.model, post=self.linear, **kwargs
        )
        return self

    @property
    def tool_messages(self):
        return [m for m in self.state["messages"] if m.get("role") == "tool"]


def reply(content="", *tool_calls, prompt_eval_count=None):
    """An Ollama assistant message, optionally with tool calls and a prompt token count."""
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = list(tool_calls)
    if prompt_eval_count is not None:
        message["prompt_eval_count"] = prompt_eval_count
    return message


def text_reply(content):
    """An assistant message with no tool calls (ends the loop)."""
    return reply(content)


def tool_reply(*tool_calls):
    """An assistant message that calls tools."""
    return reply("", *tool_calls)


def call(name, **arguments):
    """One Ollama tool call. Arguments are a dict, as Ollama sends them."""
    return {"function": {"name": name, "arguments": arguments}}
