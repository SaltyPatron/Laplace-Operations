-- psql -X. The default checks sampled publication under rollback. With apply=1
-- registration commits first, then each discovery and publication statement
-- commits independently. Reruns rebuild the plan from the original trunk
-- identities, including after registration has already committed.
\set ON_ERROR_STOP on
\set VERBOSITY verbose
\timing on
\if :{?apply}
\else
\set apply 0
\endif
\set AUTOCOMMIT on
\set batch 32768
SET search_path = pg_catalog, pg_temp, public;
SET lock_timeout = '10s';
SET application_name = 'laplace-wikidata-refold';
DO $$
BEGIN
    -- Loading the extension establishes its per-backend cache settings.
    IF NOT EXISTS (SELECT FROM public.laplace_highway_ready() WHERE registry_ready AND has_matching_mask) THEN
        RAISE EXCEPTION 'Highway cache unavailable';
    END IF;
    IF current_database() <> 'laplace' OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1'
       OR to_regprocedure('public.laplace_rivalry_slots(public.blake3[])') IS NULL
       OR nullif(current_setting('laplace.routes',true),'') IS NULL
       OR pg_is_in_recovery() OR current_setting('server_version_num')::int / 10000 <> 18 THEN
        RAISE EXCEPTION 'Expected local writable PG18 laplace';
    END IF;
END $$;
SELECT current_database(), pg_postmaster_start_time(), extversion
  FROM pg_extension WHERE extname='laplace';

-- Resolve the actual trunk registrations. The hash of a source name is
-- the source's name handle and cannot stand in for its witness trunk.
CREATE TEMP TABLE desired (name text PRIMARY KEY);
INSERT INTO desired VALUES ('Wikidata CILI World'), ('Wikidata Chess'),
    ('Wikidata Mathematics and Algorithms'), ('Wikidata Property Catalog'), ('Wikidata World Core');
CREATE TEMP TABLE registrations AS
    SELECT w.name,w.witness AS id,laplace_text_id('Wikidata') AS lineage,
           w.trust,w.lineage AS old_root
    FROM laplace_witnesses_named() w JOIN desired d USING(name);
ALTER TABLE registrations ADD PRIMARY KEY (id), ADD UNIQUE (name);
TABLE registrations;
BEGIN;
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

\if :apply
COMMIT;
\endif

-- Explicit testimony lineage takes precedence over the declaring witness.
-- Include descendants and testimony already using the shared root. Do not
-- conflate the five pre-repair identities on a retry.
CREATE TEMP TABLE roots AS
WITH RECURSIVE seed(id,bit) AS (
    SELECT id,1::bigint << (row_number() OVER (ORDER BY id))::integer FROM registrations
    UNION ALL SELECT DISTINCT lineage,1::bigint FROM registrations
), ancestry(id,bit) AS (
    SELECT * FROM seed
    UNION
    SELECT w.witness,a.bit FROM ancestry a JOIN laplace_witness_trust() w ON w.lineage=a.id
    WHERE NOT EXISTS (SELECT FROM seed s WHERE s.id=w.witness)
)
SELECT * FROM ancestry;
ALTER TABLE roots ADD PRIMARY KEY(id);
ANALYZE roots;

CREATE FUNCTION pg_temp.check_roots() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM registrations r LEFT JOIN attestation a ON a.claim=r.id AND a.witness=r.id
               WHERE a.lineage IS DISTINCT FROM r.lineage OR a.trust IS DISTINCT FROM r.trust)
       OR EXISTS (SELECT FROM laplace_witness_trust() w JOIN registrations r ON w.witness=r.lineage
                  WHERE w.lineage IS NOT NULL AND w.lineage<>w.witness) THEN
        RAISE EXCEPTION 'Registration changed during reconciliation';
    END IF;
END $$;
SELECT pg_temp.check_roots();

-- Scan each attestation leaf once. A claim may have multiple original
-- roots. Each per-leaf summary is independent of visibility in other leaves.
CREATE TEMP TABLE contributions(claim blake3 NOT NULL, bits bigint NOT NULL);
\if :apply
SELECT format('INSERT INTO contributions
    SELECT a.claim, bit_or(r.bit) FROM ONLY %s a JOIN roots r ON r.id=coalesce(a.lineage,a.witness)
    WHERE a.games>0 GROUP BY a.claim',relid)
  FROM pg_partition_tree('public.attestation') WHERE isleaf ORDER BY relid::oid \gexec
\else
-- Seed the rollback run from real registered testimony. Include every
-- other cartridge on each selected claim, regardless of witness order.
CREATE TEMP TABLE sample_keys(claim blake3 PRIMARY KEY);
SELECT format('INSERT INTO sample_keys SELECT claim FROM attestation WHERE games>0 AND witness=%L::blake3 LIMIT 128 ON CONFLICT DO NOTHING',id)
  FROM registrations ORDER BY id \gexec
INSERT INTO contributions
SELECT a.claim,bit_or(r.bit) FROM sample_keys s JOIN attestation a USING(claim)
JOIN roots r ON r.id=coalesce(a.lineage,a.witness) WHERE a.games>0 GROUP BY a.claim;
\endif
ANALYZE contributions;
CREATE TEMP TABLE targets AS
SELECT row_number() OVER (ORDER BY claim) seq, claim, bit_or(bits) bits FROM contributions GROUP BY claim;
DROP TABLE contributions;
CREATE UNIQUE INDEX ON targets(seq);
ANALYZE targets;
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM targets) THEN RAISE EXCEPTION 'No testimony'; END IF;
END $$;
SELECT count(*) AS distinct_claims, count(*) FILTER (WHERE bit_count(bits::bit(64))>1) AS direct_collisions FROM targets;

