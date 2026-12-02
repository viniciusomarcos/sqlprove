SELECT c.c_mktsegment, count(*) AS n
FROM customer AS c
WHERE EXISTS (SELECT 1 FROM orders AS o WHERE o.o_custkey = c.c_custkey AND o.o_totalprice > 400000)
GROUP BY c.c_mktsegment
ORDER BY c.c_mktsegment
