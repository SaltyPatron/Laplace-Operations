-- Compare complete attested triples separately from shared objects in the
-- same role. Match the ordered second and third slots, even when two
-- declarations have different subjects. Render only after matching IDs.
-- psql -Xwq --csv -v first=... -v second=... -f compare_readings.sql
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH readings AS (
    SELECT a.witness, a.claim, (laplace_vertex_ids(ST_PointN(p.path,2)))[1] AS role,
           (laplace_vertex_ids(ST_PointN(p.path,3)))[1] AS object
    FROM attestation a JOIN physicality p ON p.entity=a.claim
    WHERE a.witness IN (:'first'::blake3, :'second'::blake3) AND a.games>0
      AND ST_NPoints(p.path)=3 AND laplace_path_length(p.path)=3
), paired AS (
    SELECT role, object, count(*) FILTER (WHERE witness=:'first'::blake3) AS n1,
           count(*) FILTER (WHERE witness=:'second'::blake3) AS n2,
           min(claim::text) FILTER (WHERE witness=:'first'::blake3) AS example1,
           min(claim::text) FILTER (WHERE witness=:'second'::blake3) AS example2
    FROM readings GROUP BY role,object
), totals AS (
    SELECT role, count(*) FILTER (WHERE n1>0) AS first_values,
           count(*) FILTER (WHERE n2>0) AS second_values,
           sum(n1) AS first_claims, sum(n2) AS second_claims,
           count(*) FILTER (WHERE n1>0 AND n2>0) AS common_values,
           min(object::text) FILTER (WHERE n1>0 AND n2>0 AND example1<>example2) AS common_object
    FROM paired GROUP BY role
)
SELECT laplace_text(t.role) AS relation, t.first_values,t.second_values,t.first_claims,t.second_claims,
       t.common_values,t.common_object,p.example1,p.example2
FROM totals t LEFT JOIN paired p ON p.role=t.role AND p.object=t.common_object::blake3
ORDER BY t.common_values DESC, t.role;
COMMIT;
