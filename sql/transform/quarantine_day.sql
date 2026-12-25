-- Move the flagged rows of one day to quarantine, as they were received.
INSERT INTO ops.quarantine AS q
    (check_name, reason, source, raw_id, timeseries_id, ts, record, run_id)
SELECT DISTINCT ON (f.raw_id, f.check_name)
    f.check_name, f.reason, 'historian', f.raw_id, f.timeseries_id, f.ts,
    jsonb_build_object('tag', r.tag, 'ts', r.ts, 'value', r.value,
                       'unit', r.unit, 'recorded_at', r.recorded_at),
    %(run_id)s
FROM staging.flags AS f
JOIN raw.historian_readings AS r ON r.raw_id = f.raw_id AND r.reading_day = %(day)s
WHERE f.work_day = %(day)s
ORDER BY f.raw_id, f.check_name
ON CONFLICT (source, raw_id, check_name) DO UPDATE
SET reason = EXCLUDED.reason  -- more data can change the explanation
WHERE q.reason <> EXCLUDED.reason
