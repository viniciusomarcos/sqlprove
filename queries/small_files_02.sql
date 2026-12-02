SELECT dt, count(*) AS n
FROM events
GROUP BY dt
ORDER BY dt
