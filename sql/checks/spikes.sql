-- SPIKES: a jump that is gone again within three minutes.
-- Compare each reading with the average shortly before AND shortly after it.
-- After a real process change the "after" side has moved too, so it is not a spike.
WITH neighbors AS (
    SELECT
        raw_id, timeseries_id, ts, value, is_context,
        avg(value) OVER (PARTITION BY timeseries_id ORDER BY ts
                         ROWS BETWEEN 6 PRECEDING AND 4 PRECEDING) AS before,
        avg(value) OVER (PARTITION BY timeseries_id ORDER BY ts
                         ROWS BETWEEN 4 FOLLOWING AND 6 FOLLOWING) AS after
    FROM staging.readings AS r
    WHERE work_day = %(day)s AND NOT is_extra_copy
      -- Values in the wrong unit are already explained by the unit check.
      AND NOT EXISTS (SELECT 1 FROM staging.flags AS f
                      WHERE f.work_day = %(day)s AND f.raw_id = r.raw_id
                        AND f.check_name = 'unit_mismatch')
),
limits AS (
    SELECT timeseries_id,
           -- A sensor that shows one decimal can only jump in steps of 0.1, so
           -- one step is the least noise we assume.
           %(spike_noise_factor)s * greatest(noise, smallest_step) AS max_jump
    FROM ops.sensor_baseline
)
INSERT INTO staging.flags (work_day, raw_id, timeseries_id, ts, check_name, reason)
SELECT %(day)s, raw_id, timeseries_id, ts, 'spikes',
       format('Value %%s is far from the readings before (%%s) and after (%%s)',
              round(value::numeric, 3), round(before::numeric, 3), round(after::numeric, 3))
FROM neighbors
JOIN limits USING (timeseries_id)
WHERE NOT is_context
  AND (
      (value - before > max_jump AND value - after > max_jump)
      OR (before - value > max_jump AND after - value > max_jump)
  )
