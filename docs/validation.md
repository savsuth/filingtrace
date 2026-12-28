# From an SEC filing to a validated figure

How a filing becomes a number, how the number is checked, and what is still unproven.

**State on 2026-12-28.** 70 real filings of six companies have been read. A program held 23 figures of NVIDIA
against the statements printed in the filings' PDFs, and none is contradicted. The other five companies have no
printed statements on file, so their figures are not checked. **No figure is validated**: that
takes two people, and nobody has begun.

In order: a collection run, `wi bridge`, `wi ingest`, `wi extract-facts`, `wi compute`,
`wi validate`, `wi briefing`.

## 1. Collection run to filing packages

```bash
wi bridge inspect --run <root>/runs/<id>
```

```bash
wi bridge package --run <root>/runs/<id> --out <packages>
```

`inspect` works on any run, mock or real, and writes nothing. For each filing it says whether it
could be read, what was listed but not collected, and which standard taxonomy documents are
still to be supplied. `package` accepts only a **completed primary run in real mode**. A mock run
is invented data under real company numbers, so it is refused.

- Every file is checked against the hash in the run's journal, and carries its URL and the time
  it was fetched. The run itself is only read.
- A filing without a usable instance or schema becomes a package that says why it is
  unavailable. It is stored as failed, its quarter is marked failed, and a later run that has the
  files completes it.
- Packaging and ingesting again changes nothing. A later run can add files to a known filing; a
  file with other content is refused.
- The bridge does not judge a filing. Whether its taxonomy suffices is decided once, below.

## 2. Taxonomy resolution (Spike B)

A filing's facts are used only if the definitions they rest on were resolved from documents at
hand. **Nothing is ever fetched**: a URL inside an XBRL document is a name to look up, not an
address to open. The result is stored per extraction in `taxonomy_resolution` with every
document's hash and every finding.

| State | Means | Facts used |
|---|---|---|
| resolved | All definitions the facts need are at hand and agree | Yes |
| partial | Something is missing that no fact depends on, such as labels | Yes, and disclosed |
| unresolved | A required document or definition is missing | No |
| unsupported | It uses something this program does not implement | No |
| invalid | Its documents contradict each other or the instance | No |

Filings import standard schemas (us-gaap, dei, the XBRL core). A person downloads them from
their publishers and adds them; the SEC gateway cannot and must not fetch them:

```bash
wi taxonomy add --from <unpacked directory> --base-url https://xbrl.fasb.org/us-gaap/2025
```

The base URL must be the address the filings use, which `wi bridge inspect` prints.

## 3. Validation

```bash
wi validate --evidence <pages> --out <report directory>
```

It writes `validation.md` and `reconciliation.md` to read and `validation.json` with every check,
and stores each conclusion in `metric_validation`. It exits with 1 if a figure or a fiscal calendar
is contradicted, or if a transcription or a review cannot be used. Per company it reports:

- **inventory**: the reports expected, and which are missing, uncollected or unreadable;
- **calendar**: whether the fiscal years found end where `config/validation.yaml` expects;
- **taxonomy**: how far each filing resolved;
- **coverage**: the state of every concept and metric;
- **reconciliation**: the figures against printed statements, and what was restated.

### Where expected values come from

Two people make them, by hand, from the printed page. Never copy a value from this program, its
database, the XBRL file or Company Facts: then it would confirm nothing.
[first-company-validation.md](first-company-validation.md) takes both of them through it, with a
rehearsal on invented data. In short:

| Step | Who | Command | Leaves |
|---|---|---|---|
| 1 | whoever runs the program | `wi transcription-template --accession <number> --page <file> --comparatives` | an empty form beside the page |
| 2 | first person | `wi validation-check <form>`, then again with `--submit` | `config/validation/<TICKER>.<accession>.yaml`, read-only |
| 3 | whoever runs the program | `wi review-sheet <TICKER>.<accession>.yaml` | `config/validation/reviews/<TICKER>.<accession>.review.yaml`, all pending |
| 4 | second person | `wi validation-check <sheet>` | their decisions in that sheet |
| 5 | whoever runs the program | `wi validate --out <report directory>` | the three reports |

All five take `--evidence <pages>` if the pages are not in `data/evidence`.

- **The form** names the report (form, fiscal period, period end, time of acceptance), the figures
  that apply to the company and the exact periods, and explains every field in plain words. It
  shows nothing that the program extracted.
- **The check** compares a form with the page and the rules. It opens no database, so it cannot
  give an answer away.
- **The sheet** is the only place where a person sees the transcription beside what the program
  extracted: the amount, its tag, the result, and what other filings give for the same period.
- **No command replaces a file.** It takes a new name or refuses.

**A transcription** (`config/validation/<TICKER>.yaml`, or `<TICKER>.<anything>.yaml`):

