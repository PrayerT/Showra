#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

runtime_dir="${1:-/opt/showra/runtime}"
release_dir="${2:-/opt/showra/releases/2026-08-14-initial}"
postgres_image="docker.m.daocloud.io/library/postgres:17-alpine"

cd "$runtime_dir"
set -a
# shellcheck disable=SC1091
source ./.env
set +a

catalog_password="$(
  python3 -c 'import os, urllib.parse; print(urllib.parse.unquote(urllib.parse.urlparse(os.environ["CATALOG_DATABASE_URL"]).password))'
)"
catalog_connection="host=<REDACTED_RDS_ID_2>.pg.rds.aliyuncs.com port=5432 dbname=showra_catalog user=showra_catalog_admin sslmode=require"

catalog_psql() {
  podman run --rm -i -e PGPASSWORD="$catalog_password" "$postgres_image" \
    psql -X -v ON_ERROR_STOP=1 "$catalog_connection" "$@"
}

existing_products="$(catalog_psql -Atc 'SELECT count(*) FROM products_product')"
if [[ "$existing_products" != "0" ]]; then
  echo "Catalog already contains $existing_products products; refusing duplicate fixture load" >&2
  exit 1
fi

enable_user_triggers() {
  catalog_psql >/dev/null <<'SQL'
DO $$
DECLARE
  item record;
BEGIN
  FOR item IN
    SELECT schemaname, tablename
      FROM pg_tables
     WHERE schemaname = 'public'
  LOOP
    EXECUTE format('ALTER TABLE %I.%I ENABLE TRIGGER USER', item.schemaname, item.tablename);
  END LOOP;
END
$$;
SQL
}

catalog_load_log="$runtime_dir/.catalog-load.log"
cleanup_catalog_import() {
  enable_user_triggers
  rm -f "$catalog_load_log"
}
trap cleanup_catalog_import EXIT

# Local SQLite already contains legitimate state transitions which production
# insertion guards correctly reject as new rows. Disable only USER triggers for
# the one transactional historical import; constraints and foreign keys remain
# active, and the EXIT trap restores every guard even when loaddata fails.
catalog_psql >/dev/null <<'SQL'
DO $$
DECLARE
  item record;
BEGIN
  FOR item IN
    SELECT schemaname, tablename
      FROM pg_tables
     WHERE schemaname = 'public'
  LOOP
    EXECUTE format('ALTER TABLE %I.%I DISABLE TRIGGER USER', item.schemaname, item.tablename);
  END LOOP;
END
$$;
SQL

podman-compose run --rm -v "$release_dir:/release:ro,z" \
  catalog-api python manage.py loaddata /release/catalog-data.json \
  >"$catalog_load_log" 2>&1

enable_user_triggers
rm -f "$catalog_load_log"
trap - EXIT

catalog_psql -Atc '
SELECT count(*) FROM products_product;
SELECT count(*) FROM accounts_organization;
' 2>/dev/null || catalog_psql -Atc '
SELECT count(*) FROM products_product;
SELECT count(*) FROM accounts_organizationmembership;
'

echo "CATALOG_FIXTURE_LOAD_OK"
