# M1 spikes

Status, 2026-12-15: spike B part 1 (static and offline) done; spike A and spike B part 2 (real
filings) wait for the SEC User-Agent contact. No SEC request has been made.
2026-12-18: measurements from the XBRL specification review added at the end. No SEC data
request has been made; only SEC documentation was read (ADR 0001 section 17.1).
2026-12-21: the SEC gateway was reviewed and verified offline, with its image
(`spike-a-execution.md` section 9), and the Spike A runner was built and verified against a
synthetic SEC (section 10). Both spikes still wait; no SEC data request has been made.
2026-12-21, approved: spike A runs in two stages (`spike-a-execution.md` section 11). Stage 1
covers all six companies and does not wait for NVIDIA's 53-week fiscal 2027, so O18 stays
pending. Stage 2 answers it once that 10-K is in EDGAR; its filing date is not known.
2026-12-21: real execution is implemented and tested offline, behind an authorization that
only the user can write (`real-execution.md`). The 600 requests now count per campaign.
Nothing is authorized; no SEC request has been made.
2026-12-21, hardening (`real-execution.md` sections 5.1 to 6.5): a 403 pause now holds for
600 s of real time whatever the wall clock does (boot clock and boot id in the ledger; a
reboot or a pause from the other side of Docker restarts it in full). The ledger moved out of
the repository to a local, unsynced state directory, and real execution refuses a synced,
shared, read-only or missing one. A container shares the host's ledger only through
`deploy/compose.sec.yaml`, under a PostgreSQL lock, because `flock` does not cross the Docker
Desktop VM (measured). Plans and authorizations name the ledger's genesis. Still nothing is
authorized, and no SEC request has been made. Final remediation the same day: the ledger is
bound to its lock's database, real runs need an explicit checked root (shared with the
container by bind mount) and a PostgreSQL run lock, and clocks are checked against the
database server.

2026-12-23: the offline half of spike B is implemented (`docs/validation.md` section 2).
`extract/filing_taxonomy.py` resolves a filing's schemas, linkbases, relationships and dimension
defaults from local files only, and extraction refuses a filing whose taxonomy is unresolved,
unsupported or invalid. It has run on synthetic filings only, so D2 and D35 stay open until part 2
runs on real ones. No SEC request has been made.

## Spike B: edgartools and the shared SEC budget

### Part 1: source inspection and a synthetic offline parse (done)

Installed: edgartools 6.6.0, httpxthrottlecache 0.7.0, pyrate-limiter 4.6.0, httpx2 2.18.1.
File references are to `site-packages/edgar/`.

1. edgartools has its own HTTP stack. `httpclient.py` builds one module-global
   `HTTP_MGR = get_http_mgr(request_per_sec_limit=get_edgar_rate_limit_per_sec())` at import
   time: an `HttpxThrottleCache` with its own pyrate-limiter `Limiter(InMemoryBucket([Rate(n,
   SECOND)]))`. `n` comes from `EDGAR_RATE_LIMIT_PER_SEC`, default 9, read once at import.
   Our `TokenBucket` does not see this traffic; the two budgets would add up (5 + 9).
2. It caches HTTP responses on disk by default ("Hishel-File") under
   `$EDGAR_LOCAL_DATA_DIR/_tcache` (default `~/.edgar`). Importing `edgar` creates that
   directory and `.migrations/` marker files (observed in a scratch directory). The Docker
   image runs as a system user without a home directory, so `EDGAR_LOCAL_DATA_DIR` must be set
   to a writable path there (to verify in the image).
3. Identity: edgartools reads `EDGAR_IDENTITY`; our settings read `WI_SEC_USER_AGENT`.
   Nothing connects them today. If `EDGAR_IDENTITY` is unset, `settings.get_identity()` asks
   for it interactively with a 60-second timer, so an unset identity is not a safe
   "fail closed" guard.
4. Network call sites reachable from XBRL work: `xbrl/xbrl.py` downloads
   `FilingSummary.xml` and `xbrl/element_metadata.py` downloads `MetaLinks.json`, both only
   on the `XBRL.from_filing(filing)` path. `XBRL.from_files(...)` and
   `XBRL.from_directory(...)` call only the local parsers; `grep` finds no download, HTTP
   client or `urlopen` use in `xbrl/parsers`, `xbrl/dimensions.py`, `xbrl/facts.py` or
   `xbrl/segments`.
5. Synthetic offline parse: a hand-written instance with one plain and one dimensional
   `us-gaap:Revenues` fact, parsed with `XBRL.from_files(instance_file=...)` while
   `socket.socket.connect` and `socket.create_connection` raise and every
   `httpx2.HTTPTransport.handle_request` is counted. Result: 3 facts, the dimension
   `us-gaap:StatementBusinessSegmentsAxis = tst:ComputeMember` preserved, 0 socket attempts,
   0 httpx2 requests (including `import edgar`).
6. Precision: the facts DataFrame has `value` as the original string and `numeric_value` as
   `float64`. Our extractor must build `Decimal` from `value` and never use `numeric_value`.

