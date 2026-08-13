#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"

growth_python="$repo_dir/services/growth_api/.venv/bin/python"
compose_file="$repo_dir/infra/docker/compose.yaml"
root_task_queue="showra-growth-live-research-supervisor-v1"
product_truth_task_queue="showra-growth-live-research-product-truth-v1"
team_task_queue="showra-growth-live-research-team-v2"
source_verifier_task_queue="showra-growth-source-verifier-live-v3"
root_deployment="showra-growth-live-research-supervisor"
product_truth_deployment="showra-growth-live-research-product-truth"
team_deployment="showra-growth-live-research-team-v2"
source_verifier_deployment="showra-growth-source-verifier-live"
root_build_id=""
product_truth_build_id=""
team_build_id=""
source_verifier_build_id=""
worker_pid=""
official_receipt_key=""
official_receipt_key_version=""

require_live_configuration() {
  if [ ! -x "$growth_python" ]; then
    echo "Growth 虚拟环境不存在；请先执行 make growth-bootstrap。" >&2
    return 1
  fi
  if [ "$GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE" != "showra-growth-live-shadow-v1" ] \
    || [ "$GROWTH_LIVE_RESEARCH_ROOT_TASK_QUEUE" != "$root_task_queue" ]; then
    echo "LIVE research Worker namespace/task queue 与稳定运行契约不一致。" >&2
    return 1
  fi
  case "$GROWTH_LLM_PROVIDER" in
    deepseek)
      if [ -z "$GROWTH_LLM_API_KEY" ]; then
        echo "LIVE_RESEARCH_APPROVED_MODEL_REQUIRED：DeepSeek 缺少专用 API key。" >&2
        return 1
      fi
      ;;
    dashscope)
      if [ -z "$DASHSCOPE_API_KEY" ]; then
        echo "LIVE_RESEARCH_APPROVED_MODEL_REQUIRED：DashScope 缺少专用 API key。" >&2
        return 1
      fi
      ;;
    *)
      echo "LIVE_RESEARCH_APPROVED_MODEL_REQUIRED：正式 LIVE research Worker 拒绝 offline/TestModel。" >&2
      return 1
      ;;
  esac
  if [ -z "$GROWTH_LLM_BASE_URL" ] || [ -z "$GROWTH_LLM_MODEL" ]; then
    echo "LIVE_RESEARCH_APPROVED_MODEL_REQUIRED：模型端点或模型名为空。" >&2
    return 1
  fi
  if [ -z "$GROWTH_CATALOG_API_BASE_URL" ] \
    || [ "${#GROWTH_CATALOG_SERVICE_SIGNING_KEY}" -lt 32 ]; then
    echo "LIVE_PRODUCT_TRUTH_CATALOG_CONFIGURATION_REQUIRED：缺少 Catalog 只读边界配置。" >&2
    return 1
  fi
  official_receipt_key="${GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY:-${GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY:-}}"
  official_receipt_key_version="${GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION:-v1}"
  if [ "${#official_receipt_key}" -lt 32 ] || [ -z "$official_receipt_key_version" ]; then
    echo "LIVE_RESEARCH_OFFICIAL_RECEIPT_KEY_REQUIRED：缺少至少32字节的持久官方检索/文档回执密钥。" >&2
    return 1
  fi
}

worker_environment() {
  local provider_key_environment=()
  case "$GROWTH_LLM_PROVIDER" in
    deepseek)
      provider_key_environment+=("GROWTH_LLM_API_KEY=$GROWTH_LLM_API_KEY")
      ;;
    dashscope)
      provider_key_environment+=("DASHSCOPE_API_KEY=$DASHSCOPE_API_KEY")
      ;;
  esac
  env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "PYTHONUNBUFFERED=1" \
    "DJANGO_SETTINGS_MODULE=config.settings" \
    "GROWTH_DATABASE_URL=$GROWTH_LIVE_RESEARCH_DATABASE_URL" \
    "GROWTH_TEMPORAL_ADDRESS=$GROWTH_TEMPORAL_ADDRESS" \
    "GROWTH_TEMPORAL_NAMESPACE=$GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE" \
    "GROWTH_TEMPORAL_TASK_QUEUE=$root_task_queue" \
    "GROWTH_EXECUTION_MODE=LIVE" \
    "GROWTH_DISABLE_DOTENV=1" \
    "GROWTH_LLM_PROVIDER=$GROWTH_LLM_PROVIDER" \
    "${provider_key_environment[@]}" \
    "GROWTH_LLM_BASE_URL=$GROWTH_LLM_BASE_URL" \
    "GROWTH_LLM_MODEL=$GROWTH_LLM_MODEL" \
    "GROWTH_CATALOG_API_BASE_URL=$GROWTH_CATALOG_API_BASE_URL" \
    "GROWTH_CATALOG_SERVICE_SIGNING_KEY=$GROWTH_CATALOG_SERVICE_SIGNING_KEY" \
    "GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS=$GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS" \
    "GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS=$GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS" \
    "GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES=$GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES" \
    "GROWTH_CATALOG_TLS_REQUIRED=$GROWTH_CATALOG_TLS_REQUIRED" \
    "GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY=$official_receipt_key" \
    "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION=$official_receipt_key_version" \
    "GROWTH_LIVE_RESEARCH_RUNTIME_BUILD_ID=$root_build_id" \
    "GROWTH_LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID=$product_truth_build_id" \
    "GROWTH_LIVE_RESEARCH_TEAM_RUNTIME_BUILD_ID_V2=$team_build_id" \
    "GROWTH_SOURCE_VERIFIER_RUNTIME_BUILD_ID=$source_verifier_build_id" \
    "$@"
}

