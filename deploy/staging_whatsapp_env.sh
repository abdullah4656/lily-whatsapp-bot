#!/usr/bin/env bash
# Prints the server settings for: staging database + real WhatsApp test number + AI replies in
# draft mode (nothing reaches a customer without the owner's approval). Values come from .env.
#   deploy/staging_whatsapp_env.sh > /path/bot.env   (keep the output private, delete after use)
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
[[ "$STAGING_PROJECT_REF" != "adcjzrstjrdxzfobcfbl" ]] || { echo "REFUSING: live project" >&2; exit 1; }
H=${STAGING_DATABASE_URL#*@}
HASH=$(INBOX_OWNER_PASSWORD="$INBOX_OWNER_PASSWORD" uv run python -c "import os; from app.inbox.auth import hash_password; print(hash_password(os.environ['INBOX_OWNER_PASSWORD']))")
cat <<ENV
APP_ENV=staging
LOG_LEVEL=INFO
USE_FAKE_CLIENTS=false
FAKE_EXTERNAL_CLIENTS=true
RUN_JOBS=true
TURN_HANDLER=ai
DATABASE_URL=postgresql+asyncpg://lily_bot.$STAGING_PROJECT_REF:$STAGING_BOT_PASSWORD@$H
LISTEN_DATABASE_URL=postgresql+asyncpg://lily_bot.$STAGING_PROJECT_REF:$STAGING_BOT_PASSWORD@$H
BOT_INTERNAL_KEY=$STAGING_BOT_INTERNAL_KEY
OWNER_WHATSAPP_NUMBER=$OWNER_WHATSAPP_NUMBER
INBOX_USERS=owner:$HASH
ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY
WHATSAPP_TOKEN=$WHATSAPP_TOKEN
WHATSAPP_PHONE_NUMBER_ID=$WHATSAPP_PHONE_NUMBER_ID
WHATSAPP_APP_SECRET=$WHATSAPP_APP_SECRET
WHATSAPP_VERIFY_TOKEN=$WHATSAPP_VERIFY_TOKEN
WHATSAPP_API_VERSION=${WHATSAPP_API_VERSION:-v25.0}
ENV
