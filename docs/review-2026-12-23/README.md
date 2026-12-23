# Review baseline of 2026-12-23

What a reviewer of the current implementation should look at, and how to know they have it.
**Nobody has reviewed this state independently.** It was written and checked by the
implementing agent.

| Item | State |
|---|---|
| Implementation commit | `e5ba6fa38d083f6e1a5011f3c7a5432c8d483ed7` |
| Files | All 331 files tracked at that commit, in `manifest.sha256` |
| Manifest's own SHA-256 | `6f5b38f9e78275e15cf6e6fffd69421fa8d2342d34c4dcef592a3e6a6edcfae5` |
| Earlier package | `../review/`, whose manifest covers commit `8beea83` only and is unchanged |
| SEC requests made | None |
| Authorization, real ledger | None exists |
| Real filings read | None. Every result below is from synthetic documents |

This directory was added by the next commit, because a commit cannot contain its own hash.

## Check the files

From the repository root. It compares the commit, not the working tree:

```bash
d=$(mktemp -d) && git archive e5ba6fa38d083f6e1a5011f3c7a5432c8d483ed7 | tar -x -C "$d" && m="$PWD/docs/review-2026-12-23/manifest.sha256" && (cd "$d" && shasum -a 256 -c --quiet "$m") && echo same
```

## What changed since the earlier package

`git diff --stat 8beea83 e5ba6fa38d083f6e1a5011f3c7a5432c8d483ed7` lists everything. In order:

| Commits | Subject |
|---|---|
| `cfb4a1c` | The product: ingest, facts, metrics, briefings, API, web app |
| `9186d3b` to `b2806c5` | Taxonomy resolution, the bridge from a run to packages, validation, briefing basis |
| `e5ba6fa38d083f6e1a5011f3c7a5432c8d483ed7` | The collection plan covers the definitions of every filing |

**Where the safeguards are touched.** `collect/` and `chained_log.py` are identical to
`8beea83`. In `spike_a/` only the last commit changes anything:

| File | Change |
|---|---|
| `plan.py`, `walk.py` | More requests are planned, and schemas are fetched before other files |
| `authorization.py` | The plan's text of resources, and more code under the planner's hash. No check changed |
| `runner.py` | The version, `spike-a-runner/4` |
| `budget.py`, `dependencies.py` | New: the estimate, and the inventory per filing. Neither can send or allow a request |
| `report.py`, `cli.py` | They show the two |
| `mock_sec.py` | Synthetic filings with less usual schemas |

## Questions worth a reviewer's time

1. Is `extract/linkbase_needs.py` right that only definition linkbases, and references that do
   not say what they hold, can change a fact?
2. Can the dependency phase of `walk.py` plan differently on a resume?
3. Is the margin in `docs/spikes/spike-a-execution.md` section 4 enough for real traffic? A stop
   at the limit closes the campaign.
4. Is it right that one lasting damaged document keeps a whole run from being packaged?

## Checks on this commit

| Check | Result |
|---|---|
| Backend tests, Python 3.12, with PostgreSQL 18 | 1807 passed |
| Backend tests, Python 3.14, with PostgreSQL 18 | 1807 passed: one failed in the full run because of a wrong expectation in the test, which was corrected, and its file was run again in full |
| Ruff, Pyright (strict) | Clean |
| Frontend lint, types, API types, build | Pass |
| Playwright | 9 passed |
| The six-company sequence of `docs/validation.md` section 4 | Every command exits 0; the second report is identical |

The Docker image was not built again. Nothing under `deploy/` changed.
