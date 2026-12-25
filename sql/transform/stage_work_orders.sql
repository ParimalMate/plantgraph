-- source_tag is NOT trimmed: it stays exactly as the source system writes it,
-- because it identifies the tag. The matcher cleans its own copy.
INSERT INTO staging.work_orders
    (raw_id, order_id, order_type, source_tag, area_hint, description, priority, status,
     created_at, finished_at, run_id)
SELECT
    raw_id,
    trim(record ->> 'order_id'),
    nullif(trim(record ->> 'order_type'), ''),
    record ->> 'source_tag',
    nullif(trim(record ->> 'area_hint'), ''),
    nullif(trim(record ->> 'description'), ''),
    CASE WHEN pg_input_is_valid(record ->> 'priority', 'int')
         THEN (record ->> 'priority')::int END,
    upper(nullif(trim(record ->> 'status'), '')),
    CASE WHEN pg_input_is_valid(record ->> 'created_at', 'timestamptz')
         THEN (record ->> 'created_at')::timestamptz END,
    CASE WHEN pg_input_is_valid(record ->> 'finished_at', 'timestamptz')
         THEN (record ->> 'finished_at')::timestamptz END,
    run_id
FROM raw.latest_records
WHERE source = 'work_orders' AND copy_no = 1
