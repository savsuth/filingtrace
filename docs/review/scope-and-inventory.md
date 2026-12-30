# SEC Spike A: release scope and change inventory

Base commit: `580d8b6c8c60c1214dbb3fc5beb8a969a6253fff` (branch `master`). Everything below
is uncommitted in the working tree. Nothing has been staged, committed or stashed.

## 1. What a release would contain

The working tree is one unit. `spike_a/observe.py` and `spike_a/validate.py` import the
`extract/` package to read downloaded XBRL, so the SEC path cannot be released without the
extraction modules. The release scope is therefore every changed and new file listed in
section 3: 132 entries (12 modified, 120 new). The review package in `docs/review/` is
listed apart. It is review material, not part of the release.

Dependencies are unchanged: `backend/pyproject.toml` and `backend/uv.lock` equal `580d8b6`.
No migration was added. Alembic's head is `0002`, as at `580d8b6`.

## 2. Review tiers

| Tier | Meaning | Review depth recommended | Entries |
|---|---|---|---|
| S1 | Security-critical: the SEC gate, the ledger, clocks, state location, the authorization, the real backend, settings | Line by line | 11 |
| S2 | Execution control: runner, CLI, fetch, journal, mock backend, scope and planning | Line by line | 11 |
| S3 | Offline processing of downloaded bytes (XBRL readers, validation, observations, assessment, reports, document store). Opens no socket | Spot check; focus on parser limits (`extract/xmlsafe.py`) and size limits | 19 |
| S4 | Deployment: Dockerfile, Compose files, image check, CI step | Line by line (short) | 5 |
| S5 | Tests and fixtures | Read the tests named in `architecture.md`; skim the rest | 80 |
| S6 | Documentation: spike documents, ADR 0001 revision 9, PLAN.md | Read `docs/spikes/real-execution.md`; the ADR and PLAN changes concern M1 extraction and are outside the SEC review | 6 |

Size of S1 plus S2: 6,489 lines in 22 files. That includes the unchanged parts of the three modified files: `collect/http.py`, `settings.py` and `cli.py`.

## 3. Complete inventory (135 entries)

"Modified" shows lines added and removed against `580d8b6`. "New" shows the file's line
count. Hashes are in `release-manifest.sha256`.

