-- Run in a fresh psql connection on the populated substrate.
-- Pass an array of exact input texts with -v 'words={...}' for other controls.
\set ON_ERROR_STOP on
\if :{?words}
\else
\set words '{"a","dog","a dog","is a dog"}'
\endif
begin isolation level repeatable read read only;
set local statement_timeout='15s';
set local lock_timeout='1s';
set local client_min_messages=debug1;
select now(),current_database(),pg_backend_pid(),version(),e.extversion,
       d.oid::text||'/'||e.oid::text||'/'||'attestation'::regclass::oid::text generation,
       (select distinct probin from pg_proc where proname='laplace_posting_stats') module
from pg_extension e cross join pg_database d where e.extname='laplace' and d.datname=current_database();
select name,setting,unit from pg_settings where name in
('io_method','io_combine_limit','io_max_concurrency','effective_io_concurrency','work_mem','track_io_timing');
select indexrelid::regclass,pending_pages from laplace_pending_gin_indexes(
    array(select inhrelid from pg_inherits where inhparent='physicality'::regclass),0) order by 1;
select array_agg(laplace_text_id(v) order by i) as keys from unnest(:'words'::text[]) with ordinality as t(v,i) \gset
\echo words :words keys :keys
select relname,relpages,relallvisible,pg_relation_size(oid)/8192 blocks
from pg_class where relnamespace='public'::regnamespace and relkind='r' and relname ~ '^physicality_t' order by 1;
select * from laplace_scan_counters(true);
select json_object_agg(oid,array[pg_stat_get_xact_numscans(oid),pg_stat_get_xact_blocks_fetched(oid),
    pg_stat_get_xact_blocks_hit(oid),pg_stat_get_xact_tuples_fetched(oid)]) as baseline
from pg_class where relnamespace='public'::regnamespace and relname ~ '^physicality_t' \gset
explain (analyze,buffers,timing off,summary on) select ord,df from laplace_posting_stats(:'keys'::blake3[],false,true);
select * from laplace_scan_counters(false);
with delta as (
  select relname,relkind,
    pg_stat_get_xact_numscans(oid)-(:'baseline'::jsonb->oid::text->>0)::bigint searches,
    pg_stat_get_xact_blocks_fetched(oid)-(:'baseline'::jsonb->oid::text->>1)::bigint accessed,
    pg_stat_get_xact_blocks_hit(oid)-(:'baseline'::jsonb->oid::text->>2)::bigint hits,
    pg_stat_get_xact_tuples_fetched(oid)-(:'baseline'::jsonb->oid::text->>3)::bigint fetched
  from pg_class where relnamespace='public'::regnamespace and relname ~ '^physicality_t')
select relname,relkind,searches,accessed,hits,accessed-hits as reads,fetched from delta where accessed>0 order by 1;
explain (analyze,buffers,timing off,summary on) select ord,df from laplace_posting_stats(:'keys'::blake3[],false,true);
select ord,df,total from laplace_posting_stats(:'keys'::blake3[],false,true) order by ord;
rollback;
