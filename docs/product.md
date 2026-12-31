# From stored filings to the weekly briefing

How the product part works and how to run it. The design is in [PLAN.md](../PLAN.md); the
data model is in [ADR 0001](adr/0001-m1-data-model.md).

**State on 2026-12-28.** 70 real filings of six companies have been read, computed and reported: five of
NVIDIA and 13 each of Microsoft, Amazon, Oracle, Caterpillar and JPMorgan Chase. The tags in
`config/metrics.yaml` fit these six; for the other fourteen companies they are still expectations. No figure
is human reviewed. NVIDIA's were compared with its printed statements; those of the other five were not
checked against print.

## Try it with the synthetic dataset

Six invented companies, 40 invented filings in real XBRL form, with a restatement, a 52-week
year, a missing concept, an unreadable filing and six hypotheses built in. Synthetic and real companies cannot
share a database, so give it its own Compose project. Pipeline commands refuse an image without
a git commit, so build it with the script, not with `up --build`. The settings file `.env` is a copy of
`.env.example`, which `./start.sh` also writes:

```bash
deploy/build.sh
```

```bash
docker compose -p weekly-intel-synthetic --env-file .env -f deploy/compose.yaml up -d db migrate
```

```bash
docker compose -p weekly-intel-synthetic --env-file .env -f deploy/compose.yaml --profile pipeline run --rm pipeline sh -c "wi synthetic write --out /tmp/data && WI_CONFIG_DIR=/tmp/data/config wi synthetic load --data /tmp/data"
```

```bash
WI_HTTP_PORT=18080 docker compose -p weekly-intel-synthetic --env-file .env -f deploy/compose.yaml up -d
```

The second command loads the dataset with its own taxonomies. A later `wi extract-facts` or
`wi weekly` needs `WI_TAXONOMIES_DIR=/tmp/data/taxonomies` as well.

Open http://localhost:18080. Every page carries a synthetic-data banner.

## Stages

| Command | Does |
|---|---|
| `wi ingest --from DIR` | Records filing packages (`<cik>/<accession>/filing.json` and its files) |
| `wi bridge package` | Turns a completed real collection run into those packages ([validation.md](validation.md)) |
| `wi extract-facts` | Resolves each new filing's taxonomy from local files and reads its instance into facts; a filing it cannot trust is recorded as failed, whole |
| `wi compute` | Derives the quarters no filing states on its own, records coverage, computes metrics |
| `wi review-hypotheses` | Judges tracked hypotheses on new metric values |
| `wi briefing [--week MONDAY]` | Publishes a week's briefing |
| `wi weekly` | The last four in order, for the last full week |
| `wi transcription-template` | Writes an empty form for reading one filing's printed statements ([validation.md](validation.md)) |
| `wi validation-check FILE [--submit]` | Says what is wrong with a form or a review; hands a complete form in. Opens no database |
| `wi review-sheet FILE` | Begins a second person's review of a transcription |
| `wi validate` | Holds figures, calendars and coverage against printed statements and expectations; `--out` also writes the side-by-side `reconciliation.md` |
| `wi storage` | What the stored data takes on disk, against its limits, and its growth ([storage.md](storage.md)) |
| `wi universe` | The configured companies, their peer groups, and which metrics do not apply to which |
| `wi coverage` | What is known and what is missing, for every company of the universe |

Each stage can be repeated: with nothing new it writes nothing. An interrupted stage goes on
where it stopped. None of them contacts SEC.

## What the numbers mean

- A metric is a formula in `config/metrics.yaml`, evaluated with exact decimals. Each value
  keeps the inputs it came from, each input its filed fact or facts.
- `value_low` and `value_high` bound what the rounding in the filings allows. If a divisor may
  be zero or negative, the metric is `not_meaningful`.
- A value that is missing says why: `not_reported`, `failed`, `pending`, `needs_review` or
  `not_applicable`. It is never zero and never estimated.
- When a company restates a quarter, everything resting on the old value ends in the same
  transaction. A figure that would mix a restated with an unrestated one is withheld as
  `needs_review`: a quarter's growth, for example, once the quarter was restated and the one it
  grew from was not. `db/vintage.py` decides which version an amount belongs to. An amount that
  a later filing only repeats, or states more coarsely, was not restated.
- The same holds for the quarter a restating report brings with it. When a 10-Q restates last
  year's quarter, its own quarter is on the new basis too, and the three quarters between them are
  not. Sequential growth, four-quarter sums and fourth quarters worked out from an annual report
  are withheld until later reports repeat the older amounts.
- **Quarters of different length are not compared.** One of 14 weeks against one of 13 gives some
  8% of growth that is only the extra week, so growth over them is `not_meaningful`, with both
  lengths. The filed amounts and all ratios within one quarter stay. (PLAN.md 5.3 asks for a
  warning; a value with a warning would still have entered signals, trends and hypotheses.)
