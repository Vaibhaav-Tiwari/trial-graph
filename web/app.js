"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const COLORS = { sql: "#2f6b4f", trialgraph: "#0b5cad", longctx: "#566272", lightrag: "#7a4f86", hybrid: "#8a6a1f", dense: "#9a7a2e" };
const TOTAL_TRIALS = 13;

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new Error("The TrialGraph server did not respond. Check that it is running, then try again.");
  }
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = text; }
  if (!res.ok) {
    const err = new Error((data && data.detail) || `The server returned ${res.status} ${res.statusText}.`);
    err.status = res.status;
    err.indexWarming = res.headers.get("X-Compare-Index") === "warming";
    err.busy = res.headers.get("X-Busy") === "1";
    err.recordedMiss = res.headers.get("X-Recorded-Miss") === "1";
    throw err;
  }
  return data;
}

const pct = (x) => `${(x * 100).toFixed(1)}%`;
const ms = (x) => (x >= 1000 ? `${(x / 1000).toFixed(1)} s` : `${Math.round(x)} ms`);
const usd = (x) => `$${Number(x || 0).toFixed(4)}`;
const readableDate = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" })}, ` +
    `${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" })} UTC`;
};
const REL_WORDS = {
  USES_INTERVENTION: "uses intervention", HAS_INTERVENTION_TYPE: "has type", HAS_OUTCOME: "has outcome",
  HAS_DESIGNATION: "designated", REQUIRES_CRITERION: "requires", HAS_MIN_AGE: "minimum age",
  HAS_MAX_AGE: "maximum age", TARGETS_CONDITION: "targets", HAS_PHASE: "phase", HAS_STUDY_DESIGN: "design",
  SPONSORED_BY: "sponsored by",
};
const relWords = (r) => REL_WORDS[r] || r.toLowerCase().replace(/_/g, " ");

/* ---------- loading state ---------- */

// Step text follows the order the answer pipeline runs in; the timer is wall time since the request started.
function startLoading(el, steps) {
  const t0 = performance.now();
  el.innerHTML = `<p class="loading" role="status"><span class="elapsed">0.0 s</span><span class="step">${esc(steps[0][1])}</span></p>`;
  const elapsed = el.querySelector(".elapsed"), step = el.querySelector(".step");
  const id = setInterval(() => {
    const s = (performance.now() - t0) / 1000;
    elapsed.textContent = `${s.toFixed(1)} s`;
    const current = [...steps].reverse().find(([at]) => s >= at);
    if (current && !step.dataset.fixed && step.textContent !== current[1]) step.textContent = current[1];
  }, 100);
  return () => clearInterval(id);
}
const ANSWER_STEPS = [
  [0, "Checking the graph for what the question needs"],
  [1.2, "Reading the asked-for facts from all 13 trials"],
  [3, "Asking the model to answer from those facts"],
];

function errorHtml(err, what) {
  if (err.recordedMiss) {  // hosted demo (web/recorded.js): this request was not recorded
    return `<div class="error recorded-miss" role="alert"><strong>Not in the recorded set.</strong>${esc(err.message)
      .replace(/https:\/\/github\.com\/[\w.-]+\/[\w.-]+/, (u) => `<a href="${u}" target="_blank" rel="noopener">${u}</a>`)}</div>`;
  }
  return `<div class="error" role="alert"><strong>${esc(what)}</strong>${esc(err.message)}</div>`;
}

/* Hosted demo only: responses served by web/recorded.js carry when and from which commit they were recorded. */
function recordedHtml(r) {
  const m = r && r.recorded;
  if (!m) return "";
  return `<p class="recorded-note small">Recorded from the live system on ${esc(readableDate(m.recorded_at))}, commit
    <code>${esc(String(m.commit).slice(0, 7))}</code>. Replayed here, not computed now.</p>`;
}

/* ---------- tooltips (Floating UI positions them) ---------- */

// Plain-English definitions for every non-obvious term or control. A "?" button opens one; hover, focus or tap.
const GLOSSARY = {
  hybrid: "Hybrid RAG finds protocol passages by keyword (BM25) and by embedding similarity, merges the two rankings, and gives the model as many tokens as TrialGraph reads. It is the strongest vector baseline in the benchmark.",
  as_of: "Answers from each protocol as it stood at the end of that day, using its amendment history. Leave it empty for the current record. A dated question is answered from retrieved, cited facts; the counting queries read current records only.",
  redline: "The differences between two versions of a protocol: clauses added, revised (similar text, shown word by word) and retired.",
  precedent: "The 876 chronic kidney disease trials on ClinicalTrials.gov that TrialGraph has read. Eligibility clauses with a clear variable, operator and value became typed thresholds, linked to the protocol line they came from; the rest are listed as not parsed, never guessed.",
  before: "Only trials first posted before this date count as precedents, so you see what a designer could have known then. Leave it empty to use all 876.",
  comparable: "A threshold on the same variable, in the same direction and unit as yours (for example another lower bound on eGFR in mL/min/1.73m2). Each trial counts once, at its tightest threshold.",
  egfr: "eGFR, the estimated glomerular filtration rate, is the standard measure of kidney function, in mL/min/1.73m2. Lower means worse function; CKD trials set lower and upper bounds on it.",
  uacr: "UACR, the urine albumin-to-creatinine ratio (mg/g), measures protein leaking into the urine, a marker of kidney damage.",
  computed: "A counted answer. The question asks how often something occurs, so TrialGraph runs a fixed graph query over every trial and shows the rows it counted; the model only phrases the result. These are counts, not protocol citations.",
  coverage: "One dot per benchmark trial. A filled dot is a trial whose facts were in the text the model read.",
  citation: "Each [1], [2] marks a claim backed by a protocol line. Click it to read the exact text.",
};
const tipButton = (key, label = "What does this mean?") =>
  `<button type="button" class="tip" data-tip="${key}" aria-label="${esc(label)}">?</button>`;

const tipEl = document.createElement("div");
tipEl.id = "tooltip";
tipEl.className = "tooltip";
tipEl.setAttribute("role", "tooltip");
tipEl.hidden = true;
document.body.appendChild(tipEl);
let tipFor = null, tipShownAt = 0;
function showTip(btn) {
  const text = GLOSSARY[btn.dataset.tip];
  if (!text) return;
  if (tipFor !== btn) tipShownAt = performance.now();
  tipFor = btn;
  tipEl.textContent = text;
  tipEl.hidden = false;
  btn.setAttribute("aria-describedby", "tooltip");
  btn.setAttribute("aria-expanded", "true");
  const F = window.FloatingUIDOM;
  if (!F) return;
  F.computePosition(btn, tipEl, { placement: "top", middleware: [F.offset(8), F.flip(), F.shift({ padding: 8 })] })
    .then(({ x, y }) => { Object.assign(tipEl.style, { left: `${x}px`, top: `${y}px` }); });
}
function hideTip() {
  if (!tipFor) return;
  tipFor.removeAttribute("aria-describedby");
  tipFor.setAttribute("aria-expanded", "false");
  tipFor = null;
  tipEl.hidden = true;
}
document.addEventListener("mouseover", (e) => { const b = e.target.closest(".tip"); if (b && b !== tipFor) showTip(b); });
document.addEventListener("mouseout", (e) => { const b = e.target.closest(".tip"); if (b && !b.contains(e.relatedTarget)) hideTip(); });
document.addEventListener("focusin", (e) => { const b = e.target.closest(".tip"); if (b) showTip(b); });
document.addEventListener("focusout", (e) => { if (e.target.closest(".tip")) hideTip(); });
document.addEventListener("click", (e) => {  // a tap on touch screens toggles it
  const b = e.target.closest(".tip");
  // A tap fires mouseover and focus before click, and those already opened it: keep it open on that same tap.
  if (b) {
    e.preventDefault();
    if (tipFor === b && performance.now() - tipShownAt > 400) hideTip(); else showTip(b);
  } else if (tipFor) hideTip();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });

/* ---------- header status ---------- */

// No model key on the server: questions cannot be answered, so the Ask and Compare buttons are off, with the reason.
let answersOff = false;
function setAnswersOff(off) {
  answersOff = off;
  document.querySelectorAll("#query-form button[type=submit], #compare-form button[type=submit]").forEach((b) => {
    if (off) b.disabled = true;
    else if (!b.dataset.running) b.disabled = false;
  });
  document.querySelectorAll(".key-note").forEach((n) => { n.hidden = !off; });
}
const NO_KEY_NOTE = "Answers are off: this server has no language model key configured.";

let READ_ONLY = false; // the public demo turns sign-off off (TRIALGRAPH_READ_ONLY)

