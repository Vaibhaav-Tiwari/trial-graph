"""Indication configs and their CT.gov query (plan W1.1)."""

from __future__ import annotations

from datetime import date

import pytest

from trialgraph.indications import ctgov_params, load_indication

# The corrected CKD watch in the 2026-12-14 snapshot manifest (PR #17) uses exactly this filter, so the indication
# corpus and the snapshot watch set are the same trials. Phase 1/2 records list PHASE1 and PHASE2, so
# "NOT AREA[Phase]PHASE1" keeps the precedent definition to Phase 2, 2/3 and 3.
WATCH_FILTER_2010 = ("AREA[StudyType]INTERVENTIONAL AND (AREA[Phase]PHASE2 OR AREA[Phase]PHASE3) "
                     "AND NOT AREA[Phase]PHASE1 AND AREA[StudyFirstPostDate]RANGE[2010-01-01,MAX]")


def test_params_cover_phase_2_3_all_statuses_since_2010():
    ckd = load_indication("ckd")
    assert ckd.namespace == "trialgraph_ckd"
    params = ctgov_params(ckd)
    assert params == {"query.cond": "Chronic Kidney Disease", "filter.advanced": WATCH_FILTER_2010,
                      "pageSize": "1000"}
    assert "filter.overallStatus" not in params


def test_fallback_floor_moves_the_date_only():
    params = ctgov_params(load_indication("ckd"), first_posted_from=date(2015, 1, 1))
    assert params["filter.advanced"] == WATCH_FILTER_2010.replace("2010-01-01", "2015-01-01")


def test_configs_match_the_snapshot_watch_set():
    assert load_indication("t2d").first_posted_from == date(2015, 1, 1)
    assert load_indication("nsclc").first_posted_from == date(2015, 1, 1)
    assert ctgov_params(load_indication("nsclc"))["query.cond"] == "Non-small cell lung cancer"


def test_unknown_indication_raises():
    with pytest.raises(KeyError, match="ckd"):
        load_indication("psoriasis")


def test_filter_comes_from_the_snapshot_watch_set():
    from trialgraph.snapshots import precedent_filter

    assert ctgov_params(load_indication("ckd"))["filter.advanced"] == precedent_filter(2010)
    assert ctgov_params(load_indication("t2d"))["filter.advanced"] == precedent_filter(2015)


def test_floors_and_phases_the_watch_filter_cannot_express_are_refused():
    ckd = load_indication("ckd")
    with pytest.raises(ValueError, match="January 1"):
        ctgov_params(ckd, first_posted_from=date(2015, 6, 1))
    with pytest.raises(ValueError, match="phases"):
        ctgov_params(ckd.model_copy(update={"phases": ["PHASE3"]}))
