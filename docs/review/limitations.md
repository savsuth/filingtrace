# SEC Spike A: findings, blockers and accepted limitations

Classification on 2026-12-22: **CONDITIONALLY READY.** This is unchanged from the release
review of 2026-12-21. The three findings recorded when this package was first prepared are
now resolved (section 1). Each fix has regression tests and mutants. No other code changed.

## 1. Findings from preparing this package (resolved 2026-12-22)

None of these could cause an SEC request, raise a budget or shorten a pause. Each has been
fixed, with a regression test written first and seen to fail, and with mutants in
`mutation/mut5.py` that remove the fix and are caught.

| # | Finding | Resolution | Regression tests |
|---|---|---|---|
| F-1 | The `spike-a` help text said "the Spike A runner (offline mock only)", although real mode exists behind `--real --authorization FILE` | `backend/src/weekly_intel/cli.py`, `build_parser`: the help says the offline mock is the default and SEC is reached only with `--real`. `wi spike-a --help` now has a description naming `--authorization FILE` and the SEC ledger | `tests/unit/test_spike_a_cli.py::test_the_help_tells_the_mock_from_real_execution` |
| F-2 | `wi spike-a report` on a real run held the PostgreSQL run lock in whatever database the reporting machine's `WI_DATABASE_URL` named, then recovered the journal. Nothing checked that this database (and cluster) was the one the run's other side locks in | `backend/src/weekly_intel/spike_a/runner.py`, `report_run` and the new `_check_run_ledger`. Under the run lock (PostgreSQL, then `flock`), and before `Journal.recover`, the report opens the run's SEC ledger with the shared ledger lock, as `resume_run` does. The ledger refuses a lock from another database or cluster (`ledger_lock_scope`), before any repair of its own. A ledger whose id and genesis are not the ones in the run's plan is refused too. Lock order: run lock, run `flock`, then ledger lock and ledger `flock`, the same as a resume | `tests/unit/test_sec_hardening.py::test_a_report_in_another_database_refuses_before_touching_the_run` (another database, and the same database name in another cluster; ledger made on the host side or on the container side; the journal holds an append in progress; recovery is forbidden by a spy; every file under the test directory is compared byte for byte; the matching database then recovers), `::test_a_report_with_another_ledger_refuses_before_touching_the_run`, `::test_the_report_command_holds_a_real_run_across_machines`; PostgreSQL: `tests/integration/test_sec_ledger_lock.py::test_a_real_report_in_another_database_refuses_and_changes_nothing` (two real databases on one server, in both directions) |
| F-3 | `wi spike-a inspect` decided whether a session was live by `flock` alone. On the host, it showed a session live in a container as `interrupted` | `backend/src/weekly_intel/spike_a/runner.py`, `inspect_run`, `_live_state` and `_lock_reaches_run_ledger`. For a real run whose journal says `running` and whose local `flock` is free, inspect tries the PostgreSQL run lock without waiting. If the lock is busy, the run shows as `running`. If it is free, the run shows as `interrupted` only when the lock's database matches the run's ledger, read without its lock and without repair (`campaign.ledger_identity`), and that ledger's id and genesis match the plan. If the lock cannot be asked (`RunLockUnavailableError`, new), or the database or ledger does not match, or there is no real backend, the run shows as `unknown`, never `interrupted`. `wi spike-a inspect` shows `unknown` with an explanation and `resumable: no`. Nothing is written | `tests/unit/test_sec_hardening.py::test_inspect_calls_a_real_run_interrupted_only_when_no_machine_holds_it` (busy, unavailable, another database, another cluster, free), `::test_inspect_without_a_way_to_ask_other_machines_says_unknown`, `::test_the_inspect_command_shows_a_run_live_elsewhere_and_never_as_interrupted` (the real `RealSec` against an unreachable database, then a busy lock) |

**Proof that the F-2 tests catch the defect.** With the new check removed from a scratch
copy, all 7 new F-2 tests failed. The 4 unit cases, the ledger case and the 2 PostgreSQL
cases each failed on "journal recovery began". The 12 new mutants in `mut5.py` are listed
in `reviewer-guide.md` section 6.

Also observed (environment, not code): in this checkout's `.venv`, the installed `wi`
script fails with `ModuleNotFoundError`. The editable-install `.pth` files are not picked
up, and an iCloud conflict copy `_editable_impl_weekly_intel 2.pth` sits next to the
original. pytest is unaffected (`pythonpath = ["src"]`). A reviewer should install with
`uv sync --frozen` in a checkout outside iCloud.

