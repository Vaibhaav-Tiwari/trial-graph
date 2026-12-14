"""Chunked replace_source writes are refused on SelfGraph versions that retire earlier chunks (upstream 493d7d7a)."""

from __future__ import annotations

import pytest
import selfgraph

from trialgraph import ingest
from trialgraph.ingest import require_chunk_safe_selfgraph


def test_installed_selfgraph_allows_chunked_writes():
    # The pinned install is stock 0.3.0, which has no restate rule.
    require_chunk_safe_selfgraph(5)


def test_a_build_with_the_restate_rule_is_refused_even_if_it_reports_0_3_0(monkeypatch):
    monkeypatch.setattr(selfgraph, "__version__", "0.3.0")
    monkeypatch.setattr(ingest, "_restates_stored_text", lambda: True)
    require_chunk_safe_selfgraph(1)
    with pytest.raises(RuntimeError, match="493d7d7a"):
        require_chunk_safe_selfgraph(2)


def test_other_versions_refuse_chunked_writes_but_allow_single_calls(monkeypatch):
    monkeypatch.setattr(selfgraph, "__version__", "0.3.1")
    require_chunk_safe_selfgraph(1)
    with pytest.raises(RuntimeError, match="493d7d7a"):
        require_chunk_safe_selfgraph(2)
