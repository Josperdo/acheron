"""Escalation rule engine.

Each rule is its own function: `(graph: nx.MultiDiGraph) -> list[EscalationEdge]`.
The engine runs every registered (named) rule, then adds generic multi-hop
paths from graph traversal (app.rules.graph_traversal) that no named rule
already explains, and concatenates the results — each EscalationEdge already carries its own
human-readable `narration` string, which is what the frontend's narration
panel renders as it animates a traced path.
"""

from collections.abc import Callable

import networkx as nx

from app.models.graph_models import EdgeType, EscalationEdge
from app.rules.app_owner_credential import find_app_owner_credential_paths
from app.rules.graph_traversal import find_traversal_paths
from app.rules.group_owner_escalation import find_group_owner_escalation_paths

RuleFn = Callable[[nx.MultiDiGraph], list[EscalationEdge]]

REGISTERED_RULES: list[RuleFn] = [
    find_app_owner_credential_paths,
    find_group_owner_escalation_paths,
]


def _path_signature(escalation: EscalationEdge) -> tuple[str, str, frozenset[tuple[str, str]]]:
    """Endpoints + the set of raw graph edges walked, ignoring narration-only hops.

    A named rule's hops can revisit an edge (rule 1 narrates OwnsApp and
    CanAddCredential on one identity->app pair) and end in a synthetic
    EscalatesTo step, so compare edge *pairs*, not hop lists.
    """
    pairs = frozenset(
        (hop.source, hop.target) for hop in escalation.hops if hop.type != EdgeType.ESCALATES_TO
    )
    return escalation.source, escalation.target, pairs


def run_all_rules(graph: nx.MultiDiGraph) -> list[EscalationEdge]:
    escalations: list[EscalationEdge] = []
    for rule in REGISTERED_RULES:
        escalations.extend(rule(graph))

    explained = {_path_signature(e) for e in escalations}
    for escalation in find_traversal_paths(graph):
        if _path_signature(escalation) not in explained:
            escalations.append(escalation)
    return escalations
