-- Replay a captured, unscoped, per-part holder request against the populated
-- substrate. psql -X -v parts='{...}' -v required='{}' -v floor=-1 -v fan=...
-- -v kinds=1 -v endpoint=0 -f audit/holder-replay.sql
-- No labels are reconstructed. Keep policy exclusions separate from absence
-- of direct testimony and from registered standings.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
PREPARE held(blake3[],blake3[],smallint,bigint,smallint,smallint) AS
 SELECT * FROM laplace_holders_with_standings($1,$2,true,$3,$4,$5,NULL::smallint[],$6);
EXPLAIN (ANALYZE,BUFFERS,SETTINGS,FORMAT JSON)
 EXECUTE held(:'parts',:'required',:'floor',:'fan',:'kinds',:'endpoint');
DEALLOCATE held;

WITH all_hits AS MATERIALIZED (
 SELECT ordinal,entity,kind,tier,matches FROM laplace_holders_with_standings(
   :'parts'::blake3[],:'required'::blake3[],true,:'floor'::smallint,-1::bigint,
   :'kinds'::smallint,NULL::smallint[],:'endpoint'::smallint)
), degree AS (
 SELECT ordinal,kind,count(*) n FROM all_hits GROUP BY ordinal,kind
), objects AS MATERIALIZED (
 SELECT entity,bool_or(:'fan'::bigint<0 OR n<=:'fan'::bigint) AS retained,
        max(matches) matches, count(*) AS positions
 FROM all_hits JOIN degree USING(ordinal,kind) GROUP BY entity
), direct AS MATERIALIZED (
 SELECT claim,count(*) AS testimonies,count(DISTINCT witness) AS witnesses
 FROM public.attestation WHERE claim=ANY(ARRAY(SELECT entity FROM objects))
 GROUP BY claim
), per_tier AS (
 SELECT tier,count(*) n FROM all_hits GROUP BY tier
), coverage AS (
 SELECT retained,count(*) entities,count(d.claim) directly_attested,
        sum(d.testimonies) AS testimonies,count(*) FILTER (WHERE d.witnesses>1) multiple_witnesses,
        count(o.matches) AS standings,
        count(*) FILTER (WHERE d.claim IS NOT NULL AND o.matches IS NULL) attested_without_standing
 FROM objects o LEFT JOIN direct d ON d.claim=o.entity GROUP BY retained
)
SELECT json_build_object(
 'inputs',cardinality(:'parts'::blake3[]),
 'distinct_inputs',(SELECT count(DISTINCT v) FROM unnest(:'parts'::blake3[]) v),
 'positions',(SELECT count(*) FROM all_hits),
 'repeated_pairs',(SELECT count(*)-count(DISTINCT (ordinal,entity)) FROM all_hits),
 'tier_counts',(SELECT json_object_agg(tier,n) FROM per_tier),
 'over_fan',(SELECT count(*) FROM degree WHERE :'fan'::bigint>=0 AND n>:'fan'::bigint),
 'coverage',(SELECT json_agg(c ORDER BY retained) FROM coverage c));
ROLLBACK;
