# weekly-intel: plan for an AI company and industry intelligence platform

Status: revision 3 approved on 2026-12-15, including the five decisions in section 15.3.
Implementation starts with M0; M1 starts only after M0 is verified.
Revision: 3 (2026-12-15). Scope: 20 S&P 500 companies in the MVP, one shared pipeline,
your approved technology direction.

Diagrams (open in a browser), made with the diagram-design skill and checked by its
validators:
- `docs/diagrams/architecture.html`: components and data flow
- `docs/diagrams/data-model.html`: core PostgreSQL tables
- `docs/diagrams/weekly-schedule.html`: weekly execution
- `docs/diagrams/deployment.html`: Docker Compose on one Linux VPS

Verification convention. "Verified" means checked on 2026-12-15 against an official
registry or documentation, or by running the check named. "Assumption" means it still needs
a test; section 15.2 names the milestone that runs it. Sources are in section 16.

---

## 0. Revision review

### 0.1 What changed from revision 2

1. Scope: the MVP covers 20 S&P 500 companies from M1 onward (section 1.6). The five-company
   start and the "add Broadcom, Meta, Oracle in M9" step are removed.
2. Membership: all 20 candidates are in the current S&P 500 constituents list; no
   replacement was needed (section 1.6).
3. Company configuration: a `universe.yaml` drives the pipeline. Each company has a
   reporting archetype (`standard` or `bank`), peer-group memberships, and optional flags
   such as captive finance. New tables and columns follow (section 5).
4. Metric applicability: metrics declare which archetypes they apply to, and the database
   distinguishes "not applicable", "not reported" and "not yet extracted". A missing value is
   never treated as zero.
5. Data coverage matrix: a deterministic report of company by metric by quarter, used as a
   test gate and shown in the dashboard.
6. Calendar alignment corrected. Revision 2 mapped a fiscal quarter to the calendar quarter
   containing its end date, which puts a November-to-January quarter (NVIDIA, Salesforce,
   Walmart) into Q1. Revision 3 uses the calendar quarter containing the period's midpoint.
7. History depth: "at least 12 quarters" of analysis needs 16 quarters of facts so that the
   earliest quarter has a year-over-year comparison (section 5.3).
8. SEC rate limiting: edgartools has its own rate limiter (default 9 requests per second).
   Revision 3 sets one combined SEC budget of 5 requests per second shared by the project's
   client and edgartools; M1 enforces it with one gated transport (section 3.2).
9. Testing tools for httpx2: respx does not support httpx2; vcrpy 9.4.2 does. Recorded HTTP
   fixtures use vcrpy (through pytest-recording); unit tests use `httpx2.MockTransport`.
10. Cross-company intelligence: peer groups and metric comparability groups are separate
    concepts; the bank and captive-finance cases are handled through archetypes and flags
    (section 6.2).
11. The weekly briefing has nine sections, matching your list (section 6.3).
12. Costs and sizing recalculated by workload type rather than multiplied (section 8).
13. Roadmap: M1 to M5 build the pipeline for all 20 companies; M8 runs the whole system
    locally in Docker before the VPS; M9 tests expansion beyond 20 (section 13).
14. Section 15 now separates approved decisions, compatibility tests, decisions needing your
    input, and postponed features.
15. Diagrams updated: architecture (universe config, archetypes), data model (archetype
    column, midpoint calendar rule), weekly schedule (20-company collection), deployment
    (shared SEC budget).

### 0.2 Compatibility findings since revision 2 (verified 2026-12-15)

- The full dependency set (anthropic 2.21.0, edgartools 6.6.0, SQLAlchemy 2.1.10, Alembic
  1.20.1, FastAPI 0.168.1, uvicorn 0.57.0, Pydantic 2.14.4, psycopg 3.3.10 with binary
  wheels, httpx2 2.18.1, pytest, Ruff, Pyright, vcrpy 9.4.2, pytest-recording) resolves for
  Linux x86_64 with binary wheels only (`uv pip compile --only-binary :all:`) on both Python
  3.14 and 3.12. pandas 3.1.2, pyarrow 26.0.1 and lxml 6.2.1 arrive through edgartools.
- On a local Python 3.14.8 environment, all of these import successfully; psycopg uses its
  binary implementation; SQLAlchemy exposes the PostgreSQL `TSVECTOR` type.
- httpx2 provides `MockTransport`, `Timeout`, `AsyncClient` and connection retries on
  `HTTPTransport`. HTTP-status retries (429, 503 with `Retry-After`) are the project's own
  code, because transport retries cover connection failures only.
- Having `httpx` and `httpx2` both installed is not a conflict. The decision to collect with
  httpx2 is about one client configuration shared with edgartools and the Anthropic SDK.
  In the resolved set, `httpx` 0.29.0 appears only because respx requires it; respx is
  dropped, so it leaves the lockfile.
- edgartools sends its SEC requests through its own httpx2 client with a cache and an
  in-memory rate limiter (`pyrate_limiter`), configured by `EDGAR_RATE_LIMIT_PER_SEC`
  (default 9). It also has a local-storage mode. Found by reading its installed source
  (`edgar/httpclient.py`); behaviour is tested at M0 and M1.
- Not yet verified: a Docker image build on Python 3.14, Alembic migrations against
  PostgreSQL 18, and the Next.js toolchain. These are M0 gates (section 15.2).

---

## 1. Product assessment

### 1.1 Feasibility with 20 companies

| Capability | Feasibility | Why |
|---|---|---|
| 16 quarters of fundamentals for 20 large filers | High | SEC XBRL data is free and keyless; one company-facts call returns every non-dimensional fact |
| Segment data for 20 companies | Medium | Segment facts carry XBRL dimensions and very probably need per-filing XBRL parsing. Each company defines segments differently, so segment comparisons need configured equivalences. Largest engineering risk |
| Mixed reporting structures (bank, payments networks, retail, captive finance) | Medium | Handled by archetypes and metric applicability rather than code per company |
| Guidance and management commentary | Medium | Prose extraction by LLM with every number checked against its quote |
| Management statements vs results | Medium for numeric guidance, low for qualitative claims | Numeric ranges compared in code; qualitative contradictions labelled interpretation |
| Cross-company and industry trends | Medium | 20 companies in nine peer groups give real comparison sets; causation still cannot be established |
| Hypothesis accuracy | Medium | Needs measurable tests and horizons; first resolutions one to two quarters after launch |
| A useful briefing every week | Medium to high | Eight different fiscal year ends spread results across many weeks of each quarter (assumption, measured at M4) |
| Earnings call transcripts | Low (free and legal) | No free, licensed, automatable source confirmed; postponed |

### 1.2 Strongest differentiator

An analyst that keeps score of itself: a hypothesis ledger with code-computed accuracy and
published calibration; every sentence labelled (fact, calculated, interpretation,
hypothesis) and linked to its filing, period and evidence, checked by a deterministic
validator; point-in-time knowledge so any past briefing can be reproduced exactly. With 20
companies across nine peer groups, it can also show how one industry's results relate to
another's.

### 1.3 Biggest risks

1. Normalization across 20 reporting structures: company-specific XBRL extensions, segment
   dimensions, year-to-date cash flow, 52/53-week years, eight fiscal year ends, a bank and a
   company with a captive finance arm.
2. Claims drifting from evidence.
3. Verification effort: hand-checking values for 20 companies is a real cost (section 13
   uses tiered golden tests).
4. Source terms beyond EDGAR and FRED.
5. Scope creep in the frontend before the first validated briefing.
6. Two-language maintenance (Python and TypeScript), mitigated by keeping all business
   logic in Python and generating frontend types from the API contract.

### 1.4 Weak assumptions, challenged

1. Causation cannot be established at this sample size. Strongest label: "consistent with a
   documented mechanism", where a filing states the mechanism. The system never writes
   "causes".
2. Unfalsifiable hypotheses cannot be scored; without a measurable test a statement is a
   "theme".
3. Prose extraction needs an LLM; it is kept cheap (batch, cache, changed sections only).
4. Transcripts are unavailable for the MVP; 8-K Exhibit 99.1 releases carry the numbers.
5. Replaying past periods cannot score the analyst's judgment for any period before the
   model's training cutoff; replays test the pipeline only.
