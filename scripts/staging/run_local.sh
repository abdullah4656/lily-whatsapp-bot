#!/usr/bin/env bash
# Runs the whole chain on this computer against STAGING (never live):
#   bot (port 8077, real staging DB, fake WhatsApp/Shopify/payment)
#   order webhook (port 8000, the edited shopify-order-webhook.ts under Deno)
#   server.js + admin panel (port 3077) → http://localhost:3077/admin-panel.html
# ORDER_WEBHOOK=deployed: skip the local Deno copy and use the webhook deployed on staging.
# Ctrl+C stops all three. Logs: scripts/staging/logs/.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
LIVE_REF=adcjzrstjrdxzfobcfbl
set -a; . ./.env; set +a
[[ "$STAGING_PROJECT_REF" != "$LIVE_REF" ]] || { echo "REFUSING: live project" >&2; exit 1; }
H=${STAGING_DATABASE_URL#*@}
mkdir -p scripts/staging/logs
trap 'kill 0' EXIT

APP_ENV=staging USE_FAKE_CLIENTS=false FAKE_EXTERNAL_CLIENTS=true RUN_JOBS=true TURN_HANDLER=${TURN_HANDLER:-none} \
DATABASE_URL="postgresql+asyncpg://lily_bot.$STAGING_PROJECT_REF:$STAGING_BOT_PASSWORD@$H" \
LISTEN_DATABASE_URL="postgresql+asyncpg://lily_bot.$STAGING_PROJECT_REF:$STAGING_BOT_PASSWORD@$H" \
MIGRATION_DATABASE_URL="postgresql+asyncpg://lily_bot_migrator.$STAGING_PROJECT_REF:$STAGING_MIGRATOR_PASSWORD@$H" \
BOT_INTERNAL_KEY="$STAGING_BOT_INTERNAL_KEY" \
  uv run uvicorn app.main:app --port 8077 > scripts/staging/logs/bot.log 2>&1 &

if [[ "${ORDER_WEBHOOK:-local}" == deployed ]]; then
  WEBHOOK_URL="https://$STAGING_PROJECT_REF.supabase.co/functions/v1/shopify-order-webhook"
else
  WEBHOOK_URL=http://localhost:8000
  SUPABASE_URL="https://$STAGING_PROJECT_REF.supabase.co" SUPABASE_SERVICE_ROLE_KEY="$STAGING_SERVICE_ROLE_KEY" \
  SHOPIFY_ORDER_WEBHOOK_SECRET="$STAGING_SHOPIFY_WEBHOOK_SECRET" \
    npx -y deno run --allow-net --allow-env integration/lily-service-project/shopify-order-webhook.ts \
    > scripts/staging/logs/webhook.log 2>&1 &
fi

(cd integration/lily-service-project && \
 PORT=3077 TRUST_PROXY_HOPS=0 \
 SUPABASE_URL="https://$STAGING_PROJECT_REF.supabase.co" SUPABASE_SERVICE_ROLE_KEY="$STAGING_SERVICE_ROLE_KEY" \
 ADMIN_PASSWORD="$STAGING_ADMIN_PASSWORD" ADMIN_JWT_SECRET="$STAGING_ADMIN_JWT_SECRET" \
 BOT_API_URL=http://localhost:8077 BOT_INTERNAL_KEY="$STAGING_BOT_INTERNAL_KEY" \
 SHOPIFY_WEBHOOK_SECRET="$STAGING_SHOPIFY_WEBHOOK_SECRET" \
 SHOPIFY_ORDER_WEBHOOK_URL="$WEBHOOK_URL" \
 SHOPIFY_PRODUCTS_WEBHOOK_URL="https://$STAGING_PROJECT_REF.supabase.co/functions/v1/shopify-products-webhook" \
 node server.js > "$ROOT/scripts/staging/logs/server.log" 2>&1) &

echo "bot :8077 · webhook $WEBHOOK_URL · admin panel http://localhost:3077/admin-panel.html (password: STAGING_ADMIN_PASSWORD in .env)"
wait
