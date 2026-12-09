-- ================================================================
-- lily-bot database users on Supabase (spec §14.2)
--
-- Run AFTER the reference schema, BEFORE supabase-migration-2026-12-whatsapp-holds.sql
-- (that file grants EXECUTE on the hold functions to lily_bot when the role exists).
--
--   lily_bot           runtime user of the bot: data in schema bot, read-only on
--                      products / delivery_zones / blocked_slots / booking_slots,
--                      the hold functions, and NOTHING on bookings / booking_rejections.
--   lily_bot_migrator  owns schema bot and runs its migrations (DDL). Nothing else.
--
-- Passwords are psql variables, never stored in this file:
--   psql "$ADMIN_URL" -v ON_ERROR_STOP=1 \
--        -v bot_password=... -v migrator_password=... -f supabase-lily-bot-roles.sql
-- Through the Supabase pooler they log in as  lily_bot.<project-ref>
-- and lily_bot_migrator.<project-ref>.
--
-- Idempotent: safe to run again (passwords are reset to the given values).
-- UNDO at the bottom.
-- ================================================================

SELECT format('CREATE ROLE lily_bot_migrator LOGIN NOBYPASSRLS PASSWORD %L', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lily_bot_migrator') \gexec
SELECT format('CREATE ROLE lily_bot LOGIN NOBYPASSRLS PASSWORD %L', :'bot_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lily_bot') \gexec
SELECT format('ALTER ROLE lily_bot_migrator PASSWORD %L', :'migrator_password') \gexec
SELECT format('ALTER ROLE lily_bot PASSWORD %L', :'bot_password') \gexec

-- Postgres 16+: the creating admin needs membership to hand schema ownership over.
GRANT lily_bot_migrator TO current_user;

CREATE SCHEMA IF NOT EXISTS bot AUTHORIZATION lily_bot_migrator;
ALTER SCHEMA bot OWNER TO lily_bot_migrator;
GRANT USAGE ON SCHEMA bot TO lily_bot;
ALTER DEFAULT PRIVILEGES FOR ROLE lily_bot_migrator IN SCHEMA bot
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO lily_bot;
ALTER DEFAULT PRIVILEGES FOR ROLE lily_bot_migrator IN SCHEMA bot
  GRANT USAGE, SELECT ON SEQUENCES TO lily_bot;

-- public: read-only on exactly four objects. Nothing on bookings / booking_rejections.
-- (Their RLS policies "Public read ..." have no TO clause, so they apply to lily_bot too.)
REVOKE CREATE ON SCHEMA public FROM lily_bot, lily_bot_migrator;
GRANT USAGE ON SCHEMA public TO lily_bot, lily_bot_migrator;
GRANT SELECT ON public.products, public.delivery_zones, public.blocked_slots, public.booking_slots TO lily_bot;
REVOKE ALL ON public.bookings, public.booking_rejections FROM lily_bot, lily_bot_migrator;
-- Supabase's default privileges only target anon/authenticated/service_role, so later
-- tables in public stay closed to both users.

-- ---------------------------------------------------------------- CHECK
-- SELECT rolname, rolcanlogin, rolbypassrls, rolsuper FROM pg_roles WHERE rolname LIKE 'lily_bot%';
-- SELECT has_table_privilege('lily_bot', 'public.bookings', 'SELECT');            -- false
-- SELECT has_table_privilege('lily_bot', 'public.booking_rejections', 'SELECT');  -- false
-- SELECT has_table_privilege('lily_bot', 'public.booking_slots', 'SELECT');       -- true

-- ---------------------------------------------------------------- UNDO
-- DROP SCHEMA bot CASCADE;
-- REVOKE ALL ON ALL TABLES IN SCHEMA public FROM lily_bot, lily_bot_migrator;
-- REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM lily_bot, lily_bot_migrator;
-- REVOKE USAGE ON SCHEMA public FROM lily_bot, lily_bot_migrator;
-- DROP ROLE lily_bot; DROP ROLE lily_bot_migrator;
