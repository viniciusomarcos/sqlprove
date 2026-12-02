SELECT l_shipmode, count(*) AS n
FROM lineitem
WHERE CAST(l_shipdate AS VARCHAR) >= '1996-06-01' AND CAST(l_shipdate AS VARCHAR) < '1996-07-01'
GROUP BY l_shipmode
ORDER BY l_shipmode
