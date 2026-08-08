#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
compose_file="$repo_dir/infra/docker/compose.yaml"
role_sql="$repo_dir/infra/docker/init/03-create-growth-mode-roles.sql"
growth_database_name="${GROWTH_MODE_DATABASE_NAME:-showra_growth}"

if [[ ! "$growth_database_name" =~ ^[a-z][a-z0-9_]{0,62}$ ]]; then
  echo "GROWTH_MODE_DATABASE_NAME 不是安全的 PostgreSQL 标识符：$growth_database_name" >&2
  exit 2
fi

docker compose -f "$compose_file" exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -v "growth_database_name=$growth_database_name" \
    -U showra -d postgres < "$role_sql"

echo "✓ Growth DRY_RUN/SANDBOX/LIVE/LIVE Shadow 数据库角色已幂等补齐：$growth_database_name"
