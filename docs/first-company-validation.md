# First validation exercise: one company, one 10-K, one 10-Q

A guide for two people who do not know the program. One reads numbers from a printed report and
writes them down. The other checks that work. The program then says whether its own numbers agree.

**State on 2026-12-28.** Nobody has done this on a real report, and no figure is validated. Part 1 is a
rehearsal on invented data. Part 2 can be done today with NVIDIA's reports, which are stored: use
its 10-K for January 2026 and its 10-Q for April 2026 where this guide says Microsoft. The PDFs are in
`$WI_DATA/evidence/nvda`. The transcriber must not have seen the program's numbers.

## The company: Microsoft (MSFT)

Chosen from the configuration alone, because no filing has been read:

- Its fiscal year ends on the last day of June and is not counted in weeks. NVIDIA's has 52 or 53
  weeks, so a quarter can have 14 weeks, and its stock splits change earlier amounts per share.
- Of the six companies of the first collection it has the fewest open questions in
  `config/validation.yaml`: only that its fiscal year carries the next calendar year's number. Amazon
  and Oracle have open questions about which rows they print, Caterpillar has a finance business, and
  JPMorgan Chase is a bank, for which many figures do not apply.
- It is a `standard` company, so every figure is asked for.

Whether its statements really print each figure is not known yet. The form says to delete what the
statement does not print.

The two reports: the latest 10-K that was collected, and the 10-Q for the quarter right after it. A
figure needs an annual and a quarterly report. If another collected report changes one of the
amounts, the program says so (`other vintage`), and that report has to be transcribed too.

## The people

| Who | Does | Must not |
|---|---|---|
| **Operator** | Runs the program, saves the pages, makes the form and the sheet, starts the comparison | Tell the transcriber any number |
| **Transcriber** | Reads the page and fills in the form | Look at the program, its reports, `config/validation/reviews/` or any website |
| **Reviewer** | Compares the transcription with the page and decides | Be the transcriber, or edit the transcription |

The operator can also be the reviewer, but not the transcriber: the operator has seen the
program's numbers. Both files are plain text. Any text editor will do, a word processor will not.
Keep the spaces at the start of each line as they are.

## Part 1: rehearsal on invented data

The company ZALDR does not exist. This shows that people and program work together. It says nothing
about any real company.

### Operator: prepare

In a new terminal, from the repository root. The rehearsal gets a database server of its own, which is
deleted at the end. Keep it apart from the one of the real campaign:

```bash
export WI_CAMPAIGN_DB_PORT=55434 WI_DATA=/tmp/wi-rehearsal
```

```bash
. deploy/campaign-env.sh
```

```bash
docker compose -p weekly-intel-rehearsal --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d --wait db
```

```bash
(cd backend && alembic upgrade head)
```

Then the invented data:

```bash
wi synthetic write --out /tmp/wi-data
```

```bash
export WI_CONFIG_DIR=/tmp/wi-data/config WI_TAXONOMIES_DIR=/tmp/wi-data/taxonomies
```

```bash
wi synthetic load --data /tmp/wi-data
```

The invented data comes with finished transcriptions. Remove the one for ZALDR, so that there is
something to do:

```bash
rm /tmp/wi-data/config/validation/ZALDR.yaml
```

Make the form for the 10-K of 2025:

```bash
wi transcription-template --accession 9999999901-26-000008 --page 9999999901/9999999901-26-000008/zaldr-20251231.htm --comparatives --evidence /tmp/wi-data/filings
```

Make the form for the 10-Q of the first quarter of 2026:

```bash
wi transcription-template --accession 9999999901-26-000009 --page 9999999901/9999999901-26-000009/zaldr-20260331.htm --comparatives --evidence /tmp/wi-data/filings
```

Give the transcriber the two forms, `/tmp/wi-data/filings/ZALDR.<accession>.yaml`, and the two pages.

### Transcriber: fill in and hand in

1. Open the page in a browser and the form in a text editor. Read the top of the form: it explains
   every field.
2. Write your name and the date.
3. Go through the entries. Each one names a figure and a period. Find the row, then the column
   whose heading has exactly those dates, and copy what you see:

   ```yaml
      - figure: revenue
        label: <the words at the start of the row>
        where: <title of the statement, page number>
        printed: "<the number exactly as printed>"
        scale: 1000000
        unit: USD
        outflow: false
        vintage: first_reported
        start: 2025-01-01
        end: 2025-12-31
   ```

   Units, dates and vintage are filled in. The invented page says "In millions", so the scale is
   1000000, and 1 for the amount per share. One row, purchases of property, is money paid out and
   stands in parentheses: copy the parentheses and write `outflow: true`. Everywhere else it is
   `false`.
4. Delete an entry, from `- figure` to `end`, that the page does not print.
5. Check your work as often as you like. Every line it prints is something to look at again:

   ```bash
   wi validation-check /tmp/wi-data/filings/ZALDR.9999999901-26-000008.yaml --evidence /tmp/wi-data/filings
   ```

   It compares with the page only. It does not know whether you read the right column, so look at the
   dates twice.
6. When it says `complete`, hand it in by adding `--submit`. Do the same for the second form. The
   copy that was handed in cannot be edited, and it is never replaced.

### Operator: make the review sheets

```bash
wi review-sheet ZALDR.9999999901-26-000008.yaml --evidence /tmp/wi-data/filings
```

```bash
wi review-sheet ZALDR.9999999901-26-000009.yaml --evidence /tmp/wi-data/filings
```