- **A share count is compared only within one report.** Otherwise a split between two reports would
  pass for new shares.
- **An amount that is never negative is withheld if it is** (`never_negative` in
  `config/metrics.yaml`): a payment filed with the wrong sign would add to free cash flow.
- **Gross margin needs a cost that fits.** If revenue less cost of revenue is not the gross profit
  the company reports, the tag does not hold the cost the company deducts, and it is withheld.
- Net debt is long-term plus current debt, less cash and equivalents; investments are not counted.
- For a company with a financing business (Caterpillar) every metric says that its consolidated
  figures include it.
- A calculated value never looks reported. Its evidence page shows each input, whether a filing
  states it or two reports give it as a difference, the amount first reported if it was
  restated, and whether a person validated it.

What is calculated, and from what, is the list in `config/metrics.yaml`: growth (year on year and
sequential), margins, free cash flow, cash conversion, capex and R&D intensity, debt, liquidity,
share count, and three differences that show one line outgrowing revenue: capital expenditure,
receivables and inventory. Banks have their own few. `wi universe` prints what applies to whom.

Segment revenue is shown per report, not as a metric: a company may regroup its segments, so both
years come from the same filing. The growth is withheld, with the reason, unless the same segments
are given for both years and add up to the consolidated revenue.

## The briefing

Code writes every fact and every number from a fact sheet that is stored with the briefing.

It has nine parts: executive summary, most important developments, company-by-company changes,
cross-company comparisons, industry trends, significant risks, emerging hypotheses, contradicting
evidence, and what to monitor next week. A week without filings says so once, names the latest
report and leaves the rest at "Nothing new this week". A briefing made by an earlier version keeps
the titles it was written for.

- **Events and quarters are kept apart.** A filing is an event of the week. Its figures describe
  a quarter that ended weeks earlier, and the summary says so. A company's figures are news only
  in the week in which a filing covers its latest quarter; an old amendment is not. In a week
  without filings nothing is presented as new.
- **A notable change** passes a threshold in `config/metrics.yaml` (`signals`), against the
  previous quarter, the year before or zero. It says how many comparable peers moved in the same direction.
- **A trend** needs three members of a peer group with a value for the same calendar quarter, and
  two thirds of them moving in the same direction. It names those that did not, and those without a value.
  Groups that cannot be compared are listed as waiting. A group of two never states a trend.
- **A restatement** is reported in the week of the filing that makes it, with both amounts.
- **A past week knows only what was filed by then.** A value that needs an amount first filed later
  is left out of that week, with the reason "an input was first filed later".

Every statement is labelled as a fact, a calculated value, an interpretation or a hypothesis. The
last part, "What this briefing is based on", lists the reports that could not be read, were read
only in part or are missing, the companies without data, and how far each
company's figures were validated. What could change a conclusion is also said at the top. Run
`wi validate` before `wi briefing` to have its conclusions included.

`--ai` adds interpretation. It sends the fact sheet, and nothing else, to the Anthropic API,
which bills for it. Sign in with `ant auth login` or set `ANTHROPIC_API_KEY`; for a container
pass `-e ANTHROPIC_API_KEY` to `docker compose run`. The model is `claude-opus-5-6`, which
requires 30-day data retention at Anthropic; a declined request may be answered by the fallback
model Anthropic selects. The model that answered, the prompt version and the whole exchange
are stored.

A model's claim is published only if its evidence exists, belongs to the company it is about,
and shows every figure in its text. A refused claim goes back once; if it fails again it is
dropped, and the briefing says how many were. If the
model cannot be used (no credentials, an error of the API, an unusable answer), the briefing is
published without it, the command says why and returns 1.

`wi ai-check` says what `--ai` would send for a week, how large it is and whether credentials are
found. It sends nothing. `wi company-report TICKER --ai` asks for interpretations of a company's
report in the same way, under the same validator. **No request has been made to a model yet**: the
SDK is tested against a server in memory, and the rest with a double that is labelled as simulated
wherever it appears. To begin, sign in and run:

```bash
wi ai-check
```

```bash
wi weekly --ai
```

## Six companies side by side

`config/comparison.yaml` names the core companies, the measures compared, and the limits. The
result is the page Intelligence, the page Peers and parts 4 to 6 of the briefing.

- **One quarter.** The latest calendar quarter that two thirds of the companies with data have
  reported. One early report does not move the comparison on.
- **A measure is comparable, limited, excluded or not applicable, and says why.** A limited figure
  carries a mark. An excluded one is shown and never ranked, for example a bank's net margin. Bank
  measures are not asked of the others, nor margins on sales of a bank.
- **A development of an industry** needs three companies with a value and two thirds of them moving
  in the same direction. Otherwise the page says "single company", "insufficient data", "no common
  direction" or "opposite moves". Opposite moves need two companies on each side: one alone is an
  exception, and the sentence names it. Where the measures of a theme disagree, each says its own
  result. Changes in guidance are listed as not measured.
