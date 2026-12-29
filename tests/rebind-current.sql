-- Run through Laplace-postgres/tests/isolated-install.py --probe.
\set ON_ERROR_STOP on
DO $$ BEGIN
  IF current_setting('laplace_test.cluster',true) IS DISTINCT FROM 'isolated' THEN
    RAISE EXCEPTION 'requires isolated-install.py';
  END IF;
END $$;
SELECT extversion AS version, probin AS module, pg_get_functiondef(p.oid) AS before
FROM pg_extension e, pg_proc p
WHERE e.extname='laplace' AND p.oid='laplace_restore_function_bindings()'::regprocedure \gset saved_
-- A failed build must leave the active module callable until UPDATE.
\set requested_version 'unavailable'
\set mod '$libdir/laplace_unavailable'
\i :rebind
SELECT pg_get_functiondef('laplace_restore_function_bindings()'::regprocedure) = :'saved_before' AS unchanged \gset
\if :unchanged
\else
  DO $$ BEGIN RAISE EXCEPTION 'version transition rebound the active module'; END $$;
\endif
\set requested_version :saved_version
\set mod :saved_module
\i :rebind
SELECT pg_get_functiondef('laplace_restore_function_bindings()'::regprocedure) = :'saved_before' AS unchanged \gset
\if :unchanged
\else
  DO $$ BEGIN RAISE EXCEPTION 'restore declaration drifted'; END $$;
\endif
