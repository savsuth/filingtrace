# SEC Spike A: architecture for independent review

Status on 2026-12-22: implemented and tested offline. No SEC request has been sent, no
authorization or real ledger exists, and no collection stage has run. Each claim here
names the code that enforces it and the tests that pin it. Paths are relative to the
repository root. Functions are named rather than line numbers. The files themselves are
pinned by `docs/review/release-manifest.sha256`.

The design history and the operator's view are in `docs/spikes/real-execution.md` (the
real path) and `docs/spikes/spike-a-execution.md` (what Spike A collects and why). This
document is the shorter, reviewer-oriented version of the same design. Each section was
checked against the code. Where this document and those two differ, this one was checked
later.

## 0. Components

| Module | Responsibility |
|---|---|
| `backend/src/weekly_intel/collect/sec.py` | The gate: host, identity, process budget, the `sec_budget` lock, the 403/429 reaction, and the one place that builds a network transport (`open_sec_gateway`) |
| `backend/src/weekly_intel/collect/campaign.py` | The SEC ledger: campaign budget, durable pauses, cross-process spacing, unknown outcomes, authorization use and revocation |
| `backend/src/weekly_intel/collect/boot_clock.py` | Elapsed time that wall-clock changes cannot alter, with the id of the boot it belongs to |
| `backend/src/weekly_intel/collect/sec_state.py` | Where the ledger and run roots may live (local, private, not synced) |
| `backend/src/weekly_intel/chained_log.py` | Append-only, hash-chained JSONL with a head file; shared by the ledger and the run journals |
| `backend/src/weekly_intel/collect/http.py` | The general HTTP client. Its default transport refuses every `sec.gov` host |
| `backend/src/weekly_intel/collect/edgar_setup.py` | Puts edgartools behind the same gate. Not used by Spike A at run time; it matters only if edgartools is imported |
| `backend/src/weekly_intel/spike_a/authorization.py` | The execution plan, its hash, and the checks on a person-written authorization file |
| `backend/src/weekly_intel/spike_a/real_sec.py` | The real backend: ledger directory check, PostgreSQL ledger and run locks, system boot clock, gateway |
| `backend/src/weekly_intel/spike_a/mock_sec.py` | The offline backend: synthetic SEC, a mock ledger kept with its runs, a virtual clock |
| `backend/src/weekly_intel/spike_a/runner.py` | Start, supplement, resume and report. Every precondition is checked here, in order |
| `backend/src/weekly_intel/spike_a/fetch.py` | One planned request to one verified document: run stops, path pinning, size, disk, journal-before-send |
| `backend/src/weekly_intel/spike_a/journal.py` | The run journal and its replay (`RunRecord`) |
| `backend/src/weekly_intel/spike_a/cli.py` | `wi spike-a ...`. The only code that selects real mode. Mock is the default; the help says so |
| `backend/src/weekly_intel/spike_a/{scope,plan,walk}.py` | Approved scope and limits; deterministic planning of requests from downloaded documents |
| `backend/src/weekly_intel/spike_a/{validate,observe,assess,report}.py`, `extract/*`, `document_store.py` | Offline processing of downloaded bytes. Nothing there opens a socket |

## 1. SEC network boundary

**Mechanism.** Every request to SEC passes `SecTransport.handle_request` (`collect/sec.py`).
The checks run in this order:

1. https, port 443, host `www.sec.gov` or `data.sec.gov` only (`DisallowedHostError`);
2. `User-Agent` equal to the configured identity (`IdentityMismatchError`);
3. a slot from the process-wide `SecBudget`, at least 200 ms apart, held back during a 429
   pause;
4. after the wait, the `sec_budget` advisory lock still held, checked on the lock's own
   connection (`SecLock.assert_held`);
5. with a `CampaignGuard`: reservation in the SEC ledger (`SecLedger.reserve`). This step
   refuses the request, or returns a wait that sends the caller back to step 3;
6. the request is sent. The answer and any pause it causes are recorded in the ledger as one
   `answered` event.

