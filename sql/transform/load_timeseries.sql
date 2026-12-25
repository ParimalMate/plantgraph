INSERT INTO model.timeseries AS t
    (source_tag, description, unit, type_code, area_hint, raw_id, run_id)
SELECT
    r.record ->> 'tag',
    nullif(trim(r.record ->> 'description'), ''),
    u.standard_unit,
    u.type_code,
    nullif(trim(r.record ->> 'area_hint'), ''),
    r.raw_id,
    r.run_id
FROM raw.latest_records AS r
JOIN model.units AS u ON u.unit = trim(r.record ->> 'unit')
WHERE r.source = 'historian_tags' AND r.copy_no = 1
ORDER BY r.raw_id
ON CONFLICT (source_tag) DO UPDATE
SET description = EXCLUDED.description, unit = EXCLUDED.unit, type_code = EXCLUDED.type_code,
    area_hint = EXCLUDED.area_hint, raw_id = EXCLUDED.raw_id, run_id = EXCLUDED.run_id
WHERE t.raw_id <> EXCLUDED.raw_id
