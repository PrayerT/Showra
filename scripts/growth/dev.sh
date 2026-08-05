#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
worker_concurrency="${GROWTH_WORKER_CONCURRENCY:-2}"
process_ids=()
process_names=()

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "缺少必需命令：$1" >&2
    exit 1
  fi
}

cleanup() {
  exit_code=$?
  trap - EXIT INT TERM HUP

  if [ "${#process_ids[@]}" -gt 0 ]; then
    echo
    echo "正在停止 Growth API、Worker 和 Web..."
    for process_id in "${process_ids[@]}"; do
      kill "$process_id" 2>/dev/null || true
    done
    for process_id in "${process_ids[@]}"; do
      wait "$process_id" 2>/dev/null || true
    done
  fi

  exit "$exit_code"
}

handle_signal() {
  exit 130
}

run_api() {
  cd "$repo_dir/services/growth_api"
  exec uv run uvicorn config.asgi:application --host 0.0.0.0 --port 8001 --reload
}

run_worker() {
  cd "$repo_dir/services/growth_api"
  exec uv run celery -A config worker -l info --concurrency "$worker_concurrency"
}

run_web() {
  cd "$repo_dir"
  exec npm run dev:growth
}

start_process() {
  process_name="$1"
  "$process_name" &
  process_ids+=("$!")
  process_names+=("$process_name")
}

trap cleanup EXIT
trap handle_signal INT TERM HUP

require_command docker
require_command make
require_command npm
require_command uv

cd "$repo_dir"

echo "[1/4] 启动 PostgreSQL 和 Redis"
make infra-up

echo "[2/4] 同步 Growth 依赖"
make growth-bootstrap

echo "[3/4] 执行 Growth 数据库迁移"
make growth-migrate

echo "[4/4] 启动 Growth API、Worker 和 Web"
start_process run_api
start_process run_worker
start_process run_web

"$repo_dir/scripts/growth/smoke.sh"

echo
echo "Showra Growth 已就绪："
echo "  Web: http://localhost:5174"
echo "  API: http://localhost:8001/api/v1/growth/health/live"
echo "按 Ctrl+C 停止 API、Worker 和 Web；PostgreSQL/Redis 将继续运行。"

while true; do
  for index in "${!process_ids[@]}"; do
    process_id="${process_ids[$index]}"
    if ! kill -0 "$process_id" 2>/dev/null; then
      set +e
      wait "$process_id"
      process_exit_code=$?
      set -e
      echo "${process_names[$index]} 已退出（状态码 $process_exit_code）。" >&2
      if [ "$process_exit_code" -eq 0 ]; then
        exit 1
      fi
      exit "$process_exit_code"
    fi
  done
  sleep 1
done