**The only network transport.** A `SecGateway` with no `inner_factory` refuses every request
(`_NoNetwork`). `open_sec_gateway` builds `httpx2.HTTPTransport(retries=0)` only when two
conditions hold: `guard.network_allowed` is true, meaning the ledger records a live,
unrevoked grant for this run in a real campaign, and the identity is not a test address
(`require_real_identity`). Only `RealSec._network` calls `open_sec_gateway` without an
`inner_factory`. `MockSec` passes an in-process transport.

**Other clients.** `collect/http.build_client` defaults to `_NotSec`, which refuses any
`sec.gov` host or subdomain, redirects included. edgartools can be put behind the same gate
(`edgar_setup.configure_edgartools`). Spike A does not use it.

**Redirects and retries.** Each redirect hop (at most `MAX_REDIRECTS` = 3) and each retry
(`PoliteClient`, 5 attempts on 429, 5xx and connection errors) is a separate pass through
the gate. Each one is checked, spaced and counted. Above the gate, `fetch.RunTransport`
allows only the planned URL. A redirect may switch between the two SEC hosts but must keep
the path.

**Refusals are not retryable.** They raise `SecRefusalError` subclasses, which derive from
neither httpx nor OS errors, so no retry predicate retries them.

**Tests.** `tests/unit/test_sec_bypass.py`:
- `test_only_the_gate_builds_the_network_transport`
- `test_only_the_real_backend_opens_a_gateway_to_the_network`
- `test_only_the_command_line_chooses_real_mode`
- `test_no_network_without_an_authorized_run`
- `test_no_network_for_a_test_identity`
- `test_no_network_once_the_authorization_is_revoked`
- `test_the_client_for_other_sources_refuses_sec`
- `test_an_environment_proxy_gives_the_gateway_client_no_other_route`

Also `tests/unit/test_sec.py` and `tests/unit/test_edgar_setup.py`, which pins the network
call sites inside edgartools.

**Reviewer focus.** `open_sec_gateway(..., inner_factory=X)` skips both network
preconditions, because the caller supplies the transport. Its safety rests on no
production caller passing a real transport. A source-scanning test pins that.

## 2. Identity and authorization

**Identity.** `SecIdentity.parse` accepts `<name> <email>` only, in printable ASCII.

It refuses:
- the `.env.example` placeholder;
- RFC 2606 domains (`example.*`, `invalid`, `localhost`).

Real mode also refuses `.test`, `.example`, `.invalid` and `.localhost`
(`require_real_identity`, called in `runner._preflight` and in `open_sec_gateway`). The
value never appears in `repr`, logs or journals. Request headers are not kept. A 403 page
that repeats the identity is cut before it is stored.

The identity comes only from `WI_SEC_USER_AGENT`, which is unset on this machine.

**Plan.** `authorization.execution_plan` is plain data covering:
- mode, campaign, role;
- companies (ticker, CIK) and forms;
- the window (16 quarters) and cutoff;
- resource kinds and fixed URLs;
- hosts and method (GET);
- limits (600 per campaign, run limit, file bytes, free bytes, 5 per second, 3 redirects);
- parent link and target (stage 2 only);
- `ledger_id` and `ledger_genesis` (real only);
- `runner_version`;
- `planner_sha256`, the hash of `spike_a/scope.py`, `plan.py` and `walk.py`.

`plan_hash` is the SHA-256 of its canonical JSON.

**Authorization file.** A person writes it. Nothing in the code writes one: see
`test_nothing_writes_an_authorization`. `load_authorization` accepts it only if all of the
following hold.

The file itself:
- read through one descriptor (`O_NOFOLLOW|O_NONBLOCK`; `fstat` must show a regular file,
  owned by the running uid, not writable by group or others, at most 64 KiB);
- strict JSON with no repeated or unknown fields, and `permit_real_execution` exactly `true`.

Its contents:
- every listed term equals the plan's, and `plan_hash` equals the recomputed hash;
- `created_at` is no later than now plus 5 minutes;
- `expires_at` is after both `created_at` and now;
- the validity is at most 7 days;
- `max_requests` is at most 600.

**What the ledger adds** (`SecLedger.join`, `reserve`, `LedgerState._use`):
- Revocation: `wi spike-a revoke ID` appends `authorization_revoked`. It only removes
  permission, and it is checked before every attempt.
