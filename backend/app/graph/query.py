"""GraphQuery: a small, typed, closed query language over the attack graph.

Natural-language questions (regex parser today, an LLM in Pivot P6) are only
ever translated *into* a GraphQuery. This module is the only thing that
executes one, and it is a fixed interpreter: every field is an enum or a
bounded int, node references must resolve to real node ids, and there is
no path from query contents to eval, Cypher, or any other code execution.
Whatever produced the query, the worst it can do is ask a valid question.
"""

import logging
from itertools import islice

import networkx as nx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.graph_models import EdgeType, NodeType, PrivilegeTier

logger = logging.getLogger(__name__)

# Edges an attacker can actually move along. Deliberately excluded:
#   OwnsApp           — ownership alone isn't the abuse; CanAddCredential is
#                       (live ingestion always emits both for an owner).
#   HasDelegatedGrant — acts on behalf of consenting users, not as a
#                       directory principal; it's a data-exposure risk
#                       (scored in P7), not a privilege-escalation hop.
#   EscalatesTo       — computed by rules, never present in the raw graph.
ATTACK_EDGES: frozenset[EdgeType] = frozenset(
    {
        EdgeType.MEMBER_OF,
        EdgeType.HAS_ROLE,
        EdgeType.CAN_ADD_CREDENTIAL,
        EdgeType.APP_HAS_ROLE,
        EdgeType.CAN_ADD_MEMBER,
        EdgeType.GROUP_HAS_ROLE,
        EdgeType.CAN_RESET_PASSWORD,
        EdgeType.HAS_SERVICE_PRINCIPAL,
        EdgeType.HAS_APP_PERMISSION,
        EdgeType.SP_HAS_ROLE,
    }
)

MAX_HOPS = 6
MAX_LIMIT = 50
# Hard ceiling on simple paths enumerated before sorting. Path counts grow
# combinatorially with cutoff on dense real tenants; past this the result is
# flagged `truncated` instead of hanging the request.
MAX_CANDIDATE_PATHS = 5000

_TIER_RANK = {
    PrivilegeTier.STANDARD: 0,
    PrivilegeTier.ELEVATED: 1,
    PrivilegeTier.GLOBAL_ADMIN: 2,
}


class QueryError(ValueError):
    """A structurally valid query that can't run against this graph (e.g. unknown node_ref)."""


class NodeFilter(BaseModel):
    """Selects nodes. All set fields must match (AND); an empty filter matches every node."""

    model_config = ConfigDict(extra="forbid")

    type: NodeType | None = None
    min_tier: PrivilegeTier | None = None
    node_ref: str | None = Field(default=None, min_length=1, max_length=200)


class GraphQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: NodeFilter = Field(default_factory=lambda: NodeFilter(type=NodeType.IDENTITY))
    target: NodeFilter = Field(default_factory=lambda: NodeFilter(min_tier=PrivilegeTier.ELEVATED))
    max_hops: int = Field(default=4, ge=1, le=MAX_HOPS)
    via_edge_types: list[EdgeType] | None = None
    shortest_only: bool = False
    limit: int = Field(default=25, ge=1, le=MAX_LIMIT)

    @field_validator("via_edge_types")
    @classmethod
    def _only_attack_edges(cls, value: list[EdgeType] | None) -> list[EdgeType] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("via_edge_types must be omitted or non-empty")
        disallowed = sorted(set(value) - ATTACK_EDGES)
        if disallowed:
            raise ValueError(f"not traversable edge types: {', '.join(disallowed)}")
        return value


class PathEdge(BaseModel):
    source: str
    target: str
    type: EdgeType


class QueryPath(BaseModel):
    nodes: list[str]
    edges: list[PathEdge]
    hops: int


class QueryResult(BaseModel):
    paths: list[QueryPath]
    matched_sources: list[str]
    matched_targets: list[str]
    truncated: bool


def _attack_view(graph: nx.MultiDiGraph, edge_types: frozenset[EdgeType]) -> nx.DiGraph:
    """Collapse the multigraph to one directed edge per node pair, attack edges only.

    Where several traversable edge types connect the same pair, the
    alphabetically first is kept so output is deterministic.
    """
    view = nx.DiGraph()
    view.add_nodes_from(graph.nodes)
    for source, target, data in graph.edges(data=True):
        edge_type = data.get("type")
        if edge_type not in edge_types:
            continue
        existing = view.get_edge_data(source, target)
        if existing is None or edge_type < existing["type"]:
            view.add_edge(source, target, type=edge_type)
    return view


def _matches(graph: nx.MultiDiGraph, node_id: str, node_filter: NodeFilter) -> bool:
    data = graph.nodes[node_id]
    if node_filter.node_ref is not None and node_id != node_filter.node_ref:
        return False
    if node_filter.type is not None and data.get("type") != node_filter.type:
        return False
    if node_filter.min_tier is not None:
        tier = data.get("tier", PrivilegeTier.STANDARD)
        if _TIER_RANK[tier] < _TIER_RANK[node_filter.min_tier]:
            return False
    return True


def _select(graph: nx.MultiDiGraph, node_filter: NodeFilter, role: str) -> set[str]:
    if node_filter.node_ref is not None and node_filter.node_ref not in graph:
        raise QueryError(f"{role} node_ref {node_filter.node_ref!r} does not match any node")
    return {node_id for node_id in graph.nodes if _matches(graph, node_id, node_filter)}


def run_query(graph: nx.MultiDiGraph, query: GraphQuery) -> QueryResult:
    """Execute a validated GraphQuery. Hop = one raw graph edge."""
    edge_types = frozenset(query.via_edge_types) if query.via_edge_types else ATTACK_EDGES
    view = _attack_view(graph, edge_types)
    sources = _select(graph, query.start, "start")
    targets = _select(graph, query.target, "target")

    candidates: list[list[str]] = []
    truncated = False
    for source in sorted(sources):
        reachable_targets = targets - {source}
        if not reachable_targets:
            continue
        budget = MAX_CANDIDATE_PATHS - len(candidates)
        found = list(
            islice(
                nx.all_simple_paths(view, source, reachable_targets, cutoff=query.max_hops),
                budget + 1,
            )
        )
        if len(found) > budget:
            candidates.extend(found[:budget])
            truncated = True
            logger.warning(
                "query hit MAX_CANDIDATE_PATHS=%d; result truncated", MAX_CANDIDATE_PATHS
            )
            break
        candidates.extend(found)

    if query.shortest_only:
        shortest: dict[tuple[str, str], int] = {}
        for path in candidates:
            key = (path[0], path[-1])
            shortest[key] = min(shortest.get(key, len(path)), len(path))
        candidates = [p for p in candidates if len(p) == shortest[(p[0], p[-1])]]

    candidates.sort(key=lambda path: (len(path), path))
    if len(candidates) > query.limit:
        truncated = True
    selected = candidates[: query.limit]

    paths = [
        QueryPath(
            nodes=path,
            edges=[
                PathEdge(source=a, target=b, type=view.edges[a, b]["type"])
                for a, b in zip(path, path[1:])
            ],
            hops=len(path) - 1,
        )
        for path in selected
    ]
    return QueryResult(
        paths=paths,
        matched_sources=sorted({p.nodes[0] for p in paths}),
        matched_targets=sorted({p.nodes[-1] for p in paths}),
        truncated=truncated,
    )
