SELECT c.c_mktsegment, count(*) AS n, sum(e.amount) AS total
FROM events AS e
JOIN customer AS c ON e.user_id = c.c_custkey
WHERE e.dt >= DATE '2024-03-01' AND e.dt < DATE '2024-04-01'
GROUP BY c.c_mktsegment
ORDER BY c.c_mktsegment
