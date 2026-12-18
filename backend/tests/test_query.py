"""Pivot P3: GraphQuery validation and the closed path executor, against the fixture."""

import networkx as nx
import pytest
from pydantic import ValidationError

from app.graph.builder import build_graph
from app.graph.query import GraphQuery, NodeFilter, QueryError, run_query
from app.ingestion.fixtures import load_fixture
from app.models.graph_models import EdgeType, NodeType, PrivilegeTier


@pytest.fixture(scope="module")
def graph() -> nx.MultiDiGraph:
    nodes, edges = load_fixture()
    return build_graph(nodes, edges)


def _to_global_admin(max_hops: int, **kwargs) -> GraphQuery:
    return GraphQuery(
        start=NodeFilter(type=NodeType.IDENTITY),
        target=NodeFilter(min_tier=PrivilegeTier.GLOBAL_ADMIN),
        max_hops=max_hops,
        **kwargs,
    )


# --- executor -----------------------------------------------------------------


def test_global_admin_within_3_hops(graph):
    result = run_query(graph, _to_global_admin(3))
    # alice: CanAddCredential -> app -> GA (2). grace: app -> SP -> tier-0 permission (3).
    assert result.matched_sources == ["user-alice", "user-grace"]


def test_global_admin_within_4_hops_adds_dana_and_eve(graph):
    result = run_query(graph, _to_global_admin(4))
    assert result.matched_sources == ["user-alice", "user-dana", "user-eve", "user-grace"]

    dana = next(p for p in result.paths if p.nodes[0] == "user-dana")
    assert dana.hops == 4
    assert [e.type for e in dana.edges] == [
        EdgeType.CAN_ADD_MEMBER,
        EdgeType.CAN_RESET_PASSWORD,
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
    ]


def test_application_administrator_is_global_admin_equivalent(graph):
    # App Admin can add credentials to *any* app, including one holding GA.
    result = run_query(graph, _to_global_admin(4))
    eve = next(p for p in result.paths if p.nodes[0] == "user-eve")
    assert eve.nodes == [
        "user-eve",
        "app-payroll-sync",
        "role-app-admin",
        "app-legacy-reporting",
        "role-global-admin",
    ]
    assert [e.type for e in eve.edges] == [
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
    ]


def test_tier0_permission_counts_as_global_admin(graph):
    result = run_query(graph, _to_global_admin(3))
    grace = next(p for p in result.paths if p.nodes[0] == "user-grace")
    assert grace.nodes[-1] == "perm-app-rolemanagement-readwrite-directory"
    assert grace.hops == 3


def test_owns_app_alone_is_not_an_attack_edge(graph):
    # frank owns LegacyReportingApp (which holds GA) but has no CanAddCredential edge.
    result = run_query(graph, _to_global_admin(6))
    assert "user-frank" not in result.matched_sources


def test_delegated_grants_are_not_escalation_hops(graph):
    result = run_query(
        graph,
        GraphQuery(start=NodeFilter(node_ref="sp-meeting-notes"), target=NodeFilter(), max_hops=6),
    )
    assert result.paths == []


def test_paths_sorted_shortest_first(graph):
    result = run_query(graph, _to_global_admin(4))
    hops = [p.hops for p in result.paths]
    assert hops == sorted(hops)
    assert hops[0] == 2


def test_node_ref_start(graph):
    result = run_query(
        graph,
        GraphQuery(start=NodeFilter(node_ref="user-alice"), target=NodeFilter(min_tier=PrivilegeTier.ELEVATED), max_hops=2),
    )
    assert result.matched_sources == ["user-alice"]
    assert result.matched_targets == ["role-global-admin", "role-security-admin"]


def test_shortest_only_keeps_minimum_per_pair(graph):
    # dana -> GA also exists at 4 hops only; alice has a 2-hop path. Both kept, one each.
    result = run_query(graph, _to_global_admin(6, shortest_only=True))
    pairs = [(p.nodes[0], p.nodes[-1]) for p in result.paths]
    assert len(pairs) == len(set(pairs))


def test_via_edge_types_restricts_traversal(graph):
    # Only credential + app-role edges: alice directly, eve via Application Administrator.
    # dana (needs CanAddMember/CanResetPassword) and grace (needs HasServicePrincipal) drop out.
    result = run_query(graph, _to_global_admin(6, via_edge_types=[EdgeType.CAN_ADD_CREDENTIAL, EdgeType.APP_HAS_ROLE]))
    assert result.matched_sources == ["user-alice", "user-eve"]


def test_limit_truncates_and_flags(graph):
    result = run_query(graph, GraphQuery(target=NodeFilter(min_tier=PrivilegeTier.ELEVATED), max_hops=6, limit=1))
    assert len(result.paths) == 1
    assert result.truncated is True


def test_unknown_node_ref_raises_query_error(graph):
    with pytest.raises(QueryError):
        run_query(graph, GraphQuery(start=NodeFilter(node_ref="user-nobody")))


# --- validation (the "constrain the LLM" half) ------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"max_hops": 0},
        {"max_hops": 7},
        {"limit": 0},
        {"limit": 51},
        {"target": {"min_tier": "god_mode"}},
        {"start": {"type": "computer"}},
        {"via_edge_types": ["OwnsApp"]},  # real edge type, but not traversable
        {"via_edge_types": ["HasDelegatedGrant"]},
        {"via_edge_types": []},
        {"start": {"node_ref": ""}},
        {"start": {"node_ref": "x" * 201}},
        {"cypher": "MATCH (n) DETACH DELETE n"},  # unknown fields rejected, not ignored
        {"start": {"type": "identity", "eval": "__import__('os')"}},
    ],
)
def test_invalid_queries_are_rejected(payload):
    with pytest.raises(ValidationError):
        GraphQuery.model_validate(payload)


def test_defaults_are_identity_to_privileged_within_4_hops():
    query = GraphQuery()
    assert query.start.type == NodeType.IDENTITY
    assert query.target.min_tier == PrivilegeTier.ELEVATED
    assert query.max_hops == 4
