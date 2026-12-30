# Review baseline of 2026-12-23, second

It continues [the first one of that day](../review-2026-12-23/README.md), which stays unchanged.
**Nobody has reviewed this state independently.** It was written and checked by the
implementing agent.

| Item | State |
|---|---|
| Implementation commit | `f91fe5e9977c1309149d5c08db4f8fc72fb0d801` |
| Files | All 346 files tracked at that commit, in `manifest.sha256` |
| Manifest's own SHA-256 | `cffce727b2b4fe599f7bdf38f39cfc2a7969275b890a0e735f2d4f87dd36c887` |
| SEC requests made, model requests made | None |
| Authorization, real ledger | None exists |
| Real filings read | None. Every result below is from synthetic documents |

This directory was added by the next commit, because a commit cannot contain its own hash.

## Check the files

From the repository root. It compares the commit, not the working tree:

```bash
d=$(mktemp -d) && git archive f91fe5e9977c1309149d5c08db4f8fc72fb0d801 | tar -x -C "$d" && m="$PWD/docs/review-2026-12-23b/manifest.sha256" && (cd "$d" && shasum -a 256 -c --quiet "$m") && echo same
```

## What changed since the first baseline

| Commit | Subject |
|---|---|
| `6dbae42` | Collection: a few filings are looked at first, and the run stops early if the plan cannot fit |
| `055aa41` | Metrics, versions of restated amounts, segments, trends, hypothesis evaluations (migration 0007), reviewed validation, the universe report, the briefing and the API |
| `f91fe5e` | The web pages |

**Where the safeguards are touched.** `collect/`, `chained_log.py` and `deploy/` are identical to
the first baseline. In `spike_a/`:

| File | Change |
|---|---|
| `walk.py`, `probe.py` (new) | The newest and oldest report of each company are looked at first. The same requests, in another order |
| `runner.py` | Version `spike-a-runner/5`; one more stop, `projected_budget`, which cannot be resumed. The exact budget check runs earlier and more often |
| `plan.py` | Needed linkbases that are named by URL or lead nowhere are recorded as gaps |
| `authorization.py` | `probe.py` is under the planner's hash |
| `stops.py`, `journal.py`, `budget.py`, `dependencies.py`, `report.py`, `cli.py` | The new stop, its journal event, the inspection command and what is shown |

The mutation results in `docs/spikes/` belong to earlier versions of the runner. They were not
repeated for version 5.

## Questions worth a reviewer's time

1. `probe.py` stops on an estimate. Is it acceptable that three dear samples per company could
   close a campaign that would have fitted?
2. `db/vintage.py`: is an amount that a later filing states more coarsely rightly not a
   restatement?
3. `validate/reconcile.py`: can an earlier printed statement still validate a figure that a later
   filing restated?
4. `reason/hypotheses.py`: is it right that what was public when a hypothesis was written never
   counts, even if it contradicts it?
5. `publish/trends.py`: three companies, two thirds of them agreeing. These numbers are choices.

## Checks on this commit

| Check | Result |
|---|---|
| Backend tests with PostgreSQL 18, Python 3.12 and 3.14 | 2008 passed on each. One test was added after the full runs; its file was run again on both |
| Ruff, Pyright (strict) | Clean |
| Frontend lint, types, API types, build | Pass |
| Playwright | 12 passed |
| The six-company sequence of `docs/validation.md` section 4 | Every command exits 0; the second report is identical |
| The documented Docker setup, images built from this commit, on port 18080 | Loaded, and six pages answer |
