-- Read-only database stages used by GraphTab and ConstellationView.
-- Supply seed, hops, fan, nodes, induced and sample via psql -v.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT current_database(),inet_server_addr(),probin,proconfig
FROM pg_proc WHERE proname='laplace_entity_web';
SELECT decode(laplace_id(:'seed')::text,'hex') AS root \gset
\echo seed=:seed hops=:hops fan=:fan nodes=:nodes
\timing on
SELECT count(*) AS samples FROM laplace_constellation_sample(:sample);
SELECT count(*) AS seed_facets FROM laplace_entity_facets(ARRAY[:'root'::bytea],160);
-- Materialize each result once, reproducing the client's sorted, distinct node set.
WITH discovered AS MATERIALIZED (
    SELECT source_id,object_id FROM laplace_entity_web(:'root',:hops,:fan,:nodes)
), vertices AS (
    SELECT :'root'::bytea id UNION SELECT source_id FROM discovered UNION SELECT object_id FROM discovered
)
SELECT count(*) AS vertices, array_agg(id ORDER BY id) AS ids FROM vertices \gset graph_
\echo vertices=:graph_vertices
WITH edges AS MATERIALIZED (
    SELECT source_id,type_id,object_id FROM laplace_induced_edges(:'graph_ids'::bytea[],:induced)
), labels AS (
    SELECT unnest(:'graph_ids'::bytea[]) id UNION SELECT type_id FROM edges
)
SELECT (SELECT count(*) FROM edges) AS edges, array_agg(id ORDER BY id) AS ids
FROM labels WHERE id<>:'root'::bytea \gset graph_
\echo edges=:graph_edges
\if :{?graph_ids}
SELECT count(*) AS labels FROM laplace_entity_facets(:'graph_ids'::bytea[],160);
\endif
\timing off
COMMIT;
