SELECT date_trunc('hour', event_ts) AS hour, count(*) AS n
FROM events
WHERE dt = DATE '2024-03-10'
GROUP BY hour
ORDER BY hour
