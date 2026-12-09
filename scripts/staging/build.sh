#!/usr/bin/env bash
# Builds the STAGING Supabase database (spec §14.13 Phase 6). Never runs against live.
#
#   PSQL=/path/to/psql scripts/staging/build.sh
#
# Reads from .env: STAGING_DATABASE_URL (postgres admin, session pooler), STAGING_PROJECT_REF.
# Writes to .env (first run only): STAGING_BOT_PASSWORD, STAGING_MIGRATOR_PASSWORD.
# Safe to run again: the reference schema is applied only once, everything else is idempotent.
set -euo pipefail
cd "$(dirname "$0")/../.."
PSQL=${PSQL:-psql}
LIVE_REF=adcjzrstjrdxzfobcfbl
REF_DIR=docs/reference/lily-service-project

set -a; . ./.env; set +a
: "${STAGING_DATABASE_URL:?missing in .env}" "${STAGING_PROJECT_REF:?missing in .env}"
if [[ "$STAGING_PROJECT_REF" == "$LIVE_REF" || "$STAGING_DATABASE_URL" == *"$LIVE_REF"* ]]; then
  echo "REFUSING: that is the LIVE project." >&2; exit 1
fi
if [[ "$STAGING_DATABASE_URL" != *"$STAGING_PROJECT_REF"* ]]; then
  echo "REFUSING: STAGING_DATABASE_URL does not belong to STAGING_PROJECT_REF." >&2; exit 1
fi

ADMIN="$STAGING_DATABASE_URL"
q() { "$PSQL" "$ADMIN" -v ON_ERROR_STOP=1 -qtA "$@"; }
run() { echo ">>> $1"; "$PSQL" "$ADMIN" -v ON_ERROR_STOP=1 -q -f "$1" "${@:2}" >/dev/null; }

newpw() { uv run python -c "import secrets; print(secrets.token_hex(24))"; }
[[ -z "$(tail -c1 .env)" ]] || echo >> .env  # never glue onto a last line without a newline
if [[ -z "${STAGING_BOT_PASSWORD:-}" ]]; then
  STAGING_BOT_PASSWORD=$(newpw); echo "STAGING_BOT_PASSWORD=$STAGING_BOT_PASSWORD" >> .env
fi
if [[ -z "${STAGING_MIGRATOR_PASSWORD:-}" ]]; then
  STAGING_MIGRATOR_PASSWORD=$(newpw); echo "STAGING_MIGRATOR_PASSWORD=$STAGING_MIGRATOR_PASSWORD" >> .env
fi

# 1. The existing project's schema, in the agreed order (only on an empty database).
if [[ "$(q -c "select to_regclass('public.products') is not null")" == "f" ]]; then
  for f in supabase-schema.sql supabase-migration-2026-10.sql supabase-migration-2026-10-part-A2.sql \
           supabase-migration-2026-10-part-A3.sql supabase-migration-2026-11-blocks-capacity.sql; do
    run "$REF_DIR/$f"
  done
else
  echo ">>> reference schema already there, skipped"
fi

# 2. Products: placeholders until the live CSV export is loaded (scripts/staging/load_csv.py).
if [[ "$(q -c "select count(*) from public.products")" == "0" ]]; then
  run db/local/20_dev_products.sql
fi

# 3. Bot users, then the WhatsApp holds migration (twice: proves it is idempotent).
run sql/supabase/supabase-lily-bot-roles.sql \
  -v bot_password="$STAGING_BOT_PASSWORD" -v migrator_password="$STAGING_MIGRATOR_PASSWORD"
run sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql
run sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql

# 4. Schema bot (Alembic as the migration user) and its seed data.
HOSTPART=${STAGING_DATABASE_URL#*@}
export MIGRATION_DATABASE_URL="postgresql+asyncpg://lily_bot_migrator.$STAGING_PROJECT_REF:$STAGING_MIGRATOR_PASSWORD@$HOSTPART"
export DATABASE_URL="postgresql+asyncpg://lily_bot.$STAGING_PROJECT_REF:$STAGING_BOT_PASSWORD@$HOSTPART"
echo ">>> alembic upgrade head"; uv run alembic upgrade head
echo ">>> seed"; uv run python -m app.seed
echo "STAGING READY"
