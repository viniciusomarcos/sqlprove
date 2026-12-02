SELECT l_returnflag, l_linestatus, sum(l_quantity) AS qty, sum(l_extendedprice) AS price, count(*) AS n
FROM lineitem
WHERE l_shipdate >= DATE '1995-03-01' AND l_shipdate < DATE '1995-06-01'
GROUP BY l_returnflag, l_linestatus
ORDER BY l_returnflag, l_linestatus
