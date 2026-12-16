-- Find witnessed implementations matching all but one stored child ID.
-- Preserve order, repeated vertices and run lengths. A wildcard does not
-- assert that the child is a variable or that the expressions are equivalent.
-- psql -Xwq --csv -v body=... -v slot=... -v roots='{...}' -f inspect_body_shape.sql
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH slots AS (
    SELECT * FROM laplace_constituents(ARRAY[:'body'::blake3])
)
SELECT count(*)>1 AND count(*) FILTER (WHERE ordinal=:'slot'::integer)=1
       AND min(ordinal)=1 AND max(ordinal)=count(*) AND count(DISTINCT ordinal)=count(*) AS valid,
       array_agg(child ORDER BY ordinal) FILTER (WHERE ordinal<>:'slot'::integer) AS fixed
FROM slots \gset
\if :valid
\else
    \echo 'Choose a body with a unique ordered path and a valid child ordinal'
    \quit 1
\endif

WITH reference AS MATERIALIZED (
    SELECT ordinal,child,run_length FROM laplace_constituents(ARRAY[:'body'::blake3])
), candidates AS MATERIALIZED (
    SELECT DISTINCT h.entity FROM laplace_holders(
        ARRAY[(:'fixed'::blake3[])[1]], (:'fixed'::blake3[])[2:]) h
    WHERE ST_NPoints(h.path)=(SELECT count(*) FROM reference)
), comparisons AS (
    SELECT v.entity, v.ordinal, v.child, v.run_length=s.run_length
           AND (v.ordinal=:'slot'::integer OR s.child=v.child) AS ok
    FROM laplace_constituents(ARRAY(SELECT entity FROM candidates)) v
    LEFT JOIN reference s USING(ordinal)
), bodies AS MATERIALIZED (
    SELECT entity, (array_agg(child) FILTER (WHERE ordinal=:'slot'::integer))[1] AS replacement
    FROM comparisons GROUP BY entity
    HAVING count(*)=(SELECT count(*) FROM reference) AND bool_and(ok IS TRUE)
), claims AS (
    SELECT b.entity AS body,b.replacement,r.entity AS claim,(laplace_vertex_ids(ST_PointN(r.path,1)))[1] AS subject
    FROM bodies b CROSS JOIN LATERAL laplace_roles_of(
        ARRAY[b.entity],ARRAY[laplace_text_id('implemented by')]) r
    WHERE ST_NPoints(r.path)=3 AND laplace_path_length(r.path)=3
      AND (laplace_vertex_ids(ST_PointN(r.path,2)))[1]=laplace_text_id('implemented by')
      AND (laplace_vertex_ids(ST_PointN(r.path,3)))[1]=b.entity
)
SELECT a.witness,c.body,c.replacement,c.claim,c.subject,a.games,laplace_text(c.body) AS implementation
FROM claims c JOIN attestation a ON a.claim=c.claim
WHERE a.witness=ANY(:'roots'::blake3[]) AND a.games>0
ORDER BY c.body,a.witness,c.claim;
COMMIT;
