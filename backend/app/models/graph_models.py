import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, Field, computed_field

# Free-form, typed metadata on nodes/edges (e.g. a service principal's
# credential hygiene, a consent grant's consent_type). Kept to JSON-scalar
# values plus string lists so fixture and live data stay trivially
# serializable and nothing arbitrary (nested objects, code) rides along.
PropertyValue = str | int | bool | list[str]


class NodeType(StrEnum):
    IDENTITY = "identity"
    GROUP = "group"
    ROLE = "role"
    RESOURCE = "resource"  # app registration
    SERVICE_PRINCIPAL = "service_principal"
    PERMISSION = "permission"  # a Graph API permission, e.g. RoleManagement.ReadWrite.Directory


class PrivilegeTier(StrEnum):
    STANDARD = "standard"
    ELEVATED = "elevated"
    GLOBAL_ADMIN = "global_admin"


class EdgeType(StrEnum):
    MEMBER_OF = "MemberOf"
    HAS_ROLE = "HasRole"
    OWNS_APP = "OwnsApp"
    APP_HAS_ROLE = "AppHasRole"
    CAN_ADD_CREDENTIAL = "CanAddCredential"
    CAN_RESET_PASSWORD = "CanResetPassword"
    CAN_ADD_MEMBER = "CanAddMember"
    GROUP_HAS_ROLE = "GroupHasRole"
    ESCALATES_TO = "EscalatesTo"
    HAS_SERVICE_PRINCIPAL = "HasServicePrincipal"  # app registration -> its service principal
    HAS_APP_PERMISSION = "HasAppPermission"  # SP -> permission (application permission / appRoleAssignment)
    HAS_DELEGATED_GRANT = "HasDelegatedGrant"  # SP -> permission (oauth2PermissionGrant)
    SP_HAS_ROLE = "SpHasRole"  # SP -> directory role


class Node(BaseModel):
    id: str
    type: NodeType
    display_name: str
    tier: PrivilegeTier = PrivilegeTier.STANDARD
    properties: dict[str, PropertyValue] = Field(default_factory=dict)


class Edge(BaseModel):
    source: str
    target: str
    type: EdgeType
    properties: dict[str, PropertyValue] = Field(default_factory=dict)


class EscalationHop(BaseModel):
    """One step of an EscalationEdge's underlying path, for hop-by-hop animation."""

    source: str
    target: str
    type: EdgeType
    narration: str


class EscalationEdge(Edge):
    """An edge computed by a rule in app/rules/, not a raw ingested relationship."""

    rule: str
    narration: str
    hops: list[EscalationHop]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def id(self) -> str:
        """Stable id derived from the path itself, not from list position.

        Same rule + endpoints + hop sequence always hashes to the same id
        across requests, so a client can refer to a path (e.g. a future
        POST /explain {path_id}) and the server recomputes the path from the
        graph instead of trusting path contents sent by the client.
        Narration text is deliberately excluded: it's presentation, and
        display names changing shouldn't change a path's identity.
        """
        key = json.dumps(
            [
                self.rule,
                self.source,
                self.target,
                [[hop.source, hop.target, hop.type] for hop in self.hops],
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def path_length(self) -> int:
        """Real graph distance: distinct raw edges walked, for ranking paths.

        `hops` is a narration script, not a path: it can revisit an edge
        (rule 1 narrates OwnsApp and CanAddCredential on the same
        identity->app pair) and ends with a synthetic EscalatesTo summary
        step. Counting hops directly overstated every path.
        """
        return len(
            {(hop.source, hop.target) for hop in self.hops if hop.type != EdgeType.ESCALATES_TO}
        )
