-- Describe each sensor's normal behavior on this day.
INSERT INTO ops.sensor_day_stats 
    (timeseries_id, day, median, noise, repeat_share, smallest_step)
SELECT
    timeseries_id,
    %(day)s,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY value),
    -- For normally distributed noise, the median absolute change between two
    -- readings is 0.954 times the standard deviation. A median ignores spikes.
    percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(value - previous)) / 0.954,
    avg(CASE WHEN value = previous THEN 1.0 ELSE 0.0 END),
    -- Among the changes, take a very small one (not the minimum, which could
    -- be a rounding artifact of the unit conversion).
    percentile_cont(0.05) WITHIN GROUP (ORDER BY abs(value - previous))
        FILTER (WHERE value <> previous)
FROM (
    SELECT
        timeseries_id, value,
        lag(value) OVER (PARTITION BY timeseries_id ORDER BY ts) AS previous
    FROM staging.readings
    WHERE work_day = %(day)s AND NOT is_context AND NOT is_extra_copy
) AS changes
GROUP BY timeseries_id
ON CONFLICT (timeseries_id, day) DO UPDATE
SET median = EXCLUDED.median, noise = EXCLUDED.noise,
    repeat_share = EXCLUDED.repeat_share, smallest_step = EXCLUDED.smallest_step
