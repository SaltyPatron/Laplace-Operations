-- Export witnessed implementation objects and nominate single-slot variations.
-- laplace_parts preserves repetitions. For a compressed path, use the stored
-- vertex ordinals and keep the entire run vector as part of the group key.
-- Use check_intersections.py for every ranked group or inspect_body_shape.sql for one.
-- psql -Xwq --csv -v first=... -v second=... -v slots='{4,6}' -f ...
\set ON_ERROR_STOP on
\set FETCH_COUNT 4096
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL work_mem = '96MB';
SET LOCAL jit = off;
WITH claims AS MATERIALIZED (
    SELECT a.witness, a.claim, a.games, parts[1] AS subject, parts[3] AS body
    FROM attestation a JOIN physicality p ON a.claim=p.entity
    CROSS JOIN LATERAL (SELECT laplace_parts(p.path) AS parts OFFSET 0) v
    WHERE a.witness IN (:'first'::blake3, :'second'::blake3) AND a.games>0
      AND ST_NPoints(p.path)=3 AND cardinality(parts)=3
      AND parts[2]=laplace_text_id('implemented by')
), bodies AS MATERIALIZED (
    SELECT body, count(*) AS claims FROM claims GROUP BY body
), vectors AS (
    SELECT b.body, ST_NPoints(p.path) AS width, p.path,
           laplace_path_length(p.path)<>ST_NPoints(p.path) AS compressed
    FROM bodies b JOIN physicality p ON b.body=p.entity
), keys AS (
    SELECT v.body, v.width, r.runs, ARRAY(
        SELECT CASE WHEN s BETWEEN 1 AND width AND width>1
                THEN laplace_compose(ids[1:s-1] || ids[s+1:width]) END
        FROM unnest(:'slots'::int[]) WITH ORDINALITY AS slots(s,i)
        ORDER BY i
    ) AS candidates
    FROM vectors v
    LEFT JOIN LATERAL (
        SELECT array_agg(child ORDER BY ordinal) AS stored,
               array_agg(run_length ORDER BY ordinal) AS runs
        FROM laplace_constituents(CASE WHEN compressed THEN ARRAY[v.body] END)
    ) r ON true
    CROSS JOIN LATERAL (SELECT COALESCE(r.stored,laplace_parts(v.path)) AS ids OFFSET 0) x
)
SELECT c.witness,c.claim,c.games,c.subject,c.body,k.width,k.runs,k.candidates
FROM claims c LEFT JOIN keys k USING(body);
COMMIT;
