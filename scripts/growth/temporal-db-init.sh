#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"

validate_identifier() {
  value="$1"
  label="$2"
  if [[ ! "$value" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
    echo "$label 不是合法的 PostgreSQL 标识符：$value" >&2
    exit 1
  fi
}

validate_identifier "$GROWTH_TEMPORAL_DB_USER" "GROWTH_TEMPORAL_DB_USER"
validate_identifier "$GROWTH_TEMPORAL_DB_NAME" "GROWTH_TEMPORAL_DB_NAME"
validate_identifier \
  "$GROWTH_TEMPORAL_VISIBILITY_DB_NAME" \
  "GROWTH_TEMPORAL_VISIBILITY_DB_NAME"

cd "$repo_dir"

docker compose -f infra/docker/compose.yaml exec -T postgres \
  psql -X -q -v ON_ERROR_STOP=1 -U showra -d postgres \
  -v temporal_user="$GROWTH_TEMPORAL_DB_USER" \
  -v temporal_password="$GROWTH_TEMPORAL_DB_PASSWORD" \
  -v temporal_db="$GROWTH_TEMPORAL_DB_NAME" \
  -v temporal_visibility_db="$GROWTH_TEMPORAL_VISIBILITY_DB_NAME" <<'SQL'
SELECT format(
  'CREATE ROLE %I LOGIN PASSWORD %L',
  :'temporal_user',
  :'temporal_password'
)
WHERE NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = :'temporal_user'
) \gexec

SELECT format(
  'ALTER ROLE %I WITH LOGIN PASSWORD %L',
  :'temporal_user',
  :'temporal_password'
) \gexec

SELECT format(
  'CREATE DATABASE %I OWNER %I',
  :'temporal_db',
  :'temporal_user'
)
WHERE NOT EXISTS (
  SELECT 1 FROM pg_database WHERE datname = :'temporal_db'
) \gexec

SELECT format(
  'CREATE DATABASE %I OWNER %I',
  :'temporal_visibility_db',
  :'temporal_user'
)
WHERE NOT EXISTS (
  SELECT 1 FROM pg_database WHERE datname = :'temporal_visibility_db'
) \gexec
SQL

database_owners="$(
  docker compose -f infra/docker/compose.yaml exec -T postgres \
    psql -X -v ON_ERROR_STOP=1 -U showra -d postgres -At \
    -v temporal_db="$GROWTH_TEMPORAL_DB_NAME" \
    -v temporal_visibility_db="$GROWTH_TEMPORAL_VISIBILITY_DB_NAME" <<'SQL'
SELECT datname || ':' || pg_get_userbyid(datdba)
FROM pg_database
WHERE datname IN (:'temporal_db', :'temporal_visibility_db')
ORDER BY datname;
SQL
)"

for database_name in \
  "$GROWTH_TEMPORAL_DB_NAME" \
  "$GROWTH_TEMPORAL_VISIBILITY_DB_NAME"; do
  if ! printf '%s\n' "$database_owners" \
    | grep -Fxq "$database_name:$GROWTH_TEMPORAL_DB_USER"; then
    echo "Temporal 数据库缺失或 Owner 不正确：$database_name" >&2
    exit 1
  fi
done

echo "✓ Temporal PostgreSQL 数据库和独立角色"
