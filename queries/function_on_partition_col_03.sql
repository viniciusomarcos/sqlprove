SELECT user_id, count(*) AS n
FROM events
WHERE date_trunc('month', dt) = DATE '2024-04-01'
GROUP BY user_id
ORDER BY n DESC, user_id
LIMIT 20
