-- psql -XqAt -v first=... -v second=... -v role='implemented by' -f shared_readings.sql
-- Exact shared objects, even if the statements that use them differ.
-- Only matching objects are realized.
\set ON_ERROR_STOP on
begin isolation level repeatable read read only;
select (count(distinct witness)=2 and length(:'role')>0) as valid_roots
from laplace_witnesses_named() where witness in (:'first'::blake3,:'second'::blake3) \gset
\if :valid_roots
\else
    do $$ begin raise exception 'Two distinct registered sources and a nonempty predicate are required'; end $$;
\endif
with tuples as materialized (
    select distinct p.entity as claim, (laplace_parts(p.path))[1] as subject,
           (laplace_parts(p.path))[3] as object
    from physicality p
    where p.path @> array[laplace_text_id(:'role')]
      and cardinality(laplace_parts(p.path))=3
      and (laplace_parts(p.path))[2]=laplace_text_id(:'role')
), evidence as materialized (
    select t.object,t.subject,t.claim,v.witness,v.games,v.tokens,v.score,v."position"
    from tuples t join attestation v on v.claim=t.claim
    where v.witness in (:'first'::blake3,:'second'::blake3) and v.games>0
), common as materialized (
    select object from evidence where witness=:'first'::blake3
    intersect
    select object from evidence where witness=:'second'::blake3
), paired as (
    select e.*,c.matches from evidence e left join consensus c on c.claim=e.claim
    where e.object in (select object from common)
), shared as (
    select object, sum(tokens) as uses, json_agg(json_build_object(
        'subject',subject,'claim',claim,'witness',witness,'games',games,'tokens',tokens,
        'position',"position",'score',score,'matches',matches,
        'explore','/explore/entity/'||subject::text||'?lens=graph'
    ) order by witness,claim,"position") as evidence
    from paired group by object
)
select json_build_object('role',:'role','first',:'first','second',:'second',
    'handle',object,'display',laplace_text(object),'tokens',uses,'evidence',evidence,
    'explore','/explore/entity/'||object::text||'?lens=graph')
from shared order by uses desc,object;
commit;
