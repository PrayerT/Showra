#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

command -v docker >/dev/null 2>&1 || {
  printf 'Docker is required.\n' >&2
  exit 1
}

docker compose version >/dev/null

if [[ ! -f .env ]]; then
  command -v openssl >/dev/null 2>&1 || {
    printf 'OpenSSL is required to generate local credentials.\n' >&2
    exit 1
  }

  umask 077
  db_password="$(openssl rand -hex 24)"
  admin_password="$(openssl rand -hex 24)"

  {
    printf '%s\n' \
      'COMPOSE_PROJECT_NAME=showra-inventree' \
      'INVENTREE_IMAGE=inventree/inventree' \
      'INVENTREE_TAG=1.5.0' \
      'INVENTREE_HTTP_PORT=8123' \
      'INVENTREE_SITE_URL=http://localhost:8123' \
      'INVENTREE_WEB_PORT=8000' \
      'INVENTREE_ALLOWED_HOSTS=localhost,127.0.0.1,server' \
      'INVENTREE_USE_X_FORWARDED_HOST=True' \
      'INVENTREE_USE_X_FORWARDED_PORT=True' \
      'INVENTREE_USE_X_FORWARDED_PROTO=True' \
      'INVENTREE_AUTO_UPDATE=True' \
      'INVENTREE_LOG_LEVEL=WARNING' \
      'INVENTREE_TIMEZONE=Asia/Shanghai' \
      'INVENTREE_LANGUAGE=zh-hans' \
      'INVENTREE_PLUGINS_ENABLED=False' \
      'INVENTREE_CACHE_ENABLED=True' \
      'INVENTREE_CACHE_HOST=cache' \
      'INVENTREE_CACHE_PORT=6379' \
      'INVENTREE_GUNICORN_TIMEOUT=90' \
      'INVENTREE_DB_ENGINE=postgresql' \
      'INVENTREE_DB_NAME=inventree' \
      'INVENTREE_DB_HOST=db' \
      'INVENTREE_DB_PORT=5432' \
      'INVENTREE_DB_USER=inventree'
    printf 'INVENTREE_DB_PASSWORD=%s\n' "$db_password"
    printf '%s\n' \
      'INVENTREE_ADMIN_USER=showra_admin' \
      'INVENTREE_ADMIN_EMAIL=admin@showra.local'
    printf 'INVENTREE_ADMIN_PASSWORD=%s\n' "$admin_password"
  } >.env

  unset db_password admin_password
  printf 'Generated local credentials in %s/.env (ignored by git).\n' "$SCRIPT_DIR"
fi

docker compose pull
docker compose run --rm server invoke update --skip-backup
docker compose up -d

site_url="$(awk -F= '$1 == "INVENTREE_SITE_URL" { sub(/^[^=]*=/, ""); print; exit }' .env)"
site_url="${site_url%\"}"
site_url="${site_url#\"}"

for _ in {1..60}; do
  if curl --fail --silent --show-error "${site_url}/api/" >/dev/null 2>&1; then
    printf 'InvenTree is ready at %s\n' "$site_url"
    printf 'Admin username: showra_admin\n'
    printf 'Admin password remains in %s/.env\n' "$SCRIPT_DIR"
    exit 0
  fi
  sleep 5
done

printf 'InvenTree did not become ready within 5 minutes. Recent logs:\n' >&2
docker compose logs --tail=100 server proxy >&2
exit 1
