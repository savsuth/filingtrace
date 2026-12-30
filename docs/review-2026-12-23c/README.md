# Review baseline of 2026-12-23, third

The state a first real campaign would run with. It continues
[the second one](../review-2026-12-23b/README.md), which stays unchanged and still describes the
early look at a few filings that this one removes. **Nobody has reviewed this state
independently.** It was written and checked by the implementing agent.

| Item | State |
|---|---|
| Implementation commit | `67aaa643a0418eaa363d47b0f47ec80749612a01` |
| Files | All 359 files tracked at that commit, in `manifest.sha256` |
| Manifest's own SHA-256 | `54efc8af603135275b78a4490979d4591605b059ecbd3b98339cfd483ffa44fc` |
| SEC requests made, model requests made | None |
| Authorization, real ledger | None exists |
| Real filings read | None. Every result below is from synthetic documents |

What is tested how, and what is open: [release-gate.md](../release-gate.md).

## Check the files

From the repository root. It compares the commit, not the working tree:

```bash
d=$(mktemp -d) && git archive 67aaa643a0418eaa363d47b0f47ec80749612a01 | tar -x -C "$d" && m="$PWD/docs/review-2026-12-23c/manifest.sha256" && (cd "$d" && shasum -a 256 -c --quiet "$m") && echo same
```

## What changed since the second baseline

| Commit | Subject |
|---|---|
| `e72fe9d` | Collection: only a proved minimum stops a run (`spike-a-runner/6`); a closed run says so |
| `39f0e4f` | Seven faults found by an independent calculation (`metrics/3`, `coverage-rules/3`) |
| `3174ca5` | Transcription and review in files of their own (`validation/3`) |
| `67aaa64` | The runbook and the release gate |

`collect/`, `chained_log.py`, `extract/`, the migrations, the API contract and the web pages are
identical to the second baseline. The plan hash is new; no authorization existed for an earlier one.

## Questions worth a reviewer's time

1. `spike_a/walk.py`, `plan.may_be_needed`: can a schema ask for a file that the upper bound does not count?
2. `analyze/compute.py`: growth over quarters a week apart in length is withheld. `PLAN.md` 5.3 asks for a warning.
3. `config/metrics.yaml`: which of the sixteen `never_negative` concepts can be negative in a real filing?
4. `db/vintage.py`: a change of basis that only one collected report shows is not detected.

## Checks on this commit

| Check | Result |
|---|---|
| Backend tests with PostgreSQL 18, Python 3.12 and 3.14 | 2189 passed on each |
| Ruff, Pyright (strict) | Clean |
| Frontend lint, types, API types, build | Pass |
| Playwright | 12 passed |
| The six-company sequence of `docs/validation.md` section 4 | Every command exits 0; the second report is identical |
| `docs/first-campaign.md`, steps 1 to 4, on a database and ledger of their own, deleted afterwards | Every command does what the page says |
| The documented Docker setup, images built from this commit, on port 18080 | Loaded, and six addresses answer |
| Collection safeguards disabled one at a time, on a copy | 300 of 301 caught; the other changes nothing. Three that need PostgreSQL were not repeated |