```yaml
ticker: EXMPL
origin: manual
prepared_by: First Person        # a name, without a date
prepared_on: 2026-12-22
filings:
  - accession_no: 0000000000-26-000001
    form: 10-Q
    fiscal_period: Q1 FY2026
    period_of_report: 2026-03-31
    accepted_at: 2026-04-29T20:05:00+00:00
    source: {file: exmpl-10q.htm, sha256: <sha256 of the page>}
    values:
      - {figure: revenue, label: Total revenue, where: "Income statement, page 4",
         printed: "1,234", scale: 1000000, unit: USD, outflow: false,
         vintage: first_reported, start: 2026-01-01, end: 2026-03-31}
```

`file` is relative to the evidence directory. The page must have that hash, and one table row must
hold both the label and the printed value, or the value does not count. `outflow: true` is for a
payment printed as a negative number, which is tagged as a positive one. A balance has
`start: null`. `vintage` is `first_reported`, `comparative` or `restated`, as the page says; only a
period that ends with the report can be first reported. For real filings every field is required.

A value can also carry `tolerance: {plus_minus: "2", reason: <reason>}`: a difference beyond
rounding that a person accepts, in the printed scale. There is none by default. Every value that
has one is listed in the report, and its figure can no longer be validated, even if the two happen
to agree.

**Values that a program read** (`origin: automated`, one file per filing) come from `wi read-printed`, which
takes them from the statements in the filing's PDF and never looks at the XBRL. They are compared like
any others and can contradict a figure. They can never validate one, and the database refuses it too. They
carry no review, and a manual transcription of the company replaces all of them.

**A correction** is a new transcription of the same filing with
`corrects: {file: <old file>, reason: <why>}`. It takes the place of the old one, which stays where
it is, is listed in the report, and is used for nothing. It needs a new review, by somebody who
wrote neither version.

**A review** (`config/validation/reviews/*.yaml`) covers one filing of one transcription:

```yaml
transcription: EXMPL.0000000000-26-000001.yaml
transcription_sha256: <sha256 of that file>
accession_no: 0000000000-26-000001
page_sha256: <sha256 of the page>
reviewed_by: Second Person
reviewed_at: 2026-12-23 14:05
decision: approve                # of the whole: approve, reject or pending
notes: ""
values:
  - {figure: revenue, start: 2026-01-01, end: 2026-03-31,
     decision: approve, discrepancy: none, notes: ""}
```

- Only `approve` for the whole **and** for the value approves a value. A decision that is missing or
  empty is pending. A figure needs every value it rests on approved; the others do not hold it back.
- A rejection names the discrepancy (`label`, `number`, `period`, `sign`, `scale`, `unit`, `vintage` or
  `other`) and explains it. The value stays listed and is used for nothing.
- `program_differs` is for a value that was read correctly while the program holds something else.
  It is approved, and its figure cannot be validated.
- **A review holds for exactly the two files it names.** If the transcription or the page changes by
  one character, the review is out of date: the report says so, `wi validate` names it, and none of
  its decisions counts. `wi review-sheet` begins a new one, and the old one stays.
- A review by somebody who transcribed, dated before the transcription, or for another file is
  refused, and nothing is validated until it is put right.

The names are what people wrote. The program cannot check who they are. The hashes show that a file
changed, not who changed it: somebody who rewrites both a transcription and its review is seen only
in the version history. Commit `config/validation/`. The pages are in `data/`, which is not under
version control, so keep a copy of them.

### The three reports

`validation.md` sums up per company. `reconciliation.md` puts every printed amount beside the
program's, with the difference, the result, the review, the printed text, its page and the tag,
differences first; then the quarters that the product shows, beside the same quarters worked out
from the page. `validation.json` has all of it. The database keeps the conclusions and that JSON.

### What is compared

1. Each expected value with the fact extracted **from the same filing**, so an original and its
   restatement are each held to their own page.
2. Each discrete quarter the product shows, and each calculated metric, with the same quarter
   worked out from the expected values alone. This code is separate from the code it checks.

All arithmetic is exact decimal. Two values agree if both can be the same amount given how each
was rounded. Every check has one outcome:

| Outcome | Meaning | Contradicts |
|---|---|---|
| matched | The same amount | |
| value, sign, scale mismatch | The database holds another number than the page | Yes |
| unit mismatch, period mismatch | The amount is there in another unit, or for another period | |
| concept missing | No fact under the mapped tags | |
| concept mismatch | The value stands under another tag: a lead for a person, never applied | |
| dimension only | Given for segments or other members only | |
| rejected fact | The filing contradicts itself on the amount | |
| filing not stored, filing not read | Nothing to compare with | |
| filing mismatch | The transcription names another form, period or time of acceptance than the stored filing | |
| withheld, not answered | The product shows no value for the quarter | |
| other vintage | Another filing than the transcribed one gives another amount | |
| within tolerance | Accepted by a person beyond rounding | |
| evidence not found | The page is missing, altered, or has no row with that label and value | |
| rejected by reviewer | Set aside, with the reason | |
| disputed by reviewer | The amounts agree, and the reviewer says that the program holds something else | |