- Expiry is checked before every attempt.
- One authorization id serves one (digest, campaign, run).
- A real run without a grant cannot join.

**Tests.**
- `tests/unit/test_real_execution.py`.
- `tests/unit/test_sec_ledger.py`: `test_a_real_campaign_needs_a_live_unrevoked_grant`,
  `test_an_expired_grant_refuses_traffic_even_mid_run`,
  `test_one_authorization_serves_one_run_and_one_content`.
- `tests/unit/test_sec_hardening.py`:
  `test_an_authorization_is_checked_on_the_descriptor_it_is_read_from`,
  `test_an_authorization_for_another_ledger_binding_is_refused`.

**Trust assumption.** The authorization is a record of a human decision, not a cryptographic
credential. Anyone who can write files as the operator's user can write one. See the threat
model.

## 3. Request accounting and rate limiting

| Limit | Where enforced | Scope |
|---|---|---|
| 600 attempts per campaign, over all runs, retries and redirects | `SecLedger.reserve` (`campaign_budget`); replay refuses an attempt beyond the limit or out of order (`LedgerState._on_attempt`) | All processes and machines sharing the ledger |
| Lowest limit ever set for a campaign | `_on_run_joined`, `_on_grant_renewed` (`campaign.limit = min(...)`) | Campaign |
| Run limit (`scope.max_requests`) | `fetch.RunTransport` (`request_budget`); plan-ahead check in `runner._Execution` | Run |
| 200 ms spacing (5 per second, half SEC's published 10) | `SecBudget.acquire` within a process; `SecLedger.reserve` across processes, on the boot clock when the last attempt was on the same boot, otherwise on the wall clock plus `CROSS_CLOCK_MARGIN` (1 s) | All |
| One sender at a time | `sec_budget` advisory lock, held for the gateway's lifetime | One PostgreSQL database |

**When an attempt counts.** An attempt is recorded in the ledger before it is sent. It is
also recorded in the run journal before it is sent (`fetch`, step 5). A crash can therefore
leave counts too high, never too low.

**Reconciliation.** On every session start, the runner refuses unless
`journal.answered <= ledger.attempts <= journal.attempts` for the run.

**Refusals use no budget.** A request refused before sending is recorded as `refused` in
the ledger and journaled as refused. It uses no budget.

**Tests.** `test_sec_ledger.py`:
- `test_the_budget_survives_reopening_and_never_exceeds_the_limit`
- `test_concurrent_processes_never_take_the_same_or_one_too_many`
- `test_retries_redirects_and_failures_each_spend_one_attempt`
- `test_requests_refused_before_sending_spend_nothing`

`test_sec_hardening.py`:
- `test_a_forged_attempt_beyond_the_campaign_limit_is_corrupt`
- `test_spacing_holds_on_the_boot_clock_when_the_wall_jumps`
- `test_spacing_holds_on_the_wall_between_boots`

Database: `test_writers_without_a_shared_flock_are_kept_apart_by_postgresql`.

## 4. 403 and 429 pauses

| Event | Process reaction (`SecBudget`) | Durable reaction (ledger) | Run reaction (`fetch`) |
|---|---|---|---|
| Any 403 | Pause every grant not yet made, 600 s | `answered` with a 600 s pause: holds every process and machine | Run stops with `http_403`, not resumable; a person must look |
| 429 | Pause `Retry-After` (delta or HTTP-date), 10 s if missing or malformed, at most 600 s | Same pause, recorded | Retried by `PoliteClient` through the gate (each retry counted); still 429 after 5 attempts stops with `rate_limited` (resumable) |
| Attempt with no recorded answer, from another holder | | Treated as a 403: 600 s (`UNKNOWN_OUTCOME_PAUSE`) | |

**Pause rules.**
- A later pause can lengthen a pause, never shorten it.
- A recorded pause over 600 s (plus 1 s tolerance) is refused as corrupt on replay.

**Why every 403 gets 600 s.** SEC does not say how to tell a rate-limit 403 from a policy
403. Pausing every 403 for 600 s is the project's decision (PLAN.md 3.2).

**Tests.**
- `test_a_403_pauses_a_new_gateway_and_a_new_process`
- `test_a_second_403_restarts_the_whole_pause`
- `test_callers_waiting_together_all_wait_out_a_403`
- `test_a_403_to_our_client_holds_edgartools_in_another_process`
- `test_an_attempt_reserved_by_a_crashed_process_is_spent_and_pauses`
- the 403 and 429 cases in `test_sec.py` and `test_spike_a_runner.py`

## 5. PostgreSQL locks

All three are session advisory locks (`collect/sec.py` `SecLock`). Each is taken on a
dedicated AUTOCOMMIT connection, with a time limit. Each is released by unlock, or by
PostgreSQL when the connection or process dies. A connection whose unlock or acquire
failed is discarded, never pooled.

| Lock | Taken by | Held for | Wait |
|---|---|---|---|
| `sec_budget` | `open_sec_gateway` | The gateway's lifetime; re-checked before every send. A lost connection or lock refuses the request | 60 s |
| `sec_ledger` | Every real ledger operation (`RealSec.ledger_exclusive`, through `campaign._exclusive`) | One read-check-append. Verified with the server (`assert_held`) before every write and before the operation returns; a lost lock refuses with `ledger_lock_lost` (I-1) | 10 s |
| `spike_a_run:<run id>` | `RealSec.run_exclusive`, through `runner._held` and `start_run`; probed by `inspect` | A run's whole session; also a supplement's creation, the parent check, and `report` of a real run. Verified with the server (`assert_held`) before every journal write and before outputs are written: a lost lock ends the session with nothing more written (`RunNotHeldError`, A-1). `inspect` takes it for a moment to learn whether a session holds it elsewhere | 0 (never waited for) |

**Identity of the lock domain.** Advisory locks exclude each other only within one database
of one cluster. `SecLock._open` therefore reads:
- `current_database()@system_identifier` as `scope`;
- the server's `clock_timestamp()` to measure this machine's clock offset.

The ledger records the scope at creation and refuses any other scope (`ledger_lock_scope`).
The scope is checked before any repair is written.

**Measured.** The non-superuser roles `wi_pipeline` and `wi_api` may execute
`pg_control_system()` on this server (PostgreSQL 18.7, checked 2026-12-22). The scope
query does not need superuser.

**Tests.** `tests/integration/test_sec_lock.py` (15 tests) and
`tests/integration/test_sec_ledger_lock.py`:
- `test_a_ledger_is_bound_to_the_database_whose_lock_serialises_it`
- `test_a_real_run_is_held_in_postgresql_against_other_machines`
- `test_the_ledger_lock_measures_this_clock_against_the_servers`

## 6. Host and container coordination

**Measured facts** (2026-12-21, macOS host, Docker Desktop; `docs/spikes/real-execution.md`
6.2):
- `flock` does not cross between the macOS host and the Docker Desktop VM, in either
  direction. It does work between two containers.
- File contents seemed coherent across the boundary (600 alternating appends, all intact).
  **Measured again on 2026-12-22, they are not** for a container that reads what the host
  appended: 196 of 200 reads under the shared lock saw an older `ledger.jsonl` with the
  current head (I-4, `final-integrity-investigation.md` section 6). **The design below is
  therefore not supported; real execution stays on the host.**

**Design.**
- Host and container mount one state directory (`/data/sec`) and one run root
  (`/data/spike-a`), via `deploy/compose.sec.yaml`.
- Every ledger change runs under `sec_ledger` and the directory `flock`.
- Every real run session, and every report of a real run, runs under `spike_a_run:<id>`
  and the run `flock`.
- Both sides must use the same database. The ledger enforces this, for every command that
  writes: a run, a supplement, a resume, and a report. A report opens the run's ledger
  under the run lock before it recovers anything (`runner._check_run_ledger`). It refuses
  another database or cluster (`ledger_lock_scope`), and a ledger other than the run's
  (by id and genesis).
- `inspect` shows a real run as `interrupted` only when it can take that run's PostgreSQL
  lock, in the database of the run's ledger. When the lock is held, the run shows as
  `running`. When the lock cannot be asked or the database cannot be matched, it shows as
  `unknown` (`runner._live_state`). It writes nothing: the ledger's identity is read
  without its lock (`campaign.ledger_identity`).
- Each side's clock must be within 0.5 s of the database server's (`clock_disagrees`,
  `campaign._check_clock`, measured on every ledger operation). That keeps the two sides
  within 1 s of each other, which is the cross-machine spacing margin.
- Boot clocks of host and container cannot be compared. A pause recorded on the other side
  is restarted in full (section 7).

**Tests.**
- `test_inspect_calls_a_real_run_interrupted_only_when_no_machine_holds_it`
- `test_inspect_without_a_way_to_ask_other_machines_says_unknown`
- `test_the_inspect_command_shows_a_run_live_elsewhere_and_never_as_interrupted`
- `test_a_real_run_is_reported_only_under_the_cross_machine_run_lock`
- `test_the_report_command_holds_a_real_run_across_machines`

**Verified with the previous image** (`weekly-intel-backend:sec-check`, built 2026-12-21
from code since changed):
- same ledger id and genesis from both sides;
- budget preserved across container recreation;
- 16 of 16 distinct attempts from host plus container concurrently;
- the negative control without the PostgreSQL lock corrupts the ledger, as expected;
- the run lock is held by the host and refused in the container;
- missing, read-only and world-writable mounts are refused.

None of this has been rerun with the current code, because no image can be built below
the disk floor.

## 7. Clock and reboot behavior

**Invariant.** A clock adjustment must never end an active pause before 600 s of real
elapsed time.

**Boot clocks** (`collect/boot_clock.py`):
- macOS: `CLOCK_MONOTONIC` (counts sleep), with `kern.bootsessionuuid`.
- Linux and containers: `CLOCK_BOOTTIME`, with `/proc/sys/kernel/random/boot_id`.
- Any other platform, or an unreadable or malformed boot id, raises `BootClockError`. Real
  traffic is then refused (`clock_untrusted`), and a real run refuses before it starts.

**Rules** (`collect/campaign.py`):
- Every attempt and answer records `(boot, seconds)`.
- A hold ends only when both clocks agree it is over: on its own boot, the boot clock is
  past `until`, and the wall clock is past `wall_until` (`LedgerState.wait`).
- A hold from another boot, or with no clock, cannot be measured. The next reservation then
  appends `pause_restarted` and waits a full 600 s × (1 + `RATE_MARGIN`), unless that boot's
  own later events prove the hold over.
- A restart supersedes only earlier holds of other boots. A later pause is never hidden.
- `RATE_MARGIN` (0.001) covers NTP frequency correction (at most 500 ppm).

**Refusals.**
- A wall clock more than 1 s behind the last event refuses (`clock_inconsistent`).
- A boot clock behind what the same boot recorded refuses (`clock_untrusted`).
- On replay, a recorded boot clock going back, or malformed clock data (non-string or
  overlong boot id, bool, NaN, inf, negative), makes the ledger corrupt. A corrupt ledger
  refuses all traffic. It never restarts afresh.

**Tests.** `test_sec_hardening.py`:
- `test_a_wall_clock_set_forward_does_not_end_a_pause`
- `test_a_wall_clock_set_back_refuses_and_never_shortens`
- `test_a_reboot_restarts_the_whole_pause`
- `test_sleep_counted_by_the_boot_clock_ends_a_pause`
- `test_a_vm_whose_boot_clock_stopped_in_sleep_waits_longer_never_less`
- `test_a_pause_crosses_a_container_restart_on_the_same_vm`
- `test_host_and_container_cannot_compare_clocks_so_each_waits_in_full`
- `test_corrupt_clock_data_refuses_and_never_starts_afresh`
- `test_a_later_pause_on_another_boot_is_never_hidden_by_an_earlier_restart`

**Limit.** Reboots are simulated with fake boot ids and clocks. No real reboot was
performed (section 5.2 of `real-execution.md`).

## 8. Plan and configuration binding

| What | How it is bound |
|---|---|
| Companies, CIKs, year-end windows, week-based flags | `check_scope`: each company must equal an entry of `SPIKE_A` (dataclass equality on every field). `SPIKE_A` is in `scope.py`, which `planner_sha256` hashes |
| `config/universe.yaml` | `check_universe` runs before every `wi spike-a` command (`cli.add_spike_a_actions.guarded`); tickers and CIKs must match the enabled universe |
| Window, cutoff, forms, hosts, method, limits, parent link, target, ledger id and genesis, runner version | Fields of the plan, covered by `plan_hash`, which the authorization names |
| Planning code | `planner_sha256` in the plan |
| Everything else in the package (fetch, retry, validation) | `code_fingerprint()`, the SHA-256 of every `.py` in `weekly_intel`, recorded with each session (`code_sha256`). Not bound by the authorization |
| A resumed run | Plan recomputed and compared, field by field and by hash, with the plan recorded at creation. Scope fingerprint, source fingerprint, mode and runner version must match |

## 9. Journal and ledger crash recovery

**Format.** Both logs are `chained_log` files. Each line's hash covers the previous hash.

**Append order (head first, final hardening H-2).** The head file holds the whole last event
(`seq`, `hash`, `event`). `chained_log.append` writes it first: a temporary file, synced,
renamed over the head, and the directory synced. Then the line is appended to the log and
synced. The writer's ownership is checked before the head and again between the head and the
log. After a crash the head is never behind the log, and at most one event ahead of it.
`check_head` returns that event only if it is whole, hashes correctly and follows the log's
last event; the owner then rolls it forward into the log, under its locks. A head behind
the log, or naming another hash, is refused. Consequences:
- removing the log's last line loses nothing: the head puts it back (this closed L-16, where
  a revocation removed that way after a crash went unnoticed);
