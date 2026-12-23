# Real SEC execution: architecture, authorization and safeguards

Status, 2026-12-21: **implemented and tested offline, then hardened (pause timing, state
location, Docker, ledger identity). Not authorized, and not ready to contact SEC.** No real
SEC request has ever been made. Real execution stays off in every environment until a person
writes an authorization for one exact plan (section 3).

## 1. What makes a real run possible

All of these must hold, and each is checked before any request:

| Requirement | Checked by | Refused when |
|---|---|---|
| `--real` on the command line | `spike_a/cli.py` | missing, or given with `--mock` |
| An authorization file for this exact plan | `spike_a/authorization.py` | missing, malformed, expired, for another plan |
| A real SEC contact in `WI_SEC_USER_AGENT` | `collect/sec.py` | placeholder, reserved or test domain |
| A state directory that may hold the ledger | `collect/sec_state.py` | relative, missing, unreachable, shared, read-only, or synced (section 6) |
| The installation's SEC ledger | `collect/campaign.py` | missing, damaged, or another ledger (id or genesis) than the authorization names |
| The ledger's PostgreSQL lock (`sec_ledger`) | `spike_a/real_sec.py` | not available within 10 s |
| A trusted boot clock | `collect/boot_clock.py` | unreadable, or behind what the ledger recorded on this boot |
| A campaign with budget left | the ledger | used up, or a second primary run for it |
| The PostgreSQL SEC lock | `collect/sec.py` | not held, or a check takes longer than 10 s |
| No pause running | the ledger | until it ends |

No environment variable enables real execution. Changing `WI_SEC_STATE_DIR` only points
at another ledger, whose id no authorization names. A mock run never builds the network
transport, and a real run never falls back to the mock.

## 2. The one path to SEC

```
wi spike-a run --real
  -> runner: plan, authorization, ledger join, run journal
  -> RealSec.session -> open_sec_gateway   (the only builder of the network transport)
       -> SecLock (PostgreSQL advisory lock, bounded waits)
       -> SecTransport, for every hop and retry:
            host and port, identity, in-process spacing and pause,
            lock check, ledger reservation (budget, pauses, spacing, authorization),
            send, record the answer and any pause in one ledger event
```

- `SecGateway` sends nothing by default: without a transport it refuses every request.
- `open_sec_gateway` builds the network transport only if the ledger records a valid
  authorization for the run, and only for an identity that is not a test address.
- The client for other data sources (`collect/http.py`) refuses every `sec.gov` host,
  redirects included.
- edgartools sends through the same `SecTransport` (`collect/edgar_setup.py`). A proxy or
  mount set on its clients would skip the gate and is refused.
- Source scans in the tests pin which modules may build each of these.

## 3. The authorization

A person writes it; the program never does. `wi spike-a describe-plan` prints the plan,
its hash and a template that authorizes nothing. `docs/spikes/spike-a-authorization.example.json`
is a non-authorizing example: it fails validation even if one field is changed.

| Field | Must be |
|---|---|
| `format` | `weekly-intel/sec-authorization/1` |
| `authorization_id` | a new id: lowercase letters, digits, hyphens, 8 to 64 characters |
| `permit_real_execution` | exactly JSON `true`. Not `1`, not `"true"` |
| `campaign_id`, `role`, `ledger_id`, `ledger_genesis` | the plan's |
| `plan_hash` | the SHA-256 of the plan, as printed by `describe-plan` |
| `companies`, `forms`, `window`, `parent`, `target`, `hosts`, `methods` | the plan's, exactly |
| `max_requests` | 1 to 600 |
| `created_at`, `expires_at` | ISO 8601 with a time zone, at most 7 days apart, not expired |

**The plan** is everything fixed before a run starts. It includes the mode, campaign, role,
companies, forms, window and cutoff, kinds of request, hosts, limits, and the ledger's id
and genesis (the hash of its first event, which includes a random nonce). For a
supplemental run it adds the parent link and the target, and in every case a hash of the
planning code. Any change gives another hash, so an authorization never covers a changed
plan, a broader scope, another role or another campaign. Stage 1's authorization does not
authorize stage 2, whose plan names its parent.

**The amendment of 2026-12-23** (definition linkbases for every filing, `spike-a-execution.md`
section 4) changed the resources, the runner version and the hash of the planning code, which now
also covers the code in `extract/` that decides what a filing needs. The same day the order of
the requests changed: all listings, then all schemas, then the rest. Runner 5 had stopped on an
estimate from a few filings (`projected_budget`). That stop is gone: only a proved number stops a
run now (`request_budget`). No resource and no limit changed, but the hash and the runner version
did (now `spike-a-runner/6`).
- **Authorizations that became invalid: none, because none had been created.** One written for
  any earlier plan is refused with `plan_hash differs`, before any request (tested).
