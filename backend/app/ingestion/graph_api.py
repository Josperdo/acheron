"""Live Microsoft Graph ingestion.

Read-only scopes ONLY, ever: Directory.Read.All, RoleManagement.Read.Directory,
Application.Read.All, Group.Read.All. No write/modify Graph calls are
permitted in this module (tests/test_nhi.py greps for them).

What's ingested:
- users, app registrations (+ user owners -> OwnsApp / CanAddCredential),
  groups (+ user owners -> CanAddMember), and privileged directory roles
  held by groups and service principals.
- service principals as their own nodes (Pivot P7): those backing an app
  registration in this tenant, holding a Microsoft Graph permission, or
  holding a privileged directory role. The hundreds of Microsoft
  first-party SPs with none of those are skipped.
- Microsoft Graph application permissions (appRoleAssignedTo on the Graph
  SP) and delegated grants (oauth2PermissionGrants), as permission nodes
  tiered by app.nhi.permissions.
- credential *metadata* only (types, counts, validity dates). Graph never
  returns secret values, and nothing here asks for them.
- Application Administrator / Cloud Application Administrator can add
  credentials to any app, so a held one of those roles gets a tenant-wide
  CanAddCredential edge to every app (same model as the fixture).

Not ingested yet: direct user MemberOf/HasRole, CanResetPassword, SP owners
(see "Known limitations" in README.md).

Auth uses azure-identity (ClientSecretCredential from AZURE_TENANT_ID /
AZURE_CLIENT_ID / AZURE_CLIENT_SECRET in .env) and msgraph-sdk for the calls
themselves, translating Graph responses into the same (list[Node], list[Edge])
shape that app.ingestion.fixtures.load_fixture returns so app.graph.builder
and app.rules.* don't need to know which ingestion path produced the graph.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Protocol

from azure.identity.aio import ClientSecretCredential
from kiota_abstractions.base_request_configuration import RequestConfiguration
from msgraph import GraphServiceClient
from msgraph.generated.applications.applications_request_builder import (
    ApplicationsRequestBuilder,
)
from msgraph.generated.groups.groups_request_builder import GroupsRequestBuilder
from msgraph.generated.service_principals.item.service_principal_item_request_builder import (
    ServicePrincipalItemRequestBuilder,
)
from msgraph.generated.service_principals.service_principals_request_builder import (
    ServicePrincipalsRequestBuilder,
)
from msgraph.generated.users.users_request_builder import UsersRequestBuilder

from app.config import settings
from app.models.graph_models import Edge, EdgeType, Node, NodeType, PrivilegeTier
from app.nhi.permissions import MICROSOFT_GRAPH_APP_ID, classify_graph_permission

GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]
OWNER_USER_ODATA_TYPE = "#microsoft.graph.user"

# Well-known built-in directory role template IDs. A built-in
# UnifiedRoleDefinition's `id` equals its template ID. Not every one of
# Entra's ~100 built-in roles is classified here — anything absent defaults
# to PrivilegeTier.STANDARD, a known simplification (see "Known limitations" in README.md).
GLOBAL_ADMIN_ROLE_TEMPLATE_ID = "62e90394-69f5-4237-9190-012177145e10"
ELEVATED_ROLE_TEMPLATE_IDS = {
    "e8611ab8-c189-46e8-94e1-60213ab1f814",  # Privileged Role Administrator
    "7be44c8a-adaf-4e2a-84d6-ab2649e08a13",  # Privileged Authentication Administrator
    "9b895d92-2cd3-44c7-9d02-a6ac2d5ea5c3",  # Application Administrator
    "158c047a-c907-4556-b7ef-446551a6b5f7",  # Cloud Application Administrator
}
# Roles that can add a credential to *any* app registration in the tenant.
APP_CREDENTIAL_ADMIN_ROLE_IDS = {
    "9b895d92-2cd3-44c7-9d02-a6ac2d5ea5c3",  # Application Administrator
    "158c047a-c907-4556-b7ef-446551a6b5f7",  # Cloud Application Administrator
}

# Entra Agent ID identities are service principals with this OData type
# (Graph beta; servicePrincipalType "ServiceIdentity"). Best-effort: the
# v1.0 endpoint may not surface it, in which case is_agent stays false.
AGENT_IDENTITY_ODATA_TYPE = "#microsoft.graph.agentIdentity"
MULTI_TENANT_AUDIENCES = {"AzureADMultipleOrgs", "AzureADandPersonalMicrosoftAccount"}


class _Paginatable(Protocol):
    async def get(self, request_configuration: Any = None) -> Any: ...
    def with_url(self, url: str) -> "_Paginatable": ...


def _user_node_id(object_id: str) -> str:
    return f"user-{object_id}"


def _app_node_id(object_id: str) -> str:
    return f"app-{object_id}"


def _group_node_id(object_id: str) -> str:
    return f"group-{object_id}"


def _role_node_id(role_definition_id: str) -> str:
    return f"role-{role_definition_id}"


def _sp_node_id(object_id: str) -> str:
    return f"sp-{object_id}"


def _permission_node_id(kind: str, name: str) -> str:
    # Only Microsoft Graph permissions are ingested, so kind + name is unique.
    return f"perm-{kind}-{name}"


def _classify_tier(role_definition_id: str) -> PrivilegeTier:
    if role_definition_id == GLOBAL_ADMIN_ROLE_TEMPLATE_ID:
        return PrivilegeTier.GLOBAL_ADMIN
    if role_definition_id in ELEVATED_ROLE_TEMPLATE_IDS:
        return PrivilegeTier.ELEVATED
    return PrivilegeTier.STANDARD


def _build_credential() -> ClientSecretCredential:
    return ClientSecretCredential(
        tenant_id=settings.azure_tenant_id,
        client_id=settings.azure_client_id,
        client_secret=settings.azure_client_secret,
    )


async def _paginate(builder: _Paginatable, request_configuration: Any = None) -> list[Any]:
    """Walk @odata.nextLink pages for any Graph list response, collecting `.value`."""
    response = await builder.get(request_configuration=request_configuration)
    items: list[Any] = []
    while response is not None:
        items.extend(response.value or [])
        if not response.odata_next_link:
            break
        response = await builder.with_url(response.odata_next_link).get()
    return items


async def _fetch_users(client: GraphServiceClient) -> list[Any]:
    config = RequestConfiguration(
        query_parameters=UsersRequestBuilder.UsersRequestBuilderGetQueryParameters(
            select=["id", "displayName", "userPrincipalName"]
        )
    )
    return await _paginate(client.users, config)


async def _fetch_applications(client: GraphServiceClient) -> list[Any]:
    config = RequestConfiguration(
        query_parameters=ApplicationsRequestBuilder.ApplicationsRequestBuilderGetQueryParameters(
            select=["id", "appId", "displayName", "passwordCredentials", "keyCredentials"]
        )
    )
    return await _paginate(client.applications, config)


async def _fetch_service_principals(client: GraphServiceClient) -> list[Any]:
    config = RequestConfiguration(
        query_parameters=ServicePrincipalsRequestBuilder.ServicePrincipalsRequestBuilderGetQueryParameters(
            select=[
                "id",
                "appId",
                "displayName",
                "servicePrincipalType",
                "signInAudience",
                "verifiedPublisher",
                "passwordCredentials",
                "keyCredentials",
            ]
        )
    )
    return await _paginate(client.service_principals, config)


async def _fetch_graph_permissions(
    client: GraphServiceClient, graph_sp_id: str
) -> tuple[dict[str, str], list[Any], list[Any]]:
    """Microsoft Graph's app-role names, who holds them, and delegated grants to Graph.

    appRoleAssignedTo on the Graph SP lists every application permission
    granted on Graph in one paginated call, instead of one call per SP.
    """
    sp_builder = client.service_principals.by_service_principal_id(graph_sp_id)
    config = RequestConfiguration(
        query_parameters=ServicePrincipalItemRequestBuilder.ServicePrincipalItemRequestBuilderGetQueryParameters(
            select=["id", "appRoles"]
        )
    )
    graph_sp = await sp_builder.get(request_configuration=config)
    role_names = {
        str(role.id): role.value for role in (getattr(graph_sp, "app_roles", None) or []) if role.value
    }
    assignments = await _paginate(sp_builder.app_role_assigned_to)
    grants = [g for g in await _paginate(client.oauth2_permission_grants) if g.resource_id == graph_sp_id]
    return role_names, assignments, grants


async def _fetch_groups(client: GraphServiceClient) -> list[Any]:
    config = RequestConfiguration(
        query_parameters=GroupsRequestBuilder.GroupsRequestBuilderGetQueryParameters(
            select=["id", "displayName"]
        )
    )
    return await _paginate(client.groups, config)


async def _fetch_role_assignments(
    client: GraphServiceClient,
) -> tuple[dict[str, list[str]], dict[str, Any]]:
    assignments = await _paginate(client.role_management.directory.role_assignments)
    definitions = await _paginate(client.role_management.directory.role_definitions)

    assignments_by_principal: dict[str, list[str]] = defaultdict(list)
    for assignment in assignments:
        assignments_by_principal[assignment.principal_id].append(assignment.role_definition_id)

    definitions_by_id = {definition.id: definition for definition in definitions}
    return assignments_by_principal, definitions_by_id


def _user_owner_ids(owners: Iterable[Any]) -> Iterable[str]:
    return (owner.id for owner in owners if owner.odata_type == OWNER_USER_ODATA_TYPE)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _credential_properties(password_credentials: Iterable[Any], key_credentials: Iterable[Any]) -> dict:
    """Summarize credential metadata. Dates only: Graph never returns secret values."""
    now = datetime.now(UTC)

    def active(creds: Iterable[Any]) -> list[Any]:
        return [c for c in creds if (_as_utc(c.end_date_time) or now) >= now]

    secrets = active(password_credentials)
    certificates = active(key_credentials)
    props: dict = {
        "credential_types": (["secret"] if secrets else []) + (["certificate"] if certificates else []),
        "active_credential_count": len(secrets) + len(certificates),
    }
    lifetimes = [
        (_as_utc(c.end_date_time) - _as_utc(c.start_date_time)).days
        for c in secrets
        if c.start_date_time is not None and c.end_date_time is not None
    ]
    if lifetimes:
        props["secret_max_lifetime_days"] = max(lifetimes)
    return props


def _sp_properties(sp: Any, app: Any | None) -> dict:
    # Credentials can sit on the app registration, the SP, or both.
    passwords = list(sp.password_credentials or []) + list(getattr(app, "password_credentials", None) or [])
    keys = list(sp.key_credentials or []) + list(getattr(app, "key_credentials", None) or [])
    publisher = sp.verified_publisher
    return {
        "is_agent": sp.odata_type == AGENT_IDENTITY_ODATA_TYPE,
        "multi_tenant": sp.sign_in_audience in MULTI_TENANT_AUDIENCES,
        "publisher_verified": bool(publisher is not None and publisher.verified_publisher_id),
        **_credential_properties(passwords, keys),
    }


def _add_role_edge(
    *,
    nodes: list[Node],
    edges: list[Edge],
    role_nodes_added: set[str],
    principal_node_id: str,
    principal_id: str,
    edge_type: EdgeType,
    assignments_by_principal: dict[str, list[str]],
    definitions_by_id: dict[str, Any],
) -> None:
    for role_definition_id in assignments_by_principal.get(principal_id, []):
        role_definition = definitions_by_id.get(role_definition_id)
        if role_definition is None:
            continue

        tier = _classify_tier(role_definition.id)
        if tier == PrivilegeTier.STANDARD:
            continue

        role_node_id = _role_node_id(role_definition.id)
        if role_node_id not in role_nodes_added:
            nodes.append(
                Node(
                    id=role_node_id,
                    type=NodeType.ROLE,
                    display_name=role_definition.display_name or role_definition.id,
                    tier=tier,
                )
            )
            role_nodes_added.add(role_node_id)

        edges.append(Edge(source=principal_node_id, target=role_node_id, type=edge_type))


async def load_live_tenant(
    client: GraphServiceClient | None = None,
) -> tuple[list[Node], list[Edge]]:
    """Ingest the tenant via Microsoft Graph.

    Tests pass a fake `client`. Otherwise this owns the credential and closes
    it via `async with` when ingestion finishes — the aio credential holds an
    HTTP session, and creating one per /graph request without closing it
    leaks connections.
    """
    if client is not None:
        return await _ingest(client)

    async with _build_credential() as credential:
        return await _ingest(GraphServiceClient(credentials=credential, scopes=GRAPH_SCOPES))


async def _ingest(client: GraphServiceClient) -> tuple[list[Node], list[Edge]]:
    users = await _fetch_users(client)
    applications = await _fetch_applications(client)
    groups = await _fetch_groups(client)
    service_principals = await _fetch_service_principals(client)
    assignments_by_principal, definitions_by_id = await _fetch_role_assignments(client)

    sp_by_app_id = {sp.app_id: sp for sp in service_principals if sp.app_id}
    graph_sp = sp_by_app_id.get(MICROSOFT_GRAPH_APP_ID)
    if graph_sp is not None:
        role_names, app_permission_assignments, delegated_grants = await _fetch_graph_permissions(
            client, graph_sp.id
        )
    else:  # Graph's SP exists in every real tenant; tolerate its absence anyway
        role_names, app_permission_assignments, delegated_grants = {}, [], []

    nodes: list[Node] = []
    edges: list[Edge] = []
    role_nodes_added: set[str] = set()

    def add_roles(principal_node_id: str, principal_id: str, edge_type: EdgeType) -> None:
        _add_role_edge(
            nodes=nodes,
            edges=edges,
            role_nodes_added=role_nodes_added,
            principal_node_id=principal_node_id,
            principal_id=principal_id,
            edge_type=edge_type,
            assignments_by_principal=assignments_by_principal,
            definitions_by_id=definitions_by_id,
        )

    for user in users:
        nodes.append(
            Node(
                id=_user_node_id(user.id),
                type=NodeType.IDENTITY,
                display_name=user.user_principal_name or user.display_name or user.id,
            )
        )

    app_by_sp_id: dict[str, Any] = {}
    app_node_ids: list[str] = []
    for app in applications:
        app_node_id = _app_node_id(app.id)
        app_node_ids.append(app_node_id)
        nodes.append(
            Node(id=app_node_id, type=NodeType.RESOURCE, display_name=app.display_name or app.id)
        )

        owners = await _paginate(client.applications.by_application_id(app.id).owners)
        for owner_id in _user_owner_ids(owners):
            owner_node_id = _user_node_id(owner_id)
            edges.append(Edge(source=owner_node_id, target=app_node_id, type=EdgeType.OWNS_APP))
            edges.append(
                Edge(source=owner_node_id, target=app_node_id, type=EdgeType.CAN_ADD_CREDENTIAL)
            )

        # An app registration doesn't always have an SP (never consented here).
        service_principal = sp_by_app_id.get(app.app_id)
        if service_principal is not None:
            app_by_sp_id[service_principal.id] = app
            # Kept on the app (not the SP) so v1's app-owner rule still matches.
            add_roles(app_node_id, service_principal.id, EdgeType.APP_HAS_ROLE)

    # -- service principals + Graph permissions --------------------------------
    app_perms_by_sp: dict[str, set[str]] = defaultdict(set)
    for assignment in app_permission_assignments:
        name = role_names.get(str(assignment.app_role_id))
        if assignment.principal_type == "ServicePrincipal" and name:
            app_perms_by_sp[str(assignment.principal_id)].add(name)

    # One edge per (SP, scope); admin consent (AllPrincipals) outranks per-user.
    delegated_by_sp: dict[str, dict[str, str]] = defaultdict(dict)
    for grant in delegated_grants:
        for scope in (grant.scope or "").split():
            current = delegated_by_sp[grant.client_id].get(scope)
            if current != "AllPrincipals":
                delegated_by_sp[grant.client_id][scope] = grant.consent_type or "Principal"

    permission_nodes_added: set[str] = set()

    def permission_node(kind: str, name: str) -> str:
        node_id = _permission_node_id(kind, name)
        if node_id not in permission_nodes_added:
            nodes.append(
                Node(
                    id=node_id,
                    type=NodeType.PERMISSION,
                    display_name=name,
                    tier=classify_graph_permission(name),
                    properties={"resource": "Microsoft Graph", "permission_type": kind},
                )
            )
            permission_nodes_added.add(node_id)
        return node_id

    for sp in service_principals:
        if graph_sp is not None and sp.id == graph_sp.id:
            continue
        app = app_by_sp_id.get(sp.id)
        holds_privileged_role = any(
            _classify_tier(role_id) != PrivilegeTier.STANDARD
            for role_id in assignments_by_principal.get(sp.id, [])
        )
        if app is None and not (app_perms_by_sp.get(sp.id) or delegated_by_sp.get(sp.id) or holds_privileged_role):
            continue  # first-party noise: nothing to score, nothing to traverse

        sp_node_id = _sp_node_id(sp.id)
        nodes.append(
            Node(
                id=sp_node_id,
                type=NodeType.SERVICE_PRINCIPAL,
                display_name=sp.display_name or sp.id,
                properties=_sp_properties(sp, app),
            )
        )
        if app is not None:
            edges.append(
                Edge(source=_app_node_id(app.id), target=sp_node_id, type=EdgeType.HAS_SERVICE_PRINCIPAL)
            )
        else:
            add_roles(sp_node_id, sp.id, EdgeType.SP_HAS_ROLE)

        for name in sorted(app_perms_by_sp.get(sp.id, ())):
            edges.append(
                Edge(source=sp_node_id, target=permission_node("application", name), type=EdgeType.HAS_APP_PERMISSION)
            )
        for name, consent_type in sorted(delegated_by_sp.get(sp.id, {}).items()):
            edges.append(
                Edge(
                    source=sp_node_id,
                    target=permission_node("delegated", name),
                    type=EdgeType.HAS_DELEGATED_GRANT,
                    properties={"consent_type": consent_type},
                )
            )

    # -- groups ----------------------------------------------------------------
    for group in groups:
        group_node_id = _group_node_id(group.id)
        nodes.append(
            Node(id=group_node_id, type=NodeType.GROUP, display_name=group.display_name or group.id)
        )

        owners = await _paginate(client.groups.by_group_id(group.id).owners)
        for owner_id in _user_owner_ids(owners):
            owner_node_id = _user_node_id(owner_id)
            edges.append(
                Edge(source=owner_node_id, target=group_node_id, type=EdgeType.CAN_ADD_MEMBER)
            )

        add_roles(group_node_id, group.id, EdgeType.GROUP_HAS_ROLE)

    # -- tenant-wide app credential admins ---------------------------------------
    for role_id in sorted(APP_CREDENTIAL_ADMIN_ROLE_IDS):
        role_node_id = _role_node_id(role_id)
        if role_node_id in role_nodes_added:
            for app_node_id in app_node_ids:
                edges.append(
                    Edge(
                        source=role_node_id,
                        target=app_node_id,
                        type=EdgeType.CAN_ADD_CREDENTIAL,
                        properties={"scope": "tenant"},
                    )
                )

    return nodes, edges
