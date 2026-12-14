"""``make eval``: run TrialGraph and both vector baselines on a QA split, grade, and write reports (section 7).

Outputs (under ``reports/``): ``eval_results.json`` (per-question records plus the summary),
``eval_summary.md``, ``charts/accuracy_by_type.png`` and ``charts/latency_vs_accuracy.png``.

Order matters: TrialGraph runs first, and Baseline B's token target is TrialGraph's mean retrieved tokens
over the questions it sent to the LLM.

``--retrieval-only`` runs every retrieval stage with no LLM call and prints token and latency figures. It
writes nothing under ``reports/``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trialgraph.config import Settings
from trialgraph.data_loader import QAItem, history_trials, load_history, load_qa
from trialgraph.grader import grade
from trialgraph.llm import LLM, final_answer

SYSTEMS = ("dense", "hybrid", "trialgraph", "longctx", "sql", "lightrag")
COMPETITORS = ("dense", "hybrid", "trialgraph", "sql", "lightrag")  # longctx is a reference ceiling
MERGEABLE = ("sql", "lightrag")  # systems --merge adds to an existing eval_results.json
LABELS = {"dense": "Baseline A: dense top-10", "hybrid": "Baseline B: hybrid RRF, token-matched",
          "trialgraph": "TrialGraph", "longctx": "Reference C: full corpus in context (ceiling)",
          "sql": "Text-to-SQL agent", "lightrag": "LightRAG"}
SHORT = {"dense": "A", "hybrid": "B", "trialgraph": "TrialGraph", "longctx": "C (ceiling)", "sql": "SQL agent",
         "lightrag": "LightRAG"}
COLORS = {"dense": "#2a78d6", "hybrid": "#eb6834", "trialgraph": "#1baf7a", "longctx": "#eda100", "sql": "#e87ba4",
          "lightrag": "#008300"}


# Checked 2026-12-13 against https://platform.claude.com/docs/en/about-claude/pricing
# ("Claude Sonnet 4.6 | $3 / MTok | ... | $15 / MTok"); litellm's table, which prices each call, agrees.
PRICE_SOURCE = "litellm model_cost; matches platform.claude.com/docs/en/about-claude/pricing on 2026-12-13"


def llm_prices(model: str) -> dict[str, Any]:
    import litellm

    entry = litellm.model_cost.get(model.split("/", 1)[-1], {})

    def per_mtok(key: str) -> float | None:
        return round(entry[key] * 1e6, 6) if entry.get(key) is not None else None

    return {"input": per_mtok("input_cost_per_token"), "output": per_mtok("output_cost_per_token"),
            "source": PRICE_SOURCE}


def embedding_info() -> dict[str, Any]:
    from importlib.metadata import version

    from trialgraph.vector_rag import EMBED_MODEL

    return {"name": EMBED_MODEL, "library": f"fastembed {version('fastembed')}", "dims": 384,
            "used_by": ["dense", "hybrid"]}


def protocol_lines(settings: Settings, nct_ids: list[str]) -> dict[str, set[str]]:
    """NCT id -> every content line of its current document and of each stored protocol version."""
    from trialgraph.ingest import build_document
    from trialgraph.vector_rag import corpus_documents

    docs: dict[str, list[str]] = {n: [md] for n, md in corpus_documents(settings, nct_ids).items()}
    for n in set(history_trials(settings)) & set(nct_ids):
        docs[n].extend(build_document(v.study, event_time=v.effective_at).markdown for v in load_history(n, settings))
    out: dict[str, set[str]] = {}
    for n, mds in docs.items():
        lines = set()
        for md in mds:
            for line in md.splitlines():
                line = line.strip()
                if line:
                    lines.add(line)
                    lines.add(line.removeprefix("- "))
        out[n] = lines
    return out


def grounded(cited: list[int], items: dict[int, Any], lines: dict[str, set[str]]) -> bool:
    """True when the reply cites at least one item and every cited item's text is verbatim protocol text."""
    if not cited:
        return False
    for k in cited:
        item = items.get(k)
        if item is None:
            return False
        doc = lines.get(item.nct_id, set())
        if not all(line.strip() in doc for line in item.text.splitlines() if line.strip()):
            return False
    return True


def _pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    idx = (len(s) - 1) * q
    lo, hi = math.floor(idx), math.ceil(idx)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _grounding_rate(answered: list[dict[str, Any]]) -> float | None:
    """Share of answered questions whose citations are verbatim protocol text; None when it does not apply."""
    checked = [r for r in answered if r.get("grounded") is not None]
    if not checked:
        return None if answered and all(r.get("grounded") is None for r in answered) else 0.0
    return sum(bool(r["grounded"]) for r in checked) / len(checked)


def _extras(rs: list[dict[str, Any]]) -> dict[str, Any]:
    """Fields only some systems record (SQL agent steps, all-call token totals)."""
    out: dict[str, Any] = {}
    if any("sql_steps" in r for r in rs):
        ok = [r for r in rs if not r.get("error")]
        answered = [r for r in ok if not r["abstained"]]
        out |= {
            "mean_sql_steps": statistics.fmean(r["sql_steps"] for r in ok) if ok else 0.0,
            "final_sql_error_rate": sum(r["sql_final_error"] for r in ok) / len(ok) if ok else 0.0,
            "no_sql_result_rate": sum(r["sql_rows"] is None for r in ok) / len(ok) if ok else 0.0,
            "cited_rows_valid_rate": (sum(r["cited_rows_valid"] for r in answered) / len(answered)
                                      if answered else 0.0),
            "mean_schema_tokens": statistics.fmean(r["schema_tokens"] for r in ok) if ok else 0.0,
        }
    if any("llm_calls" in r for r in rs):
        ok = [r for r in rs if not r.get("error")]
        out |= {
            "mean_llm_calls": statistics.fmean(r["llm_calls"] for r in ok) if ok else 0.0,
            "mean_total_llm_tokens": statistics.fmean(r["input_tokens"] + r["output_tokens"] for r in ok) if ok else 0.0,
        }
    return out