- **Divergences** name a company on each side. **Risks in the figures** are pairs that pull against
  each other at one company, such as rising capital expenditure with slowing revenue.
- **Business lines** that one company defines, such as NVIDIA's Data Center, are shown for that
  company and never compared.

## One company across its filings

`wi company-report TICKER` writes ten sections on one company from all its stored filings, with the
evidence of every table value and the comparison with the printed tables beside it. What the filings say
in words comes from `config/notes/TICKER.yaml`, and is refused if a number is not on the page it names. How to
get there with a new company: [company-onboarding.md](company-onboarding.md).

## Hypotheses

Add one to `config/hypotheses.yaml`, which explains the format. The ones there were written by an
AI model from filed figures on 28 December 2026. The owner read the four on 29 December 2026 and
left them unchanged; that is no review of the figures behind them. One is tracked once its company has a value for its test, and appears in briefings from the week it was written.

Its test is code, on one metric, each quarter. A quarter counts only with its whole interval, so
rounding never decides.

| Status | When |
|---|---|
| `emerging` | No quarter has decided anything yet |
| `strengthening`, `weakening` | The last deciding quarter was for it, or against it |
| `supported` | Four in a row for it |
| `unsupported`, `reversed` | Two in a row against it; `reversed` if it was supported before |
| `confirmed`, `rejected` | The number of quarters fixed in advance is reached. This is final, unless a restatement withdraws one of them |
| `inconclusive` | Its horizon has passed first |

What was public when it was written is recorded as background and never counts. Indicators, also of
other companies, move the confidence and never the status. Every event stores the evaluation it
left behind: status before and after, confidence, counts, the reason and the day the evidence
became public. If a restatement withdraws a judged value, the old judgment stays on record and a
new evaluation follows. A briefing for a past week shows what was known then.

An edited hypothesis is refused, because its history would no longer mean what it says: add a
new one.

## From a sentence to the filing

In the browser every statement of a briefing links its evidence. A metric leads to its inputs,
their facts and the filings, to the same metric of its peers in the same quarter, and back to every
briefing sentence that uses it. A hypothesis event leads to its metric and filings. Every
figure says how far it was checked: human reviewed, programmatically matched, partially matched,
not checked or unresolved. A program that finds the same number never makes it human reviewed.

## Every Monday

On Linux, install the timer after setting `WorkingDirectory` in the service:

```bash
sudo cp deploy/systemd/weekly-intel-weekly.* /etc/systemd/system/ && sudo systemctl enable --now weekly-intel-weekly.timer
```

With cron, `0 6 * * 1` and the `ExecStart` line of the service do the same, in the machine's
time zone. Nothing has been installed anywhere.

## Limits

- Two real runs have been made, for six companies, and no figure is validated. What was tested how, and what
  is open: [release-gate.md](release-gate.md). How to begin: [first-campaign.md](first-campaign.md).
- **A new basis can go unseen once.** An annual report that leaves out a sold business shows it by
  restating the year before. If that year was never collected, nothing in the data tells, and the
  fourth quarter worked out from it mixes two bases. It is marked as calculated; compare it with
  the company's own statement. A collection that opens with an
  annual report knows that year's nine months only from a 10-Q made a year later, which may have
  restated them. Its fourth quarter is therefore withheld as `needs_review` until the next annual report repeats
  the year. The NVIDIA pilot collects the 10-Q before the 10-K so as not to wait for that.
- Quarterly growth is as reported: it is not adjusted for quarters of 90 to 92 days, currencies or
  acquisitions.
- A bank's efficiency ratio is right only if its revenue tag means revenue net of interest expense.
  Nothing in the data checks that; a transcription does.
- Six companies cannot stand for an industry. Of a peer group, a shared trend is stated only where three
  members can be compared; today that is cloud platforms. NVIDIA is the only semiconductor company loaded.
- Segment growth of Caterpillar and JPMorgan Chase is withheld: their tagged segments do not add up to the
  reported revenue.
- A company without `config/notes/TICKER.yaml` gets a report without management's words. Only NVIDIA has notes.
- Quarterly metrics only. A quarter known only from another tag than its comparison quarter is
  `needs_review`.
- **Guidance is not compared with results.** Companies give it in press releases and calls, not
  in the XBRL facts that are read, so there is nothing to compare. It needs a source first.
- Segment growth covers revenue on the operating-segment axis only, and rests on each company's
  own names.
- Peer groups with one or two members (payments, retail, IT services, banking, industrials) are
  compared as far as possible and never give a trend.
- The thresholds of signals and trends are choices, not findings. They were set without real data.
- New filings are not collected week by week yet: only the first campaign collects, for six companies.
- Filing text, search and macro data are not built.
