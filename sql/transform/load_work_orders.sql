INSERT INTO model.work_orders AS w
    (order_id, order_type, source_tag, area_hint, description, priority, status,
     created_at, finished_at, raw_id, run_id)
SELECT order_id, order_type, source_tag, area_hint, description, priority, status,
       created_at, finished_at, raw_id, run_id
FROM staging.work_orders
WHERE raw_id NOT IN (SELECT raw_id FROM staging.record_problems WHERE source = 'work_orders')
ON CONFLICT (order_id) DO UPDATE
SET order_type = EXCLUDED.order_type, source_tag = EXCLUDED.source_tag,
    area_hint = EXCLUDED.area_hint, description = EXCLUDED.description,
    priority = EXCLUDED.priority, status = EXCLUDED.status,
    created_at = EXCLUDED.created_at, finished_at = EXCLUDED.finished_at,
    raw_id = EXCLUDED.raw_id, run_id = EXCLUDED.run_id
WHERE w.raw_id <> EXCLUDED.raw_id
