SELECT o.o_orderpriority, count(*) AS n, sum(l.l_extendedprice) AS price
FROM lineitem AS l
JOIN orders AS o ON l.l_orderkey = o.o_orderkey
WHERE o.o_order_year = 1995 AND l.l_shipmode = 'AIR'
GROUP BY o.o_orderpriority
ORDER BY o.o_orderpriority
