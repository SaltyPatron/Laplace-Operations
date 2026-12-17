-- File-local reading index. Keep bodies as IDs. Realize only the requested
-- roles, once per distinct object, after selecting the witness and predicate.
-- psql -Xwq --csv -v witness=... -f reading_index.sql
\set ON_ERROR_STOP on
\set FETCH_COUNT 4096
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH roles AS MATERIALIZED (
    SELECT label,laplace_text_id(label) AS predicate FROM unnest(ARRAY[
      'imported module','declared namespace','declared identifier','declares constructor','declaration signature',
      'implemented by','contains sorry placeholder','defines label','references label',
      'section heading','formula','cites','bibliography label'
    ]) label
), selected AS MATERIALIZED (
    SELECT a.claim,a.games,a.tokens,c.matches,parts[1] AS subject,r.label AS relation,
           parts[3] AS object
    FROM attestation a JOIN physicality p ON p.entity=a.claim
    CROSS JOIN LATERAL (SELECT laplace_parts(p.path) AS parts OFFSET 0) x
    JOIN roles r ON r.predicate=parts[2]
    LEFT JOIN consensus c ON c.claim=a.claim
    WHERE a.witness=:'witness'::blake3 AND a.games>0 AND cardinality(parts)=3
), render AS MATERIALIZED (
    SELECT object,laplace_text(object) AS value
    FROM (SELECT DISTINCT object FROM selected WHERE relation<>'implemented by') d
)
SELECT :'witness' AS witness,s.*,CASE WHEN relation<>'implemented by' THEN value END AS value
FROM selected s LEFT JOIN render USING(object)
ORDER BY s.claim;
COMMIT;
