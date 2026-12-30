<h1 align="center">FilingTrace</h1>

<p align="center">
Evidence-backed company and industry intelligence from public filings.
<br>
Status: 70 real filings of six companies loaded. NVIDIA's figures match its printed statements; the other five are not checked against print. No figure is validated by people yet.
</p>

---

## Table of Contents

- [About](#about)
- [Getting Started](#getting-started)
- [Running the tests](#running-the-tests)
- [Usage](#usage)
- [Deployment](#deployment)
- [Built Using](#built-using)
- [Troubleshooting](#troubleshooting)
- [Authors](#authors)
- [Acknowledgements](#acknowledgements)

## About

FilingTrace works like a research analyst rather than a news summarizer. It
collects public filings for a configured universe of companies (initially 20
S&P 500 companies), computes financial metrics deterministically, and every
Monday publishes a briefing in which each statement is labelled as a fact, a
calculated metric, an interpretation or a hypothesis, and traced to its source
filing and reporting period. Language models interpret evidence; they never
compute financial figures.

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

## Getting Started

### Prerequisites

| Tool | Version used in M0 |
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

Companies are added or changed in `config/universe.yaml`; there is no
per-company code.

## Deployment

`deploy/send.sh` puts the site on one server with HTTPS and a password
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

weekly-intel contributors.

## Acknowledgements

- Financial data: U.S. Securities and Exchange Commission (EDGAR). Automated
  access follows the SEC's fair-access policy with a declared User-Agent.
- Economic data: Federal Reserve Bank of St. Louis (FRED), from milestone M1.

Licensed under the [MIT License](LICENSE).
