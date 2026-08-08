#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
growth_python="$repo_dir/services/growth_api/.venv/bin/python"
worker_profile="${GROWTH_AGENT_WORKER_PROFILE:-runtime-probe}"
case "$worker_profile" in
  runtime-probe)
    worker_label="Growth Agent Worker"
    worker_management_command="run_growth_agent_worker"
    worker_build_id_environment_name="GROWTH_RUNTIME_BUILD_ID"
    worker_build_id_python_code='from growth_runtime.runtime import runtime_probe_build_id; print(runtime_probe_build_id())'
    worker_required_task_queue=""
    runtime_deployment="showra-growth-agent-runtime-probe"
    worker_pid_file_override="${GROWTH_AGENT_WORKER_PID_FILE:-}"
    worker_run_dir_override="${GROWTH_AGENT_WORKER_RUN_DIR:-}"
    worker_default_run_dir="${TMPDIR:-/tmp}/showra-growth-agent-worker-${UID}"
    worker_force_stop="${GROWTH_AGENT_WORKER_FORCE_STOP:-0}"
    ;;
  company-offline-replay)
    worker_label="Growth Company OFFLINE_REPLAY Worker"
    worker_management_command="run_growth_company_worker"
    worker_build_id_environment_name="GROWTH_COMPANY_RUNTIME_BUILD_ID"
    worker_build_id_python_code='from growth_runtime.company_runtime import company_offline_replay_build_id; print(company_offline_replay_build_id())'
    worker_required_task_queue="showra-growth-portfolio-offline-replay-v1"
    runtime_deployment="showra-growth-portfolio-offline-replay"
    worker_pid_file_override="${GROWTH_COMPANY_WORKER_PID_FILE:-}"
    worker_run_dir_override="${GROWTH_COMPANY_WORKER_RUN_DIR:-}"
    worker_default_run_dir="${TMPDIR:-/tmp}/showra-growth-company-worker-${UID}"
    worker_force_stop="${GROWTH_COMPANY_WORKER_FORCE_STOP:-0}"
    ;;
  *)
    echo "未知 Growth Agent Worker profile：$worker_profile" >&2
    exit 2
    ;;
esac

if [ -n "$worker_pid_file_override" ]; then
  pid_file_name="$(basename "$worker_pid_file_override")"
  runtime_state_dir="$(cd "$(dirname "$worker_pid_file_override")" && pwd -P)"
  pid_file="$runtime_state_dir/$pid_file_name"
