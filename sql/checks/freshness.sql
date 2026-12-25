-- FRESHNESS: a sensor stopped sending, while other sensors kept going.
-- "Now" is the time of the newest reading of any sensor, not the wall clock,
-- because the data is historical.
WITH now AS (
    SELECT max(watermark) AS ts FROM ops.watermarks WHERE source = 'historian'
),
stale AS (
    SELECT t.source_tag, w.watermark AS last_ts
    FROM model.timeseries AS t
    LEFT JOIN ops.watermarks AS w ON w.source = 'historian' AND w.source_key = t.source_tag
    CROSS JOIN now
    WHERE w.watermark IS NULL
       OR now.ts - w.watermark > make_interval(mins => %(stale_minutes)s)
),
resolved AS (
    UPDATE ops.incidents AS i
    SET status = 'resolved'
    WHERE i.check_name = 'freshness' AND i.status = 'open'
      AND NOT EXISTS (
          SELECT 1 FROM stale AS s
          WHERE s.source_tag = i.subject AND s.last_ts IS NOT DISTINCT FROM i.start_ts
      )
)
INSERT INTO ops.incidents AS i (check_name, source, subject, start_ts, reason, run_id)
SELECT 'freshness', 'historian', source_tag, last_ts,
       coalesce('No readings after ' || to_char(last_ts, 'YYYY-MM-DD HH24:MI'),
                'No readings at all'),
       %(run_id)s
FROM stale
ON CONFLICT (check_name, source, subject, start_ts) DO UPDATE
SET status = 'open'
WHERE i.status <> 'open'
