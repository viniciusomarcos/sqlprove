SELECT DISTINCT o_orderkey, o_custkey, o_totalprice
FROM orders
WHERE o_order_year = 1996 AND o_totalprice > 400000
ORDER BY o_orderkey
