-- psql -Xwq --csv -v roots='{...}' -f audit_math_testimony.sql
-- Each row in these readings is expected to be an ordered three-part claim.
-- Check that assumption and reconcile the totals independently of the paths.
-- Never use an unordered set of vertex IDs to recover a predicate.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH totals AS MATERIALIZED (
    SELECT witness, count(*) AS expected_rows, sum(games) AS expected_games,
           sum(tokens) AS expected_tokens
    FROM attestation
    WHERE witness=ANY(:'roots'::blake3[]) AND claim<>witness
    GROUP BY witness
), grouped AS (
    SELECT a.witness,
           CASE WHEN laplace_path_length(p.path)=3 AND ST_NPoints(p.path)=3 THEN
                (laplace_vertex_ids(ST_PointN(p.path,2)))[1] END AS predicate,
           count(*) AS claim_rows, sum(a.games) AS games, sum(a.tokens) AS tokens,
           count(*) FILTER (WHERE a."position" IS NOT NULL AND a."position"<>0) AS positioned,
           count(*) FILTER (WHERE a.score<>1) AS other_outcomes,
           count(*) FILTER (WHERE a.lineage IS NOT NULL OR a.trust IS NOT NULL) AS overrides,
           min(a.claim::text) AS example
    FROM attestation a JOIN physicality p ON p.entity=a.claim
    WHERE a.witness=ANY(:'roots'::blake3[]) AND a.claim<>a.witness
    GROUP BY 1,2
)
SELECT t.witness, g.predicate, laplace_text(g.predicate) AS relation,
       g.claim_rows, g.games, g.tokens, g.positioned, g.other_outcomes, g.overrides,
       g.example, t.expected_rows, t.expected_games, t.expected_tokens
FROM totals t LEFT JOIN grouped g USING(witness)
ORDER BY t.witness, g.predicate;
COMMIT;