load_build_ids() {
  local build_metadata
  build_metadata="$({
    cd "$repo_dir/services/growth_api"
    worker_environment "$growth_python" -c '
import django

django.setup()

from growth_runtime.live_research_supervisor_runtime import live_research_supervisor_build_id_v1
from growth_runtime.live_research_product_truth_runtime import live_research_product_truth_build_id_v1
from growth_runtime.live_research_team_runtime import live_research_team_build_id_v2
from growth_runtime.source_verifier_runtime import source_verifier_build_id_v3

print(
    f"{live_research_supervisor_build_id_v1()}|"
    f"{live_research_product_truth_build_id_v1()}|"
    f"{live_research_team_build_id_v2()}|"
    f"{source_verifier_build_id_v3()}"
)
'
  })"
  IFS='|' read -r root_build_id product_truth_build_id team_build_id \
    source_verifier_build_id <<<"$build_metadata"
  if [ -z "$root_build_id" ] || [ -z "$product_truth_build_id" ] \
    || [ -z "$team_build_id" ] || [ -z "$source_verifier_build_id" ]; then
    echo "无法计算 LIVE research root/product-truth/team/source-verifier build ID。" >&2
    return 1
  fi
}

temporal_container_id() {
  docker compose -f "$compose_file" ps -q temporal 2>/dev/null
}

task_queue_poller_json() {
  local container_id="$1"
  local task_queue="$2"
  local queue_type="$3"
  docker exec "$container_id" temporal task-queue describe \
    --address 127.0.0.1:7233 \
    --namespace "$GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE" \
    --task-queue "$task_queue" \
    --legacy-mode \
    --task-queue-type-legacy "$queue_type" \
    --output json
}

poller_payload_contains_build() {
  local expected_deployment="$1"
  local expected_build_id="$2"
  "$growth_python" -c '
import json
import sys

deployment, build_id = sys.argv[1:]
for poller in json.load(sys.stdin).get("pollers") or []:
    options = poller.get("deployment_options") or {}
    if (
        options.get("deployment_name") == deployment
        and options.get("build_id") == build_id
    ):
        raise SystemExit(0)
raise SystemExit(1)
' "$expected_deployment" "$expected_build_id"
}

task_queue_has_build() {
  local container_id="$1"
  local task_queue="$2"
  local queue_type="$3"
  local deployment="$4"
  local build_id="$5"
  local poller_json
  poller_json="$(task_queue_poller_json "$container_id" "$task_queue" "$queue_type")" \
    || return 1
  printf '%s' "$poller_json" \
    | poller_payload_contains_build "$deployment" "$build_id"
}

deployment_current_build_id() {
  local container_id="$1"
  local deployment="$2"
  docker exec "$container_id" temporal worker deployment describe \
    --address 127.0.0.1:7233 \
    --namespace "$GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE" \
    --name "$deployment" \
    --output json 2>/dev/null \
    | sed -n 's/.*"currentVersionBuildID": "\([^"]*\)".*/\1/p' \
    | head -n 1
}

set_current_deployment_build() {
  local container_id="$1"
  local deployment="$2"
  local build_id="$3"
  docker exec "$container_id" temporal worker deployment set-current-version \
    --address 127.0.0.1:7233 \
    --namespace "$GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE" \
    --deployment-name "$deployment" \
    --build-id "$build_id" \
    --yes >/dev/null
}

worker_registrations_are_healthy() {
  local container_id="$1"
  task_queue_has_build \
    "$container_id" "$root_task_queue" workflow "$root_deployment" "$root_build_id" \
    && task_queue_has_build \
      "$container_id" "$product_truth_task_queue" workflow \
      "$product_truth_deployment" "$product_truth_build_id" \
    && task_queue_has_build \
      "$container_id" "$product_truth_task_queue" activity \
      "$product_truth_deployment" "$product_truth_build_id" \
    && task_queue_has_build \
      "$container_id" "$team_task_queue" workflow "$team_deployment" "$team_build_id" \
    && task_queue_has_build \
      "$container_id" "$team_task_queue" activity "$team_deployment" "$team_build_id" \
    && task_queue_has_build \
      "$container_id" "$source_verifier_task_queue" workflow \
      "$source_verifier_deployment" "$source_verifier_build_id" \
    && task_queue_has_build \
      "$container_id" "$source_verifier_task_queue" activity \
      "$source_verifier_deployment" "$source_verifier_build_id"
}

