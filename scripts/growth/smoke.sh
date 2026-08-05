#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
api_base_url="${GROWTH_SMOKE_API_BASE_URL:-http://127.0.0.1:8001/api/v1/growth}"
web_url="${GROWTH_SMOKE_WEB_URL:-http://127.0.0.1:5174}"
max_attempts="${GROWTH_SMOKE_MAX_ATTEMPTS:-60}"
retry_interval="${GROWTH_SMOKE_RETRY_INTERVAL:-1}"

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "缺少必需命令：$1" >&2
    exit 1
  fi
}

wait_for_http() {
  label="$1"
  url="$2"
  expected_text="$3"
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if response="$(curl --fail --silent --show-error --max-time 3 "$url" 2>/dev/null)"; then
      if [ -z "$expected_text" ] || printf '%s' "$response" | grep -Fq "$expected_text"; then
        echo "✓ $label"
        return 0
      fi
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ $label 在等待期内未就绪：$url" >&2
  return 1
}

wait_for_worker() {
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if worker_output="$(cd "$repo_dir/services/growth_api" && uv run celery -A config inspect ping --timeout=2 2>/dev/null)"; then
      if printf '%s' "$worker_output" | grep -Fq "pong"; then
        echo "✓ Celery Worker"
        return 0
      fi
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ Celery Worker 在等待期内未响应 ping" >&2
  return 1
}

require_command curl
require_command docker
require_command grep
require_command uv

cd "$repo_dir"

docker compose -f infra/docker/compose.yaml exec -T postgres \
  pg_isready -U showra -d showra_growth >/dev/null
echo "✓ PostgreSQL"

database_names="$(
  docker compose -f infra/docker/compose.yaml exec -T postgres \
    psql -U showra -d postgres -tAc \
    "SELECT datname FROM pg_database WHERE datname IN ('showra', 'showra_growth') ORDER BY datname;"
)"
printf '%s\n' "$database_names" | grep -Fxq "showra"
printf '%s\n' "$database_names" | grep -Fxq "showra_growth"
echo "✓ Catalog/Growth 数据库隔离"

redis_response="$(docker compose -f infra/docker/compose.yaml exec -T redis redis-cli ping)"
if [ "$redis_response" != "PONG" ]; then
  echo "✗ Redis 返回异常：$redis_response" >&2
  exit 1
fi
echo "✓ Redis"

wait_for_http "Growth API liveness" "$api_base_url/health/live" '"status":"ok"'
wait_for_http "Growth API readiness" "$api_base_url/health/ready" '"status":"ready"'
wait_for_worker
wait_for_http "Growth Web" "$web_url" "Showra Growth"

echo "Growth Phase 0 冒烟检查通过。"
