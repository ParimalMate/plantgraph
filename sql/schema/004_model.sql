-- model: the clean, linked result that the API serves.
CREATE SCHEMA IF NOT EXISTS model;

-- standard value = value * factor + shift
CREATE TABLE IF NOT EXISTS model.units (
    unit          text PRIMARY KEY,
    standard_unit text             NOT NULL,
    factor        double precision NOT NULL,
    shift         double precision NOT NULL,
    type_code     text             NOT NULL    -- instrument type that uses this unit
);
INSERT INTO model.units (unit, standard_unit, factor, shift, type_code) VALUES
    ('bar',      'bar',  1,               0,                'PT'),
    ('psi',      'bar',  1 / 14.5038::float8, 0,            'PT'),
    ('degC',     'degC', 1,               0,                'TT'),
    ('degF',     'degC', 1 / 1.8::float8, -32 / 1.8::float8, 'TT'),
    ('m3/h',     'm3/h', 1,               0,                'FT'),
    ('gpm',      'm3/h', 1 / 4.40287::float8, 0,            'FT'),
    ('%',        '%',    1,               0,                'LT'),
    ('fraction', '%',    100,             0,                'LT'),
    ('mm/s',     'mm/s', 1,               0,                'VT'),
    ('in/s',     'mm/s', 25.4,            0,                'VT')
ON CONFLICT (unit) DO NOTHING;

CREATE TABLE IF NOT EXISTS model.assets (
    asset_id    text PRIMARY KEY,
    -- Checked at commit, so parents and children can load in any order.
    parent_id   text REFERENCES model.assets DEFERRABLE INITIALLY DEFERRED,
    level       text NOT NULL
                CHECK (level IN ('site', 'area', 'system', 'equipment', 'instrument')),
    type_code   text,
    area        text,
    description text,
    raw_id      bigint NOT NULL,
    run_id      int    NOT NULL REFERENCES ops.run_log
);
CREATE INDEX IF NOT EXISTS assets_parent ON model.assets (parent_id);

CREATE TABLE IF NOT EXISTS model.timeseries (
    timeseries_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_tag    text NOT NULL UNIQUE,         -- exactly as the historian writes it
    description   text,
    unit          text NOT NULL,                -- standard unit of the stored values
    type_code     text NOT NULL,
    area_hint     text,
    raw_id        bigint NOT NULL,
    run_id        int    NOT NULL REFERENCES ops.run_log
);

-- About 21.6 million rows in the full profile, one partition per day.
-- No foreign key to timeseries: the loader joins on it, so a reading for an
-- unknown sensor cannot get in, and the bulk load stays fast.
CREATE TABLE IF NOT EXISTS model.datapoints (
    timeseries_id int              NOT NULL,
    run_id        int              NOT NULL,
    ts            timestamptz      NOT NULL,
    value         double precision NOT NULL,
    is_late       boolean          NOT NULL,
    PRIMARY KEY (timeseries_id, ts)
) PARTITION BY RANGE (ts);

CREATE TABLE IF NOT EXISTS model.events (
    event_id   text PRIMARY KEY,
    ts         timestamptz NOT NULL,
    source_tag text        NOT NULL,
    area_hint  text,
    severity   text        NOT NULL,
    message    text,
    raw_id     bigint      NOT NULL,
    run_id     int         NOT NULL REFERENCES ops.run_log
);
CREATE INDEX IF NOT EXISTS events_tag_time ON model.events (source_tag, ts DESC);

CREATE TABLE IF NOT EXISTS model.work_orders (
    order_id    text PRIMARY KEY,
    order_type  text,
    source_tag  text        NOT NULL,
    area_hint   text,
    description text,
    priority    int,
    status      text        NOT NULL,
    created_at  timestamptz NOT NULL,
    finished_at timestamptz,
    raw_id      bigint      NOT NULL,
    run_id      int         NOT NULL REFERENCES ops.run_log
);
CREATE INDEX IF NOT EXISTS work_orders_tag ON model.work_orders (source_tag, created_at DESC);

-- "This tag in this source system means this asset."
CREATE TABLE IF NOT EXISTS model.relationships (
    relationship_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_system   text NOT NULL CHECK (source_system IN ('historian', 'alarms', 'work_orders')),
    source_tag      text NOT NULL,
    asset_id        text NOT NULL REFERENCES model.assets,
    confidence      double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    method          text NOT NULL CHECK (method IN ('exact', 'fuzzy', 'review')),
    run_id          int  NOT NULL REFERENCES ops.run_log,
    UNIQUE (source_system, source_tag)
);
CREATE INDEX IF NOT EXISTS relationships_asset ON model.relationships (asset_id);

-- Every distinct tag that has to be matched, with the hints its source gives.
CREATE OR REPLACE VIEW model.tag_references AS
SELECT 'historian' AS source_system, source_tag, area_hint, type_code
FROM model.timeseries
UNION ALL
SELECT 'alarms', source_tag, max(area_hint), NULL
FROM model.events
GROUP BY source_tag
UNION ALL
SELECT 'work_orders', source_tag, max(area_hint), NULL
FROM model.work_orders
GROUP BY source_tag;
