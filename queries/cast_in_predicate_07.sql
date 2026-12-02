SELECT l_returnflag, count(*) AS n
FROM lineitem
WHERE CAST(l_ship_year AS VARCHAR) || '-' || lpad(CAST(l_ship_month AS VARCHAR), 2, '0')
      BETWEEN '1996-03' AND '1996-06'
GROUP BY l_returnflag
ORDER BY l_returnflag
