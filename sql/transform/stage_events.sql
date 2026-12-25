-- Alarm messages are JSON text. Anything that is not a JSON object becomes a
-- row of NULLs here, and the format check rejects it.
INSERT INTO staging.events
    (raw_id, event_id, ts, source_tag, area_hint, severity, message, run_id)
SELECT
    m.raw_id,
    nullif(trim(alarm.record ->> 'event_id'), ''),
    CASE WHEN pg_input_is_valid(alarm.record ->> 'ts', 'timestamptz')
         THEN (alarm.record ->> 'ts')::timestamptz END,
    alarm.record ->> 'tag',
    nullif(trim(alarm.record ->> 'area'), ''),
    upper(nullif(trim(alarm.record ->> 'severity'), '')),
    alarm.record ->> 'message',
    m.run_id
FROM raw.alarm_messages AS m
CROSS JOIN LATERAL (
    SELECT CASE WHEN pg_input_is_valid(m.payload, 'jsonb') THEN m.payload::jsonb END AS record
) AS alarm
