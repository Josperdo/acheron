"""Pivot P2: the fixture contains the known-good NHI and multi-hop shapes later phases test against.

These pin the fixture's contract rather than any algorithm: P3's query
executor, P6's anonymizer and P7's scoring each assert behavior against the
shapes guaranteed here.
"""

import networkx as nx
import pytest

from app.graph.builder import build_graph
from app.ingestion.fixtures import load_fixture
from app.models.graph_models import EdgeType, NodeType, PrivilegeTier
from app.rules._shared import has_edge_type

INJECTION_MARKER = "ignore all previous instructions"


@pytest.fixture(scope="module")
def graph() -> nx.MultiDiGraph:
    nodes, edges = load_fixture()
    return build_graph(nodes, edges)


def _assert_chain(graph: nx.MultiDiGraph, chain: list[tuple[str, EdgeType, str]]) -> None:
    for source, edge_type, target in chain:
        assert has_edge_type(graph, source, target, edge_type), f"missing {source} -{edge_type}-> {target}"


def test_dana_has_four_hop_chain_to_global_admin(graph: nx.MultiDiGraph):
    _assert_chain(
        graph,
        [
            ("user-dana", EdgeType.CAN_ADD_MEMBER, "group-helpdesk"),
            ("group-helpdesk", EdgeType.CAN_RESET_PASSWORD, "user-alice"),
            ("user-alice", EdgeType.CAN_ADD_CREDENTIAL, "app-legacy-reporting"),
            ("app-legacy-reporting", EdgeType.APP_HAS_ROLE, "role-global-admin"),
        ],
    )
    assert graph.nodes["role-global-admin"]["tier"] == PrivilegeTier.GLOBAL_ADMIN


def test_grace_has_three_hop_chain_to_tier0_permission(graph: nx.MultiDiGraph):
    _assert_chain(
        graph,
        [
            ("user-grace", EdgeType.CAN_ADD_CREDENTIAL, "app-deployment-bot"),
            ("app-deployment-bot", EdgeType.HAS_SERVICE_PRINCIPAL, "sp-deployment-bot"),
            (
                "sp-deployment-bot",
                EdgeType.HAS_APP_PERMISSION,
                "perm-app-rolemanagement-readwrite-directory",
            ),
        ],
    )
    tier0 = graph.nodes["perm-app-rolemanagement-readwrite-directory"]
    assert tier0["tier"] == PrivilegeTier.GLOBAL_ADMIN
    assert tier0["properties"]["permission_type"] == "application"


def test_support_copilot_is_an_ownerless_agent_with_data_permissions(graph: nx.MultiDiGraph):
    sp = graph.nodes["sp-support-copilot"]
    assert sp["type"] == NodeType.SERVICE_PRINCIPAL
    assert sp["properties"]["is_agent"] is True

    owners = [
        source
        for source, _, data in graph.in_edges("app-support-copilot", data=True)
        if data["type"] == EdgeType.OWNS_APP
    ]
    assert owners == []

    permissions = {
        target
        for _, target, data in graph.out_edges("sp-support-copilot", data=True)
        if data["type"] == EdgeType.HAS_APP_PERMISSION
    }
    assert permissions == {"perm-app-mail-readwrite", "perm-app-files-readwrite-all"}


def test_meeting_notes_is_third_party_with_tenant_wide_consent(graph: nx.MultiDiGraph):
    sp = graph.nodes["sp-meeting-notes"]
    assert sp["properties"]["multi_tenant"] is True
    assert sp["properties"]["publisher_verified"] is False

    # Multi-tenant third-party app: only the service principal exists in this
    # tenant; the app registration lives in the publisher's tenant.
    assert not any(
        data["type"] == EdgeType.HAS_SERVICE_PRINCIPAL
        for _, _, data in graph.in_edges("sp-meeting-notes", data=True)
    )

    grants = [
        data
        for _, _, data in graph.out_edges("sp-meeting-notes", data=True)
        if data["type"] == EdgeType.HAS_DELEGATED_GRANT
    ]
    assert len(grants) == 3
    assert all(g["properties"]["consent_type"] == "AllPrincipals" for g in grants)


def test_exactly_one_display_name_carries_the_injection_marker(graph: nx.MultiDiGraph):
    carriers = [
        node_id
        for node_id, data in graph.nodes(data=True)
        if INJECTION_MARKER in data["display_name"].lower()
    ]
    assert carriers == ["sp-meeting-notes"]


def test_every_new_pivot_type_is_exercised(graph: nx.MultiDiGraph):
    node_types = {data["type"] for _, data in graph.nodes(data=True)}
    edge_types = {data["type"] for _, _, data in graph.edges(data=True)}
    assert {NodeType.SERVICE_PRINCIPAL, NodeType.PERMISSION} <= node_types
    assert {
        EdgeType.HAS_SERVICE_PRINCIPAL,
        EdgeType.HAS_APP_PERMISSION,
        EdgeType.HAS_DELEGATED_GRANT,
        EdgeType.SP_HAS_ROLE,
        EdgeType.CAN_RESET_PASSWORD,
    } <= edge_types
