# Runbook

What to do, and what to do when it goes wrong.

## Everyday commands

| I want to | Command |
|---|---|
| see it work | `make demo` |
| load the full data | `make full` |
| run the tests | `make test` |
| measure everything again | `make evaluate` |
| stop, and keep the data | `make down` |
| stop, and delete the data | `make clean` (asks first) |

The pipeline itself has one command per step. In front of each, write
`docker compose run --rm pipeline python -m plantgraph`:

| Command | What it does |
|---|---|
| `files data/small-42` | loads assets and work orders from CSV; add `--readings` for the bulk load |
| `historian --as-of 2026-11-01T12:00` | loads new and late readings over REST |
| `alarms --idle-seconds 5` | receives alarms until it is quiet for 5 seconds; `--discard-waiting` first drops alarms that the broker kept for us, for a fresh start only |
| `build` | cleans, checks, quarantines, loads and links everything new |
| `status` | shows what is in the database |
| `review list` | shows tags that need a decision |
| `review approve 12` | links tag 12 to its best candidate; `--asset ID` picks another one |
| `review reject 12` | records that no candidate is right |

Open a SQL prompt with `docker compose exec postgres psql -U plantgraph`.

## Something failed

**First look at the run log.**

```sql
SELECT run_id, command, status, started_at, message
FROM ops.run_log ORDER BY run_id DESC LIMIT 5;
```

**Then run the same command again.** This is always safe: finished work is kept, unfinished
work is still marked as to do, and nothing is stored twice.

| Message | Meaning | What to do |
|---|---|---|
| `required column '...' is missing` | A source file changed | If the column was renamed, add the new name in `plantgraph/config.toml`, then run again |
| `new column '...' (kept, not used)` | A source file has something new | Nothing. The value is kept in `raw.records` |
| `Historian ... failed 5 times` | The REST API is down | Run again later. The watermarks have not moved past the missing data |
| `Another pipeline run is in progress` | Two runs at the same time | Wait for the first one |
| `The database is not available` (API, 503) | Postgres is down | `make up` |
| `port is already allocated` | Another program uses port 5432, 1883, 8000 or 8001, often a Postgres of your own | Stop that program, or change the first port number in `docker-compose.yml` |
| `... no space left on device` | The disk is full | `make clean`, or drop old partitions (below) |

## Why is a value missing?

```sql
-- Was it rejected?
SELECT check_name, reason, record FROM ops.quarantine
WHERE record ->> 'tag' = '23PT92531.PV' ORDER BY ts;

-- Was it never received?
SELECT start_ts, end_ts, reason, status FROM ops.incidents
WHERE check_name = 'gaps' AND subject = '23PT92531.PV';
```

## Change a threshold

Edit `plantgraph/config.toml`. To apply it to days that are already loaded, queue them again:

```sql
INSERT INTO ops.day_queue (day, run_id)
SELECT DISTINCT day, (SELECT max(run_id) FROM ops.run_log) FROM ops.sensor_day_stats
ON CONFLICT (day) DO UPDATE SET is_loaded = false;
```

Then run `build`. Tune on seed 42 only.

## Remove old data

Dropping a partition is instant. Deleting its rows one by one would be slow.

```sql
DROP TABLE model.datapoints_20261101, raw.historian_readings_20261101;
```

This cannot be undone: `raw` is the only copy of what was received.
