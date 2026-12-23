# SEC Spike A: threat model

Scope: the path from `wi spike-a` to SEC and back, and the state that controls it. The
analysis of downloaded XBRL (`extract/*`) appears only where it touches that path. The
mechanisms are described in `architecture.md`, cited here by section number (§).

## 1. What must be protected

| Asset | Why it matters | Where it lives |
|---|---|---|
| A1. SEC's access policy and the operator's standing with SEC | A rate-limit breach, a missing identity or an ignored 403 can get the address or contact blocked | Enforced by the gate and the ledger |
| A2. The campaign budget (600 attempts) and active pauses | If reset or forked, the limits stop meaning anything | `ledger.jsonl` in `WI_SEC_STATE_DIR` |
| A3. The authorization decision | Real traffic must follow a person's explicit, scoped, revocable decision | Person-written JSON, plus grants and revocations in the ledger |
| A4. The SEC contact identity | Personal data | `WI_SEC_USER_AGENT` only; never logged or stored |
| A5. Evidence integrity | Spike A's conclusions rest on the downloaded bytes and the journal | The run root: journals, document store, outputs |
| A6. Database credentials | Grant use of the advisory locks and of the application database | `.env`, `WI_DATABASE_URL` |

## 2. Actors

| Actor | Assumed capability | Trusted? |
|---|---|---|
| Operator | Runs `wi spike-a` as their own user and writes the authorization | Trusted to decide; not trusted to never make mistakes (wrong path, wrong database, stale clock, concurrent commands) |
| Other processes of the same user | Can read and write everything the operator can | Trusted (outside this model; see AR-1) |
| Other local users | No write access to the private directories | Not trusted; excluded by ownership and mode checks |
| Sync and backup software (iCloud, file providers) | Can replace, duplicate or roll back files | Not trusted; state is kept out of synced folders |
| SEC servers and the network path | Can return any status, header or body; can redirect | Responses not trusted; TLS to SEC trusted |
| The database server | Serializes advisory locks; provides a reference clock | Trusted for locks and time; a lost connection must fail closed |
| Docker Desktop VM | Separate kernel, its own boot clock, a separate `flock` domain | Trusted as a kernel; its clocks and locks are not comparable with the host's |
| Code in this repository | | Trusted after review. Anything not reviewed (fetch and retry code changed later) is outside the authorization (AR-3) |

## 3. Trust boundaries

| Boundary | What crosses it | Control |
|---|---|---|
| B1. Process to SEC (network) | HTTPS GET requests | The gate, with `open_sec_gateway` the only network transport (§1) |
| B2. Person to program | The authorization file | Descriptor-checked, strict, plan-bound, expiring, single-use, revocable (§2) |
| B3. Process to process, same machine | Ledger, run journals | `flock` plus the PostgreSQL locks (§5) |
| B4. macOS host to Docker VM | Ledger and run root over bind mounts | PostgreSQL locks (`flock` does not cross), one database scope, clock agreement within 0.5 s, full pause restarts across boots (§6, §7) |
| B5. Program to filesystem | State directory, run root | Ownership, mode, link resolution, sync refusal, refusal to create or replace a ledger (§11) |
| B6. SEC response to parser | Untrusted bytes | Size limits on the wire and decompressed; hash-before-store; validation before counting; DOCTYPE and entities refused (`extract/xmlsafe.py`) |

## 4. Failure modes and mitigations

Each row is a way the protected properties could fail, the control that prevents or
detects it, and the evidence for that control. "Test" means an automated test in this
tree. "Measured" means a manual check recorded in `docs/spikes/real-execution.md`.

### 4.1 Unauthorized or uncontrolled traffic (A1, A3)

| # | Failure mode | Mitigation | Evidence |
|---|---|---|---|
| T1 | Code reaches SEC without the gate | `_NotSec` default transport; `_NoNetwork` default in the gateway; one network constructor | Test (`test_sec_bypass.py`) |
| T2 | Real run with no or forged authorization | Plan hash and terms must match; descriptor checks; `network_allowed` reads the ledger, not the caller | Test |
| T3 | Authorization reused for another run or plan | Grant id bound to (digest, campaign, run) in the ledger; `plan_hash` per plan | Test |
| T4 | Revoked or expired authorization keeps working mid-run | Checked in `reserve` before every attempt | Test (`test_an_expired_grant_refuses_traffic_even_mid_run`, revocation tests) |
| T5 | Test or placeholder identity sent to SEC | `SecIdentity.parse`; `require_real_identity` in preflight and in `open_sec_gateway` | Test |
| T6 | Redirect to another host or file | Host allow-list per hop; `RunTransport` pins the path; at most 3 redirects | Test |
| T7 | An environment proxy routes around the gate | With proxy variables set, the gateway client mounts no proxy transport; every request still goes through the gate's transport | Test (`test_an_environment_proxy_gives_the_gateway_client_no_other_route`) |

### 4.2 Budget and pauses (A1, A2)

