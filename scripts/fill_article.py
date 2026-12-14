"""Fill docs/x_article.template.md from reports/eval_results.json and check every number.

The script writes docs/x_article.md. It exits non-zero when a placeholder has no mapping, when a mapped
key is missing from the results, when any {{...}} is left, or when a number in the article (or in the
README's "## Results" section) cannot be traced to eval_results.json.

Usage:
    python scripts/fill_article.py            # fill the article; fail on untraceable article numbers,
                                              # warn on stale README cells and fixed sentences
    python scripts/fill_article.py --check    # check only; fail on any mismatch (committed results)
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LEADING_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*", re.DOTALL)  # template note, kept out of the output
PLACEHOLDER = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")

SYSTEMS = {"a": "dense", "b": "hybrid", "tg": "trialgraph", "c": "longctx", "sql": "sql", "lr": "lightrag"}
QUESTION_TYPES = {
    "cross": "Cross-Comparison",
    "synth": "Evidence Synthesis",
    "subset": "Subset Reasoning",
    "multihop": "Multi-Hop Reasoning",
}
TRACE_ID = "653d8a1dc9af87b2"
# The later, disclosed rerun (W3.4) lives in its own files; the published eval_results.json is not changed by it.
V2_RESULTS = ROOT / "reports/eval_v2_results.json"
V2_COMPARE = ROOT / "reports/eval_v2_compare.json"
POSTED_RE = re.compile(r"posted|results section", re.IGNORECASE)  # same rule as eval_runner.py

# Numbers that are part of a system's name, not a measurement. Each one names where it is set.
LABEL_NUMBERS = {"10": "Baseline A retrieves the top 10 chunks (its label in eval_results.json's summary)"}


def _pct(v: Any) -> str:
    return f"{float(v) * 100:.1f}%"


def _usd(v: Any) -> str:
    return f"${float(v):.5f}"


def _ms(v: Any) -> str:
    return f"{float(v):.0f} ms"


def _int(v: Any) -> str:
    return f"{round(float(v))}"


def _x(v: Any) -> str:
    return f"{float(v):.1f}x"


def _str(v: Any) -> str:
    return str(v)


def derived(results: dict[str, Any]) -> dict[str, Any]:
    """Values computed from eval_results.json records with the same rules eval_runner.py uses."""
    s, records = results["summary"], results.get("records", [])
    out: dict[str, Any] = {
        "p50_ratio_tg_b": s["trialgraph"]["latency_p50_ms"] / s["hybrid"]["latency_p50_ms"],
        "tokens_ratio_c_tg": s["longctx"]["avg_retrieved_tokens"] / s["trialgraph"]["avg_retrieved_tokens"],
    }
    tg = [r for r in records if r["system"] == "trialgraph" and r.get("fact_table_trials")]
    if tg:
        out["fact_table_tokens"] = statistics.fmean(r["fact_table_tokens"] for r in tg)
        out["fact_tokens_per_trial"] = statistics.fmean(r["fact_table_tokens"] / r["fact_table_trials"] for r in tg)
    for short, key in (("a", "dense"), ("b", "hybrid")):
        ab = [r for r in records if r["system"] == key and r["abstained"]]
        out[f"posted_abstain_{short}"] = sum(bool(POSTED_RE.search(r["reply"])) for r in ab)
    by_id: dict[str, dict[str, Any]] = {}
    for r in records:
        by_id.setdefault(r["id"], {})[r["system"]] = r
    out["baseline_right_tg_wrong"] = sum(
        1 for rs in by_id.values()
        if "trialgraph" in rs and not rs["trialgraph"]["correct"]
        and any(rs.get(k, {}).get("correct") for k in ("dense", "hybrid"))
    )
    trace = by_id.get(TRACE_ID, {})
    for short, key in (("b", "hybrid"), ("tg", "trialgraph"), ("c", "longctx")):
        r = trace.get(key)
        if r is None:
            continue
        out[f"trace_{short}"] = r
        out[f"trace_trials_{short}"] = r["trials_in_context"]
        out[f"trace_tokens_{short}"] = r["retrieved_tokens"]
        out[f"trace_cited_{short}"] = len(r["cited"])
        out[f"trace_answer_{short}"] = r["predicted"]
        out[f"trace_reply_{short}"] = r["reply"].strip()
    if "trialgraph" in trace:
        out["trace_question"] = trace["trialgraph"]["question"]
        out["trace_gold"] = trace["trialgraph"]["gold"]
    return out


def load_v2() -> dict[str, Any]:
    """The v2 rerun's results and dev/test comparison, plus counts derived from its records; {} if absent."""
    if not (V2_RESULTS.exists() and V2_COMPARE.exists()):
        return {}
    res, cmp_ = json.loads(V2_RESULTS.read_text()), json.loads(V2_COMPARE.read_text())
    routed = [r for r in res["records"] if str(r.get("route", "")).startswith("aggregate")]
    rest = [r for r in res["records"] if not str(r.get("route", "")).startswith("aggregate")]
    answered = [r for r in rest if not r["abstained"]]
    flips = cmp_["flips_vs_published_trialgraph"]
    derived_v2 = {
        "routed": len(routed),
        "unrouted_answered": len(answered),
        "unrouted_grounded": sum(1 for r in answered if r.get("grounded")),
        **{f"{half}_{d}": len(flips[half][d]) for half in flips for d in ("wrong_to_right", "right_to_wrong")},
    }
    return {"results": res, "compare": cmp_, "derived": derived_v2}


