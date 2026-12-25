-- staging: typed, trimmed, standard units. Scratch space that is rebuilt from
-- raw, so it is UNLOGGED (faster; emptied if Postgres crashes).
CREATE SCHEMA IF NOT EXISTS staging;

-- One partition per day being worked on. Each also holds a few rows from the
-- neighboring days (is_context), so checks can see across midnight.
CREATE UNLOGGED TABLE IF NOT EXISTS staging.readings (
    work_day      date             NOT NULL,
    raw_id        bigint           NOT NULL,
    timeseries_id int              NOT NULL,
    ts            timestamptz      NOT NULL,
    value         double precision NOT NULL,   -- in the standard unit
    recorded_at   timestamptz      NOT NULL,
    run_id        int              NOT NULL,
    is_extra_copy boolean          NOT NULL,   -- not the first row for this sensor and minute
    is_context    boolean          NOT NULL
) PARTITION BY LIST (work_day);

-- Rows that failed a check. One row can fail several.
CREATE UNLOGGED TABLE IF NOT EXISTS staging.flags (
    work_day      date        NOT NULL,
    raw_id        bigint      NOT NULL,
    timeseries_id int,
    ts            timestamptz,
    check_name    text        NOT NULL,
    reason        text        NOT NULL
) PARTITION BY LIST (work_day);

CREATE UNLOGGED TABLE IF NOT EXISTS staging.assets (
    raw_id bigint, asset_id text, parent_id text, level text, type_code text,
    area text, description text, run_id int
);
CREATE UNLOGGED TABLE IF NOT EXISTS staging.work_orders (
    raw_id bigint, order_id text, order_type text, source_tag text, area_hint text,
    description text, priority int, status text, created_at timestamptz,
    finished_at timestamptz, run_id int
);
CREATE UNLOGGED TABLE IF NOT EXISTS staging.events (
    raw_id bigint, event_id text, ts timestamptz, source_tag text, area_hint text,
    severity text, message text, run_id int
);

-- Problems found in small reference data (assets, work orders, alarms, tags).
CREATE UNLOGGED TABLE IF NOT EXISTS staging.record_problems (
    source text, raw_id bigint, check_name text, reason text
);
