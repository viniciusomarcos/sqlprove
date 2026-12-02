SELECT dt, count(*) AS n, sum(amount) AS total
FROM events
WHERE year(dt) = 2024 AND month(dt) = 3
GROUP BY dt
ORDER BY dt