def recomputed_halves(results: dict[str, Any], v2: dict[str, Any]):
    """(split ids, records by system and id, {system: {half: (correct, n)}}) recomputed from the records."""
    split = {n: json.loads((ROOT / "reports/split" / f"{n}.json").read_text())["ids"] for n in ("dev", "test")}
    split["full"] = split["dev"] + split["test"]
    by = {s: {r["id"]: r for r in results["records"] if r["system"] == s} for s in ("trialgraph", "sql")}
    by["trialgraph_v2"] = {r["id"]: r for r in v2["results"]["records"]}
    table = {}
    for system, recs in by.items():
        table[system] = {}
        for half, ids in split.items():
            got = [recs[i]["correct"] for i in ids if i in recs]
            table[system][half] = (sum(got), len(got))
    return split, by, table


def stale_v2_compare(results: dict[str, Any], v2: dict[str, Any]) -> list[str]:
    """Recompute eval_v2_compare.json from the records, the way scripts/eval_v2.py compare does.

    The compare file is a snapshot: it holds published TrialGraph and SQL figures copied from eval_results.json
    when it was written, and the number check accepts them. If eval_results.json changes later, these
    messages fail --check instead of letting the snapshot vouch for stale numbers.
    """
    split, by, table = recomputed_halves(results, v2)
    bad = []
    for system, halves in table.items():
        for half, (ok, n) in halves.items():
            want = v2["compare"]["accuracy"].get(system, {}).get(half, {})
            if (want.get("correct"), want.get("n"), want.get("accuracy")) != (ok, n, round(100 * ok / n, 1) if n else None):
                bad.append(f"eval_v2_compare.json {system} {half} is stale: records give {ok}/{n}, file has "
                           f"{want.get('correct')}/{want.get('n')}; rerun scripts/eval_v2.py compare")
    v1, v2r = by["trialgraph"], by["trialgraph_v2"]
    for half, ids in split.items():
        for d, test in (("wrong_to_right", lambda a, b: not a and b), ("right_to_wrong", lambda a, b: a and not b)):
            ids_now = sorted(i for i in ids if i in v2r and i in v1 and test(v1[i]["correct"], v2r[i]["correct"]))
            if ids_now != v2["compare"]["flips_vs_published_trialgraph"][half][d]:
                bad.append(f"eval_v2_compare.json flips {half} {d} are stale; rerun scripts/eval_v2.py compare")
    return bad


