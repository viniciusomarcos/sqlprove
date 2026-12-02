SELECT DISTINCT p_brand, p_size
FROM (SELECT DISTINCT p_brand, p_size FROM part) AS t
ORDER BY p_brand, p_size
