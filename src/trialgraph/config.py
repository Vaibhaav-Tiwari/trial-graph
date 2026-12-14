"""Central settings for TrialGraph, read from the environment and an optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Pinned dataset revisions so every run reads the same QA pairs.
QA_DATASET = "Parexel/clinical-trials-qa"
QA_REVISION = "1b733a9247023d5f93148215482964a7f88f7dea"
CTGOV_API = "https://clinicaltrials.gov/api/v2/studies"


def load_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from a .env file; blank lines and # comments are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _env_file() -> Path:
    return Path(os.environ.get("TRIALGRAPH_ENV_FILE", REPO_ROOT / ".env"))


PRODUCT_PORTS = frozenset({"7687", "7688"})  # benchmark node, indication node


@dataclass(frozen=True)
class Settings:
    hydradb_uri: str = "neo4j://127.0.0.1:7687"
    hydradb_token: str = "local-development-token-32-bytes"
    # The indication (product) corpus has its own node (docker-compose.ind.yml): HydraDB's full edge scans read
    # every namespace on a node, so indication data on the benchmark node would slow every benchmark query.
    indication_hydradb_uri: str = "neo4j://127.0.0.1:7688"
    indication_hydradb_token: str = "local-development-token-32-bytes"  # Makefile INDICATION_HYDRADB_TOKEN default
    test_hydradb_uri: str = "neo4j://127.0.0.1:7689"  # docker-compose.test.yml; integration tests write only here
    test_hydradb_token: str = "local-development-token-32-bytes"  # Makefile TEST_HYDRADB_TOKEN default
    namespace: str = "trialgraph_eval"
    llm_provider: str = "anthropic"
    llm_model: str = "claude-sonnet-4-6"
    llm_api_key: str | None = None
    hf_token: str | None = None
    data_dir: Path = field(default_factory=lambda: REPO_ROOT / "data")
    reports_dir: Path = field(default_factory=lambda: REPO_ROOT / "reports")

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @classmethod
    def from_env(cls) -> Settings:
        """Build settings from the process environment, falling back to the .env file, then defaults."""
        file_values = load_env_file(_env_file())

        def get(key: str, default: str | None = None) -> str | None:
            value = os.environ.get(key) or file_values.get(key)
            return value if value else default

        data_dir = Path(get("TRIALGRAPH_DATA_DIR", str(REPO_ROOT / "data")))
        return cls(
            hydradb_uri=get("HYDRADB_URI", cls.hydradb_uri),
            hydradb_token=get("HYDRADB_TOKEN", cls.hydradb_token),
            indication_hydradb_uri=get("INDICATION_HYDRADB_URI", cls.indication_hydradb_uri),
            indication_hydradb_token=get("INDICATION_HYDRADB_TOKEN", cls.indication_hydradb_token),
            test_hydradb_uri=get("TRIALGRAPH_TEST_HYDRADB_URI", cls.test_hydradb_uri),
            test_hydradb_token=get("TRIALGRAPH_TEST_HYDRADB_TOKEN", cls.test_hydradb_token),
            namespace=get("TRIALGRAPH_NAMESPACE", cls.namespace),
            llm_provider=get("LLM_PROVIDER", cls.llm_provider),
            llm_model=get("LLM_MODEL", cls.llm_model),
            llm_api_key=get("LLM_API_KEY"),
            hf_token=get("HF_TOKEN"),
            data_dir=data_dir,
            reports_dir=Path(get("TRIALGRAPH_REPORTS_DIR", str(REPO_ROOT / "reports"))),
        )

    def for_indication(self) -> Settings:
        """These settings pointed at the indication node, so make_store and open_graph write there."""
        import dataclasses

        return dataclasses.replace(self, hydradb_uri=self.indication_hydradb_uri,
                                   hydradb_token=self.indication_hydradb_token)

    def for_tests(self) -> Settings:
        """These settings pointed at the integration-test node (7689), never a product node (7687, 7688)."""
        import dataclasses

        if self.test_hydradb_uri in (self.hydradb_uri, self.indication_hydradb_uri) or \
                self.test_hydradb_uri.rsplit(":", 1)[-1] in PRODUCT_PORTS:
            raise ValueError(f"TRIALGRAPH_TEST_HYDRADB_URI={self.test_hydradb_uri} is a product node; tests write only to "
                             "the test node (make up-test, 127.0.0.1:7689)")
        # The indication URI too: ingest_indication and ingest_criteria call for_indication() on the settings they
        # are given, which would otherwise send a test's writes to the indication node.
        return dataclasses.replace(self, hydradb_uri=self.test_hydradb_uri, hydradb_token=self.test_hydradb_token,
                                   indication_hydradb_uri=self.test_hydradb_uri,
                                   indication_hydradb_token=self.test_hydradb_token)

    def require_llm_key(self) -> str:
        if not self.llm_api_key:
            raise RuntimeError(
                f"LLM_API_KEY is not set. Put it in {_env_file()} or export it before running this step."
            )
        return self.llm_api_key


def serve_driver_options() -> dict:
    """Bolt driver limits for the web app, set deliberately: a bounded pool, and a short wait for a connection
    so a saturated node fails fast (the app reports it) instead of stalling requests. Ingest keeps the defaults."""
    return {"max_connection_pool_size": int(os.environ.get("TRIALGRAPH_POOL_SIZE", "8")),
            "connection_acquisition_timeout": float(os.environ.get("TRIALGRAPH_POOL_WAIT_S", "5")),
            "connection_timeout": float(os.environ.get("TRIALGRAPH_CONNECT_TIMEOUT_S", "5"))}


def make_store(settings: Settings, **driver_options):
    """Open a HydraDBStore for the configured node. HydraDB takes any non-empty user and the token as password."""
    from selfgraph import HydraDBStore

    return HydraDBStore(settings.hydradb_uri, auth=("neo4j", settings.hydradb_token), **driver_options)
