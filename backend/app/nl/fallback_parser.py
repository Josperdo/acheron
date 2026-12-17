"""Deterministic English -> GraphQuery parser (no LLM).

The zero-key default for natural-language querying (LLM_PROVIDER=none), and
the fallback when an LLM's output fails validation (Pivot P6). It recognizes
a handful of question shapes with anchored regexes, resolves names against
the graph, and emits the same validated GraphQuery an LLM would — so the
executor never knows or cares which parser produced the query.

Input is capped at MAX_QUESTION_LENGTH before any regex runs, and every
pattern is anchored with no nested quantifiers, so matching stays linear.
"""

import re
from collections.abc import Callable

import networkx as nx

from app.graph.query import MAX_HOPS, GraphQuery, NodeFilter
from app.models.graph_models import NodeType, PrivilegeTier

MAX_QUESTION_LENGTH = 300
DEFAULT_MAX_HOPS = 4

EXAMPLE_QUESTIONS: list[str] = [
    "Who can become Global Admin in 3 hops?",
    "Who can become Global Admin within 4 hops?",
    "What can alice reach?",
    "How can dana become Global Admin?",
    "Shortest path to Privileged Role Administrator",
    "Which service principals can reach Global Admin?",
    "Show all escalation paths",
]

_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

_HOP_CLAUSE = re.compile(
    r"\s*\b(?:in|within|under|up to|at most|with at most|<=?)\s+"
    r"(?P<n>\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:hops?|steps?)\b"
    r"|\s*\b(?P<n2>\d{1,3})[- ]hops?\b"
)

_VERB = r"(?:become|reach|get to|escalate to|gain|obtain|end up as)"

_GLOBAL_ADMIN_ALIASES = {
    "global admin",
    "global administrator",
    "ga",
    "tenant admin",
    "company admin",
    "company administrator",
}
_PRIVILEGED_ALIASES = {
    "admin",
    "an admin",
    "admin role",
    "admin roles",
    "privileged",
    "privileged role",
    "privileged roles",
    "a privileged role",
    "anything privileged",
    "elevated",
    "an elevated role",
    "anything",
    "something privileged",
    "privileged access",
}

# Start-node name resolution preference when several nodes share a display
# name (an app registration and its service principal usually do).
_START_TYPE_PREFERENCE = [
    NodeType.IDENTITY,
    NodeType.RESOURCE,
    NodeType.SERVICE_PRINCIPAL,
    NodeType.GROUP,
]

_PLURAL_START_TYPES = {
    "users": NodeType.IDENTITY,
    "identities": NodeType.IDENTITY,
    "accounts": NodeType.IDENTITY,
    "apps": NodeType.RESOURCE,
    "applications": NodeType.RESOURCE,
    "app registrations": NodeType.RESOURCE,
    "service principals": NodeType.SERVICE_PRINCIPAL,
    "workload identities": NodeType.SERVICE_PRINCIPAL,
    "non-human identities": NodeType.SERVICE_PRINCIPAL,
    "groups": NodeType.GROUP,
}


class ParseError(ValueError):
    """The question didn't match a known shape, or named something not in the graph."""


def _normalize_name(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"\badministrator\b", "admin", text)
    return re.sub(r"\s+", " ", text)


def _strip_target_noise(text: str) -> str:
    text = re.sub(r"^(?:a|an|the)\s+", "", text.strip())
    return re.sub(r"\s+(?:role|rights|privileges|permissions?|access)$", "", text).strip()


class _Resolver:
    def __init__(self, graph: nx.MultiDiGraph) -> None:
        self._graph = graph

    def _names(self, node_id: str) -> set[str]:
        data = self._graph.nodes[node_id]
        display = data.get("display_name", "")
        names = {_normalize_name(display), node_id.lower()}
        if "@" in display:
            names.add(_normalize_name(display.split("@", 1)[0]))
        return names

    def start(self, text: str) -> NodeFilter:
        wanted = _normalize_name(text)
        matches = [n for n in self._graph.nodes if wanted in self._names(n)]
        if not matches:
            raise ParseError(f"No identity, app, or group named {text!r} in this tenant")
        rank = {t: i for i, t in enumerate(_START_TYPE_PREFERENCE)}
        matches.sort(key=lambda n: (rank.get(self._graph.nodes[n]["type"], len(rank)), n))
        return NodeFilter(node_ref=matches[0])

    def target(self, text: str | None) -> NodeFilter:
        if not text:
            return NodeFilter(min_tier=PrivilegeTier.ELEVATED)
        cleaned = _strip_target_noise(text)
        wanted = _normalize_name(cleaned)
        # "Global Admin" means GA *tier*, so GA-equivalent permissions (e.g.
        # RoleManagement.ReadWrite.Directory) count, not just the role node.
        if wanted in _GLOBAL_ADMIN_ALIASES:
            return NodeFilter(min_tier=PrivilegeTier.GLOBAL_ADMIN)
        for node_type in (NodeType.ROLE, NodeType.PERMISSION):
            for node_id, data in self._graph.nodes(data=True):
                if data.get("type") == node_type and _normalize_name(data["display_name"]) == wanted:
                    return NodeFilter(node_ref=node_id)
        if wanted in _PRIVILEGED_ALIASES:
            return NodeFilter(min_tier=PrivilegeTier.ELEVATED)
        raise ParseError(f"Didn't recognise {cleaned!r} as a role, permission, or privilege level")


