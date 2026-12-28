# Spike A: execution specification

Status, 2026-12-21 (collection scope amended 2026-12-23, section 4):

| Item | State |
|---|---|
| Runner | Implemented, offline only (section 10) |
| Offline runner verification | Passed, against a synthetic SEC (section 10) |
| SEC gateway verification | Passed (section 9) |
| Two-stage schedule | Approved 2026-12-21 (section 11). Both stages are implemented offline |
| Real-execution infrastructure | Implemented and tested offline (`real-execution.md`) |
| Real SEC execution | NVIDIA pilot only: one authorized run on 2026-12-24, 30 requests, 30 documents. The six companies: **not authorized** |
| Observations O1 to O18 | Collected for NVIDIA alone (O12 and O13 unresolved, O18 pending), **not reviewed**. Not collected for the six companies |

No SEC request has been made for the six-company plan below. This document refines
the spike A plan in `m1-spikes.md` and the questions in ADR 0001 section 17.4. The main
change is a sixth company, JPMorgan Chase, for bank reporting.

## 1. Preconditions (all must hold before the first request)

| # | Precondition | State on 2026-12-21 |
|---|---|---|
| P1 | `WI_SEC_USER_AGENT` names the real operator and contact, set by the user | **Not met.** `.env` still holds the placeholder, and `SecIdentity` refuses it |
| P2 | PostgreSQL is reachable: `SecLock` holds the cross-process SEC budget lock through a PostgreSQL advisory lock | Met. PostgreSQL 18.7 answers queries, and the lock tests pass against it |
| P3 | The SEC gateway verification passes in full, including the database tests and the image checks | Met (section 9), and repeated after the runner changed `collect/http.py`. Repeat it if the gateway code changes again |
| P4 | At least 20 GiB free on the volume that holds the document store and Docker's disk image | Met, with little to spare: 22 GiB free, 95% full, and it varies with macOS swap. Recheck just before the run |
| P5 | The user approves running the spike, by writing an authorization for its plan | Pending. None exists |
| P6 | A runner exists that makes the requests in section 4 and enforces its stop conditions (added 2026-12-21) | Met offline. The runner has a real mode over `open_sec_gateway`, refused without a valid authorization (`real-execution.md`) |

## 2. Companies and why

| Company | CIK | Covers | Calendar (PLAN 1.6) |
|---|---|---|---|
| NVIDIA | 0001045810 | Semiconductors; 52/53-week year | Late January, 52/53-week |
| Microsoft | 0000789019 | Cloud and software; July to June year | 30 June |
| Amazon | 0001018724 | Cloud, retail and advertising segments | 31 December |
| Oracle | 0001341439 | Cloud and software; June to May year | 31 May |
| Caterpillar | 0000018230 | Industrial; captive finance (Financial Products) | 31 December |
| JPMorgan Chase | 0000019617 | Bank archetype (PLAN 15.3, approved decision 1) | 31 December |

The CIKs are from `config/universe.yaml`.

## 3. Window and filings

- **Filings:** every 10-K, 10-Q, 10-K/A and 10-Q/A accepted in the 16 fiscal quarters
  ending with each company's latest periodic filing before the spike date. That is about
  4 annual and 12 quarterly reports per company, plus amendments.
- **Cutoff:** the spike date. Filings made on or after it are not used. The window is stage
  1's, and stage 2 does not move it (section 11).
- **Source of the list:** the submissions JSON (R1). Nothing is chosen by guessing a file
  name.

## 4. Requests

All requests go through `SecGateway` with `PoliteClient`, under `SecLock`, at the
project budget of 5 per second. Bytes go to `DocumentStore`. Each attempt appends one line
to a spike retrieval log (JSONL): URL, status, `sha256`, size, content type, time, and the
gateway ledger entry. The database tables for filings and retrievals are not written by
the spike. edgartools makes no request; it parses stored files only.

| Id | Endpoint | Scope | Requests (6 companies) |
|---|---|---|---|
| R1 | `https://data.sec.gov/submissions/CIK{cik10}.json`, plus the `filings.files` pages it lists, if the window reaches them | All six | 6 to 12 |
| R2 | `https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json` | All six | 6 |
| R3 | `https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/index.json` | Every filing in the window | about 100 |
| R4 | The instance file chosen from R3 (O1), in the same directory | Every filing | about 100 |
| R5 | The extension schemas (`*.xsd`) from R3 | Every filing | about 100 |
| R6 | The definition linkbase (`*_def.xml`), and any other linkbase the filing's schemas need for facts | Every filing | about 100 |
| R6 | The `_cal`, `_lab` and `_pre` linkbases and `FilingSummary.xml` | The latest 10-K and latest 10-Q per company | 48 |

About 466 requests for 100 filings, so about 95 seconds at 5 per second, plus pauses.

**The definition linkbases (amended 2026-12-23).** The first plan asked for linkbases only for
the 12 latest reports. Ingestion refuses the facts of a filing whose dimension defaults are
unknown (C7), so about 12 of 100 filings could have been used.

- **What a filing needs** is one rule, `extract/linkbase_needs.py`, used both by this plan and
  by ingestion: each linkbase its schemas reference as definitions, or without saying what it
  holds. Labels, presentation, calculations and references describe facts and change none. A
  filing without them is used and marked `partial`.
