WITH d AS (
  SELECT dt, count(*) AS n, sum(amount) AS total
  FROM events
  GROUP BY dt
)
SELECT a.dt, a.n, b.n AS prev_n, a.total - b.total AS delta
FROM d AS a
JOIN d AS b ON a.dt = b.dt + 1
WHERE a.dt = DATE '2024-03-01'
