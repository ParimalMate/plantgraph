-- Insert the good readings of one day. Rows that already exist with the same
-- content are left alone, so a replay changes nothing.
INSERT INTO model.datapoints AS d (timeseries_id, run_id, ts, value, is_late)
SELECT
    timeseries_id, run_id, ts, value,
    recorded_at - ts > make_interval(mins => %(late_minutes)s)
FROM staging.readings AS s
WHERE work_day = %(day)s
  AND NOT is_context
  AND NOT is_extra_copy
  AND NOT EXISTS (
      SELECT 1 FROM staging.flags AS f
      WHERE f.work_day = %(day)s AND f.raw_id = s.raw_id
  )
ORDER BY timeseries_id, ts
ON CONFLICT (timeseries_id, ts) DO UPDATE
SET value = EXCLUDED.value, is_late = EXCLUDED.is_late, run_id = EXCLUDED.run_id
WHERE (d.value, d.is_late) IS DISTINCT FROM (EXCLUDED.value, EXCLUDED.is_late)
