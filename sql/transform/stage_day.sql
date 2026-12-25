-- Fill staging for one day: typed values in standard units, plus a few context
-- rows from the evening before and the morning after.
INSERT INTO staging.readings
    (work_day, raw_id, timeseries_id, ts, value, recorded_at, run_id, is_extra_copy, is_context)
SELECT
    %(day)s, raw_id, timeseries_id, ts, value, recorded_at, run_id,
    -- The first arrival counts. Any other row for the same minute is an extra copy.
    row_number() OVER (
        PARTITION BY timeseries_id, ts
        ORDER BY recorded_at, copy_no, value, raw_id
    ) > 1,
    reading_day <> %(day)s
FROM staging.typed_readings
WHERE failed_check IS NULL
  -- Comparing the text first avoids converting whole neighboring days.
  AND (
      reading_day = %(day)s
      OR (reading_day = %(day)s::date - 1 AND ts_text >= %(context_start)s)
      OR (reading_day = %(day)s::date + 1 AND ts_text < %(context_end)s)
  )
