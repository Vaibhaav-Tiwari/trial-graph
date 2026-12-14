"""Canonical units for criterion variables and exact conversions into them.

Every conversion is a fixed factor or formula from the table below; nothing is inferred from a value's size.
A variable/unit pair without a defined conversion returns ``None``, and the caller marks the clause unparsed.
Multiples of the upper limit of normal (``xULN``) are kept as they are: they never convert to an absolute value.
"""

from __future__ import annotations

import re
from collections.abc import Callable

CANONICAL: dict[str, str] = {
    "age": "years",
    "bmi": "kg/m2",
    "egfr": "mL/min/1.73m2",
    "creatinine": "umol/L",
    "bilirubin": "umol/L",
    "alt": "U/L",
    "ast": "U/L",
    "glucose": "mmol/L",
    "hemoglobin": "g/L",
    "hba1c": "mmol/mol",
    "platelets": "10^9/L",
    "anc": "10^9/L",
    "uacr": "mg/g",
    "upcr": "mg/g",
    "potassium": "mmol/L",
    "bicarbonate": "mmol/L",
    "sbp": "mmHg",
    "dbp": "mmHg",
    "ecog": "score",
    "karnofsky": "%",
    "crcl": "mL/min",
    "weight": "kg",
    "ferritin": "ug/L",
    "tsat": "%",
    "albumin": "g/L",
    "phosphorus": "mmol/L",
    "calcium": "mmol/L",
    "ipth": "pg/mL",
}

ULN = "xULN"
# Variables a protocol may bound as a multiple of the upper limit of normal.
ULN_VARIABLES = frozenset({"alt", "ast", "bilirubin", "creatinine"})

_identity: Callable[[float], float] = lambda v: v

# (variable, unit) -> function into CANONICAL[variable]. Sources: SI conversion factors as used by
# AMA Manual of Style SI tables (creatinine 88.4, bilirubin 17.1, glucose 1/18.016); HbA1c NGSP % to IFCC
# mmol/mol per the plan, (pct - 2.15) x 10.929; UACR mg/mmol to mg/g = 88.4 / 10.
_CONVERSIONS: dict[tuple[str, str], Callable[[float], float]] = {
    ("age", "months"): lambda v: v / 12,
    ("creatinine", "mg/dL"): lambda v: v * 88.4,
    ("bilirubin", "mg/dL"): lambda v: v * 17.1,
    ("glucose", "mg/dL"): lambda v: v / 18.016,
    ("hemoglobin", "g/dL"): lambda v: v * 10,
    ("hba1c", "%"): lambda v: (v - 2.15) * 10.929,
    ("platelets", "10^3/uL"): _identity,
    ("platelets", "/uL"): lambda v: v / 1000,
    ("platelets", "/mm3"): lambda v: v / 1000,
    ("anc", "10^3/uL"): _identity,
    ("anc", "/uL"): lambda v: v / 1000,
    ("anc", "/mm3"): lambda v: v / 1000,
    ("uacr", "mg/mmol"): lambda v: v * 8.84,
    ("upcr", "mg/mmol"): lambda v: v * 8.84,
    ("weight", "lb"): lambda v: v * 0.45359237,          # international avoirdupois pound, exact
    ("ferritin", "ng/mL"): _identity,
    ("albumin", "g/dL"): lambda v: v * 10,
    ("phosphorus", "mg/dL"): lambda v: v * 10 / 30.973762,  # P 30.973762 g/mol
    ("calcium", "mg/dL"): lambda v: v * 10 / 40.078,        # Ca 40.078 g/mol
    ("ipth", "ng/L"): _identity,
    ("ipth", "pmol/L"): lambda v: v * 9.425,                 # PTH(1-84) 9,425 g/mol
    ("uacr", "g/g"): lambda v: v * 1000,
    ("upcr", "g/g"): lambda v: v * 1000,
    ("uacr", "mg/mg"): lambda v: v * 1000,
    ("upcr", "mg/mg"): lambda v: v * 1000,
    ("potassium", "mEq/L"): _identity,
    ("bicarbonate", "mEq/L"): _identity,
}


def to_canonical(variable: str, value: float, unit: str) -> tuple[float, str] | None:
    """``value`` in ``unit`` expressed in the variable's canonical unit, or None when no conversion is defined."""
    canonical = CANONICAL.get(variable)
    if canonical is None:
        return None
    if unit == ULN:
        return (value, ULN) if variable in ULN_VARIABLES else None
    if unit == canonical:
        return (value, canonical)
    convert = _CONVERSIONS.get((variable, unit))
    return None if convert is None else (convert(value), canonical)


