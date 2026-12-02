SELECT user_id, count(*) AS n
FROM (SELECT * FROM events WHERE dt = DATE '2024-03-15') AS d
GROUP BY user_id
ORDER BY n DESC, user_id
LIMIT 20
