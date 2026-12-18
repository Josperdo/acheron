"""Pivot P7: NHI risk scoring, plus the read-only guarantee on ingestion code."""

import re
from pathlib import Path

import networkx as nx
import pytest
from fastapi.testclient import TestClient

from app.graph.builder import build_graph
from app.ingestion.fixtures import load_fixture
from app.main import app
from app.models.graph_models import Edge, EdgeType, Node, NodeType, PrivilegeTier
from app.nhi.permissions import classify_graph_permission
from app.nhi.scoring import (
    ESCALATION_ENTRY_POINTS,
    ESCALATION_ENTRY_PRIVILEGED_POINTS,
    MAX_SCORE,
    RiskBand,
    band_for,
    score_all,
    score_service_principal,
)


@pytest.fixture(scope="module")
def graph() -> nx.MultiDiGraph:
    return build_graph(*load_fixture())


# --- fixture scores (table-driven) ------------------------------------------------


@pytest.mark.parametrize(
    ("sp_id", "score", "band", "factors"),
    [
        (
            "sp-legacy-reporting",
            80,
            RiskBand.CRITICAL,
            {"privileged_role", "escalation_entry_point", "client_secret", "long_lived_secret", "multiple_credentials"},
        ),
        ("sp-deployment-bot", 65, RiskBand.HIGH, {"tier0_app_permission", "escalation_entry_point"}),
        ("sp-support-copilot", 45, RiskBand.MEDIUM, {"high_impact_permission", "ai_agent", "no_human_owner", "client_secret"}),
        ("sp-meeting-notes", 35, RiskBand.MEDIUM, {"tenant_wide_consent", "no_human_owner", "multi_tenant"}),
    ],
)
def test_fixture_service_principal_scores(graph, sp_id, score, band, factors):
    result = score_service_principal(graph, sp_id)
    assert result.score == score
    assert result.band == band
    assert {f.code for f in result.factors} == factors
    assert result.score == sum(f.points for f in result.factors)
    assert all(f.reason for f in result.factors)


def test_score_all_covers_every_sp_riskiest_first(graph):
    scores = score_all(graph)
    sp_ids = {n for n, d in graph.nodes(data=True) if d["type"] == NodeType.SERVICE_PRINCIPAL}
    assert {s.node_id for s in scores} == sp_ids
    assert [s.score for s in scores] == sorted((s.score for s in scores), reverse=True)


def test_reasons_never_name_users(graph):
    for score in score_all(graph):
        for factor in score.factors:
            assert "@" not in factor.reason
            assert not re.search(r"\b(alice|bob|carol|dana|eve|frank|grace|henry)\b", factor.reason, re.I)


def test_injection_display_name_stays_data(graph):
    notes = score_service_principal(graph, "sp-meeting-notes")
    assert "ignore all previous instructions" in notes.display_name  # shown as-is, React escapes it
    assert all("ignore" not in f.reason for f in notes.factors)  # never copied into reasons


@pytest.mark.parametrize(
    ("score", "band"),
    [(0, RiskBand.LOW), (24, RiskBand.LOW), (25, RiskBand.MEDIUM), (49, RiskBand.MEDIUM),
     (50, RiskBand.HIGH), (74, RiskBand.HIGH), (75, RiskBand.CRITICAL), (100, RiskBand.CRITICAL)],
)
def test_band_boundaries(score, band):
    assert band_for(score) == band


# --- synthetic cases --------------------------------------------------------------


def _worst_case_graph(is_agent: bool) -> nx.MultiDiGraph:
    props = {
        "is_agent": is_agent,
        "multi_tenant": True,
        "publisher_verified": False,
        "credential_types": ["secret"],
        "active_credential_count": 3,
        "secret_max_lifetime_days": 3650,
    }
    nodes = [
        Node(id="sp", type=NodeType.SERVICE_PRINCIPAL, display_name="Everything", properties=props),
        Node(id="p0", type=NodeType.PERMISSION, display_name="Directory.ReadWrite.All", tier=PrivilegeTier.GLOBAL_ADMIN),
        Node(id="p1", type=NodeType.PERMISSION, display_name="Mail.ReadWrite", tier=PrivilegeTier.ELEVATED),
        Node(id="ga", type=NodeType.ROLE, display_name="Global Administrator", tier=PrivilegeTier.GLOBAL_ADMIN),
    ]
    edges = [
        Edge(source="sp", target="p0", type=EdgeType.HAS_APP_PERMISSION),
        Edge(source="sp", target="p1", type=EdgeType.HAS_APP_PERMISSION),
        Edge(source="sp", target="p1", type=EdgeType.HAS_DELEGATED_GRANT, properties={"consent_type": "AllPrincipals"}),
        Edge(source="sp", target="ga", type=EdgeType.SP_HAS_ROLE),
    ]
    return build_graph(nodes, edges)


