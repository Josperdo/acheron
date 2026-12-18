import type { ReactNode } from "react";

function Dot({ color }: { color: string }) {
  return (
    <span
      style={{
        display: "inline-block",
        width: 8,
        height: 8,
        borderRadius: "50%",
        background: color,
        marginRight: 8,
      }}
    />
  );
}

function Row({ children }: { children: ReactNode }) {
  return <div style={{ display: "flex", alignItems: "center", fontSize: 12, padding: "3px 0" }}>{children}</div>;
}

/**
 * Static color/style key for the graph. Plain HTML overlay, not canvas —
 * unlike GraphView's canvas rendering, real DOM elements can read CSS
 * `var(--x)` custom properties directly, no getComputedStyle resolution
 * needed here.
 */
export function Legend() {
  return (
    <div
      style={{
        position: "absolute",
        top: 12,
        left: 12,
        background: "var(--acheron-panel-bg)",
        border: "1px solid var(--acheron-border)",
        borderRadius: 6,
        padding: "10px 12px",
        color: "var(--acheron-text-dim)",
      }}
    >
      <Row>
        <Dot color="var(--tier-standard)" />
        Standard
      </Row>
      <Row>
        <Dot color="var(--tier-elevated)" />
        Elevated
      </Row>
      <Row>
        <Dot color="var(--tier-global-admin)" />
        Global Admin
      </Row>
      <div style={{ height: 1, background: "var(--acheron-border)", margin: "6px 0" }} />
      <Row>
        {/* Mirrors GraphView's hexagonPath: flat-top hexagon, risk-colored ring. */}
        <svg width="12" height="12" viewBox="-6 -6 12 12" style={{ marginRight: 6, marginLeft: -2 }} aria-hidden="true">
          <polygon
            points="5,0 2.5,4.33 -2.5,4.33 -5,0 -2.5,-4.33 2.5,-4.33"
            fill="var(--tier-standard)"
            stroke="var(--risk-high)"
            strokeWidth="1.4"
          />
        </svg>
        Service principal (ring = risk)
      </Row>
      <Row>
        <span
          style={{
            display: "inline-block",
            fontSize: 8,
            fontWeight: 700,
            lineHeight: "10px",
            padding: "0 2px",
            borderRadius: 5,
            background: "var(--query-highlight)",
            color: "var(--on-accent)",
            marginRight: 6,
            marginLeft: -2,
          }}
        >
          AI
        </span>
        AI agent identity
      </Row>
      <div style={{ height: 1, background: "var(--acheron-border)", margin: "6px 0" }} />
      <Row>
        <span style={{ display: "inline-block", width: 16, height: 0, borderTop: "1px solid var(--acheron-border)", marginRight: 8 }} />
        Permission
      </Row>
      <Row>
        <span
          style={{
            display: "inline-block",
            width: 16,
            height: 0,
            borderTop: "2px dashed var(--tier-elevated)",
            marginRight: 8,
          }}
        />
        Escalation path
      </Row>
      <Row>
        <span
          style={{
            display: "inline-block",
            width: 16,
            height: 0,
            borderTop: "3px solid var(--query-highlight)",
            marginRight: 8,
          }}
        />
        Query match
      </Row>
    </div>
  );
}
