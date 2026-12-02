SELECT l_ship_year, count(DISTINCT l_partkey) AS parts
FROM lineitem
GROUP BY l_ship_year
ORDER BY l_ship_year
