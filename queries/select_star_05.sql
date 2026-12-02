SELECT p.p_size, sum(l.l_quantity) AS qty
FROM (SELECT * FROM lineitem) AS l
JOIN (SELECT * FROM part) AS p ON l.l_partkey = p.p_partkey
GROUP BY p.p_size
ORDER BY p.p_size