def summarize(records: list[dict[str, Any]], systems: tuple[str, ...] | list[str] = SYSTEMS) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for system in systems:
        rs = [r for r in records if r["system"] == system]
        if not rs:
            continue
        answered = [r for r in rs if not r["abstained"] and not r.get("error")]
        costs = [r["cost_usd"] for r in rs if r["cost_usd"] is not None and not math.isnan(r["cost_usd"])]
        by_type: dict[str, dict[str, Any]] = {}
        for qt in sorted({r["question_type"] for r in rs}):
            sub = [r for r in rs if r["question_type"] == qt]
            by_type[qt] = {"n": len(sub), "correct": sum(r["correct"] for r in sub),
                           "accuracy": sum(r["correct"] for r in sub) / len(sub)}
        out[system] = {
            "n": len(rs),
            "correct": sum(r["correct"] for r in rs),
            "accuracy": sum(r["correct"] for r in rs) / len(rs),
            "by_question_type": by_type,
            "abstained": sum(r["abstained"] for r in rs),
            "errors": sum(bool(r.get("error")) for r in rs),
            "avg_retrieved_tokens": statistics.fmean(r["retrieved_tokens"] for r in rs),
            "citation_grounding_rate": _grounding_rate(answered),
            "cost_per_question_usd": statistics.fmean(costs) if costs else None,
            "cost_priced_questions": len(costs),
            "latency_p50_ms": _pct([r["latency_ms"] for r in rs], 0.5),
            "latency_p95_ms": _pct([r["latency_ms"] for r in rs], 0.95),
            "llm_judge_calls": sum(r["judged_by_llm"] for r in rs),
            "total_cost_usd": sum(costs),
            "cache_read_tokens": sum(r.get("cache_read_tokens", 0) for r in rs),
            "cache_write_tokens": sum(r.get("cache_write_tokens", 0) for r in rs),
            "mean_trials_in_context": statistics.fmean(r.get("trials_in_context", 0) for r in rs),
            **_extras(rs),
        }
        for qt, entry in by_type.items():
            sub = [r for r in rs if r["question_type"] == qt]
            entry["mean_trials_in_context"] = statistics.fmean(r.get("trials_in_context", 0) for r in sub)
            entry["abstained"] = sum(r["abstained"] for r in sub)
    return out


def _bt(summary: dict[str, Any], system: str, qt: str) -> dict[str, Any] | None:
    """One system's entry for a question type, or None when its run did not cover that type (a --limit run)."""
    return summary[system]["by_question_type"].get(qt)


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _price(meta: dict[str, Any], key: str) -> str:
    v = (meta.get("llm_price_per_mtok_usd") or {}).get(key)
    return "n/a" if v is None else f"{v:g}"


def _temperature(meta: dict[str, Any]) -> str:
    t = meta.get("llm_temperature")
    if t is None:
        return ("model default sampling (this model rejects temperature 0, so the plan's temperature-0 rule "
                "could not be applied; all three systems share the same setting)")
    return f"temperature {t:g}"


_POSTED_RE = re.compile(r"posted|results section", re.IGNORECASE)


def why_baselines_miss(summary: dict[str, Any], qtypes: list[str], records: list[dict[str, Any]]) -> list[str]:
    systems = [s for s in SYSTEMS if s in summary]
    L = ["", "## Why the baselines abstain or miss", "",
         ("Every tier_a template asks about a set of trials (\"trials using Drug interventions\", \"Primary outcome "
          "designation trials\") or names two trials. A correct answer needs the relevant field from every trial "
          "in that set. The table gives the mean number of distinct trials with at least one item in each system's "
          "context, and the abstentions, per question type."), "",
         "| Question type | " + " | ".join(f"{LABELS[s]}: trials / abstained" for s in systems) + " |",
         "|---|" + "---:|" * len(systems)]
    for qt in qtypes:
        cells = [f"{e['mean_trials_in_context']:.1f} / {e['abstained']}" if (e := _bt(summary, s, qt)) else "—"
                 for s in systems]
        L.append(f"| {qt} | " + " | ".join(cells) + " |")
    L.append("| All | " + " | ".join(f"{summary[s]['mean_trials_in_context']:.1f} / {summary[s]['abstained']}"
                                     for s in systems) + " |")
    L += ["", ("A trial counts above when any chunk of it is in context. That is not enough to answer: a set "
               "question like \"intervention types in Primary outcome trials\" needs two sections of each trial "
               "(Interventions and Outcome Measures), and chunks ranked by similarity to the question rarely bring "
               "both for every trial. The LLM is told to use only the context, so it abstains or answers from a "
               "partial set. TrialGraph's fact table puts the asked-for fields of every trial side by side. "
               "Reference C has every section of every trial.")]
    posted = []
    for s in ("dense", "hybrid"):
        ab = [r for r in records if r["system"] == s and r["abstained"]]
        if ab:
            n = sum(bool(_POSTED_RE.search(r["reply"])) for r in ab)
            posted.append(f"{LABELS[s]}: {n} of {len(ab)}")
    if posted:
        L += ["", ("Effect of the shared outcome-designation sentence: abstentions whose reply says posted results "
                   "were missing from the context: " + "; ".join(posted) + ". The sentence tells every system that "
                   "registered protocol outcomes do not count, so a baseline that retrieved only a trial's "
                   "registered outcomes now abstains instead of answering from them.")]
    return L


