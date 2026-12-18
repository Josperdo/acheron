import networkx as nx

from app.graph.builder import build_graph
from app.ingestion.fixtures import load_fixture
from app.models.graph_models import (
    Edge,
    EdgeType,
    Node,
    NodeType,
    PrivilegeTier,
)
from app.rules.app_owner_credential import find_app_owner_credential_paths
from app.rules.engine import run_all_rules
from app.rules.group_owner_escalation import find_group_owner_escalation_paths


def _fixture_graph() -> nx.MultiDiGraph:
    nodes, edges = load_fixture()
    return build_graph(nodes, edges)


def test_app_owner_credential_finds_alice_path():
    graph = _fixture_graph()
    escalations = find_app_owner_credential_paths(graph)

    assert len(escalations) == 2
    escalation = next(e for e in escalations if e.source == "user-alice")
    assert escalation.source == "user-alice"
    assert escalation.target == "role-global-admin"
    assert escalation.rule == "app_owner_credential"
    assert escalation.type == EdgeType.ESCALATES_TO
    assert escalation.narration

    assert len(escalation.hops) == 4
    first_hop, *_, last_hop = escalation.hops
    assert first_hop.source == "user-alice"
    assert first_hop.target == "app-legacy-reporting"
    assert first_hop.type == EdgeType.OWNS_APP
    assert last_hop.source == "user-alice"
    assert last_hop.target == "role-global-admin"
    assert last_hop.type == EdgeType.ESCALATES_TO
    assert {hop.type for hop in escalation.hops} == {
        EdgeType.OWNS_APP,
        EdgeType.APP_HAS_ROLE,
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.ESCALATES_TO,
    }


def test_group_owner_escalation_finds_bob_path():
    graph = _fixture_graph()
    escalations = find_group_owner_escalation_paths(graph)

    assert len(escalations) == 2
    escalation = next(e for e in escalations if e.source == "user-bob")
    assert escalation.source == "user-bob"
    assert escalation.target == "role-priv-role-admin"
    assert escalation.rule == "group_owner_escalation"
    assert escalation.type == EdgeType.ESCALATES_TO
    assert escalation.narration

    assert len(escalation.hops) == 3
    first_hop, *_, last_hop = escalation.hops
    assert first_hop.source == "user-bob"
    assert first_hop.target == "group-privileged-ops"
    assert first_hop.type == EdgeType.CAN_ADD_MEMBER
    assert last_hop.source == "user-bob"
    assert last_hop.target == "role-priv-role-admin"
    assert last_hop.type == EdgeType.ESCALATES_TO
    assert {hop.type for hop in escalation.hops} == {
        EdgeType.CAN_ADD_MEMBER,
        EdgeType.GROUP_HAS_ROLE,
        EdgeType.ESCALATES_TO,
    }


def test_run_all_rules_keeps_both_named_rules_unchanged():
    graph = _fixture_graph()
    named = [e for e in run_all_rules(graph) if e.rule != "graph_traversal"]

    assert len(named) == 4
    sources = {e.source for e in named}
    assert sources == {"user-alice", "user-bob", "user-eve"}


def test_alice_has_multiple_ranked_escalation_paths():
    graph = _fixture_graph()
    escalations = [e for e in run_all_rules(graph) if e.source == "user-alice"]

    assert len(escalations) == 2
    hop_counts = sorted(len(e.hops) for e in escalations)
    assert hop_counts == [3, 4]

    targets = {e.target for e in escalations}
    assert targets == {"role-security-admin", "role-global-admin"}


def test_app_owner_without_can_add_credential_does_not_escalate():
    nodes = [
        Node(id="user-x", type=NodeType.IDENTITY, display_name="x", tier=PrivilegeTier.STANDARD),
        Node(id="app-x", type=NodeType.RESOURCE, display_name="AppX", tier=PrivilegeTier.STANDARD),
        Node(id="role-x", type=NodeType.ROLE, display_name="Global Admin", tier=PrivilegeTier.GLOBAL_ADMIN),
    ]
    edges = [
        Edge(source="user-x", target="app-x", type=EdgeType.OWNS_APP),
        Edge(source="app-x", target="role-x", type=EdgeType.APP_HAS_ROLE),
    ]
    graph = build_graph(nodes, edges)

    assert find_app_owner_credential_paths(graph) == []


def test_app_owner_credential_to_standard_role_does_not_escalate():
    nodes = [
        Node(id="user-x", type=NodeType.IDENTITY, display_name="x", tier=PrivilegeTier.STANDARD),
        Node(id="app-x", type=NodeType.RESOURCE, display_name="AppX", tier=PrivilegeTier.STANDARD),
        Node(id="role-x", type=NodeType.ROLE, display_name="Reader", tier=PrivilegeTier.STANDARD),
    ]
    edges = [
        Edge(source="user-x", target="app-x", type=EdgeType.OWNS_APP),
        Edge(source="user-x", target="app-x", type=EdgeType.CAN_ADD_CREDENTIAL),
        Edge(source="app-x", target="role-x", type=EdgeType.APP_HAS_ROLE),
    ]
    graph = build_graph(nodes, edges)

    assert find_app_owner_credential_paths(graph) == []


def test_group_owner_escalation_to_standard_role_does_not_escalate():
    nodes = [
        Node(id="user-x", type=NodeType.IDENTITY, display_name="x", tier=PrivilegeTier.STANDARD),
        Node(id="group-x", type=NodeType.GROUP, display_name="GroupX", tier=PrivilegeTier.STANDARD),
        Node(id="role-x", type=NodeType.ROLE, display_name="Reader", tier=PrivilegeTier.STANDARD),
    ]
    edges = [
        Edge(source="user-x", target="group-x", type=EdgeType.CAN_ADD_MEMBER),
        Edge(source="group-x", target="role-x", type=EdgeType.GROUP_HAS_ROLE),
    ]
    graph = build_graph(nodes, edges)

    assert find_group_owner_escalation_paths(graph) == []


def test_group_member_of_without_can_add_member_does_not_escalate():
    nodes = [
        Node(id="user-x", type=NodeType.IDENTITY, display_name="x", tier=PrivilegeTier.STANDARD),
        Node(id="group-x", type=NodeType.GROUP, display_name="GroupX", tier=PrivilegeTier.STANDARD),
        Node(id="role-x", type=NodeType.ROLE, display_name="Priv Role Admin", tier=PrivilegeTier.ELEVATED),
    ]
    edges = [
        Edge(source="user-x", target="group-x", type=EdgeType.MEMBER_OF),
        Edge(source="group-x", target="role-x", type=EdgeType.GROUP_HAS_ROLE),
    ]
    graph = build_graph(nodes, edges)

    assert find_group_owner_escalation_paths(graph) == []
