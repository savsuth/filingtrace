# SEC Spike A: adversarial self-audit (2026-12-22)

This is a self-audit by the implementing agent. It is not an independent review, and it
does not replace one. Its purpose was to find what the existing tests, mutation results and
review documents had not proven.

Severity scale:
- **Critical:** authorization bypass, an unaccounted SEC request, cross-scope execution, or
  silent corruption of trusted financial evidence.
- **High:** a serious concurrency, recovery, provenance or correctness failure.
- **Medium:** a bounded reliability or operational defect.
- **Low:** documentation, usability or non-security issues.

## 1. Scope and baseline

| Item | Value |
|---|---|
| Repository | `weekly-intel`, branch `master`, HEAD `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff` |
| Starting manifest | `docs/review/release-manifest.sha256`, SHA-256 `641a6f0ada5b8e7e4c938a4f1ceb2de87985f13f2d36538a406edb2c0a256e0f`. All 143 hashes verified, and the file set equalled the uncommitted set, before any change |
| Free disk | 15.23 GiB at the start (below the 20 GiB floor: no image built) |
| In scope | The SEC path (`collect/`, `spike_a/`, `chained_log.py`, settings, Docker files), and the XBRL chain (`extract/`), read in code, not from the review documents |
| Out of scope | Real SEC traffic, real authorizations, a real ledger, container runs with the current code, a real reboot, a real Linux host |

## 2. Execution paths traced

Each path was traced from `wi` (`cli.py` to `spike_a/cli.py`) through the runner. For each,
the files it touches, the database it uses, the locks it takes and what it checks first:

| Command | Reads | Writes | Database | Locks, in order | Checked first | On a dependency failure |
|---|---|---|---|---|---|---|
| `plan` | `config/` | nothing | none | none | universe matches `SPIKE_A` | Python traceback if `config/` is missing (L-13) |
| `dry-run` | `config/`; with `--mock`, the synthetic corpus | nothing | none | none | universe | same |
| `run --mock` | `config/`, the mock root | mock root (journal, store, outputs), mock ledger in the root | none | run `flock` | identity format, cutoff, free disk (refused below 20 GiB, nothing created) | refusal |
| `run --real` | `config/`, authorization file (one descriptor), state directory, run root | run root, ledger | `WI_DATABASE_URL` | run PG lock, then run `flock`; each ledger operation takes the PG ledger lock, then the ledger `flock`; the gateway takes `sec_budget` for its lifetime | root (exists, private, unsynced), identity (real, not a test domain), cutoff, disk, state directory, boot clock, ledger scope and clock agreement, plan hash and authorization terms, ledger grant | refusal before anything is created; a lost lock refuses further sends (`sec_budget`) and, since this audit, further writes (run lock) |
| `inspect` | journal, ledger (read-only), state directory | nothing | `WI_DATABASE_URL`, for real runs only | run `flock` probe, then PG run lock probe (never waited for) | none needed: it only reads | `unknown`, never `interrupted` |
| `report` | journal, store, ledger | journal (recovery, outputs event), outputs directory | for real runs | run PG lock, run `flock`, ledger lock (scope and identity) | real run needs the real backend; ledger database, cluster and identity before recovery | refusal, nothing written |
| `resume` | as `run` | as `run` | as `run` | as `run` | everything `run` checks, plus the recorded plan, scope fingerprint, source, runner version and parent link | refusal before recovery |
| `ledger [--create]`, `revoke` | state directory | ledger | `WI_DATABASE_URL` | PG ledger lock, ledger `flock` | path absolute and unsynced before creating; directory checks | refusal |
| `describe-plan` | ledger (through its lock), stage 1 for `--parent` | nothing | `WI_DATABASE_URL` | PG ledger lock | as for the ledger | refusal |

Library entry points were checked too, not only the CLI:
- `start_run`, `start_supplement`, `resume_run` and `report_run` apply every check
  themselves, without relying on the CLI.
- `open_sec_gateway` is the only place a network transport is built. Only `RealSec._network`
  calls it without a supplied transport.
- `check_universe` runs in the CLI only. The library still refuses anything outside the
  scope hard-coded in `scope.py` (`check_scope`).

## 3. Security boundaries challenged

