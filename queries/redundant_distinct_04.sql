SELECT sum(c) AS total
FROM (
  SELECT l_returnflag, count(*) AS c
  FROM lineitem
  GROUP BY l_returnflag
  ORDER BY l_returnflag
) AS t
