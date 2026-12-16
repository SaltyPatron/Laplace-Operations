-- Supply explicit registered roots with psql -v first=... -v second=...
-- -v comparison='{...}'. The comparison set is a list of source IDs.
-- A current registry without a snapshot cannot establish ingestion order.
\set ON_ERROR_STOP on
WITH regions AS MATERIALIZED (
    SELECT *
    FROM laplace_witness_overlap(
        ARRAY[:'first'::blake3], ARRAY[:'second'::blake3], :'comparison'::blake3[])
), totals AS (
    SELECT scope, sum(compositions) AS compositions, sum(leaves) AS leaves,
           coalesce(sum(compositions) FILTER (WHERE in_comparison), 0) AS earlier_compositions,
           coalesce(sum(leaves) FILTER (WHERE in_comparison), 0) AS earlier_leaves,
           coalesce(sum(compositions) FILTER (WHERE in_first AND in_second), 0) AS shared_compositions,
           coalesce(sum(leaves) FILTER (WHERE in_first AND in_second), 0) AS shared_leaves
    FROM regions
    CROSS JOIN LATERAL (VALUES ('first',in_first), ('second',in_second),
                               ('union',in_first OR in_second)) AS s(scope,active)
    WHERE active
    GROUP BY scope
)
SELECT scope, compositions, earlier_compositions,
       round(100 * earlier_compositions / nullif(compositions,0), 6) AS composition_overlap_pct,
       leaves, earlier_leaves, shared_compositions, shared_leaves,
       round(100 * (earlier_compositions + earlier_leaves) /
             nullif(compositions + leaves,0), 6) AS all_handles_overlap_pct
FROM totals ORDER BY scope;
