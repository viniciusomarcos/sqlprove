SELECT event_type, count(*) AS n, sum(amount) AS total
FROM events
WHERE event_ts >= TIMESTAMP '2024-03-04 00:00:00' AND event_ts < TIMESTAMP '2024-03-11 00:00:00'
GROUP BY event_type
ORDER BY event_type
