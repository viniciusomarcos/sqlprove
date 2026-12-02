SELECT event_type, count(*) AS n
FROM events
WHERE CAST(dt AS VARCHAR) LIKE '2024-03%'
GROUP BY event_type
ORDER BY event_type
