SELECT
  (SELECT count(*) FROM orders WHERE o_orderstatus = 'F') AS finished,
  (SELECT count(*) FROM orders WHERE o_orderstatus = 'O') AS open_orders,
  (SELECT count(*) FROM orders WHERE o_orderstatus = 'P') AS partial,
  (SELECT count(*) FROM orders) AS total
