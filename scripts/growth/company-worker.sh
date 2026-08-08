#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# Keep this entrypoint deliberately thin. The shared lifecycle owns PID/lock
# hardening, credential scrubbing, build identity, Replay-before-current,
# health checks, and graceful shutdown. The explicit profile selects an
# isolated task queue, deployment, build ID, and state directory.
export GROWTH_AGENT_WORKER_PROFILE="company-offline-replay"
exec "$repo_dir/scripts/growth/agent-worker.sh" "$@"