async function loadHealth() {
  const el = $("#health");
  try {
    const h = await api("/health", { signal: AbortSignal.timeout(8000) });
    READ_ONLY = Boolean(h.read_only);
    $("#judges-mode").innerHTML = h.recorded
      ? `<strong>This is a hosted demo with recorded answers.</strong> Every answer was recorded from the live
        system and is replayed here; nothing is computed and nothing is stored. Only recorded questions answer: the
        examples on each page and the <em>Browse benchmark questions</em> lists are exactly those.`
      : `<strong>This is the live app.</strong> Answers are computed now from the graph and a language model
        (Protocol check needs no model). ${h.read_only ? "Sign-off is turned off on this deployment." : ""}`;
    if (READ_ONLY) {
      const note = $("#signoff-note");
      if (note) note.textContent = "Typed edges read from HydraDB. Sign-off (Certify) is turned off on this public demo.";
    }
    el.className = `health ${h.hydradb ? "ok" : "bad"}`;
    el.textContent = h.recorded ? "Recorded answers" : h.hydradb ? (h.llm_key_present ? "Graph online" : "Graph online, no model key")
      : "Graph not responding";
    setAnswersOff(!h.llm_key_present);
  } catch {
    el.className = "health bad";
    el.textContent = "Server not responding";
  }
}
setInterval(loadHealth, 20000);

/* ---------- citations drawer ---------- */

let lastFocus = null;
function openDrawer(title, html) {
  lastFocus = document.activeElement;
  $("#drawer-title").textContent = title;
  $("#drawer-body").innerHTML = html;
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $("#drawer-close").focus();
}
function closeDrawer() {
  if (!$("#drawer").classList.contains("open")) return;
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  if (lastFocus) lastFocus.focus();
}
$("#drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

function citationHtml(c) {
  return `<div class="kv"><b>${esc(c.nct_id)}</b>, section ${esc(c.section)}</div>
    <blockquote class="clause">${esc(c.text)}</blockquote>
    <div class="kv">Verbatim text of the ClinicalTrials.gov record as ingested.
      <a href="https://clinicaltrials.gov/study/${encodeURIComponent(c.nct_id)}" target="_blank" rel="noopener">Open ${esc(c.nct_id)} on ClinicalTrials.gov</a></div>`;
}
function openCitation(citations, n) {
  const c = citations.find((x) => x.n === Number(n));
  if (c) openDrawer(`Citation [${c.n}]`, citationHtml(c));
}
// A graph node opens the citations that quote it (same trial and section).
function openGraphNode(info, citations) {
  if (info.kind === "fact") {
    const cs = citations.filter((c) => info.cited.includes(c.n));
    openDrawer(info.node ? info.node.label : "Fact",
      `<div class="kv"><b>${esc(info.trial)}</b> ${esc(relWords(info.rel || ""))} ${esc(info.node ? info.node.type : "")}</div>` +
      (cs.length ? cs.map((c) => `<h3 class="small">[${c.n}]</h3>${citationHtml(c)}`).join("")
        : `<p class="muted">The answer does not cite this fact directly.</p>`));
  } else if (info.kind === "value") {
    openDrawer(info.node ? info.node.label : "Value",
      `<div class="kv">${esc(info.node ? info.node.type : "")} reached from ${info.trials.length} trial${info.trials.length === 1 ? "" : "s"}:</div>
       <ul>${info.trials.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
       <p class="muted small">Select a trial in the graph to see the facts and citations behind each link.</p>`);
  }
}

/* ---------- answer rendering (Ask and Compare) ---------- */

function formatAnswer(text, known) {
  return esc(text).replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/\[(\d+)\]/g, (m, n) =>
    known.has(Number(n)) ? `<button type="button" class="cite" data-n="${n}" aria-label="Citation ${n}">[${n}]</button>` : m);
}

// Say so when the server supplied the benchmark's closed answer vocabulary, as make eval does.
function optionsNote(r, max = 6) {
  if (r.options_status === "loading") {
    return `<p class="options-note muted small">Answer options for benchmark questions were still loading; this one was answered without them.</p>`;
  }
  if (r.options_source !== "benchmark:tier_a" || !r.options || !r.options.length) return "";
  const shown = (isTF(r.options) ? r.options.map((o) => tfWords(o, r.options)) : r.options).slice(0, max).join(", ");
  const more = r.options.length > max ? `, and ${r.options.length - max} more` : "";
  return `<p class="options-note muted small">Answer options supplied from the 13-trial benchmark set: ${esc(shown + more)}.</p>`;
}

// Benchmark yes/no questions use the codes t and f; show words, keeping the code visible.
function isTF(options) {
  return Array.isArray(options) && options.length > 0 && options.every((o) => /^[tf]$/i.test(String(o).trim()));
}
function tfWords(text, options) {
  if (!isTF(options)) return text;
  return text.replace(/\b([tf])\b/gi, (m) => (m.toLowerCase() === "t" ? "Yes" : "No"));
}
function routingNote(r) {
  return r.routing_note ? `<p class="options-note small routing-note">${esc(r.routing_note)}</p>` : "";
}

function answerHtml(r, { label = "Final answer" } = {}) {
  if (r.abstained) {
    return `<div class="final"><div class="final-label">Abstained</div><div class="final-text">${esc(
      r.abstain_reason || "The retrieved facts do not contain the answer.")}</div></div>`;
  }
  const known = new Set((r.citations || []).map((c) => c.n));
  if (!r.final_answer) return `<div class="reasoning-text">${formatAnswer(r.answer || "", known)}</div>`;
  return `<div class="final"><div class="final-label">${esc(label)}</div>
      <div class="final-text">${formatAnswer(tfWords(r.final_answer, r.options), known)}</div></div>` + optionsNote(r) + routingNote(r) +
    (r.reasoning ? `<details class="reasoning"><summary>Show reasoning</summary>
      <div class="reasoning-text">${formatAnswer(r.reasoning, known)}</div></details>` : "");
}

/* What an aggregate template computed from the graph: numbered like the model's context, so a "[2]" in the
   reasoning points at row 2. These are counts over every trial, not protocol citations. */
function computedHtml(c) {
  if (!c || !c.rows) return "";
  const rows = c.rows.map((row, i) => `<tr><td class="num">[${i + 1}]</td><td>${esc(row.label)}</td>
      <td class="num">${esc(row.value)}</td><td class="members">${row.members.length
        ? `${row.members.length} trial${row.members.length === 1 ? "" : "s"}: ${row.members.map(esc).join(", ")}` : "none"}</td></tr>`).join("");
  return `<section class="computed" aria-label="Computed from the graph">
      <h3>Computed from the graph ${tipButton("computed", "What is a counted answer?")}</h3>
      <p class="muted small">Counted over every trial in the graph by a fixed query. These are counts, not
        citations to protocol text.</p>
      <table><thead><tr><th scope="col"><span class="visually-hidden">Row</span></th><th scope="col">Group</th>
        <th scope="col" class="num">Count</th><th scope="col">Trials</th></tr></thead><tbody>${rows}
        <tr class="computed-result"><td class="num">[${c.rows.length + 1}]</td><td colspan="3">Computed result:
          <strong>${esc(c.answer)}</strong></td></tr></tbody></table>
    </section>`;
}

