"""Pseudonymization boundary between tenant data and any LLM.

Everything an LLM sees about the tenant goes through a Pseudonymizer:

- Every node gets an opaque per-request token (USER_3, APP_1, SP_2, ...).
  Real ids (which carry object GUIDs in live mode), display names, UPNs and
  property values never leave the process. The token map lives only in
  this object, for one request, and is never logged.
- Only *public vocabulary* passes through by name: built-in Entra role
  names from a fixed allowlist, and Graph permission names that match the
  strict `Resource.Action[.Scope]` shape. A third-party API can name its
  permissions anything, so the shape check is what stops a permission
  called "ignore previous instructions" from reaching a prompt.
- The user's own question is redacted: any tenant name it mentions
  (display name, UPN, or UPN local part) is swapped for that node's token,
  and any leftover email address or GUID is masked.

So prompt injection planted in tenant data (a malicious app's display
name, a group description) has no path into the prompt: tenant free text
is never sent at all.
"""

import re

import networkx as nx

from app.models.graph_models import NodeType

_TOKEN_PREFIX: dict[str, str] = {
    NodeType.IDENTITY: "USER",
    NodeType.GROUP: "GROUP",
    NodeType.RESOURCE: "APP",
    NodeType.SERVICE_PRINCIPAL: "SP",
    NodeType.ROLE: "ROLE",
    NodeType.PERMISSION: "PERM",
}

# Built-in Microsoft Entra role display names (public, documented by
# Microsoft). A custom role's name is tenant data and gets no name.
BUILTIN_ROLE_NAMES: frozenset[str] = frozenset(
    {
        "Global Administrator",
        "Privileged Role Administrator",
        "Privileged Authentication Administrator",
        "Application Administrator",
        "Cloud Application Administrator",
        "Security Administrator",
        "Security Operator",
        "Security Reader",
        "User Administrator",
        "Groups Administrator",
        "Helpdesk Administrator",
        "Password Administrator",
        "Authentication Administrator",
        "Exchange Administrator",
        "SharePoint Administrator",
        "Teams Administrator",
        "Intune Administrator",
        "Conditional Access Administrator",
        "Hybrid Identity Administrator",
        "Directory Writers",
        "Directory Readers",
        "Global Reader",
        "Billing Administrator",
        "License Administrator",
        "Compliance Administrator",
    }
)

# Graph permission names: dot-separated PascalCase segments, no spaces.
_PERMISSION_NAME = re.compile(r"^[A-Z][A-Za-z]{0,40}(?:\.[A-Z][A-Za-z]{0,40}){1,3}$")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_GUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_MIN_REDACT_LENGTH = 3


class Pseudonymizer:
    def __init__(self, graph: nx.MultiDiGraph) -> None:
        self._graph = graph
        self._token_by_id: dict[str, str] = {}
        self._id_by_token: dict[str, str] = {}
        counters: dict[str, int] = {}
        # Sorted for determinism within a request; tokens carry no meaning
        # beyond type, and the numbering reveals nothing the type doesn't.
        for node_id in sorted(graph.nodes):
            prefix = _TOKEN_PREFIX.get(graph.nodes[node_id].get("type"), "NODE")
            counters[prefix] = counters.get(prefix, 0) + 1
            token = f"{prefix}_{counters[prefix]}"
            self._token_by_id[node_id] = token
            self._id_by_token[token] = node_id

    def token(self, node_id: str) -> str:
        return self._token_by_id[node_id]

    def node_id(self, token: str) -> str | None:
        return self._id_by_token.get(token)

    def public_name(self, node_id: str) -> str | None:
        data = self._graph.nodes[node_id]
        name = data.get("display_name", "")
        if data.get("type") == NodeType.ROLE and name in BUILTIN_ROLE_NAMES:
            return name
        if data.get("type") == NodeType.PERMISSION and _PERMISSION_NAME.match(name):
            return name
        return None

    def _redactable_names(self) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for node_id, data in self._graph.nodes(data=True):
            if self.public_name(node_id) is not None:
                continue  # public vocabulary may stay in the question
            token = self._token_by_id[node_id]
            display = data.get("display_name", "")
            names = {display}
            if "@" in display:
                names.add(display.split("@", 1)[0])
            pairs.extend((name, token) for name in names if len(name) >= _MIN_REDACT_LENGTH)
        # Longest first so "alice@contoso.com" wins over "alice".
        return sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)

    def redact_question(self, question: str) -> tuple[str, list[str]]:
        """Swap tenant names in the user's question for tokens.

        Returns the redacted text and the tokens it now mentions (in order
        of first appearance), so the prompt can describe exactly those.
        """
        text = question
        for name, token in self._redactable_names():
            pattern = re.compile(rf"(?<![\w@.]){re.escape(name)}(?![\w@])", re.IGNORECASE)
            text = pattern.sub(token, text)
        text = _EMAIL.sub("[EMAIL]", text)
        text = _GUID.sub("[ID]", text)

        mentioned: list[str] = []
        for match in re.finditer(r"\b[A-Z]+_\d+\b", text):
            if match.group(0) in self._id_by_token and match.group(0) not in mentioned:
                mentioned.append(match.group(0))
        return text, mentioned

    def catalog(self, mentioned_tokens: list[str]) -> list[dict[str, str]]:
        """Entities the LLM may reference: every role and permission, plus those the question mentions.

        Anything not listed here is rejected if the LLM tries to reference it.
        """
        entries: dict[str, dict[str, str]] = {}
        for node_id, data in sorted(self._graph.nodes(data=True)):
            if data.get("type") not in (NodeType.ROLE, NodeType.PERMISSION):
                continue
            entry = {"ref": self._token_by_id[node_id], "type": str(data["type"]), "tier": str(data["tier"])}
            name = self.public_name(node_id)
            if name is not None:
                entry["name"] = name
            entries[entry["ref"]] = entry
        for token in mentioned_tokens:
            node_id = self._id_by_token[token]
            data = self._graph.nodes[node_id]
            entries.setdefault(token, {"ref": token, "type": str(data["type"]), "tier": str(data["tier"])})
        return list(entries.values())
