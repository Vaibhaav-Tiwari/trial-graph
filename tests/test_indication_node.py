"""The indication (product) data lives on its own HydraDB node, apart from the benchmark node."""

from __future__ import annotations

import dataclasses

from trialgraph.config import Settings


def test_for_indication_points_at_the_second_node():
    base = Settings()
    ind = base.for_indication()
    assert ind.hydradb_uri == "neo4j://127.0.0.1:7688"
    assert ind.hydradb_token == base.indication_hydradb_token
    assert base.hydradb_uri == "neo4j://127.0.0.1:7687"
    assert dataclasses.replace(ind, hydradb_uri=base.hydradb_uri, hydradb_token=base.hydradb_token) == base


def test_indication_node_reads_its_own_environment(monkeypatch):
    monkeypatch.setenv("INDICATION_HYDRADB_URI", "neo4j://10.0.0.9:7999")
    monkeypatch.setenv("INDICATION_HYDRADB_TOKEN", "other-token")
    ind = Settings.from_env().for_indication()
    assert (ind.hydradb_uri, ind.hydradb_token) == ("neo4j://10.0.0.9:7999", "other-token")
    assert Settings.from_env().hydradb_uri != "neo4j://10.0.0.9:7999"


def test_make_up_ind_seeds_the_token_python_presents():
    import re
    from pathlib import Path

    makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
    default = re.search(r"^INDICATION_HYDRADB_TOKEN \?= (\S+)$", makefile, re.MULTILINE)
    assert default and default.group(1) == Settings().indication_hydradb_token
    assert "export INDICATION_HYDRADB_TOKEN" in makefile
    up_ind = makefile[makefile.index("\nup-ind:"):makefile.index("\ndown-ind:")]
    assert "$(INDICATION_HYDRADB_TOKEN)" in up_ind and "$(HYDRADB_TOKEN)" not in up_ind