-- Use exactly the publisher's native classification. The bytea key includes
-- both IDs and the mode/tag. Never group distinct isolated claims together.
CREATE TEMP TABLE members(seq bigint NOT NULL, claim blake3 NOT NULL, bits bigint NOT NULL, slot_key bytea);
CREATE FUNCTION pg_temp.classify(first_seq bigint,last_seq bigint) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN
    WITH t AS MATERIALIZED (SELECT * FROM targets WHERE seq BETWEEN first_seq AND last_seq)
    INSERT INTO members
    SELECT t.seq,t.claim,t.bits,s.slot_key FROM t
    JOIN laplace_rivalry_slots(ARRAY(SELECT claim FROM t ORDER BY seq)) s USING(claim);
    GET DIAGNOSTICS n=ROW_COUNT;
    IF n<>last_seq-first_seq+1 THEN RAISE EXCEPTION 'Incomplete slot projection [%..%]',first_seq,last_seq; END IF;
    RETURN last_seq;
END $$;
SELECT format('SELECT pg_temp.classify(%s,%s)',i,least(i+:batch-1,n))
  FROM (SELECT count(*) n FROM targets) a,generate_series(1::bigint,n,:batch) i ORDER BY i \gexec
ANALYZE members;
-- One representative per affected slot is sufficient. Native publication
-- expands it to all rivals, including claims from unrelated witnesses.
CREATE TEMP TABLE affected_slots AS
    SELECT slot_key,min(seq) seq,count(*) AS siblings FROM members WHERE slot_key IS NOT NULL
    GROUP BY slot_key HAVING bit_count(bit_or(bits)::bit(64))>1;
SELECT count(*) AS affected_slots,sum(siblings) AS affected_members FROM affected_slots;
CREATE TEMP TABLE refold_keys AS
    SELECT row_number() OVER (ORDER BY seq) AS seq,claim FROM (
        SELECT seq,claim FROM members WHERE slot_key IS NULL AND bit_count(bits::bit(64))>1
        UNION ALL
        SELECT t.seq,t.claim FROM affected_slots s JOIN targets t USING(seq)
    ) selected;
CREATE UNIQUE INDEX ON refold_keys(seq);
ANALYZE refold_keys;
SELECT count(*) AS total FROM refold_keys \gset
\echo Distinct publication groups :total
DROP TABLE members,affected_slots,targets;
CREATE UNLOGGED TABLE stage.wikidata_refold_pending (
    claim blake3 NOT NULL, witness blake3 NOT NULL, lineage blake3,
    games bigint NOT NULL, score double precision NOT NULL, trust double precision NOT NULL,
    PRIMARY KEY (claim,witness)
);
CREATE FUNCTION pg_temp.refold_range(first_seq bigint,last_seq bigint) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE ids blake3[]; written bigint; verified bigint; sample blake3[]; started timestamptz;
BEGIN
    SELECT array_agg(claim ORDER BY seq) INTO ids FROM refold_keys WHERE seq BETWEEN first_seq AND last_seq;
    IF cardinality(ids) IS DISTINCT FROM (last_seq-first_seq+1) THEN
        RAISE EXCEPTION 'Incomplete input [%..%]', first_seq,last_seq;
    END IF;
    PERFORM pg_temp.check_roots();
    IF EXISTS (SELECT FROM stage.wikidata_refold_pending) THEN RAISE EXCEPTION 'Unexpected pending testimony'; END IF;
    started:=clock_timestamp();
    RAISE NOTICE 'Publishing [%..%] at %',first_seq,last_seq,started;
    written:=laplace_attest_series('stage.wikidata_refold_pending',ids);
    RAISE NOTICE 'Published % including rivals in %',written,clock_timestamp()-started;
    -- Sample the boundaries and middle of each batch. The snapshot expands
    -- their full rivalry groups independently of the original transfer.
    sample:=ARRAY(SELECT DISTINCT v FROM unnest(ARRAY[ids[1],ids[(1+cardinality(ids))/2],ids[cardinality(ids)]]) v);
    SELECT count(*) INTO verified FROM laplace_series_snapshot('stage.wikidata_refold_pending',sample) s
        JOIN laplace_standings(sample) c USING(claim)
        WHERE (s.rating,s.deviation,s.volatility,s.matches) IS NOT DISTINCT FROM
              (c.rating,c.deviation,c.volatility,c.matches);
    IF verified<>cardinality(sample) THEN
        RAISE EXCEPTION 'Standing parity % of % in [%..%]',verified,cardinality(sample),first_seq,last_seq;
    END IF;
    RAISE NOTICE 'Verified % samples in [%..%]',verified,first_seq,last_seq;
    RETURN last_seq;
END $$;
SELECT * FROM laplace_scan_counters(true);
SELECT 'before' AS phase,s.* FROM laplace_standings(ARRAY(
    SELECT claim FROM refold_keys WHERE seq<=8 ORDER BY seq)) s ORDER BY s.claim;
-- With AUTOCOMMIT on, each generated statement releases its own locks.
SELECT format('SELECT pg_temp.refold_range(%s,%s)',i,least(i+:batch-1,:total))
    FROM generate_series(1::bigint,:total,:batch) i ORDER BY i \gexec
SELECT * FROM laplace_scan_counters();
SELECT 'after' AS phase,s.* FROM laplace_standings(ARRAY(
    SELECT claim FROM refold_keys WHERE seq<=8 ORDER BY seq)) s ORDER BY s.claim;
SELECT pg_temp.check_roots();
SELECT w.name,w.witness,w.lineage,w.trust FROM laplace_witnesses_named() w JOIN desired d USING(name) ORDER BY name;
DROP TABLE stage.wikidata_refold_pending;
\if :apply
\echo Bounded refold complete
\else
ROLLBACK;
\echo Sampled publication rolled back
\endif