6. Cross-industry comparison of raw values is misleading (a bank has no gross margin; a
   payments network's revenue is net of client incentives). Comparison is restricted to
   metrics that share a comparability group.
7. Non-GAAP measures are a separate, labelled metric family.
8. No stock prices: the product is about business fundamentals.

### 1.5 Cut, postpone, redesign

| Item | Decision |
|---|---|
| Transcripts | Postponed until a licensed source exists |
| News | V2 |
| Frontend: industry trend exploration, historical as-of comparisons, research UI, admin | V2 (section 9) |
| Causal claims | Co-movement plus documented mechanism only |
| Scenario probabilities | Categorical confidence with signposts |
| Stock-price prediction | Cut |

### 1.6 Initial company universe (20 companies)

Membership: all 20 appear in the current S&P 500 constituents table on Wikipedia's "List of
S&P 500 companies" page (last edited 7 December 2026), checked 2026-12-15. No replacement
was needed. Wikipedia is a secondary source; the M1 config loader also checks every CIK
against SEC's submissions API, which returns the registrant's name and tickers.

Fiscal year ends below are expected values from prior knowledge. The pipeline reads the real
value from each filing's `dei:CurrentFiscalYearEndDate` and the M1 tests fail on any
mismatch.

| Peer group | Ticker | Company | CIK | Archetype and flags | Expected fiscal year end |
|---|---|---|---|---|---|
| Semiconductors | NVDA | NVIDIA | 0001045810 | standard | Late January (52/53-week) |
| Semiconductors | AMD | Advanced Micro Devices | 0000002488 | standard | Late December (52/53-week) |
| Semiconductors | AVGO | Broadcom | 0001730168 | standard | Around early November (52/53-week) |
| Semiconductors | QCOM | Qualcomm | 0000804328 | standard | Late September (52/53-week) |
| Semiconductors | TXN | Texas Instruments | 0000097476 | standard | December 31 |
| Semiconductors | INTC | Intel | 0000050863 | standard | Late December (52/53-week) |
| Cloud platforms | MSFT | Microsoft | 0000789019 | standard | June 30 |
| Cloud platforms | AMZN | Amazon (also retail, advertising) | 0001018724 | standard | December 31 |
| Cloud platforms | GOOGL | Alphabet (also advertising) | 0001652044 | standard | December 31 |
| Cloud platforms | ORCL | Oracle (also enterprise software) | 0001341439 | standard | May 31 |
| Enterprise software | CRM | Salesforce | 0001108524 | standard | January 31 |
| Enterprise software | ADBE | Adobe | 0000796343 | standard | Around early December (52/53-week) |
| IT services and networking | IBM | IBM | 0000051143 | standard | December 31 |
| IT services and networking | CSCO | Cisco | 0000858877 | standard | Late July (52/53-week) |
| Digital advertising | META | Meta Platforms | 0001326801 | standard | December 31 |
| Payments networks | V | Visa | 0001403161 | standard | September 30 |
| Payments networks | MA | Mastercard | 0001141391 | standard | December 31 |
| Banking | JPM | JPMorgan Chase | 0000019617 | bank | December 31 |
| Retail | WMT | Walmart | 0000104169 | standard | January 31 |
| Industrials | CAT | Caterpillar | 0000018230 | standard, captive finance | December 31 |

Alphabet has two listed share classes (GOOGL, GOOG) under one CIK; it is one company in the
universe.

Why this universe is useful:
- The AI infrastructure chain is visible from both sides: cloud platform capital spending
  (Microsoft, Amazon, Alphabet, Oracle, Meta) against semiconductor revenue (NVIDIA, AMD,
  Broadcom).
- Divergence inside one industry: AI-exposed semiconductors against mobile (Qualcomm),
  analog (Texas Instruments) and a manufacturer in transition (Intel), all comparable on
  the same metrics.
- Software monetisation: Microsoft, Oracle, Salesforce, Adobe and IBM show whether AI
  features appear in revenue growth, margins and guidance.
- Advertising: Meta, Alphabet and Amazon's reported advertising revenue where available.
- Economy-wide signals outside technology: payment volumes and growth (Visa, Mastercard),
  consumer spending (Walmart), credit and interest income (JPMorgan Chase), industrial and
  equipment demand (Caterpillar). These connect to the FRED indicators and give the
  briefing context beyond the technology cycle.
- Eight fiscal year ends and three reporting structures exercise the period and archetype
  logic from day one, so expansion later is configuration, not code.

Critical notes:
- JPMorgan Chase is the only bank. Gross margin, free cash flow, capital expenditure and
  R&D intensity do not apply; it needs a bank metric family (net interest income,
  noninterest revenue, provision for credit losses, noninterest expense, efficiency ratio,
  loans, deposits). It has no peer inside the universe, so it is compared with its own
  history and with interest-rate data. Keeping it is a deliberate stress test of the archetype
  design (approved, section 15.3).
- Caterpillar's consolidated statements include its financial products business, which
  distorts debt and cash-flow comparisons. MVP uses consolidated figures with a captive-finance
  flag shown next to debt metrics (approved, section 15.3).
- Visa and Mastercard report revenue net of client incentives; their margins are comparable
  with each other, and only growth rates are compared with other groups.

Decision: the 20 companies above, all in the MVP, configured in `universe.yaml`.

---

## 2. System architecture

See `docs/diagrams/architecture.html`.

### 2.1 Pipeline, not agents (approved)

Fixed stages give predictable cost, reproducibility, per-stage tests, explicit provenance
and isolated failures. On-demand research is the only open-ended work and gets one bounded,
read-only tool loop with a token budget.

### 2.2 A modular monolith: applications and communication (approved)

| Application | Language | Runs as | Talks to |
|---|---|---|---|
| Intelligence pipeline (`wi` CLI) | Python | One-shot container per stage, started by systemd timers (cron locally) | PostgreSQL (`pipeline` role), document volume (read/write), SEC, FRED, Anthropic API |
| Backend API | Python, FastAPI, uvicorn | Long-running container | PostgreSQL (`api` role), document volume (read-only) |
| Frontend | TypeScript, Next.js App Router | Long-running container (standalone Node.js server) | Backend API only: server-side over the Compose network, browser-side through `/api` |
| Worker (V2) | Python | Long-running container, same image as the pipeline | PostgreSQL job table, Anthropic API |
| Reverse proxy | Caddy | Long-running container, the only published ports | Frontend and API |
| Database | PostgreSQL 18 | Container with a named volume | |

Rules:
- The frontend never touches the database or document store; FastAPI is its only data
  source; Next.js holds no business logic.
- The pipeline is independent of FastAPI: they share the schema and the Python package, not
  a network interface. In V2 the API can request work only by inserting a job row.
- The pipeline is usable on its own (CLI and Markdown briefing).
- No broker, no microservices, no Kubernetes.

### 2.3 One shared pipeline for the whole universe

There is no per-company pipeline or code path. Every stage reads the enabled companies from
`universe.yaml` (mirrored into the `company` tables) and applies the same code. Differences
between companies are data:

| Difference | Where it lives |
|---|---|
| Fiscal calendar | Read from XBRL into `fiscal_period`; no configuration |
| Reporting structure | `archetype` per company (`standard`, `bank`; `insurer` and others later) |
| Which metrics apply | `applies_to` per metric definition |
| XBRL concept used for a metric | Per-company concept map with priority, plus a default map per archetype |
| Segments | Discovered from XBRL dimensions; optional per-company equivalence to a comparability group (for example "cloud segment") |
| Peer groups and industries | Many-to-many configuration (Amazon is in cloud, retail and advertising) |
| Special cases | Flags such as `captive_finance` that change presentation, not formulas |

Failure isolation: each stage processes companies independently and records a per-company
status in the run. A parsing failure for one company marks that company "stale" for the
week; the briefing states it; the other 19 proceed.

| # | Stage | Command | LLM | Idempotency key |
|---|---|---|---|---|
| 1 | Collect source information | `wi collect` | None | Accession number or content hash |
| 2 | Extract structured financial data | `wi extract-facts` | None | Document hash plus extractor version |
| 3 | Extract narrative information | `wi extract-narrative` | Sonnet 5.5, batch | Document hash plus prompt version |
| 4 | Compute financial metrics | `wi compute` | None | Input fact set plus formula version |
| 5 | Detect anomalies and industry trends | `wi detect` | None | Week plus detector version |
| 6 | Review existing hypotheses | `wi review-hypotheses` | Sonnet 5.5, batch | Hypothesis plus new evidence set |
| 7 | Generate evidence-backed intelligence | `wi synthesize` | Opus 5.5 or Sonnet 5.5 (benchmark at M4) | Week plus fact-sheet hash |
| 8 | Validate claims and citations | `wi validate` | None (one repair round by the synthesis model) | Draft hash |
| 9 | Publish the weekly briefing | `wi publish` | None | Week |

Also: `wi backfill` (one-time and for newly added companies, resumable per company),
`wi coverage` (data coverage matrix), `wi ask` (research), `wi weekly` (stages 4 to 9).
Every stage takes a PostgreSQL advisory lock and records its run.

### 2.4 Components in the Python package

| Component | Responsibility |
|---|---|
| Universe loader | Validates `universe.yaml`, checks each CIK against SEC submissions, syncs company, industry and peer-group tables |
| SEC client | httpx2 with a token bucket, declared User-Agent, conditional GET, status retries with backoff; shares one SEC budget with edgartools |
| Source adapters | EDGAR submissions, company facts, filing documents; FRED |
| Document store | Content-addressed files (SHA-256), write-once |
| Extractors | XBRL facts including segment dimensions (edgartools behind this interface), sections, 8-K item codes |
| Period resolver | Fiscal periods, discrete quarters from year-to-date, Q4 from annual minus nine months, 14-week flags, midpoint calendar mapping |
| Repositories | All SQL, shared by pipeline and API |
| Metric engine | YAML metric library by archetype, `Decimal` arithmetic, lineage |
| Coverage reporter | Company by metric by quarter: present, not reported, not applicable, failed |
| Signal engine | Per-company detectors and per-peer-group detectors |
| LLM gateway | Only module importing `anthropic`: prompt versions, schemas, cache, batches, usage ledger |
| Hypothesis ledger | State machine and resolution tests |
| Claim validator | Evidence, numbers, labels, certainty language |
| Briefing publisher | Briefing and claims in PostgreSQL, Markdown copy |
| Research service | Bounded read-only tool loop |
| API layer | FastAPI routers over repositories |

### 2.5 Growth to 50, 100 and the full S&P 500

| Scale | What changes | Application code changes |
|---|---|---|
| 20 (MVP) | | |
| 50 | More rows in `universe.yaml`; concept maps for new extensions; backfill run | None expected (M9 tests this) |
| 100 | Weekly briefing gets per-peer-group sections ranked by materiality; more disk | None expected: ranking and caps are configuration |
| Full S&P 500 (about 500) | Non-dimensional history loaded from the nightly bulk `companyfacts.zip` instead of per-company calls; document store on an attached volume or object storage; per-industry briefings plus a cross-industry summary; possibly a second worker | Configuration plus an alternative backfill adapter and storage backend behind existing interfaces. Polars may become justified for the bulk file (section 3.3). Insurers and other archetypes need metric families (YAML) |

Decision: one modular monolith; all company differences are configuration and data.

---

## 3. Technology stack

### 3.1 Decision table

Status: A = approved; T = approved, compatibility test still required (section 15.2);
D = deferred.

| Layer | Choice | Version basis (verified 2026-12-15) | Status |
|---|---|---|---|
| Language | Python 3.14 runtime; `requires-python >=3.12`; CI on 3.14 and 3.12; Ruff `target-version` py312 so newer syntax cannot slip in | 3.14 bugfix status, 3.12 security-only until 2028-10 | T (Docker build) |
| Packaging | uv with `uv.lock` | uv 0.13.1 used for checks | A |
| Backend | FastAPI with uvicorn | 0.168.1 / 0.57.0 | A |
| Frontend | Next.js App Router, TypeScript 5.x, React 19 | next 16.5.1 (Node >=20.9), react 19.3.1 | T (toolchain build) |
| UI | Tailwind CSS 4, shadcn/ui | tailwindcss 4.3.5; shadcn/ui documents Tailwind v4 and React 19 | A |
| Charts | Recharts 3 through shadcn/ui charts | recharts 3.11.3; shadcn chart "now uses Recharts v3" | A |
| API types | openapi-typescript | 7.13.0, peer TypeScript ^5 | A |
| Database | PostgreSQL 18 | Supported majors 15 to 19 | T (migrations) |
| Driver | psycopg 3 (binary) | 3.3.10, `postgresql+psycopg://` | A |
| Database access | SQLAlchemy 2.1, synchronous, no SQLModel | 2.1.10 | T (with Alembic) |
| Migrations | Alembic | 1.20.1 | T |
| Calculations | `Decimal` and SQL window functions | | A |
| Dataframes | Polars | 2.2.0 | D (section 3.3) |
| XBRL | edgartools | 6.6.0 (MIT) | T (local parsing, rate limit) |
| HTTP | httpx2 | 2.18.1 | T (vcrpy, retries, shared budget) |
| AI | Official Anthropic Python SDK | 2.21.0 | A |
| Validation | Pydantic v2 | 2.14.4 | A |
| Scheduling | systemd timers on the VPS, cron locally | | A |
| Orchestration | Prefect | 3.9.8 | D (section 3.4) |
| Documents | Filesystem, SHA-256 addressing, Docker named volume | | A |
| Search | PostgreSQL full-text search, stored generated tsvector, GIN index | | A |
| Reverse proxy and TLS | Caddy | Version pinned at M8 | A |
| Deployment | Docker Compose on a Linux VPS; images built in CI | | A |
| Tests | pytest on real PostgreSQL; vcrpy via pytest-recording; Playwright | pytest 9.2.0, vcrpy 9.4.2, @playwright/test 1.66.0 | A |
| Code quality | Ruff, Pyright, ESLint | 0.17.7, 1.1.414 | T (Pyright on 3.14) |
| Observability | Structured JSON logs, run tracking, health endpoints | | A; OpenTelemetry D |

### 3.2 httpx2, retries, timeouts and the SEC budget

- One `httpx2.Client` per source with explicit `Timeout` values. The project's own retry
  wrapper (`PoliteClient`) retries failed connections and 429 and 5xx responses with
  exponential backoff and `Retry-After`; the transport itself does not retry, so every
  attempt is visible to the SEC gate. No retry library is added.
- One SEC budget of 5 requests per second (half of SEC's 10 per second fair-access limit)
  covers all SEC traffic, the project's and edgartools', through one gated transport
  (`collect/sec.py`, M1 task 1). Every request, including each redirect hop and each retry,
  passes the gate, which in order: allows only https to `www.sec.gov` and `data.sec.gov`;
  requires the configured `WI_SEC_USER_AGENT` identity (the placeholder is refused); waits
  for a slot from the process-wide budget (at least 200 ms apart, no bursts); then, just
  before sending, checks that this process still holds the PostgreSQL advisory lock
  `sec_budget`, takes the slot only if spacing and any pause still allow it (otherwise it
  waits again), records the request in a ledger and sends it.
- 429 (our handling; SEC does not document 429, see below): `Retry-After` (ASCII seconds
  or an HTTP date) pauses the shared budget; a missing or malformed value pauses for 10
  seconds, and no pause exceeds 10 minutes. The pause holds back every request not yet
  sent, including callers already waiting for a slot; requests already sent when the 429
  arrives cannot be recalled, and normal 200 ms spacing resumes after the pause.
- SEC's documented behaviour (six SEC pages read 2026-12-16; sources in section 16):
  - Confirmed by SEC: at most 10 requests per second per user, "regardless of the number
    of machines used to submit requests"; above that, "further requests from the IP
    address(es) may be limited for a brief period", and "Once the rate of requests has
    dropped below the threshold for 10 minutes, the user may resume accessing content on
    SEC.gov" (Internet Security Policy). SEC "reserve[s] the right to block IP addresses
    that submit excessive requests". Automated clients must declare a User-Agent such as
    "Sample Company Name AdminContact@<sample company domain>.com"; unclassified bots and
    undeclared tools are "managed". The Webmaster FAQ names two error messages,
    "Undeclared Automated Tool" and "Access Denied", and says to contact
    webmaster@sec.gov with the message text.
  - Not documented by SEC: which HTTP status any of these uses (none of the six pages
    mentions 403, 429 or `Retry-After`), any machine-readable way to tell a rate limit
    from an identity or policy block, and any retry or backoff guidance. edgartools'
    hint that "a 403 from SEC usually means the identity or the request rate was
    rejected" is a third-party statement, not SEC's.
  - Our engineering choices, not SEC requirements: the 5 per second budget (half the
    limit), the 10 second fallback pause, and the 10 minute cap (chosen to equal SEC's
    documented 10 minute resume rule).
- 403 policy (our engineering decision, implemented 2026-12-18 in `collect/sec.py` as
  `PAUSE_AFTER_403`). SEC confirms a rate limit and a 10 minute recovery condition but
  does not say which HTTP status signals the limit, and documents no machine-readable way
  to tell a rate limit from an identity or policy refusal; SEC does not identify 403 as
  its rate-limit status. So every 403 from `www.sec.gov` or `data.sec.gov`, for the
  project's client and edgartools alike, pauses the shared budget for 600 seconds:
  - whatever `Retry-After` says; a later 403 restarts the 600 seconds from itself;
  - the pause holds back callers already waiting for a slot; requests already sent
    cannot be recalled; normal 200 ms spacing resumes after the pause;
  - the 403 is recorded in the ledger and returned to the caller unchanged (edgartools'
    own functions then return it or raise `TransportError`); a warning names the method,
    host and path, never the User-Agent; the response body never drives behaviour;
  - never retried: `PoliteClient` does not retry 403 (not in its retry statuses), and
    edgartools 6.6.0 does not either (tested: `get_with_retry`, `download_text` and
    `download_json` send once).
  Local checks already refuse a missing, placeholder or example-domain identity before
  sending, so a 403 that reaches SEC is SEC's own refusal; waiting the documented 10
  minutes is safe for either cause. A run that keeps receiving 403 after a pause needs a
  person (declare the User-Agent or contact SEC); stopping such a run is left to the
  backfill command (M1).
- One budget serves every gateway in the process. Between processes, runs and restarts the
  SEC ledger (`collect/campaign.py`, a file in `WI_SEC_STATE_DIR`) holds the pauses, the
  200 ms spacing and each campaign's budget of 600 attempts (2026-12-21). An attempt whose
  answer was never recorded pauses later traffic as a 403 would.
- Hardening (2026-12-21, `docs/spikes/real-execution.md` sections 5.1 to 6.5):
  - A 403 pause lasts 600 s of real time. Each ledger event records a boot clock (macOS
    `CLOCK_MONOTONIC`, Linux `CLOCK_BOOTTIME`) and boot id; a pause ends only when that
    boot's clock and the wall clock have both passed it. A pause from another boot (reboot,
    Docker VM restart, the other side of a host/container mount) or without clock data is
    restarted in full; no boot clock refuses real traffic.
  - `WI_SEC_STATE_DIR` defaults to a local, unsynced directory (macOS Application Support,
    Linux XDG state). Real execution refuses a relative, missing, shared, read-only or
    iCloud/file-provider path before any request, unless a reviewed exception names it.
  - Containers get the host's ledger only by bind mount (`deploy/compose.sec.yaml`); the
    image never creates `/data/sec`. `flock` does not cross the Docker Desktop VM
    (measured), so the installation's ledger is also held under the PostgreSQL advisory
    lock `sec_ledger`.
  - Real plans and authorizations name the ledger's id and genesis (random nonce in its
    first event): a re-created or copied ledger is refused; corruption never starts a fresh
    budget.
  - Final remediation: the ledger is bound to the database of its lock (advisory locks of
    two databases do not exclude each other); real runs need an explicit, checked root
    (`--root` or `WI_SPIKE_A_ROOT`, mounted at `/data/spike-a` in a container) and are also
    held under a PostgreSQL run lock; each machine's clock must be within 0.5 s of the
    database server's; authorization files are read through one checked descriptor and
    must belong to the user.
