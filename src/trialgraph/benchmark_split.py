"""The fixed tier_a dev/test split (Shape A plan, W3.3).

Benchmark routing is developed on the dev half only. Results are reported on the test half and on the full set,
with this split disclosed. The split depends only on question ids and the seed, so it does not change with file
order or with anything a system answered.
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from trialgraph.data_loader import QAItem

SPLIT_SEED = 20261214


def split_tier_a(items: Sequence[QAItem], seed: int = SPLIT_SEED) -> tuple[list[QAItem], list[QAItem]]:
    """(dev, test): ids sorted, then shuffled with `seed`; dev takes the first ceil(n / 2)."""
    ordered = sorted(items, key=lambda i: i.id)
    random.Random(seed).shuffle(ordered)
    cut = (len(ordered) + 1) // 2
    return ordered[:cut], ordered[cut:]


def write_split(items: Sequence[QAItem], out_dir, seed: int = SPLIT_SEED) -> dict[str, int]:
    """Write `dev.json` and `test.json` (question ids, in split order, with the seed) under `out_dir`."""
    import json
    from pathlib import Path

    dev, test = split_tier_a(items, seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, part in (("dev", dev), ("test", test)):
        (out / f"{name}.json").write_text(json.dumps({"seed": seed, "split": name, "ids": [i.id for i in part]},
                                                     indent=1) + "\n")
    return {"dev": len(dev), "test": len(test)}


if __name__ == "__main__":
    from trialgraph.config import Settings
    from trialgraph.data_loader import load_qa

    settings = Settings.from_env()
    print(write_split(load_qa("tier_a", settings), settings.reports_dir / "split"))