def build_mapping() -> dict[str, tuple[str, Any]]:
    """Placeholder name -> (dotted path into eval_results.json, or 'derived.<name>', and a formatter)."""
    m: dict[str, tuple[str, Any]] = {
        "split": ("meta.split", _str),
        "n_questions": ("meta.questions", _int),
        "n_trials": ("meta.corpus_trials", _int),
        "llm_model": ("meta.llm_model", _str),
        "llm_temperature": ("meta.llm_temperature", _str),
        "embedding_model": ("meta.embedding_model.name", _str),
        "token_target": ("meta.hybrid_target_tokens", _int),
        "corpus_tokens": ("meta.corpus_context_tokens", _int),
        "vector_index_seconds": ("meta.vector_index_seconds", lambda v: f"{float(v):.1f} s"),
        "vector_chunks": ("meta.vector_chunks", _int),
        "price_in": ("meta.llm_price_per_mtok_usd.input", lambda v: f"${float(v):g}"),
        "price_out": ("meta.llm_price_per_mtok_usd.output", lambda v: f"${float(v):g}"),
        "p50_ratio_tg_b": ("derived.p50_ratio_tg_b", _x),
        "tokens_ratio_c_tg": ("derived.tokens_ratio_c_tg", _x),
        "fact_table_tokens": ("derived.fact_table_tokens", _int),
        "fact_tokens_per_trial": ("derived.fact_tokens_per_trial", _int),
        "posted_abstain_a": ("derived.posted_abstain_a", _int),
        "posted_abstain_b": ("derived.posted_abstain_b", _int),
        "baseline_right_tg_wrong": ("derived.baseline_right_tg_wrong", _int),
        "trace_question": ("derived.trace_question", _str),
        "trace_gold": ("derived.trace_gold", _str),
        "lr_extract_calls": ("meta.merged_systems.lightrag.index.extract_calls", _int),
        "lr_extract_cost": ("meta.merged_systems.lightrag.index.extract_cost_usd", lambda v: f"${float(v):.2f}"),
        "lr_entities": ("meta.merged_systems.lightrag.index.entities", _int),
        "lr_relations": ("meta.merged_systems.lightrag.index.relations", _int),
    }
    for short in ("b", "tg", "c"):
        for field, fmt in (("trials", _int), ("tokens", _int), ("cited", _int), ("answer", _str), ("reply", _str)):
            m[f"trace_{field}_{short}"] = (f"derived.trace_{field}_{short}", fmt)
    for short, key in SYSTEMS.items():
        base = f"summary.{key}"
        m[f"acc_{short}"] = (f"{base}.accuracy", _pct)
        m[f"correct_{short}"] = (f"{base}.correct", _int)
        m[f"abstain_{short}"] = (f"{base}.abstained", _int)
        m[f"tokens_{short}"] = (f"{base}.avg_retrieved_tokens", _int)
        m[f"grounding_{short}"] = (f"{base}.citation_grounding_rate", _pct)
        m[f"cost_{short}"] = (f"{base}.cost_per_question_usd", _usd)
        m[f"total_cost_{short}"] = (f"{base}.total_cost_usd", lambda v: f"${float(v):.2f}")
        m[f"p50_{short}"] = (f"{base}.latency_p50_ms", _ms)
        m[f"p95_{short}"] = (f"{base}.latency_p95_ms", _ms)
        m[f"trials_{short}"] = (f"{base}.mean_trials_in_context", lambda v: f"{float(v):.1f}")
        for qshort, qtype in QUESTION_TYPES.items():
            m[f"acc_{short}_{qshort}"] = (f"{base}.by_question_type.{qtype}.accuracy", _pct)
            m[f"abstain_{short}_{qshort}"] = (f"{base}.by_question_type.{qtype}.abstained", _int)
    for qshort, qtype in QUESTION_TYPES.items():
        m[f"n_{qshort}"] = (f"summary.trialgraph.by_question_type.{qtype}.n", _int)
    v2s = "v2.results.summary.trialgraph_v2"
    m.update({
        "v2_acc": (f"{v2s}.accuracy", _pct), "v2_correct": (f"{v2s}.correct", _int),
        "v2_abstain": (f"{v2s}.abstained", _int), "v2_tokens": (f"{v2s}.avg_retrieved_tokens", _int),
        "v2_grounding": (f"{v2s}.citation_grounding_rate", _pct), "v2_cost": (f"{v2s}.cost_per_question_usd", _usd),
        "v2_total_cost": (f"{v2s}.total_cost_usd", lambda v: f"${float(v):.2f}"),
        "v2_p50": (f"{v2s}.latency_p50_ms", _ms), "v2_p95": (f"{v2s}.latency_p95_ms", _ms),
        "v2_namespace": ("v2.results.meta.namespace", _str),
        "v2_routed": ("v2.derived.routed", _int), "v2_unrouted_answered": ("v2.derived.unrouted_answered", _int),
        "v2_unrouted_grounded": ("v2.derived.unrouted_grounded", _int),
        "v2_flips_up": ("v2.derived.full_wrong_to_right", _int), "v2_flips_down": ("v2.derived.full_right_to_wrong", _int),
        "v2_test_flips_up": ("v2.derived.test_wrong_to_right", _int),
        "v2_test_flips_down": ("v2.derived.test_right_to_wrong", _int),
    })
    for half in ("dev", "test", "full"):
        for sysk, short in (("trialgraph_v2", "v2"), ("trialgraph", "tg"), ("sql", "sql")):
            base = f"v2.halves.{sysk}.{half}"  # recomputed from the records (load_v2 + recomputed_halves)
            m[f"{short}_{half}_acc"] = (f"{base}.accuracy", _pct)
            m[f"{short}_{half}_correct"] = (f"{base}.correct", _int)
            m[f"{short}_{half}_n"] = (f"{base}.n", _int)
    return m