function metricsHtml(rows) {
  return `<dl class="metrics">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
}

/* ---------- Ask ---------- */

let askCitations = [];

function renderAnswer(r) {
  const el = $("#answer");
  el.classList.remove("muted");
  el.classList.toggle("abstain", Boolean(r.abstained));
  el.innerHTML = recordedHtml(r) + answerHtml(r) + computedHtml(r.computed);
  askCitations = r.citations || [];
  const m = $("#metrics");
  m.innerHTML = [
    ["Latency", ms(r.latency_ms)], ["Retrieved tokens", r.retrieved_tokens],
    ["Cost", usd(r.cost_usd)],
    r.computed ? ["Computed rows", r.computed.rows.length] : ["Citations", (r.citations || []).length],
  ].map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  m.classList.remove("hidden");
}

$("#answer").addEventListener("click", (e) => {
  const btn = e.target.closest(".cite");
  if (btn) openCitation(askCitations, btn.dataset.n);
});

// Stages /query/stream reports, in the order a person reads them. Each is marked from the server's events.
const STREAM_STAGES = [
  ["aggregate", "Checking whether the graph can count the answer directly"],
  ["gate", "Checking the graph for what the question needs"],
  ["passages", "Retrieving related protocol passages"],
  ["facts", "Reading the asked-for facts from all 13 trials"],
  ["answer", "Writing the answer"],
];

/* POST /query/stream: calls onEvent(name, data) for each server-sent event; resolves with the done payload. */
async function streamQuery(body, onEvent, signal) {
  const res = await fetch("/query/stream", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), signal });
  if (!res.ok || !res.body) {
    let detail = `The server returned ${res.status} ${res.statusText}.`;
    try { detail = (await res.json()).detail || detail; } catch { /* not JSON */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "", done = null;
  for (;;) {
    const { value, done: end } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !end });
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const ev = /^event: (.*)$/m.exec(block), data = /^data: (.*)$/m.exec(block);
      if (!ev || !data) continue;
      const payload = JSON.parse(data[1]);
      if (ev[1] === "error") {
        const err = new Error(payload.detail);
        err.busy = payload.kind === "busy";
        throw err;
      }
      if (ev[1] === "done") done = payload;
      onEvent(ev[1], payload);
    }
    if (end) break;
  }
  if (!done) throw new Error("The answer stream ended early. Try again.");
  return done;
}

function progressHtml() {
  return `<div class="progress" role="status" aria-live="polite">
      <p class="loading"><span class="elapsed">0.0 s</span><span class="step">Starting</span></p>
      <ol class="stages">${STREAM_STAGES.map(([k, label]) =>
        `<li data-stage="${k}" data-status="waiting"><span class="stage-mark" aria-hidden="true"></span>${esc(label)}<span class="visually-hidden stage-state">, waiting</span></li>`).join("")}</ol>
      <div class="early-final" hidden></div>
      <div class="live-text reasoning-text" aria-live="off"></div>
    </div>`;
}

let askController = null;  // the Ask in flight; a new question aborts it, and the button stays locked meanwhile

async function runQuery(question) {
  if (askController) askController.abort();
  const ctrl = askController = new AbortController();
  const btn = $("#query-form button[type=submit]");
  if (answersOff) {
    $("#answer").className = "answer";
    $("#answer").innerHTML = errorHtml({ message: NO_KEY_NOTE }, "No answer.");
    return;
  }
  btn.disabled = true;
  btn.dataset.running = "1";
  $("#question").value = question;
  const el = $("#answer");
  el.className = "answer";
  $("#metrics").classList.add("hidden");
  $("#path").innerHTML = "";
  $("#ask-graph").innerHTML = "";
  el.innerHTML = progressHtml();
  const t0 = performance.now();
  const elapsed = el.querySelector(".elapsed"), step = el.querySelector(".step");
  const timer = setInterval(() => { elapsed.textContent = `${((performance.now() - t0) / 1000).toFixed(1)} s`; }, 100);
  let text = "";
  const onEvent = (name, data) => {
    if (name === "stage") {
      const li = el.querySelector(`[data-stage="${data.name}"]`);
      if (li) {
        li.dataset.status = data.status === "start" ? "running" : "done";
        li.querySelector(".stage-state").textContent = data.status === "start" ? ", running" : ", done";
      }
      // Stages that never started (a counted answer skips retrieval; an as-of question skips counting) are hidden.
      if (data.name === "answer" && data.status === "start") {
        el.querySelectorAll(".stages li[data-status=waiting]").forEach((x) => { x.hidden = true; });
      }
      const running = [...el.querySelectorAll(".stages li[data-status=running]")].map((x) => x.textContent.replace(/, running$/, ""));
      step.textContent = running.length ? running.join("; ") : "Finishing";
    } else if (name === "text") {
      text += data.delta;
      el.querySelector(".live-text").textContent = text.replace(/\n?\**ANSWER\**\s*:.*$/s, "");
      // The model ends with "ANSWER: ..."; show that line as soon as it starts, and update it as it is written.
      const m = /^\s*\**ANSWER\**\s*:\**\s*(.+)$/im.exec(text);
      const early = el.querySelector(".early-final");
      if (m && m[1].trim()) {
        early.innerHTML = `<div class="final"><div class="final-label">Final answer</div><div class="final-text">${esc(m[1].trim())}</div></div>`;
        early.hidden = false;
      }
    }
  };
  try {
    const asOf = $("#query-asof").value || null;
    let r;
    for (let attempt = 0; ; attempt++) {
      try {
        r = await streamQuery({ question, as_of: asOf }, onEvent, ctrl.signal);
        break;
      } catch (err) {
        if (err.name === "AbortError") return;
        if (err.busy && attempt < 20) {  // all answer slots are taken: wait and try again, without a click
          step.textContent = "The server is busy answering other questions. Retrying in a few seconds.";
          await new Promise((ok) => setTimeout(ok, 3000));
          if (ctrl !== askController) return;
          continue;
        }
        if (err.status !== 404 && err.status !== 405) throw err;
        r = await api("/query", { method: "POST", body: { question, as_of: asOf } }); // server without streaming
        break;
      }
    }
    if (ctrl !== askController) return;
    clearInterval(timer);
    renderAnswer(r);
    TG.evidenceGraph($("#ask-graph"), { path: r.path, meta: r.path_meta,
      onSelect: (info) => openGraphNode(info, r.citations || []) });
    renderPath($("#path"), r.path, r.path_meta);
  } catch (err) {
    if (ctrl !== askController || err.name === "AbortError") return;
    el.innerHTML = errorHtml(err, err.status === 429 ? "The query limit was reached." : "No answer.");
  } finally {
    clearInterval(timer);
    if (ctrl === askController) {
      askController = null;
      delete btn.dataset.running;
      btn.disabled = answersOff;
    }
  }
}

$("#query-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (!q) {
    $("#answer").className = "answer";
    $("#answer").innerHTML = errorHtml({ message: "Type a question first." }, "No answer.");
    $("#metrics").classList.add("hidden");
    return;
  }
  runQuery(q);
});
document.querySelectorAll(".preset").forEach((b) => b.addEventListener("click", () => runQuery(b.dataset.q)));

/* ---------- edge list with sign-off (accessible alternative to the graph) ---------- */

const certified = new Map(); // edge key -> {certified_by, certified_at}
const edgeKey = (e) => e.relation_id || `${e.src_id}|${e.rel_type}|${e.dst_id}`;

function badgeHtml(c) {
  return `<span class="badge" title="Signed by ${esc(c.certified_by)} at ${esc(c.certified_at)}">[certified]</span>`;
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
      <span class="rel">${esc(relWords(e.rel_type))}</span>
      <span class="node"><span class="type">${esc(e.dst_type)}</span><span class="label" title="${esc(e.dst_label)}">${esc(e.dst_label)}</span></span>
      <span class="sign">${c ? badgeHtml(c) : READ_ONLY ? `<span class="muted small">Sign-off off on this demo</span>`
        : `<button type="button" class="certify">Certify</button>`}</span>
    </div>`;
}

// Edges behind cited [n] items, grouped by trial; "Show all" adds the uncited ones.
function renderPath(el, edges, meta, showAll = false) {
  if (!edges || !edges.length) {
    el.className = "path muted";
    el.textContent = "No graph evidence for this answer.";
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
  const cites = (idx) => [...new Set(idx.flatMap((i) => meta[i].cited_by))].sort((a, b) => a - b)
    .filter((n) => n > 0).map((n) => `[${n}]`).join(" ");
  el.className = "path";
  el.innerHTML = `<div class="path-tools"><span class="muted small">${
    all ? `All ${edges.length} edges` : `${shown} of ${edges.length} edges behind cited items`}, ${groups.size} trial${groups.size === 1 ? "" : "s"}</span>${
    citedCount && citedCount < edges.length ? `<button type="button" class="toggle-all">${
      all ? "Show cited edges only" : `Show all ${edges.length} edges`}</button>` : ""}</div>` +
    [...groups.entries()].map(([trial, idx]) => `<details class="trial-group"${open ? " open" : ""}>
      <summary><b>${esc(trial)}</b>, ${idx.length} edge${idx.length === 1 ? "" : "s"}
        <span class="muted small">${esc(cites(idx))}</span></summary>
      ${idx.map((i) => edgeRow(edges[i], i)).join("")}</details>`).join("");
  const toggle = el.querySelector(".toggle-all");
  if (toggle) toggle.addEventListener("click", () => renderPath(el, edges, meta, !all));
  loadCertified(el, edges);
  el.querySelectorAll(".certify").forEach((btn) => btn.addEventListener("click", async () => {
    const e = edges[Number(btn.closest(".edge").dataset.i)];
    btn.disabled = true;
    btn.textContent = "Signing";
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
      btn.parentElement.insertAdjacentHTML("beforeend", `<span class="error small" role="alert">Not signed: ${esc(err.message)}</span>`);
    }
  }));
}

/* ---------- benchmark data shared by Overview, Compare and Benchmark ---------- */

let summaryP = null;
const getSummary = () => (summaryP ||= api("/benchmark/summary").catch((err) => { summaryP = null; throw err; }));

const meanText = (x) => (Math.abs(x - Math.round(x)) < 0.05 ? String(Math.round(x)) : x.toFixed(1));

function resultRowsHtml(summary) {
  return `<div class="result-row result-head" aria-hidden="true"><span>System</span><span>Accuracy</span><span>Correct</span>` +
    `<span>Trials in the model's context, mean</span></div>` + summary.systems.map((s) => `<div class="result-row${s.key === "trialgraph" ? " is-graph" : ""}">
      <div class="system">${esc(s.label)}<small>${esc(s.note)}</small></div>
      <div class="accuracy">${pct(s.accuracy)}</div>
      <div class="fraction">${s.correct} of ${s.n} correct</div>
      ${TG.coverageStrip({ mean: s.mean_trials_in_context, color: COLORS[s.key],
        label: `${meanText(s.mean_trials_in_context)} of ${summary.corpus_trials}` })}
    </div>`).join("");
}

