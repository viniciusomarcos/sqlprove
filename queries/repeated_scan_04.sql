SELECT
  (SELECT sum(l_quantity) FROM lineitem WHERE l_shipdate < DATE '1995-01-01') AS qty_before_1995,
  (SELECT sum(l_quantity) FROM lineitem WHERE l_shipdate >= DATE '1995-01-01' AND l_shipdate < DATE '1996-01-01') AS qty_1995,
  (SELECT sum(l_quantity) FROM lineitem WHERE l_shipdate >= DATE '1996-01-01') AS qty_from_1996