## 1a. Found by the adversarial self-audit (2026-12-22)

| # | Finding | Resolution | Regression tests |
|---|---|---|---|
| A-1 (High) | A session took its cross-machine PostgreSQL run lock once and never checked it again. PostgreSQL releases a session lock when its connection dies, so another machine could take the run while the first session kept writing its journal. Reproduced against the local server with `pg_terminate_backend` | `Journal` checks an `owner` before every write and before a recovery writes anything. Real sessions pass the run lock's `SecLock.assert_held` (`runner._owner`). A lost lock raises `RunNotHeldError`, and the session ends with nothing more written: no last state, no outputs | `tests/unit/test_sec_hardening.py::test_a_session_that_loses_its_run_lock_writes_nothing_more` (six loss points), `::test_a_run_lock_lost_before_recovery_changes_nothing` (report, resume), `::test_a_run_lock_lost_just_before_the_outputs_writes_no_output`; PostgreSQL `tests/integration/test_sec_ledger_lock.py::test_a_report_whose_run_lock_dies_writes_nothing_and_frees_the_run`. All 9 failed with the check removed |

The open findings O-1 to O-5 from the same audit are in `adversarial-audit.md` section 8.

## 1b. Found by the final integrity investigation (2026-12-22)

Full evidence in `final-integrity-investigation.md`. Each fix was reproduced first and shown red without its safeguard.

| Id | Defect | Fix | Regression tests |
|---|---|---|---|
| I-1 (High) | The ledger's PostgreSQL lock (`sec_ledger`) was taken per operation and never checked again. A writer whose connection died mid-operation still reserved (the caller would send), its append could fork the ledger, and its repair of an unfinished last line truncated to the length it had read, which erased another machine's newer events: a revocation was lost and the chain still verified. Reproduced against PostgreSQL with `pg_terminate_backend` | `campaign.py`: the lock is checked with the server (`assert_held`) before every write (append, repair, creation) and once more before an operation returns; a lost lock refuses with `ledger_lock_lost`. `chained_log.set_aside` cuts an unfinished line only if the file is still exactly what was read | PostgreSQL `tests/integration/test_sec_ledger_lock.py::test_a_ledger_writer_whose_lock_dies_mid_operation_never_acts_on_it` (after the read, after the write, during a repair); `tests/unit/test_sec_hardening.py::test_a_ledger_writer_that_loses_its_lock_writes_nothing_more_and_is_refused` (five loss points), `::test_a_ledger_is_created_only_under_a_lock_still_held`; `tests/unit/test_torn_line_crashes.py::test_a_line_is_not_cut_once_another_writer_has_appended` |
| I-2 (Low, was O-2) | A crash between cutting an unfinished line and recording it left the copy unrecorded; a crash during the recording event left two copies, one recorded | Recovery records every copy that no event records (`chained_log.unrecorded`), each once, and refuses a copy whose bytes do not match its name | `tests/unit/test_torn_line_crashes.py` (seven crash points in a separate, killed process, for the journal and the ledger, then two restarts) |
| I-3 (Low, was part of O-1) | The copy's directory entry was not made durable before the original bytes were cut | `set_aside` fsyncs the directory between the copy and the cut | `tests/unit/test_torn_line_crashes.py::test_the_copy_is_durable_before_the_line_is_cut` |
| I-4 (High, not fixed) | A container does not reliably see what the host appends to a bind-mounted ledger under Docker Desktop: under the shared lock, 196 of 200 reads saw an older `ledger.jsonl` with the current head | None in code. The host-and-container shared ledger is declared unsupported (`real-execution.md` 6.3, `deploy/compose.sec.yaml`); real execution stays on the host (BA-3) | Measured with the existing `sec-check` image and the current source mounted read-only; see the report, section 6 |

## 1c. Final hardening (2026-12-22)

Full detail in `independent-review-handoff.md` and `architecture.md` section 9.

