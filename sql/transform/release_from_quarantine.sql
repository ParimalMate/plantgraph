-- A rebuild can clear a row: for example, once the readings after midnight have
-- arrived, a value no longer looks like a spike.
DELETE FROM ops.quarantine AS q
WHERE q.source = 'historian'
  AND (q.record ->> 'ts') IS NOT NULL
  AND q.raw_id IN (SELECT raw_id FROM raw.historian_readings WHERE reading_day = %(day)s)
  AND NOT EXISTS (
      SELECT 1 FROM staging.flags AS f
      WHERE f.work_day = %(day)s AND f.raw_id = q.raw_id AND f.check_name = q.check_name
  )