else
  runtime_state_dir="${worker_run_dir_override:-$worker_default_run_dir}"
  if [[ "$runtime_state_dir" != /* ]]; then
    runtime_state_dir="$(pwd -P)/$runtime_state_dir"
  fi
  pid_file="$runtime_state_dir/worker.pid"
fi
lock_dir="$runtime_state_dir/start.lock"
child_pid_file="${pid_file}.child"
build_id_file="${pid_file}.build-id"
child_pid=""
runtime_initialized=false
runtime_build_id=""
previous_current_build_id=""
deployment_current_changed=false
worker_poller_max_age_seconds=120

runtime_path_metadata() {
  local target_path="$1"
  # GNU stat accepts -f with different filesystem semantics. Try its explicit
  # format flag first, then fall back to the BSD/macOS form.
  if stat -c '%u %h' "$target_path" >/dev/null 2>&1; then
    stat -c '%u %h' "$target_path"
  else
    stat -f '%u %l' "$target_path"
  fi
}

runtime_directory_metadata() {
  local target_path="$1"
  if stat -c '%u %a' "$target_path" >/dev/null 2>&1; then
    stat -c '%u %a' "$target_path"
  else
    stat -f '%u %Lp' "$target_path"
  fi
}

assert_safe_runtime_file() {
  local target_path="$1"
  local metadata owner link_count
  if [ -L "$target_path" ]; then
    echo "拒绝使用符号链接 Worker 状态文件：$target_path" >&2
    return 1
  fi
  if [ ! -e "$target_path" ]; then
    return 0
  fi
  if [ ! -f "$target_path" ]; then
    echo "Worker 状态路径不是普通文件：$target_path" >&2
    return 1
  fi
  metadata="$(runtime_path_metadata "$target_path")"
  read -r owner link_count <<<"$metadata"
  if [ "$owner" != "$(id -u)" ] || [ "$link_count" != "1" ]; then
    echo "Worker 状态文件 owner/link count 不安全：$target_path" >&2
    return 1
  fi
}

ensure_runtime_state_directory() {
  local metadata owner mode
  if [ -L "$runtime_state_dir" ]; then
    echo "拒绝使用符号链接 Worker 运行目录：$runtime_state_dir" >&2
    return 1
  fi
  if [ ! -e "$runtime_state_dir" ]; then
    mkdir -m 700 "$runtime_state_dir"
  fi
  if [ ! -d "$runtime_state_dir" ]; then
    echo "Worker 运行目录不可用：$runtime_state_dir" >&2
    return 1
  fi
  metadata="$(runtime_directory_metadata "$runtime_state_dir")"
  read -r owner mode <<<"$metadata"
  if [ "$owner" != "$(id -u)" ] || [ "$mode" != "700" ]; then
    echo "Worker 运行目录必须由当前用户拥有且权限为 0700：$runtime_state_dir" >&2
    return 1
  fi
  assert_safe_runtime_file "$pid_file"
  assert_safe_runtime_file "$child_pid_file"
  assert_safe_runtime_file "$build_id_file"
}

read_worker_build_id() {
  local recorded_build_id
  assert_safe_runtime_file "$build_id_file" || return 1
  if [ ! -f "$build_id_file" ]; then
    return 1
  fi
  recorded_build_id="$(tr -d '\r\n' < "$build_id_file")"
  if [ -z "$recorded_build_id" ] \
    || [ "${#recorded_build_id}" -gt 255 ] \
    || [[ ! "$recorded_build_id" =~ ^[A-Za-z0-9._:+-]+$ ]]; then
    echo "Worker build ID 状态文件内容不合法：$build_id_file" >&2
    return 1
  fi
  printf '%s' "$recorded_build_id"
}

sanitize_worker_wrapper_environment() {
  while IFS= read -r environment_name; do
    upper_name="$(printf '%s' "$environment_name" | tr '[:lower:]' '[:upper:]')"
    case "$upper_name" in
      *API_KEY*|*ACCESS_KEY*|*PRIVATE_KEY*|*TOKEN*|*SECRET*|*PASSWORD*|*PASSWD*|*CREDENTIAL*|*AUTHORIZATION*|*BEARER*|*COOKIE*)
        unset "$environment_name"
        ;;
    esac
  done < <(env | sed -n 's/=.*//p')
}

load_worker_runtime_environment() {
  worker_env_file="${GROWTH_ENV_FILE:-$repo_dir/.env}"
  worker_env_names=(
    GROWTH_TEMPORAL_ADDRESS
    GROWTH_TEMPORAL_NAMESPACE
    GROWTH_TEMPORAL_TASK_QUEUE
    GROWTH_AGENT_DATABASE_URL
  )
  if [ -f "$worker_env_file" ]; then
    for worker_env_name in "${worker_env_names[@]}"; do
      if printenv "$worker_env_name" >/dev/null 2>&1; then
        continue
      fi
      worker_env_line="$(
        sed -n "s/^${worker_env_name}=//p" "$worker_env_file" \
          | tail -n 1 \
          | tr -d '\r'
      )"
      if [ -z "$worker_env_line" ]; then
        continue
      fi
      if [[ "$worker_env_line" == \"*\" && "$worker_env_line" == *\" ]]; then
        worker_env_line="${worker_env_line:1:${#worker_env_line}-2}"
      elif [[ "$worker_env_line" == \'*\' && "$worker_env_line" == *\' ]]; then
        worker_env_line="${worker_env_line:1:${#worker_env_line}-2}"
      fi
      printf -v "$worker_env_name" '%s' "$worker_env_line"
      export "$worker_env_name"
    done
  fi
  : "${GROWTH_TEMPORAL_ADDRESS:=127.0.0.1:7233}"
  : "${GROWTH_TEMPORAL_NAMESPACE:=showra-growth-dry-run-v1}"
  : "${GROWTH_TEMPORAL_TASK_QUEUE:=showra-growth-agent-dry-run-v1}"
  : "${GROWTH_AGENT_DATABASE_URL:=postgresql://showra_growth_dry_run:showra_growth_dry_run@127.0.0.1:5432/showra_growth}"
  if [ -n "$worker_required_task_queue" ]; then
    GROWTH_TEMPORAL_TASK_QUEUE="$worker_required_task_queue"
  fi
  export GROWTH_TEMPORAL_ADDRESS
  export GROWTH_TEMPORAL_NAMESPACE
  export GROWTH_TEMPORAL_TASK_QUEUE
  export GROWTH_AGENT_DATABASE_URL
}

initialize_runtime() {
  local build_id_source="${1:-compute}"
  if [ "$runtime_initialized" = true ]; then
    return 0
  fi
  if [ ! -x "$growth_python" ]; then
    echo "Growth 虚拟环境不存在；请先执行 make growth-bootstrap。" >&2
    return 1
  fi
  load_worker_runtime_environment
  export GROWTH_DATABASE_URL="$GROWTH_AGENT_DATABASE_URL"
  export GROWTH_EXECUTION_MODE="DRY_RUN"
  # The mode-scoped Worker must not let Django read the repository-wide .env.
  # This wrapper loads only its explicit allowlist into the Worker process.
  export GROWTH_DISABLE_DOTENV="1"
  configured_build_id=""
  if [ "$build_id_source" = "persisted" ]; then
    if ! runtime_build_id="$(read_worker_build_id)"; then
      echo "${worker_label} 缺少可信的已启动 build ID。" >&2
      return 1
    fi
  else
    configured_build_id="${!worker_build_id_environment_name:-}"
  fi
  if [ -n "$configured_build_id" ]; then
    runtime_build_id="$configured_build_id"
  elif [ -z "$runtime_build_id" ]; then
    runtime_build_id="$(
      cd "$repo_dir/services/growth_api"
      env -i \
        "PATH=$PATH" \
        "HOME=$HOME" \
        "TMPDIR=${TMPDIR:-/tmp}" \
        "LANG=${LANG:-C.UTF-8}" \
        "GROWTH_DISABLE_DOTENV=1" \
        "$growth_python" -c "$worker_build_id_python_code"
    )"
  fi
  printf -v "$worker_build_id_environment_name" '%s' "$runtime_build_id"
  export "$worker_build_id_environment_name"
  runtime_initialized=true
}

worker_environment() {
  env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "GROWTH_DATABASE_URL=$GROWTH_DATABASE_URL" \
    "GROWTH_TEMPORAL_ADDRESS=$GROWTH_TEMPORAL_ADDRESS" \
    "GROWTH_TEMPORAL_NAMESPACE=$GROWTH_TEMPORAL_NAMESPACE" \
    "GROWTH_TEMPORAL_TASK_QUEUE=$GROWTH_TEMPORAL_TASK_QUEUE" \
    "GROWTH_EXECUTION_MODE=DRY_RUN" \
    "$worker_build_id_environment_name=$runtime_build_id" \
    "GROWTH_DISABLE_DOTENV=1" \
    "$@"
}

run_worker_management_command() {
  worker_environment "$growth_python" manage.py "$@"
}

run_worker_process() {
  exec env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "GROWTH_DATABASE_URL=$GROWTH_DATABASE_URL" \
    "GROWTH_TEMPORAL_ADDRESS=$GROWTH_TEMPORAL_ADDRESS" \
    "GROWTH_TEMPORAL_NAMESPACE=$GROWTH_TEMPORAL_NAMESPACE" \
    "GROWTH_TEMPORAL_TASK_QUEUE=$GROWTH_TEMPORAL_TASK_QUEUE" \
    "GROWTH_EXECUTION_MODE=DRY_RUN" \
    "$worker_build_id_environment_name=$runtime_build_id" \
    "GROWTH_DISABLE_DOTENV=1" \
    "$growth_python" manage.py "$worker_management_command"
}

read_worker_pid() {
  local worker_pid
  assert_safe_runtime_file "$pid_file" || return 1
  if [ ! -f "$pid_file" ]; then
    return 1
  fi
  worker_pid="$(tr -d '[:space:]' < "$pid_file")"
  if [[ ! "$worker_pid" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  printf '%s' "$worker_pid"
}

read_child_pid() {
  local recorded_child_pid
  assert_safe_runtime_file "$child_pid_file" || return 1
  if [ ! -f "$child_pid_file" ]; then
    return 1
  fi
  recorded_child_pid="$(tr -d '[:space:]' < "$child_pid_file")"
  if [[ ! "$recorded_child_pid" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  printf '%s' "$recorded_child_pid"
}

worker_is_running() {
  local process_pid="$1"
  local worker_state
  if ! kill -0 "$process_pid" 2>/dev/null; then
    return 1
  fi
  worker_state="$(ps -p "$process_pid" -o stat= 2>/dev/null || true)"
  [ -n "$worker_state" ] && [[ "$worker_state" != *Z* ]]
}

worker_wrapper_process_matches() {
  local process_pid="$1"
  local worker_command
  worker_command="$(ps -p "$process_pid" -o command= 2>/dev/null || true)"
  [[ "$worker_command" == *"scripts/growth/agent-worker.sh run"* ]]
}

worker_child_process_matches() {
  local process_pid="$1"
  local worker_command
  worker_command="$(ps -p "$process_pid" -o command= 2>/dev/null || true)"
  [[ "$worker_command" == *"manage.py $worker_management_command"* ]]
}

temporal_task_queue_pollers() {
  local temporal_container_id="$1"
  local queue_type="$2"
  docker exec "$temporal_container_id" temporal task-queue describe \
    --address 127.0.0.1:7233 \
    --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
    --task-queue "$GROWTH_TEMPORAL_TASK_QUEUE" \
    --legacy-mode \
    --task-queue-type-legacy "$queue_type" \
    --output json
}

poller_payload_has_live_build() {
  local expected_build_id="$1"
  local expected_pid="$2"
  env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "$growth_python" -c '
import json
import sys
import time

expected_build_id, expected_pid, deployment_name, max_age = sys.argv[1:]
now = time.time()
for poller in json.load(sys.stdin).get("pollers") or []:
    options = poller.get("deployment_options") or {}
    access = poller.get("last_access_time") or {}
    identity_pid = str(poller.get("identity") or "").split("@", 1)[0]
    last_access = float(access.get("seconds") or 0) + float(access.get("nanos") or 0) / 1e9
    if (
        options.get("deployment_name") == deployment_name
        and options.get("build_id") == expected_build_id
        and (not expected_pid or identity_pid == expected_pid)
        and 0 <= now - last_access <= float(max_age)
    ):
        raise SystemExit(0)
raise SystemExit(1)
' "$expected_build_id" "$expected_pid" "$runtime_deployment" \
      "$worker_poller_max_age_seconds"
}

poller_payload_has_live_build_other_than() {
  local expected_build_id="$1"
  local excluded_pid="$2"
  env -i \
    "PATH=$PATH" \
    "HOME=$HOME" \
    "TMPDIR=${TMPDIR:-/tmp}" \
    "LANG=${LANG:-C.UTF-8}" \
    "$growth_python" -c '
import json
import sys
import time

expected_build_id, excluded_pid, deployment_name, max_age = sys.argv[1:]
now = time.time()
for poller in json.load(sys.stdin).get("pollers") or []:
    options = poller.get("deployment_options") or {}
    access = poller.get("last_access_time") or {}
    identity_pid = str(poller.get("identity") or "").split("@", 1)[0]
    last_access = float(access.get("seconds") or 0) + float(access.get("nanos") or 0) / 1e9
    if (
        identity_pid
        and identity_pid != excluded_pid
        and options.get("deployment_name") == deployment_name
        and options.get("build_id") == expected_build_id
        and 0 <= now - last_access <= float(max_age)
    ):
        raise SystemExit(0)
raise SystemExit(1)
' "$expected_build_id" "$excluded_pid" "$runtime_deployment" \
      "$worker_poller_max_age_seconds"
}

deployment_build_has_live_pollers() {
  local temporal_container_id="$1"
  local expected_build_id="$2"
  local expected_pid="${3:-}"
  local queue_type poller_json
  for queue_type in workflow activity; do
    if ! poller_json="$(temporal_task_queue_pollers "$temporal_container_id" "$queue_type")" \
      || ! printf '%s' "$poller_json" \
        | poller_payload_has_live_build "$expected_build_id" "$expected_pid"; then
      return 1
    fi
  done
}

deployment_build_has_live_pollers_other_than() {
  local temporal_container_id="$1"
  local expected_build_id="$2"
  local excluded_pid="$3"
  local queue_type poller_json
  for queue_type in workflow activity; do
    if ! poller_json="$(temporal_task_queue_pollers "$temporal_container_id" "$queue_type")" \
      || ! printf '%s' "$poller_json" \
        | poller_payload_has_live_build_other_than \
          "$expected_build_id" "$excluded_pid"; then
      return 1
    fi
  done
}

validate_worker_pollers() {
  local temporal_container_id="$1"
  if [ -z "$child_pid" ] \
    || ! worker_is_running "$child_pid" \
    || ! worker_child_process_matches "$child_pid"; then
    echo "${worker_label} 子进程在切换流量前已退出。" >&2
    return 1
  fi
  if ! deployment_build_has_live_pollers \
    "$temporal_container_id" "$runtime_build_id" "$child_pid"; then
    echo "${worker_label} 尚未注册健康的 Workflow/Activity poller。" >&2
    return 1
  fi
}

deployment_current_build_id() {
  local temporal_container_id="$1"
  local deployment_json
  deployment_json="$(
    docker exec "$temporal_container_id" temporal worker deployment describe \
      --address 127.0.0.1:7233 \
      --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
      --name "$runtime_deployment" \
      --output json
  )"
  printf '%s' "$deployment_json" \
    | sed -n 's/.*"currentVersionBuildID": "\([^"]*\)".*/\1/p' \
    | head -n 1
}

set_current_deployment_build() {
  local temporal_container_id="$1"
  local build_id="$2"
  docker exec "$temporal_container_id" temporal worker deployment set-current-version \
    --address 127.0.0.1:7233 \
    --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
    --deployment-name "$runtime_deployment" \
    --build-id "$build_id" \
    --yes >/dev/null
}

restore_previous_current_if_needed() {
  local temporal_container_id current_build_id
  if [ "$deployment_current_changed" != true ]; then
    return 0
  fi
  temporal_container_id="$(
    docker compose -f "$repo_dir/infra/docker/compose.yaml" ps -q temporal 2>/dev/null || true
  )"
  if [ -z "$temporal_container_id" ]; then
    echo "无法回退 ${worker_label}：本地 Temporal 容器不可用。" >&2
    return 1
  fi
  current_build_id="$(deployment_current_build_id "$temporal_container_id")"
  if [ "$current_build_id" != "$runtime_build_id" ]; then
    echo "${worker_label} current 已由其他发布过程更新，跳过回退。" >&2
    deployment_current_changed=false
    return 0
  fi
  if [ -n "$child_pid" ] \
    && deployment_build_has_live_pollers_other_than \
      "$temporal_container_id" "$runtime_build_id" "$child_pid"; then
    echo "${worker_label} 同一 build 已由其他健康 Worker 接管，保留 current。" >&2
    deployment_current_changed=false
    return 0
  fi
  if [ -z "$previous_current_build_id" ]; then
    echo "无法回退 ${worker_label}：发布前没有 previous current。" >&2
    return 1
  fi
  if ! deployment_build_has_live_pollers \
    "$temporal_container_id" "$previous_current_build_id"; then
    echo "无法回退 ${worker_label}：previous current 没有健康 poller。" >&2
    return 1
  fi
  set_current_deployment_build "$temporal_container_id" "$previous_current_build_id"
  if [ "$(deployment_current_build_id "$temporal_container_id")" \
    != "$previous_current_build_id" ]; then
    echo "回退 ${worker_label} current 后复核失败。" >&2
    return 1
  fi
  deployment_current_changed=false
  echo "✓ ${worker_label} 已安全回退 current 至 $previous_current_build_id" >&2
}

remove_own_pid_file() {
  local current_pid
  if current_pid="$(read_worker_pid 2>/dev/null)" && [ "$current_pid" = "$$" ]; then
    rm -f "$pid_file" "$child_pid_file" "$build_id_file"
    rmdir "$lock_dir" 2>/dev/null || true
    rmdir "$runtime_state_dir" 2>/dev/null || true
  fi
}

cleanup_run() {
  local exit_code=$?
  trap - EXIT INT TERM HUP
  if ! restore_previous_current_if_needed; then
    echo "${worker_label} 未能自动恢复 previous current；后续 health 将保持失败关闭。" >&2
  fi
  if [ -n "$child_pid" ] && kill -0 "$child_pid" 2>/dev/null; then
    kill "$child_pid" 2>/dev/null || true
    wait "$child_pid" 2>/dev/null || true
  fi
  remove_own_pid_file
  exit "$exit_code"
}

activate_local_worker_deployment() {
  local temporal_container_id attempt deployment_json current_build_id
  local other_build_present
  temporal_container_id="$(
    docker compose -f "$repo_dir/infra/docker/compose.yaml" ps -q temporal 2>/dev/null || true
  )"
  if [ -z "$temporal_container_id" ]; then
    echo "未发现本地 Temporal 容器，拒绝把本地 Worker 标记为健康或 current。" >&2
    return 1
  fi

  attempt=1
  while [ "$attempt" -le 50 ]; do
    if deployment_json="$(
      docker exec "$temporal_container_id" temporal worker deployment describe \
        --address 127.0.0.1:7233 \
        --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
        --name "$runtime_deployment" \
        --output json 2>/dev/null
    )" && printf '%s' "$deployment_json" | grep -Fq "\"BuildID\": \"$runtime_build_id\""; then
      if ! printf '%s' "$deployment_json" | grep -Fq '"currentVersionBuildID"'; then
        echo "无法解析 Temporal Deployment current build，拒绝升级。" >&2
        return 1
      fi
      current_build_id="$(
        printf '%s' "$deployment_json" \
          | sed -n 's/.*"currentVersionBuildID": "\([^"]*\)".*/\1/p' \
          | head -n 1
      )"
      previous_current_build_id="$current_build_id"
      other_build_present=false
      if printf '%s' "$deployment_json" \
        | grep -o '"BuildID": "[^"]*"' \
        | grep -Fv "\"BuildID\": \"$runtime_build_id\"" >/dev/null; then
        other_build_present=true
      fi
      if { [ -n "$current_build_id" ] && [ "$current_build_id" != "$runtime_build_id" ]; } \
        || { [ -z "$current_build_id" ] && [ "$other_build_present" = true ]; }; then
        (
          cd "$repo_dir/services/growth_api"
          run_worker_management_command replay_growth_runtime_history --all-bindings
        )
      fi
      # A restarted Worker commonly reuses an already registered Build ID. In
      # that case Deployment describe becomes ready before this process's
      # pollers appear. Wait for the exact new child PID instead of treating
      # the previous process's recently seen pollers as a startup failure.
      if ! worker_is_running "$child_pid" \
        || ! worker_child_process_matches "$child_pid"; then
        echo "${worker_label} 子进程在注册 poller 前已退出。" >&2
        return 1
      fi
      if ! deployment_build_has_live_pollers \
        "$temporal_container_id" "$runtime_build_id" "$child_pid"; then
        sleep 0.2
        attempt=$((attempt + 1))
        continue
      fi
      validate_worker_pollers "$temporal_container_id"
      set_current_deployment_build "$temporal_container_id" "$runtime_build_id"
      if [ "$previous_current_build_id" != "$runtime_build_id" ]; then
        deployment_current_changed=true
      fi
      if ! validate_worker_pollers "$temporal_container_id" \
        || [ "$(deployment_current_build_id "$temporal_container_id")" \
          != "$runtime_build_id" ]; then
        echo "${worker_label} 切换 current 后健康复核失败，开始安全回退。" >&2
        restore_previous_current_if_needed || true
        return 1
      fi
      return 0
    fi
    sleep 0.2
    attempt=$((attempt + 1))
  done

  echo "${worker_label} 未能在 10 秒内注册 Deployment Version。" >&2
  return 1
}

run_worker() {
  local existing_pid existing_child_pid
  sanitize_worker_wrapper_environment
  initialize_runtime
  if existing_pid="$(read_worker_pid 2>/dev/null)" \
    && worker_is_running "$existing_pid" \
    && worker_wrapper_process_matches "$existing_pid"; then
    echo "${worker_label} 已在运行（PID ${existing_pid}）。" >&2
    exit 1
  fi
  if existing_child_pid="$(read_child_pid 2>/dev/null)" \
    && worker_is_running "$existing_child_pid" \
    && worker_child_process_matches "$existing_child_pid"; then
    echo "发现孤立的 ${worker_label} 子进程（PID ${existing_child_pid}）；请先执行 stop。" >&2
    exit 1
  fi
  if ! mkdir "$lock_dir" 2>/dev/null; then
    echo "${worker_label} 启动锁已存在；请确认另一启动过程或先执行 stop。" >&2
    exit 1
  fi

  assert_safe_runtime_file "$pid_file"
  printf '%s\n' "$$" > "$pid_file"
  assert_safe_runtime_file "$build_id_file"
  printf '%s\n' "$runtime_build_id" > "$build_id_file"
  trap cleanup_run EXIT
  trap 'exit 130' INT TERM HUP

  cd "$repo_dir/services/growth_api"
  run_worker_process &
  child_pid="$!"
  assert_safe_runtime_file "$child_pid_file"
  printf '%s\n' "$child_pid" > "$child_pid_file"
  activate_local_worker_deployment
  wait "$child_pid"
}

check_worker() {
  local worker_pid recorded_child_pid child_parent temporal_container_id deployment_json
  if ! worker_pid="$(read_worker_pid 2>/dev/null)" \
    || ! worker_is_running "$worker_pid" \
    || ! worker_wrapper_process_matches "$worker_pid"; then
    echo "${worker_label} 进程未运行。" >&2
    return 1
  fi
  if ! recorded_child_pid="$(read_child_pid 2>/dev/null)" \
    || ! worker_is_running "$recorded_child_pid" \
    || ! worker_child_process_matches "$recorded_child_pid"; then
    echo "${worker_label} 子进程未运行。" >&2
    return 1
  fi
  child_parent="$(ps -p "$recorded_child_pid" -o ppid= 2>/dev/null | tr -d '[:space:]')"
  if [ "$child_parent" != "$worker_pid" ]; then
    echo "${worker_label} 父子 PID 关系不匹配。" >&2
    return 1
  fi

  sanitize_worker_wrapper_environment
  initialize_runtime persisted

  cd "$repo_dir/services/growth_api"
  run_worker_management_command check_growth_mode_isolation \
    --expected-mode DRY_RUN \
    --expected-role showra_growth_dry_run
  run_worker_management_command check_growth_runtime
  temporal_container_id="$(
    docker compose -f "$repo_dir/infra/docker/compose.yaml" ps -q temporal 2>/dev/null || true
  )"
  if [ -z "$temporal_container_id" ]; then
    echo "未发现本地 Temporal 容器。" >&2
    return 1
  fi
  child_pid="$recorded_child_pid"
  validate_worker_pollers "$temporal_container_id"
  deployment_json="$(
    docker exec "$temporal_container_id" temporal worker deployment describe \
      --address 127.0.0.1:7233 \
      --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
      --name "$runtime_deployment" \
      --output json
  )"
  printf '%s' "$deployment_json" | grep -Fq \
    "\"currentVersionBuildID\": \"$runtime_build_id\""
  echo "✓ ${worker_label}（PID ${worker_pid}）"
}