- The amended plan needs its own `describe-plan`, review and authorization by the user.
- A run started by runner 3, 4 or 5 cannot be resumed, and one of runner 5 cannot be read any
  more. Only mock runs of these can exist.
- No check of the authorization, the ledger or the limits changed.

**Other rules:**
- The file must be a plain file (not a link, directory or pipe) that belongs to the user
  who runs it and that nobody else can write, at most 64 KiB, strict JSON with no repeated
  field. It is opened once with `O_NOFOLLOW`, and every check is made on that descriptor
  (`fstat`) before reading from it, so nothing swapped in between can be used.
- One authorization serves one run. Using it for another run, or after editing it, is
  refused by the ledger.
- `wi spike-a revoke ID` withdraws it, also for a run in progress.
- Each resume needs a valid authorization again. A renewal for the same plan is recorded,
  and its limit can only lower the campaign's.
- The file contains no identity, password or key.

## 4. Campaign budget: 600 attempts in all

**Decision:** 600 actual HTTP attempts per research campaign, over all its runs. It is not
600 per run. Retries and redirects count. So do requests that failed after being sent, by
the project's client or by edgartools.

- A campaign is opened by its one primary run. Supplemental runs join it and share its
  budget. A second primary run for a campaign is refused, whatever its run id.
- Each attempt is recorded in the ledger before it is sent. A crash can only leave an
  attempt counted that may not have been sent, never the reverse.
- Requests the gate refuses before sending (host, identity, lock, budget) are recorded as
  `refused` and use no budget.
- The limit is the lowest of 600, the first run's limit and every authorization's
  `max_requests`, and it never rises again.
- At each session start, the run's journal and the ledger must agree. A ledger that was
  set back or replaced cannot give a run a fresh budget.
- Each run also keeps its own limit and counts, so a campaign can never use more than any
  one run was allowed.

## 5. Pauses that survive processes, restarts and clock changes

- **Any 403** from SEC pauses every request, in every process, for 600 seconds, whatever
  `Retry-After` says. A second 403 restarts the 600 seconds. A 403 is never retried, and
  reaches the caller unchanged.
- **A 429** pauses as before (its `Retry-After`, 10 s if missing, at most 600 s).
- A later pause can lengthen a running one, never shorten it.
- **An attempt with no recorded answer**, from a process that no longer holds the lock, is
  treated like a 403. That process may have died while a 403 was arriving.
- Requests stay at least 200 ms apart across processes too.
- A caller waiting out a pause checks the lock, the budget and the authorization again
  before sending.

### 5.1 The timing guarantee

**Invariant:** no clock adjustment can make an active 403 pause end before 600 seconds of
real time have passed. This holds across processes, gateway and application restarts, sleep
and wake, host reboots and container restarts.

**How.** Every attempt, answer and restart in the ledger records the boot clock
(`collect/boot_clock.py`): the boot it came from and seconds since that boot.

| Platform | Boot clock | Boot id |
|---|---|---|
| macOS | `CLOCK_MONOTONIC` (counts sleep, never set back) | `kern.bootsessionuuid` |
| Linux, containers included | `CLOCK_BOOTTIME` (counts suspend, never set back) | `/proc/sys/kernel/random/boot_id` |
| Anything else, or an unreadable id | none: real traffic is refused | |

A pause holds until, **on the boot that recorded it**, the boot clock has passed its end
*and* the wall clock has too. Its length on the boot clock is 600 s plus 0.1 percent, which
covers frequency corrections (NTP slews by at most 500 parts per million).

| Event | Result |
|---|---|
| Wall clock set forward, any amount | Nothing: the boot clock decides |
| Wall clock set back more than 1 s | Traffic refused (`clock_inconsistent`) until it catches up |
| Process or gateway restart, same boot | The remaining time is kept |
| Sleep and wake on the Mac | The boot clock counted the sleep: the time slept counts |
| Sleep and wake of the Docker VM | Its boot clock stopped (measured): the pause lasts longer, never shorter |
| Container restart on the same Docker VM | Same boot id and clock: the remaining time is kept |
| Host reboot, or Docker Desktop restart (a new VM boot) | Another boot: the full pause is restarted |
| A pause written by the host, read by a container (or the reverse) | Clocks cannot be compared: the full pause is restarted |
| An unanswered attempt from another boot | Treated as a 403 from that boot: restarted in full |
| No boot clock (unreadable, other platform) | Real traffic refused before any request (`clock_untrusted`) |
| Boot clock behind what this boot already recorded | Refused (`clock_untrusted`): a reused boot id or a broken clock needs a person |
| An answer recorded while the clock was unreadable | Kept, without clock data; its pause is restarted in full |
| Malformed clock data in the ledger | The ledger is corrupt: all traffic refused, nothing reset |
| A ledger written before this change (no clock data) | Every pause in it is restarted in full once |

