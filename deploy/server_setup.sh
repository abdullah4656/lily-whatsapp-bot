#!/usr/bin/env bash
# One-time base setup of a fresh Ubuntu server for lily-bot (AWS now, Contabo later: same script).
# Run as the default sudo user:   ssh ubuntu@SERVER 'sudo bash -s' < deploy/server_setup.sh
# Idempotent: safe to run again.
#   - security updates on, firewall (SSH, HTTP, HTTPS only), fail2ban for SSH
#   - 2 GB swap (small servers), Kuwait-independent UTC clock
#   - user "lily" (no login shell password) owning /opt/lily-bot, uv for Python
#   - nginx + certbot ready (HTTPS is issued later, once the DNS name points here)
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

echo ">>> packages"
apt-get update -q
apt-get upgrade -yq
apt-get install -yq nginx certbot python3-certbot-nginx ufw fail2ban unattended-upgrades \
  git curl ca-certificates rsync
dpkg-reconfigure -f noninteractive unattended-upgrades

echo ">>> firewall"
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

echo ">>> swap"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
sysctl -w vm.swappiness=10 >/dev/null
grep -q '^vm.swappiness' /etc/sysctl.conf || echo 'vm.swappiness=10' >> /etc/sysctl.conf

echo ">>> clock"
timedatectl set-timezone UTC

echo ">>> app user"
id lily >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/lily-bot --shell /usr/sbin/nologin lily
mkdir -p /opt/lily-bot/app /opt/lily-bot/media /opt/lily-bot/logs
chown -R lily:lily /opt/lily-bot
chmod 750 /opt/lily-bot

echo ">>> uv (Python manager) for user lily"
if [ ! -x /opt/lily-bot/.local/bin/uv ]; then
  sudo -u lily -H bash -c 'cd /opt/lily-bot && curl -LsSf https://astral.sh/uv/install.sh | sh' >/dev/null
fi
sudo -u lily -H bash -c 'cd /opt/lily-bot && .local/bin/uv python install 3.12' >/dev/null

echo ">>> nginx default page off"
rm -f /etc/nginx/sites-enabled/default
systemctl reload nginx

echo "BASE SETUP DONE: $(lsb_release -ds), $(free -h | awk '/Mem/{print $2}') RAM, swap $(swapon --show --noheadings | awk '{print $3}')"
