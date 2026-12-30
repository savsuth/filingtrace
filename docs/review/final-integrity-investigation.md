# SEC Spike A: final journal and ledger integrity investigation (2026-12-22)

This investigation was done by the implementing agent. It is not an independent review. It
follows the adversarial self-audit (`adversarial-audit.md`) and goes deeper into its five
open findings: O-1 (directory fsync), O-2 (an unrecorded quarantine file after a crash), O-3
(removal of the last journal record), O-4 (host and container) and O-5 (the ledger's
PostgreSQL lock within one operation). The severity scale is the one in that report.

## 1. Baseline

| Item | Value |
|---|---|
| Repository | `weekly-intel`, branch `master`, HEAD `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff`; nothing staged, no stash |
| Starting manifest | `docs/review/release-manifest.sha256`, SHA-256 `33f71edf4baab0bcebf9b6a354df8cf68ed1c4efbfc9b02187323417730cb6e7`, 144 files. All hashes verified, and the file was byte-identical to the saved copy `after-adversarial-audit.sha256` in the shared notes folder |
| Free disk | 15 GiB at the start, 14.69 GiB later (below the 20 GiB floor: no image was built) |
| Database | The local `weekly-intel-db-1` container. Destructive tests used temporary databases made by the test fixtures, or advisory locks only (which leave no state) |
| Files | Every destructive experiment used temporary directories |

## 2. Outcome

| Finding | Result |
|---|---|
| O-5, ledger lock | **A real defect, worse than recorded (I-1, High). Fixed.** A ledger writer whose PostgreSQL connection died mid-operation still returned a reservation the caller would send on. Its append could fork the ledger. Its repair of an unfinished last line truncated the file to the length it had read, which erased another machine's newer events: a revocation was lost, and the chain still verified |
| O-2, recovery after a crash | **Reproduced (I-2, Low). Fixed.** Recovery is now repeatable: every copy is recorded once, nothing is lost |
| O-1, directory durability | **One operation needed it (I-3, Low). Fixed.** Every other durable write was reviewed and either needs no directory fsync or fails closed without one. A separate platform limit was found: on macOS `fsync` does not flush the drive's cache (L-17, documented, not changed) |
| O-3, removing the last record | **A precise, bounded limitation (L-16, Low).** Detection holds unless a crash has just left the head one event behind. For a run journal, the SEC ledger already acts as an independent checkpoint for attempts. No change |
| O-4, host and container | **Measured, and broken (I-4, High, not fixed in code).** A container does not reliably see what the host appends to the bind-mounted ledger: 196 of 200 reads under the shared lock saw an older `ledger.jsonl`. The host-and-container setup is declared unsupported; real execution stays on the host |

**Decision.** The integrity issues inside one machine are resolved, or bounded and
documented. The code can be frozen for independent review **with an authorization scope
limited to the host**. The container path is not merely unverified. It was measured to be
incoherent, and it needs a design change before any use. The system is not
production-ready: the blockers in section 10 remain.

## 3. Investigation 1: ledger lock ownership (O-5)

### 3.1 Every ledger operation, traced