- A gateway sends nothing unless given a transport. Only `open_sec_gateway` builds the
  network transport, and only for a run the ledger records as authorized
  (`docs/spikes/real-execution.md`).
- The advisory lock serialises processes and containers that share the database (it holds
  no state; the SEC ledger does): it is taken on a dedicated connection when the SEC gateway opens, checked on
  every request after its budget wait, released when the gateway closes, and released by
  PostgreSQL if the connection or process dies. A connection whose unlock fails is
  discarded, never returned to the pool. A lost lock refuses every later request; the
  gateway does not re-acquire it. A forked child does not hold its parent's lock.
- edgartools (`collect/edgar_setup.py`) is configured before it is imported: identity and a
  writable `EDGAR_LOCAL_DATA_DIR` apart from the document store, its disk cache off, and
  its HTTP manager replaced so its transport is the gate. This uses edgartools' private
  transport hook, so edgartools 6.6.0 and httpxthrottlecache 0.7.0 are pinned and checked.
  A proxy or mount given to a client directly would skip the gate and is refused; a proxy
  from `edgar.configure_http` or `HTTPS_PROXY` goes under the gate.
  It fails closed: transports that refuse are in place before edgartools is imported, the
  gate is installed only after every check passes, and after any failure edgartools cannot
  send even if the caller catches the error. Async edgartools requests are refused.
- Tests: unit tests use `httpx2.MockTransport`; recorded fixtures use vcrpy (it patches
  httpx2 transports); respx is not used because it supports only httpx.

