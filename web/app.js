"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = text; }
  if (!res.ok) throw new Error((data && data.detail) || `${res.status} ${res.statusText}`);
  return data;
}

/* ---------- tabs and health ---------- */

const loaded = {};
document.querySelectorAll(".tab").forEach((btn) => btn.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b === btn));
  document.querySelectorAll(".panel").forEach((p) => p.classList.add("hidden"));
  $(`#tab-${btn.dataset.tab}`).classList.remove("hidden");
  if (btn.dataset.tab === "amend" && !loaded.amend) { loaded.amend = true; loadTrials(); }
  if (btn.dataset.tab === "bench" && !loaded.bench) { loaded.bench = true; loadBench(); }
}));

async function loadHealth() {
  const el = $("#health");
  try {
    const h = await api("/health");
    el.className = `health ${h.hydradb ? "ok" : "bad"}`;
    el.textContent = h.hydradb ? `HydraDB · ${h.namespace}` : "HydraDB unreachable";
  } catch (err) {
    el.className = "health bad";
    el.textContent = `API error: ${err.message}`;
  }
}

/* ---------- citations drawer ---------- */

function openDrawer(title, html) {
  $("#drawer-title").textContent = title;
  $("#drawer-body").innerHTML = html;
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
}
function closeDrawer() {
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
}
$("#drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

/* ---------- query ---------- */

let lastCitations = [];

function formatAnswer(text, known) {
  return esc(text).replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/\[(\d+)\]/g, (m, n) =>
    known.has(Number(n)) ? `<button class="cite" data-n="${n}">[${n}]</button>` : m);
}

// Say so when /query supplied the benchmark's closed answer vocabulary, as make eval does.
function optionsNote(r, max = 6) {
  if (r.options_status === "loading") {
    return `<div class="options-note muted small">Benchmark answer options were still loading; answered without them.</div>`;
  }
  if (r.options_source !== "benchmark:tier_a" || !r.options || !r.options.length) return "";
  const shown = r.options.slice(0, max).join(", ");
  const more = r.options.length > max ? `, … (${r.options.length} options)` : "";
  return `<div class="options-note muted small">Answer options supplied from the benchmark (tier_a): ${esc(shown + more)}</div>`;
}

function renderAnswer(r) {
  const el = $("#answer");
  el.classList.remove("muted");
  el.classList.toggle("abstain", r.abstained);
  if (r.abstained) {
    el.innerHTML = `<b>Abstained.</b> ${esc(r.abstain_reason || "No grounded path in the graph.")}`;
  } else {
    const known = new Set(r.citations.map((c) => c.n));
    if (r.final_answer) {
      el.innerHTML = `<div class="final"><div class="final-label">Final answer</div>
        <div class="final-text">${formatAnswer(r.final_answer, known)}</div></div>` +
        optionsNote(r) +
        (r.reasoning ? `<details class="reasoning"><summary>Show reasoning</summary>
          <div class="reasoning-text">${formatAnswer(r.reasoning, known)}</div></details>` : "");
    } else {
      el.innerHTML = `<div class="reasoning-text">${formatAnswer(r.answer, known)}</div>`;
    }
  }
  lastCitations = r.citations;
  const m = $("#metrics");
  m.innerHTML = [
    ["Latency", `${r.latency_ms.toFixed(0)} ms`],
    ["Retrieved tokens", r.retrieved_tokens],
    ["Cost", `$${r.cost_usd.toFixed(4)}`],
    ["Citations", r.citations.length],
  ].map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  m.classList.remove("hidden");
}

$("#answer").addEventListener("click", (e) => {
  const btn = e.target.closest(".cite");
  if (!btn) return;
  const c = lastCitations.find((x) => x.n === Number(btn.dataset.n));
  if (!c) return;
  openDrawer(`Citation [${c.n}]`, `
    <div class="kv"><b>${esc(c.nct_id)}</b> · section: ${esc(c.section)}</div>
    <blockquote class="clause">${esc(c.text)}</blockquote>
    <div class="kv">Verbatim text of the ClinicalTrials.gov record as ingested.
      <a href="https://clinicaltrials.gov/study/${encodeURIComponent(c.nct_id)}" target="_blank" rel="noopener">Open on ClinicalTrials.gov</a></div>`);
});