- an event that reached the head counts, whether or not its operation went on: an attempt
  counts against the budget and, unanswered, pauses traffic;
- adding an event after the head is refused;
- rewriting the head and the log together is not detected: the chain is not a signature
  (AR-1, AR-2).

**Durability (H-1).** Every sync goes through `durable.sync`: `F_FULLFSYNC` on macOS, which
asks the drive to flush its cache (`fsync` there does not), and `fsync` on Linux. A failure
raises; there is no weaker fallback. Files are opened with `O_NOFOLLOW` (H-3). Measured on
the development Mac: about 25 ms per ledger event with `F_FULLFSYNC` against 4 ms with
`fsync`, about 150 ms of sync time per SEC request. No power loss was tested.

**Recovery.**
- **Torn last line.** It is copied to `ledger.torn-<sha12>` or `journal.torn-<sha12>`,
  the directory is synced, the line is cut only if the file is still what was read, and the
  copy is recorded as `torn_line_set_aside` (I-2, I-3). If the head holds the torn event,
  it is then rolled forward and counts; otherwise it was never acted on. A copy left
  unrecorded by a crash is recorded by the next recovery, once.
- **Damaged log, mismatched head, a missing head or log, or bytes changed under a running
  process.** `ledger_corrupt` or `ManifestError`. All traffic is refused until a person
  looks. Nothing restarts a ledger: `SecLedger.create` refuses any directory holding
  `ledger*` files other than the lock file.
