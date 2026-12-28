# ADR 0001: M1 data model (migrations 0002 to 0004)

Status: Proposed, revision 9, 2026-12-18. Migration 0002 is implemented and committed
(`00566fe`), including the revision 7 run-start linkage and the revision 8 remediation. 0003
and 0004 are not implemented. Revision 9 adds the XBRL specification review that 0003 depends
on (section 17); it changes no implemented schema. The three-layer architecture
(reported fact, canonical concept, calculation) is approved in principle. Section 15 gives
the approval status of every other decision. Nothing here has been migrated.

*2026-12-23:* the paragraph above is history. Migrations 0003 to 0006 are implemented and tested on
synthetic data. That approves no decision in section 15: those that wait for real filings still do.

Context: PLAN.md sections 2.4, 5.2 to 5.4 and 13 (M1), the M0 review, and the reviews of
revisions 2 to 7. Revisions 5 to 8 are focused revisions. Revision 7 settles how a run
records the configuration snapshot it captures (section 11.2). Revision 8 records the
remediation of the 0002 implementation review. Neither changes the architecture.

## Evidence this revision relies on

Everything below was checked on 2026-12-15. Nothing else in this document is evidence.

| # | Claim | How it was checked |
|---|---|---|
| E1 | The dev database is at Alembic `0001`, and all nine M0 tables hold 0 rows | Row counts read from the dev database |
| E2 | `ElementTree.canonicalize(rewrite_prefixes=True)` gives equal output for nested elements whose prefixes and attribute order differ | Local test, Python 3.14.8 |
| E3 | A QName in text that is **not** declared to the canonicaliser comes out as `g:Revenues` with the `g` declaration dropped. The binding is silently lost | Same test |
| E4 | With `qname_aware_tags` and `qname_aware_attrs` (including `xsi:type`) declared, QName content is rewritten consistently and compares equal | Same test |
| E5 | The canonicaliser drops comments, treats CDATA the same as escaped text, keeps whitespace, and **silently expands an internal DTD entity** | Same test |
| E6 | PostgreSQL 18.7 accepts `'1.'`, `'NaN'` and `'Infinity'` as `numeric`, and `'NaN' = 'NaN'` is true. A CHECK `value = lexical::numeric` therefore does not reject non-finite values | Read-only queries on the dev database |
| E7 | The revision 3 CHECK `(ended_reason = 'superseded') = (superseded_by IS NOT NULL)` evaluates to NULL when `ended_reason` is NULL, and a NULL CHECK passes | Same |
| E8 | A foreign key whose referencing columns include a stored generated constant column works. It rejected a target whose status is wrong and a target in another filing | Throwaway `postgres:18` container, removed afterwards |
| E9 | A composite foreign key under MATCH SIMPLE accepts a row with one NULL column. A CHECK requiring that column closes the gap | Same container |
| E10 | A `DEFERRABLE INITIALLY DEFERRED` constraint trigger rejected an incomplete calculation at COMMIT | Same container |
| E11 | `sha256()` is immutable and can be used in a CHECK. A CHECK tying a hash column to its content rejected a wrong hash | Same container and the dev database |
| E12 | The M0 Docker image copies `backend/uv.lock` into `/app`, but has no build argument for the git SHA. Pipeline runs in the container cannot learn their commit today | `backend/Dockerfile` |

Added in revision 5:

| # | Claim | How it was checked |
|---|---|---|
| E13 | Two clock writers in two sessions: the second waits for the first, then gets the next number (1 then 2). A reader during the first writer's open transaction sees the old value | Throwaway `postgres:18` container, two concurrent `psql` sessions (T1) |
| E14 | A writer that rolls back leaves no gap: the next writer gets the same number | Same (T2) |
| E15 | A REPEATABLE READ writer that updates the clock after a concurrent stamp fails with "could not serialize access due to concurrent update". Writers must therefore use READ COMMITTED | Same (T3) |
| E16 | A partial unique index on `change_set (writer_xid) WHERE seq IS NULL` rejects a second open change set in one transaction. A trigger checking `writer_xid = pg_current_xact_id() AND seq IS NULL` rejects a row written against a committed change set | Same (T4) |
| E17 | `0.5 * power(10::numeric, d)` is exact for d = 6 and d = -20 | Same (T5) |
| E18 | XBRL 2.1 (corrected errata 2012-11-14): §4.6.3, a non-nil, non-fraction numeric item MUST have exactly one of `precision` or `decimals`; §4.6.4 and §4.6.5, INF means exact; §4.6.6, decimals is inferred from precision as `precision - floor(log10(abs(v))) - 1`, a value of 0 gives INF, and precision 0 means nothing is known; §4.6.7, "correct to n places" is round half to even | Read from xbrl.org by a fetch agent. §4.10 (v-equal) was not read verbatim |
| E19 | Calculations 1.1 (REC 2023-02-22): §5.2.3, the rounded interval is the closed `[v - 0.5*10^-d, v + 0.5*10^-d]`, and `[v, v]` for INF; §5.7, interval addition adds the bounds, and a weight w gives `[min(x1*w, x2*w), max(x1*w, x2*w)]`, so a weight of -1 gives `[-x2, -x1]`; §5.3, `calc11e:excessDigits`; §5.6, only-nil duplicates are consistent and ignored, nil mixed with non-nil is inconsistent; §5.2.4, the truncation mode uses different intervals | Same |
| E20 | Duplicates Working Group Note (2025-01-14) §3.3: consistent duplicates need all closed intervals to overlap, **and** values reported to the same accuracy must be equal (2,000 and 3,000, both decimals -3, are inconsistent). OIM 1.0 (errata 2023) §3.3: `{decimals}` only, no precision property. xBRL-XML §3.1: precision is converted to decimals by XBRL 2.1 §4.6.6, and `xbrlxe:unsupportedZeroPrecisionFact` rejects precision 0 | Same. OIM §6 (duplicates) was read only through a summary, not verbatim |
| E21 | **Secondary source only.** The Altova `sec-edgar-tools` EFM validator says: EFM 6.5.17, no fact may carry `precision`; EFM 6.5.37, `decimals` must not make non-zero digits read as zero; EFM 6.5.5, segment children must be `xbrldi:explicitMember`; EFM 6.5.39, a typed dimension must be defined in a standard taxonomy | Read from GitHub. The EDGAR Filer Manual itself is on sec.gov and was **not** read, because SEC requests are blocked. The 6.5.5 and 6.5.39 comments appear to conflict, and that is unresolved |

Added in revision 6. These probes used simplified tables in a throwaway `postgres:18`
container, not the ADR's schema. The container was removed afterwards.

| # | Claim | How it was checked |
|---|---|---|
| E22 | **Defect, old ordering.** With the cross-transaction checks run IMMEDIATE before the clock UPDATE (revision 5, 2.3 step 4), a derive transaction (new calculation on claim 1) and an extract transaction (later claim 2 with a different value) both committed. A current calculation then rested on a displaced input. This happened in both commit orders | Two concurrent sessions, real `DEFERRABLE INITIALLY DEFERRED` constraint triggers forced IMMEDIATE by `SET CONSTRAINTS` |
| E23 | **Fix, new ordering.** With the same triggers left deferred to COMMIT, so they run after the clock UPDATE, the second committer was refused in both orders: `restatement_dependents` when derive committed first, `calculation_input_eligible` when extract committed first. Its clock increment rolled back, so `last_seq` was 1, not 2 | Same |
| E24 | **Defect.** Revision 5's partial unique index `change_set (writer_xid) WHERE seq IS NULL` let a transaction open a second change set after stamping its first | Same container, one session |
| E25 | **Fix.** A full unique constraint on `change_set (writer_cluster_id, writer_xid)` rejected a second change set after stamping. A change set inserted inside a savepoint that was rolled back did not block a new one | Same |
| E26 | A non-superuser role can call `pg_control_system()` on PostgreSQL 18, so `system_identifier` works as a column default for the pipeline role. Comparing the normalised integer `decimals` treats a lexical `'+2'` as equal to `2` | Same |

Added in revision 7:

| # | Claim | How it was checked |
|---|---|---|
| E27 | The real 0002 schema, with `fk_change_set_run_id_run` made DEFERRABLE INITIALLY DEFERRED, supports the 11.2 run-start transaction:<br>(A) a new config: one transaction abandoned the stale run, opened a change set for the reserved run id, captured the snapshot, inserted the run pointing at it, and stamped seq 1;<br>(B) the same config again: snapshot reused, no change set, clock unchanged;<br>(C) a failure after the run insert rolled everything back, including the stale run's status and the clock;<br>(D) a change set for a run id that is never inserted was refused at COMMIT by the deferred key;<br>(E) two stages capturing the same new config concurrently (the other committed first): one snapshot, both runs reference it, the second committed an empty change set | A probe script as the pipeline role against a scratch database on the dev cluster, dropped afterwards. The schema was the 0002 migration plus one `ALTER CONSTRAINT`; the start logic was a prototype in the probe, not `db/runs.py`. ON CONFLICT waiting on an *uncommitted* conflicting insert was not exercised |

Added in revision 9 (2026-12-18). Specifications were read verbatim by fetch agents from the
URLs in section 17.1. The SEC material is documentation only: the EDGAR Filer Manual index
page, Volume II chapter 6, the EDGAR XBRL Guide (text extracted locally from the PDF with
`pdftotext`) and the EDGAR API page. No EDGAR filing, archive or data API was requested.

| # | Claim | How it was checked |
|---|---|---|
| E28 | XBRL 2.1 §4.2: every instance MUST contain at least one `schemaRef`, pointing to an XML Schema that starts DTS discovery (§3.2). §4.3: `linkbaseRef` in an instance is optional | XBRL 2.1, errata 2013-02-20 |
| E29 | XBRL 2.1 §4.7.2: a date-only `startDate` means T00:00:00 of that date; a date-only `endDate` or `instant` means T00:00:00 of the **next** day. §4.7.3.2 and §4.7.4: `segment` and `scenario` hold one or more elements from any non-xbrli namespace and must not be empty | Same |
| E30 | XBRL 2.1 §4.8: a monetary item has one ISO 4217 measure, a shares item `xbrli:shares`, a pure item `xbrli:pure`. §4.8.4: a `divide` must not have S-Equal measures in both numerator and denominator, and units MUST be in their simplest form | Same |
| E31 | XBRL 2.1 §4.10: S-Equal compares element children as a **sequence** (order matters) and attributes as a set, resolving prefixes. C-Equal contexts can have different ids (Example 26). Duplicate items: same name, P-Equal, C-Equal, U-Equal. The text does not make duplicates invalid. The numeric V-Equal definition is internally inconsistent ("N significant figures" against "lower of the decimals") | Same |
| E32 | XBRL 2.1 §4.6.2: `unitRef` MUST occur on numeric items and MUST NOT occur on non-numeric items. §1.4: numeric items derive from decimal, **float or double**, or fractionItemType. §4.6.3: a nil or fraction item MUST NOT carry `precision` or `decimals` (the sentence is ambiguous about which clause "in which case" binds) | Same |
| E33 | OIM 1.0 §6: duplicates are facts with equal values for **every** dimension (core and taxonomy-defined). §6.1 complete: equal values (numeric by value, so `1` = `1.0`) and equal or absent `decimals`. §6.2 and §6.2.1 consistent: complete, or numeric with closed intervals of width 10^-d (zero width for infinity) that all overlap; facts with the same `decimals` MUST have the same value; consistency is not transitive. §6.3 inconsistent: everything else. §6: duplicates are not an error in OIM; removing one modifies the report | OIM 1.0, errata 2023-04-19. Replaces the summary-only reading in E20 |
| E34 | OIM 1.0 §3.3: `decimals` only on non-nil numeric facts; no precision property. §3.4: numerator and denominator are unordered collections; `xbrli:pure` maps to an absent unit; default members MUST NOT appear in the model; typed dimension values are compared by actual value in their base datatype, and complex, list and union types are not allowed. §4: prefixes are not part of the model | Same |
| E35 | Dimensions 1.0 §3.1.4.5: an explicit member is a QName that MUST be a valid domain member. §3.1.4.4: a typed member has exactly one child, valid against the `typedDomainRef` declaration. §2.7.1.2: a default member MUST NOT appear in a context (`DefaultValueUsedInInstanceError`); §3.1.4.1: an omitted dimension takes its default. §3.1.4.2: one value per dimension per context. §3.2: d-equal by s-equal2; Example 23 treats reordered members as equal | Dimensions 1.0, errata 2012-01-25 |
| E36 | Calculations 1.1 re-read: E19 is correct. Additions: §5.3 excess digits and §5.6 nil mixtures are errors only in a binding calculation; bindings use dimensionally aligned data points (OIM); consistent duplicates contribute the **intersection** of their intervals (§5.5); inconsistent duplicates stop the binding; the 1.1 arcrole `https://xbrl.org/2023/arcrole/summation-item` forms a separate network from the 2003 arcrole; the rounding mode is a run-time option (§5.2.1). Nothing about periods or members summing to totals | Calculations 1.1 REC 2023-02-22 |
| E37 | EDGAR Filer Manual Volume II is version 79 (2026-12-07). Its chapter 6 is now one page that points to the EDGAR XBRL Guide for the technical rules | sec.gov documentation |
| E38 | EDGAR XBRL Guide (November 2026). Its tables cite the old rule numbers as "EFM v68":<br>- 6.5.4: no `xbrli:scenario`.<br>- 6.5.17: no `precision` attribute.<br>- 6.5.37: `decimals` must not truncate non-zero digits.<br>- 6.5.12: duplicate facts must be consistent. The guide's 9.10 uses closed intervals, says equal `decimals` must give equal values, and keeps the maximum-`decimals` value.<br>- 6.5.7: no S-Equal contexts, with "set-equal" segment children.<br>- 6.5.11: no duplicate units.<br>- 6.5.38: no `forever`.<br>- 6.5.3 and 6.5.23: every identifier is the CIK. The examples use scheme `http://www.sec.gov/CIK`.<br>- 6.5.39 and 6.7.20: no custom typed dimensions.<br>- No tuples and no `ix:fraction`.<br>- 6.22.3: one release year per DTS.<br>- Its standard-taxonomy list includes `cyd`, `spac`, `rxp` and others.<br>- Calculation inconsistencies do not affect EDGAR validity.<br>- Governing specifications: XBRL 2.1, Calculations 1.1, "Dimensions version 1.1", OIM 1.0 | sec.gov documentation, sections 1.2.2, 2, 3.1.2, 5.11.3, 6.2.1, 8.4 to 8.6, 9 |
| E39 | The text of old EFM 6.5.5 appears nowhere in the guide. Rule 6.5.5 itself was **not read**. The guide's current 6.5.4 and 6.5.5 are unrelated guidance on signs and negating labels | Same |
| E40 | SEC API page: the aggregate XBRL APIs include facts that "Use a non-custom taxonomy" and "Apply to the entire filing entity"; frames choose the fact "last filed". It does not say "dimensional" | sec.gov documentation, page reviewed 2025-04-08 |

**Not evidence.** No SEC data has been fetched, and spikes A and B are **not** done.
- Tag names, file names, namespace patterns and the authoritative-instance rule below are
  expectations. They are not verified.
- The XBRL comparison rule in 5.5 has not been checked against the XBRL specifications yet.
  That check is a required step (T-XBRL-SPEC in section 14). *Revision 9: done (E31, E33,
  E36, E38); see 5.5 and 17.*
- Revision 9 reads specifications and SEC rules, not filings. Every statement about what the
  five companies' instances contain is still an expectation for spike A (17.4).

## 0. Change summaries

### 0.0000 Revision 9 against revision 8

A specification review with nothing implemented. Earlier reasoning is kept, and revision 9
notes are marked where they change it.

| Change | Sections |
|---|---|
| The verbatim reads required before 0003 are done: OIM §6 and XBRL 2.1 §4.10. They confirm the 5.5 duplicate rule. EDGAR's own duplicate rule (E38) is the same closed-interval rule | 5.5, 14, 17 |
| The EFM rules in E21 now come from SEC's own guide (E38), not a secondary source. `precision`, excess digits, `scenario` and custom typed dimensions are all EDGAR errors | 4.3, 5.4, 15 |
| New 4.4: context, period, entity, unit and duplicate-key normalisation as fail-closed rules C1 to C12 | 4.4 |
| Namespace registry: the patterns must follow the guide (https, `xbrl.fasb.org`, `cyd`). The revision 8 patterns would reject a 10-K that uses the `cyd` taxonomy | 4.1 |
| Typed members: EDGAR permits typed dimensions from standard taxonomies (E38), so the 6.5.5 against 6.5.39 conflict no longer matters. D8 is revised to OIM value equality. 0003 omits the typed columns (D41, **approved 2026-12-18**) | 4.3, 15 |
| Fractions are never skipped or converted. One fraction fact is rejected with a recorded reason, and the extraction fails only when rejection cannot be safe (D38, **approved 2026-12-18 with a clarification**). The first proposal, failing the whole extraction for any fraction, was replaced by this narrower policy | 5.4, 5.6, 7.5, 9 |
| Accounting identity checks use Calculations 1.1 interval overlap (D39, **approved 2026-12-18**) | 15, 17 |
| D38 temporal rule (required by the user 2026-12-18) and its representation (D44): rejections are claims ordered by filed_at, read through the `fact_claim` view; a later fact supersedes a rejection; the history stays reproducible by knowledge sequence; coverage can cite a rejection | 5.6, 7.5, 9, 10.1, 12.1, 13.3, 15, 17 |
| Migration 0003 readiness matrix | 17.6 |
| New decisions D30 to D43 and a decision matrix | 15, 17 |

### 0.000 Revision 8 against revision 7

Remediation of the 0002 implementation review. Every item is implemented and tested (14).

| Change | Mechanism | Sections |
|---|---|---|
| A change set belongs to a run that is running when it commits | `change_set_run_running`, a deferred constraint trigger, locks the run row `FOR SHARE` at COMMIT. `knowledge_transaction` also locks it `FOR SHARE` at its start and raises `RunNotRunningError`. Locks are always taken run row first, then the clock, so the two paths cannot deadlock | 2.3, 11.2 |
| Finishing an abandoned run fails | `_finish` requires exactly one updated row and raises `RunNotRunningError`. On a failing stage the original error stays as `__context__` | 11.2 |
| The clock cannot advance without a change set | `knowledge_clock_has_change_set`, a deferred constraint trigger: at COMMIT a change set must carry the new `last_seq` | 2.3 |
| History rows survive the table owner | `forbid_change`, `forbid_delete` and `forbid_truncate` triggers on every history table. `filing_identity_immutable` allows only collection columns to change. Owner and superuser limits are stated in 13.2 | 13.2 |
| A retrieval's run is its change set's run | Composite key `(retrieval.created_change_set_id, run_id)` to `change_set (id, run_id)`, with the superkey `UNIQUE (id, run_id)` on `change_set`. It is immediate, because the change set always exists before its retrievals | 6.2, 13.2 |
| CI cannot mark pull-request or local builds `ci` | The images job sets `BUILD_SOURCE=ci` only for a push to `main`, and `local` for every other event. This is still not a trusted production build (D26) | 3.1 |

### 0.00 Revision 7 against revision 6

| Change | Sections |
|---|---|
| A run records the config snapshot it captures, at INSERT. The run's id is reserved first, and the change set's foreign key to `run` is deferred. Stale-run recovery, the change set, the snapshot (`ON CONFLICT (sha256) DO NOTHING`), the run row and the stamp all happen in **one** run-start transaction. It is a knowledge transaction only when the snapshot is new. Rejected: setting `config_snapshot_id` once after insert, and capturing in a separate earlier run (11.2) | 2.2, 2.3, 3.2, 6.1, 11.2, 13.2, 15 (D28) |
| Recovery order corrected to match what the "one running run per stage" index allows: abandon stale runs first, then insert the new run, in the same transaction | 11.2 |

### 0.0 Revision 6 against revision 5

| # | Change | Sections |
|---|---|---|
| 1 | **Blocking.** Every check that reads rows other transactions can change (cross-transaction checks) is a deferred constraint trigger that fires at COMMIT, after the clock UPDATE in step 5 has taken the clock row lock. Step 4 may make only the intra-transaction allowlist IMMEDIATE. Before: step 4 ran them before the lock, and both racing transactions could commit (E22). After: the second committer is refused (E23) | 2.3, 5.2, 7.3, 7.5, 9, 13.2 |
| 2 | **Blocking.** The calculation-input and coverage-target eligibility checks are deferred commit-time constraint triggers (`calculation_input_eligible`, `coverage_target_eligible`), no longer BEFORE INSERT triggers | 7.3, 9 |
| 3 | **Blocking.** One change set per transaction is a full unique constraint on (`writer_cluster_id`, `writer_xid`), so it also holds after stamping (E24, E25) | 2.2, 2.3, 2.5 |
| 4 | Confirmation and restatement compare the normalised `decimals` (`IS NOT DISTINCT FROM`), not `decimals_lexical` | 5.5, 7.3, 7.5 |
| 5 | `decimals` must lie in [-30, 30]. Outside that range is `invalid_fact` (`decimals_out_of_range`), and a CHECK enforces it | 5.4 |
| 6 | One trigger name throughout: `require_own_open_change_set` | 5.2, 9, 13.2 |
| 7 | Database credentials are part of the provenance trust boundary | 3.3, 13.1 |
| 8 | D25 depends on spike A | 15 |

### 0.1 Revision 5 against revision 4

| Issue | Resolution | Sections |
|---|---|---|
| 1 Stale calculations | Revision 4 contradicted itself: inputs replaced by our correction closed their dependents at once, but a company restatement left the old calculation current until the next derive. Now both close in the same change set. A calculation ends as `inputs_ended` when an input extraction ends, and as `inputs_restated` when a newer filing's claim for an input key differs in value or decimals. Coverage that cites the fact or the calculation moves to `pending` in that same change set. A deferred trigger refuses the COMMIT otherwise. There is no mutable "stale" flag: ending is the staleness record, and the derive stage writes a new calculation. Current therefore always means eligible | 7.5, 9, 10.4 |
| 2 Accuracy propagation | Every fact stores its closed interval (`value_low`, `value_high`), tied to `value` and `decimals` by CHECK (Calculations 1.1 §5.2.3). Subtraction propagates by interval arithmetic (§5.7). A calculation stores its value and interval, both checked by trigger. Duplicates follow the Duplicates Note §3.3. Excess digits are rejected by CHECK. `precision` is rejected (EFM 6.5.17, secondary source), so no stored fact has an indeterminate interval | 5.3 to 5.5, 7.2, 7.3 |
| 3 Clock guarantees | Each guarantee is confirmed with evidence E13 to E16. Changes: `change_set.writer_xid`, one open change set per transaction (unique index), a trigger that requires the change set to be this transaction's own open one, writers in READ COMMITTED, and identity sequences never used for ordering | 2.2 to 2.4, 14 |
| 4 Typed QNames | Resolution is now schema-aware (declarations and the type derivation chain), not string-shape based. M1 **fails closed** on any `xbrldi:typedMember` until spike A captures real SEC examples to use as fixtures. No real examples are identified yet, because SEC requests are blocked | 4.3 |
| 5 Build provenance | CI injects the git SHA, the dirty flag and the source into a root-owned `BUILD_INFO.json` at build time. At runtime the pipeline verifies the lockfile hash, the installed packages against `uv.lock`, the Python version and the PostgreSQL version. Environment variables are never read for provenance. The image digest is recorded as asserted by the host, not verified. Production briefings accept only CI-built, clean, verified runs | 3 |

### 0.2 Revision 4 against revision 3