def limits(meta: dict[str, Any], summary: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    from trialgraph.graph_rag import ATTRIBUTES

    tg = [r for r in records if r["system"] == "trialgraph" and r.get("fact_table_trials")]
    per_trial = statistics.fmean(r["fact_table_tokens"] / r["fact_table_trials"] for r in tg) if tg else float("nan")
    fact = statistics.fmean(r["fact_table_tokens"] for r in tg) if tg else float("nan")
    L = ["", "## Limits of this comparison", "",
         ("- **How the outcome rule was chosen.** The benchmark's outcome designations come from posted-results "
          "outcome measures. We found this by computing the 11 tier_a designation-filter answers both ways "
          "(results: 11/11, registered protocol outcomes: 0/11; `docs/dataset_audit.md`). That check used ground "
          "truth. TrialGraph applies it as a filter (`OutcomeMeasure.source == results`); all systems get the "
          "same rule as a sentence in the shared system prompt."),
         ("- **Attribute selection matches question wording.** `graph_rag.select_attributes` picks fact-table "
          "fields with fixed keyword lists written for this ontology: "
          + "; ".join(f"{a}: {', '.join(w)}" for a, (w, _) in ATTRIBUTES.items())
          + ". Questions phrased with other words fall back to intervention types and outcome designations."),
         (f"- **The fact table lists every trial.** Mean fact table: {fact:.0f} tokens for "
          f"{meta.get('corpus_trials')} trials, about {per_trial:.0f} tokens per trial. It grows linearly with "
          "the number of trials (tier_b: 129). The graph does not yet pick the trials a question needs."),
         ]
    if "trialgraph" in summary and summary.get("hybrid", {}).get("latency_p50_ms"):
        ratio = summary["trialgraph"]["latency_p50_ms"] / summary["hybrid"]["latency_p50_ms"]
        L.append(f"- **TrialGraph is slower.** p50 latency is {ratio:.1f}x Baseline B's "
                 f"({summary['trialgraph']['latency_p50_ms']:.0f} ms vs {summary['hybrid']['latency_p50_ms']:.0f} ms); "
                 "`check_answerable` and 13 `neighbors` reads run before generation.")
    by_id: dict[str, dict[str, dict[str, Any]]] = {}
    for r in records:
        by_id.setdefault(r["id"], {})[r["system"]] = r
    wins = [(i, rs) for i, rs in by_id.items() if "trialgraph" in rs and not rs["trialgraph"]["correct"]
            and any(rs.get(s, {}).get("correct") for s in ("dense", "hybrid"))]
    L += ["", f"### Questions where Baseline A or B is right and TrialGraph is wrong ({len(wins)})", "",
          "| id | template | right | gold | TrialGraph answered |", "|---|---|---|---|---|"]
    for i, rs in sorted(wins, key=lambda x: (x[1]["trialgraph"]["qa_template"], x[0])):
        right = ", ".join(LABELS[s].split(":")[0] for s in ("dense", "hybrid") if rs.get(s, {}).get("correct"))
        pred = rs["trialgraph"]["predicted"].replace("|", "/")[:80]
        L.append(f"| `{i}` | {rs['trialgraph']['qa_template']} | {right} | {rs['trialgraph']['gold'][:40]} | {pred} |")
    return L


def _merged_index_rows(meta: dict[str, Any]) -> list[str]:
    """One-time indexing rows for systems added with --merge (kept out of their per-question cost)."""
    merged = meta.get("merged_systems") or {}
    rows = []
    if "sql" in merged:
        rows.append(f"| Text-to-SQL database (`{merged['sql'].get('database')}`) | $0: built from the CT.gov snapshots, "
                    "no LLM calls |")
    if "lightrag" in merged:
        idx = merged["lightrag"].get("index") or {}
        rows.append(f"| LightRAG index ({idx.get('lightrag_version')}, {idx.get('mode')} mode) | "
                    f"${idx.get('extract_cost_usd', 0):.2f} in extraction calls, {idx.get('index_seconds', 0):.0f} s, "
                    f"{idx.get('entities')} entities, {idx.get('relations')} relations, {idx.get('chunks')} chunks |")
    return rows


def _reads(systems: list[str]) -> list[str]:
    """What each system reads; every one starts from the same frozen CT.gov records."""
    md = [SHORT[s] for s in ("dense", "hybrid", "longctx", "lightrag") if s in systems]
    out = []
    if md:
        out.append(f"- {', '.join(md)} read the markdown `ingest.build_document` renders from the frozen CT.gov "
                   "records.")
    if "trialgraph" in systems:
        out.append("- TrialGraph reads the HydraDB graph `make ingest` builds from the same records (facts and "
                   "the same rendered passages).")
    if "sql" in systems:
        out.append("- The SQL agent reads SQLite tables `build_database` builds from the same frozen records.")
    return out


def _embedding_users(systems: list[str]) -> str:
    users = [SHORT[s] for s in ("dense", "hybrid", "lightrag") if s in systems]
    return " and ".join([", ".join(users[:-1]), users[-1]] if len(users) > 1 else users)


def write_markdown(path: Path, meta: dict[str, Any], summary: dict[str, Any],
                   records: list[dict[str, Any]] | None = None) -> None:
    records = records or []
    systems = [s for s in SYSTEMS if s in summary]
    qtypes = sorted({qt for s in systems for qt in summary[s]["by_question_type"]})
    L = [
        "# Evaluation summary",
        "",
        (f"Generated by `make eval` at {meta['generated_at']}. Split `{meta['split']}`, {meta['questions']} questions. "
        f"LLM `{meta['llm_model']}`, {_temperature(meta)}, one shared answer prompt. Every number below is in "
        "`reports/eval_results.json`."),
        "",
        "## Overall",
        "",
        ("| System | Accuracy | Correct | Abstained | Avg retrieved tokens | Citation grounding | Cost / question | "
        "p50 latency | p95 latency |"),
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in systems:
        r = summary[s]
        cost = "n/a" if r["cost_per_question_usd"] is None else f"${r['cost_per_question_usd']:.5f}"
        L.append(f"| {LABELS[s]} | {r['accuracy']:.1%} | {r['correct']}/{r['n']} | {r['abstained']} | "
                 f"{r['avg_retrieved_tokens']:.0f} | {_rate(r['citation_grounding_rate'])} | {cost} | "
                 f"{r['latency_p50_ms']:.0f} ms | {r['latency_p95_ms']:.0f} ms |")
    L += ["", "## Accuracy by question type", "",
          "| Question type | n | " + " | ".join(LABELS[s] for s in systems) + " |",
          "|---|---:|" + "---:|" * len(systems)]
    for qt in qtypes:
        n = summary[systems[0]]["by_question_type"].get(qt, {}).get("n", 0)
        cells = [f"{e['accuracy']:.1%}" if (e := _bt(summary, s, qt)) else "—" for s in systems]
        L.append(f"| {qt} | {n} | " + " | ".join(cells) + " |")
    if "longctx" in summary:
        c = summary["longctx"]
        c_cost = ("not priced (model missing from litellm's table)" if c["cost_per_question_usd"] is None
                  else f"${c['cost_per_question_usd']:.5f} per question")
        L += ["", (f"Reference C puts all {meta.get('corpus_trials')} protocol documents ({c['avg_retrieved_tokens']:.0f} "
                   "tokens) in every prompt. It is a ceiling for what the LLM can do with the whole corpus in view, "
                   "not a retrieval system: its prompt grows with the corpus. With prompt caching its query-time cost "
                   f"was {c_cost} (cache reads {c['cache_read_tokens']:,} tokens, "
                   f"cache writes {c['cache_write_tokens']:,} tokens, ${c['total_cost_usd']:.2f} for the run).")]
    competitors = [s for s in COMPETITORS if s in summary]
    L += ["", f"## Where each system wins ({', '.join(SHORT[s] for s in competitors)})", ""]
    if "trialgraph" in summary:
        for qt in qtypes:
            acc = {s: e["accuracy"] for s in competitors if (e := _bt(summary, s, qt))}
            best = max(acc.values())
            winners = [LABELS[s] for s in acc if acc[s] == best]
            L.append(f"- {qt}: {' and '.join(winners)} ({best:.1%})"
                     + (" (tie)" if len(winners) > 1 else ""))
    L += why_baselines_miss(summary, qtypes, records)
    L += limits(meta, summary, records)
    tg_tokens = summary.get("trialgraph", {}).get("avg_retrieved_tokens")
    hy_tokens = summary.get("hybrid", {}).get("avg_retrieved_tokens")
    L += ["", "## Fairness and method", "",
          *_reads(systems),
          ("- Tokens are counted with tiktoken `cl100k_base` over the full numbered context each system passes to "
          "the LLM."),
          f"- Baseline B token target: {meta.get('hybrid_target_tokens')} (TrialGraph's mean over questions that "
          "reached generation)."
          + (f" Measured: TrialGraph {tg_tokens:.0f}, Baseline B {hy_tokens:.0f} "
             f"({(hy_tokens / tg_tokens - 1):+.1%})." if tg_tokens and hy_tokens else ""),
          (f"- LLM prices: ${_price(meta, 'input')} / Mtok input, ${_price(meta, 'output')} / Mtok output "
           "(litellm's table; matches Anthropic's published pricing page on 2026-12-13)."),
          ("- Dense embeddings: local `BAAI/bge-small-en-v1.5` (fastembed), the only embedding model in the run, used "
           f"by {_embedding_users(systems)}. TrialGraph's PPR seeding uses synonym matching and makes no embedding "
           "call." + (" The SQL agent uses no embeddings." if "sql" in systems else "")
           + " Query-time cost is LLM tokens only."),
          *([("- LightRAG is not token-matched: its context size is set by its own retrieval, not by TrialGraph's "
             "mean. Its one-time indexing (LLM extraction calls) is reported separately below, not in its "
             "per-question cost.")] if "lightrag" in systems else []),
          ("- Citation grounding: share of non-abstained answers that cite at least one `[n]`, where every cited item "
          "exists and its text is verbatim lines of that trial's protocol (current record or a stored version)."),
          (f"- Questions ran with concurrency {meta['concurrency']}; latency is wall time per question and includes "
          "queueing at the shared HydraDB node."),
          "- Grading rules are in `src/trialgraph/grader.py`; an abstention counts as incorrect.",
          "",
          "## One-time indexing cost", "",
          "| Item | Value |", "|---|---|",
          "| Graph ingestion (`make ingest`) | $0 in LLM calls: facts come from structured CT.gov fields |",
          (f"| Vector index build | {meta.get('vector_index_seconds', float('nan')):.1f} s, {meta.get('vector_chunks')} "
          "chunks, $0 (local embeddings) |"),
          *_merged_index_rows(meta),
          ""]
    path.write_text("\n".join(L))


def write_charts(charts_dir: Path, summary: dict[str, Any]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    charts_dir.mkdir(parents=True, exist_ok=True)
    systems = [s for s in SYSTEMS if s in summary]
    qtypes = sorted({qt for s in systems for qt in summary[s]["by_question_type"]})
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.edgecolor": "#8a8a85", "axes.labelcolor": "#3d3d3a", "xtick.color": "#3d3d3a",
                         "ytick.color": "#3d3d3a"})

    fig, ax = plt.subplots(figsize=(10, 5), dpi=160)
    groups = ["Overall"] + qtypes
    width = 0.8 / len(systems)
    for i, s in enumerate(systems):
        vals = [summary[s]["accuracy"]] + [e["accuracy"] if (e := _bt(summary, s, qt)) else float("nan")
                                           for qt in qtypes]
        xs = [g + (i - (len(systems) - 1) / 2) * width for g in range(len(groups))]
        bars = ax.bar(xs, [v * 100 for v in vals], width * 0.92, color=COLORS[s], label=LABELS[s])
        for b, v in zip(bars, vals, strict=True):
            if math.isnan(v):
                continue
            ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 1, f"{v:.0%}", ha="center", va="bottom",
                    fontsize=7.5, color="#3d3d3a")
    ns = [summary[systems[0]]["n"]] + [max(e["n"] for s in systems if (e := _bt(summary, s, qt))) for qt in qtypes]
    ax.set_xticks(range(len(groups)), [f"{g.replace(' ', chr(10))}\n(n={n})" for g, n in zip(groups, ns, strict=True)])
    ax.set_ylabel("Accuracy (%)")
    ax.set_ylim(0, 110)
    ax.yaxis.grid(True, color="#e6e5e0", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=2)
    ax.set_title("Accuracy by question type", loc="left", color="#1f1f1d")
    fig.tight_layout()
    fig.savefig(charts_dir / "accuracy_by_type.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(7, 5), dpi=160)
    for s in systems:
        r = summary[s]
        ax.scatter(r["latency_p50_ms"], r["accuracy"] * 100, s=90, color=COLORS[s], edgecolor="white",
                   linewidth=2, label=LABELS[s], zorder=3)
        cost = "cost n/a" if r["cost_per_question_usd"] is None else f"${r['cost_per_question_usd']:.4f}/question"
        ax.annotate(f"{SHORT[s]}: {cost}", (r["latency_p50_ms"], r["accuracy"] * 100), textcoords="offset points",
                    xytext=(8, 6), fontsize=8, color="#3d3d3a")
    ax.set_xlabel("p50 latency per question (ms)")
    ax.set_ylabel("Accuracy (%)")
    ax.set_ylim(0, 105)
    ax.set_xlim(left=0, right=max(summary[s]["latency_p50_ms"] for s in systems) * 1.6)
    ax.grid(True, color="#e6e5e0", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, loc="center right", fontsize=8)
    ax.set_title("p50 latency vs accuracy (labels: query-time cost)", loc="left", color="#1f1f1d")
    fig.tight_layout()
    fig.savefig(charts_dir / "latency_vs_accuracy.png")
    plt.close(fig)


FINGERPRINT_SOURCES = ("llm.py", "graph_rag.py", "vector_rag.py", "ingest.py", "grader.py", "eval_runner.py")


def run_fingerprint(split: str, systems: list[str], model: str | None, temperature: float | None,
                    llm_source: str) -> str:
    """Hash of everything that shapes a run's prompts and verdicts.

    Covers the prompt template, the retrieval settings, the source of the modules that build prompts, retrieve
    and grade, the split, the systems, the model and temperature, and where LLM replies come from
    (``llm_source``: "api", or a cache or results file with its content hash). A checkpoint is reused only
    when this matches.
    """
    import hashlib

    from trialgraph import graph_rag, llm, vector_rag

    src_dir = Path(__file__).parent
    parts = {
        "system_prompt": llm.SYSTEM_PROMPT,
        "retrieval": [graph_rag.PPR_BUDGET_TOKENS, graph_rag.PPR_MAX_ITEMS, vector_rag.EMBED_MODEL,
                      vector_rag.CHUNK_TOKENS, vector_rag.DENSE_K, vector_rag.RRF_K],
        "sources": {n: hashlib.sha256((src_dir / n).read_bytes()).hexdigest() for n in FINGERPRINT_SOURCES},
        "split": split, "systems": sorted(systems), "model": model, "temperature": temperature,
        "llm_source": llm_source,
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def file_digest(path: str | Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class StaleCheckpoint(SystemExit):
    """A checkpoint written by a different code, prompt, data or config; resuming from it would be wrong."""


class Checkpoint:
    """Per-question results appended to a JSONL file, so an interrupted run resumes without redoing questions.

    The first line holds the run fingerprint. A checkpoint from another fingerprint is refused, never reused.
    Each later line holds one (system, question id) result. Failed questions are not written, so a resume
    retries them. The caller deletes the file when the run completes.
    """

    def __init__(self, path: Path, fingerprint: str) -> None:
        from trialgraph.models import Citation

        self.path = path
        self.fingerprint = fingerprint
        self.done: dict[tuple[str, str], dict[str, Any]] = {}
        if path.exists() and path.stat().st_size:
            lines = path.read_text().splitlines()
            head = json.loads(lines[0])
            if head.get("fingerprint") != fingerprint:
                raise StaleCheckpoint(
                    f"{path} was written by a different run (fingerprint {str(head.get('fingerprint'))[:12]}, "
                    f"this run {fingerprint[:12]}): the code, prompt, data or settings changed. "
                    f"Delete it to start fresh.")
            for line in lines[1:]:
                row = json.loads(line)
                res = row["result"]
                if "items" in res:
                    res["items"] = {int(k): Citation(**v) for k, v in res["items"].items()}
                self.done[(row["system"], row["id"])] = res
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"fingerprint": fingerprint}) + "\n")
        self.resumed = len(self.done)

    def finish(self) -> None:
        self.path.unlink(missing_ok=True)

    def wrap(self, system: str, fn):
        async def run(item: QAItem):
            hit = self.done.get((system, item.id))
            if hit is not None:
                return hit
            res = await fn(item)
            if isinstance(res, dict):
                out = {**res}
                if "items" in out:
                    out["items"] = {str(k): v.model_dump() for k, v in out["items"].items()}
                with self.path.open("a") as f:
                    f.write(json.dumps({"system": system, "id": item.id, "result": out}, default=str) + "\n")
            return res

        return run