- **Not every filing needs the same.** One may hold its definitions inside its schema and need no
  linkbase; one may name them unusually, or give no roles and need all four. So a listed
  `*_def.xml` is requested by name, and whatever else the schemas show is added after they are
  read. What cannot be requested is a gap, never left out silently: a needed file missing from
  the listing (`needed_linkbase_not_listed`), one of the filing's own files named by a URL
  (`needed_linkbase_by_url`), or a reference that leads nowhere (`linkbase_reference_invalid`).
  Ingestion refuses the facts in all three cases.
- **Standard taxonomies are never requested.** A schema refers to them by URL; a person supplies
  them (`docs/validation.md`, section 2).
- **All listings come first, then all schemas**, one company at a time, then the rest. What each
  company's schemas ask for is planned at once and checked against the limit before the next
  download. So the whole plan is known before the large files are asked for.

**The budget** (`spike_a/budget.py`, shown by `wi spike-a plan` and `dry-run`):

| Part | Attempts |
|---|---|
| Lists and Company Facts, with 6 older submissions pages | 18 |
| Four documents for each of 100 filings | 400 |
| The rest for the 12 latest reports | 48 |
| Stage 2, at most | 10 |
| **Left for retries and redirects** | **124 of 600** |

- Without any retry, 131 filings fit. The window is expected to hold about 100.
- With a quarter of all requests repeated once, the synthetic run needs 563 attempts.
- If real schemas gave no roles at all, every filing would need all four linkbases, about 250
  requests more, and the plan would not fit. The run then stops while it reads the schemas, before
  any large file (after 175 attempts in the synthetic run). The stop closes the campaign.
- If a plan does not fit, reduce it in this order, which loses the least: the labels,
  presentation and `FilingSummary.xml` of the latest reports (36, read by no observation); their
  calculation linkbases (12, O14); then quarters of history. Never the limit, and never the
  definition linkbases. Each reduction is a new plan and needs a new authorization.

**What is proved about the budget, and what is estimated (2026-12-23, runner 6).**

| Number | Kind | What it is |
|---|---|---|
| The table above; `wi spike-a plan` | Estimate | Ordinary filings are assumed. It stops nothing |
| At least (`least`) | Proved | The attempts made, and one for each planned request that has no answer yet. An unread schema adds nothing to it |
| At most (`most`) | Proved, without repeats | `least`, and every `.xml` file that the filings with an unread schema list and the plan does not have yet. A schema can ask for no other file: a reference to one is a gap (`needed_linkbase_not_xml`). Without a filing list or a listing there is no such number |
| Exact | Proved, without repeats | Both are equal once every schema is read |
| Retries and redirects | Not knowable | One request may take 20 attempts (five tries, three redirects each). So no plan is certain to finish. What `most` leaves of the limit is all there is for them, and for stage 2 (at most 10, not set aside) |
| 600 | Absolute | Checked before every attempt, in the run and in the ledger, whatever the other numbers say |

- **Only `least` stops a run**, when it exceeds what run and campaign allow (`request_budget`).
  So no campaign that could still fit is closed. If `most` exceeds the limit, the run says "not
  certain to fit" and reads on.
- **When they are known.** `least` and `most` after all listings (about 118 attempts for 100
  filings), then after each company's schemas; exact after about 218. In the synthetic run: 448 to
  788 after 110 attempts, at most 560 (so it fits) after 175, and exactly 451 after 207. For 100
  ordinary filings: 466 to about 820, then 466.
- **An unread schema is unknown, never without needs.** It may be missing for a failed download, a
  malformed file or an interruption. If SEC does not have a schema, the plan cannot grow by it, and
  the filing shows as incomplete.
- They are in the journal (event `bounds`), and shown by `inspect`, `dependencies`, `summary.json`,
  `dependencies.json` and `report.md`.

**Why no estimate stops a run.** Runner 5 looked at two or three filings per company first and
stopped if the plan could not fit by these. It could close a campaign that would have fitted. Two
alternatives were weighed:
- *A pause a person may resume, on the estimate.* It would weaken no safeguard, but it saves at
  most about 160 small requests (half a minute), in a campaign that has 600 of its own, and asks a
  person to decide on a guess that the next minute would replace by a fact.
- *Proof only* (chosen). The cost of being sure is the listings and schemas, about 210 attempts.

**How a run ends** is said in one line by `inspect`, `dependencies`, `summary.json` (`result`,
`verdict`) and `report.md`:

| Result | Means | What may use it |
|---|---|---|
| `COMPLETE` | Every planned request was answered. A document SEC does not have is a gap of its filing, listed | The bridge, stage 2 |
| `UNFINISHED` | Interrupted, failed downloads, or a stop whose cause can go away. It can be resumed | Nothing yet |
| `CLOSED INCOMPLETE` | The limit, a 403, or another stop that needs a person. It can never be resumed. It says how many planned requests have an answer, how many have none, and whether the plan was known in full | Nothing. The bridge and stage 2 refuse it, and its campaign takes no second primary run |

**Looking at the dependencies.** `wi spike-a dependencies RUN [--json]` sends nothing and changes
nothing. It works on a stopped or interrupted run too. For each filing it says what the schemas
refer to, with or without a role, embedded linkbases, repeated references, and:

