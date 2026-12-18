"""Mocked unit tests for live Graph ingestion — no real tenant/network involved.

Fakes mimic the exact attribute shapes app.ingestion.graph_api reads off the
real msgraph-sdk response models (`.value` / `.odata_next_link` on list
responses, `.odata_type` on owner DirectoryObjects) rather than constructing
real Kiota-generated models, since only those attributes are ever touched.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.ingestion.graph_api import (
    AGENT_IDENTITY_ODATA_TYPE,
    ELEVATED_ROLE_TEMPLATE_IDS,
    GLOBAL_ADMIN_ROLE_TEMPLATE_ID,
    load_live_tenant,
)
from app.nhi.permissions import MICROSOFT_GRAPH_APP_ID
from app.models.graph_models import EdgeType, NodeType, PrivilegeTier


def _page(value, next_link=None):
    return SimpleNamespace(value=value, odata_next_link=next_link)


def _user(user_id, upn):
    return SimpleNamespace(id=user_id, display_name=upn, user_principal_name=upn)


def _owner_user(user_id):
    return SimpleNamespace(id=user_id, odata_type="#microsoft.graph.user")


def _owner_service_principal(sp_id):
    return SimpleNamespace(id=sp_id, odata_type="#microsoft.graph.servicePrincipal")


def _app(app_id, client_app_id, display_name, password_credentials=(), key_credentials=()):
    return SimpleNamespace(
        id=app_id,
        app_id=client_app_id,
        display_name=display_name,
        password_credentials=list(password_credentials),
        key_credentials=list(key_credentials),
    )


def _sp(sp_id, client_app_id, display_name="SomeSP", **overrides):
    fields = {
        "id": sp_id,
        "app_id": client_app_id,
        "display_name": display_name,
        "odata_type": "#microsoft.graph.servicePrincipal",
        "sign_in_audience": "AzureADMyOrg",
        "verified_publisher": None,
        "password_credentials": [],
        "key_credentials": [],
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _cred(days_valid, started_days_ago=1):
    start = datetime.now(UTC) - timedelta(days=started_days_ago)
    return SimpleNamespace(start_date_time=start, end_date_time=start + timedelta(days=days_valid))


GRAPH_SP_ID = "sp-msgraph"
ROLEMGMT_ROLE_ID = uuid.UUID("9e3f62cf-ca93-4989-b6ce-bf83c28f9fe8")
MAIL_ROLE_ID = uuid.UUID("e2a3a72e-5f79-4c64-b1b1-878b674786c9")
GRAPH_APP_ROLES = [
    SimpleNamespace(id=ROLEMGMT_ROLE_ID, value="RoleManagement.ReadWrite.Directory"),
    SimpleNamespace(id=MAIL_ROLE_ID, value="Mail.ReadWrite"),
]


def _graph_assignment(sp_id, role_id):
    return SimpleNamespace(
        principal_id=uuid.UUID(sp_id) if _is_uuid(sp_id) else sp_id,
        principal_type="ServicePrincipal",
        app_role_id=role_id,
        resource_id=GRAPH_SP_ID,
    )


def _is_uuid(value):
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def _grant(client_id, scope, consent_type="AllPrincipals", resource_id=GRAPH_SP_ID):
    return SimpleNamespace(client_id=client_id, consent_type=consent_type, resource_id=resource_id, scope=scope)


def _group(group_id, display_name):
    return SimpleNamespace(id=group_id, display_name=display_name)


def _role_assignment(principal_id, role_definition_id):
    return SimpleNamespace(principal_id=principal_id, role_definition_id=role_definition_id)


def _role_definition(role_id, display_name):
    return SimpleNamespace(id=role_id, display_name=display_name)


class _FakeBuilder:
    """Stands in for any msgraph-sdk request builder: `.get()` / `.with_url().get()`."""

    def __init__(self, pages):
        self._pages = list(pages)

    async def get(self, request_configuration=None):
        if not self._pages:
            return None
        return self._pages.pop(0)

    def with_url(self, url):
        return self


class _FakeOwnersAccessor:
    def __init__(self, owners):
        self._owners = owners

    @property
    def owners(self):
        return _FakeBuilder([_page(self._owners)])


class _FakeApplications:
    def __init__(self, apps, owners_by_app_id):
        self._builder = _FakeBuilder([_page(apps)])
        self._owners_by_app_id = owners_by_app_id

    def get(self, request_configuration=None):
        return self._builder.get(request_configuration)

    def with_url(self, url):
        return self._builder.with_url(url)

    def by_application_id(self, app_id):
        return _FakeOwnersAccessor(self._owners_by_app_id.get(app_id, []))


class _FakeGroups:
    def __init__(self, groups, owners_by_group_id):
        self._builder = _FakeBuilder([_page(groups)])
        self._owners_by_group_id = owners_by_group_id

    def get(self, request_configuration=None):
        return self._builder.get(request_configuration)

    def with_url(self, url):
        return self._builder.with_url(url)

    def by_group_id(self, group_id):
        return _FakeOwnersAccessor(self._owners_by_group_id.get(group_id, []))


class _FakeDirectory:
    def __init__(self, role_assignments, role_definitions):
        self.role_assignments = _FakeBuilder([_page(role_assignments)])
        self.role_definitions = _FakeBuilder([_page(role_definitions)])


class _FakeRoleManagement:
    def __init__(self, role_assignments, role_definitions):
        self.directory = _FakeDirectory(role_assignments, role_definitions)


class _FakeServicePrincipalItem:
    def __init__(self, service_principal, assigned_to):
        self._service_principal = service_principal
        self.app_role_assigned_to = _FakeBuilder([_page(assigned_to)])

    async def get(self, request_configuration=None):
        return self._service_principal


class _FakeServicePrincipals(_FakeBuilder):
    def __init__(self, service_principals, graph_assignments):
        super().__init__([_page(service_principals)])
        self._by_id = {sp.id: sp for sp in service_principals}
        self._graph_assignments = graph_assignments

    def by_service_principal_id(self, sp_id):
        # Only Graph's own SP is ever looked up by id (for appRoles + appRoleAssignedTo).
        sp = self._by_id[sp_id]
        return _FakeServicePrincipalItem(sp, self._graph_assignments if sp_id == GRAPH_SP_ID else [])


class FakeGraphClient:
    """Exposes only GET-shaped builders; there is nothing here a write could call."""

    def __init__(
        self,
        *,
        users=(),
        applications=(),
        app_owners=None,
        groups=(),
        group_owners=None,
        service_principals=(),
        service_principals_by_app_id=None,
        graph_assignments=(),
        grants=(),
        role_assignments=(),
        role_definitions=(),
    ):
        sps = list(service_principals)
        for client_app_id, sp in (service_principals_by_app_id or {}).items():
            sps.append(_sp(sp.id, client_app_id))
        if graph_assignments or grants:
            sps.append(_sp(GRAPH_SP_ID, MICROSOFT_GRAPH_APP_ID, "Microsoft Graph", app_roles=GRAPH_APP_ROLES))
        self.users = _FakeBuilder([_page(list(users))])
        self.applications = _FakeApplications(list(applications), app_owners or {})
        self.groups = _FakeGroups(list(groups), group_owners or {})
        self.service_principals = _FakeServicePrincipals(sps, list(graph_assignments))
        self.oauth2_permission_grants = _FakeBuilder([_page(list(grants))])
        self.role_management = _FakeRoleManagement(list(role_assignments), list(role_definitions))


def test_app_owner_with_global_admin_service_principal():
    client = FakeGraphClient(
        users=[_user("u-alice", "alice@example.com")],
        applications=[_app("a-legacy", "client-legacy", "LegacyReportingApp")],
        app_owners={"a-legacy": [_owner_user("u-alice")]},
        service_principals_by_app_id={
            "client-legacy": SimpleNamespace(id="sp-legacy", app_id="client-legacy")
        },
        role_assignments=[_role_assignment("sp-legacy", GLOBAL_ADMIN_ROLE_TEMPLATE_ID)],
        role_definitions=[_role_definition(GLOBAL_ADMIN_ROLE_TEMPLATE_ID, "Global Administrator")],
    )

    nodes, edges = asyncio.run(load_live_tenant(client))

    node_ids = {n.id for n in nodes}
    assert "user-u-alice" in node_ids
    assert "app-a-legacy" in node_ids
    role_node_id = f"role-{GLOBAL_ADMIN_ROLE_TEMPLATE_ID}"
    assert role_node_id in node_ids
    role_node = next(n for n in nodes if n.id == role_node_id)
    assert role_node.tier == PrivilegeTier.GLOBAL_ADMIN
    assert role_node.type == NodeType.ROLE

    edge_signatures = {(e.source, e.target, e.type) for e in edges}
    assert ("user-u-alice", "app-a-legacy", EdgeType.OWNS_APP) in edge_signatures
    assert ("user-u-alice", "app-a-legacy", EdgeType.CAN_ADD_CREDENTIAL) in edge_signatures
    assert ("app-a-legacy", role_node_id, EdgeType.APP_HAS_ROLE) in edge_signatures


def test_group_owner_with_standard_role_does_not_create_role_node():
    client = FakeGraphClient(
        users=[_user("u-dana", "dana@example.com")],
        groups=[_group("g-finance", "Finance-Readers")],
        group_owners={"g-finance": [_owner_user("u-dana")]},
        role_assignments=[_role_assignment("g-finance", "reader-role-id")],
        role_definitions=[_role_definition("reader-role-id", "Directory Readers")],
    )

    nodes, edges = asyncio.run(load_live_tenant(client))

    edge_signatures = {(e.source, e.target, e.type) for e in edges}
    assert ("user-u-dana", "group-g-finance", EdgeType.CAN_ADD_MEMBER) in edge_signatures
    assert not any(e.type == EdgeType.GROUP_HAS_ROLE for e in edges)
    assert not any(n.id == "role-reader-role-id" for n in nodes)


def test_user_pagination_collects_both_pages():
    client = FakeGraphClient()
    client.users = _FakeBuilder(
        [
            _page([_user("u-1", "one@example.com")], next_link="https://graph/next"),
            _page([_user("u-2", "two@example.com")]),
        ]
    )

    nodes, _ = asyncio.run(load_live_tenant(client))

    user_node_ids = {n.id for n in nodes if n.type == NodeType.IDENTITY}
    assert user_node_ids == {"user-u-1", "user-u-2"}


def test_service_principal_owner_is_skipped():
    client = FakeGraphClient(
        applications=[_app("a-svc", "client-svc", "SomeApp")],
        app_owners={"a-svc": [_owner_service_principal("sp-owner")]},
    )

    _, edges = asyncio.run(load_live_tenant(client))

    assert not any(e.type in (EdgeType.OWNS_APP, EdgeType.CAN_ADD_CREDENTIAL) for e in edges)


def test_elevated_role_template_ids_do_not_include_global_admin():
    assert GLOBAL_ADMIN_ROLE_TEMPLATE_ID not in ELEVATED_ROLE_TEMPLATE_IDS


def test_app_without_service_principal_is_still_ingested():
    client = FakeGraphClient(
        users=[_user("u-erin", "erin@example.com")],
        applications=[_app("a-orphan", "client-orphan", "NeverConsentedApp")],
        app_owners={"a-orphan": [_owner_user("u-erin")]},
    )

    nodes, edges = asyncio.run(load_live_tenant(client))

    assert "app-a-orphan" in {n.id for n in nodes}
    edge_signatures = {(e.source, e.target, e.type) for e in edges}
    assert ("user-u-erin", "app-a-orphan", EdgeType.OWNS_APP) in edge_signatures
    assert not any(e.type == EdgeType.APP_HAS_ROLE for e in edges)


# --- Pivot P7: service principals, Graph permissions, credentials -----------------


def _by_id(nodes):
    return {n.id: n for n in nodes}


def _sigs(edges):
    return {(e.source, e.target, e.type) for e in edges}


def test_app_backed_sp_becomes_node_with_credential_metadata():
    client = FakeGraphClient(
        users=[_user("u-grace", "grace@example.com")],
        applications=[
            _app("a-bot", "client-bot", "DeployBot", password_credentials=[_cred(730), _cred(30, started_days_ago=60)])
        ],
        app_owners={"a-bot": [_owner_user("u-grace")]},
        service_principals=[_sp("s-bot", "client-bot", "DeployBot", key_credentials=[_cred(365)])],
        graph_assignments=[_graph_assignment("s-bot", ROLEMGMT_ROLE_ID)],
    )

    nodes, edges = asyncio.run(load_live_tenant(client))
    nodes_by_id = _by_id(nodes)

    sp = nodes_by_id["sp-s-bot"]
    assert sp.type == NodeType.SERVICE_PRINCIPAL
    # The 30-day secret expired 30 days ago: only the 730-day secret + the cert are active.
    assert sp.properties["credential_types"] == ["secret", "certificate"]
    assert sp.properties["active_credential_count"] == 2
    assert sp.properties["secret_max_lifetime_days"] == 730
    assert sp.properties["is_agent"] is False

    perm = nodes_by_id["perm-application-RoleManagement.ReadWrite.Directory"]
    assert perm.type == NodeType.PERMISSION
    assert perm.tier == PrivilegeTier.GLOBAL_ADMIN

    assert ("app-a-bot", "sp-s-bot", EdgeType.HAS_SERVICE_PRINCIPAL) in _sigs(edges)
    assert ("sp-s-bot", perm.id, EdgeType.HAS_APP_PERMISSION) in _sigs(edges)
    # Microsoft Graph's own SP is a resource, not a scored identity.
    assert "sp-" + GRAPH_SP_ID not in nodes_by_id


def test_external_sp_with_tenant_wide_grant_is_ingested():
    client = FakeGraphClient(
        service_principals=[
            _sp(
                "s-notes",
                "client-external",
                "MeetingNotes",
                sign_in_audience="AzureADMultipleOrgs",
                verified_publisher=SimpleNamespace(verified_publisher_id=None),
            ),
            _sp("s-noise", "client-noise", "FirstPartyNoise"),
        ],
        grants=[
            _grant("s-notes", "Mail.Read User.Read"),
            _grant("s-notes", "Mail.Read", consent_type="Principal"),  # per-user grant doesn't downgrade
            _grant("s-notes", "Calendars.Read", resource_id="some-other-api"),  # not Graph: ignored
        ],
    )

    nodes, edges = asyncio.run(load_live_tenant(client))
    nodes_by_id = _by_id(nodes)

    assert "sp-s-noise" not in nodes_by_id  # no app, permission or role: skipped
    sp = nodes_by_id["sp-s-notes"]
    assert sp.properties["multi_tenant"] is True
    assert sp.properties["publisher_verified"] is False
    grants = {(e.target, e.properties["consent_type"]) for e in edges if e.type == EdgeType.HAS_DELEGATED_GRANT}
    assert grants == {("perm-delegated-Mail.Read", "AllPrincipals"), ("perm-delegated-User.Read", "AllPrincipals")}
    assert nodes_by_id["perm-delegated-Mail.Read"].tier == PrivilegeTier.ELEVATED
    assert nodes_by_id["perm-delegated-User.Read"].tier == PrivilegeTier.STANDARD


def test_agent_identity_and_sp_held_role():
    client = FakeGraphClient(
        service_principals=[_sp("s-agent", None, "HelperAgent", odata_type=AGENT_IDENTITY_ODATA_TYPE)],
        role_assignments=[_role_assignment("s-agent", GLOBAL_ADMIN_ROLE_TEMPLATE_ID)],
        role_definitions=[_role_definition(GLOBAL_ADMIN_ROLE_TEMPLATE_ID, "Global Administrator")],
    )

    nodes, edges = asyncio.run(load_live_tenant(client))

    assert _by_id(nodes)["sp-s-agent"].properties["is_agent"] is True
    assert ("sp-s-agent", f"role-{GLOBAL_ADMIN_ROLE_TEMPLATE_ID}", EdgeType.SP_HAS_ROLE) in _sigs(edges)


def test_app_admin_role_gets_tenant_wide_credential_edges():
    app_admin = "9b895d92-2cd3-44c7-9d02-a6ac2d5ea5c3"
    client = FakeGraphClient(
        applications=[_app("a-1", "c-1", "One"), _app("a-2", "c-2", "Two")],
        groups=[_group("g-appadmins", "AppAdmins")],
        role_assignments=[_role_assignment("g-appadmins", app_admin)],
        role_definitions=[_role_definition(app_admin, "Application Administrator")],
    )

    _, edges = asyncio.run(load_live_tenant(client))

    role_edges = [e for e in edges if e.source == f"role-{app_admin}" and e.type == EdgeType.CAN_ADD_CREDENTIAL]
    assert {e.target for e in role_edges} == {"app-a-1", "app-a-2"}
    assert all(e.properties == {"scope": "tenant"} for e in role_edges)


def test_live_ingestion_output_builds_and_scores():
    """End to end: live-shaped data -> graph builder -> traversal + NHI scoring."""
    from app.graph.builder import build_graph
    from app.nhi.scoring import score_all
    from app.rules.engine import run_all_rules

    client = FakeGraphClient(
        users=[_user("u-grace", "grace@example.com")],
        applications=[_app("a-bot", "client-bot", "DeployBot", password_credentials=[_cred(730)])],
        app_owners={"a-bot": [_owner_user("u-grace")]},
        service_principals=[_sp("s-bot", "client-bot", "DeployBot")],
        graph_assignments=[_graph_assignment("s-bot", ROLEMGMT_ROLE_ID)],
    )
    graph = build_graph(*asyncio.run(load_live_tenant(client)))

    scores = {s.node_id: s for s in score_all(graph)}
    # tier-0 permission 40 + privileged entry point 25 + secret 5 + long-lived secret 5
    assert scores["sp-s-bot"].score == 75
    assert scores["sp-s-bot"].band == "critical"
    escalations = run_all_rules(graph)
    assert any(
        e.source == "user-u-grace" and e.target == "perm-application-RoleManagement.ReadWrite.Directory"
        for e in escalations
    )
