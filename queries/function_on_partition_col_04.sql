SELECT l_ship_year * 100 + l_ship_month AS ym, count(*) AS n, sum(l_extendedprice) AS price
FROM lineitem
WHERE l_ship_year * 100 + l_ship_month BETWEEN 199401 AND 199406
GROUP BY ym
ORDER BY ym
