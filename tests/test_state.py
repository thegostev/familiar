def test_session_round_trip(srv, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "STATE_DIR", tmp_path)
    srv.sessions["abc-123"] = {"messages": [{"role": "user", "content": "hi"}], "repo": "demo"}
    srv.save_session("abc-123")
    del srv.sessions["abc-123"]
    assert srv.load_session("abc-123")
    assert srv.sessions["abc-123"]["repo"] == "demo"


def test_dev_rules_come_from_the_shared_guardrails_folder(srv):
    from pathlib import Path
    assert Path(srv.RULES_PATH) == Path(srv.GUARDRAILS_DIR) / "dev.md"
    assert "Keep changes small" in Path(srv.RULES_PATH).read_text()


def test_system_prompt_lists_registry_and_rules(srv, monkeypatch, tmp_path):
    rules = tmp_path / "rules.md"
    rules.write_text("- Use pathlib.")
    monkeypatch.setattr(srv, "RULES_PATH", rules)
    monkeypatch.setattr(srv, "REGISTRY", {"demo": {"github": "x/demo"}})
    text = srv.system_prompt()
    assert "- demo: x/demo" in text and "Use pathlib." in text


def test_host_gate(srv, monkeypatch):
    monkeypatch.setattr(srv, "local_host", lambda: "macbook")
    monkeypatch.setitem(srv.ENV, "FAMILIAR_HOST", "mac-mini")
    assert srv.host_allowed() is False
    monkeypatch.setattr(srv, "local_host", lambda: "mac-mini")
    assert srv.host_allowed() is True