| Id | Change | Why | Regression tests |
|---|---|---|---|
| H-1 | `durable.sync`: `F_FULLFSYNC` on macOS, `fsync` on Linux, for every file and directory sync of the journal, ledger and document store. A failure raises; no weaker fallback | macOS `fsync` does not flush the drive's cache (was L-17) | `tests/unit/test_durable_writes.py` (platform call, refused flush on a device, failed sync on head and log for the ledger and the journal, the real call end to end) |
| H-2 | Head-first appends: the head holds the whole last event and is written (and its directory synced) before the log; ownership is checked again between the two; a head one event ahead is rolled forward if whole and chained; a head behind the log is refused | Removing the last record after a crash went unnoticed and could drop a revocation (was L-16) | `test_sec_ledger.py::test_the_last_event_removed_is_restored_from_the_head_never_lost`, `test_spike_a_journal.py::test_the_last_line_removed_is_restored_from_the_head`, `test_durable_writes.py` (order, tampered or unchained head event refused, first event only in the head, no roll-forward without the lock), `test_torn_line_crashes.py` (nine crash points, killed process), PostgreSQL `between_the_head_and_the_log` |
| H-3 | `O_NOFOLLOW` on every durable write | A link in place of a ledger or journal file was written through | `test_durable_writes.py::test_a_symbolic_link_is_never_written_through` |

## 1d. Found by the release-candidate review (2026-12-22)