async def _gather(items: list[QAItem], fn, concurrency: int) -> list[Any]:
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def one(item: QAItem):
        nonlocal done
        async with sem:
            try:
                res = await fn(item)
            except Exception as exc:  # noqa: BLE001 - one failed question must not stop the run
                res = exc
        done += 1
        if done % 25 == 0 or done == len(items):
            print(f"    {done}/{len(items)}", flush=True)
        return res

    return await asyncio.gather(*(one(i) for i in items))


async def ensure_graph(graph, settings: Settings, split: str) -> None:
    counts = (await graph.readiness()).counts
    if not counts.get("entities"):
        print(f"namespace {settings.namespace} is empty; ingesting {split}")
        from trialgraph.ingest import main as ingest_main

        await asyncio.to_thread(ingest_main, ["--split", split])


def render_only(settings: Settings) -> int:
    """Rewrite eval_summary.md and the charts from reports/eval_results.json; no graph or LLM calls."""
    data = json.loads((settings.reports_dir / "eval_results.json").read_text())
    write_markdown(settings.reports_dir / "eval_summary.md", data["meta"], data["summary"], data["records"])
    write_charts(settings.reports_dir / "charts", data["summary"])
    return 0


def stratified_sample(items: list[QAItem], n: int, seed: int) -> list[QAItem]:
    """`n` questions, allocated to each question_type in proportion (largest remainder), chosen with `seed`.

    Kept in file order, so a sample is reproducible from (n, seed) alone.
    """
    import random

    if n >= len(items):
        return list(items)
    groups: dict[str, list[QAItem]] = {}
    for it in items:
        groups.setdefault(it.question_type, []).append(it)
    quota = {qt: n * len(g) / len(items) for qt, g in groups.items()}
    take = {qt: int(q) for qt, q in quota.items()}
    for qt in sorted(quota, key=lambda q: (-(quota[q] - take[q]), q))[: n - sum(take.values())]:
        take[qt] += 1
    rng = random.Random(seed)
    chosen = {it.id for qt, g in sorted(groups.items()) for it in rng.sample(g, take[qt])}
    return [it for it in items if it.id in chosen]


