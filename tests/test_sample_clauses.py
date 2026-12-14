import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("sample_clauses", ROOT / "scripts/sample_clauses.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)


def _corpus(n_inc=300, n_exc=200):
    clauses = []
    for i in range(n_inc + n_exc):
        kind = "inclusion" if i < n_inc else "exclusion"
        clauses.append({"nct_id": f"NCT{i // 10:08d}", "index": i % 10, "kind": kind, "text": f"clause {i}",
                        "parse_status": "parsed" if i % 4 == 0 else "unparsed", "path": "rules" if i % 4 == 0 else None,
                        "reason": None if i % 4 == 0 else "x",
                        "criteria": [{"variable": "age"}] if i % 4 == 0 else []})
    return {"version": "ckd-criteria-v1", "clauses": clauses}


def test_sample_is_deterministic_and_stratified_by_kind():
    corpus = _corpus()
    a = sc.sample_clauses(corpus, n=200, seed=1214)
    assert a == sc.sample_clauses(corpus, n=200, seed=1214)
    assert a != sc.sample_clauses(corpus, n=200, seed=1215)
    kinds = [r["kind"] for r in a]
    assert len(a) == 200 and kinds.count("inclusion") == 120 and kinds.count("exclusion") == 80   # 300:200


def test_sheet_is_blind_to_the_normalizer_output():
    rows = sc.sample_clauses(_corpus(), n=50, seed=1214)
    for r in rows:
        assert set(r) == {"sample_id", "nct_id", "index", "kind", "text", "label"}
        assert r["label"] == {"parse_status": None, "criteria": [], "notes": ""}
        assert "parse_status" not in r and "criteria" not in r and "path" not in r and "reason" not in r


def test_no_duplicates_and_no_lead_in_lines():
    corpus = _corpus(20, 20)
    corpus["clauses"].append({**corpus["clauses"][0], "index": 11, "text": "Female subjects must meet one of:"})
    rows = sc.sample_clauses(corpus, n=41, seed=1)
    assert len({(r["nct_id"], r["index"]) for r in rows}) == len(rows)
    assert all(not r["text"].endswith(":") for r in rows)


def test_cli_writes_jsonl(tmp_path):
    src = tmp_path / "ckd.json"
    src.write_text(json.dumps(_corpus()), encoding="utf-8")
    out = tmp_path / "sheet.jsonl"
    sc.main([str(src), str(out), "--n", "20"])
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 20 and lines[0]["sample_id"] == "s001"


def _numeric_corpus():
    clauses = []
    for i, var in enumerate(["egfr"] * 40 + ["age"] * 40 + ["creatinine"] * 2 + ["hba1c"] * 10 + ["uacr"] * 8):
        clauses.append({"nct_id": f"NCT{i:08d}", "index": 0, "kind": "inclusion", "text": f"{var} clause {i}",
                        "parse_status": "parsed", "path": "rules", "reason": None,
                        "criteria": [{"variable": var, "value": 30.0}]})
    clauses.append({"nct_id": "NCT99999999", "index": 0, "kind": "exclusion", "text": "Pregnancy",
                    "parse_status": "parsed", "path": "rules", "reason": None,
                    "criteria": [{"variable": "pregnancy", "value": None}]})
    return {"version": "ckd-criteria-v1", "clauses": clauses}


def test_numeric_supplement_is_blind_stratified_by_variable_and_disjoint():
    corpus = _numeric_corpus()
    main = [{"nct_id": "NCT00000000", "index": 0}]
    rows = sc.sample_numeric_supplement(corpus, n=30, seed=1214, exclude=main)
    assert rows == sc.sample_numeric_supplement(corpus, n=30, seed=1214, exclude=main)
    assert len(rows) == 30 and rows[0]["sample_id"] == "n001"
    assert all(set(r) == {"sample_id", "nct_id", "index", "kind", "text", "label"} for r in rows)
    assert ("NCT00000000", 0) not in {(r["nct_id"], r["index"]) for r in rows}
    assert "NCT99999999" not in {r["nct_id"] for r in rows}             # non-numeric parses are not eligible
    by = {}
    for r in rows:
        by[r["text"].split()[0]] = by.get(r["text"].split()[0], 0) + 1
    assert by["creatinine"] == 2 and by["uacr"] >= 3 and by["hba1c"] >= 3   # every variable represented