/* The honest headline when another system scores higher than TrialGraph on this benchmark. */
function leaderHtml(s) {
  const graph = s.systems.find((x) => x.key === "trialgraph");
  const sql = s.systems.find((x) => x.key === "sql");
  if (!graph || !sql || sql.accuracy <= graph.accuracy) return "";
  return `A text-to-SQL agent scores higher on this benchmark, ${pct(sql.accuracy)} against ${pct(graph.accuracy)}: ` +
    `every benchmark answer was produced by a SQL query over structured trial tables. The benchmark does not score ` +
    `what TrialGraph is built for: precedent checks over free-text eligibility criteria with typed thresholds, ` +
    `citations, abstention and amendment history. `;
}

/* The live app runs TrialGraph v2 (aggregate templates). The rows above it are the published run (v1). */
function liveHtml(s) {
  const v = s.live;
  if (!v) return "";
  return `<div class="live-v2"><h3>The live app: TrialGraph v2</h3>
    <p>This app answers with <strong>TrialGraph v2</strong>, a later, disclosed rerun: questions about how often
      something occurs go to fixed graph queries written on a dev half of the questions only. On the held-out test
      half it scores <strong>${v.test.accuracy.toFixed(1)}%</strong> (${v.test.correct} of ${v.test.n}), against
      ${v.sql_test.accuracy.toFixed(1)}% for the SQL agent and ${v.published_test.accuracy.toFixed(1)}% for published
      TrialGraph on the same questions. On all ${v.full.n}, which include the dev half, it scores
      ${v.full.accuracy.toFixed(1)}%. ${v.routed} answers were counted from the graph; those cite computed rows,
      not protocol text. The published rows above are the original run (TrialGraph v1) and are unchanged.
      <a href="/reports/eval_v2_results.json">reports/eval_v2_results.json</a></p></div>`;
}

/* Benchmark headline chart: accuracy per system, one horizontal bar each, sorted. One neutral hue, TrialGraph in
   the accent (validated: contrast >= 3:1 on the page, CVD separation 16.7), values labelled at the bar ends, a
   tooltip per bar, and the table below as the table view. The v2 bar is a later, separate run and says so. */
function accuracyChart(s) {
  const rows = s.systems.map((x) => ({ label: x.key === "trialgraph" ? "TrialGraph v1 (published run)" : x.label, acc: x.accuracy, note: `${x.correct} of ${x.n} correct, published run`,
    graph: x.key === "trialgraph" }));
  if (s.live) {
    rows.push({ label: `TrialGraph v2 (later rerun; all ${s.live.full.n}, includes the dev half its queries were written on)`,
      acc: s.live.full.correct / s.live.full.n, graph: true, v2: true,
      note: `${s.live.full.correct} of ${s.live.full.n} correct; on the held-out half ${s.live.test.accuracy.toFixed(1)}% against ${s.live.sql_test.accuracy.toFixed(1)}% for the SQL agent` });
  }
  rows.sort((a, b) => b.acc - a.acc);
  const bars = rows.map((r) => `<li class="bar-row${r.graph ? " is-graph" : ""}${r.v2 ? " is-v2" : ""}" tabindex="0"
      title="${esc(`${r.label}: ${pct(r.acc)} (${r.note})`)}" aria-label="${esc(`${r.label}: ${pct(r.acc)}. ${r.note}`)}">
      <span class="bar-label">${esc(r.label)}</span>
      <span class="bar-track"><span class="bar-mark" style="width:${(r.acc * 100).toFixed(1)}%"></span><span
        class="bar-value">${pct(r.acc)}</span></span>
      <span class="bar-note">${esc(r.note)}</span>
    </li>`).join("");
  return `<figure class="accuracy-chart" id="bench-chart">
      <figcaption><strong>Accuracy on ${s.questions} benchmark questions</strong>, same model and prompt for every system.
        Blue is TrialGraph. The outlined v2 bar is a later, disclosed rerun whose counting queries were written on a
        dev half of these questions, so its all-347 score is not a clean comparison. ${s.live ? `On the held-out half
        only: <strong>TrialGraph v2 ${s.live.test.accuracy.toFixed(1)}%</strong>, the SQL agent
        ${s.live.sql_test.accuracy.toFixed(1)}%, published TrialGraph ${s.live.published_test.accuracy.toFixed(1)}%
        (${s.live.test.n} questions).` : ""} Hover or focus a bar for its count; the table below has every number.</figcaption>
      <ol class="bars" aria-label="Accuracy by system, highest first">${bars}</ol>
      <div class="bar-axis" aria-hidden="true"><span>0%</span><span>50%</span><span>100%</span></div>
    </figure>`;
}

/* ---------- question pickers (all benchmark questions; on the recorded site, only the recorded ones) ---------- */

let questionsP = null;
async function fillPicker(d) {
  const list = d.querySelector(".picker-list"), note = d.querySelector(".picker-note"), mode = d.dataset.picker;
  try {
    questionsP = questionsP || api("/benchmark/questions");
    const all = await questionsP;
    const avail = all.filter((q) => !q.recorded || q.recorded[mode]);
    const recorded = all.some((q) => q.recorded);
    const term = d.querySelector("input").value.trim().toLowerCase();
    const hits = avail.filter((q) => !term || q.question.toLowerCase().includes(term));
    note.textContent = recorded
      ? `${avail.length} of ${all.length} benchmark questions have recorded ${mode === "compare" ? "comparisons" : "answers"} on this demo; ${hits.length} match.`
      : `${all.length} benchmark questions; ${hits.length} match. Click one to ${mode === "compare" ? "compare" : "ask"} it.`;
    list.innerHTML = hits.slice(0, 60).map((q) => `<li><button type="button" class="picker-item" data-q="${esc(q.question)}">
        <span class="qtype">${esc(q.question_type || "")}</span>${esc(q.question)}</button></li>`).join("") +
      (hits.length > 60 ? `<li class="muted small">Showing 60 of ${hits.length}; type to narrow.</li>` : "");
  } catch (err) {
    list.innerHTML = "";
    note.textContent = "The question list could not be loaded.";
  }
}
document.querySelectorAll(".picker").forEach((d) => {
  d.addEventListener("toggle", () => { if (d.open) fillPicker(d); });
  d.querySelector("input").addEventListener("input", () => fillPicker(d));
  // The picker sits inside the question form: Enter in its search box picks the first match instead of
  // submitting the form (which would rerun, and bill, the question already in the box).
  d.querySelector("input").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    const first = d.querySelector(".picker-item");
    if (first) first.click();
  });
  d.addEventListener("click", (e) => {
    const b = e.target.closest(".picker-item");
    if (!b) return;
    d.open = false;
    if (d.dataset.picker === "ask") runQuery(b.dataset.q);
    else { $("#compare-question").value = b.dataset.q; goCompare(`#/compare?q=${encodeURIComponent(b.dataset.q)}`); }
  });
});

/* ---------- Overview ---------- */

async function loadOverview() {
  const rows = $("#overview-results");
  try {
    const s = await getSummary();
    rows.innerHTML = `<p class="run-label">Published benchmark run (TrialGraph v1)</p>` + resultRowsHtml(s) + liveHtml(s);
    if (s.live) {  // headline numbers read from the results files, never typed in
      $('[data-stat="test"]').textContent = `${s.live.test.accuracy.toFixed(1)}%`;
      $('[data-stat-label="test"]').textContent = `correct on the held-out half of the ${s.questions}-question ` +
        `benchmark (${s.live.test.correct} of ${s.live.test.n}), TrialGraph v2`;
      if (s.live.grounded_checked) {
        $('[data-stat="grounded"]').textContent = `${s.live.grounded_ok} of ${s.live.grounded_checked}`;
      }
    }
    trialsReady.then(() => api("/trials")).then((ts) => {
      const n = ts.filter((t) => t.has_history).length;
      const v = ts.reduce((a, t) => a + (t.has_history ? t.versions : 0), 0);
      $('[data-stat="versions"]').textContent = String(n);
      $('[data-stat-label="versions"]').textContent = `benchmark trials with their full amendment history (${v} ` +
        `dated versions), readable as of any date`;
    }).catch(() => {});
    rows.setAttribute("aria-busy", "false");
    $("#overview-caption").textContent = `${s.questions} questions about the ${s.corpus_trials} protocols in the ` +
      `benchmark set, answered by every system with the same model (${s.llm_model}, temperature ${s.llm_temperature}) ` +
      `and the same prompt. Run of ${readableDate(s.generated_at)}. A system that abstains is scored wrong.`;
    const hybrid = s.systems.find((x) => x.key === "hybrid");
    const graph = s.systems.find((x) => x.key === "trialgraph");
    $("#overview-loses").innerHTML = `<strong>Where it loses.</strong> ${leaderHtml(s)}TrialGraph is also slower: its median answer takes ` +
      `${ms(graph.latency_p50_ms)}, ${s.latency_ratio_vs_hybrid.toFixed(1)} times hybrid RAG's ${ms(hybrid.latency_p50_ms)}. ` +
      `In the published run (v1) it is wrong on ${s.losses.length} question${s.losses.length === 1 ? "" : "s"} that a ` +
      `vector baseline gets right, mostly rankings of how often each outcome designation occurs` +
      (s.live ? `; the live app (v2) gets ${s.losses.filter((l) => l.live_correct).length} of them right by counting ` +
        `from the graph` : "") + `. <a href="#/benchmark">See them in the benchmark</a>.`;
  } catch (err) {
    rows.innerHTML = errorHtml(err, "Benchmark results are not available.");
  }
}

