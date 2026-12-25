-- event_id is unique in raw already, so an alarm is only ever inserted once.
INSERT INTO model.events
    (event_id, ts, source_tag, area_hint, severity, message, raw_id, run_id)
SELECT event_id, ts, source_tag, area_hint, severity, message, raw_id, run_id
FROM staging.events
WHERE raw_id NOT IN (SELECT raw_id FROM staging.record_problems WHERE source = 'alarms')
ON CONFLICT (event_id) DO NOTHING
