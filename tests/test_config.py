"""Config defaults, checked with FAMILIAR_ENV pointing at a missing file (conftest)."""


def test_cloud_model_default(srv):
    assert srv.OLLAMA_MODEL == "deepseek-v4.1-flash:1214-cloud"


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


def test_compaction_keeps_six_tool_results_and_the_fixed_sections(srv):
    assert srv.KEEP_TOOL_RESULTS == 6
    assert srv.SUMMARY_SECTIONS == (
        "## Done", "## Current state", "## Next", "## Assumptions", "## Files touched")


def test_guide_allowlist_is_the_four_method_guides(srv):
    # Stack guides are injected, never loaded (ADR 0010). `split` arrives with Sub-tickets.
    assert srv.GUIDES == {"tdd", "debug", "heim", "split"}
