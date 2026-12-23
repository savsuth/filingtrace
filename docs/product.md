# From stored filings to the weekly briefing

How the product part works and how to run it. The design is in [PLAN.md](../PLAN.md); the
data model is in [ADR 0001](adr/0001-m1-data-model.md).

**State on 2026-12-23.** Everything here has run on synthetic data only. No real filing has
been collected, and the XBRL tags in `config/metrics.yaml` are expectations that Spike A has
to confirm. Until then every briefing says it is provisional.

## Try it with the synthetic dataset

Six invented companies, 40 invented filings in real XBRL form, with a restatement, a 52-week
year, a missing concept and an unreadable filing built in. Synthetic and real companies cannot
share a database, so give it its own Compose project. Pipeline commands refuse an image without
a git commit, so build it with the script, not with `up --build`:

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
| `wi validate` | Holds figures, calendars and coverage against printed statements and expectations |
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
  `needs_review`.

## The briefing

Code writes every fact and every number from a fact sheet that is stored with the briefing.
Sections 4 and 8 need interpretation and stay empty, saying so, unless a model is used.

Every statement is labelled as a fact, a calculated value, an interpretation or a hypothesis. The
last part, "What this briefing rests on", lists the reports that could not be read, were read
with incomplete definitions or are missing, the companies without data, and how far each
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
dropped, and the briefing says how many were. **No request has been made to a model yet**: the
path is tested with a double that is labelled as simulated wherever it appears.

## Hypotheses

Add one to `config/hypotheses.yaml`, which explains the format. Its test is code: four
supporting quarters in a row make it `supported`; two against make it `unsupported`, or
`reversed` if it was supported. An edited hypothesis is refused, because its history would no
longer mean what it says: add a new one.

## Every Monday

On Linux, install the timer after setting `WorkingDirectory` in the service:

```bash
sudo cp deploy/systemd/weekly-intel-weekly.* /etc/systemd/system/ && sudo systemctl enable --now weekly-intel-weekly.timer
```

With cron, `0 6 * * 1` and the `ExecStart` line of the service do the same, in the machine's
time zone. Nothing has been installed anywhere.

## Limits

- No real run has been bridged yet, and no figure is validated: [validation.md](validation.md)
  lists what is missing.
- Quarterly metrics only. A quarter known only from another tag than its comparison quarter is
  `needs_review`.
- Segments, guidance, filing text, search and macro data are not built.
