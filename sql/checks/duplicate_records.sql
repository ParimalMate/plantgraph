-- DUPLICATES: the same key more than once in one delivered file. The first wins.
INSERT INTO staging.record_problems (source, raw_id, check_name, reason)
SELECT source, raw_id, 'duplicates',
       format('%%s appears more than once in %%s', record_key, origin)
FROM raw.latest_records
WHERE copy_no > 1
