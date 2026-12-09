#!/usr/bin/env bash
# HTTPS for lily-bot once the DNS name points to the server (Let's Encrypt, auto-renewing).
#
#   SERVER=ubuntu@1.2.3.4 KEY=~/.ssh/lily-bot.pem DOMAIN=bot.lilyserve.com deploy/enable_https.sh
#
# After this, nginx serves https://DOMAIN → the bot (WhatsApp webhook, /owner API with its key,
# /health); plain http redirects to https. Safe to run again.
set -euo pipefail
: "${SERVER:?}" "${KEY:?}" "${DOMAIN:?}"
SSH=(ssh -i "$KEY" -o ConnectTimeout=20 "$SERVER")

echo ">>> nginx site for $DOMAIN"
"${SSH[@]}" "sudo tee /etc/nginx/sites-available/lily-bot >/dev/null" <<NGINX
limit_req_zone \$binary_remote_addr zone=lilybot:10m rate=20r/s;

server {
    listen 80 default_server;
    server_name $DOMAIN;
    client_max_body_size 2m;            # WhatsApp webhook payloads are small
    location / {
        limit_req zone=lilybot burst=40 nodelay;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
}
NGINX
"${SSH[@]}" "sudo nginx -t -q && sudo systemctl reload nginx"

echo ">>> certificate"
"${SSH[@]}" "sudo certbot --nginx -d $DOMAIN --non-interactive --agree-tos --register-unsafely-without-email --redirect -q"
"${SSH[@]}" "sudo systemctl enable -q --now certbot.timer 2>/dev/null || true; sudo certbot renew --dry-run -q && echo 'auto-renewal OK'"

echo ">>> check"
curl -fsS -m 15 "https://$DOMAIN/health" && echo
echo "http → $(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' -m 15 "http://$DOMAIN/health")"
