"""M3 (Lean prompt + Guides): six guardrails, three questions, one-line tools.

ADR 0010: the system prompt is built from GUARDRAILS and ASK_USER_CASES, Guides
stay in `guides/` behind the load_guide allowlist, and every tool description is
one line.
"""


def test_system_prompt_is_built_from_six_guardrails(srv):
    assert len(srv.GUARDRAILS) == 6
    for guardrail in srv.GUARDRAILS:
        assert guardrail in srv.SYSTEM_PROMPT


def test_system_prompt_names_the_three_ask_user_cases(srv):
    assert len(srv.ASK_USER_CASES) == 3
    for case in srv.ASK_USER_CASES:
        assert case in srv.SYSTEM_PROMPT


def test_system_prompt_stays_lean(srv):
    assert len(srv.SYSTEM_PROMPT) <= 2400


def test_dependencies_are_added_when_justified(srv):
    text = srv.SYSTEM_PROMPT.lower()
    assert "justify it in the pr body" in text
    assert "do without it" not in text


def test_rules_allow_a_justified_dependency(srv):
    text = srv.RULES_PATH.read_text().lower()
    assert "justify it in the pr body" in text
    assert "do without it" not in text


def test_every_tool_description_is_one_short_line(srv):
    for name, (_, description, _) in srv.TOOLS.items():
        assert description.strip(), name
        assert "\n" not in description, name
        assert len(description) <= 100, (name, len(description))


def test_every_tool_parameter_has_a_one_line_description(srv):
    for name, (_, _, props) in srv.TOOLS.items():
        for param, spec in props.items():
            assert spec.get("description"), f"{name}.{param}"
            assert "\n" not in spec["description"], f"{name}.{param}"


def test_load_guide_refuses_stack_guides_and_unknown_names(srv, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "GUIDES_DIR", tmp_path)
    for name in srv.stack.STACK_GUIDES | {"rm-rf"}:
        assert "Unknown guide" in srv.tool_load_guide({}, name)


def test_load_guide_serves_the_split_guide(srv):
    text = srv.tool_load_guide({}, "split")
    assert "Unknown guide" not in text
    assert "create_sub_ticket" in text
    assert "acceptance" in text.lower()


def test_allowed_guides_exist_in_the_code_repo(srv):
    for name in srv.GUIDES:
        guide = srv.GUIDES_DIR / f"{name}.md"
        assert guide.is_file(), f"missing guide: {guide}"
        assert len(guide.read_text().splitlines()) <= 40, f"{guide} is over 40 lines"
