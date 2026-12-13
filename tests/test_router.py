import pytest


def gql_with(labels, slug=None):
    def fake(query, variables=None):
        return {"issue": {"identifier": "LAG-1",
                          "labels": {"nodes": [{"name": n} for n in labels]},
                          "project": {"slugId": slug} if slug else None}}
    return fake


@pytest.fixture
def reg(srv, monkeypatch):
    monkeypatch.setattr(srv, "REGISTRY", {"a": {"linear_projects": ["p1"]}, "b": {"linear_projects": ["p2"]}})


def test_no_dev_label_refuses(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["Bug"], "p1"))
    repo, refusal = srv.start_gate_and_route("LAG-1")
    assert repo is None and "agent:dev" in refusal


def test_agent_dev_label_starts_the_run(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent:dev", "repo:b"], "p1"))
    assert srv.start_gate_and_route("LAG-1") == ("b", None)


def test_a_label_merely_containing_agent_dev_is_not_a_dev_label(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["my-agent:dev", "repo:b"], "p1"))
    repo, refusal = srv.start_gate_and_route("LAG-1")
    assert repo is None and "agent:dev" in refusal


def test_agent_infra_is_not_a_dev_label(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent-infra", "repo:b"], "p1"))
    repo, refusal = srv.start_gate_and_route("LAG-1")
    assert repo is None and "agent:dev" in refusal


def test_repo_label_wins_over_project(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent:dev", "repo:b"], "p1"))
    assert srv.start_gate_and_route("LAG-1") == ("b", None)


def test_unknown_repo_label_refuses(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent:dev", "repo:zzz"]))
    repo, refusal = srv.start_gate_and_route("LAG-1")
    assert repo is None and "repo:zzz" in refusal


def test_project_routes_to_repo(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent:dev"], "p2"))
    assert srv.start_gate_and_route("LAG-1") == ("b", None)


def test_no_route_refuses_instead_of_asking(srv, reg, monkeypatch):
    monkeypatch.setattr(srv, "linear_gql", gql_with(["agent:dev"], "other"))
    repo, refusal = srv.start_gate_and_route("LAG-1")
    assert repo is None
    assert "could not pick a repo" in refusal and "repo:<name>" in refusal


def test_actor_gate_blocks_others(srv, monkeypatch):
    posted = []
    monkeypatch.setattr(srv, "ALLOWED_ACTOR_IDS", {"alex"})
    monkeypatch.setattr(srv, "post_activity", lambda sid, c: posted.append(c))
    ev = {"agentSession": {"id": "s1", "creator": {"id": "bot"}, "issue": {"id": "i"}}}
    assert srv.new_session("s1", ev) is False
    assert "only take tasks from Alex" in posted[0]["body"]
