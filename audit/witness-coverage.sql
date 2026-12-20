-- One snapshot of all stored testimony, including unregistered witnesses,
-- missing standings, unattested standings and empty registrations.
-- Counts under a witness are testimony rows. A shared standing belongs to
-- every witness that speaks about that identity and is counted once in
-- the independent consensus total.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT extnamespace::regnamespace AS ns FROM pg_extension WHERE extname='laplace' \gset
SET LOCAL search_path = :ns,pg_catalog;
WITH registry AS MATERIALIZED (
    SELECT witness,name,lineage,parts,readings FROM laplace_witnesses_named()
), totals AS (
    SELECT a.witness,
           count(a.claim) AS testimony,
           count(*) FILTER (WHERE a.claim IS NULL) AS unattested_standings,
           count(*) FILTER (WHERE c.claim IS NULL) AS missing_standings,
           count(*) FILTER (WHERE c.matches=0) AS zero_match_rows,
           count(*) FILTER (WHERE c.rating>1500 AND a.claim IS NOT NULL) AS above_prior,
           count(*) FILTER (WHERE c.rating<1500 AND a.claim IS NOT NULL) AS below_prior,
           sum(a.games) AS games,sum(a.tokens) AS tokens
    -- The zero-game self rows in attestation_row_shape register witnesses.
    -- They carry trust and do not enter the Glicko series.
    FROM (SELECT * FROM attestation WHERE games>0) a FULL JOIN consensus c ON c.claim=a.claim
    GROUP BY a.witness
), measurements AS (
    SELECT CASE WHEN t.unattested_standings>0 THEN 'standings_without_testimony'
                WHEN r.witness IS NULL THEN 'unregistered'
                WHEN t.witness IS NULL THEN 'empty_registration'
                ELSE 'registered' END AS status,
           coalesce(t.witness,r.witness) AS witness,r.name,r.lineage,r.parts,r.readings,
           coalesce(t.testimony,0) AS testimony,t.unattested_standings,t.missing_standings,
           t.zero_match_rows,t.above_prior,t.below_prior,t.games,t.tokens
    FROM totals t FULL JOIN registry r USING(witness)
)
SELECT json_build_object('database',current_database(),'server',inet_server_addr(),
    'snapshot',pg_current_snapshot()::text,'measured_at',transaction_timestamp(),
    'extension',(SELECT extversion FROM pg_extension WHERE extname='laplace'),
    'consensus',(SELECT count(*) FROM consensus),
    'registrations',(SELECT count(*) FROM attestation WHERE games=0 AND claim=witness),
    'attestation',(SELECT count(*) FROM attestation),
    'witnesses',coalesce(json_agg(m ORDER BY status,name,witness),'[]'::json))
FROM measurements m;
ROLLBACK;