| Shown | Means | What helps |
|---|---|---|
| `not listed` | The filing's directory does not have it: genuinely missing | Nothing to collect. The facts stay unresolved |
| `missing` | SEC answered that it does not exist | As above |
| `planned, not requested yet`, `failed`, `listing not collected` | The run did not get there | Resume, if the run may |
| `invalid` | It arrived and is malformed, or of another kind | Look at the stored bytes; a resume asks again |
| `named by a URL` | Needed, and a file of this filing, but the resolution matches names exactly | A code change, reviewed |
| `unsupported` | A construct the resolution refuses with every document at hand: a redefine, an include without a namespace, a malformed or contradictory schema | A code change, reviewed. Not more collecting |
| standard documents | Named by the schemas, never requested | A person supplies them |

**Stop conditions:**
- a plan that is certain not to fit the limit: stop;
- any 403: the shared 600 s pause starts, and the spike stops and reports. Wait 10 minutes
  before starting it again: a new process does not know of the pause (section 9);
- any refusal by the gateway: stop;
- more than 600 requests in the campaign, both stages together: stop;
- a file larger than 200 MB: stop.

The runner adds, on the cautious side:
- free disk space below 20 GiB, before or during the run: stop;
- a 429 that lasts through all five attempts: stop;
- three failed downloads in a row: stop;
- a redirect to any other path, or to a host other than SEC's two: stop.

The spike never retries outside the gateway.

## 5. Observations

Each row is answered for each company. "All filings" means every 10-K and 10-Q in the
window. Expected values are what the ADR assumes; the spike records what is actually
there.

| Id | Filing | Source | Data | ADR | Question | Expected output | Effect on the design |
|---|---|---|---|---|---|---|---|
| O1 | All filings | R3 | Directory listing: file names, types | D3 | Which file is the instance? Is there exactly one `*_htm.xml` for inline filings, or one `EX-101.INS`? | One row per filing: candidates, chosen file | Confirms or changes the authoritative-instance rule. Several candidates means a new rule before extraction |
| O2 | All filings | R4 | Root namespace declarations | D7, D9 | Which namespace URIs and prefixes appear? Any outside the widened registry (ADR 4.1)? | Distinct URIs per company, with the release year | Final registry allowlist and patterns |
| O3 | All filings | R4 | `xbrldi:typedMember` | D19, D8 | Do typed members occur? Which axes and namespaces? | Count per filing; axis list | 0: typed support stays off. Any: fixtures under `tests/fixtures/xbrl/sec/`, and D8 work starts |
| O4 | All filings | R4 | `precision`, `decimals`, values | D24, D25 | Any `precision`? `decimals` outside [-30, 30]? Excess digits? | Counts (expected 0, since EDGAR rejects the first and the last) | Non-zero means a rule is revisited before extraction |
| O5 | All filings | R4 | Lexical values; fraction items | D17, D38 | Float lexical forms (`E`, `INF`, `NaN`)? Fractions? | Counts (expected 0) | Shows whether the D38 and D44 machinery can be reached at all |
| O6 | All filings | R4 | `xbrli:identifier`, periods | D33, D32 | Identifier scheme strings; any dateTime or time-zone period; any `forever` | Distinct schemes; counts | Confirms C1 and C8 |
| O7 | All filings | R4 | `link:schemaRef`, `link:linkbaseRef` | D40 | How many, and where do they point? | Counts and hrefs | Confirms C12 |
| O8 | All filings | R4 | Duplicate groups (C10 key) | D18, D30, D31 | Complete, consistent and inconsistent counts | Counts (inconsistent expected 0) | Inconsistent above 0 means extractions would fail: investigate before the backfill |
| O9 | All filings | R4 | Scenario, non-dimensional segment content, repeated axes, tuples, divide units | D34, D37 | Do any C2 to C4, C9 or C11 cases occur? | Counts (expected 0) | Non-zero means a rule is revisited |
| O10 | All filings | R5 | Extension element declarations | D42 | Do extension local names repeat across a company's filings, with the same type, period type and balance? | Per company: names repeated, names whose declaration changed | Changed declarations mean D42 needs a per-filing concept identity |
| O11 | All filings | R4 plus R2 | Facts against Company Facts | D11, D43 | For each standard, undimensioned instance fact, is it in Company Facts with the same value, unit, dates and accession? Are dimensional facts and extension concepts absent? | Present, absent or different counts, with examples | Confirms or changes D11 and D43. Dimensional facts in Company Facts would contradict the inference in E40 |
| O12 | 10-Ks, and 10-Qs for quarter ends | R4 | dei focus facts; annual and quarterly duration contexts | Resolver, PLAN 1.6 | Can a `FiscalCalendar` be built from evidence for each company? Does `year_end_signature` match `expected_fiscal_year_ends.yaml`? Where is NVIDIA's 53rd week? | One calendar per company; a fixture comparison with no mismatches expected | A mismatch is reported to a person, never corrected. Defines the calendar builder's inputs |
| O13 | Latest 10-K and 10-Q | R6 `_def` | `dimension-default` arcs | D35, D2 | Can the defaults be read from stored files with zero network (spike B part 2)? | Default map per axis used in the instances | Unblocks C7; settles D2 |
| O14 | Latest 10-K and 10-Q | R6 `_cal` | Calculation arcroles | D39 (informational) | 2003 or 2023 summation-item arcrole? | Arcrole per filing | None in M1 (D39 does not use filer calculations) |
| O15 | JPMorgan Chase, all filings | R4 | Income statement concepts | D12 (bank metric family) | Which concepts carry revenue, net interest income, noninterest revenue and provision for credit losses? Any extensions? | Concept list with periods | The bank archetype's concept map (0004) |
| O16 | Caterpillar, all filings | R4 | Axes and members on consolidated statements | PLAN 15.3 (approved decision 5), D23 | Are consolidated totals undimensioned (set 0)? How are Machinery, Energy & Transportation and Financial Products separated (axis and members)? | Axis and member list; set-0 facts for the core concepts | Confirms "consolidated plus a captive-finance flag" can be read without guessing |
| O17 | All filings | R1 | `acceptanceDateTime`, form, `reportDate` | D44 | Do any filings for the same period have filed_at order different from period order (amendments)? | Amendments in the window, with their acceptance times | Real cases for the T-REJECT and T-HIST timelines |
| O18 | NVIDIA, all filings. **Pending in stage 1**, answered by stage 2 (section 11) | R4 | Quarter contexts | Resolver | Which quarter has 14 weeks in a 53-week year? | The quarter, per year | Confirms explicit quarter ends are needed (not derivable) |