def _extract_hops(question: str) -> tuple[str, int | None]:
    match = _HOP_CLAUSE.search(question)
    if match is None:
        return question, None
    raw = match.group("n") or match.group("n2")
    hops = int(raw) if raw.isdigit() else _NUMBER_WORDS.get(raw)
    if hops is None or not 1 <= hops <= MAX_HOPS:
        raise ParseError(f"Hop count must be between 1 and {MAX_HOPS}")
    return (question[: match.start()] + question[match.end() :]).strip(), hops


_Handler = Callable[[re.Match[str], _Resolver], dict]

_SHAPES: list[tuple[re.Pattern[str], _Handler]] = [
    # "How can dana become Global Admin?"
    (
        re.compile(rf"^how (?:can|could|does|do|would|might) (?P<start>.+?) {_VERB} (?P<target>.+)$"),
        lambda m, r: {"start": r.start(m["start"]), "target": r.target(m["target"])},
    ),
    # "Which service principals can reach Global Admin?"
    (
        re.compile(
            r"^(?:which|what) (?P<kind>"
            + "|".join(sorted(_PLURAL_START_TYPES, key=len, reverse=True))
            + rf") (?:can|could) {_VERB} (?P<target>.+)$"
        ),
        lambda m, r: {
            "start": NodeFilter(type=_PLURAL_START_TYPES[m["kind"]]),
            "target": r.target(m["target"]),
        },
    ),
    # "Who can become Global Admin?"
    (
        re.compile(rf"^(?:who|which (?:user|identity|account)) (?:can|could) {_VERB} (?P<target>.+)$"),
        lambda m, r: {"target": r.target(m["target"])},
    ),
    # "What can alice reach?"
    (
        re.compile(rf"^what (?:can|could) (?P<start>.+?) {_VERB}$"),
        lambda m, r: {"start": r.start(m["start"]), "target": r.target(None)},
    ),
    # "Shortest path to Privileged Role Administrator"
    (
        re.compile(r"^(?:show (?:me )?|find |what is |what's )?(?:the )?shortest (?:attack |escalation )?paths? to (?P<target>.+)$"),
        lambda m, r: {"target": r.target(m["target"]), "shortest_only": True, "max_hops": MAX_HOPS},
    ),
    # "Show all escalation paths [to X]"
    (
        re.compile(r"^(?:show (?:me )?|list |find )?(?:all )?(?:the )?(?:escalation|attack) paths(?: to (?P<target>.+))?$"),
        lambda m, r: {"target": r.target(m["target"]), "max_hops": MAX_HOPS},
    ),
]


def parse_question(question: str, graph: nx.MultiDiGraph) -> GraphQuery:
    """Translate a supported English question into a validated GraphQuery.

    Raises ParseError for anything it can't map; never guesses.
    """
    if len(question) > MAX_QUESTION_LENGTH:
        raise ParseError(f"Question must be at most {MAX_QUESTION_LENGTH} characters")

    text = re.sub(r"\s+", " ", question.lower()).strip().rstrip("?.! ")
    text = re.sub(r"^(?:please |hey |ok |so )+", "", text)
    if not text:
        raise ParseError("Question is empty")

    text, hops = _extract_hops(text)
    resolver = _Resolver(graph)
    for pattern, handler in _SHAPES:
        match = pattern.match(text)
        if match is None:
            continue
        fields = handler(match, resolver)
        fields.setdefault("max_hops", DEFAULT_MAX_HOPS)
        if hops is not None:
            fields["max_hops"] = hops
        return GraphQuery(**fields)

    raise ParseError("Didn't recognise that question. Try one of the examples.")