**Recovery rule.** A pause recorded on another boot, or with no boot clock, is over only if
that boot's own later events show it over (a later event of that boot whose boot clock is
past the pause's end). Otherwise the next request records `pause_restarted` with this boot's
clock and waits the full 600 s. The restart supersedes every earlier pause from other boots,
never a later one. That is safe because no pause is longer than 600 s: a full pause from the
restart ends no earlier than any pause it replaces.

**Cost.** A reboot in the 600 s after a 403, before anything else was recorded, makes the
next real request wait up to 600 s more than needed. If host and container both wait on a
pause, each restarts the other's: they wait in turn. Only one process sends at a time anyway
(the PostgreSQL SEC lock).

### 5.2 What was verified, and what is assumed

Measured on this machine (macOS 15, Docker Desktop) on 2026-12-21:
- macOS `CLOCK_MONOTONIC` equals wall time minus `kern.boottime` (90 914 s after 25 h up,
  of which `CLOCK_UPTIME_RAW` counted only 23 240 s): it counts sleep, and starts at boot.
  Python's `time.monotonic()` on macOS is `mach_absolute_time`, which does **not** count
  sleep, so it is not used. Two processes read the same boot id and consistent values.
- In the Docker Desktop VM, two separate containers read the same `boot_id`, and
  `CLOCK_BOOTTIME` equal to `/proc/uptime`. A container started 5 h earlier saw a VM uptime
  of 4.3 h, and the VM's derived boot time was later than that container's start: the VM's
  boot clock stopped while the Mac slept, and its wall clock was set forward on wake.

Assumed, not tested here: that a boot id changes at every reboot and is never reused (it is
a random UUID on both platforms; a reused id with a lower reading is refused); that no boot
clock runs faster than real time beyond NTP's slew; that checkpoint and restore of a running
container (CRIU) is not used. No reboot was performed for this work: reboots are tested with
fake clocks.

## 6. Where the state lives, and why

| State | Where | Why there |
|---|---|---|
| Campaign budgets, pauses, spacing, authorizations used and revoked | The SEC ledger, `WI_SEC_STATE_DIR` (section 6.1) | Must outlive processes and runs |
| One run's history | The run journal, `<root>/runs/<id>/journal.jsonl` | Belongs to that run alone |
| Who may send now | The PostgreSQL advisory lock `sec_budget` | Serialises processes; holds no state |

**The ledger** is an append-only, hash-chained JSON-lines file, like the run journals.
- Every change happens under an exclusive `flock`: read, check, append, fsync, release.
  Four concurrent processes were tested taking exactly 40 attempts out of 40.
- An unfinished last line after a crash is set aside and recorded: the attempt it would
  have reserved was never sent.
- A changed, removed or reordered line, or a missing head file, refuses all traffic. The
  last line alone, removed from the log, is put back from the head (6.6).
- Times are UTC wall-clock seconds plus the boot clock (section 5.1).
- Files are created mode 600 in a directory of mode 700.

**Why not PostgreSQL.** The database has no table for this state. A table would need a
migration that has nothing to do with the XBRL migration 0003. The file stays the state;
PostgreSQL only provides a lock (section 6.3), which real execution needs anyway. Two
machines with separate directories would have two ledgers, but a real run needs an
authorization that names one ledger's id and genesis, so only that ledger can send.

### 6.1 The state directory

| Kind | What | Where |
|---|---|---|
| Security-critical campaign state | The SEC ledger (`ledger.jsonl`, `ledger.head.json`, `ledger.lock`, set-aside torn lines) | `WI_SEC_STATE_DIR` |
| Security-critical input, read once | Authorization files | Wherever the person keeps them; checked: plain file, not writable by others |
| Evidence, written once | Run journals, outputs, documents of a run | The run root (`--root`, default `data/spike-a` for real runs); `WI_DOCUMENTS_DIR` |
| Temporary | The document store's temporary files; edgartools' data dir (its cache is off) | The store; `WI_EDGAR_DATA_DIR` |

**Default `WI_SEC_STATE_DIR`:** macOS `~/Library/Application Support/weekly-intel/sec`;
Linux `$XDG_STATE_HOME/weekly-intel/sec`, else `~/.local/state/weekly-intel/sec`. Computed
from `HOME` at run time, never a fixed path. The image sets `/data/sec`. An explicit
`WI_SEC_STATE_DIR` always wins. The old default, `data/sec` under the repository, is gone.

**What a real run, `describe-plan`, `ledger` and `revoke` require**, before any network or
database use (`check_state_dir`):
- an absolute path to an existing directory (symbolic links resolved: where the files really
  are decides);
- owned by the current user, not writable by group or others, readable and writable (a
  read-only mount fails);
- not inside `~/Library/Mobile Documents` (iCloud Drive), `~/Library/CloudStorage` (file
  providers), or on macOS `~/Documents` and `~/Desktop`, unless
  `WI_SEC_STATE_SYNC_EXCEPTION` names exactly that resolved directory after a person
  reviewed it;