7. Synthetic fixture set (added 2026-12-18; `backend/tests/fixtures/xbrl/`, pinned by
   `tests/unit/test_xbrl_fixtures.py`). Each of 24 hand-written instances was parsed with
   `XBRL.from_files(instance_file=...)`, with every socket refused: 0 socket attempts and 0
   gateway sends. An instance `schemaRef` to a missing local schema is not followed. The
   facts table does **not** enforce any ADR 0001 rule. On synthetic input it:
   - divides a fraction (1/3 becomes `0.3333...` with decimals `INF`), which D38 forbids;
   - turns `precision="4"` into `decimals=-6`;
   - recovers a malformed (not well-formed) instance and returns its fact;
   - keeps every duplicate, in an order that is not document order, and reports no
     inconsistent pair;
   - shows a scenario member and a typed member as ordinary `dim_*` columns, and keeps one
     member of a repeated axis;
   - reads a `T00:00:00` period end as the previous day;
   - drops a non-dimensional segment child, so that fact looks undimensioned, like a
     consolidated total;
   - reports a fact inside a tuple like any other fact;
   - accepts a wrong identifier scheme, two schemaRefs, excess digits, a float lexical
     value, and an explicit member with an undeclared prefix (kept as the raw string).

   It keeps lexical values as strings. This supports D2: the extractor reads the instance
   itself, and uses edgartools only for linkbases and labels. These are synthetic inputs,
   not evidence about SEC filings.

Part 1 is not proof for real filings: real instances, schemas and linkbases (with
`schemaRef` to remote taxonomies) are tested in part 2.

### Part 2: real filings under a request counter (waiting for the User-Agent)

Plan: our collector downloads, for each of the five spike companies, the filing index, the
instance (`*_htm.xml`), the extension schema and the label, presentation, calculation and
definition linkbases through `PoliteClient`, counting requests. Then edgartools parses the
stored files with `XBRL.from_files`/`from_directory` while (a) every socket connect is
blocked and counted and (b) `HTTP_MGR`'s transport is counted. Pass: all five parse with
zero network attempts and dimensions intact. If any parse needs the network, test the
split-budget fallback (PLAN 3.2): `EDGAR_RATE_LIMIT_PER_SEC=2` for edgartools and 3 per
second for our client, with both counters measured over a timed run.

## Spike A: Company Facts against XBRL instances (waiting for the User-Agent)

The execution specification is `spike-a-execution.md` (2026-12-18). It adds JPMorgan
Chase, and lists every request, observation and precondition. It supersedes the
company list below.

Plan: for NVDA, MSFT, AMZN, ORCL, CAT, fetch `companyfacts/CIK##########.json` and the latest
10-K and one 10-Q instance. For each, list the dimensional facts in the instance (axis,
member, concept, value, unit, period) on segment axes, and look up the same concept, period
and value in Company Facts to show whether it appears, appears without its dimension
(mistakable for the consolidated total), or is absent.

## Revision 9 additions (2026-12-18, from the XBRL specification review)

The specification review (ADR 0001 section 17) settled what the specifications and SEC's
rules decide. What remains can only be measured in real filings. These measurements are
added to the plans above, with the same request budget and the same "no SEC request until
the User-Agent contact is configured" rule.

Spike A, per 10-K and 10-Q instance (ADR 17.4 items 1 to 10):
- every namespace URI and prefix, against the widened registry (ADR 4.1);
- `xbrldi:typedMember` count, axis and namespace;
- counts of `precision` attributes, `decimals` outside [-30, 30], excess-digit facts, and
  float, double or fraction lexical values. All are expected to be 0, because EDGAR rejects
  most of them;
- identifier schemes, and any dateTime or time-zone periods;
- `schemaRef` and instance `linkbaseRef` count and target;
- duplicate groups by class (complete, consistent, inconsistent);
- extension local names repeated across filings, with their declarations compared;
- Company Facts against the instance: dimensional facts, extension concepts, values and
  accession numbers;
- the instance file of each inline filing.

Offline tooling for part 2 exists since 2026-12-21. `extract/schema.py`, `extract/linkbase.py`
and `extract/dimension_defaults.py` read locally stored schemas and linkbases with zero
network access, and report dimension-default evidence without choosing a default.
`extract/taxonomy_set.py` joins them into one taxonomy set from supplied files, with
structured findings for anything missing or ambiguous. They
have run only on synthetic fixtures (`backend/tests/fixtures/taxonomy/`), so part 2 is
not done.

Spike B part 2 adds two checks: whether the `dimension-default` arcs can be read from the
stored definition linkbases with zero network attempts (ADR D35), and which summation-item
arcrole (2003 or 2023) the calculation linkbases use. The arcrole is informational only.

Result format: one table per company and form, stored with the spike notes, citing the
accession number of each filing. No filing content beyond the counted items is copied into
the repository, except the fixtures named in ADR 4.3.
