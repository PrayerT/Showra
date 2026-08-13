#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

runtime_dir="${1:-/opt/showra/runtime}"
release_dir="${2:-/opt/showra/releases/2026-08-14-initial}"

set -a
# shellcheck disable=SC1091
source "$runtime_dir/.env"
set +a

postgres_image="docker.m.daocloud.io/library/postgres:17-alpine"
growth_password="$(
  python3 -c 'import os, urllib.parse; print(urllib.parse.unquote(urllib.parse.urlparse(os.environ["GROWTH_DATABASE_URL"]).password))'
)"
catalog_password="$(
  python3 -c 'import os, urllib.parse; print(urllib.parse.unquote(urllib.parse.urlparse(os.environ["CATALOG_DATABASE_URL"]).password))'
)"

growth_connection="host=$GROWTH_RDS_HOST port=5432 dbname=showra_growth user=showra_growth_admin sslmode=require"
catalog_connection="host=<REDACTED_RDS_ID_2>.pg.rds.aliyuncs.com port=5432 dbname=showra_catalog user=showra_catalog_admin sslmode=require"
inventree_connection="host=$INVENTREE_RDS_HOST port=5432 dbname=inventree user=inventree_admin sslmode=require"

growth_psql() {
  podman run --rm -i -e PGPASSWORD="$growth_password" "$postgres_image" \
    psql -X -v ON_ERROR_STOP=1 "$growth_connection" "$@"
}

create_growth_role() {
  local role_name="$1"
  local role_password="$2"

  if [[ ! "$role_password" =~ ^[A-Za-z0-9!]+$ ]]; then
    echo "Refusing unsafe generated password for $role_name" >&2
    return 2
  fi

  if growth_psql -Atc "SELECT 1 FROM pg_roles WHERE rolname = '$role_name'" | grep -q 1; then
    growth_psql -c "ALTER ROLE $role_name WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD '$role_password'" >/dev/null
  else
    growth_psql -c "CREATE ROLE $role_name WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD '$role_password'" >/dev/null
  fi
}

create_growth_role showra_growth_dry_run "$GROWTH_DRY_RUN_DATABASE_PASSWORD"
create_growth_role showra_growth_sandbox "$GROWTH_SANDBOX_DATABASE_PASSWORD"
create_growth_role showra_growth_live "$GROWTH_LIVE_DATABASE_PASSWORD"
create_growth_role showra_growth_live_shadow_network "$GROWTH_SHADOW_NETWORK_DATABASE_PASSWORD"
create_growth_role showra_growth_live_shadow_ledger "$GROWTH_SHADOW_LEDGER_DATABASE_PASSWORD"
create_growth_role showra_growth_live_shadow_broker "$GROWTH_SHADOW_BROKER_DATABASE_PASSWORD"
growth_psql -c "GRANT CONNECT ON DATABASE showra_growth TO showra_growth_dry_run, showra_growth_sandbox, showra_growth_live, showra_growth_live_shadow_network, showra_growth_live_shadow_ledger, showra_growth_live_shadow_broker" >/dev/null

growth_tables="$(growth_psql -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")"
if [[ "$growth_tables" == "0" ]]; then
  # The source client is PostgreSQL 17 while Alibaba RDS is PostgreSQL 16.
  # PG17 emits one session-only SET which PG16 does not know. Strip only that
  # header directive; keep psql fail-fast for every schema/data statement.
  podman run --rm -v "$release_dir:/release:ro,z" "$postgres_image" \
    pg_restore --no-owner --no-acl --file=- /release/growth.dump \
    | sed '/^SET transaction_timeout = 0;$/d' \
    | growth_psql
else
  growth_migrations="$(growth_psql -Atc 'SELECT count(*) FROM django_migrations' 2>/dev/null || true)"
  if [[ -z "$growth_migrations" || "$growth_migrations" == "0" ]]; then
    echo "Growth database is non-empty but has no migration ledger" >&2
    exit 1
  fi
fi

catalog_tables="$(
  podman run --rm -e PGPASSWORD="$catalog_password" "$postgres_image" \
    psql -X -At "$catalog_connection" \
      -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
)"
if [[ "$catalog_tables" != "0" ]]; then
  echo "Catalog database must be empty before its first migration" >&2
  exit 1
fi

inventree_tables="$(
  podman run --rm -e PGPASSWORD="$INVENTREE_DATABASE_PASSWORD" "$postgres_image" \
    psql -X -At "$inventree_connection" \
      -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
)"
if [[ "$inventree_tables" == "0" ]]; then
  podman run --rm -v "$release_dir:/release:ro,z" "$postgres_image" \
    pg_restore --no-owner --no-acl --file=- /release/inventree.dump \
    | sed '/^SET transaction_timeout = 0;$/d' \
    | podman run --rm -i -e PGPASSWORD="$INVENTREE_DATABASE_PASSWORD" \
        "$postgres_image" psql -X -v ON_ERROR_STOP=1 "$inventree_connection"
else
  inventree_migrations="$(
    podman run --rm -e PGPASSWORD="$INVENTREE_DATABASE_PASSWORD" "$postgres_image" \
      psql -X -At "$inventree_connection" \
        -c 'SELECT count(*) FROM django_migrations' 2>/dev/null || true
  )"
  if [[ -z "$inventree_migrations" || "$inventree_migrations" == "0" ]]; then
    echo "InvenTree database is non-empty but has no migration ledger" >&2
    exit 1
  fi
fi

growth_psql -Atc 'SELECT count(*) FROM django_migrations; SELECT count(*) FROM organizations_organization;'
podman run --rm -e PGPASSWORD="$INVENTREE_DATABASE_PASSWORD" "$postgres_image" \
  psql -X -At "$inventree_connection" \
    -c 'SELECT count(*) FROM django_migrations; SELECT count(*) FROM part_part; SELECT count(*) FROM stock_stockitem;'

echo "DATABASE_RESTORE_OK"
