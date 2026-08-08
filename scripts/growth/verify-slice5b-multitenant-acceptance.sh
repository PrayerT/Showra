#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
unset http_proxy https_proxy all_proxy no_proxy

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
compose_file="$repo_dir/infra/docker/compose.yaml"
growth_python="$repo_dir/services/growth_api/.venv/bin/python"
company_worker="$repo_dir/scripts/growth/company-worker.sh"
run_id="${GROWTH_SLICE5B_RUN_ID:-$(date -u +%Y%m%d%H%M%S)-$$}"
timeout_seconds="${GROWTH_SLICE5B_TIMEOUT_SECONDS:-1200}"

if [[ ! "$run_id" =~ ^[a-z0-9][a-z0-9-]{2,31}$ ]]; then
  echo "GROWTH_SLICE5B_RUN_ID 必须是 3–32 位小写字母、数字或连字符。" >&2
  exit 2
fi
if [[ ! "$timeout_seconds" =~ ^[1-9][0-9]{1,3}$ ]] \
  || [ "$timeout_seconds" -lt 30 ] \
  || [ "$timeout_seconds" -gt 3600 ]; then
  echo "GROWTH_SLICE5B_TIMEOUT_SECONDS 必须是 30–3600 的整数。" >&2
  exit 2
fi
if [ ! -x "$growth_python" ]; then
  echo "Growth 虚拟环境不存在；请先执行 make growth-bootstrap。" >&2
  exit 1
fi

database_suffix="${run_id//-/_}"
database_name="showra_growth_slice5b_${database_suffix}"
temporal_namespace="showra-growth-slice5b-${run_id}"
task_queue="showra-growth-portfolio-offline-replay-v1"
admin_database_url="postgresql://showra:showra@127.0.0.1:5432/${database_name}"
dry_run_database_url="postgresql://showra_growth_dry_run:showra_growth_dry_run@127.0.0.1:5432/${database_name}"
artifact_root="$repo_dir/artifacts/growth/slice5b/$run_id"
mkdir -p "$artifact_root"
attempt_number=1
while ! mkdir "$artifact_root/attempt-$attempt_number" 2>/dev/null; do
  attempt_number=$((attempt_number + 1))
done
artifact_dir="$artifact_root/attempt-$attempt_number"
evidence_file="$artifact_dir/evidence.json"
evidence_tmp="$artifact_dir/evidence.json.pending"
attempt_manifest="$artifact_dir/attempt.json"
attempt_manifest_tmp="$artifact_dir/attempt.json.pending"
worker_log="$artifact_dir/company-worker.log"
deny_egress_log="$artifact_dir/deny-egress.log"
management_log="$artifact_dir/management-command.log"
worker_health_log="$artifact_dir/company-worker-health.log"
migration_log="$artifact_dir/migrations.log"
mode_isolation_log="$artifact_dir/mode-isolation.log"
temporal_log="$artifact_dir/temporal.log"
database_log="$artifact_dir/database.log"
worker_state_dir="$(mktemp -d "${TMPDIR:-/tmp}/showra-growth-slice5b-worker-${run_id}-attempt-${attempt_number}.XXXXXX")"
worker_launcher_pid=""
worker_started=false
current_stage="INITIALIZING"
current_stage_log="$database_log"
database_created=0
attempt_started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

fixture_root="$(mktemp -d "$artifact_dir/fixtures.XXXXXX")"
: >"$management_log"
: >"$worker_health_log"
: >"$migration_log"
: >"$mode_isolation_log"
: >"$temporal_log"
: >"$database_log"