Give the reviewer the sheets, in `/tmp/wi-data/config/validation/reviews/`, and the pages. The
sheets show the program's numbers, so the transcriber must not see them.

### Reviewer: decide

1. For every entry, find the row and the column on the page yourself. Then compare them with the
   lines `page` and `as printed` of the sheet. Look at the line `program` last.
2. Write `decision: approve`, or `decision: reject` with the `discrepancy` and a note that says what the
   page prints. Leave `pending` if you are not sure. The top of the sheet lists the discrepancies.
3. If the transcription is right and the program differs, approve it with
   `discrepancy: program_differs`. That is an error of the program, and finding it is the purpose of
   this exercise. Do not try to make the two agree.
4. Decide on the whole at the top (`decision: approve`), and write your name, the date and the time.
   Without this, nothing is approved.
5. Check the sheet. It lists what is still pending:

   ```bash
   wi validation-check /tmp/wi-data/config/validation/reviews/ZALDR.9999999901-26-000008.review.yaml --evidence /tmp/wi-data/filings
   ```

### Operator: compare

```bash
wi validate --evidence /tmp/wi-data/filings --out /tmp/wi-report
```

Read `/tmp/wi-report/reconciliation.md`: every printed amount beside the program's, with the
difference. In `/tmp/wi-report/validation.md`, under ZALDR, every figure is `reconciled synthetic` if
both people made no mistake. It never says `validated` for invented data.

### Try to break it

Do these before the real exercise, so that you have seen what the program says:

| Do this | Expect |
|---|---|
| Fill in one number from the neighbouring column, and approve it | A mismatch in `reconciliation.md`, and `wi validate` ends with an error |
| Leave one decision at `pending` | That figure is `review pending`; the others are not held back |
| Add a space to a transcription that was reviewed (its copy is read-only: allow writing first) | `review out of date` for all its figures |
| Add a space to a saved page | The same, and `evidence not found` |
| Write the transcriber's name as the reviewer | `wi validate` refuses |
| Run any of the commands a second time | It refuses, or takes a new file name. Nothing is replaced |

### Clean up

This deletes the rehearsal's database and nothing else. Close the terminal afterwards:

```bash
docker compose -p weekly-intel-rehearsal --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml down -v
```

## Part 2: Microsoft

Only after a real collection run was completed, packaged and read
([validation.md](validation.md), sections 1 and 2). `<...>` is for you to fill in: no accession number,
row label or amount is given here, because none is known yet.

1. **Operator.** Use the configuration and database of the campaign, not those of the rehearsal: open a new
   terminal and load `. deploy/campaign-env.sh` ([first-campaign.md](first-campaign.md), step 1). List the reports and take the accession
   numbers of the latest 10-K of MSFT and of the 10-Q after it:

   ```bash
   wi bridge inspect --run "$WI_SPIKE_A_ROOT/runs/RUN"
   ```

2. **Operator.** For each of the two, open the report itself on the SEC's website in a browser, starting
   from its accession number, and save the main document as one HTML file, without changing it, in
   `data/evidence/MSFT/`. A PDF or a picture cannot be checked. `data/` is not under version control,
   so keep a copy of both pages elsewhere.
3. **Operator.** Make a form for each:

   ```bash
   wi transcription-template --accession <accession number> --page MSFT/<saved page>.htm --comparatives
   ```

4. **Transcriber.** As in the rehearsal: fill in, check, hand in. Three things are different:
   - Compare the form, the period and the company with the first page of the report.
   - The figures stand in three statements: income, balance sheet, cash flows. Read the scale at the
     top of **each**, and look for words about shares and amounts per share.
   - A year-earlier column that is headed restated, revised, recast or adjusted is
     `vintage: restated`.
5. **Operator.** `wi review-sheet MSFT.<accession number>.yaml` for each.
6. **Reviewer.** As in the rehearsal. Where the sheet says `ANOTHER AMOUNT`, another report gives a
   different number for the same period. Say in the notes whether the page explains it.
7. **Operator.** Compare, and commit `config/validation/`:

   ```bash
   wi validate --out <report directory>
   ```

### If the reviewer rejects something

The reviewer tells the transcriber which entry and what kind of mistake, **not** the program's number.
The transcriber reads the page again and corrects their own form in `data/evidence/`. At its top they
remove the first `#` of the lines `corrects`, `file` and `reason`, and write the reason. Then they check it and hand
it in again. It gets the name `MSFT.<accession number>.2.yaml`, the old one stays, and the operator makes a
new sheet. The reviewer decides on every entry again.

### What the result means

| Result | Next |
|---|---|
| `reconciled` | Page and program agree and the review is complete. Only the approval of the mapping is missing |
| `contradicted` | The program is wrong, or both people were. Look at the page first. Do not change the transcription to fit |
| `unresolved` | The reason says what could not be matched, for example a row under another tag |
| `awaiting evidence` | The statement does not print the figure |

A person then approves the mapping of each figure that is `reconciled`, by changing `mapping` to
`approved` in `config/validation.yaml`. That line holds for **every** company, so read the limits
written beside it first. Only then can a figure of Microsoft be `validated`, and only for the periods
of these two reports. The other companies stay unvalidated until their own reports are transcribed.

## What this does not show

- Who somebody is. The names are what people wrote.
- That two people did not make the same mistake. It becomes visible only if the program differs.
- Anything about periods that were not transcribed.
- That the saved page is what the SEC published. The hash shows that it did not change since the form
  was made. Compare it with the website if in doubt.
