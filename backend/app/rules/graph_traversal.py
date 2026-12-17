"""Generic multi-hop escalation paths, found by graph traversal instead of a fixed pattern.

Rules 1-2 each hand-match one 2-edge shape. Real chains are longer and mix
primitives (dana: CanAddMember -> CanResetPassword -> CanAddCredential ->
AppHasRole). This runs the same closed executor as GET /query
(app.graph.query) from every standard-tier identity to anything
privileged, and turns each path into an EscalationEdge with per-hop
narration, so click-to-trace, the dashed escalation edges and the
blast-radius count all agree with what the query bar finds.

The engine (app.rules.engine) runs this after the named rules and drops
any path a named rule already explains: their narration describes the
specific abuse, which beats generic per-edge phrasing.
"""

import networkx as nx

from app.graph.query import GraphQuery, NodeFilter, run_query
from app.models.graph_models import (
    EdgeType,
    EscalationEdge,
    EscalationHop,
    NodeType,
    PrivilegeTier,
)

RULE_NAME = "graph_traversal"

# Same default reach as a bare query ("who can reach a privileged role?").
TRAVERSAL_MAX_HOPS = 4
# Per starting identity. Keeps one hub-heavy identity from flooding the
# narration panel; the query bar remains the way to see everything.
TRAVERSAL_PATHS_PER_IDENTITY = 10


def _hop_narration(graph: nx.MultiDiGraph, source: str, target: str, edge_type: EdgeType) -> str:
    s = graph.nodes[source]
    t = graph.nodes[target]["display_name"]
    name = s["display_name"]
    source_type = s.get("type")

    match edge_type:
        case EdgeType.MEMBER_OF:
            return f"{name} is a member of {t}"
        case EdgeType.CAN_ADD_MEMBER:
            return f"{name} can add members to {t}"
        case EdgeType.GROUP_HAS_ROLE:
            return f"members of {name} inherit {t}"
        case EdgeType.CAN_RESET_PASSWORD:
            who = f"members of {name}" if source_type == NodeType.GROUP else name
            return f"{who} can reset {t}'s password and sign in as them"
        case EdgeType.CAN_ADD_CREDENTIAL:
            if source_type == NodeType.ROLE:
                return f"{name} can add credentials to any app, including {t}"
            return f"{name} can add a credential to {t} and authenticate as it"
        case EdgeType.HAS_SERVICE_PRINCIPAL:
            return f"{name} signs in as its service principal"
        case EdgeType.HAS_APP_PERMISSION:
            return f"{name} holds application permission {t}"
        case EdgeType.APP_HAS_ROLE | EdgeType.SP_HAS_ROLE | EdgeType.HAS_ROLE:
            return f"{name} holds {t}"
        case _:
            return f"{name} -{edge_type}-> {t}"


def find_traversal_paths(graph: nx.MultiDiGraph) -> list[EscalationEdge]:
    escalations: list[EscalationEdge] = []

    starts = sorted(
        node_id
        for node_id, data in graph.nodes(data=True)
        if data.get("type") == NodeType.IDENTITY
        and data.get("tier", PrivilegeTier.STANDARD) == PrivilegeTier.STANDARD
    )
    for start in starts:
        result = run_query(
            graph,
            GraphQuery(
                start=NodeFilter(node_ref=start),
                target=NodeFilter(min_tier=PrivilegeTier.ELEVATED),
                max_hops=TRAVERSAL_MAX_HOPS,
                limit=TRAVERSAL_PATHS_PER_IDENTITY,
            ),
        )
        start_name = graph.nodes[start]["display_name"]
        for path in result.paths:
            target = path.nodes[-1]
            target_data = graph.nodes[target]
            verb = "gains" if target_data.get("type") == NodeType.PERMISSION else "becomes"
            hops = [
                EscalationHop(
                    source=edge.source,
                    target=edge.target,
                    type=edge.type,
                    narration=_hop_narration(graph, edge.source, edge.target, edge.type),
                )
                for edge in path.edges
            ]
            final = f"{start_name} effectively {verb} {target_data['display_name']}"
            hops.append(
                EscalationHop(source=start, target=target, type=EdgeType.ESCALATES_TO, narration=final)
            )
            escalations.append(
                EscalationEdge(
                    source=start,
                    target=target,
                    type=EdgeType.ESCALATES_TO,
                    rule=RULE_NAME,
                    narration=" → ".join(hop.narration for hop in hops),
                    hops=hops,
                )
            )

    return escalations
