SELECT count(*) AS n, sum(o_totalprice) AS total
FROM orders AS o
WHERE o_order_year = 1996
  AND o_totalprice > (SELECT avg(o2.o_totalprice) FROM orders AS o2 WHERE o2.o_custkey = o.o_custkey)
