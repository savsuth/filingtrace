# The first real campaign, step by step

From a contact address to a briefing on six companies: NVIDIA, Microsoft, Amazon, Oracle,
Caterpillar and JPMorgan Chase.

**State on 2026-12-23.** Everything that can be tried without SEC has been tried on invented
documents. **No real request has been made, no authorization exists, and no figure is validated.**
Steps 1 to 5 send nothing to SEC. Step 6 is the first one that does, and it cannot start without a file
that only you can write.

Do the steps in order, from the repository root. `CAMPAIGN` and `DATE` are for you to choose in
step 4; everything else in capitals or `<...>` comes from an earlier step. Why each safeguard
exists is in [real-execution.md](spikes/real-execution.md).

## What you decide

| Decision | When | Recommended |
|---|---|---|
| The contact SEC sees with every request | Step 1 | Your own name and an address you read |
| Which database holds the real data | Step 2 | A server of its own, as below. **The ledger is tied to the server it is created with, for good** |
| Campaign name and cutoff date | Step 4 | `six-companies-1`, and the date of the day you run it |
| Whether to authorize the plan | Step 5 | Only after reading it. Valid for one run and at most seven days |
| Which mappings to approve | After step 10 | None before two people have checked real pages |

## 1. Contact and machine

Runs on this Mac itself, not in a container: containers are not supported for real requests.

1. In `.env`, replace the placeholder in `WI_SEC_USER_AGENT` by `<name> <contact email>`. A placeholder, an example
   domain or a missing address is refused.
2. Have at least 25 GiB of free disk. Below 20 GiB the run does not start, or stops.
3. Turn on Docker. Keep the Mac awake and plugged in during step 6.
4. Commit or set aside code changes, and **change no code from step 4 until the run is
   complete**: the plan's hash covers the planning code.

Load the settings. Do this in **every** new terminal:

```bash
. deploy/campaign-env.sh
```

Expect `campaign settings: database on port 55433, data in ...`. It prints no secret.

## 2. Database

The product that already runs on port 8080 has its own, older database. This campaign gets a
separate server and touches nothing there:

```bash
docker compose -p weekly-intel-real --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml up -d --wait db
```

```bash
(cd backend && alembic upgrade head)
```

```bash
wi db check
```

Expect `ok: PostgreSQL 18..., schema revision 0007`.

```bash
wi config check
```

Expect `ok: 20 enabled companies, 9 peer groups`.

**Never** run `docker compose -p weekly-intel-real down -v`: `-v` deletes this database, and with
it the only server the ledger accepts.

## 3. Directories and ledger

```bash
mkdir -p -m 700 "$WI_DATA" "$WI_SPIKE_A_ROOT"
```

```bash
wi spike-a ledger --create
```

Expect `ledger:` with an id and a path under `~/Library/Application Support/weekly-intel/sec`,
`genesis:`, `paused: no`, `unanswered: 0`, `revoked: none`. Once only. Later,
`wi spike-a ledger` shows the same without creating anything.

## 4. Look at the plan

```bash
wi spike-a plan
```

Expect an estimate of 444 requests for 96 filings, a limit of 600, and stage 2 waiting for NVIDIA's next 10-K. It is an
estimate; the run finds the exact number after reading every listing and schema, about 210
requests, and before any large file.

```bash
wi spike-a describe-plan --campaign CAMPAIGN --as-of DATE
```

Expect the plan, its `plan_hash`, and a template for the authorization. Read the companies, forms, window,
hosts and limits. Printing the plan authorizes nothing. Repeat the command: the hash must be the same.

## 5. Authorize it (only you)

No program and no assistant writes this file.

1. Copy the template into `authorization.json` in `$WI_DATA`.
2. Fill in `authorization_id` (new; 8 to 64 lowercase letters, digits, hyphens), `created_at` and
   `expires_at` (with a time zone, at most seven days apart), `max_requests` (at most 600), and
   set `permit_real_execution` to `true`. Change nothing else.
3. Nobody else may be able to change it:

```bash
chmod 600 "$WI_DATA/authorization.json"
```

To withdraw it at any time, also during the run:

```bash
wi spike-a revoke AUTHORIZATION_ID
```

## 6. Collect

**This is the step that sends real requests to SEC.** Campaign and date are exactly those of step 4:

```bash
wi spike-a run --real --authorization "$WI_DATA/authorization.json" --campaign CAMPAIGN --as-of DATE
```

About two minutes, at five requests per second at most. It prints the run's id. Look at it in any terminal, during or after:

```bash
wi spike-a inspect RUN
```

| `result` | Meaning | What to do |
|---|---|---|
| `COMPLETE` | Every planned request was answered. Exit code 0 | Go on. Read `gaps` first: they are documents SEC does not have |
| `UNFINISHED` | Interrupted, or stopped for a reason that can pass | Remove the reason, then resume, below |
| `CLOSED INCOMPLETE` | The limit, a 403, or another stop that needs a person | Stop. This campaign is over and cannot be packaged. `wi spike-a dependencies RUN` says what is missing. A new plan needs a new campaign and a new authorization |

