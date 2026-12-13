-- Independently sort the complete qualified set under one read-only snapshot.
-- Check both the retained IDs and their emitted order for repeated operands.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH inputs AS (
    SELECT ARRAY[laplace_id('gave'),laplace_id('book'),laplace_id('gave'),
                 laplace_id('Mary'),laplace_id('John'),laplace_id('received')] ids,
           ARRAY[laplace_bank_bit('kind','claim')] bits
), all_claims AS MATERIALIZED (
    SELECT i,entity,laplace_confidence(rating,deviation,2) conf
    FROM inputs CROSS JOIN LATERAL laplace_claims_each(ids,NULL,bits,'{}')
), gold AS (
    SELECT i,array_agg(entity ORDER BY conf DESC, entity) ids FROM all_claims GROUP BY i
), widths AS (
    SELECT unnest(ARRAY[1,4,16,64,65,128]) fan
), observed AS MATERIALIZED (
    SELECT w.fan,c.i,array_agg(c.entity ORDER BY c.ordinality) ids
    FROM widths w CROSS JOIN inputs
    CROSS JOIN LATERAL laplace_claims_each(inputs.ids,w.fan,inputs.bits,'{}') WITH ORDINALITY c
    GROUP BY w.fan,c.i
), results AS (
    SELECT w.fan,g.i,cardinality(g.ids) eligible,
           g.ids[1:w.fan] IS NOT DISTINCT FROM o.ids ok,
           g.ids[1] expected_first,o.ids[1] observed_first
    FROM widths w CROSS JOIN gold g LEFT JOIN observed o ON o.fan=w.fan AND o.i=g.i
)
SELECT json_build_object('database',current_database(),'server',inet_server_addr(),
       'passed',count(*) FILTER (WHERE ok),'tested',count(*),
       'first_misses',(SELECT json_agg(m) FROM
         (SELECT * FROM results WHERE NOT ok ORDER BY fan,i LIMIT 6) m))
     AS summary, count(*)=36 AND bool_and(ok) AS passed
FROM results
\gset check_
\echo :check_summary
-- Optional planner evidence from the identical snapshot. Separate planning,
-- execution and I/O, and label first vs repeated probes without assuming a cold cache.
\if :{?measure}
SELECT format('SELECT %L AS probe; EXPLAIN (ANALYZE,BUFFERS,TIMING OFF,SUMMARY ON)
    SELECT * FROM laplace_claims_each(ARRAY[laplace_id(%L)],%s,
        ARRAY[laplace_bank_bit(''kind'',''claim'')],''{}'');',
    format('%s fan=%s pass=%s',word,fan,pass),word,fan)
FROM unnest(ARRAY['received','gave','John','give.01']) word
CROSS JOIN unnest(ARRAY['1','16','NULL']) fan
CROSS JOIN generate_series(1,3) pass
ORDER BY pass,word,fan
\gexec
\endif
COMMIT;
\if :check_passed
\else
  DO $$ BEGIN RAISE EXCEPTION 'Incomplete or incorrectly ranked claim prefixes'; END $$;
\endif
