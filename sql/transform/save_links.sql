-- Save the automatic links. Links that a person approved (method = 'review')
-- are not in "decisions" at all, and the conditions below protect them too.
WITH outdated AS (
    DELETE FROM model.relationships AS r
    WHERE r.method <> 'review'
      AND NOT EXISTS (
          SELECT 1 FROM decisions AS d
          WHERE d.source_system = r.source_system AND d.source_tag = r.source_tag
            AND d.outcome = 'link'
      )
)
INSERT INTO model.relationships AS r
    (source_system, source_tag, asset_id, confidence, method, run_id)
SELECT source_system, source_tag, asset_id, confidence, method, %(run_id)s
FROM decisions
WHERE outcome = 'link'
ORDER BY source_system, source_tag
ON CONFLICT (source_system, source_tag) DO UPDATE
SET asset_id = EXCLUDED.asset_id, confidence = EXCLUDED.confidence,
    method = EXCLUDED.method, run_id = EXCLUDED.run_id
WHERE r.method <> 'review'
  AND (r.asset_id, r.confidence, r.method)
      IS DISTINCT FROM (EXCLUDED.asset_id, EXCLUDED.confidence, EXCLUDED.method)
