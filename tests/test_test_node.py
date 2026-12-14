"""Integration tests write only to the test node: Settings.for_tests refuses the product nodes."""

from __future__ import annotations

import dataclasses

import pytest

from trialgraph.config import Settings


def test_tests_default_to_the_test_node():
    assert Settings().for_tests().hydradb_uri == "neo4j://127.0.0.1:7689"


@pytest.mark.parametrize("uri", ["neo4j://127.0.0.1:7687", "neo4j://127.0.0.1:7688", "bolt://localhost:7688"])
def test_product_nodes_are_refused(uri):
    with pytest.raises(ValueError, match="product node"):
        dataclasses.replace(Settings(), test_hydradb_uri=uri).for_tests()


def test_the_write_helper_never_points_at_a_product_node():
    from conftest import write_settings

    assert write_settings().hydradb_uri.rsplit(":", 1)[-1] not in {"7687", "7688"}


def test_indication_paths_stay_on_the_test_node():
    # ingest_indication and ingest_criteria re-point their settings with for_indication().
    s = Settings().for_tests()
    assert s.for_indication().hydradb_uri == "neo4j://127.0.0.1:7689"
