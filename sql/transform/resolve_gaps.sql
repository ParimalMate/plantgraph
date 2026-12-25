-- A gap that is not there any more was filled by late rows.
UPDATE ops.incidents AS i
SET status = 'resolved'
FROM model.timeseries AS t
WHERE i.check_name = 'gaps'
  AND i.status = 'open'
  AND i.subject = t.source_tag
  AND t.timeseries_id = ANY (%(sensors)s)
  AND i.end_ts >= %(start)s AND i.start_ts < %(end)s
  AND NOT EXISTS (
      SELECT 1 FROM gaps_found AS g
      WHERE g.source_tag = i.subject AND g.last_ts = i.start_ts
  )
