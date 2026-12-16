-- psql -X -qAt -v first=... -v second=... -v comparison='{...}' -f witness_intersections.sql
-- One row per shared ID and physicality tier. Leaves have no physicality row.
-- Width counts stored vertices. Use laplace_constituents for order and runs.
\set ON_ERROR_STOP on
SELECT x.id, x.in_first, x.in_second, x.in_comparison, x.has_path, p.tier, p.width
FROM laplace_witness_intersections(
    ARRAY[:'first'::blake3], ARRAY[:'second'::blake3], :'comparison'::blake3[]) x
LEFT JOIN LATERAL (
    SELECT tier, ST_NPoints(path) AS width
    FROM physicality WHERE entity = x.id OFFSET 0
) p ON x.has_path;