| Tier | Path | Change | Size |
|---|---|---|---|
| S1 | `backend/src/weekly_intel/chained_log.py` | new | 209 lines |
| S1 | `backend/src/weekly_intel/durable.py` | new | 40 lines |
| S1 | `backend/src/weekly_intel/collect/boot_clock.py` | new | 96 lines |
| S1 | `backend/src/weekly_intel/collect/campaign.py` | new | 884 lines |
| S1 | `backend/src/weekly_intel/collect/edgar_setup.py` | new | 310 lines |
| S1 | `backend/src/weekly_intel/collect/http.py` | modified | +63 -11 |
| S1 | `backend/src/weekly_intel/collect/refusal.py` | new | 9 lines |
| S1 | `backend/src/weekly_intel/collect/sec.py` | new | 660 lines |
| S1 | `backend/src/weekly_intel/collect/sec_state.py` | new | 165 lines |
| S1 | `backend/src/weekly_intel/settings.py` | modified | +22 -2 |
| S1 | `backend/src/weekly_intel/spike_a/authorization.py` | new | 323 lines |
| S1 | `backend/src/weekly_intel/spike_a/real_sec.py` | new | 131 lines |
| S2 | `backend/src/weekly_intel/cli.py` | modified | +12 -0 |
| S2 | `backend/src/weekly_intel/spike_a/__init__.py` | new | 1 lines |
| S2 | `backend/src/weekly_intel/spike_a/cli.py` | new | 504 lines |
| S2 | `backend/src/weekly_intel/spike_a/fetch.py` | new | 323 lines |
| S2 | `backend/src/weekly_intel/spike_a/journal.py` | new | 364 lines |
| S2 | `backend/src/weekly_intel/spike_a/mock_sec.py` | new | 514 lines |
| S2 | `backend/src/weekly_intel/spike_a/plan.py` | new | 482 lines |
| S2 | `backend/src/weekly_intel/spike_a/runner.py` | new | 946 lines |
| S2 | `backend/src/weekly_intel/spike_a/scope.py` | new | 140 lines |
| S2 | `backend/src/weekly_intel/spike_a/stops.py` | new | 46 lines |
| S2 | `backend/src/weekly_intel/spike_a/walk.py` | new | 214 lines |
| S3 | `backend/src/weekly_intel/document_store.py` | new | 197 lines |
| S3 | `backend/src/weekly_intel/extract/__init__.py` | new | 1 lines |
| S3 | `backend/src/weekly_intel/extract/completeness.py` | new | 134 lines |
| S3 | `backend/src/weekly_intel/extract/dimension_defaults.py` | new | 176 lines |
| S3 | `backend/src/weekly_intel/extract/graphs.py` | new | 61 lines |
| S3 | `backend/src/weekly_intel/extract/instance.py` | new | 473 lines |
| S3 | `backend/src/weekly_intel/extract/intervals.py` | new | 74 lines |
| S3 | `backend/src/weekly_intel/extract/linkbase.py` | new | 401 lines |
| S3 | `backend/src/weekly_intel/extract/locations.py` | new | 77 lines |
| S3 | `backend/src/weekly_intel/extract/normalize.py` | new | 794 lines |
| S3 | `backend/src/weekly_intel/extract/periods.py` | new | 339 lines |
| S3 | `backend/src/weekly_intel/extract/schema.py` | new | 340 lines |
| S3 | `backend/src/weekly_intel/extract/taxonomy_check.py` | new | 210 lines |
| S3 | `backend/src/weekly_intel/extract/taxonomy_set.py` | new | 658 lines |
| S3 | `backend/src/weekly_intel/extract/xmlsafe.py` | new | 364 lines |
| S3 | `backend/src/weekly_intel/spike_a/assess.py` | new | 242 lines |
| S3 | `backend/src/weekly_intel/spike_a/observe.py` | new | 878 lines |
| S3 | `backend/src/weekly_intel/spike_a/report.py` | new | 553 lines |
| S3 | `backend/src/weekly_intel/spike_a/validate.py` | new | 68 lines |
| S4 | `.github/workflows/ci.yml` | modified | +2 -0 |
| S4 | `backend/Dockerfile` | modified | +10 -2 |
| S4 | `deploy/compose.sec.yaml` | new | 43 lines |
| S4 | `deploy/compose.yaml` | modified | +3 -0 |
| S4 | `deploy/verify-edgar.sh` | new | 81 lines |
| S5 | `backend/tests/conftest.py` | modified | +27 -0 |
| S5 | `backend/tests/fixtures/taxonomy/README.md` | new | 20 lines |
| S5 | `backend/tests/fixtures/taxonomy/manifest.yaml` | new | 70 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/chameleon.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/cyc-1.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/cyc-2.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/dup-a.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/dup-b.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/ext-redef.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/ext-types.xsd` | new | 14 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/ext.xsd` | new | 31 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/ext_def.xml` | new | 25 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/ext_pre.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/mismatch.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/std-a-part.xsd` | new | 6 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/std-a.xsd` | new | 12 lines |
| S5 | `backend/tests/fixtures/taxonomy/set/xbrldt-mini.xsd` | new | 8 lines |
| S5 | `backend/tests/fixtures/taxonomy/synthetic/standard-mini.xsd` | new | 13 lines |
| S5 | `backend/tests/fixtures/taxonomy/synthetic/syn-2025.xsd` | new | 37 lines |
| S5 | `backend/tests/fixtures/taxonomy/synthetic/syn-2025_def.xml` | new | 48 lines |
| S5 | `backend/tests/fixtures/xbrl/README.md` | new | 76 lines |
| S5 | `backend/tests/fixtures/xbrl/manifest.yaml` | new | 260 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/basic.xml` | new | 27 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/datetime_period.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/decimals_out_of_range.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/dimensions.xml` | new | 19 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/duplicates_consistent.xml` | new | 14 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/duplicates_inconsistent.xml` | new | 12 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/excess_digits.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/float_lexical.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/forever.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/fraction.xml` | new | 12 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/malformed.xml` | new | 8 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/missing_decimals.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/namespace_scope.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/nil_mixed.xml` | new | 12 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/nil_with_decimals.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/precision.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/repeated_dimension.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/scenario.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/segment_content.xml` | new | 9 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/tuple.xml` | new | 9 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/two_schema_refs.xml` | new | 12 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/typed_member.xml` | new | 11 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/unbound_prefix.xml` | new | 9 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/unit_not_simplest.xml` | new | 9 lines |
| S5 | `backend/tests/fixtures/xbrl/synthetic/wrong_scheme.xml` | new | 11 lines |
| S5 | `backend/tests/integration/test_sec_ledger_lock.py` | new | 532 lines |
| S5 | `backend/tests/integration/test_sec_lock.py` | new | 418 lines |
| S5 | `backend/tests/manual_clock.py` | new | 53 lines |
| S5 | `backend/tests/spike_a_helpers.py` | new | 199 lines |
| S5 | `backend/tests/unit/test_deploy_sec_state.py` | new | 52 lines |
| S5 | `backend/tests/unit/test_document_store.py` | new | 270 lines |
| S5 | `backend/tests/unit/test_edgar_setup.py` | new | 793 lines |
| S5 | `backend/tests/unit/test_extraction_properties.py` | new | 353 lines |
| S5 | `backend/tests/unit/test_extraction_status.py` | new | 303 lines |
| S5 | `backend/tests/unit/test_http.py` | modified | +44 -0 |
| S5 | `backend/tests/unit/test_instance.py` | new | 624 lines |
| S5 | `backend/tests/unit/test_intervals.py` | new | 66 lines |
| S5 | `backend/tests/unit/test_normalize.py` | new | 475 lines |
| S5 | `backend/tests/unit/test_normalize_audit.py` | new | 440 lines |
| S5 | `backend/tests/unit/test_periods.py` | new | 435 lines |
| S5 | `backend/tests/unit/test_real_execution.py` | new | 683 lines |
| S5 | `backend/tests/unit/test_sec.py` | new | 920 lines |
| S5 | `backend/tests/unit/test_sec_bypass.py` | new | 227 lines |
| S5 | `backend/tests/unit/test_sec_hardening.py` | new | 1679 lines |
| S5 | `backend/tests/unit/test_sec_ledger.py` | new | 661 lines |
| S5 | `backend/tests/unit/test_settings.py` | modified | +8 -0 |
| S5 | `backend/tests/unit/test_spike_a_cli.py` | new | 208 lines |
| S5 | `backend/tests/unit/test_spike_a_journal.py` | new | 237 lines |
| S5 | `backend/tests/unit/test_spike_a_observe.py` | new | 237 lines |
| S5 | `backend/tests/unit/test_torn_line_crashes.py` | new | 209 lines |
| S5 | `backend/tests/unit/test_durable_writes.py` | new | 344 lines |
| S5 | `backend/tests/unit/test_spike_a_plan.py` | new | 276 lines |
| S5 | `backend/tests/unit/test_spike_a_runner.py` | new | 1100 lines |
| S5 | `backend/tests/unit/test_spike_a_stages.py` | new | 741 lines |
| S5 | `backend/tests/unit/test_taxonomy_hardening.py` | new | 432 lines |
| S5 | `backend/tests/unit/test_taxonomy_linkbase.py` | new | 338 lines |
| S5 | `backend/tests/unit/test_taxonomy_schema.py` | new | 183 lines |
| S5 | `backend/tests/unit/test_taxonomy_set.py` | new | 379 lines |
| S5 | `backend/tests/unit/test_xbrl_fixtures.py` | new | 191 lines |
| S5 | `backend/tests/xbrl_fixtures.py` | new | 148 lines |
| S6 | `PLAN.md` | modified | +188 -24 |
| S6 | `docs/adr/0001-m1-data-model.md` | modified | +797 -15 (D35 status text corrected 2026-12-22) |
| S6 | `docs/spikes/m1-spikes.md` | modified | +86 -0 |
| S6 | `docs/spikes/real-execution.md` | new | 576 lines |
| S6 | `docs/spikes/spike-a-authorization.example.json` | new | 20 lines |
| S6 | `docs/spikes/spike-a-execution.md` | new | 533 lines |

