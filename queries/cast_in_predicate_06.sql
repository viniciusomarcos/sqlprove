SELECT l_shipmode, count(*) AS n, sum(l_extendedprice) AS price
FROM lineitem
WHERE CAST(l_ship_year AS VARCHAR) || lpad(CAST(l_ship_month AS VARCHAR), 2, '0') = '199507'
GROUP BY l_shipmode
ORDER BY l_shipmode
