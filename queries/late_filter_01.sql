SELECT *
FROM (
  SELECT dt, event_type, count(*) AS n, sum(amount) AS total
  FROM events
  GROUP BY dt, event_type
) AS daily
WHERE dt >= DATE '2024-05-01' AND dt < DATE '2024-05-08'
ORDER BY dt, event_type
