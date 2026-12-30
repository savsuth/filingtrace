# Independent review handoff (2026-12-22)

For a reviewer who did not write this code. The verdict and what each claim rests on are in
`release-candidate-assessment.md`. Every review so far was done by the sessions
that wrote it; this handoff does not change that. Nothing here needs SEC, an authorization
or a real contact identity.

## 1. What is under review

- `master` at `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff`, plus the uncommitted files listed in
  `docs/review/release-manifest.sha256`, with exactly those contents. The manifest's own
  SHA-256 is given in the accompanying message.
- Migrations: `0001` and `0002` only. No dependency changed since `580d8b6`.
- No SEC request has ever been made from this code. No authorization file exists. No real
  ledger exists. Neither collection stage has run.

## 2. What is implemented

| Area | Where | Summary |
|---|---|---|
| SEC network boundary | `collect/sec.py`, `collect/http.py`, `collect/edgar_setup.py` | One transport reaches SEC (`open_sec_gateway`, `retries=0`). The general client refuses every SEC host, redirects included. edgartools is gated and unused at run time |
| Authorization | `spike_a/authorization.py` | Real execution needs `--real` and an authorization file bound to the exact plan, campaign, ledger and parent run; at most 7 days and 600 requests; revocation and single use live in the ledger |
| SEC ledger | `collect/campaign.py` | Campaign budget (600, retries and redirects included), 403 and 429 pauses, spacing, unknown outcomes, revocations. Every attempt is recorded before it is sent |
| Durable logs | `chained_log.py`, `durable.py` | Hash-chained JSON lines. The head holds the whole last event and is written first; a crash leaves it at most one ahead, rolled forward. `F_FULLFSYNC` on macOS, no weaker fallback, `O_NOFOLLOW` |
| Locks | `collect/sec.py`, `spike_a/real_sec.py` | PostgreSQL advisory locks `sec_budget`, `sec_ledger`, `spike_a_run:<id>`, each verified with the server before writes; `flock` on one machine |
| Runner | `spike_a/` | Mock by default; journal per run; resume, report and inspect under the run's locks |
| XBRL extraction | `extract/` | Section 7 |

## 3. What has been tested

- Full backend suite, with the local PostgreSQL, on Python 3.14.8 and 3.12.15 (counts in
  `reviewer-guide.md` section 3), and again under a guard that refuses and records any
  non-loopback connection: 0 attempts.
- Crash injection: a separate process killed at nine points of an append and recovery, for
  the journal and the ledger, then restarted twice (`tests/unit/test_torn_line_crashes.py`).
- PostgreSQL: concurrent writers with `flock` turned off, the ledger's lock connection killed
  at four points of an operation, the run lock killed during a report.
- Durability: the platform call, failed syncs, full disk mid-line, short writes, links,
  read-only directories (`tests/unit/test_durable_writes.py`).
- Six mutation harnesses, 259 hand-written mutants, each run after an unmodified control
  (`reviewer-guide.md` section 6). The one survivor is equivalent.

## 4. What has not been tested

- **Any real SEC traffic**, real authorization, or real collection.
- **A power loss.** Durability rests on what macOS and Linux document for `F_FULLFSYNC` and
  `fsync`.
- **A real reboot** (simulated boot ids and clocks only) and a real Linux host (only the
  Docker Desktop VM's kernel).
- **Real filings for XBRL** beyond the committed fixtures (section 7).
- **Real execution in a container.** It is not supported: a container does not reliably see
  the host's ledger appends (I-4). Real execution is host-only.

## 5. Known limitations

`limitations.md` section 4 lists them all, each with its reason. The ones a reviewer should
weigh first:
- L-3: the interval between the last lock check and the head's rename. It can only fork the
  file, which then refuses traffic, and it matters only across machines.
- L-7: the owner can copy back an older ledger.
- AR-1 and AR-2 (`threat-model.md`): the owner of the files is trusted. The chain is not a
  signature; rewriting the head and the log together is not detected.

## 6. Remaining blockers before real SEC collection

Owned by the user unless stated:
1. Freeze the reviewed code: commit the manifest's files, or hand over a matching copy (BA-1).
2. This independent review, at least of tiers S1 and S2 in `scope-and-inventory.md` (BA-2).
3. Host-only scope for any authorization (BA-3).
4. At least 20 GiB free on the run root's volume when the run starts (BC-1). The runner
   refuses otherwise.
5. `WI_SEC_USER_AGENT` set by the user to a real name and contact (BC-2).
6. State directory and run root created, mode 700, outside synced folders; the database
   chosen once; the clock synchronized; the ledger created once; a plan reviewed and an
   authorization written by a person (BC-3 to BC-7).

## 7. XBRL extraction and normalization: status

| Status | What |
|---|---|
| Implemented and tested with fixtures | Instance parsing through a secure reader (no DOCTYPE, no entities, caps on size, depth and element count); contexts, explicit and typed dimensions, segments and scenarios; units and divide units; decimals and precision; fractions and nil facts; tuples; duplicate facts keyed by meaning (concept, entity, period, dimensions, unit) with exact decimal intervals; schema and linkbase reading; fiscal period resolution (Q4 = FY - YTD9, and so on); normalization audit |
| Implemented, decision unresolved | D7 (unknown namespace fails) and D9 (one taxonomy per release year): provisional, pending Spike A's namespace list (ADR 0001) |
| Deferred | D2 (extractor split, Spike B part 2) and D35 with C7 (dimension defaults: an explicit default member fails, absence means default), blocked on Spike B's definition-linkbase reader. Unresolved or ambiguous data is refused, never accepted as a fact |
| Needs real filings | Coverage of real companies' namespaces, extensions and dimension usage; every committed fixture is synthetic or a reduced excerpt |

## 8. Commands (none contacts SEC)

From the repository root, check the code under review (expect no output from the second and
third):

```bash
git rev-parse HEAD
```

```bash
shasum -a 256 -c docs/review/release-manifest.sha256 | grep -v ': OK$'
```

```bash
diff <(git status --porcelain=v1 -uall | cut -c4- | grep -vx 'docs/review/release-manifest.sha256' | sort) <(awk '{print $2}' docs/review/release-manifest.sha256 | sort)
```

Start PostgreSQL from the repository root, then set `WI_TEST_ADMIN_DATABASE_URL` as in
`reviewer-guide.md` section 2 (the database tests fail, not skip, without it):

```bash
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d db
```

From `backend/`:

```bash
uv run pytest
```

```bash
: > /tmp/loopback-attempts.log && PYTHONPATH=../docs/review/tools/loopback_only LOOPBACK_GUARD_LOG=/tmp/loopback-attempts.log uv run pytest && wc -l < /tmp/loopback-attempts.log
```

```bash
uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright src tests
```

Mutation, from the repository root (one scratch directory per harness):

```bash
python3 docs/review/mutation/mut7.py "$PWD" "$(mktemp -d)"
```

The other harnesses (`mut2`, `mut3`, `mut4b`, `mut5`, `mut6`) run the same way.
`reviewer-guide.md` has the full procedure, including the rules for the review (never pass
`--real` with an authorization file; never create the default ledger).