## 4. Review package (not part of the release)

| Path | Purpose |
|---|---|
| `docs/review/README.md` | Index, identification and reading order |
| `docs/review/architecture.md` | Reviewer-oriented architecture, eleven areas |
| `docs/review/threat-model.md` | Assets, actors, trust boundaries, failure modes, accepted risks |
| `docs/review/reviewer-guide.md` | Commands and procedures, none of which contact SEC |
| `docs/review/limitations.md` | Findings, blockers and accepted limitations |
| `docs/review/scope-and-inventory.md` | This file |
| `docs/review/adversarial-audit.md` | The implementing agent's adversarial self-audit |
| `docs/review/final-integrity-investigation.md` | The implementing agent's final journal and ledger integrity investigation |
| `docs/review/independent-review-handoff.md` | What is implemented, tested and not tested; blockers; commands for the reviewer |
| `docs/review/release-candidate-assessment.md` | Release-candidate verdict: verified here, verified by self-authored tests only, unverified, remaining M1 and spike work |
| `docs/review/release-manifest.sha256` | SHA-256 of every file in sections 3 and 4 except itself |
| `docs/review/tools/loopback_only/sitecustomize.py` | Test-time guard that refuses and records any non-loopback connection |
| `docs/review/mutation/mut2.py`, `mut3.py`, `mut4b.py`, `mut5.py`, `mut6.py`, `mut7.py` | The six mutation harnesses used for the recorded results |

