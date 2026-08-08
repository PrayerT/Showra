#!/usr/bin/env bash

set -Eeuo pipefail
umask 077

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"

if [ -n "${GROWTH_AGENT_WORKER_PID_FILE:-}" ]; then
  pid_file_name="$(basename "$GROWTH_AGENT_WORKER_PID_FILE")"
  worker_runtime_dir="$(cd "$(dirname "$GROWTH_AGENT_WORKER_PID_FILE")" && pwd -P)"
  pid_file="$worker_runtime_dir/$pid_file_name"
else
  worker_runtime_dir="${GROWTH_AGENT_WORKER_RUN_DIR:-${TMPDIR:-/tmp}/showra-growth-agent-worker-${UID}}"
  if [[ "$worker_runtime_dir" != /* ]]; then
    worker_runtime_dir="$(pwd -P)/$worker_runtime_dir"
  fi
  pid_file="$worker_runtime_dir/worker.pid"
fi
child_pid_file="${pid_file}.child"
probe_id="${GROWTH_WORKER_RECOVERY_PROBE_ID:-$(
  cd "$repo_dir/services/growth_api"
  uv run python -c 'import uuid; print(uuid.uuid4())'
)}"
timeout="${GROWTH_WORKER_RECOVERY_TIMEOUT:-60}"
if [[ ! "$probe_id" =~ ^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$ ]]; then
  echo "GROWTH_WORKER_RECOVERY_PROBE_ID 必须是 UUID。" >&2
  exit 2
fi
if [[ ! "$timeout" =~ ^[0-9]+$ ]] || [ "$timeout" -lt 10 ] || [ "$timeout" -gt 180 ]; then
  echo "GROWTH_WORKER_RECOVERY_TIMEOUT 必须是 10 到 180 秒的整数。" >&2
  exit 2
fi
worker_log="${TMPDIR:-/tmp}/showra-growth-worker-recovery-${probe_id}.log"
recovery_attempt_started=false
recovery_worker_started=false
recovery_worker_launcher_pid=""

run_probe_command() {
  (
    cd "$repo_dir/services/growth_api"
    uv run python manage.py run_growth_worker_recovery_probe "$@"
  )
}

status_path_metadata() {
  local target_path="$1"
  # GNU stat accepts -f with filesystem semantics, so probe -c first and use
  # the BSD/macOS format only as a fallback.
  if stat -c '%u %h' "$target_path" >/dev/null 2>&1; then
    stat -c '%u %h' "$target_path"
  else
    stat -f '%u %l' "$target_path"
  fi
}

read_numeric_pid() {
  local source_file="$1"
  local label="$2"
  local candidate metadata owner link_count
  if [ -L "$source_file" ] || [ ! -f "$source_file" ]; then
    echo "缺少 ${label} PID 文件：$source_file" >&2
    return 1
  fi
  metadata="$(status_path_metadata "$source_file")"
  read -r owner link_count <<<"$metadata"
  if [ "$owner" != "$(id -u)" ] || [ "$link_count" != "1" ]; then
    echo "${label} PID 文件 owner/link count 不安全：$source_file" >&2
    return 1
  fi
  candidate="$(tr -d '[:space:]' < "$source_file")"
  if [[ ! "$candidate" =~ ^[0-9]+$ ]] || [ "$candidate" -le 1 ]; then
    echo "${label} PID 非法：$candidate" >&2
    return 1
  fi
  printf '%s' "$candidate"
}

assert_single_local_worker_child() {
  local expected_child_pid="$1"
  local observed_pid observed_command
  local matching_count=0
  while read -r observed_pid observed_command; do
    if [[ "$observed_command" != *"manage.py run_growth_agent_worker"* ]]; then
      continue
    fi
    matching_count=$((matching_count + 1))
    if [ "$observed_pid" != "$expected_child_pid" ]; then
      echo "发现额外的本地 Growth Agent Worker 子进程；拒绝共享队列强杀。" >&2
      return 1
    fi
  done < <(ps -axo pid=,command=)
  if [ "$matching_count" -ne 1 ]; then
    echo "无法证明当前只有一个本地 Growth Agent Worker 子进程。" >&2
    return 1
  fi
}

pid_is_live() {
  local process_pid="$1"
  local process_state
  process_state="$(ps -p "$process_pid" -o stat= 2>/dev/null | tr -d '[:space:]')"
  [ -n "$process_state" ] && [[ "$process_state" != Z* ]]
}

verify_worker_pids() {
  local wrapper_pid="$1"
  local child_pid="$2"
  local wrapper_command child_command child_parent
  if ! pid_is_live "$wrapper_pid" || ! pid_is_live "$child_pid"; then
    echo "Growth Agent Worker PID 已失效；拒绝强杀。" >&2
    return 1
  fi
  wrapper_command="$(ps -p "$wrapper_pid" -o command= 2>/dev/null || true)"
  child_command="$(ps -p "$child_pid" -o command= 2>/dev/null || true)"
  child_parent="$(ps -p "$child_pid" -o ppid= 2>/dev/null | tr -d '[:space:]')"
  if [[ "$wrapper_command" != *"scripts/growth/agent-worker.sh run"* ]]; then
    echo "PID $wrapper_pid 不是 Growth Agent Worker 启动包装进程；拒绝强杀。" >&2
    return 1
  fi
  if [[ "$child_command" != *"manage.py run_growth_agent_worker"* ]]; then
    echo "PID $child_pid 不是 Growth Agent Worker 子进程；拒绝强杀。" >&2
    return 1
  fi
  if [ "$child_parent" != "$wrapper_pid" ]; then
    echo "Worker 父子 PID 关系不匹配；拒绝强杀。" >&2
    return 1
  fi
}

wait_for_worker_exit() {
  local wrapper_pid="$1"
  local child_pid="$2"
  local attempt=1
  while [ "$attempt" -le 120 ]; do
    if ! pid_is_live "$wrapper_pid" && ! pid_is_live "$child_pid"; then
      return 0
    fi
    sleep 0.1
    attempt=$((attempt + 1))
  done
  echo "强杀后 Worker 未在 12 秒内退出；未对其他 PID 或进程组执行操作。" >&2
  return 1
}

start_worker() {
  if "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
    return 0
  fi
  "$repo_dir/scripts/growth/agent-worker.sh" run >>"$worker_log" 2>&1 &
  recovery_worker_launcher_pid="$!"
  recovery_worker_started=true
  local attempt=1
  while [ "$attempt" -le 120 ]; do
    if "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
      return 0
    fi
    if ! kill -0 "$recovery_worker_launcher_pid" 2>/dev/null; then
      echo "Growth Agent Worker 重启进程提前退出，日志：$worker_log" >&2
      return 1
    fi
    sleep 0.25
    attempt=$((attempt + 1))
  done
  echo "Growth Agent Worker 未在 30 秒内恢复健康，日志：$worker_log" >&2
  return 1
}

stop_recovery_worker() {
  if [ "$recovery_worker_started" != true ]; then
    return 0
  fi
  GROWTH_AGENT_WORKER_FORCE_STOP=1 \
    "$repo_dir/scripts/growth/agent-worker.sh" stop >/dev/null
  wait "$recovery_worker_launcher_pid" 2>/dev/null || true
  recovery_worker_started=false
  recovery_worker_launcher_pid=""
}

restore_after_failure() {
  local exit_code=$?
  trap - EXIT INT TERM HUP
  if [ "$exit_code" -ne 0 ]; then
    if [ "$recovery_attempt_started" = true ] \
      && ! "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
      start_worker || \
        echo "验收失败后未能恢复 Growth Agent Worker；请检查：$worker_log" >&2
    fi
    if "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
      run_probe_command cleanup --probe-id "$probe_id" --timeout 15 >/dev/null 2>&1 || true
    fi
  fi
  if [ "$recovery_worker_started" = true ]; then
    stop_recovery_worker || true
  fi
  if [ "$exit_code" -eq 0 ]; then
    rm -f "$worker_log"
  fi
  exit "$exit_code"
}

trap restore_after_failure EXIT
trap 'exit 130' INT TERM HUP

run_probe_command preflight --probe-id "$probe_id" --timeout "$timeout" >/dev/null
"$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null

recovery_attempt_started=true
run_probe_command prepare \
  --probe-id "$probe_id" \
  --timeout "$timeout" \
  --settle-seconds 1

wrapper_pid="$(read_numeric_pid "$pid_file" "Worker 包装进程")"
child_pid="$(read_numeric_pid "$child_pid_file" "Worker 子进程")"
verify_worker_pids "$wrapper_pid" "$child_pid"
assert_single_local_worker_child "$child_pid"

# Deliberately kill only the validated Worker child. Broad name-based or
# unresolved process-group termination is forbidden in this acceptance drill.
kill -KILL "$child_pid"
wait_for_worker_exit "$wrapper_pid" "$child_pid"
if "$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null 2>&1; then
  echo "Worker 强杀后健康检查仍成功；拒绝继续验收。" >&2
  exit 1
fi

start_worker
run_probe_command wait --probe-id "$probe_id" --timeout "$timeout"
"$repo_dir/scripts/growth/agent-worker.sh" health >/dev/null
stop_recovery_worker

trap - EXIT INT TERM HUP
rm -f "$worker_log"
echo "✓ Growth Agent Worker 强杀/恢复验收通过（probe_id=${probe_id}）"
