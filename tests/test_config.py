"""Config defaults, checked with FAMILIAR_ENV pointing at a missing file (conftest)."""


def test_cloud_model_default(srv):
    assert srv.OLLAMA_MODEL == "deepseek-v4.1-flash:cloud"


def test_num_ctx_default_matches_cloud_window(srv):
    # ADR 0005 compacts at min(COMPACT_AT, 70% of num_ctx); the cloud model's
    # window is 1,048,576, so the 70% limit must not throttle a 200k budget.
    assert srv.OLLAMA_NUM_CTX == 1048576
    assert srv.OLLAMA_NUM_CTX * 0.7 > 200_000


def test_budget_defaults_are_two_hours_and_150_steps(srv):
    assert srv.MAX_STEPS == 150
    assert srv.TURN_TIMEOUT == 7200
    assert srv.COMPACT_AT == 200000
    assert srv.MAX_COMPACTIONS == 3


def test_compaction_threshold_uses_the_smaller_limit(srv, monkeypatch):
    monkeypatch.setattr(srv, "COMPACT_AT", 200_000)
    monkeypatch.setattr(srv, "OLLAMA_NUM_CTX", 100_000)
    assert srv.compact_at_tokens() == 70_000


def test_token_estimate_is_chars_over_four(srv):
    assert srv.estimate_tokens([{"content": "x" * 400}]) == 100


def test_guide_allowlist_is_the_three_method_guides(srv):
    # Stack guides are injected, never loaded (ADR 0010). `split` arrives with M4.
    assert srv.GUIDES == {"tdd", "debug", "heim"}


def test_token_estimate_counts_tool_call_arguments(srv):
    # write_file puts the file body in tool_calls, not in content.
    msgs = [{"content": "", "tool_calls": [
        {"function": {"name": "write_file", "arguments": {"content": "x" * 400}}}]}]
    assert srv.estimate_tokens(msgs) >= 100
