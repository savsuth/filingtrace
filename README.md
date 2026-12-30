<h1 align="center">FilingTrace</h1>

<p align="center">
Company and peer analysis from SEC filings, with every figure linked to its source.
<br>
<a href="https://35-227-71-242.sslip.io"><strong>Live demo</strong></a>
</p>

![The NVIDIA page: headline figures and quarterly charts](docs/images/company.png)

---

## Table of Contents

- [About](#about)
- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Design principles](#design-principles)
- [Built using](#built-using)
- [Repository layout](#repository-layout)
- [Testing](#testing)
- [Scope and limits](#scope-and-limits)
- [Author](#author)
- [Acknowledgements](#acknowledgements)

## About

Public companies report their results to the U.S. Securities and Exchange Commission (SEC) every
quarter. The figures are public, but comparing them over time and between companies takes work:
fiscal years differ, amounts are restated, and some quarters are never reported on their own.

FilingTrace reads the quarterly and annual reports (Forms 10-Q and 10-K), calculates standard
financial measures on the same basis for every company, and shows where each number comes from.

## What it does

- **Company pages:** quarterly history of revenue, profit, margins, cash flow and balance sheet.
- **Company reports:** a written report for each company, covering results, segments, restatements and
  what to monitor next.
- **Peer comparison:** one measure or all measures, side by side for the same calendar period.
- **Intelligence:** shared trends, differences between companies and potential risks.
- **Weekly briefings:** a summary of new filings and the changes they caused.
- **Hypotheses:** predictions recorded in advance and tested against each new quarter.
- **Evidence:** every figure leads to its formula, its inputs and the filing they come from.

![Evidence page: formula, inputs and links to the SEC filing](docs/images/evidence.png)

![Peer comparison: revenue growth of six companies](docs/images/peers.png)

## How it works

1. **Collect.** Filings are downloaded from SEC under a fixed request budget. Requests are spaced, and each
   one is recorded in a tamper-evident log.
2. **Extract.** The tagged data in each filing (XBRL) is read into individual facts, each with its
   period, unit and source. A filing that cannot be trusted is rejected as a whole.
3. **Resolve periods.** Fiscal calendars are aligned. Quarters that are not reported separately,
   such as the fourth, are calculated from the annual and nine-month amounts.
4. **Calculate.** 32 measures, including growth, margins, free cash flow and leverage, are computed with
   exact decimal arithmetic.
5. **Compare.** A change is reported only above a set threshold. A trend counts as shared only if at least
   three companies are comparable and at least two thirds of them moved in the same direction.
6. **Verify.** Figures can be compared with the printed financial statements, and each one shows how far it
   has been checked.
7. **Publish.** Briefings and reports are generated from the stored figures and served through a
   read-only API to the website.

## Design principles

- **Calculated by code.** No language model calculates a figure, and the live demo does not use one.
- **Labelled statements.** Each statement is marked as a fact, a calculated value, an interpretation or
  a hypothesis.
- **Missing data stays missing.** A figure that the filings do not support is withheld, with the reason, and is
  never shown as zero.
- **History is kept.** Restated amounts do not overwrite the original ones, and a past briefing shows what
  was known at the time.

## Built using

| Part | Technology |
|---|---|
| Pipeline and API | Python, FastAPI, SQLAlchemy, Alembic, Pydantic |
| Database | PostgreSQL |
| Website | Next.js, React, TypeScript, Tailwind CSS, shadcn/ui, Recharts |
| Packaging | Docker, Caddy |
| Quality | pytest, Playwright, Ruff, Pyright, GitHub Actions |

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | The pipeline, the API, the database migrations and their tests |
| `frontend/` | The website and its browser tests |
| `config/` | Companies, peer groups, measures, hypotheses and validation rules |
| `contracts/` | The API contract, from which the website's types are generated |
| `docs/` | Design decisions, validation method and reviews |

The package and some older documents use the project's first name, `weekly-intel`.

## Testing

More than 2,400 backend tests run against a real PostgreSQL database, and 19 browser tests cover the main
pages. The tests use invented companies and never contact SEC.

## Scope and limits

- The live demo covers NVIDIA, Microsoft, Amazon, Oracle, Caterpillar and JPMorgan Chase, with 70 filings
  up to December 2026.
- New filings are not collected automatically yet, and other companies cannot be added yet. Both are
  planned.
- NVIDIA's figures were matched to its printed statements by automated comparison. Those of the other five
  companies come from their tagged filing data and were not compared with print. No figure has been
  reviewed by a person.
- This project does not provide investment advice.

## Author

[Aasav Suthar](https://github.com/savsuth)

## Acknowledgements

Financial data: U.S. Securities and Exchange Commission (EDGAR).

Licensed under the [MIT License](LICENSE).
