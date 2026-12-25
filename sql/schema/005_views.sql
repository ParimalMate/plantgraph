-- The newest version we received of each reference record.
CREATE OR REPLACE VIEW raw.latest_records AS
SELECT DISTINCT ON (source, record_key, copy_no) *
FROM raw.records
ORDER BY source, record_key, copy_no, raw_id DESC;

-- Raw readings converted from text to real types and standard units.
-- failed_check says why a row cannot be converted, or is NULL if it is fine.
CREATE OR REPLACE VIEW staging.typed_readings AS
SELECT
    r.raw_id, r.reading_day, r.ts AS ts_text, r.copy_no, r.run_id,
    t.timeseries_id, typed.ts, typed.recorded_at,
    typed.number * u.factor + u.shift AS value,
    CASE
        WHEN t.timeseries_id IS NULL THEN 'referential_integrity'
        WHEN typed.ts IS NULL OR typed.recorded_at IS NULL OR typed.number IS NULL
            THEN 'invalid_format'
        WHEN typed.ts < r.reading_day OR typed.ts >= r.reading_day + 1 THEN 'invalid_format'
        WHEN u.standard_unit IS DISTINCT FROM t.unit THEN 'unit_mismatch'
    END AS failed_check,
    CASE
        WHEN t.timeseries_id IS NULL THEN 'Tag is not in the historian tag list'
        WHEN typed.ts IS NULL THEN 'Timestamp cannot be read'
        WHEN typed.recorded_at IS NULL THEN 'Arrival time cannot be read'
        WHEN typed.number IS NULL THEN 'Value is not a number'
        WHEN typed.ts < r.reading_day OR typed.ts >= r.reading_day + 1
            THEN 'Timestamp is outside the delivered day'
        WHEN u.standard_unit IS DISTINCT FROM t.unit
            THEN 'Unit label does not fit this sensor'
    END AS reason
FROM raw.historian_readings AS r
CROSS JOIN LATERAL (
    SELECT
        CASE WHEN pg_input_is_valid(r.ts, 'timestamptz') THEN r.ts::timestamptz END AS ts,
        CASE WHEN pg_input_is_valid(r.recorded_at, 'timestamptz')
             THEN r.recorded_at::timestamptz END AS recorded_at,
        -- 'NaN' and 'Infinity' are valid floats in Postgres, but not readings.
        CASE WHEN pg_input_is_valid(r.value, 'float8')
                  AND r.value::float8 NOT IN ('NaN', 'Infinity', '-Infinity')
             THEN r.value::float8 END AS number
    -- OFFSET 0 makes Postgres calculate these once per row, not once per use.
    OFFSET 0
) AS typed
LEFT JOIN model.timeseries AS t ON t.source_tag = r.tag
LEFT JOIN model.units AS u ON u.unit = trim(r.unit);

-- What is normal for a sensor: the median over its days, so a single bad day
-- cannot distort it.
CREATE OR REPLACE VIEW ops.sensor_baseline AS
SELECT
    timeseries_id,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY median)       AS median,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY noise)        AS noise,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY repeat_share) AS repeat_share,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY smallest_step) AS smallest_step
FROM ops.sensor_day_stats
GROUP BY timeseries_id;
