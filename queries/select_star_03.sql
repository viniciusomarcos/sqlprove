WITH o AS (SELECT * FROM orders), c AS (SELECT * FROM customer)
SELECT c.c_nationkey, count(*) AS n_orders, sum(o.o_totalprice) AS total
FROM o JOIN c ON o.o_custkey = c.c_custkey
GROUP BY c.c_nationkey
ORDER BY c.c_nationkey
