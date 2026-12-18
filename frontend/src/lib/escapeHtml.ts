const HTML_ESCAPES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

/**
 * Escape text for contexts that assign innerHTML.
 *
 * react-force-graph's nodeLabel/linkLabel tooltips are rendered by
 * float-tooltip via d3's `.html()`, i.e. innerHTML — not React, so React's
 * normal escaping doesn't apply. Display names (and narration built from
 * them) are tenant data and can be attacker-chosen (e.g. a malicious
 * multi-tenant app's name), so anything passed to those props must go
 * through this first.
 */
export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}