| Boundary | What was attempted or checked | Result |
|---|---|---|
| Network | Searched `backend/src`, `deploy` and `scripts` for every HTTP client, transport, socket call, SEC URL and edgartools entry point (command in section 9) | Only `sec.py` builds a network transport. Both `build_client` callers pass a gated transport, and the default (`_NotSec`) refuses every `sec.gov` host. edgartools is not used at run time; its call sites are pinned by `test_edgar_setup.py`. `verify-edgar.sh` runs with `--network none` |
| Redirects and retries | Code review of `SecTransport`, `RunTransport` and `PoliteClient` | Each hop and retry passes the gate and the run's path pin, and is journaled and ledgered before sending |
| Authorization reuse | Code review of `execution_plan`, `load_authorization` and `LedgerState._use`; mutation suites | No path found to apply an authorization to another plan, ledger, campaign, run or parent. An id is bound to one content digest, campaign and run |
| Authorization expiry against clock rollback | Code review | Expiry is checked against the wall clock. A rolled-back host clock is refused by the ledger (`clock_inconsistent` once events exist, and `clock_disagrees` against the database server on every real ledger operation). It would work only if the operator also rolled back the database server's clock (AR-1) |
| Mutable inputs after acceptance | Code review | Request URLs come from downloaded SEC documents through the hash-bound planner, under `check_scope` (approved CIKs only), the accession and file-name patterns, the cutoff, and the run and campaign limits. Fetch, retry and validation code is recorded but not bound (L-4, unchanged) |
| Authorization file races | Existing descriptor tests re-read | One descriptor, `O_NOFOLLOW`, `fstat` checks. No race found |
| Ledger tampering | Scratch probes on temporary ledgers: a flipped byte in a middle record, two records reordered, a record duplicated, a middle record removed, the last record removed, garbage appended | All refused as `ledger_corrupt`. A torn tail is set aside, by design |
| Lock ownership | Reproduced with PostgreSQL (section 7, A-1) | **Defect found and fixed** |
| Filesystem | Code review of `chained_log.write_synced`, `write_head` and `Journal.recover` | Files are fsynced; directories are not (O-1). Hard links to ledger files are not refused; harmless, as they are the same inode |

## 4. Concurrency and crash scenarios

| Scenario | How it was checked | Result |
|---|---|---|
| Torn final record (ledger, journal) | Existing tests; scratch probe | Set aside and recorded; a torn ledger attempt was never sent |
| Corrupted, reordered, duplicated or missing records | Scratch probe | Refused as corrupt |
| Termination during reservation | Existing test (`test_a_torn_last_line_is_set_aside_and_was_never_an_attempt`) | Never counted twice; never sent |
| Termination after sending, before the answer | Existing test (`test_an_attempt_reserved_by_a_crashed_process_is_spent_and_pauses`) | Counted, and pauses 600 s |
| **Run-lock connection dies mid-session** | **New**: real PostgreSQL, `pg_terminate_backend` on the lock's backend | **A second machine could take the run while the first kept writing (A-1). Fixed** |
| Run-lock connection dies before recovery | **New**: unit tests (report, resume) and a PostgreSQL test | Refused, every file unchanged (after the fix) |
| Termination during journal recovery | Code review | A crash between the truncation and the `torn_line_set_aside` event leaves the quarantine file unrecorded (O-2) |
| Concurrent report and resume | Code review | Both take the PG run lock without waiting: one is refused |
| Host and container | Unit tests with two backends on one ledger; earlier Docker checks with the previous image | Serialised by PostgreSQL; the current code has not been run in a container |
| Database mismatch and cluster mismatch | F-2 tests (unit and PostgreSQL) | Refused before any write |
| Database lost while acquiring | Existing `test_a_database_that_never_answers_cannot_hold_the_lock` | Bounded; refused |
| Database lost during a ledger operation | Code review | The PG ledger lock is not re-checked within one operation; corruption would be detected (L-3, unchanged) |
| Repeated recovery | Code review | Idempotent: the same torn bytes go to the same quarantine name |
| Write failure or disk exhaustion | Code review; existing `test_a_failed_ledger_write_is_no_reservation_and_sends_nothing` | Ledger: refusal, state re-read. Journal: marked broken, nothing more written |
| Live process mistaken for interrupted | F-3 tests | Fixed earlier today |
| Dead process leaves a permanent lock | Code review | All locks are `flock` or PG session locks, released by the kernel or the server |

Clock and persistence scenarios (rollback, jumps, sleep and wake, reboot, VM restart, boot
id changes, host and container disagreement, database disagreement) are covered by the
synthetic-clock tests listed in `architecture.md` section 7. They were re-read, not
extended. A real reboot and a real Linux host remain untested (L-1, L-2).

