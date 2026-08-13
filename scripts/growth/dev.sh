#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"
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
    echo "正在停止 Growth API、Celery Worker、Growth Runtime Workers 和 Web..."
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
  # RUNTIME_PROBE supervisor must Continue-As-New after every bounded run so the
  # runtime smoke can observe continuation accounting (matches smoke.sh/CI probe).
  GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1 \
    exec uv run celery -A config worker -B -l info --concurrency "$worker_concurrency"
}

run_agent_worker() {
  exec "$repo_dir/scripts/growth/agent-worker.sh" run
}

run_company_worker() {
  exec "$repo_dir/scripts/growth/company-worker.sh" run
}

run_live_research_worker() {
  exec "$repo_dir/scripts/growth/live-research-worker.sh" run
}

validate_live_research_worker_mode() {
  case "$GROWTH_LIVE_RESEARCH_WORKER_MODE" in
    required|disabled)
      ;;
    *)
      echo "GROWTH_LIVE_RESEARCH_WORKER_MODE 只允许 required 或 disabled。" >&2
      exit 2
      ;;
  esac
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
validate_live_research_worker_mode

cd "$repo_dir"

echo "[1/5] 启动 PostgreSQL、Redis 和 Temporal"
make infra-up

echo "[2/5] 同步 Growth 依赖"
make growth-bootstrap

echo "[3/5] 执行 Growth 数据库迁移"
make growth-migrate

echo "[4/5] 启动 Growth API、Celery Worker、Runtime Probe、Company OFFLINE_REPLAY 和 Web"
start_process run_api
start_process run_worker
start_process run_agent_worker
start_process run_company_worker
if [ "$GROWTH_LIVE_RESEARCH_WORKER_MODE" = "required" ]; then
  echo "      LIVE research root/product-truth/team Worker：必需（缺获准模型或 Catalog 签名配置将失败关闭）"
  start_process run_live_research_worker
else
  echo "      ⚠ LIVE research Worker 已由 GROWTH_LIVE_RESEARCH_WORKER_MODE=disabled 显式禁用；真实买家 E2E 未就绪。" >&2
fi
start_process run_web

echo "[5/5] 执行 Growth 完整运行时冒烟检查"
"$repo_dir/scripts/growth/smoke.sh"

echo
echo "Showra Growth 已就绪："
echo "  Web: http://localhost:5174"
echo "  API: http://localhost:8001/api/v1/growth/health/live"
echo "  Temporal DRY_RUN: $GROWTH_TEMPORAL_ADDRESS ($GROWTH_TEMPORAL_NAMESPACE)"
echo "  Temporal LIVE Shadow: $GROWTH_TEMPORAL_ADDRESS ($GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE)"
echo "按 Ctrl+C 停止 API、Celery Worker、Growth Runtime Workers 和 Web；基础设施将继续运行。"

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
