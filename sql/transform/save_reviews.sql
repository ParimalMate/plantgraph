-- Queue the unsure tags. Decided reviews are never changed.
WITH outdated AS (
    DELETE FROM ops.match_review AS r
    WHERE r.status = 'pending'
      AND NOT EXISTS (
          SELECT 1 FROM decisions AS d
          WHERE d.source_system = r.source_system AND d.source_tag = r.source_tag
            AND d.outcome = 'review'
      )
)
INSERT INTO ops.match_review AS r (source_system, source_tag, reason, candidates, run_id)
SELECT source_system, source_tag, reason, candidates, %(run_id)s
FROM decisions
WHERE outcome = 'review'
ORDER BY source_system, source_tag
ON CONFLICT (source_system, source_tag) DO UPDATE
SET reason = EXCLUDED.reason, candidates = EXCLUDED.candidates, run_id = EXCLUDED.run_id
WHERE r.status = 'pending'
  AND (r.reason, r.candidates) IS DISTINCT FROM (EXCLUDED.reason, EXCLUDED.candidates)
