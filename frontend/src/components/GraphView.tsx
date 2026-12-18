import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import ForceGraph2D, { type ForceGraphMethods } from "react-force-graph-2d";

import type { EscalationHop, GraphData, GraphNode, NhiScore, PrivilegeTier } from "../api/client";
import type { Theme } from "../hooks/useTheme";
import { escapeHtml } from "../lib/escapeHtml";
import { RISK_BAND_VAR } from "./RiskPanel";

interface RenderNode extends GraphNode {
  x?: number;
  y?: number;
}

interface RenderLink {
  source: string;
  target: string;
  // force-graph mutates `source`/`target` in place, replacing the string
  // ids with resolved node object references once the physics simulation
  // runs. sourceId/targetId are untouched copies kept for activeHop
  // matching, which needs the original string ids.
  sourceId: string;
  targetId: string;
  type: string;
  isEscalation: boolean;
  label: string;
}

/** Nodes/links matched by a natural-language query; everything else dims. */
export interface GraphHighlight {
  nodeIds: Set<string>;
  /** linkKey(source, target, type) for each matched raw edge. */
  linkKeys: Set<string>;
}

export function linkKey(source: string, target: string, type: string): string {
  return `${source}|${target}|${type}`;
}

interface GraphViewProps {
  graph: GraphData;
  activeHop: EscalationHop | null;
  highlight: GraphHighlight | null;
  onNodeClick: (nodeId: string) => void;
  /** Risk score per service-principal node id (drives the hexagon's risk ring and AI badge). */
  riskByNode: Map<string, NhiScore>;
  selectedNodeId: string | null;
  /** Pan/zoom to this node. A fresh object per request, so re-selecting the same node re-centers. */
  focusRequest: { nodeId: string } | null;
  // Not read directly — canvas can't react to CSS changes on its own, so
  // this exists purely to force a re-render (and thus a fresh cssVar()
  // resolution + repaint) when the theme toggles. See useTheme.ts.
  theme: Theme;
}

const NODE_SIZE: Record<PrivilegeTier, number> = {
  standard: 3,
  elevated: 5,
  global_admin: 7,
};
// force-graph's default nodeRelSize: a node's radius is sqrt(nodeVal) * this.
const NODE_REL_SIZE = 4;

function nodeRadius(node: GraphNode): number {
  return Math.sqrt(NODE_SIZE[node.tier]) * NODE_REL_SIZE;
}

