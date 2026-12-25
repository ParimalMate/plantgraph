-- ORPHAN TAGS: no asset in the register is similar enough. This check has to run
-- after matching. The readings or alarms stay in the model, just without an
-- asset, so nothing has to be reloaded if the asset is registered later.
WITH resolved AS (
    UPDATE ops.incidents AS i
    SET status = 'resolved'
    WHERE i.check_name = 'orphan_tags' AND i.status = 'open'
      AND NOT EXISTS (
          SELECT 1 FROM decisions AS d
          WHERE d.source_system = i.source AND d.source_tag = i.subject
            AND d.outcome = 'orphan'
      )
)
INSERT INTO ops.incidents AS i (check_name, source, subject, reason, run_id)
SELECT 'orphan_tags', source_system, source_tag, reason, %(run_id)s
FROM decisions
WHERE outcome = 'orphan'
ORDER BY source_system, source_tag
ON CONFLICT (check_name, source, subject, start_ts) DO UPDATE
SET status = 'open'
WHERE i.status <> 'open'
