"""Provider adapter tests (all requests and Keychain reads mocked)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import meta_fallback as mf
import server

class MetaTests(unittest.TestCase):
    def test_tool_history(self):
        msgs = [{"role": "system", "content": "rules"},
                {"role": "user", "content": "task"},
                {"role": "assistant", "tool_calls": [
                    {"function": {"name": "search", "arguments": {"query": "x"}}},
                    {"function": {"name": "search", "arguments": {"query": "y"}}}]},
                {"role": "tool", "tool_name": "search", "content": "result one"},
                {"role": "tool", "tool_name": "search", "content": "result two"}]
        translated = mf.payload_for(msgs, [{"function": {"name": "search",
                    "parameters": {"type": "object"}}}])
        self.assertEqual(translated["system"], "rules")
        calls = translated["messages"][1]["content"]
        results = translated["messages"][2]["content"]
        self.assertEqual([x["id"] for x in calls], [x["tool_use_id"] for x in results])
        self.assertEqual(translated["tools"][0]["input_schema"], {"type": "object"})
        msg = mf.normalize({"content": [{"type": "tool_use", "name": "search",
                                      "input": {"query": "z"}}],
                            "usage": {"input_tokens": 15}})
        self.assertEqual(msg["tool_calls"][0]["function"]["arguments"], {"query": "z"})

    def test_compacted_history_preserves_orphan_tool_outputs(self):
        payload = mf.payload_for(
            [{"role": "user", "content": "summary"},
             {"role": "tool", "tool_name": "read_file", "content": "historical data"}], [])
        self.assertIn("historical data", payload["messages"][0]["content"][1]["text"])

    def test_primary_success_does_not_spend_meta(self):
        with patch.object(server, "http_json", return_value=(200, {"message": {"content": "ok"}})), \
             patch.object(server.META_FALLBACK, "chat") as meta:
            self.assertEqual(server.ollama_chat([], [])["content"], "ok")
            meta.assert_not_called()

    def test_429_and_outage_retry_only_inference(self):
        for status in (429, 503):
            with patch.object(server, "http_json", return_value=(status, {})), \
                 patch.object(server, "META_FALLBACK_ENABLED", True), \
                 patch.object(server.META_FALLBACK, "chat", return_value={"content": "ok"}) as meta:
                self.assertEqual(server.ollama_chat([{"role": "user", "content": "task"}], [],
                                                    timeout=30)["content"], "ok")
                self.assertEqual(meta.call_count, 1)
                self.assertGreater(meta.call_args.kwargs["timeout"], 0)

    def test_bad_request_no_fallback(self):
        with patch.object(server, "http_json", return_value=(400, {"error": "bad"})), \
             patch.object(server.META_FALLBACK, "chat") as meta:
            with self.assertRaises(RuntimeError):
                server.ollama_chat([], [])
            meta.assert_not_called()

    def test_persistent_budget_and_no_second_request(self):
        with tempfile.TemporaryDirectory() as path, \
             patch.object(mf, "keychain_key", return_value="fake"), \
             patch.object(mf, "post", return_value={"content": [{"type": "text", "text": "ok"}]}) as post:
            self.assertEqual(mf.MetaFallback(path, 1).chat(
                [{"role": "user", "content": "task"}], [], timeout=10)["content"], "ok")
            with self.assertRaisesRegex(RuntimeError, "daily call cap"):
                mf.MetaFallback(path, 1).chat([{"role": "user", "content": "task"}], [], timeout=10)
            post.assert_called_once()

if __name__ == "__main__":
    unittest.main()
