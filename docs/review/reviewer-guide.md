# SEC Spike A: independent reviewer's guide

Everything in this guide runs offline, except for the loopback connection to a local
PostgreSQL. Nothing here contacts SEC, and nothing needs a real contact identity or an
authorization.

## 0. Rules for the review

- Do not set `WI_SEC_USER_AGENT`. Every real path refuses without it, and the tests use
  their own `.test` identities.
- Never pass `--real` together with an authorization file. Do not write an authorization.
- Do not run `wi spike-a ledger --create` with `WI_SEC_STATE_DIR` unset or pointing at the
  default state directory. That would create the installation's real ledger. If you want
  to exercise the ledger commands, point `WI_SEC_STATE_DIR` at a new scratch directory, and
  `WI_DATABASE_URL` at a scratch database, then delete both afterwards.
- Run the test suites under the loopback guard (section 4). Any attempt to reach a
  non-local host is then refused and recorded.

## 1. Identify the code under review

From the repository root:

```bash
git rev-parse HEAD
```

The result must be `00566fe8c040206970f0bb64b9050767788571df`. If the user has since
committed the reviewed files, check instead that the commit's parent is `00566fe`.

Every file in scope has the recorded content:

```bash
shasum -a 256 -c docs/review/release-manifest.sha256 | grep -v ': OK$'
```

On Linux use `sha256sum -c`. No output means every file matches.

No other file differs from the base commit. This compares the uncommitted set with the
manifest; there should be no output:

```bash
diff <(git status --porcelain=v1 -uall | cut -c4- | grep -vx 'docs/review/release-manifest.sha256' | sort) <(awk '{print $2}' docs/review/release-manifest.sha256 | sort)
```

After a commit, compare `git diff --name-only 00566fe HEAD` with the manifest instead.

The manifest's own SHA-256 is given outside the manifest, in the handoff that accompanies
this package. Check it with:

```bash
shasum -a 256 docs/review/release-manifest.sha256
```

## 2. Environment

The repository's documented setup (`README.md`, "Running the tests") applies. Use a checkout
outside iCloud or other synced folders (see the environment note in `limitations.md`).

```bash
cd backend && uv sync --frozen --python 3.14
```

```bash
cd backend && UV_PROJECT_ENVIRONMENT=.venv312 uv sync --frozen --python 3.12
```

For the database tests, start PostgreSQL 18 on `127.0.0.1:55432`. This needs a `.env`
copied from `.env.example`.

```bash
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d db
```

The database tests create and drop their own databases. They need a superuser URL to the
`postgres` database, in `WI_TEST_ADMIN_DATABASE_URL`, and they fail (not skip) without it:

```bash
export WI_TEST_ADMIN_DATABASE_URL="postgresql+psycopg://weekly_intel:<POSTGRES_PASSWORD>@127.0.0.1:55432/postgres"
```

## 3. Tests

From `backend/`:

```bash
uv run pytest -m "not db"
```

```bash
uv run pytest -m db
```

```bash
.venv312/bin/python -m pytest
```

Results recorded on 2026-12-22 against the manifest's files, after the F-1 to F-3 fixes (15 new tests), the A-1 fix from the adversarial self-audit (10 more), the I-1 to I-3 fixes from the final integrity investigation (26 offline, 3 database), the H-1 to H-3 final hardening (31 offline, 1 database), and the release-candidate review (1 offline, 2 database). In-process tests use `fsync` instead of macOS `F_FULLFSYNC` (the `plain_fsync` fixture in `tests/conftest.py`, for speed: 17 minutes otherwise); `test_durable_writes.py` and every subprocess test use the real call:

| Python | Offline (`-m "not db"`) | Database (`-m db`) |
|---|---|---|
| 3.14.8 | 1278 passed | 232 passed |
| 3.12.15 | 1278 passed | 232 passed |

## 4. Tests under the loopback guard