stop_worker() {
  local worker_pid orphan_pid attempt
  if ! worker_pid="$(read_worker_pid 2>/dev/null)"; then
    if orphan_pid="$(read_child_pid 2>/dev/null)" \
      && worker_is_running "$orphan_pid" \
      && worker_child_process_matches "$orphan_pid"; then
      kill "$orphan_pid"
      attempt=1
      while [ "$attempt" -le 120 ] && worker_is_running "$orphan_pid"; do
        sleep 0.1
        attempt=$((attempt + 1))
      done
      if worker_is_running "$orphan_pid"; then
        echo "孤立 Worker 子进程未在 12 秒内停止。" >&2
        return 1
      fi
    fi
    echo "${worker_label} 未运行；已清理过期状态。"
    rm -f "$pid_file" "$child_pid_file" "$build_id_file"
    rmdir "$lock_dir" 2>/dev/null || true
    rmdir "$runtime_state_dir" 2>/dev/null || true
    return 0
  fi
  if ! worker_is_running "$worker_pid"; then
    rm -f "$pid_file"
    stop_worker
    return $?
  fi
  if ! worker_wrapper_process_matches "$worker_pid"; then
    echo "拒绝停止 PID ${worker_pid}：进程与 ${worker_label} 不匹配。" >&2
    return 1
  fi

  if [ "$worker_force_stop" != "1" ]; then
    sanitize_worker_wrapper_environment
    initialize_runtime persisted
    (
      cd "$repo_dir/services/growth_api"
      run_worker_management_command check_growth_worker_drained \
        --task-queue "$GROWTH_TEMPORAL_TASK_QUEUE"
    )
  fi

  kill "$worker_pid"
  attempt=1
  while [ "$attempt" -le 120 ]; do
    if ! worker_is_running "$worker_pid"; then
      rm -f "$pid_file" "$child_pid_file" "$build_id_file"
      rmdir "$lock_dir" 2>/dev/null || true
      rmdir "$runtime_state_dir" 2>/dev/null || true
      echo "✓ ${worker_label} 已停止"
      return 0
    fi
    sleep 0.1
    attempt=$((attempt + 1))
  done

  echo "${worker_label} 未在 12 秒内停止；未执行强制终止。" >&2
  return 1
}

ensure_runtime_state_directory

case "${1:-}" in
  run)
    run_worker
    ;;
  health)
    check_worker
    ;;
  stop)
    stop_worker
    ;;
  *)
    echo "用法：$0 {run|health|stop}" >&2
    exit 2
    ;;
esac