### 3.3 Dataframes for 20 companies: is Polars justified?

Workload at 20 companies: about 20 companies by 40 to 60 metrics by 16 quarters for the
analytical panel, which is tens of thousands of values. Peer-group calculations run over at
most six companies at a time. SQL window functions and `Decimal` formulas handle growth,
margins, ranks, rolling windows and robust outlier statistics within seconds (assumption,
measured at M2). pandas is already present through edgartools and is used only at that
boundary.

Measurable triggers for Polars:
- Loading the bulk `companyfacts.zip` (every SEC filer) for S&P 500 scale; or
- A detector whose SQL formulation takes more than one minute or becomes unreadable,
  measured on the 100-company rehearsal.

### 3.4 Prefect triggers

Add Prefect when two or more hold: per-industry fan-out makes stage dependencies
non-linear; work runs on more than one machine; retries need per-task policies; the run
table and logs no longer answer "what failed and why" within minutes. Stages are plain
functions, so wrapping them later is not a rewrite.

### 3.5 Synchronous SQLAlchemy (approved)

Sync sessions with psycopg 3 in pipeline and API. FastAPI runs plain `def` endpoints in a
thread pool. Repositories are shared without duplication. The per-request session uses the
`yield` dependency pattern from FastAPI's SQL tutorial.

---

## 4. Data sources

Unchanged.

| Source | Use | API key | Rate limit | Automated collection | Phase |
|---|---|---|---|---|---|
| SEC EDGAR APIs (submissions, companyfacts, companyconcept, frames) | Filings, non-dimensional XBRL facts | None | 10 per second across all machines (project budget: 5) | Permitted with a declared User-Agent naming operator and contact | MVP |
| EDGAR archives | Filings, XBRL instances (segments), Exhibit 99.1 | None | Same | Same | MVP |
| EDGAR bulk files (nightly, about 3:00 a.m. ET) | Backfill at large scale | None | One download | Permitted | Long term |
| FRED API | Series and release calendar (`fred/releases/dates`) | Free key | About 120 per minute (secondary sources) | Permitted under FRED terms; some series third-party copyrighted | MVP |
| BLS API v2 | Series not in FRED | Free key | 500 queries per day | Permitted | V2 |
| BEA API | National accounts | Free key (unverified) | Unverified | Unverified | V2 |
| Federal Register API | Regulatory items | Documented as keyless; automated fetch hit a bot check | Unverified | Needs testing | V2 |
| GDELT DOC 2.0 | News discovery (metadata and links) | None | About one per 5 seconds (third-party) | Terms page not found | V2 |
| Investor-relations sites | Presentations, event dates | None | None published | Per-site terms | V2 |
| Earnings call transcripts | Q&A context | Third-party free tiers | Varies | Licence unverified | Postponed |

Earnings dates are "confirmed" only when a company announces them, otherwise "estimated"
from its past reporting dates and labelled.

---

## 5. Data architecture (PostgreSQL 18)

See `docs/diagrams/data-model.html`.

### 5.1 Company configuration

`config/universe.yaml` (source of truth in the MVP, approved):

```yaml
companies:
  - ticker: NVDA
    cik: "0001045810"
    archetype: standard
    peer_groups: [semiconductors]
    industries: [semiconductors.accelerators]
    segment_equivalents: {}          # optional: map a reported segment to a comparability group
    flags: []
    enabled: true
  - ticker: CAT
    cik: "0000018230"
    archetype: standard
    peer_groups: [industrials]
    flags: [captive_finance]
```

Also in `config/`: `industries.yaml` (tree), `peer_groups.yaml`, `metrics.yaml` (metric
families by archetype, concept defaults, per-company overrides), `sources.yaml`,
`schedule.yaml`. Every file is validated by Pydantic at load; the loader fails on an unknown
key, a duplicate CIK, a CIK whose SEC name does not match, or a metric without an
applicability rule.

### 5.2 Tables

All tables: `bigint` identity keys, foreign keys with `ON DELETE RESTRICT` unless stated,
`timestamptz` in UTC.

*Note 2026-12-18:* the M1 rows of this table (`fact`, `segment` and the fact history
columns) are the revision 3 sketch. Where they differ, the schema for migrations 0002 to
0004 is ADR 0001 (no `superseded_by` or `learned_at` columns: history uses change sets and
the knowledge sequence). This table is rewritten once the ADR's provisional decisions are
approved.

| Table | Key columns | Notes |
|---|---|---|
| `company` | cik (unique), name, tickers `text[]`, archetype, flags `text[]`, fiscal_year_end, enabled | From `universe.yaml` |
| `industry` | slug, name, parent_id | Tree |
| `peer_group` | slug, name, description | Comparison sets |
| `company_industry`, `company_peer_group` | company_id, group id, valid_from, valid_to | Many-to-many with history |
| `company_relationship` | from_id, to_id, type, evidence_id, valid_from, valid_to | Supplier, customer, competitor; only with evidence |
| `source` | kind, base_url, requires_key, rate_limit, terms_note, terms_checked_on | |
| `document` | source_id, company_id, doc_type, accession_no, url, published_at, fetched_at, sha256 (unique), parent_document_id | Bytes stay on the filesystem |
| `document_section` | document_id, kind, char_start, char_end, text, `search` (stored generated tsvector) | GIN index |
| `fiscal_period` | company_id, fiscal_year, fiscal_quarter, kind, start_date, end_date, weeks, calendar_quarter (midpoint rule) | Unique per company and period |
| `metric_definition` | key, version, family, applies_to (archetypes), unit, formula, comparability_group, concept_defaults `jsonb` | From `metrics.yaml` |
| `company_concept_map` | company_id, metric_key, concepts with priority | Overrides |
| `segment` | company_id, name, xbrl_member, comparability_group, valid_from, valid_to | Segment recasts close a row and open a new one |
| `fact` | company_id, period_id, metric_key, dimension, value `numeric`, unit, decimals, source_concept, document_id, filed_at, learned_at, superseded_by | Point-in-time |
| `calculation`, `calculation_input` | value `numeric`, formula_version, run_id; inputs as rows | Lineage protected by foreign keys |
| `coverage` | company_id, period_id, metric_key, state (present, not_reported, not_applicable, failed), run_id | The coverage matrix |
| `guidance` | company_id, issued_in_document_id, target_period_id, metric_key, low, high, point, basis, evidence_id | |
| `evidence` | kind, fact_id, calculation_id, document_id, section_id, char_start, char_end, quote | CHECK: one target per kind |
| `briefing`, `claim`, `claim_evidence` | week, as_of, status; label, text, confidence, validator_status | |
| `hypothesis`, `hypothesis_company`, `hypothesis_industry`, `hypothesis_event` | | Event table is append-only |
| `event_calendar` | date, kind, company_id, status (confirmed, estimated), source_document_id | |
| `run`, `run_company` | stage, status, git_sha, config_hash, prompt_versions, model_ids, tokens, cost; per-company status | |
| `llm_cache` | key, response `jsonb` | |
| `job` (V2), `app_user`, `session` (V2) | | |

### 5.3 Periods, history depth, restatements and as-of reporting

- History: the briefing analyses at least 12 quarters; year-over-year growth on the earliest
  of those needs four more, so the backfill targets 16 quarters wherever available. Each
  10-Q and 10-K also carries prior-year comparatives, so 12 to 13 filings per company cover
  16 quarters of segment data.
- Fiscal labels are always shown. The derived calendar quarter is the one containing the
  period's midpoint (corrected in revision 3), used only for cross-company tables.
- 52/53-week years: `weeks` column; growth against a 14-week quarter carries a warning.
- Year-to-date cash flow becomes discrete quarters; Q4 = annual minus nine months; both are
  calculations with lineage.
- Restatements are bitemporal. Valid time is the period. There are two transaction axes,
  never interchanged:
  - `filed_at` is SEC's acceptance time of the filing, the company's history;
  - `learned_at` is the knowledge sequence number of the change set that recorded the
    claim, our history (ADR 0001 sections 2 and 10).
  Previously collected facts are never overwritten or deleted.
- Current and as-of reads resolve each key (company, period, concept, dimensions, unit)
  over all live **claims**: facts, and rejected facts (ADR 0001 D38 and D44, section 5.6).
  The current claim is the one filed last (`filed_at`, then accession). `learned_at` only
  decides which claims a read can see. If the current claim is a rejection, the key has no
  current value, and an older value never shows through. A later valid fact supersedes the
  rejection, which stays in history.
- Every briefing stores its knowledge sequence number and its evidence ids, and is
  reproduced with `as_known(N)`.
- Restatement signal (revised 2026-12-18): a new claim is compared with the previous
  readable claim by the interval rules of ADR 0001 section 5.5. Same value and same
  decimals is a confirmation; overlapping accuracy intervals is a refinement with no
  signal; intervals that do not meet, or equal decimals with different values, is a
  restatement and raises the signal. A rejection in between is recorded with the signal.
  *Superseded revision 3 wording, kept for history: "A superseded value differing beyond
  tolerance raises a restatement signal", with a `superseded_by` column, a partial unique
  index `WHERE superseded_by IS NULL`, and an as-of view ordered by `learned_at`. Ordering
  by `learned_at` would let a filing learned late replace a later-filed value, and a fixed
  tolerance ignores the reported accuracy.*
- Segment recasts (a company redefining segments) close the old `segment` rows; comparisons
  never mix old and new definitions without saying so.

### 5.4 PostgreSQL features used and not used

| Feature | Use |
|---|---|
| `numeric` | All values; maps to `Decimal` |
| `timestamptz` | All times |
| Partial unique index | One current fact per key |
| `DISTINCT ON` | As-of reads |
| Stored generated tsvector with GIN index | Full-text search over sections |
| `jsonb` | LLM responses, run parameters, concept defaults |
| CHECK constraints (not `ENUM`) | Labels, states, archetypes |
| Advisory locks | One running instance per stage |
| `FOR UPDATE SKIP LOCKED` | V2 job table |
| Roles and grants | `pipeline`, `api`, `migrate` |
| Not used | Partitioning, row-level security, replication, pgvector, TimescaleDB, `ENUM` types |