async function runQuery(question) {
  $("#question").value = question;
  $("#answer").className = "answer muted";
  $("#answer").textContent = "Reading the graph…";
  $("#path").innerHTML = "";
  $("#metrics").classList.add("hidden");
  try {
    const asOf = $("#query-asof").value || null;
    const r = await api("/query", { method: "POST", body: { question, as_of: asOf } });
    renderAnswer(r);
    renderPath($("#path"), r.path, r.path_meta);
  } catch (err) {
    $("#answer").textContent = `Error: ${err.message}`;
  }
}

$("#query-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (q) runQuery(q);
});
document.querySelectorAll(".preset").forEach((b) => b.addEventListener("click", () => runQuery(b.dataset.q)));

/* ---------- path viewer + certify ---------- */

const certified = new Map(); // edge key -> {certified_by, certified_at}
const edgeKey = (e) => e.relation_id || `${e.src_id}|${e.rel_type}|${e.dst_id}`;

function badgeHtml(c) {
  return `<span class="badge" title="${esc(c.certified_by)} · ${esc(c.certified_at)}">[certified]</span>`;
}

async function loadCertified(el, edges) {
  const keys = edges.map((e) => `${e.src_id}|${e.rel_type}|${e.dst_id}`);
  try {
    const r = await api(`/certifications?edges=${encodeURIComponent(keys.join(","))}`);
    edges.forEach((e, i) => {
      const c = r.certified[keys[i]];
      if (!c) return;
      certified.set(edgeKey(e), c);
      const sign = el.querySelector(`.edge[data-i="${i}"] .sign`);
      if (sign) sign.innerHTML = badgeHtml(c);
    });
  } catch { /* status is best effort; Certify still works */ }
}

function edgeRow(e, i) {
  const c = certified.get(edgeKey(e));
  return `<div class="edge" data-i="${i}">
      <span class="node"><span class="type">${esc(e.src_type)}</span><span class="label" title="${esc(e.src_label)}">${esc(e.src_label)}</span></span>
      <span class="rel">${esc(e.rel_type)}</span>
      <span class="node"><span class="type">${esc(e.dst_type)}</span><span class="label" title="${esc(e.dst_label)}">${esc(e.dst_label)}</span></span>
      <span class="sign">${c ? badgeHtml(c) : `<button class="certify">Certify</button>`}</span>
    </div>`;
}

// Edges behind cited [n] items, grouped by trial; "Show all" adds the uncited ones.
function renderPath(el, edges, meta, showAll = false) {
  if (!edges || !edges.length) {
    el.className = "path muted";
    el.textContent = "No traversal path for this answer.";
    return;
  }
  meta = meta && meta.length === edges.length ? meta
    : edges.map((e) => ({ trial: e.src_type === "Trial" ? e.src_label : "", cited_by: [0] }));
  const citedCount = meta.filter((m) => m.cited_by.length).length;
  const all = showAll || citedCount === 0;
  const groups = new Map();
  edges.forEach((e, i) => {
    if (!all && !meta[i].cited_by.length) return;
    const key = meta[i].trial || "Other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(i);
  });
  const shown = [...groups.values()].reduce((n, g) => n + g.length, 0);
  const open = groups.size <= 3;
  const summary = (idx) => {
    const counts = {};
    idx.forEach((i) => { counts[edges[i].rel_type] = (counts[edges[i].rel_type] || 0) + 1; });
    return Object.entries(counts).map(([t, n]) => `${t} ×${n}`).join(", ");
  };
  const cites = (idx) => [...new Set(idx.flatMap((i) => meta[i].cited_by))].sort((a, b) => a - b)
    .filter((n) => n > 0).map((n) => `[${n}]`).join(" ");
  el.className = "path";
  el.innerHTML = `<div class="path-tools"><span class="muted small">${
    all ? `All ${edges.length} edges` : `${shown} of ${edges.length} edges, behind cited items`}, ${groups.size} trial${groups.size === 1 ? "" : "s"}</span>${
    citedCount && citedCount < edges.length ? `<button class="toggle-all">${
      all ? "Show cited edges only" : `Show all ${edges.length} edges`}</button>` : ""}</div>` +
    [...groups.entries()].map(([trial, idx]) => `<details class="trial-group"${open ? " open" : ""}>
      <summary><b>${esc(trial)}</b> · ${idx.length} edge${idx.length === 1 ? "" : "s"}
        <span class="muted small">${esc(summary(idx))} ${esc(cites(idx))}</span></summary>
      ${idx.map((i) => edgeRow(edges[i], i)).join("")}</details>`).join("");
  const toggle = el.querySelector(".toggle-all");
  if (toggle) toggle.addEventListener("click", () => renderPath(el, edges, meta, !all));
  loadCertified(el, edges);
  el.querySelectorAll(".certify").forEach((btn) => btn.addEventListener("click", async () => {
    const e = edges[Number(btn.closest(".edge").dataset.i)];
    btn.disabled = true;
    btn.textContent = "Signing…";
    try {
      const body = e.relation_id ? { relation_id: e.relation_id }
        : { src_id: e.src_id, rel_type: e.rel_type, dst_id: e.dst_id };
      const r = await api("/certify", { method: "POST", body });
      certified.set(edgeKey(e), r);
      certified.set(r.relation_id, r);
      btn.parentElement.innerHTML = badgeHtml(r);
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "Certify";
      btn.title = err.message;
      alert(`Certify failed: ${err.message}`);
    }
  }));
}

