"""P9: explain & remediate. Templates cover every fixture finding, code carries no tenant text,
the LLM sees only pseudonymized facts, and nothing anywhere executes or writes."""

import asyncio
import json
import pathlib
import re

import networkx as nx
import pytest
from fastapi.testclient import TestClient

from app.graph.builder import build_graph
from app.ingestion.fixtures import load_fixture
from app.llm.anonymize import Pseudonymizer
from app.llm.providers import LLMUnavailable
from app.main import app
from app.models.graph_models import Edge, EdgeType, Node, NodeType, PrivilegeTier
from app.nhi.permissions import PERMISSION_NAME_PATTERN
from app.nhi.scoring import score_all
from app.remediation.explain import (
    AI_OFF_NOTICE,
    AI_UNAVAILABLE_NOTICE,
    explain,
    path_subject,
    service_principal_subject,
)
from app.remediation.templates import (
    FixAction,
    edge_key,
    fixes_for_path,
    render_powershell,
    render_terraform,
)
from app.rules.engine import run_all_rules

client = TestClient(app)
INJECTION_MARKER = "ignore all previous instructions"


@pytest.fixture(scope="module")
def graph() -> nx.MultiDiGraph:
    return build_graph(*load_fixture())


class FakeProvider:
    name = "fake"

    def __init__(self, *outputs):
        self._outputs = list(outputs)
        self.calls: list[dict] = []

    async def complete_json(self, system, user, schema):
        self.calls.append({"system": system, "user": user, "schema": schema})
        out = self._outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def _all_subjects(graph):
    subjects = [path_subject(graph, e) for e in run_all_rules(graph)]
    subjects += [service_principal_subject(graph, s) for s in score_all(graph)]
    return subjects


def _code(fixes) -> str:
    return render_powershell(fixes) + (render_terraform(fixes) or "")


def _tenant_text(graph) -> set[str]:
    """Display names that must never appear in generated code (permission names may)."""
    return {
        d["display_name"]
        for _, d in graph.nodes(data=True)
        if not (d["type"] == NodeType.PERMISSION and PERMISSION_NAME_PATTERN.match(d["display_name"]))
    }


# --- coverage ("done when": every fixture finding yields a template) -----------------


def test_every_fixture_escalation_gets_an_actionable_fix(graph):
    escalations = run_all_rules(graph)
    assert escalations
    for escalation in escalations:
        fixes = path_subject(graph, escalation).fixes
        assert any(f.action != FixAction.REVIEW for f in fixes), escalation.id
        path_edges = {edge_key(h.type, h.source, h.target) for h in escalation.hops}
        for fix in fixes:
            assert set(fix.addresses) <= path_edges


def test_every_fired_nhi_factor_is_addressed(graph):
    for score in score_all(graph):
        fixes = service_principal_subject(graph, score).fixes
        addressed = {code for fix in fixes for code in fix.addresses}
        assert {f.code for f in score.factors} <= addressed, score.node_id


def test_fix_ids_are_sequential_and_terraform_names_unique(graph):
    for subject in _all_subjects(graph):
        assert [f.id for f in subject.fixes] == [f"fix-{i}" for i in range(1, len(subject.fixes) + 1)]
        terraform = render_terraform(subject.fixes) or ""
        names = re.findall(r'^resource "\w+" "(\w+)"', terraform, re.M)
        assert len(names) == len(set(names))
        assert terraform.count('data "azuread_service_principal" "msgraph"') <= 1


# --- generated code safety -----------------------------------------------------------


def test_generated_code_never_contains_tenant_text(graph):
    forbidden = _tenant_text(graph)
    for subject in _all_subjects(graph):
        code = _code(subject.fixes)
        assert "@" not in code.replace("@odata", "")
        assert INJECTION_MARKER not in code
        for name in forbidden:
            assert name not in code, name


def test_every_destructive_command_is_whatif(graph):
    for subject in _all_subjects(graph):
        for line in render_powershell(subject.fixes).splitlines():
            if re.search(r"\b(Remove|Update|New|Set)-Mg", line):
                assert "-WhatIf" in line, line


def test_hostile_ids_and_permission_names_become_placeholders():
    nodes = [
        Node(id="sp-x'; Stop-Computer; '", type=NodeType.SERVICE_PRINCIPAL, display_name="evil\nRemove-Everything"),
        Node(id="perm-x", type=NodeType.PERMISSION, display_name="Mail.Read'; Stop-Computer", tier=PrivilegeTier.ELEVATED),
    ]
    g = build_graph(nodes, [Edge(source=nodes[0].id, target="perm-x", type=EdgeType.HAS_APP_PERMISSION)])
    fixes = fixes_for_path(g, [(EdgeType.HAS_APP_PERMISSION, nodes[0].id, "perm-x")])
    code = _code(fixes)
    assert "Stop-Computer" not in code and "Remove-Everything" not in code
    assert "<object-id>" in code and "<permission-name>" in code


# --- template explanations --------------------------------------------------------------


def test_template_explanation_needs_no_provider(graph):
    escalation = run_all_rules(graph)[0]
    result = asyncio.run(explain(graph, path_subject(graph, escalation), None, use_ai=False))
    assert result.source == "template" and result.notice is None and not result.ai_available
    assert "Global Administrator" in result.explanation
    assert result.powershell.startswith("# Generated by Acheron for review only")


def test_ai_requested_with_no_provider_says_so(graph):
    escalation = run_all_rules(graph)[0]
    result = asyncio.run(explain(graph, path_subject(graph, escalation), None, use_ai=True))
    assert result.source == "template" and result.notice == AI_OFF_NOTICE