- **Failed ledger write or sync.** `ledger_write_failed` is a refusal. The reservation is
  not granted and nothing is sent. If the head was already written, the event is rolled
  forward later and counts.
- **Failed answer write.** The response still reaches the caller. The attempt stays
  unanswered, so it pauses later traffic for 600 s.

**Ownership before every write.** A real session's journal checks, before each append and
before a recovery writes anything, that its PostgreSQL run lock is still held, by asking
the server (`Journal.check_owner`, `runner._owner`). A lost lock raises `RunNotHeldError`,
and the session writes nothing more: no last state and no outputs. Tests:
`test_a_session_that_loses_its_run_lock_writes_nothing_more`,
`test_a_run_lock_lost_before_recovery_changes_nothing`, and the PostgreSQL test
`test_a_report_whose_run_lock_dies_writes_nothing_and_frees_the_run`.

**Reads versus repairs.** `read_events` and `inspect` never repair. Repairs
(`Journal.recover`) happen only under the run's locks:
- `resume`: run lock, then the ledger opened with its scope check, then recovery;
- `report` of a real run: the same order. It refuses another database or cluster, or
  another ledger, before recovery, with every file left as it was (F-2, resolved);
- `report` of a mock run: run `flock`, then recovery.

**Tests.**
- `test_a_report_in_another_database_refuses_before_touching_the_run`,
  `test_a_report_with_another_ledger_refuses_before_touching_the_run`, and the PostgreSQL test
  `test_a_real_report_in_another_database_refuses_and_changes_nothing`
