INSERT INTO ops.incidents AS i
    (check_name, source, subject, start_ts, end_ts, reason, run_id)
SELECT 'gaps', 'historian', source_tag, last_ts, next_ts,
       format('No readings for %%s minutes', round(extract(epoch FROM next_ts - last_ts) / 60)),
       %(run_id)s
FROM gaps_found
ORDER BY source_tag, last_ts
ON CONFLICT (check_name, source, subject, start_ts) DO UPDATE
SET end_ts = EXCLUDED.end_ts, reason = EXCLUDED.reason, status = 'open'
WHERE (i.end_ts, i.status) IS DISTINCT FROM (EXCLUDED.end_ts, 'open')
