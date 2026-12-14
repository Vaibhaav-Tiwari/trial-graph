"""Namespace-wide deletes refuse real data namespaces unless explicitly overridden."""

from __future__ import annotations

import asyncio

import pytest

from trialgraph.ingest import PROTECTED_NAMESPACES, clear_namespace, require_clearable


@pytest.mark.parametrize("ns", [*sorted(PROTECTED_NAMESPACES), "trialgraph_ckd", "trialgraph_t2d", "trialgraph", "foo"])
def test_real_namespaces_are_refused_by_default(ns):
    with pytest.raises(PermissionError, match=ns):
        require_clearable(ns)


@pytest.mark.parametrize("ns", ["trialgraph_test_amendments_4737_8266e975", "trialgraph_scratch_wp_72037_3e2c79",
                                "trialgraph_scratch_sustain2", "w3agg_84716_385f1f56", "trialgraph_smoke_049698",
                                "trialgraph_test"])
def test_scratch_and_test_namespaces_are_allowed(ns):
    require_clearable(ns)


def test_override_allows_a_protected_namespace():
    require_clearable("trialgraph_eval", allow_protected=True)


def test_clear_namespace_refuses_before_touching_the_graph():
    class Graph:
        namespace = "trialgraph_ckd"

        @property
        def entities(self):
            raise AssertionError("clear_namespace read the graph before checking the namespace")

    with pytest.raises(PermissionError):
        asyncio.run(clear_namespace(Graph()))


def test_conftest_drop_entities_uses_the_guard():
    from conftest import drop_entities

    class Graph:
        namespace = "trialgraph_eval"

    with pytest.raises(PermissionError):
        asyncio.run(drop_entities(Graph()))
