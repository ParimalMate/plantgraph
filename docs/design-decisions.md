# Design decisions

Each one says what was chosen, why, and what it costs.

## 1. A day of readings is always rebuilt from raw

When new rows arrive for a day, PlantGraph rebuilds that whole day from `raw`: clean, check,
quarantine, load. The result depends only on what was received, not on how often or in which
order. That makes replays, late rows and crashes one single case instead of three.

*Cost:* one late row causes a day of work for all sensors. Small here, larger with many sensors.

## 2. "To do" is stored in the same transaction as the data

A crash between two steps is the classic way to lose rows. So raw rows and their entry in
`ops.day_queue` commit together, and so do the model rows and the entry's next state. A test
crashes each step on purpose. It found a real bug: gaps were lost when the process died between
loading a day and checking it for gaps.

## 3. Watermarks may be behind the data, never ahead

Over REST, a sensor's watermark commits with its rows. In the bulk load, files load in parallel
and in any order, so the watermarks move only after all files are stored. If something fails in
between, some rows are read twice (harmless), but none are skipped.

*Cost:* a row that arrives later than the 24-hour lookback is missed by incremental loads. A new
bulk file for that day repairs it.

## 4. The same row twice: replay or duplicate?

Both look identical. The difference is *where* they repeat. The same row in a **later** delivery is
a replay and is skipped. The same row twice in **one** delivery is a defect: the first is kept and
the copy is quarantined. `copy_no` in `raw` counts copies within one delivery.

## 5. Files and COPY for history, REST for updates

Reading 21.6 million rows through a paged API takes thousands of requests. `COPY` streams files
into Postgres instead. Both ways end in the same raw table and the same `build`, and a test
checks that they deliver the same rows.

*What limits the bulk load:* the disk. During `COPY` the processors are about half idle. The same
load of the seed 42 data (`COPY` plus final insert) took between 73 and 143 seconds on the same
laptop. It was slow when macOS was indexing files, and after long writing, when this SSD drops from
over 400 to about 220 MB/s. So read the time in the results as one sample, not as a constant.

`work_mem` and `temp_buffers` are set so that one day fits in memory. That avoids about 7 GB of
temporary files in a full load. It did not make the load faster (73 seconds before, 75 after), but
there is no reason to write data that is thrown away.

## 6. The index is decided by correctness, then confirmed by the benchmark

`INSERT ... ON CONFLICT (timeseries_id, ts)` needs a unique B-tree index on exactly these columns.
Without it, safe re-runs would need another mechanism. So design (d) in the benchmark was needed
anyway. The timings in [RESULTS.md](../results/RESULTS.md) confirm it: for one sensor it is also by
far the fastest. It costs an index about half the size of the table.

BRIN stores the lowest and highest time per block of pages. Daily partitions already do that job
for time, and BRIN on time cannot find one sensor among 500.

## 7. Unsure matches go to a person

A correctly written tag that is not in the register, like `24-LT-55017`, can be a typo or a real
instrument that nobody registered. The text cannot tell. Measured on seed 42 (the tuning seed):

| Rule | Precision | Recall | Wrong links | In review |
|---|---|---|---|---|
| Send these tags to review (**chosen**) | 99.6% | 92.6% | 3 | 93 |
| Link them when only one digit differs | 97.3% | 94.3% | 24 | 69 |

The second rule meets both targets. It was rejected because it adds 16 right links and 21 wrong
ones. A tag in review costs a minute. A wrong link shows an engineer the wrong equipment, and
nobody notices.

## 8. Orphans are checked last, and their data is kept

You only know that a tag has no asset after matching has failed, so this check runs after the
matcher. The readings of an orphan stay in the model without an asset. Once the asset is
registered, the next `build` links them and nothing has to be loaded again.

## 9. What is normal is learned per sensor

A jump of 1 bar is nothing for one sensor and an alarm for another. Each check compares a sensor
with its own median, noise, smallest step and share of repeated values, taken as the median over
its days, so one bad day cannot distort them.

*Cost:* a sensor that is naturally steady cannot be recognized as stuck. These misses are reported.

The spike limit was chosen on seed 42:

| Times the normal noise | Spikes found (of 500) | False alarms (clean sensor-days) |
|---|---|---|
| 4.4 | 498 | 3.26% |
| 4.8 | 498 | 0.73% |
| **5.2** | **497** | **0.22%** |
| 6.0 | 490 | 0.03% |
| 7.0 | 471 | 0.01% |

## 10. MQTT: confirm after commit, and raise two broker limits

Alarms are confirmed only after their transaction has committed. After a crash the broker sends
them again, and the unique `event_id` removes the repeats. Mosquitto's defaults would break this:
it drops messages beyond a queue of 1,000, and it sends only 20 before it waits for a
confirmation, so a batch of 500 could never fill up. Both limits are raised in
`docker/mosquitto.conf`, and a test sends 3,000 alarms at once.

## 11. How the results stay honest

- The number of defects and the mix of tag formats were committed before any check or matcher
  existed. A test compares a checksum of the generated data, so a later change cannot go unnoticed.
- `plantgraph/` and `sources/` may not import the generator or mention the ground truth. A test
  enforces this, and the pipeline's container does not even contain that folder.
- Thresholds were tuned on seed 42. Results come from seed 2027. `make evaluate EVAL_SEED=42
  OUT=results/seed-42` repeats the tuning run.
- Both seeds use the same generator, so this shows that the thresholds do not depend on one random
  draw. It does **not** show how PlantGraph would do on a real plant.

## Changes to the original plan

| Plan | Built | Why |
|---|---|---|
| Orphan check before matching | After matching | See 8 |
| Defects split over 7 types | Fixed mix, only 100 orphans | An even split would make 357 of 500 sensors orphans |
| False alarm rate on both profiles | Full profile only | The small one has 5 clean sensor-days, too few for a rate |
| 21,600,000 readings | That number before defects | Gaps remove rows, duplicates add some |
| Unit mix-ups | Only if value and label disagree | A correct label with another unit is simply converted |
| `ops` with 4 tables | 8 tables | Incidents, steps, the day queue and daily statistics needed a place |
| Listed dependencies | Also `uvicorn`, `httpx`, `pytest-xdist` | FastAPI needs a server, REST needs a client, tests run in parallel |
| Docker Desktop | Colima on the development machine | It installs without a password. Any Docker works |
