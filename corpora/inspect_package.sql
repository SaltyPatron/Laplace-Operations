-- Match the package name and revision on the same manifest record and witness.
-- psql -Xwq --csv -v package=mathlib -v roots='{...}' -f inspect_package.sql
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH packages AS MATERIALIZED (
    SELECT a.witness, r.entity AS package_claim,
           (laplace_vertex_ids(ST_PointN(r.path,1)))[1] AS subject,
           (laplace_vertex_ids(ST_PointN(r.path,3)))[1] AS package
    FROM laplace_roles_of(ARRAY[laplace_text_id('resolved package')], ARRAY[laplace_text_id(:'package')]) r
    JOIN attestation a ON a.claim=r.entity AND a.games>0 AND a.witness=ANY(:'roots'::blake3[])
    WHERE ST_NPoints(r.path)=3 AND laplace_path_length(r.path)=3
      AND (laplace_vertex_ids(ST_PointN(r.path,2)))[1]=laplace_text_id('resolved package')
      AND (laplace_vertex_ids(ST_PointN(r.path,3)))[1]=laplace_text_id(:'package')
), pins AS (
    SELECT p.*, r.entity AS claim,(laplace_vertex_ids(ST_PointN(r.path,3)))[1] AS revision
    FROM packages p CROSS JOIN LATERAL laplace_roles_of(
        ARRAY[p.subject], ARRAY[laplace_text_id('resolved revision')]) r
    JOIN attestation a ON a.claim=r.entity AND a.games>0 AND a.witness=p.witness
    WHERE ST_NPoints(r.path)=3 AND laplace_path_length(r.path)=3
      AND (laplace_vertex_ids(ST_PointN(r.path,1)))[1]=p.subject
      AND (laplace_vertex_ids(ST_PointN(r.path,2)))[1]=laplace_text_id('resolved revision')
)
SELECT p.witness,p.subject,p.package_claim,laplace_text(p.package) AS package,
       r.claim,laplace_text(r.revision) AS revision,c.matches
FROM packages p LEFT JOIN pins r USING(witness,subject,package_claim,package)
LEFT JOIN consensus c ON c.claim=r.claim ORDER BY p.witness,p.subject;
COMMIT;
