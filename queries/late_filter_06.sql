SELECT *
FROM (
  SELECT dt, event_type, count(*) AS n
  FROM events
  GROUP BY ROLLUP (dt, event_type)
) AS r
WHERE dt = DATE '2024-03-01'
ORDER BY dt, event_type