## 5. Who changed what

All entries but one were made in the M1 sessions of 2026-12-18 to 2026-12-21: M1 extraction,
the SEC gateway, the Spike A runner, real-execution hardening, and the audit and release
review.

On 2026-12-22, findings F-1 to F-3 and A-1 were fixed (`limitations.md` sections 1 and 1a). These 10 entries
changed, and no file was added to the release scope:

| Path | Change |
|---|---|
| `backend/src/weekly_intel/cli.py` | F-1: help text and description of `spike-a` |
| `backend/src/weekly_intel/spike_a/runner.py` | F-2: `report_run` calls the new `_check_run_ledger` before recovery. F-3: `inspect_run` takes `sec`; new `_live_state` and `_lock_reaches_run_ledger`. A-1: `_held` yields `_owner`, every session journal gets it, and `_outputs` checks it |
| `backend/src/weekly_intel/spike_a/cli.py` | F-3: `inspect` passes the real backend for real runs (`_inspector`) and shows `unknown` |
| `backend/src/weekly_intel/spike_a/journal.py` | F-3: `RunLockUnavailableError`, a subclass of `RunLockedError`. A-1: `Journal(owner=...)`, `check_owner`, `RunNotHeldError` |
| `backend/src/weekly_intel/spike_a/real_sec.py` | F-3: an unreachable run lock raises `RunLockUnavailableError` |
| `backend/src/weekly_intel/collect/campaign.py` | F-3: `ledger_identity`, a read-only reader of the ledger's id, genesis and lock scope |
| `backend/tests/unit/test_sec_hardening.py` | Regression tests for F-2, F-3 and A-1; the report command test now names the run's ledger |
| `backend/tests/unit/test_spike_a_cli.py` | Regression test for F-1 |
| `backend/tests/integration/test_sec_ledger_lock.py` | PostgreSQL regression tests for F-2 and A-1 |
| `docs/spikes/real-execution.md` | Section 6.2: report binding, inspect status and run-lock ownership |

The other 122 entries still match the checksums recorded after the release review
(`after-release-review.sha256` in the session notes folder). The review package
(section 4) was updated to match.

Later on 2026-12-22, the final integrity investigation fixed I-1 to I-3 and documented I-4
(`limitations.md` section 1b, `final-integrity-investigation.md`). These 7 entries changed,
and 1 was added; every other entry matches `after-adversarial-audit.sha256`:

