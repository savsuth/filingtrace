# From an SEC filing to a validated figure

How a filing becomes a number, how the number is checked, and what is still unproven.

**State on 2026-12-23.** The path works end to end, offline, on invented filings. **No real
filing has been read and no figure is validated.** No SEC request has been made. Everything
below that needs a real filing says so.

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

It writes `validation.md` to read and `validation.json` with every check, and stores each
conclusion in `metric_validation`. It exits with 1 if a figure or a fiscal calendar is
contradicted. Per company it reports:

- **inventory**: the reports expected, and which are missing, uncollected or unreadable;
- **calendar**: whether the fiscal years found end where `config/validation.yaml` expects;
- **taxonomy**: how far each filing resolved;
- **coverage**: the state of every concept and metric;
- **reconciliation**: the figures against printed statements, and what was restated.

### Where expected values come from

A person reads them from the statement a filing prints, and writes them to
`config/validation/<TICKER>.yaml`. Never copy them from this program, its database, the XBRL
file or Company Facts: then they would confirm nothing.

```yaml
ticker: EXMPL
origin: manual
prepared_by: initials, date
filings:
  - accession_no: 0000000000-26-000001
    source: {file: exmpl-10q.htm, sha256: <sha256 of the page>}
    values:
      - {figure: revenue, label: Total revenue, printed: "1,234", scale: 1000000, unit: USD,
         start: 2026-01-01, end: 2026-03-31}
```

`file` is relative to the evidence directory. The page must have that hash, and one table row
must hold both the label and the printed value, or the value does not count. `outflow: true` is
for a payment printed as a negative number, which is tagged as a positive one. A balance has
`start: null`.

### What is compared

1. Each expected value with the fact extracted **from the same filing**, so an original and its
   restatement are each held to their own page.
2. Each discrete quarter the product shows, and each calculated metric, with the same quarter
   worked out from the expected values alone. This code is separate from the code it checks.

All arithmetic is exact decimal. Two values agree if both can be the same amount given how each
was rounded. A difference is named: wrong value, sign, scale, unit or period; given for segments
only; found under another tag. A value found under another tag is a lead for a person. It is
never applied.

### Statuses

| Status | Needs |
|---|---|
| validated | Manual evidence, an approved mapping, an annual and a quarterly report, and every check agreeing. A calculated figure also needs validated inputs |
| provisional | Checks exist, and something of the above is missing. The reason says what |
| reconciled_synthetic | All agree, on invented data. Proves the program, not a figure |
| contradicted | A printed number says otherwise. The briefing warns against using it |
| awaiting_evidence | Nobody has transcribed a value |
| unsupported | The figure is not used for this kind of company |

The database itself refuses `validated` without manual evidence and full agreement.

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
quarter; what depends on both versions is withheld and stays `provisional`. To add a company, add it to
`config/universe.yaml` and `config/validation.yaml`.

## 5. What stands between this and a validated figure

1. **Authorization.** Only the user can write it, with their own contact (`docs/spikes/real-execution.md`).
2. **Whether real filings are built as expected.** Since 2026-12-23 the plan collects the
   definition linkbase of every filing, within the limit of 600 (`docs/spikes/spike-a-execution.md`,
   section 4). This was shown on synthetic filings only. All but the latest two reports of a
   company come without labels, presentation and calculations, so they are `partial`: their
   facts are used, and the briefing says so.
   One document that stays damaged keeps the whole run from being packaged. It can be asked
   for again with `wi spike-a resume`, within the same limit.
3. **Standard taxonomies** for each release the filings use, supplied as in section 2.
4. **Printed statements.** The plan does not collect them. A person saves the pages and
   transcribes the values.
5. **Approval of each mapping**, once real values agree.
6. **Decisions that only real filings can settle**: D2, D3, D7, D9, D35 and D40 in ADR 0001.
