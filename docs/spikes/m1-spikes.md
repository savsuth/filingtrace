# M1 spikes

Status, 2026-12-15: spike B part 1 (static and offline) done; spike A and spike B part 2 (real
filings) wait for the SEC User-Agent contact. No SEC request has been made.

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

Plan: for NVDA, MSFT, AMZN, ORCL, CAT, fetch `companyfacts/CIK##########.json` and the latest
10-K and one 10-Q instance. For each, list the dimensional facts in the instance (axis,
member, concept, value, unit, period) on segment axes, and look up the same concept, period
and value in Company Facts to show whether it appears, appears without its dimension
(mistakable for the consolidated total), or is absent.
