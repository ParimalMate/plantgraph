-- REFERENTIAL INTEGRITY: every asset must lead up to a site through its parents.
-- Start at the sites and walk down. Whatever we never reach has a missing or
-- rejected parent somewhere above it, or sits in a loop.
WITH RECURSIVE reachable AS (
    SELECT asset_id
    FROM staging.assets
    WHERE level = 'site' AND parent_id IS NULL
    UNION
    SELECT child.asset_id
    FROM staging.assets AS child
    JOIN reachable ON child.parent_id = reachable.asset_id
    WHERE child.raw_id NOT IN (SELECT raw_id FROM staging.record_problems
                               WHERE source = 'functional_locations')
)
INSERT INTO staging.record_problems (source, raw_id, check_name, reason)
SELECT 'functional_locations', raw_id, 'referential_integrity',
       format('Parent %%s is not in the register, or was rejected', coalesce(parent_id, '(none)'))
FROM staging.assets
WHERE asset_id NOT IN (SELECT asset_id FROM reachable)
  AND raw_id NOT IN (SELECT raw_id FROM staging.record_problems
                     WHERE source = 'functional_locations')
