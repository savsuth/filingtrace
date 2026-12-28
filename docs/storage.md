# Storage

What Weekly Intel keeps on disk, how to see it, and how it grows. Measured 2026-12-28 on the five
reports of the NVIDIA pilot unless marked as an estimate.

## See it

```bash
wi storage
```

It reads and counts, deletes nothing, and keeps one sample a day in `$WI_DATA/storage-history.jsonl`, from
which it shows the growth since the last sample and since a month ago. Every command that stores something
(`ingest`, `bridge package`, `taxonomy add`, `extract-facts`, `compute`, `briefing`, `weekly`) does the same afterwards
and prints a line starting with `storage:` if a limit is near.

| Part | Is | Limit |
|---|---|---|
| `documents` | Filings as SEC sent them, by hash. Never changed, never deleted | 4 GiB |
| `database` | The PostgreSQL database and its write-ahead log | 3 GiB |
| `taxonomies` | Standard schemas you added | 1 GiB |
| `packages` | Lists of files, and files that had to be copied | 0.5 GiB |
| `records` | Run journals, SEC ledger, authorizations, reports | 0.5 GiB |
| `cache` | Working data of the SEC library. Empty today | 0.5 GiB |
| `temporary` | Files being written, or left by a stopped program | 0.5 GiB |
| `total` | All of it | 10 GiB |
| `free` | Free disk to keep | 25 GiB |

The first warning comes at 80% of a limit. A limit only warns; it stops nothing. The 20 GiB that a
collection needs are a separate check, which does stop it and cannot be lowered.

To change limits, in GiB:

```bash
export WI_STORAGE_LIMITS="total=8,documents=3"
```

They are not in `config/`, because every file there is part of the configuration an analysis is recorded with.

## One copy of each document

A collected file, the same file in its package and the ingested document are one file on disk with three
names (hard links). All are read-only and every read checks the hash. Removing one name leaves the others.
The five NVIDIA reports take 15.6 MiB this way and took 37.8 MiB as three copies.

- Files are copied instead when the folders are on different disks, or the source can still be edited.
- One copy also means one copy to lose. **Back up `$WI_DATA` to another disk.**

## How it grows

One report brings about 3.1 MiB of documents. The database is an estimate: 2.5 KiB for each of about 850
amounts (measured on invented data, everything computed from them included), so about 2 MiB a report.
Large banks file bigger reports; allow two or three times as much for them.

| Companies | First 5 reports each | First 16 quarters each | Each further year |
|---|---|---|---|
| 1 | 0.03 GiB | 0.1 GiB | 0.02 GiB |
| 6 | 0.2 GiB | 0.5 GiB | 0.1 GiB |
| 20 | 0.5 GiB | 1.6 GiB | 0.4 GiB |

Add up to 1 GiB for the write-ahead log, where PostgreSQL's own default stops it, and a few hundred MiB for the
taxonomies (a guess until they are there). Running a stage again adds no facts, only its run records: under
0.1 MiB.

## What is not in the report

Development takes far more than the data, and `wi storage` does not count it:

| What | Size | Look with |
|---|---|---|
| Python environments (3.14 and 3.12) | 0.8 GiB | `du -sh backend/.venv*` |
| Frontend packages and build | 0.7 GiB | `du -sh frontend/node_modules frontend/.next` |
| Docker images, build cache, volumes | see right | `docker system df` |

- Never run `docker volume prune`, or `docker system prune --volumes`: the campaign's database is a Docker volume.
- `deploy/compose.yaml` limits each container's log to 30 MB. It applies when a container is next created.
- Test runs keep the temporary files of failed tests only, and drop databases that killed runs left behind.
