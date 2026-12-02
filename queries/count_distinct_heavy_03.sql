SELECT l_returnflag, count(DISTINCT l_orderkey) AS orders
FROM lineitem
GROUP BY l_returnflag
ORDER BY l_returnflag
