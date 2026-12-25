-- Copy newly delivered readings from the temporary landing table into raw.
-- copy_no counts identical rows within this delivery:
--   the same row in a later delivery has the same copy_no, so it is skipped;
--   the same row twice in ONE delivery gets copy_no 2, so it is kept and the
--   duplicate check can see it.
INSERT INTO raw.historian_readings
    (reading_day, tag, ts, value, unit, recorded_at, copy_no, source, run_id)
SELECT
    %(day)s, new.tag, new.ts, new.value, new.unit, new.recorded_at, new.copy_no,
    %(source)s, %(run_id)s
FROM (
    SELECT *, row_number() OVER (PARTITION BY tag, ts, value, unit, recorded_at) AS copy_no
    FROM landing
    WHERE reading_day = %(day)s
) AS new
WHERE NOT EXISTS (
    SELECT 1
    FROM raw.historian_readings AS old
    WHERE old.reading_day = %(day)s
      AND old.tag = new.tag
      AND old.ts = new.ts
      AND old.value = new.value
      AND old.unit = new.unit
      AND old.recorded_at = new.recorded_at
      AND old.copy_no = new.copy_no
)