| # | Failure mode | Mitigation | Evidence |
|---|---|---|---|
| T8 | Budget exceeded by retries or redirects | Each hop and retry is a counted attempt | Test |
| T9 | Two processes take the same last attempt | Read-check-append under `flock` plus `sec_ledger` | Test (processes); database test (16/16 with `flock` disabled); measured (host plus container 16/16) |
| T10 | A wall-clock change ends a 403 pause early | Both clocks must agree a hold is over; boot clock per boot; full restart across boots | Test; clock behavior measured on this Mac and VM |
| T11 | Reboot, VM restart or sleep loses a pause | Boot id changes, so a full restart; sleep is counted by `CLOCK_MONOTONIC` / `CLOCK_BOOTTIME` | Test (simulated); measured (sleep, VM clocks); real reboot not performed |
| T12 | Crash after send, answer never recorded | Unanswered attempt of another holder pauses 600 s | Test |
| T13 | Host and container clocks disagree, so spacing is broken | Each within 0.5 s of the database server (`clock_disagrees`); +1 s margin across boots | Test (`test_a_clock_too_far_from_the_servers_refuses_before_anything`); database test (`test_the_ledger_lock_measures_this_clock_against_the_servers`, a +5 s offset is refused) |
| T14 | Ledger reset (new empty directory, re-created ledger, copy from another campaign) | Plan and authorization bind ledger id and genesis (random nonce); `create` refuses existing files; a real run never creates a ledger | Test |
| T15 | Ledger forked by sync software or restored from backup | Kept out of synced folders; backup and restore procedure documented (`real-execution.md` 6.5) | Test (path checks); a restore by the owner is AR-2 |
| T16 | Host and container use different databases, so the locks do not exclude | Ledger records `lock_scope` and refuses another | Test; database test; measured |
| T17 | Lost database connection while holding a lock | Checked before every send; a check that times out counts as lost; the request is refused | Test (`test_a_database_that_never_answers_cannot_hold_the_lock`). The ledger lock is checked before every write and before an operation returns, and a repair cuts only an unchanged file (I-1; PostgreSQL test). The instant between the last check and a write is L-3 |

### 4.3 Files, evidence and identity (A2, A4, A5)

| # | Failure mode | Mitigation | Evidence |
|---|---|---|---|
| T18 | Torn write or partial file | Torn line set aside and recorded; head and chain verified on every read | Test |
| T19 | Another machine's report or resume truncates a live append | Repairs only under the PostgreSQL run lock plus `flock`, after the run's ledger has confirmed the lock's database and cluster (`ledger_lock_scope`) and the ledger's identity | Test (unit: another database, another cluster, both sides, byte-for-byte; PostgreSQL: two real databases). F-2 resolved |
| T19b | The run lock's database connection dies mid-session and another machine takes the run while this session keeps writing | Ownership is checked with the server before every journal write and before outputs (A-1) | Test (unit at six loss points; PostgreSQL with `pg_terminate_backend`) |
| T19a | An operator resumes a run that is live on another machine, because `inspect` showed it as interrupted | `inspect` asks the PostgreSQL run lock in the run ledger's database. If that cannot be established it shows `unknown`; resume itself takes the run lock first and is refused | Test. F-3 resolved |
| T20 | Authorization swapped between check and read (TOCTOU) or linked elsewhere | One descriptor, `O_NOFOLLOW`, `fstat` checks | Test |
| T21 | State in iCloud or another synced folder | Refused unless a reviewed exception names exactly the path; run roots get no exception | Test; inside a container this cannot be seen (L-6) |
| T22 | Read-only or missing mount in a container | Directory checks refuse; Compose refuses a missing variable or directory | Test; measured |
| T23 | Identity leaks into logs or evidence | Hidden `repr`; request headers not kept; 403 page cut | Test |
| T24 | Oversized or hostile response | Wire, decompressed and declared size limits; XML DOCTYPE and entity refusal; depth and element caps | Test (`test_spike_a_runner.py`, `test_taxonomy_hardening.py`, xmlsafe tests) |
| T25 | A container reads an older copy of the host's ledger (Docker Desktop's file cache) and reserves on a stale state | None that is guaranteed: the cases measured were refused by `check_head` (`ledger_corrupt`). The host-and-container setup is declared unsupported (I-4) | Measured (196 of 200 stale reads); open, blocks container use (BA-3) |
| T26 | The last ledger or journal record (a revocation, say) is lost: removed, or never reached the log because of a crash | Head-first appends: the head holds the whole last event and puts it back; a head behind the log is refused (H-2) | Tests; crash injection in a killed process |
| T27 | A write reported durable is not: the drive cache on macOS, a failed sync, a link in place of the file | `F_FULLFSYNC` on macOS with no weaker fallback; a failed sync refuses; `O_NOFOLLOW` (H-1, H-3) | Tests; no power loss tested |

## 5. Accepted risks

| # | Risk | Why accepted | Residual control |
|---|---|---|---|
| AR-1 | Any process running as the operator's user can write an authorization, edit the ledger, or call the library directly with a real transport | The project has no multi-user or hostile-local threat; a cryptographic credential would add keys to manage without changing who can run code | Ledger hash chain and head detect accidental edits; the gate still applies its host, identity and rate rules to library calls |
| AR-2 | The owner deliberately copies an old ledger back over the current one | Cannot be detected without an external counter | Documented backup and restore procedure (`real-execution.md` 6.5): treat every campaign used since the copy as spent and revoke its authorizations. The genesis is unchanged, so the copy passes the identity checks: the attempts recorded after it are lost, and that much budget comes back. Runs whose journals recorded more attempts than the restored ledger are refused by the reconciliation check |
| AR-3 | Fetch, retry and validation code is recorded (`code_sha256`) but not bound by the authorization | Binding all code would invalidate authorizations on any change; the budget, pauses and gate cap the effect of any code | 600-attempt cap; host, path and size limits; the run journal records the code hash per session |
| AR-4 | Reboot behavior is tested only with simulated boot ids | A real reboot test needs the operator's machine | Both outcomes are safe: the pause restarts in full, or the clock is refused |
| AR-5 | A pause may last longer than needed (full restart across boots, NTP margin, VM clock stopped in sleep) | Longer is always safe for A1 | None needed |
