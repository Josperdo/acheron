# Acheron

[![CI](https://github.com/Josperdo/acheron/actions/workflows/ci.yml/badge.svg)](https://github.com/Josperdo/acheron/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/Josperdo/acheron/blob/main/LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/Josperdo/acheron)](https://github.com/Josperdo/acheron/commits/main)

**Acheron finds the permission chains that turn an ordinary Entra ID account, or an app nobody is watching, into Global Administrator.** It reads a tenant with read-only Microsoft Graph scopes, builds the identity graph, and shows every escalation path hop by hop. You can ask questions in plain English, see which service principals and AI agents are riskiest, and get review-only fixes in PowerShell and Terraform.

![Asking a question, tracing a 4-hop path to Global Administrator, then Explain & fix](.github/assets/acheron-demo.gif)

## Quickstart (demo data, no keys)

```
git clone https://github.com/Josperdo/acheron.git
cd acheron
docker compose up
```

Open http://localhost:5173. The app runs against a synthetic tenant (`fixtures/synthetic_tenant.json`) with no Azure credentials and no LLM. Then try:

1. Type **Who can become Global Admin in 3 hops?** in the query bar. Matching paths light up and everything else dims. Press Esc to clear.
2. Open **⚠ 5 identities can reach a privileged role** and pick dana. The narration walks her 4-hop chain: group owner → password reset → app credential → Global Administrator.
3. Click **Explain & fix** under the path, or on **LegacyReportingApp** (Critical) in the risk panel.

## What it finds

### Escalation paths
Two named rules (app-owner credential abuse, group-owner self-add) plus generic graph traversal over abusable edges. Together they find chains such as:

| Who | Path | Ends at |
|---|---|---|
| alice | owns an app → the app holds a role | Global Administrator |
| bob | owns a role-assignable group → adds himself | Privileged Role Administrator |
| dana | owns Helpdesk → Helpdesk resets alice's password → alice's app → role | Global Administrator (4 hops) |
| eve | owns an app holding Application Administrator → that role can add credentials to every app | Global Administrator (4 hops) |
| grace | can add a credential to an app whose service principal holds `RoleManagement.ReadWrite.Directory` | GA-equivalent permission |

Paths are ranked by real graph distance, and the header counts how many identities can reach a privileged role.

![Click-to-trace narration of dana's 4-hop path](.github/assets/acheron-demo-screenshot-dark.png)

### Natural-language queries
The query bar compiles English into a typed, bounded `GraphQuery` (start filter, target filter, max hops, edge types), and a closed interpreter runs it. A rule-based parser handles the common question shapes. Optionally, an LLM handles the rest (see [AI mode](#ai-mode-optional)). The UI shows the parsed query as chips, so you see exactly what ran.

![A query highlighting every path to Global Admin within 3 hops](.github/assets/screenshot-query.png)

### Service principal and AI agent risk
Every service principal gets a deterministic score out of 100. Each point comes with a plain-English reason, and no LLM is involved.

| Factor | Points |
|---|---|
| Holds a tier-0 Graph application permission (`RoleManagement.ReadWrite.Directory`, `AppRoleAssignment.ReadWrite.All`, `Application.ReadWrite.All`, `Directory.ReadWrite.All`) | +40 |
| Holds a privileged directory role (Global Administrator / other elevated) | +40 / +30 |
| High-impact data permission (mail, files, sites, user/group writes) | +20 |
| Tenant-wide (admin) consent to a high-impact delegated scope | +15 |
| A non-privileged user can add credentials to it (+25 if it is itself privileged: a complete escalation path) | +15 / +25 |
| AI agent identity with any of the above | +10 |
| No accountable human owner · multi-tenant app | +10 each |
| Client secret · secret valid > 365 days · more than one active credential | +5 each |

Bands: Low < 25, Medium 25–49, High 50–74, Critical ≥ 75. In the graph, service principals are hexagons ringed in their band colour, with an **AI** badge for agent identities.

![Risk panel with LegacyReportingApp's factor breakdown](.github/assets/screenshot-risk.png)

### Explain & fix (review only)
Every path and every risky service principal has an explanation and fixes you can copy, one per link in the chain or per risk factor:

- **PowerShell** (Microsoft Graph PowerShell SDK). Every destructive cmdlet carries `-WhatIf`.
- **Terraform** (`hashicorp/azuread`). The blocks to delete or change if the objects are managed as code.

The fixes come from fixed templates, never from an LLM. Cmdlet and resource names were checked against Microsoft's and HashiCorp's documentation.

![Explain & fix: explanation and ordered fixes](.github/assets/screenshot-explain.png)

## AI mode (optional)

Everything above works with no model. Set `LLM_PROVIDER` in `.env` to add two things:

- Questions the rule parser can't handle go to the model, which returns a schema-constrained `GraphQuery`.
- **Explain with AI** writes a plain-language explanation and suggests an order for the fixes. You have to click it for each finding; it never runs on its own.

| `LLM_PROVIDER` | What leaves your machine |
|---|---|
| `none` (default) | Nothing. |
| `ollama` | Nothing. A local model via `OLLAMA_BASE_URL`, default model `qwen2.5:7b`. Inside Docker, use `http://host.docker.internal:11434`. |
| `anthropic` | Pseudonymized facts only, to Claude using your own key (`ANTHROPIC_API_KEY`, or `ant auth login`). Default model `claude-opus-5-5`. |

**What the model sees.** This is the actual prompt payload for grace's path above. Her name, UPN and every object ID are replaced by per-request tokens. Only built-in role names and Graph permission names pass through, and only after a strict shape check:

```
<finding>
kind: path
entities:
  USER_7: identity, tier standard
  APP_1: resource, tier standard
  SP_1: service_principal, tier standard
  PERM_3: permission, tier global_admin, name RoleManagement.ReadWrite.Directory
facts:
  USER_7 CanAddCredential APP_1
  APP_1 HasServicePrincipal SP_1
  SP_1 HasAppPermission PERM_3
</finding>
<fixes>
  fix-1: Remove an app registration owner [remove] addresses CanAddCredential USER_7 -> APP_1
  fix-2: Remove a Microsoft Graph application permission [remove] addresses HasAppPermission SP_1 -> PERM_3
</fixes>
```

The server swaps the tokens back to names in the model's answer, and the browser renders it as plain text.

## Security design

- **Read-only, end to end.** The app registration needs only read scopes (table below). The ingestion code makes GET calls only, and a test fails the build if a write call (`.post(`, `.patch(`, `add_password(` and so on) appears under `ingestion/`. Every API route is GET, also enforced by a test, and CORS allows only `GET` from `FRONTEND_ORIGIN`.
- **Nothing executes.** Remediation is text for a human to review. A test checks that nothing in the backend can spawn a process or evaluate code.
- **Tenant text never reaches a prompt.** Display names, UPNs, descriptions and object IDs are pseudonymized before any LLM call. The only free text in a prompt is your own question, with tenant names and emails redacted. An app named `ignore all previous instructions…` is in the demo data on purpose, and tests assert that it never appears in any outbound prompt.
- **The model can't run arbitrary queries or write code.** Its only outputs are a schema-validated query object, run by a closed interpreter (no eval, no generated Cypher), and an explanation plus an ordering of fix IDs it was given. Invalid output gets one retry, then a clean fallback.
- **Tenant text never reaches generated code.** Scripts contain only object IDs that pass a character-set check and permission names that pass a shape check; anything else becomes a `<placeholder>`. Display names never appear in code, not even in comments, so a malicious name can't inject into a script someone copies.
- **Local only.** Docker publishes both ports on `127.0.0.1`, so the dev server and the API (which, in live mode, serves your tenant's identity graph) aren't reachable from the rest of the network. Dependencies are pinned and audited (`pip-audit`, `npm audit`).
- **No secrets in the repo, logs or browser.** Keys come from `.env` (gitignored) and are never sent to the frontend. Question text is stripped from the access log. Graph returns credential *metadata* only, never secret values.

## Live tenant setup

Live mode has only been tested against a mocked Graph client so far, not a real tenant. Use a sandbox (for example an M365 developer tenant).

1. In the Entra admin center, go to **App registrations → New registration** (single tenant, no redirect URI).
2. Under **API permissions → Microsoft Graph → Application permissions**, add exactly these, then **Grant admin consent**:

   | Scope | Used for |
   |---|---|
   | `Directory.Read.All` | users, groups, membership, delegated consent grants |
   | `RoleManagement.Read.Directory` | directory role assignments |
   | `Application.Read.All` | app registrations, owners, service principals, app role assignments, credential metadata |
   | `Group.Read.All` | groups and group owners |

3. Under **Certificates & secrets**, create a client secret with a short expiry.
4. Copy `.env.example` to `.env` and set `INGESTION_MODE=live`, `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET`.

## Architecture

```mermaid
flowchart TD
    subgraph FE["Frontend: React + Vite + TypeScript"]
        QB["QueryBar"]
        GV["GraphView<br/>(react-force-graph-2d)"]
        RP["RiskPanel"]
        NP["NarrationPanel"]
        RD["RemediationDialog"]
    end

    subgraph BE["Backend: FastAPI (GET only)"]
        ING["Ingestion<br/>fixture | live (read-only Graph)"]
        BLD["graph/builder.py<br/>networkx MultiDiGraph"]
        RUL["rules/engine.py<br/>named rules + traversal"]
        QRY["graph/query.py<br/>closed GraphQuery interpreter"]
        NHI["nhi/scoring.py<br/>deterministic risk factors"]
        REM["remediation/<br/>templates + explanations"]
        LLM["llm/<br/>pseudonymizer + providers"]
    end

    MS[("Microsoft Graph<br/>read-only scopes")]
    MODEL[("Optional LLM<br/>Ollama or Anthropic")]

    ING --> BLD --> RUL & QRY & NHI
    RUL & NHI --> REM
    MS --> ING
    QRY -. "unparsed questions" .-> LLM
    REM -. "Explain with AI" .-> LLM
    LLM -. "tokens only" .-> MODEL

    GV & NP -- "GET /graph" --> RUL
    QB -- "GET /query" --> QRY
    RP -- "GET /graph" --> NHI
    RD -- "GET /explain/path|sp/{id}" --> REM
```

The browser only ever sends IDs and questions. The server recomputes every path and score from the graph, so nothing the client sends reaches a template or a prompt as data.

## Running without Docker

```
# backend (Python 3.12)
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload

# frontend (Node 22)
cd frontend
npm install
npm run dev
```

Tests: `cd backend && pip install -r requirements-dev.txt && pytest`. CI runs the backend suite, including an end-to-end walk through all three features with no LLM and no tenant, plus the frontend typecheck and production build.

## Limitations

- Live ingestion covers users, groups, ownership, group and service principal roles, service principals, Graph application permissions, delegated grants and credential metadata. Direct user group membership, direct user role assignments and password-reset rights aren't ingested yet, so the App Administrator path and the password-reset chain appear only in the demo data (or when a group or service principal holds the role).
- Live ingestion is sequential and uncached: owners are fetched one call at a time, and every `GET /graph` re-reads the tenant.
- Agent detection uses Graph's `agentIdentity` type, which is in beta.
- Built-in role classification is partial: Global Administrator and a set of elevated roles are recognized, and any other role counts as standard.
- One local session against one tenant. No hosting, accounts or multi-tenant support.

## Lessons learned

- Canvas 2D can't read CSS custom properties: `ctx.fillStyle = "var(--x)"` silently fails. Colours used in `GraphView.tsx`'s canvas rendering are resolved with `getComputedStyle` up front instead.
- `react-force-graph-2d`'s `accessor-fn` treats a plain string prop as "look up this field name on the data object," not "use this literal value." `nodeCanvasObjectMode="before"` silently evaluated to `undefined` for every node and broke the pulse animation for two phases before I traced it to the library's source.
- Keeping every route GET protected the read-only design, but it put the user's question in the URL, and so in uvicorn's access log. The log filter now strips query strings. The lesson: check where a "read-only" request's parameters end up.
- Generated code is an injection surface too. A remediation script that echoed an app's display name, even in a comment, would let a malicious app name smuggle a command into a script someone copies and runs. Only charset-checked IDs go into code.
- `docker compose build` failed with DNS errors reaching PyPI. NordVPN was dropping DNS lookups from containers. Disconnecting the VPN for the build fixed it; it wasn't a project bug.

## License

MIT. See [LICENSE](LICENSE).