| Finding | Change | Sections |
|---|---|---|
| 1 Historical visibility | Visibility now comes from a **knowledge sequence**, not timestamps. Every knowledge-writing transaction is a `change_set` that takes the next number from a one-row `knowledge_clock` just before COMMIT, while holding that row's lock, so the numbers follow commit order exactly. `known_at` is a sequence number. Timestamps are labels only. Every historical table refers to change sets instead of `finished_at`, `ended_at`, `valid_from` and `valid_to` | 2, 10, 11 |
| 2 Calculation integrity | M1 forbids calculation-to-calculation inputs, so cycles cannot exist. Inputs carry copied keys, so their company, concept, dimensions, unit, period dates and value are checked by composite foreign keys and CHECKs. A deferred trigger requires both inputs and the arithmetic. Inputs never change after insert. When an input stops being current, its dependent calculations and coverage close in the same change set. Lifecycle CHECKs are NULL-safe | 7 |
| 3 Reproducibility | `run` records git SHA and dirty flag, Python version, lockfile hash, database version and image digest. `run_component` records extractor, taxonomy registry, formula, loader, coverage-rule and edgartools versions. Row-level versions are tied to them by foreign key | 3 |
| 4 Downgrades | Every data-bearing downgrade refuses, 0004 included. `data_loss_dump` is removed with its tests. Recovery is a restored backup or a forward migration | 12 |
| 5 Referential integrity | An `owner_key` is added on concepts and dimension sets, so extension concepts and dimensions can belong only to the fact's company (declarative). Composite foreign keys are added for `segment.first_filing_id`, for `retrieval` filing and company, and for coverage targets (company, period, no dimensions). The rules SQL cannot enforce are listed with service checks and negative tests | 4, 5, 8, 9, 13 |
| 6 XBRL values | The xs:decimal grammar is enforced in code and by CHECK. Non-finite values are rejected. The original lexical forms of `decimals` and `precision` are stored. Validation rules are written out. Comparison uses intervals, with precision converted to effective decimals, and an indeterminate result for unknown precision | 5.4, 5.5 |
| 7 Typed dimensions | A C14N contract with QName detection. Schema-typed QName content is declared to the canonicaliser, and unknown types fail. DOCTYPE and processing instructions are rejected. The CHECKs require the XML and its hash to be both present or both NULL, and the hash to be correct. Representative tests are listed | 4.3 |
| 8 Lifecycle | Every lifecycle CHECK is rewritten NULL-safe (`IS NOT DISTINCT FROM`, `num_nonnulls`). `abandoned` becomes an explicit status with `recovered_by_run_id`. One running run per stage is a unique index. Crash recovery is a stated, testable procedure | 11, 5.2, 7 |
| 9 Decisions | Every decision has a status (approved, provisional or blocked on a spike) and the evidence or tests needed before implementation | 15 |

Structural changes as a result:
- **The empty dimension set.** `fact.dimension_set_id` is NOT NULL. The empty set, id 0
  and key `''`, means "no dimensions". This removes the NULL handling of NULLS NOT DISTINCT
  and makes composite foreign keys over dimensions possible.
- **Lifecycle timestamps.** `started_at` and `finished_at` remain on extractions as
  informational wall-clock times. They are never used for visibility.

## 1. Model overview (unchanged in principle)

- **Layer 1, reported facts.** One `fact` row is one value claimed by one filing, read by
  one extraction from that filing's authoritative instance. It never changes.
- **Layer 2, canonical concepts.** `canonical_concept` is a stable identity. `concept_map`
  rows belong to one configuration snapshot. Resolution happens per company and per
  canonical concept.
- **Layer 3, calculations.** In M1, these are period derivations within one concept. They
  record their exact inputs and formula version. M2 extends the layer through a migration.

All three layers can be read as of any knowledge sequence number (section 10).

## 2. Knowledge sequence and change sets (finding 1)

### 2.1 What `known_at` means

**`known_at` is a knowledge sequence number N.** "As known at N" is the database state made
of exactly the change sets numbered 1 to N. It is not a timestamp.

Wall-clock times are kept as labels. A timestamp can be turned into a sequence number, but
only approximately (2.4).

### 2.2 Tables

`knowledge_clock` has exactly one row:

| Column | Type | Notes |
|---|---|---|
| `id` | smallint PK | CHECK `id = 1` |
| `last_seq` | bigint NOT NULL | CHECK `last_seq >= 0`, starts at 0 |
| `last_committed_at` | timestamptz NULL | |

`change_set`, one per knowledge-writing transaction:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | Surrogate key only. Identity sequences are not transactional and can have gaps, so `id` is **never** used for ordering |
| `writer_cluster_id` | bigint NOT NULL DEFAULT `knowledge_cluster_id()` | The cluster's `system_identifier` from `pg_control_system()`, read by a STABLE SQL function (E26). A cluster created by `initdb` (including a restore target) gets a new value |
| `writer_xid` | xid8 NOT NULL DEFAULT `pg_current_xact_id()` | The transaction that owns the change set. The top-level id, also inside a savepoint |
| `run_id` | FK run NOT NULL, **DEFERRABLE INITIALLY DEFERRED** | Deferred because the run-start transaction (11.2) opens its change set before the run row exists. It is still enforced at COMMIT (E27 D) |
| `stage` | text NOT NULL | |
| `opened_at` | timestamptz NOT NULL DEFAULT now() | |
| `seq` | bigint NULL UNIQUE | The commit-order number, taken from `knowledge_clock` |
| `committed_at` | timestamptz NULL | |
| CHECK | `(seq IS NULL) = (committed_at IS NULL)`, `seq IS NULL OR seq >= 1` | |
| Unique | (writer_cluster_id, writer_xid), with no WHERE clause | **At most one change set per transaction, open or stamped** (E25). xid8 never repeats within one cluster. A restored database runs in a new cluster with a new `system_identifier`, so restored rows cannot collide with new transactions. Revision 5's partial index `WHERE seq IS NULL` allowed a second change set after stamping (E24) |

### 2.3 Write protocol

Implemented once, in `db/knowledge.py`, and the only way to write knowledge:
1. `BEGIN ISOLATION LEVEL READ COMMITTED`. This is required: a REPEATABLE READ or
   SERIALIZABLE writer fails on the clock update under concurrency (E15). The function
   asserts the isolation level.
2. `INSERT INTO change_set (run_id, stage) RETURNING id`. This opens the change set, which
   is owned by this transaction.
3. Do the work. Every new knowledge row carries `created_change_set_id` set to this id, and
   every end it records carries `ended_change_set_id` set to it.
4. Optionally `SET CONSTRAINTS <intra-transaction allowlist> IMMEDIATE`. The allowlist holds
   only checks that read nothing another transaction can change:
   - `calculation_inputs_complete`, which reads the calculation's own inputs and the facts
     they copy, and those facts never change.

   **Cross-transaction checks must never be in this list.** They stay deferred and fire at
   COMMIT, after step 5 has taken the clock row lock:
   - `calculation_input_eligible`;
   - `coverage_target_eligible`;
   - `restatement_dependents`;
   - `extraction_end_dependents`;
   - `calculation_end_dependents`.

   `run_company_parent_running` is not in either list. `run` and `run_company` are
   operational rows written outside change sets, and the stage advisory lock (11.2)
   serialises their writers, not the clock. `change_set_stamped` also stays deferred, because it can only pass after step 5.
5. `UPDATE knowledge_clock SET last_seq = last_seq + 1, last_committed_at = clock_timestamp()
   WHERE id = 1 RETURNING last_seq`, then set `seq` and `committed_at` on the change set. A
   `lock_timeout` is set for this statement, so a stuck writer fails instead of hanging.
6. `COMMIT`. The deferred cross-transaction triggers fire here while the clock row lock is
   still held. Under READ COMMITTED each query in a trigger function takes a new snapshot.
   Every knowledge transaction that committed earlier has finished (its COMMIT released the
   lock this transaction waited for in step 5), so those queries see all of its rows. A
   violation raises an error. The transaction rolls back, including its clock increment, so
   no gap is left (E23).

**Why this ordering closes the race.** Two knowledge transactions can only commit one after
the other, because each holds the clock row lock from step 5 to the end of COMMIT. The
second therefore runs its cross-transaction checks after the first has committed, and sees
the first's rows. Running them before step 5 (revision 5) let both check against a world
without the other's uncommitted rows, and both committed (E22).

**Cost.** The clock lock is now held while the deferred checks run, not only for the stamp.
The checks are indexed lookups bounded by the transaction's own rows (one extraction, or
one derive batch). The extra wait for other writers is not measured; T-KNOW-13 records it.

**Guarantees, and how each is shown:**

| Guarantee | Mechanism | Evidence or test |
|---|---|---|
| The counter update is transactional | `last_seq` is an ordinary column, changed by UPDATE. No PostgreSQL sequence is involved | E13, E14 |
| No nontransactional sequence decides commit order | The only sequence is the `id` identity, and `id` is never used for ordering | Schema review; T-KNOW-7 |
| Concurrent writers get a consistent order | The UPDATE takes the clock row's lock until COMMIT. A second writer waits, then reads the committed value and takes the next number | E13; T-KNOW-1 |
| A rollback leaves no permanent gap | The increment rolls back with its transaction, and the next writer reuses the number | E14; T-KNOW-2 |
| Readers never see a partly committed change set | The change set's `seq`, its rows and the clock increment commit atomically in one transaction. Readers filter on `seq <= N` with N read from the clock | E13 (an uncommitted stamp is invisible); T-KNOW-3 |
| Historical data cannot be written without a valid change set | `created_change_set_id NOT NULL` with a foreign key on every knowledge table, plus the `require_own_open_change_set` trigger (`seq IS NULL AND writer_cluster_id = knowledge_cluster_id() AND writer_xid = pg_current_xact_id()`) on INSERT and on UPDATE of end columns | E16; T-KNOW-4, T-KNOW-5 |
| All writes in one transaction share one change-set number | At most one change set per transaction, open or stamped: unique (`writer_cluster_id`, `writer_xid`). Every row must point to the transaction's own open change set | E25; T-KNOW-6, T-KNOW-11 |
| Cross-transaction invariants hold at every commit | The cross-transaction checks are deferred constraint triggers that fire at COMMIT, after the clock row lock is taken | E22 (old ordering fails), E23 (new ordering holds); T-STALE-9 to 12, T-COV-RACE |
| No writes after stamping | Stamping sets `seq`, after which the trigger refuses further rows against that change set | T-KNOW-5 |

`change_set_stamped`, a deferred trigger, refuses a COMMIT whose change set has no `seq`.
`change_set_seq_once` refuses setting `seq` twice.

Revision 8 adds three guards:
- **`knowledge_clock_has_change_set`**, a deferred trigger: refuses a COMMIT that advanced the
  clock unless a change set carries the new `last_seq`, so a clock advance with no change
  set is impossible (T-KNOW-15).
- **`change_set_run_running`**, a deferred trigger: at COMMIT it locks the change set's run
  `FOR SHARE` and refuses unless the run is `running`. It is deferred because the
  run-start transaction opens its change set before its run row exists (11.2).
- **An early run-row lock in `knowledge_transaction`.** Before opening the change set it
  takes the same `FOR SHARE` lock, so its lock order is run row then clock. The run-start
  transaction locks stale run rows before the clock too, so the two cannot deadlock
  (run-row locks are always taken before the clock).

**The run-start transaction** (11.2) is the one knowledge transaction whose change set
names a run that does not exist yet. It reserves the run id first, and the deferred key on
`change_set.run_id` is checked at COMMIT. It follows steps 1 to 6 like any other knowledge
transaction, and it is a knowledge transaction only when it captures a new snapshot.

### 2.4 Read protocol

- **Exact.** Read `N = SELECT last_seq FROM knowledge_clock`. That value is committed, so
  every change set numbered N or lower has committed. Every later read filters on
  `seq <= N`. Briefings store N.
- **From a timestamp (approximate).** `as_known_at(K)` is `as_known(max seq WHERE
  committed_at <= K)`. It is approximate, because `committed_at` is stamped just before
  COMMIT and wall clocks can step.

### 2.5 How each kind of history uses it

| History | Row created in | Row ended in | Notes |
|---|---|---|---|
| Filing discovery | `filing.discovered_change_set_id` | never | `collection_status` is current operational state. Its history is the retrievals and extractions |
| Retrieval | `retrieval.created_change_set_id` | never | Failed attempts get their own change set, so "had we tried by N" can be answered |
| Bytes | none; the first retrieval of the bytes dates them | never | `document` is byte identity |
| Extraction and facts | `fact_extraction.created_change_set_id`; facts inherit it, guarded by the trigger | `fact_extraction.ended_change_set_id` | |
| Calculation and inputs | `calculation.created_change_set_id` | `calculation.ended_change_set_id` | |
| Coverage | `coverage.valid_from_change_set_id` | `coverage.valid_to_change_set_id` | |
| Configuration | `config_snapshot.created_change_set_id`; concept maps and files inherit it | never | |
| Segment catalogue | `segment.created_change_set_id` | never | |

Visibility of a row at N:
- `created.seq <= N`, and
- either `ended` is NULL or `ended.seq > N`.

Runs, `run_company` and `run_component` are operational records, not knowledge, and are not
versioned this way.

**Evidence ids.** Briefings (M3) store both `knowledge_seq` and exact evidence rows
(`fact_id`, `calculation_id`, coverage row id). The ids reproduce what was cited. The
sequence number reproduces everything else visible at the time.

**Tradeoffs.**
- All knowledge writers serialise on the clock row for the time between step 5 and COMMIT
  (one statement plus the commit). Integrity checks run before the lock (step 4).
- The alternative, storing transaction ids and checking them against a saved snapshot with
  `pg_visible_in_snapshot`, needs no lock. It is not used: transaction ids restart in a
  database restored with `pg_dump`, which would make old snapshots wrong. The sequence is
  ordinary data and survives backup and restore.

**Tests** (T-KNOW). These are integration tests against the real 0002 schema, using two
concurrent sessions where stated. The mechanisms behind 1 to 4, 6 and 11 were shown in a
throwaway container (E13 to E16, E24, E25). **None of these tests is written or passing
yet.**

| # | Scenario | Expected outcome |
|---|---|---|
| T-KNOW-1 | Session A stamps and holds the transaction open; session B starts stamping | B blocks until A commits, then gets A's number + 1. A reader during A's open transaction sees the old `last_seq` |
| T-KNOW-2 | A stamps, then rolls back; B stamps | B gets the number A had; `last_seq` has no gap |
| T-KNOW-3 | Reader R reads N. Writer W commits change set N+1 with rows. R then queries with `seq <= N` | R's results exclude every row of N+1. A query of N+1 after W's commit returns all of its rows, never some |
| T-KNOW-4 | Insert a knowledge row with a NULL change set, or with another transaction's or a committed change set | Rejected (NOT NULL, foreign key, or the `require_own_open_change_set` trigger) |
| T-KNOW-5 | Stamp, then insert another row against the same change set before COMMIT; set `seq` twice | Both rejected |
| T-KNOW-6 | Open a second change set in one transaction before stamping | Rejected by unique (`writer_cluster_id`, `writer_xid`); every row of the transaction carries the one id |
| T-KNOW-7 | Two transactions whose identity `id` values are out of commit order (A gets the lower id and commits second) | Ordering by `seq` follows commit order; nothing reads `id` for order |
| T-KNOW-8 | A writer at REPEATABLE READ | `db/knowledge.py` refuses before writing. Bypassing it gives the E15 serialization failure |
| T-KNOW-9 | COMMIT without a stamp | `change_set_stamped` refuses the COMMIT |
| T-KNOW-10 | As-known reads at every boundary of the 10.3 timeline | Exactly the table in 10.3 |
| T-KNOW-11 | One session opens a change set, stamps it, then opens a second change set and writes a row to it. **Old-ordering arm:** a test-only schema with revision 5's partial index `(writer_xid) WHERE seq IS NULL`. **Fixed arm:** the real 0002 schema | Old arm: the second change set is accepted, showing the defect (as in E24). Fixed arm: rejected with a unique violation on (`writer_cluster_id`, `writer_xid`), and the transaction rolls back (as in E25) |
| T-KNOW-12 | (a) Open a change set in a savepoint, roll back the savepoint, open one again. (b) `pg_dump` the database, restore into a fresh cluster, then write | (a) Accepted. (b) Restored rows keep their old `writer_cluster_id`, new change sets carry the new cluster's id, and no false unique violation occurs |
| T-KNOW-13 | Measure the time the clock row lock is held, stamp to COMMIT end, for one extraction of a 10-K-sized instance with the deferred checks | A recorded number, used to judge writer contention. It is a measurement, not a pass/fail test |
| T-KNOW-14 | Static check of `db/knowledge.py` | The step 4 allowlist contains only `calculation_inputs_complete`; no cross-transaction trigger name appears in any `SET CONSTRAINTS` call |

## 3. Run and build provenance (issue 5)

### 3.1 Trust model

Environment variables in the running container are never read as provenance. Each value
comes from one of three sources:

| Source | What it can prove | Values |
|---|---|---|
| **Injected at build** by CI into `/app/BUILD_INFO.json`. The file is owned by root, mode 0444, and is not writable by the runtime user (uid 10001). Values are also set as OCI labels | Only what the builder asserts. Trust rests on who built the image | `git_sha`, `git_dirty`, `build_source` (`ci` or `local`), `build_lockfile_sha256`, `build_python_version`, `built_at` |
| **Verified at runtime** by the pipeline before a run starts | Facts about the running process and server, recomputed rather than trusted | Lockfile hash recomputed and compared with the build value; installed distributions compared with `uv.lock` pins (parsed with the standard library `tomllib`); Python version from `platform.python_version()` compared with the build value; PostgreSQL version from `SHOW server_version_num` on the live connection |
| **Asserted by the host**, recorded but not verified | Nothing the container can check | `image_digest`. An image cannot contain its own digest, and the host launcher reads it with `docker inspect` |

**Build in CI** (the images job, a change made with the 0002 work; revision 8):
1. Fail if `git status --porcelain` is non-empty after checkout. On a fresh checkout this
   only catches a later step that edits the tree before the build.
2. Choose the build source: `ci` only when the event is a push and the ref is
   `refs/heads/main`. Every other event, pull requests included, uses `local` and is never
   production-eligible. Pass `GIT_SHA=${{ github.sha }}`, `GIT_DIRTY=false` and the chosen
   `BUILD_SOURCE` as build arguments. On a pull request `github.sha` is GitHub's temporary
   merge commit, which is one more reason such images are `local`.
3. A Dockerfile `RUN` writes `BUILD_INFO.json`. It computes the lockfile hash and the
   Python version inside the build, then sets the file to root-owned 0444.
4. A test step runs the image as uid 10001 and asserts the file cannot be written.

**Build kinds.**