- ledger files there, if any, plain files owned by the user and not writable by others.

Why `~/Documents` counts: on this machine it carries
`com.apple.file-provider-domain-id: com.apple.CloudDocs.iCloudDriveFileProvider`, and both
project virtual environments already contain iCloud conflict copies
(`_editable_impl_weekly_intel 2.pth`, `direct_url 2.json`). A ledger there could be
duplicated or rolled back the same way. Whether the Desktop & Documents option is on cannot
be read reliably, so those folders always count.

`wi spike-a ledger --create` makes the directory (mode 700) if it is missing, checks it, and
creates the ledger. Nothing else creates either. Nothing moves, deletes or rewrites existing
files: an old `data/sec` would have to be moved by a person (none exists).

A mock run keeps its ledger at `<root>/ledger`, unchecked, with a virtual boot clock.

### 6.2 Host and container: one ledger

- The image sets `WI_SEC_STATE_DIR=/data/sec` and does **not** create that directory; the
  runtime user (uid 10001) cannot create it under the root-owned `/data`. The base
  `deploy/compose.yaml` sets the same variable and mounts nothing there. So a container
  without the mount finds no directory and refuses real execution, and `ledger --create`
  fails there too: a container never starts a ledger of its own.
- `deploy/compose.sec.yaml` bind-mounts the host's state directory at `/data/sec`:
  `WI_SEC_STATE_HOST_DIR` is required (Compose stops without it), and
  `create_host_path: false` means a missing directory stops the container instead of
  creating an empty one (verified: `bind source path does not exist`). Host and container
  then open the same files: the same ledger id, genesis, budget and pauses, and recreating
  the container changes nothing.
- A read-only mount is refused by the directory check.
- Ownership: Docker Desktop presents bind-mounted files as owned by the container's user
  (verified: uid 10001 inside, 501 on the host). On a Linux host the owner is kept: give the
  directory to uid 10001, or set `WI_SEC_USER` to the owner's `uid:gid`. Nothing hardcodes a
  home directory.
- Mock runs in a container are unchanged; they need no mount.
- **The root of real runs** (journals, documents, outputs: evidence). There is no default:
  a real `run`, `supplement`, `resume` and `describe-plan --parent` need `--root` or
  `WI_SPIKE_A_ROOT`, an absolute path, or they are refused. The old default, `data/spike-a`
  relative to the working directory, sat inside the iCloud-synced repository; it is gone.
  The runner then checks the root as it checks the state directory (`check_run_root`): it
  must exist (nothing creates it), belong to the user, be mode 700 or stricter, be readable
  and writable, and lie outside synced folders, with no exception. It is checked again at
  every resume. Mock runs keep their default, `data/spike-a-mock`, and are not checked.
- **In a container**, `deploy/compose.sec.yaml` bind-mounts the host's root at
  `/data/spike-a` (`WI_SPIKE_A_HOST_ROOT`, required; `create_host_path: false`) and sets
  `WI_SPIKE_A_ROOT=/data/spike-a`. The image never creates `/data/spike-a`, so without the
  mount the root does not exist and a real run is refused; `/tmp` or any other place on the
  container's own layer would need an explicit `--root`, and is outside every supported
  setup. On the host, set `WI_SPIKE_A_ROOT` to the same directory: host and container then
  see the same runs (a suggested place: `~/Library/Application Support/weekly-intel/spike-a`).
- **Verified in Docker** (existing image, current source mounted): Compose stopped without
  `WI_SPIKE_A_HOST_ROOT` and refused a missing host directory without creating it; a
  journal written by one container was verified by a new container and by the host; inside
  the container the root check accepted the mount and refused a read-only mount, a
  root-owned directory, a world-writable one and a missing one. A full mock run in the
  container could not be used: the VM had 20.5 GB free, under the runner's 20 GiB floor.
- **The authorization in a container:** bind-mount it read-only. Verified: mode 600, owned
  by the container's user under Docker Desktop, the file checks pass, and the container
  cannot modify it. On a Linux host it must belong to the container's user (section 3).
- **Runs held across machines.** `flock` on a run directory does not reach across the Mac
  and the Docker VM either, so a real run is also held under a PostgreSQL advisory lock
  named after the run, never waited for. A new run takes it before its directory exists, so
  a refusal leaves nothing behind; a stage 2 holds its own run from creation to the end of
  its session, and stage 1's while it checks for other stage 2 runs. Verified in Docker: a
  run held by the host was refused in a container. `wi spike-a report` holds a real run the
  same way (found in the release review: a report recovers the journal and sets aside an
  unfinished last line, which on a shared root could be the other machine's append still in
  progress). The runner refuses to report a real run without the real backend's lock, and,
  before it recovers anything, opens the run's ledger under that lock, so a report pointed
  at another database or cluster, or at another ledger, is refused with every file left as
  it was (2026-12-22, review finding F-2). `wi spike-a inspect` shows a real run whose
  journal says `running` as `interrupted` only if it can take the run's PostgreSQL lock in
  the run ledger's database; held elsewhere, it shows `running`; if that cannot be
  established, `unknown` (finding F-3). PostgreSQL releases a session lock when its
  connection dies, so a session checks its run lock with the server before every journal
  write and before writing outputs; a lost lock ends the session with nothing more written
  (adversarial self-audit A-1).
