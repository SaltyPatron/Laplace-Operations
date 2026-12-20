-- Check the full population against the Native solver, using a snapshot
-- shared by all batches. Byte prefixes partition work without dropping
-- IDs or assuming any particular witness, source, language or modality.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT extnamespace::regnamespace AS ns FROM pg_extension WHERE extname='laplace' \gset
SET LOCAL search_path = :ns,pg_catalog;
SET LOCAL enable_partitionwise_aggregate=on;
SET LOCAL enable_partitionwise_join=on;
WITH series AS (
    SELECT claim, sum(games) AS games
    FROM attestation WHERE games>0 GROUP BY claim
), compared AS (
    SELECT coalesce(s.claim,c.claim) AS id, s.games, c.matches,
        c.rating,c.deviation,c.volatility
    FROM series s FULL JOIN consensus c ON c.claim=s.claim
)
SELECT count(*) AS identities,
       count(*) FILTER (WHERE games IS NULL) AS missing_testimony,
       count(*) FILTER (WHERE matches IS NULL) AS missing_standing,
       count(*) FILTER (WHERE matches IS DISTINCT FROM games) AS mismatched_matches,
       count(*) FILTER (WHERE NOT (rating>'-Infinity' AND rating<'Infinity'
            AND deviation>0 AND deviation<'Infinity'
            AND volatility>0 AND volatility<'Infinity')) AS invalid_rating,
       sum(games) AS games, sum(matches) AS matches
FROM compared;

WITH scope AS MATERIALIZED (
    SELECT array_agg(DISTINCT witness) AS witnesses FROM attestation WHERE games>0
), batches AS (
    SELECT get_byte(blake3_send(claim),0) AS bucket, array_agg(claim) AS ids
    FROM consensus GROUP BY 1
), replay AS (
    SELECT b.bucket,r.claim,r.rating,r.deviation,r.volatility,r.matches
    FROM batches b CROSS JOIN scope s
    CROSS JOIN LATERAL laplace_standings_scoped(b.ids,s.witnesses) r
), compared AS (
    SELECT r.bucket, count(*) AS checked,
           count(*) FILTER (WHERE r.claim IS NULL) AS missing,
           count(*) FILTER (WHERE c.claim IS NULL) AS extra,
           count(*) FILTER (WHERE c.matches IS DISTINCT FROM r.matches) AS matches_changed,
           count(*) FILTER (WHERE float8send(c.rating) IS DISTINCT FROM float8send(r.rating)) AS rating_changed,
           count(*) FILTER (WHERE float8send(c.deviation) IS DISTINCT FROM float8send(r.deviation)) AS deviation_changed,
           count(*) FILTER (WHERE float8send(c.volatility) IS DISTINCT FROM float8send(r.volatility)) AS volatility_changed
    FROM consensus c FULL JOIN replay r ON c.claim=r.claim
    GROUP BY r.bucket
)
SELECT current_database(), transaction_timestamp(), (SELECT cardinality(witnesses) FROM scope) AS witnesses,
       count(bucket) AS batches, sum(checked) AS checked, sum(missing) AS missing, sum(extra) AS extra,
       sum(matches_changed) AS matches_changed, sum(rating_changed) AS rating_changed,
       sum(deviation_changed) AS deviation_changed, sum(volatility_changed) AS volatility_changed
FROM compared;
ROLLBACK;