## 5. XBRL and financial-data correctness

Read: `extract/instance.py`, `normalize.py`, `intervals.py` and `periods.py`, their module
contracts, and the existing adversarial fixtures (`tests/fixtures/xbrl/synthetic`, 27
documents) and property tests.

**Probes added in scratch** (numeric facts in `basic.xml`, through `read_instance_bytes`
and `normalize`):

| Input | Result |
|---|---|
| `+120000000`, surrounding whitespace, `decimals="+2"`, `decimals=" -6 "` | Accepted (valid XML Schema lexical forms) |
| `120,000,000`, `1.2E8`, full-width digits, `NaN`, `0x10`, `120_000_000` | Unresolved, `value_not_decimal` |
| `decimals="inf"` (lower case) | Unresolved, `decimals_invalid` |
| `decimals` together with `precision` | Unresolved, `precision_not_supported` |
| `-0` | Accepted as `-0` (equal to zero; no sign is invented) |

**Design checks:**
- Duplicates are grouped by semantic key (concept, entity, period, explicit dimensions,
  unit), not by context id.
- Inconsistent duplicates fail extraction (D18). Consistent ones wait for an approved D31
  selection.
- Fractions, nil facts, typed members, segment and scenario content, and unknown or
  ambiguous constructs leave facts unresolved.
- Interval arithmetic is exact, with rounding trapped.
- Periods are matched exactly against an evidence-built calendar, or refused with a reason
  code. No result is production-eligible while C7, D7/D9 and the item-type check are
  pending.

**No defect found.** This part of the audit was narrower than the SEC part:
- it relied on the existing fixtures and property tests for taxonomy imports, cycles,
  linkbase relationships and dimension defaults;
- it did not add new property tests.

No YTD-to-quarter derivation exists yet; the code provides only `intervals.difference`.
That is where future derived values must keep their intervals.

## 6. Test-suite weaknesses found

| # | Weakness | Consequence | Disposition |
|---|---|---|---|
| W-1 | `OfflineReal.run_exclusive` yielded `None`: no real-mode test held a lock that could be lost | A-1 was invisible to 1436 tests (offline and database) and 215 mutants | New `LosableLock` and PostgreSQL tests (section 7) |
| W-2 | `OfflineReal.ledger_exclusive` is a process-local lock with no database scope, so most real-mode tests skip the `lock_scope` check | Scope binding is exercised only by the `ScopedReal` and PostgreSQL tests | Documented; those tests exist |
| W-3 | "Host" and "container" in the tests are two objects in one process | The real cross-kernel behavior (`flock` not shared) is assumed, not exercised, by the suite | Documented; measured once with the previous image (2026-12-21) |
| W-4 | The `authorization()` test helper uses the production `template(plan)` | A wrong template would be wrong in the tests too. Mitigated: `load_authorization` compares every term with the plan itself | Documented |
| W-5 | Mutation suites exercise offline tests only (`-m "not db"` in `mut4b` and `mut5`) | PostgreSQL-only safeguards are checked by hand-run mutants | The A-1 and F-2 PostgreSQL tests were shown red by hand in a scratch copy |

## 7. Defects reproduced and fixed

### A-1 (High): a session did not verify that it still held its cross-machine run lock

**Defect.**
- `RealSec.run_exclusive` takes a PostgreSQL session advisory lock once.
- PostgreSQL releases that lock when the connection dies (a network drop, a server
  restart, `pg_terminate_backend`).
- The session never checked again, and `Journal.append` wrote without any check.
- On a run root shared by the Mac and a container, where `flock` does not cross, another
  machine could then resume the same run while the first session kept writing to its
  journal.

**Impact.**
- Two writers on one journal fork the chain. That is detected on the next read and needs
  manual repair.
- Downloads may repeat.
- Not Critical: every SEC attempt is still reserved in the ledger before sending, and
  `sec_budget` is re-checked before every send, so no request escapes the budget or pauses.

**Reproduction before the fix.** A script against the local PostgreSQL:
1. took the run lock with one `RealSec`;
2. terminated that lock's backend;
3. took the same run lock with a second `RealSec`, while the first context was still open.

It printed `DEFECT: a second machine took the run lock while the first session still runs`.
`assert_held` on the first lock raised `SecLockNotHeldError`, so the means of detection
already existed but was unused.