# Spelling -> unit token. Applied to a lowercased, space-free spelling with exponent marks removed.
_SPELLINGS: dict[str, str] = {
    "ml/min/1.73m2": "mL/min/1.73m2",
    "ml/minute/1.73m2": "mL/min/1.73m2",
    "ml/minute1.73m2": "mL/min/1.73m2",
    "ml/minx1.73m2": "mL/min/1.73m2",
    "ml/(minx1.73m2)": "mL/min/1.73m2",
    "mls/min/1.73m2": "mL/min/1.73m2",
    "ml/permin/1.73m2": "mL/min/1.73m2",
    "mlperminuteper1.73m2": "mL/min/1.73m2",
    "millilitersperminuteper1.73squaremeter": "mL/min/1.73m2",
    "millilitersperminuteper1.73squaremeters": "mL/min/1.73m2",
    "ml/(min·1.73m2)": "mL/min/1.73m2",
    "ml/(min∙1.73m2)": "mL/min/1.73m2",
    "ml/min/1.73m2bsa": "mL/min/1.73m2",
    "ml/minper1.73m2": "mL/min/1.73m2",
    "ml/min": "mL/min",
    "umol/l": "umol/L",
    "um": "umol/L",
    "micromol/l": "umol/L",
    "g/g": "g/g",
    "kg": "kg",
    "lb": "lb",
    "lbs": "lb",
    "pounds": "lb",
    "ng/ml": "ng/mL",
    "ug/l": "ug/L",
    "mcg/l": "ug/L",
    "pg/ml": "pg/mL",
    "ng/l": "ng/L",
    "pmol/l": "pmol/L",
    "mg/mg": "mg/mg",
    "milligram/gram": "mg/g",
    "milligram/gram(mg/g)": "mg/g",
    "mmol/l": "mmol/L",
    "mmol/mol": "mmol/mol",
    "meq/l": "mEq/L",
    "mg/dl": "mg/dL",
    "g/dl": "g/dL",
    "gm/dl": "g/dL",
    "g/l": "g/L",
    "mg/g": "mg/g",
    "mg/gm": "mg/g",
    "mcg/mg": "mg/g",
    "ug/mg": "mg/g",
    "mg/mmol": "mg/mmol",
    "u/l": "U/L",
    "iu/l": "U/L",
    "%": "%",
    "/ul": "/uL",
    "cells/ul": "/uL",
    "/mm3": "/mm3",
    "cells/mm3": "/mm3",
    "/ml": "/mL",
    "x10^9/l": "10^9/L",
    "x10^3/ul": "10^3/uL",
    "x10^3/mm3": "10^3/uL",
    "kg/m2": "kg/m2",
    "mmhg": "mmHg",
    "score": "score",
    "year": "years",
    "years": "years",
    "yearsold": "years",
    "yrs": "years",
    "month": "months",
    "months": "months",
    "xuln": ULN,
    "timesuln": ULN,
    "xtheupperlimitofnormal": ULN,
    "timestheupperlimitofnormal": ULN,
    "xupperlimitofnormal": ULN,
    "timesupperlimitofnormal": ULN,
    "xinstitutionalupperlimitofnormal": ULN,
}


def _squash(raw: str) -> str:
    s = raw.lower().replace("\\", "").replace("µ", "u").replace("μ", "u").replace("×", "x").replace("*", "x")
    s = s.replace("²", "2").replace("³", "3").replace("⁹", "9")
    s = re.sub(r"\s+", "", s)
    s = s.replace("1,73", "1.73")
    s = re.sub(r"\(uln\)", "", s)
    s = re.sub(r"normaluln$", "normal", s)
    s = s.replace("m^2", "m2").replace("mx2", "m2").replace("mm^3", "mm3")
    # "10^9", "10⁹" and the lost-superscript "109"/"103" after a multiplication sign all mean a power of ten.
    s = re.sub(r"^(?:x10\^?|10\^)([39])/", r"x10^\1/", s)
    return s


def normalize_unit(raw: str) -> str | None:
    """The unit token for a spelling found in a clause, or None when the spelling is not known."""
    return _SPELLINGS.get(_squash(raw))
