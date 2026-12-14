"""SelfGraph clinical ontology for TrialGraph (master plan section 6.1).

Entity and relation types mirror the ClinicalTrials.gov fields the Parexel QA templates query:
intervention type, outcome designation, age-group eligibility, start date, and official title.

Single-valued protocol attributes carry ``max_count=1`` on their ``from`` side. Ingesting with
``contradiction="supersede"`` then retires the older value when an amendment changes it, so
``as_of`` reads and ``graph.diff`` show the change.
"""

from __future__ import annotations

from selfgraph import Schema

# CT.gov enum -> display name. Display names match the Parexel answers ("Dietary Supplement").
INTERVENTION_TYPES: dict[str, str] = {
    "DRUG": "Drug",
    "BIOLOGICAL": "Biological",
    "DEVICE": "Device",
    "BEHAVIORAL": "Behavioral",
    "PROCEDURE": "Procedure",
    "DIETARY_SUPPLEMENT": "Dietary Supplement",
    "DIAGNOSTIC_TEST": "Diagnostic Test",
    "RADIATION": "Radiation",
    "GENETIC": "Genetic",
    "COMBINATION_PRODUCT": "Combination Product",
    "OTHER": "Other",
}

OUTCOME_DESIGNATIONS: dict[str, str] = {
    "PRIMARY": "Primary",
    "SECONDARY": "Secondary",
    "OTHER_PRE_SPECIFIED": "Other Pre Specified",
    "POST_HOC": "Post Hoc",
}

AGE_GROUPS: dict[str, str] = {
    "CHILD": "Child",
    "ADULT": "Adult",
    "OLDER_ADULT": "Older Adult",
}

# Aliases on value entities, so query words ground to the stored entity.
VALUE_ALIASES: dict[str, list[str]] = {
    "Biological": ["biologic", "biologics", "biological product"],
    "Drug": ["medication", "pharmaceutical"],
    "Dietary Supplement": ["supplement", "nutraceutical"],
    "Behavioral": ["behavioural", "behavioral intervention"],
    "Child": ["pediatric", "paediatric", "children", "minors"],
    "Older Adult": ["elderly", "geriatric", "older adults", "seniors"],
    "Adult": ["adults"],
    "Primary": ["primary endpoint", "primary outcome"],
    "Secondary": ["secondary endpoint", "secondary outcome"],
    "Other Pre Specified": ["other pre-specified", "other prespecified", "exploratory endpoint"],
    "Post Hoc": ["post-hoc"],
}

ENTITY_TYPES: list[dict] = [
    {
        "name": "Trial",
        "description": "A registered clinical study, keyed by NCT ID; the official title is an alias.",
        "aliases": ["Study", "Protocol"],
        "synonyms": ["clinical trial", "study", "protocol"],
        "properties": [
            {"name": "nct_id", "type": "string", "required": True},
            {"name": "official_title", "type": "string"},
            {"name": "brief_title", "type": "string"},
            {"name": "start_date", "type": "string"},
            {"name": "overall_status", "type": "string"},
            {"name": "study_type", "type": "string"},
        ],
    },
    {
        "name": "Intervention",
        "description": "A drug, biologic, device, supplement, procedure, or other intervention a trial tests.",
        "synonyms": ["treatment", "therapy", "investigational product"],
    },
    {
        "name": "InterventionType",
        "description": "The ClinicalTrials.gov intervention category, such as Drug or Biological.",
        "synonyms": ["intervention type", "intervention category"],
    },
    {
        "name": "Condition",
        "description": "A disease or indication a trial studies.",
        "synonyms": ["disease", "indication", "disorder"],
    },
    {
        "name": "OutcomeMeasure",
        "description": "A registered endpoint of one trial.",
        "synonyms": ["endpoint", "outcome", "outcome measure"],
        "properties": [{"name": "time_frame", "type": "string"}],
    },
    {
        "name": "OutcomeDesignation",
        "description": "The priority level of an outcome: Primary, Secondary, Other Pre Specified, or Post Hoc.",
        "synonyms": ["priority level", "outcome designation", "outcome type"],
    },
    {
        "name": "EligibilityCriterion",
        "description": "An eligibility rule: age group, sex, age limit, or an inclusion/exclusion criterion.",
        "synonyms": ["eligibility", "inclusion criterion", "exclusion criterion", "criterion"],
        "properties": [
            {"name": "kind", "type": "string", "required": True},
            # contracts.CriterionProps on the clause node, for reading back; optional, so the benchmark graph still
            # validates. HydraDB Cypher cannot filter on these: queries use the Constraint structure instead.
            {"name": "variable", "type": "string"},
            {"name": "operator", "type": "string"},
            {"name": "value", "type": "json"},
            {"name": "unit", "type": "string"},
            {"name": "category", "type": "string"},
            {"name": "parse_status", "type": "string"},
            {"name": "confidence", "type": "float"},
            {"name": "parser", "type": "string"},
        ],
    },
    {
        "name": "Variable",
        "description": "A normalized eligibility variable, such as eGFR or age (contracts.variable_id).",
        "synonyms": ["eligibility variable"],
    },
    {
        "name": "Constraint",
        "description": "One normalized threshold on a variable, shared by every clause that states it "
        "(contracts.constraint_name and constraint_id).",
        "synonyms": ["threshold", "eligibility constraint"],
    },
    {
        "name": "StartDate",
        "description": "A trial start date, shared by the trials that started that day; its name is the ISO date.",
        "synonyms": ["start date", "started"],
    },
    {
        "name": "TrialTitle",
        "description": "A trial's official or brief title, so a question that names a trial by title can find it.",
        "synonyms": ["title", "study title"],
    },
    {
        "name": "OutcomeSource",
        "description": "Where an outcome measure comes from: posted results or the registered protocol.",
        "synonyms": ["outcome source"],
    },
    {
        "name": "FirstPosted",
        "description": "A first-posted date, shared by the trials posted that day; its name is the ISO date.",
        "synonyms": ["first posted"],
    },
    {
        "name": "ParseStatus",
        "description": "Whether a clause was normalized: parsestatus:parsed or parsestatus:unparsed.",
        "synonyms": ["parse status"],
    },
    {
        "name": "VariableAmendment",
        "description": "That a trial amended one variable of one kind (W5.2); name '<first date>|<variable>|<kind>'.",
        "synonyms": ["variable amendment"],
    },
    {
        "name": "AmendmentEvent",
        "description": "One dated change to a trial's criterion (contracts.amendment_event_name).",
        "synonyms": ["amendment", "protocol amendment"],
    },
    {
        "name": "HistoryCoverage",
        "description": "How much of a trial's eligibility history is on disk (W5.1 coverage label).",
        "synonyms": ["history coverage"],
    },
    {"name": "Sponsor", "description": "The lead sponsor organization.", "synonyms": ["sponsor"]},
    {"name": "Phase", "description": "The trial phase, such as Phase 2.", "synonyms": ["trial phase"]},
    {
        "name": "StudyDesign",
        "description": "Allocation, intervention model, masking, and primary purpose of a trial.",
        "synonyms": ["design", "study design"],
    },
]