def make_recorder(records: list[dict[str, Any]], llm: LLM | None, lines: dict[str, set[str]]):
    """`finish(item, system, result)`: grade one system's result and append its record.

    A result may carry `grounded` (None when the verbatim-text check does not apply, as for SQL rows) and
    `extra` (system-specific fields copied into the record).
    """

    def record(item: QAItem, system: str, **kw) -> dict[str, Any]:
        rec = {"id": item.id, "question": item.question, "question_type": item.question_type,
               "qa_template": item.qa_template, "gold": item.answer, "system": system, **kw}
        records.append(rec)
        return rec

    async def finish(item: QAItem, system: str, res, extra=None) -> None:
        if isinstance(res, Exception):
            record(item, system, reply="", predicted="", correct=False, kind="", abstained=False, grounded=False,
                   retrieved_tokens=0, latency_ms=0.0, cost_usd=None, judged_by_llm=False,
                   error=f"{type(res).__name__}: {res}")
            return
        g = await grade(item, res["reply"], judge=llm)
        cited = res["cited"]
        record(item, system, reply=res["reply"], predicted=final_answer(res["reply"]) if res["reply"] else "",
               correct=g.correct, kind=g.kind, grade_detail=g.detail, judged_by_llm=g.judged_by_llm,
               abstained=res["abstained"], abstain_reason=res.get("abstain_reason"),
               cited=cited, grounded=res["grounded"] if "grounded" in res else grounded(cited, res["items"], lines),
               retrieved_tokens=res["tokens"], latency_ms=res["latency_ms"], cost_usd=res["cost_usd"],
               input_tokens=res.get("input_tokens", 0), output_tokens=res.get("output_tokens", 0),
               cache_read_tokens=res.get("cache_read_tokens", 0), cache_write_tokens=res.get("cache_write_tokens", 0),
               trials_in_context=len({c.nct_id for c in res["items"].values() if c.nct_id}),
               **(extra or {}), **res.get("extra", {}))

    return finish


