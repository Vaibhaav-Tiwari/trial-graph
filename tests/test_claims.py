import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("verify", ROOT / "scripts/verify.py")
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)
CLAIMS = json.loads((ROOT / "claims.json").read_text())["claims"]


def test_every_claim_matches_its_evidence():
    data = json.loads((ROOT / "reports/eval_results.json").read_text())
    verify.results.clear()
    verify.claims(data)
    failed = [label for ok, label in verify.results if not ok]
    assert not failed, failed
    assert len(verify.results) == len(CLAIMS)


def test_claims_have_required_fields_and_unique_ids():
    keys = {"id", "claim", "display", "value", "evidence_file", "json_path", "verify_command"}
    assert all(keys <= c.keys() for c in CLAIMS)
    assert len({c["id"] for c in CLAIMS}) == len(CLAIMS)
    assert all((ROOT / c["evidence_file"]).exists() for c in CLAIMS)


def test_a_wrong_value_fails():
    data = json.loads((ROOT / "reports/eval_results.json").read_text())
    data["summary"]["trialgraph"]["accuracy"] = 0.5
    verify.results.clear()
    verify.claims(data)
    assert any(not ok and "tg_accuracy" in label for ok, label in verify.results)


def test_display_formats():
    assert verify.fmt(0.8962536, "89.6%") == "89.6%"
    assert verify.fmt(15911.97, "15912 ms") == "15912 ms"
    assert verify.fmt(0.0117177, "$0.01172") == "$0.01172"
    assert verify.fmt(7.2046, "7.2") == "7.2"
