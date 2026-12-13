# SelfGraph contribution: `as_of` and `known_at` on `relations.list`

Status: implemented and tested locally, not submitted. Local branch `feat/relations-list-as-of` in
`/Users/vaibhaav/oss/selfgraph`, commit `2e9c5f10`, on top of `hydra-db/selfgraph` main `ab2c77bb`.

SelfGraph's CONTRIBUTING requires an issue that a maintainer has marked `/approved` before a PR. The
submission order is: open the issue below, wait for `/approved`, then open the PR with `Closes #N`.

## Why this change

TrialGraph stores ClinicalTrials.gov protocol amendments with each version's date as `event_time`.
To list one trial's eligibility criteria as of a past date, we called
`relations.list(from_entity="trial:nct01435018", as_of=...)`. SelfGraph 0.3.0 raised
`unknown option 'as_of' for relations.list`. `retrieve`, `search`, `neighbors`, and `find_path` take
`as_of`, and `relations.list` already takes `valid_from`/`valid_to`, so the read path existed. Only the
option was missing. We worked around it with `neighbors(id, as_of=...)`.

No open issue or PR covers this. #1311 and draft PR #1376 add `as_of` to the `get` calls only.

---

## Issue text

**Title:** Feature: as_of and known_at on relations.list

`relations.list` rejects `as_of` and `known_at`. `retrieve`, `search`, `neighbors` and `find_path` accept both, and `relations.list` already accepts `valid_from`, `valid_to` and `valid_mode`.

### Reproduce

On main (`ab2c77bb`), Python 3.11, no server needed:

```python
import asyncio

import selfgraph
from selfgraph import SelfGraph, SQLiteStore


async def main():
    async with SelfGraph(store=SQLiteStore(":memory:")) as g:
        await g.entities.create("Ann", "Person")
        await g.entities.create("Acme", "Company")
        await g.entities.create("Globex", "Company")
        await g.relations.create("person:ann", "WORKS_AT", "company:acme", event_time="2024-01-01")
        await g.relations.create("person:ann", "WORKS_AT", "company:globex", event_time="2024-08-01")
        print("selfgraph", selfgraph.__version__)
        print("neighbors as_of 2024-05-01:",
              [r.to_entity for r in (await g.neighbors("person:ann", as_of="2024-05-01")).relations])
        page = await g.relations.list(from_entity="person:ann", as_of="2024-05-01")
        print("relations.list as_of 2024-05-01:", [r.to_entity for r in page.items])


asyncio.run(main())
```

Output on main:

```
selfgraph 0.3.1.dev0
neighbors as_of 2024-05-01: ['company:acme']
Traceback (most recent call last):
  ...
selfgraph.errors.ValidationError: unknown option 'as_of' for relations.list
```

`neighbors` answers the same question at the same time, so the read path exists. `relations.list` does not pass the option through.

### Why I need it

I store ClinicalTrials.gov protocol amendments with each version's date as `event_time`. To list one trial's eligibility criteria as of a past date, I call `neighbors(id, as_of=...)` today. That call stops at `limit` and has no cursor, so a trial with hundreds of criteria needs a workaround.

### Proposal

Add `as_of` and `known_at` to `relations.list` in both SDKs, to `relation list --as-of --known-at` in the CLI, and to the MCP `list_relations` tool. Pass them to `_read_at` / `ops.parseAsOf`, the path the range options use. Then `as_of` with a range raises the existing `pass as_of or a valid_from and valid_to range, not both`, and the list cursor carries both times. No new error code.

I have a branch with this change and tests in both SDKs, and can open a PR once the issue is approved.

---

## PR text

## Summary

`relations.list` takes `as_of` and `known_at` in both SDKs, the CLI (`relation list --as-of --known-at`),
and the MCP `list_relations` tool. They use the same read path as `valid_from`/`valid_to`, and the list
cursor carries both.

<details>
<summary>Implementation details</summary>

**Door:** `two-way`

**Cleanup:** `none`

**What to delete:**

### Decisions

- `list` passes `as_of` and `known_at` to `_read_at` / `ops.parseAsOf`, which `retrieve` and the range
  options already use. No new read logic and no new error code.
- `as_of` with `valid_from`/`valid_to` raises the existing `ValidationError` (`field: as_of`).
- Both times go into the cursor scope, so a cursor from one time fails on a page asked at another, as a
  range cursor does today.
- `iterate` is unchanged. It already rejects the range options, and it rejects `as_of`/`known_at` the
  same way.

### Validation

New tests, all fail on main with `unknown option 'as_of' for relations.list`:

- `tests/test_event_time_range.py::test_a_list_reads_relations_as_of_a_time_on_every_surface`: versions
  before, between, and after a revision and a supersession; `known_at` alone and with `as_of`; the
  conflict with a range; CLI `--as-of`; MCP `list_relations`.
- `tests/test_event_time_range.py::test_a_list_cursor_carries_as_of_and_known_at`.
- TypeScript mirrors both in `typescript/test/eventTimeRange.test.ts`, plus CLI and MCP checks.
- Conformance: `list_range_with_as_of` in `py_side.py` and `ts_side.ts`.

Runs on embedded Kuzu (`SELFGRAPH_TEST_STORES=kuzu`), macOS, Python 3.11, Node from `typescript/`:

| Check | Result |
|---|---|
| `python scripts/precheck.py --base origin/main` | all checks passed |
| `ruff check .`, `ruff format --check .` | passed, 298 files formatted |
| pyright via `scripts/pyright_baseline.py` | 268 errors, matching the baseline of 268 |
| `pytest` | 2657 passed, 82 skipped, 1 failed |
| `npm run typecheck` | passed |
| `npm test` | 2169 passed, 61 skipped (139 files) |
| `npx biome check` on changed files | no errors |

The one pytest failure, `test_import_cost.py::test_import_stays_within_its_time_budget_and_loads_no_optional_backend`,
fails the same way on unmodified main in this environment. `npm run lint` reports 2 unused-import errors in
`test/errors.test.ts`, which this PR does not touch.

### Limits

`relations.iterate` takes no time options, as before. `entities.list` and `preferences.list` are not
changed.

### Linked issue

Closes #<issue number after /approved>

### AI Assistance

| Model | Effort |
|-------|--------|
| Claude Opus 5.5 | Low |

### Checklist

- [ ] Implements an issue a maintainer has `/approved`.
- [x] Small and scoped to that issue.
- [x] New errors have a code and hint, the same on API, CLI, and MCP in both SDKs (see `AGENTS.md`). No new errors.
- [x] Breaking changes described below, or none.

### Breaking changes

None.

</details>

## Diff summary

13 files, 135 insertions, 10 deletions.

| File | Change |
|---|---|
| `src/selfgraph/resources/relations.py` | `as_of`, `known_at` params, docstring, allowed options, cursor scope |
| `src/selfgraph/cli.py` | `relation list --as-of --known-at` |
| `src/selfgraph/mcp/server.py` | `list_relations` args and description |
| `typescript/src/resources/relations.ts` | same as Python; `iterate` still rejects them |
| `typescript/src/cli.ts`, `typescript/src/mcp.ts` | same flags and tool args |
| `docs/retrieval.md`, `docs/cli.md`, `docs/mcp.md` | document the options |
| `tests/test_event_time_range.py`, `typescript/test/eventTimeRange.test.ts` | regression tests |
| `typescript/test/conformance/py_side.py`, `ts_side.ts` | one conformance case |