| Kind | How it is built | `build_source` | `git_dirty` | Production-eligible? |
|---|---|---|---|---|
| Local build | `deploy/build.sh` | `local` | From the host's git | Never |
| Local run, no image | `git` read at run start | `local` | From git | Never |
| Pull-request CI build | The images job, on a `pull_request` event | `local` | `false` (fresh checkout of GitHub's merge commit) | Never |
| Main-branch CI build | The images job, on a push to `refs/heads/main` | `ci` | `false` | The flag can be true, but see below: the image is not published, so no run uses it today |
| Trusted production build | **Does not exist yet.** It needs a published image, a signed attestation of how it was built, and verification of that attestation on the host before deploy (D26) | | | Only this kind should be trusted |

**What this does not establish.** `BUILD_SOURCE` is a build argument. Anyone can run
`docker build --build-arg BUILD_SOURCE=ci`, including from a dirty tree. The CI job also
neither publishes nor signs its image. So `build_source = 'ci'` means "built by CI from a
push to main" only for an image that came from CI. No such image is published today, and
nothing at deploy verifies where an image came from. Treating `production_eligible` as
trustworthy requires a published image with a signed attestation, verified on the host
before deploy (D26). None exists yet.

**Local image builds** use `deploy/build.sh`. It computes the SHA and the dirty flag from
the host's git, with untracked, non-ignored files counting as dirty, and sets
`BUILD_SOURCE=local`.

**Local runs outside a container:**
- `git_sha` and `git_dirty` come from running `git` in the repository at run start.
- The lockfile is compared with `git show <sha>:backend/uv.lock`.
- `build_source` is `local`.

### 3.2 Recorded on `run`

These are written once at INSERT. The pipeline has no UPDATE grant on any of them; M0's
grant on `git_sha` is withdrawn.

| Column | Type | Provenance |
|---|---|---|
| `git_sha` | text NOT NULL, CHECK `^[0-9a-f]{40}$` | Build (container) or runtime git (local) |
| `git_dirty` | boolean NOT NULL | Same |
| `build_source` | text NOT NULL, CHECK IN ('ci', 'local') | Build, or 'local' |
| `lockfile_sha256` | text NOT NULL, format CHECK | Recomputed at runtime |
| `environment_verified` | boolean NOT NULL | Runtime: the lockfile hash equals the build value (or the git copy locally) **and** every installed distribution matches its `uv.lock` pin |
| `python_version` | text NOT NULL | Runtime |
| `db_server_version` | text NOT NULL | Runtime, from the server |
| `image_digest` | text NULL | Asserted by the host, not verified |
| `production_eligible` | boolean GENERATED ALWAYS AS (build_source = 'ci' AND NOT git_dirty AND environment_verified) STORED | |
| `config_snapshot_id` | FK NULL | Written at INSERT by the run-start transaction, which captures the snapshot in the same transaction when its hash is new (11.2). NULL only for runs that read no configuration. Never updated |

A pipeline run whose `python_version` differs from the build value refuses to start: the
image is internally inconsistent.

`run_component` (run_id, component, version) is unchanged from revision 4, and row-level
versions are still tied to it by foreign key.

### 3.3 Dirty and unverified builds

- **Eligibility.** New production briefings (M3) cite only knowledge whose change sets
  belong to runs with `production_eligible`. The rule is enforced in the briefing read
  function, and a stub test covers it in M1. Dev runs still write knowledge (needed for
  development), but it never reaches a production briefing.
- **Recovery.** Code of a clean run comes from git at `git_sha`, dependencies from `uv.lock`
  at that SHA (verified by the hash), and configuration from its snapshot. Code of a dirty
  run cannot be recovered, and that is why it is ineligible.

**Operational assumptions** (not enforced by the database or by code):
- A `BUILD_INFO.json` that says `build_source = ci` is only as trustworthy as the party
  that built the image. Someone can build an image locally and write `ci` in it. Signed
  build attestations (for example GitHub artifact attestations, checked on the host before
  deploy) would close this gap. That is deployment work outside the M1 scope, and it is
  listed as decision D26.
- `image_digest` is whatever the host reports.
- **Database credentials are inside the trust boundary.**
  - **The problem.** The database cannot verify who inserted a `run` row. Anyone holding the
    pipeline role's credentials can insert a run that claims `build_source = 'ci'`,
    `git_dirty = false` and `environment_verified = true`, and then write knowledge under it.
    `production_eligible` is therefore only as trustworthy as the custody of those
    credentials.
  - **What follows:**
    - production credentials for the pipeline role live only on the production host, in
      the Compose environment file outside the repository (the M0 `.env` pattern), and are
      used only by the CI-built pipeline image;
    - development and tests use a separate database with their own credentials, so a dev
      run cannot write into production knowledge;
    - the API role has no INSERT on `run` or on any knowledge table (0001 grants pattern,
      tested in T-MIG);
    - credentials are rotated whenever they may have been exposed. Knowledge written in the
      exposure window cannot be told apart from honest knowledge, and is re-derived from
      stored documents if needed.
  - **What would close it.** Signing run rows with a key held only by CI-built images. That
    belongs to the same deferred decision as signed attestations (D26).

**Tests** (T-BUILD):
- `BUILD_INFO.json` is parsed, and `WI_GIT_SHA` set in the environment is ignored.
- A changed `uv.lock` (hash mismatch) gives `environment_verified = false`.
- A distribution version different from its pin gives `false`.
- A Python version mismatch refuses to start.
- `production_eligible` follows the generated rule for all 8 combinations.
- The pipeline cannot UPDATE any provenance column.
- The briefing eligibility stub excludes knowledge from ineligible runs.
- Images CI job: the file exists, is root-owned and read-only, and the job fails on a dirty
  checkout.

## 4. Concepts, namespaces, units and dimensions (findings 5 and 7)

### 4.1 Namespace normalisation (unchanged except ownership)

Every QName is resolved to its namespace URI, then to a taxonomy id through the registry in
`collect/taxonomies.py`. The registry version is recorded as the `taxonomy_registry`
component.

The registry, with expected entries to be confirmed in spike A:

| Namespace URI pattern | Taxonomy id |
|---|---|
| `^http://fasb\.org/us-gaap/\d{4}$` | `us-gaap` |
| `^http://fasb\.org/srt/\d{4}$` | `srt` |
| `^http://xbrl\.sec\.gov/(dei\|ecd\|country\|currency\|exch\|naics\|sic\|stpr)/\d{4}$` | the captured name |
| `^http://xbrl\.ifrs\.org/taxonomy/[0-9-]+/ifrs-full$` | `ifrs-full` |
| `http://www.xbrl.org/2003/iso4217` | `iso4217` |
| `http://www.xbrl.org/2003/instance` | `xbrli` |
| `http://www.xbrl.org/2009/utr` | `utr` |
| The filing's own extension `targetNamespace` | `ext.<cik10>` |

An unknown namespace fails the extraction (decision D7). `filing_namespace (filing_id,
namespace_uri, taxonomy, prefix_as_filed)` keeps the exact release per filing.

**Revision 9 (E38).** The table above is too narrow for real filings. The EDGAR XBRL Guide
locates the release year with these patterns: `https?://xbrl.sec.gov/[a-z0-9-]+/(yyyy)(q[234])?`,
`https?://(xbrl.)?fasb.org/[a-z-]+/(yyyy)(q[234])?` and `https?://ifrs.org/taxonomy/(yyyy)-..-../.*`.
Its standard-taxonomy list includes `cyd` (cybersecurity), which is used in 10-K Item 1C. The
revision 8 patterns accept only `http`, only `fasb.org` and no `cyd`, so they would fail those
filings. Recommendation (D7, D9):
- Each pattern takes the scheme `https?`, the optional `xbrl.` host prefix for fasb.org, and
  the optional `q2`/`q3`/`q4` suffix. The release (`yyyy` plus the suffix) goes into
  `filing_namespace`.
- `xbrl.sec.gov` abbreviations are an explicit allowlist taken from the guide's Table 6-5,
  restricted to those a 10-K or 10-Q can use: `dei`, `ecd`, `cyd`, `country`, `currency`,
  `exch`, `naics`, `sic`, `stpr`, `snj`. Spike A records which ones appear. Any other
  abbreviation still fails as unknown.
- The guide's rule 6.22.3 (one release year per DTS) supports keeping one release per
  filing.
- The extension namespace is the `targetNamespace` of the schema the instance's single
  `schemaRef` points to (C12 in 4.4). Any other namespace, such as another company's
  extension, fails.

Extension concepts collapse across a company's filings: `ext.<cik10>` plus the local name
(D42). This assumes a company does not reuse a local name with a different meaning. The
guide advises against changing declarations from period to period (section 5.6.2; only the
heading was read). Spike A compares the declarations of repeated local names.

`xbrl_concept`:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `taxonomy` | text NOT NULL | |
| `company_id` | FK NULL | |
| `owner_key` | bigint GENERATED ALWAYS AS (coalesce(company_id, 0)) STORED | 0 means standard |
| `local_name` | text NOT NULL | NCName CHECK |
| `created_change_set_id` | FK | |
| Unique | (taxonomy, owner_key, local_name) | |
| Unique | (id, owner_key) | Foreign-key target |
| CHECK | `(taxonomy LIKE 'ext.%') = (company_id IS NOT NULL)` | |

That `taxonomy` names the same company's CIK (`ext.<cik10>`) cannot be checked against
`company.cik` by a CHECK. It is service check S1 (section 13).

### 4.2 Units

The canonical form is unchanged: sorted namespace-qualified measures, with `/` for division.
An extension measure (`ext.<cik10>:...`) must name the fact's own company's CIK. That is
service check S2, because `fact` holds `company_id`, not the CIK.

Revision 9 makes this precise as rule C9 in 4.4 (E30, E34).

### 4.3 Dimensions and typed members (finding 7)

`dimension_set`:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | Id 0 is reserved for the empty set (key `''`, owner 0), inserted by migration 0003 |
| `key` | text UNIQUE NOT NULL | |
| `owner_key` | bigint NOT NULL | 0 if no member or axis is an extension, otherwise that company |
| `created_change_set_id` | FK | |
| Unique | (id, owner_key) | |

`dimension_set_member`:

| Column | Type | Notes |
|---|---|---|
| `dimension_set_id` | | |
| `set_owner_key` | | FK (dimension_set_id, set_owner_key) to dimension_set (id, owner_key) |
| `axis_concept_id` | | |
| `axis_owner_key` | | FK (axis_concept_id, axis_owner_key) to xbrl_concept (id, owner_key) |
| `member_concept_id` | NULL | |
| `member_owner_key` | NULL | FK (member_concept_id, member_owner_key) to xbrl_concept (id, owner_key) |
| `typed_c14n` | text NULL | |
| `typed_sha256` | text NULL | |
| PK | (dimension_set_id, axis_concept_id) | |

CHECKs, all NULL-safe:
- `axis_owner_key IN (0, set_owner_key)`;
- `(member_concept_id IS NULL) = (member_owner_key IS NULL)`;
- `member_owner_key IS NULL OR member_owner_key IN (0, set_owner_key)`;
- `(typed_c14n IS NULL) = (typed_sha256 IS NULL)`: both present or both absent;
- `num_nonnulls(member_concept_id, typed_c14n) = 1`;
- *Revision 9 (D41, approved): `typed_c14n`, `typed_sha256` and the three typed CHECKs are
  not part of 0003; see 4.3. They are kept here for the later migration.*
- `typed_sha256 IS NULL OR typed_sha256 = encode(sha256(convert_to(typed_c14n, 'UTF8')), 'hex')`:
  the hash is correct (pattern from E11);
- `set_owner_key` is never 0 for the empty set's members, which is vacuous because the
  empty set has no members.

**Ownership.** A standard-only set always has `owner_key = 0`. "Owner is 0 exactly when no
member is an extension" cannot be a row CHECK, because it is a property of all the rows
together. It is service check S3. If it is violated, nothing is corrupted silently: another
company's fact referencing that set fails its ownership CHECK.

**Typed members in M1: fail closed (issue 4).**
- Any fact whose context has an `xbrldi:typedMember` fails its extraction with
  `typed_member_unsupported`, naming the dimension, the context and the accession. No
  equivalence between typed members is ever claimed in M1 until the work below is done.
- Why it is acceptable: per E21 (a secondary source), EDGAR either allows only
  `xbrldi:explicitMember` in segments (EFM 6.5.5) or allows typed dimensions only from
  standard taxonomies (EFM 6.5.39). Those two comments conflict, so whether typed members
  can appear in SEC filings at all is unverified.
- Spike A adds a measured question: count `xbrldi:typedMember` occurrences in every 10-K
  and 10-Q instance of the five spike companies across the 16-quarter window, and record
  each typed axis and its namespace.

**Revision 9 update (E34, E35, E38, E39).**
- **Where typed members can occur.** The EDGAR XBRL Guide (5.11.3) forbids custom typed
  dimensions (EFM v68 6.5.39 and 6.7.20). It describes standard ones in use, for example
  `rxp:PmtAxis` payment contexts. Typed members from standard taxonomies are therefore valid
  in EDGAR instances today. Whatever old 6.5.5 said (its text was not found, E39), it does not
  change that. The revision 8 conflict is moot. Fail-closed (D19) stays, because which
  standard typed axes appear in 10-K and 10-Q instances remains unmeasured.
- **The specifications disagree on equality.**
  - Dimensions 1.0 compares typed members by s-equal2, which is structural with XPath 2.0
    comparison (§3.2).
  - OIM compares typed values by actual value in the domain's base datatype (§3.4, §5.1.2),
    and does not allow complex, list or union typed domains.
  - The revision 4 C14N byte equality matches neither. For an integer domain, `1` and `01`
    are different under C14N but equal in OIM, so C14N could miss a duplicate.
- **Revised D8.** When typed support is turned on, accept only simple-typed domains (the OIM
  subset). Compare by the canonical lexical form of the value in the base type's value
  space; complex content fails. The schema-aware C14N contract below is kept as history, and
  for the complex-content case if OIM is ever not enough.
- **D41, approved 2026-12-18.** Migration 0003 omits `typed_c14n` and `typed_sha256`, and
  makes `member_concept_id` and `member_owner_key` NOT NULL. Nothing typed can be stored
  while D19 fails closed, so these columns and their CHECKs would be untested schema. The
  migration that turns typed support on adds the typed columns, together with real fixtures.
  Typed members stay explicitly unsupported and fail closed (D19). The failed extraction
  records `typed_member_unsupported` with the dimension, the context and the accession.
  The raw filing stays in the document store (6.2), so future support can re-extract it under
  a new extraction version without fetching anything again. The columns, CHECKs and
  contract above are kept in this ADR as the design for that later migration.

**Revised 2026-12-28 (D19, approved by the project owner): set the fact aside, not the filing.**
- **What spike A measured.** All five NVIDIA reports of the pilot have typed members: 2 facts in
  each of the first three, 72 and 76 in the last two, of 803 to 1,305 facts. The axes are
  standard: `StatementOfFinancialPositionLocationBalanceAxis` and
  `StatementOfIncomeLocationBalanceAxis` (the value names a concept) and
  `RevenueRemainingPerformanceObligationExpectedTimingOfSatisfactionStartDateAxis` (a date).
  Failing the whole extraction would have refused every one of them.
- **The rule.** A fact whose context has a typed member is rejected, and the rest of the filing
  is read. Any other fault of that fact or context still fails the extraction as before.
- **Why it gets no `fact_rejection` row.** A row needs a dimension set, and typed members cannot
  be stored (D41). Without them the row would name another amount, often the company's
  total, and coverage would report that total as unreadable. So it has no key at all.
- **How it stays visible.** `pending_checks` states the number of facts not read. The
  taxonomy resolution is `partial` and lists every concept with its typed axis and count, and a
  briefing says which reports were read only in part. `rejected_count` and `is_complete` count
  `fact_rejection` rows only, so neither shows these facts.
- **What did not change.** No typed value is stored, compared or claimed equal to another. D8 and
  the storage design still wait for a decision to support them.

**Real fixtures.**
- *2026-12-28: the first one is `backend/tests/fixtures/xbrl/sec/0001045810-26-000101/`.*
- No real SEC typed-dimension example is identified yet. That needs SEC data, and SEC
  requests are blocked.
- If spike A finds typed members, the smallest enclosing `xbrli:context` excerpts, plus
  the schema declarations they use, are saved as fixtures under `backend/tests/fixtures/sec/`
  with accession number and source URL. These are public filings.
- If spike A finds none, typed support stays disabled. When a filing with a typed member
  first appears, its extraction fails loudly, and its excerpt becomes the first fixture.
- The C14N contract below is implemented only together with real fixtures.

**Schema-aware C14N contract** (designed now, implemented only with real fixtures).
Equivalence is established only through this procedure. Any step that cannot complete fails
with `typed_member_unnormalizable`.
1. **Input.** The single child element of `xbrldi:typedMember`, parsed from the stored
   instance with namespace scope tracked per node (ElementTree `iterparse` start-ns
   events). A DOCTYPE in the instance, or a processing instruction in the member, fails
   (E5).
2. **Domain declaration.** Follow the typed dimension's `xbrldt:typedDomainRef` (XBRL
   Dimensions 1.0) to the domain element declaration. Per EFM 6.5.39 (E21, unverified),
   that is expected to be in a standard taxonomy schema, which must be stored with the
   registry version. A reference that cannot be resolved fails.
3. **Type of every node.** Walk the member with the schema:
   - each element's declared type (global or local declaration, `ref`, complex type
     content model, `xsi:type` override resolved to a declared type);
   - each attribute's declared type.

   Unsupported constructs fail: wildcards (`xs:any`, `xs:anyAttribute`), `xs:anyType` or
   `xs:anySimpleType` content, substitution groups, and redefines.
4. **QName classification by derivation, not by string shape.** A simple type is
   QName-typed when its `xs:restriction` base chain reaches `xs:QName`. Any of the
   following fails as unsupported: `xs:NOTATION`, `xs:list` or `xs:union` with a
   QName-derived member type, and a derivation chain that cannot be resolved to a built-in
   type.
5. **Namespace resolution of QName values.**
   - Each QName value is resolved with the namespace bindings in scope at its node.
   - An unbound prefix fails.
   - An unprefixed QName value takes the in-scope default namespace (XML Schema QName rule).
     Because C14N prefix rewriting of an unprefixed value in a default namespace was not
     tested (E3 and E4 covered prefixed values only), an unprefixed QName value fails as
     unsupported until a test shows it is handled.
6. **Canonicalise.** `ElementTree.canonicalize(rewrite_prefixes=True, with_comments=False)`,
   with `qname_aware_tags` and `qname_aware_attrs` set to the Clark names of exactly the
   QName-typed elements and attributes from step 4, plus `xsi:type` (E4). String shape is
   used only as a cross-check: a QName-shaped value in content whose type step 3 could not
   establish has already failed.
7. **Hash.** `typed_sha256` = sha256 of the UTF-8 canonical form. Equal members are those
   with equal hashes.

Database CHECKs (unchanged from revision 4): `typed_c14n` and `typed_sha256` are both
present or both NULL; the hash equals sha256 of the stored text; exactly one of the explicit
member and the typed pair is set.

**Tests** (T-TYPED):
- **Fail-closed tests, now:** an instance with a typed member fails with
  `typed_member_unsupported` and stores nothing; the database CHECKs reject a missing half of
  the typed pair, a wrong hash, and an explicit-plus-typed member. *Revision 9 (D41): in
  0003 only the extraction-level fail-closed test applies, plus a CHECK test that a member
  row without `member_concept_id` is rejected. The typed-pair CHECK tests move to the
  migration that adds the typed columns.*
- **Contract tests,** required before typed support is turned on:
  - the 12 synthetic cases from revision 4;
  - a derived-QName type (a restriction of `xs:QName`) under two prefixes: equal;
  - a list of QName: fails;
  - an unresolvable `typedDomainRef`: fails;
  - an unbound prefix: fails;
  - an unprefixed QName value: fails;
  - a wildcard content model: fails;
  - **every real fixture from spike A** canonicalised twice, once with its prefixes
    rewritten by the test, giving equal hashes, plus one real member mutated in a
    QName-typed node giving a different hash.

### 4.4 Contexts, periods, entity, units and the duplicate key (revision 9)

Each rule below fails the extraction with the named code. None of them guesses. The
"Source" column separates specification text, SEC rules and our own choices.

| # | Rule | Source | Failure code |
|---|---|---|---|
| C1 | Every context's identifier has scheme exactly `http://www.sec.gov/CIK`, and its content, read as an integer, equals the filing company's CIK | SEC: every identifier is the CIK (guide 3.1.2, EFM v68 6.5.3 and 6.5.23). The scheme string comes from the guide's examples, not a stated rule; spike A confirms it | `entity_mismatch` |
| C2 | No `xbrli:scenario` | SEC: EFM v68 6.5.4 forbids it. XBRL 2.1 and Dimensions 1.0 allow it, so this is an EDGAR convention we rely on | `scenario_unsupported` |
| C3 | `xbrli:segment` children are only `xbrldi:explicitMember`. A fact with a `xbrldi:typedMember` is set aside as in 4.3 | XBRL 2.1 §4.7.3.2 allows any non-xbrli content, which we cannot model; our choice | `segment_content_unsupported`, `typed_member_unsupported` |
| C4 | At most one value per dimension in a context | Dimensions §3.1.4.2 | `repeated_dimension` |
| C5 | The `dimension` attribute and the member content are xs:QName. Whitespace is collapsed. Each is resolved with the namespace bindings in scope at its own element; unprefixed content takes the in-scope default namespace. Identity is the expanded name, mapped through 4.1. Prefixes are never compared | XML Schema QName; XBRL 2.1 §4.10; OIM §4 | `unbound_prefix`, unknown namespace (D7) |
| C6 | The dimension set key is the **set** of (axis, member) expanded-name pairs, sorted, so member order does not matter. No dimensions gives set 0 | Dimensions §3.2 Example 23, OIM §3.4, and SEC "set-equal segment children" (6.5.7). XBRL 2.1 S-Equal is order-sensitive; see 17.5 | none |
| C7 | An explicit member equal to its dimension's default fails. An omitted dimension means its default, which is how set 0 means "consolidated" | Dimensions §2.7.1.2 and §3.1.4.1. The check needs the `dimension-default` arcs from the DTS definition linkbases, so it waits for the linkbase reader (D2, spike B) | `default_member_in_context` |
| C8 | Periods: only a plain `YYYY-MM-DD` date, with no time and no time zone. A duration stores `start_date` = startDate and `end_date` = endDate as filed (end inclusive). An instant stores `end_date` = instant, with `start_date` NULL (the existing `fiscal_period` CHECK). The XBRL instant of "midnight after that date" is never materialised as date + 1. A `forever` period, a dateTime, a time zone, or `end_date < start_date` fails | XBRL 2.1 §4.7.2 (E29) and guide 9.7 give the meaning. SEC forbids `forever` (6.5.38). Date-only is our fail-closed choice | `period_unsupported` |
| C9 | Unit canonical form: each measure resolved as in C5. Numerator and denominator are multisets, sorted, joined with `*` and separated by `/`. A measure in both numerator and denominator fails. `xbrli:pure` stays an explicit unit; OIM's absent-unit mapping is one-to-one, so nothing is lost | XBRL 2.1 §4.8.4 and §4.10 (sets); OIM §3.4 | `unit_not_simplest` |
| C10 | The duplicate key is (concept expanded name, entity per C1, period per C8, dimension set per C6, unit per C9). `contextRef` and `unitRef` ids are not part of it | XBRL 2.1 §4.10 duplicates with C-Equal and U-Equal (Example 26), OIM §6 and guide 9.10 ("id attributes are not relevant"). In an instance without tuples, every fact is P-Equal | none |
| C11 | A numeric item inside a tuple fails | SEC: no tuples (guide 8.x, `ix:tuple` not allowed). XBRL 2.1 duplicates need P-Equal, which tuples complicate | `tuple_unsupported` |
| C12 | The instance has exactly one `link:schemaRef`. Its href resolves to a document stored for the same filing, whose `targetNamespace` is the extension namespace (4.1). An instance `link:linkbaseRef` is ignored: it is deprecated (guide 9.11, warning only) and cannot change a fact value | XBRL 2.1 §4.2 needs at least one. "Exactly one, local" is our expectation for SEC instances; spike A confirms | `dts_unsupported` |

**Tests** (T-CTX, synthetic instances, extraction level):
- C1: wrong scheme; another CIK; `0000320193` and `320193` both accepted for CIK 320193.
- C2 to C4: a scenario; a non-dimensional segment child; a repeated axis, each failing with
  its code and storing nothing.
- C5: the same member under two prefixes gives one dimension set; an unprefixed member
  under a default namespace resolves; an unbound prefix fails.
- C6: two contexts with the same two members in opposite order give one dimension set, and
  their facts are grouped as duplicates.
- C7: with a stub default map, a context naming the default fails. This test is written with
  the linkbase reader.
- C8: `2024-12-31T00:00:00`, `2024-12-31Z` and `forever` fail. An instant on 2024-12-31 and
  a duration ending 2024-12-31 store the same `end_date`. A duration with end before start
  fails.
- C9: `USD/shares` and the measures in reverse order give one canonical form; `USD/USD`
  fails.
- C10: two contexts with different ids and S-Equal content give duplicates.
- C11: a fact inside a tuple fails.
- C12: two schemaRefs fail; a remote schemaRef fails; an instance linkbaseRef is ignored.

## 5. Extraction and facts (findings 1, 5, 6 and 8)

### 5.1 Authoritative instance (unchanged; not verified)

- Only 10-K, 10-Q, 10-K/A and 10-Q/A filings are fact-extracted.
- Exactly one authoritative instance per filing is chosen by a rule covered by
  `extraction_version`. The expected rule is not verified and is blocked on spike A
  (decision D3):
  - for inline XBRL filings, SEC's extracted `<primary>_htm.xml`;
  - otherwise `EX-101.INS`.
- No candidate fails with `no_instance`. Several candidates fail with `ambiguous_instance`.
- Duplicates inside the instance are grouped by resolved context, not by `contextRef`.
  Consistency is decided by the 5.5 rule, and inconsistent duplicates fail the extraction.
  Revision 9 defines "resolved context" as the C10 key (4.4).

### 5.2 `fact_extraction`

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `run_id` | FK NOT NULL | |
| `filing_id`, `filename`, `document_id` | NOT NULL | FK (filing_id, filename, document_id) to filing_document |
| `extraction_version` | text NOT NULL | |
| `ext_component` | text GENERATED ALWAYS AS ('extractor') STORED | FK (run_id, ext_component, extraction_version) to run_component |
| `taxonomy_registry_version` | text NOT NULL | |
| `tax_component` | text GENERATED ALWAYS AS ('taxonomy_registry') STORED | FK (run_id, tax_component, taxonomy_registry_version) to run_component |
| `status` | text NOT NULL | CHECK IN ('succeeded', 'failed') |
| `error` | text NULL | |
| `started_at`, `finished_at` | timestamptz NOT NULL | Informational only |
| `fact_count`, `nil_count`, `duplicate_count`, `skipped_count` | integer NOT NULL | Each CHECK >= 0. *Revision 9 (D38): `skipped_count` becomes `rejected_count`, plus `is_complete`; see 5.6* |
| `created_change_set_id` | FK NOT NULL | |
| `ended_change_set_id` | FK NULL | |
| `ended_reason` | text NULL | CHECK IN ('superseded', 'retracted') |
| `superseded_by` | bigint NULL | |
| `succeeded_marker` | text GENERATED ALWAYS AS ('succeeded') STORED | |

Keys:
- Unique (id, filing_id).
- Unique (id, filing_id, document_id, status).
- FK (superseded_by, filing_id, document_id, succeeded_marker) to fact_extraction (id,
  filing_id, document_id, status). The replacement must be a succeeded extraction of the same
  filing and document (E8).
- Unique (filing_id, document_id, extraction_version) WHERE status = 'succeeded'.
- Unique (filing_id) WHERE status = 'succeeded' AND ended_change_set_id IS NULL: one current
  extraction per filing.

Lifecycle CHECKs, written NULL-safe:

| CHECK | Prevents |
|---|---|
| `(status = 'failed') = (error IS NOT NULL)` | A failed row with no error, or a succeeded row with one |
| `status = 'succeeded' OR fact_count = 0` | Facts counted on a failure |
| `status = 'succeeded' OR (ended_change_set_id IS NULL AND superseded_by IS NULL)` | A failed extraction being ended or replaced |
| `(ended_change_set_id IS NULL) = (ended_reason IS NULL)` | An end without a reason, or a reason without an end |
| `(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)` | The E7 hole: a replacement with no end reason, or "superseded" with no replacement |
| `superseded_by IS DISTINCT FROM id` | Self-replacement |
| `ended_change_set_id IS DISTINCT FROM created_change_set_id` | Ending in the creating transaction |
| `finished_at >= started_at` | Inverted timing |

Triggers (SQL):
- `require_own_open_change_set` on INSERT, and on UPDATE of `ended_change_set_id`.
- `immutable_except_end`: BEFORE UPDATE, refuses any change to a column other than
  `ended_change_set_id`, `ended_reason` and `superseded_by`, and refuses an update unless
  all three were NULL before.
- `extraction_end_dependents`: deferred to COMMIT, after the clock lock (2.3), on UPDATE of
  `ended_change_set_id`. It refuses the COMMIT if a current calculation has an input fact from this extraction, or a current
  coverage row references one of its facts (section 7.5).

