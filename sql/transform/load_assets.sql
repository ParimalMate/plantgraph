INSERT INTO model.assets AS a
    (asset_id, parent_id, level, type_code, area, description, raw_id, run_id)
SELECT asset_id, parent_id, level, type_code, area, description, raw_id, run_id
FROM staging.assets
WHERE raw_id NOT IN (SELECT raw_id FROM staging.record_problems
                     WHERE source = 'functional_locations')
ON CONFLICT (asset_id) DO UPDATE
SET parent_id = EXCLUDED.parent_id, level = EXCLUDED.level, type_code = EXCLUDED.type_code,
    area = EXCLUDED.area, description = EXCLUDED.description,
    raw_id = EXCLUDED.raw_id, run_id = EXCLUDED.run_id
WHERE a.raw_id <> EXCLUDED.raw_id
