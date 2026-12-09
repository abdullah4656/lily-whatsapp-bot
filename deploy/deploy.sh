#!/usr/bin/env bash
# Deploy (or update) lily-bot on a server prepared by deploy/server_setup.sh.
#
#   SERVER=ubuntu@1.2.3.4 KEY=~/.ssh/lily-bot.pem ENV_FILE=/path/to/bot.env deploy/deploy.sh
#
# - copies the code (no secrets, no local data) to /opt/lily-bot/app and installs it with uv
# - ENV_FILE (optional on updates) becomes /opt/lily-bot/bot.env (root-owned, readable by lily only)
# - systemd service "lily-bot": one uvicorn worker on 127.0.0.1:8000 (jobs + LISTEN run in-process,
#   so never more than one worker), restarts on failure and at boot
# - nginx: until HTTPS exists only /health is public; deploy/enable_https.sh opens the rest
set -euo pipefail
cd "$(dirname "$0")/.."
: "${SERVER:?SERVER=ubuntu@host}" "${KEY:?KEY=path to the .pem}"
SSH=(ssh -i "$KEY" -o ConnectTimeout=20 "$SERVER")

echo ">>> code"
rsync -az --delete -e "ssh -i $KEY" \
  --exclude '.git' --exclude '.venv' --exclude '__pycache__' --exclude '.env' --exclude '.env.*' \
  --exclude '/docs' --exclude '*.csv' --exclude '*.zip' --exclude '.DS_Store' --exclude '/integration' --exclude '/reports' --exclude '/media' \
  --exclude '/scripts/staging/logs' --exclude '.pytest_cache' --exclude '.ruff_cache' \
  --rsync-path="sudo rsync" ./ "$SERVER:/opt/lily-bot/app/"
"${SSH[@]}" "sudo chown -R lily:lily /opt/lily-bot/app"

if [[ -n "${ENV_FILE:-}" ]]; then
  echo ">>> settings"
  "${SSH[@]}" 'umask 077; t=$(mktemp); cat > "$t"; sudo install -o root -g lily -m 640 "$t" /opt/lily-bot/bot.env; rc=$?; rm -f "$t"; exit $rc' < "$ENV_FILE"
fi

echo ">>> install"
"${SSH[@]}" "sudo -u lily -H bash -c 'cd /opt/lily-bot/app && ../.local/bin/uv sync --frozen --no-dev -q'"

echo ">>> service"
"${SSH[@]}" "sudo tee /etc/systemd/system/lily-bot.service >/dev/null" <<'UNIT'
[Unit]
Description=lily-bot (WhatsApp assistant for Lily Service)
After=network-online.target
Wants=network-online.target

[Service]
User=lily
Group=lily
WorkingDirectory=/opt/lily-bot/app
EnvironmentFile=/opt/lily-bot/bot.env
Environment=MEDIA_DIR=/opt/lily-bot/media
ExecStart=/opt/lily-bot/app/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=/opt/lily-bot

[Install]
WantedBy=multi-user.target
UNIT

if ! "${SSH[@]}" "test -f /etc/nginx/sites-available/lily-bot"; then
  echo ">>> nginx (health only until HTTPS)"
  "${SSH[@]}" "sudo tee /etc/nginx/sites-available/lily-bot >/dev/null" <<'NGINX'
server {
    listen 80 default_server;
    server_name _;
    location = /health { proxy_pass http://127.0.0.1:8000/health; }
    location / { return 404; }
}
NGINX
  "${SSH[@]}" "sudo ln -sf /etc/nginx/sites-available/lily-bot /etc/nginx/sites-enabled/lily-bot && sudo nginx -t -q && sudo systemctl reload nginx"
fi

echo ">>> start"
"${SSH[@]}" "sudo systemctl daemon-reload && sudo systemctl enable -q lily-bot && sudo systemctl restart lily-bot"
for i in $(seq 1 30); do
  if "${SSH[@]}" "curl -fs http://127.0.0.1:8000/health" >/dev/null 2>&1; then
    echo "DEPLOYED: $("${SSH[@]}" "curl -s http://127.0.0.1:8000/health")"
    exit 0
  fi
  sleep 2
done
echo "NOT HEALTHY: last log lines:" >&2
"${SSH[@]}" "sudo journalctl -u lily-bot -n 30 --no-pager" >&2
exit 1
