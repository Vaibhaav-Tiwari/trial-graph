import pytest

from trialgraph.criteria.concepts import canonical_variable, load_concepts
from trialgraph.criteria.units import CANONICAL


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("estimated glomerular filtration rate", "egfr"),
        ("eGFR", "egfr"),
        ("ECOG PS", "ecog"),
        ("ECOG performance status", "ecog"),
        ("serum creatinine", "creatinine"),
        ("Alanine aminotransferase", "alt"),
        ("SGPT", "alt"),
        ("glycated hemoglobin", "hba1c"),
        ("HgbA1c", "hba1c"),
        ("urine albumin-to-creatinine ratio", "uacr"),
        ("Body Mass Index", "bmi"),
        ("  Absolute  neutrophil count ", "anc"),
    ],
)
def test_synonyms_resolve(name, key):
    assert canonical_variable(name) == key


def test_unknown_name_is_none():
    assert canonical_variable("adequate organ function") is None
    assert canonical_variable("") is None


def test_no_synonym_maps_to_two_keys():
    seen: dict[str, str] = {}
    for key, concept in load_concepts().items():
        for name in [key, concept.label, *concept.synonyms]:
            norm = " ".join(name.lower().split())
            assert seen.setdefault(norm, key) == key, f"{name!r} maps to {seen[norm]} and {key}"


def test_numeric_concepts_use_the_canonical_unit():
    for key, concept in load_concepts().items():
        if key in CANONICAL:
            assert concept.unit == CANONICAL[key], key