write_attempt_manifest() {
  local status="$1"
  local exit_code="$2"
  local finished_at=""
  if [ "$status" != "RUNNING" ]; then
    finished_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  fi
  "$growth_python" - \
    "$run_id" \
    "$attempt_number" \
    "$status" \
    "$exit_code" \
    "$current_stage" \
    "$attempt_started_at" \
    "$finished_at" \
    "$database_name" \
    "$temporal_namespace" \
    "$database_created" \
    "$artifact_dir" \
    "$fixture_root" \
    "$evidence_file" \
    >"$attempt_manifest_tmp" <<'PY'
import json
import pathlib
import sys

(
    run_id,
    attempt_number,
    status,
    exit_code,
    stage,
    started_at,
    finished_at,
    database_name,
    temporal_namespace,
    database_created,
    artifact_dir,
    fixture_root,
    evidence_file,
) = sys.argv[1:]
payload = {
    "schema_version": "showra-growth-slice5b-attempt/v1",
    "run_id": run_id,
    "attempt_number": int(attempt_number),
    "status": status,
    "exit_code": int(exit_code),
    "stage": stage,
    "started_at": started_at,
    "finished_at": finished_at or None,
    "database_name": database_name,
    "database_created_by_attempt": database_created == "1",
    "temporal_namespace": temporal_namespace,
    "artifact_dir": str(pathlib.Path(artifact_dir).resolve()),
    "fixture_root": str(pathlib.Path(fixture_root).resolve()),
    "evidence_file": str(pathlib.Path(evidence_file).resolve()),
    "evidence_present": pathlib.Path(evidence_file).is_file(),
}
json.dump(payload, sys.stdout, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
sys.stdout.write("\n")
PY
  mv "$attempt_manifest_tmp" "$attempt_manifest"
}

write_attempt_manifest "RUNNING" 0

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
      echo "本次共享 Company Worker 未能自动停止；状态目录保留：$worker_state_dir" >&2
    fi
    if [ -n "$worker_launcher_pid" ]; then
      wait "$worker_launcher_pid" 2>/dev/null || true
    fi
  fi
  if [ "$cleanup_failed" = true ] && [ "$exit_code" -eq 0 ]; then
    exit_code=1
  fi
  if [ "$exit_code" -ne 0 ]; then
    write_attempt_manifest "FAILED" "$exit_code" || true
    echo "失败阶段：$current_stage" >&2
    if [ -s "$current_stage_log" ]; then
      echo "当前阶段日志末尾：" >&2
      tail -40 "$current_stage_log" >&2
    fi
    echo "Slice 5B 失败；数据库、namespace、fixture 与日志均已保留用于审计：" >&2
    echo "  database=$database_name" >&2
    echo "  namespace=$temporal_namespace" >&2
    echo "  fixture_root=$fixture_root" >&2
    echo "  attempt=$attempt_number" >&2
    echo "  artifacts=$artifact_dir" >&2
  fi
  exit "$exit_code"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

cd "$repo_dir"

current_stage="POSTGRESQL_START"
current_stage_log="$database_log"
docker compose -f "$compose_file" up -d --wait postgres >>"$database_log" 2>&1

current_stage="DATABASE_CREATE"
if ! docker compose -f "$compose_file" exec -T postgres \
  psql -X -U showra -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '$database_name'" \
    2>>"$database_log" | grep -q 1; then
  docker compose -f "$compose_file" exec -T postgres \
    psql -X -v ON_ERROR_STOP=1 -v "growth_database_name=$database_name" \
      -U showra -d postgres >>"$database_log" 2>&1 <<'SQL'
SELECT format('CREATE DATABASE %I OWNER showra', :'growth_database_name')
WHERE NOT EXISTS (
  SELECT 1 FROM pg_database WHERE datname = :'growth_database_name'
)
\gexec
SQL
  database_created=1
fi

GROWTH_MODE_DATABASE_NAME="$database_name" \
  "$repo_dir/scripts/growth/growth-mode-role-init.sh" >>"$database_log" 2>&1
docker compose -f "$compose_file" exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -v "growth_database_name=$database_name" \
    -U showra -d postgres >>"$database_log" 2>&1 <<'SQL'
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

current_stage="MIGRATIONS"
current_stage_log="$migration_log"
env -i \
  "PATH=$PATH" \
  "HOME=$HOME" \
  "TMPDIR=${TMPDIR:-/tmp}" \
  "LANG=${LANG:-C.UTF-8}" \
  "GROWTH_DISABLE_DOTENV=1" \
  "GROWTH_DATABASE_URL=$admin_database_url" \
  "$growth_python" "$repo_dir/services/growth_api/manage.py" migrate --noinput \
    >"$migration_log" 2>&1

current_stage="MODE_ISOLATION"
current_stage_log="$mode_isolation_log"
GROWTH_MODE_DATABASE_NAME="$database_name" \
  "$repo_dir/scripts/growth/check-mode-isolation.sh" >"$mode_isolation_log" 2>&1

current_stage="TEMPORAL_NAMESPACE"
current_stage_log="$temporal_log"
GROWTH_ENV_FILE=/dev/null \
GROWTH_TEMPORAL_NAMESPACE="$temporal_namespace" \
GROWTH_TEMPORAL_BACKEND="${GROWTH_TEMPORAL_BACKEND:-local-dev}" \
  "$repo_dir/scripts/growth/temporal-up.sh" >"$temporal_log" 2>&1

current_stage="DENY_EGRESS"
current_stage_log="$deny_egress_log"
"$repo_dir/scripts/growth/verify-slice4-deny-egress.sh" >"$deny_egress_log" 2>&1

current_stage="WORKER_BUILD_ID"
current_stage_log="$worker_log"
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

current_stage="SHARED_WORKER_START"
current_stage_log="$worker_log"
"${worker_environment[@]}" "$company_worker" run >"$worker_log" 2>&1 &
worker_launcher_pid=$!
worker_started=true

worker_pid_file="$worker_state_dir/worker.pid"
for _ in $(seq 1 100); do
  if [ -s "$worker_pid_file" ]; then
    break
  fi
  if ! kill -0 "$worker_launcher_pid" 2>/dev/null; then
    echo "共享 Company Worker 在写入 PID 前退出；详见 $worker_log" >&2
    exit 1
  fi
  sleep 0.2
done
if [ ! -s "$worker_pid_file" ] \
  || [ "$(tr -d '[:space:]' < "$worker_pid_file")" != "$worker_launcher_pid" ]; then
  echo "共享 Company Worker PID 血缘不匹配。" >&2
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
  echo "共享 Company Worker 未能在有界等待内通过健康检查。" >&2
  exit 1
fi

current_stage="MULTITENANT_ACCEPTANCE"
current_stage_log="$management_log"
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
  "GROWTH_SLICE5B_RUN_ID=$run_id" \
  "GROWTH_SLICE5B_ATTEMPT_NUMBER=$attempt_number" \
  "GROWTH_SLICE5B_DATABASE_NAME=$database_name" \
  "GROWTH_SLICE5B_TEMPORAL_NAMESPACE=$temporal_namespace" \
  "GROWTH_SLICE5B_WORKER_BUILD_ID=$worker_build_id" \
  "GROWTH_SLICE5B_DATABASE_CREATED=$database_created" \
  "GROWTH_SLICE5B_SHARED_WORKER_VERIFIED=1" \
  "GROWTH_SLICE5B_MODE_ISOLATION_VERIFIED=1" \
  "GROWTH_SLICE5B_DENY_EGRESS_VERIFIED=1" \
  "GROWTH_SLICE5B_TENANT_COUNT=3" \
  "GROWTH_SLICE5B_CYCLES=2" \
  "GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1" \
  "$growth_python" manage.py run_sintera_slice5b_multitenant_acceptance \
    --tenant-count 3 \
    --cycles 2 \
    --fixture-root "$fixture_root" \
    --timeout "$timeout_seconds" \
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
write_attempt_manifest "PASSED" 0
echo "✓ Slice 5B 多租户 DRY_RUN 一键验收通过"
echo "  database=$database_name"
echo "  namespace=$temporal_namespace"
echo "  attempt=$attempt_number"
echo "  fixture_root=$fixture_root"
echo "  evidence=$evidence_file"
