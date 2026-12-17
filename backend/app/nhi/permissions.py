"""Risk classification of Microsoft Graph permissions, shared by live ingestion and scoring.

A permission's tier is what holding it is equivalent to:
- global_admin: tier-0. The holder can grant itself any role or permission,
  so it's Global Administrator-equivalent. Attack-path traversal treats
  these exactly like the GA role.
- elevated: high-impact data access or broad user/directory writes.
- standard: everything else.

Only Microsoft Graph's own permissions are classified; another API's
permission names mean whatever that API says they mean.
"""

from app.models.graph_models import PrivilegeTier

MICROSOFT_GRAPH_APP_ID = "00000003-0000-0000-c000-000000000000"

TIER0_PERMISSIONS: frozenset[str] = frozenset(
    {
        "RoleManagement.ReadWrite.Directory",
        "AppRoleAssignment.ReadWrite.All",
        "Application.ReadWrite.All",
        "Directory.ReadWrite.All",
    }
)

HIGH_IMPACT_PERMISSIONS: frozenset[str] = frozenset(
    {
        "Mail.Read",
        "Mail.ReadWrite",
        "Mail.Send",
        "Files.Read.All",
        "Files.ReadWrite.All",
        "Sites.Read.All",
        "Sites.ReadWrite.All",
        "Sites.FullControl.All",
        "User.ReadWrite.All",
        "Group.ReadWrite.All",
        "GroupMember.ReadWrite.All",
    }
)


def classify_graph_permission(name: str) -> PrivilegeTier:
    if name in TIER0_PERMISSIONS:
        return PrivilegeTier.GLOBAL_ADMIN
    if name in HIGH_IMPACT_PERMISSIONS:
        return PrivilegeTier.ELEVATED
    return PrivilegeTier.STANDARD
