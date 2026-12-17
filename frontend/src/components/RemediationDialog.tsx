import { useEffect, useState, type CSSProperties } from "react";

import { getExplanation, type ExplainTarget, type Explanation, type FixAction } from "../api/client";

interface RemediationDialogProps {
  target: ExplainTarget;
  onClose: () => void;
}

type Tab = "explanation" | "powershell" | "terraform";

const ACTION_LABEL: Record<FixAction, string> = {
  remove: "Remove",
  restrict: "Restrict",
  review: "Review",
};

const ACTION_COLOR: Record<FixAction, string> = {
  remove: "var(--risk-critical)",
  restrict: "var(--risk-high)",
  review: "var(--query-highlight)",
};

const dimText: CSSProperties = { color: "var(--acheron-text-dim)", fontSize: 12.5 };

/**
 * "Explain & fix" for one escalation path or service principal.
 *
 * Everything here is text for a human to read and copy: the PowerShell and
 * Terraform come from the backend's fixed templates (never an LLM), every
 * destructive cmdlet carries -WhatIf, and nothing in Acheron runs them.
 * Tenant text and any AI explanation render as React text nodes (escaped),
 * never as HTML or markdown.
 */
export function RemediationDialog({ target, onClose }: RemediationDialogProps) {
  const [tab, setTab] = useState<Tab>("explanation");
  const [useAi, setUseAi] = useState(false);
  const [data, setData] = useState<Explanation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [copied, setCopied] = useState<Tab | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    getExplanation(target, useAi, controller.signal)
      .then(setData)
      .catch((err: Error) => {
        if (err.name !== "AbortError") setError("Couldn't load the explanation. Is the backend running?");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [target, useAi]);

  // Capture phase + stopPropagation: Esc closes the dialog without also
  // reaching QueryBar's window listener (which would clear the query).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      onClose();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  const copy = async (which: Tab, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(which);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      setError("Copy failed: select the text and copy it manually.");
    }
  };

  const code = tab === "powershell" ? data?.powershell : tab === "terraform" ? data?.terraform : null;

  return (
    <div
      onClick={onClose}
      style={{ position: "fixed", inset: 0, background: "rgba(0, 0, 0, 0.55)", zIndex: 50, display: "flex", alignItems: "center", justifyContent: "center" }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Explain and fix"
        onClick={(e) => e.stopPropagation()}
        style={{
          width: "min(780px, calc(100vw - 48px))",
          maxHeight: "calc(100vh - 64px)",
          display: "flex",
          flexDirection: "column",
          background: "var(--acheron-panel-bg)",
          border: "1px solid var(--acheron-border)",
          borderRadius: 8,
          boxShadow: "0 16px 48px rgba(0, 0, 0, 0.5)",
          color: "var(--acheron-text)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "14px 18px 10px" }}>
          <div style={{ minWidth: 0, flex: 1 }}>
            <div style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: 1, color: "var(--acheron-text-dim)", fontWeight: 700 }}>
              Explain &amp; fix
            </div>
            <div
              title={data?.title}
              style={{ fontWeight: 600, marginTop: 2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
            >
              {data?.title ?? "Loading…"}
            </div>
          </div>
          <button
            onClick={onClose}
            aria-label="Close"
            style={{ background: "none", border: "none", color: "var(--acheron-text-dim)", fontSize: 20, cursor: "pointer", lineHeight: 1 }}
          >
            ×
          </button>
        </div>

        <div
          style={{
            margin: "0 18px",
            padding: "8px 12px",
            borderRadius: 4,
            border: "1px solid var(--tier-elevated)",
            color: "var(--tier-elevated)",
            fontSize: 12.5,
            fontWeight: 600,
          }}
        >
          Review only. Acheron never executes changes and has no write permissions.
          {data?.synthetic_ids && (
            <span style={{ fontWeight: 400, color: "var(--acheron-text-dim)" }}>
              {" "}Demo tenant: object IDs in the code come from the synthetic dataset, not a real tenant.
            </span>
          )}
        </div>

        <div role="tablist" style={{ display: "flex", gap: 4, padding: "12px 18px 0", borderBottom: "1px solid var(--acheron-border)" }}>
          {(["explanation", "powershell", "terraform"] as const).map((t) => {
            const disabled = t === "terraform" && data !== null && data.terraform === null;
            const active = tab === t;
            return (
              <button
                key={t}
                role="tab"
                aria-selected={active}
                disabled={disabled}
                onClick={() => setTab(t)}
                style={{
                  background: "none",
                  border: "none",
                  borderBottom: `2px solid ${active ? "var(--query-highlight)" : "transparent"}`,
                  padding: "6px 10px",
                  marginBottom: -1,
                  cursor: disabled ? "not-allowed" : "pointer",
                  color: disabled ? "var(--acheron-border)" : active ? "var(--acheron-text)" : "var(--acheron-text-dim)",
                  fontWeight: active ? 600 : 400,
                  fontSize: 13,
                }}
              >
                {t === "explanation" ? "Explanation" : t === "powershell" ? "PowerShell" : "Terraform"}
              </button>
            );
          })}
        </div>

        <div style={{ overflowY: "auto", padding: "14px 18px 18px" }}>
          {error && <p style={{ color: "var(--risk-critical)", fontSize: 13, marginTop: 0 }}>{error}</p>}
          {loading && <p style={dimText}>{useAi ? "Asking the AI model…" : "Loading…"}</p>}

          {!loading && data && tab === "explanation" && (
            <>
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
                <span
                  style={{
                    fontSize: 10,
                    fontWeight: 700,
                    padding: "2px 6px",
                    borderRadius: 3,
                    border: `1px solid ${data.source === "llm" ? "var(--query-highlight)" : "var(--acheron-border)"}`,
                    color: data.source === "llm" ? "var(--query-highlight)" : "var(--acheron-text-dim)",
                  }}
                >
                  {data.source === "llm" ? "AI explanation" : "Built-in explanation"}
                </span>
                {data.ai_available && data.source === "template" && !useAi && (
                  <button
                    onClick={() => setUseAi(true)}
                    style={{
                      background: "none",
                      border: "1px solid var(--query-highlight)",
                      borderRadius: 4,
                      color: "var(--query-highlight)",
                      fontSize: 12,
                      padding: "2px 8px",
                      cursor: "pointer",
                    }}
                  >
                    Explain with AI
                  </button>
                )}
              </div>
              {data.notice && <p style={{ ...dimText, fontStyle: "italic", marginTop: 0 }}>{data.notice}</p>}
              {data.explanation.split("\n\n").map((para, i) => (
                <p key={i} style={{ fontSize: 13.5, lineHeight: 1.5, margin: "0 0 10px" }}>
                  {para}
                </p>
              ))}

              <h3 style={{ fontSize: 12, textTransform: "uppercase", letterSpacing: 1, color: "var(--acheron-text-dim)", margin: "18px 0 8px" }}>
                Fixes{data.source === "llm" ? " (in the AI's suggested order)" : ""}
              </h3>
              <ol style={{ margin: 0, paddingLeft: 20 }}>
                {data.fixes.map((fix) => (
                  <li key={fix.id} style={{ marginBottom: 10, fontSize: 13 }}>
                    <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
                      <span
                        style={{
                          fontSize: 9.5,
                          fontWeight: 700,
                          textTransform: "uppercase",
                          letterSpacing: 0.5,
                          color: ACTION_COLOR[fix.action],
                          flexShrink: 0,
                        }}
                      >
                        {ACTION_LABEL[fix.action]}
                      </span>
                      <span style={{ fontWeight: 600 }}>{fix.title}</span>
                    </div>
                    <div style={{ ...dimText, lineHeight: 1.45, marginTop: 2 }}>{fix.rationale}</div>
                  </li>
                ))}
              </ol>
            </>
          )}

          {!loading && data && code && (
            <div style={{ position: "relative" }}>
              <button
                onClick={() => copy(tab, code)}
                style={{
                  position: "absolute",
                  top: 8,
                  right: 8,
                  background: "var(--acheron-panel-bg)",
                  border: "1px solid var(--acheron-border)",
                  borderRadius: 4,
                  color: "var(--acheron-text)",
                  fontSize: 12,
                  padding: "3px 10px",
                  cursor: "pointer",
                }}
              >
                {copied === tab ? "Copied" : "Copy"}
              </button>
              <pre
                style={{
                  margin: 0,
                  padding: "12px 14px",
                  background: "var(--acheron-bg)",
                  border: "1px solid var(--acheron-border)",
                  borderRadius: 6,
                  fontSize: 12,
                  lineHeight: 1.5,
                  overflowX: "auto",
                  whiteSpace: "pre",
                  fontFamily: "Consolas, 'Cascadia Mono', Menlo, monospace",
                }}
              >
                {code}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
