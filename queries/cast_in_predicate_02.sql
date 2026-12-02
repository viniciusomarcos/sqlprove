SELECT event_id, user_id, event_type, amount
FROM events
WHERE CAST(event_id AS VARCHAR) = '123456'
ORDER BY event_id
