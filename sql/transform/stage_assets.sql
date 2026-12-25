INSERT INTO staging.assets
    (raw_id, asset_id, parent_id, level, type_code, area, description, run_id)
SELECT
    raw_id,
    upper(trim(record ->> 'asset_id')),
    upper(nullif(trim(record ->> 'parent_id'), '')),
    lower(trim(record ->> 'level')),
    upper(nullif(trim(record ->> 'type_code'), '')),
    nullif(trim(record ->> 'area'), ''),
    nullif(trim(record ->> 'description'), ''),
    run_id
FROM raw.latest_records
WHERE source = 'functional_locations' AND copy_no = 1