## 6. Outputs

- `dependencies.json` in each primary run's outputs: per filing, its instance, its schemas, each
  linkbase its facts need and whether it was collected, the standard documents its schemas
  import, and constructs that are not supported (section 4). The summary counts the filings that
  have everything that can be collected; some of these may still hold unsupported constructs.
- `docs/spikes/results/spike-a-<date>.md`: one table per observation and company. It holds
  counts, accession numbers and short identifiers only. No filing text is copied beyond
  element names.
- Raw bytes stay in the document store, outside the repository.
- The JSONL retrieval log stays with the document store.
- Fixtures: only the excerpts that O3, O8 or O9 show to be needed are added, following
  `backend/tests/fixtures/xbrl/README.md` (`provenance: sec`).
- Each answered question is copied into ADR 0001 as evidence (E41 onward), and the decision
  statuses in section 17.6 are updated.

## 7. Outstanding decisions and the evidence that resolves them

| Decision | Resolved by | Still needs after the spike |
|---|---|---|
| D3 authoritative instance | O1 | A new rule if O1 finds several candidates |
| D7, D9 namespaces | O2 | User sign-off |
| D8, D19 typed members | O3 | Above 0 in all five NVIDIA reports (2026-12-24). D19 now sets the fact aside instead of failing the filing, and the first real fixture exists. D8 still waits |
| D11, D43 Company Facts | O11 | User sign-off |
| D17 float occurrence | O5 | None |
| D24, D25 | O4 (confirmation) | User sign-off (already specification-resolved) |
| D32, D33 | O6 | User sign-off |
| D34, D37 | O9 (confirmation) | User sign-off |
| D35, D2 | O13 (spike B part 2) | Linkbase reader design |
| D40 | O7 | User sign-off |
| D42 | O10 | User sign-off |
| D12 (bank) | O15 | User approval (0004) |
| D44 | O5, O17 (incidence only) | User approval of the representation (not evidence-dependent) |

Not resolvable by spike A: the approvals D1, D10, D13, D15, D16, D20, D21 and D23, and the
D44 representation (ADR 17.6).

## 8. Offline extractor readiness (assessed 2026-12-18)

**Reusable now:**
- `extract/periods.py`: resolves context dates to fiscal periods (C8 dates), and gives the
  discrete-quarter plan.
- `extract/intervals.py`: 5.5 intervals and differences.
- `document_store.py`: the instance bytes the extractor reads.
- The SEC gateway and `PoliteClient`, for collection.
- The fixture manifest: a ready table of expected outcomes for a parametrised extractor
  test.
- `tests/fiscal_expectations.py`: the calendar check.

**Where direct instance parsing belongs.** In `extract/instance.py`, a pure module with
two stages:
1. **Read.** The standard library's ElementTree on the stored bytes, with any DOCTYPE
   refused before parsing. Namespace bindings are tracked per element, so every QName is
   resolved in its own scope (C5). It produces a raw model and changes nothing:
   - each context: entity scheme and identifier, the period's lexical dates, each segment
     member as an expanded-name pair with its document order, plus flags for scenario and
     non-dimensional segment content;
   - each unit: numerator and denominator measures as expanded names;
   - each fact: concept expanded name, `contextRef`, `unitRef`, lexical value, `decimals`
     and `precision` lexical forms (or absent), the nil flag, the fraction flag with
     numerator and denominator lexical forms, the inside-a-tuple flag, and document order.
2. **Normalise and validate.** A second pure step applies C1 to C12, V0 to V9, the 5.5
   duplicate rule and F1 to F3. It returns an in-memory `ExtractionResult`:
   - `status`;
   - normalised facts, keeping their lexical forms and duplicate counts;
   - rejections, each with key and reason;
   - the counts (`fact`, `nil`, `duplicate`, `rejected`);
   - or a failure with its ADR code.

