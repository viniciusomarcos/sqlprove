SELECT *
FROM (
  SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS revenue
  FROM lineitem
  GROUP BY l_orderkey
) AS r
WHERE l_orderkey < 5000
ORDER BY l_orderkey
