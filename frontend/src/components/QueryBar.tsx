import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

import {
  MAX_QUESTION_LENGTH,
  QueryRejectedError,
  getQueryExamples,
  type LlmProvider,
  runQuery,
  type GraphNode,
  type GraphQuery,
  type NodeFilter,
  type QueryResponse,
} from "../api/client";

interface QueryBarProps {
  nodes: GraphNode[];
  response: QueryResponse | null;
  onResponse: (response: QueryResponse | null) => void;
}

const TIER_LABEL = { standard: "any", elevated: "privileged", global_admin: "Global Admin" } as const;
const TYPE_LABEL = {
  identity: "users",
  group: "groups",
  role: "roles",
  resource: "apps",
  service_principal: "service principals",
  permission: "permissions",
} as const;

function describeFilter(filter: NodeFilter, nameOf: (id: string) => string, fallback: string): string {
  if (filter.node_ref) return nameOf(filter.node_ref);
  const parts: string[] = [];
  if (filter.min_tier) parts.push(`${TIER_LABEL[filter.min_tier]}${filter.min_tier === "standard" ? "" : "+"}`);
  if (filter.type) parts.push(TYPE_LABEL[filter.type]);
  return parts.length > 0 ? parts.join(" ") : fallback;
}

function Chip({ label, value, tone = "default" }: { label: string; value: ReactNode; tone?: "default" | "accent" }) {
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        maxWidth: 220,
        fontSize: 11,
        padding: "2px 8px",
        borderRadius: 999,
        border: `1px solid ${tone === "accent" ? "var(--query-highlight)" : "var(--acheron-border)"}`,
        color: tone === "accent" ? "var(--query-highlight)" : "var(--acheron-text)",
        whiteSpace: "nowrap",
      }}
    >
      <span style={{ color: "var(--acheron-text-dim)" }}>{label}</span>
      <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{value}</span>
    </span>
  );
}

function QueryChips({ query, parser, nameOf }: { query: GraphQuery; parser: string; nameOf: (id: string) => string }) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
      <Chip label="from" value={describeFilter(query.start, nameOf, "anything")} />
      <Chip label="to" value={describeFilter(query.target, nameOf, "anything")} />
      <Chip label="≤" value={`${query.max_hops} ${query.max_hops === 1 ? "hop" : "hops"}`} />
      {query.shortest_only && <Chip label="" value="shortest only" />}
      <Chip label="parser" value={parser} tone="accent" />
    </div>
  );
}

const dropdownStyle: CSSProperties = {
  position: "absolute",
  top: "calc(100% + 6px)",
  left: 0,
  right: 0,
  background: "var(--acheron-panel-bg)",
  border: "1px solid var(--acheron-border)",
  borderRadius: 6,
  padding: 10,
  boxShadow: "0 8px 24px rgba(0, 0, 0, 0.35)",
  display: "flex",
  flexDirection: "column",
  gap: 8,
};

/**
 * Natural-language question box. Sends the question to GET /query, which
 * parses it into a validated GraphQuery and runs it server-side; this
 * component only displays what came back. The parsed query is always shown
 * as chips so the user can see exactly what ran — never a black box,
 * whichever parser (rules, or the LLM fallback for questions the rules
 * can't parse) produced it.
 */
const PARSING_MODE_LABEL: Record<LlmProvider, string> = {
  none: "AI parsing off: built-in question patterns only",
  anthropic: "AI parsing: Claude (names are pseudonymized before sending)",
  ollama: "AI parsing: local Ollama model (nothing leaves this machine)",
};