/* ---------- Compare ---------- */

let compareCitations = [];
let hybridCitations = [];

function compareColumn(el, side, data, gold, error = null) {
  const body = el.querySelector(".column-body");
  if (error) {  // this system's own failure, in its own column; the other column still shows its answer
    body.innerHTML = errorHtml({ message: error.detail }, "This system did not answer.");
    return;
  }
  if (!data) {
    body.innerHTML = `<p class="muted">No answer from this system.</p>`;
    return;
  }
  const verdict = gold == null || side.correct == null ? ""
    : `<span class="verdict ${side.correct ? "correct" : "incorrect"}">${side.correct ? "Correct" : "Incorrect"}</span>`;
  const trials = side.trials || [];
  const strip = TG.coverageStrip({ trials, total: side.total, color: side.color,
    // A counted answer reads every trial; its dots mark the trials in the counted groups.
    label: data.computed ? `Counted over all ${side.total} trials; ${trials.length} are in the counted groups`
      : `${trials.length} of ${side.total} trials reached the model` });
  body.innerHTML = verdict + answerHtml(data) + computedHtml(data.computed) +
    `<div class="strip-row">${strip}${tipButton("coverage", "What do the dots show?")}</div>` + metricsHtml([
    ["Retrieved tokens", data.retrieved_tokens], ["Latency", ms(data.latency_ms)], ["Cost", usd(data.cost_usd)],
    data.computed ? ["Computed rows", data.computed.rows.length] : ["Citations", (data.citations || []).length],
  ]);
}

/* One status line for the whole comparison, above both columns: index preparation and failures are about the
   comparison, not about either system, so they never render inside a column. */
function compareStatus(html, kind = "info") {
  const el = $("#compare-status");
  el.className = `compare-status ${kind}`;
  el.innerHTML = html;
  el.hidden = !html;
}

// Waits until /health reports the comparison index ready. Throws on a build failure or after `limitMs`.
// Resolves when /health reports the graph reachable. If it is not, calls `onWait` (the caller frees its button),
// shows the real cause and polls; returns early when `run()` says this comparison was superseded. Throws after
// `limitMs`.
async function waitForGraph(run, onWait = () => {}, limitMs = 300000) {
  const t0 = performance.now();
  for (let first = true; ; first = false) {
    let h = null;
    try { h = await api("/health"); } catch { /* server restarting: keep waiting */ }
    if (h && h.hydradb) return;
    if (first) {
      onWait();
      $("#compare-columns").hidden = true;
      compareStatus(`<p class="loading" role="status"><span class="step">The graph database is not responding,
        so the comparison cannot run yet. It is sent as soon as the graph is back.</span></p>`, "failed");
    }
    if (performance.now() - t0 > limitMs) {
      throw new Error("The graph database is still not responding. Try again later.");
    }
    await new Promise((ok) => setTimeout(ok, 3000));
    if (run()) return;
  }
}

async function waitForCompareIndex(limitMs = 600000) {
  const t0 = performance.now();
  for (;;) {
    let h = null;
    try { h = await api("/health"); } catch { /* the server may be restarting; keep waiting */ }
    if (h && h.compare_index === "ready") return;
    if (h && h.compare_index === "failed") {
      throw new Error("The hybrid RAG index could not be built on this server, so the comparison cannot run.");
    }
    if (performance.now() - t0 > limitMs) throw new Error("The comparison index is still not ready. Try again later.");
    await new Promise((ok) => setTimeout(ok, 2000));
  }
}

let compareRun = 0;  // a newer comparison (an example clicked while one waits) supersedes an older one

async function runCompare({ id = null, question = null } = {}) {
  const run = ++compareRun;
  const stale = () => run !== compareRun;
  const form = $("#compare-form");
  const btn = form.querySelector("button[type=submit]");
  compareStatus("");
  if (id && !question) {
    try {
      question = (await api(`/benchmark/questions/${encodeURIComponent(id)}`)).question;
    } catch (err) {
      $("#compare-columns").hidden = true;
      compareStatus(errorHtml(err, "That example is not in the benchmark results."), "failed");
      return;
    }
  }
  if (!question) return;
  $("#compare-question").value = question;
  $("#compare-gold").hidden = true;
  $("#compare-evidence").hidden = true;
  if (answersOff) {
    $("#compare-columns").hidden = true;
    compareStatus(errorHtml({ message: NO_KEY_NOTE }, "The comparison cannot run."), "failed");
    return;
  }
  // While a request is out the button is locked; while waiting (index, graph, busy) it is free, so a new question
  // can supersede the waiting one.
  const lock = (on) => {
    if (on) btn.dataset.running = "1"; else delete btn.dataset.running;
    btn.disabled = on || answersOff;
  };
  lock(true);
  let stops = [];
  try {
    await waitForGraph(stale, () => lock(false));  // the button is free only while actually waiting
    if (!stale()) lock(true);
    if (stale()) return;
    compareStatus("");
    let r;
    for (let busy = 0; ; ) {
      $("#compare-columns").hidden = false;
      stops = ["#col-hybrid", "#col-graph"].map((c) => startLoading($(`${c} .column-body`), ANSWER_STEPS));
      try {
        [r] = await Promise.all([api("/compare", { method: "POST", body: { question, as_of: null } }), trialsReady]);
        // TrialGraph had no free answer slot: say so, wait, and ask again without a click.
        if (r.graph_error && r.graph_error.kind === "busy" && busy++ < 10) {
          stops.forEach((s) => s());
          $("#compare-columns").hidden = true;
          compareStatus(`<p class="loading" role="status"><span class="step">The server is busy answering other
            questions. Retrying in a few seconds.</span></p>`);
          lock(false);
          await new Promise((ok) => setTimeout(ok, 3000));
          if (stale()) return;
          lock(true);
          compareStatus("");
          continue;
        }
        break;
      } catch (err) {
        stops.forEach((s) => s());
        if (err.busy && busy++ < 10) {  // no free answer slot: nothing ran or was billed; wait and ask again
          $("#compare-columns").hidden = true;
          compareStatus(`<p class="loading" role="status"><span class="step">The server is busy answering other
            questions. Retrying in a few seconds.</span></p>`);
          lock(false);
          await new Promise((ok) => setTimeout(ok, 3000));
          if (stale()) return;
          lock(true);
          compareStatus("");
          continue;
        }
        if (!err.indexWarming) throw err;
        // The hybrid RAG index is built once after the server starts. Wait for it, then ask again.
        $("#compare-columns").hidden = true;
        const t0 = performance.now();
        compareStatus(`<p class="loading" role="status"><span class="elapsed">0 s</span><span class="step">Preparing the
          comparison index. This happens once after the server starts; the question is sent as soon as it is ready.</span></p>`);
        const elapsed = $("#compare-status .elapsed");
        const tick = setInterval(() => { elapsed.textContent = `${Math.round((performance.now() - t0) / 1000)} s`; }, 500);
        lock(false);
        try { await waitForCompareIndex(); } finally { clearInterval(tick); }
        if (!stale()) lock(true);
        if (stale()) return;
        compareStatus("");
      }
    }
    if (stale()) { stops.forEach((s) => s()); return; }
    // Both sides failed for the same server-wide reason (no model key, graph down): one shared message.
    if (r.graph_error && r.hybrid_error && r.graph_error.detail === r.hybrid_error.detail) {
      stops.forEach((s) => s());
      $("#compare-columns").hidden = true;
      compareStatus(errorHtml({ message: r.graph_error.detail }, "The comparison did not finish."), "failed");
      return;
    }
    let verdict = { graph: null, hybrid: null };
    if (r.gold != null) {
      try {
        verdict = (await api("/benchmark/grade", { method: "POST", body: { question,
          replies: { graph: (r.graph && r.graph.answer) || "", hybrid: (r.hybrid && r.hybrid.answer) || "" } } })).correct;
      } catch { /* grading is optional; the answers still show */ }
    }
    stops.forEach((s) => s());
    if (stale()) return;
    if (r.gold != null) {
      $("#compare-gold").innerHTML = `<strong>Benchmark answer:</strong> ${esc(r.gold)}. ` +
        `<span class="muted">Correct and incorrect are graded with the same rules as the benchmark run.</span>`;
      $("#compare-gold").hidden = false;
    }
    const total = r.corpus_trials || TOTAL_TRIALS;
    compareColumn($("#col-hybrid"), {
      correct: verdict.hybrid, trials: r.hybrid ? r.hybrid.trials_covered : [], color: COLORS.hybrid, total,
    }, r.hybrid && { ...r.hybrid, options: r.options }, r.gold, r.hybrid_error);
    compareColumn($("#col-graph"), {
      correct: verdict.graph, trials: r.graph_trials_covered, color: COLORS.trialgraph, total,
    }, r.graph, r.gold, r.graph_error);
    if (r.recorded) compareStatus(recordedHtml(r));
    compareCitations = (r.graph && r.graph.citations) || [];
    hybridCitations = (r.hybrid && r.hybrid.citations) || [];
    if (r.graph && r.graph.path && r.graph.path.length) {
      $("#compare-evidence").hidden = false;
      TG.evidenceGraph($("#compare-evidence .evidence-graph"), { path: r.graph.path, meta: r.graph.path_meta,
        onSelect: (info) => openGraphNode(info, compareCitations) });
    }
  } catch (err) {
    stops.forEach((s) => s());
    if (stale()) return;
    $("#compare-columns").hidden = true;
    compareStatus(errorHtml(err, err.status === 429 ? "The comparison limit was reached."
      : "The comparison did not finish."), "failed");
  } finally {
    if (!stale()) lock(false);
  }
}

