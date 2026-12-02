SELECT l_shipmode, count(*) AS n
FROM lineitem
WHERE l_shipdate = DATE '1996-07-15'
GROUP BY l_shipmode
ORDER BY l_shipmode
