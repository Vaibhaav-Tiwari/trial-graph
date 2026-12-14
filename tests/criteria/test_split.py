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


def test_bulleted_item_mentioning_inclusion_criteria_is_a_clause_not_a_header():
    # review P2: "* Not meeting all inclusion criteria" (34 characters) used to switch the section to inclusion
    text = ("Inclusion Criteria:\n* Age ≥ 18 years\nExclusion Criteria:\n* Not meeting all inclusion criteria\n"
            "* Pregnancy\n2. Not fulfilling the inclusion criteria\n* Prior kidney transplant")
    assert split_clauses(text) == [
        ("inclusion", "Age ≥ 18 years"),
        ("exclusion", "Not meeting all inclusion criteria"),
        ("exclusion", "Pregnancy"),
        ("exclusion", "Not fulfilling the inclusion criteria"),
        ("exclusion", "Prior kidney transplant"),
    ]


def test_bulleted_item_mentioning_exclusion_criteria_is_a_clause_not_a_header():
    text = ("Inclusion Criteria:\n- Meets exclusion criteria of study X\n- Age ≥ 18 years\n"
            "Exclusion Criteria:\n- Pregnancy")
    assert split_clauses(text) == [
        ("inclusion", "Meets exclusion criteria of study X"),
        ("inclusion", "Age ≥ 18 years"),
        ("exclusion", "Pregnancy"),
    ]


def test_unbulleted_line_that_does_not_start_like_a_header_is_a_clause():
    text = "Exclusion Criteria:\nNo other inclusion criteria\nPregnancy"
    assert split_clauses(text) == [("exclusion", "No other inclusion criteria"), ("exclusion", "Pregnancy")]


def test_header_forms_still_recognized():
    for header, kind in [("Inclusion Criteria:", "inclusion"), ("Key Exclusion Criteria:", "exclusion"),
                         ("INCLUSION CRITERIA", "inclusion"), ("Main exclusion criteria:", "exclusion"),
                         ("Exclusion criteria for Part B:", "exclusion"),
                         # real CKD headers (NCT04500665, NCT04621331, NCT02522221, NCT06712654, NCT04741074,
                         # NCT03428594)
                         ("A. Inclusion Criteria:", "inclusion"), ("B. Exclusion Criteria:", "exclusion"),
                         ("Important Exclusion Criteria:", "exclusion"),
                         ("General Screening Inclusion Criteria", "inclusion"),
                         ("Safety-Related Exclusion Criteria", "exclusion"),
                         ("OLE Phase Exclusion Criteria (US Only):", "exclusion"),
                         ("Additional exclusion criteria", "exclusion"), ("* Exclusion Criteria", "exclusion"),
                         # list lead-ins and qualifiers (NCT01264679, NCT01377467, NCT02940860, NCT03633708,
                         # NCT01155388, NCT05918029)
                         ("Key Exclusion Criteria include:", "exclusion"), ("Exclusion Criteria includes:", "exclusion"),
                         ("Key exclusion criteria are:", "exclusion"), ("The key inclusion criteria are:", "inclusion"),
                         ("Exclusion Criteria Disease Related", "exclusion"),
                         ("Key Exclusion Criteria for this study include:", "exclusion"),
                         ("Inclusion Criteria (Pediatric Inclusion):", "inclusion"),
                         ("Inclusion Criteria (all Parts):", "inclusion"),
                         ("Inclusion criteria for ALL patients", "inclusion")]:
        other = "exclusion" if kind == "inclusion" else "inclusion"
        text = f"{other.title()} Criteria:\n* a\n{header}\n* b"
        assert split_clauses(text) == [(other, "a"), (kind, "b")], header



def test_blockquoted_header_is_still_a_header():
    # NCT01173718 marks its sections as markdown blockquotes
    text = ">> Inclusion Criteria:>\n* a\n>> Exclusion Criteria:>\n* b"
    assert split_clauses(text) == [("inclusion", "a"), ("exclusion", "b")]



def test_sentences_about_criteria_are_clauses():
    # real CKD lines that are not headers
    for line in ["Other Inclusion Criteria may apply", "Further exclusion criteria apply.",
                 "Continues to meet inclusion criteria.",
                 "Other In-/Exclusion criteria may apply", "* Not meeting all inclusion criteria",
                 "Meets exclusion criteria of study X", "No Inclusion Criteria:"]:
        assert split_clauses(f"Exclusion Criteria:\n{line}") == [("exclusion", line.lstrip("* ").strip())], line


