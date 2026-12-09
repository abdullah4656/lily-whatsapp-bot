#!/bin/sh
# Applies this repo's Supabase migration(s) on top of the reference schema (after roles exist).
set -eu
for f in /lily-sql/supabase-migration-2026-12-whatsapp-holds.sql; do
  echo ">>> applying $(basename "$f")"
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -q -f "$f" > /dev/null
done
