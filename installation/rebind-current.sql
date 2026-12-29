-- A version transition belongs to ALTER EXTENSION UPDATE. Installing its
-- new C bindings first would expose a mixed catalog if packaging failed.
-- A same-version rebuild can replace its module in one transaction.
BEGIN;
SELECT count(*)>0 AS present, coalesce(max(extversion),'') AS installed_version,
       coalesce(bool_and(extversion=:'requested_version'),false) AS same_version
  FROM pg_catalog.pg_extension WHERE extname='laplace' \gset laplace_
\if :laplace_present
\if :laplace_same_version
SELECT format(
  'CREATE OR REPLACE FUNCTION %I.laplace_restore_function_bindings() RETURNS void LANGUAGE c VOLATILE PARALLEL UNSAFE AS %L, %L; SELECT %I.laplace_restore_function_bindings();',
  n.nspname, :'mod', 'laplace_restore_function_bindings', n.nspname
)
FROM pg_catalog.pg_extension e
JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'laplace' AND e.extversion=:'requested_version' \gexec
\else
\echo Laplace retains :laplace_installed_version bindings until ALTER EXTENSION UPDATE to :requested_version
\endif
\endif
COMMIT;
