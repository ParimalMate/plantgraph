-- Store a delivered record only if it differs from the latest version we have
-- of the same key. So a replay adds nothing, and a real change adds a version.
INSERT INTO raw.records (source, record_key, copy_no, record, origin, run_id)
SELECT %(source)s, new.record_key, new.copy_no, new.record, %(origin)s, %(run_id)s
FROM landing_records AS new
LEFT JOIN LATERAL (
    SELECT old.record
    FROM raw.records AS old
    WHERE old.source = %(source)s
      AND old.record_key = new.record_key
      AND old.copy_no = new.copy_no
    ORDER BY old.raw_id DESC
    LIMIT 1
) AS latest ON true
WHERE latest.record IS DISTINCT FROM new.record
ORDER BY new.line_no
