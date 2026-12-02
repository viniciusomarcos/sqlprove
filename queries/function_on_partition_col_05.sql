SELECT o_order_year, o_orderstatus, count(*) AS n, sum(o_totalprice) AS total
FROM orders
WHERE o_order_year % 100 BETWEEN 94 AND 95
GROUP BY o_order_year, o_orderstatus
ORDER BY o_order_year, o_orderstatus
