-- psql -XqAt -v first=... -v second=... -v baseline=... -f reading_intersections.sql
-- One JSON document. A shared composition need not itself be a claim.
-- Child claims carry their own two testimony records and standing.
\set ON_ERROR_STOP on
begin isolation level repeatable read read only;

select count(distinct witness)=3 as distinct_roots
from laplace_witnesses_named()
where witness in (:'first'::blake3, :'second'::blake3, :'baseline'::blake3) \gset
\if :distinct_roots
\else
  do $$ begin raise exception 'Three distinct registered sources required'; end $$;
\endif

with shared as materialized (
    select id, in_comparison, has_path
    from laplace_witness_intersections(array[:'first'::blake3],array[:'second'::blake3],
                                       array[:'baseline'::blake3])
    where in_first and in_second
), placements as materialized (
    select s.id, s.in_comparison, p.tier
    from shared s join physicality p on p.entity=s.id
), highest as materialized (
    select id, tier, in_comparison from placements where tier=(select max(tier) from placements)
), parts as materialized (
    select h.id, h.tier, h.in_comparison, v.ordinal, v.child, v.run_length, v.flags
    from highest h join laplace_constituents(array(select id from highest)) v on v.entity=h.id
), testimony as materialized (
    select a.claim, json_agg(json_build_object('witness',a.witness,'games',a.games,
           'tokens',a.tokens,'score',a.score,'position',a."position") order by a.witness) as sources
    from attestation a
    where a.witness in (:'first'::blake3, :'second'::blake3) and a.games>0
      and a.claim in (select id from highest union select child from parts)
    group by a.claim
), displayed as (
    select p.id,p.tier,p.in_comparison,json_agg(json_build_object(
        'position',p.ordinal,'handle',p.child,'run',p.run_length,'flags',p.flags,
        'display',laplace_text(p.child),'testimony',v.sources,'matches',c.matches,
        'explore','/explore/entity/'||p.child::text||'?lens=graph'
    ) order by p.ordinal) as children
    from parts p left join testimony v on v.claim=p.child left join consensus c on c.claim=p.child
    group by p.id,p.tier,p.in_comparison
)
select json_build_object(
    'first',:'first','second',:'second','baseline',:'baseline',
    'shared_handles',(select count(*) from shared),
    'also_in_baseline',(select count(*) from shared where in_comparison),
    'leaves',(select count(*) from shared where not has_path),
    'physicalities_by_tier',(select json_object_agg(tier,n order by tier)
        from (select tier,count(*) n from placements group by tier) t),
    'highest',(select coalesce(json_agg(json_build_object(
        'id',d.id,'tier',d.tier,'also_in_baseline',d.in_comparison,'children',d.children,
        'testimony',v.sources,'matches',c.matches,'explore','/explore/entity/'||d.id::text||'?lens=graph'
    ) order by d.id),'[]'::json) from displayed d
        left join testimony v on v.claim=d.id left join consensus c on c.claim=d.id)
);
commit;
