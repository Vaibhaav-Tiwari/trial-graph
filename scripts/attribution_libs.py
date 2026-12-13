"""Print the README attribution table of Python libraries from installed package metadata.

Reads the direct dependencies from pyproject.toml (plus `litellm`, which the LLM calls go through via
`selfgraph[llm]`) and takes each license from the installed distribution's metadata: the
License-Expression field, then License, then the "License ::" classifiers.

Usage: .venv/bin/python scripts/attribution_libs.py
"""

from __future__ import annotations

import re
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXTRA = ["litellm"]


def requirement_names() -> list[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    reqs = list(project["dependencies"]) + [r for group in project["optional-dependencies"].values() for r in group]
    names = [re.match(r"[A-Za-z0-9_.-]+", r).group(0) for r in reqs]
    return list(dict.fromkeys(names + EXTRA))


def license_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expr = meta.get("License-Expression")
    if expr:
        return expr.strip()
    lic = (meta.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) <= 60:
        return lic
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return " / ".join(classifiers)
    return lic.splitlines()[0][:60] if lic else "not stated in metadata"


def main() -> None:
    print("| Library | Version | License (from package metadata) |")
    print("|---|---|---|")
    for name in requirement_names():
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            print(f"| {name} | not installed | |")
            continue
        print(f"| [{dist.metadata['Name']}](https://pypi.org/project/{dist.metadata['Name']}/) "
              f"| {dist.version} | {license_of(dist)} |")


if __name__ == "__main__":
    main()