### 5.3 `fact`

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `extraction_id`, `filing_id` | NOT NULL | FK (extraction_id, filing_id) to fact_extraction (id, filing_id) |
| `company_id`, `filed_at` | NOT NULL | FK (filing_id, company_id, filed_at) to filing (id, company_id, accepted_at) |
| `period_id` | NOT NULL | FK (period_id, company_id) to fiscal_period (id, company_id) |
| `concept_id`, `concept_owner_key` | NOT NULL | FK to xbrl_concept (id, owner_key); CHECK `concept_owner_key IN (0, company_id)` |
| `dimension_set_id`, `dimension_owner_key` | NOT NULL | FK to dimension_set (id, owner_key); CHECK IN (0, company_id). Id 0 means no dimensions |
| `unit` | text NOT NULL | Canonical form, regex CHECK |
| `value_lexical` | text NOT NULL | 5.4 |
| `value` | numeric NOT NULL | 5.4 |
| `decimals_lexical` | text NOT NULL | 5.4 |
| `decimals` | integer NULL | 5.4 |
| `value_low`, `value_high` | numeric NOT NULL | 5.5 |
| `context_ref` | text NOT NULL | |
| Unique | (extraction_id, period_id, concept_id, dimension_set_id, unit) | |
| Unique | (id, company_id, period_id, dimension_set_id) | Coverage target |
| Unique | (id, company_id, concept_id, dimension_set_id, unit, period_id, value, decimals, decimals_lexical, value_low, value_high) | Calculation-input target |

Triggers as in revision 4: immutable (BEFORE UPDATE OR DELETE raises), insert only in the
parent extraction's own open change set.

### 5.4 XBRL value validation

A fact with `unitRef` is numeric (XBRL 2.1). Validation runs in order. A failure fails the
whole extraction with `invalid_fact`, naming the concept, the context and the lexical value.

| # | Rule | Source | Result |
|---|---|---|---|
| V1 | `xsi:nil="true"` | | Not stored; `nil_count` increases. A nil fact with `decimals` or `precision` is `invalid_fact` (XBRL 2.1 §4.6.3, E18) |
| V2 | A fraction (`xbrli:numerator` and `xbrli:denominator`) | Duplicates Note §2 excludes fractions | Not stored; `skipped_count` increases. *Superseded by D38 (5.6): rejected with a recorded reason, or the extraction fails* |
| V3 | Text content after xs:decimal whitespace collapse | XML Schema | This becomes `value_lexical` |
| V4 | `value_lexical` matches `^[+-]?([0-9]+(\.[0-9]*)?\|\.[0-9]+)$` | XML Schema 1.0 xs:decimal | Otherwise `invalid_fact`. This rejects NaN, INF, exponents, separators, inner spaces and the empty string, so only finite values pass |
| V5 | A `precision` attribute is present | EFM 6.5.17 (E21, secondary; unverified) | `invalid_fact` (`precision_not_supported`). If spike A shows SEC filings do carry it, this rule is revisited using XBRL 2.1 §4.6.6 (E18) |
| V6 | `decimals` is absent (non-nil, non-fraction) | XBRL 2.1 §4.6.3 (E18) | `invalid_fact`. This is the "missing" case, and it never reaches the table |
| V7 | `decimals` matches `^(INF\|[+-]?[0-9]+)$`, and a finite value lies in [-30, 30] | XBRL 2.1 §4.6.5 (grammar); the range is a project limit | A bad pattern is `invalid_fact`. Out of range is `invalid_fact` with code `decimals_out_of_range`, naming the value. Thirty places either way is far beyond any reported financial scale, and it keeps `power(10, -decimals)` in the CHECKs small and exact |
| V8 | No excess digits: for a finite `decimals` d, `value = round(value, d)` | Calculations 1.1 §5.3 (E19); EFM 6.5.37 (E21) | Otherwise `invalid_fact` |
| V9 | `value = Decimal(value_lexical)` | | Never built from a float |

Stored, with CHECKs:
- `value_lexical ~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$'` and `value = value_lexical::numeric`.
  The pattern is the guard against non-finite values (E6).
- `decimals_lexical ~ '^(INF|[+-]?[0-9]+)$'`;
  `(decimals_lexical = 'INF') = (decimals IS NULL)`;
  `decimals IS NULL OR decimals = decimals_lexical::integer`;
  `decimals IS NULL OR decimals BETWEEN -30 AND 30` (V7 range in the database).
- `decimals IS NULL OR value = round(value, decimals)`: V8 in the database.
- The original lexical forms of both the value and `decimals` are kept. The original bytes
  remain in the document store.

**Revision 9 notes on V1 to V9** (E32, E34, E36, E38):
- **V0, new.** A fact with `unitRef` is numeric: XBRL 2.1 §4.6.2 requires `unitRef` on every
  numeric item and forbids it on non-numeric items. The rule is no longer an assumption.
  Numeric items also include float and double types (§1.4). Their lexical forms (`1E3`,
  `INF`, `NaN`) fail V4 as `invalid_fact`. That is fail-closed: a float fact is never
  converted to a decimal. Spike A counts any such facts (D17).
- **V1.** OIM §3.3 confirms that `decimals` exists only on non-nil numeric facts. XBRL 2.1
  §4.6.3 says the same, with an ambiguous sentence. A nil fact is never stored as zero.
- **V2 (D38, approved 2026-12-18 with a clarification).** A fraction is never skipped and
  never converted. 5.6 defines the policy: a fraction fact is rejected with reason
  `fraction_unsupported` and a recorded key, and the whole extraction fails only where
  rejection cannot be safe. Background: EDGAR does not allow `ix:fraction`, and no standard
  taxonomy defines a fraction type (guide 8.5, EFM v68 6.7.31), so a fraction in an accepted
  filing means something we do not understand. Revision 9 first proposed failing the whole
  extraction. The approval asked for the narrower behaviour in 5.6.
- **V5.** This is now an SEC rule read from SEC's own guide: no `precision` attribute (8.6,
  EFM v68 6.5.17), and a filing that carries one is rejected by EDGAR. D24 is resolved.
- **V8.** SEC's guide 9.5 (EFM v68 6.5.37) forbids a `decimals` value that makes non-zero
  digits read as zero. Its examples match V8 exactly. Calculations 1.1 §5.3 raises the error
  only for facts in a binding calculation, and says local rules may forbid them all; EDGAR
  does. D25 is resolved.

### 5.5 Accuracy intervals and comparison (issue 2)

**Interval of a fact** (Calculations 1.1 §5.2.3, E19, round-to-nearest):
- finite `decimals = d`: `[value - 0.5 * 10^-d, value + 0.5 * 10^-d]`, closed;
- `decimals = INF`: `[value, value]`.

CHECKs, both operands NOT NULL:
- `value_low = CASE WHEN decimals IS NULL THEN value ELSE value - 0.5 * power(10::numeric, -decimals) END`;
- `value_high = CASE WHEN decimals IS NULL THEN value ELSE value + 0.5 * power(10::numeric, -decimals) END`.

The arithmetic is exact (E17). Because V5 rejects `precision`, every stored fact has a
determinate interval.

**Duplicate facts inside one instance** (grouped by concept, resolved context and unit):

| Case | Rule | Source | Result |
|---|---|---|---|
| All nil | Consistent and ignored | Calculations 1.1 §5.6 | Not stored |
| Nil mixed with non-nil | Inconsistent | Calculations 1.1 §5.6 | Extraction fails |
| Two facts with the same `decimals` and different values | Inconsistent, even if the intervals touch | Duplicates Note §3.3 (E20) | Extraction fails |
| Otherwise | Consistent when all closed intervals share a common point. For intervals this is the same as every pair overlapping | Duplicates Note §3.3, OIM §6.2.1 (via summary) | Keep the fact with the greatest `decimals` (INF greatest); `duplicate_count` increases |

The kept fact stores **its own** interval. Calculations 1.1 binds to the intersection of all
the duplicates' intervals, which can be narrower. Keeping the wider own interval is
conservative, because it never claims more accuracy than one reported fact. It is a
documented deviation (decision D18).

**Revision 9: verbatim check of this table** (E31, E33, E36, E38).
- **The rule is confirmed.** OIM §6.2.1 states the closed intervals of width 10^-d, the
  overlap of all of them, and "same decimals MUST have the same value". EDGAR's guide 9.10
  (EFM v68 6.5.12) states the same rule and its own example. The table needs no change.
- **Pairwise overlap.** OIM says consistency is "not transitive". That is about chains of
  pairs. For closed intervals on a line, every pair overlapping still means all of them
  share a point, so the "every pair overlapping" shortcut above stays correct. The
  implementation checks max(low) <= min(high) over the whole group.
- **Which fact is kept.** EDGAR consolidates consistent duplicates into "the value of the
  fact with the maximum specified decimals value". That is our rule, so D18's choice of
  value is now an SEC convention, not only ours. Ties in maximum `decimals` have equal
  values by the rule above. The first in document order is kept, so its `value_lexical` and
  `context_ref` are deterministic (D31).