`docs/review/tools/loopback_only/sitecustomize.py` is loaded by every Python process that
inherits `PYTHONPATH`. It refuses DNS lookups of any host except localhost, refuses
connections to any non-loopback address, and appends each attempt to
`LOOPBACK_GUARD_LOG`. From `backend/`:

```bash
: > /tmp/loopback-attempts.log && PYTHONPATH=../docs/review/tools/loopback_only LOOPBACK_GUARD_LOG=/tmp/loopback-attempts.log uv run pytest
```

```bash
wc -l < /tmp/loopback-attempts.log
```

Expected: every test passes and the log has 0 lines. Recorded on 2026-12-22 (Python
3.14.8, after the F-1 to F-3, A-1, I-1 to I-3 and H-1 to H-3 changes, and R-1): 1510 passed, 0 attempts. libpq, which psycopg uses for the local database, opens
its own sockets and is not seen by the guard. That traffic goes only to
`127.0.0.1:55432`.

## 5. Static checks

From `backend/`:

```bash
uv run ruff check src tests && uv run ruff format --check src tests
```

```bash
uv run pyright && .venv312/bin/pyright --pythonversion 3.12
```

From the repository root:

```bash
git diff --check 00566fe
```

Recorded on 2026-12-22: all clean, with 0 Pyright errors on both versions.

## 6. Mutation suites

Each harness copies `backend/src`, `backend/tests`, `pyproject.toml`, `Dockerfile`,
`config/`, `deploy/` and `docs/` into a scratch directory, applies one source change, runs
the relevant tests, and deletes the copy. It never modifies the repository. The first run
is a CONTROL with no change. If the control fails, the harness prints `INVALID HARNESS` and
stops.

Outcomes:
- killed: the test run exited with 1;
- survived: it exited with 0;
- timeout: it exited with 124;
- anything else is invalid.

Neither a timeout nor an invalid run counts as killed. The harnesses use
`backend/.venv/bin/python` and run four copies in parallel.

From the repository root, with an empty scratch directory for each suite:

```bash
python3 docs/review/mutation/mut5.py "$PWD" "$(mktemp -d)"
```

| Harness | Safeguards covered | Recorded 2026-12-22, after the F-1 to F-3, A-1, I-1 to I-3 and H-1 to H-3 changes |
|---|---|---|
| `mut5.py` | Clocks and pauses, state directory and run root, Docker files, ledger identity, PostgreSQL locks and scope, authorization descriptor, report locking and its database binding (F-2), inspect's status (F-3), help text (F-1), run-lock ownership before every write (A-1) | 94 attempted, 93 caught, 1 survived (equivalent), 0 timed out, 0 invalid |
| `mut7.py` | Durable sync (`F_FULLFSYNC` on macOS, no fallback, failures raise), `O_NOFOLLOW`, head-first order with its directory sync, the ownership check between head and log, a head behind refused, the head's event rolled forward only if whole and chained and only under the lock, a first event only in the head (H-1 to H-3); a lock that cannot be asked is refused (R-1) | 19 attempted, 19 caught, 0 survived, 0 timed out, 0 invalid |
| `mut6.py` | The ledger lock checked before every write and before an operation returns (I-1); setting aside an unfinished last line: durable copy, directory fsync, compare before the cut, every copy recorded once, a mismatched copy refused (I-2, I-3) | 19 attempted, 19 caught, 0 survived, 0 timed out, 0 invalid |
| `mut4b.py` | Ledger budget, pauses, spacing, torn lines, revocation and expiry, the gate, authorization terms, real-mode runner checks | 47 attempted, 47 caught |
| `mut2.py` | Runner and fetch: budget, 403 latch, size and disk limits, path pinning, scope, journal chain, resume checks | 49 attempted, 49 caught |
| `mut3.py` | Two stages: supplement rules, target selection, assessment, reports | 31 attempted, 31 caught |

