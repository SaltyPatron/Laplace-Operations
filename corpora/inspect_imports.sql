-- Audit an entire published source, preserving each import's file and position.
-- psql -XwqAt -v witness=... -f inspect_imports.sql
-- The import declaration, not an arbitrary spelling in a body, supplies the link.
\set ON_ERROR_STOP on
\set FETCH_COUNT 4096
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL work_mem = '64MB';
SET LOCAL jit = off;
-- laplace_constituents has a one-row estimate even for a 175k-file trunk.
-- Hash the expanded sets. Keep the dependent witness probe indexed.
SET LOCAL enable_nestloop = off;
SELECT child AS collection FROM laplace_constituents(ARRAY[:'witness'::blake3])
WHERE ordinal=2 AND run_length=1 \gset
SELECT 'source', current_database(), :'witness', :'collection';

-- Small probe arrays keep the extension's working set independent of tree width.
-- Each output row retains its original position. Windows never change a path.
WITH files AS MATERIALIZED (
    SELECT ordinal, child, run_length FROM laplace_constituents(ARRAY[:'collection'::blake3])
), batches AS (
    SELECT array_agg(child) ids FROM files GROUP BY (ordinal-1)/2048
), bodies AS MATERIALIZED (
    SELECT DISTINCT p.entity, p.child FROM batches b
    CROSS JOIN LATERAL laplace_constituents(b.ids) p
    WHERE p.ordinal=2 AND p.run_length=1
)
SELECT 'file', f.ordinal, f.run_length, f.child, b.child
FROM files f LEFT JOIN bodies b ON b.entity=f.child ORDER BY f.ordinal;

WITH candidates AS MATERIALIZED (
    SELECT h.entity, a.games, a.tokens, row_number() OVER () AS n
    FROM laplace_above(ARRAY[laplace_text_id('imported module')],1,2147483647) h
    CROSS JOIN LATERAL (
        SELECT games,tokens FROM attestation
        WHERE claim=h.entity AND witness=:'witness'::blake3 AND games>0
        OFFSET 0
    ) a
), pages AS (
    SELECT array_agg(entity) ids FROM candidates GROUP BY (n-1)/2048
), parts AS MATERIALIZED (
    SELECT p.* FROM pages CROSS JOIN LATERAL laplace_constituents(ids) p
), imports AS MATERIALIZED (
    SELECT c.entity, c.games, c.tokens, obj.child AS target, c.n
    FROM candidates c
    JOIN parts rel ON rel.entity=c.entity AND rel.ordinal=2 AND rel.run_length=1
    JOIN parts obj ON obj.entity=c.entity AND obj.ordinal=3 AND obj.run_length=1
    WHERE rel.child=laplace_text_id('imported module')
), objects AS (
    SELECT array_agg(target ORDER BY n) ids, array_agg(entity ORDER BY n) claims
    FROM imports GROUP BY (n-1)/2048
), labels AS MATERIALIZED (
    SELECT o.claims[t.i] claim, t.entity, t.content
    FROM objects o CROSS JOIN LATERAL laplace_text_batch(o.ids) t
)
SELECT 'import', i.entity, i.games, i.tokens, i.target, l.content, ''
FROM imports i LEFT JOIN labels l ON l.claim=i.entity AND l.entity=i.target;

-- Source headers are read downwards. A shared import can have distinct
-- record surfaces, so follow the actual record for each file. HOLD vertices
-- can add levels to the path. Preserve both vertex ordinals and run indices.
WITH RECURSIVE files AS (
    SELECT ordinal,child FROM laplace_constituents(ARRAY[:'collection'::blake3])
), batches AS (
    SELECT array_agg(child) ids FROM files GROUP BY (ordinal-1)/2048
), bodies AS MATERIALIZED (
    SELECT DISTINCT p.child FROM batches b
    CROSS JOIN LATERAL laplace_constituents(b.ids) p WHERE p.ordinal=2
), windows AS (
    SELECT array_agg(child) ids FROM
      (SELECT child, row_number() OVER () AS n FROM bodies) f GROUP BY (n-1)/2048
), vertices(body, at_path, child, multiplicity, role) AS (
    SELECT p.entity, ARRAY[p.ordinal], p.child, p.run_length, (p.flags >> 30 & 7)
    FROM windows w CROSS JOIN LATERAL laplace_constituents(w.ids) p
    WHERE (p.flags >> 30 & 7) IN (1,2,5)
    UNION ALL
    SELECT v.body, v.at_path || repeat_no || p.ordinal, p.child,
           p.run_length, (p.flags >> 30 & 7)
    FROM vertices v
    CROSS JOIN LATERAL generate_series(1,v.multiplicity) repeat_no
    CROSS JOIN LATERAL laplace_constituents(ARRAY[v.child]) p
    WHERE v.role=5 AND (p.flags >> 30 & 7) IN (1,2,5)
), record_windows AS (
    SELECT array_agg(child) ids FROM (
        SELECT child, row_number() OVER () AS n
        FROM (SELECT DISTINCT child FROM vertices WHERE role=2) r
    ) ranked GROUP BY (n-1)/2048
), claims AS MATERIALIZED (
    SELECT p.entity, p.child, p.ordinal, p.run_length
    FROM record_windows w CROSS JOIN LATERAL laplace_constituents(w.ids) p
    WHERE (p.flags >> 30 & 7)=1
)
SELECT 'place', body, array_to_string(at_path,'.'), multiplicity, child
FROM vertices WHERE role=1
UNION ALL
SELECT 'place', v.body, array_to_string(v.at_path || run_no || c.ordinal,'.'),
       c.run_length, c.child
FROM vertices v JOIN claims c ON c.entity=v.child
CROSS JOIN LATERAL generate_series(1,v.multiplicity) run_no
WHERE v.role=2;
COMMIT;
