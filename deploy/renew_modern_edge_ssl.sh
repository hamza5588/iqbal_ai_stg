#!/bin/bash
# Renew Let's Encrypt cert for modern-edge.iqbalai.com and reload Docker nginx.
set -euo pipefail
APP=/opt/modern_edge
certbot renew --webroot -w "$APP/certbot/www" --quiet
cd "$APP"
docker compose exec -T nginx nginx -s reload