**Fix.**
- `spike_a/journal.py`: `Journal` takes an `owner` check, called before every append and
  before a recovery writes anything. A failure raises the new `RunNotHeldError` (a
  `ManifestError`), so the session ends without appending a last state.
- `spike_a/runner.py`:
  - `_held` yields the run lock's check (`_owner`, which wraps `SecLock.assert_held`).
  - `start_run`, `start_supplement`, `resume_run` and `report_run` pass it to their
    journals.
  - `_outputs` checks it before writing any output file.
- The mock (`flock` only, which cannot be lost while the process lives) passes no check.

**Regression tests.**
- `tests/unit/test_sec_hardening.py::test_a_session_that_loses_its_run_lock_writes_nothing_more`
  loses the lock at six points in a session. In each case:
  - nothing is written after the loss;
  - no last state and no outputs appear;
  - the requests SEC received equal the ledger's attempts;
  - the journal still reconciles with the ledger.
- `::test_a_run_lock_lost_before_recovery_changes_nothing`, for `report` and `resume`:
  byte-for-byte unchanged.
- `::test_a_run_lock_lost_just_before_the_outputs_writes_no_output`.
- PostgreSQL:
  `tests/integration/test_sec_ledger_lock.py::test_a_report_whose_run_lock_dies_writes_nothing_and_frees_the_run`.
  It terminates the real backend between the ledger check and the recovery, and shows
  another machine then takes the lock while the report writes nothing.

**Shown red.** With the checks removed in a scratch copy, all 9 tests (8 unit and 1
PostgreSQL) failed. Six mutants were added to `mutation/mut5.py`; results are in section 12.

## 8. Unresolved findings

| # | Severity | Finding | Evidence | Recommended disposition |
|---|---|---|---|---|
| O-1 | Low | `write_synced` fsyncs files, never their directory. A new file (ledger creation, quarantine file, `head.json.new` renamed over the head) may lose its directory entry on power loss | Code (`chained_log.py`) | A lost head rename leaves a lagging head, which is accepted. A lost ledger file refuses real runs (genesis binding). A lost quarantine file loses an incomplete record that was never acted on. Accept, or add a directory fsync after create and rename |
| O-2 | Low | A crash between the truncation in `Journal.recover` or `SecLedger._refresh` and the `torn_line_set_aside` event leaves the quarantine file unrecorded in the log | Code | The bytes stay in `*.torn-*`; nothing is counted wrongly. Accept |
| O-3 | Low | `check_head` accepts a head naming an earlier event (needed after a crash between the log append and the head rename). After such a crash, deliberately removing the last complete record would go unnoticed | Code | Requires tampering by the owner (AR-1, AR-2). Accept |
| O-4 | Medium | The current code has never run in a container, and the cross-kernel behavior (`flock` not shared, the shared PostgreSQL locks) was measured only with the previous image | Disk below the floor; W-3 | Keep the authorization host-only (BA-3) until BC-8 is done |
| O-5 | Medium | A lost PostgreSQL ledger-lock connection in the middle of one ledger operation is not re-checked before the append | Code (`campaign._exclusive`); L-3 | Detected as corruption, not silent. Accept, or re-check `assert_held` before the ledger append |

## 9. Commands and results

All from the repository root, unless noted. The `t.sh` and `cap.sh` helpers in the session
notes folder build `WI_TEST_ADMIN_DATABASE_URL` from `.env` without printing it.

```bash
git rev-parse HEAD && shasum -a 256 docs/review/release-manifest.sha256 && shasum -a 256 -c docs/review/release-manifest.sha256 | grep -vc ': OK$'
```

```bash
grep -rnE "httpx2?\.(Client|AsyncClient|get|post|request|stream|HTTPTransport|AsyncHTTPTransport)\b|urllib\.request|urlopen|http\.client|requests\.|aiohttp|socket\.(socket|create_connection)|import edgar\b|from edgar\b|sec\.gov" backend/src deploy scripts
```

Tests (helper `t.sh`, which is `pytest -q -p no:randomly -p no:cacheprovider`), from
`backend/`:

```bash
VENV=.venv zsh t.sh -m "not db" && VENV=.venv zsh t.sh -m db && VENV=.venv312 zsh t.sh -m "not db" && VENV=.venv312 zsh t.sh -m db
```

Guarded run, from `backend/`:

```bash
PYTHONPATH=../docs/review/tools/loopback_only LOOPBACK_GUARD_LOG=<log> zsh t.sh
```

