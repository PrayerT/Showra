#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
compose_file="$repo_dir/infra/docker/compose.yaml"
growth_python="$repo_dir/services/growth_api/.venv/bin/python"
company_worker="$repo_dir/scripts/growth/company-worker.sh"
run_id="${GROWTH_SLICE5A_RUN_ID:-$(date -u +%Y%m%d%H%M%S)-$$}"

if [[ ! "$run_id" =~ ^[a-z0-9][a-z0-9-]{2,31}$ ]]; then
  echo "GROWTH_SLICE5A_RUN_ID 必须是 3–32 位小写字母、数字或连字符。" >&2
  exit 2
fi
if [ ! -x "$growth_python" ]; then
  echo "Growth 虚拟环境不存在；请先执行 make growth-bootstrap。" >&2
  exit 1
fi

database_suffix="${run_id//-/_}"
database_name="showra_growth_slice5a_${database_suffix}"
temporal_namespace="showra-growth-slice5a-${run_id}"
organization_slug="sintera-slice5a-${run_id}"
task_queue="showra-growth-portfolio-offline-replay-v1"
admin_database_url="postgresql://showra:showra@127.0.0.1:5432/${database_name}"
dry_run_database_url="postgresql://showra_growth_dry_run:showra_growth_dry_run@127.0.0.1:5432/${database_name}"
artifact_dir="$repo_dir/artifacts/growth/slice5a/$run_id"
evidence_file="$artifact_dir/evidence.json"
evidence_tmp="$artifact_dir/evidence.json.pending"
worker_log="$artifact_dir/company-worker.log"
deny_egress_log="$artifact_dir/deny-egress.log"
management_log="$artifact_dir/management-command.log"
worker_health_log="$artifact_dir/company-worker-health.log"
worker_state_dir="$(mktemp -d "${TMPDIR:-/tmp}/showra-growth-slice5a-${run_id}.XXXXXX")"
worker_launcher_pid=""
worker_started=false
current_stage="INITIALIZING"

mkdir -p "$artifact_dir"
: >"$management_log"
: >"$worker_health_log"

worker_environment=(
  env
  GROWTH_ENV_FILE=/dev/null
  GROWTH_DISABLE_DOTENV=1
  GROWTH_AGENT_DATABASE_URL="$dry_run_database_url"
  GROWTH_TEMPORAL_ADDRESS=127.0.0.1:7233
  GROWTH_TEMPORAL_NAMESPACE="$temporal_namespace"
  GROWTH_TEMPORAL_TASK_QUEUE="$task_queue"
  GROWTH_COMPANY_WORKER_RUN_DIR="$worker_state_dir"
)

cleanup() {
  local exit_code=$?
  local cleanup_failed=false
  trap - EXIT INT TERM HUP
  if [ "$worker_started" = true ]; then
    if ! "${worker_environment[@]}" GROWTH_COMPANY_WORKER_FORCE_STOP=1 \
      "$company_worker" stop >>"$worker_log" 2>&1; then
      cleanup_failed=true
      echo "本次 Company Worker 未能自动停止；状态目录保留：$worker_state_dir" >&2
    fi
    if [ -n "$worker_launcher_pid" ]; then
      wait "$worker_launcher_pid" 2>/dev/null || true
    fi
  fi
  if [ "$cleanup_failed" = true ] && [ "$exit_code" -eq 0 ]; then
    exit_code=1
  fi
  if [ "$exit_code" -ne 0 ]; then
    echo "失败阶段：$current_stage" >&2
    if [ -s "$management_log" ]; then
      echo "管理命令末尾错误：" >&2
      tail -40 "$management_log" >&2
    fi
    echo "Slice 5A 失败；数据库与 namespace 已保留用于审计/续跑：" >&2
    echo "  database=$database_name" >&2
    echo "  namespace=$temporal_namespace" >&2
    echo "  artifacts=$artifact_dir" >&2
  fi
  exit "$exit_code"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

cd "$repo_dir"

current_stage="TEMPORAL_NAMESPACE"
GROWTH_ENV_FILE=/dev/null \
GROWTH_TEMPORAL_NAMESPACE="$temporal_namespace" \
GROWTH_TEMPORAL_BACKEND="${GROWTH_TEMPORAL_BACKEND:-local-dev}" \
  "$repo_dir/scripts/growth/temporal-up.sh"

database_created=0
current_stage="DATABASE_CREATE"
if ! docker compose -f "$compose_file" exec -T postgres \
  psql -X -U showra -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '$database_name'" | grep -q 1; then
  docker compose -f "$compose_file" exec -T postgres \
    psql -X -v ON_ERROR_STOP=1 -v "growth_database_name=$database_name" \
      -U showra -d postgres <<'SQL'
SELECT format('CREATE DATABASE %I OWNER showra', :'growth_database_name')
WHERE NOT EXISTS (
  SELECT 1 FROM pg_database WHERE datname = :'growth_database_name'
)\gexec
SQL
  database_created=1
fi

GROWTH_MODE_DATABASE_NAME="$database_name" \
  "$repo_dir/scripts/growth/growth-mode-role-init.sh"
docker compose -f "$compose_file" exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -v "growth_database_name=$database_name" \
    -U showra -d postgres <<'SQL'
REVOKE CONNECT ON DATABASE :"growth_database_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"growth_database_name" TO
  showra,
  showra_growth_dry_run,
  showra_growth_sandbox,
  showra_growth_live,
  showra_growth_live_shadow_network,
  showra_growth_live_shadow_ledger,
  showra_growth_live_shadow_broker;
SQL

env -i \
  "PATH=$PATH" \
  "HOME=$HOME" \
  "TMPDIR=${TMPDIR:-/tmp}" \
  "LANG=${LANG:-C.UTF-8}" \
  "GROWTH_DISABLE_DOTENV=1" \
  "GROWTH_DATABASE_URL=$admin_database_url" \
  "$growth_python" "$repo_dir/services/growth_api/manage.py" migrate --noinput

current_stage="MODE_ISOLATION"
GROWTH_MODE_DATABASE_NAME="$database_name" \
  "$repo_dir/scripts/growth/check-mode-isolation.sh"

current_stage="DENY_EGRESS"
"$repo_dir/scripts/growth/verify-slice4-deny-egress.sh" >"$deny_egress_log" 2>&1

current_stage="WORKER_BUILD_ID"
worker_build_id="$({
  cd "$repo_dir/services/growth_api"
  env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "GROWTH_DISABLE_DOTENV=1" \
    "$growth_python" -c \
      'from growth_runtime.company_runtime import company_offline_replay_build_id; print(company_offline_replay_build_id())'
})"
if [[ ! "$worker_build_id" =~ ^[A-Za-z0-9._:+-]+$ ]]; then
  echo "Company Worker build ID 不合法。" >&2
  exit 1
