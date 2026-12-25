-- STUCK VALUES: the sensor repeats exactly the same value for a long time,
-- although it normally varies from minute to minute.
WITH changes AS (
    SELECT raw_id, timeseries_id, ts, value, is_context,
           value IS DISTINCT FROM lag(value) OVER (PARTITION BY timeseries_id ORDER BY ts)
               AS is_new_value
    FROM staging.readings
    WHERE work_day = %(day)s AND NOT is_extra_copy
),
stretches AS (  -- number the stretches of equal values: 1, 2, 3, ...
    SELECT *, count(*) FILTER (WHERE is_new_value)
                  OVER (PARTITION BY timeseries_id ORDER BY ts) AS stretch
    FROM changes
),
long_stretches AS (
    SELECT timeseries_id, stretch, count(*) AS readings
    FROM stretches
    GROUP BY timeseries_id, stretch
    HAVING count(*) >= %(stuck_min_readings)s
)
INSERT INTO staging.flags (work_day, raw_id, timeseries_id, ts, check_name, reason)
SELECT %(day)s, s.raw_id, timeseries_id, s.ts, 'stuck_values',
       format('Same value %%s for at least %%s readings', round(s.value::numeric, 4), l.readings)
FROM stretches AS s
JOIN long_stretches AS l USING (timeseries_id, stretch)
JOIN ops.sensor_baseline AS b USING (timeseries_id)
WHERE NOT s.is_context
  -- Some sensors are naturally steady. Repeating is normal for them.
  AND b.repeat_share <= %(stuck_max_normal_repeat_share)s