| Id | Defect | Fix | Regression tests |
|---|---|---|---|
| R-1 (Medium) | `campaign._still_held` and `runner._owner` skipped their check silently when the lock object had no `assert_held`. Production's `SecLock` has it, but a wrapper that hid it would have turned off every ledger and run-lock ownership check without a sound. The test fakes (`OfflineReal`'s ledger lock, `ScopedLock`, `nullcontext`) relied on that skip, so most real-mode unit tests never exercised a ledger lock check (W-1 was wider than recorded) | A lock that cannot be asked is refused (`ledger_lock_lost`, or `RunRefusedError`); `None`, meaning no shared lock (the mock's `flock`), is unchanged. The fakes now declare themselves held (`ProcessLock`, `ScopedLock.assert_held`) | `test_sec_hardening.py::test_a_lock_that_cannot_be_asked_is_refused_never_trusted`; two mutants in `mut7` |

The remaining lock window (L-3) was reproduced against PostgreSQL
(`test_sec_ledger_lock.py::test_the_remaining_lock_window_is_closed_by_flock_on_one_machine_and_detected_on_two`):
on one machine the other writer is held by `flock` for the whole window, then rolls the
stranded event forward, and the ledger is whole; across two machines the ledger forks and
refuses every request. Host-only scope (BA-3) is therefore sufficient, provided the state
directory is on a local filesystem where `flock` works (BC-3).

## 2. Blockers before the authorization review

| # | Blocker | Owner |
|---|---|---|
| BA-1 | Freeze the reviewed code: commit the files listed in `release-manifest.sha256`, or hand over a copy whose files match it. Today everything since `580d8b6` is uncommitted | The user |
| BA-2 | An independent review by someone other than the authoring sessions. Every review so far was done by the sessions that wrote the code. Minimum depth: the security-critical and execution-control files (tiers S1 and S2 in `scope-and-inventory.md`), with `reviewer-guide.md` | The user, plus a reviewer |
| BA-3 | State the scope of any authorization as host-only. A container's view of the shared ledger was measured as stale (I-4), so the host-and-container setup is not supported, whatever the image | The user |
| BA-4 | The reviewer checks the F-1 to F-3 fixes (section 1) as part of BA-2 | Reviewer |

## 3. Blockers before the first real collection

These come after the authorization review has passed.

| # | Blocker | How it is enforced or checked |
|---|---|---|
| BC-1 | At least 20 GiB free on the run root's volume. There were 14.69 GiB on 2026-12-22 | `runner._preflight` refuses below `min_free_bytes`; `fetch` re-checks during downloads |
| BC-2 | The user sets `WI_SEC_USER_AGENT` to a real name and contact | `SecIdentity.parse` and `require_real_identity` refuse otherwise |
| BC-3 | Create the local state directory and the run root (mode 700, outside synced folders) and set `WI_SPIKE_A_ROOT` | `check_state_dir` and `check_run_root` refuse otherwise |
| BC-4 | Choose the database first: point `WI_DATABASE_URL` at the `weekly_intel` database. The ledger records the database at creation and refuses any other, for its whole life | `ledger_lock_scope` |
| BC-5 | The host clock synchronized (NTP), within 0.5 s of the database server's | `clock_disagrees` |
| BC-6 | `wi spike-a ledger --create`, once. Record the ledger id and genesis | `ledger_exists` stops a second creation |
| BC-7 | `wi spike-a describe-plan --campaign ID --as-of DATE`; a person reviews the plan and writes the authorization (valid at most 7 days) | `load_authorization` |
| BC-8 | Not available until I-4 is resolved by a design change and measured again. Before I-4 it read: only for a run from a container, rebuild the image (needs the disk), run `deploy/verify-edgar.sh`, repeat the host and container checks of `real-execution.md` 6.2 with the new image, complete one mock run in the container, and run `wi spike-a ledger` once on the host against the same directory. The last step proves the host directory is local, which the container cannot see (L-6) | Manual |

## 4. Accepted limitations

| # | Limitation | Why it is acceptable | Reference |
|---|---|---|---|
| L-1 | Reboots are tested only with simulated boot ids and clocks | Both possible outcomes are safe: the pause restarts in full, or the clock is refused | `real-execution.md` 5.2; AR-4 |
| L-2 | No real Linux host was tested; only the Docker Desktop VM's Linux kernel | Same code path (`CLOCK_BOOTTIME`, `boot_id`); any other failure to read refuses | `boot_clock.py` |
| L-3 | The ledger lock is checked before every write, between an event's head and its log (H-2), and before an operation returns (I-1). The interval from the check before the head to the head's rename stays open: an advisory lock cannot fence a file write | A head written there by a writer that lost the lock disagrees with the other writer's log, which refuses all traffic. Cross-machine only, and host-only scope (BA-3) has one machine: `flock` excludes as well | `campaign.py` `_still_held`; `chained_log.append` |
| L-4 | Fetch, retry and validation code is recorded (`code_sha256`), not bound by the authorization | The budget, pauses, host and path rules cap any code's effect | AR-3 |
| L-5 | The combined assessment covers stage 1 plus one stage 2 | Each later supplement is its own run with its own assessment | `spike-a-execution.md` 11 |
| L-6 | Inside a container, the sync check cannot see whether the host directory behind `/data/sec` or `/data/spike-a` is in a synced folder | BC-8 requires a host-side check of the same directory | `sec_state.py` |
| L-7 | A ledger deliberately copied back by its owner cannot be detected | No external counter; documented restore procedure | AR-2; `real-execution.md` 6.5 |
| L-8 | The live `weekly_intel` database is at Alembic revision 0001; the code's head is 0002. Nothing was applied | Spike A uses PostgreSQL only for advisory locks and the scope query | `real-execution.md` 9 |
| L-9 | The PostgreSQL run lock is keyed by run id, not by root. Two roots holding runs with the same id exclude each other | Fails closed: the second is refused as busy | `real_sec.py` `run_exclusive` |
| L-10 | edgartools is gated through private API pinned to exact versions | Spike A does not use edgartools. A version change fails `test_edgar_setup.py` | `edgar_setup.py` |
| L-11 | Mutation testing used 259 hand-written mutants in six suites, not a mutation tool. One survivor is equivalent ("any platform has a clock": the boot id read fails on such platforms anyway) | Targets were chosen per safeguard; every run starts with an unmodified control | `reviewer-guide.md` 6 |
| L-12 | Pauses can last longer than strictly needed (full restart across boots, NTP margin, VM clock stopped in sleep) | Longer pauses are always safe for SEC's policy | AR-5 |
| L-13 | `wi spike-a` commands read `config/` relative to the current directory. Run from another directory they stop with a Python traceback instead of a refusal | Nothing is created or sent; it is a usability issue | `universe.py`, `spike_a/cli.py` |
| L-14 | To tell whether a real run is live elsewhere, `inspect` takes the PostgreSQL run lock for a moment, without waiting. A start or resume of that run on another machine at the same moment is refused as busy | Fails closed: the other command can simply be run again. Taking the lock for a moment is how `flock` is already checked (`is_locked`) | `runner._live_state` |
| L-16 | Resolved by H-2: the last record removed from the log is put back from the head. Removing it from the log and the head together is not detected (AR-1, AR-2) | The chain is not a signature | `chained_log.py` |
| L-17 | Resolved by H-1 in code. No power loss was tested: durability rests on what the platforms document | Measured cost: about 25 ms per ledger event, about 150 ms of sync time per SEC request | `durable.py` |
| L-15 | A report of a real run needs the run's SEC ledger reachable (`WI_SEC_STATE_DIR`), the database it is serialised in, and a readable boot clock, as a resume does | That is what binds the report to the other side's lock domain; without them it refuses and changes nothing | `runner._check_run_ledger` |