worker_deployments_are_current() {
  local container_id="$1"
  [ "$(deployment_current_build_id "$container_id" "$root_deployment")" = "$root_build_id" ] \
    && [ "$(deployment_current_build_id "$container_id" "$product_truth_deployment")" \
      = "$product_truth_build_id" ] \
    && [ "$(deployment_current_build_id "$container_id" "$team_deployment")" = "$team_build_id" ] \
    && [ "$(deployment_current_build_id "$container_id" "$source_verifier_deployment")" \
      = "$source_verifier_build_id" ]
}

activate_worker_deployments() {
  local container_id attempt
  container_id="$(temporal_container_id)"
  if [ -z "$container_id" ]; then
    echo "未发现本地 Temporal 容器。" >&2
    return 1
  fi
  attempt=1
  while [ "$attempt" -le 60 ]; do
    if [ -n "$worker_pid" ] && ! kill -0 "$worker_pid" 2>/dev/null; then
      echo "LIVE research Worker 在注册 root/product-truth/team/source-verifier poller 前退出。" >&2
      return 1
    fi
    if worker_registrations_are_healthy "$container_id"; then
      # All Workflows are PINNED.  Activate dependencies from the leaves back
      # to the root so a newly routed Supervisor cannot create a child that is
      # permanently pinned to an old version with no poller.  Guard every
      # mutation explicitly: activate_worker_deployments is called from an
      # `if ! ...` condition, where Bash does not reliably apply `set -e` to
      # commands inside the function body.
      if ! set_current_deployment_build \
        "$container_id" "$source_verifier_deployment" "$source_verifier_build_id"; then
        echo "LIVE research SourceVerifier Deployment Version 切换失败。" >&2
        return 1
      fi
      if ! set_current_deployment_build \
        "$container_id" "$team_deployment" "$team_build_id"; then
        echo "LIVE research Team Deployment Version 切换失败；Supervisor 未切换。" >&2
        return 1
      fi
      if ! set_current_deployment_build \
        "$container_id" "$product_truth_deployment" "$product_truth_build_id"; then
        echo "LIVE research ProductTruth Deployment Version 切换失败；Supervisor 未切换。" >&2
        return 1
      fi
      if ! set_current_deployment_build \
        "$container_id" "$root_deployment" "$root_build_id"; then
        echo "LIVE research Supervisor Deployment Version 切换失败。" >&2
        return 1
      fi
      if worker_registrations_are_healthy "$container_id" \
        && worker_deployments_are_current "$container_id"; then
        return 0
      fi
    fi
    sleep 0.25
    attempt=$((attempt + 1))
  done
  echo "LIVE research root/product-truth/team/source-verifier poller 未能在等待期内就绪。" >&2
  return 1
}

forward_shutdown() {
  if [ -n "$worker_pid" ] && kill -0 "$worker_pid" 2>/dev/null; then
    kill -TERM "$worker_pid" 2>/dev/null || true
  fi
}

run_worker() {
  local worker_exit_code
  require_live_configuration
  load_build_ids
  cd "$repo_dir/services/growth_api"
  worker_environment "$growth_python" manage.py run_growth_live_research_worker &
  worker_pid="$!"
  trap forward_shutdown INT TERM HUP
  if ! activate_worker_deployments; then
    forward_shutdown
    wait "$worker_pid" 2>/dev/null || true
    return 1
  fi
  echo "✓ LIVE research Supervisor + ProductTruth + 九岗位 TeamRun + SourceVerifier Workers 已就绪"
  set +e
  wait "$worker_pid"
  worker_exit_code=$?
  set -e
  worker_pid=""
  return "$worker_exit_code"
}

health_worker() {
  local container_id
  require_live_configuration
  load_build_ids
  container_id="$(temporal_container_id)"
  if [ -z "$container_id" ] \
    || ! worker_registrations_are_healthy "$container_id" \
    || ! worker_deployments_are_current "$container_id"; then
    echo "Agent-led LIVE research root/product-truth/team/source-verifier Workers 不健康。" >&2
    return 1
  fi
  echo "✓ Agent-led LIVE research root/product-truth/team/source-verifier Workers"
}

case "${1:-}" in
  run)
    run_worker
    ;;
  health)
    health_worker
    ;;
  *)
    echo "用法：$0 {run|health}" >&2
    exit 2
    ;;
esac
