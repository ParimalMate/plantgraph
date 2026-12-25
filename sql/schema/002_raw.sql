-- raw: data exactly as received (text), plus who delivered it and when.
-- A row that is delivered again later (replay, lookback) is not stored twice.
CREATE SCHEMA IF NOT EXISTS raw;

-- The loader sets plantgraph.run_id once per transaction, so COPY can fill the
-- run_id column without touching every line of the file.
CREATE TABLE IF NOT EXISTS raw.historian_readings (
    raw_id      bigint GENERATED ALWAYS AS IDENTITY,
    reading_day date        NOT NULL,          -- the day we asked the source for
    tag         text COLLATE "C",
    ts          text COLLATE "C",
    value       text COLLATE "C",
    unit        text COLLATE "C",
    recorded_at text COLLATE "C",              -- when the historian stored it
    copy_no     smallint    NOT NULL,          -- 2 = same row twice in one delivery
    source      text        NOT NULL,          -- file or rest
    run_id      int         NOT NULL,
    loaded_at   timestamptz NOT NULL DEFAULT now()
) PARTITION BY RANGE (reading_day);

-- Small reference data: one JSON record per received row, so new columns in a
-- source file are kept automatically.
CREATE TABLE IF NOT EXISTS raw.records (
    raw_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source     text        NOT NULL,           -- functional_locations, work_orders, historian_tags
    record_key text        NOT NULL,           -- order number, tag, ...
    copy_no    int         NOT NULL,           -- 2 = same key twice in one delivery
    record     jsonb       NOT NULL,
    origin     text        NOT NULL,           -- file name or URL
    run_id     int         NOT NULL REFERENCES ops.run_log,
    loaded_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS records_latest ON raw.records (source, record_key, copy_no, raw_id DESC);

CREATE TABLE IF NOT EXISTS raw.alarm_messages (
    raw_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_key text        NOT NULL UNIQUE,   -- event_id, or a hash if it has none
    payload     text        NOT NULL,
    topic       text        NOT NULL,
    run_id      int         NOT NULL REFERENCES ops.run_log,
    loaded_at   timestamptz NOT NULL DEFAULT now()
);
