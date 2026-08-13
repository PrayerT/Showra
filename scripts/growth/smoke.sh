#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"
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

wait_for_temporal() {
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    temporal_container_id="$(
      docker compose -f infra/docker/compose.yaml ps -q temporal 2>/dev/null || true
    )"
    if [ -n "$temporal_container_id" ]; then
      temporal_health="$(
        docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' \
          "$temporal_container_id" 2>/dev/null || true
      )"
      if [ "$temporal_health" = "healthy" ]; then
        echo "✓ Temporal Server"
        return 0
      fi
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ Temporal Server 在等待期内未就绪" >&2
  return 1
}

wait_for_agent_worker() {
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
      echo "✓ Growth Runtime Probe Worker"
      return 0
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ Growth Runtime Probe Worker 或 Temporal runtime 健康检查未通过" >&2
  return 1
}

wait_for_company_worker() {
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if "$repo_dir/scripts/growth/company-worker.sh" health >/dev/null 2>&1; then
      echo "✓ Growth Company OFFLINE_REPLAY Worker"
      return 0
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ Growth Company OFFLINE_REPLAY Worker 健康检查未通过" >&2
  return 1
}

wait_for_live_research_worker() {
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if "$repo_dir/scripts/growth/live-research-worker.sh" health >/dev/null 2>&1; then
      echo "✓ Agent-led LIVE research Supervisor + ProductTruth + V2 Team Worker"
      return 0
    fi
    sleep "$retry_interval"
    attempt=$((attempt + 1))
  done

  echo "✗ Agent-led LIVE research root/product-truth/team Worker 健康检查未通过" >&2
  return 1
}

check_live_research_lane() {
  case "$GROWTH_LIVE_RESEARCH_WORKER_MODE" in
    required)
      wait_for_live_research_worker
      ;;
    disabled)
      echo "⚠ Agent-led LIVE research Worker 已显式禁用；真实买家 E2E 未就绪。" >&2
      ;;
    *)
      echo "GROWTH_LIVE_RESEARCH_WORKER_MODE 只允许 required 或 disabled。" >&2
      return 2
      ;;
  esac
}

require_command curl
require_command docker
require_command grep
require_command ps
require_command uv

cd "$repo_dir"

docker compose -f infra/docker/compose.yaml exec -T postgres \
  pg_isready -U showra -d showra_growth >/dev/null
echo "✓ PostgreSQL"

# docker-entrypoint-initdb.d is evaluated only for a fresh PGDATA directory.
# Replay the idempotent role contract before any isolation/migration-sensitive
# probe so an existing local volume also receives roles added by newer code.
"$repo_dir/scripts/growth/growth-mode-role-init.sh"

database_owners="$(
  docker compose -f infra/docker/compose.yaml exec -T postgres \
    psql -X -v ON_ERROR_STOP=1 -U showra -d postgres -At \
    <<'SQL'
SELECT datname || ':' || pg_get_userbyid(datdba)
FROM pg_database
WHERE datname IN (
  'showra',
  'showra_growth'
)
ORDER BY datname;
SQL
)"
printf '%s\n' "$database_owners" | grep -Fxq "showra:showra"
printf '%s\n' "$database_owners" | grep -Fxq "showra_growth:showra"
echo "✓ Catalog/Growth 数据库隔离"
"$repo_dir/scripts/growth/check-mode-isolation.sh"

redis_response="$(docker compose -f infra/docker/compose.yaml exec -T redis redis-cli ping)"
if [ "$redis_response" != "PONG" ]; then
  echo "✗ Redis 返回异常：$redis_response" >&2
  exit 1
fi
echo "✓ Redis"

wait_for_temporal
temporal_container_id="$(docker compose -f infra/docker/compose.yaml ps -q temporal)"
temporal_image="$(docker inspect --format '{{.Config.Image}}' "$temporal_container_id")"
actual_server_version="$(
  docker exec "$temporal_container_id" temporal operator cluster describe \
    --address 127.0.0.1:7233 \
    --output json \
    | sed -n 's/.*"serverVersion": "\([^"]*\)".*/\1/p' \
    | head -n 1
)"
if [ "$actual_server_version" != "$GROWTH_TEMPORAL_SERVER_VERSION" ]; then
  echo "✗ Temporal Server 版本不匹配：$actual_server_version" >&2
  exit 1
fi
echo "✓ Temporal Server $actual_server_version"
if [ "$GROWTH_TEMPORAL_BACKEND" = "local-dev" ]; then
  if [ "$temporal_image" != "$GROWTH_TEMPORAL_LOCAL_IMAGE" ]; then
    echo "✗ Temporal local-dev 镜像不匹配：$temporal_image" >&2
    exit 1
  fi
  temporal_data_volume="$(
    docker inspect --format \
      '{{range .Mounts}}{{if eq .Destination "/var/lib/temporal"}}{{.Name}}{{end}}{{end}}' \
      "$temporal_container_id"
  )"
  if [ -z "$temporal_data_volume" ]; then
    echo "✗ Temporal 本地 dev server 没有持久化卷" >&2
    exit 1
  fi
  echo "✓ Temporal 本地持久化卷（开发模式）"
else
  temporal_database_owners="$(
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
  printf '%s\n' "$temporal_database_owners" \
    | grep -Fxq "$GROWTH_TEMPORAL_DB_NAME:$GROWTH_TEMPORAL_DB_USER"
  printf '%s\n' "$temporal_database_owners" \
    | grep -Fxq "$GROWTH_TEMPORAL_VISIBILITY_DB_NAME:$GROWTH_TEMPORAL_DB_USER"
  echo "✓ Temporal PostgreSQL 持久化数据库和角色隔离"
fi
wait_for_http "Growth API liveness" "$api_base_url/health/live" '"status":"ok"'
wait_for_http "Growth API readiness" "$api_base_url/health/ready" '"status":"ready"'
wait_for_worker
wait_for_agent_worker
wait_for_company_worker
check_live_research_lane
GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1 \
  uv run --project services/growth_api \
  python services/growth_api/manage.py run_growth_runtime_probe_smoke
echo "✓ Growth Runtime RUNTIME_PROBE + Continue-As-New"
uv run --project services/growth_api \
  python services/growth_api/manage.py replay_growth_runtime_history --latest
echo "✓ Growth Runtime Replay"
wait_for_http "Growth Web" "$web_url" "Showra Growth"

echo "ℹ SourceVerifier V3 production Worker 未注册：production SourceFetch/evidence port 尚未就绪。"
echo "Growth 本地运行时基础冒烟检查通过；该结论不表示真实买家 E2E 已验收。"
