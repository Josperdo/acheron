"""End to end: the zero-key demo a fresh clone gets (fixture data, LLM_PROVIDER=none).

Walks the same requests the UI makes for the three pivot features, through
the real app and its default settings: attack paths and natural-language
queries, service-principal risk scores, and review-only explain & fix.
"""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.llm import providers
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    # A developer's own .env might enable a provider; the demo path must not need one.
    monkeypatch.setattr(settings, "llm_provider", "none")
    monkeypatch.setattr(settings, "ingestion_mode", "fixture")
    providers.get_provider.cache_clear()
    yield
    providers.get_provider.cache_clear()


def test_demo_flow_with_no_llm():
    assert client.get("/health").json() == {"status": "ok"}

    graph = client.get("/graph").json()
    assert graph["nodes"] and graph["edges"]
    assert len(graph["escalation_edges"]) >= 5
    assert graph["nhi_scores"][0]["band"] == "critical"

    # Feature 1: every example question the UI offers is answered by the rule parser.
    examples = client.get("/query/examples").json()
    assert examples["llm_provider"] == "none"
    for question in examples["examples"]:
        response = client.get("/query", params={"q": question})
        assert response.status_code == 200, question
        assert response.json()["parser"] == "rules"

    # A question the rules can't parse fails cleanly, with examples, and no LLM call.
    rejected = client.get("/query", params={"q": "what's for lunch?"})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["examples"]

    # Feature 2: every service principal has a score with explained factors.
    for score in graph["nhi_scores"]:
        assert 0 <= score["score"] <= 100
        assert all(f["reason"] for f in score["factors"])

    # Feature 3: every path and every service principal explains and remediates without a key.
    targets = [f"/explain/path/{e['id']}" for e in graph["escalation_edges"]]
    targets += [f"/explain/sp/{s['node_id']}" for s in graph["nhi_scores"]]
    for url in targets:
        body = client.get(url, params={"ai": "true"}).json()  # asking for AI with none set degrades, never fails
        assert body["source"] == "template" and body["ai_available"] is False, url
        assert body["explanation"] and body["fixes"] and body["powershell"], url
