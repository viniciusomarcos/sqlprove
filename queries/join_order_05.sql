SELECT p.p_size, count(*) AS n, sum(ps.ps_availqty) AS avail
FROM partsupp AS ps
JOIN lineitem AS l ON ps.ps_partkey = l.l_partkey AND ps.ps_suppkey = l.l_suppkey
JOIN part AS p ON p.p_partkey = ps.ps_partkey
GROUP BY p.p_size
ORDER BY p.p_size
