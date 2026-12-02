SELECT n.n_name, count(*) AS n, sum(l.l_quantity) AS qty
FROM lineitem AS l
JOIN part AS p ON l.l_partkey = p.p_partkey
JOIN supplier AS s ON l.l_suppkey = s.s_suppkey
JOIN nation AS n ON s.s_nationkey = n.n_nationkey
WHERE p.p_size = 15
GROUP BY n.n_name
ORDER BY n.n_name
