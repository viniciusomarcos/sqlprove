SELECT count(DISTINCT user_id) AS users
FROM events
WHERE dt >= DATE '2024-04-01'
