import pytest

from trialgraph.criteria.units import CANONICAL, normalize_unit, to_canonical


@pytest.mark.parametrize(
    ("variable", "value", "unit", "expected", "canonical"),
    [
        ("creatinine", 1.5, "mg/dL", 132.6, "umol/L"),
        ("creatinine", 132.6, "umol/L", 132.6, "umol/L"),
        ("bilirubin", 1, "mg/dL", 17.1, "umol/L"),
        ("glucose", 100, "mg/dL", 100 / 18.016, "mmol/L"),
        ("hemoglobin", 10, "g/dL", 100, "g/L"),
        # The plan's formula, (pct - 2.15) x 10.929, gives 53.00565 for 7 %; the plan rounds it to 53.0.
        ("hba1c", 7, "%", (7 - 2.15) * 10.929, "mmol/mol"),
        ("hba1c", 53, "mmol/mol", 53, "mmol/mol"),
        ("platelets", 100, "10^3/uL", 100, "10^9/L"),
        ("platelets", 100_000, "/uL", 100, "10^9/L"),
        ("anc", 1500, "/mm3", 1.5, "10^9/L"),
        ("egfr", 30, "mL/min/1.73m2", 30, "mL/min/1.73m2"),
        ("uacr", 30, "mg/mmol", 265.2, "mg/g"),
        ("uacr", 300, "mg/g", 300, "mg/g"),
        ("age", 18, "years", 18, "years"),
        ("age", 6, "months", 0.5, "years"),
        ("potassium", 5.5, "mEq/L", 5.5, "mmol/L"),
        ("sbp", 180, "mmHg", 180, "mmHg"),
    ],
)
def test_conversions_are_exact(variable, value, unit, expected, canonical):
    got = to_canonical(variable, value, unit)
    assert got is not None
    assert got[0] == pytest.approx(expected, abs=1e-6)
    assert got[1] == canonical == CANONICAL[variable]


def test_uln_multiples_stay_uln():
    assert to_canonical("alt", 2.5, "xULN") == (2.5, "xULN")
    assert to_canonical("egfr", 2.5, "xULN") is None


@pytest.mark.parametrize(
    ("variable", "unit"),
    [("egfr", "mg/dL"), ("egfr", "mL/min"), ("creatinine", "g/L"), ("platelets", "/mL"), ("unknown", "mg/dL")],
)
def test_no_defined_conversion_is_none(variable, unit):
    assert to_canonical(variable, 30, unit) is None


@pytest.mark.parametrize(
    ("raw", "unit"),
    [
        ("ml/min per 1.73m2", "mL/min/1.73m2"),
        ("mL/min/1.73 m\\^2", "mL/min/1.73m2"),
        ("mL/min/1.73 m*2", "mL/min/1.73m2"),
        ("ml/min/1.73m²", "mL/min/1.73m2"),
        ("µmol/L", "umol/L"),
        ("μmol/l", "umol/L"),
        ("mg/dl", "mg/dL"),
        ("Gm/dl", "g/dL"),
        ("mg/gm", "mg/g"),
        ("mcg/mg", "mg/g"),
        ("/μL", "/uL"),
        ("cells/mm3", "/mm3"),
        ("× 10^9/L", "10^9/L"),
        ("x 109/L", "10^9/L"),
        ("X 103/µL", "10^3/uL"),
        ("× ULN", "xULN"),
        ("times the upper limit of normal", "xULN"),
        ("kg/m^2", "kg/m2"),
        ("year", "years"),
        ("109/L", None),
        ("furlongs", None),
    ],
)
def test_normalize_unit_spellings(raw, unit):
    assert normalize_unit(raw) == unit
