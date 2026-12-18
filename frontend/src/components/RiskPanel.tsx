import { useState } from "react";

import type { NhiScore, RiskBand } from "../api/client";

export const RISK_BAND_VAR: Record<RiskBand, string> = {
  low: "--risk-low",
  medium: "--risk-medium",
  high: "--risk-high",
  critical: "--risk-critical",
};

const BAND_LABEL: Record<RiskBand, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
  critical: "Critical",
};

interface RiskPanelProps {
  scores: NhiScore[];
  selectedNodeId: string | null;
  onSelect: (nodeId: string | null) => void;
  onExplain: (nodeId: string) => void;
}

export function AgentBadge() {
  return (
    <span
      title="AI agent identity"
      style={{
        fontSize: 9,
        fontWeight: 700,
        letterSpacing: 0.5,
        padding: "1px 4px",
        borderRadius: 3,
        border: "1px solid var(--query-highlight)",
        color: "var(--query-highlight)",
        flexShrink: 0,
      }}
    >
      AI
    </span>
  );
}

/**
 * Service-principal / AI-agent risk leaderboard, riskiest first (the API's
 * order). Clicking a row selects that service principal in the graph and
 * expands its factor breakdown; the row for whatever node is selected is
 * the expanded one, so clicking the hexagon in the graph expands it too.
 * Every number shown comes straight from /graph's nhi_scores — nothing is
 * scored client-side.
 */
export function RiskPanel({ scores, selectedNodeId, onSelect, onExplain }: RiskPanelProps) {
  const [isCollapsed, setIsCollapsed] = useState(false);

  if (scores.length === 0) return null;

  return (
    // Top of the right sidebar (above NarrationPanel), not a canvas overlay:
    // an overlay covered graph nodes that zoomToFit had framed underneath it.
    <section
      style={{
        flexShrink: 0,
        maxHeight: "50%",
        display: "flex",
        flexDirection: "column",
        borderBottom: "1px solid var(--acheron-border)",
      }}
    >
      <button
        onClick={() => setIsCollapsed((v) => !v)}
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          background: "none",
          border: "none",
          padding: "16px 16px 12px",
          cursor: "pointer",
          color: "var(--acheron-text-dim)",
          fontSize: 12,
          textTransform: "uppercase",
          letterSpacing: 1,
          fontWeight: 700,
        }}
      >
        <span>Service principal risk</span>
        <span style={{ fontSize: 10 }}>{isCollapsed ? "▼" : "▲"}</span>
      </button>

      {!isCollapsed && (
        <div style={{ overflowY: "auto" }}>
          {scores.map((s) => {
            const isSelected = s.node_id === selectedNodeId;
            const color = `var(${RISK_BAND_VAR[s.band]})`;
            return (
              <div key={s.node_id} style={{ borderTop: "1px solid var(--acheron-border)" }}>
                <button
                  onClick={() => onSelect(isSelected ? null : s.node_id)}
                  aria-expanded={isSelected}
                  style={{
                    display: "block",
                    width: "100%",
                    textAlign: "left",
                    background: isSelected ? "var(--acheron-bg)" : "none",
                    border: "none",
                    padding: "8px 16px",
                    cursor: "pointer",
                    color: "var(--acheron-text)",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5 }}>
                    {/* Tenant text: rendered as a React text node (escaped), truncated for layout. */}
                    <span
                      title={s.display_name}
                      style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}
                    >
                      {s.display_name}
                    </span>
                    {s.is_agent && <AgentBadge />}
                    <span style={{ marginLeft: "auto", fontWeight: 700, color, flexShrink: 0 }}>{s.score}</span>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 5 }}>
                    <div style={{ flex: 1, height: 5, borderRadius: 3, background: "var(--acheron-border)" }}>
                      <div style={{ width: `${s.score}%`, height: "100%", borderRadius: 3, background: color }} />
                    </div>
                    <span style={{ fontSize: 10, fontWeight: 700, color, width: 46, textAlign: "right" }}>
                      {BAND_LABEL[s.band]}
                    </span>
                  </div>
                </button>

                {isSelected && (
                  <ul style={{ listStyle: "none", margin: 0, padding: "2px 16px 10px" }}>
                    {s.factors.length === 0 && (
                      <li style={{ fontSize: 12, color: "var(--acheron-text-dim)" }}>No risk factors found.</li>
                    )}
                    {s.factors.map((f) => (
                      <li key={f.code} style={{ display: "flex", gap: 8, fontSize: 12, lineHeight: 1.35, padding: "3px 0" }}>
                        <span style={{ fontWeight: 700, color, width: 26, flexShrink: 0, textAlign: "right" }}>
                          +{f.points}
                        </span>
                        <span style={{ color: "var(--acheron-text-dim)" }}>{f.reason}</span>
                      </li>
                    ))}
                    <li style={{ paddingTop: 6 }}>
                      <button onClick={() => onExplain(s.node_id)} style={{
                          background: "none",
                          border: "1px solid var(--query-highlight)",
                          borderRadius: 4,
                          color: "var(--query-highlight)",
                          fontSize: 12,
                          padding: "3px 10px",
                          cursor: "pointer",
                        }}>
                        Explain &amp; fix
                      </button>
                    </li>
                  </ul>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
