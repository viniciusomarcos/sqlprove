SELECT DISTINCT o_orderpriority, count(*) AS n
FROM orders
GROUP BY o_orderpriority
ORDER BY o_orderpriority
