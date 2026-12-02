SELECT * FROM (
  SELECT 'AIR' AS mode, sum(l_extendedprice) AS price, count(*) AS n FROM lineitem WHERE l_shipmode = 'AIR'
  UNION ALL
  SELECT 'RAIL', sum(l_extendedprice), count(*) FROM lineitem WHERE l_shipmode = 'RAIL'
  UNION ALL
  SELECT 'SHIP', sum(l_extendedprice), count(*) FROM lineitem WHERE l_shipmode = 'SHIP'
) AS u
ORDER BY mode
