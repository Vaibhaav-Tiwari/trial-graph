"""Phase 0 smoke test: write, read, and numbered retrieve against HydraDBStore.

Writes to the `trialgraph_smoke` namespace only. With --eval, also runs read-only PPR retrieval and
check_answerable against the ingested `trialgraph_eval` namespace.
"""

from __future__ import annotations

import asyncio
import sys

from selfgraph import SelfGraph

from trialgraph.config import Settings, make_store


async def smoke(settings: Settings) -> None:
    async with SelfGraph(make_store(settings), namespace="trialgraph_smoke") as g:
        await g.insert.text(
            "Trial NCT00000001 uses Drug Alpha.",
            source_id="smoke:1",
            facts={
                "entities": [
                    {"id": "trial:nct00000001", "type": "Trial", "name": "NCT00000001"},
                    {"id": "intervention:drug-alpha", "type": "Intervention", "name": "Drug Alpha"},
                ],
                "relations": [
                    {"from_entity": "trial:nct00000001", "type": "USES_INTERVENTION",
                     "to_entity": "intervention:drug-alpha", "evidence": [{"quote": "Trial NCT00000001 uses Drug Alpha."}]},
                ],
            },
        )
        entity = await g.entities.get("trial:nct00000001")
        print("write+read:", entity.id, entity.type)
        result = await g.retrieve("Which intervention does NCT00000001 use?", numbered=True)
        print("retrieve(numbered=True):")
        print(result.context)


async def eval_reads(settings: Settings) -> None:
    question = "Which intervention types are used in trials with Other Pre Specified outcomes?"
    async with SelfGraph(make_store(settings), namespace=settings.namespace, max_tier="balanced") as g:
        report = await g.check_answerable(question, depth=3)
        print(f"check_answerable: verdict={report.verdict} connected={report.connected} missing={report.missing}")
        result = await g.retrieve(question, strategy="ppr", skip_hubs=True, numbered=True, budget_tokens=800)
        print(f"retrieve(ppr, skip_hubs, numbered): {len(result.evidence)} evidence records")
        print(result.context[:1200])


def main() -> int:
    settings = Settings.from_env()
    asyncio.run(smoke(settings))
    if "--eval" in sys.argv:
        asyncio.run(eval_reads(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
