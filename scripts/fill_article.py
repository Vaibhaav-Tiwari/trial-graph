"""Fill the {{placeholders}} in docs/x_article.md from reports/eval_results.json.

Every number in the article comes from eval_results.json. The script exits non-zero when a
placeholder has no mapping, when a mapped key is missing from the results, or when any
{{...}} is left in the output. It never invents a value.

Usage:
    python scripts/fill_article.py [--results reports/eval_results.json]
                                   [--template docs/x_article.md] [--out reports/x_article.md]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")

SYSTEMS = {"a": "baseline_a", "b": "baseline_b", "tg": "trialgraph"}
QUESTION_TYPES = {
    "cross": "Cross-Comparison",
    "synth": "Evidence Synthesis",
    "subset": "Subset Reasoning",
    "multihop": "Multi-Hop Reasoning",
}


def _pct(v: Any) -> str:
    return f"{float(v) * 100:.1f}%"


def _usd(v: Any) -> str:
    return f"${float(v):.4f}"


def _ms(v: Any) -> str:
    return f"{float(v):,.0f} ms"


def _int(v: Any) -> str:
    return f"{int(v):,}"


def _str(v: Any) -> str:
    return str(v)


def build_mapping() -> dict[str, tuple[str, Any]]:
    """Placeholder name -> (dotted path into eval_results.json, formatter).

    The paths follow the eval contract in docs/MASTER_PLAN.md section 7. If the eval writer
    uses other keys, change them here only.
    """
    m: dict[str, tuple[str, Any]] = {
        "split": ("split", _str),
        "n_questions": ("n_questions", _int),
        "llm_model": ("llm_model", _str),
        "token_budget": ("token_budget", _int),
        "index_cost_tg": ("indexing_cost_usd.trialgraph", _usd),
        "index_cost_vector": ("indexing_cost_usd.vector", _usd),
        "trace_question": ("example_trace.question", _str),
        "trace_gold": ("example_trace.gold", _str),
        "trace_answer_b": ("example_trace.baseline_b.answer", _str),
        "trace_answer_tg": ("example_trace.trialgraph.answer", _str),
        "trace_path_tg": ("example_trace.trialgraph.path_text", _str),
    }
    for short, key in SYSTEMS.items():
        base = f"systems.{key}"
        m[f"acc_{short}"] = (f"{base}.accuracy", _pct)
        m[f"tokens_{short}"] = (f"{base}.avg_retrieved_tokens", _int)
        m[f"grounding_{short}"] = (f"{base}.citation_grounding_rate", _pct)
        m[f"cost_{short}"] = (f"{base}.cost_per_question_usd", _usd)
        m[f"p50_{short}"] = (f"{base}.latency_ms.p50", _ms)
        m[f"p95_{short}"] = (f"{base}.latency_ms.p95", _ms)
        m[f"abstain_{short}"] = (f"{base}.abstentions", _int)
        for qshort, qtype in QUESTION_TYPES.items():
            m[f"acc_{short}_{qshort}"] = (f"{base}.accuracy_by_type.{qtype}", _pct)
    for qshort, qtype in QUESTION_TYPES.items():
        m[f"n_{qshort}"] = (f"n_by_type.{qtype}", _int)
    return m


def lookup(data: Any, path: str) -> Any:
    """Follow a dotted path; raise KeyError naming the first missing segment."""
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
    errors: list[str] = []

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in mapping:
            errors.append(f"{name}: no mapping in fill_article.py")
            return match.group(0)
        path, fmt = mapping[name]
        try:
            return fmt(lookup(results, path))
        except KeyError:
            errors.append(f"{name}: eval_results.json has no value at '{path}'")
        except (TypeError, ValueError) as exc:
            errors.append(f"{name}: value at '{path}' is not usable ({exc})")
        return match.group(0)

    out = PLACEHOLDER.sub(sub, template)
    if errors:
        raise ValueError("unfilled placeholders:\n  " + "\n  ".join(sorted(set(errors))))
    if "{{" in out or "}}" in out:
        raise ValueError("output still contains '{{' or '}}'")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results", type=Path, default=ROOT / "reports/eval_results.json")
    ap.add_argument("--template", type=Path, default=ROOT / "docs/x_article.md")
    ap.add_argument("--out", type=Path, default=ROOT / "reports/x_article.md")
    args = ap.parse_args(argv)
    if not args.results.exists():
        print(f"error: {args.results} not found; run make eval first", file=sys.stderr)
        return 2
    try:
        text = fill(args.template.read_text(), json.loads(args.results.read_text()))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