$("#col-graph").addEventListener("click", (e) => {
  const btn = e.target.closest(".cite");
  if (btn) openCitation(compareCitations, btn.dataset.n);
});
$("#col-hybrid").addEventListener("click", (e) => {
  const btn = e.target.closest(".cite");
  if (btn) openCitation(hybridCitations, btn.dataset.n);
});
$("#compare-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#compare-question").value.trim();
  if (!q) {  // whitespace only: say so, and clear any earlier result or error
    $("#compare-columns").hidden = true;
    $("#compare-gold").hidden = true;
    compareStatus(errorHtml({ message: "Type a question first." }, "Nothing to compare."), "failed");
    return;
  }
  goCompare(`#/compare?q=${encodeURIComponent(q)}`);
});
// Same question again (a retry): the hash does not change, so run it directly.
function goCompare(hash) {
  if (location.hash === hash) {
    const p = new URLSearchParams(hash.split("?")[1]);
    runCompare({ id: p.get("id"), question: p.get("q") });
  } else {
    location.hash = hash;
  }
}
document.querySelectorAll("[data-compare-id]").forEach((b) => b.addEventListener("click", () => {
  goCompare(`#/compare?id=${b.dataset.compareId}`);
}));
document.querySelectorAll("[data-compare-q]").forEach((b) => b.addEventListener("click", () => {
  goCompare(`#/compare?q=${encodeURIComponent(b.dataset.compareQ)}`);
}));

/* ---------- Amendments ---------- */

let trials = [];

async function loadTrials() {
  trials = await api("/trials");
  document.querySelectorAll("#view-amendments .controls select, #view-amendments .controls input, #run-diff").forEach((c) => { c.disabled = false; });
  $("#redline").hidden = true;
  const sel = $("#trial-select");
  const ordered = [...trials.filter((t) => t.has_history), ...trials.filter((t) => !t.has_history)];
  sel.innerHTML = ordered.map((t) => `<option value="${esc(t.nct_id)}">${esc(t.nct_id)}, ${
    t.has_history ? `${t.versions} versions` : "current record only"}: ${esc(t.title.slice(0, 60))}</option>`).join("");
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
      `<button type="button" class="version" data-d="${d}">${d}</button>`).join("")
    : `<span class="muted small">This trial has only its current record; no amendment history was ingested.</span>`;
  $("#versions").querySelectorAll(".version").forEach((b) => b.addEventListener("click", () => {
    $("#asof").value = b.dataset.d;
    markVersions();
    runDiff();
  }));
  markVersions();
  runDiff();
}

function markVersions() {
  document.querySelectorAll(".version").forEach((b) => {
    const on = b.dataset.d === $("#asof").value || b.dataset.d === $("#since").value;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  });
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
  rl.hidden = false;
  snap.hidden = false;
  markVersions();
  const snapP = api(`/trials/${encodeURIComponent(nct)}/snapshot?as_of=${until}`);
  if (since >= until) {
    rl.innerHTML = `<h2>Redline</h2><p class="muted">Pick an earlier date before the as-of date.</p>`;
  } else {
    rl.innerHTML = `<h2>Redline</h2><p class="muted">Reading both dates</p>`;
    try {
      const d = await api(`/diff?nct_id=${encodeURIComponent(nct)}&since=${since}&until=${until}`);
      const tagOf = (verb, r) => `${verb}: ${relWords(r.rel_type)}${r.kind ? ` (${r.kind})` : ""}`;
      const row = (cls, tag, inner) =>
        `<div class="rl-row ${cls}"><span class="tag">${esc(tag)}</span><span class="text">${inner}</span></div>`;
      const total = d.added.length + d.revised.length + d.retired.length;
      rl.innerHTML = `<h2>Redline for ${esc(nct)}, ${esc(since)} to ${esc(until)}</h2>${recordedHtml(d)}
        <p class="small muted">${d.counts.before} relations on ${esc(since)}, ${d.counts.after} on ${esc(until)}:
          ${d.added.length} added, ${d.revised.length} revised, ${d.retired.length} retired.</p>
        ${total ? "" : `<p class="muted">No clause changed between these dates.</p>`}
        ${d.revised.map((r) => row("rl-rev", tagOf("Revised", r.after), wordDiff(r.before.text, r.after.text))).join("")}
        ${d.added.map((r) => row("rl-add", tagOf("Added", r), esc(r.text))).join("")}
        ${d.retired.map((r) => row("rl-del", tagOf("Retired", r), esc(r.text))).join("")}`;
    } catch (err) {
      rl.innerHTML = `<h2>Redline</h2>${errorHtml(err, "The redline could not be read.")}`;
    }
  }
  try {
    const s = await snapP;
    const bySection = {};
    s.relations.forEach((r) => (bySection[r.section || r.rel_type] ||= []).push(r));
    snap.innerHTML = `<h2>${esc(nct)} as of ${esc(until)}, ${s.relations.length} relations</h2>` +
      Object.entries(bySection).map(([sec, rows]) => `<h3>${esc(sec)}</h3>` + rows.map((r) =>
        `<div class="rl-row"><span class="tag">${esc(relWords(r.rel_type))}${r.kind ? ` (${esc(r.kind)})` : ""}</span><span class="text">${esc(r.text)}</span></div>`).join("")).join("");
  } catch (err) {
    snap.innerHTML = `<h2>Protocol as of ${esc(until)}</h2>${errorHtml(err, "The snapshot could not be read.")}`;
  }
}

$("#run-diff").addEventListener("click", runDiff);

/* ---------- Benchmark ---------- */

