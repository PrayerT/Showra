#!/bin/sh

set -eu

export HTTP_PROXY=
export HTTPS_PROXY=
export ALL_PROXY=
export NO_PROXY=
export http_proxy=
export https_proxy=
export all_proxy=
export no_proxy=

TEMPORAL_LOG=/tmp/showra-temporal.log
WORKER_LOG=/tmp/showra-company-worker.log
temporal_pid=
worker_pid=

cleanup() {
  status=$?
  trap - EXIT INT TERM
  if [ -n "$worker_pid" ] && kill -0 "$worker_pid" 2>/dev/null; then
    kill "$worker_pid" 2>/dev/null || true
    wait "$worker_pid" 2>/dev/null || true
  fi
  if [ -n "$temporal_pid" ] && kill -0 "$temporal_pid" 2>/dev/null; then
    kill "$temporal_pid" 2>/dev/null || true
    wait "$temporal_pid" 2>/dev/null || true
  fi
  if [ "$status" -ne 0 ]; then
    echo "deny-egress acceptance failed; Temporal log follows" >&2
    tail -n 80 "$TEMPORAL_LOG" >&2 2>/dev/null || true
    echo "deny-egress acceptance failed; Company Worker log follows" >&2
    tail -n 120 "$WORKER_LOG" >&2 2>/dev/null || true
  fi
  exit "$status"
}
trap cleanup EXIT INT TERM

temporal server start-dev \
  --ip 127.0.0.1 \
  --port 7233 \
  --headless \
  --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
  --db-filename /tmp/showra-temporal.sqlite3 \
  >"$TEMPORAL_LOG" 2>&1 &
temporal_pid=$!

python - <<'PY'
import socket
import sys
import time

for _ in range(200):
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.1)
    try:
        if probe.connect_ex(("127.0.0.1", 7233)) == 0:
            sys.exit(0)
    finally:
        probe.close()
    time.sleep(0.05)
raise SystemExit("Temporal dev server did not open its loopback port")
PY

python manage.py migrate --noinput --verbosity 0

GROWTH_COMPANY_RUNTIME_BUILD_ID=$(
  python -c 'from growth_runtime.company_runtime import company_offline_replay_build_id; print(company_offline_replay_build_id())'
)
export GROWTH_COMPANY_RUNTIME_BUILD_ID

python manage.py run_growth_deny_egress_worker >"$WORKER_LOG" 2>&1 &
worker_pid=$!
export SHOWRA_WORKER_PID=$worker_pid

python - <<'PY'
import os
import time

pid = int(os.environ["SHOWRA_WORKER_PID"])
for _ in range(100):
    try:
        os.kill(pid, 0)
    except ProcessLookupError as exc:
        raise SystemExit("Formal Company Worker exited during startup") from exc
    time.sleep(0.02)
PY

deployment_ready=false
attempt=1
while [ "$attempt" -le 100 ]; do
  if temporal worker deployment describe \
    --address "$GROWTH_TEMPORAL_ADDRESS" \
    --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
    --name showra-growth-portfolio-offline-replay \
    --output json 2>/dev/null \
    | grep -Fq "\"BuildID\": \"$GROWTH_COMPANY_RUNTIME_BUILD_ID\""; then
    deployment_ready=true
    break
  fi
  sleep 0.1
  attempt=$((attempt + 1))
done
if [ "$deployment_ready" != true ]; then
  echo "Formal Company Worker did not register its deployment version" >&2
  exit 1
fi

temporal worker deployment set-current-version \
  --address "$GROWTH_TEMPORAL_ADDRESS" \
  --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
  --deployment-name showra-growth-portfolio-offline-replay \
  --build-id "$GROWTH_COMPANY_RUNTIME_BUILD_ID" \
  --yes >/dev/null

case "${GROWTH_DENY_EGRESS_ACCEPTANCE_SLICE:-slice3}" in
  slice3)
    acceptance_command=run_sintera_slice3_deny_egress_acceptance
    ;;
  slice4)
    acceptance_command=run_sintera_slice4_deny_egress_acceptance
    ;;
  *)
    echo "GROWTH_DENY_EGRESS_ACCEPTANCE_SLICE must be slice3 or slice4" >&2
    exit 2
    ;;
esac

python manage.py "$acceptance_command" --timeout 300