| Path | Change |
|---|---|
| `backend/src/weekly_intel/chained_log.py` | I-2, I-3: `set_aside` (durable copy, directory fsync, cut only if unchanged), `unrecorded`, `sync_directory` |
| `backend/src/weekly_intel/collect/campaign.py` | I-1: `_still_held`, checked before every write and before an operation returns. I-2: `torn_files`; repairs go through `set_aside` and record every unrecorded copy |
| `backend/src/weekly_intel/spike_a/journal.py` | I-2: `torn_files`; `recover` uses `set_aside` and records every unrecorded copy |
| `backend/tests/unit/test_torn_line_crashes.py` | New: crash injection in a killed process, system-call order, compare before cut |
| `backend/tests/unit/test_sec_hardening.py` | I-1: ledger lock lost at each check; creation under a lost lock |
| `backend/tests/integration/test_sec_ledger_lock.py` | I-1: PostgreSQL connection killed after the read, after the write, during a repair |
| `deploy/compose.sec.yaml` | I-4: a comment saying the host-and-container setup is not supported |
| `docs/spikes/real-execution.md` | 6.3: the ledger lock checks (I-1) and the coherence measurement (I-4) |

Last on 2026-12-22, the final hardening made H-1 to H-3 (`limitations.md` section 1c). These
11 entries changed, and 2 were added; every other entry matches
`after-integrity-investigation.sha256`:

| Path | Change |
|---|---|
| `backend/src/weekly_intel/durable.py` | New: `sync` (`F_FULLFSYNC` on macOS, `fsync` on Linux, failure raises) and `sync_directory` |
| `backend/src/weekly_intel/chained_log.py` | H-2: head holds the whole event, written first with its directory synced; `append` with an ownership check between head and log; `check_head` returns the head's event to roll forward and refuses a head behind; `read_log`. H-1, H-3: `write_synced` uses `durable.sync` and `O_NOFOLLOW` |
| `backend/src/weekly_intel/collect/campaign.py` | H-2: appends through `chained_log.append`; rolls the head's event forward under the lock; a ledger whose first event is only in the head opens |
| `backend/src/weekly_intel/spike_a/journal.py` | H-2: `read_events` includes the head's event; `recover` rolls it forward after checking its owner |
| `backend/src/weekly_intel/document_store.py` | H-1: syncs through `durable` |
| `backend/tests/conftest.py` | `plain_fsync`: in-process tests use `fsync`, not `F_FULLFSYNC`, for speed (subprocess tests and `test_durable_writes.py` use the real call) |
| `backend/tests/unit/test_durable_writes.py` | New: H-1 to H-3 |
| `backend/tests/unit/test_torn_line_crashes.py` | Crash points for the new order (nine) |
| `backend/tests/unit/test_sec_hardening.py` | Ownership check counts for the new order; creation under a lost lock |
| `backend/tests/unit/test_sec_ledger.py` | The last event removed is restored; a full disk on the head or on the log; the damage cases (a non-last line removed, an event added after the head) |
| `backend/tests/unit/test_spike_a_journal.py` | The last line removed is restored; an event added after the head is refused |
| `backend/tests/integration/test_sec_ledger_lock.py` | PostgreSQL: the connection killed between the head and the log |
| `docs/spikes/real-execution.md` | 6.6 durability and order of writes; failure table |

The release-candidate review (2026-12-22) fixed R-1 (`limitations.md` section 1d). These 7
entries changed and none was added; every other entry matches `after-final-hardening.sha256`:

| Path | Change |
|---|---|
| `backend/src/weekly_intel/collect/campaign.py` | R-1: `_still_held` refuses a lock that cannot be asked |
| `backend/src/weekly_intel/spike_a/runner.py` | R-1: `_owner` refuses a run lock that cannot be asked |
| `backend/tests/spike_a_helpers.py` | `ProcessLock`: the offline ledger lock declares itself held |
| `backend/tests/unit/test_sec_hardening.py` | R-1 regression test; `ScopedLock.assert_held`; `ProcessLock` where `nullcontext` stood |
| `backend/tests/unit/test_durable_writes.py` | Two refusal assertions name their reason |
| `backend/tests/integration/test_sec_ledger_lock.py` | The remaining lock window, on one machine and across two |
| `docs/adr/0001-m1-data-model.md` | D35 status: the reader exists; the decision waits on real filings |