- **Clocks.** Each lock taken in PostgreSQL also reads the server's clock and this machine's
  offset from it (`clock_timestamp()`, the midpoint of the round trip). The ledger refuses an
  offset beyond 0.5 s, counting half the round trip as uncertainty (`clock_disagrees`),
  before it reads further or writes anything. Host and container share that server, so
  their wall clocks then agree within 1 s; spacing after another machine's attempt adds that
  1 s. Measured: host +0.0012 s, container 0.0000 s. The boot-clock rules (5.1) are
  unchanged: this check concerns the wall clock only (authorization expiry, spacing, the
  wall-clock half of each pause).

### 6.3 Writers on both sides: the PostgreSQL ledger lock

**Measured:** `flock` on a bind-mounted directory is **not** seen across the Mac and the
Docker Desktop VM, in either direction. Between two containers on the same VM it is. File
contents seemed coherent: 600 strictly alternating appends from the host and a container, each
fsynced, none lost, each side seeing the other's last write on its next read.

**Measured again (2026-12-22, final integrity investigation): they are not, for a container
that reads what the host appended.** The host appended one event at a time under the ledger
lock; after each, a container read the files under the same lock. In 196 of 200 turns the
container saw an older `ledger.jsonl` with the current head, and twice an unreadable head;
twice it was current. Four writers (two on the host, two in containers, the current code in
the existing `sec-check` image, real `flock`) ended with the host writers taking all 60
attempts and both containers refused with `ledger_corrupt`. The ledger stayed whole, and a
container started later, with no writer running, saw it whole. The appended file is served
from a cache inside the VM; the head, replaced by a rename, is not. Every refusal here was
fail-closed, but nothing guarantees that a container never reads a stale log *and* a stale
head that agree: it would then reserve on an old state. **Sharing a ledger, or a run root,
between the host and a container is therefore not supported**: real execution stays on the
host (review blocker BA-3) until this is resolved and measured again.

So the installation's ledger is opened with `exclusive`: every operation (read, reserve,
answer, join, revoke, create, torn-line repair) first takes the PostgreSQL advisory lock
`sec_ledger`, then `flock`, re-reads the whole file, appends and fsyncs. The lock is separate
from the sending lock `sec_budget`, waited for at most 10 s, and released by PostgreSQL if
the process dies, or if its connection does. So the lock is checked with the server before
every write and once more before the operation returns; a writer that lost it writes nothing
more and is refused (`ledger_lock_lost`), and nobody acts on what it read or wrote. Before
this check (found in the final integrity investigation, reproduced against PostgreSQL), a
writer whose connection died mid-operation went on to reserve, and its repair of an
unfinished last line could cut events another machine had appended meanwhile, a revocation
among them, leaving a chain that verified. That cut is now made only if the file still ends
with exactly the line that was read (`chained_log.set_aside`). A lock that cannot be taken refuses (`ledger_lock_unavailable`); the
message never repeats the database URL.

