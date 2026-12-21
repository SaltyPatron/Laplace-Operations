-- psql -XwqAt -v first=... -v second=... -v anchor=... -f reading_placements.sql
-- Trace structural ancestors before rendering. The two collections fix the
-- file ordinals. An enclosing declaration can have multiple witnessed roles.
-- A common subexpression has no implicit vote or equivalence of statements.
\set ON_ERROR_STOP on
select count(distinct witness)=2 as valid_roots
from laplace_witnesses_named() where witness in (:'first'::blake3,:'second'::blake3) \gset
\if :valid_roots
\else
    do $check$ begin raise exception 'Two distinct registered sources are required'; end $check$;
\endif
with cone as materialized (
  select entity, hops from laplace_above(array[:'anchor'::blake3],24,4096)
), candidates as materialized (
  select m.entity,m.pathname,m.filename,c.hops
  from laplace_file_metadata(array(select entity from cone)) m
  join cone c using(entity) where m.is_file
), roots as materialized (
  select entity as witness, child as collection
  from laplace_constituents(array[:'first'::blake3,:'second'::blake3]) where ordinal=2
), files as (
  select r.witness,p.ordinal,p.run_length,c.*
  from laplace_constituents(array(select collection from roots)) p
  join roots r on r.collection=p.entity
  join candidates c on c.entity=p.child
), testimony as materialized (
  select a.claim, a.witness, a.tokens, a.games, c.hops, s.matches
  from cone c join attestation a on a.claim=c.entity
  left join consensus s on s.claim=c.entity
  where a.witness in (:'first'::blake3,:'second'::blake3) and a.games>0
), parts as materialized (
  select entity, ordinal, child from laplace_constituents(array(select distinct claim from testimony))
), claims as (
  select t.*, subject.child as subject, predicate.child as predicate, object.child as object,
    case when object.child is not null then laplace_text(predicate.child) end as relation,
    case when predicate.child = laplace_text_id('declared identifier') then laplace_text(object.child) end as identifier,
    '/explore/entity/'||t.claim::text||'?lens=graph' as explore
  from testimony t
  left join parts subject on t.claim=subject.entity and subject.ordinal=1
  left join parts predicate on t.claim=predicate.entity and predicate.ordinal=2
  left join parts object on t.claim=object.entity and object.ordinal=3
)
select json_build_object('handle',:'anchor','display',laplace_text(:'anchor'::blake3),'first',:'first','second',:'second',
 'explore','/explore/entity/'||:'anchor'||'?lens=graph','max_hops',24,'max_handles',4096,'reached',(select count(*) from cone),
 'files',(select json_agg(f order by witness,ordinal) from files f),
 'enclosing_testimony',(select json_agg(c order by witness,hops,claim) from claims c)
);
