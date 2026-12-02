WITH e AS (SELECT * FROM events)
SELECT event_type, count(*) AS n
FROM e
GROUP BY event_type
ORDER BY event_type