Persisting the result is a separate repository layer that waits for the 0003 approvals.
Because the result is plain data, it does not assume the D44 `fact_claim` view or any other
unapproved schema. A rejection is just a record with its key, whatever table it lands in.

edgartools is not used for facts, because its facts table enforces none of the rules
(`m1-spikes.md`, part 1, item 7). It stays the candidate for linkbases and labels (D2).

**Must be built before extraction:**
1. the raw instance reader (stage 1). *Implemented 2026-12-21 in
   `backend/src/weekly_intel/extract/instance.py`, with tests in
   `tests/unit/test_instance.py`. It uses expat, refuses any DOCTYPE, caps size, depth
   and element count, and resolves QNames per element scope. It keeps every raw
   value, and makes no XBRL decision. A synthetic 13.7 MB instance with 150,000 facts
   reads in 1.5 s, at 260 MB peak memory.*
2. the namespace registry with the widened patterns (D7 provisional);
3. the C, V and F rules (stage 2), driven by the fixture manifest. *Framework implemented
   2026-12-21 in `backend/src/weekly_intel/extract/normalize.py`:*
   - *every rule is checked and reported as a finding with its ADR code and decision;*
   - *actions apply only for approved decisions (default: D38), and every other finding
     leaves its fact `unresolved`;*
   - *it builds canonical keys, classifies duplicates (OIM 6), and keeps every fact;*
   - *C7 (spike B) and the D7/D9 registry (spike A) are reported as pending checks;*
   - *audit, 2026-12-21: production eligibility is now separate from `outcome`. It needs
     every governing decision approved and no pending check. Content the reader keeps
     but no rule interprets (stray text, unknown elements, empty tuples, footnotes,
     instance linkbaseRefs) is now a finding or a pending check. D31 chooses only
     among members that pass every other check. Entity, CIK and period lexical
     handling were corrected.*
4. a duplicate-group consistency helper on `intervals.Reported`: the check is max(low) <=
   min(high), plus "same decimals means the same value". *Done: `normalize.classify_duplicates`.*
5. a calendar builder from 10-K and 10-Q evidence (O12 defines its inputs);
6. a linkbase reader for dimension defaults (C7; D2 and D35 after spike B). *Offline readers
   implemented 2026-12-21:*
   - *`extract/schema.py` for schemas, `extract/linkbase.py` for linkbases, relationships,
     locator resolution through supplied schemas only, and cycle detection;*
   - *`extract/dimension_defaults.py` collects all dimension-default evidence and
     observations. It chooses no default;*
   - *all three share the secure parser in `extract/xmlsafe.py`;*
   - *`extract/taxonomy_set.py` assembles a set from explicitly supplied documents. It follows
     imports, includes, schema linkbaseRefs, role refs and locators. It resolves
     substitution-group and type chains, and reports missing, mismatched, ambiguous and
     cyclic cases as findings. It never fetches or substitutes a document;*
   - *C7/D35, D7/D9 and the item-type check (D2) stay unresolved (`TAXONOMY_CHECKS`) until
     the spikes supply real files.*

**Integration boundary (implemented 2026-12-21; evidence only).**
- Raw XML becomes `RawInstance`, then `NormalizationResult`. Neither reads the taxonomy, and the
  normaliser's behaviour does not depend on it.
- Local schemas and linkbases become `TaxonomySet`.
- `extract/taxonomy_check.py` combines them per fact, as observations:
  - the concept's declaration, item or tuple use, abstract, and period type against the context;
  - the numeric type against `unitRef`, axes and members, and what it could not check.
  It never changes a disposition, outcome or eligibility. What an observation should do to
  a fact is not decided.
- `extract/completeness.py` gives every stage a state: `done`, `failed`, `incomplete`,
  `unresolved` or `not_performed`. A missing result is `not_performed`, never `done`. A
  result for another document or taxonomy set is `failed`. The semantic checks (C7/D35,
  D7/D9, D2) are always `not_performed` today, so no extraction is production-eligible.
- Results are tied together by the instance SHA-256 and the taxonomy set's fingerprint.

**Measured on synthetic input** (MacBook, Python 3.14, one process, 2026-12-21; not SEC data):

| Step | Input | Time |
|---|---|---|
| Read an instance | 11.2 MB, 150,000 facts | 1.7 s |
| Normalise it | 75,000 duplicate pairs | 1.4 s |
| Build a taxonomy set and resolve its concepts | 15,001 declarations | 0.6 s and 0.05 s |
| Compare every fact with the taxonomy | 150,000 facts | 0.2 s |
| Read a linkbase, expand and resolve it | 15,000 locators, 60,000 arcs | 1.7 s, 0.2 s and 0.1 s |
| Find relationship cycles | 60,000 arcs | 0.1 s |
| Build a set of schemas sharing one import | 3,000 schemas | 0.3 s |

Peak memory for all of them in one process: 686 MB.

**Standards questions found while hardening (open):**
- Are `http://` and `https://` locations of the same taxonomy file one document in SEC filings?
  They are kept as two; identical bytes are flagged (`identical_documents`).
- Do SEC taxonomies use embedded linkbases, `xs:redefine` or chameleon includes? Embedded
  linkbases are read since 2026-12-23; the other two are still blocking findings.
