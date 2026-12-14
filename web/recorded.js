"use strict";
/* Hosted demo only (scripts/build_recorded.py adds this script before app.js): answers the API paths the UI calls
   from responses recorded from the live system (scripts/record_demo.py). Nothing is computed here. A request that
   was not recorded gets a 404 that says so, with how to run TrialGraph locally. */
(() => {
  const REPO = "https://github.com/Vaibhaav-Tiwari/trial-graph";
  const BASE = "/_recorded/";
  const realFetch = window.fetch.bind(window);
  const norm = (s) => String(s || "").split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  const indexP = realFetch(`${BASE}index.json`).then((r) => r.json());
  const fileCache = new Map();
  const file = (rel) => {
    if (!fileCache.has(rel)) fileCache.set(rel, realFetch(BASE + rel).then((r) => { if (!r.ok) throw new Error(rel); return r.json(); }));
    return fileCache.get(rel);
  };

  const json = (data, status = 200, headers = {}) => new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json", ...headers } });
  const missDetail = (what) => `This hosted demo serves answers recorded from the live system, and ${what} is not one ` +
    `of them. For live questions, run TrialGraph locally from ${REPO}: make setup, make up, make ingest, then make ui ` +
    `(set LLM_API_KEY in .env first).`;
  const miss = (what) => json({ detail: missDetail(what) }, 404, { "X-Recorded-Miss": "1" });

  // Every recorded answer carries when and from which commit it was recorded; the UI shows it next to the answer.
  async function recorded(rel, pick = (d) => d) {
    const [idx, data] = await Promise.all([indexP, file(rel)]);
    const d = pick(data);
    const stamp = (idx.stamps || {})[rel] || idx.meta;  // this entry's own commit and time
    return json(d && typeof d === "object" && !Array.isArray(d) ? { ...d, recorded: stamp } : d);
  }
  async function lookup(kind, key, what, pick) {
    const idx = await indexP;
    const rel = (idx[kind] || {})[key];
    return rel ? recorded(rel, pick) : miss(what);
  }

  async function answer(method, url, body) {
    const p = url.pathname, q = url.searchParams;
    const idx = await indexP;
    if (p === "/health") {
      const h = await file("get/health.json");
      return json({ ...h, recorded: idx.meta });
    }
    if (p === "/trials") return json(await file("get/trials.json"));
    if (p === "/benchmark/summary") return json(await file("get/benchmark_summary.json"));
    if (p === "/reports/charts") return json(await file("get/reports_charts.json"));
    if (p === "/benchmark/questions") {
      // The 347 benchmark questions (from the published results file this site ships), each marked with whether
      // this recording holds its Ask and its Compare answer, so the picker can offer only what will answer.
      const res = await fetch("/reports/eval_results.json");
      if (!res.ok) return miss("the benchmark question list");
      const seen = new Map();
      for (const r of (await res.json()).records || []) {
        if (seen.has(r.id)) continue;
        seen.set(r.id, { id: r.id, question: r.question, question_type: r.question_type,
          recorded: { ask: Boolean((idx.query || {})[`${norm(r.question)}|`]), compare: Boolean((idx.compare || {})[norm(r.question)]) } });
      }
      return json([...seen.values()].sort((a, b) => (a.question_type || "").localeCompare(b.question_type || "") ||
        a.question.localeCompare(b.question)));
    }
    if (p === "/draft-check/preset") {
      return idx.check ? json(await file("get/draft_check_preset.json")) : miss("the Protocol check");
    }
    let m;
    if ((m = /^\/benchmark\/questions\/([^/]+)$/.exec(p))) {
      const question = (idx.question_ids || {})[decodeURIComponent(m[1])];
      return question ? json({ id: m[1], question }) : miss("that example");
    }
    if (p === "/query/stream") return json({ detail: "Not streamed in the hosted demo." }, 404);  // the UI falls back to /query
    if (p === "/query") return lookup("query", `${norm(body.question)}|${body.as_of || ""}`, "this question");
    if (p === "/compare") return lookup("compare", norm(body.question), "this question", (d) => d.compare);
    if (p === "/benchmark/grade") {
      const rel = (idx.compare || {})[norm(body.question)];
      const g = rel && (await file(rel)).grade;
      return g ? json(g) : miss("a grade for these replies");
    }
    if (p === "/draft-check") {
      return lookup("check", `${body.indication}|${norm(body.text)}|${body.before || ""}`, "this draft");
    }
    if (p === "/diff") {
      return lookup("diff", `${q.get("nct_id")}|${q.get("since")}|${q.get("until")}`, "this pair of dates");
    }
    if ((m = /^\/trials\/([^/]+)\/snapshot$/.exec(p))) {
      const nct = decodeURIComponent(m[1]).toUpperCase(), asOf = q.get("as_of") || "";
      const exact = (idx.snapshot || {})[`${nct}|${asOf}`];
      if (exact) return recorded(exact);
      // A date on or after the recording reads the record as it stood when recorded (the current record).
      if (!asOf || asOf >= idx.meta.recorded_at.slice(0, 10)) return lookup("snapshot", `${nct}|current`, "this trial");
      return miss("this date");
    }
    if (p === "/certifications" || p === "/certify") {
      return json({ detail: "Sign-off is off in this hosted demo: it serves recorded answers and stores nothing." }, 403);
    }
    return null;  // not an API path: a real static file
  }

  const API = /^\/(health|trials|query|compare|benchmark\/|draft-check|diff|certif|reports\/charts$)/;
  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (url.origin !== location.origin || !API.test(url.pathname)) return realFetch(input, init);
    const method = (init.method || "GET").toUpperCase();
    let body = {};
    try { body = init.body ? JSON.parse(init.body) : {}; } catch { /* not JSON */ }
    if (init.signal && init.signal.aborted) throw new DOMException("Aborted", "AbortError");
    try {
      return (await answer(method, url, body)) || realFetch(input, init);
    } catch {
      return json({ detail: "The recorded answer could not be read. Reload the page and try again." }, 503);
    }
  };

  // A banner on every page: what this site is, and where to run it live.
  const date = (iso) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
  indexP.then((idx) => {
    const show = () => {
      const main = document.getElementById("main");
      if (!main || document.getElementById("recorded-banner")) return;
      const b = document.createElement("div");
      b.id = "recorded-banner";
      b.className = "recorded-banner";
      b.setAttribute("role", "note");
      b.innerHTML = `<strong>Hosted demo with recorded answers.</strong> Every answer here was recorded from the live
        system on ${date(idx.meta.recorded_at)} at commit <code>${String(idx.meta.commit).slice(0, 7)}</code>; nothing
        is computed on this site. Questions outside the recorded set get no answer.
        <a href="${REPO}" target="_blank" rel="noopener">Run it locally</a> for live questions.`;
      main.prepend(b);
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show); else show();
  }).catch(() => {});
})();