Indexes for 20 companies (and beyond): `fact (company_id, metric_key, period_id)`;
`fact (company_id, metric_key, dimension, period_id, learned_at DESC)` for as-of reads;
`coverage (company_id, period_id)`; GIN on `document_section.search`. Partitioning is not
needed below tens of millions of fact rows (section 8.3).
*Note 2026-12-18:* the as-of index above is the revision 3 sketch. Under ADR 0001 the as-of
read orders by `filed_at` and filters by knowledge sequence, so the claim-key index is
`(company_id, period_id, concept_id, dimension_set_id, unit, filed_at)` on both `fact` and
`fact_rejection` (ADR 0001 5.6, 10.1).

### 5.5 Provenance

Every number is a `fact` or a `calculation` with its inputs; every quote is a section and
character span; every claim links to evidence; every run records git commit, config hash,
prompt versions, model IDs and token counts; the API returns provenance with every value.

### 5.6 Hypotheses and evidence

Statement, mechanism, a resolution test in a small expression language evaluated by code, a
horizon, linked companies and industries. Status transitions (Emerging, Strengthening,
Weakening, Supported, Unsupported, Reversed) are applied by code from per-evidence
judgments (supports, contradicts, neutral). Confidence is capped by evidence counts.
Accuracy is computed at resolution; statements without a measurable test are "themes".

### 5.7 Ownership

Only Alembic changes the schema (`migrate` role, one-shot container). The pipeline owns
writes to all pipeline tables. The API reads everything and in V2 writes only user, session,
job and user-created hypothesis rows.

---

## 6. Intelligence architecture

### 6.1 Division of labour

| Code (deterministic) | Model (interpretation only) |
|---|---|
| Every number, ratio, growth rate, ranking, comparison, aggregate | Explaining what computed facts may mean |
| Choosing material changes | Narrative around selected signals |
| Period alignment, restatement detection, coverage | Extracting guidance and commentary with citations |
| Hypothesis transitions and accuracy | Judging evidence for or against a hypothesis |
| Claim validation | Proposing hypotheses with a resolution test |

### 6.2 Cross-company intelligence

Two separate ideas:
- A peer group is a set of companies to compare: semiconductors (6), cloud platforms (4),
  enterprise software (Salesforce, Adobe, plus Oracle and Microsoft as secondary members),
  IT services and networking (2), digital advertising (Meta, Alphabet, Amazon), payments
  networks (2), banking (1), retail (Walmart, Amazon), industrials (1).