Static checks, from `backend/`:

```bash
.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests && .venv/bin/pyright && .venv312/bin/pyright --pythonversion 3.12
```

From the repository root:

```bash
git diff --check 580d8b6 && node ~/.claude/tools/floor-guard.mjs
```

Mutation, from the repository root:

```bash
python3 docs/review/mutation/<suite>.py "$PWD" <empty scratch directory>
```

Each run was recorded, and a run was counted only when it was actually performed.

## 10. Test totals

| Python | Offline (`-m "not db"`) | Database (`-m db`) |
|---|---|---|
| 3.14.8 | 1220 passed | 226 passed |
| 3.12.15 | 1220 passed | 226 passed |

That is 10 more than before this audit: 9 unit cases and 1 PostgreSQL test for A-1.
Ruff, format, strict Pyright on 3.14 and 3.12, and `git diff --check` are clean.
Floor-guard reports no new suppression, skip, stub or TODO; its remaining entries are
existing `noqa` lines with stated reasons.

## 11. Loopback guard

The whole suite (offline and database) ran under `docs/review/tools/loopback_only` on Python
3.14.8: 1446 passed, 0 non-local connection attempts recorded. libpq's own sockets, which
connect only to `127.0.0.1:55432`, are outside the guard's view.

## 12. Mutation results

Every suite started with an unmodified-copy control, and every control passed (297, 362,
242 and 83 tests).

| Suite | Attempted | Caught | Survived | Timed out | Invalid |
|---|---|---|---|---|---|
| `mut5` (6 new A-1 mutants, all caught) | 94 | 93 | 1: "any platform has a clock" (equivalent: reading the boot id fails on such platforms anyway) | 0 | 0 |
| `mut4b` | 47 | 47 | 0 | 0 | 0 |
| `mut2` | 49 | 49 | 0 | 0 | 0 |
| `mut3` | 31 | 31 | 0 | 0 | 0 |

PostgreSQL-only safeguards were shown red by hand in scratch copies:
- the F-2 check removed: 2 PostgreSQL tests failed;
- the A-1 checks removed: 1 PostgreSQL test (and 8 unit tests) failed.

## 13. Readiness

**Still CONDITIONALLY READY. Not ready for a real collection.** The project is ready for
an independent review of the code as frozen by the manifest, under the existing blockers:
- BA-1: freeze the code;
- BA-2: a non-author review;
- BA-3: a host-only scope;
- BC-1 to BC-8: before any real collection, including at least 20 GiB free (15.23 GiB now)
  and a verified container run if a container is used.

This audit found a High defect that 1436 tests (offline and database) and 215 mutants had not. That is evidence
that the suite proves what it was written to prove and no more, and the independent review
should treat it accordingly.

## 14. Preservation

Checked before writing this section, against the checksum records in the session notes
folder:
- HEAD is `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff` on `master`. Nothing is staged, there
  is no stash, and nothing was committed.
- The uncommitted set is the release scope (132 entries) plus `docs/review/`, unchanged in
  membership except for the new `adversarial-audit.md`.
- Against `after-release-review.sha256` (all 132 entries), exactly 10 entries differ. These
  are the intended F-1 to F-3 and A-1 changes:
  `backend/src/weekly_intel/cli.py`, `backend/src/weekly_intel/collect/campaign.py`, `backend/src/weekly_intel/spike_a/cli.py`, `backend/src/weekly_intel/spike_a/journal.py`, `backend/src/weekly_intel/spike_a/real_sec.py`, `backend/src/weekly_intel/spike_a/runner.py`, `backend/tests/integration/test_sec_ledger_lock.py`, `backend/tests/unit/test_sec_hardening.py`, `backend/tests/unit/test_spike_a_cli.py`, `docs/spikes/real-execution.md`.
  The other 122 are byte-identical.
- `backend/pyproject.toml` and `backend/uv.lock` equal `580d8b6`, and there is no migration
  0003.
- The regenerated manifest was verified hash by hash, and against the exact file set,
  after this report was written. Its own SHA-256 is recorded in the handoff that
  accompanies this package, because a file cannot contain its own hash.

## 15. Statement

No SEC request was made. No authorization was created, modified, activated or used. No
real ledger was created; every ledger in this audit was in a temporary directory. No
collection stage ran. No Docker image was built, and no Docker data was touched. Nothing
was staged, committed, stashed, reset or pushed, and no branch was switched.

Readiness: see section 13.
