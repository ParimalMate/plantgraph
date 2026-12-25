# Data model

PlantGraph has four schemas. Data moves from top to bottom, and `ops` watches.

| Schema | Holds | Can it be rebuilt? |
|---|---|---|
| `raw` | Rows as received, as text, with source, run and load time | No, this is the memory of the system |
| `staging` | The day being worked on: typed values in standard units | Yes, from `raw` |
| `model` | Clean, linked data that the API serves | Yes, from `raw` (and the review decisions) |
| `ops` | Run log, watermarks, quarantine, incidents, reviews | Review decisions: no. The rest: yes |

## Model

```mermaid
erDiagram
    ASSETS ||--o{ ASSETS : "is parent of"
    ASSETS ||--o{ RELATIONSHIPS : "is meant by"
    TIMESERIES ||--o{ DATAPOINTS : "has"
    RELATIONSHIPS |o--o| TIMESERIES : "source_tag (historian)"
    RELATIONSHIPS |o--o{ EVENTS : "source_tag (alarms)"
    RELATIONSHIPS |o--o{ WORK_ORDERS : "source_tag (work_orders)"

    ASSETS {
        text asset_id PK "23-PT-92531"
        text parent_id FK "23-PA-92500"
        text level "site, area, system, equipment, instrument"
        text type_code "PT, TT, PA, ..."
        text area
        text description
    }
    TIMESERIES {
        int timeseries_id PK
        text source_tag UK "23PT92531.PV"
        text unit "standard unit of the values"
        text type_code
        text area_hint
    }
    DATAPOINTS {
        int timeseries_id PK
        timestamptz ts PK
        double value
        boolean is_late
        int run_id
    }
    EVENTS {
        text event_id PK
        timestamptz ts
        text source_tag "PT-92531"
        text severity
        text message
    }
    WORK_ORDERS {
        text order_id PK
        text source_tag "23-PT-92531"
        text status
        timestamptz created_at
        timestamptz finished_at
    }
    RELATIONSHIPS {
        text source_system UK "historian, alarms, work_orders"
        text source_tag UK
        text asset_id FK
        double confidence
        text method "exact, fuzzy, review"
    }
```

A relationship means: *this tag, in this source system, is this asset*. Sensors, alarms and
work orders keep the tag exactly as their system writes it, and find their asset through
`relationships`. So a corrected link needs one changed row, not thousands.

`datapoints` has one partition per day. Its primary key `(timeseries_id, ts)` is also the index
behind the API, and what makes `ON CONFLICT` possible.

## Operations

| Table | One row is |
|---|---|
| `ops.run_log` | one command that was run, with its status |
| `ops.run_steps` | one step of a run: rows received, rows new, seconds |
| `ops.watermarks` | how far one sensor has been read |
| `ops.day_queue` | one day whose raw readings changed and that still has to be rebuilt |
| `ops.quarantine` | one bad row and the check that rejected it |
| `ops.incidents` | one gap, silent sensor or orphan tag (there is no row to quarantine) |
| `ops.match_review` | one tag the matcher was unsure about, with its top 3 candidates |
| `ops.sensor_day_stats` | what was normal for one sensor on one day |

## Where does this row come from?

Every row in the model has a `run_id`. Small tables also have the `raw_id` of their source row.
A reading is found in `raw` by its tag and time:

```sql
SELECT r.*, l.command, l.started_at
FROM model.datapoints AS d
JOIN model.timeseries AS t USING (timeseries_id)
JOIN raw.historian_readings AS r
  ON r.reading_day = (d.ts AT TIME ZONE 'UTC')::date
 AND r.tag = t.source_tag AND r.ts::timestamptz = d.ts AND r.run_id = d.run_id
JOIN ops.run_log AS l ON l.run_id = d.run_id
WHERE d.timeseries_id = 1 AND d.ts = '2026-11-01 10:00+00';
```
