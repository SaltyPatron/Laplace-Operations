-- Cross-check the two installed comparison paths and the independent codepoint
-- lookup for a pair of simple words, one Unicode scalar per direct path vertex.
-- psql -X -v x=apple -v y=grenade -f curve_identity.sql
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT current_database(), inet_server_addr(), current_setting('server_version'), probin
FROM pg_proc WHERE proname='laplace_compare_curves4d';
WITH words(side,word) AS (VALUES(1,:'x'),(2,:'y')),
ids AS (SELECT array_agg(laplace_text_id(word) ORDER BY side) AS pair FROM words),
resolved AS MATERIALIZED (
    SELECT i,ST_GeomFromEWKB(curve_ewkb) AS curve FROM ids, LATERAL laplace_curves(pair)
),
comparison AS MATERIALIZED (
    SELECT c.* FROM ids, LATERAL laplace_compare_curves4d(
        blake3_send(pair[1]),blake3_send(pair[2])) c
),
trajectory AS MATERIALIZED (
    SELECT i.side, row_number() OVER(PARTITION BY i.side ORDER BY t.ordinal, repetition) AS pos,
           ARRAY[coord_x,coord_y,coord_z,coord_m] AS coords
    FROM ids, LATERAL unnest(pair) WITH ORDINALITY i(id,side)
    CROSS JOIN LATERAL laplace_trajectory_vertices(blake3_send(i.id)) t
    CROSS JOIN LATERAL generate_series(1,t.run_length) AS repeats(repetition)
),
atoms AS (
    SELECT side, pos, ST_GeomFromEWKB(laplace_cp_coord_ewkb(ascii(ch))) AS point
    FROM words, LATERAL unnest(string_to_array(word,NULL)) WITH ORDINALITY AS letters(ch,pos)
),
vertices AS (
    SELECT atoms.side,atoms.pos,point,ST_PointN(curve,atoms.pos::integer) AS actual, t.coords,
        ARRAY[x,y,z,m] AS compared FROM atoms
        LEFT JOIN resolved ON i=side
        LEFT JOIN comparison c ON c.side=atoms.side AND c.ordinal=atoms.pos
        LEFT JOIN trajectory t ON t.side=atoms.side AND t.pos=atoms.pos
),
checks AS (
    SELECT count(*) AS vertices,
      count(*) FILTER(WHERE compared=ARRAY[ST_X(point),ST_Y(point),ST_Z(point),ST_M(point)]) AS compare_matches,
      count(*) FILTER(WHERE ST_AsEWKB(actual)=ST_AsEWKB(point)) AS curve_matches,
      count(*) FILTER(WHERE coords=ARRAY[ST_X(point),ST_Y(point),ST_Z(point),ST_M(point)]) AS trajectory_matches,
      (SELECT count(*) FROM trajectory) AS trajectory_vertices,
      (SELECT count(*) FROM comparison) AS compare_vertices,
      (SELECT sum(ST_NPoints(curve)) FROM resolved) AS curve_vertices,
      (SELECT bool_and(c.frechet=laplace_frechet4d(a.curve,b.curve)
                   AND c.dtw=laplace_dtw4d(a.curve,b.curve)
                   AND c.hausdorff=laplace_hausdorff4d(a.curve,b.curve)) IS TRUE
         FROM resolved a, resolved b, comparison c WHERE a.i=1 AND b.i=2) AS same_metrics,
      (SELECT min(frechet) FROM comparison) AS comparison_distance,
      (SELECT laplace_frechet4d(a.curve,b.curve) FROM resolved a, resolved b WHERE a.i=1 AND b.i=2) AS curve_distance
    FROM vertices
)
SELECT *, coalesce(vertices>0 AND vertices=compare_matches AND vertices=curve_matches
   AND vertices=trajectory_matches AND vertices=trajectory_vertices AND same_metrics
   AND vertices=compare_vertices AND vertices=curve_vertices
   AND comparison_distance=curve_distance,false) AS aligned FROM checks
\gset
\echo vertices=:vertices compare_matches=:compare_matches curve_matches=:curve_matches trajectory_matches=:trajectory_matches same_metrics=:same_metrics
\echo comparison_distance=:comparison_distance curve_distance=:curve_distance
COMMIT;
\if :aligned
\echo Aligned
\else
DO $check$ BEGIN RAISE EXCEPTION 'Curve contract mismatch or unsuitable input'; END $check$;
\endif
