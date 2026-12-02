SELECT *
FROM (
  SELECT dt, user_id, count(*) AS n,
         rank() OVER (PARTITION BY dt ORDER BY count(*) DESC) AS rk
  FROM events
  GROUP BY dt, user_id
) AS ranked
WHERE dt = DATE '2024-03-01' AND rk <= 10
ORDER BY rk, user_id
