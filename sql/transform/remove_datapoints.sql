-- Remove readings of this day that a rebuild no longer considers good.
-- Exact timestamps (not a date) let Postgres go straight to this day's partition.
DELETE FROM model.datapoints AS d
WHERE d.ts >= %(day_start)s AND d.ts < %(day_end)s
  AND NOT EXISTS (
      SELECT 1
      FROM staging.readings AS s
      WHERE s.work_day = %(day)s
        AND s.timeseries_id = d.timeseries_id
        AND s.ts = d.ts
        AND NOT s.is_extra_copy
        AND NOT EXISTS (SELECT 1 FROM staging.flags AS f
                        WHERE f.work_day = %(day)s AND f.raw_id = s.raw_id)
  )
