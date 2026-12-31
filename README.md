<h1 align="center">FilingTrace</h1>

<p align="center">
Add U.S. public companies by ticker and compare their results, with every figure linked to its SEC filing.
<br>
<a href="https://35-227-71-242.sslip.io"><strong>Live demo</strong></a>
</p>

---

## Table of Contents

- [About](#about)
- [What it does](#what-it-does)
- [Installation](#installation)
- [Adding companies](#adding-companies)
- [How it works](#how-it-works)
- [Design principles](#design-principles)
- [Deployment](#deployment)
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

FilingTrace does that work for the companies you choose. It downloads their quarterly and annual reports
(Forms 10-Q and 10-K), calculates standard financial measures on the same basis for every company, and shows
where each number comes from. It runs on your own computer or server and keeps itself up to date.

## What it does

**Adds any company by its ticker.** The reports of the past three years are downloaded and calculated in a few
minutes. After that, new reports are looked for once a day and added automatically.

<img src="docs/images/companies.png" alt="Companies page: the form to add a company and the list of companies" width="620">

**Shows each company in charts.** Revenue, profit, margins, cash flow, investment, debt and business segments,
quarter by quarter.

<img src="docs/images/company.png" alt="Company page: latest figures and quarterly revenue and profit" width="620">

**Compares companies.** Choose the companies and a measure, or see all measures side by side for the same
calendar period.

<img src="docs/images/peers.png" alt="Peer comparison: revenue growth of four chosen companies" width="620">

**Finds shared trends and risks.** Trends across companies, differences between them, and unfavorable
combinations of measures.

<img src="docs/images/intelligence.png" alt="Intelligence: developments shared by several companies" width="620">

**Shows the evidence.** Every figure leads to its formula, its inputs and the filing they come from.

<img src="docs/images/evidence.png" alt="Evidence: formula, inputs and links to the SEC filing" width="620">

**Publishes briefings and reports.** The [live demo](https://35-227-71-242.sslip.io) also has weekly briefings,
company reports and hypotheses that are checked against each new quarter. They are prepared with further
commands ([docs/product.md](docs/product.md)) and are not created for a company added by its ticker.

<img src="docs/images/briefing.png" alt="Weekly briefing: executive summary with labelled statements" width="620">

## Installation

You need [Git](https://git-scm.com/downloads) and [Docker](https://docs.docker.com/get-started/get-docker/) with
Compose, and about 3 GB of disk space. It has been installed on macOS and Linux. On Windows, use WSL; this has
not been tested.

```bash
git clone https://github.com/savsuth/filingtrace.git
cd filingtrace
./start.sh
```

The first start takes a few minutes. Then open http://localhost:8080.

To update, run `git pull` and `./start.sh` again. To stop, run `docker compose stop`. The companies and everything
downloaded are kept in both cases.

## Adding companies

1. Open **Companies**. The first visit asks for your name and email address, because SEC requires every automated
   program to state who runs it. They are stored in your copy and sent only to SEC. Nothing is downloaded before
   you agree.
2. Enter a ticker, such as `AMD`, and choose how many years of history to download.
3. Follow the progress on the page. When it is complete, the company appears on every page.

Add a second company to compare them. A company can be removed at any time; its reports are kept, so adding it
again needs no download.

The same can be done from a terminal:

```bash
docker compose exec updater wi add AMD
```

[docs/adding-companies.md](docs/adding-companies.md) describes the daily check, the request limits and all
commands.

## How it works

1. **Collect.** Filings are downloaded from SEC at no more than five requests a second, half of what SEC allows.
   Each request is recorded in a tamper-evident log.
2. **Extract.** The tagged data in each filing (XBRL) is read into individual facts, each with its
   period, unit and source. A filing that cannot be trusted is rejected as a whole.
3. **Resolve periods.** Fiscal calendars are aligned. Quarters that are not reported separately,
   such as the fourth, are calculated from the annual and nine-month amounts.
4. **Calculate.** 32 measures, including growth, margins, free cash flow and leverage, are computed with
   exact decimal arithmetic.
5. **Compare.** A change is reported only above a set threshold. A trend counts as shared only if at least
   three companies are comparable and at least two thirds of them moved in the same direction.
6. **Publish.** The stored figures are served through a read-only API to the website.

## Design principles

- **Calculated by code.** No language model calculates a figure, and none is needed to run it.
- **Missing data stays missing.** A figure that the filings do not support is withheld, with the reason, and is
  never shown as zero.
- **History is kept.** Restated amounts do not overwrite the original ones, and a past briefing shows what
  was known at the time.
- **Your copy is yours.** It depends on no other server than SEC's and those of the publishers of the accounting
  definitions.

## Deployment

The live demo is deployed on a cloud server with Docker Compose and HTTPS. You can host your own copy with any
provider you choose. A published copy is read-only until you set an owner password, and only a visitor who enters
it can add or remove companies.
[Publishing your copy](docs/adding-companies.md#publishing-your-copy) lists the settings.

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

More than 2,500 backend tests run against a real PostgreSQL database, and 26 browser tests cover the main
pages. The tests use invented companies and never contact SEC.

## Scope and limits

- Only companies that file Forms 10-K and 10-Q are covered. Most companies based outside the United States file
  other forms.
- Insurers, brokers and real estate companies can be added, but several measures do not suit them.
- Companies tag their figures differently. Where a tag is not recognized, the measure is shown as not available.
- The figures of an added company come from its tagged filing data and are not compared with the printed
  statements.
- The live demo is read-only and covers six companies, with 70 filings up to December 2026. NVIDIA's figures were
  matched to its printed statements by automated comparison; those of the other five were not. No figure has
  been reviewed by a person.
- This project does not provide investment advice.

## Author

[Aasav Suthar](https://github.com/savsuth)

## Acknowledgements

Financial data: U.S. Securities and Exchange Commission (EDGAR).

Licensed under the [MIT License](LICENSE).
