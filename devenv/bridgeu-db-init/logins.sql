-- The logins BridgEU's production database has beside its owner, bridgeu
-- (bridg-eu/envs/upcloud/README.md, Secrets): there the api, the DA pipeline and
-- the graph ingester all connect as the owner, and the api's settings pool as
-- bridgeu_settings, which reaches users' feed settings and nothing else.
-- Production creates them in eurosky-infra; locally the password is the name.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'bridgeu_settings') THEN
        CREATE ROLE bridgeu_settings LOGIN PASSWORD 'bridgeu_settings';
    END IF;
    -- A checkout from before db/003_feed_settings.sql has no table to grant.
    IF to_regclass('public.feed_settings') IS NOT NULL THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.feed_settings TO bridgeu_settings;
    END IF;
END
$$;