def check_claims(results: dict[str, Any]) -> list[str]:
    """Fixed sentences in the template that depend on the data. Return one message per claim that no longer holds."""
    s, d = results["summary"], derived(results)
    bad = []
    tg, c = s["trialgraph"]["by_question_type"], s["longctx"]["by_question_type"]
    c_wins = [q for q in tg if c[q]["accuracy"] > tg[q]["accuracy"]]
    if c_wins != ["Evidence Synthesis"]:
        bad.append(f"'Evidence Synthesis is the one category Reference C wins' is false: C wins {c_wins}")
    if "sql" in s and "lightrag" in s:
        acc = {k: v["accuracy"] for k, v in s.items()}
        order = sorted(acc, key=acc.get, reverse=True)
        if order[:4] != ["sql", "trialgraph", "longctx", "lightrag"]:
            bad.append(f"'SQL agent, TrialGraph, Reference C, LightRAG' order is false: {order}")
        sq = s["sql"]["by_question_type"]
        if not (sq["Evidence Synthesis"]["accuracy"] > tg["Evidence Synthesis"]["accuracy"]
                and tg["Cross-Comparison"]["accuracy"] > sq["Cross-Comparison"]["accuracy"]
                and all(sq[q]["accuracy"] == tg[q]["accuracy"] for q in ("Multi-Hop Reasoning", "Subset Reasoning"))):
            bad.append("'SQL wins Evidence Synthesis, ties Multi-Hop and Subset, TrialGraph leads Cross-Comparison' "
                       "no longer holds")
        v2 = load_v2()
        if v2:
            bad += stale_v2_compare(results, v2)
            a = v2["compare"]["accuracy"]
            if not (a["trialgraph_v2"]["test"]["accuracy"] > a["sql"]["test"]["accuracy"]
                    and a["trialgraph_v2"]["full"]["accuracy"] > a["sql"]["full"]["accuracy"]):
                bad.append("'trialgraph_v2 scores above the SQL agent on the test half and the full set' is false")
        if max(v["latency_p50_ms"] for v in s.values()) != s["trialgraph"]["latency_p50_ms"]:
            bad.append("'TrialGraph is the slowest system' is false")
    by_id: dict[str, dict[str, Any]] = {}
    for r in results["records"]:
        by_id.setdefault(r["id"], {})[r["system"]] = r
    losses = [rs["trialgraph"] for rs in by_id.values() if "trialgraph" in rs and not rs["trialgraph"]["correct"]
              and any(rs.get(k, {}).get("correct") for k in ("dense", "hybrid"))]
    ranking = [r for r in losses if "ranking" in r["qa_template"] and r["gold"] == "Secondary"
               and "PRIMARY" in r["predicted"].upper()]
    if not losses or len(ranking) * 2 <= len(losses):
        bad.append(f"'Most are ranking questions ... answered Primary' is false: {len(ranking)} of {len(losses)}")
    if not (d.get("trace_answer_b") == "OTHER" and d.get("trace_answer_tg") == "DRUG, OTHER"
            and d.get("trace_answer_c") == "DRUG, BEHAVIORAL" and "NCT06127823" in d.get("trace_reply_c", "")
            and "NCT02059408" not in d.get("trace_reply_c", "").split('**Trials with "Primary"')[0]
            and '**Trials with "Primary"' in d.get("trace_reply_c", "")):
        bad.append(f"trace {TRACE_ID} narrative no longer matches the records")
    return bad