- A comparability group is a set of metrics that mean the same thing. Universal metrics for
  the `standard` archetype: revenue growth, gross, operating and net margin, operating and
  free cash flow margin, capex and R&D intensity, net debt to operating income. Bank metrics
  compare only with banks. Segment metrics compare only through configured equivalents
  ("cloud segment revenue": each cloud company's own cloud segment, with a "definitions
  differ" note).

Comparison rules enforced in code (and by the API's compare endpoint):
- Values compare only within one comparability group and, for levels, within one peer group.
  Across peer groups only growth rates and intensity ratios compare.
- Calendar-aligned quarters (midpoint rule) for cross-company tables; fiscal labels shown.
- A company with fewer than the required quarters for a metric is shown as "insufficient
  history", never zero.

Detectors:
- Per company: growth acceleration and deceleration, margin moves in basis points, capex
  growing faster than revenue, guidance versus actual, robust outliers on year-over-year
  rates against the company's own history.
- Per peer group: divergence of one member from the group median, rank changes, group
  aggregates (for example combined cloud-platform capex growth).
- Across groups: configured co-movement pairs with a lag (cloud-platform capex against
  semiconductor revenue, payment volume growth against retail sales from FRED), reporting
  the sample size and nothing below a minimum. A mechanism is attached only when a filing
  states it.

### 6.3 Weekly briefing (nine sections)

1. Executive summary.
2. Important company-level developments (filings, results, guidance changes).
3. Financial performance and notable changes.
4. Cross-company and industry trends.
5. Competitor comparisons within peer groups.
6. Emerging risks and anomalies, including guidance-versus-results contradictions.
7. Upcoming events and indicators (earnings dates confirmed or estimated, FRED releases).
8. Scenarios and possible implications: bull, neutral and bear cases with evidence,
   categorical confidence, uncertainties, and signposts tied to metric keys.
9. Review of tracked hypotheses.

Every claim carries one of four labels: fact, calculated, interpretation, hypothesis. Claims
that fail validation are removed; the footer reports how many.

### 6.4 Weekly reasoning workflow

1. Signal selection ranks the week's signals by materiality and builds a fact sheet capped
   at 100,000 tokens. In heavy earnings weeks the cap holds by ranking: lower-ranked signals
   move to a deterministic per-company appendix that is rendered from data, not written by
   the model.
2. Historical context by SQL for companies with selected signals.
3. Hypothesis review (Sonnet 5.5, batch) for hypotheses with new evidence.
4. Synthesis: one call writing the nine sections as structured, labelled claims.
5. Validation, one repair round, publish.

Quiet weeks: below the signal threshold and with no hypothesis status change, synthesis is
skipped and the briefing is assembled from templates. Eight fiscal year ends spread results
across the quarter, so few weeks should be quiet (assumption, measured at M4).

### 6.5 Vector search

Not in the MVP. Retrieval is SQL plus PostgreSQL full-text search (`websearch_to_tsquery`,
`ts_headline`). pgvector is reconsidered only if the research evaluation set shows keyword
search missing relevant passages.

### 6.6 On-demand research

MVP: `wi ask "..."` from the CLI. V2: a research job through the PostgreSQL job table and a
worker; answers pass the same validator; available only to signed-in users with a cap.

### 6.7 Accuracy and hallucination controls

1. The model sees numbers only with evidence IDs.
2. The model never computes; it requests calculations (`calc_request` or the `compute`
   tool).
3. Structured outputs enforce claim shape.
4. Quote extraction uses citations (character spans); citations and structured outputs
   cannot be combined in one request, so extraction and synthesis are separate calls.
5. The validator checks evidence existence and company and period match, every number in
   the text against cited values at displayed precision, label rules, certainty language,
   and that extracted guidance numbers appear in their quote.
6. One repair round; failing claims are removed and logged.
7. Refusals handled explicitly; refused batch items are retried as normal requests.

### 6.8 Synthesis model benchmark (approved approach)

At M4, run both Opus 5.5 and Sonnet 5.5 on the same eight historical fact sheets, three
trials each, scored against a written rubric (accuracy of interpretation, usefulness,
validator pass rate, dropped claims) plus cost per briefing. The default model is chosen
from the results. Budget in section 8.4.

---

## 7. Weekly execution workflow

See `docs/diagrams/weekly-schedule.html`. Times are US Eastern. On the VPS each entry is a
systemd timer running `docker compose run --rm pipeline wi <stage>`; locally the same
commands run under Docker Compose or with `uv run`.

| When | Stage | Model |
|---|---|---|
| Daily 06:00 and 18:00 | `wi collect` (EDGAR, 20 companies) then `wi extract-facts` | None |
| Daily 06:30 | FRED release calendar and series | None |
| Nightly 02:00 | `wi extract-narrative` for new or changed documents | Sonnet 5.5, batch |
| Nightly 03:30 | Backup: `pg_dump`, then copy new documents off-site | None |
| Saturday 09:00 | Refresh next week's calendar; `wi coverage` | None |
| Sunday 12:00 | `wi compute`, `wi detect` (quiet-week decision) | None |
| Sunday 13:00 | `wi review-hypotheses` | Sonnet 5.5, batch |
| Sunday 16:00 | `wi synthesize` (batch first; normal request if unfinished by 22:00) | Benchmark winner |
| Sunday 23:00 | `wi validate` | Repair only |
| Monday 06:00 | `wi publish` | None |

One-time: `wi backfill` for all 20 companies before the first weekly cycle (section 8.2).

---

## 8. Costs, processing and infrastructure for 20 companies

### 8.1 How each workload scales

| Workload | Scales with | 5 to 20 companies |
|---|---|---|
| SEC requests, raw storage, fact rows, narrative extraction tokens, backfill time | Companies and filings (linear) | About 4x |
| Concept-map configuration and golden-test effort | Companies and archetypes (linear, front-loaded) | About 4x, mostly in M1 and M2 |
| Peer-group detectors and aggregates | Peer groups and their size | Small; seconds |
| Hypothesis reviews | Active hypotheses with new evidence (sublinear) | About 2x to 3x |
| Weekly synthesis | One call per week; fact sheet capped by ranking (fixed with a cap) | About 1.5x tokens per call |
| Validation, publishing, infrastructure | Fixed | Unchanged |
| Research questions | Users and usage | Unchanged in MVP (CLI, one user) |

### 8.2 Collection, ingestion and SEC rate limits

Assumptions, measured in M1:
- Backfill requests per company: submissions (1), company facts (1), 12 to 13 periodic filings
  at about 4 requests each (index, primary document, XBRL instance, exhibits list), and
  about 12 earnings releases (8-K Exhibit 99.1) at about 3 each: roughly 90 to 100 requests.
  For 20 companies: about 2,000 requests, under 10 minutes of network time at 5 per second.
- Parsing: XBRL instance parsing for about 260 filings at a few seconds each: tens of
  minutes. Whole backfill: about one hour on a laptop, resumable per company.
- Daily: 20 submissions checks twice a day (40 requests) plus new filings. A heavy earnings
  week (8 to 12 of the 20 reporting) adds about 50 requests.
- Conclusion: 20 companies use a small fraction of SEC's limit; the shared 5-per-second
  budget matters for correctness, not capacity.

### 8.3 Storage and database

Assumptions, measured in M1:
- Raw documents: about 100 to 150 MB per company for 16 quarters (filings, XBRL instances,
  releases, company-facts JSON): about 2 to 3 GB for 20.
- Facts: storing every non-dimensional company fact plus segment facts: about 0.5 to 1.5
  million rows for 20 companies. Sections text: about 100 MB. Database with indexes: about
  1 to 2 GB.
- Queries are per company or per peer group (at most six companies) over at most 16 quarters:
  index lookups, milliseconds. The weekly compute and detect stages are expected to take
  under five minutes.
- At the full S&P 500: about 50 to 75 GB of raw documents (attached volume or object
  storage behind the existing store interface) and about 25 to 40 million fact rows in one
  PostgreSQL instance; partitioning is considered only then.

### 8.4 Model token usage and cost

Prices from the claude-api skill (cached 2026-11-03), per million tokens: Sonnet 5.5 $2
input, $10 output; Opus 5.5 $4 input, $20 output; Haiku 5.5 $0.10 and $0.50 (V2 triage only).
Batch API 50% off all tokens; cache writes 1.25x or 2x input; thinking billed as output.

Monthly, MVP (20 companies, private, one user):

| Line | Assumption | Monthly |
|---|---|---|
| Narrative extraction, quarterly reports | 80 company-quarters a year (about 6.7 a month), 60k in and 10k out each, Sonnet batch ($0.11 each) | $0.73 |
| Narrative extraction, other filings | About 80 a month, 8k in and 1.5k out, Sonnet batch | $1.24 |
| Hypothesis review | About 30 reviews a week, 6k in and 1.5k out, Sonnet batch | $1.74 |
| Weekly synthesis | One call, 100k in and 30k out including thinking, 1.5 calls a week with repairs, standard price | Opus $6.45 / Sonnet $3.23 |
| Research (CLI) | About 50 questions, about $0.16 each on Sonnet | $8.00 |
| Total | | about $18 (Opus synthesis) or about $15 (Sonnet) |

One-time:
- Narrative backfill: Exhibit 99.1 for 12 quarters (240 releases, 10k in and 2k out, batch)
  about $4.80, plus MD&A and risk factors for the latest 4 quarters (80 reports at $0.11)
  about $8.80: about $14 in total.
- Synthesis benchmark: 8 fact sheets by 2 models by 3 trials: about $24 on Opus and $12 on
  Sonnet: about $36.

Beyond the MVP (rough): 100 companies with per-peer-group briefings and a few users, about
$100 to $150 a month; full S&P 500 with per-industry briefings and a team, about $300 to
$400 a month. Research volume dominates in both; a per-user cap is the control.

### 8.5 Infrastructure

- MVP runs locally in Docker first (approved), then on one VPS.
- Expected footprint: about 3 to 5 GB of disk for documents and database, plus local backup
  copies; memory for Caddy, Next.js, FastAPI and PostgreSQL plus the pipeline during runs.
  Assumption measured at M8: a 2 vCPU, 4 GB, 40 GB disk VPS is enough when images are built
  in CI. The only plan price checked is Hetzner CX23 (2 vCPU, 4 GB, 40 GB) at about EUR 5.49 a
  month plus EUR 0.50 for IPv4 after June 2026 (third-party sources; limited availability
  reported in October 2026).
- Off-site backup storage for a few GB; provider and price chosen at M8.
- No infrastructure is added for 20 companies.

---

## 9. MVP, V2, long term

| Feature | MVP | V2 | Long term |
|---|---|---|---|
| Pipeline for all 20 companies, 16 quarters, nine-section weekly briefing | Yes | | |
| Hypothesis ledger | Yes | Manual hypotheses by signed-in users | |
| Overview dashboard | Yes | | |
| Briefing archive and Markdown download | Yes | Email delivery | |
| Company pages with charts and segments | Yes | Ask-a-question panel | |
| Peer-group comparison tables (within comparability groups) | Yes | Interactive filters | |
| Evidence, sources, full-text search, data coverage matrix | Yes | | |
| Upcoming events | On Overview | Own page | |
| Industry trend exploration | | Yes | Industry tree navigation |
| Historical as-of comparisons and restatement diffs | | Yes | |
| Authentication and roles | Private via Caddy basic authentication | FastAPI sessions and roles | |
| Web research | CLI only | Job table and worker | |
| Admin pages | | Yes (database becomes source of truth, YAML import and export) | |
| News, BLS, BEA, Federal Register | | After terms checks | |
| Transcripts | | | When licensed |
| Coverage beyond 20 | M9 rehearsal only | 50 to 100 companies | Full S&P 500 |
| Prefect, Polars, OpenTelemetry, pgvector, MCP read-only adapter | | | When their triggers are met |

---

## 10. Backend API (FastAPI)

Conventions: prefix `/api/v1`; OpenAPI at `/api/v1/openapi.json`, committed to
`contracts/openapi.json` by CI; Pydantic response models separate from SQLAlchemy models;
exact values as strings with unit and decimals; every value carries `evidence_id` or
`calculation_id`; limit and cursor pagination; RFC 9457 problem-details errors; health and
readiness endpoints.

MVP endpoints (read-only):

| Endpoint | Returns |
|---|---|
| `GET /companies`, `GET /companies/{ticker}` | Universe and profile (archetype, peer groups, fiscal calendar) |
| `GET /companies/{ticker}/metrics?keys=&from=&to=&as_of=` | Series with provenance and coverage states |
| `GET /companies/{ticker}/segments`, `/guidance` | Segment series; guidance vs actual |
| `GET /peer-groups`, `GET /peer-groups/{slug}/compare?metric=` | Comparison table; refuses metrics outside one comparability group |
| `GET /coverage` | Coverage matrix |
| `GET /briefings`, `GET /briefings/{week}`, `GET /briefings/{week}.md` | Archive, briefing with claims, Markdown download |
| `GET /claims/{id}`, `GET /evidence/{id}`, `GET /documents/{id}`, `GET /documents/{id}/sections` | Provenance chain |
| `GET /search?q=` | Full-text search |
| `GET /hypotheses`, `GET /hypotheses/{id}` | Ledger and events |
| `GET /calendar`, `GET /sources`, `GET /runs` | Events, sources, pipeline runs |

V2: research, auth, admin and job endpoints. Authentication design (V2): FastAPI-owned users
with Argon2 hashes, server-side sessions, HTTP-only Secure SameSite=Lax cookie on one origin,
roles viewer, analyst and admin, `Origin` checks on state-changing requests.

---

## 11. Frontend (Next.js)

- App Router; Server Components fetch FastAPI over the Compose network
  (`API_INTERNAL_URL`); Client Components only for charts and filters, calling `/api`.
- Types generated by openapi-typescript into `frontend/lib/api/schema.ts`; CI fails if
  they differ from the committed contract.
- Charts: shadcn/ui chart components on Recharts 3 in `"use client"` components; every point
  links to its evidence.
- Claims show their label, confidence for hypotheses, and an evidence drawer with the SEC
  link.
- Data freshness: time-based revalidation, set explicitly per fetch (Next.js 16 defaults
  checked at M7).
- Docker: `output: "standalone"`, copying `public/` and `.next/static`.
- Tests: TypeScript type check, ESLint, Playwright against the Compose stack with the
  fixture database.

---

## 12. Deployment

See `docs/diagrams/deployment.html`.

| Service | Image | Ports | Volumes | Notes |
|---|---|---|---|---|
| `proxy` | Caddy | 80, 443 published | `caddy_data` | `/api/*` to api:8000, rest to web:3000; basic authentication while private |
| `web` | Next.js standalone | 3000 internal | | |
| `api` | Python image, uvicorn | 8000 internal | `documents` read-only | Starts after `migrate` and a healthy `db` |
| `pipeline` | Same Python image | none | `documents` read/write | `docker compose run --rm pipeline wi <stage>` |
| `migrate` | Same Python image | none | | `alembic upgrade head` |
| `db` | `postgres:18` | 5432 internal | `pgdata` | `pg_isready` healthcheck; `depends_on: condition: service_healthy` |
| `worker` (V2) | Same Python image | none | `documents` read-only | Job table |

Secrets live in an `.env` on the host readable only by the deploy user, passed at runtime,
never in images or git; each container gets only the variables it needs. Backups: nightly
`pg_dump -Fc`, then a copy of new documents off-site (files are written before their rows and
never change, so the dump never references a missing file); restore drill at M8 and
quarterly. Local development: `docker compose up db` with `uv run` and `npm run dev`, or the
full Compose stack. Images are built in CI and pulled by the host.

---

## 13. Roadmap

Durations assume part-time solo work and are rough. M1 to M5 cover all 20 companies.

| Milestone | Depends on | Deliverables | Exit criteria |
|---|---|---|---|
| M0 Foundations and compatibility gate (1 to 2 weeks) | Review of this plan | Monorepo; backend with uv, Ruff (py312 target), Pyright, pytest; frontend with Next.js, TypeScript 5.x, Tailwind 4, shadcn/ui, Recharts 3, ESLint, Playwright; Compose with `postgres:18`; Alembic baseline; CI on Python 3.14 and 3.12; OpenAPI type generation with drift check | Every test in section 15.2 marked M0 passes: Docker image builds on 3.14 from `uv.lock`; baseline migration with generated tsvector, partial unique index, CHECK constraints and grants applies and rolls back on PostgreSQL 18; vcrpy records and replays an httpx2 request; Pyright clean on both Pythons; frontend builds |
| M1 Universe and EDGAR ingestion (2 to 3 weeks) | M0 | `universe.yaml` for 20 companies with CIK checks; SEC client with shared budget; adapters; document store; `wi backfill` (resumable); period resolver (eight fiscal calendars, midpoint rule, 14-week flags, year-to-date and Q4 derivations); point-in-time facts; coverage matrix v1. Spikes first: segment facts in company facts, edgartools on stored files | Fiscal year ends read from XBRL match the expected table; deep golden values (about 40 each) for NVIDIA, Microsoft, Oracle, JPMorgan Chase , Walmart, Caterpillar; light golden values (about 12 each) for the other 14; accounting identity checks for all 20 (quarters sum to the year, segments sum to the total on configured axes; consistency by Calculations 1.1 interval overlap, segment mismatches raise review flags, ADR 0001 D39); restatement and as-of tests; backfill measured (requests, time, storage) |
| M2 Metrics, archetypes, segments, peer groups (2 to 3 weeks) | M1 | `metrics.yaml` for `standard` and `bank`; concept maps for 20; segment extraction for 20 with recast handling; comparability and peer groups; calculations with lineage; per-company and per-peer-group detectors | Coverage gate: at least 95% of applicable core metrics present for the analysed 12 quarters per company, every gap explained; detector tests on synthetic series; compare refuses cross-group metrics (test) |
| M3 LLM gateway and narrative (2 weeks) | M1 | Gateway; sections with full-text search; guidance and commentary extraction with citations; one-time narrative backfill (section 8.4) | Contract tests on recorded responses; guidance number missing from its quote is rejected; second run makes zero API calls; cost ledger matches usage and stays within the approved one-time budget |
| M4 Weekly briefing (2 weeks) | M2, M3 | Fact sheet with ranking and cap; nine-section synthesis; validator; Markdown publisher; quiet-week path; calendar; model benchmark | Adversarial validator tests; four past weeks replayed for pipeline correctness; benchmark report; first validated live briefing reviewed against the rubric (repository may then go public, as approved) |
| M5 Hypothesis ledger (1 to 2 weeks) | M4 | Resolution-test language, state machine, review stage, briefing section 9 | Table-driven transition tests; resolution tests on stored data |
| M6 API v1 (1 to 2 weeks) | M4, M5 | Read-only endpoints in section 10; roles and grants | Endpoint tests on seeded PostgreSQL; `api` role cannot write facts; Decimal serialisation test; contract snapshot |
| M7 Frontend MVP (2 to 3 weeks) | M6 | Overview, briefings with Markdown download, company pages, peer-group comparisons, hypotheses, evidence and sources with search and coverage | Playwright: every page renders from fixtures; a claim's evidence drawer reaches its SEC link; type check and lint clean; Next.js caching settings tested |
| M8 Local Docker run, then VPS (1 to 2 weeks) | M7 | Full stack in Docker locally for two consecutive weekly cycles; then images from CI on the VPS; Caddy with basic authentication; systemd timers; backups; runbook | Two unattended local cycles; restore drill on a fresh host; one unattended week on the VPS; memory and disk measured |
| M9 Expansion beyond 20 (1 week) | M8 | Add about 30 more S&P 500 companies (to about 50) in a staging database through configuration, including at least one new archetype candidate (an insurer) to test where new metric families are needed | Zero application-code changes for standard-archetype additions; backfill time, storage, coverage and weekly token cost measured; sizing report for 100 and 500 companies |

---

## 14. Repository and technical risks

### 14.1 Repository

A monorepo: one pull request can change schema, API, generated types and pages together.

```
weekly-intel/
  README.md  LICENSE (MIT)  PLAN.md
  config/            universe.yaml  industries.yaml  peer_groups.yaml  metrics.yaml  sources.yaml  schedule.yaml
  contracts/         openapi.json
  backend/
    pyproject.toml  uv.lock  Dockerfile  alembic.ini
    src/weekly_intel/
      cli.py  settings.py  universe.py
      db/            models.py  repositories/  migrations/
      collect/       sec_client.py  sources/
      extract/       xbrl.py  sections.py  periods.py
      analyze/       metrics.py  coverage.py  signals.py  peers.py  calendar.py
      llm/           gateway.py  cache.py  schemas.py  prompts/
      reason/        hypotheses.py  synthesis.py  research.py
      validate/      claims.py  numbers.py  language.py
      publish/       briefing.py
      api/           app.py  routers/  schemas.py  deps.py
    tests/           unit/  integration/  golden/  llm_contract/  evals/  fixtures/
  frontend/
    package.json  package-lock.json  Dockerfile  next.config.ts
    app/  components/ (ui/, charts/)  lib/api/  tests/e2e/
  deploy/            compose.yaml  compose.dev.yaml  Caddyfile  systemd/  backup/
  docs/              diagrams/  adr/  sources.md  metrics.md  limitations.md
```

### 14.2 Technical risks

| Risk | Mitigation |
|---|---|
| Normalization across 20 reporting structures | Archetypes, applicability rules, per-company concept maps, coverage gate |
| Archetype misclassification or a new structure | Loader refuses unknown archetypes; M9 tests an insurer |
| Segment extraction and recasts for 20 companies | M1 spike; segment rows with validity; comparisons never mix definitions silently |
| Differing accounting definitions | Comparability groups enforced in code and API |
| Eight fiscal year ends and 52/53-week years | Fiscal labels, midpoint calendar mapping, 14-week warnings, golden tests on the January, May, June and July year ends |
| Missing values mistaken for zero | Explicit coverage states; validator rejects claims on non-present values |
| Golden-test effort | Tiered: deep for six representative companies, light for 14, identities for all |
| SEC rate limit exceeded by two limiters | One 5-per-second budget: edgartools sends through the project's gated transport, across processes by an advisory lock |
| Earnings-week fact-sheet overflow | Ranking and cap; deterministic appendix |
| Hallucination | No model arithmetic; evidence IDs; numeric validator; failing claims removed |
| Trend validation | Growth rates, minimum sample, co-movement label, mechanisms only from filings |
| Collection reliability | Idempotent stages, per-company status, alert when a source goes quiet |
| API contract drift | Generated types, committed OpenAPI, CI diff |
| Alembic autogenerate gaps | Review every migration; test applies all migrations to an empty database |
| Python 3.14 wheel gaps in future dependency updates | CI builds the image on every lockfile change; 3.12 job keeps the floor honest |
| Decimal precision in the browser | Strings over the API |
| Stale frontend data after publish | Explicit revalidation, tested at M7 |
| VPS memory or disk pressure | Images built in CI; measured at M8 |
| Backup inconsistency | Files before rows; dump before file copy; restore drill |
| Secrets leakage | Runtime `.env`; per-container variables |
| Model and price drift | IDs and prices in config; prompts versioned; benchmark rerun before changes |
| Look-ahead in replays | Replays test the pipeline only |
| Source terms | MVP limited to EDGAR and FRED |

---

## 15. Decision status

### 15.1 Approved

Technology: Python 3.14 (`requires-python >=3.12`, CI on 3.12); uv and `uv.lock`; FastAPI
and uvicorn; Next.js App Router; TypeScript 5.x and React 19; Tailwind CSS 4; shadcn/ui;
Recharts 3; openapi-typescript; PostgreSQL 18; psycopg 3; SQLAlchemy 2.1 (sync, plain, no
SQLModel); Alembic; `Decimal` and SQL window functions; edgartools; httpx2; official
Anthropic SDK 2.x; Pydantic v2; cron and systemd timers; filesystem content-addressed
documents; PostgreSQL full-text search with GIN; Caddy; Docker Compose on a Linux VPS with
images built in CI; pytest and Playwright; Ruff and Pyright; structured logs and run tracking.

Architecture: modular monolith; pipeline independent of FastAPI; frontend only through
FastAPI; PostgreSQL as the shared store; YAML configuration in the MVP; idempotent stages
tracked in the database; advisory locks; PostgreSQL job table with `SKIP LOCKED` for future
research jobs; private MVP; full local Docker run before the VPS; pipeline and first
validated briefing before the full dashboard.

Product: 20-company universe (section 1.6); at least 12 analysed quarters wherever
available; history never overwritten; nine-section Monday briefing with four claim labels;
EDGAR and FRED first; Anthropic SDK without agent frameworks; Opus 5.5 versus Sonnet 5.5
benchmark before choosing the synthesis default; dashboard plus Markdown download; MIT
licence; repository private until the first validated briefing; hypotheses tracked with
evidence over time.

### 15.2 Compatibility tests still required

| Test | Pass criterion | Milestone |
|---|---|---|
| Python 3.14 image | Docker image builds from `uv.lock` on a Python 3.14 slim base, all imports succeed, test suite passes; same suite passes on 3.12 in CI | M0 |
| SQLAlchemy 2.1 with Alembic 1.20 on PostgreSQL 18 | Baseline migration (generated tsvector, partial unique index, CHECK constraints, grants) applies, downgrades, and autogenerate shows no drift after manual review | M0 |
| httpx2 with test tooling | vcrpy through pytest-recording records and replays httpx2 requests; `MockTransport` unit tests; 429 and `Retry-After` handling tested | M0 |
| Pyright on Python 3.14 | Clean run on both Python versions with the project settings | M0 |
| Frontend toolchain | Next.js 16.5 with TypeScript 5.x, Tailwind 4, a shadcn/ui chart on Recharts 3, and openapi-typescript types builds and passes type check | M0 |
| edgartools on stored files and the shared SEC budget | XBRL facts, including segment dimensions, parsed from locally stored filings for all 20 companies; any edgartools network call passes the SEC gate and is counted in its ledger | M1 |
| Segment facts in company facts | Confirm whether company facts excludes dimensional facts; design already assumes it does. SEC's API page says the aggregate APIs keep facts that use a non-custom taxonomy and "Apply to the entire filing entity" (read 2026-12-18); excluding segment facts is still an inference | M1 |
| Decimal JSON serialisation | Pydantic v2 response models emit exact decimal strings | M6 |
| Next.js 16 caching | Pages show a newly published briefing within the configured revalidation window | M7 |
| VPS sizing | Two unattended weeks without memory pressure on 4 GB; disk use measured | M8 |

M0 results (2026-12-15): the five M0 tests above passed locally. Python 3.14 image
(python:3.14-slim, 3.14.11) builds from `uv.lock` and imports the full stack; Alembic 1.20.1
with SQLAlchemy 2.1.10 applies, downgrades and re-applies the baseline on PostgreSQL 18.7 with
no autogenerate drift; vcrpy 9.4.2 records and replays httpx2 traffic; strict Pyright is
clean for Python 3.14 and 3.12; Next.js 16.5.1 with TypeScript 5.9.3, Tailwind 4.3.3,
shadcn/ui 4.24.1 and Recharts 3 builds, and Playwright passes against the standalone
server. The GitHub Actions workflow has not yet run remotely (no remote repository).

### 15.3 Decisions approved on 2026-12-15 (previously open)

1. JPMorgan Chase stays in the universe as the `bank` archetype test company, with a bank
   metric family.
2. Narrative backfill: earnings releases (Exhibit 99.1) for all 12 analysed quarters; MD&A
   and risk factors for the latest 4 quarters only.
3. Golden tests are tiered: about 40 hand-checked values for each of six representative
   companies (NVIDIA, Microsoft, Oracle, JPMorgan Chase, Walmart, Caterpillar), about 12 for
   each of the other 14, and automated accounting checks for all 20.
4. One-time model spend of about $50 is approved for the narrative backfill and the M4
   synthesis benchmark.
5. Caterpillar uses consolidated figures with a captive-finance flag in the MVP; a
   machinery-only view is V2.

No decisions are currently waiting for input. *(As of 2026-12-15. Superseded by the update below: migration 0003 decisions now wait for approval.)*

Update 2026-12-18, the XBRL specification review (ADR 0001 revision 9, section 17). XBRL
2.1, OIM 1.0, Dimensions 1.0, Calculations 1.1 and SEC's EDGAR XBRL Guide were read
verbatim. The duplicate and interval rules for migration 0003 are confirmed. Three
decisions were approved on 2026-12-18 (ADR 0001 section 15):
- D38, approved with a clarification. A fraction fact is never skipped or converted into a
  value. It is rejected with a recorded reason (`fraction_unsupported`) and its key. The
  whole filing extraction fails only when rejection cannot be safe: a fraction with the
  same key as a decimal fact, or a fraction that breaks a context rule. An extraction with
  rejections succeeds but is marked incomplete. Its rejected keys show as `needs_review` in
  coverage, never as `not_reported` or as an older value (ADR 5.6).
- D39, approved. Accounting consistency checks use Calculations 1.1 interval-overlap
  semantics, not arbitrary tolerances. Segment-sum checks run only on configured axes and
  produce review flags, not automatic errors.
- D41, approved. Migration 0003 omits the typed-member storage columns. Typed members stay
  explicitly unsupported and fail closed. The raw filing is kept, so future support can
  re-extract it.
- D38 temporal rule, required by the user on 2026-12-18. A later valid fact supersedes an
  earlier rejection for current-state purposes, and the rejection stays in history. Its
  representation (D44: the `fact_claim` view, eligibility over both claim kinds, and a
  coverage rejection target in 0004) waits for approval.

Migration 0003 readiness is tracked in ADR 0001 section 17.6. Before 0003 can be
implemented, it still needs approval of D1, D10, D13, D15, D16, D20, D21, D23 and the D44
representation; sign-off of the specification-resolved D17, D18, D24, D25, D30 and D37;
and its test suites written first.

Spike A's runner (`backend/src/weekly_intel/spike_a/`, 2026-12-21) is implemented and verified
offline against a synthetic SEC. Real execution is not authorized and the runner has no real
mode; no spike A observation has been collected (`docs/spikes/spike-a-execution.md` 10).
Spike A runs in two stages (approved 2026-12-21, section 11 there). Stage 1 covers all six
companies in the original 16-quarter window and leaves observation O18, NVIDIA's 53-week year,
pending. Stage 2 is a linked supplemental run for NVIDIA alone. Its trigger is the fiscal 2027
10-K appearing in EDGAR, not the expected year end (2027-01-31) or an assumed filing date.
Stage 1's results are never changed by stage 2.
Real execution is implemented and tested offline (2026-12-21). It is refused unless a person
writes an authorization for the exact plan, and the 600 requests are counted per campaign
over both stages (`docs/spikes/real-execution.md`). Nothing is authorized.
Spike A and spike B questions are listed in ADR 17.4. Section 5 of this plan is not changed
until the ADR's provisional decisions are approved.

### 15.4 Deliberately postponed

| Feature | Trigger or phase |
|---|---|
| Polars | Bulk `companyfacts.zip` ingestion, or a detector too slow or unreadable in SQL (section 3.3) |
| Prefect | Two or more triggers in section 3.4 |
| OpenTelemetry | Multi-host deployment or a latency problem logs cannot explain |
| News, BLS, BEA, Federal Register | V2, after terms checks |
| Earnings call transcripts | A licensed source |
| Email delivery | V2 |
| Accounts, sessions and roles | V2 (MVP is private behind Caddy) |
| Web research UI and worker | V2 |
| Industry trend pages, historical as-of comparison pages, admin pages | V2 |
| Vector search (pgvector) | Research evaluation shows full-text search is insufficient |
| More than 20 companies in production | After the M9 rehearsal |
| MCP read-only adapter | Long term, optional |

---

## 16. Sources

Researched on 2026-12-15.

Revision 9 of ADR 0001 (read 2026-12-18; sections and limitations in ADR 17.1):
- XBRL 2.1, errata 2013-02-20: https://www.xbrl.org/Specification/XBRL-2.1/REC-2003-12-31/XBRL-2.1-REC-2003-12-31+corrected-errata-2013-02-20.html
- OIM 1.0, errata 2023-04-19: https://www.xbrl.org/Specification/oim/REC-2021-10-13+errata-2023-04-19/oim-REC-2021-10-13+corrected-errata-2023-04-19.html
- XBRL Dimensions 1.0, errata 2012-01-25: https://www.xbrl.org/specification/dimensions/rec-2012-01-25/dimensions-rec-2006-09-18+corrected-errata-2012-01-25-clean.html
- Calculations 1.1: https://www.xbrl.org/Specification/calculation-1.1/REC-2023-02-22/calculation-1.1-REC-2023-02-22.html
- EDGAR Filer Manual Volume II v79 (2026-12-07): https://www.sec.gov/submit-filings/edgar-filer-manual; EDGAR XBRL Guide (November 2026): https://www.sec.gov/files/edgar/filer-information/specifications/xbrl-guide.pdf

Revision 3:
- S&P 500 constituents (secondary source): https://en.wikipedia.org/wiki/List_of_S%26P_500_companies
- Dependency resolution: `uv pip compile --python-version 3.14|3.12 --python-platform x86_64-manylinux_2_28 --only-binary :all:` with uv 0.13.1; import check on Python 3.14.8
- edgartools 6.6.0 installed source, `edgar/httpclient.py` (pyrate_limiter, `EDGAR_RATE_LIMIT_PER_SEC` default 9)
- vcrpy 9.4.2 installed source, `vcr/patch.py` (patches `httpx2.HTTPTransport` and `httpx2.AsyncHTTPTransport`); respx 0.23.1 depends on httpx only

Revision 2:
- PyPI JSON API: https://pypi.org/pypi/<package>/json; npm registry: https://registry.npmjs.org/<package>/latest
- httpx2: https://github.com/pydantic/httpx2
- Next.js output, deploying, TypeScript: https://nextjs.org/docs/app/api-reference/config/next-config-js/output, https://nextjs.org/docs/app/getting-started/deploying, https://nextjs.org/docs/app/api-reference/config/typescript
- shadcn/ui chart and Tailwind v4: https://ui.shadcn.com/docs/components/chart, https://ui.shadcn.com/docs/tailwind-v4
- PostgreSQL versioning and text search indexes: https://www.postgresql.org/support/versioning/, https://www.postgresql.org/docs/current/textsearch-tables.html
- Python versions: https://devguide.python.org/versions/
- FastAPI SQL databases: https://fastapi.tiangolo.com/tutorial/sql-databases/
- SQLAlchemy 2.1 PostgreSQL dialect: https://docs.sqlalchemy.org/en/21/dialects/postgresql.html
- Docker Compose startup order: https://docs.docker.com/compose/how-tos/startup-order/
- TypeScript 7.0 beta: https://devblogs.microsoft.com/typescript/announcing-typescript-7-0-beta

Revision 1:
- SEC EDGAR APIs and access rules: https://www.sec.gov/search-filings/edgar-application-programming-interfaces, https://www.sec.gov/os/accessing-edgar-data, https://www.sec.gov/developer
- SEC fair access, rate limits and blocking (read 2026-12-16): Internet Security Policy https://www.sec.gov/about/privacy-information (reviewed 2026-12-07), https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data (reviewed 2026-11-20), https://www.sec.gov/about/webmaster-frequently-asked-questions (reviewed 2026-11-20), https://www.sec.gov/about/developer-resources (reviewed 2025-03-10), https://www.sec.gov/filergroup/announcements-old/new-rate-control-limits (2021 announcement, reviewed 2024-06-28)
- FRED: https://fred.stlouisfed.org/docs/api/api_key.html, https://fred.stlouisfed.org/docs/api/terms_of_use.html, https://fred.stlouisfed.org/docs/api/fred/releases_dates.html, rate limit (secondary) https://apis.io/rate-limits/fred/fred-rate-limits/
- BLS: https://www.bls.gov/developers/api_faqs.htm
- GDELT: https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/, https://rbozydar.github.io/py-gdelt/user-guide/rest-apis
- Federal Register (not reachable by automated fetch): https://www.federalregister.gov/developers/documentation/api/v1
- edgartools: https://pypi.org/project/edgartools/, https://edgartools.readthedocs.io/
- Transcript free tiers (terms unverified): https://www.roic.ai/api/docs/earnings-calls, https://www.api-ninjas.com/api/earningscalltranscript
- ASU 2023-07: https://dart.deloitte.com/USDART/home/codification/presentation/asc280-10/roadmap-segment-reporting/chapter-6-significant-expenses-other-segment/6-4-asu-2023-07-effective
- Hetzner: https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/, https://www.bitdoze.com/hetzner-cloud-cost-optimized-plans/
- Claude prices: claude-api skill table cached 2026-11-03; live page https://platform.claude.com/docs/en/about-claude/pricing
