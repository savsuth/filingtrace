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
- [Scope and limits](#scope-and-limits)
- [Try it on your computer](#try-it-on-your-computer)
- [Development setup](#development-setup)
- [Running the tests](#running-the-tests)
- [Usage](#usage)
- [Deployment](#deployment)
- [Built Using](#built-using)
- [Troubleshooting](#troubleshooting)
- [Authors](#authors)
- [Acknowledgements](#acknowledgements)

## About

FilingTrace reads the quarterly and annual reports (Forms 10-Q and 10-K) that companies file with
the U.S. Securities and Exchange Commission, calculates standard financial measures, and publishes
company reports, peer comparisons and weekly briefings.

- **Traceable figures.** Every figure leads to its formula, its inputs and the filing they come from.
- **Calculated by code.** Python computes all measures with exact decimal arithmetic. The live demo uses
  no language model.
- **Labelled statements.** Each statement is marked as a fact, a calculated value, an interpretation
  or a hypothesis.
- **Missing data stays missing.** A figure that the filings do not support is withheld, with the reason, and
  is never shown as zero.
- **History is kept.** Restated amounts do not overwrite the original ones, and a past briefing shows what
  was known at the time.
- **Careful access to SEC.** Requests are spaced, limited by a budget, and recorded in a tamper-evident log.

Every calculated figure opens a page like this one:

![Evidence page: formula, inputs and links to the SEC filing](docs/images/evidence.png)

Companies are compared for the same calendar period, although their fiscal years differ:

![Peer comparison: revenue growth of six companies](docs/images/peers.png)

The project was first called weekly-intel. The folder, the Python package, the containers
and the older documents keep that name.

The full design, decisions and roadmap are in [PLAN.md](PLAN.md); diagrams are
in [docs/diagrams](docs/diagrams) (open the HTML files in a browser).

Repository layout:

| Path | Contents |
|---|---|
| `backend/` | Python package `weekly_intel`: pipeline, FastAPI API, Alembic migrations, tests |
| `frontend/` | Next.js App Router frontend (TypeScript, Tailwind CSS, shadcn/ui, Recharts) |
| `config/` | The 20 companies, peer groups, metric definitions, tracked hypotheses and validation rules |
| `contracts/openapi.json` | The API contract; frontend types are generated from it |
| `deploy/` | Docker Compose files, Caddy configuration, PostgreSQL role setup, weekly timer |

## Scope and limits

- The live demo covers six companies (NVIDIA, Microsoft, Amazon, Oracle, Caterpillar and JPMorgan Chase)
  and 70 filings, up to December 2026.
- New filings are not collected automatically yet.
- **Adding your own company is not supported yet.** Real collection is limited to these six companies. It is
  the next planned feature.
- NVIDIA's figures were matched to its printed statements by automated comparison. Those of the other five
  companies come from their tagged filing data and were not compared with print. No figure has been
  reviewed by a person.
- This project does not provide investment advice.

## Try it on your computer

The repository includes a generator for six invented companies with 40 invented filings, so the whole
application runs without contacting SEC. It needs Git and Docker with Compose v2.

1. Get the code and create the settings file. The example passwords are enough for a local trial:

   ```bash
   git clone https://github.com/savsuth/filingtrace.git
   cd filingtrace
   cp .env.example .env
   ```

2. Build the two images and start the database:

   ```bash
   deploy/build.sh
   docker compose -p filingtrace-demo --env-file .env -f deploy/compose.yaml build web
   docker compose -p filingtrace-demo --env-file .env -f deploy/compose.yaml up -d db migrate
   ```

3. Create and load the invented filings:

   ```bash
   docker compose -p filingtrace-demo --env-file .env -f deploy/compose.yaml --profile pipeline run --rm pipeline sh -c "wi synthetic write --out /tmp/data && WI_CONFIG_DIR=/tmp/data/config wi synthetic load --data /tmp/data"
   ```

4. Start the site and open http://localhost:18080:

   ```bash
   WI_HTTP_PORT=18080 docker compose -p filingtrace-demo --env-file .env -f deploy/compose.yaml up -d
   ```

To remove the demo and its data:

```bash
docker compose -p filingtrace-demo --env-file .env -f deploy/compose.yaml down -v
```

## Development setup

### Prerequisites

| Tool | Version |
|---|---|
| Docker with Compose v2 | Docker 28.3, Compose 2.38 |
| uv | 0.13.1 |
| Python | 3.14 (3.12 also supported); uv can install it: `uv python install 3.14` |
| Node.js | 26 (LTS); Next.js 16.5 requires at least 20.9 |

### Installing

1. Create the local environment file and replace every `change-me` value:

   ```bash
   cp .env.example .env
   ```

2. Start PostgreSQL 18 (published on `127.0.0.1:55432` for local tools and tests):

   ```bash
   docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d db
   ```

3. Install the backend and apply the migrations:

   ```bash
   cd backend
   uv sync
   export WI_DATABASE_URL="postgresql+psycopg://weekly_intel:<POSTGRES_PASSWORD>@127.0.0.1:55432/weekly_intel"
   uv run alembic upgrade head
   uv run wi db check
   ```

4. Install the frontend and generate API types:

   ```bash
   cd frontend
   npm ci
   npm run gen:api
   ```

5. Run both in development mode, in two terminals:

   ```bash
   cd backend && uv run uvicorn weekly_intel.api.app:create_app --factory --reload
   ```

   ```bash
   cd frontend && npm run dev
   ```

   Open http://localhost:3000.

## Running the tests

### Backend (pytest, real PostgreSQL)

Database tests create and drop their own databases on the running server. Point
them at a superuser connection to the `postgres` database:

```bash
cd backend
export WI_TEST_ADMIN_DATABASE_URL="postgresql+psycopg://weekly_intel:<POSTGRES_PASSWORD>@127.0.0.1:55432/postgres"
uv run pytest
```

Without a database, run only the unit tests: `uv run pytest -m "not db"`.
Database tests fail (they do not skip) when the variable is missing.

To test the Python 3.12 floor in a separate environment:

```bash
cd backend
UV_PROJECT_ENVIRONMENT=.venv312 uv sync --python 3.12
.venv312/bin/pytest
```

### End-to-end tests (Playwright)

Playwright starts the FastAPI backend, on a synthetic database that it creates and
drops, and the production Next.js standalone server. It needs
`WI_TEST_ADMIN_DATABASE_URL` as above:

```bash
cd frontend
npx playwright install chromium
npm run build
npm run test:e2e
```

### Coding style and types

```bash
cd backend && uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright
cd frontend && npm run lint && npm run typecheck && npm run check:api
```

`npm run check:api` fails when `frontend/lib/api/schema.ts` is out of date with
`contracts/openapi.json`, and the backend test suite fails when
`contracts/openapi.json` is out of date with the code. After changing the API:

```bash
cd backend && uv run wi openapi --out ../contracts/openapi.json
cd frontend && npm run gen:api
```

## Usage

The pipeline from stored filings to the weekly briefing, and a synthetic dataset to try
it with, are described in [docs/product.md](docs/product.md). How a filing is
turned into a figure and the figure checked against a printed statement is in
[docs/validation.md](docs/validation.md). What was tested how, and what is open, is in
[docs/release-gate.md](docs/release-gate.md); the first real collection is in
[docs/first-campaign.md](docs/first-campaign.md); what is kept on disk is in
[docs/storage.md](docs/storage.md). Basic checks:

```bash
cd backend
WI_CONFIG_DIR=../config uv run wi config check   # validate the 20-company universe
uv run wi db check                               # database version and schema revision
uv run wi openapi --out ../contracts/openapi.json
```

The companies and peer groups are listed in `config/universe.yaml`. Collecting real filings for a company
beyond the first six also needs a collection plan ([company-onboarding.md](docs/company-onboarding.md)).

## Deployment

`deploy/send.sh` puts the site on one server with HTTPS, with or without a password
([how](docs/hosting.md)). The whole stack also runs locally with Docker Compose, in the
same shape:

```bash
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d --build
```

| Service | Role |
|---|---|
| `db` | PostgreSQL 18; creates the `weekly_intel_pipeline` and `weekly_intel_api` roles on first start |
| `migrate` | One-shot `alembic upgrade head` before the API starts |
| `api` | FastAPI on uvicorn, connected as the read-only `wi_api` user |
| `web` | Next.js standalone server |
| `proxy` | Caddy on http://localhost:8080: `/api/*` to the API, everything else to the frontend |
| `pipeline` | One-shot pipeline commands (profile `pipeline`), connected as `wi_pipeline` |

Example one-shot command: `docker compose --env-file .env -f deploy/compose.yaml --profile pipeline run --rm pipeline wi db check`.

The weekly run is a systemd timer in `deploy/systemd` ([how to install
it](docs/product.md#every-monday)). It is for the computer that holds the real data, not for
the server that shows a copy.

## Built Using

- [FastAPI](https://fastapi.tiangolo.com/), [SQLAlchemy](https://www.sqlalchemy.org/) 2.1, [Alembic](https://alembic.sqlalchemy.org/), [psycopg](https://www.psycopg.org/) 3, [Pydantic](https://docs.pydantic.dev/) 2
- [PostgreSQL](https://www.postgresql.org/) 18
- [edgartools](https://github.com/dgunning/edgartools), [httpx2](https://github.com/pydantic/httpx2), the [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python)
- [Next.js](https://nextjs.org/) 16, [React](https://react.dev/) 19, [Tailwind CSS](https://tailwindcss.com/) 4, [shadcn/ui](https://ui.shadcn.com/), [Recharts](https://recharts.org/) 3, [openapi-typescript](https://openapi-ts.dev/)
- [Caddy](https://caddyserver.com/), Docker Compose
- pytest, vcrpy, Playwright, Ruff, Pyright

## Troubleshooting

**`ModuleNotFoundError: No module named 'weekly_intel'` on macOS.** Python 3.13
and later skip `.pth` files that carry the macOS "hidden" flag, and some macOS
setups set that flag on files uv writes. Clear it:

```bash
chflags nohidden backend/.venv/lib/python3.*/site-packages/*.pth
```

This happens when the repository sits in an iCloud-synced folder (for example
`~/Documents` with "Desktop & Documents" sync on), which can set the flag again
later. The test suite is not affected (pytest imports from `src/` directly). For
the CLI, either rerun the command above or keep the virtual environment outside
the synced folder, for example `export UV_PROJECT_ENVIRONMENT=~/.venvs/weekly-intel`.

**Database tests fail immediately.** Set `WI_TEST_ADMIN_DATABASE_URL` (see
above) or run `uv run pytest -m "not db"`.

## Authors

[Aasav Suthar](https://github.com/savsuth)

## Acknowledgements

- Financial data: U.S. Securities and Exchange Commission (EDGAR). Automated
  access follows the SEC's fair-access policy with a declared User-Agent.

Licensed under the [MIT License](LICENSE).
