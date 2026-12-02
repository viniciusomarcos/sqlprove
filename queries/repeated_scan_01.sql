SELECT
  (SELECT count(*) FROM events WHERE event_type = 'view' AND dt BETWEEN DATE '2024-03-01' AND DATE '2024-03-31') AS views,
  (SELECT count(*) FROM events WHERE event_type = 'click' AND dt BETWEEN DATE '2024-03-01' AND DATE '2024-03-31') AS clicks,
  (SELECT count(*) FROM events WHERE event_type = 'buy' AND dt BETWEEN DATE '2024-03-01' AND DATE '2024-03-31') AS buys,
  (SELECT sum(amount) FROM events WHERE event_type = 'buy' AND dt BETWEEN DATE '2024-03-01' AND DATE '2024-03-31') AS buy_amount
