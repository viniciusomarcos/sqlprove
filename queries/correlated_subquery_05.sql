SELECT c.c_custkey,
       (SELECT count(*) FROM orders AS o WHERE o.o_custkey = c.c_custkey) AS n_orders
FROM customer AS c
WHERE c.c_nationkey = 7
ORDER BY c.c_custkey
