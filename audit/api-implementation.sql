-- Read-only companion to result-limits.py. Capture with psql --csv -o api-implementation.csv.
-- Compare eligibility with LP_SQL_READ_OPERATIONS, including overloads.
SELECT a.*, p.oid::regprocedure AS signature,l.lanname,
 CASE WHEN l.lanname='c' THEN p.prosrc END AS symbol,
 CASE WHEN n.nspname='ops' THEN 'ops schema'
      WHEN p.proname NOT LIKE 'laplace\_%' THEN 'outside laplace_ prefix'
      WHEN p.prokind<>'f' OR p.provolatile='v' OR p.prosecdef THEN 'outside read policy'
      WHEN NOT has_function_privilege(p.oid,'EXECUTE') OR NOT has_schema_privilege(n.oid,'USAGE') THEN 'privilege'
      WHEN EXISTS(SELECT FROM unnest(p.proargtypes) a(id) JOIN pg_type t ON t.oid=a.id
           WHERE t.typname NOT IN ('bool','text','int2','int4','int8','float8','bytea','blake3','geometry','mask256',
           '_bool','_text','_int2','_int4','_int8','_float8','_bytea','_blake3','_geometry','_mask256')) THEN 'parameter type'
      WHEN NOT EXISTS(SELECT FROM pg_depend d JOIN pg_extension e ON e.oid=d.refobjid
           WHERE e.extname='laplace' AND d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e'
             AND d.refclassid='pg_extension'::regclass AND p.pronamespace=e.extnamespace) THEN 'outside extension'
      ELSE 'eligible' END AS read_policy,
 COALESCE(obj_description(p.oid,'pg_proc'),'') AS documentation,
 CASE WHEN l.lanname<>'c' THEN (SELECT string_agg(s[1],' | ') FROM regexp_matches(p.prosrc,
       '(\m(?:LIMIT|FETCH\s+(?:NEXT|FIRST))\s+[^;\r\n ]+)', 'gi') AS s) END AS sql_bounds
FROM ops.api() a JOIN pg_proc p ON pg_get_function_arguments(p.oid)=a.args
JOIN pg_namespace n ON n.oid=p.pronamespace AND a.name=CASE WHEN n.nspname='public' THEN p.proname::text ELSE n.nspname||'.'||p.proname END
JOIN pg_language l ON l.oid=p.prolang ORDER BY a.name,a.args;
