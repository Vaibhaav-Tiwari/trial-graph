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

`relations.list` takes `valid_from`, `valid_to`, and `valid_mode`, but not `as_of` or `known_at`.
`relations.list(from_entity="person:ann", as_of="2024-05-01")` raises
`unknown option 'as_of' for relations.list` (field `as_of`). `retrieve`, `search`, `neighbors`, and
`find_path` all take both.

Use case: a graph of versioned documents (here, clinical trial protocol amendments with each version's
date as `event_time`) where the caller wants every relation of one entity as of a date. Today the only
way is `neighbors(id, as_of=...)`, which caps at a depth and a `limit` and does not page.

Proposal: add `as_of` and `known_at` to `relations.list` in both SDKs, the CLI (`relation list --as-of
--known-at`), and the MCP `list_relations` tool. They go through the same `_read_at` path as the range
options, so `as_of` with a range raises the existing `pass as_of or a valid_from and valid_to range, not
both`. The list cursor carries both times.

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