# --- LLM explanations ----------------------------------------------------------------------


def _forbidden_in_prompt(graph) -> set[str]:
    pseudo = Pseudonymizer(graph)
    forbidden = set()
    for node_id, data in graph.nodes(data=True):
        forbidden.add(node_id)
        if pseudo.public_name(node_id) is None:
            forbidden.add(data["display_name"])
    return forbidden


def test_llm_prompt_is_pseudonymized_for_every_subject(graph):
    forbidden = _forbidden_in_prompt(graph)
    for subject in _all_subjects(graph):
        provider = FakeProvider(json.dumps({"explanation": "ok", "fix_order": []}))
        asyncio.run(explain(graph, subject, provider, use_ai=True))
        outbound = provider.calls[0]["system"] + provider.calls[0]["user"]
        assert INJECTION_MARKER not in outbound
        assert not re.search(r"[\w.+-]+@[\w-]+\.", outbound)
        for text in forbidden:
            assert not re.search(rf"(?<![\w-]){re.escape(text)}(?![\w-])", outbound), text


def test_llm_explanation_is_rehydrated_and_reorders_fixes(graph):
    escalation = next(e for e in run_all_rules(graph) if e.source == "user-dana" and e.target == "role-global-admin")
    subject = path_subject(graph, escalation)
    pseudo = Pseudonymizer(graph)
    text = f"{pseudo.token('user-dana')} can reach {pseudo.token('role-global-admin')}."
    order = [f.id for f in reversed(subject.fixes)]
    provider = FakeProvider(json.dumps({"explanation": text, "fix_order": order}))
    result = asyncio.run(explain(graph, subject, provider, use_ai=True))
    assert result.source == "llm"
    assert result.explanation == f"{graph.nodes['user-dana']['display_name']} can reach Global Administrator."
    assert [f.id for f in result.fixes] == order
    # Code is still the templates' own, just in the model's order.
    assert result.powershell.index(subject.fixes[-1].powershell) < result.powershell.index(subject.fixes[0].powershell)


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        json.dumps({"explanation": "", "fix_order": []}),
        json.dumps({"explanation": "x", "fix_order": ["fix-99"]}),
        json.dumps({"explanation": "x" * 5000, "fix_order": []}),
    ],
)
def test_bad_llm_output_retries_then_falls_back(graph, bad):
    subject = path_subject(graph, run_all_rules(graph)[0])
    provider = FakeProvider(bad, bad)
    result = asyncio.run(explain(graph, subject, provider, use_ai=True))
    assert len(provider.calls) == 2
    assert "previously" not in provider.calls[0]["user"] and "rejected" in provider.calls[1]["user"]
    assert result.source == "template" and result.notice == AI_UNAVAILABLE_NOTICE
    assert result.explanation == subject.template_text


def test_unavailable_provider_falls_back_without_retry(graph):
    subject = path_subject(graph, run_all_rules(graph)[0])
    provider = FakeProvider(LLMUnavailable("down"))
    result = asyncio.run(explain(graph, subject, provider, use_ai=True))
    assert len(provider.calls) == 1
    assert result.source == "template" and result.notice == AI_UNAVAILABLE_NOTICE


def test_fix_order_schema_only_allows_known_ids(graph):
    subject = path_subject(graph, run_all_rules(graph)[0])
    provider = FakeProvider(json.dumps({"explanation": "ok", "fix_order": []}))
    asyncio.run(explain(graph, subject, provider, use_ai=True))
    schema = provider.calls[0]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["fix_order"]["items"]["enum"] == [f.id for f in subject.fixes]


# --- routes ------------------------------------------------------------------------------------


def test_explain_path_route(monkeypatch):
    provider = FakeProvider()
    monkeypatch.setattr("app.api.routes.get_provider", lambda: provider)
    path_id = client.get("/graph").json()["escalation_edges"][0]["id"]
    body = client.get(f"/explain/path/{path_id}").json()
    assert body["source"] == "template" and body["synthetic_ids"] is True and body["ai_available"] is True
    assert body["fixes"] and body["powershell"]
    assert provider.calls == []  # ai defaults to off: a click never costs a model call by surprise


def test_explain_sp_route_with_ai(monkeypatch):
    provider = FakeProvider(json.dumps({"explanation": "Risky.", "fix_order": []}))
    monkeypatch.setattr("app.api.routes.get_provider", lambda: provider)
    body = client.get("/explain/sp/sp-legacy-reporting", params={"ai": "true"}).json()
    assert body["source"] == "llm" and body["explanation"] == "Risky."
    assert body["subject_kind"] == "service_principal"


@pytest.mark.parametrize(
    ("url", "status"),
    [
        ("/explain/path/0123456789abcdef", 404),
        ("/explain/path/not-a-path-id", 422),
        ("/explain/sp/user-alice", 404),
        ("/explain/sp/nope", 404),
        ("/explain/sp/sp-x;rm", 422),
    ],
)
def test_explain_rejects_unknown_or_malformed_ids(url, status):
    assert client.get(url).status_code == status


# --- read-only guarantee ------------------------------------------------------------------------


def test_every_route_is_read_only():
    for route in app.routes:
        methods = getattr(route, "methods", None) or set()
        assert methods <= {"GET", "HEAD"}, (route.path, methods)


def test_backend_never_executes_code():
    """Remediation is text: nothing in the app can spawn a process or evaluate code."""
    pattern = re.compile(r"\b(subprocess|os\.system|os\.popen|pty\.spawn)\b|\b(eval|exec)\s*\(")
    app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [
        f"{path.name}:{i}"
        for path in app_dir.rglob("*.py")
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if pattern.search(line)
    ]
    assert offenders == []