Advisory locks exclude each other only within one database of one cluster. A host process
on database `postgres` and a container on `weekly_intel` would both "hold" the lock (found in
the final audit, reproduced with a failing test). So the ledger records, at creation, the
database its lock was taken in (`current_database()` and the cluster's `system_identifier`),
and every operation under the shared lock refuses another database (`ledger_lock_scope`)
before it writes anything, a torn-line repair included. A ledger created without the shared
lock cannot be used under it. Verified in Docker: a container on `weekly_intel` was refused
on a ledger the host created on `postgres`; on `postgres` it proceeded. Because the gateway's
SEC lock uses the same database URL as the ledger lock, this binds both locks.

Tested: four processes with `flock` turned off and only this lock took exactly 16 of 16
attempts with the chain intact; without it, the same test failed three times out of three.
Consequence: `wi spike-a ledger` and `revoke` need the database. Host processes must point
`WI_DATABASE_URL` at the same database as the container (`weekly_intel` on port 55432 for
this stack); measured: both sides report `weekly_intel@7719591096049467435`.

### 6.4 Which ledger: identity and corruption

- **One campaign, one ledger.** A real plan names the ledger's id and genesis; the
  authorization must repeat both, and its plan hash covers them. A ledger made anew in
  another directory, or re-created in the same one with the same id, has another genesis
  (the first event includes a random nonce), so no existing authorization covers it.
- **No second ledger by accident.** A real run never creates a ledger. `--create` refuses a
  directory holding any `ledger*` file other than the lock, so a ledger whose log was lost
  but whose head remains is not replaced. If the log was lost by a crash during creation,
  its first event is in the head and is rolled forward when the ledger is next opened.
- **Copies.** A ledger copied from another campaign has another genesis: refused. A ledger
  restored from an older backup of the same ledger has the same genesis but fewer events;
  each run's journal must agree with it at session start, or the run is refused.
- **Corruption** refuses all traffic and never starts a fresh budget: nothing creates a
  ledger over the damaged files.
- **Not a defence against** a local user who deliberately copies the live ledger and runs
  both copies with separate run roots: content cannot tell two live copies apart. The
  directory's permissions keep other users out; the owner is trusted.
- No machine secret binds the ledger, so a backup can be restored on the same or another
  machine (section 6.5).

### 6.5 Backup and recovery

- **Never copy an active ledger.** A copy taken while a process appends can end mid-line or
  hold a head that does not match the log. Stop every process that may use it (no run, no
  gateway, no `wi spike-a` command, host or container), then copy the whole directory.
- A torn last line in a copy is set aside and recorded when the ledger is next opened; a
  head that does not match refuses until a person looks.
- **Restoring** a backup is a set-back: events after the backup are lost. Runs whose
  journals recorded more attempts are refused when they start a session. Treat every
  campaign used since the backup as spent, revoke its authorizations, and write new ones
  only after comparing the journals with the restored ledger.
- Restoring to another path or machine works: no secret is involved. Pauses recorded there
  come from another boot, so the next request waits the full 600 s.
- iCloud, Time Machine or similar must not copy the live directory as their way of keeping
  it; take backups as above.

### 6.6 Durability and the order of writes (final hardening, 2026-12-22)

- **The strongest call each platform documents.** Every file and directory sync of the
  journal, the ledger and the document store goes through `durable.sync`. On macOS that is
  `fcntl(F_FULLFSYNC)`, because `fsync` there only hands the data to the drive, which may
  cache it (`man 2 fsync`). On Linux it is `fsync`. A refused or failed sync raises; nothing
  falls back to a weaker call. Measured on the development Mac: `F_FULLFSYNC` about 3 ms a
  file and about 11 ms a directory, about 25 ms per ledger event against 4 ms with `fsync`,
  about 150 ms of sync time per SEC request, under the 200 ms spacing. **No power loss was
  tested**: this is what the platforms document, not a measured guarantee.
- **The head first.** The head holds the whole last event. Each append writes the head
  (temporary file, sync, rename, directory sync), checks again that the writer still holds
  the file, then appends and syncs the log line. A crash leaves the head at most one event
  ahead; the next process holding the file rolls that event forward, so it counts. Removing
  the log's last line loses nothing: the head puts it back. A head behind the log, or an
  event added after it, is refused.
- **Links.** Journal and ledger files are opened with `O_NOFOLLOW`: a symbolic link in their
  place is refused, never written through.
- **Full disk or a failed write** refuses the operation (`ledger_write_failed`, or the
  journal stops). Half a line is set aside on the next open; an event whose head was
  written is rolled forward.

## 7. Failure and recovery

| Event | Result | Next step |
|---|---|---|
| Authorization expired mid-run | Next request refused; run stops (`authorization_invalid`) | Resume with a new authorization |
| The plan is certain not to fit the budget | Run stops before asking for instances (`request_budget`) and shows `CLOSED INCOMPLETE` | `wi spike-a dependencies RUN` shows why. A changed plan needs a new campaign and authorization |
| Budget used up | Refused before sending; run stops (`request_budget`), `CLOSED INCOMPLETE` | A new campaign needs a new authorization |
| 403 | Run stops; pause recorded | A person reviews; at least 10 minutes |
| Lock lost or database silent | Request refused; run stops (`gateway_refused`) | Resume |
| Ledger damaged, missing or busy | All traffic refused | A person inspects the ledger |
| State directory missing, synced, shared or read-only | Refused before any request | Fix the directory or `WI_SEC_STATE_DIR` |
| Reboot, Docker restart or clock change during a pause | Pause kept, or restarted in full | None |
| Boot clock unreadable or behind | Refused (`clock_untrusted`) | A person investigates the clock |
| Database down | Ledger lock unavailable: refused | Start PostgreSQL |
| Process killed | Attempt counted; unknown answer pauses 600 s | Resume |
| Disk full, failed sync or write | Refused (`ledger_write_failed`), or the journal stops. An event already in the head is rolled forward later and counts | Free space, then resume |
| The log's last line removed | Put back from the head | None; two or more removed lines refuse |

## 8. SEC's rules and our choices

| Statement | Source |
|---|---|
| At most 10 requests per second per user, however many machines | SEC (Internet Security Policy) |
| Access may resume once the rate has stayed under the limit for 10 minutes | SEC |
| Automated tools must declare a User-Agent with a contact | SEC (Webmaster FAQ) |
| Which HTTP status SEC uses for its rate limit | **Not documented by SEC** |
| 5 requests per second | Our choice: half SEC's limit |
| Every 403 pauses 600 s | Our choice, for an undocumented status |
| 600 attempts per campaign | Our choice for Spike A |
| An unknown outcome pauses as a 403 | Our choice |
| 7-day authorizations | Our choice |

## 9. Verification (2026-12-21, offline; repeated for runner 6)

**Runner 6** (2026-12-23; synthetic documents, no SEC request, no real ledger or authorization).
Each safeguard was disabled on its own in a copy of the tree, after the same tests had passed on
an unmodified copy:

| Suite | Attempted | Caught | Survived | Timed out | Invalid |
|---|---|---|---|---|---|
| Gateway and runner | 49 | 49 | 0 | 0 | 0 |
| Two stages | 31 | 31 | 0 | 0 | 0 |
| Real execution | 47 | 47 | 0 | 0 | 0 |
| Clock, state directory, run root, ledger identity, locks, authorization file | 94 | 93 | 1 (equivalent, below) | 0 | 0 |
| Torn lines and crashes | 19 | 19 | 0 | 0 | 0 |
| Durable writes | 19 | 19 | 0 | 0 | 0 |
| Budget bounds, dependencies, closed runs, planner hash (new) | 42 | 42 | 0 | 0 | 0 |

- The survivor is "any platform has a clock", known since 2026-12-21.
- The new suite first left six survivors, all missing tests, now written: the planning check
  without the campaign's own remaining attempts, or without the attempts the gate refused; a
  failed request without a price; a failed download counted as answered; and two planning modules
  taken out of the planner's hash. That hash is now compared with what `walk.py` imports.
- Not repeated: the three mutants that need PostgreSQL.
- The budget tests withhold each kind of document (listing, instance, schema, each linkbase,
  summary) in three ways: SEC does not have it, the listing does not name it, SEC only answers with
  errors. They break off and resume at every phase, and ask for everything twice. No more than 600
  attempts were sent in any of them.
- A test reads the commands, the runner version and the example authorization from these documents
  and compares them with the code. Another starts a run from the printed plan and template.

**The first verification, 2026-12-21:**

**Release review** (same day): one defect found and fixed, `wi spike-a report` holding a real
run by `flock` only (section 6.2), with two failing tests first. Afterwards: 1198 offline and
223 database tests on each of Python 3.14.8 and 3.12.15, static checks clean; mutation with
controls: 75 of 76 (the one survivor is the equivalent "any platform has a clock"), 47 of 47,
49 of 49 and 31 of 31; none timed out, none invalid. The live `weekly_intel` database is at
revision 0001 while the code's head is 0002; Spike A uses PostgreSQL only for advisory
locks, so this does not affect it. No migration was applied.

**After the final remediation** (same day; no SEC request, no image build, no real ledger):
- **Tests:** 1196 offline and 223 database tests on each of Python 3.14.8 and 3.12.15. Ruff,
  format, strict Pyright and `git diff --check` are clean.
- **Correction: the mutation harnesses were partly invalid.** They copied `src`, `tests` and
  `config`, not `docs/`. A test in `test_real_execution.py` reads the example authorization
  from `docs/`, so in a copy it failed for every mutant that reached it, and those mutants
  were counted as caught without any real test failing. This affected the real-execution
  suite since that test existed (16 of its 47 "catches") and the new suite (7). The figures
  given earlier for those two suites (47 of 47; 55, 57 and 73 of their totals) were
  therefore overstated. The harnesses now copy `docs/` and `deploy/` too, and first run the
  tests on an unmodified copy: if that control fails, nothing counts. The gateway and
  two-stage suites were not affected: their tests pass on a copy made the old way.
- **Mutation suites**, corrected harness, final code, each in its own scratch directory:

  | Suite | Attempted | Caught | Survived | Timed out | Invalid |
  |---|---|---|---|---|---|
  | Clock, state directory, run root, Docker files, ledger identity, locks, authorization file | 73 | 72 | 1 (equivalent) | 0 | 0 |
  | Real execution (with the hardening tests) | 47 | 47 | 0 | 0 | 0 |
  | Gateway and runner | 49 | 49 | 0 | 0 | 0 |
  | Two stages | 31 | 31 | 0 | 0 | 0 |
  | Database only: run-lock busy, clock offset, lock database | 3 | 3 | 0 | 0 | 0 |

  The corrected harness first left six real survivors. Five were missing tests, now written:
  a later pause on another boot hidden by an earlier restart, an unopenable lock file, a
  forged attempt out of order or beyond the campaign's limit, a request the gate refused not
  marked as refused in the journal, and NaN or infinite boot seconds. The sixth, "any
  platform has a clock", is equivalent: on an unsupported platform `boot_id()` raises
  `BootClockError` anyway, so the boot clock still fails closed. One earlier run also timed
  out on a mutant that made the ledger wait forever; the tests' wait helpers now give up
  after 100 waits, and that mutant is caught.
- **Docker, physically:** see section 6.2 (journal root, run lock, clocks, database
  identity: both sides `weekly_intel@7719591096049467435`, offsets +0.0012 s and 0.0000 s).

**After the hardening** (same day; no SEC request, no image build):
- **Tests:** 1171 offline and 220 database tests passed on each of Python 3.14.8 and 3.12.15.
  Ruff, the format check, strict Pyright and `git diff --check` are clean.
- **Mutation suites**, each safeguard disabled on its own, each suite in its own scratch
  directory, all on the final code. A timeout or an invalid run would not count as caught;
  there were none.

  | Suite | Attempted | Caught | Survived | Timed out | Invalid |
  |---|---|---|---|---|---|
  | Clock, state directory, Docker files, ledger identity, supplements (new) | 55 | 55 | 0 | 0 | 0 |
  | Gateway and runner | 49 | 49 | 0 | 0 | 0 |
  | Two stages | 31 | 31 | 0 | 0 | 0 |
  | Real execution (four mutants rewritten for the new pause code) | 47 | 47 | 0 | 0 | 0 |

  One break survived an intermediate run: without the lock on stage 1, two concurrent
  stage 2 starts were caught only when a four-thread race happened to collide. A
  deterministic test now holds both starts after their duplicate check; it catches the break.
- **The PostgreSQL ledger lock**, tested against PostgreSQL: four processes with `flock`
  turned off took exactly 16 of 16 attempts. Without the lock the same test failed 3 of 3.
- **Docker**, the current source run in the existing image (no rebuild): host and container
  read the same ledger id and genesis; a recreated container continued the budget; two
  containers at once, and the host and a container at once, each took 16 distinct attempts
  with the chain intact; a 403 pause carried across a container restart on the same VM
  (594 s left, not restarted) and was restarted in full by the host (600.6 s); without the
  PostgreSQL lock, host and container corrupted a scratch ledger at once. A missing mount, a
  read-only mount and a world-writable directory were refused; `ledger --create` without a
  mount was refused; Compose refused a missing variable and a missing host directory.
- **Not tested:** a real reboot, a Docker Desktop restart, a Linux host's bind-mount
  ownership, and a real SEC request.
- **Final audit (same day):** one defect found and fixed, the unenforced same-database
  assumption of the PostgreSQL locks (section 6.3), with a failing test first, an offline
  test, a database-only mutant (caught) and two more mutants in the new suite. Linux-kernel
  behaviour was checked in the Docker Desktop VM on tmpfs, whose ownership is native: a
  root-owned and a world-writable directory were refused, the boot id was read, and three
  processes in one container took exactly 24 of 24 attempts with and without the
  PostgreSQL lock. That is the VM's kernel, not a Linux host.

**Before the hardening:**

- **Tests:** 1100 offline and 219 database tests passed on each of Python 3.14.8 and 3.12.15.
  Ruff, the format check, strict Pyright and `git diff --check` are clean.
- **Mutation suites:** each safeguard was disabled on its own, and the tests had to fail.
  - 49 gateway and runner safeguards: all caught.
  - 31 two-stage safeguards: all caught.
  - 47 real-execution safeguards: all caught.
  - The time limit on lock checks, tested against PostgreSQL alone: caught.
- **Before the final runs:** five breaks had not been caught.
  - Four resume checks were also covered by the newer plan-hash check. Each is now pinned by
    its own refusal.
  - One break only made a test hang. Its body is now finite, so it fails instead.
- Timeouts and invalid runs were never counted as caught.

## 10. Deliberately not done

- No authorization exists, and no real User-Agent is set. No ledger has been created in the
  default state directory.
- The image was not rebuilt (free disk 20 GiB, at the floor). The existing images lack the
  `WI_SEC_STATE_DIR` line; the base compose file sets the variable instead. Docker checks
  ran the current source in the existing image (section 9).
- A second supplemental run is supported only as described in `spike-a-execution.md`
  section 11: each covers stage 1 and itself, never several.
- A real run has never been made in a container; a mock run there was refused by the 20 GiB
  disk floor.

## 11. Before the first real run

1. The user sets `WI_SEC_USER_AGENT` to a real name and contact. `wi spike-a plan` shows the
   expected requests and the margin.
2. A ledger is created once, in the local state directory: `wi spike-a ledger --create`
   (PostgreSQL must be up). Note its id and genesis.
3. `wi spike-a describe-plan --campaign ID --as-of DATE` prints the plan and its hash.
4. The user reviews the plan and writes an authorization from the template.
5. Recheck free disk (at least 20 GiB), PostgreSQL, and the gateway tests.
6. Create the root of real runs (local, unsynced, mode 700) and set `WI_SPIKE_A_ROOT` to it.
7. `wi spike-a run --real --authorization FILE --campaign ID --as-of DATE`.
