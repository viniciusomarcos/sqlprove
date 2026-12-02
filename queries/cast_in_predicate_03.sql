SELECT l_ship_year, count(*) AS n, sum(l_extendedprice) AS price
FROM lineitem
WHERE CAST(l_ship_year AS VARCHAR) IN ('1995', '1996')
GROUP BY l_ship_year
ORDER BY l_ship_year