- `test_a_torn_last_line_is_set_aside_and_was_never_an_attempt`
- `test_a_damaged_ledger_refuses_every_request`
- `test_a_removed_head_or_ledger_refuses`
- `test_a_failed_ledger_write_is_no_reservation_and_sends_nothing`
- `test_a_corrupt_ledger_never_becomes_a_fresh_budget`
- `tests/unit/test_spike_a_journal.py`

## 10. Two-stage campaign behavior

**Stage 1** (`start_run`, role `primary`) opens a campaign. A campaign has exactly one
primary run (`campaign_exists`).

**Stage 2** (`start_supplement`, role `supplemental`) extends a completed stage 1 of the
same mode, for one target: O18, NVIDIA's FY2027 10-K. It requires:
- a cutoff strictly after stage 1's;
- that stage 1 does not already hold the target;
- that stage 1's NVIDIA documents still verify against their hashes;
- a link to stage 1's completing event (number and hash), which must still match.

The supplement joins the same campaign and shares its 600-attempt budget. The ledger checks
that the parent is the campaign's primary run and anchor.

**Several supplements.** `_refuse_duplicate` runs under the parent's run lock, and under
the new run's lock from before creation. It allows only one unfinished supplement, refuses
a new one after one has collected the target, and refuses a cutoff earlier than an
existing supplement's. Each supplement is a new run, with its own authorization, journal
and outputs. It never writes into stage 1.

