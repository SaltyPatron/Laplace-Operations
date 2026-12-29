-- Run with psql -X on the desktop substrate. The default exercises one
-- ordered batch and rolls back. -v apply=1 checks and publishes the whole set.
\set ON_ERROR_STOP on
\set VERBOSITY verbose
\timing on
\if :{?apply}
\else
\set apply 0
\endif
BEGIN;
SET LOCAL search_path = pg_catalog, pg_temp, public;
SET LOCAL lock_timeout = '10s';
SET LOCAL application_name = 'laplace-wikidata-refold';
DO $$
BEGIN
    IF current_database() <> 'laplace' OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1'
       OR pg_is_in_recovery() OR current_setting('server_version_num')::int / 10000 <> 18 THEN
        RAISE EXCEPTION 'Expected local writable PG18 laplace';
    END IF;
END $$;
SELECT current_database(), pg_postmaster_start_time(), extversion
  FROM pg_extension WHERE extname='laplace';

-- Resolve the actual trunk registrations. The hash of a source name is
-- the source's name handle and cannot stand in for its witness trunk.
CREATE TEMP TABLE desired (name text PRIMARY KEY) ON COMMIT DROP;
INSERT INTO desired VALUES ('Wikidata CILI World'), ('Wikidata Chess'),
    ('Wikidata Mathematics and Algorithms'), ('Wikidata Property Catalog'), ('Wikidata World Core');
CREATE TEMP TABLE registrations ON COMMIT DROP AS
    SELECT w.name,w.witness AS id,laplace_text_id('Wikidata') AS lineage,
           w.trust,w.lineage AS old_root
    FROM laplace_witnesses_named() w JOIN desired d USING(name);
ALTER TABLE registrations ADD PRIMARY KEY (id), ADD UNIQUE (name);
TABLE registrations;
DO $$
DECLARE rows_locked int;
BEGIN
    PERFORM a.claim FROM attestation a JOIN registrations r ON r.id=a.claim
      WHERE a.claim=a.witness AND a.games=0 AND a.trust=r.trust
        AND a.lineage IS NOT DISTINCT FROM r.old_root
        AND (r.old_root IS NULL OR r.old_root=r.lineage)
        AND EXISTS (SELECT FROM entity e WHERE e.id=r.lineage)
      ORDER BY a.claim FOR UPDATE OF a;
    GET DIAGNOSTICS rows_locked = ROW_COUNT;
    IF rows_locked <> (SELECT count(*) FROM desired) THEN
        RAISE EXCEPTION 'Incomplete, ambiguous or conflicting registrations';
    END IF;
END $$;

-- Keep the prior registrations and standings visible until every group
-- has passed. The empty pending table supplies no new observations.
CREATE UNLOGGED TABLE stage.wikidata_refold_pending (
    claim blake3 NOT NULL, witness blake3 NOT NULL, lineage blake3,
    games bigint NOT NULL, score double precision NOT NULL, trust double precision NOT NULL,
    PRIMARY KEY (claim,witness)
);
CREATE TEMP TABLE changes ON COMMIT DROP AS SELECT id,lineage,trust FROM registrations WHERE old_root IS NULL;
SELECT laplace_register_witnesses('pg_temp.changes') AS registered;
DO $$
BEGIN
    IF EXISTS (SELECT FROM registrations r LEFT JOIN attestation a
               ON a.claim=r.id AND a.witness=r.id
               WHERE a.lineage IS DISTINCT FROM r.lineage OR a.trust IS DISTINCT FROM r.trust) THEN
        RAISE EXCEPTION 'Witness registration or trust mismatch';
    END IF;
END $$;

-- Materialize the complete distinct set once. A claim with multiple
-- cartridges or lineage rows enters only one ordered input batch.
CREATE TEMP TABLE refold_keys ON COMMIT DROP AS
    SELECT row_number() OVER (ORDER BY claim) AS seq,claim FROM (
        SELECT DISTINCT claim FROM attestation WHERE games>0 AND witness IN (SELECT id FROM registrations)
    ) q;
CREATE UNIQUE INDEX ON refold_keys(seq);
ANALYZE refold_keys;
SELECT count(*) AS total FROM refold_keys \gset
\echo Distinct claims :total
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM refold_keys) THEN RAISE EXCEPTION 'No testimony'; END IF;
END $$;

CREATE FUNCTION pg_temp.refold_range(first_seq bigint,last_seq bigint) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE ids blake3[]; written bigint; verified bigint; started timestamptz;
BEGIN
    SELECT array_agg(claim ORDER BY seq) INTO ids FROM refold_keys WHERE seq BETWEEN first_seq AND last_seq;
    IF cardinality(ids) IS DISTINCT FROM (last_seq-first_seq+1) THEN
        RAISE EXCEPTION 'Incomplete input [%..%]', first_seq,last_seq;
    END IF;
    started:=clock_timestamp();
    RAISE NOTICE 'Publishing [%..%] at %',first_seq,last_seq,started;
    written:=laplace_attest_series('stage.wikidata_refold_pending',ids);
    RAISE NOTICE 'Published % including rivals in %',written,clock_timestamp()-started;
    started:=clock_timestamp();
    SELECT count(*) INTO verified FROM laplace_series_snapshot('stage.wikidata_refold_pending',ids) s
        JOIN laplace_standings(ids) c USING(claim)
        WHERE (s.rating,s.deviation,s.volatility,s.matches) IS NOT DISTINCT FROM
              (c.rating,c.deviation,c.volatility,c.matches);
    IF verified<>cardinality(ids) THEN
        RAISE EXCEPTION 'Standing parity % of % in [%..%]',verified,cardinality(ids),first_seq,last_seq;
    END IF;
    RAISE NOTICE 'Verified [%..%] in %',first_seq,last_seq,clock_timestamp()-started;
    RETURN verified;
END $$;
-- Keep each invocation inside the native consensus chunk.
\set batch 32768
SELECT * FROM laplace_scan_counters(true);
SELECT 'before' AS phase,s.* FROM laplace_standings(ARRAY(
    SELECT claim FROM refold_keys WHERE seq<=8 ORDER BY seq)) s ORDER BY s.claim;
\if :apply
SELECT format('SELECT pg_temp.refold_range(%s,%s)',i,least(i+:batch-1,:total))
    FROM generate_series(1::bigint,:total,:batch) i ORDER BY i \gexec
\else
EXPLAIN (ANALYZE,BUFFERS) SELECT pg_temp.refold_range(1,least(:batch,:total));
\endif
SELECT * FROM laplace_scan_counters();
SELECT 'after' AS phase,s.* FROM laplace_standings(ARRAY(
    SELECT claim FROM refold_keys WHERE seq<=8 ORDER BY seq)) s ORDER BY s.claim;
SELECT w.name,w.witness,w.lineage,w.trust FROM laplace_witnesses_named() w JOIN desired d USING(name) ORDER BY name;
DROP TABLE stage.wikidata_refold_pending;
\if :apply
COMMIT;
\else
ROLLBACK;
\endif
