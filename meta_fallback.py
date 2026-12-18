"""Bounded Meta Messages API failover; no tools executed in this adapter."""
import datetime
import fcntl
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ENDPOINT = "https://api.meta.ai/v1/messages"
MODEL = "muse-ember-1.1"
MAX_BYTES = 512_000
MAX_OUTPUT = 8192


def keychain_key():
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "META_API_KEY", "-w"],
            capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("Meta fallback key unavailable in macOS Keychain") from None
    if not result.stdout.strip():
        raise RuntimeError("Meta fallback key unavailable in macOS Keychain")
    return result.stdout.strip()


def payload_for(messages, tools):
    """Translate Ollama history into Messages content blocks, matching tool results in order."""
    system, history, pending = [], [], []

    def add(role, blocks):
        if not blocks:
            return
        if history and history[-1]["role"] == role:
            history[-1]["content"].extend(blocks)
        else:
            history.append({"role": role, "content": blocks})

    def flush_pending():
        while pending:
            ident, _ = pending.pop(0)
            add("user", [{"type": "tool_result", "tool_use_id": ident,
                          "content": "Tool was not executed in the previous turn.", "is_error": True}])

    for index, message in enumerate(messages):
        role = message["role"]
        content = str(message.get("content") or "")
        if role == "tool":
            name = message.get("tool_name")
            if not pending:
                # Familiar compaction preserves recent tool outputs but discards the
                # assistant calls. Retain them as historical data, never invented calls.
                add("user", [{"type": "text", "text":
                              f"Historical tool output ({name or 'unknown'}):\n{content}"}])
                continue
            if name and name != pending[0][1]:
                raise RuntimeError("Meta fallback cannot match tool result to previous call")
            ident, _ = pending.pop(0)
            add("user", [{"type": "tool_result", "tool_use_id": ident, "content": content}])
            continue
        flush_pending()
        if role == "system":
            system.append(content)
            continue
        if role not in ("assistant", "user"):
            raise RuntimeError("Meta fallback unsupported message role")
        blocks = [{"type": "text", "text": content}] if content else []
        if role == "assistant":
            for number, call in enumerate(message.get("tool_calls") or []):
                fn = call["function"]
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                if not isinstance(args, dict):
                    raise RuntimeError("Meta fallback tool arguments must be an object")
                ident = f"toolu_familiar_{index}_{number}"
                pending.append((ident, fn["name"]))
                blocks.append({"type": "tool_use", "id": ident, "name": fn["name"], "input": args})
        add(role, blocks)
    flush_pending()
    if not history or history[0]["role"] != "user":
        raise RuntimeError("Meta fallback history must begin with a user message")
    payload = {"model": MODEL, "max_tokens": MAX_OUTPUT, "messages": history}
    if system:
        payload["system"] = "\n\n".join(system)
    if tools:
        payload["tools"] = [{"name": t["function"]["name"],
                             "description": t["function"].get("description", ""),
                             "input_schema": t["function"].get("parameters") or {"type": "object"}}
                            for t in tools]
    if len(json.dumps(payload).encode()) > MAX_BYTES:
        raise RuntimeError("Meta fallback context exceeds its request size limit")
    return payload


def normalize(data):
    if data.get("stop_reason") in ("max_tokens", "refusal"):
        raise RuntimeError("Meta fallback response incomplete or refused")
    text, calls = [], []
    for block in data.get("content") or []:
        if block.get("type") == "text":
            text.append(block.get("text") or "")
        elif block.get("type") == "tool_use":
            arguments = block.get("input")
            if not isinstance(arguments, dict) or not block.get("name"):
                raise RuntimeError("Meta fallback returned an invalid tool call")
            calls.append({"function": {"name": block["name"], "arguments": arguments}})
    if not text and not calls:
        raise RuntimeError("Meta fallback returned no usable content")
    msg = {"content": "\n".join(text), "prompt_eval_count": int(
        (data.get("usage") or {}).get("input_tokens") or 0)}
    if calls:
        msg["tool_calls"] = calls
    return msg


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post(payload, key, timeout):
    request = urllib.request.Request(
        ENDPOINT, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "anthropic-version": "2023-06-01"}, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Meta fallback HTTP {error.code}") from None
    except (OSError, ValueError):
        raise RuntimeError("Meta fallback transport or response failure") from None


class MetaFallback:
    def __init__(self, state_dir, max_calls=30):
        self.state_dir = Path(state_dir)
        self.max_calls = max(0, min(100, max_calls))

    def reserve(self):
        """One process-safe, persistent daily cap. Reserve before sending the request."""
        day = datetime.date.today().isoformat()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / f"meta-budget-{day}.json"
        try:
            with (self.state_dir / "meta-budget.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    count = json.loads(path.read_text())["calls"]
                except FileNotFoundError:
                    count = 0
                if type(count) is not int or count < 0:
                    raise ValueError("invalid Meta ledger")
                if count >= self.max_calls:
                    raise RuntimeError("Meta fallback daily call cap reached")
                with tempfile.NamedTemporaryFile(mode="w", dir=self.state_dir, delete=False) as f:
                    json.dump({"calls": count + 1}, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(f.name, path)
        except (OSError, ValueError, TypeError, KeyError):
            raise RuntimeError("Meta fallback ledger unavailable") from None

    def chat(self, messages, tools, *, timeout):
        deadline = time.monotonic() + timeout
        payload = payload_for(messages, tools)
        key = keychain_key()
        self.reserve()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Meta fallback time budget exhausted")
        return normalize(post(payload, key, remaining))
