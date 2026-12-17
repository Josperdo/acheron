import logging

import networkx as nx
from fastapi import APIRouter, HTTPException, Query

from app.config import settings
from app.graph.builder import build_graph
from app.graph.query import QueryError, run_query
from app.ingestion.fixtures import load_fixture
from app.ingestion.graph_api import load_live_tenant
from app.models.graph_models import Edge, Node
from app.nl.fallback_parser import (
    EXAMPLE_QUESTIONS,
    MAX_QUESTION_LENGTH,
    ParseError,
    parse_question,
)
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
    """Serves the ingested graph plus computed escalation edges for the frontend."""
    nodes, edges, graph = await _load_graph()
    escalation_edges = run_all_rules(graph)

    return {
        "nodes": [n.model_dump() for n in nodes],
        "edges": [e.model_dump() for e in edges],
        "escalation_edges": [e.model_dump() for e in escalation_edges],
    }


@router.get("/query/examples")
def query_examples() -> dict[str, list[str]]:
    return {"examples": EXAMPLE_QUESTIONS}


@router.get("/query")
async def query_graph(
    q: str = Query(min_length=1, max_length=MAX_QUESTION_LENGTH, description="English question"),
) -> dict:
    """Answer an English question about attack paths.

    GET, not POST: a query is a read, and keeping every route GET keeps the
    CORS policy (allow_methods=["GET"]) and the read-only story intact.

    The question is parsed into a validated GraphQuery (regex parser today;
    LLM-backed with this as fallback in Pivot P6), then run by the closed
    executor in app/graph/query.py. The parsed query is returned alongside
    the result so the UI can show exactly what ran.
    """
    _, _, graph = await _load_graph()

    try:
        query = parse_question(q, graph)
    except ParseError as exc:
        # Question text deliberately not logged: it can name tenant users.
        logger.info("query parse failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=422,
            detail={"message": str(exc), "examples": EXAMPLE_QUESTIONS},
        ) from exc

    try:
        result = run_query(graph, query)
    except QueryError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)}) from exc

    return {
        "parser": "rules",
        "query": query.model_dump(mode="json", exclude_none=True),
        "result": result.model_dump(mode="json"),
    }
