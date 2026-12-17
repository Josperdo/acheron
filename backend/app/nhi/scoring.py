"""Deterministic risk scoring for non-human identities (service principals and AI agents).

Additive and capped at 100. Every point comes from a named factor with a
plain-English reason, so a score can always be explained line by line.
No LLM is involved: a model may explain a score later (P9), never set one.

Factors (PIVOT-PLAN.md section 2, F3):

| code                     | points | when |
|--------------------------|--------|------|
| tier0_app_permission     | 40     | holds a tier-0 Graph application permission |
| privileged_role          | 40/30  | the SP, or its app registration, holds a GA / elevated directory role |
| high_impact_permission   | 20     | holds a high-impact Graph application permission (mail, files, sites, user writes) |
| tenant_wide_consent      | 15     | admin-consented (AllPrincipals) delegated grant to a high-impact scope |
| escalation_entry_point   | 15/25  | a non-privileged user can add credentials to its app registration (25 when the SP is privileged: tier-0 permission or directory role) |
| ai_agent                 | 10     | an AI agent identity with any of the factors above |
| no_human_owner           | 10     | no user owns its app registration in this tenant |
| multi_tenant             | 10     | a multi-tenant app (code you don't control); notes publisher verification |
| client_secret            | 5      | authenticates with a client secret rather than a certificate |
| long_lived_secret        | 5      | a client secret valid for more than 365 days |
| multiple_credentials     | 5      | more than one active credential |

Bands: Low < 25, Medium 25-49, High 50-74, Critical >= 75.

Points are counted once per factor (two high-impact permissions are one
factor). Reasons name roles and permissions, never users: they describe
the SP, and the graph already shows who can reach it.
"""

from enum import StrEnum

import networkx as nx
from pydantic import BaseModel, Field

from app.models.graph_models import EdgeType, NodeType, PrivilegeTier

MAX_SCORE = 100
ESCALATION_ENTRY_POINTS = 15
ESCALATION_ENTRY_PRIVILEGED_POINTS = 25
LONG_LIVED_SECRET_DAYS = 365


