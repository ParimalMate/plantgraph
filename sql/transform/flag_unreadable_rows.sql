-- Rows that could not be converted at all.
INSERT INTO staging.flags (work_day, raw_id, timeseries_id, ts, check_name, reason)
SELECT %(day)s, raw_id, timeseries_id, ts, failed_check, reason
FROM staging.typed_readings
WHERE reading_day = %(day)s
  AND failed_check IS NOT NULL
