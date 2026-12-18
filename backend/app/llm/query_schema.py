"""The JSON shape an LLM must produce, and its translation into a validated GraphQuery.

Hand-built (and generated from the same enums GraphQuery uses) rather than
GraphQuery.model_json_schema(), because constrained-decoding backends
(Claude structured outputs, Ollama `format`) want every object closed
(`additionalProperties: false`), every property required, and don't support
numeric bounds. Bounds become enums here, and the result still goes through
full GraphQuery validation afterwards: the schema shapes the output, the
pydantic model is what's trusted.
"""

import json
from typing import Any

from pydantic import ValidationError

from app.graph.query import ATTACK_EDGES, MAX_HOPS, GraphQuery
from app.llm.anonymize import Pseudonymizer
from app.models.graph_models import NodeType, PrivilegeTier


class LLMOutputError(ValueError):
    """The model's output was unusable (bad JSON, schema/validation failure, unknown ref, refusal)."""


class NotAnswerable(ValueError):
    """The model judged the question isn't an attack-path question (supported=false)."""


def _nullable_enum(values: list[str]) -> dict[str, Any]:
    return {"anyOf": [{"type": "string", "enum": values}, {"type": "null"}]}


def _node_filter_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "type": _nullable_enum([t.value for t in NodeType]),
            "min_tier": _nullable_enum([t.value for t in PrivilegeTier]),
            "node_ref": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
        "required": ["type", "min_tier", "node_ref"],
    }


LLM_QUERY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    # Property order is generation order for constrained decoders (Ollama
    # follows it): `supported` comes last so the model works out the query
    # before judging whether the question is answerable. First, a 7B model
    # committed to supported=false on casual phrasings ("is there any way for
    # X to end up with admin rights?") while filling in a correct query.
    "properties": {
        "start": _node_filter_schema(),
        "target": _node_filter_schema(),
        "max_hops": {"type": "integer", "enum": list(range(1, MAX_HOPS + 1))},
        "via_edge_types": {
            "anyOf": [
                {"type": "array", "items": {"type": "string", "enum": sorted(e.value for e in ATTACK_EDGES)}},
                {"type": "null"},
            ]
        },
        "shortest_only": {"type": "boolean"},
        "supported": {"type": "boolean"},
    },
    "required": ["start", "target", "max_hops", "via_edge_types", "shortest_only", "supported"],
}


def _rehydrate_filter(raw: Any, field: str, pseudonymizer: Pseudonymizer, allowed_refs: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise LLMOutputError(f"{field} must be an object")
    cleaned = {k: v for k, v in raw.items() if v is not None}
    token = cleaned.get("node_ref")
    if token is not None:
        node_id = pseudonymizer.node_id(token) if token in allowed_refs else None
        if node_id is None:
            # Only refs we actually showed the model are acceptable; it can't
            # aim a query at an entity it was never told about.
            # Message deliberately doesn't echo the model's text (it gets logged).
            raise LLMOutputError(f"{field}.node_ref is not one of the provided refs")
        cleaned["node_ref"] = node_id
    return cleaned


def to_graph_query(raw_text: str, pseudonymizer: Pseudonymizer, allowed_refs: set[str]) -> GraphQuery:
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise LLMOutputError("output was not valid JSON") from exc
    if not isinstance(raw, dict):
        raise LLMOutputError("output must be a JSON object")
    if raw.get("supported") is False:
        raise NotAnswerable("not an attack-path question")

    fields = {k: v for k, v in raw.items() if k != "supported" and v is not None}
    for field in ("start", "target"):
        if field in fields:
            fields[field] = _rehydrate_filter(fields[field], field, pseudonymizer, allowed_refs)
    try:
        return GraphQuery.model_validate(fields)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first["loc"])
        raise LLMOutputError(f"invalid query at {location}: {first['msg']}") from exc
