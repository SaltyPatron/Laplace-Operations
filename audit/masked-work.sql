-- Run with psql -XqAtw against a populated Laplace database.
-- Compare matched claim triples, including duplicates, before timing each shape.
\set ON_ERROR_STOP on
begin isolation level repeatable read read only;
set local statement_timeout='12s';
set local lock_timeout='1s';
select now(),current_database(),version(),(select distinct probin from pg_proc where proname='laplace_claims_each');
select array_agg(laplace_text_id(k) order by n) as roots from unnest(array['dog','quokka','quasar','chess','king','France','dog','a dog','is a dog','qzxvpl-945728-lpx']) with ordinality as w(k,n) \gset
select laplace_bank_bit('kind','claim') as bit \gset
select array_agg(distinct t order by t) as targets from (
  select i,min(((laplace_parts(c.path))[3])::text) as t from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,null::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c group by i
) as choices \gset
\echo :roots :targets
select i,count(*) from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,null::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) group by 1 order by 1;
with batch as materialized (
  select pos,entity,st_asewkb(path),float8send(rating),float8send(deviation),float8send(volatility),matches,tier,mask::text
  from (select c.i as pos,c.* from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,:'targets'::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c) foo),
single as materialized (
  select pos,entity,st_asewkb(path),float8send(rating),float8send(deviation),float8send(volatility),matches,tier,mask::text
  from (select w.n as pos,c.* from unnest(:'roots'::blake3[]) with ordinality as w(k,n) cross join lateral laplace_claims_each(array[w.k],null,array[:bit]::smallint[],'{}',1::smallint,null,3,:'targets'::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c) foo),
late as materialized (
  select pos,entity,st_asewkb(path),float8send(rating),float8send(deviation),float8send(volatility),matches,tier,mask::text
  from (select c.i as pos,c.* from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,null::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c where (laplace_parts(c.path))[3]=any(:'targets'::blake3[])) foo),
diff as ((table batch except all table single) union all (table single except all table batch)
         union all (table batch except all table late) union all (table late except all table batch))
select (select count(*) from batch) as nb,(select count(*) from single) as ns,(select count(*) from late) as nl,
       (select count(*) from diff) as nd,
       exists(select from batch where pos=1) and exists(select from batch where pos=7)
       and not exists(select from batch where pos=10) and not exists(select from diff) as matches \gset
\echo batch :nb single :ns late :nl differences :nd
\if :matches
\else
  \echo Coverage, negative control or repeated ordinal failed
  select 1/0;
\endif
select i,count(*) from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,:'targets'::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) group by 1 order by 1;
prepare batch_plan as select count(*) from (select c.i as pos,c.* from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,:'targets'::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c) m;
prepare single_plan as select count(*) from (select w.n as pos,c.* from unnest(:'roots'::blake3[]) with ordinality as w(k,n) cross join lateral laplace_claims_each(array[w.k],null,array[:bit]::smallint[],'{}',1::smallint,null,3,:'targets'::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c) m;
prepare late_plan as select count(*) from (select c.i as pos,c.* from laplace_claims_each(:'roots'::blake3[],null,array[:bit]::smallint[],'{}',1::smallint,null,3,null::blake3[],null::blake3[],null::smallint,null::smallint,null::smallint[]) c where (laplace_parts(c.path))[3]=any(:'targets'::blake3[])) m;
-- Rotate through all six orders. Only fixed statement names enter the commands.
with orders(trial,items) as (values
 (1,'batch single late'),(2,'late single batch'),(3,'single late batch'),
 (4,'batch late single'),(5,'late batch single'),(6,'single batch late'))
select format('select %L as mode',mode),
       'select * from laplace_scan_counters(true)',
       format('explain (analyze,buffers,timing off,costs off) execute %I',mode||'_plan'),
       'select * from laplace_scan_counters(false)'
from orders cross join lateral unnest(string_to_array(items,' ')) with ordinality as u(mode,n)
order by trial,n \gexec
deallocate batch_plan;
deallocate late_plan;
deallocate single_plan;
rollback;
