"""LLM-backed question parser: pseudonymize -> prompt -> validate -> retry once.

Called only for questions the deterministic parser couldn't handle
(rules first, LLM second). Never logs the question, the prompt or the
model output: all three can carry tenant names, even if pseudonymized.
"""

import logging

import networkx as nx

from app.graph.query import GraphQuery
from app.llm.anonymize import Pseudonymizer
from app.llm.prompts import build_system_prompt, build_user_message
from app.llm.providers import LLMProvider
from app.llm.query_schema import LLM_QUERY_SCHEMA, LLMOutputError, to_graph_query

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2  # first try + one retry with the validation error fed back


async def parse_with_llm(question: str, graph: nx.MultiDiGraph, provider: LLMProvider) -> GraphQuery:
    """Translate an English question into a validated GraphQuery.

    Raises:
        NotAnswerable: the model judged it isn't an attack-path question.
        LLMOutputError: no valid query after MAX_ATTEMPTS.
        LLMUnavailable: the provider couldn't be reached (not retried).
    """
    pseudonymizer = Pseudonymizer(graph)
    redacted, mentioned = pseudonymizer.redact_question(question)
    catalog = pseudonymizer.catalog(mentioned)
    allowed_refs = {entry["ref"] for entry in catalog}
    system = build_system_prompt(catalog)

    previous_error: str | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        user = build_user_message(redacted, previous_error)
        try:
            raw = await provider.complete_json(system, user, LLM_QUERY_SCHEMA)
            return to_graph_query(raw, pseudonymizer, allowed_refs)
        except LLMOutputError as exc:
            # The error text is ours (field path + pydantic message), never model text.
            logger.info("LLM output rejected (attempt %d/%d): %s", attempt, MAX_ATTEMPTS, exc)
            previous_error = str(exc)
    raise LLMOutputError(f"no valid query after {MAX_ATTEMPTS} attempts: {previous_error}")
