-- Run with psql -X -v root=<hex> -f inspect_decomposition.sql against a stored subtree.
-- Every parent expands once. Ordinal order and runs are restored before hashing.
\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL work_mem = '96MB';
WITH edges AS MATERIALIZED (
    SELECT parent, ordinal, child, run_length, depth, laplace_codepoint(child) AS cp
    FROM laplace_below(ARRAY[:'root'::blake3], 32767)
), parents AS MATERIALIZED (
    SELECT parent, max(depth) AS depth, count(*) AS width,
           bool_and(cp IS NOT NULL) AS all_chars,
           laplace_compose(array_agg(child ORDER BY ordinal, repetition)) AS rebuilt
    FROM edges CROSS JOIN LATERAL generate_series(1, run_length) AS repetition
    GROUP BY parent
), tips AS MATERIALIZED (
    SELECT child FROM edges
    EXCEPT SELECT parent FROM parents
), wide AS (
    SELECT parent, width FROM parents WHERE all_chars ORDER BY width DESC, parent LIMIT 10
), parents_summary AS (
    SELECT count(*) AS expanded, max(depth) AS levels, max(width) AS widest,
           count(*) FILTER (WHERE width<2) AS unary_nodes,
           count(*) FILTER (WHERE parent IS DISTINCT FROM rebuilt) AS wrong_hash,
           count(*) FILTER (WHERE all_chars) AS char_sequences,
           count(*) FILTER (WHERE all_chars AND width>128) AS long_char_sequences
    FROM parents
)
SELECT json_build_object('root', :'root', 'parents', (SELECT row_to_json(s) FROM parents_summary s),
    'children', (SELECT sum(run_length) FROM edges),
    'unique_children', (SELECT count(DISTINCT child) FROM edges),
    'unicode_leaves', (SELECT count(*) FROM tips WHERE laplace_codepoint(child) IS NOT NULL),
    'missing_paths', (SELECT count(*) FROM tips WHERE laplace_codepoint(child) IS NULL),
    'bad_leaf_hash', (SELECT count(*) FROM tips WHERE laplace_codepoint(child) > 0 AND
        laplace_id(chr(laplace_codepoint(child))) IS DISTINCT FROM child),
    'missing_examples', (SELECT array_agg(child) FROM (SELECT child FROM tips
        WHERE laplace_codepoint(child) IS NULL LIMIT 10) m),
    'widest_char_sequences', (SELECT json_agg(json_build_object('id',parent,'length',width,
        'preview',left(laplace_text(parent),96)) ORDER BY width DESC) FROM wide));
COMMIT;