def lookup(data: Any, path: str) -> Any:
    """Follow a dotted path; raise KeyError when a segment is missing or the value is null."""
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(path)
        cur = cur[part]
    if cur is None:
        raise KeyError(path)
    return cur


def fill(template: str, results: dict[str, Any]) -> str:
    """Replace every placeholder; raise ValueError listing every one that cannot be filled."""
    mapping = build_mapping()
    try:
        v2 = load_v2()
        if v2:
            v2 = {**v2, "halves": {s: {h: {"correct": ok, "n": n, "accuracy": ok / n if n else None}
                                       for h, (ok, n) in hv.items()}
                                   for s, hv in recomputed_halves(results, v2)[2].items()}}
        data = {**results, "derived": derived(results), "v2": v2}
    except KeyError as exc:
        raise ValueError(f"eval_results.json is missing {exc} needed for derived values") from None
    errors: list[str] = []

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in mapping:
            errors.append(f"{name}: no mapping in fill_article.py")
            return match.group(0)
        path, fmt = mapping[name]
        try:
            return fmt(lookup(data, path))
        except KeyError:
            errors.append(f"{name}: eval_results.json has no value at '{path}'")
        except (TypeError, ValueError) as exc:
            errors.append(f"{name}: value at '{path}' is not usable ({exc})")
        return match.group(0)

    out = PLACEHOLDER.sub(sub, LEADING_COMMENT.sub("", template, count=1))
    if errors:
        raise ValueError("unfilled placeholders:\n  " + "\n  ".join(sorted(set(errors))))
    if "{{" in out or "}}" in out:
        raise ValueError("output still contains '{{' or '}}'")
    return out


def _numeric_leaves(x: Any, skip: tuple[str, ...] = ("records",)) -> list[float]:
    out: list[float] = []
    if isinstance(x, bool):
        return out
    if isinstance(x, (int, float)):
        return [float(x)]
    if isinstance(x, dict):
        for k, v in x.items():
            if k not in skip:
                out += _numeric_leaves(v, skip)
    if isinstance(x, list):
        for v in x:
            out += _numeric_leaves(v, skip)
    return out


def allowed_values(results: dict[str, Any]) -> list[float]:
    """Every number a document may quote: meta and summary values, plus the derived values."""
    vals = _numeric_leaves({k: v for k, v in results.items() if k != "records"})
    v2 = load_v2()
    if v2:
        vals += _numeric_leaves({k: v for k, v in v2["results"].items() if k != "records"})
        # Half-split figures are recomputed from the records, never taken from the compare snapshot; accuracies
        # are fractions (0.960), like every other accuracy, so '96.0%' matches and '166%' does not.
        for halves in recomputed_halves(results, v2)[2].values():
            for ok, n in halves.values():
                vals += [float(ok), float(n)] + ([ok / n] if n else [])
        vals += _numeric_leaves(v2["derived"])
    for v in derived(results).values():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            vals.append(float(v))
    return vals


