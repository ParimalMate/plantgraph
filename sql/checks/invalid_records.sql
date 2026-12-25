-- INVALID FORMAT: a required value is missing or cannot be read.
INSERT INTO staging.record_problems (source, raw_id, check_name, reason)
SELECT 'functional_locations', raw_id, 'invalid_format', 'Asset id is empty or level is unknown'
FROM staging.assets
WHERE coalesce(asset_id, '') = ''
   OR level IS NULL
   OR level NOT IN ('site', 'area', 'system', 'equipment', 'instrument')
UNION ALL
SELECT 'work_orders', raw_id, 'invalid_format',
       'Order number, tag, status or creation date is missing or unreadable'
FROM staging.work_orders
WHERE coalesce(order_id, '') = ''
   OR coalesce(trim(source_tag), '') = ''
   OR status IS NULL
   OR created_at IS NULL
UNION ALL
SELECT 'alarms', raw_id, 'invalid_format',
       'Not a JSON object, or event_id, time, tag or severity is missing or unreadable'
FROM staging.events
WHERE event_id IS NULL
   OR ts IS NULL
   OR coalesce(trim(source_tag), '') = ''
   OR severity IS NULL
UNION ALL
SELECT 'historian_tags', r.raw_id, 'unit_mismatch', 'Unknown unit: ' || (r.record ->> 'unit')
FROM raw.latest_records AS r
WHERE r.source = 'historian_tags'
  AND NOT EXISTS (SELECT 1 FROM model.units AS u WHERE u.unit = trim(r.record ->> 'unit'))