```bash
wi spike-a resume RUN --real --authorization "$WI_DATA/authorization.json"
```

```bash
wi spike-a dependencies RUN
```

Expect `complete` for every filing. `not listed` or `missing` means that SEC does not have a document:
that filing's facts will stay unresolved, and more collecting does not help.

Back up now, before anything else (last section). These documents cost the campaign's budget.

## 7. Standard taxonomies (by hand)

```bash
wi bridge inspect --run "$WI_SPIKE_A_ROOT/runs/RUN"
```

Before this step every filing is expected to read `refused: taxonomy_unresolved`, with
`missing_schema` and a URL. That is right: a standard definition is never guessed and never
fetched. At its end the command lists the standard documents to supply.

For each one: find the taxonomy package of that year at its publisher (FASB for `us-gaap` and
`srt`, SEC for `dei`, `ecd`, `country` and others, XBRL International for `xbrl.org`), download it in a
browser, unpack it, and add it with the address its files are published at:

```bash
wi taxonomy add --from DIRECTORY --base-url URL
```

Expect `ok: N new documents, M in ...`. Run `wi bridge inspect` again, and repeat until nothing
is listed: added documents can name further ones. A filing that still reads `unsupported` or `invalid` needs a
code change, not more files. Write it down; the others go on without it.

## 8. From documents to numbers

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

Expect `ok:` from each, with the number of packages, of new filings, and of filings read and failed. `coverage`
shows for every company what is present and why the rest is not. All commands can be repeated:
the second time, nothing is new.

If filings failed only because a standard document was missing, add it as in step 7, then:

```bash
wi extract-facts --retry-failed
```

```bash
wi compute
```

Fourteen of the twenty configured companies have no filings yet and stay empty. That is right.

## 9. First briefing

```bash
wi briefing --out "$WI_DATA/briefing.md"
```

Expect `ok: briefing for ...`, provisional, with every figure unvalidated. It says so itself. Use it to look
for mistakes, not for decisions. Without `--ai` nothing is sent to anyone.

## 10. Two people check one company

[first-company-validation.md](first-company-validation.md), part 2: Microsoft, one 10-K and one 10-Q. Its
part 1 is a rehearsal on invented data and can be done **today**, before any of the above. It uses its own
database and settings, so use a separate terminal.

```bash
wi validate --out "$WI_DATA/validation-1"
```

Before anybody has transcribed a page, every figure is `awaiting evidence`. Afterwards read `reconciliation.md`.
Then publish again (step 9): the briefing takes over what was found.

## When something goes wrong

Every refusal says why and sends nothing. More cases: [real-execution.md](spikes/real-execution.md), section 7.

| You see | Do |
|---|---|
| `ModuleNotFoundError: weekly_intel` | Load the settings again (step 1) |
| `WI_SEC_USER_AGENT ...` | Correct `.env`, load the settings again |
| Database does not answer, or `lock` | Start it as in step 2. Then resume |
| `plan_hash differs` | The code, date, campaign or ledger changed since step 4. Repeat steps 4 and 5; never edit the hash |
| Authorization expired or revoked in the run | A new one for the same plan, new id; then resume |
| `request_budget` | The plan does not fit into 600. The campaign is closed. Reduce the plan, never the limit (`spike-a-execution.md`, section 4) |
| 403 | SEC refused. Wait at least ten minutes, find out why, and do not start again at once |
| `paused: yes` | Wait. The pause outlives restarts, and nothing shortens it |
| Mac slept, crashed or lost its network | `inspect`, then `resume`. An unanswered request counts as sent |
| Ledger damaged, missing or with another database | Stop, and touch nothing. It is the record of what was sent |
| `cannot be packaged` | The run is not complete. See step 6 |
| `contradicted` | Look at the printed page first. Never change a transcription to fit |

## What to keep

None of this is under version control except `config/validation/`. Copy it to another disk after steps 6, 8 and 10.

| What | Where | If lost |
|---|---|---|
| The run and its documents | `$WI_SPIKE_A_ROOT` | A new campaign |
| The ledger | `~/Library/Application Support/weekly-intel/sec` | No proof of what was sent. Never delete or edit it |
| The authorization, and the printed plan | `$WI_DATA/authorization.json` | No proof of what was allowed |
| The database | Docker volume `weekly-intel-real_pgdata` | Numbers can be made again; the ledger refuses another server |
| Stored filings and packages | `$WI_DATA/documents`, `$WI_DATA/packages` | Made again from the run |
| Standard taxonomies, and where each came from | `$WI_DATA/taxonomies` | Download again |
| Saved pages of the reports | `data/evidence` | Every review is out of date |
| Transcriptions and reviews | `config/validation/` | Commit them |
| Reports and briefings | `$WI_DATA` | Made again |

The database as one file:

```bash
docker compose -p weekly-intel-real --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$WI_DATA/database.dump"
```