**Restatements.** A restated amount can differ so little that rounding would explain it, above
all in a quarter worked out as a difference. So agreement alone is not enough. If the product
rests on another filing than the transcribed one, the two filings' own facts for that period must
be the same amount. If a later filing that nobody transcribed gives another amount, the earlier
page no longer proves the figure. Both give `other vintage`, which names both filings and rules
out validation. Transcribing the later filing settles it.

### Statuses

| Status | Needs |
|---|---|
| validated | Manual evidence that a second person approved, an approved mapping, an annual and a quarterly report that give the figure, and every check agreeing. A calculated figure also needs validated inputs |
| provisional | Checks exist, and something of the above is missing. The reason says what |
| reconciled_synthetic | All agree, on invented data. Proves the program, not a figure |
| contradicted | A printed number says otherwise. The briefing warns against using it |
| awaiting_evidence | Nobody has transcribed a value, or the reviewer rejected all of them |
| unsupported | The figure is not used for this kind of company |

The database itself refuses `validated` without manual evidence and full agreement. It does not
know about reviews: the program checks those, and the report it stores says who reviewed.

The report splits these further, by where the figure stands in the work of the two people:
validated, reconciled (reviewed and agreeing, an approval or a kind of report still missing),
reconciled synthetic, unresolved (something could not be matched), review pending, review out of
date, unreviewed, rejected, contradicted, awaiting evidence and not applicable. It begins with how many figures are
validated, and lists every transcription, its reviewer, each rejection and each tolerance.

### The figures

Every mapping is **proposed**. A person approves one in `config/validation.yaml` by changing
`mapping` to `approved`. Signs, limits and open questions per figure and per company are there.

| Figure | Kind | Bank |
|---|---|---|
| Revenue | Reported, duration | Yes |
| Cost of revenue, gross profit, operating expenses, operating income | Reported, duration | No |
| Gross profit, calculated | Revenue less cost of revenue | No |
| Net income | Reported, duration | Yes |
| Diluted EPS | Reported, duration, USD per share. Never subtracted, so a fourth quarter that no filing states stays empty | Yes |
| Operating cash flow, capital expenditures | Reported year to date; quarters are differences | No |
| Free cash flow | Operating cash flow less capital expenditures | No |
| Cash and equivalents, long-term debt, current debt | Reported, balance | No |
| Total debt | Long-term plus current debt; needs both | No |
| Research and development | Reported, duration | No |

## 4. The whole sequence on invented companies

From the repository root, with `WI_DATABASE_URL` naming an **empty** migrated database:

```bash
wi synthetic write --out /tmp/wi-data
```

```bash
export WI_CONFIG_DIR=/tmp/wi-data/config WI_TAXONOMIES_DIR=/tmp/wi-data/taxonomies
```

```bash
wi synthetic load --data /tmp/wi-data
```

```bash
wi validate --evidence /tmp/wi-data/filings --out /tmp/wi-report
```

Six companies with, on purpose: a restated quarter, a 52-week year, a company that reports no
gross profit, a filing that cannot be read, a filing without its label linkbase, and a bank. The
report must show no contradiction and name each of these gaps.

The six real companies (NVIDIA, Microsoft, Amazon, Oracle, Caterpillar, JPMorgan Chase) use the
same code with `config/`. `tests/integration/test_bridge.py` takes all six from an offline
collection run to a conclusion and a briefing on invented documents. One of them restates a
quarter; what depends on both versions is withheld and stays `provisional`.

`tests/integration/test_universe_growth.py` takes all twenty configured companies to metrics,
also on invented documents. To add a company, add it to `config/universe.yaml` and
`config/validation.yaml`; the same test adds a further one that way. Stage 1 still collects its
six: that scope is fixed in `spike_a/scope.py`. To review what is configured:

```bash
wi universe
```

It shows identifiers, archetype, groups, expected year end, whether a company is in Stage 1,
which metrics do not apply and why, the groups too small for a comparison, and that no tag
mapping has been confirmed.

## 5. What stands between this and a validated figure

1. **Authorization.** Only the user can write it, with their own contact (`docs/spikes/real-execution.md`).
2. **Whether the other companies' filings are built as expected.** NVIDIA's are. Since 2026-12-23 the plan collects the
   definition linkbase of every filing, within the limit of 600 (`docs/spikes/spike-a-execution.md`,
   section 4). This was shown on synthetic filings only. All but the latest two reports of a
   company come without labels, presentation and calculations, so they are `partial`: their
   facts are used, and the briefing says so.
   One document that stays damaged keeps the whole run from being packaged. It can be asked
   for again with `wi spike-a resume`, within the same limit.
3. **Standard taxonomies** for each release the filings use, supplied as in section 2.
4. **Printed statements.** The plan does not collect them. A person saves the pages and
   transcribes the values, and a second person reviews them. The first exercise is Microsoft, one
   10-K and one 10-Q: [first-company-validation.md](first-company-validation.md).
5. **Approval of each mapping**, once real values agree.
6. **Decisions that only real filings can settle**: D2, D3, D7, D9, D35 and D40 in ADR 0001.
