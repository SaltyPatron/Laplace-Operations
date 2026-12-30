-- Run with psql -XqAtw on a populated laplace database. No schema or data writes.
-- Separate identity construction and admission probes from the timed preview calls.
\set ON_ERROR_STOP on
begin isolation level repeatable read read only;
set local statement_timeout = '12s';
set local lock_timeout = '1s';
select now(), current_database(), oid, version(),
       (select probin from pg_proc where oid='laplace_preview_labels(bytea[],integer)'::regprocedure),
       laplace_highway_fingerprint()
from pg_database where datname=current_database();

with inputs as (
  select n, laplace_text_id(s) as id
  from unnest(array['A','eng',U&'\732B','the cat']) with ordinality as t(s,n)
  union all select 5, blake3_from_bytea(decode(repeat('00',16),'hex'))
)
select array_agg(decode(id::text,'hex') order by n) as ids from inputs \gset

select n, encode(raw,'hex'),
       exists(select from entity where id=blake3_from_bytea(raw)) as has_owner,
       exists(select from physicality where entity=blake3_from_bytea(raw)) as has_path
from unnest(:'ids'::bytea[]) with ordinality as t(raw,n) order by n;

-- Bound the same work for a single handle, duplicates and a mixed request.
-- Each EXPLAIN runs the actual function with a constant bytea[] argument.
with batches(k, label, ordinals) as (
  values (1, 'scalar', array[1]), (2, 'identifier', array[2]),
         (3, 'non-Latin scalar', array[3]), (4, 'phrase', array[4]),
         (5, 'unknown', array[5]), (6, 'repeated identifier', array[2,2,2,2]),
         (7, 'mixed', array[1,2,2,3,4,1,5])
), requests as (
  select k, label, array(select (:'ids'::bytea[])[i] from unnest(ordinals)
                         with ordinality as t(i,n) order by n) as handles
  from batches
)
select format('select %s as pass, %L as request', pass, label),
       format('explain (analyze, buffers, timing off, costs off, summary off)
               select laplace_preview_labels(%L::bytea[],96)', handles),
       format('select laplace_preview_labels(%L::bytea[],96)', handles)
from requests cross join generate_series(1,2) as pass order by pass,k \gexec
rollback;
