from trialgraph.criteria import split_clauses

# Layout of NCT07494409's eligibility text on CT.gov (abridged): "Key ..." section headers, "*" bullets, escapes.
KEY_HEADERS = """Key Inclusion Criteria:

* Receiving stable hemodialysis for a minimum of 16 weeks prior to randomization.
* The mean of two hemoglobin values during screening must be 9.0-12.0 g/dL.
* Aspartate aminotransferase (AST) and alanine aminotransferase (ALT)\\<3× upper limit of normal (ULN)

Key Exclusion Criteria:

* Concurrent retinal neovascular lesions requiring treatment
* History of stroke, transient ischemic attack
"""


def test_key_headers_switch_the_section_and_are_not_clauses():
    assert split_clauses(KEY_HEADERS) == [
        ("inclusion", "Receiving stable hemodialysis for a minimum of 16 weeks prior to randomization."),
        ("inclusion", "The mean of two hemoglobin values during screening must be 9.0-12.0 g/dL."),
        ("inclusion", "Aspartate aminotransferase (AST) and alanine aminotransferase (ALT)<3× upper limit of normal (ULN)"),
        ("exclusion", "Concurrent retinal neovascular lesions requiring treatment"),
        ("exclusion", "History of stroke, transient ischemic attack"),
    ]


def test_plain_headers_numbering_and_escapes():
    text = (
        "Inclusion Criteria:\n\n1. Age ≥ 18 years\n2) eGFR \\>= 30 mL/min/1.73m2\n- Signed consent [ICF]\n\n"
        "Exclusion criteria\n• Pregnancy\n\\[not a header\\] line"
    )
    assert split_clauses(text) == [
        ("inclusion", "Age ≥ 18 years"),
        ("inclusion", "eGFR >= 30 mL/min/1.73m2"),
        ("inclusion", "Signed consent [ICF]"),
        ("exclusion", "Pregnancy"),
        ("exclusion", "[not a header] line"),
    ]


def test_text_before_any_header_is_inclusion_and_long_lines_mentioning_criteria_are_clauses():
    text = ("Adults with CKD\nExclusion Criteria:\n"
            "Patients who meet the exclusion criteria of the parent study must not be enrolled")
    assert split_clauses(text) == [
        ("inclusion", "Adults with CKD"),
        ("exclusion", "Patients who meet the exclusion criteria of the parent study must not be enrolled"),
    ]


def test_empty_text():
    assert split_clauses("") == []
    assert split_clauses("\n\n  \n") == []
