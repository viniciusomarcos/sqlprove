SELECT event_type, count(*) AS n, sum(amount) AS total, avg(amount) AS avg_amount
FROM events
GROUP BY event_type
ORDER BY event_type
