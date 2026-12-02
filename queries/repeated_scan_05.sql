SELECT a.dt, a.n AS n_today, b.n AS n_yesterday
FROM (SELECT dt, count(*) AS n FROM events GROUP BY dt) AS a
JOIN (SELECT dt + 1 AS dt, count(*) AS n FROM events GROUP BY dt) AS b ON a.dt = b.dt
ORDER BY a.dt