/** Flat-top hexagon path centered on (x, y). Service principals render as hexagons. */
function hexagonPath(ctx: CanvasRenderingContext2D, x: number, y: number, r: number): void {
  ctx.beginPath();
  for (let i = 0; i < 6; i++) {
    const angle = (Math.PI / 3) * i;
    const px = x + r * Math.cos(angle);
    const py = y + r * Math.sin(angle);
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
}

/**
 * Canvas 2D fillStyle/strokeStyle don't understand CSS `var(--x)` syntax —
 * that's a CSS-cascade feature the Canvas API never resolves. Colors used
 * inside ForceGraph2D's canvas rendering (node/link colors, pulse glow) must
 * be literal values, so we resolve theme.css's custom properties once here
 * rather than hardcoding colors that could drift from the theme.
 */
function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// Fit padding for whole-graph framing. Must clear the Legend overlay
// (~140x230px, top-left) or edge nodes render underneath it.
const FIT_PADDING_PX = 120;
const DIMMED_NODE_ALPHA = 0.15;
const DIMMED_LINK_ALPHA = 0.08;

/** "#rrggbb" -> "rgba(r, g, b, a)". Theme colors are hex; anything else passes through undimmed. */
function withAlpha(color: string, alpha: number): string {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color);
  if (!match) return color;
  const [r, g, b] = match.slice(1).map((h) => parseInt(h, 16));
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function isActiveHop(link: RenderLink, activeHop: EscalationHop | null): boolean {
  return (
    activeHop !== null &&
    link.sourceId === activeHop.source &&
    link.targetId === activeHop.target &&
    link.type === activeHop.type
  );
}

/**
 * Renders the identity/permission graph, distinguishing computed
 * EscalationEdge paths (amber, dashed, animated) from raw ingested edges
 * (solid gray), with a pulsing glow + size hierarchy on Global Admin-tier
 * nodes. Node names show on hover (nodeLabel) rather than always-on canvas
 * text — with several nodes close together, permanent labels overlapped
 * and read as clutter. When `activeHop` is set (click-to-trace),
 * the matching link is highlighted in sequence with NarrationPanel's hop
 * text.
 */
export function GraphView({
  graph,
  activeHop,
  highlight,
  onNodeClick,
  riskByNode,
  selectedNodeId,
  focusRequest,
  theme,
}: GraphViewProps) {
  // theme itself isn't read — its only job is to be a prop that changes,
  // forcing this component to re-render (and thus re-resolve cssVar()
  // below with the new palette) when the theme toggles.
  void theme;

  const tierColor: Record<PrivilegeTier, string> = {
    standard: cssVar("--tier-standard"),
    elevated: cssVar("--tier-elevated"),
    global_admin: cssVar("--tier-global-admin"),
  };
  // Transparent so App.tsx's subtle radial-gradient vignette on `main`
  // (behind this canvas) actually shows through — the canvas would
  // otherwise paint an opaque fill over the entire pane every frame.
  const backgroundColor = "rgba(0, 0, 0, 0)";
  // --acheron-border is a subtle UI-divider color, too low-contrast against
  // the canvas background to read as a graph edge; --acheron-text-dim (used
  // for secondary text elsewhere) has better contrast while staying muted
  // relative to the amber escalation edges.
  const rawEdgeColor = cssVar("--acheron-text-dim");
  const escalationEdgeColor = tierColor.elevated;
  const activeHopColor = cssVar("--acheron-text");
  const queryColor = cssVar("--query-highlight");
  const onAccentColor = cssVar("--on-accent");

  const isNodeDimmed = (id: string | number | undefined) =>
    highlight !== null && !highlight.nodeIds.has(String(id));
  const isLinkMatched = (link: RenderLink) =>
    highlight !== null && !link.isEscalation && highlight.linkKeys.has(linkKey(link.sourceId, link.targetId, link.type));

  const fgRef = useRef<ForceGraphMethods<RenderNode, RenderLink> | undefined>(undefined);
  const hasZoomedToFit = useRef(false);

  // react-force-graph-2d's own container auto-sizing only reliably fires
  // once at mount in nested flex layouts like this one (header + graph pane
  // + narration panel) — it doesn't robustly track later layout shifts,
  // e.g. when NarrationPanel's content changes width/height on click. That
  // leaves the canvas's internal drawing-buffer size out of sync with its
  // actual CSS box, which shows up as nodes/edges appearing clipped near
  // the pane edge. Measuring the wrapper explicitly and passing width/height
  // as props sidesteps the library's own (less reliable) detection entirely.
  const containerRef = useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = useState({ width: 0, height: 0 });

  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return;
      const { width, height } = entry.contentRect;
      setDimensions({ width, height });
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  // d3-force's default charge (repulsion) force has no falloff distance, so
  // even fully disconnected components keep weakly pushing each other apart
  // for as long as the simulation runs — visibly drifting/reframing for
  // several seconds after load. Capping the range fixes it; a short
  // cooldown makes it settle quickly instead of drifting for the default 15s.
  useEffect(() => {
    const chargeForce = fgRef.current?.d3Force("charge");
    chargeForce?.distanceMax?.(300);
  }, []);

  // Frame the query result when one arrives; reframe everything when it clears.
  useEffect(() => {
    if (!hasZoomedToFit.current) return; // the initial settle handles the first framing
    if (highlight === null) {
      fgRef.current?.zoomToFit(600, FIT_PADDING_PX);
    } else if (highlight.nodeIds.size > 0) {
      fgRef.current?.zoomToFit(600, 80, (node) => highlight.nodeIds.has(String(node.id)));
    }
  }, [highlight]);

  // Memoized so re-renders driven by the hop-stepping timer in App.tsx don't
  // hand force-graph a brand-new graphData object every ~1400ms, which
  // would make it treat the graph as new data and reset node positions.
  const nodes: RenderNode[] = useMemo(() => graph.nodes.map((n) => ({ ...n })), [graph.nodes]);
  const links: RenderLink[] = useMemo(
    () => [
      ...graph.edges.map((e) => ({
        source: e.source,
        target: e.target,
        sourceId: e.source,
        targetId: e.target,
        type: e.type,
        isEscalation: false,
        label: e.type,
      })),
      ...graph.escalation_edges.map((e) => ({
        source: e.source,
        target: e.target,
        sourceId: e.source,
        targetId: e.target,
        type: e.type,
        isEscalation: true,
        label: e.narration,
      })),
    ],
    [graph.edges, graph.escalation_edges],
  );
  // The wrapper object must be memoized too, not just its arrays. Any new
  // graphData identity makes force-graph's update() re-heat the simulation
  // (forceLayout.alpha(1)), so an inline {{ nodes, links }} re-ran the
  // physics on every App re-render: the hop timer, a query result, a theme
  // toggle. Styling props (colors, widths, particles) are triggerUpdate:false
  // in force-graph and can change freely without moving nodes.
  const graphData = useMemo(() => ({ nodes, links }), [nodes, links]);

  // Center on a node picked outside the canvas (the risk leaderboard).
  // force-graph writes x/y onto the node objects in `nodes`, so read them there.
  useEffect(() => {
    if (focusRequest === null) return;
    const node = nodes.find((n) => n.id === focusRequest.nodeId);
    if (node?.x === undefined || node.y === undefined) return;
    fgRef.current?.centerAt(node.x, node.y, 600);
    fgRef.current?.zoom(2.5, 600);
    // Deliberately keyed on the request alone: only a new request moves the camera.
  }, [focusRequest]);

  return (
    <div ref={containerRef} style={{ width: "100%", height: "100%" }}>
      <ForceGraph2D<RenderNode, RenderLink>
        ref={fgRef}
        width={dimensions.width}
        height={dimensions.height}
        graphData={graphData}
        // Caps zoomToFit too: a short query result shouldn't fill the pane at 5x.
        maxZoom={3}
        backgroundColor={backgroundColor}
        autoPauseRedraw={false}
        cooldownTime={4000}
        onEngineStop={() => {
          if (hasZoomedToFit.current) return;
          hasZoomedToFit.current = true;
          fgRef.current?.zoomToFit(600, FIT_PADDING_PX);
        }}
        // Tooltips are set via innerHTML (see escapeHtml) — tenant text must be escaped.
        nodeLabel={(node) => escapeHtml(node.display_name)}
        nodeColor={(node) =>
          isNodeDimmed(node.id) ? withAlpha(tierColor[node.tier], DIMMED_NODE_ALPHA) : tierColor[node.tier]
        }
        nodeVal={(node) => NODE_SIZE[node.tier]}
        // Passing a plain string here would be misread by the underlying
        // accessor-fn helper as "look up this field name on each node" (the
        // standard d3-accessor convention), not "use this literal constant" —
        // it'd silently evaluate to undefined for every node and this mode
        // check would never match. Wrapping in a function forces the literal.
        // Service principals replace the default circle with a hexagon (plus
        // risk ring / AI badge); every other node keeps the library's circle
        // and only gets extras drawn underneath it.
        nodeCanvasObjectMode={(node) => (node.type === "service_principal" ? "replace" : "before")}
        nodeCanvasObject={(node, ctx, globalScale) => {
          if (node.x === undefined || node.y === undefined) return;
          const { x, y } = node;
          const r = nodeRadius(node);
          const dimmed = isNodeDimmed(node.id);
          const isSp = node.type === "service_principal";

          if (highlight !== null && highlight.nodeIds.has(String(node.id))) {
            // Halo behind query-matched nodes.
            ctx.save();
            ctx.globalAlpha = 0.35;
            ctx.fillStyle = queryColor;
            ctx.beginPath();
            ctx.arc(x, y, r + 5, 0, 2 * Math.PI);
            ctx.fill();
            ctx.restore();
          }

          if (node.id === selectedNodeId) {
            ctx.save();
            ctx.strokeStyle = activeHopColor;
            ctx.lineWidth = 2 / globalScale; // constant 2px on screen at any zoom
            ctx.beginPath();
            ctx.arc(x, y, r + (isSp ? 6 : 3.5), 0, 2 * Math.PI);
            ctx.stroke();
            ctx.restore();
          }

          if (isSp) {
            const fill = dimmed ? withAlpha(tierColor[node.tier], DIMMED_NODE_ALPHA) : tierColor[node.tier];
            hexagonPath(ctx, x, y, r * 1.1);
            ctx.fillStyle = fill;
            ctx.fill();

            const risk = riskByNode.get(String(node.id));
            if (risk !== undefined) {
              const ringColor = cssVar(RISK_BAND_VAR[risk.band]);
              hexagonPath(ctx, x, y, r * 1.1 + 2.5);
              ctx.strokeStyle = dimmed ? withAlpha(ringColor, DIMMED_NODE_ALPHA) : ringColor;
              ctx.lineWidth = 1.6;
              ctx.stroke();

              if (risk.is_agent) {
                const bx = x + r * 0.95;
                const by = y - r * 0.95;
                ctx.save();
                if (dimmed) ctx.globalAlpha = DIMMED_NODE_ALPHA;
                ctx.fillStyle = queryColor;
                ctx.beginPath();
                ctx.arc(bx, by, 3.4, 0, 2 * Math.PI);
                ctx.fill();
                ctx.fillStyle = onAccentColor;
                ctx.font = "bold 3.2px sans-serif";
                ctx.textAlign = "center";
                ctx.textBaseline = "middle";
                ctx.fillText("AI", bx, by + 0.2);
                ctx.restore();
              }
            }
            return;
          }

          if (node.tier !== "global_admin" || dimmed) {
            return;
          }
          const pulse = (Math.sin(Date.now() / 300) + 1) / 2; // oscillates 0..1
          const radius = 6 + pulse * 6;
          ctx.save();
          ctx.globalAlpha = 0.4 * (1 - pulse) + 0.1;
          ctx.fillStyle = tierColor.global_admin;
          ctx.beginPath();
          ctx.arc(x, y, radius, 0, 2 * Math.PI);
          ctx.fill();
          ctx.restore();
        }}
        linkLabel={(link) => escapeHtml(link.label)}
        linkColor={(link) => {
          if (isActiveHop(link, activeHop)) return activeHopColor;
          if (isLinkMatched(link)) return queryColor;
          const base = link.isEscalation ? escalationEdgeColor : rawEdgeColor;
          return highlight !== null ? withAlpha(base, DIMMED_LINK_ALPHA) : base;
        }}
        linkWidth={(link) =>
          isActiveHop(link, activeHop) ? 4 : isLinkMatched(link) ? 3 : link.isEscalation ? 2 : 1
        }
        linkLineDash={(link) => (link.isEscalation ? [4, 2] : null)}
        linkDirectionalParticles={(link) =>
          isLinkMatched(link) ? 3 : link.isEscalation && highlight === null ? 2 : 0
        }
        linkDirectionalParticleColor={(link) => (isLinkMatched(link) ? queryColor : escalationEdgeColor)}
        linkDirectionalParticleWidth={(link) => (isLinkMatched(link) ? 3 : 2)}
        onNodeClick={(node) => onNodeClick(node.id as string)}
      />
    </div>
  );
}