async def sql_system(settings: Settings, llm: LLM):
    """(per-question function, meta) for the Text-to-SQL agent."""
    from trialgraph.llm import cited_numbers
    from trialgraph.sql_agent import (
        CONTEXT_ROWS,
        CONTEXT_TOKEN_CAP,
        MAX_SQL_STEPS,
        QUERY_TIMEOUT_S,
        TABLES,
        SQLAgent,
        build_database,
    )

    db = build_database(settings)
    agent = SQLAgent(db, llm)

    async def fn(item: QAItem) -> dict[str, Any]:
        r = await agent.answer(item.question, item.possible_answers)
        cited = cited_numbers(r.answer)
        return {"reply": r.answer, "cited": cited, "items": r.items, "abstained": r.abstained,
                "tokens": r.retrieved_tokens, "latency_ms": r.latency_ms, "cost_usd": r.cost_usd,
                "input_tokens": r.input_tokens, "output_tokens": r.output_tokens, "grounded": None,
                "extra": {"sql_steps": r.sql_steps, "llm_calls": r.llm_calls, "sql_final_error": r.final_error,
                          "final_sql": r.final_sql, "sql_queries": r.queries, "sql_rows": r.result_rows,
                          "schema_tokens": r.schema_tokens, "sql_context": r.context_note,
                          "cited_rows_valid": bool(cited) and all(k in r.items for k in cited)}}

    return fn, {"database": db.name, "tables": list(TABLES), "max_sql_steps": MAX_SQL_STEPS,
                "query_timeout_s": QUERY_TIMEOUT_S, "context_row_cap": CONTEXT_ROWS,
                "context": f"every successful query's rows, oldest first, numbered across results; above "
                           f"{CONTEXT_TOKEN_CAP} tokens the oldest results are dropped first",
                "context_token_cap": CONTEXT_TOKEN_CAP,
                "leakage": "schema and prompts built from the CT.gov snapshots only; the dataset's sql_query, "
                           "sql_response, gold answers and questions are never read for them",
                "grounding": "n/a: context items are SQL result rows, not protocol text; cited_rows_valid_rate "
                             "reports whether every cited [n] is a row of the final result"}


async def lightrag_system(settings: Settings, llm: LLM):
    """(per-question function, meta) for LightRAG retrieval (mix mode) with the shared answer prompt.

    `LightRAGBaseline.open` loads the index from `$TRIALGRAPH_LIGHTRAG_DIR` (or `data/cache/lightrag`) and
    builds it only when absent. Its cost per question includes LightRAG's keyword-extraction call.
    """
    from trialgraph.lightrag_baseline import LightRAGBaseline
    from trialgraph.llm import cited_numbers

    base = await LightRAGBaseline.open(settings)

    async def fn(item: QAItem) -> dict[str, Any]:
        v = await base.answer(llm, item.question, item.possible_answers)
        return {"reply": v.answer, "cited": cited_numbers(v.answer), "items": v.items, "abstained": v.abstained,
                "tokens": v.retrieved_tokens, "latency_ms": v.latency_ms, "cost_usd": v.cost_usd,
                "input_tokens": v.input_tokens, "output_tokens": v.output_tokens}

    return fn, {"index": base.stats.as_dict(), "close": base.close,
                "grounding": "LightRAG entity and relation descriptions are LLM-written, so citing them fails the "
                             "verbatim check; cited raw chunks pass it",
                "token_matched": False}


MERGE_RUNNERS = {"sql": sql_system, "lightrag": lightrag_system}


class BudgetExceeded(RuntimeError):
    pass


def _budget_guard(fn, max_cost: float):
    """Wrap a per-question function: once the summed reported cost reaches `max_cost`, later questions do not
    start. Questions already running finish, so the overshoot is at most one batch of `--concurrency` calls."""
    if not max_cost:
        return fn
    spent = [0.0]

    async def guarded(item: QAItem):
        if spent[0] >= max_cost:
            raise BudgetExceeded(f"spend reached ${spent[0]:.2f}")
        res = await fn(item)
        cost = res.get("cost_usd") if isinstance(res, dict) else None
        if cost is not None and not math.isnan(cost):
            spent[0] += cost
        return res

    return guarded


