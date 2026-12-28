# From a configured company to its first report

The steps that took NVIDIA from five collected filings to a checked report, in order, for the
next company. Every command can be repeated: the second time, nothing is new.

Load the settings first, in every new terminal, from the repository root:

```bash
. deploy/campaign-env.sh
```

## 1. Before anything is collected

1. The company is in `config/universe.yaml` and `config/validation.yaml`. All twenty are. `wi universe`
   shows what applies to each.
2. A collection plan covers it. Three exist: the NVIDIA pilot, the five companies beside it (MSFT, AMZN,
   ORCL, CAT, JPM) and the campaign of six companies. **For any of the other fourteen, a plan has to be
   added in `backend/src/weekly_intel/spike_a/` first.**
3. The user writes the authorization and starts the run: [first-campaign.md](first-campaign.md), steps 4
   to 6. It needs 20 GiB of free disk. Everything below sends nothing to SEC.

## 2. Standard definitions

```bash
wi bridge inspect --run "$WI_SPIKE_A_ROOT/runs/RUN"
```

It lists the official documents that are missing. Supply them as in
[first-campaign.md](first-campaign.md), step 7, and repeat until none is listed. The 28 that NVIDIA's
reports needed serve every company that uses the same yearly releases.

Good: `readable: taxonomy partial, N facts, M not read (typed dimensions)`. Those M amounts are
left out, counted in every report, and used nowhere.

## 3. Into the database

Look at the free space and make a backup first ([first-campaign.md](first-campaign.md), last section).

```bash
wi bridge package --run "$WI_SPIKE_A_ROOT/runs/RUN" --out "$WI_DATA/packages"
```

```bash
wi ingest --from "$WI_DATA/packages"
```

```bash
wi extract-facts
```

```bash
wi compute
```

```bash
wi coverage
```

`coverage` names every gap. A concept that is missing although the company prints it usually has a
tag that `config/metrics.yaml` does not list. Look at the report before adding one, and add it for that company
alone, under `concept_overrides`.

A report whose cover page states the wrong fiscal year stops with `calendar_conflict`. If the company's other
reports prove the mistake, write the correction and the reason in `config/fiscal_labels.yaml` and run
`wi extract-facts --retry-failed`. One is there: Oracle's 10-Q for August 2026.

## 4. Check the figures against the printed reports

Save the PDF of each report from the company's own investor site as
`$WI_DATA/evidence/TICKER/ACCESSION.pdf`. The program reads PDFs with `pdftotext`
(`brew install poppler`). Then, for each report:

```bash
wi read-printed --accession ACCESSION --pdf TICKER/ACCESSION.pdf --url ADDRESS --evidence "$WI_DATA/evidence"
```

It takes the amounts from the printed statements, never from the XBRL, and writes them to
`config/validation/`. If it says `no printed row found for`, look at the PDF:

- the statement prints the figure in other words: add them to the figure's `labels` in
  `config/validation.yaml`, remove the file that was just written, and read again;
- the statement does not print it: leave it. The figure stays marked as unchecked.

For revenue by segment, market or region, add the company's `breakdowns` to `config/validation.yaml`
in the order in which the segment note prints its columns. NVIDIA's are the example.
A segment note that prints its segments as rows is not read yet: those amounts then say
`REQUIRES REVIEW` in the report, and the reader needs a code change for that company.

```bash
wi validate --evidence "$WI_DATA/evidence" --out "$WI_DATA/reports/TICKER"
```

`contradicted` stops the work: open the printed page, and find out which side is wrong. Never
change a printed value to fit.

**What this proves.** Two programs read two documents and agree. Such a figure is `provisional`. It
becomes `validated` only through two people ([first-company-validation.md](first-company-validation.md)),
whose transcription replaces the program's.

## 5. The company's report

```bash
wi company-report TICKER --evidence "$WI_DATA/evidence" --out "$WI_DATA/reports/TICKER"
```

It writes three files and exits with 1 if a printed table differs:

| File | Holds |
|---|---|
| `report.md` | Ten sections: tables and calculated statements by code, and the notes |
| `evidence.md` | Every id of the tables, with its exact value and the filed facts it comes from |
| `cross-checks.md` | Margins, breakdowns and calculated quarters beside the tables that print them |

Without notes the tables are complete, and what management says is missing. The notes are in
`config/notes/TICKER.yaml`: what the filings say in words, readings of it, and hypotheses. Each names a
page and a few words on it. Write them to the [editorial standard](editorial-standard.md). The command refuses all of them if those words are not there, or if a
number is on no cited page and in no stored figure that the note names. It cannot tell whether a page
was read rightly. **A person has to read the notes against the pages**; `written_by` must say who wrote
them.

## 6. When a new filing arrives

Collect it (step 1), then repeat steps 2 to 5. Only what the new filing touches is worked out again:
the older filings are not read twice, and values that change are ended and kept as history. Quarters
that waited for this filing (`needs_review`) are settled by it. Bring the notes up to date by hand: they
speak of "the latest quarter".

## 7. Proof that nothing depends on the order

Done for NVIDIA on 2026-12-28, in two databases that were dropped afterwards. All five filings at once, and
four first and the fifth later, gave the same 4,233 facts, 174 coverage cells and 270 current metrics as the
campaign's database, value for value. Repeating the stages on the campaign's database added nothing.

## NVIDIA, to compare with

| | |
|---|---|
| Filings | 5: four 10-Qs and one 10-K, periods ended October 2025 to October 2026 |
| Facts used, rejected, left out | 4,233, 0, 154 (typed dimensions) |
| Quarters worked out as differences | 54 |
| Printed amounts read from the statements | 254, none contradicted |
| Cells of other printed tables | 387: 352 agree, 16 differ in the last digit of a percentage that was rounded to add up, 19 are not tagged in a report that was read |
| Not available | Diluted EPS and diluted shares of Q4 FY2026: no filing tags them, and they cannot be subtracted |
| Validated by people | None |

## The five others, loaded together on 2026-12-28

13 filings each, periods ended from the third calendar quarter of 2023 to that of 2026 (Oracle: November 2023 to
November 2026). Nothing was rejected, and the metrics below are over all quarters.

| | MSFT | AMZN | ORCL | CAT | JPM |
|---|---|---|---|---|---|
| Facts | 15,948 | 12,816 | 11,300 | 32,972 | 86,837 |
| Metrics with a value | 361 | 344 | 339 | 343 | 161 |
| Metrics with a missing input | 115 | 132 | 137 | 133 | 43 |
| Metrics that do not apply | 68 | 68 | 68 | 68 | 340 |

Never available, because no single tag holds the amount: total and net debt at MSFT, AMZN and CAT, research and
development at AMZN, gross profit at ORCL. The other gaps are the first quarters, which have no year before them, and
diluted shares in fourth quarters. Oracle's reports need the correction named above.
