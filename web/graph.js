"use strict";
/* Hand-rolled SVG for the coverage strip and the evidence graph. No dependencies. */

const TG = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const escX = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

  // Order of the 13 benchmark trials, filled in by app.js from /trials so dots stay in one place everywhere.
  let trialOrder = [];
  const setTrials = (ids) => { trialOrder = ids.slice(); };

  /* One dot per benchmark trial. `trials`: the NCT ids that reached the context, when known.
     Otherwise `count` (a whole number) or `mean` (fractional) fills dots from the left. */
  function coverageStrip({ trials = null, count = null, mean = null, total = 13, color = "#0b5cad", label = "" }) {
    const r = 5, gap = 14, w = gap * (total - 1) + 2 * r + 2, h = 2 * r + 2;
    const known = Array.isArray(trials) && trials.length > 0;
    const value = known ? trials.length : (count ?? mean ?? 0);
    const order = trialOrder.length === total ? trialOrder : Array.from({ length: total }, (_, i) => `#${i + 1}`);
    let dots = "";
    order.forEach((id, i) => {
      const cx = r + 1 + i * gap, cy = r + 1;
      let fill = 0;
      if (known) fill = trials.includes(id) ? 1 : 0;
      else fill = Math.max(0, Math.min(1, value - i));
      const title = known ? `<title>${escX(id)}: ${fill ? "in context" : "not reached"}</title>` : "";
      dots += `<g>${title}<circle cx="${cx}" cy="${cy}" r="${r - 0.5}" fill="#fff" stroke="${color}" stroke-width="1"/>`;
      if (fill >= 1) dots += `<circle cx="${cx}" cy="${cy}" r="${r - 0.5}" fill="${color}"/>`;
      else if (fill > 0) {
        const cid = `c${Math.random().toString(36).slice(2, 8)}`;
        dots += `<clipPath id="${cid}"><rect x="${cx - r}" y="0" width="${2 * r * fill}" height="${h}"/></clipPath>` +
          `<circle cx="${cx}" cy="${cy}" r="${r - 0.5}" fill="${color}" clip-path="url(#${cid})"/>`;
      }
      dots += "</g>";
    });
    const text = label || `${Number.isInteger(value) ? value : value.toFixed(1)} of ${total} trials reached`;
    return `<span class="coverage"><svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${escX(text)}">${dots}</svg>` +
      `<span class="coverage-label">${escX(text)}</span></span>`;
  }

  const FAMILY = {
    USES_INTERVENTION: "intervention", HAS_INTERVENTION_TYPE: "intervention",
    HAS_OUTCOME: "outcome", HAS_DESIGNATION: "outcome",
    REQUIRES_CRITERION: "eligibility", HAS_MIN_AGE: "eligibility", HAS_MAX_AGE: "eligibility",
  };

  /* Build trial -> middle -> value structure from path edges and their per-edge meta. */
  function model(path, meta, showAll) {
    const anyCited = meta.some((m) => m.cited_by && m.cited_by.length);
    const use = path.map((e, i) => showAll || !anyCited || (meta[i].cited_by || []).length > 0);
    const nodes = new Map();
    const node = (id, type, label) => {
      if (!nodes.has(id)) nodes.set(id, { id, type, label, out: [] });
      return nodes.get(id);
    };
    path.forEach((e, i) => {
      if (!use[i]) return;
      const a = node(e.src_id, e.src_type, e.src_label);
      node(e.dst_id, e.dst_type, e.dst_label);
      a.out.push({ to: e.dst_id, rel: e.rel_type, i, cited: (meta[i].cited_by || []) });
    });
    const trials = [...nodes.values()].filter((n) => n.type === "Trial");
    trials.sort((x, y) => x.label.localeCompare(y.label));
    const values = new Map();
    const links = [];
    for (const t of trials) {
      t.middles = [];
      for (const o of t.out) {
        const mid = nodes.get(o.to);
        const fam = FAMILY[o.rel] || "outcome";
        const next = mid.out.length ? mid.out : null;
        const m = { node: mid, rel: o.rel, fam, cited: o.cited, values: [] };
        if (next) {
          for (const o2 of next) {
            const v = nodes.get(o2.to);
            values.set(v.id, v);
            m.values.push({ node: v, rel: o2.rel, cited: o2.cited });
          }
        } else {
          values.set(mid.id, mid); // a leaf clause (eligibility) is its own value
          m.leaf = true;
        }
        t.middles.push(m);
      }
      // Collapsed links: trial -> value, counted.
      const agg = new Map();
      for (const m of t.middles) {
        const targets = m.leaf ? [{ node: m.node }] : m.values;
        for (const v of targets) {
          const k = v.node.id;
          if (!agg.has(k)) agg.set(k, { trial: t, value: v.node, fam: m.fam, count: 0 });
          agg.get(k).count += 1;
        }
      }
      links.push(...agg.values());
    }
    const famOrder = { intervention: 0, outcome: 1, eligibility: 2 };
    const vals = [...values.values()];
    const famOf = (v) => (links.find((l) => l.value.id === v.id) || {}).fam || "outcome";
    vals.sort((a, b) => (famOrder[famOf(a)] - famOrder[famOf(b)]) || a.label.localeCompare(b.label));
    return { trials, values: vals, links, total: path.length, used: use.filter(Boolean).length, anyCited };
  }

  /* Render the evidence graph into `el`. opts: {path, meta, onSelect(info)} */
  function evidenceGraph(el, { path, meta, onSelect, title = "Evidence graph" }) {
    if (!path || !path.length) {
      el.innerHTML = `<p class="muted">No graph evidence for this answer.</p>`;
      return;
    }
    meta = meta && meta.length === path.length ? meta : path.map(() => ({ cited_by: [] }));
    const state = { showAll: false, expanded: new Set() };

    const draw = () => {
      const g = model(path, meta, state.showAll);
      const rowH = 30, colTrial = 0, wTrial = 150, colMid = 210, wMid = 230, colVal = 500, wVal = 200;
      const anyExpanded = g.trials.some((t) => state.expanded.has(t.id));
      const valX = anyExpanded ? colVal : colMid + 40;
      // Rows for trials (expanded trials take one row per middle node).
      let y = 0;
      const tPos = new Map(), mPos = [];
      for (const t of g.trials) {
        const n = state.expanded.has(t.id) ? Math.max(1, t.middles.length) : 1;
        tPos.set(t.id, y + (n * rowH) / 2);
        if (state.expanded.has(t.id)) t.middles.forEach((m, k) => mPos.push({ t, m, y: y + k * rowH + rowH / 2 }));
        y += n * rowH + 6;
      }
      const leftH = Math.max(y, rowH);
      const vStep = Math.max(rowH, leftH / Math.max(1, g.values.length));
      const vPos = new Map(g.values.map((v, k) => [v.id, k * vStep + vStep / 2]));
      const H = Math.max(leftH, g.values.length * vStep) + 4;
      const W = valX + wVal + 4;
      const curve = (x1, y1, x2, y2) => {
        const mx = (x1 + x2) / 2;
        return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
      };
      let edges = "", nodesSvg = "";
      for (const l of g.links) {
        if (state.expanded.has(l.trial.id)) continue;
        const y1 = tPos.get(l.trial.id), y2 = vPos.get(l.value.id);
        const sw = Math.min(4, 1 + Math.log2(l.count));
        edges += `<path class="g-edge ${l.fam}" d="${curve(colTrial + wTrial, y1, valX, y2)}" stroke-width="${sw}"><title>${escX(l.trial.label)} to ${escX(l.value.label)}: ${l.count} fact${l.count > 1 ? "s" : ""}</title></path>`;
      }
      for (const { t, m, y: my } of mPos) {
        edges += `<path class="g-edge ${m.fam}" d="${curve(colTrial + wTrial, tPos.get(t.id), colMid, my)}"/>`;
        const targets = m.leaf ? [] : m.values;
        for (const v of targets) edges += `<path class="g-edge ${m.fam}" d="${curve(colMid + wMid, my, valX, vPos.get(v.node.id))}"/>`;
      }
      const box = (cls, x, yc, w, label, sub, attrs) =>
        `<g class="g-node ${cls}" ${attrs} transform="translate(${x},${yc - 12})">` +
        `<title>${escX(label)}${sub ? ` (${escX(sub)})` : ""}</title>` +
        `<rect width="${w}" height="24" rx="2"/>` +
        `<text x="8" y="16">${escX(clip(label, Math.floor(w / 6.6)))}</text></g>`;
      for (const t of g.trials) {
        const open = state.expanded.has(t.id);
        nodesSvg += box("trial", colTrial, tPos.get(t.id), wTrial, `${open ? "▾" : "▸"} ${t.label}`, `${t.middles.length} facts`,
          `role="button" tabindex="0" aria-expanded="${open}" data-trial="${escX(t.id)}" aria-label="${escX(t.label)}, ${t.middles.length} facts, ${open ? "collapse" : "expand"}"`);
      }
      for (const { t, m, y: my } of mPos) {
        const cited = m.cited.length ? " cited" : "";
        nodesSvg += box(`mid${cited}`, colMid, my, wMid, m.node.label, m.node.type,
          `role="button" tabindex="0" data-mid="${escX(m.node.id)}" data-trial-of="${escX(t.id)}" aria-label="${escX(m.node.type)}: ${escX(m.node.label)}"`);
      }
      for (const v of g.values) {
        nodesSvg += box("value", valX, vPos.get(v.id), wVal, v.label, v.type,
          `role="button" tabindex="0" data-value="${escX(v.id)}" aria-label="${escX(v.type)}: ${escX(v.label)}"`);
      }
      const shown = g.used, total = g.total;
      el.innerHTML = `<div class="graph-tools"><span>${g.anyCited && !state.showAll
        ? `${shown} of ${total} edges behind cited items` : `All ${total} edges`} from ${g.trials.length} trial${g.trials.length === 1 ? "" : "s"} (trials whose facts produced no edge are not drawn). Select a trial to expand it; select any other node to read its citations.</span>${
        g.anyCited && shown < total ? `<button type="button" class="toggle-all link-button">${state.showAll ? "Show cited edges only" : `Show all ${total} edges`}</button>` : ""}</div>` +
        `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="${escX(title)}">${edges}${nodesSvg}</svg>` +
        `<div class="g-legend"><span class="intervention">Intervention to type</span><span class="outcome">Outcome to designation</span><span class="eligibility">Eligibility</span></div>`;

      const activate = (n) => {
        if (n.dataset.trial) {
          const id = n.dataset.trial;
          state.expanded.has(id) ? state.expanded.delete(id) : state.expanded.add(id);
          draw();
          const again = el.querySelector(`[data-trial="${CSS.escape(id)}"]`);
          if (again) again.focus();
          return;
        }
        if (!onSelect) return;
        if (n.dataset.mid) {
          const t = g.trials.find((x) => x.id === n.dataset.trialOf);
          const m = t && t.middles.find((x) => x.node.id === n.dataset.mid);
          onSelect({ kind: "fact", trial: t && t.label, node: m && m.node, rel: m && m.rel, cited: m ? m.cited : [] });
        } else if (n.dataset.value) {
          const reaching = g.links.filter((l) => l.value.id === n.dataset.value);
          onSelect({ kind: "value", node: reaching[0] && reaching[0].value, trials: reaching.map((l) => l.trial.label) });
        }
      };
      el.querySelectorAll(".g-node[role=button]").forEach((n) => {
        n.addEventListener("click", () => activate(n));
        n.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); activate(n); }
        });
      });
      const tg = el.querySelector(".toggle-all");
      if (tg) tg.addEventListener("click", () => { state.showAll = !state.showAll; draw(); });
    };
    draw();
  }

  return { coverageStrip, evidenceGraph, setTrials, escX };
})();