async function loadBench() {
  const el = $("#bench");
  try {
    const s = await getSummary();
    // The older matplotlib PNGs under reports/charts label systems with internal codes, so this page draws its own
    // chart (accuracyChart) and the tables carry the rest.
    const types = Object.keys(s.systems[0].by_question_type);
    const sys = s.systems;
    const typeRows = types.map((t) => `<tr><td>${esc(t)}</td><td class="num">${sys[0].by_question_type[t].n}</td>${
      sys.map((x) => { const b = x.by_question_type[t]; return `<td class="num">${pct(b.accuracy)}</td><td class="num">${b.mean_trials_in_context.toFixed(1)}</td>`; }).join("")}</tr>`).join("");
    el.innerHTML = `
      ${accuracyChart(s)}

      <p class="bench-meta">${s.questions} questions about ${s.corpus_trials} protocols, run on ${esc(readableDate(s.generated_at))}
        with ${esc(s.llm_model)} at temperature ${s.llm_temperature} for every system. Every number on this page is read from
        <a href="/reports/eval_results.json">reports/eval_results.json</a>, which <code>make eval</code> writes.</p>
      <p class="run-label">Published benchmark run (TrialGraph v1)</p>
      <div class="result-rows">${resultRowsHtml(s)}</div>
      ${liveHtml(s)}

      <section class="bench-section" aria-labelledby="b-sys">
        <h2 id="b-sys">Accuracy, cost and speed</h2>
        <div class="table-wrap" tabindex="0" role="region" aria-label="Accuracy, cost and speed table"><table>
          <thead><tr><th>System</th><th class="num">Accuracy</th><th class="num">Correct</th><th class="num">Abstained</th>
            <th class="num">Tokens read</th><th class="num">Grounded citations</th><th class="num">Cost per question</th>
            <th class="num">Median latency</th><th class="num">95th percentile</th></tr></thead>
          <tbody>${sys.map((x) => `<tr class="${x.key === "trialgraph" ? "is-graph" : ""}"><td>${esc(x.label)}</td>
            <td class="num">${pct(x.accuracy)}</td><td class="num">${x.correct}/${x.n}</td><td class="num">${x.abstained}</td>
            <td class="num">${Math.round(x.avg_retrieved_tokens).toLocaleString("en")}</td>
            <td class="num">${x.citation_grounding_rate == null ? "" : pct(x.citation_grounding_rate)}</td>
            <td class="num">${usd(x.cost_per_question_usd)}</td><td class="num">${ms(x.latency_p50_ms)}</td>
            <td class="num">${ms(x.latency_p95_ms)}</td></tr>`).join("")}</tbody>
        </table></div>
        <p class="muted small">Hybrid RAG reads about as many tokens as TrialGraph by design (target ${s.hybrid_target_tokens}).
          Full corpus in context puts all ${s.corpus_context_tokens.toLocaleString("en")} tokens of the ${s.corpus_trials} protocols in every prompt.</p>
      </section>

      <section class="bench-section" aria-labelledby="b-type">
        <h2 id="b-type">By question type</h2>
        <p>Accuracy, and how many of the ${s.corpus_trials} trials reached each system's context on average. A set question needs every trial in its set.</p>
        <div class="table-wrap" tabindex="0" role="region" aria-label="Accuracy by question type table"><table>
          <thead><tr><th rowspan="2">Question type</th><th class="num" rowspan="2">Questions</th>${sys.map((x) => `<th class="num" colspan="2">${esc(x.label)}</th>`).join("")}</tr>
            <tr>${sys.map(() => `<th class="num">Accuracy</th><th class="num">Trials</th>`).join("")}</tr></thead>
          <tbody>${typeRows}</tbody>
        </table></div>
      </section>



      <section class="bench-section" aria-labelledby="b-loss">
        <h2 id="b-loss">Where published TrialGraph (v1) loses</h2>
        <p>${leaderHtml(s)}${s.losses.length} question${s.losses.length === 1 ? "" : "s"} where a vector baseline is right and TrialGraph v1 is wrong.
          The last columns show the live app's system (v2) on the same question; Compare runs it live.
          TrialGraph's median latency is ${s.latency_ratio_vs_hybrid.toFixed(1)} times hybrid RAG's.</p>
        <div class="table-wrap" tabindex="0" role="region" aria-label="Questions TrialGraph gets wrong table"><table>
          <thead><tr><th>Question</th><th>Right</th><th>Benchmark answer</th><th>TrialGraph v1 answered</th><th>Live app (v2)</th><th><span class="visually-hidden">Compare</span></th></tr></thead>
          <tbody>${s.losses.map((l) => `<tr><td>${esc(l.question)}</td><td>${esc(l.right.join(", "))}</td>
            <td>${esc(l.gold)}</td><td>${esc(l.trialgraph.slice(0, 120))}</td>
            <td>${l.live_correct == null ? "not run" : l.live_correct ? "Correct" : "Incorrect"}</td>
            <td><a href="#/compare?id=${esc(l.id)}">Compare live</a></td></tr>`).join("")}</tbody>
        </table></div>
      </section>

      <section class="bench-section reproduce" aria-labelledby="b-repro">
        <h2 id="b-repro">Reproduce</h2>
        <p>From a checkout with HydraDB running and an LLM key in <code>.env</code>:</p>
        <pre><code>make up
make ingest
make eval</code></pre>
        <p>The method, grading rules and limits are in <a href="/reports/eval_summary.md">reports/eval_summary.md</a>.</p>
      </section>`;
    el.setAttribute("aria-busy", "false");
  } catch (err) {
    el.innerHTML = errorHtml(err, "Benchmark results are not available.");
  }
}

/* ---------- Protocol check ---------- */

const VARIABLE_LABELS = { egfr: "eGFR", age: "Age", potassium: "Serum potassium", uacr: "UACR", hba1c: "HbA1c",
  creatinine: "Serum creatinine", sbp: "Systolic blood pressure", bmi: "BMI", alt: "ALT", ast: "AST" };
const OP_WORDS = { "<": "below", "<=": "at most", ">": "above", ">=": "at least", "==": "equal to", "!=": "not",
  present: "present", absent: "absent" };
const varLabel = (v) => VARIABLE_LABELS[v] || (v || "").replace(/_/g, " ");
const fmtNum = (x) => Strip.fmt(x);
const pctWhole = (x) => `${Math.round(x * 100)}%`;
let checkRows = []; // distribution and share rows, by index, for the drawer

function memberListHtml(members) {
  return `<ul class="member-list">${members.map((m) => `<li><a href="https://clinicaltrials.gov/study/${encodeURIComponent(m)}" target="_blank" rel="noopener">${esc(m)}</a></li>`).join("")}</ul>`;
}

function membersDrawer(x) {
  const body = x.parts
    ? x.parts.map((p) => `<h3 class="small">${esc(Strip.partsLabel({ value: Strip.parseKey(p.row.key).value, parts: [p] }))}</h3>${memberListHtml(p.row.members)}`).join("")
    : `<p class="small muted">${x.row.members.length} trial${x.row.members.length === 1 ? "" : "s"}.</p>${memberListHtml(x.row.members)}`;
  openDrawer(x.title, `<div class="kv">${esc(x.note)} Each opens its ClinicalTrials.gov record.</div>${body}`);
}

function distributionStrip(c) {
  // Display-only merge: one point per threshold value, but each operator keeps its own count and members.
  const pts = Strip.mergeByValue(c.distribution);
  const draft = Number(c.draft.value);
  // Rank scale: thresholds evenly spaced in order (close values such as 59 and 60 stay readable); the draft
  // takes its own slot, or shares the slot of the threshold it equals.
  const slots = [...new Set(pts.map((p) => p.value).concat([draft]))].sort((a, b) => a - b);
  const W = 560, H = 80, padX = 28, y = 36, lineTop = y - 22;
  const x = (v) => (slots.length === 1 ? W / 2 : padX + (slots.indexOf(v) / (slots.length - 1)) * (W - 2 * padX));
  const maxN = Math.max(...pts.map((p) => p.n), 1);
  const circles = pts.map((p) => {
    const r = 4 + 10 * Math.sqrt(p.n / maxN);
    const label = Strip.partsLabel(p);
    const k = checkRows.push({ parts: p.parts, title: `${varLabel(c.draft.variable)} at ${Strip.fmt(p.value)} ${p.unit}`,
      note: `Precedent trials whose ${c.draft.kind} criterion sets this threshold, by operator.` }) - 1;
    return `<g class="dist-point" role="button" tabindex="0" data-row="${k}" aria-label="${esc(label)}">
        <title>${esc(label)}</title>
        <circle cx="${x(p.value)}" cy="${y}" r="${r}"/>
        <text x="${x(p.value)}" y="${y + 30}" text-anchor="middle">${esc(Strip.fmt(p.value))}</text>
        ${(() => { const L = Strip.countLabel(x(p.value), y, r, p.value === draft, lineTop);
          return `<text class="n" x="${L.x}" y="${L.y}" text-anchor="${L.anchor}">${p.n}</text>`; })()}</g>`;
  }).join("");
  const dx = x(draft);
  return `<svg class="dist-strip" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group"
      aria-label="Precedent thresholds for ${esc(varLabel(c.draft.variable))}, with the draft at ${esc(Strip.fmt(draft))}">
    <line class="axis" x1="${padX}" x2="${W - padX}" y1="${y}" y2="${y}"/>
    ${circles}
    <line class="draft-mark" x1="${dx}" x2="${dx}" y1="${lineTop}" y2="${y + 16}"/>
    <text class="draft-label" x="${dx}" y="${y + 40}" text-anchor="middle">draft ${esc(Strip.fmt(draft))}</text>
  </svg>`;
}

function criterionHtml(c) {
  const d = c.draft;
  const reading = `${varLabel(d.variable)} ${OP_WORDS[d.operator] || d.operator}${d.value != null ? ` ${esc(fmtNum(Number(d.value)))}` : ""}${d.unit ? ` ${esc(d.unit)}` : ""}`;
  let share = "";
  if (c.share) {
    const k = checkRows.push({ row: c.share, title: `${varLabel(d.variable)}, ${d.kind}`,
      note: `Precedent trials with an ${d.kind} criterion on ${varLabel(d.variable)}.` }) - 1;
    share = `<p class="share">Used by <button type="button" class="link-button share-link" data-row="${k}">${c.share.value} of ${c.of_trials} precedent trials</button>
      (${pctWhole(Number(c.share.value) / Math.max(1, c.of_trials))}) as an ${esc(d.kind)} criterion.</p>`;
  }
  const pos = c.position
    ? `<p class="position"><strong>Stricter than ${pctWhole(c.position.stricter_than)}</strong> and looser than
        ${pctWhole(c.position.looser_than)} of the ${c.position.comparable} precedent trials with a comparable threshold
        ${tipButton("comparable", "What is a comparable threshold?")} (each trial counted once, at its tightest threshold); the rest set the same threshold.</p>`
    : "";
  const note = c.note === "no comparable unit" ? "Precedents state this variable in other units, so no position is given."
    : c.note === "no precedents" ? "No precedent trial uses this variable."
    : c.note === "no precedent thresholds" ? "Precedents use this variable without a threshold to compare."
    : c.note === "not comparable" ? "Precedent thresholds on this variable bound it the other way, so no position is given."
    : c.note ? c.note : "";
  return `<article class="check-row">
      <div class="check-head">
        <span class="kind kind-${esc(d.kind)}">${esc(d.kind === "inclusion" ? "Inclusion" : "Exclusion")}</span>
        <h2>${reading}${["egfr", "uacr"].includes(d.variable) ? ` ${tipButton(d.variable, `What is ${d.variable === "egfr" ? "eGFR" : "UACR"}?`)}` : ""}</h2>
      </div>
      <blockquote class="clause small-clause">${esc(d.evidence.quote)}</blockquote>
      ${share}
      ${c.distribution.length ? `${distributionStrip(c)}<p class="muted small">Each point is a threshold value; the number
        above it counts trials stating it, so a trial with two thresholds appears twice.</p>` : ""}
      ${pos}
      ${note ? `<p class="muted small">${esc(note)}</p>` : ""}
    </article>`;
}

