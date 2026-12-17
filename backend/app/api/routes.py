import logging

import networkx as nx
from fastapi import APIRouter, HTTPException, Query

from app.config import settings
from app.graph.builder import build_graph
from app.graph.query import QueryError, run_query
from app.ingestion.fixtures import load_fixture
from app.ingestion.graph_api import load_live_tenant
from app.llm.parser import parse_with_llm
from app.llm.providers import LLMUnavailable, get_provider
from app.llm.query_schema import LLMOutputError, NotAnswerable
from app.models.graph_models import Edge, Node
from app.nhi.scoring import score_all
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