- **The kept value always lies in the Calculations 1.1 intersection.** Suppose the kept fact
  has value c and `decimals` d. Every wider fact has some d' < d, and by V8 its value is a
  multiple of 10^-d'. Its bounds are that value plus or minus 0.5 * 10^-d', which is
  5 * 10^-(d'+1), a multiple of 10^-d. So every bound of a wider interval is a multiple of
  10^-d. The only multiple of 10^-d in [c - 0.5*10^-d, c + 0.5*10^-d] is c. A wider interval
  that overlaps the kept one therefore either contains it, or ends exactly at c. Either way c
  is inside it. With INF the kept interval is [c, c], and consistency puts c in every
  interval. So keeping the own interval is wider than Calculations 1.1 by at most half the
  kept interval, and never excludes the reported value. T-INTERVAL gains a property test
  for this.
- **Nil.** OIM has no interval for a nil numeric fact, and nil is not value-equal to a number
  (§5.1.1), so a nil/non-nil pair is an inconsistent duplicate (§6.3). Calculations 1.1 §5.6
  agrees. EDGAR's guide does not mention nil duplicates. The extraction still fails, which
  is stricter than OIM, where duplicates are never an error.
- **XBRL 2.1 V-Equal is not used.** Its numeric definition contradicts itself (E31), and SEC
  uses the interval rule. See 17.5.
- **Across filings.** OIM's classes apply to duplicates inside one report. Using complete,
  consistent and inconsistent for confirmation, refinement and restatement across filings
  is our engineering choice. The key is the C10 key with company-scoped concepts (4.1).

**Comparison of claims from different filings** (restatement detection, issue 1):
- **confirmation:** `later.value = earlier.value AND later.decimals IS NOT DISTINCT FROM
  earlier.decimals` (a complete duplicate). This compares the **normalised** integer
  `decimals` (NULL for INF), never `decimals_lexical`, so `'+2'` and `'2'` confirm each other
  (E26);
- **refinement:** not a confirmation, but consistent by the rules above. No restatement
  signal is raised;
- **restatement:** inconsistent, meaning the intervals do not meet, or equal normalised
  `decimals` with different values.

**Indeterminate intervals.** None can occur in M1. Only `precision = 0` makes an interval
unknown (XBRL 2.1 §4.6.6, E18; xBRL-XML rejects it, E20), and V5 rejects every `precision`
attribute. If V5 is ever relaxed:
- precision would be converted with §4.6.6 (a value of 0 gives INF);
- precision 0 would make every comparison involving that fact indeterminate;
- an indeterminate duplicate would fail the extraction;
- an indeterminate calculation input would produce no calculation, and the cell would
  become `needs_review` with reason `indeterminate_accuracy`.

**Rounding mode assumption.** SEC filers are assumed to round to nearest. Calculations 1.1
also defines a truncation mode with different intervals (§5.2.4, E19). Whether any SEC filer
truncates is not knowable from a filing. That makes it an operational assumption (decision
D27).

**Tests** (T-INTERVAL; the values are synthetic):

| Case | Expected |
|---|---|
| `1000` d=-3 `[500, 1500]` and `1499` d=0 `[1498.5, 1499.5]` | Consistent |
| `1000` d=-3 and `1500` d=0 `[1499.5, 1500.5]`, meeting exactly at 1500 | Consistent (closed intervals) |
| `1000` d=-3 and `1501` d=0 `[1500.5, 1501.5]` | Inconsistent |
| `2000` d=-3 and `3000` d=-3 (intervals touch at 2500) | Inconsistent (same decimals, §3.3) |
| `2500` d=-2, `2000` d=-3, `2470` d=-1 | Consistent; keep `2470`; common range `[2465, 2475]` (the Note's example) |
| `1234.5` INF and `1234` d=0 `[1233.5, 1234.5]` | Consistent (boundary) |
| `1234.6` INF and `1234` d=0 | Inconsistent |
| Nil only; nil mixed with a value | Ignored; extraction fails |
| `1234` with d=-2 | Rejected by V8 and by the CHECK |
| A `precision` attribute; `precision="0"` | `invalid_fact` |
| Direct INSERT with a wrong `value_low` or `value_high` | Rejected by CHECK |
| `decimals="INF"` | Interval `[v, v]` stored |
| `decimals="31"` or `"-31"` | `invalid_fact` (`decimals_out_of_range`); a direct INSERT is rejected by CHECK |
| `decimals="30"` and `"-30"` | Accepted |
| Later claim `decimals_lexical='+2'` against earlier `'2'`, same value | Confirmation |
| Revision 9: `500` d=-2 and `550` d=-1 (EDGAR guide 9.10 example) | Consistent; keep `550` |
| Revision 9: `1000` d=-3 and `1000.0` d=-3 in document order | Complete duplicates; keep the first, `value_lexical='1000'` |
| Revision 9: property test over generated consistent groups (values obeying V8) | The kept value lies in the intersection of all intervals |
| Revision 9: three facts whose intervals overlap pairwise | Consistent; the check is max(low) <= min(high) |

### 5.6 Unsupported fraction facts (D38, approved 2026-12-18 with a clarification)

**The clarification, as approved.**
- A fraction must never be silently skipped or converted into an inaccurate value.
- The policy must distinguish two outcomes:
  1. rejecting the unsupported fraction fact with an explicit reason;
  2. failing the entire filing extraction atomically.
- It must use the narrowest safe behaviour that keeps data integrity without discarding
  unrelated valid facts.
- It must state how extraction status, completeness and coverage show the outcome.
- `skipped_count` must not be claimed to be always zero unless the implementation guarantees
  it.

**Alternatives.**

| | (1) Reject the fact, keep the rest | (2) Fail the whole extraction |
|---|---|---|
| Valid facts of the filing | Kept | All discarded; every cell the filing covers becomes `failed` |
| What is known about the fraction's key | A durable rejection row: the filing claims something for this key that we cannot read | Nothing beyond the extraction error text |
| Risk | An older value for the key could look current, or the cell could look `not_reported`, unless the rejection takes part in eligibility and coverage | None for that filing. A newer filing's other restatements are also lost until it is fixed |
| Schema cost | One table and two trigger extensions | None |

**Recommended policy: (1), with (2) where (1) cannot be made safe.** No value is ever derived
from a fraction. The numerator and denominator are never divided, rounded or stored as a
number.

Rule F1. A non-nil fraction fact is **rejected**. One `fact_rejection` row is written for its
key, which is the C10 key (4.4), with reason `fraction_unsupported`. A nil fraction is a nil
fact (V1 runs first). Several fraction facts with the same key give one row. That is safe,
because nothing is stored for that key from this filing either way.

Rule F2. The **whole extraction fails** instead (`invalid_fact`, code
`fraction_duplicate_unverifiable`) when a rejected key equals the key of a decimal fact in the
same instance. Our interval rule cannot decide whether a fraction and a decimal value are
consistent. OIM value equality requires the same datatype (§5.1.1), so the pair would count
as an inconsistent duplicate, and 5.5 fails the extraction for those.

Rule F3. A fraction whose context, unit or concept breaks a 4.4 rule fails the extraction
under that rule, as for any fact. Rejection never bypasses the C rules.

**`fact_rejection` (new in 0003).**

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `extraction_id`, `filing_id` | NOT NULL | FK (extraction_id, filing_id) to fact_extraction (id, filing_id) |
| `company_id`, `filed_at` | NOT NULL | FK (filing_id, company_id, filed_at) to filing, as on `fact` |
| `period_id` | NOT NULL | FK (period_id, company_id) to fiscal_period |
| `concept_id`, `concept_owner_key` | NOT NULL | As on `fact`, with the ownership CHECK |
| `dimension_set_id`, `dimension_owner_key` | NOT NULL | As on `fact` |
| `unit` | text NOT NULL | C9 canonical form, same CHECK as `fact.unit` |
| `context_ref` | text NOT NULL | The first rejected fact's, in document order |
| `reason` | text NOT NULL | CHECK IN ('fraction_unsupported'). Any new reason needs a new approval |
| Unique | (extraction_id, period_id, concept_id, dimension_set_id, unit) | The same key as `fact` |

Triggers:
- immutable, like `fact`;
- insert only in the parent extraction's own open change set;
- `rejection_key_not_stored`, deferred, intra-transaction: no `fact` row of the same
  extraction has the same key (F2 in the database).

The fraction's original bytes stay in the document store (6.2). A future extraction version
that supports fractions supersedes the extraction, and its rows can be compared with
these.

**`fact_extraction` counts.**
- `skipped_count` is replaced by `rejected_count` (integer, CHECK >= 0).
- A deferred trigger checks at COMMIT that `rejected_count` equals the extraction's
  `fact_rejection` rows.
- `is_complete boolean GENERATED ALWAYS AS (rejected_count = 0) STORED` is added.
- No count is assumed to be zero.

**How the outcome is reported.**

| Outcome | `status` | `is_complete` | Coverage of cells whose mapped key was rejected | Other cells of the filing |
|---|---|---|---|---|
| No fractions | succeeded | true | As before | As before |
| F1 rejections only | succeeded | false | `needs_review`, reason `unsupported_fact:<rejection id>`. Never `not_reported`, never an older value shown as `present` | As before |
| F2 or F3 | failed | (no rows) | `failed`, as for any failed extraction | `failed` |

The run summary and the API report "succeeded, N facts rejected" for an incomplete
extraction. It is never reported as clean.

**Temporal semantics (D44; the temporal rule was required by the user on 2026-12-18).**

*The rule, as required.*
1. Filing A reports a valid decimal fact for key K. It becomes current.
2. Filing B reports an unsupported fraction for K. A durable rejection is recorded, and A's
   value is no longer represented as current.
3. Filing C reports a valid decimal fact for K. It becomes current and supersedes B's
   rejection for current-state purposes.
4. B's rejection stays permanently available in historical records.

An earlier valid fact must never reappear because a later claim is held in another table
than `fact`.

*Terms.*
- **Key K**: the claim key (company, period, concept, dimension set, unit), the same as the
  C10 key and the 7.5 key. The canonical concept is layer 2: coverage reaches K through
  `concept_map`, exactly as it does for facts. A rejection carries K, not a canonical
  concept.
- **Claim**: a `fact` row (a readable claim) or a `fact_rejection` row (an unreadable
  claim). One extraction holds at most one claim per key, because of the unique keys and
  `rejection_key_not_stored`.
- **filed_at**: the SEC acceptance time of the claim's filing (`filing.accepted_at`, copied
  to `fact.filed_at` and `fact_rejection.filed_at` by foreign key). This is the company's
  axis.
- **learned_at**: the knowledge sequence N of the change set that created the claim's
  extraction. `change_set.committed_at` is only its wall-clock label (2.1, 2.4). This is
  our axis.
- The two axes are never interchanged. **Which claim is current is decided by filed_at.**
  **Whether a claim exists at all in a read is decided by learned_at.**
- **Live claim at N**: its extraction's created change set has `seq <= N`, and its ended
  change set is NULL or has `seq > N` (2.5).

*Resolution.* For a read `as_of(filed_by, known_seq)` (10.1):
1. Take every claim for K that is live at `known_seq` and has `filed_at <= filed_by`.
2. Order them by `filed_at` DESC, then `accession_no` DESC.
3. The first one is **the current claim** for K in that read.
4. If the current claim is a fact, K reads as that value. If it is a rejection, K reads as
   **unreadable**: no value, with the rejection id as the reason.
5. Earlier claims are never consulted for a value, whatever their kind.

This answers each question of the task:

| Question | Answer |
|---|---|
| How a rejection takes part in currentness | It is a claim like a fact, ordered by filed_at. When it is the latest, the key has no current value |
| How a later valid fact supersedes a rejection | A fact with a later filed_at comes first in step 2. Nothing is updated: supersession is derived from ordering, as it already is between facts (10.1). The rejection row is unchanged and still visible |
| Multiple rejections for one key | One row per extraction and key (unique). Across filings, each is its own row. The key stays unreadable until a fact is filed **later than the latest rejection**. A fact filed between two rejections does not restore it |
| filed_at against learned_at | Learning order changes only which claims exist in an `as_known(N)` read. It never changes the order between claims that exist. See the late-arrival rows below |
| What a rejection is tied to | Filing (`filing_id`, `company_id`, `filed_at`); extraction (`extraction_id`), and through it the run and the change set, which it inherits like a fact and which the open-change-set trigger guards; key K; the canonical concept only through `concept_map` |
| A rejection learned after a later filing was ingested | If its filed_at is **earlier** than the latest live claim, the current state does not change: nothing ends, and no coverage or calculation moves. It appears in `as_filed(T)` for T between its filing and the later one. If its filed_at is the **latest**, it becomes the current claim, and its dependents end in its change set (7.5 (d)) |
| Concurrent ingestion | No stored "current" flag exists to contradict, because currency is derived at read time. Every cross-transaction check is a deferred constraint trigger that runs at COMMIT after the clock lock (2.3, E22, E23). The second committer of a conflicting pair is refused (T-REJECT-25) |

*Historical reproducibility.*
- `as_known(N)` reads only claims live at N, so a rejection learned after N is invisible
  in it. A briefing stored at N1, before B was learned, reproduces A's value. A briefing at
  N2, after B, reproduces "unreadable". Neither changes when C arrives (10.2).
- `as_filed(T)` may change for a past T by design (10.2). For T between B's and C's filed_at
  it reads "unreadable" from the moment B is learned.
- A rejection ends only when its extraction ends (our correction, 2.5). It then stays
  visible in every `as_known(N)` with N before the end.

*Restatement signal (PLAN 5.3).* When a fact becomes current after an unreadable claim, it
is compared by the 5.5 rules with the **latest earlier readable claim** (A), and the signal
records that an unreadable claim came in between (B). If no earlier readable claim exists,
there is no comparison and no signal.

*Eligibility (7.5 invariant, clause (d)).* A current calculation input or coverage target
fact is not eligible while a **live rejection** for its key exists from a later filing
(later filed_at, then accession). So in the sequence:
- after B: A's fact is ineligible;
- after C: A's fact is still ineligible (because of B and C), and C's fact is eligible
  (nothing later).

When a rejection arrives that is later than an input or target:
- dependents end in the same change set: calculations as `inputs_unverifiable`, and
  coverage closed and re-opened as `pending` with reason `input_unverifiable:<rejection
  id>`;
- `restatement_dependents` checks both the new extraction's facts and its rejections, and
  refuses the COMMIT otherwise.

*Coverage (0004).* The coverage stage classifies a cell from the current claim of its
mapped key:
- a fact gives `present`, with `fact_id`;
- a rejection gives `needs_review`, with the new **`rejection_id`** target and reason
  `unsupported_fact:<rejection id>`;
- `not_reported` is possible only when there is **no** claim of either kind.

This replaces the revision 9 wording "the covering filing has a current rejection", which
did not say what happens once a later fact exists.

A `needs_review` row citing a rejection is a target like a fact.
`coverage_target_eligible` refuses it at COMMIT if a later live claim exists for the key.
`restatement_dependents` closes it, re-opening `pending`, when a later claim of either kind
arrives. So the C transition is: close the B row, re-open `pending`, then the coverage
stage writes `present` with C's fact. The cell goes present → pending → needs_review →
pending → present, and every row stays in history.

*Calculations.*
- Calculations never cite a rejection: they need values.
- After B, the subject has no eligible input, the derive stage writes nothing, and the cell
  is `needs_review`.
- After C, the derive stage writes a new calculation from C's fact. The ended calculation
  stays visible to `as_known` at the change sets where it was current.

*Worked timeline* (one key K; filed order A < B < C; learning order varies by case):

| Case | Change sets in learning order | current() after each | `as_known` at each N | `as_filed(T)` |
|---|---|---|---|---|
| Normal | 1: A; 2: B; 3: C | a; unreadable(B); c | N1 a; N2 unreadable; N3 c | T in [A, B) a; [B, C) unreadable; >= C c |
| Learned out of filed order | 1: C; 2: A; 3: B | c; c; c | N1 c; N2 c; N3 c | Same as Normal once all three are known |
| Late rejection, older filing | 1: A; 2: C; 3: B | a; c; c (nothing ends at 3) | N1 a; N2 c; N3 c | [B, C) unreadable only from N3 |
| Late rejection, latest filing (D filed after C) | 1: A; 2: C; 3: D rejection | a; c; unreadable(D) | N3 unreadable; C's dependents end at 3 | >= D unreadable |
| Two rejections (B, B2 with A < B < A2 < B2 < C) | 1: A; 2: B; 3: A2; 4: B2; 5: C | a; unreadable; a2; unreadable; c | As listed | A2 restores only for T in [A2, B2) |

**Database representation** (0003 unless marked):
- `fact_rejection` as above, plus the superkey `UNIQUE (id, company_id, period_id,
  dimension_set_id)` for the coverage target, and a claim-key index `(company_id,
  period_id, concept_id, dimension_set_id, unit, filed_at)`, matching the one on `fact`.
- **`fact_claim`**, a view: `fact` UNION ALL `fact_rejection` over the shared columns
  (claim kind, id, extraction_id, filing_id, company_id, filed_at, key, context_ref), with
  `value`, `decimals`, `value_low` and `value_high` NULL for rejections. `as_of` (10.1)
  reads `fact_claim` instead of `fact`. No column is mutable and no flag is stored.
- The eligibility triggers (`calculation_input_eligible`, `restatement_dependents`) read
  both tables.
- `calculation.ended_reason` adds `inputs_unverifiable`.
- *0004:* `coverage.rejection_id` and `rejection_dimension_set_id`, with:
  - FK `(rejection_id, company_id, period_id, rejection_dimension_set_id)` to
    `fact_rejection`;
  - CHECK `rejection_dimension_set_id = 0`, as for facts;
  - `num_nonnulls(fact_id, calculation_id, rejection_id) <= 1`;
  - `rejection_id IS NULL OR state = 'needs_review'`;
  - `coverage_target_eligible` extended to rejection targets.

**Not prototyped.** The ordering is the existing 10.1 `DISTINCT ON` over a UNION ALL view,
and the race protection is the deferred-trigger mechanism already shown by E22 and E23.
No new probe was run, and the T-REJECT integration tests are written first (TDD).

**Tests** (T-REJECT). U means a pure unit test without a database. I means a PostgreSQL 18
integration test on Python 3.14 and 3.12.

Extraction rules:
1. (U) One fraction: the extraction succeeds, `rejected_count` = 1, `is_complete` false, one
   rejection row with its key, and the other facts stored. (I) The same through the
   database.
2. (U) A fraction with the same key as a decimal fact: the extraction fails with
   `fraction_duplicate_unverifiable` and stores nothing.
3. (U) Two fractions with the same key: one rejection row.
4. (U) A nil fraction: counted as nil, no rejection.
5. (U) A fraction in a context with a scenario: fails with `scenario_unsupported`.

Database rules:
6. (I) A direct INSERT that makes `rejected_count` disagree with the rows: refused at
   COMMIT.
7. (I) A direct INSERT of a rejection whose key equals a stored fact of the same
   extraction: refused.
8. (I) A rejection is immutable as table owner.
9. (I) A later filing's rejection for the key of a current calculation's input:
   - the calculation ends as `inputs_unverifiable`;
   - coverage re-opens as `pending`, then becomes `needs_review`.
10. (I) A two-session arm like T-STALE-9 with the rejection in place of the differing
    claim: the second committer is refused.
11. (I) A cell whose only claim is a rejection: `needs_review`, never `not_reported`.

Temporal rule (added for D44):
12. (I) Valid, then rejection, then valid replacement (A, B, C): `current()` after each
    step is a, unreadable(B), c.
13. (I) As-known before and after each event: `as_known` at N0 to N3 equals the Normal row.
14. (I) As-filed for T before A, in [A, B), in [B, C), and at or after C.
15. (I) After C, B's rejection is still returned by `as_known(N2)` and by `as_filed(T)` for
    T in [B, C), and its row is unchanged.
16. (I) filed_at order differs from learned_at order (C, then A, then B): `current()` is c
    at every step; `as_known` at each N as in the table.
17. (I) Late rejection for an older filing (A, C, then B):
    - at B's change set nothing ends;
    - calculations and coverage on C's fact stay current;
    - `as_filed` in [B, C) reads unreadable from N3 on.
18. (I) Late rejection from the latest filing (A, C, then D): C's dependents end as
    `inputs_unverifiable` in D's change set.
19. (I) Multiple rejections (A, B, A2, B2, C): the two-rejection row of the table, including
    that A2 does not restore the key after B2.
20. (I) B's extraction is later superseded by a new extraction version whose fact is
    readable:
    - B's rejection ends;
    - `as_known` before the end still shows it;
    - `current()` is resolved again over the remaining claims.
21. (I) Calculation invalidation and recalculation:
    - Q4 from FY(A) and YTD9; B rejects FY;
    - Q4 ends as `inputs_unverifiable`, and derive writes nothing;
    - C supplies FY, and derive writes a new Q4;
    - the ended Q4 stays visible at its N.
22. (I) Coverage transitions present → pending → needs_review (with `rejection_id`) →
    pending → present (C's fact), with reasons and validity change sets checked.
23. (I) No fallback: between B and C, `current()`, `coverage_current` and current
    calculations never return a, and the 7.5 invariant query returns 0 rows.
24. (I) Historical briefing reproducibility: evidence stored at N1 (before B) and at N2
    (after B) re-reads identically after C, through `as_known` and the stored evidence ids.
25. (I) Concurrency, two sessions, both commit orders:
    - (a) derive on A's fact against extract of B: the second committer is refused
      (`calculation_input_eligible` or `restatement_dependents`);
    - (b) coverage writing `needs_review` on B's rejection against extract of C: the
      second committer is refused (`coverage_target_eligible` or `restatement_dependents`);
    - (c) extract B against extract C: both commit, and `current()` is c in either order.
26. (I) Equal filed_at in two filings: the accession tie-break is deterministic in
    `current()`, `as_filed` and eligibility.
27. (U) The coverage classifier: current claim is a fact gives `present`; a rejection gives
    `needs_review`; no claim gives `not_reported`. A rejection never gives `not_reported`.
28. (U) The restatement signal across a gap: C is compared with A, not with B, and the
    signal records B. With no earlier readable claim, there is no signal.

## 6. Configuration snapshots, provenance and canonical maps

### 6.1 Configuration snapshots

`config_snapshot`:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `sha256` | text UNIQUE | Hash over the sorted (path, file sha256) pairs (S4) |
| `captured_at` | timestamptz | |
| `loader_version` | text | |
| `created_change_set_id` | FK | |

`config_snapshot_file`:

| Column | Type | Notes |
|---|---|---|
| `snapshot_id` | FK | |
| `path` | text | |
| `sha256` | text | |
| `content` | text | |
| PK | (snapshot_id, path) | |
| CHECK | `sha256 = encode(sha256(convert_to(content, 'UTF8')), 'hex')` | |

- **What is captured.** Every file under `config/`: `universe.yaml` (companies, archetypes,
  flags, `segment_equivalents`), `peer_groups.yaml`, `industries.yaml`, `metrics.yaml`
  (canonical concepts, applicability, concept maps, later M2 formulas), `sources.yaml` and
  `schedule.yaml`.
- **When.** Every stage that reads configuration captures it in its run-start transaction
  (11.2):
  - if a snapshot with the files' hash exists, the run references it, and no change set is
    opened;
  - otherwise the snapshot and its files are written in that transaction's change set with
    `INSERT ... ON CONFLICT (sha256) DO NOTHING`, then read back by hash. A concurrent
    start that captured the same files first wins, both runs reference one snapshot, and
    the loser commits an empty change set (E27 E);
  - the run row is inserted with `config_snapshot_id` set.
- **Where.** Files and maps can be inserted only in the snapshot's creating change set
  (open-change-set trigger). Neither has an UPDATE or DELETE grant, and an immutability
  trigger backs that up.
- **Retrieval.**
  - `wi config export --snapshot <id> <dir>` writes the files back byte for byte.
  - `load_config(snapshot_id)` builds the same validated objects as loading from the
    directory.
  - Historical analysis always loads the snapshot of the run that produced it.
- **Configuration is kept off mutable tables.** Applicability, segment kind and
  comparability groups come from the snapshot. `company` holds current configuration only,
  for convenience.

**Tests** (T-CONFIG, part of T-REPRO):
- Export is byte-identical.
- Loading from a snapshot equals loading from the directory.
- The same files produce no second snapshot.
- A wrong file hash is rejected by the CHECK.
- A file or map inserted in a later transaction is rejected.
- After the configuration changes, resolution under an old snapshot is unchanged.

### 6.2 Provenance and byte identity

`document` is byte identity only:

| Column | Notes |
|---|---|
| `id` | M0 ids are kept |
| `sha256` | Unique, format CHECK |
| `byte_size` | CHECK >= 0 |
| `stored_at` | |

The storage path is `sha256/ab/cd/<hash>`. *Implemented 2026-12-18 in
`backend/src/weekly_intel/document_store.py`, with no schema change:*
- *atomic writes: a temporary file under `<root>/tmp`, fsync, then a hard link that never
  overwrites;*
- *idempotent duplicates, and hash-verified reads;*
- *a damaged file raises `CorruptDocumentError` and is never replaced. The bytes stay on
  disk; the `document` row is the caller's job;*
- *revised 2026-12-28: a read-only file is taken in by hard link, and a package names the stored
  file the same way, so a filing is on disk once (`docs/storage.md`).*

The M0 columns `company_id`, `source`,
`doc_type`, `published_at`, `url`, `fetched_at`, `accession_no`, `parent_document_id` and
`content_type` are removed. None of them describes the bytes.

`filing`:

| Column | Notes |
|---|---|
| `id` | |
| `company_id` | FK |
| `accession_no` | Unique, format CHECK `^[0-9]{10}-[0-9]{2}-[0-9]{6}$` |
| `form` | |
| `filed_at` | date |
| `accepted_at` | timestamptz NOT NULL |
| `period_of_report` | NULL |
| `items` | text[] |
| `primary_document` | |
| `is_xbrl`, `is_inline_xbrl` | |
| `discovered_change_set_id` | |
| `collection_status`, `collection_error`, `collection_attempts`, `collected_at` | Current operational state; CHECKs in 13.2 |
| Unique | (id, company_id) and (id, company_id, accepted_at), as foreign-key targets |

`filing_document`:

| Column | Notes |
|---|---|
| `filing_id` | |
| `filename` | |
| `document_id` | |
| `sec_type` | |
| `description` | NULL |
| `sequence` | NULL |
| `created_change_set_id` | |
| PK | (filing_id, filename) |
| Unique | (filing_id, filename, document_id) |

`retrieval`, one row per HTTP attempt:

| Column | Notes |
|---|---|
| `id` | |
| `source` | CHECK IN ('sec_edgar', 'fred') |
| `resource_kind` | CHECK IN ('submissions_json', 'companyfacts_json', 'filing_index', 'filing_file', 'fred_series') |
| `subject_company_id` | NULL |
| `filing_id` | NULL. FK (filing_id, subject_company_id) to filing (id, company_id), with CHECK `filing_id IS NULL OR subject_company_id IS NOT NULL` (E9), so the filing and the company cannot disagree |
| `url` | |
| `fetched_at` | |
| `http_status` | NULL |
| `content_type` | NULL |
| `last_modified`, `etag` | NULL |
| `document_id` | NULL |
| `error` | NULL |
| `run_id` | |
| `created_change_set_id` | |

The remaining CHECKs are in 13.2.

Where the M0 `document` fields now come from:

| M0 field | Now |
|---|---|
| `company_id` | `filing.company_id`, or `retrieval.subject_company_id` |
| `source` | `retrieval.source` |
| `doc_type` | `filing_document.sec_type`, or `retrieval.resource_kind` |
| `published_at` | `filing.accepted_at`, or `retrieval.last_modified` |
| `url`, `fetched_at`, `content_type` | `retrieval` |
| `accession_no` | through `filing_document` to `filing` |

Same bytes:
- fetched twice: two retrievals;
- reached through two URLs: two retrievals;
- in two accessions: two `filing_document` rows;
- new bytes at the same URL: a new document.

`document_section` (M0) keeps its foreign key to `document`, because sections are spans of
the decoded bytes. `document`, `filing_document` and `retrieval` have no UPDATE grant.

### 6.3 Canonical concepts and maps

`canonical_concept`:

| Column | Notes |
|---|---|
| `id` | |
| `key` | Unique |
| `period_type` | CHECK IN ('duration', 'instant') |
| `unit_kind` | CHECK IN ('monetary', 'per_share', 'shares', 'pure') |

It is an immutable identity. Changing its shape means a new key.

`concept_map`, immutable and per snapshot:

| Column | Notes |
|---|---|
| `id` | |
| `snapshot_id` | |
| `canonical_concept_id` | |
| `scope_archetype` | NULL |
| `scope_company_id` | NULL |
| `priority` | CHECK >= 1 |
| `concept_id`, `concept_owner_key` | FK (concept_id, concept_owner_key) to xbrl_concept (id, owner_key) |

CHECKs and keys:
- `num_nonnulls(scope_archetype, scope_company_id) = 1`;
- `(scope_company_id IS NULL AND concept_owner_key = 0) OR (scope_company_id IS NOT NULL
  AND concept_owner_key IN (0, scope_company_id))`;
- unique (snapshot_id, canonical_concept_id, scope_archetype, scope_company_id, priority)
  NULLS NOT DISTINCT;
- unique (snapshot_id, canonical_concept_id, scope_archetype, scope_company_id, concept_id)
  NULLS NOT DISTINCT.

**Resolution, per canonical concept.** For company C, canonical concept K and snapshot S:
1. If S has any rows for (K, scope_company_id = C), use only those.
2. Otherwise use the rows for (K, scope_archetype = C's archetype in S).
3. Among current claims with dimension set 0 and a fitting unit, the lowest priority wins.
   If none is found, the cell is `not_reported`. If the company list matches nothing but
   the archetype list would have, the cell is `needs_review`.

An override replaces the list for that one canonical concept only.

**Example.** The tags are expected, to be confirmed in spike A.

Archetype `standard`:

| Canonical | Priority | Concept |
|---|---|---|
| revenue | 1 | us-gaap:Revenues |
| revenue | 2 | us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax |
| capital_expenditure | 1 | us-gaap:PaymentsToAcquirePropertyPlantAndEquipment |
| capital_expenditure | 2 | us-gaap:PaymentsToAcquireProductiveAssets |

Company override for Walmart: revenue, priority 1, `us-gaap:Revenues` only.

Resolved:

| Company | revenue | capital_expenditure |
|---|---|---|
| WMT | Override: `Revenues` only. Without it, `needs_review` rather than net sales | No override, so the archetype list |
| MSFT | Archetype list, expected to resolve to priority 2 | Archetype list |

**Tests** (T-MAP):
- The table above, against synthetic facts.
- A company with overrides for two concepts inherits a third.
- The scope CHECK.
- An archetype row naming an extension concept: rejected.
- A company row naming another company's extension: rejected.
- Old-snapshot resolution is unchanged after the configuration changes.

## 7. Calculations (finding 2)

### 7.1 Decision: no calculation-to-calculation inputs in M1

Every M1 derivation is the difference of two facts that start on the fiscal year start:
- Q2 = YTD6 - Q1;
- Q3 = YTD9 - YTD6;
- Q4 = FY - YTD9.

Q1 is itself a fact. Facts are sufficient, so `calculation_input` in M1 has no
`input_calculation_id` column at all. Cycles cannot exist in M1, because facts have no
inputs.

The M2 plan for when chained metrics need it:
- add `input_calculation_id` with the CHECK `input_calculation_id < calculation_id`;
- make inputs immutable (7.3).

Every edge then points to a strictly older calculation, so no cycle can form. This is a
proof by ordering, enforced by a CHECK.

### 7.2 Tables

`calculation_subject` is unchanged from revision 4: kind CHECK, company, period dates,
`fy_start`, concept and dimension with owners, unit, the subject key, the input superkey and
`period_start > fy_start`.

`calculation`. Revision 4 columns, plus the interval:

| Column | Notes |
|---|---|
| `id` | |
| `subject_id`, `company_id`, `period_id` | FK to calculation_subject |
| `run_id` | |
| `formula` | |
| `formula_version` | FK through run_component |
| `input_hash` | |
| `value` | numeric NOT NULL. Sum of coefficient times input value: the difference of the reported values |
| `value_low`, `value_high` | numeric NOT NULL. Interval propagated from the inputs (7.3) |
| `created_change_set_id` | |
| `ended_change_set_id` | |
| `ended_reason` | CHECK IN ('superseded', 'inputs_ended', 'inputs_restated'). *Revision 9 (D38): adds 'inputs_unverifiable' (5.6)* |
| `superseded_by` | |
| Unique | (subject_id) WHERE ended_change_set_id IS NULL |

CHECKs:
- `value_low <= value AND value <= value_high`;
- the revision 4 lifecycle CHECKs, NULL-safe:
  - `(ended_change_set_id IS NULL) = (ended_reason IS NULL)`;
  - `(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)`;
  - `superseded_by IS DISTINCT FROM id`;
  - `ended_change_set_id IS DISTINCT FROM created_change_set_id`.

`calculation_input`. Revision 4 columns. The fact superkey now also copies `decimals`,
`decimals_lexical`, `value_low` and `value_high`. The comparisons use `decimals`; the
lexical form is copied for display only. The period CHECKs, the role, the
generated coefficient and the PK (calculation_id, role) are unchanged.

### 7.3 Database enforcement

| Rule | Mechanism |
|---|---|
| Both roles present; `value = sum(coefficient * input.value)`; `value_low = sum(coefficient = 1 ? input.value_low : -input.value_high)`; `value_high = sum(coefficient = 1 ? input.value_high : -input.value_low)` | `calculation_inputs_complete`, a deferred constraint trigger (E10). The bound rule is Calculations 1.1 §5.7 with weights +1 and -1 (E19) |
| Inputs never change | BEFORE UPDATE OR DELETE trigger raises; no grant |
| Calculation never changes except its end | `immutable_except_end` |
| Inputs only in the calculation's own open change set | `require_own_open_change_set` |
| Each input fact is eligible at commit: its extraction has not ended, and no current claim from a later filing for its key differs in `value` or normalised `decimals` | `calculation_input_eligible`, a **deferred** constraint trigger AFTER INSERT on `calculation_input`. It fires at COMMIT, after the clock lock (2.3). Revision 5's BEFORE INSERT form ran before the lock (E22) |
| No current calculation or coverage row depends on an ended extraction | `extraction_end_dependents` (deferred, after the lock) |
| No current calculation or coverage row depends on a fact that a newer, different claim has displaced | `restatement_dependents`, deferred, after the lock, AFTER INSERT on `fact_extraction` (7.5) |
| No current coverage row references an ended calculation | `calculation_end_dependents` (deferred, after the lock) |

Every trigger in this table except `calculation_inputs_complete` and the immutability
triggers is cross-transaction. None of them may appear in step 4 of 2.3.

**How accuracy is stored.** A derived value stores the exact difference of the reported
values plus its interval. Its width is the sum of the input widths. Example: YTD6 `3000`
d=-2 `[2950, 3050]` minus Q1 `1234` d=0 `[1233.5, 1234.5]` gives Q2 `1766` in
`[1715.5, 1816.5]`. A calculation has no `decimals`, because it is not a rounded report.
Any later comparison against a reported value uses interval overlap, the same rule as in
5.5.

### 7.4 Determinism and concurrency

Unchanged from revision 4:
- one current row per subject (partial unique index);
- no write when the `formula_version` and `input_hash` match the current row;
- stage advisory lock;
- as known at N: `created.seq <= N` and the end is either absent or after N.

### 7.5 When an input stops being eligible (issue 1)

**Definition.** A calculation is eligible exactly when it is current (`ended_change_set_id
IS NULL`). The invariant below makes current mean "every input is still a valid reading",
so there is no separate stale flag. Ending a calculation is the stale record: it is
immutable and dated by its change set.

**Invariant, true at every commit** (checked by deferred triggers under the clock lock, 2.3): for every current calculation, and for every current
coverage row with a fact or calculation target:
- (a) no input fact or target fact belongs to an ended extraction;
- (b) no current claim from a later filing (later `accepted_at`, then accession) for the
  same key (company, period, concept, dimension set, unit) differs from it: `NOT (later.value
  = it.value AND later.decimals IS NOT DISTINCT FROM it.decimals)`. The comparison uses the
  normalised `decimals`, not `decimals_lexical`;
- (c) no target calculation has ended;
- (d) *revision 9 (D38, D44):* no live `fact_rejection` (its extraction not ended) from a
  later filing (filed_at, then accession) exists for the same key. Its dependents end as
  `inputs_unverifiable`. A coverage row citing a rejection is closed when any later live
  claim arrives (5.6).

| Event | Same change set (by `db/facts.py`) | Enforced by |
|---|---|---|
| An input extraction is **superseded or retracted** (our correction) | End dependent calculations as `inputs_ended`. Close coverage rows citing those facts or calculations, and open `pending` rows with reason `input_ended:<extraction id>` | `extraction_end_dependents`, `calculation_end_dependents` |
| A newer filing's extraction brings a **different claim** for an input key (a company restatement or refinement, 5.5) | End dependent calculations as `inputs_restated`. Close and re-open coverage as `pending` with reason `input_restated:<fact id>` | `restatement_dependents` checks, at COMMIT, the new extraction's facts against every current input and coverage target with the same key and an earlier filing |
| A newer claim **confirms** the input (same value, same normalised decimals) | Nothing ends. The calculation stays eligible | (b) is not triggered |
| A `formula_version` bump | The derive stage supersedes (`superseded`) | Derive stage |

**Recomputation.**
- The derive stage, the next step of the same pipeline run, writes a new calculation from
  the now-current claims, in its own change set.
- Between the two change sets, the subject has **no** current calculation and its coverage
  is `pending`. Nothing stale is current at any commit.
- An ended calculation is never re-opened. If the same inputs become current again (for
  example after a retraction is reversed by a later correction), a new row is written.

**New briefings** (M3) read calculations and coverage that are current at their N, from
production-eligible runs (3.3). The invariant means a current calculation can never rest on
a non-current or displaced input, so the briefing needs no extra staleness check. A guard
test asserts that the read excludes ended rows.

**Historical briefings** keep:
- their `knowledge_seq` N;
- their evidence rows (`fact_id`, `calculation_id`, coverage row id).

Ended rows are immutable and still visible to `as_known(N)`. A briefing therefore
reproduces exactly, even after its calculations were ended as `inputs_restated`.

**Cost.** Every new 10-Q repeats prior-year comparatives. Confirmations (same value and
decimals) end nothing, so only real changes cause recomputation. The deferred check runs
once per extraction and uses the claim-key index.

### 7.6 Tests (T-CALC and T-STALE)

T-CALC (from revision 4, still required):
- cycle tests;
- cross-company input, and different concept, dimensions or unit;
- invalid periods;
- completeness;
- immutability as the table owner;
- inputs added after the creating transaction;
- the lifecycle CHECKs;
- arithmetic including a 53-week year.

Added for intervals:
- a stored calculation with a wrong `value_low` or `value_high` is rejected at COMMIT;
- the Q2 example above gives `[1715.5, 1816.5]`;
- an INF minus a finite input gives the finite input's width;
- INF minus INF gives zero width.

T-STALE:
1. Restatement: filing B (later) claims a different value for calculation X's input key.
   Committing B's extraction without ending X fails; with `db/facts`, X ends as
   `inputs_restated` and its coverage becomes `pending`, in B's change set.
2. Refinement: same value, different normalised decimals (for example 0 against -3). X ends
   as in test 1.
3. Confirmation: same value and same normalised decimals, including lexical `'+2'` against
   `'2'`. X stays current.
4. Older filing extracted later (out of order): X is untouched.
5. Retraction of an input extraction: X ends as `inputs_ended`, in the same change set.
6. `as_known(N)` just before the change set: X is current and cited. Just after: X has
   ended and no current calculation exists for the subject. After derive: a new current
   calculation.
7. A briefing-read stub at the latest N never returns an ended calculation, nor a coverage
   row citing one.
8. Evidence ids recorded at the earlier N still resolve to the same immutable rows.

Two-session race tests (T-STALE-9 to 12). Every one has two arms:
- **old-ordering arm:** the test session issues `SET CONSTRAINTS <the cross-transaction
  triggers> IMMEDIATE` before stamping, which reproduces revision 5's step 4;
- **fixed arm:** the real write protocol (2.3).

Session S1 holds its transaction open after stamping (for example with `pg_sleep`), while
S2 runs.

| # | S1 | S2 | Old-ordering arm, expected (shows the defect) | Fixed arm, expected |
|---|---|---|---|---|
| T-STALE-9 | Derive: inserts calculation X on input fact f (filing A); commits **first** | Extract: inserts filing B's later claim for f's key, with a different value | Both commit. Afterwards a current calculation rests on a displaced input (the invariant query returns 1). This is E22 | S2 fails at COMMIT in `restatement_dependents`; its clock increment rolls back; the invariant query returns 0. This is E23 |
| T-STALE-10 | Extract as in 9; commits **first** | Derive as in 9 | Both commit; invariant query returns 1 | S2 fails at COMMIT in `calculation_input_eligible`; invariant query returns 0 |
| T-STALE-11 | Correction: ends f's extraction (retraction), commits first | Derive: inserts a calculation on f | Both commit; a current calculation rests on an ended extraction | S2 fails in `calculation_input_eligible` |
| T-STALE-12 | Derive on f, commits first | Retraction of f's extraction, without ending dependents | Both commit; invariant violated | S2 fails in `extraction_end_dependents` |

The "invariant query" is one SQL statement, defined once in the test module, that counts
current calculations and current coverage rows breaking 7.5 (a), (b) or (c). Expected
outcomes are stated before the tests are written. **None of these tests exists yet.**

## 8. Segments (finding 5)

`segment`:

| Column | Notes |
|---|---|
| `id` | |
| `company_id` | |
| `axis_concept_id`, `axis_owner_key` | FK to xbrl_concept (id, owner_key); CHECK IN (0, company_id) |
| `member_concept_id`, `member_owner_key` | Same |
| `first_filing_id` | FK (first_filing_id, company_id) to filing (id, company_id), so the first filing belongs to the segment's company |
| `created_change_set_id` | |
| Unique | (company_id, axis_concept_id, member_concept_id) |

Immutable. Recasts, labels and the "one filing's structure per series" rule are unchanged.

`concept_label (concept_id, concept_owner_key, filing_id, filing_company_id, role, label)`
gets:
- FK (filing_id, filing_company_id) to filing (id, company_id);
- FK (concept_id, concept_owner_key) to xbrl_concept;
- CHECK `concept_owner_key IN (0, filing_company_id)`.

**Tests** (T-REF):
- A segment whose first filing belongs to another company: rejected.
- A segment, label or fact naming another company's extension concept: rejected.
- A dimension set owned by another company: rejected.

## 9. Coverage (findings 5 and 10)

`coverage`, history with change-set validity:

| Column | Notes |
|---|---|
| `id` | |
| `company_id`, `period_id` | FK (period_id, company_id) to fiscal_period |
| `canonical_concept_id` | |
| `state` | NOT NULL, CHECK IN the six states |
| `fact_id`, `fact_dimension_set_id` | NULL. FK (fact_id, company_id, period_id, fact_dimension_set_id) to fact's (id, company_id, period_id, dimension_set_id) |
| `calculation_id` | NULL. FK (calculation_id, company_id, period_id) to calculation |
| `reason` | NULL |
| `run_id` | NOT NULL; its snapshot decided the cell |
| `valid_from_change_set_id` | NOT NULL |
| `valid_to_change_set_id` | NULL |

CHECKs, written NULL-safe:
- `num_nonnulls(fact_id, calculation_id) <= 1`;
- `state <> 'present' OR num_nonnulls(fact_id, calculation_id) = 1`;
- `state IN ('present', 'needs_review') OR num_nonnulls(fact_id, calculation_id) = 0`;
- `(fact_id IS NULL) = (fact_dimension_set_id IS NULL)`;
- `fact_dimension_set_id IS NULL OR fact_dimension_set_id = 0`. A coverage fact must have
  no dimensions; under MATCH SIMPLE the CHECK, not the foreign key, is what makes this hold
  (E9);
- `state IN ('present', 'pending') OR (reason IS NOT NULL AND btrim(reason) <> '')`;
- `valid_to_change_set_id IS DISTINCT FROM valid_from_change_set_id`.

Other rules:
- A partial unique index on (company_id, period_id, canonical_concept_id) WHERE
  valid_to_change_set_id IS NULL: one current row per cell.
- Triggers:
  - `require_own_open_change_set` on INSERT, and on UPDATE of `valid_to_change_set_id`;
  - an immutability trigger, except for setting `valid_to_change_set_id` from NULL;
  - `coverage_target_eligible`, a **deferred** constraint trigger AFTER INSERT. At COMMIT,
    after the clock lock (2.3), it checks that a referenced fact is eligible (its extraction
    has not ended, and no current later claim for its key differs in `value` or normalised
    `decimals`, 7.5), or that a referenced calculation is still current. Revision 5 had a
    BEFORE INSERT check here, which ran before the lock;
  - the 7.5 dependents triggers, which close the cell in the same change set when its
    target stops being eligible.
- **`coverage_current`** is a view of the rows with `valid_to_change_set_id IS NULL`. **It
  is the current state**, and it is what the pipeline and the API read as the coverage
  matrix.
- **Historical coverage at N** is the rows whose `valid_from_change_set_id` has `seq <= N`
  and whose `valid_to_change_set_id` is NULL or has `seq > N`. A briefing stores N, so its coverage is reproduced
  exactly. Recomputing coverage from current code is never used for history (decision D5).
- **Collection state at N** is derived from `filing.discovered_change_set_id`, retrievals and
  extractions with `seq <= N`. `filing.collection_status` is current state only.

**States and evaluation order** (unchanged since revision 2):
1. `not_applicable`: the snapshot's applicability excludes the company's archetype.
2. `failed`: collection or extraction of the covering filing failed.
3. `pending`: not collected yet, or a derived value waits for an input.
4. `needs_review`: an identity or derivation check failed, or an override matched nothing
   (6.3).
5. `present`: a mapped fact or calculation was found.
6. `not_reported`: the covering filing was extracted and no mapped concept is present.

*Revision 9 (D38, D44, 5.6):* the cell is classified from the **current claim** of its
mapped key. A rejection gives `needs_review`, with `rejection_id` and reason
`unsupported_fact:<rejection id>`. `not_reported` needs the absence of any claim. A later
fact restores `present` through `pending`. An unreadable claim is never shown as
`not_reported`, and an older value is never shown as `present`. *D39:* a failed identity check, or a
segment-sum mismatch on a configured axis, is a `needs_review` reason (state 4), never an
extraction failure and never a change to a fact.

A missing value is never stored as zero.

**Rules SQL does not enforce** (section 13): S5, the fact's concept is in the cell's
snapshot map for that canonical concept and company; S6, its unit fits the canonical
concept's `unit_kind`.

**Tests** (T-COV):
- A fact from another company or another period: rejected.
- A dimensional fact: rejected.
- A calculation from another period: rejected.
- Two targets: rejected.
- A target on `not_reported`: rejected.
- A blank reason: rejected.
- A second current row: rejected.
- Reproducing coverage at N after later changes.
- The current view equals the history read at the latest N.
- T-COV-RACE, two sessions with the same two arms as T-STALE-9:
  - S1, the coverage stage, inserts a `present` row citing fact f and commits first;
  - S2, extract, inserts a later different claim for f's key;
  - old-ordering arm: both commit and a current coverage row cites a displaced fact;
  - fixed arm: S2 fails in `restatement_dependents`;
  - with the commit order reversed: S1 fails in `coverage_target_eligible`.

## 10. Historical reads (finding 1)

### 10.1 One function, two axes

`as_of(filed_by, known_seq)`:

```sql
SELECT DISTINCT ON (f.company_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit) f.*
FROM fact f
JOIN fact_extraction e ON e.id = f.extraction_id
JOIN change_set c ON c.id = e.created_change_set_id
LEFT JOIN change_set x ON x.id = e.ended_change_set_id
JOIN filing g ON g.id = f.filing_id
WHERE c.seq <= :known_seq
  AND (x.id IS NULL OR x.seq > :known_seq)
  AND f.filed_at <= :filed_by
ORDER BY f.company_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit,
         f.filed_at DESC, g.accession_no DESC;
```

- `e.status = 'succeeded'` is implied, because only succeeded extractions have facts.
- *Revision 9 (D44):* the query reads the `fact_claim` view (`fact` UNION ALL
  `fact_rejection`) instead of `fact`, with the same ordering. A rejection that is first in
  the order makes the key unreadable in that read. An earlier fact never shows through
  (5.6).
- An extraction that is still open (`seq` NULL) is invisible to other sessions anyway, and
  `c.seq <= N` excludes it in the session that writes it.

### 10.2 `as_filed` and `as_known`

| Read | Parameters | Question it answers | Can its answer for a past argument change later? |
|---|---|---|---|
| `current()` | filed_by = infinity, known_seq = latest | Best reading now of everything filed | Yes |
| `as_filed(T)` | filed_by = T (SEC acceptance time), known_seq = latest | What the filings accepted by T said, read with **today's** extractor and corrections | **Yes.** A later correction changes the answer for a past T. This is the right input for analysis and backtests |
| `as_known(N)` | filed_by = infinity, known_seq = N | What **this database** held after change set N, including the bugs we had then | **No.** Change sets up to N are immutable, and rows ended later stay visible at N. This is for audit and briefing reproduction |
| `as_known_at(K)` | as_known(max seq with committed_at <= K) | The same, with K turned into a sequence number | Exact after the conversion; the conversion itself is approximate (2.4) |

`filed_by` uses SEC's acceptance time, the company's history. `known_seq` uses our commit
order, our history. Neither axis is mixed with the other.

### 10.3 Worked timeline (unchanged facts, new axis)

| Change set seq | Event |
|---|---|
| 1 | Extraction E1 of filing A (accepted 2023-08) with `xbrl-instance/1`: value a |
| 2 | Extraction E2 of filing C (accepted 2024-08) with `xbrl-instance/1`: value c |
| 3 | E3 of A with `xbrl-instance/2`: value a*. E1 ends (superseded); its dependents end in the same change set |

Expected answers:

| Read | Answer |
|---|---|
| `as_known(1)` | a |
| `as_known(2)` | c (the latest filing) |
| `as_known(3)` | c |
| `as_filed(2024-01-01)` | a* (the correction is applied to the past) |
| `as_known(1)` with filed_by = 2024-01-01 | a |
| Restatements, reading current extractions | a*, then c |
| Corrections | E1, then E3 |

Tests (T-HIST) assert every cell of this table, plus accession tie-breaks.

### 10.4 Eligibility for new briefings

A new briefing at N cites only facts, calculations and coverage rows that are:
- visible and current at N;
- written in change sets of `production_eligible` runs (3.3).

By the 7.5 invariant, a current calculation or coverage row never rests on a superseded,
retracted or displaced input. Historical briefings are reproduced from their stored N and
their evidence ids.

## 11. Runs, crash recovery and lifecycle (finding 8)

### 11.1 `run` and `run_company` lifecycle

`run` (M0, changed):
- status CHECK IN ('running', 'succeeded', 'failed', 'skipped', 'abandoned');
- adds `error` text and `recovered_by_run_id` FK NULL;
- adds the section 3 columns.

`run_company` (M0, changed):
- the same status set;
- adds `started_at` NOT NULL DEFAULT now(), `finished_at`, `details`,
  `recovered_by_run_id`.

CHECKs on both tables (status and `started_at` are NOT NULL):

| CHECK | NULL analysis |
|---|---|
| `(status = 'running') = (finished_at IS NULL)` | Both operands always non-NULL |
| `(status IN ('failed', 'abandoned')) = (error IS NOT NULL)` | Same |
| `(status = 'abandoned') = (recovered_by_run_id IS NOT NULL)` | Same |
| `recovered_by_run_id IS DISTINCT FROM run_id` (on `run`: `IS DISTINCT FROM id`) | NULL allowed |
| `finished_at IS NULL OR finished_at >= started_at` | NULL allowed only while running, which the first CHECK guarantees |

Other rules:
- **One running run per stage:** a unique index on `run (stage) WHERE status = 'running'`.
  The advisory lock already ensures this in practice; the index makes it hold even if the
  lock is bypassed.
- **No running company under a run that is not running:** `run_company_parent_running`, a
  deferred constraint trigger on `run` and `run_company`.

### 11.2 Crash recovery procedure

Every stage starts with this procedure, implemented once in `db/runs.py`:
1. Take the stage's session advisory lock, or exit with "stage already running". Holding the
   lock proves no live session of this stage exists. Session advisory locks are released
   when a connection dies.
2. **The run-start transaction**, READ COMMITTED, in this order:
   1. Read the config files and their hash. Look up an existing `config_snapshot` with that
      hash.
   2. Reserve the new run id: `nextval(pg_get_serial_sequence('run', 'id'))`.
   3. Set every other `run` of this stage with `status = 'running'` to `abandoned`, with
      `finished_at`, `error = 'abandoned: no live session held the stage lock'` and
      `recovered_by_run_id` = the reserved id (deferred key). Their `running`
      `run_company` rows get the same (0004). This comes **before** the insert because the
      unique index `uq_run_one_running_per_stage` allows only one running row.
   4. Only if no snapshot exists:
      - open a change set with `run_id` = the reserved id (deferred key);
      - insert the snapshot with `ON CONFLICT (sha256) DO NOTHING`, and its files when the
        insert happened;
      - read the snapshot id back by hash.
   5. Insert the run (`running`, `OVERRIDING SYSTEM VALUE` with the reserved id), its
      provenance (3.2) and `config_snapshot_id`. Then insert its `run_component` rows.
   6. If a change set was opened, stamp it (2.3 step 5).
   7. COMMIT. The deferred keys (`change_set.run_id`, `run.recovered_by_run_id`) and any
      deferred checks are verified here.

   **Rollback.** A failure anywhere before COMMIT undoes everything:
   - the stale runs stay `running`;
   - no change set, snapshot or run row is left;
   - the clock does not move (E27 C);
   - only the reserved identity value is lost, a harmless gap, because run ids are never
     used for ordering.

   The next start retries from step 2.1.

   **Idempotent.** A start with no stale runs and an existing snapshot writes only the new
   run and its components (E27 B).

   **An abandoned run cannot carry on** (revision 8). If a run's lock connection drops
   while the run continues, a second instance can mark it `abandoned`. From then on:
   - **Finishing fails.** `_finish` updates `WHERE id = ... AND status = 'running'` and
     raises `RunNotRunningError` unless exactly one row changed.
   - **New knowledge writes are refused.** `knowledge_transaction` checks at its start, and
     `change_set_run_running` checks at COMMIT, both under a `FOR SHARE` lock on the run.
   - **Concurrent cases serialise:**
     - an abandonment waits for a knowledge write already holding the lock, which then
       commits legitimately;
     - a write waits for an uncommitted abandonment and is then refused;
     - a finish waits for an uncommitted abandonment and then raises;
     - an abandonment that waits for a committed finish changes nothing.

   Two instances can still overlap in time between the lost lock and the second start.
   What they cannot do is commit knowledge under a run that has been abandoned
   (T-LIFE).

   **Rejected alternatives:**
   - **Setting `config_snapshot_id` once after insert** would need an UPDATE grant and a
     set-once trigger. The run would exist without its configuration until a second
     transaction, and a crash in between would leave a run with no snapshot.
   - **Capturing in a separate earlier run** would double the runs per stage, and that
     capture run would itself have no snapshot. Recovery would have to pair two runs.
3. Resume. Work units are idempotent:
   - an interrupted knowledge transaction left nothing, because it rolled back with its
     change set;
   - an orphan file in the document store is adopted after its hash is verified;
   - a filing still `pending` is fetched again;
   - a filing with no current extraction is extracted again.

What a crash can leave behind, and why it is safe:

| Leftover | Why it is safe |
|---|---|
| Rows with `status = 'running'` | Handled in step 3 |
| An open change set or partial facts | Impossible: they are in the rolled-back transaction |
| An orphan file | Adopted after a hash check |
| A partly advanced `knowledge_clock` | Impossible: the increment rolls back |

**Tests** (T-RECOVER):
- A simulated crash (an exception raised after facts are inserted, before COMMIT) leaves no
  fact, extraction or change set, and the clock number is unchanged.
- Recovery:
  - marks stale running rows `abandoned`, with `recovered_by_run_id` set;
  - leaves another stage's running row alone;
  - running it twice changes nothing more.
- A second stage instance cannot start while the lock is held (two sessions).
- The unique index rejects two running runs of one stage.
- Each lifecycle CHECK rejects its invalid combination, for example: running with
  `finished_at`; failed without `error`; abandoned without `recovered_by_run_id`;
  succeeded with `error`.
- A `run_company` left running under a finished run is rejected at COMMIT.
- Resume after each crash point re-extracts with no duplicate rows.

## 12. Migrations and downgrades (finding 4)

### 12.1 Sequence

| Revision | Contents |
|---|---|
| `0002_provenance_config_knowledge` | `knowledge_clock`, `change_set`; `run` reproducibility and lifecycle columns, `run_component`; `config_snapshot`, `config_snapshot_file`; `filing`, `filing_document`, `retrieval`; `document` reduced to byte identity; `fiscal_period` superkeys (id, company_id) and (id, company_id, start_date, end_date); the shared trigger functions |
| `0003_concepts_facts_calculations` | `filing_namespace`, `xbrl_concept`, `concept_label`, `dimension_set` (with the id 0 empty set), `dimension_set_member` (no typed columns, D41), `fact_extraction` (`rejected_count`, `is_complete`, D38), `fact_rejection` (D38), the `fact_claim` view (D44); `fact` rebuilt; `fiscal_period.kind` adds 'other'; `calculation_subject`, `calculation`, `calculation_input` |
| `0004_canonical_coverage_segments` | `canonical_concept`, `concept_map`, `segment`, `coverage` (with the D44 `rejection_id` target), the `coverage_current` view; `run_company` lifecycle |

Foreign keys only point at the same or an earlier revision.

**Upgrade guards** (refusing, with an explicit message):
- 0002 refuses if `document` or `run` has rows. Today's 0001 `run` rows cannot supply
  `git_sha` NOT NULL, `python_version` and the other new columns.
- 0003 refuses if `fact` has rows.
- In dev, all are empty (E1).

### 12.2 Downgrades

**Rule.** A downgrade refuses if anything it would drop or make invalid holds data:
- a row in a table it drops;
- a non-NULL value in a column it drops;
- a row that would violate a constraint it restores. For example, `status = 'abandoned'`
  must not exist when 0002 restores the M0 status CHECK.

There is no override flag. `data_loss_dump` and its tests are removed.

| Revision down | Empty | With data |
|---|---|---|
| 0004 | Restores the 0003 schema | Refuses, listing each table and column with its row count |
| 0003 | Restores 0002 | Refuses |
| 0002 | Restores M0 | Refuses |

**Recovery when data is present:**
- restore the backup taken before the upgrade (operational runbook: `pg_dump -Fc` of the
  database before every `alembic upgrade`); or
- write a forward migration that fixes the problem.

The runbook step is documentation, not code, in M1.

**Tests** (T-MIG):
- For each revision, and for each table and dropped column it touches: one row, or one
  non-NULL value, makes the downgrade refuse, and the schema and data are unchanged after
  the failed attempt.
- Downgrade with `status = 'abandoned'` present refuses.
- Empty-database upgrade, downgrade one step, upgrade again at every revision.
- No autogenerate drift at head.
- The upgrade guards above.
- Grant tests for every UPDATE list in section 13.2.

## 13. Enforcement map (finding 5)

### 13.1 Rules PostgreSQL cannot enforce declaratively, with their service checks

Each is checked in code before the write, and each has a negative test that bypasses the
service, writes directly, and shows what the database does or does not catch.

| # | Rule | Why SQL cannot | Service check | Negative test |
|---|---|---|---|---|
| S1 | An `ext.<cik10>` taxonomy names the CIK of `xbrl_concept.company_id` | CHECK cannot read `company` | `taxonomies.extension_id(company)` builds both from one value | Direct insert with a mismatched CIK is accepted by the database; the service test shows the service refuses |
| S2 | An extension measure in `fact.unit` names the fact's company | Same | The unit is built from the resolved company | Same pattern |
| S3 | `dimension_set.owner_key = 0` exactly when no member is an extension | Property of all the member rows together | Owner computed from the members in one function | A mis-owned set is accepted alone, but any foreign fact using it fails its CHECK (the loud failure) |
| S4 | `config_snapshot.sha256` equals the hash of its files | Property of all the file rows together | Hash computed from the files in one function | Mismatch accepted by the database; the service refuses |
| S5 | A coverage fact's concept is in the cell's snapshot map for its company and canonical concept | The archetype per snapshot is configuration text, not relational | Resolution code | Direct insert accepted; the resolution test refuses |
| S6 | A coverage fact's unit fits `unit_kind` | Mapping from unit to kind is code | Same | Same |
| S7 | The authoritative instance rule (D3) | File selection is logic | Selection function | Ambiguous-filing test |
| S8 | `extraction_version` changes whenever output could change | Semantic | Pinning test (section 3) | Change code without a version bump: test fails |
| S9 | Restatement and duplicate comparison (5.5) | Arithmetic over intervals | `compare()` | Interval tests |
| S10 | The typed-member C14N contract (4.3) | XML processing | Extractor | T-TYPED |
| S11 | Replacement extraction version is newer | Version strings have no order | Supersede only with the code's current version | Superseding with an older version is refused by the service |
| S12 | Writers use READ COMMITTED | An isolation level is a session property | `db/knowledge.py` asserts it | T-KNOW-8 |
| S13 | Runtime provenance is verified (lockfile, installed packages, Python, PostgreSQL) | Process facts | Run start-up | T-BUILD |

**Operational assumptions, enforced by neither SQL nor code:**
- A `BUILD_INFO.json` with `build_source = ci` came from CI. Signed attestations are deferred (D26).
- `image_digest` is what the host reports.
- SEC filers round to nearest (D27).
- EFM 6.5.5, 6.5.17, 6.5.37 and 6.5.39 say what the secondary source (E21) says. Spike A and a later read of the EDGAR Filer Manual check this.
- No superuser disables triggers.
- Pipeline database credentials are held only by the CI-built production pipeline (3.3). The
  database cannot tell an honest run row from one inserted by anyone else holding them.
- Every knowledge writer goes through `db/knowledge.py`, which keeps the cross-transaction
  triggers out of step 4. The database refuses a COMMIT that breaks an invariant, but only if
  the checks run after the lock. A caller that issues `SET CONSTRAINTS ... IMMEDIATE` on them
  reopens the E22 race. A test (T-KNOW-14) asserts that `db/knowledge.py` never lists them.

### 13.2 Rules enforced in the database

- **Deferred foreign keys:** `change_set.run_id` (run-start transaction, 11.2) and
  `run.recovered_by_run_id` (recovery, 11.2). Both are checked at COMMIT.
- **Composite foreign keys:** fact to extraction, filing, period, concept owner, dimension
  owner; extraction to filing_document; `superseded_by` (same filing and document,
  succeeded); calculation to subject; inputs to fact and subject superkeys; coverage to
  fact, calculation and period; segment and label to filing company; retrieval to its change set's run (revision 8);
  retrieval to filing company (with the CHECK `filing_id IS NULL OR subject_company_id IS NOT NULL`, E9).
- **CHECKs added in revision 5:** the fact interval bounds from `decimals`, no excess digits (`value = round(value, decimals)`), and `value_low <= value <= value_high` on calculations.
- **CHECKs:** all lifecycle CHECKs (NULL-safe), value grammar, accuracy, typed hash, file
  hash.
- **Triggers:**
  - open change set;
  - immutability (fact, calculation_input, config files, concept maps, and every
    lifecycle table except its end columns);
  - completeness and arithmetic of calculations;
  - currency of inputs and coverage targets;
  - dependents ended with their extraction;
  - `run_company` under a running run;
  - change-set stamping.
- **Triggers added in revision 5:** `restatement_dependents` (deferred); the interval rule inside `calculation_inputs_complete`; the ownership check inside `require_own_open_change_set` (`writer_cluster_id`, `writer_xid`).
- **Revision 6:** `calculation_input_eligible` and `coverage_target_eligible` become deferred constraint triggers. All cross-transaction triggers fire at COMMIT after the clock lock: `calculation_input_eligible`, `coverage_target_eligible`, `restatement_dependents`, `extraction_end_dependents`, `calculation_end_dependents`. (`run_company_parent_running` is deferred but protected by the stage advisory lock, not the clock, 11.2.)
- **Unique and partial unique indexes:** one change set per transaction, open or stamped (`change_set UNIQUE (writer_cluster_id, writer_xid)`, no WHERE clause);
  - one current extraction per filing;
  - one current calculation per subject;
  - one current coverage row per cell;
  - one running run per stage.

**Retrieval CHECKs:**
- `(resource_kind IN ('filing_index', 'filing_file')) = (filing_id IS NOT NULL)`;
- `resource_kind NOT IN ('submissions_json', 'companyfacts_json') OR subject_company_id IS
  NOT NULL`;
- `resource_kind <> 'fred_series' OR subject_company_id IS NULL`;
- `(document_id IS NOT NULL) = (http_status IS NOT DISTINCT FROM 200)`;
- `(error IS NOT NULL) = (http_status IS DISTINCT FROM 200 AND http_status IS DISTINCT FROM 304)`.

**Filing CHECKs:**
- `(collection_status = 'failed') = (collection_error IS NOT NULL)`;
- `(collection_status = 'collected') = (collected_at IS NOT NULL)`;
- `collection_attempts >= 0`;
- `collection_status <> 'collected' OR collection_attempts >= 1`.

**Pipeline UPDATE grants:**

| Table | Columns |
|---|---|
| `knowledge_clock` | last_seq, last_committed_at |
| `change_set` | seq, committed_at (once, by trigger) |
| `filing` | collection_status, collection_error, collection_attempts, collected_at |
| `fact_extraction` | ended_change_set_id, ended_reason, superseded_by |
| `calculation` | ended_change_set_id, ended_reason, superseded_by |
| `coverage` | valid_to_change_set_id |
| `run` | status, finished_at, error, details, recovered_by_run_id |
| `run_company` | status, finished_at, error, details, recovered_by_run_id |

Everything else is INSERT-only, or read-only for the API role.

**Immutability triggers** (revision 8):

| Trigger | Tables | Refuses |
|---|---|---|
| `forbid_change` | `config_snapshot`, `config_snapshot_file`, `document`, `filing_document`, `retrieval`, `run_component` | Row UPDATE and DELETE |
| `forbid_delete` | `change_set`, `knowledge_clock`, `filing` | Row DELETE. Their allowed updates have their own guards: stamp once, the clock advances by one, collection columns only |
| `forbid_truncate` | All nine tables above | TRUNCATE, a statement-level trigger, because row triggers do not fire on TRUNCATE |
| `filing_identity_immutable` | `filing` | Updates to any column except the collection columns |

These fire for every role, the table owner included (T-IMMUT).

**Limits.** These guarantees cannot be made absolute inside PostgreSQL:
- The table owner (the `migrate` role) and any superuser can run `ALTER TABLE ... DISABLE
  TRIGGER` or `DROP TRIGGER`.
- A superuser can also set `session_replication_role = replica`, which stops all of these
  triggers and the foreign keys.
- Triggers therefore stop mistakes and application roles, not a determined owner or
  superuser. That remains an operational control: limit who holds the migrate and
  superuser credentials.
- The `migrate` role bypasses grants, but not the triggers while they are enabled.

### 13.3 Table and relationship summary

"(c)" marks a composite foreign key that also enforces consistency. "0..1" means nullable.

**Existing M0 tables:**

| Table | Change | Keys | Foreign keys |
|---|---|---|---|
| `company` | none | id; cik, ticker unique | none |
| `peer_group`, `company_peer_group` | none | as M0 | as M0 |
| `document_section` | none | id | document |
| `run` | adds the section 3 provenance columns (`git_dirty`, `build_source`, `lockfile_sha256`, `environment_verified`, `python_version`, `db_server_version`, `image_digest`, generated `production_eligible`), `error`, `recovered_by_run_id`; status adds 'abandoned'; drops `config_hash`; `git_sha` becomes NOT NULL and is no longer updatable | id; one running per stage | config_snapshot 0..1, run 0..1 (recovered_by) |
| `run_company` | adds `started_at`, `finished_at`, `details`, `recovered_by_run_id`; status adds 'running' and 'abandoned' | PK (run_id, company_id) | run, company, run 0..1 |
| `fiscal_period` | kind adds 'other'; adds unique (id, company_id) and (id, company_id, start_date, end_date) | id | company |
| `document` | keeps id, sha256, byte_size; adds stored_at; drops nine columns | id; sha256 | none |
| `fact` | rebuilt (5.3): `value_lexical`, `value`, `decimals_lexical`, `decimals`, `value_low`, `value_high` | id; claim key; two superkeys | fact_extraction (c), filing (c), fiscal_period (c), xbrl_concept (c, owner), dimension_set (c, owner) |

**New tables:**

| Table | Rev | Keys | Foreign keys |
|---|---|---|---|
| `knowledge_clock` | 0002 | id = 1 | none |
| `change_set` | 0002 | id; seq unique; unique (writer_cluster_id, writer_xid) | run |
| `run_component` | 0002 | PK (run_id, component) | run |
| `config_snapshot` | 0002 | id; sha256 | change_set |
| `config_snapshot_file` | 0002 | PK (snapshot_id, path) | config_snapshot |
| `filing` | 0002 | id; accession_no; (id, company_id); (id, company_id, accepted_at) | company, change_set |
| `filing_document` | 0002 | PK (filing_id, filename); (filing_id, filename, document_id) | filing, document, change_set |
| `retrieval` | 0002 | id | filing 0..1 with company (c), company 0..1, document 0..1, run, change_set |
| `filing_namespace` | 0003 | PK (filing_id, namespace_uri) | filing |
| `xbrl_concept` | 0003 | id; (taxonomy, owner_key, local_name); (id, owner_key) | company 0..1, change_set |
| `concept_label` | 0003 | PK (concept_id, filing_id, role) | xbrl_concept (c, owner), filing (c, company) |
| `dimension_set` | 0003 | id (0 = empty); key; (id, owner_key) | change_set |
| `dimension_set_member` | 0003 | PK (dimension_set_id, axis_concept_id) | dimension_set (c, owner), xbrl_concept (c, owner) for axis and member 0..1. *Revision 9 (D41): member exactly 1* |
| `fact_rejection` | 0003 | id; (extraction_id, period_id, concept_id, dimension_set_id, unit); (id, company_id, period_id, dimension_set_id) for the coverage target; claim-key index | fact_extraction (c), filing (c), fiscal_period (c), xbrl_concept (c, owner), dimension_set (c, owner) |
| `fact_extraction` | 0003 | id; (id, filing_id); (id, filing_id, document_id, status); one current per filing | filing_document (c), run, run_component (c) x2, change_set x2, fact_extraction 0..1 (c: same filing, document, succeeded) |
| `calculation_subject` | 0003 | id; subject key; input superkey | fiscal_period (c, dates), xbrl_concept (c, owner), dimension_set (c, owner) |
| `calculation` (with `value_low`, `value_high`) | 0003 | id; (id, subject_id); (id, company_id, period_id); one current per subject | calculation_subject (c), run, run_component (c), change_set x2, calculation 0..1 (c: same subject) |
| `calculation_input` | 0003 | PK (calculation_id, role) | calculation (c), calculation_subject (c), fact (c superkey), fiscal_period (c, dates) |
| `canonical_concept` | 0004 | id; key | none |
| `concept_map` | 0004 | id; two unique keys | config_snapshot, canonical_concept, xbrl_concept (c, owner), company 0..1 |
| `segment` | 0004 | id; (company_id, axis, member) | company, filing (c, company), xbrl_concept (c, owner) x2, change_set |
| `coverage` (+ view `coverage_current`) | 0004 | id; one current per cell | fiscal_period (c), canonical_concept, fact 0..1 (c: company, period, dimension), calculation 0..1 (c: company, period), run, change_set x2 |

**Main paths:**
- **Visibility:** every knowledge row, to change_set, to its seq. The clock gives the
  latest committed N.
- **Claim:** fact, to fact_extraction, to filing_document, to filing and document.
- **Meaning:** fact, to xbrl_concept (owner), filing_namespace, dimension_set and its
  members, concept_label.
- **Normalisation:** run, to config_snapshot, to concept_map, to xbrl_concept, then the
  claims from `as_of`.
- **Derivation:** calculation, to calculation_input, to fact, with subject and period
  dates.
- **Coverage:** coverage, to fact or calculation (same company and period), and to the
  run's snapshot.
- **Identity:** run, to run_component, to the row-level versions.

## 14. Tests required before migration implementation

Each suite must exist and fail first (the project's TDD rule) before its migration is
implemented. Integration suites run against PostgreSQL 18 on Python 3.14 and 3.12. **None
of these tests exists yet.** E1 to E21 are probes and reading, not these tests.

| Suite | For | Content |
|---|---|---|
| T-KNOW | 0002 | T-KNOW-1 to 15 (2.5 and 2.3), including the two-arm T-KNOW-11 |
| T-BUILD | 0002 | 3.3 tests, including the images CI job checks |
| T-REPRO | 0002 | `run_component` foreign keys from rows; version pinning tests |
| T-CONFIG | 0002 | 6.1 tests |
| T-PROV | 0002 | Document, filing and retrieval rules, including the retrieval filing-company foreign key with a NULL company (E9) |
| T-LIFE | 0002 | Finishing an abandoned run raises; a failing abandoned run still reports the abandonment; `knowledge_transaction` and a direct change set (by `change_set_run_running`) are both refused for an abandoned run; the four concurrent orderings of 11.2 |
| T-IMMUT | 0002 | DELETE and TRUNCATE (with CASCADE, so only the trigger can refuse) on all nine history tables as table owner; UPDATE of the six fully immutable tables; filing identity columns refused, collection columns allowed |
| T-CI | 0002 | The workflow file: the dirty check precedes both image builds; no executed step hard-codes `BUILD_SOURCE=ci`; the build-source step's own script, run with bash, gives `ci` only for a push to `main` |
| T-START | 0002 | The run-start transaction against `db/runs.py`:<br>1. new config;<br>2. existing config;<br>3. rollback after the run insert;<br>4. dangling `change_set.run_id` refused at COMMIT;<br>5. concurrent capture of the same config, in both orders, one of them holding an uncommitted insert;<br>6. a start that fails while recovering leaves the stale run `running` |
| T-RECOVER | 0002, 0004 | 11.2 tests |
| T-REF | 0003, 0004 | 8 tests; ownership on fact, subject, map and dimension set |
| T-VALUE | 0003 | V1 to V9 (5.4), each with valid and invalid lexical forms, and each CHECK rejecting a direct INSERT |
| T-INTERVAL | 0003 | 5.5 table |
| T-TYPED | 0003 | Fail-closed tests and the database CHECKs now. Contract tests with real fixtures only when typed support is turned on (D19). *Revision 9 (D41): in 0003, the fail-closed extraction test and the NOT NULL member test only (4.3)* |
| T-EXTR | 0003 | Every `fact_extraction` CHECK, foreign key and trigger; one current extraction per filing; fact immutability as table owner |
| T-CALC | 0003 | 7.6 |
| T-STALE | 0003, 0004 | 7.6, tests 1 to 8, and the two-session two-arm tests 9 to 12 |
| T-COV | 0004 | 9 tests |
| T-HIST | 0004 | The 10.3 table |
| T-MAP | 0004 | 6.3 tests |
| T-MIG | each | Data-bearing downgrade refusals, upgrade guards, drift, grants |
| T-CTX | 0003 (extractor) | Revision 9: the 4.4 tests for C1 to C12 |
| T-REJECT | 0003, 0004 | Revision 9: the 5.6 tests 1 to 11 (D38) |
| T-IDENT | M1 checks (after 0004) | Revision 9 (D39): identity checks use interval overlap; a segment sum runs only on a configured axis and gives a review flag, never a failure |
| T-NS | 0003 (extractor) | Revision 9: the registry accepts `https` and `xbrl.fasb.org` forms, `q2` suffixes and `cyd`, and keeps the release; it rejects an unlisted `xbrl.sec.gov` abbreviation and another company's extension namespace |

**Required before implementing 0003** (not a test file): a verbatim read of OIM 1.0 §6.2
(duplicate consistency) and of XBRL 2.1 §4.10 (v-equal), recording any difference from 5.5
in this ADR (D18). *Revision 9: done (E31, E33). The differences are recorded in 5.5 and
17.5.*

## 15. Decisions

Status values:
- **Approved:** decided by the reviewer.
- **Provisional:** recommended here and needs approval.
- **Spike A / Spike B:** cannot be decided until that spike runs. Spikes are blocked until
  the real SEC contact is configured.

| # | Decision | Recommendation | Status | Evidence or tests required before implementation |
|---|---|---|---|---|
| D0 | Three-layer model | Reported fact, canonical concept, calculation | Approved | None |
| D1 | Consistency of copied fact columns | Composite foreign keys | Provisional | T-EXTR, T-REF |
| D2 | Extractor split | Standard-library parsing of instance and schema; edgartools for linkbases and labels | Spike B | Spike B part 2 |
| D3 | Authoritative instance rule | SEC's extracted `_htm.xml`, else `EX-101.INS`; fail on none or several | Spike A | Spike A filing indexes for 5 companies |
| D4 | Override semantics | Replace per canonical concept | Provisional | T-MAP |
| D5 | Historical coverage | Change-set validity, plus the current view | Provisional | T-COV, T-HIST |
| D6 | Data-bearing downgrades | Prohibited; restore a backup or migrate forward | Approved | T-MIG |
| D7 | Unknown namespace | Fail the extraction | Provisional | Namespace tests; spike A namespace list |
| D8 | Typed-member equality | Byte equality of the schema-aware C14N output (4.3) | Provisional; only relevant if D19 is lifted | T-TYPED contract tests with real fixtures |
| D9 | Release-year collapse | One taxonomy id; release kept per filing | Provisional | Namespace tests; spike A |
| D10 | Migration count | Three | Provisional | T-MIG |
| D11 | Fact source | XBRL instances; Company Facts as a cross-check | Spike A | Spike A comparison |
| D12 | M1 canonical concepts | 8 core concepts | Provisional | T-MAP; golden values after spike A |
| D13 | Retraction | Include now | Provisional | T-EXTR, T-STALE 5 |
| D14 | Historical visibility | Knowledge clock and change sets; cross-transaction checks deferred until after the clock lock; one change set per transaction by unique (`writer_cluster_id`, `writer_xid`) | Provisional, mechanisms shown by E13 to E16 and E22 to E26 | T-KNOW 1 to 14, T-STALE 9 to 12, T-COV-RACE in the real schema |
| D15 | No calculation-to-calculation inputs in M1 | Facts only | Provisional | T-CALC |
| D16 | Dependents closed in the same change set for corrections **and** restatements | 7.5 | Provisional | T-STALE |
| D17 | Numeric facts and value grammar | `unitRef` means numeric; xs:decimal grammar | Provisional | T-VALUE; spike A for any float or double facts |
| D18 | Interval rule and duplicate handling | Calculations 1.1 §5.2.3 intervals; Duplicates Note §3.3 including the same-decimals rule; keep the most precise fact with its own interval | Provisional, checked against E18 to E20 (OIM §6 and XBRL 2.1 §4.10 were not read verbatim) | T-INTERVAL; a verbatim read of OIM §6.2 before implementation |
| D19 | Typed members in M1 | Reject the fact, read the rest (`typed_member_unsupported`). *Until 2026-12-28: fail the extraction* | **Approved 2026-12-28**, on the NVIDIA pilot's evidence (4.3) | T-TYPED fail-closed tests; spike A count |
| D20 | Triggers for cross-row rules | Use them | Provisional | All trigger tests, as table owner |
| D21 | Extension ownership | `owner_key` | Provisional | T-REF |
| D22 | Build provenance | Build-time `BUILD_INFO.json` from CI, runtime verification, environment variables ignored | Provisional | T-BUILD; images CI job checks |
| D23 | Empty dimension set id 0 | NOT NULL dimension | Provisional | T-EXTR, T-COV |
| D24 | `precision` attribute | Reject (`invalid_fact`) | Provisional; EFM 6.5.17 known only from a secondary source (E21) | Spike A count of `precision` attributes; read of EFM 6.5.17 once SEC access is allowed |
| D25 | Excess digits; `decimals` range [-30, 30] | Reject both (V7, V8 and CHECKs) | Provisional; **depends on spike A** | Spike A count of facts with excess digits and of the `decimals` values present in the five companies' instances; T-INTERVAL |
| D26 | Signed build attestation | Out of M1 scope; recorded as an operational assumption | Provisional (deferral) | None in M1 |
| D28 | How a run records a config snapshot it captures | The run-start transaction: reserved run id, deferred `change_set.run_id`, `ON CONFLICT` capture, run inserted with `config_snapshot_id` (11.2) | Preferred by the reviewer; implemented in `db/runs.py` | T-START-1 to 6 pass on Python 3.14 and 3.12 |
| D29 | Owner-level immutability of history tables | Triggers on DELETE, TRUNCATE and UPDATE; owner and superuser bypass stated as an operational control (13.2) | Provisional | T-IMMUT |
| D27 | Rounding mode | Round to nearest assumed | Operational assumption | None possible from filings; documented |

**Revision 9 status changes.** The rows above are kept as written in revision 8. Where
revision 9 changes a status, the current status is the one below.

| # | Revision 9 status | Why |
|---|---|---|
| D7 | Provisionally resolved pending spike A | Fail on unknown stays. The registry patterns are widened to the guide (4.1). Spike A lists the namespaces actually used |
| D8 | Blocked on spike A; recommendation revised | OIM value equality for simple-typed domains replaces C14N byte equality (4.3). Only relevant if D19 is lifted |
| D9 | Provisionally resolved pending spike A | Guide 6.22.3: one release year per DTS. Spike A confirms per filing |
| D11 | Provisionally resolved pending spike A | SEC says the aggregate APIs exclude custom taxonomies and keep facts that apply to the entire entity (E40). Instances stay authoritative. That segment facts are excluded is still an inference for spike A |
| D17 | Resolved for `unitRef`; float and double pending spike A | XBRL 2.1 §4.6.2 (E32). Float lexical forms fail closed |
| D18 | Resolved | Verbatim OIM §6 and EDGAR 9.10 match 5.5. Keeping the own interval is a documented choice that provably contains the reported value (5.5) |
| D19 | Provisionally resolved pending spike A | Fail-closed does not depend on filings for correctness. Spike A only decides whether typed support is ever needed |
| D24 | Resolved | SEC forbids `precision` (E38). V5 fails closed |
| D25 | Resolved | SEC forbids excess digits (E38). The [-30, 30] range is our limit and fails loudly. Spike A only checks that no real fact is excluded |
| D27 | Operational assumption (unchanged) | Calculations 1.1 makes the rounding mode a run-time option. SEC does not say which mode filers use |

New decisions in revision 9:

| # | Decision | Recommendation | Status | Evidence or tests required |
|---|---|---|---|---|
| D30 | Duplicate key | C10: concept, entity, period, order-insensitive dimension set, canonical unit; ids ignored | Resolved (spec-backed) | T-CTX C6 and C10; T-INTERVAL |
| D31 | Which duplicate is kept | Maximum `decimals`; ties go to the first in document order; own interval stored | Resolved (SEC convention plus a proof in 5.5) | T-INTERVAL revision 9 rows |
| D32 | Period normalisation | C8: date-only, as filed, end inclusive; anything else fails | Resolved (fail-closed); spike A counts any dateTime periods | T-CTX C8 |
| D33 | Entity check | C1: scheme `http://www.sec.gov/CIK`, identifier equals the CIK | Provisionally resolved pending spike A (scheme string seen only in examples) | T-CTX C1 |
| D34 | Context content | C2 to C4: no scenario, explicit members only, one value per axis | Resolved (SEC rules plus fail-closed) | T-CTX C2 to C4 |
| D35 | Default members | C7: absence means default; an explicit default fails | Blocked on spike B part 2. The offline reader exists since 2026-12-21 (`extract/linkbase.py`, `extract/dimension_defaults.py`; synthetic fixtures only); the decision needs real filings' definition linkbases | T-CTX C7 |
| D36 | QName resolution | C5: per-element scope, expanded names, prefixes never compared | Resolved | T-CTX C5 |
| D37 | Unit canonical form | C9 | Resolved | T-CTX C9 |
| D38 | Fractions | Never skipped or converted. Reject the fact with a recorded reason and key; fail the whole extraction only where rejection is unsafe (5.6, F1 to F3). Rejections count against completeness, eligibility and coverage | **Approved 2026-12-18, with the clarification recorded in 5.6.** The 5.6 mechanism was accepted on 2026-12-18, subject to the temporal rule (D44) | T-REJECT, T-VALUE V2 |
| D39 | Accounting identity checks (PLAN M1) | Accounting consistency checks use Calculations 1.1 interval-overlap semantics, not arbitrary tolerances. Filer calculation linkbases are not used or stored in M1. Segment-sum checks run only on configured axes and produce review flags (`needs_review`), never automatic errors or altered facts | **Approved 2026-12-18** | T-IDENT |
| D40 | Instance DTS entry | C12: exactly one local `schemaRef`; instance `linkbaseRef` ignored | Provisionally resolved pending spike A | T-CTX C12 |
| D41 | Typed columns in 0003 | 0003 omits the typed-member storage columns; typed members stay explicitly unsupported and fail closed (D19); the raw filing is kept for future support | **Approved 2026-12-18** | T-TYPED fail-closed tests (no typed-column CHECK tests in 0003) |
| D42 | Extension concept identity across filings | `ext.<cik10>` plus local name | Provisionally resolved pending spike A | Spike A declaration comparison; T-REF |
| D43 | Company Facts role | Never written as a fact. Used only as a spike A and golden-value cross-check | Provisionally resolved pending spike A (same evidence as D11) | Spike A comparison |
| D44 | D38 temporal semantics and representation | Claims (facts and rejections) ordered by filed_at, then accession, and filtered by learned_at (knowledge sequence). A later fact supersedes a rejection by ordering only. Rejections stay in history. The `fact_claim` view feeds `as_of`. Eligibility clause (d). Coverage `rejection_id` target (0004) | **Rule approved 2026-12-18 (user requirement). Representation requires explicit user approval** | T-REJECT 12 to 28 |

PLAN.md sections 5.2 to 5.4 are updated only after the provisional decisions are approved.

## 16. Conditional GET (future, not in M1 scope)

Unchanged:
- `retrieval.etag` and `last_modified` are stored from M1;
- 304 handling comes later;
- whether data.sec.gov sends these headers is unverified.

## 17. XBRL specification review and decision matrix (revision 9, 2026-12-18)

### 17.1 Sources read

| Source | Version | Sections | URL |
|---|---|---|---|
| XBRL 2.1 | REC 2003-12-31, errata 2013-02-20 | 1.4, 3.2, 3.4, 4.2, 4.3, 4.6 to 4.6.3, 4.7 (all), 4.8 (all), 4.9, 4.10 | https://www.xbrl.org/Specification/XBRL-2.1/REC-2003-12-31/XBRL-2.1-REC-2003-12-31+corrected-errata-2013-02-20.html |
| Open Information Model 1.0 | REC 2021-10-13, errata 2023-04-19 | 1.3, 3.3, 3.4, 4, 5.1, 6, 6.1, 6.2, 6.2.1, 6.3, 6.4, 6.5 | https://www.xbrl.org/Specification/oim/REC-2021-10-13+errata-2023-04-19/oim-REC-2021-10-13+corrected-errata-2023-04-19.html |
| XBRL Dimensions 1.0 | REC 2006-09-18, errata 2012-01-25 | 2.2 to 2.7.1.2, 3.1 to 3.1.4.5.3, 3.2, Appendix A, D, H | https://www.xbrl.org/specification/dimensions/rec-2012-01-25/dimensions-rec-2006-09-18+corrected-errata-2012-01-25-clean.html |
| Calculations 1.1 | REC 2023-02-22 | 3, 4.1, 5.1 to 5.7, Appendix A | https://www.xbrl.org/Specification/calculation-1.1/REC-2023-02-22/calculation-1.1-REC-2023-02-22.html |
| EDGAR Filer Manual, Volume II | Version 79, 2026-12-07 | Index page; chapter 6 (one page, pointing to the guide) | https://www.sec.gov/submit-filings/edgar-filer-manual, https://www.sec.gov/files/edgar/filermanual/efmvol2-c6.pdf |
| EDGAR XBRL Guide | November 2026 | 1.2.2, 2, 3.1.2, 5.11.3, 6.2.1, 6.6, 6.7.11, 8.4 to 8.6, 9.1 to 9.11 | https://www.sec.gov/files/edgar/filer-information/specifications/xbrl-guide.pdf |
| EDGAR APIs page | Reviewed 2025-04-08 | XBRL API descriptions | https://www.sec.gov/search-filings/edgar-application-programming-interfaces |

**Not read, as limitations.**
- **EFM rule texts by number.** The requested sections 6.5.4, 6.5.5, 6.5.12, 6.5.17, 6.5.37
  and 6.5.39 are no longer in the Filer Manual (version 79). The current guide cites
  6.5.4, 6.5.12, 6.5.17, 6.5.37 and 6.5.39 as "EFM v68" references next to its own rule
  text, and those rule texts are what E38 records. Old 6.5.5 is cited nowhere (E39). The
  guide's current sections 6.5.4 and 6.5.5 are unrelated topics. EFM version 68 itself was
  not looked for or read.
- **Dimensions 1.1.** The guide names "XBRL Dimensions version 1.1" as governing. This
  review knows only Dimensions 1.0 at xbrl.org, so the rules here are from 1.0 (17.5).
- **Other XBRL texts.** xBRL-XML 1.0 (the OIM mapping of XBRL 2.1 syntax), XBRL 2.1
  §5.2.5.2 onward, and the Duplicates Working Group Note beyond E20 were not read.
- **SEC data files.** `edgartaxonomies.xml` and the filings themselves were not read (no
  SEC data requests).

### 17.2 Decision matrix

Evidence types: **Spec** means the XBRL specifications require it. **SEC** means an EDGAR
rule or convention from SEC's documentation. **Ours** means our engineering choice.
**Assumption** means it still needs real filing evidence.

| Decision | Current status | Evidence | Recommendation | Required test | Migration impact |
|---|---|---|---|---|---|
| Duplicate classification (D18) | Resolved | Spec: OIM §6.1 to 6.3 (E33). SEC: guide 9.10 (E38). Ours: fail on inconsistent | 5.5 table unchanged; check all intervals at once | T-INTERVAL | None beyond 0003 as designed |
| Duplicate selection (D31) | Resolved | SEC: keep maximum `decimals` (9.10). Ours: document-order tie-break, own interval (proof in 5.5) | As stated | T-INTERVAL revision 9 rows, property test | `fact.value_low` and `value_high` CHECKs unchanged |
| Duplicate key (D30) | Resolved | Spec: XBRL 2.1 §4.10, OIM §6, Dimensions §3.2. SEC: 9.10, 6.5.7 | C10 | T-CTX C6, C10 | Unique (extraction, period, concept, dimension set, unit) unchanged |
| Precision and decimals (D24, V5 to V7) | Resolved | Spec: XBRL 2.1 §4.6.3, OIM §3.3. SEC: no `precision` (6.5.17) | Reject `precision`; require `decimals`; range [-30, 30] (Ours) | T-VALUE | CHECKs as in 5.4 |
| Excess digits (D25, V8) | Resolved | SEC: 6.5.37. Spec: Calculations 1.1 §5.3 | Reject | T-VALUE, T-INTERVAL | CHECK as in 5.4 |
| Value intervals and propagation (5.5, D27) | Resolved for round-to-nearest; the rounding mode is an operational assumption | Spec: Calculations 1.1 §5.2.3, §5.7 (E36). Assumption: filers round to nearest | Unchanged | T-INTERVAL, T-CALC | None |
| Non-decimal numerics: fractions (D38) | Approved 2026-12-18 with a clarification | SEC: no fractions in EDGAR. Ours: 5.6 | Reject the fact with a recorded reason; fail the extraction where unsafe (F2, F3) | T-REJECT | `fact_rejection` table; `rejected_count` and `is_complete` replace `skipped_count`; `calculation.ended_reason` adds `inputs_unverifiable`; the eligibility triggers read `fact_rejection` |
| Non-decimal numerics: float and double (D17) | Resolved: fail closed. Occurrence pending spike A | Spec: §1.4 counts them as numeric. Ours: V4 rejects their lexical forms | Fail | T-VALUE V4 | None |
| Numeric detection by `unitRef` (D17) | Resolved | Spec: XBRL 2.1 §4.6.2 | Keep | T-VALUE V0 | None |
| QName and namespace handling (D36, D7, D9) | D36 resolved; D7 and D9 provisional pending spike A | Spec: XML Schema QName, OIM §4. SEC: namespace patterns, 6.22.3. Assumption: which namespaces appear | C5; widened registry (4.1) | T-CTX C5, T-NS | `filing_namespace` unchanged; registry is code, versioned as `taxonomy_registry` |
| Explicit dimensions (D34, C3 to C6) | Resolved | Spec: Dimensions §3.1.4. SEC: no scenario, set-equal segments | C2 to C6 | T-CTX | None |
| Dimension defaults (D35) | Blocked on spike B | Spec: Dimensions §2.7.1.2, §3.1.4.1 | C7 once linkbases are parsed | T-CTX C7 | None (no column) |
| Typed dimensions (D19, D8) | D19 approved 2026-12-28: the fact is set aside (4.3); D8 undecided | SEC: standard typed axes only. Spec: Dimensions s-equal2 against OIM value equality (17.5) | Fail closed; OIM value equality when enabled | T-TYPED fail-closed | D41 |
| Typed columns in 0003 (D41) | Approved 2026-12-18 | Ours | Omit them; fail closed; keep the raw filing | T-TYPED, T-MIG | `dimension_set_member` loses 2 columns and 3 CHECKs; member columns NOT NULL |
| Unsupported context content (C1 to C4, C8, C11, C12) | Resolved, except C1 and C12 which are pending spike A | SEC rules plus Ours (fail closed) | 4.4 | T-CTX | None |
| Context and unit normalisation (D32, D37) | Resolved | Spec: §4.7.2, §4.8, §4.10, OIM §3.4. Ours: dates as filed | C8, C9 | T-CTX C8, C9 | `fiscal_period` instant convention unchanged; `fact.unit` regex CHECK must accept `*` and `/` |
| Company Facts against instances (D11, D43) | Provisional pending spike A | SEC: aggregate APIs restrict to non-custom taxonomies and the entire entity (E40). Assumption: no dimensional facts | Instances authoritative; Company Facts only as a cross-check | Spike A comparison; golden values | None (Company Facts is never a fact row) |
| Taxonomy and extension concepts (D21, D42) | D21 provisional; D42 provisional pending spike A | Ours. SEC: custom concept guidance (5.6.2, heading only) | `owner_key`; `ext.<cik10>` plus local name | T-REF; spike A declaration comparison | As in 4.1 |
| Authoritative instance (D3) | Blocked on spike A | Assumption: inline filings have an extracted `_htm.xml`. Nothing in the guide was found on this | Unchanged | Spike A filing indexes | None |
| Extractor split (D2) | Blocked on spike B | Spike B part 1 only | Unchanged | Spike B part 2 | None |
| Instance DTS entry (D40) | Provisional pending spike A | Spec: §4.2 needs at least one. Assumption: exactly one, local | C12 | T-CTX C12 | None |
| Restatements and point-in-time (5.5, D14, D16, D44) | Comparison rule resolved; mechanisms as in revision 8; D44 extends currentness to rejections (rule approved, representation needs approval) | Spec classes (OIM §6) applied across filings by our choice | Unchanged | T-STALE, T-HIST | None |
| Identity checks (D39) | Approved 2026-12-18 | Spec: Calculations 1.1 binds only aligned data points, nothing across periods or members. SEC: calculation inconsistencies do not affect validity | Interval overlap; configured axes only; review flags only | T-IDENT | None in 0003 (flags belong to coverage in 0004) |

### 17.3 Recommended design for migration 0003

Section 12.1 is unchanged except where a pending approval says otherwise:
- `fact`, `fact_extraction`, `xbrl_concept`, `filing_namespace`, `concept_label`,
  `dimension_set` (id 0 empty set) and the calculation tables, as in sections 4, 5 and 7.
- `fact.unit` CHECK: the canonical C9 form.
- **D41 (approved):** `dimension_set_member` without `typed_c14n` and `typed_sha256`, with
  member concept and owner NOT NULL, and without the three typed CHECKs.
- **D38 (approved):**
  - the new `fact_rejection` table (5.6);
  - `fact_extraction.rejected_count` with its deferred count trigger, and the generated
    `is_complete`, replacing `skipped_count`;
  - `calculation.ended_reason` adds `inputs_unverifiable`;
  - `calculation_input_eligible` and `restatement_dependents` read `fact_rejection`.

  The coverage side of 5.6 (the `needs_review` rule and `coverage_target_eligible`) lands
  in 0004 with `coverage`.
- **D44 (representation needs approval):**
  - in 0003, the `fact_rejection` coverage superkey and claim-key index, and the
    `fact_claim` view;
  - `as_of`, `calculation_input_eligible` and `restatement_dependents` over both claim
    kinds;
  - in 0004, `coverage.rejection_id` with its FK and CHECKs.
- Nothing in 4.4 adds a column. C1 to C12 are extractor rules that fail before any row is
  written.

### 17.4 Questions only spike A or spike B can answer

*2026-12-18:* the execution specification, with six companies (JPMorgan Chase added)
and observations O1 to O18, is `docs/spikes/spike-a-execution.md`.

Spike A, per 10-K and 10-Q instance of the five companies in the 16-quarter window:
1. Every namespace URI and prefix. Any outside the 4.1 allowlist? (D7, D9)
2. Count of `xbrldi:typedMember`, with axis and namespace. (D19, D8)
3. Count of `precision` attributes, `decimals` values outside [-30, 30], and facts with
   excess digits. All are expected to be 0. (D24, D25)
4. Count of float, double, fraction or non-xs:decimal lexical values. (D17, D38)
5. Context identifier schemes, and any dateTime or time-zone periods. (D33, D32)
6. Count of `schemaRef` and instance `linkbaseRef`, and where they point. (D40)
7. Duplicate groups: complete, consistent and inconsistent counts. Inconsistent is
   expected to be 0. (D18)
8. Extension local names that repeat across filings, with their type, period type and
   balance compared. (D42)
9. Company Facts against the instance: dimensional facts present or absent, extension
   concepts absent, values and `accn` equal. (D11, D43)
10. Filing index: which file is the instance for inline filings. (D3)

Spike B part 2:
1. Can edgartools, or our own reader, give the `dimension-default` arcs from the stored
   definition linkbases with zero network? (D35, D2)
2. Do the five companies' calculation linkbases use the 2003 or the 2023 summation-item
   arcrole? This is informational only, because D39 does not use them.

*2026-12-23, implemented offline, not decided:* our own reader gives the `dimension-default` arcs
with zero network use, and edgartools is not needed for it (D2, D35, answer 1, on synthetic
filings). C7 is enforced for the whole filing: one context that names a declared default makes
its taxonomy invalid, and the filing is refused. A filing whose definition linkbase is absent is unresolved, because its defaults are
unknown. Weights and arcroles of calculation linkbases are checked for conflicts and never used
for values (D39). Imports, includes and embedded linkbases are read; redefines and chameleon includes are refused as
unsupported. The states and the
table `taxonomy_resolution` (migration 0006) are described in `docs/validation.md`. Real filings
must confirm this before D2 and D35 are decided.

### 17.5 Disagreements and ambiguities in the sources

1. **Segment member order.** XBRL 2.1 S-Equal compares element content as a sequence, so
   order matters. Dimensions 1.0 (Example 23), OIM and SEC's "set-equal segment children"
   do not care about order. We follow the second group (C6). EDGAR forbids equivalent
   contexts, so this matters only for instances EDGAR would reject.
2. **Numeric V-Equal in XBRL 2.1 §4.10.** It says both "N significant figures" and "the
   lower of the decimals", and it rounds rather than using intervals. OIM, Calculations 1.1
   and SEC all use closed intervals. We use intervals.
3. **Typed member equality.** Dimensions 1.0 uses s-equal2 (structural, XPath 2.0). OIM uses
   the actual value in the base datatype. The revision 4 C14N rule matches neither. See 4.3
   and D8.
4. **Duplicates: allowed or an error.** OIM and XBRL 2.1 do not treat duplicates as an
   error. Calculations 1.1 raises an error only inside a binding calculation. SEC rejects
   inconsistent duplicates. We fail the extraction.
5. **XBRL 2.1 §4.6.3 nil sentence.** It is ambiguous whether "in which case" covers the nil
   clause. OIM §3.3 settles it: no `decimals` on nil.
6. **Calculations 1.1 §5.2 and §5.4.** §5.2 says the duplicate error MUST be raised; §5.4
   says the codes "should be used". It also gives no overlap rule for half-open truncation
   intervals. Neither affects us, because D27 assumes rounding.
7. **"XBRL Dimensions version 1.1"** in the EDGAR XBRL Guide, section 2. Only a 1.0
   Recommendation was read. Whether this is a typo or a different document is unresolved.
8. **The guide's wording in 9.10.** It says "V-Equal unitRef attributes" and defines
   V-Equal through "XBRL 2.1 section 1.4". The rule it then states is the interval rule. We
   follow the stated rule.
9. **Old EFM 6.5.5.** Not found in current SEC material. The secondary-source reading
   "segment children must be explicitMember" cannot be confirmed. Current SEC material
   permits standard typed dimensions.
10. **Company Facts and dimensions.** SEC says "Apply to the entire filing entity", not "no
    dimensions". The exclusion of segment facts is an inference until spike A.

### 17.6 Migration 0003 readiness matrix (2026-12-18, after D38 and D44)

"Blocks 0003" means the migration's schema or triggers cannot be written without the
decision. Extractor code that fills the tables (registry, context rules, linkbase reader)
does not block the migration, but it blocks the first real extraction and backfill.
"Approved" is used only for decisions the user or reviewer approved in words. Every
migration suite in section 14 must exist and fail first (TDD) before 0003 is implemented.

| ID | Decision | Current status | Evidence or open question | Blocks 0003? | Needs |
|---|---|---|---|---|---|
| D0 | Three-layer model | Approved | None | No (settled) | None |
| D1 | Composite FKs for copied fact columns | Provisional | E8, E9 | Yes | User approval; T-EXTR, T-REF |
| D2 | Extractor split | Spike B | Spike B part 1 only | No (extractor) | Spike B part 2 |
| D3 | Authoritative instance rule | Spike A | Nothing found in SEC's guide | No (extractor) | Spike A |
| D4 | Override semantics | Provisional | None | No (0004) | User approval; T-MAP |
| D5 | Historical coverage | Provisional | None | No (0004) | User approval; T-COV, T-HIST |
| D6 | No data-bearing downgrades | Approved | None | No (settled) | T-MIG |
| D7 | Unknown namespace fails; widened registry | Provisionally resolved pending spike A | E38 patterns; `cyd` | No (registry code) | Spike A; T-NS |
| D8 | Typed-member equality | Blocked on spike A, only if D19 is lifted | E34, E35 | No | Spike A |
| D9 | Release-year collapse | Provisionally resolved pending spike A | E38 (6.22.3) | No (registry code) | Spike A |
| D10 | Three migrations | Provisional | None | Yes (scope of 0003) | User approval; T-MIG |
| D11 | Instances authoritative; Company Facts a cross-check | Provisionally resolved pending spike A | E40 | No | Spike A |
| D12 | 8 core canonical concepts | Provisional | None | No (0004) | User approval; golden values |
| D13 | Retraction | Provisional | None | Yes (`ended_reason` values) | User approval; T-EXTR, T-STALE |
| D14 | Knowledge clock and change sets | Provisional; implemented and committed in 0002 | E13 to E16, E22 to E27; T-KNOW in 0002 | No (already in 0002) | User approval of the ADR status |
| D15 | No calculation-to-calculation inputs | Provisional | None | Yes (`calculation_input` shape) | User approval; T-CALC |
| D16 | Dependents closed in the same change set | Provisional | E22, E23 | Yes (triggers) | User approval; T-STALE |
| D17 | `unitRef` means numeric; xs:decimal grammar | Resolved by specification for `unitRef` (E32); float occurrence pending spike A | E32 | Yes (CHECKs); evidence complete | User sign-off; T-VALUE; spike A count |
| D18 | Interval rule and duplicates | Resolved by specification | E33, E36, E38 | Yes (CHECKs); evidence complete | User sign-off; T-INTERVAL |
| D19 | Typed members fail closed | Provisionally resolved pending spike A | E38 | No (fail-closed extractor rule; schema follows D41) | Spike A count |
| D20 | Triggers for cross-row rules | Provisional | E10, E22, E23 | Yes | User approval |
| D21 | Extension ownership (`owner_key`) | Provisional | E8 | Yes | User approval; T-REF |
| D22 | Build provenance | Provisional; implemented in 0002 | T-BUILD | No (already in 0002) | User approval of the ADR status |
| D23 | Empty dimension set id 0 | Provisional | E9 | Yes | User approval; T-EXTR |
| D24 | Reject `precision` | Resolved by SEC rule | E38 (6.5.17) | Yes (CHECK); evidence complete | User sign-off; T-VALUE |
| D25 | Reject excess digits; `decimals` in [-30, 30] | Resolved by SEC rule plus our limit | E38 (6.5.37) | Yes (CHECKs); evidence complete | User sign-off; T-VALUE |
| D26 | Signed build attestation deferred | Provisional (deferral) | None | No | User approval |
| D27 | Round to nearest | Operational assumption | Not knowable from filings | No | User acknowledgement |
| D28 | Run-start transaction | Preferred by the reviewer; implemented in 0002 | T-START | No | None |
| D29 | Owner-level immutability | Provisional; implemented in 0002 | T-IMMUT | No (pattern reused for the 0003 tables) | User approval of the ADR status |
| D30 | Duplicate key (C10) | Resolved by specification | E31, E33, E35, E38 | Yes (unique keys); evidence complete | User sign-off; T-CTX |
| D31 | Duplicate kept: maximum decimals, document order | Resolved (SEC convention plus the 5.5 proof) | E38 | No (extractor rule) | User sign-off; T-INTERVAL |
| D32 | Periods date-only, as filed | Resolved (fail-closed) | E29 | No (extractor rule) | User sign-off; T-CTX; spike A count |
| D33 | Entity check | Provisionally resolved pending spike A | E38 (scheme seen only in examples) | No | Spike A |
| D34 | No scenario; explicit members only | Resolved (SEC rules plus fail-closed) | E38, E35 | No (extractor rule) | User sign-off; T-CTX |
| D35 | Default members | Blocked on spike B | E35 | No (no column) | Spike B |
| D36 | QName resolution | Resolved by specification | E31, E34 | No (extractor rule) | User sign-off; T-CTX |
| D37 | Unit canonical form | Resolved by specification | E30, E34 | Yes (`fact.unit` CHECK) | User sign-off; T-CTX |
| D38 | Fractions: per-fact rejection, mechanism in 5.6 | **Approved 2026-12-18**, clarification and mechanism accepted | 5.6 | Yes (in the design) | T-REJECT 1 to 11 |
| D39 | Identity checks by interval overlap | **Approved 2026-12-18** | E36 | No (M1 checks after 0004) | T-IDENT |
| D40 | One local `schemaRef` | Provisionally resolved pending spike A | E28 | No (extractor) | Spike A |
| D41 | No typed columns in 0003 | **Approved 2026-12-18** | 4.3 | Yes (in the design) | T-TYPED |
| D42 | Extension concept identity across filings | Provisionally resolved pending spike A | None yet | No (registry code) | Spike A |
| D43 | Company Facts never a fact | Provisionally resolved pending spike A | E40 | No | Spike A |
| D44 | D38 temporal rule and representation | Rule **approved** (user requirement); representation requires approval | 5.6 | Yes (`fact_claim`, superkey, triggers) | User approval; T-REJECT 12 to 28 |

**By category.**
- **Approved by the user or reviewer:** D0, D6, D28, D38, D39, D41, and the D44 rule.
- **Resolved by specifications or SEC rules** (evidence complete, but formal sign-off is
  still needed, because the ADR marks every decision the user has not approved as
  provisional): D17 (`unitRef`), D18, D24, D25, D30, D31, D32, D34, D36, D37.
- **Awaiting real filing evidence (spike A):** D3, D7, D8, D9, D11, D17 (float occurrence),
  D19, D33, D40, D42, D43.
- **Awaiting spike B:** D2, D35.
- **Still requiring user approval:**
  - for 0003: D1, D10, D13, D15, D16, D20, D21, D23, and the D44 representation;
  - for 0004 and later: D4, D5, D12;
  - status only (already implemented in 0002): D14, D22, D29;
  - D26 (deferral) and D27 (acknowledgement).

**What blocks migration 0003 now.**
1. User approval of D1, D10, D13, D15, D16, D20, D21, D23 and the D44 representation.
2. User sign-off of the specification-resolved schema decisions D17, D18, D24, D25, D30
   and D37.
3. The 0003 suites written and failing first: T-VALUE, T-INTERVAL, T-TYPED, T-EXTR, T-REF,
   T-CALC, T-STALE (0003 part), T-REJECT (database cases), T-MIG.

No spike blocks the migration itself. Spikes A and B block the first real extraction.