**Assessment scope.** The combined assessment covers stage 1 plus one stage 2.

**Tests.**
- `tests/unit/test_spike_a_stages.py` (41 tests), including the supplement cutoff order and a
  deterministic parent-lock race;
- `tests/unit/test_real_execution.py` (real-mode stages with an offline transport).

## 11. Filesystem and Docker boundaries

**State directory (ledger).**

Location:
- `WI_SEC_STATE_DIR`. The default is local: macOS
  `~/Library/Application Support/weekly-intel/sec`; Linux `$XDG_STATE_HOME/weekly-intel/sec`
  or `~/.local/state/weekly-intel/sec`.
- The image sets `/data/sec`.

`check_state_dir` requires, before any network or database use:
- an absolute path to an existing directory;
- symlinks resolved first;
- owned by this uid;
- no group or other write;
- readable and writable;
- the ledger files plain and private;
- not under `~/Library/Mobile Documents` or `~/Library/CloudStorage`, nor (macOS)
  `~/Documents` or `~/Desktop`, unless `WI_SEC_STATE_SYNC_EXCEPTION` equals the resolved
  path.

`wi spike-a ledger --create` checks the path before creating anything
(`check_new_state_dir`). It creates the directory with mode 700 and the files with mode
600.

**Run root (evidence).** Real runs have no default root: they need `--root` or
`WI_SPIKE_A_ROOT`, as an absolute path. The runner never creates the root.
`check_run_root` applies the same checks with no sync exception, at start, supplement and
resume. A root holds runs of one mode only (the `mode` marker). Mock runs keep
`data/spike-a-mock` and their own mock ledger.

**Docker.**
- `backend/Dockerfile` sets `WI_SEC_STATE_DIR=/data/sec` and deliberately creates neither
  `/data/sec` nor `/data/spike-a`. The runtime user is uid 10001 and cannot create them
  under `/data`.
- `deploy/compose.yaml` sets the variable but mounts nothing there. Real runs from the
  base stack are therefore refused.
- `deploy/compose.sec.yaml` bind-mounts `WI_SEC_STATE_HOST_DIR` and `WI_SPIKE_A_HOST_ROOT`.
  Both are required (`:?`) and use `create_host_path: false`, so Compose refuses a missing
  variable or directory.
- Pinned by `tests/unit/test_deploy_sec_state.py`.

**Limit.** Inside a container, the sync check sees only the container's paths. Whether the
host directory behind `/data/sec` is in a synced folder cannot be seen there. See L-6 in
`limitations.md`.