fi
worker_environment+=("GROWTH_COMPANY_RUNTIME_BUILD_ID=$worker_build_id")

current_stage="WORKER_START"
"${worker_environment[@]}" "$company_worker" run >"$worker_log" 2>&1 &
worker_launcher_pid=$!
worker_started=true

worker_pid_file="$worker_state_dir/worker.pid"
for _ in $(seq 1 100); do
  if [ -s "$worker_pid_file" ]; then
    break
  fi
  if ! kill -0 "$worker_launcher_pid" 2>/dev/null; then
    echo "Company Worker 在写入 PID 前退出；详见 $worker_log" >&2
    exit 1
  fi
  sleep 0.2
done
if [ ! -s "$worker_pid_file" ] \
  || [ "$(tr -d '[:space:]' < "$worker_pid_file")" != "$worker_launcher_pid" ]; then
  echo "Company Worker PID 血缘不匹配。" >&2
  exit 1
fi
worker_healthy=false
for _ in $(seq 1 40); do
  if "${worker_environment[@]}" "$company_worker" health \
    >"$worker_health_log" 2>&1; then
    worker_healthy=true
    break
  fi
  if ! kill -0 "$worker_launcher_pid" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
cat "$worker_health_log" >>"$worker_log"
if [ "$worker_healthy" != true ]; then
  echo "Company Worker 未能在有界等待内通过健康检查。" >&2
  exit 1
fi

current_stage="TOP_LEVEL_ACCEPTANCE"
cd "$repo_dir/services/growth_api"
env -i \
  "PATH=$PATH" \
  "HOME=$HOME" \
  "TMPDIR=${TMPDIR:-/tmp}" \
  "LANG=${LANG:-C.UTF-8}" \
  "GROWTH_DISABLE_DOTENV=1" \
  "GROWTH_DATABASE_URL=$admin_database_url" \
  "GROWTH_TEMPORAL_ADDRESS=127.0.0.1:7233" \
  "GROWTH_TEMPORAL_NAMESPACE=$temporal_namespace" \
  "GROWTH_TEMPORAL_TASK_QUEUE=$task_queue" \
  "GROWTH_EXECUTION_MODE=DRY_RUN" \
  "GROWTH_COMPANY_RUNTIME_BUILD_ID=$worker_build_id" \
  "GROWTH_SLICE5A_WORKER_BUILD_ID=$worker_build_id" \
  "GROWTH_SLICE5A_DATABASE_CREATED=$database_created" \
  "GROWTH_SLICE5A_MODE_ISOLATION_VERIFIED=1" \
  "GROWTH_SLICE5A_DENY_EGRESS_VERIFIED=1" \
  "GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1" \
  "$growth_python" manage.py run_sintera_slice5a_fresh_acceptance \
    --organization-slug "$organization_slug" \
    --timeout "${GROWTH_SLICE5A_TIMEOUT_SECONDS:-600}" \
    >"$evidence_tmp" 2>"$management_log"

env -i \
  "PATH=$PATH" \
  "HOME=$HOME" \
  "TMPDIR=${TMPDIR:-/tmp}" \
  "LANG=${LANG:-C.UTF-8}" \
  "$growth_python" -c \
    'import json, pathlib, sys; payload=json.loads(pathlib.Path(sys.argv[1]).read_text()); assert payload["accepted"] is True; assert payload["external_side_effect_count"] == 0' \
    "$evidence_tmp"
mv "$evidence_tmp" "$evidence_file"

current_stage="COMPLETE"
echo "✓ Slice 5A fresh DRY_RUN 一键验收通过"
echo "  database=$database_name"
echo "  namespace=$temporal_namespace"
echo "  evidence=$evidence_file"
