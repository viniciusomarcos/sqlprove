SELECT count(*) AS n
FROM events AS e
WHERE e.dt = DATE '2024-03-15'
  AND e.amount > (SELECT avg(e2.amount) FROM events AS e2
                  WHERE e2.user_id = e.user_id AND e2.dt = DATE '2024-03-15')