def test_html_eligibility_from_history_versions():
    # CT.gov history versions store eligibility as HTML (NCT05918029, NCT07023016)
    html = ("<p>Inclusion Criteria (Pediatric Inclusion):</p><ul><li>Children 5-17 years old</li>"
            "<li>Estimated eGFR &gt;30 mL&#x2F;min&#x2F;1.73m2</li></ul><p>Exclusion Criteria:</p>"
            "<ol><li>Serum potassium (K+) level ≥ 5.0 mmol&#x2F;L at randomization.</li></ol>")
    assert split_clauses(html) == [
        ("inclusion", "Children 5-17 years old"),
        ("inclusion", "Estimated eGFR >30 mL/min/1.73m2"),
        ("exclusion", "Serum potassium (K+) level ≥ 5.0 mmol/L at randomization."),
    ]


def test_markdown_is_untouched_by_the_html_step():
    text = "Inclusion Criteria:\n* eGFR \\>= 30 mL/min/1.73m2 <for adults>"
    assert split_clauses(text) == [("inclusion", "eGFR >= 30 mL/min/1.73m2 <for adults>")]


# --- cohort headers and subgroup scope (QA audit #131, NCT04132648) --------------------------------------------

from trialgraph.criteria.split import split_clauses_scoped

NCT04132648 = """Inclusion Criteria for CKD subjects:

Age 45-80 years old BMI \\<40 kg/m2

Exclusion Criteria for CKD subjects will include answering yes to the following questions:

* Dialysis?
* Diabetes?

Inclusion Criteria for healthy middle-age and older subjects:

Age 45-80 years old BMI \\<40 kg/m2 1 Able to give informed consent

Exclusion Criteria for health older subjects will include answering yes to the following questions:

* Chronic kidney disease?
* Autonomic disorders?
"""


def test_long_cohort_headers_switch_the_section():
    kinds = {text: kind for kind, text in split_clauses(NCT04132648)}
    assert kinds["Autonomic disorders?"] == "exclusion"
    assert kinds["Dialysis?"] == "exclusion"
    assert [k for k, _ in split_clauses(NCT04132648)].count("inclusion") == 2


def test_multi_cohort_clauses_carry_their_cohort_scope():
    rows = split_clauses_scoped(NCT04132648)
    assert [(k, t) for k, t, _ in rows] == split_clauses(NCT04132648)          # same order and indices
    scopes = {t: s for _, t, s in rows}
    assert scopes["Autonomic disorders?"] == "for health older subjects"
    assert scopes["Dialysis?"] == "for CKD subjects"


def test_one_qualified_header_per_kind_is_the_whole_trial_not_a_subgroup():
    text = "Inclusion Criteria for CKD patients:\n* eGFR < 60 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy"
    assert [s for _, _, s in split_clauses_scoped(text)] == [None, None]


def test_subgroup_and_alternative_lead_ins_scope_the_clauses_after_them():
    text = ("Inclusion Criteria:\n* Age >= 18 years\n* ESA users:\n* Hb >= 9.0 g/dL\n"
            "* Female subjects must meet one of the following:\n* Postmenopausal\n* Surgically sterile\n"
            "* All of the following must apply:\n* eGFR >= 30 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy")
    scopes = [(t, s) for _, t, s in split_clauses_scoped(text)]
    assert scopes == [
        ("Age >= 18 years", None), ("ESA users:", None), ("Hb >= 9.0 g/dL", "ESA users"),
        ("Female subjects must meet one of the following:", None), ("Postmenopausal", "Female subjects must meet one of the following"),
        ("Surgically sterile", "Female subjects must meet one of the following"),
        ("All of the following must apply:", None), ("eGFR >= 30 mL/min/1.73m2", None), ("Pregnancy", None)]


def test_an_indented_sub_list_ends_the_lead_in_scope():
    text = ("Inclusion Criteria:\n\n* Female subjects must meet one of the following:\n  * Postmenopausal\n"
            "  * Surgically sterile\n* eGFR >= 30 mL/min/1.73m2\n")
    assert [(t, s) for _, t, s in split_clauses_scoped(text)] == [
        ("Female subjects must meet one of the following:", None),
        ("Postmenopausal", "Female subjects must meet one of the following"),
        ("Surgically sterile", "Female subjects must meet one of the following"),
        ("eGFR >= 30 mL/min/1.73m2", None)]


def test_any_of_the_following_in_an_exclusion_list_is_not_a_scope():
    text = "Exclusion Criteria:\n* Patients are excluded if any of the following apply:\n* Pregnancy\n* Dialysis"
    assert [s for _, _, s in split_clauses_scoped(text)] == [None, None, None]


def test_a_definition_of_the_trial_population_is_not_a_scope():
    # NCT07181135, NCT05687890: the items under these lead-ins are all required of every participant
    for lead in ["Adults (≥18 years) with Chronic Kidney Disease defined as:",
                 "Patients with CKD stage G1~G3 with albuminuria, requirements:"]:
        text = f"Inclusion Criteria:\n1. {lead}\n   * eGFR ≥25 mL/min/1.73 m2\n   * UACR ≥100 mg/g\n2. Age ≥ 18"
        assert [s for _, _, s in split_clauses_scoped(text)] == [None] * 4, lead
