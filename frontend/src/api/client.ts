// Mirrors backend/app/models/graph_models.py — keep the two in sync.
export type NodeType =
  | "identity"
  | "group"
  | "role"
  | "resource"
  | "service_principal"
  | "permission";
export type PrivilegeTier = "standard" | "elevated" | "global_admin";
export type EdgeType =
  | "MemberOf"
  | "HasRole"
  | "OwnsApp"
  | "AppHasRole"
  | "CanAddCredential"
  | "CanResetPassword"
  | "CanAddMember"
  | "GroupHasRole"
  | "EscalatesTo"
  | "HasServicePrincipal"
  | "HasAppPermission"
  | "HasDelegatedGrant"
  | "SpHasRole";

export type PropertyValue = string | number | boolean | string[];

export interface GraphNode {
  id: string;
  type: NodeType;
  display_name: string;
  tier: PrivilegeTier;
  properties: Record<string, PropertyValue>;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: EdgeType;
  properties: Record<string, PropertyValue>;
}

export interface EscalationHop {
  source: string;
  target: string;
  type: EdgeType;
  narration: string;
}

export interface EscalationEdge extends GraphEdge {
  // Stable hash of rule + endpoints + hop sequence (see EscalationEdge.id).
  id: string;
  // Distinct raw graph edges walked (hops.length counts narration steps).
  path_length: number;
  rule: string;
  narration: string;
  hops: EscalationHop[];
}

// Mirrors backend/app/nhi/scoring.py (RiskBand, RiskFactor, NhiScore).
export type RiskBand = "low" | "medium" | "high" | "critical";

export interface RiskFactor {
  code: string;
  points: number;
  reason: string;
}

export interface NhiScore {
  node_id: string;
  display_name: string;
  is_agent: boolean;
  score: number; // 0..100
  band: RiskBand;
  factors: RiskFactor[];
}

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
  escalation_edges: EscalationEdge[];
  nhi_scores: NhiScore[]; // service principals, riskiest first
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

async function get<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`);
  if (!response.ok) {
    throw new Error(`${path} responded ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export function getHealth(): Promise<{ status: string }> {
  return get("/health");
}

export function getGraph(): Promise<GraphData> {
  return get("/graph");
}

// --- Natural-language query (mirrors backend/app/graph/query.py) -------------

export const MAX_QUESTION_LENGTH = 300; // backend/app/nl/fallback_parser.py

export interface NodeFilter {
  type?: NodeType;
  min_tier?: PrivilegeTier;
  node_ref?: string;
}

export interface GraphQuery {
  start: NodeFilter;
  target: NodeFilter;
  max_hops: number;
  via_edge_types?: EdgeType[];
  shortest_only: boolean;
  limit: number;
}

export interface PathEdge {
  source: string;
  target: string;
  type: EdgeType;
}

export interface QueryPath {
  nodes: string[];
  edges: PathEdge[];
  hops: number;
}

export interface QueryResult {
  paths: QueryPath[];
  matched_sources: string[];
  matched_targets: string[];
  truncated: boolean;
}

export interface QueryResponse {
  parser: "rules" | "llm";
  query: GraphQuery;
  result: QueryResult;
}

/** The backend understood the request but refused the question (HTTP 422). */
export class QueryRejectedError extends Error {
  constructor(
    message: string,
    readonly examples: string[],
  ) {
    super(message);
    this.name = "QueryRejectedError";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export async function runQuery(question: string, signal?: AbortSignal): Promise<QueryResponse> {
  const response = await fetch(`${API_BASE_URL}/query?q=${encodeURIComponent(question)}`, { signal });
  if (response.status === 422) {
    // Two 422 shapes: our own {detail: {message, examples}} from the parser,
    // and FastAPI's validation list (e.g. question too long).
    const body: unknown = await response.json().catch(() => null);
    const detail = isRecord(body) ? body.detail : null;
    if (isRecord(detail) && typeof detail.message === "string") {
      const examples = Array.isArray(detail.examples)
        ? detail.examples.filter((e): e is string => typeof e === "string")
        : [];
      throw new QueryRejectedError(detail.message, examples);
    }
    throw new QueryRejectedError(`Questions must be 1–${MAX_QUESTION_LENGTH} characters.`, []);
  }
  if (!response.ok) {
    throw new Error(`/query responded ${response.status}`);
  }
  return response.json() as Promise<QueryResponse>;
}

/** Which LLM (if any) handles questions the rule parser can't. Mirrors Settings.llm_provider. */
export type LlmProvider = "none" | "anthropic" | "ollama";

export interface QueryExamples {
  examples: string[];
  llmProvider: LlmProvider;
}

export async function getQueryExamples(): Promise<QueryExamples> {
  const body = await get<{ examples: string[]; llm_provider: LlmProvider }>("/query/examples");
  return { examples: body.examples, llmProvider: body.llm_provider };
}

// --- Explain & remediate (mirrors backend/app/remediation/) -----------------

export type FixAction = "remove" | "restrict" | "review";

export interface Fix {
  id: string;
  action: FixAction;
  title: string;
  summary: string;
  rationale: string;
  powershell: string;
  terraform: string | null;
  scopes: string[];
  addresses: string[];
}

export interface Explanation {
  subject_kind: "path" | "service_principal";
  subject_id: string;
  title: string;
  explanation: string;
  source: "template" | "llm";
  notice: string | null;
  ai_available: boolean;
  synthetic_ids: boolean;
  fixes: Fix[];
  powershell: string;
  terraform: string | null;
}

/** What to explain: an escalation path (by EscalationEdge.id) or a scored service principal. */
export type ExplainTarget = { kind: "path"; id: string } | { kind: "service_principal"; id: string };

export function getExplanation(target: ExplainTarget, ai: boolean, signal?: AbortSignal): Promise<Explanation> {
  const segment = target.kind === "path" ? "path" : "sp";
  // Ids only, never path contents: the server recomputes the finding itself.
  const url = `${API_BASE_URL}/explain/${segment}/${encodeURIComponent(target.id)}${ai ? "?ai=true" : ""}`;
  return fetch(url, { signal }).then((response) => {
    if (!response.ok) throw new Error(`/explain responded ${response.status}`);
    return response.json() as Promise<Explanation>;
  });
}
