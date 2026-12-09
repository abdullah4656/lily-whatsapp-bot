#!/usr/bin/env bash
# Runs the client's existing website server (lily-service-project: server.js + admin panel), UNCHANGED,
# on the bot server next to the bot, behind the same nginx / HTTPS (moved off Render).
#
#   SERVER=ubuntu@HOST KEY=~/.ssh/lily-bot.pem SRC=/path/to/lily-service-project \
#   [ENV_FILE=/path/to/admin.env] [DOMAIN=bot.lilyserve.com] deploy/admin_deploy.sh
#
# Copies only server.js, index.html, admin-panel.html, package.json (+ lock if any) to /opt/lily-admin,
# installs Node + express, runs it as the systemd service "lily-admin" on 127.0.0.1:3000 (own user).
# nginx (one site for both apps):
#   /admin            → the admin panel page          /admin/…  → its files (index, admin-panel.html)
#   /api/…            → server.js API + the 6 Shopify webhooks (paths unchanged)
#   everything else   → the bot (/inbox, /owner, /webhook, /health)
# ENV_FILE becomes /opt/lily-admin/admin.env (root:lilyadmin 640). Without one the service is not started.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${SERVER:?}" "${KEY:?}" "${SRC:?SRC=folder with server.js}"
DOMAIN=${DOMAIN:-bot.lilyserve.com}
SSH=(ssh -i "$KEY" -o ConnectTimeout=20 "$SERVER")
for f in server.js index.html admin-panel.html package.json; do [[ -f "$SRC/$f" ]] || { echo "missing $SRC/$f" >&2; exit 1; }; done

echo ">>> node + user"
"${SSH[@]}" 'command -v node >/dev/null || (sudo DEBIAN_FRONTEND=noninteractive apt-get install -yq nodejs npm >/dev/null);
  id lilyadmin >/dev/null 2>&1 || sudo useradd --system --create-home --home-dir /opt/lily-admin --shell /usr/sbin/nologin lilyadmin;
  sudo mkdir -p /opt/lily-admin/app && sudo chmod 750 /opt/lily-admin; node --version'

echo ">>> code (4 files, unchanged)"
files=(server.js index.html admin-panel.html package.json)
[[ -f "$SRC/package-lock.json" ]] && files+=(package-lock.json)
tar -C "$SRC" -cf - "${files[@]}" | "${SSH[@]}" 'sudo tar -C /opt/lily-admin/app -xf - && sudo chown -R lilyadmin:lilyadmin /opt/lily-admin'
"${SSH[@]}" "sudo -u lilyadmin -H bash -c 'cd /opt/lily-admin/app && npm install --omit=dev --no-audit --no-fund --silent'"

if [[ -n "${ENV_FILE:-}" ]]; then
  echo ">>> settings"
  "${SSH[@]}" 'umask 077; t=$(mktemp); cat > "$t"; sudo install -o root -g lilyadmin -m 640 "$t" /opt/lily-admin/admin.env; rc=$?; rm -f "$t"; exit $rc' < "$ENV_FILE"
fi

echo ">>> service"
"${SSH[@]}" "sudo tee /etc/systemd/system/lily-admin.service >/dev/null" <<'UNIT'
[Unit]
Description=lily-admin (Lily Service admin panel + Shopify webhook forwarder, moved from Render)
After=network-online.target
Wants=network-online.target

[Service]
User=lilyadmin
Group=lilyadmin
WorkingDirectory=/opt/lily-admin/app
EnvironmentFile=/opt/lily-admin/admin.env
Environment=PORT=3000
Environment=TRUST_PROXY_HOPS=1
Environment=NODE_ENV=production
ExecStart=/usr/bin/node server.js
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
MemoryMax=300M

[Install]
WantedBy=multi-user.target
UNIT

echo ">>> nginx (bot + admin on $DOMAIN)"
"${SSH[@]}" "sudo tee /etc/nginx/sites-available/lily-bot >/dev/null" <<NGINX
limit_req_zone \$binary_remote_addr zone=lilybot:10m rate=20r/s;

server {
    listen 80 default_server;
    server_name $DOMAIN;
    location /.well-known/acme-challenge/ { root /var/www/html; }
    location / { return 301 https://\$host\$request_uri; }
}

server {
    listen 443 ssl;
    server_name $DOMAIN;
    ssl_certificate /etc/letsencrypt/live/$DOMAIN/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$DOMAIN/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 2m;

    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_read_timeout 60s;

    # the client's existing server (moved from Render), paths unchanged
    location = /admin  { limit_req zone=lilybot burst=40 nodelay; proxy_pass http://127.0.0.1:3000/admin-panel.html; }
    location /admin/   { limit_req zone=lilybot burst=40 nodelay; proxy_pass http://127.0.0.1:3000/; }
    location /api/     { limit_req zone=lilybot burst=40 nodelay; proxy_pass http://127.0.0.1:3000; }

    # the bot
    location / { limit_req zone=lilybot burst=40 nodelay; proxy_pass http://127.0.0.1:8000; }
}
NGINX
"${SSH[@]}" "sudo nginx -t -q && sudo systemctl reload nginx"

"${SSH[@]}" "sudo systemctl daemon-reload && sudo systemctl enable -q lily-admin"
if "${SSH[@]}" "sudo test -f /opt/lily-admin/admin.env"; then
  "${SSH[@]}" "sudo systemctl restart lily-admin"
  sleep 3
  echo "admin: $("${SSH[@]}" "systemctl is-active lily-admin") · page $(curl -s -o /dev/null -w '%{http_code}' https://$DOMAIN/admin) · bot $(curl -s -o /dev/null -w '%{http_code}' https://$DOMAIN/health)"
else
  echo "READY: lily-admin installed but NOT started (no settings yet: pass ENV_FILE)"
  echo "bot still OK: $(curl -s -o /dev/null -w '%{http_code}' https://$DOMAIN/health)"
fi
