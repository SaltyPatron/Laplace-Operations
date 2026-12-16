-- Compare a bounded, independently expanded pair of witness trees against
-- the native aggregate. Supply two small registered witnesses with -v a=...
-- -v b=... . Use the first again as a comparison set to check propagation.
\set ON_ERROR_STOP on
WITH RECURSIVE roots AS (
    SELECT :'a'::blake3 AS id, 5 AS membership
    UNION ALL
    SELECT :'b'::blake3,2
), descent(id,membership) AS (
    SELECT id,membership FROM roots
    UNION
    SELECT p.child, d.membership FROM descent d
    CROSS JOIN LATERAL laplace_constituents(ARRAY[d.id]) p
), entities AS (
    SELECT id,bit_or(membership) AS groups FROM descent GROUP BY id
), annotated AS MATERIALIZED (
    SELECT id, groups, EXISTS(SELECT FROM physicality WHERE entity=e.id) AS has_path
    FROM entities e
), expected AS (
    SELECT groups, count(*) FILTER(WHERE has_path) AS compositions,
           count(*) FILTER(WHERE NOT has_path) AS leaves FROM annotated GROUP BY groups
), observed AS (
    SELECT in_first::integer + 2*in_second::integer + 4*in_comparison::integer AS groups,
           compositions,leaves
    FROM laplace_witness_overlap(ARRAY[:'a'::blake3], ARRAY[:'b'::blake3], ARRAY[:'a'::blake3])
), common AS (
    SELECT id, in_first::integer + 2*in_second::integer + 4*in_comparison::integer AS groups,
           has_path
    FROM laplace_witness_intersections(ARRAY[:'a'::blake3], ARRAY[:'b'::blake3], ARRAY[:'a'::blake3])
), wanted AS (
    SELECT * FROM annotated WHERE groups IN (3,5,6,7)
)
SELECT NOT EXISTS(
    (SELECT * FROM expected EXCEPT ALL SELECT * FROM observed)
    UNION ALL
    (SELECT * FROM observed EXCEPT ALL SELECT * FROM expected)
) AND NOT EXISTS(
    (SELECT * FROM wanted EXCEPT ALL SELECT * FROM common)
    UNION ALL
    (SELECT * FROM common EXCEPT ALL SELECT * FROM wanted)
) AS exact_match \gset
\if :exact_match
  \echo 'Every membership region agrees with independent traversal.'
\else
  \echo 'Witness closure mismatch.'
  SELECT 1/0;
\endif
