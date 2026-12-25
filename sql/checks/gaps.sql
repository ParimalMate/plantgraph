-- GAPS: the time between two received readings of a sensor is too long.
-- Quarantined readings count as received: they were bad, not missing.
CREATE TEMP TABLE gaps_found ON COMMIT DROP AS
WITH received AS (
    SELECT timeseries_id, ts
    FROM model.datapoints
    WHERE timeseries_id = ANY (%(sensors)s) AND ts >= %(start)s AND ts < %(end)s
    UNION ALL
    SELECT timeseries_id, ts
    FROM ops.quarantine
    WHERE source = 'historian'
      AND timeseries_id = ANY (%(sensors)s) AND ts >= %(start)s AND ts < %(end)s
    UNION ALL
    -- The last reading before this period, however long ago that was.
    SELECT sensor.id, greatest(
        (SELECT max(ts) FROM model.datapoints
         WHERE timeseries_id = sensor.id AND ts < %(start)s),
        (SELECT max(ts) FROM ops.quarantine
         WHERE timeseries_id = sensor.id AND ts < %(start)s)
    )
    FROM unnest(%(sensors)s::int[]) AS sensor (id)
),
steps AS (
    SELECT timeseries_id,
           lag(ts) OVER (PARTITION BY timeseries_id ORDER BY ts) AS last_ts,
           ts AS next_ts
    FROM received
)
SELECT t.source_tag, s.last_ts, s.next_ts
FROM steps AS s
JOIN model.timeseries AS t USING (timeseries_id)
WHERE s.next_ts - s.last_ts > make_interval(mins => %(gap_minutes)s)