- Does a cycle that exists only through `xbrldt:targetRole` matter? It is reported apart.

**Depends on unresolved decisions:**
- persistence (0003 approvals);
- C7 (spike B);
- typed members (since 2026-12-28 D19 sets the fact aside and reads the rest);
- the registry's final allowlist (spike A, O2);
- the instance choice (D3, O1);
- where period kind `other` goes, for instants off the quarter boundaries (0003 design,
  provisional).

## 9. SEC gateway verification (completed 2026-12-21)

No SEC request was made. Everything below ran offline, or against the local PostgreSQL.

**Infrastructure recovery.** Docker Desktop was not running. It was started; nothing was
deleted, pruned or recreated. PostgreSQL 18.7 came back on its original volume
(`weekly-intel_pgdata`, created 2026-12-15). It had not been shut down cleanly, and its
automatic crash recovery completed. The development database is at migration 0001 with no
rows in its application tables; it was not upgraded.

**Code review.** The gateway code and its tests were read against PLAN 3.2, and each
suspected gap was demonstrated before any change. Four defects were fixed, each with a test
that failed first:

| Defect | Effect | Fix |
|---|---|---|
| Each gateway built its own budget | Closing and reopening a gateway forgot a 403 or 429 pause and the 200 ms spacing | One budget for every gateway in the process |
| A proxy or mount given to an edgartools client | httpx2 sends through it instead of the gate: no budget, lock check or ledger entry | Refused (`GateBypassError`). A proxy from `edgar.configure_http` or `HTTPS_PROXY` goes under the gate and still works |
| A forked child passed the lock check | Two processes could send under one lock | The lock belongs to the process that acquired it |
| Unusable identities were accepted | `.example`, `.invalid`, `.localhost`, `example.com.` and unprintable or non-ASCII values | Refused. `.test` stays allowed, for the tests |

Nothing in the project used a client-level proxy or forked, so those two were latent.
Breaking 22 safeguards one at a time first left 4 breaks unnoticed. Tests were added, and
all 22 are now detected. Another test fails if any module outside `collect/http.py`,
`collect/sec.py` and `collect/edgar_setup.py` uses an HTTP client or imports edgartools.

**Results on the final code:**

| Check | Python 3.14.8 | Python 3.12.15 |
|---|---|---|
| Database tests | 217 passed | 217 passed |
| Other tests | 670 passed | 670 passed |
| Strict Pyright | clean | clean |

Ruff, the format check and `git diff --check` are clean. The image
`weekly-intel-backend:sec-check` (Python 3.14.11) was built from the working tree. Its
Python source is identical to `backend/src`, and `deploy/verify-edgar.sh`,
`deploy/verify-image.sh` and CI's import and configuration check pass on it. It is a dirty,
local build, so it is not production-eligible.

**Known limits (open):**
- **A pause is not shared between processes.** A process started after another one ended does
  not know of its 403 or 429. Until that is decided, wait 10 minutes after any 403 before
  starting anything that opens the gateway.
- **An unresponsive database can hang a request.** If PostgreSQL keeps the connection open but
  stops answering, the lock check waits without a time limit. Nothing is sent meanwhile.
- **`Retry-After: 0`, or a date in the past, causes no pause** beyond the 200 ms spacing. This
  is the tested behaviour.
- **The three-redirect cap covers the project's client only.** edgartools' client keeps
  httpx2's default of 20. Every hop still passes the gate.
- **CI runs on `main`, but the local branch is `master`** and there is no remote, so the
  workflow itself has never run.

**Earlier run, 2026-12-18 (inconclusive).** The host's data volume filled up on 2026-12-17
at 20:09Z, and Docker's VM stopped at 21:49:44Z. The backend process kept accepting
connections on port 55432 with nothing behind it, so every database test waited and errored,
and the image build stalled. What filled the volume is not known. The Mac was later
restarted and that run's output is lost.

## 10. The runner (implemented 2026-12-21, offline only)

Code: `backend/src/weekly_intel/spike_a/`. It is tested against a synthetic SEC
(`mock_sec.py`) placed behind the real gateway code, so identity, host, rate, pause, retry
and redirect rules are the ones real traffic would meet. **Nothing it has produced is
evidence about SEC filings.**

| Module | Does |
|---|---|
| `scope.py` | The approved companies, forms and limits. A scope may be narrower, never wider |
| `pilot.py` | The scopes a run can be asked for by name: the six companies, the smaller NVIDIA pilot, and the five companies beside NVIDIA |
| `plan.py`, `walk.py` | The requests, derived only from downloaded documents. A dry run uses the same walk |
| `budget.py`, `dependencies.py` | What a plan costs; what each filing needs and what is held |
| `fetch.py` | One request to one verified document, under every stop condition |
| `journal.py`, `stops.py` | The run manifest, the states, and what may resume |
| `validate.py` | Whether a complete response is the document asked for |
| `observe.py` | O1 to O18, using the readers in `extract/` |
| `assess.py` | How complete the evidence is per observation, in one run and over both stages |
| `report.py`, `runner.py`, `cli.py` | Outputs, sessions, and `wi spike-a` |

