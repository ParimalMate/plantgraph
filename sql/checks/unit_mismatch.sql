-- UNIT MISMATCH: the value is far from normal, but becomes normal when we
-- assume that it was sent in the sensor's other unit under the wrong label.
WITH suspicious AS (
    SELECT r.raw_id, r.timeseries_id, r.ts, r.value, b.median, t.unit
    FROM staging.readings AS r
    JOIN ops.sensor_baseline AS b USING (timeseries_id)
    JOIN model.timeseries AS t USING (timeseries_id)
    WHERE r.work_day = %(day)s
      AND NOT r.is_context
      AND abs(r.value - b.median) > %(unit_min_deviation)s * abs(b.median)
)
INSERT INTO staging.flags (work_day, raw_id, timeseries_id, ts, check_name, reason)
SELECT DISTINCT ON (s.raw_id)
    %(day)s, s.raw_id, s.timeseries_id, s.ts, 'unit_mismatch',
    format('Value %%s fits the normal %%s only if %%s and %%s were mixed up',
           round(s.value::numeric, 3), round(s.median::numeric, 3), u.standard_unit, u.unit)
FROM suspicious AS s
JOIN model.units AS u ON u.standard_unit = s.unit AND u.unit <> u.standard_unit
CROSS JOIN LATERAL (
    VALUES
        (s.value * u.factor + u.shift),      -- sent in the other unit, labeled standard
        ((s.value - u.shift) / u.factor)     -- sent in the standard unit, labeled other
) AS corrected (value)
WHERE abs(corrected.value - s.median) < %(unit_max_deviation_after_fix)s * abs(s.median)
ORDER BY s.raw_id
