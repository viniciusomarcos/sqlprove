SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total
FROM orders
WHERE CAST(o_order_year AS VARCHAR) = '1995'
GROUP BY o_orderpriority
ORDER BY o_orderpriority
