-- ops: bookkeeping about the pipeline itself.
CREATE SCHEMA IF NOT EXISTS ops;

-- One row per command that was run.
CREATE TABLE IF NOT EXISTS ops.run_log (
    run_id      int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    command     text        NOT NULL,
    status      text        NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'succeeded', 'failed')),
    started_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    message     text
);

-- What each run did, step by step.
CREATE TABLE IF NOT EXISTS ops.run_steps (
    step_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        int    NOT NULL REFERENCES ops.run_log,
    step          text   NOT NULL,
    detail        text,             -- file name, day, ...
    rows_received bigint,
    rows_new      bigint,
    seconds       double precision
);

-- How far each sensor has been read from the historian.
CREATE TABLE IF NOT EXISTS ops.watermarks (
    source     text        NOT NULL,
    source_key text        NOT NULL,
    watermark  timestamptz NOT NULL,
    run_id     int         NOT NULL REFERENCES ops.run_log,
    PRIMARY KEY (source, source_key)
);

-- Days whose raw readings changed and must be rebuilt.
--   1. A day is added in the same transaction as its raw rows.
--   2. is_loaded becomes true in the same transaction as its model rows.
--   3. The day is removed once its gaps have been checked too.
-- So after a crash at any point, the next run knows what is left to do.
CREATE TABLE IF NOT EXISTS ops.day_queue (
    day       date PRIMARY KEY,
    is_loaded boolean NOT NULL DEFAULT false,
    run_id    int     NOT NULL REFERENCES ops.run_log
);

-- Bad rows, with the check that rejected them.
CREATE TABLE IF NOT EXISTS ops.quarantine (
    quarantine_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    check_name    text   NOT NULL,
    reason        text   NOT NULL,
    source        text   NOT NULL,  -- historian, alarms, work_orders, functional_locations
    raw_id        bigint NOT NULL,  -- the row in the raw table
    timeseries_id int,              -- historian rows only
    ts            timestamptz,      -- historian rows only
    record        jsonb  NOT NULL,  -- the row as it was received
    run_id        int    NOT NULL REFERENCES ops.run_log,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, raw_id, check_name)
);
CREATE INDEX IF NOT EXISTS quarantine_readings ON ops.quarantine (timeseries_id, ts);

-- Problems that have no row to quarantine: gaps, stale sensors, orphan tags.
CREATE TABLE IF NOT EXISTS ops.incidents (
    incident_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    check_name    text NOT NULL,
    source        text NOT NULL,
    subject       text NOT NULL,    -- the tag as the source system writes it
    start_ts      timestamptz,
    end_ts        timestamptz,
    reason        text NOT NULL,
    status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    run_id        int  NOT NULL REFERENCES ops.run_log,
    UNIQUE NULLS NOT DISTINCT (check_name, source, subject, start_ts)
);

-- Tags the matcher was not sure about, for a person to decide.
CREATE TABLE IF NOT EXISTS ops.match_review (
    review_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_system    text  NOT NULL,
    source_tag       text  NOT NULL,
    reason           text  NOT NULL,
    candidates       jsonb NOT NULL,  -- top 3: [{"asset_id", "confidence", "why"}]
    status           text  NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'approved', 'rejected')),
    decided_asset_id text,
    decided_at       timestamptz,
    run_id           int   NOT NULL REFERENCES ops.run_log,
    UNIQUE (source_system, source_tag),
    CHECK ((status = 'approved') = (decided_asset_id IS NOT NULL))
);

-- What is normal for each sensor on each day. The checks compare against this.
CREATE TABLE IF NOT EXISTS ops.sensor_day_stats (
    timeseries_id int  NOT NULL,
    day           date NOT NULL,
    median        double precision,
    noise         double precision,  -- typical minute-to-minute noise
    repeat_share  double precision,  -- share of readings equal to the one before
    smallest_step double precision,  -- smallest change the sensor can show, e.g. 0.1
    PRIMARY KEY (timeseries_id, day)
);
