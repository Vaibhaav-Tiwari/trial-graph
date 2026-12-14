"use strict";
/* Threshold-strip helpers for the Protocol check, kept pure so tests can run them in Node.

   mergeByValue groups distribution rows that share a threshold value onto one point of the strip.
   The merge is display-only: each operator keeps its own row, count and members (a ">= 25" and a "> 25"
   inclusion are different thresholds, and the API's stricter/looser already tells them apart). */
const Strip = (() => {
  function parseKey(key) {
    const p = String(key).split("|");
    return { variable: p[0], kind: p[1], op: p[2], value: parseFloat(p[3]), unit: p[4] || "" };
  }

  function mergeByValue(distribution) {
    const byValue = new Map();
    distribution.forEach((row) => {
      const t = parseKey(row.key);
      if (!byValue.has(t.value)) byValue.set(t.value, { value: t.value, unit: t.unit, parts: [] });
      byValue.get(t.value).parts.push({ op: t.op, unit: t.unit, n: Number(row.value), row });
    });
    return [...byValue.values()].sort((a, b) => a.value - b.value).map((pt) => ({
      ...pt,
      n: pt.parts.reduce((s, x) => s + x.n, 0),
    }));
  }

  /* "≥ 25 mL/min/1.73m2: 40 trials; > 25 mL/min/1.73m2: 12 trials" */
  const OP_SIGN = { ">=": "≥", "<=": "≤", ">": ">", "<": "<", "==": "=", "!=": "≠" };
  function partsLabel(pt) {
    return pt.parts.map((x) => `${OP_SIGN[x.op] || x.op} ${fmt(pt.value)}${x.unit ? ` ${x.unit}` : ""}: ${x.n} trial${x.n === 1 ? "" : "s"}`).join("; ");
  }
  function fmt(x) { return Number.isInteger(x) ? String(x) : String(+x.toFixed(2)); }

  /* Where a point's trial-count label goes: centred above the point. When the draft's red line passes through
     this point (the draft equals the threshold), the label rises above the line's top end instead, so the line
     does not cross it and it does not crowd the neighbouring labels. */
  function countLabel(cx, cy, r, onDraft, lineTop) {
    const above = cy - r - 4;
    return { x: cx, y: onDraft ? Math.min(above, lineTop - 3) : above, anchor: "middle" };
  }

  return { parseKey, mergeByValue, partsLabel, fmt, countLabel };
})();
if (typeof module !== "undefined") module.exports = Strip;
