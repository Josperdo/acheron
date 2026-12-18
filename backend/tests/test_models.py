"""Pivot P1 model groundwork: node/edge properties and stable escalation ids."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.models.graph_models import (
    Edge,
    EdgeType,
    EscalationEdge,
    EscalationHop,
    Node,
    NodeType,
)


def _escalation(rule: str = "app_owner_credential", narration: str = "n") -> EscalationEdge:
    return EscalationEdge(
        source="user-a",
        target="role-ga",
        type=EdgeType.ESCALATES_TO,
        rule=rule,
        narration=narration,
        hops=[
            EscalationHop(source="user-a", target="app-x", type=EdgeType.OWNS_APP, narration="a"),
            EscalationHop(source="app-x", target="role-ga", type=EdgeType.APP_HAS_ROLE, narration="b"),
        ],
    )


def test_properties_default_to_empty_so_existing_json_still_loads():
    node = Node(id="user-a", type=NodeType.IDENTITY, display_name="a")
    edge = Edge(source="user-a", target="app-x", type=EdgeType.OWNS_APP)
    assert node.properties == {}
    assert edge.properties == {}


def test_properties_keep_their_scalar_types():
    node = Node(
        id="sp-x",
        type=NodeType.SERVICE_PRINCIPAL,
        display_name="x",
        properties={
            "is_agent": True,
            "active_credential_count": 2,
            "credential_types": ["secret", "certificate"],
            "publisher": "contoso",
        },
    )
    assert node.properties["is_agent"] is True
    assert node.properties["active_credential_count"] == 2
    assert node.properties["credential_types"] == ["secret", "certificate"]


def test_properties_reject_nested_objects():
    with pytest.raises(ValidationError):
        Node(
            id="sp-x",
            type=NodeType.SERVICE_PRINCIPAL,
            display_name="x",
            properties={"nested": {"a": 1}},
        )


def test_new_pivot_enum_values_parse_from_wire_strings():
    assert NodeType("service_principal") is NodeType.SERVICE_PRINCIPAL
    assert NodeType("permission") is NodeType.PERMISSION
    for wire in ("HasServicePrincipal", "HasAppPermission", "HasDelegatedGrant", "SpHasRole"):
        assert EdgeType(wire).value == wire


def test_escalation_id_is_stable_and_ignores_narration():
    first = _escalation(narration="alice owns the app")
    second = _escalation(narration="renamed display name, same path")
    assert first.id == second.id
    assert len(first.id) == 16


def test_escalation_id_differs_for_different_paths():
    assert _escalation(rule="app_owner_credential").id != _escalation(rule="group_owner_escalation").id


def test_graph_endpoint_returns_unique_escalation_ids():
    response = TestClient(app).get("/graph")
    assert response.status_code == 200
    escalations = response.json()["escalation_edges"]
    ids = [e["id"] for e in escalations]
    assert escalations, "fixture should produce escalations"
    assert all(isinstance(i, str) and len(i) == 16 for i in ids)
    assert len(ids) == len(set(ids))

    # Stable across requests, not regenerated per call.
    again = [e["id"] for e in TestClient(app).get("/graph").json()["escalation_edges"]]
    assert ids == again


def test_path_length_counts_distinct_graph_edges_not_narration_steps():
    escalation = EscalationEdge(
        source="user-a",
        target="role-ga",
        type=EdgeType.ESCALATES_TO,
        rule="app_owner_credential",
        narration="n",
        hops=[
            EscalationHop(source="user-a", target="app-x", type=EdgeType.OWNS_APP, narration="a"),
            EscalationHop(source="app-x", target="role-ga", type=EdgeType.APP_HAS_ROLE, narration="b"),
            EscalationHop(source="user-a", target="app-x", type=EdgeType.CAN_ADD_CREDENTIAL, narration="c"),
            EscalationHop(source="user-a", target="role-ga", type=EdgeType.ESCALATES_TO, narration="d"),
        ],
    )
    assert len(escalation.hops) == 4
    assert escalation.path_length == 2