_STRIP = [
    re.compile(r"<!--.*?-->", re.DOTALL),  # HTML comments
    re.compile(r"```.*?```", re.DOTALL),  # fenced blocks: quoted model replies, commands
    re.compile(r"`[^`\n]*`"),  # inline code: ids, file names, keys
    re.compile(r"\]\([^)]*\)"),  # link targets
    re.compile(r"https?://\S+"),
    re.compile(r"\[\d+(?:\]\[\d+)*\]"),  # [n] citation markers in prose
    re.compile(r"\bNCT\d+\b"),
    re.compile(r"arXiv:\S+"),  # paper identifiers
    re.compile(r"^#+ .*$", re.MULTILINE),  # headings
]
_NUMBER = re.compile(r"(?<![\w.])\$?(\d[\d,]*(?:\.\d+)?)(%|x\b| ms\b| s\b)?")


def _matches(text_num: str, suffix: str | None, values: list[float]) -> bool:
    x = float(text_num.replace(",", ""))
    d = len(text_num.split(".")[1]) if "." in text_num else 0
    for v in values:
        for cand in ((v * 100,) if suffix == "%" else (v,)):
            if round(cand, d) == x or (d == 0 and round(cand) == x):
                return True
    return False


def check_numbers(text: str, results: dict[str, Any], where: str) -> list[str]:
    """Return one message per number in text that no eval_results.json value (or derived value) explains."""
    for pat in _STRIP:
        text = pat.sub(" ", text)
    values = allowed_values(results)
    bad = []
    for m in _NUMBER.finditer(text):
        num, suffix = m.group(1), m.group(2)
        if (num in LABEL_NUMBERS and not suffix) or _matches(num, suffix, values):
            continue
        line = text[: m.start()].count("\n") + 1
        bad.append(f"{where}: '{m.group(0).strip()}' (near stripped line {line}) is not in eval_results.json")
    return bad


def section(text: str, heading: str, where: str) -> str:
    """The '## <heading>' section of a markdown file, up to the next '## ' heading."""
    m = re.search(rf"^## {re.escape(heading)}\n.*?(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise ValueError(f"{where} has no '## {heading}' section")
    return m.group(0)


def readme_results(readme: str) -> str:
    """The README's '## Results' section, up to the next '## ' heading."""
    return section(readme, "Results", "README.md")


def benchmark_results(doc: str) -> str:
    """docs/benchmark.md's '## Results in full': the full table and notes that moved out of the README."""
    return section(doc, "Results in full", "docs/benchmark.md")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results", type=Path, default=ROOT / "reports/eval_results.json")
    ap.add_argument("--template", type=Path, default=ROOT / "docs/x_article.template.md")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/x_article.md")
    ap.add_argument("--readme", type=Path, default=ROOT / "README.md")
    ap.add_argument("--benchmark-doc", type=Path, default=ROOT / "docs/benchmark.md")
    ap.add_argument(
        "--check",
        action="store_true",
        help="only check: fail on any article number, README Results or docs/benchmark.md Results in full cell, or fixed "
             "sentence that does not match",
    )
    args = ap.parse_args(argv)
    if not args.results.exists():
        print(f"error: {args.results} not found; run make eval first", file=sys.stderr)
        return 2
    results = json.loads(args.results.read_text())
    if not args.check:
        try:
            text = fill(args.template.read_text(), results)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
        print(f"wrote {args.out}")
    article = args.out.read_text()
    problems = []
    if PLACEHOLDER.search(article):
        problems.append(f"{args.out}: unfilled placeholder {PLACEHOLDER.search(article).group(0)}")
    problems += check_numbers(article, results, str(args.out.name))
    stale = check_claims(results)
    if args.readme.exists():
        try:
            stale += check_numbers(readme_results(args.readme.read_text()), results, "README.md ## Results")
        except ValueError as exc:
            stale.append(str(exc))
    if args.benchmark_doc.exists():
        try:
            stale += check_numbers(benchmark_results(args.benchmark_doc.read_text()), results,
                                   "docs/benchmark.md ## Results in full")
        except ValueError as exc:
            stale.append(str(exc))
    if args.check:
        problems += stale
    elif stale:
        print(
            "warning: the article was written, but these README cells and fixed article sentences no longer "
            "match the results. Edit them by hand:\n  " + "\n  ".join(stale),
            file=sys.stderr,
        )
    if problems:
        print("error: numbers not traceable to eval_results.json:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    print("number check: every number traces to eval_results.json (trialgraph_v2: eval_v2_results.json and its records)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