Every control passed (unmodified copies: 312, 377, 243, 83, 283 and 328 tests, for `mut5`, `mut4b`, `mut2`, `mut3`, `mut6` and `mut7`). Four targets were moved to the same safeguard's new place after H-2 (`mut2` "head unchecked", `mut5` "recovery does not check its owner", three in `mut6`), and two more after R-1 (`mut5` "run lock never verified", `mut6` "a lost lock is never noticed"). The 12 mutants added for F-1 to F-3, and the 6 for A-1 (marked in `mut5.py`), were all caught. Older harness output reports only kills ("47 of 47 killed"); any survivor is listed by name. Two PostgreSQL-only mutants of I-1 were applied by hand and caught by `test_a_ledger_writer_whose_lock_dies_mid_operation_never_acts_on_it`: a lost lock reported as `ledger_corrupt` instead of `ledger_lock_lost`, and a cut made without comparing the file. The three PostgreSQL-only mutants of the 2026-12-21 remediation (run-lock busy, clock offset, lock database) were applied by hand and are not in these harnesses.

To rerun one mutant, append its index (0-based) after the two paths. A mutant shows as
`SURVIVED` when the tests still pass with that safeguard removed. The one expected survivor
is in `mut5.py`, "any platform has a clock". It is equivalent, because reading the boot id
fails on those platforms anyway.

## 7. Manual, read-only checks

Run these from the repository root: `wi spike-a` reads `config/` relative to the current
directory (L-13). `--project backend` selects the backend environment without changing
directory.

The approved scope and limits:

```bash
uv run --project backend wi spike-a plan
```

The requests a mock run would plan, sending nothing:

```bash
uv run --project backend wi spike-a dry-run --mock --list
```

Real mode refuses without a root, before anything else. Expected:
`refused: a real run needs --root or WI_SPIKE_A_ROOT ...` and exit status 2.

```bash
env -u WI_SEC_USER_AGENT -u WI_SPIKE_A_ROOT uv run --project backend wi spike-a run --real --campaign review-check --as-of 2026-12-01
```

A CLI mock run also checks free disk. Below 20 GiB it is refused with
`refused: N bytes free, 21474836480 required`, and it creates nothing. The tests exercise
the same runs with an injected host.

These were recorded on 2026-12-22 with the equivalent
`PYTHONPATH=backend/src backend/.venv/bin/python -c "from weekly_intel.cli import main; ..."`,
because this checkout's installed `wi` script is broken (see `limitations.md`). The plan and
the dry run printed the scope and limits; the real run was refused for the missing root;
the mock run was refused at 13.50 GiB free, and nothing was created.

## 8. Where to look first

1. `backend/src/weekly_intel/collect/sec.py`: `SecTransport.handle_request` and
   `open_sec_gateway`, the only network transport.
2. `backend/src/weekly_intel/collect/campaign.py`: `SecLedger.reserve`, `answered`,
   `_refresh`, `LedgerState.wait` and `holds`, `_exclusive` and `_check_clock`.
3. `backend/src/weekly_intel/spike_a/authorization.py`: `execution_plan`, `_read` and
   `load_authorization`.
4. `backend/src/weekly_intel/spike_a/runner.py`: `start_run`, `start_supplement`,
   `resume_run`, `report_run` and `_check_run_ledger`, `inspect_run` and `_live_state`, `_ledger` and `_preflight`, and the reconciliation in
   `_session`.
5. `backend/src/weekly_intel/spike_a/fetch.py`: `RunTransport`, which enforces path pinning,
   journal-before-send, and the size and disk limits.
6. `backend/tests/unit/test_sec_bypass.py`, which pins the network boundary by scanning the
   source.

Questions worth asking, each tied to `limitations.md`:
- Are the F-2 and F-3 fixes complete? See `runner._check_run_ledger`, `runner._live_state` and `campaign.ledger_identity`.
- Is a lost connection in the middle of an operation acceptable when detection is by
  corruption (L-3)?
- Is the authorization's trust model enough (threat model AR-1)?
