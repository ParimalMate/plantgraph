-- Make quarantine show exactly the reference records that are rejected now:
-- add new problems, remove the ones a later delivery has fixed.
WITH fixed AS (
    DELETE FROM ops.quarantine AS q
    WHERE q.source <> 'historian'
      AND NOT EXISTS (
          SELECT 1 FROM staging.record_problems AS p
          WHERE p.source = q.source AND p.raw_id = q.raw_id AND p.check_name = q.check_name
      )
)
INSERT INTO ops.quarantine (check_name, reason, source, raw_id, record, run_id)
SELECT p.check_name, p.reason, p.source, p.raw_id,
       coalesce(r.record, jsonb_build_object('payload', m.payload)), %(run_id)s
FROM staging.record_problems AS p
LEFT JOIN raw.records AS r ON p.source <> 'alarms' AND r.raw_id = p.raw_id
LEFT JOIN raw.alarm_messages AS m ON p.source = 'alarms' AND m.raw_id = p.raw_id
ON CONFLICT (source, raw_id, check_name) DO NOTHING
