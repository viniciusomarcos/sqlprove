SELECT o_order_year, count(DISTINCT o_custkey) AS customers
FROM orders
GROUP BY o_order_year
ORDER BY o_order_year
