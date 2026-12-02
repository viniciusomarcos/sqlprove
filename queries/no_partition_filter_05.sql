SELECT user_id, sum(amount) AS total
FROM events
WHERE event_ts BETWEEN TIMESTAMP '2024-05-01 00:00:00' AND TIMESTAMP '2024-05-03 23:59:59'
  AND event_type = 'buy'
GROUP BY user_id
ORDER BY total DESC, user_id
LIMIT 25