class RiskBand(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RiskFactor(BaseModel):
    code: str
    points: int
    reason: str


class NhiScore(BaseModel):
    node_id: str
    display_name: str
    is_agent: bool
    score: int = Field(ge=0, le=MAX_SCORE)
    band: RiskBand
    factors: list[RiskFactor]


def band_for(score: int) -> RiskBand:
    if score >= 75:
        return RiskBand.CRITICAL
    if score >= 50:
        return RiskBand.HIGH
    if score >= 25:
        return RiskBand.MEDIUM
    return RiskBand.LOW


def _out_edges(graph: nx.MultiDiGraph, node_id: str, edge_type: EdgeType) -> list[tuple[str, dict]]:
    return [(target, data) for _, target, data in graph.out_edges(node_id, data=True) if data["type"] == edge_type]


def _in_edges(graph: nx.MultiDiGraph, node_id: str, edge_type: EdgeType) -> list[tuple[str, dict]]:
    return [(source, data) for source, _, data in graph.in_edges(node_id, data=True) if data["type"] == edge_type]


def _names(graph: nx.MultiDiGraph, node_ids: list[str]) -> str:
    return ", ".join(sorted({graph.nodes[n]["display_name"] for n in node_ids}))


def _tier(graph: nx.MultiDiGraph, node_id: str) -> PrivilegeTier:
    return PrivilegeTier(graph.nodes[node_id]["tier"])


def score_service_principal(graph: nx.MultiDiGraph, sp_id: str) -> NhiScore:
    data = graph.nodes[sp_id]
    props = data.get("properties", {})
    apps = [source for source, _ in _in_edges(graph, sp_id, EdgeType.HAS_SERVICE_PRINCIPAL)]
    factors: list[RiskFactor] = []

    def add(code: str, points: int, reason: str) -> None:
        factors.append(RiskFactor(code=code, points=points, reason=reason))

    # -- what it can do --------------------------------------------------------
    app_perms = [t for t, _ in _out_edges(graph, sp_id, EdgeType.HAS_APP_PERMISSION)]
    tier0 = [p for p in app_perms if _tier(graph, p) == PrivilegeTier.GLOBAL_ADMIN]
    high_impact = [p for p in app_perms if _tier(graph, p) == PrivilegeTier.ELEVATED]
    if tier0:
        add(
            "tier0_app_permission",
            40,
            f"Holds tier-0 application permission {_names(graph, tier0)}: it can grant itself any role, "
            "so it is Global Administrator-equivalent.",
        )

    roles = [t for t, _ in _out_edges(graph, sp_id, EdgeType.SP_HAS_ROLE)]
    for app in apps:  # v1 fixture/live model a role held via the app registration
        roles += [t for t, _ in _out_edges(graph, app, EdgeType.APP_HAS_ROLE)]
    ga_roles = [r for r in roles if _tier(graph, r) == PrivilegeTier.GLOBAL_ADMIN]
    elevated_roles = [r for r in roles if _tier(graph, r) == PrivilegeTier.ELEVATED]
    if ga_roles:
        add("privileged_role", 40, f"Holds the {_names(graph, ga_roles)} directory role.")
    elif elevated_roles:
        add("privileged_role", 30, f"Holds the privileged directory role {_names(graph, elevated_roles)}.")

    # Privileged = GA-equivalent or holding an admin role; drives escalation_entry_point's weight.
    is_privileged = bool(tier0 or ga_roles or elevated_roles)

    if high_impact:
        add(
            "high_impact_permission",
            20,
            f"Holds high-impact application permission {_names(graph, high_impact)}, "
            "usable without any signed-in user.",
        )

    tenant_wide = [
        target
        for target, edge in _out_edges(graph, sp_id, EdgeType.HAS_DELEGATED_GRANT)
        if edge.get("properties", {}).get("consent_type") == "AllPrincipals"
        and _tier(graph, target) != PrivilegeTier.STANDARD
    ]
    if tenant_wide:
        add(
            "tenant_wide_consent",
            15,
            f"Admin-consented for every user in the tenant to {_names(graph, tenant_wide)}.",
        )

    # -- who controls it -------------------------------------------------------
    credential_adders = [
        source
        for app in apps
        for source, _ in _in_edges(graph, app, EdgeType.CAN_ADD_CREDENTIAL)
        if graph.nodes[source]["type"] == NodeType.IDENTITY and _tier(graph, source) == PrivilegeTier.STANDARD
    ]
    if credential_adders:
        count = len(set(credential_adders))
        who = f"{count} non-privileged user{'s' if count > 1 else ''} can add credentials to its app registration"
        # Worth more when the SP is itself privileged: the entry point is then
        # a complete escalation path, not just a foothold.
        if is_privileged:
            add(
                "escalation_entry_point",
                ESCALATION_ENTRY_PRIVILEGED_POINTS,
                f"{who} and sign in as it, inheriting its privileged access: a complete escalation path.",
            )
        else:
            add("escalation_entry_point", ESCALATION_ENTRY_POINTS, f"{who} and sign in as it.")

    is_agent = bool(props.get("is_agent"))
    if is_agent and factors:
        add(
            "ai_agent",
            10,
            "AI agent identity: acts autonomously and can be steered by prompt injection, "
            "so its permissions are exercised without a human in the loop.",
        )

    human_owners = [
        source
        for app in apps
        for source, _ in _in_edges(graph, app, EdgeType.OWNS_APP)
        if graph.nodes[source]["type"] == NodeType.IDENTITY
    ]
    if not human_owners:
        add("no_human_owner", 10, "No user in this tenant owns its app registration, so nobody is accountable for it.")

    if props.get("multi_tenant"):
        verified = "verified" if props.get("publisher_verified") else "unverified"
        add("multi_tenant", 10, f"Multi-tenant app from an {verified} publisher: its code is outside your control.")

    # -- credential hygiene ----------------------------------------------------
    credential_types = props.get("credential_types", [])
    if isinstance(credential_types, list) and "secret" in credential_types:
        add("client_secret", 5, "Authenticates with a client secret, which is easier to leak than a certificate.")
    lifetime = props.get("secret_max_lifetime_days")
    if isinstance(lifetime, int) and lifetime > LONG_LIVED_SECRET_DAYS:
        add("long_lived_secret", 5, f"Has a client secret valid for {lifetime} days (over {LONG_LIVED_SECRET_DAYS}).")
    active = props.get("active_credential_count")
    if isinstance(active, int) and active > 1:
        add("multiple_credentials", 5, f"Has {active} active credentials; extras are often forgotten.")

    score = min(MAX_SCORE, sum(f.points for f in factors))
    return NhiScore(
        node_id=sp_id,
        display_name=data["display_name"],
        is_agent=is_agent,
        score=score,
        band=band_for(score),
        factors=factors,
    )


def score_all(graph: nx.MultiDiGraph) -> list[NhiScore]:
    """Every service principal, riskiest first (ties broken by name for a stable order)."""
    scores = [
        score_service_principal(graph, node_id)
        for node_id, data in graph.nodes(data=True)
        if data["type"] == NodeType.SERVICE_PRINCIPAL
    ]
    return sorted(scores, key=lambda s: (-s.score, s.display_name))