async def run_merge(args: argparse.Namespace, settings: Settings, llm: LLM, items: list[QAItem],
                    lines: dict[str, set[str]]) -> int:
    """Run only `args.systems` (from MERGEABLE) and add them to the existing eval_results.json.

    Records and summary entries of every other system are copied unchanged; a re-merged system replaces its
    own earlier rows. Run details go under `meta.merged_systems.<system>`.
    """
    path = settings.reports_dir / "eval_results.json"
    if not path.is_file():
        raise SystemExit(f"{path} is missing; --merge adds systems to an existing make eval result")
    new_systems = [s for s in args.systems.split(",") if s]
    bad = [s for s in new_systems if s not in MERGEABLE]
    if bad or not new_systems:
        raise SystemExit(f"--merge runs only {', '.join(MERGEABLE)}; got {args.systems!r}")
    data = json.loads(path.read_text())
    records: list[dict[str, Any]] = []
    finish = make_recorder(records, llm, lines)
    merged = data["meta"].setdefault("merged_systems", {})
    for system in new_systems:
        start = time.perf_counter()
        fn, info = await MERGE_RUNNERS[system](settings, llm)
        close = info.pop("close", None)
        print(f"{LABELS[system]}: {len(items)} questions")
        guarded = _budget_guard(fn, getattr(args, "max_cost", 0.0))
        try:
            results = await _gather(items, guarded, args.concurrency)
        finally:
            if close is not None:
                await close()
        over = sum(isinstance(r, BudgetExceeded) for r in results)
        if over:
            spent = sum(c for r in results if isinstance(r, dict) and (c := r.get("cost_usd")) is not None
                        and not math.isnan(c))
            raise SystemExit(f"{system}: stopped at the --max-cost limit (${args.max_cost:.2f}) after spending "
                             f"${spent:.2f}; {over} questions not run; eval_results.json not changed")
        for item, res in zip(items, results, strict=True):
            await finish(item, system, res)
        merged[system] = {
            **info,
            "questions": len(items),
            "sample": getattr(args, "sample_note", None),
            "run_seconds": round(time.perf_counter() - start, 1),
            "llm_model": llm.model,
            "llm_temperature": getattr(llm, "temperature", None),
            "llm_price_per_mtok_usd": llm_prices(llm.model),
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    data["records"] = [r for r in data["records"] if r["system"] not in new_systems] + records
    data["summary"] = {k: v for k, v in data["summary"].items() if k not in new_systems} | summarize(records)
    path.write_text(json.dumps(data, indent=2, default=str) + "\n")
    write_markdown(settings.reports_dir / "eval_summary.md", data["meta"], data["summary"], data["records"])
    write_charts(settings.reports_dir / "charts", data["summary"])
    for s in new_systems:
        r = data["summary"][s]
        print(f"{LABELS[s]}: accuracy {r['accuracy']:.1%}, tokens {r['avg_retrieved_tokens']:.0f}, "
              f"p50 {r['latency_p50_ms']:.0f} ms, cost ${r['total_cost_usd']:.2f}")
    return 0


async def run(args: argparse.Namespace) -> int:
    from trialgraph.graph_rag import TrialGraphQA
    from trialgraph.ingest import open_graph
    from trialgraph.vector_rag import VectorIndex, answer_with, corpus_documents, fastembed_embedder

    settings = Settings.from_env()
    if args.render_only:
        return render_only(settings)
    llm: LLM | None = None
    if args.record_cache or args.llm_cache:
        from trialgraph.llm_cache import CachedLLM, RecordingLLM, load_cache

        llm = (RecordingLLM(json.loads(Path(args.record_cache).read_text())) if args.record_cache
               else CachedLLM(load_cache(Path(args.llm_cache))))
    elif not args.retrieval_only:
        from trialgraph.llm import LiteLLM

        llm = LiteLLM(settings)
        if llm.temperature != 0.0 and not args.allow_default_temperature:
            raise SystemExit(
                f"{llm.model} does not accept temperature 0, so this would not be the official run. "
                "Set LLM_MODEL to a model that accepts it (claude-sonnet-4-6) or pass --allow-default-temperature."
            )
    items: list[QAItem] = []
    for split in args.split.split(","):
        items.extend(load_qa(split, settings))
    if args.limit:
        items = items[: args.limit]
    if getattr(args, "sample", 0):
        if not args.merge:
            raise SystemExit("--sample applies to --merge runs only; the published systems run on every question")
        items = stratified_sample(items, args.sample, args.seed)
        args.sample_note = {"n": len(items), "seed": args.seed, "method": "stratified by question_type"}
    nct_ids = sorted(p.stem for p in (settings.data_dir / "ctgov" / "snapshots").glob("NCT*.json"))
    lines = protocol_lines(settings, nct_ids)
    if args.merge:
        assert llm is not None
        return await run_merge(args, settings, llm, items, lines)
    records: list[dict[str, Any]] = []

    finish = make_recorder(records, llm, lines)

    from trialgraph.llm import cited_numbers

    meta: dict[str, Any] = {"split": args.split, "questions": len(items), "concurrency": args.concurrency,
                            "llm_model": llm.model if llm else None,
                            "llm_temperature": getattr(llm, "temperature", None) if llm else None,
                            "llm_price_per_mtok_usd": llm_prices(llm.model) if llm else None,
                            "embedding_model": embedding_info(),
                            "selfgraph_seeds": "synonyms (no embedder configured; PPR seeding makes no embedding call)",
                            "generated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    systems = [s for s in args.systems.split(",") if s]
    llm_source = (f"record:{file_digest(args.record_cache)}" if args.record_cache
                  else f"cache:{file_digest(args.llm_cache)}" if args.llm_cache else "api")
    fingerprint = run_fingerprint(args.split, systems, meta["llm_model"], meta["llm_temperature"], llm_source)
    meta["run_fingerprint"] = fingerprint
    meta["llm_source"] = llm_source.split(":", 1)[0]
    meta["llm_source_file"] = args.record_cache or args.llm_cache
    if hasattr(llm, "bind_partial"):
        llm.bind_partial(Path(args.cache_out + ".partial.jsonl"), fingerprint)

    # TrialGraph first: Baseline B needs its mean token count.
    tg_tokens: list[int] = []
    async with open_graph(settings) as graph:
        await ensure_graph(graph, settings, args.split.split(",")[0])
        qa = TrialGraphQA(graph, llm)
        if not args.no_graph_cache:
            from trialgraph.graph_cache import VersionedCache

            # The same read cache the API uses, warmed once before timing (like the vector index build).
            qa.cache = VersionedCache(graph)
            qa.cache.listeners.append(qa.forget_corpus)
            warm_start = time.perf_counter()
            await qa.warm()
            meta["graph_cache_warm_seconds"] = time.perf_counter() - warm_start
        meta["graph_cache"] = not args.no_graph_cache
        if hasattr(llm, "system_name"):
            llm.system_name = "trialgraph"
        print(f"TrialGraph: {len(items)} questions")

        async def tg(item: QAItem):
            if args.retrieval_only:
                start = time.perf_counter()
                reason, rep = await qa.gate(item.question, None)
                if reason:
                    return {"tokens": 0, "latency_ms": (time.perf_counter() - start) * 1000, "gated": True}
                ctx, _, _ = await qa.build_context(item.question, None,
                                                   {m for t in rep.terms if t.status == "type" for m in t.matches})
                from trialgraph.llm import count_tokens

                return {"tokens": count_tokens(ctx), "latency_ms": (time.perf_counter() - start) * 1000,
                        "gated": False}
            r = await qa.run(item.question, options=item.possible_answers)
            return {"reply": r.raw_reply, "cited": cited_numbers(r.raw_reply) if r.raw_reply else [],
                    "items": r.items, "abstained": r.answer.abstained, "abstain_reason": r.answer.abstain_reason,
                    "tokens": r.answer.retrieved_tokens, "latency_ms": r.answer.latency_ms,
                    "cost_usd": r.answer.cost_usd if r.raw_reply else 0.0, "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens, "verdict": r.verdict, "gated": not r.raw_reply,
                    "fact_table_tokens": r.fact_table_tokens, "fact_table_trials": r.fact_table_trials}

        ck = Checkpoint(Path(args.checkpoint), fingerprint) if args.checkpoint else None
        if ck and ck.done:
            print(f"Resuming: {len(ck.done)} question results already in {args.checkpoint}")
        tg_results = await _gather(items, ck.wrap("trialgraph", tg) if ck else tg, args.concurrency)
    for item, res in zip(items, tg_results, strict=True):
        if not isinstance(res, Exception) and not res.get("gated"):
            tg_tokens.append(res["tokens"])
    if args.hybrid_target:
        target = args.hybrid_target
    else:
        target = round(statistics.fmean(tg_tokens)) if tg_tokens else args.default_target
    meta["hybrid_target_tokens"] = target

    print("Building vector index")
    embed_docs, embed_query = fastembed_embedder()
    index = VectorIndex.from_documents(corpus_documents(settings, nct_ids), embed_docs, embed_query)
    meta["vector_index_seconds"] = index.index_seconds
    meta["vector_chunks"] = len(index.chunks)
    full_corpus = index.retrieve_all()
    meta["corpus_trials"] = len(nct_ids)
    meta["corpus_context_tokens"] = full_corpus.tokens

    async def vector(item: QAItem, system: str):
        if system == "dense":
            retr = index.retrieve_dense(item.question)
        elif system == "hybrid":
            retr = index.retrieve_hybrid(item.question, target)
        else:
            retr = full_corpus
        if args.retrieval_only:
            return {"tokens": retr.tokens, "latency_ms": retr.retrieval_ms}
        assert llm is not None
        v = await answer_with(llm, retr, item.question, item.possible_answers, cache_context=system == "longctx")
        return {"reply": v.answer, "cited": cited_numbers(v.answer), "items": v.items, "abstained": v.abstained,
                "tokens": v.retrieved_tokens, "latency_ms": v.latency_ms, "cost_usd": v.cost_usd,
                "input_tokens": v.input_tokens, "output_tokens": v.output_tokens,
                "cache_read_tokens": v.cache_read_tokens, "cache_write_tokens": v.cache_write_tokens}

    results = {"trialgraph": tg_results}
    for system in ("dense", "hybrid", "longctx"):
        if system not in systems:
            continue
        print(f"{LABELS[system]}: {len(items)} questions")
        if hasattr(llm, "system_name"):
            llm.system_name = system
        if system == "longctx" and items and not args.retrieval_only:
            # One call first writes the cached corpus prefix; the rest read it.
            fn = (lambda it: vector(it, "longctx"))
            fn = ck.wrap("longctx", fn) if ck else fn
            first = await _gather(items[:1], fn, 1)
            results[system] = first + await _gather(items[1:], fn, args.concurrency)
        else:
            fn = (lambda it, s=system: vector(it, s))
            results[system] = await _gather(items, ck.wrap(system, fn) if ck else fn, args.concurrency)

    if args.retrieval_only:
        for system, res in results.items():
            ok = [r for r in res if not isinstance(r, Exception)]
            lat = [r["latency_ms"] for r in ok]
            toks = [r["tokens"] for r in ok if not r.get("gated")]
            print(f"{system:10s} questions={len(res)} errors={len(res) - len(ok)} "
                  f"gated={sum(bool(r.get('gated')) for r in ok)} mean_tokens={statistics.fmean(toks):.1f} "
                  f"retrieval_p50_ms={_pct(lat, .5):.0f} p95_ms={_pct(lat, .95):.0f}")
        print(f"hybrid target tokens: {target}")
        return 0

    for system in SYSTEMS:
        if system not in results or (system != "trialgraph" and system not in systems):
            continue
        for item, res in zip(items, results[system], strict=True):
            extra = ({"gate_verdict": res.get("verdict"), "fact_table_tokens": res.get("fact_table_tokens", 0),
                      "fact_table_trials": res.get("fact_table_trials", 0)}
                     if system == "trialgraph" and isinstance(res, dict) else None)
            await finish(item, system, res, extra)

    meta["resumed_from_checkpoint"] = ck.resumed if args.checkpoint and ck else 0
    summary = summarize(records)
    reports = settings.reports_dir
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "eval_results.json").write_text(
        json.dumps({"meta": meta, "summary": summary, "records": records}, indent=2, default=str) + "\n")
    write_markdown(reports / "eval_summary.md", meta, summary, records)
    write_charts(reports / "charts", summary)
    if args.record_cache:
        from trialgraph.llm_cache import save_cache

        save_cache(Path(args.cache_out), {"model": llm.model, "temperature": llm.temperature,
                                          "built_from": "reports/eval_results.json", "entries": llm.entries})
        print(f"LLM cache: {len(llm.entries)} prompts written to {args.cache_out}; "
              f"{len(llm.unmatched)} prompts had no published reply")
        llm.finish()
    if args.checkpoint and ck:
        ck.finish()
    for s, r in summary.items():
        print(f"{LABELS[s]}: accuracy {r['accuracy']:.1%}, tokens {r['avg_retrieved_tokens']:.0f}, "
              f"p50 {r['latency_p50_ms']:.0f} ms")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--split", default="tier_a")
    p.add_argument("--limit", type=int, default=0, help="first N questions only (smoke runs)")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--systems", default="dense,hybrid,trialgraph,longctx")
    p.add_argument("--retrieval-only", action="store_true", help="no LLM calls; print token/latency figures")
    p.add_argument("--allow-default-temperature", action="store_true",
                   help="run with a model that rejects temperature 0 (not an official run)")
    p.add_argument("--merge", action="store_true",
                   help="run only --systems (sql, lightrag) and add them to the existing eval_results.json")
    p.add_argument("--max-cost", type=float, default=0.0,
                   help="with --merge: stop (and write nothing) once the run's summed cost reaches this many USD")
    p.add_argument("--sample", type=int, default=0,
                   help="with --merge: a seeded, stratified sample of N questions (for systems over budget)")
    p.add_argument("--seed", type=int, default=13)
    p.add_argument("--render-only", action="store_true",
                   help="rebuild eval_summary.md and charts from the existing eval_results.json")
    p.add_argument("--record-cache", metavar="RESULTS_JSON",
                   help="build an LLM cache: answer each prompt with the published reply from this results file")
    p.add_argument("--cache-out", default="data/llm_cache/tier_a.json.gz", help="where --record-cache writes")
    p.add_argument("--llm-cache", metavar="CACHE_GZ",
                   help="replay LLM calls from this cache; a cache miss fails instead of calling the API")
    p.add_argument("--checkpoint", metavar="JSONL",
                   help="append each question's result here and skip questions already in it (resume)")
    p.add_argument("--default-target", type=int, default=1500, help="Baseline B target if TrialGraph gave none")
    p.add_argument("--hybrid-target", type=int, default=0,
                   help="fixed Baseline B token target instead of TrialGraph's mean over this run; a --limit replay "
                        "needs the published target (meta.hybrid_target_tokens) to rebuild the published contexts")
    p.add_argument("--no-graph-cache", action="store_true",
                   help="answer TrialGraph questions without the read cache (the pre-cache timing)")
    return asyncio.run(run(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
