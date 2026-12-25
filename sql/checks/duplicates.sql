-- DUPLICATES: a second reading for the same sensor and minute in one delivery.
-- The first arrival is kept, the extra copies are quarantined.
INSERT INTO staging.flags (work_day, raw_id, timeseries_id, ts, check_name, reason)
SELECT work_day, raw_id, timeseries_id, ts, 'duplicates',
       'Another reading for the same sensor and minute arrived first'
FROM staging.readings
WHERE work_day = %(day)s AND is_extra_copy AND NOT is_context