Every operation runs inside `SecLedger._locked`. It takes the shared lock (`_exclusive`:
`SecLock.acquire` opens a new connection, takes `sec_ledger`, and reads the database scope and
the server's clock), checks the clock offset, takes `flock` on `ledger.lock`, and reads and
verifies the file (`_refresh`). Then the operation body runs, and the locks are released in
reverse order.

| Operation | Writes | Where the connection can die | Before | Now |
|---|---|---|---|---|
| Creation (`create`) | First event, head | Between the lock and the write; after the write | Not checked | Checked before the first write and after the head |
| Open, `state`, `pause` (reads) | Only a repair, if one is due | After the read | Not checked | Checked before the operation returns: a read under a lost lock is refused, so nobody decides on it |
| Repair of an unfinished last line (in `_refresh`) | Copy, cut, event | After the read; between the copy and the cut | Not checked; cut to the length read | Checked before the copy and before the event; cut only if the file is still exactly what was read |
| `join`, `revoke`, `refused` | One event | After the read; after the write | Not checked | Checked before the append and before the operation returns |
| `reserve` (attempt, or `pause_restarted`) | One event | As above | Not checked | As above |
| `answered` (outcome and pause) | One event | As above | Not checked | As above |
| Pause expiry | Nothing: computed from the events on every read | Not applicable | Not applicable | Not applicable |
| `ledger_identity` | Nothing; takes no lock | Not applicable | Read-only | Unchanged |
| Release | Nothing | During `pg_advisory_unlock` | The connection is invalidated, and PostgreSQL releases the lock when the session ends | Unchanged |

**Why the check proves ownership.** `SecLock.assert_held` asks the server whether this
connection's own backend (`pg_backend_pid()`) holds the lock now. A session advisory lock is
released only by an unlock, which the code never issues mid-operation, or by the end of the
backend. A backend that ended cannot answer, and a new backend does not hold the lock. So a
check that passes proves the lock was held continuously since it was taken, and every write
before that check was made under it. The check after the last write is what allows the
caller to act. The check before each write is what keeps a writer that already lost the
lock from writing at all.

**What stays open.** The instant between the last check and a write's system call. An
advisory lock cannot fence a file write. An append made in that instant, after another
machine has written, forks the file: two events claim the same sequence number, the ledger
refuses all traffic as corrupt, and the post-check refuses the writer. A cut made in that
instant is refused by `set_aside`, unless it falls between that function's own comparison
and its `ftruncate`. That is a gap of a few system calls, and it needs a stalled process.
Inside one machine, `flock` excludes as well, so all of this concerns two kernels only.

### 3.2 Real PostgreSQL scenarios

The test is `tests/integration/test_sec_ledger_lock.py::test_a_ledger_writer_whose_lock_dies_mid_operation_never_acts_on_it`.
Two `SecLedger` objects share one directory, each with the real ledger lock. `flock` is
turned off, as it behaves across the Mac and the Docker VM. The first object is reserving
when the server ends its connection (`pg_terminate_backend`), and the other machine then
revokes an authorization. The final check verifies every byte again.

| Where the connection died | Before the fix (scratch copy of the previous code) | After the fix |
|---|---|---|
| After the read, before the write | Reservation returned (the caller would send); ledger forked, `ledger_corrupt: ledger line 4 is corrupt or out of sequence` | `ledger_lock_lost`, nothing written; the ledger is whole and holds the revocation |
| After the write | Reservation returned; the ledger was whole | `ledger_lock_lost`: the attempt is recorded but nothing is returned, so it stays unanswered and pauses later traffic, as an unknown outcome does |
| During a repair (after the check, before the copy) | Reservation returned; **the other machine's repair event and revocation were cut, and the ledger verified with `revoked: []`** | `ledger_lock_lost`; the cut was refused because the file had changed; the revocation survives, and the line is set aside once |

Offline (mutation-visible) tests:
- `tests/unit/test_sec_hardening.py::test_a_ledger_writer_that_loses_its_lock_writes_nothing_more_and_is_refused`: the lock dies after 0 to 4 of the four checks of a reservation with a repair due. No write after the loss, a refusal every time, the attempt only where it was written, and the line set aside exactly once by whichever process got there.
- `::test_a_ledger_is_created_only_under_a_lock_still_held`.
- `tests/unit/test_torn_line_crashes.py::test_a_line_is_not_cut_once_another_writer_has_appended`.

All failed on the previous code (`DID NOT RAISE`, and an unchanged file).

### 3.3 Not changed

The gateway checks `sec_budget` before the reservation, not between the reservation and the
send. The budget and the spacing do not depend on that, because each reservation is now
proven to have been made under the ledger lock, and `reserve` enforces both. This is
recorded, not changed.

## 4. Investigation 2: journal crash consistency (O-2)

### 4.1 The sequence, before and after

| Step | Before | Now (`chained_log.set_aside`, then the owner records) |
|---|---|---|
| 1 | Copy the line to `<log>.torn-<sha12>`, fsync the file | The same |
| 2 | (nothing) | fsync the directory, so the copy's entry outlives a crash |
| 3 | `os.truncate` to the length read | Open, compare the size and the last bytes with what was read, `ftruncate` |
| 4 | Append `torn_line_set_aside` | Append one event for every copy that no event records (`chained_log.unrecorded`): this one, and any a crash left behind. A copy whose bytes do not match its name is refused, never recorded |

The ledger (`_refresh`) and the journal (`Journal.recover`) share these two functions. Each
event and state records the files already set aside (`torn_files`).

### 4.2 Crash injection

The test is `tests/unit/test_torn_line_crashes.py`. A separate process starts the recovery
and is killed at the chosen point with `os._exit`: no cleanup, no `finally`. The exit code
proves the crash happened where intended; a run where it did not would count as invalid,
never as a pass. Then the recovery runs again in the test process, and a third time. The
invariants after each restart:
- the log ends with a complete event;
- every copy on disk is recorded, exactly once, with its true sha256;
- the original unfinished bytes survive whole in one copy;
- the third run changes nothing.

| Crash point | Journal | Ledger | Before the fix (probe of the previous code, valid crash, exit 70) |
|---|---|---|---|
| Before the copy | Pass | Pass | Safe: the next recovery starts again |
| During the copy (half written) | Pass | Pass | Safe: the copy is rewritten whole under the same name |
| After the copy, before the directory sync | Pass | Pass | (no directory sync existed) |
| After the directory sync, before the cut | Pass | Pass | Safe |
| After the cut, before the event | Pass | Pass | **The copy was never recorded** (1 file, 0 recorded) |
| During the event (half a line) | Pass | Pass | **Two copies, one recorded** |
| After the event, before the head | Pass | Pass | Safe: the head lags, which is accepted |

Answers to the questions asked:
- **Lose the damaged bytes?** No, at any point: the copy is durable, directory entry included, before the cut. A power loss on macOS is the exception (L-17).
- **Lose the copy?** No.
- **Quarantine the same data twice?** The same bytes always map to the same name, so a repeated copy replaces itself and is recorded once. A crash during the event leaves a second, different copy: the half-written event. It is recorded too, as evidence.
- **Append a wrong recovery event?** No: the recorded sha256 is computed from the file's bytes, and a copy that does not match its name is refused (`test_a_set_aside_file_whose_bytes_do_not_match_its_name_is_refused`).
- **Treat an incomplete recovery as complete?** No: an unrecorded copy is recorded by the next recovery.
- **Continue from a state that cannot be rebuilt?** No: every restart verifies the whole chain and the head first.

`tests/unit/test_torn_line_crashes.py::test_the_copy_is_durable_before_the_line_is_cut`
checks the order of the system calls: copy, directory fsync, then cut.

## 5. Investigations 3 and 4: tail deletion (O-3) and durability (O-1)

### 5.1 What the chain and the head can show

Measured against the current code, in temporary directories (`o3_probe.py`, scratch):

| Case | Result |
|---|---|
| J1: the last record removed, head current | Refused: "does not match head.json" |
| J2: the last two records removed | Refused |
| J3: the last record replaced by a valid-looking event (correct sequence and previous hash) | Refused: the head names the original hash |
| J4: the same, with the head rewritten | **Accepted**: the chain is not a signature |
| J5: the head one behind (as a crash between the log's fsync and the head's rename leaves it), the last record removed | **Accepted** |
| J6: the head one behind, the last two removed | Refused |
| J7: a recovery event removed, head current | Refused |
| J8: the head one behind, a recovery event removed, then a recovery | Accepted, and the recovery records the copy again (`unrecorded`) |
| L1: the ledger's last record removed, head current | Refused (`ledger_corrupt`) |
| L2: the ledger's head one behind, its last record (a revocation) removed | **Accepted: the revocation is gone** |

**Threat model.** The head file lives next to the log. Anyone who can write one can write
the other (J4), so the chain and the head detect accidents and careless edits, never an
owner who means to rewrite history (AR-1, AR-2). The only gap that does not need the head
rewritten is J5 and L2: a crash in the instant between the log's fsync and the head's
rename, then removal of exactly the last record. That combination needs both a crash and a
deliberate edit. An accidental truncation of exactly one line at that moment is not a
credible event.

**An independent checkpoint that already exists.** For a run journal, the SEC ledger is
kept in another directory, under its own locks. On every session start, `runner.py` refuses
a run unless the journal's answered count is at most the ledger's attempts for that run,
and those attempts are at most the journal's attempts. Removing journal records that
contain attempts is therefore caught on resume. Removing only trailing outcome records is
not caught; the request is then fetched again and counted again against the budget.

**What would close J5 and L2, and why it was not done.** Writing the head first, holding the
whole next event, then appending would let a reader roll a missing last event forward from
the head. The head could then never be behind. That changes the on-disk protocol shared by
every journal and the ledger ("behind, never ahead"), and every reader. Its only gain over
J4 is against an accident that is not credible. It is recorded as an option, not
implemented.

### 5.2 Every durable write

| Operation | What a crash must not do | Current behavior | Directory fsync needed? |
|---|---|---|---|
| Journal and ledger append | Lose an event that was acted on | `O_APPEND`, then the file is fsynced before anyone acts on it. The file already exists, so its directory does not change | No |
| Head (`write_head`: temporary file, fsync, rename) | Point beyond the log | A lost rename leaves the head behind, which is accepted (5.1) | No; the cost is the J5 window |
| Copy of an unfinished line, then the cut | Lose the bytes | Now: the directory is fsynced between the copy and the cut | **Yes, added (I-3)** |
| Ledger creation (new directory, log, head) | Let a budget restart | A lost log or head refuses: `ledger_missing`, or `ledger_corrupt` for a missing head. A re-created ledger has another genesis, which the authorization does not name | No: fails closed |
| Run directory and first journal event | Allow a second use of an authorization | Single use is enforced by the ledger (`run_joined`), not the journal | No: fails closed |
| Root mode marker (`mode`) | Mix mock and real runs | An empty or lost marker is rewritten with the same mode, or refused as another mode | No |
| Document installation (`document_store.put_stream`) | Lose a document recorded as stored | The file is fsynced, hard-linked, then the directories `sha256/ab/cd` and the root are fsynced | Already done |
| Report outputs (`report._write`: unfinished directory, then rename) | Pass off a damaged output as recorded | Each output's sha256 is in the journal's `outputs` event, and `latest_summary` uses a file only if it still matches. Outputs can be rewritten from the journal | No |
| Release manifest | Not written by the code | Not applicable | Not applicable |

**The macOS limit (L-17).** `man 2 fsync` on this Mac: `fsync` moves data to the drive but
"the drive may cache"; only `fcntl(F_FULLFSYNC)` asks the drive to flush. Python's `os.fsync`
does not use it. Measured on this machine: `fsync` takes 0.02 ms (it does not reach the
device), and `F_FULLFSYNC` takes 3.0 ms (median; 90th percentile 4.0 ms). The real path makes
about 15 such calls per SEC request (ledger and journal events, heads, document), so about
45 ms against a 200 ms spacing. A kernel crash is covered by `fsync` alone. A power loss,
rare on a laptop with a battery, could lose the last events, a reserved attempt or a pause
included. This is not changed, because it cannot be reproduced here and the cost is a
choice for the user. It is recommended before a real collection (section 10).

## 6. Investigation 5: host and container (O-4)

No image was built. The existing image `weekly-intel-backend:sec-check` (2026-12-21, Python
3.14.11, the dependencies of `uv.lock`) ran the **current** source, mounted read-only at
`/src` (`PYTHONPATH`), in throwaway `--rm` containers on the Compose network. The shared
database was the server's `postgres` database, which holds only advisory locks. Nothing was
sent to SEC: the ledgers were temporary, with a mock campaign.

| Check | Result |
|---|---|
| `flock` across the boundary | The host held the ledger's `flock`; a container took it too: **not shared** (as measured on 2026-12-21) |
| Four writers on one ledger (two host processes, two containers, real `flock`, the real ledger lock), 60 attempts | Host writers took 1 to 60 exactly. Both containers refused at their first read with `ledger_corrupt: the ledger does not match ledger.head.json`. The ledger was whole afterwards (60 attempts, all answered) |
| Turn by turn: the host appends one event under the lock, then a container reads under the same lock (200 turns). The truth is published through PostgreSQL, not the files | **196 turns: an older `ledger.jsonl` with the current head. 2: an unreadable head (torn JSON). 2: current.** 0 turns where both were old and agreed |
| A new container after the writers stopped | Saw both ledgers whole |

The note in `real-execution.md` 6.3 from 2026-12-21 ("file contents are coherent") came from
strictly alternating appends, where each side writes before it reads. A container that
reads after the host appended is served `ledger.jsonl` from a cache inside the VM. The head,
replaced by a rename, comes through. Every refusal measured here failed closed, through
`check_head`. Nothing guarantees that a container never reads an older log **and** an older
head that agree. It would then reserve on an old state, and its append would fork the file.

**I-4 (High, not fixed in code).** The setup in `deploy/compose.sec.yaml` and
`real-execution.md` 6.2 does not work under Docker Desktop. Both now say it is not
supported. Fixing it would mean keeping the ledger's state where both kernels see it
coherently. The database is the obvious place, and that is an architecture change for the
user to decide. What remains unverified about containers: everything about real execution
in one. The runtime image, the mock run in a container and `verify-edgar.sh` are moot until
then.

## 7. Defects reproduced and fixed

| Id | Severity | Files | Reproduced before the fix | Shown red without the safeguard |
|---|---|---|---|---|
| I-1 | High | `collect/campaign.py` (`_still_held`, checks in `create`, `_locked`, `_refresh`, `_append`), `chained_log.py` (`set_aside` compares before it cuts) | PostgreSQL, three scenarios (3.2) | The same test and the offline tests on the previous code; mutants (section 9) |
| I-2 | Low | `chained_log.py` (`unrecorded`), `collect/campaign.py`, `spike_a/journal.py` (`torn_files`, recovery records pending copies) | Separate killed process, previous code: an unrecorded copy, and two copies with one recorded | Mutants |
| I-3 | Low | `chained_log.py` (`sync_directory` in `set_aside`) | Not reproducible without a power loss; the order is tested | Mutant: the order test fails |

Documentation: `docs/spikes/real-execution.md` 6.3, `deploy/compose.sec.yaml` (a warning
comment only), `docs/review/limitations.md` (sections 1b, BA-3, BC-8, L-3, L-11, L-16,
L-17), `README.md`, `reviewer-guide.md`. Tests:
- `tests/unit/test_torn_line_crashes.py` (new);
- three tests added to `tests/unit/test_sec_hardening.py`;
- one test added to `tests/integration/test_sec_ledger_lock.py`.

No dependency, migration, ADR decision, universe or window was changed.

## 8. Test results

Full suite with the local PostgreSQL, on the final code:

| Python | Offline (`-m "not db"`) | Database (`-m db`) | Total |
|---|---|---|---|
| 3.14.8 | 1246 | 229 | 1475 passed |
| 3.12.15 | 1246 | 229 | 1475 passed |

- Under the loopback guard (3.14.8): 1475 passed, 0 attempts to reach a non-local host.
- After a type-annotation-only edit to `test_sec_ledger_lock.py` made during that run, the file was run again with `test_torn_line_crashes.py` on both versions: 28 and 28 passed.
- New since the adversarial self-audit: 26 offline tests (18 in `test_torn_line_crashes.py`, 8 in `test_sec_hardening.py`) and 3 PostgreSQL scenarios.
- Static checks: `ruff check` and `ruff format --check` clean, `pyright` 0 errors on 3.14 and 3.12, `git diff --check` clean.
- Floor-guard: one new suppression, `# noqa: S603` in `test_torn_line_crashes.py`. It runs this interpreter on an inline test script, the same pattern as the existing tests; intended. One new `pyright: ignore[reportPrivateUsage]` in the PostgreSQL test, which patches `SecLedger._refresh` to inject the failure, as the existing test patches `runner._check_run_ledger`.

## 9. Mutation

Every harness ran an unmodified control first. A timeout or an invalid run is never counted
as a catch.

| Harness | Control | Result |
|---|---|---|
| `mut6.py` (new: I-1 to I-3) | 271 passed | 19 attempted, 19 caught, 0 survived, 0 timed out, 0 invalid |
| `mut5.py` | 305 passed | 94 attempted, 93 caught; 1 survivor, the known equivalent "any platform has a clock"; 0 timed out, 0 invalid |
| `mut4b.py` | 370 passed | 47 of 47 caught |
| `mut2.py` | 242 passed | 49 of 49 caught |
| `mut3.py` | 83 passed | 31 of 31 caught |

Two PostgreSQL-only mutants were applied by hand in scratch copies, and both were caught by
the PostgreSQL test:
- the lock loss reported as corruption (a `ledger_corrupt` message instead of `ledger_lock_lost`);
- a cut made without comparing the file (the other machine's events were cut, and the final verification refused the ledger).

The `mut6` mutant that removes the directory fsync was caught first by the crash test, whose
injected crash point no longer fired. It was confirmed separately that the system-call order
test alone catches it.

One `mut5` target became ambiguous because a new comment repeated its text. The comment was
reworded; the harness was not changed. Every target of all five harnesses matches exactly
once.

## 10. Remaining limitations and blockers

| Id | Severity | What | Why it stays |
|---|---|---|---|
| I-4 | High | A container's view of the host's ledger is stale | Needs a design decision (6). Until then: host only (BA-3) |
| L-17 | Medium | macOS `fsync` does not survive a power loss | A choice of cost; recommended before a real collection: `F_FULLFSYNC` in `write_synced` and `sync_directory` |
| L-3 | Low | The instant between the last lock check and a write (3.1) | An advisory lock cannot fence a file; cross-machine only; detected as corruption |
| L-16 | Low | J5 and L2: the last record removed after a crash left the head behind | Needs a crash plus a deliberate edit (5.1) |
| O-3 option | Not applicable | Head-first roll-forward | Recorded only (5.1) |

The blockers in `limitations.md` stand:
- BA-1: freeze the code.
- BA-2: an independent, non-author review.
- BA-3: host-only scope, now required by I-4 and no longer just a precaution.
- BC-1 to BC-7: at least 20 GiB free (14.69 GiB today), the SEC contact set by the user, the state directory, database and clock, the ledger created once, and a reviewed plan.
- BC-8: unavailable.

## 11. Manifest

`release-manifest.sha256` was regenerated from the uncommitted set, as `reviewer-guide.md`
section 1 describes. It now lists 147 files: the 133 release-scope entries and every file
of this package except the manifest itself. Every hash was verified, and the file set
equals the uncommitted set. The manifest's own SHA-256 cannot be written into a file it
covers: it is given in the handoff that accompanies this report, and saved as
`after-integrity-investigation.sha256` in the shared notes folder.

## 12. Preservation

| Check | Result |
|---|---|
| HEAD | `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff`, branch `master` |
| Staged, stashed, committed | Nothing |
| Dependencies | `backend/pyproject.toml` and `backend/uv.lock` unchanged from HEAD |
| Migrations | Only `0001_baseline_schema.py` and `0002_provenance_config_knowledge.py`; no 0003 |
| ADR decisions, universe, 16-quarter window, XBRL | Not touched |
| Against the manifest saved after the adversarial audit | 13 entries changed: 5 code and test files, `compose.sec.yaml`, `real-execution.md`, and 6 review documents. 3 were added: `test_torn_line_crashes.py`, this report, and `mut6.py`. Every other entry is byte-identical |
| Release scope against the release review's checksums | 12 entries changed (the 10 of F-1 to F-3 and A-1, plus `chained_log.py` and `compose.sec.yaml`) and 1 was added; the other 120 are identical |
| Docker | No image built; the existing containers, images and volumes are untouched; the throwaway containers were removed by `--rm`, and none is left |
| Scratch | Temporary directories under the session scratchpad only; none deleted from the project |

## 13. Statement

No request was sent to `www.sec.gov` or `data.sec.gov`. The loopback guard counted every
attempt to reach a non-local host during the test runs. No authorization was created,
modified or used. No real ledger was created: every ledger in this work was in a temporary
directory, and the container checks used a mock campaign. No collection stage ran. No Docker
image was built, and no container, image, volume or database was deleted; the throwaway
containers were started with `--rm` from an existing image. Nothing was staged, committed,
pushed, stashed or reset, and no branch was switched.
