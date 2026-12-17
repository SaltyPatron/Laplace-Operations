-- Inspect arbitrary handles in one snapshot. Keep direct testimony and the
-- projected series separate, including for a record wrapping a single claim.
-- psql -XwqAt -v ids='{...,...}' -f corpora/inspect_evidence.sql
\set ON_ERROR_STOP on
\if :{?scopes}
\else
\set scopes '{}'
\endif
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH requested AS MATERIALIZED (
    SELECT id, n FROM unnest(:'ids'::blake3[]) WITH ORDINALITY AS r(id,n)
), keys AS MATERIALIZED (
    SELECT array_agg(DISTINCT id) AS ids FROM requested
), scopes AS MATERIALIZED (
    SELECT key AS name, ARRAY(SELECT jsonb_array_elements_text(value)::blake3) AS witnesses
    FROM jsonb_each(:'scopes'::jsonb)
), scoped AS MATERIALIZED (
    SELECT q.name, coalesce(jsonb_object_agg(t.claim::text, to_jsonb(t) - 'ordinal')
        FILTER (WHERE t.claim IS NOT NULL), '{}'::jsonb) AS standings
    FROM scopes q CROSS JOIN keys
    LEFT JOIN LATERAL laplace_standings_scoped(keys.ids, q.witnesses) t ON true
    GROUP BY q.name
), vertices AS MATERIALIZED (
    SELECT v.entity, jsonb_agg(jsonb_build_object(
        'ordinal', v.ordinal, 'child', v.child, 'run', v.run_length,
        'said', (v.flags >> 30) & 7, 'flags', v.flags) ORDER BY v.ordinal) AS children
    FROM keys CROSS JOIN LATERAL laplace_constituents(keys.ids) v
    GROUP BY v.entity
), series AS MATERIALIZED (
    SELECT s.claim, jsonb_agg(to_jsonb(s) ORDER BY s.trunk) AS rows
    FROM keys CROSS JOIN LATERAL laplace_attested_series(keys.ids) s
    GROUP BY s.claim
), evidence AS (
    SELECT r.n, jsonb_build_object(
        'id', r.id, 'entity_row', e.id IS NOT NULL, 'hilbert', e.hilbert,
        'physicality', COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'tier', p.tier, 'width', ST_NPoints(p.path)) ORDER BY p.tier)
            FROM physicality p WHERE p.entity=r.id), '[]'::jsonb),
        'children', COALESCE(v.children, '[]'::jsonb),
        'direct', COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'testimony', to_jsonb(a), 'registration', to_jsonb(w)) ORDER BY a.witness)
            FROM attestation a LEFT JOIN attestation w
              ON w.claim=a.witness AND w.witness=w.claim AND w.games=0 AND w.trust IS NOT NULL
            WHERE a.claim=r.id AND a.games>0), '[]'::jsonb),
        'series', COALESCE(s.rows, '[]'::jsonb),
        'consensus', to_jsonb(c),
        'scoped', COALESCE((SELECT jsonb_object_agg(name, standings -> r.id::text)
                            FROM scoped), '{}'::jsonb)
    ) AS item
    FROM requested r
    LEFT JOIN entity e ON e.id=r.id
    LEFT JOIN vertices v ON v.entity=r.id
    LEFT JOIN series s ON s.claim=r.id
    LEFT JOIN consensus c ON c.claim=r.id
)
SELECT jsonb_pretty(jsonb_build_object(
    'database', current_database(), 'database_oid', (SELECT oid FROM pg_database WHERE datname=current_database()),
    'scopes', :'scopes'::jsonb, 'handles', jsonb_agg(item ORDER BY n))) FROM evidence;
COMMIT;
