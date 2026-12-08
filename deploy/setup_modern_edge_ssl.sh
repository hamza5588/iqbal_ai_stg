#!/bin/bash
# One-time: get Let's Encrypt cert for modern-edge.iqbalai.com, then switch nginx to the SSL config.
# Prereq: DNS A record modern-edge.iqbalai.com -> 69.87.219.72, stack running with the bootstrap config.
set -euo pipefail
APP=/opt/modern_edge
DOMAIN=modern-edge.iqbalai.com
EMAIL=admin@iqbalai.com
cd "$APP"

command -v certbot >/dev/null 2>&1 || { export DEBIAN_FRONTEND=noninteractive; apt-get update -y; apt-get install -y certbot; }
mkdir -p "$APP/certbot/www"

certbot certonly --webroot -w "$APP/certbot/www" -d "$DOMAIN" \
  --non-interactive --agree-tos --email "$EMAIL" --keep-until-expiring
test -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem"

# Switch from bootstrap to the full SSL nginx.conf
sed -i '/^NGINX_CONF=/d' .env
docker compose up -d --force-recreate --no-deps nginx
sleep 3
docker compose exec -T nginx nginx -t

CRON_LINE="17 3 * * * $APP/deploy/renew_modern_edge_ssl.sh >> /var/log/modern-edge-ssl-renew.log 2>&1"
(crontab -l 2>/dev/null | grep -v renew_modern_edge_ssl.sh || true; echo "$CRON_LINE") | crontab -
echo SSL_SETUP_DONE
curl -sS -o /dev/null -w "https:%{http_code}\n" "https://$DOMAIN/" || true
