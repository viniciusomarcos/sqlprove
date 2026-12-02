SELECT *
FROM (
  SELECT dt, event_id, event_type, amount,
         sum(amount) OVER (PARTITION BY dt ORDER BY event_id) AS running_amount
  FROM events
) AS w
WHERE dt = DATE '2024-02-14' AND event_type = 'buy'
ORDER BY event_id