def test_score_is_capped_at_100():
    result = score_service_principal(_worst_case_graph(is_agent=True), "sp")
    assert sum(f.points for f in result.factors) > MAX_SCORE
    assert result.score == MAX_SCORE
    assert result.band == RiskBand.CRITICAL


def _entry_point_graph(permission_tier: PrivilegeTier) -> nx.MultiDiGraph:
    """A standard user owns (and so can add credentials to) an app whose SP holds one app permission."""
    nodes = [
        Node(id="u", type=NodeType.IDENTITY, display_name="someone"),
        Node(id="app", type=NodeType.RESOURCE, display_name="App"),
        Node(id="sp", type=NodeType.SERVICE_PRINCIPAL, display_name="App"),
        Node(id="p", type=NodeType.PERMISSION, display_name="Some.Permission", tier=permission_tier),
    ]
    edges = [
        Edge(source="u", target="app", type=EdgeType.OWNS_APP),
        Edge(source="u", target="app", type=EdgeType.CAN_ADD_CREDENTIAL),
        Edge(source="app", target="sp", type=EdgeType.HAS_SERVICE_PRINCIPAL),
        Edge(source="sp", target="p", type=EdgeType.HAS_APP_PERMISSION),
    ]
    return build_graph(nodes, edges)


@pytest.mark.parametrize(
    ("permission_tier", "points"),
    [(PrivilegeTier.ELEVATED, ESCALATION_ENTRY_POINTS), (PrivilegeTier.GLOBAL_ADMIN, ESCALATION_ENTRY_PRIVILEGED_POINTS)],
)
def test_entry_point_weighs_more_when_sp_is_privileged(permission_tier, points):
    result = score_service_principal(_entry_point_graph(permission_tier), "sp")
    entry = next(f for f in result.factors if f.code == "escalation_entry_point")
    assert entry.points == points


def test_agent_factor_needs_another_risk():
    nodes = [Node(id="sp", type=NodeType.SERVICE_PRINCIPAL, display_name="Idle agent", properties={"is_agent": True})]
    result = score_service_principal(build_graph(nodes, []), "sp")
    assert "ai_agent" not in {f.code for f in result.factors}
    assert {f.code for f in result.factors} == {"no_human_owner"}


def test_permission_classification():
    assert classify_graph_permission("RoleManagement.ReadWrite.Directory") == PrivilegeTier.GLOBAL_ADMIN
    assert classify_graph_permission("Files.ReadWrite.All") == PrivilegeTier.ELEVATED
    assert classify_graph_permission("User.Read") == PrivilegeTier.STANDARD


def test_graph_endpoint_serves_scores():
    body = TestClient(app).get("/graph").json()
    assert [s["node_id"] for s in body["nhi_scores"]][:2] == ["sp-legacy-reporting", "sp-deployment-bot"]
    assert set(body["nhi_scores"][0]) == {"node_id", "display_name", "is_agent", "score", "band", "factors"}


# --- read-only guarantee ----------------------------------------------------------

INGESTION_DIR = Path(__file__).resolve().parents[1] / "app" / "ingestion"
# Graph write verbs, plus the SDK's write helpers on request builders
# (e.g. service_principals.by_service_principal_id(x).add_password(...)).
WRITE_CALL = re.compile(
    r"\.(post|patch|put|delete|add_password|add_key|remove_password|remove_key|restore)\s*\(",
    re.IGNORECASE,
)


def test_ingestion_code_makes_no_write_calls():
    files = sorted(INGESTION_DIR.rglob("*.py"))
    assert files, "ingestion package not found"
    offenders = [
        f"{path.name}:{lineno}: {line.strip()}"
        for path in files
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if WRITE_CALL.search(line)
    ]
    assert offenders == []
