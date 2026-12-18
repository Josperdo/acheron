import logging

import networkx as nx
from fastapi import APIRouter, HTTPException, Path, Query

from app.config import settings
from app.graph.builder import build_graph
from app.graph.query import QueryError, run_query
from app.ingestion.fixtures import load_fixture
from app.ingestion.graph_api import load_live_tenant
from app.llm.parser import parse_with_llm
from app.llm.providers import LLMUnavailable, get_provider
from app.llm.query_schema import LLMOutputError, NotAnswerable
from app.models.graph_models import Edge, Node, NodeType
from app.nhi.scoring import score_all, score_service_principal
from app.nl.fallback_parser import (
    EXAMPLE_QUESTIONS,
    MAX_QUESTION_LENGTH,
    ParseError,
    parse_question,
)
from app.remediation.explain import Explanation, explain, path_subject, service_principal_subject
from app.rules.engine import run_all_rules

logger = logging.getLogger(__name__)

router = APIRouter()


async def _load_graph() -> tuple[list[Node], list[Edge], nx.MultiDiGraph]:
    """Ingest via INGESTION_MODE (see app/config.py) and build the graph.

    "fixture" (default, zero credentials needed) or "live" (Microsoft Graph,
    see app/ingestion/graph_api.py). Built per request: v1's in-memory,
    no-database design (see CLAUDE.md architecture decisions).
    """
    if settings.ingestion_mode == "live":
        nodes, edges = await load_live_tenant()
    else:
        nodes, edges = load_fixture()
    return nodes, edges, build_graph(nodes, edges)


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/graph")
async def get_graph() -> dict[str, list[dict]]:
    """Serves the ingested graph plus computed escalation edges and service-principal risk scores."""
    nodes, edges, graph = await _load_graph()
    escalation_edges = run_all_rules(graph)

    return {
        "nodes": [n.model_dump() for n in nodes],
        "edges": [e.model_dump() for e in edges],
        "escalation_edges": [e.model_dump() for e in escalation_edges],
        "nhi_scores": [s.model_dump(mode="json") for s in score_all(graph)],
    }


@router.get("/query/examples")
def query_examples() -> dict:
    # Provider name only (none|anthropic|ollama), so the UI can show which
    # parsing mode is active. Never the model, URL or key.
    return {"examples": EXAMPLE_QUESTIONS, "llm_provider": settings.llm_provider}


def _rejected(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message, "examples": EXAMPLE_QUESTIONS})


@router.get("/query")
async def query_graph(
    q: str = Query(min_length=1, max_length=MAX_QUESTION_LENGTH, description="English question"),
) -> dict:
    """Answer an English question about attack paths.

    GET, not POST: a query is a read, and keeping every route GET keeps the
    CORS policy (allow_methods=["GET"]) and the read-only story intact.

    Parsing is rules first, LLM second: the deterministic parser handles
    the question shapes it knows (fast, free, nothing leaves the machine).
    Only questions it rejects go to the configured LLM provider, which
    sees a pseudonymized prompt (app/llm/anonymize.py). Either way the
    output is a validated GraphQuery run by the closed executor in
    app/graph/query.py, and the parsed query is returned so the UI can show
    exactly what ran. Question text is never logged: it can name users.
    """
    _, _, graph = await _load_graph()

    parser = "rules"
    try:
        query = parse_question(q, graph)
    except ParseError as rules_error:
        provider = get_provider()
        if provider is None:
            logger.info("query parse failed: %s", type(rules_error).__name__)
            raise _rejected(str(rules_error)) from rules_error
        try:
            query = await parse_with_llm(q, graph, provider)
            parser = "llm"
        except NotAnswerable as exc:
            raise _rejected(
                "That doesn't look like a question about attack paths. Try one of the examples."
            ) from exc
        except LLMOutputError as exc:
            logger.warning("LLM parse failed: %s", exc)
            raise _rejected(f"{rules_error} (AI parsing couldn't produce a valid query either.)") from exc
        except LLMUnavailable as exc:
            logger.warning("LLM provider unavailable: %s", exc)
            # Details (URL, status) stay in the server log, not the browser.
            raise _rejected(f"{rules_error} (AI parsing is unavailable right now.)") from exc

    try:
        result = run_query(graph, query)
    except QueryError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)}) from exc

    return {
        "parser": parser,
        "query": query.model_dump(mode="json", exclude_none=True),
        "result": result.model_dump(mode="json"),
    }


# --- explain & remediate (review only) --------------------------------------------
# The client sends an id, never path contents: the server recomputes the path
# or score from the graph, so nothing the browser sends reaches a prompt or a
# template. Responses carry PowerShell/Terraform *text* for review; no route
# here (or anywhere in Acheron) runs it.


def _mark_synthetic(result: Explanation) -> Explanation:
    return result.model_copy(update={"synthetic_ids": settings.ingestion_mode != "live"})


@router.get("/explain/path/{path_id}")
async def explain_path(
    path_id: str = Path(pattern=r"^[0-9a-f]{16}$", description="EscalationEdge.id from /graph"),
    ai: bool = Query(False, description="Ask the configured LLM to explain (template otherwise)"),
) -> Explanation:
    _, _, graph = await _load_graph()
    escalation = next((e for e in run_all_rules(graph) if e.id == path_id), None)
    if escalation is None:
        raise HTTPException(status_code=404, detail={"message": "No escalation path with that id."})
    result = await explain(graph, path_subject(graph, escalation), get_provider(), ai)
    return _mark_synthetic(result)


@router.get("/explain/sp/{node_id}")
async def explain_service_principal(
    node_id: str = Path(max_length=200, pattern=r"^[A-Za-z0-9._-]+$", description="Service principal node id"),
    ai: bool = Query(False, description="Ask the configured LLM to explain (template otherwise)"),
) -> Explanation:
    _, _, graph = await _load_graph()
    if node_id not in graph or graph.nodes[node_id].get("type") != NodeType.SERVICE_PRINCIPAL:
        raise HTTPException(status_code=404, detail={"message": "No service principal with that id."})
    score = score_service_principal(graph, node_id)
    result = await explain(graph, service_principal_subject(graph, score), get_provider(), ai)
    return _mark_synthetic(result)
