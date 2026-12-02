WITH x AS (
  SELECT user_id, count(*) AS n
  FROM events
  WHERE dt = DATE '2024-03-01'
  GROUP BY user_id
  ORDER BY n DESC
)
SELECT count(*) AS users, sum(n) AS total_events FROM x