export function QueryBar({ nodes, response, onResponse }: QueryBarProps) {
  const [question, setQuestion] = useState("");
  const [examples, setExamples] = useState<string[]>([]);
  const [llmProvider, setLlmProvider] = useState<LlmProvider | null>(null);
  const [error, setError] = useState<{ message: string; examples: string[] } | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isFocused, setIsFocused] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    getQueryExamples()
      .then((body) => {
        setExamples(body.examples);
        setLlmProvider(body.llmProvider);
      })
      .catch(() => setExamples([])); // chips are a convenience; the box works without them
  }, []);

  const clear = () => {
    inFlight.current?.abort();
    setQuestion("");
    setError(null);
    setIsLoading(false);
    onResponse(null);
  };

  // Esc clears from anywhere, not just while the input has focus.
  useEffect(() => {
    if (response === null && error === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") clear();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // clear only closes over state setters and the stable onResponse prop.
  }, [response, error]);

  const ask = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    // Abort any earlier request so a slow stale answer can't overwrite a newer one.
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;

    setQuestion(trimmed);
    setIsLoading(true);
    setError(null);
    try {
      onResponse(await runQuery(trimmed, controller.signal));
    } catch (err) {
      if (controller.signal.aborted) return;
      onResponse(null);
      if (err instanceof QueryRejectedError) {
        setError({ message: err.message, examples: err.examples });
      } else {
        setError({ message: "Couldn't reach the backend.", examples: [] });
      }
    } finally {
      if (inFlight.current === controller) {
        inFlight.current = null;
        setIsLoading(false);
      }
    }
  };

  const nameOf = (id: string) => nodes.find((n) => n.id === id)?.display_name ?? id;
  const showExamples = isFocused && response === null && error === null && question === "" && examples.length > 0;
  const result = response?.result;
  const sourceCount = result?.matched_sources.length ?? 0;

  return (
    <div style={{ position: "relative", flex: 1, maxWidth: 560, margin: "0 24px" }}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void ask(question);
        }}
        style={{ display: "flex", gap: 6 }}
      >
        <input
          ref={inputRef}
          value={question}
          maxLength={MAX_QUESTION_LENGTH}
          onChange={(e) => setQuestion(e.target.value)}
          onFocus={() => setIsFocused(true)}
          // Delay so a click on an example chip lands before the list unmounts.
          onBlur={() => setTimeout(() => setIsFocused(false), 150)}
          placeholder="Ask: who can become Global Admin in 3 hops?"
          aria-label="Ask a question about attack paths"
          style={{
            flex: 1,
            minWidth: 0,
            fontSize: 13,
            padding: "6px 10px",
            borderRadius: 6,
            border: `1px solid ${response ? "var(--query-highlight)" : "var(--acheron-border)"}`,
            background: "var(--acheron-bg)",
            color: "var(--acheron-text)",
            outline: "none",
          }}
        />
        {(response || error || question) && (
          <button type="button" onClick={clear} title="Clear (Esc)" style={buttonStyle}>
            ✕
          </button>
        )}
        <button type="submit" disabled={isLoading || question.trim() === ""} style={buttonStyle}>
          {isLoading ? "…" : "Ask"}
        </button>
      </form>

      {showExamples && (
        <div style={dropdownStyle}>
          <span style={{ fontSize: 11, color: "var(--acheron-text-dim)" }}>
            Try one of these{llmProvider ? ` · ${PARSING_MODE_LABEL[llmProvider]}` : ""}
          </span>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {examples.map((example) => (
              <button
                key={example}
                type="button"
                onMouseDown={(e) => e.preventDefault()} // keep focus in the input
                onClick={() => void ask(example)}
                style={{ ...buttonStyle, fontSize: 12, padding: "3px 10px", borderRadius: 999 }}
              >
                {example}
              </button>
            ))}
          </div>
        </div>
      )}

      {response && result && (
        <div style={dropdownStyle} role="status">
          <QueryChips query={response.query} parser={response.parser} nameOf={nameOf} />
          <span style={{ fontSize: 12 }}>
            {result.paths.length === 0 ? (
              "No paths found. Try more hops or a broader target."
            ) : (
              <>
                <strong>{sourceCount}</strong> {sourceCount === 1 ? "starting point" : "starting points"} ·{" "}
                <strong>{result.paths.length}</strong> {result.paths.length === 1 ? "path" : "paths"} · shortest{" "}
                {Math.min(...result.paths.map((p) => p.hops))} hops
                {result.truncated && (
                  <span style={{ color: "var(--tier-elevated)" }}> · more exist, showing first {result.paths.length}</span>
                )}
              </>
            )}
            <span style={{ color: "var(--acheron-text-dim)" }}> · Esc to clear</span>
          </span>
        </div>
      )}

      {error && (
        <div style={dropdownStyle} role="alert">
          <span style={{ fontSize: 12, color: "var(--tier-global-admin)" }}>{error.message}</span>
          {error.examples.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {error.examples.map((example) => (
                <button
                  key={example}
                  type="button"
                  onClick={() => void ask(example)}
                  style={{ ...buttonStyle, fontSize: 12, padding: "3px 10px", borderRadius: 999 }}
                >
                  {example}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

const buttonStyle: CSSProperties = {
  fontSize: 13,
  padding: "6px 12px",
  borderRadius: 6,
  border: "1px solid var(--acheron-border)",
  background: "var(--acheron-panel-bg)",
  color: "var(--acheron-text)",
  cursor: "pointer",
};
