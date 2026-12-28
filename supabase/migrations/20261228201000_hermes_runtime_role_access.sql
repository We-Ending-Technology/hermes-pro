DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hermes_runtime') THEN
        CREATE ROLE hermes_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END $$;

GRANT CONNECT ON DATABASE postgres TO hermes_runtime;
GRANT USAGE ON SCHEMA public TO hermes_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO hermes_runtime;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO hermes_runtime;

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO hermes_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO hermes_runtime;

DO $$
DECLARE t record;
BEGIN
    FOR t IN
        SELECT c.relname AS table_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relrowsecurity = true
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = t.table_name
              AND policyname = 'hermes_runtime_service_access'
        ) THEN
            EXECUTE format(
                'CREATE POLICY hermes_runtime_service_access ON public.%I FOR ALL TO hermes_runtime USING (true) WITH CHECK (true)',
                t.table_name
            );
        END IF;
    END LOOP;
END $$;