**Commands** (from the repository root):
- `wi spike-a plan`: the scope and limits;
- `wi spike-a dry-run --mock [--list]`: every request a run would make, sending none;
- `wi spike-a run --mock`: a run against the synthetic SEC. Without `--mock` it refuses;
- `wi spike-a supplement RUN --mock`: stage 2 for a completed run (section 11);
- `wi spike-a inspect [RUN]`, `resume RUN`, `report RUN`;
- `wi spike-a dependencies RUN [--json]`: what each filing needs and what is held (section 4).

**States.** `planned`, then `running`, then one of `completed`, `stopped`, `failed` (some
downloads failed) or `interrupted`. A run whose process died shows as `interrupted`.
- May resume: `interrupted`, `failed`, and stops for disk space, a refusal by the gateway,
  a lasting 429 or repeated failures.
- May not: `completed`, any 403, the request limit (reached, or certain to be), the file limit, a
  redirect out of scope, a damaged stored document, or a plan that no longer matches. These
  need a person.

**Requests.** Each attempt is written to the manifest before it is sent, redirects and
retries included. So a crash can make the count too high, never too low. If the plan known
so far cannot fit in 600, the run stops before spending more.

**Downloads.** The size limit applies to the bytes of every response as they arrive, and to
the decompressed document. A document gets its place in the store only when all of it has
arrived, and counts as downloaded only after its reader accepted it. On resume every stored
document is checked against its SHA-256 before it is reused.

**The manifest** is a local, append-only journal with chained hashes, because section 4 says
the spike does not write the database tables. It shows damage and careless edits. It is not
a signature: someone who can write the files can also recompute the hashes.

**Offline verification.** The synthetic run makes 451 requests for 97 filings (364 before the
amendment of 2026-12-23) and produces all 18 observations. 25 random schedules of faults,
interrupts and resumes kept every limit. Each safeguard was disabled on its own, last on
2026-12-23 against runner 6: `real-execution.md`, section 9.

**Limits of the runner:**
- *Superseded 2026-12-21:* the 600 requests were counted per run. They are now counted
  per campaign, over stage 1 and stage 2 together, in the SEC ledger (`real-execution.md`).
- A new primary run downloads again. It must open a new campaign.
- An invalid page answered with status 200 is stored as it came. Only a 403 page has our
  identity removed, so another page that repeats it would be kept, in the local store only.
- If the process dies between receiving a 403 and recording it, the attempt shows no answer
  and the run could be resumed.

**What building it showed about this specification:**
- **O1:** `index.json` gives file names, not document types, so `EX-101.INS` cannot be read
  from it. Without a `*_htm.xml`, the runner accepts only a single remaining `.xml` file.
- **R1:** the older submissions pages depend on how much a company files. JPMorgan Chase
  may need more pages than the 6 to 12 requests estimated in section 4.
- **O18:** if NVIDIA's year ends on the last Sunday in January, the only 53-week year near
  the window is fiscal 2027, which ends on 2027-01-31. A run before that 10-K is filed cannot
  see the whole year. This is calendar arithmetic, not read from a filing. It led to the two
  stages of section 11.
- **O12:** when the window opens with NVIDIA's 10-K, that year's 10-Qs are older than the
  window, so its quarter ends stay unresolved.

**To make a real run possible:** item 2 of the earlier list, the real mode over
`open_sec_gateway` behind an authorization, was done on 2026-12-21, and the 600 requests
are now counted per campaign (`real-execution.md`). Still open: the user's contact (P1) and
authorization (P5).

## 11. Two stages (approved 2026-12-21)

**Decision.** Spike A does not wait for NVIDIA's 53-week year.
- **Stage 1** runs the approved scope for all six companies, with the latest filings available
  at its cutoff. O18 stays pending.
- **Stage 2** is a small supplemental run for NVIDIA. It starts once the fiscal 2027 10-K is
  in EDGAR, and answers O18.

The companies, the 16-quarter window and every stop condition stay as they were. Neither
stage has been run against SEC.

**What is expected, and what is evidence.** NVIDIA's fiscal 2027 is expected to end on
2027-01-31. That date is calendar arithmetic, and nothing in the code decides anything with
it. When the 10-K will be filed is not known, and no date is assumed.

### Stage 1

It is an ordinary primary run (`wi spike-a run`). A run that completed has not thereby
answered anything, so each observation has its own state:

| State | Means |
|---|---|
| `complete` | Every applicable company and filing gave an answer |
| `partial` | Some did not, or the run or its window has a gap |
| `pending` | The source that would answer does not exist yet |
| `unresolved` | The evidence is there, or was looked for, and does not answer |

Complete evidence is not an approved decision: D2, D7, D9, D35, C7 and the others stay
unresolved in every report.

O18 is `pending` until NVIDIA's original fiscal 2027 10-K is among the filings. A 14-week
quarter seen in a 10-Q is recorded, but does not answer. Neither does an amendment.

### Stage 2

**Trigger.** The 10-K is in EDGAR's filing list for NVIDIA. Stage 2 looks there first. If the
filing is not listed, that is the whole result: one request (more if the list has older
pages), a recorded gap, and O18 still pending. A later attempt is a new run.

**Which filing.** An original 10-K, filed on or after stage 1's cutoff and before stage 2's,
for a period that ends between 22 and 31 January 2027. With none, or with several, nothing is
collected and the gap says why.

