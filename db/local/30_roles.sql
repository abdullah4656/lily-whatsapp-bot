-- Database users for lily-bot (spec §14.2). Dev passwords only; Supabase gets its own script in Phase 6.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lily_bot_migrator') THEN
    CREATE ROLE lily_bot_migrator LOGIN PASSWORD 'migrator_dev';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lily_bot') THEN
    CREATE ROLE lily_bot LOGIN PASSWORD 'lily_bot_dev' NOBYPASSRLS;
  END IF;
END $$;

-- Schema bot is owned by the migration user (DDL); lily_bot only reads/writes data.
CREATE SCHEMA IF NOT EXISTS bot AUTHORIZATION lily_bot_migrator;
GRANT USAGE ON SCHEMA bot TO lily_bot;
ALTER DEFAULT PRIVILEGES FOR ROLE lily_bot_migrator IN SCHEMA bot
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO lily_bot;
ALTER DEFAULT PRIVILEGES FOR ROLE lily_bot_migrator IN SCHEMA bot
  GRANT USAGE, SELECT ON SEQUENCES TO lily_bot;

-- public: read-only on exactly four objects. Nothing on bookings / booking_rejections.
REVOKE CREATE ON SCHEMA public FROM lily_bot, lily_bot_migrator;
GRANT USAGE ON SCHEMA public TO lily_bot, lily_bot_migrator;
GRANT SELECT ON public.products, public.delivery_zones, public.blocked_slots, public.booking_slots TO lily_bot;
REVOKE ALL ON public.bookings, public.booking_rejections FROM lily_bot;
-- EXECUTE on the hold functions is granted by sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql.
