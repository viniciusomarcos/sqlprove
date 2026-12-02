SELECT event_type, count(*) AS n, avg(amount) AS avg_amount
FROM events
WHERE strftime(dt, '%Y-%m') = '2024-02'
GROUP BY event_type
ORDER BY event_type
