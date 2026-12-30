# SEC Spike A and M1: release-candidate assessment (2026-12-22)

Written by the implementing agent. "Verified here" below means re-derived in this review
from the code and new experiments, not taken from the earlier self-audits. It is still not
an independent review: the same agent wrote the code, the tests and this assessment.

## 1. Verdict

**Ready to hand to an independent reviewer, with the scope stated below.** Not ready for real
SEC collection, and not production-ready: every result rests on synthetic data, local
tests and documentation of platform behavior. Authorization scope must be the host only.

## 2. Verified here (from code and new experiments)

| Property | How |
|---|---|
| Real execution needs `--real` and an authorization bound to the plan; resume asks for it again; a mode mismatch is refused; real mode without the shared ledger lock is refused | Read in `runner.py` (`_grant`, `resume_run`, the check at "real mode and `exclusive is None`") |
| Only `open_sec_gateway` builds a network transport (`retries=0`); the general client refuses every SEC host, redirects included; each redirect hop passes back through the gateway and is reserved | Source search for every HTTP client and transport; `collect/http.py`, `collect/sec.py` |
| Every durable write of the ledger, journal and document store goes through `durable.sync`; order is head (temporary file, sync, rename, directory sync), ownership check, log (sync); a failed or refused sync raises, never downgrades | Call paths read; system-call order test; on macOS a device that refuses `F_FULLFSYNC` raises |
| A log file's first directory entry is not synced separately, and that is covered: the head holds the first event and rolls it forward | Read; `test_a_first_event_that_reached_only_the_head_is_recovered` |
| The remaining lock window (L-3), reproduced against PostgreSQL: on one machine `flock` holds the other writer for the whole window and the ledger stays whole; across two machines the ledger forks and refuses all traffic | New test, both directions; it asserts that the other writer was still blocked during the window |
| The built image (`weekly-intel-backend:release-check`) carries the expected build provenance and keeps edgartools gated with no network | `deploy/verify-image.sh`, `deploy/verify-edgar.sh` |
| Every `WI_*` variable the code reads is documented | Source search against the documents |

## 3. Verified only by self-authored tests

- The full suite and its PostgreSQL tests, crash injection in a killed process, mutation
  harnesses (section 7). Written by the same agent; a reviewer should read the tests that
  pin S1 and S2 safeguards, not only their counts.
- Weaknesses the reviewer should know:
  - Real-mode runner tests use process-local lock fakes (`OfflineReal`, `ScopedLock`,
    `ProcessLock`), which never lose the lock. Lock loss is tested with `LosableLock` and
    against PostgreSQL. Before R-1, those fakes skipped the ledger checks entirely; now
    they declare themselves held.
  - In-process tests use `fsync` instead of `F_FULLFSYNC` (`plain_fsync`, for speed).
    `test_durable_writes.py` and every subprocess test use the real call.
  - "Host" and "container" in most tests are two objects in one process; the cross-kernel
    behavior was measured once with real containers (I-4).
  - Mutation runs are offline only; PostgreSQL-only mutants were applied by hand.
  - Eight older assertions expect a `ManifestError` or `RunRefusedError` without checking
    which one. Each is beside other assertions (files unchanged, nothing sent).

## 4. Unverified

- Any real SEC request, authorization or collection.
- Behavior on power loss (durability rests on what macOS and Linux document).
- A real reboot; a real Linux host; a network or external filesystem for the state
  directory (`flock` and `F_FULLFSYNC` may not work there; the latter is then refused).
- XBRL on real filings: every fixture is synthetic or a reduced excerpt.
- Real execution in a container: not supported (I-4).

## 5. Remaining M1 implementation tasks (PLAN.md, M1 row)

| Task | State | Can it be done offline now? |
|---|---|---|
| Universe of 20 with CIK checks, configuration snapshots | Done | Not applicable |
| SEC client with shared budget, document store | Done (gateway, ledger, store) | Not applicable |
| Period resolver (fiscal calendars, Q4 and year-to-date derivations) | Done in `extract/periods.py`, fixture-tested | Not applicable |
| XBRL extraction (instance, schema, linkbase, normalization audit) | Done, fixture-tested; decisions open (section 6) | No further work without filings |
| Point-in-time facts and their tables | Not started: needs migrations 0003 and 0004, whose schema waits on the provisional ADR decisions | No: blocked on decisions D7, D9, D35 and Spike A |
| `wi backfill` (resumable ingestion) | Not started | No: its design depends on D2 (Spike B part 2) |
| Coverage matrix v1 | Not started | No: needs the fact model |
| Golden values, identity checks, restatement tests, backfill measurements | Not started | No: need real filings |

No remaining M1 task can be completed safely offline without deciding open ADR items, which
were kept closed for this work.

## 6. Remaining Spike A and Spike B dependencies

| Item | Needs |
|---|---|
| Spike A (Company Facts against instances; namespace list; typed members; duplicates) | Real collection under an authorization (all blockers in `limitations.md` section 3) |
| D7 unknown namespace fails; D9 one taxonomy per release year | Spike A's namespace list |
| D2 extractor split | Spike B part 2 (edgartools on stored real filings, zero network) |
| D35 and C7 dimension defaults | Spike B part 2: the reader exists, the decision needs real definition linkbases. The ADR's status text was corrected in this review |

## 7. Results (final code)

| Check | Python 3.14.8 | Python 3.12.15 |
|---|---|---|
| Full suite with PostgreSQL | 1510 passed (1278 offline, 232 database) | 1510 passed (1278 offline, 232 database) |
| Under the loopback guard | 1510 passed, 0 attempts to reach a non-local host | Not run (the guard run is recorded on 3.14) |
| `pyright` (strict) | 0 errors | 0 errors |

- `ruff check` and `ruff format --check` clean; `git diff --check` clean.
- The database suite includes the migration round trip, the no-drift check and the
  downgrade refusal.

| Harness | Control | Result |
|---|---|---|
| `mut7` | 328 passed | 19 of 19 caught |
| `mut6` | 283 passed | 19 of 19 caught |
| `mut5` | 312 passed | 93 of 94 caught; 1 survivor, the known equivalent "any platform has a clock" |
| `mut4b` | 377 passed | 47 of 47 caught |
| `mut2` | 243 passed | 49 of 49 caught |
| `mut3` | 83 passed | 31 of 31 caught |

None timed out and none was invalid. Two targets were moved after R-1; every target of all
six harnesses matches exactly once.

## 8. Defects fixed in this review

- **R-1 (Medium):** a lock without `assert_held` silently disabled the ownership checks. It
  is now refused (`limitations.md` section 1d).
- **Test strength:** two refusal assertions in `test_durable_writes.py` now name their
  reason (`ledger_write_failed`).
- **Documentation:** the ADR's D35 blocker text (the reader exists).

## 9. Preservation and Git state

- `master` at `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff`; nothing staged, stashed or committed.
- Migrations 0001 and 0002 only; `pyproject.toml` and `uv.lock` unchanged from HEAD.
- `release-manifest.sha256` regenerated: 152 files (the 135 release-scope entries and this
  package except the manifest itself). Every hash verifies, and the set equals the
  uncommitted set. Its own SHA-256 is in the accompanying message and in
  `after-rc-review.sha256` in the shared notes folder.
- No SEC request, no authorization, no real ledger, no collection. Containers, images,
  volumes and databases were not deleted; the image `weekly-intel-backend:release-check`
  from the final hardening is the only one added.
