# PlantGraph

**One instrument, three systems, three names.** The historian calls a sensor `23PT92531.PV`, the
alarm system calls it `PT-92531`, and the maintenance system calls it `23-PT-92531`. PlantGraph
works out that they are the same, so an engineer sees a piece of equipment with its sensors, alarms
and work orders in one place.

It is a small data pipeline in plain Python and SQL. It loads three source systems, cleans the
data, quarantines bad rows with a reason, links tags to equipment and serves the result through an
API.

> **All data is simulated.** The plant, its sensors and every fault are created by a generator in
> this repository. The results below show how PlantGraph does on that data, not on a real plant.

## Quick start

You need Docker, `make` and about 1 GB of free disk space.

```bash
git clone https://github.com/ParimalMate/plantgraph.git
cd plantgraph
make demo
```

This starts everything, loads a small plant from all three sources and asks the API about one
instrument:

```
GET /assets/22-PT-16126/context
  Pressure transmitter on heat exchanger 16100
  sensors      written as '22PT16126'     latest value 33.92 bar
  alarms       written as '22 pt 16126'   2026-11-01T21:40 HIGH: Pressure low
  work_orders  written as '22-PT-16126'   4000001 CLOSED: Calibrate pressure transmitter
```

Then try the API yourself at <http://127.0.0.1:8000/docs>. `make down` stops everything.

`make full` loads the full data (21.6 million readings, about 15 GB of disk). `make help` lists all
commands.

## Results

| Metric | Target | Measured | Result |
| --- | --- | --- | --- |
| Matching precision | ≥ 97% | 99.76% | met |
| Matching recall | ≥ 94% | 93.67% | **missed** |
| Defects detected | ≥ 98% | 97.56% (2,439 of 2,500) | **missed** |
| False alarms | < 1% | 0.40% (51 of 12,634 clean sensor-days) | met |
| Same batch loaded 3 times | no change | no change | met |
| Bulk load of 21,574,118 readings | < 120 s | 107 s | met |
| 30-day hourly query, one sensor | about 90 ms | 7.2 ms | met |
| Automated tests | 120+ | 394 passed, 0 failed (191 test functions) | met |

Measured on an Apple M4 laptop (16 GB), on data that was not used for tuning (seed 2027). The exact
setup, all definitions and the query plans are in [results/RESULTS.md](results/RESULTS.md).

**Two targets are narrowly missed**, and both misses have a reason:

- **Recall:** 57 of 900 tags were not linked correctly. For 39 of them the right answer is not in
  the data: the number exists in two plant areas, and the tag does not say which. 16 typos wait for
  a person, and 2 typos were linked to the wrong asset.
- **Defects:** 61 of 2,500 were missed. 30 are tags without an asset that look like a typo of a real
  one, so they wait for a person. 26 are stuck sensors that hardly move on a normal day either. The
  other 5 are small spikes.

A looser matching rule would have met both matching targets on the tuning data, but with 24 wrong
links instead of 3. The stricter one was kept, see [design decision 7](docs/design-decisions.md).

**How to read the times:** the query takes 7 ms because the bulk load stores each sensor's readings
together. With the readings of all sensors mixed, as in a live plant, the same query takes 48 ms.
The bulk load depends on the disk: in repeated runs it took between 73 and 143 seconds.

## How it works

```mermaid
flowchart LR
    H[Historian<br/>REST, files] --> R
    A[Alarms<br/>MQTT] --> R
    S[Assets, work orders<br/>CSV] --> R
    R[(raw<br/>as received)] --> T[(staging<br/>typed, standard units)]
    T --> Q{Quality<br/>checks}
    Q -- bad rows --> X[(quarantine)]
    Q -- good rows --> M[(model)]
    M --> E{Match tags<br/>to assets}
    E -- sure --> M
    E -- unsure --> P[Review queue<br/>a person decides]
    E -- nothing similar --> O[Orphan tag]
    M --> API[FastAPI<br/>read-only]
```

Four ideas carry most of it:

- **Any step can run again.** A day of readings is always rebuilt from the raw data, in one
  transaction. A replay, a late row and a crash are then the same case, and nothing is lost or
  doubled.
- **Bad data is kept, not deleted.** Eight checks mark problems. Rejected rows go to quarantine with
  the check, the reason and the run. The rest of the load continues.
- **When unsure, ask.** A confident match becomes a link. An uncertain one waits for a person, with
  the best three candidates, and later runs never overwrite that decision.
- **Results are measured honestly.** The pipeline cannot read the right answers. Thresholds were
  tuned on one data set, and the results come from another.

| Folder | Contents |
|---|---|
| `plantgraph/` | the pipeline, the matcher and the API |
| `sql/` | the schema, the transformations, and one file per quality check |
| `sources/` | stand-ins for the historian and the alarm system |
| `generator/` | creates the simulated plant and its faults |
| `evaluation/` | the only code that may read the right answers |
| `tests/` | runs against a real Postgres and a real MQTT broker |

**Stack:** Python 3.12, PostgreSQL 16, psycopg 3, FastAPI, paho-mqtt, Mosquitto, rapidfuzz, Docker
Compose, pytest, testcontainers, ruff.

## API

| Endpoint | Answer |
|---|---|
| `GET /assets/{id}/context` | sensors, alarms and work orders of an asset and everything below it |
| `GET /assets/{id}` and `/assets/{id}/subtree` | one asset, or the whole tree below it |
| `GET /timeseries/{id}/datapoints` | average, minimum or maximum per minute, hour or day |
| `GET /search?q=` | assets and sensors, however the tag is written |
| `GET /quality/summary` | what was loaded, rejected and still needs a person |
| `GET /health` | is it running? |

## Limitations

- **Simulated data.** The faults and the checks that find them come from the same project. Real data
  has faults that nobody planned for, so expect lower numbers there.
- **Some faults are easy to find.** Late rows and duplicates follow a fixed rule. See the results
  for each type instead of the total.
- **A naturally steady sensor that gets stuck is not noticed.** It looks the same as on a normal day.
- **Rows that arrive more than 24 hours late** are missed by incremental loads. Loading that day's
  file again repairs it.
- **One late row rebuilds its whole day.** That is simple and safe, but would be too slow with many
  thousands of sensors.
- **One computer, one run at a time.** There is no scheduler, no login and no encryption. The ports
  are only open on your own machine.
- **Raw data grows forever.** Old days can be dropped by hand, see the [runbook](docs/runbook.md).

## More

[Data model](docs/data-model.md) ·
[Design decisions](docs/design-decisions.md) ·
[Runbook](docs/runbook.md) ·
[Results in detail](results/RESULTS.md)

To run the tests you need Python 3.12 and Docker: `make test`. To repeat every measurement, use
`make evaluate`. On the laptop used here that takes about 14 minutes.
