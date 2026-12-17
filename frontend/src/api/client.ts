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

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
  escalation_edges: EscalationEdge[];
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