/* ---------- amendments ---------- */

let trials = [];

async function loadTrials() {
  trials = await api("/trials");
  const sel = $("#trial-select");
  const ordered = [...trials.filter((t) => t.has_history), ...trials.filter((t) => !t.has_history)];
  sel.innerHTML = ordered.map((t) => `<option value="${esc(t.nct_id)}">${esc(t.nct_id)} · ${
    t.has_history ? `${t.versions} versions` : "current record only"} · ${esc(t.title.slice(0, 60))}</option>`).join("");
  sel.addEventListener("change", selectTrial);
  selectTrial();
}

function selectTrial() {
  const t = trials.find((x) => x.nct_id === $("#trial-select").value);
  const dates = t.version_dates;
  const today = new Date().toISOString().slice(0, 10);
  $("#since").value = dates.length ? dates[0] : today;
  $("#asof").value = dates.length ? dates[dates.length - 1] : today;
  $("#versions").innerHTML = dates.length
    ? `<span class="muted small">Amendment dates:</span>` + dates.map((d) =>
      `<button class="version" data-d="${d}">${d}</button>`).join("")
    : `<span class="muted small">No version history ingested for this trial; only the current record.</span>`;
  $("#versions").querySelectorAll(".version").forEach((b) => b.addEventListener("click", () => {
    $("#asof").value = b.dataset.d;
    markVersions();
    runDiff();
  }));
  markVersions();
  runDiff();
}

function markVersions() {
  document.querySelectorAll(".version").forEach((b) =>
    b.classList.toggle("on", b.dataset.d === $("#asof").value || b.dataset.d === $("#since").value));
}