async function runCheck(text) {
  const out = $("#check-results");
  out.innerHTML = `<p class="loading" role="status"><span class="elapsed">0.0 s</span><span class="step">Comparing each criterion with the precedent trials</span></p>`;
  const t0 = performance.now(), el = out.querySelector(".elapsed");
  const timer = setInterval(() => { el.textContent = `${((performance.now() - t0) / 1000).toFixed(1)} s`; }, 100);
  try {
    const r = await api("/draft-check", { method: "POST", body: {
      indication: $("#check-indication").value, text, before: $("#check-before").value || null } });
    clearInterval(timer);
    checkRows = [];
    const vars = [...new Set(r.criteria.map((c) => c.draft.variable))];
    const usage = r.criteria.filter((c, i) => c.share && r.criteria.findIndex((x) => x.draft.variable === c.draft.variable) === i)
      .map((c) => `${varLabel(c.draft.variable)} stated in ${c.share.value} of ${c.of_trials}`).join("; ");
    out.innerHTML = `${recordedHtml(r)}
      <p class="coverage-line">${r.coverage.total} precedent trials in scope${r.before ? ` (first posted before ${esc(r.before)})` : ""}.
        ${usage ? `${esc(usage)}.` : ""} Amendment history: full for ${r.coverage.full_history}, snapshots for ${r.coverage.snapshots_since},
        current record only for ${r.coverage.current_only}.</p>
      <p class="muted small">${r.criteria.length} parsed criteria from ${vars.length} variable${vars.length === 1 ? "" : "s"};
        ${r.unparsed.length} clause${r.unparsed.length === 1 ? "" : "s"} not parsed. Checked in ${ms(r.elapsed_ms)}.</p>
      ${r.criteria.map(criterionHtml).join("")}
      ${r.unparsed.length ? `<section class="unparsed" aria-labelledby="unparsed-title">
        <h2 id="unparsed-title">Not parsed</h2>
        <p class="muted small">No rule or extractor read a variable, operator and value from these clauses, so they are not compared. They are listed, not guessed.</p>
        <ul>${r.unparsed.map((u) => `<li class="clause small-clause">${esc(u)}</li>`).join("")}</ul></section>` : ""}`;
    out.querySelectorAll("[data-row]").forEach((n) => {
      const open = () => membersDrawer(checkRows[Number(n.dataset.row)]);
      n.addEventListener("click", open);
      n.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
  } catch (err) {
    clearInterval(timer);
    out.innerHTML = errorHtml(err, "The draft was not checked.");
  }
}

$("#check-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const t = $("#check-text").value.trim();
  if (t) runCheck(t);
});
$("#check-preset").addEventListener("click", async () => {
  try {
    const p = await api("/draft-check/preset");
    $("#check-text").value = p.text;
    runCheck(p.text);
  } catch (err) {
    $("#check-results").innerHTML = errorHtml(err, "The preset could not be loaded.");
  }
});

/* ---------- router ---------- */

const VIEWS = ["overview", "compare", "ask", "amendments", "check", "benchmark"];
const loaded = {};

function route() {
  const [path, query] = (location.hash.replace(/^#\/?/, "") || "").split("?");
  const name = VIEWS.includes(path) ? path : "overview";
  VIEWS.forEach((v) => { $(`#view-${v}`).hidden = v !== name; });
  document.querySelectorAll(".site-nav a").forEach((a) => {
    if (a.dataset.route === name) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const titles = { overview: "TrialGraph", compare: "Compare", ask: "Ask the graph", amendments: "Protocol amendments", check: "Protocol check", benchmark: "Benchmark" };
  document.title = name === "overview" ? "TrialGraph: protocol questions answered from a graph, with citations" : `${titles[name]}: TrialGraph`;
  if (name === "overview" && !loaded.overview) { loaded.overview = true; loadOverview(); }
  if (name === "amendments" && !loaded.amend) {
    loaded.amend = true;
    loadTrials().catch((err) => {
      loaded.amend = false;  // visiting the page again retries
      document.querySelectorAll("#view-amendments .controls select, #view-amendments .controls input, #run-diff").forEach((c) => { c.disabled = true; });
      $("#redline").hidden = false;
      $("#redline").innerHTML = errorHtml(err, "The trial list could not be read, so amendments cannot be shown.");
    });
  }
  if (name === "benchmark" && !loaded.bench) { loaded.bench = true; loadBench(); }
  if (name === "compare") {
    const params = new URLSearchParams(query || "");
    const id = params.get("id"), q = params.get("q");
    const key = id || q || "";
    if (key && loaded.compareKey !== key) { loaded.compareKey = key; runCompare({ id, question: q }); }
  }
  closeDrawer();
  if (loaded.routed) $("#main").focus({ preventScroll: true });
  loaded.routed = true;
  window.scrollTo(0, 0);
}

/* ---------- first-visit guided tour (driver.js) ---------- */

const TOUR = [
  { route: "#/", el: "#overview-title", title: "What TrialGraph is",
    text: "It checks a draft protocol's eligibility criteria against real trials and answers questions across trials, citing the protocol line behind every fact. Six steps; skip any time." },
  { route: "#/check", el: "#check-preset", title: "Protocol check",
    text: "Click Use a CKD draft, then Check draft. Each parsed criterion shows how many of the 876 kidney-disease trials use it and where your threshold sits; click a dot to see those trials. Clauses it cannot parse are listed." },
  { route: "#/amendments", el: "#view-amendments .controls", title: "Amendments",
    text: "Pick a trial and two dates, then Show redline: the clauses added, revised and retired between them." },
  { route: "#/ask", el: "#view-ask .chips", title: "Ask",
    text: "Pick an example, or Browse benchmark questions. Click a [1] in the answer to read the protocol line it cites." },
  { route: "#/compare", el: "#view-compare .chips", title: "Compare",
    text: "The same question to hybrid RAG and to TrialGraph, side by side, graded against the benchmark answer." },
  { route: "#/benchmark", el: "#bench", title: "Benchmark",
    text: "Accuracy for every system on 347 questions, then cost, speed and the questions TrialGraph gets wrong." },
];
let activeTour = null, tourNavigating = false;
// A route change the tour did not make (a nav link, a feature card) ends the tour, so no popover is left blocking
// clicks on another page.
window.addEventListener("hashchange", () => { if (activeTour && !tourNavigating) activeTour.destroy(); });
function startTour() {
  const make = window.driver && window.driver.js && window.driver.js.driver;
  if (!make) return;
  const go = (hash) => new Promise((ok) => {
    const here = location.hash.split("?")[0] || "#/";
    if (here !== hash && !(hash === "#/" && here === "#")) { tourNavigating = true; location.hash = hash; }
    setTimeout(() => { tourNavigating = false; ok(); }, 400);
  });
  const tour = make({
    showProgress: true, allowClose: true, overlayOpacity: 0.45, stagePadding: 6, popoverClass: "tg-tour",
    nextBtnText: "Next", prevBtnText: "Back", doneBtnText: "Done", progressText: "{{current}} of {{total}}",
    steps: TOUR.map((t) => ({ element: t.el, popover: { title: t.title, description: t.text } })),
    onNextClick: async () => {
      const i = tour.getActiveIndex();
      if (i >= TOUR.length - 1) { tour.destroy(); return; }
      await go(TOUR[i + 1].route);
      tour.moveNext();
    },
    onPrevClick: async () => {
      const i = tour.getActiveIndex();
      if (i <= 0) return;
      await go(TOUR[i - 1].route);
      tour.movePrevious();
    },
    onDestroyed: () => {
      activeTour = null;
      try { localStorage.setItem("tg-tour-done", "1"); } catch { /* private mode */ }
    },
  });
  activeTour = tour;
  go(TOUR[0].route).then(() => tour.drive());
}
document.querySelectorAll("#tour-start, [data-tour-start]").forEach((b) => b.addEventListener("click", startTour));
// Opens once, on a first visit to the Overview; never under automation (tests and fuzzing drive the page themselves).
setTimeout(() => {
  let done = true;
  try { done = Boolean(localStorage.getItem("tg-tour-done")); } catch { /* private mode: no auto tour */ }
  if (!done && !navigator.webdriver && !location.hash.replace("#/", "")) startTour();
}, 900);

window.addEventListener("hashchange", route);
// Route at once; only Compare's per-trial dots wait for the trial order.
const trialsReady = api("/trials").then((ts) => TG.setTrials(ts.map((t) => t.nct_id).sort())).catch(() => {});
route();
loadHealth();
