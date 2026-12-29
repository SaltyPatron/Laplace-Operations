-- psql -X -d laplace -v entity=... -v hops=... -v fanout=... -v max_nodes=... -f audit/profile-graph.sql
-- One walk. Native phase messages, statement buffers and this transaction's
-- row fetches cover different layers. Never attribute concurrent traffic here.
\set ON_ERROR_STOP on
BEGIN READ ONLY;
SELECT current_database() AS database, current_setting('server_version') AS pg,
       current_setting('work_mem') AS work_mem, pg_backend_pid() AS pid,
       p.probin AS module, p.pronargs AS arity, :'entity'::blake3 AS seed,
       :'hops'::integer AS hops, :'fanout'::integer AS fanout, :'max_nodes'::integer AS max_nodes
FROM pg_proc p WHERE p.proname='laplace_graph_walk' AND pg_function_is_visible(p.oid);
SET LOCAL client_min_messages=debug1;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SUMMARY ON)
SELECT * FROM laplace_graph_walk(:'entity'::blake3, :'hops'::integer,
                                 :'fanout'::integer, :'max_nodes'::integer);
SET LOCAL client_min_messages=warning;
SELECT parent.relname AS plane, count(*) AS touched_partitions,
       sum(x.idx_scan) AS index_scans, sum(x.idx_tup_fetch) AS index_fetches,
       sum(x.seq_scan) AS sequential_scans, sum(x.seq_tup_read) AS sequential_rows
FROM pg_stat_xact_user_tables x
JOIN pg_inherits parts ON parts.inhrelid=x.relid
JOIN pg_class parent ON parent.oid=parts.inhparent
WHERE parent.relname IN ('entity','physicality','consensus','attestation')
  AND x.idx_scan+x.seq_scan+x.idx_tup_fetch+x.seq_tup_read>0
GROUP BY parent.relname ORDER BY parent.relname;
ROLLBACK;