function wordDiff(a, b) {
  const x = a.split(/(\s+)/), y = b.split(/(\s+)/);
  const dp = Array.from({ length: x.length + 1 }, () => new Array(y.length + 1).fill(0));
  for (let i = x.length - 1; i >= 0; i--)
    for (let j = y.length - 1; j >= 0; j--)
      dp[i][j] = x[i] === y[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  let i = 0, j = 0, out = "";
  while (i < x.length && j < y.length) {
    if (x[i] === y[j]) { out += esc(x[i]); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { out += `<del>${esc(x[i])}</del>`; i++; }
    else { out += `<ins>${esc(y[j])}</ins>`; j++; }
  }
  while (i < x.length) out += `<del>${esc(x[i++])}</del>`;
  while (j < y.length) out += `<ins>${esc(y[j++])}</ins>`;
  return out;
}

async function runDiff() {
  const nct = $("#trial-select").value;
  if (!nct) return; // trial list not loaded yet
  const since = $("#since").value, until = $("#asof").value;
  const rl = $("#redline"), snap = $("#snapshot");
  rl.classList.remove("hidden");
  snap.classList.remove("hidden");
  markVersions();
  const snapP = api(`/trials/${encodeURIComponent(nct)}/snapshot?as_of=${until}`);
  if (since >= until) {
    rl.innerHTML = `<h2>Redline</h2><p class="muted">Pick a comparison date earlier than the as-of date.</p>`;
  } else {
    rl.innerHTML = `<h2>Redline</h2><p class="muted">Reading…</p>`;
    try {
      const d = await api(`/diff?nct_id=${encodeURIComponent(nct)}&since=${since}&until=${until}`);
      const tagOf = (verb, r) => `${verb} ${r.rel_type}${r.kind ? ` (${r.kind})` : ""}`;
      const row = (cls, tag, inner) =>
        `<div class="rl-row ${cls}"><span class="tag">${esc(tag)}</span><span class="text">${inner}</span></div>`;
      const total = d.added.length + d.revised.length + d.retired.length;
      rl.innerHTML = `<h2>Redline ${esc(nct)}: ${esc(since)} → ${esc(until)}</h2>
        <p class="small muted">${d.counts.before} relations on ${esc(since)}, ${d.counts.after} on ${esc(until)}.
          ${d.added.length} added, ${d.revised.length} revised, ${d.retired.length} retired.</p>
        ${total ? "" : `<p class="muted">No clause changed between these dates.</p>`}
        ${d.revised.map((r) => row("rl-rev", tagOf("revised", r.after), wordDiff(r.before.text, r.after.text))).join("")}
        ${d.added.map((r) => row("rl-add", tagOf("added", r), esc(r.text))).join("")}
        ${d.retired.map((r) => row("rl-del", tagOf("retired", r), esc(r.text))).join("")}`;
    } catch (err) {
      rl.innerHTML = `<h2>Redline</h2><p>Error: ${esc(err.message)}</p>`;
    }
  }
  try {
    const s = await snapP;
    const bySection = {};
    s.relations.forEach((r) => (bySection[r.section || r.rel_type] ||= []).push(r));
    snap.innerHTML = `<h2>${esc(nct)} as of ${esc(until)} (${s.relations.length} relations)</h2>` +
      Object.entries(bySection).map(([sec, rows]) => `<h3>${esc(sec)}</h3>` + rows.map((r) =>
        `<div class="rl-row"><span class="tag">${esc(r.rel_type)}${r.kind ? ` (${esc(r.kind)})` : ""}</span><span class="text">${esc(r.text)}</span></div>`).join("")).join("");
  } catch (err) {
    snap.innerHTML = `<h2>Snapshot</h2><p>Error: ${esc(err.message)}</p>`;
  }
}

$("#run-diff").addEventListener("click", runDiff);

/* ---------- benchmark ---------- */

function renderMarkdown(md) {
  const lines = md.split("\n");
  let html = "", i = 0;
  const inline = (s) => esc(s)
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (m, alt, src) =>
      `<img alt="${alt}" src="/reports/charts/${src.split("/").pop()}">`)
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2">$1</a>')
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  while (i < lines.length) {
    const l = lines[i];
    if (/^#{1,6}\s/.test(l)) {
      const n = l.match(/^#+/)[0].length;
      html += `<h${Math.min(n + 1, 4)}>${inline(l.replace(/^#+\s/, ""))}</h${Math.min(n + 1, 4)}>`;
      i++;
    } else if (l.trim().startsWith("|") && (lines[i + 1] || "").match(/^\s*\|?\s*:?-{3,}/)) {
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      html += "<table><thead><tr>" + cells(l).map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>";
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        html += "<tr>" + cells(lines[i]).map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>";
        i++;
      }
      html += "</tbody></table>";
    } else if (/^\s*[-*]\s/.test(l)) {
      html += "<ul>";
      while (i < lines.length && /^\s*[-*]\s/.test(lines[i])) html += `<li>${inline(lines[i++].replace(/^\s*[-*]\s/, ""))}</li>`;
      html += "</ul>";
    } else if (l.trim()) {
      html += `<p>${inline(l)}</p>`;
      i++;
    } else i++;
  }
  return html;
}

async function loadBench() {
  const el = $("#bench");
  try {
    const md = await api("/reports/eval_summary.md");
    const charts = await api("/reports/charts");
    const referenced = new Set([...md.matchAll(/\(([^)]+\.(?:png|svg))\)/g)].map((m) => m[1].split("/").pop()));
    const extra = charts.filter((c) => !referenced.has(c));
    el.innerHTML = renderMarkdown(md) + extra.map((c) =>
      `<img alt="${esc(c)}" src="/reports/charts/${encodeURIComponent(c)}">`).join("");
  } catch (err) {
    el.innerHTML = `<h2>Benchmark</h2><p class="muted">No benchmark report yet: ${esc(err.message)}.</p>`;
  }
}

loadHealth();
