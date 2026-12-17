"""Pivot P5.5: traversal-based escalation paths, merged into the rule engine."""

import networkx as nx
import pytest

from app.graph.builder import build_graph
from app.ingestion.fixtures import load_fixture
from app.models.graph_models import EdgeType
from app.rules.engine import run_all_rules
from app.rules.graph_traversal import RULE_NAME, find_traversal_paths


@pytest.fixture(scope="module")
def graph() -> nx.MultiDiGraph:
    nodes, edges = load_fixture()
    return build_graph(nodes, edges)


@pytest.fixture(scope="module")
def escalations(graph):
    return run_all_rules(graph)


def _pairs(escalations):
    return {(e.source, e.target, e.rule) for e in escalations}


def test_engine_adds_exactly_the_multi_hop_paths_rules_miss(escalations):
    traversal = {(s, t) for s, t, rule in _pairs(escalations) if rule == RULE_NAME}
    assert traversal == {
        ("user-dana", "role-global-admin"),
        ("user-dana", "role-security-admin"),
        ("user-eve", "role-global-admin"),
        ("user-grace", "role-priv-role-admin"),
        ("user-grace", "perm-app-rolemanagement-readwrite-directory"),
    }


def test_paths_named_rules_explain_are_not_duplicated(escalations):
    # alice->GA, alice->Security Admin, bob->PRA, eve->App Admin are rule 1/2 paths;
    # traversal finds them too but must defer to the named rule's narration.
    signatures = [(e.source, e.target) for e in escalations]
    assert len(signatures) == len(set(signatures))
    by_pair = {(e.source, e.target): e.rule for e in escalations}
    assert by_pair[("user-alice", "role-global-admin")] == "app_owner_credential"
    assert by_pair[("user-eve", "role-app-admin")] == "app_owner_credential"
    assert by_pair[("user-bob", "role-priv-role-admin")] == "group_owner_escalation"


def test_traversal_hops_are_real_graph_edges_plus_summary(escalations):
    eve = next(e for e in escalations if e.source == "user-eve" and e.target == "role-global-admin")
    assert eve.path_length == 4
    assert [h.type for h in eve.hops] == [
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
        EdgeType.ESCALATES_TO,
    ]
    assert "can add credentials to any app" in eve.hops[2].narration
    assert eve.hops[-1].narration.endswith("effectively becomes Global Administrator")


def test_permission_targets_say_gains(escalations):
    grace = next(
        e
        for e in escalations
        if e.source == "user-grace" and e.target == "perm-app-rolemanagement-readwrite-directory"
    )
    assert grace.hops[-1].narration.endswith("effectively gains RoleManagement.ReadWrite.Directory")


def test_only_identities_start_traversal_paths(graph):
    starts = {e.source for e in find_traversal_paths(graph)}
    assert all(graph.nodes[s]["type"] == "identity" for s in starts)


def test_traversal_ids_are_unique_and_stable(graph):
    first = [e.id for e in find_traversal_paths(graph)]
    second = [e.id for e in find_traversal_paths(graph)]
    assert first == second
    assert len(first) == len(set(first))
