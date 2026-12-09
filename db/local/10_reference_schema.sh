#!/bin/sh
# Builds public.* from the read-only copy of lily-service-project, in the agreed order.
set -eu
REF=/reference
FILES="supabase-schema.sql
supabase-migration-2026-10.sql
supabase-migration-2026-10-part-A2.sql
supabase-migration-2026-10-part-A3.sql
supabase-migration-2026-11-blocks-capacity.sql"

for f in $FILES; do
  if [ ! -f "$REF/$f" ]; then
    echo "ERROR: $REF/$f not found. Clone lily-service-project into docs/reference/lily-service-project." >&2
    exit 1
  fi
  echo ">>> applying $f"
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -q -f "$REF/$f" > /dev/null
done
