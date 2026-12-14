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


@pytest.mark.parametrize(
    ("variable", "value", "unit", "expected", "canonical"),
    [
        ("weight", 110, "lb", 49.8951607, "kg"),             # 0.45359237 kg/lb, exact by definition
        ("weight", 50, "kg", 50, "kg"),
        ("ferritin", 100, "ng/mL", 100, "ug/L"),
        ("ferritin", 100, "ug/L", 100, "ug/L"),
        ("tsat", 20, "%", 20, "%"),
        ("albumin", 3.5, "g/dL", 35, "g/L"),
        ("phosphorus", 5.5, "mg/dL", 55 / 30.973762, "mmol/L"),   # P 30.973762 g/mol
        ("calcium", 10, "mg/dL", 100 / 40.078, "mmol/L"),          # Ca 40.078 g/mol
        ("ipth", 50, "pmol/L", 471.25, "pg/mL"),                   # PTH(1-84) 9425 g/mol
        ("ipth", 300, "ng/L", 300, "pg/mL"),
    ],
)
def test_lab_conversions_added_for_ckd_are_exact(variable, value, unit, expected, canonical):
    got = to_canonical(variable, value, unit)
    assert got is not None and got[1] == canonical == CANONICAL[variable]
    assert got[0] == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize(("raw", "unit"), [("lbs", "lb"), ("pounds", "lb"), ("ng/ml", "ng/mL"), ("µg/L", "ug/L"),
                                           ("mcg/L", "ug/L"), ("pg/ml", "pg/mL"), ("pmol/l", "pmol/L"),
                                           ("ng/L", "ng/L"), ("kg", "kg")])
def test_new_unit_spellings(raw, unit):
    assert normalize_unit(raw) == unit


def test_calcium_and_tsat_refuse_other_units():
    assert to_canonical("tsat", 20, "mg/dL") is None
    assert to_canonical("calcium", 2.5, "mEq/L") is None   # mEq/L is not mmol/L for a divalent ion
