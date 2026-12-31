# Adding a company

Any company that files 10-K and 10-Q reports with SEC can be added by its ticker. Everything is
downloaded to the computer that runs FilingTrace, under the name and email address of the person who
runs it.

## Start

```bash
./start.sh
```

The site is then at http://localhost:8080. `WI_HTTP_PORT` in `.env` changes the port. The same command starts
it again after an update of the code; what was downloaded is kept.

| Command | What it does |
|---|---|
| `docker compose stop` | Stops everything. `docker compose start` continues |
| `docker compose logs updater` | Shows what the downloads and the daily check did |
| `docker compose down -v` | Removes the copy with everything that was downloaded. This cannot be undone |

## Once: setup

The first visit to **Companies** asks for a name and an email address, because SEC requires every
automated program to say who runs it. It shows what will be downloaded and asks for agreement. Nothing is
sent to SEC before that. The name and address are kept in the data folder, are sent to SEC only, and are
not shown on the site.

To withdraw the agreement, delete `sec-permission.json` in the data folder.

## For each company

Enter the ticker on the **Companies** page and choose how many years of past reports to download: three
unless changed, ten at most. The page shows the progress.

| Step | What happens |
|---|---|
| Look up | The ticker is found in SEC's own list |
| Download | The 10-K and 10-Q reports, about 60 requests and 60 MB for three years |
| Definitions | The standard accounting definitions that the reports use, from their publishers. Each is fetched once and shared by every company |
| Calculate | The figures are read and the measures calculated |

Adding a company again is safe. A download that stopped continues where it was, and nothing is
downloaded or recorded twice. A company is listed only when its reports have arrived.

**Remove** takes a company off the site. Its reports and figures are kept, so it can be added again without a
download.

On the **Peers** page, any of the companies can be chosen for a comparison.

## New filings

New reports are looked for once a day while the program runs. If the computer was off or asleep, it looks
soon after it is back and takes in everything filed in between. A check that finds nothing sends one
request for each company. A new report is downloaded alone; what is already here is not downloaded again. A
check that fails is tried again after an hour.

A report is taken in from the day after SEC's filing date.

## Publishing your copy

As delivered, the site can be opened only on the computer that runs it. To publish it, use a server with a
domain name that points to it and with ports 80 and 443 open. Set in `.env`, then run `./start.sh`:

| Setting | Value |
|---|---|
| `COMPOSE_FILE` | `deploy/compose.yaml:deploy/compose.own.yaml:deploy/compose.server.yaml` |
| `WI_HTTP_BIND` | `0.0.0.0` |
| `WI_HTTP_PORT` | `80` |
| `WI_OWNER_PASSWORD` | At least 12 characters. Only a visitor who enters it can add or remove a company. Without it, nobody can |
| `WI_SITE_ADDRESS` | The domain name. The HTTPS certificate is obtained and renewed for it |
| `WI_SITE_ACCESS` | `public` |
| `WI_IMAGE_TAG` | `local` |

The last three are not in `.env` yet, so add them.

## From a terminal

The same can be done without the site. `WI_DATA` names the data folder. On a Mac it must be outside
Documents and Desktop, which may be copied to iCloud.

| Command | What it does |
|---|---|
| `wi setup` | Asks for the name, the address and the agreement |
| `wi add AMD --years 5` | Adds a company |
| `wi remove AMD` | Takes it off the site |
| `wi check` | Looks for new reports once, now |
| `wi watch` | Looks once a day |
| `wi manage` | Looks once a day and serves the site's **Companies** page |

With Docker, they run inside the updater:

```bash
docker compose exec updater wi add AMD
```

## Limits that always apply

- At most five requests a second, half of what SEC allows.
- At most 1,000 requests in 24 hours, unless `wi setup --daily-requests` says otherwise.
- After a refusal by SEC, everything pauses for ten minutes.
- Definitions come only from `xbrl.fasb.org`, `www.xbrl.org` and `xbrl.sec.gov`. An address of any
  other site in a report is never opened.

## What is not covered

- Companies that file other annual reports, such as 20-F or 40-F. Most are based outside the United
  States.
- Insurers, brokers and real estate companies are read, but several measures do not suit them.
- A figure that a company tags in its own way is shown as not available, never as zero.
- Quarters of different length are not compared, such as 14 weeks with 13 or 93 days with 87. Growth is
  not shown for them.
