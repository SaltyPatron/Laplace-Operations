-- psql -X -v collection=<source file collection> -v first=2 -v last=12 -f inspect_recovery.sql
-- Compare complete contained testimony, including multiplicities, position and lineage.
\set ON_ERROR_STOP on
BEGIN READ ONLY;
WITH files AS MATERIALIZED (
    SELECT c.child, c.ordinal
    FROM laplace_constituents(ARRAY[:'collection'::blake3]) c
    WHERE c.ordinal BETWEEN :first AND :last
), together AS MATERIALIZED (
    SELECT * FROM laplace_contained_series(ARRAY(SELECT child FROM files ORDER BY ordinal))
), apart AS MATERIALIZED (
    SELECT s.* FROM files f CROSS JOIN LATERAL laplace_contained_series(ARRAY[f.child]) s
), differences AS (
    (TABLE together EXCEPT ALL TABLE apart)
    UNION ALL
    (TABLE apart EXCEPT ALL TABLE together)
)
SELECT (SELECT count(*) FROM files) AS files,
       (SELECT count(DISTINCT trunk) FROM together) AS testifying_files,
       (SELECT sum(games) FROM together) AS observations,
       (SELECT sum(tokens) FROM together) AS statements,
       (SELECT count(*) FROM (SELECT claim FROM together GROUP BY claim HAVING count(DISTINCT trunk)>1) s)
           AS shared_claims,
       (SELECT count(*) FROM differences) AS discrepancies;
COMMIT;