def _rel(rel_type: str, src: str, dst: str, *, from_max: int | None = None, synonyms: list[str] | None = None):
    rel: dict = {"type": rel_type, "from": {"types": [src]}, "to": {"types": [dst]}}
    if from_max is not None:
        rel["from"]["max_count"] = from_max
    if synonyms:
        rel["synonyms"] = synonyms
    return rel


RELATION_TYPES: list[dict] = [
    _rel("USES_INTERVENTION", "Trial", "Intervention", synonyms=["uses", "tests", "investigates"]),
    _rel("HAS_INTERVENTION_TYPE", "Intervention", "InterventionType"),
    _rel("TARGETS_CONDITION", "Trial", "Condition", synonyms=["studies", "treats"]),
    _rel("HAS_OUTCOME", "Trial", "OutcomeMeasure", synonyms=["measures", "has endpoint"]),
    _rel("HAS_DESIGNATION", "OutcomeMeasure", "OutcomeDesignation", from_max=1),
    _rel("REQUIRES_CRITERION", "Trial", "EligibilityCriterion", synonyms=["eligibility", "enrolls"]),
    # Age limits are separate relation types so an amended cutoff supersedes the old one.
    _rel("HAS_MIN_AGE", "Trial", "EligibilityCriterion", from_max=1),
    _rel("HAS_MAX_AGE", "Trial", "EligibilityCriterion", from_max=1),
    _rel("HAS_PHASE", "Trial", "Phase", from_max=1),
    # Shape A normalized criteria as graph structure (see contracts.py): queryable in HydraDB Cypher.
    _rel("HAS_CONSTRAINT", "Trial", "Constraint"),
    _rel("INCLUDES_VARIABLE", "Trial", "Variable"),
    _rel("EXCLUDES_VARIABLE", "Trial", "Variable"),
    _rel("CONSTRAINS", "EligibilityCriterion", "Constraint"),
    _rel("OF_VARIABLE", "Constraint", "Variable", from_max=1),
    _rel("HAS_PARSE_STATUS", "EligibilityCriterion", "ParseStatus", from_max=1),
    _rel("FIRST_POSTED", "Trial", "FirstPosted", from_max=1),
    # Shape A W5.2 amendments (see contracts.py).
    _rel("HAS_VARIABLE_AMENDMENT", "Trial", "VariableAmendment"),
    _rel("AMENDS_INCLUDED_VARIABLE", "VariableAmendment", "Variable", from_max=1),
    _rel("AMENDS_EXCLUDED_VARIABLE", "VariableAmendment", "Variable", from_max=1),
    _rel("HAS_EVENT", "VariableAmendment", "AmendmentEvent"),
    _rel("HAS_COVERAGE", "Trial", "HistoryCoverage", from_max=1),
    # Benchmark carry-over structure (contracts.py, W3.4).
    _rel("HAS_SOURCE", "OutcomeMeasure", "OutcomeSource", from_max=1),
    _rel("USES_INTERVENTION_TYPE", "Trial", "InterventionType"),
    _rel("STARTED", "Trial", "StartDate", from_max=1),
    _rel("HAS_TITLE", "Trial", "TrialTitle"),
    _rel("SPONSORED_BY", "Trial", "Sponsor", from_max=1),
    _rel("HAS_STUDY_DESIGN", "Trial", "StudyDesign", from_max=1),
]

SCHEMA_NAME = "trialgraph-clinical"
SCHEMA_VERSION = "1"


def build_schema() -> Schema:
    """Return the validated SelfGraph schema used for every TrialGraph write."""
    return Schema(
        name=SCHEMA_NAME,
        version=SCHEMA_VERSION,
        entities=ENTITY_TYPES,
        relations=RELATION_TYPES,
    )


SINGLE_VALUED_RELATIONS: frozenset[str] = frozenset(
    r["type"] for r in RELATION_TYPES if r["from"].get("max_count") == 1
)