**What it downloads.** The listing and the instance (R3 and R4) of that 10-K, and of any 10-Q
of the same fiscal year that stage 1 does not have. Nothing else, and no other company.
Stage 1's NVIDIA documents are reused after each is checked against its SHA-256.

**When O18 is answered.** The filing itself must say it is a 10-K for fiscal 2027 with the
listed period end. Its annual period must have 53 weeks, and the filed quarter ends must
form a valid week-based year. Otherwise O18 is `unresolved`, with the reason.

**How the runs are linked.** Stage 2 records stage 1's run id, and the number and hash of the
event that completed it. The hash covers everything before that event, so another history of
stage 1 breaks the link, and stage 2 then refuses to resume or report. Stage 2 is refused:
- unless stage 1 is a completed primary run that includes NVIDIA and lacks the filing;
- while another stage 2 for it can be resumed, or once one has collected the filings;
- if its cutoff is not after stage 1's, or is in the future.

### Keeping the two apart in time

| Date | Where it comes from |
|---|---|
| Research-window cutoff | Stage 1's `as_of`. Never moved |
| Stage 1 started and ended | Stage 1's journal |
| Latest filing in stage 1 | The filings in its window, overall and for NVIDIA |
| Fiscal year end, expected | An expectation, labelled as one |
| Fiscal year end, listed and in the filing | EDGAR's list, and the 10-K itself, shown separately |
| 10-K filed and accepted | EDGAR's list |
| Stage 2 started and ended | Stage 2's journal |
| Combined evidence cutoff | Stage 2's `as_of` |

- Stage 2 never writes into stage 1. A report of stage 1 uses stage 1's documents alone, so it
  shows what was known then, however late it is written.
- The combined assessment (`combined.json`, `combined.md`) is part of stage 2's outputs. It
  shows both states side by side, and whether stage 1's observations still reproduce exactly.
- If new filings change a fiscal year that stage 1 had built, that is listed as a correction
  with both versions. Filings that EDGAR now lists differently are reported too.

**Offline verification.** With synthetic filings, stage 2 makes 3 requests, and O18 is the only
observation whose state changes. 31 more safeguards were disabled one at a time, and the
tests caught every one.

**A second stage 2 (decided 2026-12-21, hardening).** Supported, in this form only, and it
is what "a later attempt is a new run" means:
- It starts only when no earlier stage 2 for the same stage 1 can be resumed and none
  collected the filing, and its cutoff is not earlier than any earlier stage 2's. A refused
  start sends nothing and creates no run.
- It is a new run: its own authorization (one authorization serves one run), journal,
  outputs and reports. It links to stage 1 by the same event number and hash, never to an
  earlier stage 2, and never writes into stage 1 or an earlier stage 2 (tested: both stay
  byte for byte the same).
- All stage 2 runs share the campaign's 600 attempts with stage 1, in the SEC ledger.
- Each combined assessment covers stage 1 and that one stage 2. It does not merge several,
  and does not mention earlier stage 2 runs; they keep their own outputs, which show what
  was known at their cutoffs.
- Not supported: a stage 2 of a stage 2, a merged assessment of several, or any change of
  NVIDIA's scope or of the schedule.

**Limits:**
- Stage 2 knows one target: O18 and NVIDIA's fiscal 2027 10-K. Another one is a code change.
- The combined assessment covers stage 1 and one stage 2, not several.
- A stage 2 that must be refused is refused before any request. But a filing that EDGAR
  corrects after stage 2 collected it is not looked at again.
- O12 stays partial for NVIDIA: the oldest year in the window lacks its 10-Qs, and stage 2
  does not go back for them.


## 12. Real execution (implemented offline 2026-12-21; not authorized)

The runner can now run against SEC, through the one gated path, if and only if a person
writes an authorization for the exact plan. The design, the authorization format and every
safeguard are in `real-execution.md`. What changed for this spike:

- **Budget:** 600 actual attempts per campaign, stage 1 and stage 2 together.
- **Pauses:** a 403 or 429 pause holds for every process, run and restart, in the SEC
  ledger. Since the hardening, a 403 pause lasts 600 s of real time whatever the wall clock
  does, and a reboot or Docker restart restarts it in full (`real-execution.md` 5.1).
- **Where the ledger lives:** a local, unsynced state directory (macOS
  `~/Library/Application Support/weekly-intel/sec`), checked before any request; a container
  uses the host's through `deploy/compose.sec.yaml` (`real-execution.md` section 6).
- **Which ledger:** the plan and the authorization name its id and genesis, so a ledger made
  anew or copied from another campaign is refused.
- **Where real runs live:** no default. `--root` or `WI_SPIKE_A_ROOT` must name an existing,
  local, unsynced directory of mode 700; the same one is mounted at `/data/spike-a` when a
  container runs (`real-execution.md` 6.2). Mock runs keep `data/spike-a-mock`.
- **Stage 2 authorization:** stage 1's authorization does not cover stage 2, which needs
  its own, naming its parent.
- **Synthetic and real outputs:** mock outputs are marked synthetic; real ones are marked
  as collected by an authorized run.

Implemented and tested offline does not mean authorized or ready to contact SEC.
